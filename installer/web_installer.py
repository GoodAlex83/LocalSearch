"""LocalSearch thin installer — downloads update.zip from Cloudflare R2."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

# Allow running from repo root before packaging
_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from app.update.update_channel import (  # noqa: E402
    DEFAULT_INSTALLER_PAGE_URL,
    download_http_file,
    fetch_json_url,
    resolve_update_base_url,
    update_object_url,
)

APP_NAME = "LocalSearch"
EXE_NAME = "LocalSearch.exe"
AGENT_EXE = "LocalSearchAgent.exe"
SHORTCUT_NAME = "LocalSearch.lnk"
PROCESS_NAMES = (EXE_NAME, AGENT_EXE, "LocalSearchIndexer.exe")

StatusCb = Callable[[str], None]
ProgressCb = Callable[[int], None]

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _noop_status(_msg: str) -> None:
    pass


def _noop_progress(_pct: int) -> None:
    pass


def _hidden_startupinfo() -> subprocess.STARTUPINFO | None:
    """Hide console windows for child processes on Windows."""
    if sys.platform != "win32":
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 0  # SW_HIDE
    return info


def _run_hidden(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
    """subprocess.run with no console flash."""
    kwargs.setdefault("stdout", subprocess.DEVNULL)
    kwargs.setdefault("stderr", subprocess.DEVNULL)
    kwargs.setdefault("check", False)
    if sys.platform == "win32":
        kwargs.setdefault("creationflags", _CREATE_NO_WINDOW)
        kwargs.setdefault("startupinfo", _hidden_startupinfo())
    return subprocess.run(args, **kwargs)


def _popen_gui(args: list[str], *, cwd: str | None = None) -> subprocess.Popen[Any]:
    """Start a GUI exe without attaching a console window."""
    kwargs: dict[str, Any] = {"cwd": cwd}
    if sys.platform == "win32":
        # DETACHED_PROCESS avoids a console; CREATE_NO_WINDOW for safety.
        kwargs["creationflags"] = _CREATE_NO_WINDOW | getattr(
            subprocess, "DETACHED_PROCESS", 0
        )
        kwargs["startupinfo"] = _hidden_startupinfo()
        kwargs["stdout"] = subprocess.DEVNULL
        kwargs["stderr"] = subprocess.DEVNULL
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["close_fds"] = True
    return subprocess.Popen(args, **kwargs)


def format_elapsed(seconds: float) -> str:
    total = max(0, int(seconds))
    mins, secs = divmod(total, 60)
    hours, mins = divmod(mins, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def estimate_remaining(elapsed_s: float, pct: int) -> str | None:
    if pct < 8 or elapsed_s < 1.0:
        return None
    remaining = elapsed_s * (100.0 - pct) / float(pct)
    if remaining < 0:
        return None
    return format_elapsed(remaining)


def _appdata_dir() -> str:
    return os.environ.get("APPDATA") or os.path.expanduser("~")


def default_install_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "LocalSearch")


def install_record_path() -> str:
    return os.path.join(_appdata_dir(), "LocalSearch", "install_record.json")


def load_install_record() -> dict | None:
    path = install_record_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (json.JSONDecodeError, OSError):
        return None


def save_install_record(
    install_dir: str, desktop_shortcut: str | None, version: str
) -> None:
    record_dir = os.path.dirname(install_record_path())
    os.makedirs(record_dir, exist_ok=True)
    data = {
        "install_dir": os.path.abspath(install_dir),
        "desktop_shortcut": desktop_shortcut,
        "version": version,
        "app_name": APP_NAME,
    }
    with open(install_record_path(), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)


def desktop_dir() -> str:
    return os.path.join(os.path.expanduser("~"), "Desktop")


def desktop_shortcut_path() -> str:
    return os.path.join(desktop_dir(), SHORTCUT_NAME)


def build_client_config(version: str, install_dir: str) -> dict:
    from app.update.update_channel import resolve_github_repo

    github_repo = resolve_github_repo() or ""
    update_base = resolve_update_base_url() or (
        f"https://github.com/{github_repo}/releases" if github_repo else ""
    )
    return {
        "version": version,
        "update_source": "github",
        "github_repo": github_repo,
        "update_base_url": update_base,
        "update_channel": "https",
        "installer_download_url": DEFAULT_INSTALLER_PAGE_URL,
        "database_path": os.path.join(install_dir, "data", "file_cache.db"),
        "install_dir": os.path.abspath(install_dir),
    }


def create_desktop_shortcut(exe_path: str, work_dir: str) -> str | None:
    shortcut = desktop_shortcut_path()
    ps = (
        "$ws = New-Object -ComObject WScript.Shell; "
        f"$s = $ws.CreateShortcut('{shortcut}'); "
        f"$s.TargetPath = '{exe_path}'; "
        f"$s.WorkingDirectory = '{work_dir}'; "
        "$s.Save()"
    )
    try:
        _run_hidden(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps]
        )
        return shortcut if os.path.isfile(shortcut) else None
    except OSError:
        return None


def _stop_mft_helper_task() -> None:
    """Stop/disable elevated NTFS helper so LocalSearch.exe can be overwritten."""
    if sys.platform != "win32":
        return
    for args in (
        ["schtasks", "/End", "/TN", "LocalSearchMftHelper"],
        ["schtasks", "/Change", "/TN", "LocalSearchMftHelper", "/DISABLE"],
    ):
        _run_hidden(args)


def _exe_is_locked(path: str) -> bool:
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "a+b"):
            return False
    except OSError:
        return True


def _wait_exe_unlocked(path: str, *, timeout_s: float = 8.0) -> bool:
    import time

    deadline = time.time() + timeout_s
    while time.time() < deadline:
        if not _exe_is_locked(path):
            return True
        time.sleep(0.25)
    return not _exe_is_locked(path)


def _run_elevated_cmd_script(script_path: Path, *, timeout_ms: int = 60_000) -> int:
    """ShellExecuteExW(runas) for installer unlock (no CREATE_NO_WINDOW)."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hKeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    SEE_MASK_NOCLOSEPROCESS = 0x00000040
    SW_HIDE = 0
    WAIT_OBJECT_0 = 0

    path = Path(script_path).resolve()
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(SHELLEXECUTEINFOW)
    info.fMask = SEE_MASK_NOCLOSEPROCESS
    info.lpVerb = "runas"
    info.lpFile = str(path)
    info.lpDirectory = str(path.parent)
    info.nShow = SW_HIDE
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):  # type: ignore[attr-defined]
        err = ctypes.GetLastError()
        if err == 1223:
            raise PermissionError("UAC cancelled")
        raise OSError(f"ShellExecuteExW failed (err={err})")
    if not info.hProcess:
        return 0
    wait = ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, timeout_ms)  # type: ignore[attr-defined]
    code = wintypes.DWORD(0)
    if wait == WAIT_OBJECT_0:
        ctypes.windll.kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))  # type: ignore[attr-defined]
    ctypes.windll.kernel32.CloseHandle(info.hProcess)  # type: ignore[attr-defined]
    return int(code.value)


def _elevated_force_kill_localsearch() -> None:
    """
    Elevated LocalSearch.exe (--mft-daemon) cannot be killed without UAC.
    One short elevated script ends the helper task and force-kills the image.
    """
    if sys.platform != "win32":
        return
    script = Path(os.environ.get("TEMP") or ".") / "localsearch_unlock_install.cmd"
    script.write_text(
        "\r\n".join(
            [
                "@echo off",
                "schtasks /End /TN LocalSearchMftHelper >nul 2>&1",
                "schtasks /Change /TN LocalSearchMftHelper /DISABLE >nul 2>&1",
                "taskkill /F /IM LocalSearch.exe /T >nul 2>&1",
                "taskkill /F /IM LocalSearchAgent.exe /T >nul 2>&1",
                "taskkill /F /IM LocalSearchIndexer.exe /T >nul 2>&1",
                "exit /b 0",
                "",
            ]
        ),
        encoding="utf-8",
        newline="\r\n",
    )
    _run_elevated_cmd_script(script, timeout_ms=60_000)


def _kill_app_processes(target_dir: str | None = None) -> None:
    """Do not stop processes by image name or by a Python command line.

    Another copy and unrelated Python programs must keep running. If this
    install's executable is still open, ask it to quit gracefully over IPC
    before asking the user to close it manually.
    """
    exe_path = os.path.join(target_dir or default_install_dir(), EXE_NAME)
    if _exe_is_locked(exe_path):
        try:
            from app.update.ipc import AGENT_SERVER_NAME, GUI_SERVER_NAME, send_local_quit

            sent_gui = send_local_quit(GUI_SERVER_NAME)
            sent_agent = send_local_quit(AGENT_SERVER_NAME)
            sent = bool(sent_gui or sent_agent)
        except Exception:  # noqa: BLE001
            sent = False
        if sent:
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline and _exe_is_locked(exe_path):
                time.sleep(0.1)
    if _exe_is_locked(exe_path):
        raise PermissionError(
            f"{exe_path} ще відкритий. Закрийте LocalSearch і повторіть встановлення."
        )


def _payload_search_dirs() -> list[Path]:
    """Dirs to look for local update.zip + version.json (dev / offline install)."""
    dirs: list[Path] = []
    env = (os.environ.get("LOCALSEARCH_PAYLOAD_DIR") or "").strip()
    if env:
        dirs.append(Path(env).expanduser())
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        dirs.extend([exe_dir, exe_dir.parent])
    else:
        dirs.append(_ROOT)
    dirs.append(Path.cwd())
    out: list[Path] = []
    seen: set[str] = set()
    for d in dirs:
        try:
            key = str(d.resolve())
        except OSError:
            key = str(d)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def find_local_payload() -> tuple[Path, Path, dict[str, Any]] | None:
    """Import a previously downloaded GitHub release only when the directory is explicit.

    A zip sitting in Downloads or next to the installer is ignored. The caller must
    still verify manifest.sig before extracting.
    """
    explicit = (os.environ.get("LOCALSEARCH_PAYLOAD_DIR") or "").strip()
    if not explicit:
        return None
    folder = Path(explicit).expanduser()
    zip_p = folder / "update.zip"
    man_p = folder / "manifest.json"
    sig_p = folder / "manifest.sig"
    if not zip_p.is_file() or not man_p.is_file() or not sig_p.is_file():
        return None
    try:
        manifest = json.loads(man_p.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(manifest, dict):
        return None
    manifest["_manifest_sig"] = sig_p.read_text(encoding="utf-8").strip()
    manifest["_local_zip"] = str(zip_p.resolve())
    return zip_p.resolve(), man_p.resolve(), manifest


def _accept_install_dir(target_dir: str) -> Path:
    """Empty directory or an existing LocalSearch install. Reject everything else first."""
    from app.install.ownership import (
        InstallTargetError,
        canonicalize,
        forbidden_reason,
        is_known_product,
    )

    root = canonicalize(target_dir)
    reason = forbidden_reason(root)
    if reason:
        raise InstallTargetError(f"Встановлення заборонено: {reason}.")
    if root.exists() and is_known_product(root):
        return root
    if root.exists() and any(root.iterdir()):
        suggestion = root / APP_NAME
        raise InstallTargetError(
            "Папка не порожня і не є встановленням LocalSearch. "
            f"Оберіть окрему підпапку: {suggestion}",
            suggestion=str(suggestion),
        )
    return root


def _verify_zip_against_manifest(zip_path: Path, manifest: dict) -> None:
    from app.update.hashing import sha256_file

    full = manifest.get("full") if isinstance(manifest.get("full"), dict) else {}
    expected = str((full or {}).get("sha256") or manifest.get("checksum") or "").strip().lower()
    if len(expected) != 64:
        raise RuntimeError("У маніфесті немає SHA-256 пакета update.zip")
    actual_size = zip_path.stat().st_size
    declared = (full or {}).get("size")
    if declared is not None and int(declared) > 0 and actual_size != int(declared):
        raise RuntimeError(f"Розмір ZIP {actual_size} не збігається з маніфестом ({declared})")
    digest = sha256_file(zip_path)
    if digest.lower() != expected:
        raise RuntimeError("SHA-256 пакета не збігається з підписаним маніфестом")


def download_and_install(
    target_dir: str,
    add_desktop_shortcut: bool,
    *,
    start_app: bool = True,
    start_agent: bool = False,
    on_status: StatusCb | None = None,
    on_progress: ProgressCb | None = None,
) -> tuple[bool, str]:
    """Install a signed GitHub Release. Returns (ok, message)."""
    from app.update.manifest import ManifestError, verify_signed_manifest
    from app.update.safe_zip import extract_zip_safe
    from app.update.update_channel import fetch_github_update_manifest

    status = on_status or _noop_status
    progress = on_progress or _noop_progress

    try:
        root = _accept_install_dir(target_dir)
    except Exception as exc:  # noqa: BLE001
        status(str(exc))
        return False, str(exc)

    try:
        local_payload = find_local_payload()
        if local_payload is not None:
            zip_src, _man_src, raw_manifest = local_payload
            status("Джерело: явний локальний пакет GitHub")
            try:
                manifest = verify_signed_manifest(
                    raw_manifest,
                    signature_b64=str(raw_manifest.get("_manifest_sig") or ""),
                    expected_repository="GoodAlex83/LocalSearch",
                )
            except ManifestError as exc:
                raise RuntimeError(f"Локальний пакет відхилено: {exc}") from exc
            manifest["_local_zip"] = str(zip_src)
        else:
            status("Джерело: GitHub Releases")
            progress(5)
            manifest = fetch_github_update_manifest()
        progress(15)
    except Exception as exc:  # noqa: BLE001
        msg = f"Пакет не прийнято: {exc}"
        status(msg)
        return False, msg

    import tempfile

    tmp_dir = Path(tempfile.mkdtemp(prefix="localsearch-install-"))
    zip_path = tmp_dir / "update.zip"
    try:
        if manifest.get("_local_zip"):
            shutil.copy2(manifest["_local_zip"], zip_path)
        else:
            url = str(manifest.get("_update_zip_url") or "").strip()
            if not url:
                raise RuntimeError("У релізі немає update.zip")
            status("Завантаження update.zip…")

            def on_dl(done: int, total: int) -> None:
                if total > 0:
                    progress(15 + int(40 * min(1.0, done / float(total))))
                else:
                    progress(min(54, 15 + max(0, done // (2 * 1024 * 1024))))

            download_http_file(url, str(zip_path), progress_callback=on_dl)
        _verify_zip_against_manifest(zip_path, manifest)
        progress(55)
        staging = tmp_dir / "staging"
        status("Перевірка архіву…")
        extracted_members = extract_zip_safe(
            zip_path,
            staging,
            skip_predicate=lambda rel: rel.lower().startswith(("data/", "logs/"))
            or rel.lower().rsplit("/", 1)[-1] == "config.json",
        )
        if not (staging / EXE_NAME).is_file() and not any(
            p.name == EXE_NAME for p in staging.rglob(EXE_NAME)
        ):
            raise RuntimeError("У пакеті немає LocalSearch.exe")
        progress(70)

        status("Зупинка процесів LocalSearch…")
        _kill_app_processes(str(root))
        progress(75)
        root.mkdir(parents=True, exist_ok=True)
        for rel in extracted_members:
            src = staging / rel
            dest = root / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest)
        progress(80)

        version = str(manifest.get("version") or "1.0.0")
        from app.install.layout import prepare_client_config
        from app.install.ownership import write_install_marker, write_inventory

        prepare_client_config(version, str(root))
        write_inventory(root, extracted_members)
        write_install_marker(root, version=version)
        target_dir = str(root)

        exe_path = os.path.join(target_dir, EXE_NAME)
        progress(90)

        # NTFS helper stays as the user left it. Enable/run only from Settings.
        started = False
        if start_app and os.path.isfile(exe_path):
            status("Запуск LocalSearch…")
            proc = _popen_gui([exe_path], cwd=target_dir)
            started = proc is not None and getattr(proc, "poll", lambda: None)() is None
        agent = os.path.join(target_dir, AGENT_EXE)
        if start_agent and os.path.isfile(agent):
            status("Запуск фонового агента…")
            _popen_gui([agent], cwd=target_dir)

        # Shortcuts and install record only after a confirmed process start.
        shortcut_path = None
        if started or not start_app:
            if add_desktop_shortcut and os.path.isfile(exe_path):
                status("Створення ярлика…")
                shortcut_path = create_desktop_shortcut(exe_path, target_dir)
            save_install_record(target_dir, shortcut_path, version)

        progress(100)
        msg = f"Встановлено у {target_dir} (v{version})"
        status(msg)
        return True, msg
    except Exception as exc:  # noqa: BLE001
        msg = f"Помилка встановлення: {exc}"
        status(msg)
        return False, msg
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _clear_autostart_if_ours(install_dir: str) -> str | None:
    """Remove the Run value only when it points at this install. Returns an error string."""
    if sys.platform != "win32":
        return None
    try:
        import winreg

        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Run",
            0,
            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE,
        )
    except OSError:
        return None
    try:
        try:
            current, _ = winreg.QueryValueEx(key, "LocalSearchAgent")
        except (FileNotFoundError, AttributeError, TypeError, OSError):
            return None
        if os.path.normcase(install_dir) not in os.path.normcase(str(current)):
            return None
        winreg.DeleteValue(key, "LocalSearchAgent")
        return None
    except OSError as exc:
        return f"Не вдалося змінити автозапуск: {exc}"
    finally:
        try:
            winreg.CloseKey(key)
        except Exception:  # noqa: BLE001
            pass


def uninstall(
    *,
    wipe_data: bool = False,
    install_dir: str | None = None,
    confirm: bool = True,
    on_status: StatusCb | None = None,
    on_progress: ProgressCb | None = None,
) -> tuple[bool, str]:
    """Remove owned LocalSearch files. Foreign files in the folder stay put."""
    from app.install.layout import profile_dir
    from app.install.ownership import (
        InstallTargetError,
        delete_planned,
        removal_plan,
        validate_product_dir,
    )

    status = on_status or _noop_status
    progress = on_progress or _noop_progress

    record = load_install_record()
    shortcut: str | None = None
    if install_dir:
        target = os.path.abspath(os.path.expandvars(install_dir))
        if record and os.path.abspath(record.get("install_dir", "")) == target:
            shortcut = record.get("desktop_shortcut")
    elif record:
        target = record.get("install_dir", "")
        shortcut = record.get("desktop_shortcut")
    else:
        msg = "Запис про встановлення не знайдено. Вкажіть шлях до папки."
        status(msg)
        return False, msg

    try:
        root = validate_product_dir(target)
    except InstallTargetError as exc:
        status(str(exc))
        return False, str(exc)

    if confirm:
        pass

    status(f"Видалення з {root}…")
    progress(10)
    _kill_app_processes(str(root))
    progress(25)

    errors: list[str] = []
    autostart_error = _clear_autostart_if_ours(str(root))
    if autostart_error:
        errors.append(autostart_error)

    if shortcut and os.path.basename(shortcut).lower() == SHORTCUT_NAME.lower():
        if os.path.isfile(shortcut):
            try:
                os.remove(shortcut)
            except OSError as exc:
                errors.append(f"Ярлик не видалено: {exc}")
    progress(40)

    profile = None
    database_path = None
    try:
        profile = profile_dir()
        cfg_path = profile / "config.json"
        if cfg_path.is_file():
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                database_path = cfg.get("database_path")
    except (OSError, json.JSONDecodeError):
        profile = None

    planned, notes = removal_plan(
        root,
        wipe_data=wipe_data,
        profile=profile,
        database_path=str(database_path) if database_path else None,
    )
    errors.extend(delete_planned(planned))
    progress(80)

    if record and os.path.abspath(record.get("install_dir", "")) == str(root):
        try:
            os.remove(install_record_path())
        except OSError as exc:
            errors.append(f"Запис встановлення не видалено: {exc}")

    progress(100)
    detail = " ".join(notes)
    if errors:
        msg = "Видалення не завершено повністю:\n" + "\n".join(errors)
        if detail:
            msg = f"{msg}\n{detail}"
        status(msg)
        return False, msg
    msg = "Видалення завершено."
    if detail:
        msg = f"{msg} {detail}"
    status(msg)
    return True, msg


# ---------------------------------------------------------------------------
# GUI (tkinter)
# ---------------------------------------------------------------------------

ACCENT = "#2563eb"
ACCENT_HOVER = "#1d4ed8"
BG = "#f8fafc"
FG = "#0f172a"
MUTED = "#64748b"
CARD = "#ffffff"
BORDER = "#e2e8f0"


INSTALL_STEPS = (
    "Підготовка",
    "Завантаження",
    "Розпакування",
    "Налаштування",
    "Запуск",
)


def _step_index_for_progress(pct: int) -> int:
    if pct < 10:
        return 0
    if pct < 55:
        return 1
    if pct < 80:
        return 2
    if pct < 95:
        return 3
    return 4


def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    root = tk.Tk()
    root.title(f"{APP_NAME} — Встановлення")
    root.geometry("520x640")
    root.minsize(480, 600)
    root.configure(bg=BG)
    root.resizable(False, False)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass
    style.configure("TFrame", background=BG)
    style.configure("Card.TFrame", background=CARD)
    style.configure("TLabel", background=BG, foreground=FG, font=("Segoe UI", 10))
    style.configure("Title.TLabel", background=BG, foreground=FG, font=("Segoe UI Semibold", 18))
    style.configure("Sub.TLabel", background=BG, foreground=MUTED, font=("Segoe UI", 10))
    style.configure(
        "Blue.Horizontal.TProgressbar",
        troughcolor=BORDER,
        background=ACCENT,
        thickness=16,
    )

    container = ttk.Frame(root, style="TFrame", padding=24)
    container.pack(fill="both", expand=True)

    frames: dict[str, ttk.Frame] = {}
    busy = {"v": False}
    last_install_dir = {"v": default_install_dir()}

    def show(name: str) -> None:
        for fr in frames.values():
            fr.pack_forget()
        frames[name].pack(fill="both", expand=True)

    def set_busy(flag: bool) -> None:
        busy["v"] = flag

    def mk_primary(parent: tk.Misc, text: str, cmd: Any) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=ACCENT,
            fg="#ffffff",
            activebackground=ACCENT_HOVER,
            activeforeground="#ffffff",
            relief="flat",
            bd=0,
            font=("Segoe UI Semibold", 11),
            cursor="hand2",
            padx=16,
            pady=12,
        )
        btn.pack(fill="x", pady=(0, 10))
        return btn

    def mk_secondary(parent: tk.Misc, text: str, cmd: Any) -> tk.Button:
        btn = tk.Button(
            parent,
            text=text,
            command=cmd,
            bg=CARD,
            fg=FG,
            activebackground=BORDER,
            activeforeground=FG,
            relief="solid",
            bd=1,
            highlightthickness=0,
            font=("Segoe UI", 10),
            cursor="hand2",
            padx=16,
            pady=10,
        )
        btn.pack(fill="x", pady=(0, 10))
        return btn

    # ----- Home (головне меню) -----
    home = ttk.Frame(container, style="TFrame")
    frames["home"] = home
    ttk.Label(home, text=APP_NAME, style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        home,
        text="Один файл — повне встановлення на цей ПК",
        style="Sub.TLabel",
    ).pack(anchor="w", pady=(4, 8))

    menu_card = tk.Frame(home, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    menu_card.pack(fill="x", pady=(12, 16))
    menu_inner = tk.Frame(menu_card, bg=CARD, padx=14, pady=12)
    menu_inner.pack(fill="x")
    for line in (
        "1. Натисніть «Встановити / оновити»",
        "2. За потреби змініть папку й параметри",
        "3. Дочекайтесь завантаження й розпакування",
        "4. Програма запуститься автоматично",
    ):
        tk.Label(
            menu_inner,
            text=line,
            bg=CARD,
            fg=FG,
            font=("Segoe UI", 10),
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=2)

    mk_primary(home, "Встановити / оновити", lambda: show("install"))
    mk_secondary(home, "Видалити програму", lambda: show("uninstall"))
    mk_secondary(home, "Вихід", root.destroy)

    # ----- Install -----
    install_fr = ttk.Frame(container, style="TFrame")
    frames["install"] = install_fr
    ttk.Label(install_fr, text="Встановлення", style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        install_fr,
        text="Крок 1 з 2 — папка та параметри",
        style="Sub.TLabel",
    ).pack(anchor="w", pady=(4, 12))

    path_card = tk.Frame(install_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    path_card.pack(fill="x", pady=(0, 10))
    path_inner = tk.Frame(path_card, bg=CARD, padx=12, pady=12)
    path_inner.pack(fill="x")
    tk.Label(path_inner, text="Папка встановлення", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(
        anchor="w"
    )
    path_row = tk.Frame(path_inner, bg=CARD)
    path_row.pack(fill="x", pady=(6, 0))
    path_var = tk.StringVar(value=default_install_dir())
    tk.Entry(
        path_row,
        textvariable=path_var,
        font=("Segoe UI", 10),
        relief="solid",
        bd=1,
        highlightthickness=0,
    ).pack(side="left", fill="x", expand=True, ipady=6)

    def browse_path() -> None:
        chosen = filedialog.askdirectory(initialdir=path_var.get() or default_install_dir())
        if chosen:
            path_var.set(chosen)

    tk.Button(
        path_row,
        text="Огляд…",
        command=browse_path,
        bg=BORDER,
        fg=FG,
        relief="flat",
        font=("Segoe UI", 9),
        cursor="hand2",
        padx=10,
        pady=6,
    ).pack(side="left", padx=(8, 0))

    opts = tk.Frame(install_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    opts.pack(fill="x", pady=(0, 10))
    opts_inner = tk.Frame(opts, bg=CARD, padx=12, pady=10)
    opts_inner.pack(fill="x")
    shortcut_var = tk.BooleanVar(value=True)
    agent_var = tk.BooleanVar(value=True)
    tk.Checkbutton(
        opts_inner,
        text="Ярлик на робочому столі",
        variable=shortcut_var,
        bg=CARD,
        fg=FG,
        activebackground=CARD,
        font=("Segoe UI", 10),
        anchor="w",
    ).pack(fill="x")
    tk.Checkbutton(
        opts_inner,
        text="Запустити фоновий агент (трей + гаряча клавіша)",
        variable=agent_var,
        bg=CARD,
        fg=FG,
        activebackground=CARD,
        font=("Segoe UI", 10),
        anchor="w",
    ).pack(fill="x", pady=(4, 0))

    steps_card = tk.Frame(install_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    steps_card.pack(fill="x", pady=(0, 8))
    steps_inner = tk.Frame(steps_card, bg=CARD, padx=12, pady=10)
    steps_inner.pack(fill="x")
    tk.Label(
        steps_inner,
        text="Процес встановлення",
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 9),
        anchor="w",
    ).pack(fill="x", pady=(0, 6))
    step_labels: list[tk.Label] = []
    for i, title in enumerate(INSTALL_STEPS, start=1):
        lbl = tk.Label(
            steps_inner,
            text=f"○  {i}. {title}",
            bg=CARD,
            fg=MUTED,
            font=("Segoe UI", 10),
            anchor="w",
        )
        lbl.pack(fill="x", pady=1)
        step_labels.append(lbl)

    def paint_steps(active: int) -> None:
        for i, lbl in enumerate(step_labels):
            title = INSTALL_STEPS[i]
            if i < active:
                lbl.configure(text=f"●  {i + 1}. {title}", fg="#15803d", font=("Segoe UI", 10))
            elif i == active:
                lbl.configure(
                    text=f"●  {i + 1}. {title}",
                    fg=ACCENT,
                    font=("Segoe UI Semibold", 10),
                )
            else:
                lbl.configure(text=f"○  {i + 1}. {title}", fg=MUTED, font=("Segoe UI", 10))

    progress_card = tk.Frame(
        install_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1
    )
    progress_card.pack(fill="x", pady=(0, 8))
    progress_inner = tk.Frame(progress_card, bg=CARD, padx=12, pady=12)
    progress_inner.pack(fill="x")

    pct_row = tk.Frame(progress_inner, bg=CARD)
    pct_row.pack(fill="x")
    install_pct = tk.StringVar(value="0%")
    install_time = tk.StringVar(value="Час: —")
    tk.Label(
        pct_row,
        textvariable=install_pct,
        bg=CARD,
        fg=FG,
        font=("Segoe UI Semibold", 14),
        anchor="w",
    ).pack(side="left")
    tk.Label(
        pct_row,
        textvariable=install_time,
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 10),
        anchor="e",
    ).pack(side="right")

    install_prog = ttk.Progressbar(
        progress_inner,
        style="Blue.Horizontal.TProgressbar",
        mode="determinate",
        maximum=100,
    )
    install_prog.pack(fill="x", pady=(8, 6))

    install_status = tk.StringVar(value="Натисніть «Встановити», щоб почати.")
    tk.Label(
        progress_inner,
        textvariable=install_status,
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 9),
        wraplength=440,
        justify="left",
        anchor="w",
    ).pack(fill="x")

    install_btns = tk.Frame(install_fr, bg=BG)
    install_btns.pack(fill="x", side="bottom")

    install_timer: dict[str, Any] = {"start": 0.0, "job": None, "pct": 0}

    def _refresh_install_clock() -> None:
        if not busy["v"] or not install_timer["start"]:
            return
        elapsed = time.monotonic() - float(install_timer["start"])
        pct = int(install_timer["pct"])
        eta = estimate_remaining(elapsed, pct)
        if eta:
            install_time.set(f"Минуло {format_elapsed(elapsed)} · залишилось ≈ {eta}")
        else:
            install_time.set(f"Минуло {format_elapsed(elapsed)}")
        install_timer["job"] = root.after(250, _refresh_install_clock)

    def _stop_install_clock(*, final: bool = False) -> None:
        job = install_timer.get("job")
        if job is not None:
            try:
                root.after_cancel(job)
            except Exception:
                pass
            install_timer["job"] = None
        if final and install_timer["start"]:
            elapsed = time.monotonic() - float(install_timer["start"])
            install_time.set(f"Завершено за {format_elapsed(elapsed)}")

    def ui_status(msg: str) -> None:
        root.after(0, lambda: install_status.set(msg))

    def ui_progress(pct: int) -> None:
        clamped = max(0, min(100, pct))

        def apply() -> None:
            install_timer["pct"] = clamped
            install_prog.configure(value=clamped)
            install_pct.set(f"{clamped}%")
            paint_steps(_step_index_for_progress(clamped))

        root.after(0, apply)

    def on_install_done(ok: bool, message: str, target: str) -> None:
        set_busy(False)
        _stop_install_clock(final=True)
        install_btn.configure(state="normal")
        back_btn.configure(state="normal")
        if ok:
            paint_steps(len(INSTALL_STEPS))
            install_pct.set("100%")
            install_prog.configure(value=100)
            last_install_dir["v"] = target
            messagebox.showinfo(
                APP_NAME,
                f"{message}\n\nГотово. Можна користуватись пошуком.",
            )
            show("home")
        else:
            paint_steps(0)
            messagebox.showerror(APP_NAME, message)

    def do_install() -> None:
        if busy["v"]:
            return
        target = path_var.get().strip().strip('"')
        if not target:
            messagebox.showwarning(APP_NAME, "Вкажіть папку встановлення.")
            return
        target = os.path.abspath(os.path.expandvars(target))
        set_busy(True)
        install_btn.configure(state="disabled")
        back_btn.configure(state="disabled")
        install_prog.configure(value=0)
        install_pct.set("0%")
        paint_steps(0)
        install_status.set("Початок…")
        install_timer["start"] = time.monotonic()
        install_timer["pct"] = 0
        install_time.set("Минуло 0:00")
        _refresh_install_clock()

        def worker() -> None:
            ok, msg = download_and_install(
                target,
                add_desktop_shortcut=bool(shortcut_var.get()),
                start_app=True,
                start_agent=bool(agent_var.get()),
                on_status=ui_status,
                on_progress=ui_progress,
            )
            root.after(0, lambda: on_install_done(ok, msg, target))

        threading.Thread(target=worker, daemon=True).start()

    back_btn = tk.Button(
        install_btns,
        text="Назад до меню",
        command=lambda: show("home") if not busy["v"] else None,
        bg=CARD,
        fg=FG,
        relief="solid",
        bd=1,
        font=("Segoe UI", 10),
        cursor="hand2",
        padx=14,
        pady=8,
    )
    back_btn.pack(side="left")
    install_btn = tk.Button(
        install_btns,
        text="Встановити",
        command=do_install,
        bg=ACCENT,
        fg="#ffffff",
        activebackground=ACCENT_HOVER,
        activeforeground="#ffffff",
        relief="flat",
        font=("Segoe UI Semibold", 10),
        cursor="hand2",
        padx=18,
        pady=8,
    )
    install_btn.pack(side="right")

    # ----- Uninstall -----
    un_fr = ttk.Frame(container, style="TFrame")
    frames["uninstall"] = un_fr
    ttk.Label(un_fr, text="Видалення", style="Title.TLabel").pack(anchor="w")
    ttk.Label(
        un_fr,
        text="Видалити встановлені файли LocalSearch",
        style="Sub.TLabel",
    ).pack(anchor="w", pady=(4, 16))

    un_card = tk.Frame(un_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    un_card.pack(fill="x", pady=(0, 12))
    un_inner = tk.Frame(un_card, bg=CARD, padx=12, pady=12)
    un_inner.pack(fill="x")
    tk.Label(un_inner, text="Папка встановлення", bg=CARD, fg=MUTED, font=("Segoe UI", 9)).pack(
        anchor="w"
    )
    un_path_row = tk.Frame(un_inner, bg=CARD)
    un_path_row.pack(fill="x", pady=(6, 0))
    record = load_install_record()
    initial_un = (
        (record.get("install_dir") if record else None)
        or last_install_dir["v"]
        or default_install_dir()
    )
    un_path_var = tk.StringVar(value=str(initial_un))
    tk.Entry(
        un_path_row,
        textvariable=un_path_var,
        font=("Segoe UI", 10),
        relief="solid",
        bd=1,
    ).pack(side="left", fill="x", expand=True, ipady=6)

    def browse_un() -> None:
        chosen = filedialog.askdirectory(initialdir=un_path_var.get() or default_install_dir())
        if chosen:
            un_path_var.set(chosen)

    tk.Button(
        un_path_row,
        text="Огляд…",
        command=browse_un,
        bg=BORDER,
        fg=FG,
        relief="flat",
        font=("Segoe UI", 9),
        cursor="hand2",
        padx=10,
        pady=6,
    ).pack(side="left", padx=(8, 0))

    wipe_var = tk.BooleanVar(value=False)
    wipe_frame = tk.Frame(un_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
    wipe_frame.pack(fill="x", pady=(0, 12))
    wipe_inner = tk.Frame(wipe_frame, bg=CARD, padx=12, pady=10)
    wipe_inner.pack(fill="x")
    tk.Checkbutton(
        wipe_inner,
        text="Також видалити індекс і налаштування (data/, config.json)",
        variable=wipe_var,
        bg=CARD,
        fg=FG,
        activebackground=CARD,
        font=("Segoe UI", 10),
        anchor="w",
    ).pack(fill="x")

    un_progress_card = tk.Frame(
        un_fr, bg=CARD, highlightbackground=BORDER, highlightthickness=1
    )
    un_progress_card.pack(fill="x", pady=(0, 8))
    un_progress_inner = tk.Frame(un_progress_card, bg=CARD, padx=12, pady=12)
    un_progress_inner.pack(fill="x")
    un_pct_row = tk.Frame(un_progress_inner, bg=CARD)
    un_pct_row.pack(fill="x")
    un_pct = tk.StringVar(value="0%")
    un_time = tk.StringVar(value="Час: —")
    tk.Label(
        un_pct_row,
        textvariable=un_pct,
        bg=CARD,
        fg=FG,
        font=("Segoe UI Semibold", 14),
        anchor="w",
    ).pack(side="left")
    tk.Label(
        un_pct_row,
        textvariable=un_time,
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 10),
        anchor="e",
    ).pack(side="right")
    un_status = tk.StringVar(value="")
    un_prog = ttk.Progressbar(
        un_progress_inner,
        style="Blue.Horizontal.TProgressbar",
        mode="determinate",
        maximum=100,
    )
    un_prog.pack(fill="x", pady=(8, 6))
    tk.Label(
        un_progress_inner,
        textvariable=un_status,
        bg=CARD,
        fg=MUTED,
        font=("Segoe UI", 9),
        wraplength=440,
        justify="left",
        anchor="w",
    ).pack(fill="x")

    un_btns = tk.Frame(un_fr, bg=BG)
    un_btns.pack(fill="x", side="bottom")

    un_timer: dict[str, Any] = {"start": 0.0, "job": None, "pct": 0}

    def _refresh_un_clock() -> None:
        if not busy["v"] or not un_timer["start"]:
            return
        elapsed = time.monotonic() - float(un_timer["start"])
        eta = estimate_remaining(elapsed, int(un_timer["pct"]))
        if eta:
            un_time.set(f"Минуло {format_elapsed(elapsed)} · залишилось ≈ {eta}")
        else:
            un_time.set(f"Минуло {format_elapsed(elapsed)}")
        un_timer["job"] = root.after(250, _refresh_un_clock)

    def _stop_un_clock(*, final: bool = False) -> None:
        job = un_timer.get("job")
        if job is not None:
            try:
                root.after_cancel(job)
            except Exception:
                pass
            un_timer["job"] = None
        if final and un_timer["start"]:
            elapsed = time.monotonic() - float(un_timer["start"])
            un_time.set(f"Завершено за {format_elapsed(elapsed)}")

    def un_ui_status(msg: str) -> None:
        root.after(0, lambda: un_status.set(msg))

    def un_ui_progress(pct: int) -> None:
        clamped = max(0, min(100, pct))

        def apply() -> None:
            un_timer["pct"] = clamped
            un_prog.configure(value=clamped)
            un_pct.set(f"{clamped}%")

        root.after(0, apply)

    def on_un_done(ok: bool, message: str) -> None:
        set_busy(False)
        _stop_un_clock(final=True)
        un_btn.configure(state="normal")
        un_back.configure(state="normal")
        if ok:
            un_pct.set("100%")
            un_prog.configure(value=100)
            messagebox.showinfo(APP_NAME, message)
            show("home")
        else:
            messagebox.showerror(APP_NAME, message)

    def do_uninstall() -> None:
        if busy["v"]:
            return
        target = un_path_var.get().strip().strip('"')
        if not target:
            messagebox.showwarning(APP_NAME, "Вкажіть папку встановлення.")
            return
        target = os.path.abspath(os.path.expandvars(target))
        wipe = bool(wipe_var.get())
        detail = (
            "Буде повністю видалено програму разом із даними."
            if wipe
            else "Буде видалено програму; індекс і налаштування залишаться."
        )
        if not messagebox.askyesno(APP_NAME, f"{detail}\n\nПідтвердити видалення?"):
            return
        set_busy(True)
        un_btn.configure(state="disabled")
        un_back.configure(state="disabled")
        un_prog.configure(value=0)
        un_pct.set("0%")
        un_status.set("Початок…")
        un_timer["start"] = time.monotonic()
        un_timer["pct"] = 0
        un_time.set("Минуло 0:00")
        _refresh_un_clock()

        def worker() -> None:
            ok, msg = uninstall(
                wipe_data=wipe,
                install_dir=target,
                confirm=False,
                on_status=un_ui_status,
                on_progress=un_ui_progress,
            )
            root.after(0, lambda: on_un_done(ok, msg))

        threading.Thread(target=worker, daemon=True).start()

    un_back = tk.Button(
        un_btns,
        text="Назад до меню",
        command=lambda: show("home") if not busy["v"] else None,
        bg=CARD,
        fg=FG,
        relief="solid",
        bd=1,
        font=("Segoe UI", 10),
        cursor="hand2",
        padx=14,
        pady=8,
    )
    un_back.pack(side="left")
    un_btn = tk.Button(
        un_btns,
        text="Видалити",
        command=do_uninstall,
        bg="#dc2626",
        fg="#ffffff",
        activebackground="#b91c1c",
        activeforeground="#ffffff",
        relief="flat",
        font=("Segoe UI Semibold", 10),
        cursor="hand2",
        padx=18,
        pady=8,
    )
    un_btn.pack(side="right")

    show("home")
    root.mainloop()
    return 0


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    if not args:
        try:
            return run_gui()
        except Exception as exc:  # noqa: BLE001
            # Fallback message if tkinter missing
            sys.stderr.write(f"GUI unavailable: {exc}\n")
            sys.stderr.write("Usage: LocalSearch_Installer.exe [install|uninstall] [path]\n")
            return 1

    def cli_status(msg: str) -> None:
        print(msg)

    cmd = args[0].lower()
    if cmd in ("install", "--install"):
        target = default_install_dir()
        if len(args) > 1:
            target = os.path.abspath(args[1])
        ok, msg = download_and_install(
            target,
            add_desktop_shortcut=True,
            start_app=True,
            start_agent=False,
            on_status=cli_status,
        )
        if not ok:
            print(f"[!] {msg}")
        return 0 if ok else 1
    if cmd in ("uninstall", "--uninstall"):
        wipe = "--wipe-data" in args
        path_arg = next(
            (a for a in args[1:] if not a.startswith("-")),
            None,
        )
        ok, msg = uninstall(
            wipe_data=wipe,
            install_dir=path_arg,
            confirm=False,
            on_status=cli_status,
        )
        if not ok:
            print(f"[!] {msg}")
        return 0 if ok else 1
    print("Usage: LocalSearch_Installer.exe [install|uninstall] [path]")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
