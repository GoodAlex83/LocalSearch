"""PortableUpdater — download + verify + apply LocalSearch updates (GitHub / R2)."""

from __future__ import annotations

import gc
import hashlib
import logging
import os
import platform
import shutil
import subprocess
import sys
import uuid
import zipfile
from typing import Callable, Optional

from app.update.update_channel import (
    download_http_file,
    fetch_github_update_manifest,
    fetch_json_url,
    resolve_update_base_url,
    resolve_update_source,
    update_object_url,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[..., None]


def version_key(version: str) -> tuple[int, ...]:
    """Parse dotted version for ordering; non-numeric parts become 0."""
    parts: list[int] = []
    for chunk in str(version or "0").strip().split("."):
        digits = "".join(c for c in chunk if c.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts) or (0,)


def is_newer_version(remote: str, current: str) -> bool:
    return version_key(remote) > version_key(current)

# Paths / names never overwritten by an update extract
SKIP_EXTRACT_BASENAMES = frozenset(
    {
        "config.json",
        ".env",
    }
)
SKIP_EXTRACT_DIR_PREFIXES = (
    "data/",
    "logs/",
    "keys/",
)
SKIP_EXTRACT_SUFFIXES = (".db", "-wal", "-shm")

PROCESS_NAMES = (
    "LocalSearch.exe",
    "LocalSearchAgent.exe",
    "LocalSearchIndexer.exe",
)


def should_skip_extract(arcname: str) -> bool:
    """True if this zip entry must not overwrite local user data."""
    norm = arcname.replace("\\", "/").lstrip("./")
    lower = norm.lower()
    base = lower.rsplit("/", 1)[-1]
    if base in SKIP_EXTRACT_BASENAMES or base.startswith(".env."):
        return True
    for prefix in SKIP_EXTRACT_DIR_PREFIXES:
        if lower == prefix.rstrip("/") or lower.startswith(prefix):
            return True
    if "/keys/" in f"/{lower}" or lower.startswith("keys/"):
        return True
    if lower.endswith(".db") or lower.endswith(".db-wal") or lower.endswith(".db-shm"):
        return True
    for suf in SKIP_EXTRACT_SUFFIXES:
        if base.endswith(suf):
            return True
    return False


class PortableUpdater:
    """HTTPS updater for the LocalSearch onedir bundle (GitHub Releases or R2)."""

    def __init__(self, *, config: dict | None = None, base_dir: str | None = None) -> None:
        cfg = dict(config or {})
        self._config = cfg
        self.update_source = resolve_update_source(cfg)
        self.update_base_url = resolve_update_base_url(cfg)

        if base_dir:
            self.base_dir = base_dir
        elif getattr(sys, "frozen", False):
            self.base_dir = os.path.dirname(sys.executable)
        else:
            self.base_dir = os.path.dirname(os.path.abspath(__file__))

        self.temp_dir = os.path.join(self.base_dir, f"update_{uuid.uuid4().hex}")
        self.is_windows = platform.system() == "Windows"

    def _emit_progress(
        self,
        on_progress: Optional[ProgressCallback],
        phase: str,
        percent: int,
        message: str = "",
        transferred: int = 0,
        total: int = 0,
    ) -> None:
        if on_progress:
            on_progress(phase, percent, message, transferred, total)

    def _fetch_manifest(self) -> dict:
        if self.update_source == "github":
            logger.info("Checking updates via GitHub Releases")
            return fetch_github_update_manifest(self._config)
        if not self.update_base_url:
            raise RuntimeError("update_base_url is not set")
        url = update_object_url(self.update_base_url, "version.json")
        logger.info("Checking updates: %s", url)
        return fetch_json_url(url)

    def check_update(self, current_version: str) -> dict | None:
        try:
            if self.update_source == "github":
                from app.update.update_channel import resolve_github_repo

                if not resolve_github_repo(self._config):
                    logger.info("Update check skipped — github_repo not set")
                    return None
            elif not self.update_base_url:
                logger.info("Update check skipped — no update_base_url")
                return None
            manifest = self._fetch_manifest()
            remote = str(manifest.get("version") or "")
            if remote and is_newer_version(remote, current_version):
                logger.info("Update available: %s → %s", current_version, remote)
                return manifest
            if remote and remote != current_version:
                logger.info(
                    "Remote %s is not newer than %s — skip",
                    remote,
                    current_version,
                )
            return None
        except Exception as exc:  # noqa: BLE001
            logger.warning("Update check failed: %s", exc)
            return None

    def download_and_verify(
        self,
        manifest: dict,
        on_progress: Optional[ProgressCallback] = None,
    ) -> str | None:
        os.makedirs(self.temp_dir, exist_ok=True)
        zip_path = os.path.join(self.temp_dir, "update.zip")
        sha256_hash = hashlib.sha256()

        try:
            url = str(manifest.get("_update_zip_url") or "").strip()
            if not url:
                if not self.update_base_url:
                    raise RuntimeError("No update.zip URL (set GitHub release asset or R2 base)")
                url = update_object_url(self.update_base_url, "update.zip")
            connect_msg = (
                "Підключення до GitHub Releases…"
                if self.update_source == "github"
                else "Підключення до Cloudflare R2…"
            )
            self._emit_progress(on_progress, "connect", 2, connect_msg)
            self._emit_progress(on_progress, "download", 5, "Завантаження update.zip…")

            def dl_progress(transferred: int, total: int) -> None:
                percent = 5 + int(73 * transferred / total) if total else 5
                self._emit_progress(
                    on_progress,
                    "download",
                    percent,
                    "Завантаження update.zip…",
                    transferred,
                    total,
                )

            bytes_written = download_http_file(
                url, zip_path, progress_callback=dl_progress
            )
            self._emit_progress(
                on_progress,
                "verify",
                80,
                "Перевірка цілісності (SHA-256)…",
                bytes_written,
                bytes_written,
            )

            hashed = 0
            with open(zip_path, "rb") as local_file:
                while True:
                    chunk = local_file.read(256 * 1024)
                    if not chunk:
                        break
                    sha256_hash.update(chunk)
                    hashed += len(chunk)
                    if bytes_written and hashed % (8 * 1024 * 1024) < len(chunk):
                        pct = 80 + int(5 * hashed / bytes_written)
                        self._emit_progress(
                            on_progress,
                            "verify",
                            min(84, pct),
                            "Перевірка цілісності (SHA-256)…",
                            hashed,
                            bytes_written,
                        )

            calculated = sha256_hash.hexdigest()
            expected = str(manifest.get("checksum") or "")
            if not expected or calculated.lower() != expected.lower():
                raise ValueError(
                    f"Checksum mismatch: expected {expected}, got {calculated}"
                )

            self._emit_progress(on_progress, "verify", 85, "Цілісність підтверджено")
            return zip_path
        except Exception as exc:  # noqa: BLE001
            logger.exception("Download/verify failed")
            self._emit_progress(on_progress, "error", 0, str(exc))
            self._cleanup_temp()
            return None
        finally:
            gc.collect()

    def extract_zip(self, zip_path: str, extracted_dir: str) -> None:
        os.makedirs(extracted_dir, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            for item in zip_ref.namelist():
                if should_skip_extract(item):
                    continue
                zip_ref.extract(item, extracted_dir)

    def apply_update_and_restart(
        self,
        zip_path: str,
        executable_name: str = "LocalSearch.exe",
        *,
        also_start_agent: bool = False,
        on_progress: Optional[ProgressCallback] = None,
    ) -> None:
        target_dir = self.base_dir
        extracted_dir = os.path.join(self.temp_dir, "extracted")
        self._emit_progress(on_progress, "extract", 88, "Розпакування архіву…")
        try:
            self.extract_zip(zip_path, extracted_dir)
        except Exception as exc:  # noqa: BLE001
            self._emit_progress(on_progress, "error", 0, f"Розпакування: {exc}")
            self._cleanup_temp()
            return

        self._emit_progress(on_progress, "install", 94, "Встановлення файлів…")

        if self.is_windows:
            ps_path = os.path.join(self.temp_dir, "install_update.ps1")
            gui_exe = os.path.join(target_dir, executable_name)
            agent_exe = os.path.join(target_dir, "LocalSearchAgent.exe")
            kill_names = ", ".join(
                f"'{name[:-4] if name.lower().endswith('.exe') else name}'"
                for name in PROCESS_NAMES
            )
            start_agent = (
                f"Start-Process -FilePath '{agent_exe}'\n"
                if also_start_agent
                else ""
            )
            # Single hidden PowerShell — no .bat/cmd/timeout (those flash consoles).
            # Rename-then-copy for ERROR 32 when DLLs are still locked.
            ps_script = f"""$ErrorActionPreference = 'Continue'
Start-Sleep -Seconds 2
foreach ($n in @({kill_names})) {{
  Get-Process -Name $n -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
}}
Start-Sleep -Seconds 1
foreach ($n in @({kill_names})) {{
  Get-Process -Name $n -ErrorAction SilentlyContinue | Stop-Process -Force -ErrorAction SilentlyContinue
}}
Start-Sleep -Seconds 1
$src = '{extracted_dir}'
$dst = '{target_dir}'
$failed = @()
Get-ChildItem -LiteralPath $src -Recurse -File | ForEach-Object {{
  $rel = $_.FullName.Substring($src.Length).TrimStart('\\','/')
  if ($rel -match '^(config\\.json|\\.env|data\\\\|logs\\\\|keys\\\\)') {{ return }}
  $target = Join-Path $dst $rel
  $dir = Split-Path -Parent $target
  if (-not (Test-Path -LiteralPath $dir)) {{ New-Item -ItemType Directory -Path $dir -Force | Out-Null }}
  $ok = $false
  try {{
    Copy-Item -LiteralPath $_.FullName -Destination $target -Force -ErrorAction Stop
    $ok = $true
  }} catch {{
    $bak = $target + '.old'
    Remove-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue
    $renamedOk = $false
    try {{
      if (Test-Path -LiteralPath $target) {{
        Rename-Item -LiteralPath $target -NewName ([IO.Path]::GetFileName($bak)) -Force -ErrorAction Stop
        $renamedOk = $true
      }}
    }} catch {{ }}
    for ($i = 0; $i -lt 6 -and -not $ok; $i++) {{
      try {{
        Copy-Item -LiteralPath $_.FullName -Destination $target -Force -ErrorAction Stop
        $ok = $true
        Remove-Item -LiteralPath $bak -Force -ErrorAction SilentlyContinue
      }} catch {{
        Start-Sleep -Milliseconds (50 * ($i + 1))
      }}
    }}
    if (-not $ok) {{
      $failed += $rel
      if ($renamedOk -and (Test-Path -LiteralPath $bak) -and -not (Test-Path -LiteralPath $target)) {{
        try {{ Rename-Item -LiteralPath $bak -NewName ([IO.Path]::GetFileName($target)) -Force }} catch {{ }}
      }}
    }}
  }}
}}
if ($failed.Count -gt 0) {{
  $failed | Set-Content -Path (Join-Path $dst 'update_failed.log') -Encoding utf8
}}
if (-not (Test-Path -LiteralPath (Join-Path $dst '{executable_name}'))) {{
  exit 1
}}
Start-Process -FilePath '{gui_exe}'
{start_agent}Start-Sleep -Seconds 5
Remove-Item -LiteralPath '{self.temp_dir}' -Recurse -Force -ErrorAction SilentlyContinue
"""
            with open(ps_path, "w", encoding="utf-8") as f:
                f.write(ps_script)
            # CREATE_NO_WINDOW alone (not with DETACHED) — hides console host.
            # -WindowStyle Hidden covers hosts that still allocate a window.
            create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = 0  # SW_HIDE
            subprocess.Popen(
                [
                    "powershell.exe",
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-WindowStyle",
                    "Hidden",
                    "-File",
                    ps_path,
                ],
                creationflags=create_no_window,
                startupinfo=startupinfo,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        else:
            script_path = os.path.join(self.temp_dir, "install_update.sh")
            with open(script_path, "w", encoding="utf-8") as f:
                f.write(
                    f"""#!/bin/bash
sleep 2
cp -r "{extracted_dir}/"* "{target_dir}/"
chmod +x "{os.path.join(target_dir, executable_name)}"
"{os.path.join(target_dir, executable_name)}" &
rm -rf "{self.temp_dir}"
"""
                )
            os.chmod(script_path, 0o755)
            subprocess.Popen([script_path], start_new_session=True)

        self._emit_progress(on_progress, "install", 98, "Перезапуск…")
        sys.exit(0)

    def _cleanup_temp(self) -> None:
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)
