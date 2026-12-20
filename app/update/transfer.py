"""Resumable blob download for one signed release."""

from __future__ import annotations

import http.client
import os
import subprocess
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from pathlib import Path

from app.update.hashing import sha256_file
from app.update.update_channel import HTTP_USER_AGENT

CHUNK_SIZE = 256 * 1024


class MissingBlob(RuntimeError):
    """One file from this release is gone. The caller may offer the full zip."""


def start_updater_process(argv: list[str], **popen_kwargs) -> subprocess.Popen:
    """Start Updater.exe. A failed launch is an error, not a finished update."""
    try:
        proc = subprocess.Popen(argv, **popen_kwargs)
    except OSError as exc:
        raise RuntimeError("Не вдалося запустити Updater.exe") from exc
    if proc.poll() is not None:
        raise RuntimeError(f"Updater.exe завершився з кодом {proc.returncode}")
    return proc


def pause_after(status: int, attempt: int) -> float | None:
    """Seconds to wait before another try for network / 429 / 5xx."""
    if status in {429, 500, 502, 503, 504} or status == 0:
        return float(min(8, 2**attempt))
    return None


def retry_after_seconds(headers: dict | None, *, now: float | None = None) -> float | None:
    """Read GitHub Retry-After or X-RateLimit-Reset. Caps wait at 60 seconds."""
    if not headers:
        return None
    lower = {str(k).lower(): v for k, v in headers.items()}
    raw = lower.get("retry-after")
    if raw is not None:
        text = str(raw).strip()
        if text.isdigit():
            return float(min(60, max(1, int(text))))
        try:
            when = parsedate_to_datetime(text).timestamp()
            wait = when - (now if now is not None else time.time())
            if wait > 0:
                return float(min(60, wait))
        except (TypeError, ValueError, OverflowError):
            pass
    reset = lower.get("x-ratelimit-reset")
    remaining = lower.get("x-ratelimit-remaining")
    if remaining is not None and str(remaining).strip() == "0" and reset is not None:
        try:
            wait = float(reset) - (now if now is not None else time.time())
            if wait > 0:
                return float(min(60, wait))
        except (TypeError, ValueError):
            pass
    return None


def full_zip_fallback(version: str, full_bytes: int, url: str) -> dict:
    """Offer the full archive of the same release, never a different version."""
    return {"version": version, "mode": "full", "bytes": int(full_bytes), "url": url}


def urllib_fetch(url: str, have: int) -> tuple[int, bytes, dict]:
    headers = {"User-Agent": HTTP_USER_AGENT, "Accept": "*/*"}
    if have > 0:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            return status, resp.read(), dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        hdrs = dict(exc.headers.items()) if exc.headers is not None else {}
        return int(exc.code), b"", hdrs


def _urllib_stream_to_part(
    url: str,
    have: int,
    part: Path,
    *,
    size: int,
    on_progress=None,
    chunk_size: int | None = None,
) -> tuple[int, dict, bool]:
    """Stream HTTP body directly to part file; return (status, headers, wrote)."""
    eff_chunk = CHUNK_SIZE if chunk_size is None else chunk_size
    headers = {"User-Agent": HTTP_USER_AGENT, "Accept": "*/*"}
    if have > 0:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:
            status = int(getattr(resp, "status", 200) or 200)
            resp_headers = dict(resp.headers.items())
            if status not in {200, 206}:
                return status, resp_headers, False
            mode = "ab" if status == 206 and have else "wb"
            written = have if mode == "ab" else 0
            if on_progress and written > 0:
                on_progress(min(written, size), size)
            with part.open(mode) as handle:
                while True:
                    chunk = resp.read(eff_chunk)
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
                    if on_progress:
                        on_progress(min(written, size), size)
                    if size > 0 and written > size + eff_chunk:
                        break
            return status, resp_headers, True
    except urllib.error.HTTPError as exc:
        hdrs = dict(exc.headers.items()) if exc.headers is not None else {}
        return int(exc.code), hdrs, False
    except (OSError, http.client.HTTPException):
        return 0, {}, False


def _unpack_fetch(result) -> tuple[int, bytes, dict]:
    if len(result) == 2:
        status, body = result
        return int(status), body, {}
    status, body, headers = result
    return int(status), body, dict(headers or {})


def download_verified(
    url: str,
    dest: Path,
    *,
    size: int,
    sha256: str,
    fetch=None,
    sleep=time.sleep,
    attempts: int = 4,
    on_progress=None,
    chunk_size: int | None = None,
) -> None:
    """Download to dest.part and publish dest only after the hash matches."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    expected = sha256.lower()
    if dest.is_file() and dest.stat().st_size == size and sha256_file(dest).lower() == expected:
        if on_progress:
            on_progress(size, size)
        return
    part = Path(str(dest) + ".part")
    rate_limited_once = False
    for attempt in range(attempts):
        have = part.stat().st_size if part.is_file() else 0
        if have > size:
            part.unlink(missing_ok=True)
            have = 0
        wrote = False
        body = b""
        if fetch is None or fetch is urllib_fetch:
            status, headers, wrote = _urllib_stream_to_part(
                url,
                have,
                part,
                size=size,
                on_progress=on_progress,
                chunk_size=chunk_size,
            )
        else:
            try:
                status, body, headers = _unpack_fetch(fetch(url, have))
            except OSError:
                status, body, headers = 0, b"", {}
        if status == 404:
            raise MissingBlob(url)
        if status == 403:
            wait = retry_after_seconds(headers)
            if wait is not None and not rate_limited_once and attempt + 1 < attempts:
                rate_limited_once = True
                sleep(wait)
                continue
            if wait is not None:
                raise RuntimeError(
                    f"GitHub обмежив завантаження (403). Повтор через ~{int(wait)} с."
                )
            raise RuntimeError("GitHub відхилив завантаження (403). Підпис не обходиться.")
        if status not in {200, 206}:
            pause = pause_after(status, attempt)
            if pause is None or attempt + 1 == attempts:
                raise RuntimeError(f"Завантаження зупинено, код {status}")
            sleep(pause)
            continue
        if not wrote:
            mode = "ab" if status == 206 and have else "wb"
            with part.open(mode) as handle:
                handle.write(body)
            if on_progress:
                on_progress(min(part.stat().st_size, size), size)
        if not part.is_file() or part.stat().st_size != size:
            cur_size = part.stat().st_size if part.is_file() else 0
            pause = pause_after(0, attempt)
            if attempt + 1 == attempts:
                raise RuntimeError(f"Неповне завантаження {cur_size} із {size}")
            if pause:
                sleep(pause)
            continue
        digest = sha256_file(part).lower()
        if digest != expected:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"checksum mismatch for {expected}")
        os.replace(part, dest)
        return
    raise RuntimeError("Завантаження не вдалося")
