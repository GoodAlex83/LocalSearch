"""Indexer performance sampling for disk/CPU/RAM analysis."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import get_default_logs_dir

logger = logging.getLogger("localsearch.indexer.perf")


def _fmt_bytes(n: int | float) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0:
            return f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} PB"


@dataclass
class ProcessIoSnapshot:
    read_ops: int = 0
    write_ops: int = 0
    read_bytes: int = 0
    write_bytes: int = 0
    other_ops: int = 0
    other_bytes: int = 0
    cpu_seconds: float = 0.0
    rss_bytes: int = 0
    wall_time: float = 0.0


def sample_process_io() -> ProcessIoSnapshot | None:
    """Windows: GetProcessIoCounters + GetProcessTimes + WorkingSet. Else None."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        psapi = ctypes.windll.psapi  # type: ignore[attr-defined]
        handle = kernel32.GetCurrentProcess()

        io = IO_COUNTERS()
        kernel32.GetProcessIoCounters.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(IO_COUNTERS),
        ]
        kernel32.GetProcessIoCounters.restype = wintypes.BOOL
        if not kernel32.GetProcessIoCounters(handle, ctypes.byref(io)):
            return None

        creation = wintypes.FILETIME()
        exit_t = wintypes.FILETIME()
        kernel_t = wintypes.FILETIME()
        user = wintypes.FILETIME()
        kernel32.GetProcessTimes.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
            ctypes.POINTER(wintypes.FILETIME),
        ]
        kernel32.GetProcessTimes.restype = wintypes.BOOL
        if not kernel32.GetProcessTimes(
            handle,
            ctypes.byref(creation),
            ctypes.byref(exit_t),
            ctypes.byref(kernel_t),
            ctypes.byref(user),
        ):
            return None

        def _ft_seconds(ft: wintypes.FILETIME) -> float:
            val = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
            return val / 10_000_000.0

        mem = PROCESS_MEMORY_COUNTERS()
        mem.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
        rss = 0
        psapi.GetProcessMemoryInfo.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(PROCESS_MEMORY_COUNTERS),
            wintypes.DWORD,
        ]
        psapi.GetProcessMemoryInfo.restype = wintypes.BOOL
        if psapi.GetProcessMemoryInfo(handle, ctypes.byref(mem), mem.cb):
            rss = int(mem.WorkingSetSize)

        return ProcessIoSnapshot(
            read_ops=int(io.ReadOperationCount),
            write_ops=int(io.WriteOperationCount),
            read_bytes=int(io.ReadTransferCount),
            write_bytes=int(io.WriteTransferCount),
            other_ops=int(io.OtherOperationCount),
            other_bytes=int(io.OtherTransferCount),
            cpu_seconds=_ft_seconds(kernel_t) + _ft_seconds(user),
            rss_bytes=rss,
            wall_time=time.time(),
        )
    except Exception:
        logger.debug("Process IO sample failed", exc_info=True)
        return None


@dataclass
class IndexerPerfSession:
    """Collects scan counters + process samples; writes JSONL + text summary."""

    kind: str = "full_scan"
    sample_every_s: float = 15.0
    content_bytes: int = 0
    parse_jobs: int = 0
    metadata_only: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _started: float = field(default_factory=time.time, repr=False)
    _last_sample_mono: float = field(default_factory=time.monotonic, repr=False)
    _baseline: ProcessIoSnapshot | None = field(default=None, repr=False)
    _prev: ProcessIoSnapshot | None = field(default=None, repr=False)
    _jsonl_path: Path | None = field(default=None, repr=False)
    _text_path: Path | None = field(default=None, repr=False)
    _extra: dict[str, Any] = field(default_factory=dict)

    def start(self, **extra: Any) -> None:
        logs = get_default_logs_dir()
        logs.mkdir(parents=True, exist_ok=True)
        self._jsonl_path = logs / "indexer_perf.jsonl"
        self._text_path = logs / "indexer_perf.log"
        self._extra = dict(extra)
        self._started = time.time()
        self._last_sample_mono = time.monotonic()
        self._baseline = sample_process_io()
        self._prev = self._baseline
        self._write_jsonl(
            {
                "event": "start",
                "kind": self.kind,
                "ts": self._started,
                "pid": os.getpid(),
                **self._extra,
                "baseline": self._snap_dict(self._baseline),
            }
        )
        self._append_text(
            f"=== START {self.kind} pid={os.getpid()} "
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} ==="
        )

    def note_content_read(self, file_size: int) -> None:
        with self._lock:
            self.parse_jobs += 1
            self.content_bytes += max(0, int(file_size))

    def note_metadata_only(self, count: int = 1) -> None:
        with self._lock:
            self.metadata_only += max(0, int(count))

    def maybe_sample(self, *, stats: dict[str, Any], force: bool = False) -> None:
        now = time.monotonic()
        if not force and (now - self._last_sample_mono) < self.sample_every_s:
            return
        self._last_sample_mono = now
        self._emit_sample(stats, event="sample")

    def finish(self, *, stats: dict[str, Any]) -> dict[str, Any]:
        summary = self._emit_sample(stats, event="summary")
        elapsed = max(0.001, time.time() - self._started)
        line = (
            f"=== SUMMARY {self.kind} {elapsed:.1f}s | "
            f"scanned={stats.get('files_scanned', 0)} "
            f"new={stats.get('new', 0)} updated={stats.get('updated', 0)} "
            f"unchanged={stats.get('unchanged', 0)} | "
            f"content≈{_fmt_bytes(self.content_bytes)} "
            f"({self.parse_jobs} parses) meta_only={self.metadata_only} | "
            f"disk_read={_fmt_bytes(summary.get('io_read_bytes_delta', 0))} "
            f"disk_write={_fmt_bytes(summary.get('io_write_bytes_delta', 0))} | "
            f"CPU≈{summary.get('cpu_pct', 0):.0f}% "
            f"RAM={_fmt_bytes(summary.get('rss_bytes', 0))} | "
            f"{stats.get('files_scanned', 0) / elapsed:.0f} files/s ==="
        )
        self._append_text(line)
        logger.info("%s", line)
        if self._jsonl_path:
            logger.info("Perf JSONL: %s", self._jsonl_path)
        return summary

    def _emit_sample(self, stats: dict[str, Any], *, event: str) -> dict[str, Any]:
        snap = sample_process_io()
        elapsed = max(0.001, time.time() - self._started)
        payload: dict[str, Any] = {
            "event": event,
            "kind": self.kind,
            "ts": time.time(),
            "elapsed_s": round(elapsed, 2),
            "files_scanned": int(stats.get("files_scanned", 0) or 0),
            "new": int(stats.get("new", 0) or 0),
            "updated": int(stats.get("updated", 0) or 0),
            "unchanged": int(stats.get("unchanged", 0) or 0),
            "deleted": int(stats.get("deleted", 0) or 0),
            "parse_errors": int(stats.get("parse_errors", 0) or 0),
            "parse_jobs": self.parse_jobs,
            "content_bytes_approx": self.content_bytes,
            "metadata_only": self.metadata_only,
            "files_per_s": round(int(stats.get("files_scanned", 0) or 0) / elapsed, 1),
        }
        if snap and self._baseline:
            dt = max(0.001, snap.wall_time - (self._prev.wall_time if self._prev else self._baseline.wall_time))
            base = self._baseline
            payload.update(
                {
                    "io_read_bytes_delta": snap.read_bytes - base.read_bytes,
                    "io_write_bytes_delta": snap.write_bytes - base.write_bytes,
                    "io_read_ops_delta": snap.read_ops - base.read_ops,
                    "io_write_ops_delta": snap.write_ops - base.write_ops,
                    "io_read_bytes_interval": snap.read_bytes
                    - (self._prev.read_bytes if self._prev else base.read_bytes),
                    "io_write_bytes_interval": snap.write_bytes
                    - (self._prev.write_bytes if self._prev else base.write_bytes),
                    "cpu_seconds": round(snap.cpu_seconds - base.cpu_seconds, 2),
                    "cpu_pct": round(
                        100.0
                        * (snap.cpu_seconds - (self._prev.cpu_seconds if self._prev else base.cpu_seconds))
                        / dt,
                        1,
                    ),
                    "rss_bytes": snap.rss_bytes,
                    "rss_mb": round(snap.rss_bytes / (1024 * 1024), 1),
                }
            )
            interval_read = payload["io_read_bytes_interval"]
            payload["disk_read_mibs"] = round(interval_read / dt / (1024 * 1024), 2)
            self._prev = snap
        elif snap:
            payload["rss_bytes"] = snap.rss_bytes
            self._prev = snap

        self._write_jsonl(payload)
        if event == "sample":
            self._append_text(
                f"t+{elapsed:.0f}s scanned={payload['files_scanned']} "
                f"({payload['files_per_s']}/s) "
                f"new={payload['new']} upd={payload['updated']} unch={payload['unchanged']} | "
                f"read={_fmt_bytes(payload.get('io_read_bytes_delta', 0))} "
                f"({payload.get('disk_read_mibs', 0)} MiB/s) "
                f"write={_fmt_bytes(payload.get('io_write_bytes_delta', 0))} | "
                f"CPU {payload.get('cpu_pct', '?')}% RAM {payload.get('rss_mb', '?')} MB | "
                f"content≈{_fmt_bytes(self.content_bytes)}"
            )
        return payload

    def _snap_dict(self, snap: ProcessIoSnapshot | None) -> dict[str, Any] | None:
        if snap is None:
            return None
        return {
            "read_bytes": snap.read_bytes,
            "write_bytes": snap.write_bytes,
            "read_ops": snap.read_ops,
            "write_ops": snap.write_ops,
            "cpu_seconds": round(snap.cpu_seconds, 3),
            "rss_bytes": snap.rss_bytes,
        }

    def _write_jsonl(self, payload: dict[str, Any]) -> None:
        if not self._jsonl_path:
            return
        try:
            with self._jsonl_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except OSError:
            logger.debug("Failed to write perf JSONL", exc_info=True)

    def _append_text(self, line: str) -> None:
        if not self._text_path:
            return
        try:
            with self._text_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            logger.debug("Failed to write perf text log", exc_info=True)


_active: IndexerPerfSession | None = None
_active_lock = threading.Lock()


def get_active_perf() -> IndexerPerfSession | None:
    return _active


def begin_indexer_perf(kind: str = "full_scan", **extra: Any) -> IndexerPerfSession:
    global _active
    session = IndexerPerfSession(kind=kind)
    session.start(**extra)
    with _active_lock:
        _active = session
    return session


def end_indexer_perf(stats: dict[str, Any]) -> dict[str, Any] | None:
    global _active
    with _active_lock:
        session = _active
        _active = None
    if session is None:
        return None
    return session.finish(stats=stats)
