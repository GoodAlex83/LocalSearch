"""Build update.zip + version.json; publish to GitHub Releases (default) or optional R2."""

from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE_DIR = ROOT / "dist" / "LocalSearch"
ZIP_NAME = ROOT / "update.zip"
JSON_NAME = ROOT / "version.json"
INSTALLER_NAME = "LocalSearch_Installer.exe"
INIT_PY = ROOT / "app" / "__init__.py"
GH_EXE = Path(os.environ.get("GH_EXE", r"C:\Program Files\GitHub CLI\gh.exe"))

CLIENT_ZIP_EXCLUDE_NAMES = frozenset(
    {
        ".env",
        ".env.local",
        "r2_updates.json",
        "credentials.json",
        "secrets.json",
        "config.json",  # keep client config intact on update
    }
)
CLIENT_ZIP_EXCLUDE_DIR_NAMES = frozenset(
    {"keys", "data", "logs", ".git", ".cursor", "update_"}
)
CLIENT_ZIP_SECRET_MARKERS = (
    "BEGIN OPENSSH PRIVATE KEY",
    "secret_access_key",
    "R2_SECRET_ACCESS_KEY",
)


def _is_excluded_from_client_zip(arcname: str) -> bool:
    parts = arcname.replace("\\", "/").split("/")
    name = parts[-1] if parts else arcname
    lower = name.lower()
    if lower in CLIENT_ZIP_EXCLUDE_NAMES or lower.startswith(".env"):
        return True
    if any(part.lower() in CLIENT_ZIP_EXCLUDE_DIR_NAMES for part in parts):
        return True
    if lower.endswith((".db", ".db-wal", ".db-shm")):
        return True
    if any(part.lower().startswith("update_") for part in parts):
        return True
    return False


def get_next_version(override: str | None = None) -> str:
    if override:
        return override
    current = "1.0.0"
    if JSON_NAME.is_file():
        try:
            data = json.loads(JSON_NAME.read_text(encoding="utf-8"))
            current = str(data.get("version") or current)
        except (OSError, json.JSONDecodeError):
            pass
    elif INIT_PY.is_file():
        m = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', INIT_PY.read_text(encoding="utf-8"))
        if m:
            current = m.group(1)
    major, minor, patch = (int(x) for x in current.split(".")[:3])
    if patch >= 9:
        minor += 1
        patch = 0
    else:
        patch += 1
    return f"{major}.{minor}.{patch}"


def sync_init_version(version: str) -> None:
    text = INIT_PY.read_text(encoding="utf-8")
    new_text, n = re.subn(
        r'__version__\s*=\s*["\'][^"\']+["\']',
        f'__version__ = "{version}"',
        text,
        count=1,
    )
    if n:
        INIT_PY.write_text(new_text, encoding="utf-8")
        print(f"[*] Synced app/__init__.py → {version}")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def assert_no_secrets(zip_path: Path) -> None:
    violations: list[str] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            arc = info.filename.replace("\\", "/")
            if _is_excluded_from_client_zip(arc):
                violations.append(f"excluded-path:{arc}")
                continue
            if info.file_size <= 512_000 and arc.lower().endswith(
                (".json", ".txt", ".env", ".pem", ".key")
            ):
                try:
                    text = zf.read(info).decode("utf-8", "ignore").upper()
                except Exception:
                    continue
                for marker in CLIENT_ZIP_SECRET_MARKERS:
                    if marker.upper() in text:
                        violations.append(f"marker:{marker} in {arc}")
                        break
    if violations:
        raise RuntimeError(
            "ABORT: secrets in update.zip:\n  - " + "\n  - ".join(violations[:20])
        )


def build_zip() -> None:
    if not SOURCE_DIR.is_dir():
        raise SystemExit(f"Missing {SOURCE_DIR} — run build.bat first")
    print(f"[*] Packing {SOURCE_DIR} → {ZIP_NAME}")
    excluded: list[str] = []
    with zipfile.ZipFile(ZIP_NAME, "w", zipfile.ZIP_DEFLATED) as zipf:
        for root, dirs, files in os.walk(SOURCE_DIR):
            dirs[:] = [
                d
                for d in dirs
                if d.lower() not in CLIENT_ZIP_EXCLUDE_DIR_NAMES
                and not d.lower().startswith("update_")
            ]
            for name in files:
                path = Path(root) / name
                arc = str(path.relative_to(SOURCE_DIR)).replace("\\", "/")
                if _is_excluded_from_client_zip(arc):
                    excluded.append(arc)
                    continue
                zipf.write(path, arc)
    if excluded:
        print(f"[*] Excluded {len(excluded)} paths from zip")


def write_manifest(version: str, notes: str, checksum: str, installer_sha: str | None) -> dict:
    from app.update.update_channel import (
        INSTALLER_OBJECT_NAME,
        fetch_json_url,
        resolve_github_repo,
        resolve_update_base_url,
    )

    history: list[dict] = []
    # Prefer local history; optionally merge from R2 if configured
    if JSON_NAME.is_file():
        try:
            history = list(
                json.loads(JSON_NAME.read_text(encoding="utf-8")).get("history") or []
            )
        except (OSError, json.JSONDecodeError):
            pass
    if not history:
        try:
            base = resolve_update_base_url()
            if base:
                existing = fetch_json_url(f"{base.rstrip('/')}/version.json")
                history = list(existing.get("history") or [])
        except Exception as exc:  # noqa: BLE001
            print(f"[!] Remote history unavailable: {exc}")

    today = _dt.date.today().isoformat()
    history.insert(0, {"version": version, "date": today, "notes": notes})
    manifest = {
        "version": version,
        "checksum": checksum,
        "release_notes": notes,
        "installer": INSTALLER_OBJECT_NAME,
        "github_repo": resolve_github_repo() or "",
        "history": history[:50],
    }
    if installer_sha:
        manifest["installer_sha256"] = installer_sha
    JSON_NAME.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return manifest


def _gh() -> str:
    if GH_EXE.is_file():
        return str(GH_EXE)
    found = shutil.which("gh")
    if found:
        return found
    raise RuntimeError("GitHub CLI (gh) not found. Install: winget install GitHub.cli")


def publish_github_release(version: str, notes: str) -> None:
    gh = _gh()
    tag = f"v{version}"
    # Delete existing tag/release if re-publishing same version
    subprocess.run(
        [gh, "release", "delete", tag, "--yes"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    cmd = [
        gh,
        "release",
        "create",
        tag,
        str(ZIP_NAME),
        str(JSON_NAME),
        "--title",
        f"LocalSearch {version}",
        "--notes",
        notes,
    ]
    installer_path = ROOT / "dist" / INSTALLER_NAME
    if installer_path.is_file():
        cmd.append(str(installer_path))
    print(f"[*] Creating GitHub release {tag} …")
    proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(
            f"gh release create failed:\n{proc.stderr or proc.stdout}"
        )
    print(proc.stdout.strip() or f"[OK] GitHub release {tag}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalSearch release packager")
    parser.add_argument("--notes", default="Оновлення LocalSearch", help="Release notes")
    parser.add_argument("--set-version", default=None, help="Force version X.Y.Z")
    parser.add_argument(
        "--no-bump",
        action="store_true",
        help="Keep current version from version.json / __init__",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish to GitHub Releases (default when gh is authenticated)",
    )
    parser.add_argument(
        "--publish-r2",
        action="store_true",
        help="Also/only upload to Cloudflare R2 (requires keys/r2_updates.json)",
    )
    parser.add_argument(
        "--skip-publish",
        action="store_true",
        help="Never upload (local artifacts only)",
    )
    args = parser.parse_args(argv)

    if args.no_bump:
        if JSON_NAME.is_file():
            version = json.loads(JSON_NAME.read_text(encoding="utf-8")).get(
                "version", "1.0.0"
            )
        else:
            from app import __version__ as version
    else:
        version = get_next_version(args.set_version)

    print(f"[*] Release version {version}")
    sync_init_version(version)
    build_zip()
    assert_no_secrets(ZIP_NAME)
    checksum = file_sha256(ZIP_NAME)
    print(f"[*] SHA-256: {checksum}")

    installer_path = ROOT / "dist" / INSTALLER_NAME
    installer_sha = file_sha256(installer_path) if installer_path.is_file() else None
    if installer_path.is_file():
        print(f"[*] Found installer {installer_path}")
    else:
        print("[!] Installer not built yet — run build_installer.bat to include it")

    write_manifest(version, args.notes, checksum, installer_sha)
    print(f"[*] Wrote {JSON_NAME}")

    if args.skip_publish:
        print("[*] Local artifacts only (--skip-publish)")
        print(f"    {ZIP_NAME}")
        print(f"    {JSON_NAME}")
        return 0

    # GitHub is the primary publish path
    do_github = args.publish
    if not do_github and not args.publish_r2:
        # Auto GitHub when gh works
        try:
            gh = _gh()
            probe = subprocess.run(
                [gh, "auth", "status"],
                capture_output=True,
                text=True,
            )
            do_github = probe.returncode == 0
        except Exception:
            do_github = False

    if do_github or args.publish:
        try:
            publish_github_release(version, args.notes)
        except Exception as exc:  # noqa: BLE001
            print(f"[!] GitHub publish failed: {exc}", file=sys.stderr)
            if not args.publish_r2:
                return 1

    if args.publish_r2:
        from app.update.update_channel import upload_release_to_r2

        try:
            base = upload_release_to_r2(
                version_json_path=str(JSON_NAME),
                update_zip_path=str(ZIP_NAME),
                installer_path=str(installer_path) if installer_path.is_file() else None,
            )
            print(f"[OK] Published to R2: {base}")
            print(f"     {base}/version.json")
            print(f"     {base}/update.zip")
            if installer_path.is_file():
                print(f"     {base}/{INSTALLER_NAME}")
        except Exception as exc:  # noqa: BLE001
            print(f"[!] R2 publish failed: {exc}", file=sys.stderr)
            return 1

    if not do_github and not args.publish and not args.publish_r2:
        print("[*] Local artifacts only (gh not authenticated; use --publish or --publish-r2)")
        print(f"    {ZIP_NAME}")
        print(f"    {JSON_NAME}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
