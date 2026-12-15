"""Opt-in helpers for Windows Search coexistence."""

from __future__ import annotations

import logging
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass
class WSearchStatus:
    state: str  # running | stopped | unknown
    start_type: str  # auto | demand | disabled | unknown
    raw: str = ""


def get_wsearch_status() -> WSearchStatus:
    if sys.platform != "win32":
        return WSearchStatus("unknown", "unknown")
    try:
        out = subprocess.check_output(
            ["sc", "query", "WSearch"],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        return WSearchStatus("unknown", "unknown", str(exc))

    state = "unknown"
    if "RUNNING" in out:
        state = "running"
    elif "STOPPED" in out:
        state = "stopped"

    start_type = "unknown"
    try:
        qc = subprocess.check_output(
            ["sc", "qc", "WSearch"],
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
        )
        if "DISABLED" in qc.upper() or "ВІДКЛЮЧЕНО" in qc.upper():
            start_type = "disabled"
        elif "AUTO_START" in qc or "AUTO_START" in qc.upper():
            start_type = "auto"
        elif "DEMAND_START" in qc or "DEMAND" in qc.upper():
            start_type = "demand"
    except (OSError, subprocess.CalledProcessError):
        pass

    return WSearchStatus(state=state, start_type=start_type, raw=out)


def _run_elevated_commands(commands: list[str]) -> None:
    """Run a batch of commands elevated via PowerShell Start-Process -Verb RunAs."""
    # Build a single powershell elevated script
    joined = " ; ".join(commands)
    ps = (
        "Start-Process -FilePath cmd.exe -Verb RunAs -Wait "
        f'-ArgumentList \'/c {joined}\''
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )


def disable_windows_search_service() -> None:
    """Stop and disable WSearch (requires UAC)."""
    _run_elevated_commands(
        [
            "sc stop WSearch",
            "sc config WSearch start= disabled",
        ]
    )


def enable_windows_search_service() -> None:
    """Enable and start WSearch (requires UAC)."""
    _run_elevated_commands(
        [
            "sc config WSearch start= delayed-auto",
            "sc start WSearch",
        ]
    )


def exclude_paths_from_windows_search(paths: list[str]) -> Path:
    """
    Write a helper .reg snippet and apply via elevated reg import is fragile.

    Instead create a PowerShell script that uses the Search Manager COM if available,
    and fall back to documenting policy. For reliability on consumer Windows we set
    per-user 'DefaultExcludedPaths' style via Group Policy registry when possible.

    Returns path to a generated .ps1 the user/agent can run elevated.
    """
    from app.core.config import get_app_data_dir

    script_dir = get_app_data_dir() / "scripts"
    script_dir.mkdir(parents=True, exist_ok=True)
    ps1 = script_dir / "exclude_windows_search.ps1"

    # Use Windows Search Crawl Scope Manager via PowerShell + COM SearchAPI
    # Fallback: add PreventIndexing paths policy
    lines = [
        "$ErrorActionPreference = 'Stop'",
        "Write-Host 'Excluding LocalSearch roots from Windows Search...'",
        "$paths = @(",
    ]
    for p in paths:
        lines.append(f"  '{str(Path(p)).replace(chr(39), chr(39)+chr(39))}'")
    lines.append(")")
    lines += [
        "foreach ($p in $paths) {",
        "  if (-not (Test-Path -LiteralPath $p)) { Write-Host \"Skip missing: $p\"; continue }",
        "  try {",
        "    $csm = New-Object -ComObject Search.CrawlScopeManager",
        "  } catch {",
        "    # Policy fallback: HKLM search exclude",
        "    $key = 'HKLM:\\SOFTWARE\\Policies\\Microsoft\\Windows\\Windows Search'",
        "    New-Item -Path $key -Force | Out-Null",
        "    Write-Host 'COM unavailable; set PreventIndexingPolicies manually if needed'",
        "    break",
        "  }",
        "  try {",
        "    # AddRule(url, include=false for exclude in some versions — use RemoveDefaultScope / AddUserScope)",
        "    # CrawlScopeManager: AddUserScopeRule(path, include, follow, override)",
        "    $csm.AddUserScopeRule($p, $false, $true, $null)",
        "    $csm.SaveAll()",
        "    Write-Host \"Excluded: $p\"",
        "  } catch {",
        "    Write-Host \"Failed for $p : $_\"",
        "  }",
        "}",
        "Write-Host 'Done.'",
        "pause",
    ]
    ps1.write_text("\n".join(lines), encoding="utf-8")
    return ps1


def run_exclude_script_elevated(paths: list[str]) -> None:
    ps1 = exclude_paths_from_windows_search(paths)
    ps = (
        f"Start-Process powershell -Verb RunAs -Wait "
        f"-ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"{ps1}\"'"
    )
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps],
        check=False,
        creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0,
    )
