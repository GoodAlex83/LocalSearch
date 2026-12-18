"""Build update.zip + version.json + signed manifest; publish to GitHub Releases."""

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
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SOURCE_DIR = ROOT / "dist" / "LocalSearch"
PAYLOAD_DIR = ROOT / "dist" / "LocalSearch_payload"
ZIP_NAME = ROOT / "update.zip"
JSON_NAME = ROOT / "version.json"
MANIFEST_NAME = ROOT / "manifest.json"
MANIFEST_SIG_NAME = ROOT / "manifest.sig"
INSTALLER_NAME = "LocalSearch_Installer.exe"


def installer_asset_path() -> Path:
    return ROOT / "dist" / INSTALLER_NAME


INIT_PY = ROOT / "app" / "__init__.py"
GH_EXE = Path(os.environ.get("GH_EXE", r"C:\Program Files\GitHub CLI\gh.exe"))

CLIENT_ZIP_EXCLUDE_NAMES = frozenset(
    {
        ".env",
        ".env.local",
        "r2_updates.json",
        "credentials.json",
        "secrets.json",
        "config.json",
    }
)
CLIENT_ZIP_EXCLUDE_DIR_NAMES = frozenset(
    {"keys", "data", "logs", ".git", ".cursor"}
)
CLIENT_ZIP_SECRET_MARKERS = (
    "BEGIN OPENSSH PRIVATE KEY",
    "secret_access_key",
    "R2_SECRET_ACCESS_KEY",
)

BOOTSTRAP_NAMES = (
    "LocalSearch.exe",
    "LocalSearchAgent.exe",
    "LocalSearchIndexer.exe",
    "Updater.exe",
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
    if any(part.lower().startswith("work_") for part in parts):
        return True
    return False


def requirement_pins(path: Path) -> dict[str, str]:
    pins: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        if "==" not in line:
            raise RuntimeError(f"unpinned requirement in {path.name}: {line}")
        name, version = line.split("==", 1)
        pins[name.strip().lower().replace("_", "-")] = version.strip()
    return pins


def lock_mismatches(requirements: Path, lock: Path) -> list[str]:
    """Direct requirements must be present in the lock at the same version."""
    wanted = requirement_pins(requirements)
    locked = requirement_pins(lock)
    errors: list[str] = []
    for name, version in wanted.items():
        if name not in locked:
            errors.append(f"{name} missing from {lock.name}")
        elif locked[name] != version:
            errors.append(f"{name} {version} != {lock.name} {locked[name]}")
    return errors


def source_version() -> str:
    """Version frozen in app/__init__.py. Packaging must not invent another one."""
    text = INIT_PY.read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', text)
    if not match:
        raise SystemExit("app/__init__.py has no __version__")
    return match.group(1)


def resolve_release_version(*, set_version: str | None, no_bump: bool) -> tuple[str, bool]:
    """Return (version, rewrite_source).

    The version is chosen before PyInstaller. Packaging reads app/__init__.py and
    does not increment it. --set-version is the only path that rewrites the source,
    and it has to happen before compilation.
    """
    del no_bump  # accepted so build.bat --no-bump stays valid; it is the default
    if set_version:
        return set_version.strip(), True
    return source_version(), False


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
    with __import__("zipfile").ZipFile(zip_path, "r") as zf:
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


def inventory_bootstrap(source_dir: Path) -> list[dict]:
    """Four root EXEs plus root _internal. Slot files stay out of this list.

    Paths go into the existing bootstrap_files array. No new signed field.
    """
    files: list[dict] = []
    for name in BOOTSTRAP_NAMES:
        path = source_dir / name
        if path.is_file():
            files.append(
                {
                    "path": name,
                    "size": path.stat().st_size,
                    "sha256": file_sha256(path),
                    "local_path": str(path),
                }
            )
    internal = source_dir / "_internal"
    if internal.is_dir():
        for dirpath, dirnames, filenames in os.walk(internal):
            dirnames[:] = [
                name
                for name in dirnames
                if name.lower() not in CLIENT_ZIP_EXCLUDE_DIR_NAMES
                and name.lower() not in {".updates", "slots"}
            ]
            for name in filenames:
                path = Path(dirpath) / name
                rel = path.relative_to(source_dir).as_posix()
                if _is_excluded_from_client_zip(rel) or "/.updates/" in f"/{rel.lower()}/":
                    continue
                files.append(
                    {
                        "path": rel,
                        "size": path.stat().st_size,
                        "sha256": file_sha256(path),
                        "local_path": str(path),
                    }
                )
    files.sort(key=lambda item: item["path"].casefold())
    return files


def find_payload_dir() -> Path:
    if SOURCE_DIR.is_dir():
        slots = SOURCE_DIR / ".updates" / "slots"
        if slots.is_dir():
            kids = sorted(p for p in slots.iterdir() if p.is_dir())
            if kids:
                return kids[-1]
    if PAYLOAD_DIR.is_dir():
        return PAYLOAD_DIR
    raise SystemExit(f"Missing payload under {SOURCE_DIR} or {PAYLOAD_DIR}")


def inventory_tree(root: Path) -> list[dict]:
    files: list[dict] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d
            for d in dirnames
            if d.lower() not in CLIENT_ZIP_EXCLUDE_DIR_NAMES
            and not d.lower().startswith("update_")
        ]
        for name in filenames:
            path = Path(dirpath) / name
            arc = path.relative_to(root).as_posix()
            if _is_excluded_from_client_zip(arc):
                continue
            files.append(
                {
                    "path": arc,
                    "size": path.stat().st_size,
                    "sha256": file_sha256(path),
                    "local_path": str(path),
                }
            )
    files.sort(key=lambda x: x["path"].casefold())
    return files


def build_zip() -> None:
    if not SOURCE_DIR.is_dir():
        raise SystemExit(f"Missing {SOURCE_DIR} — run build.bat first")
    print(f"[*] Packing {SOURCE_DIR} → {ZIP_NAME}")
    excluded: list[str] = []
    import zipfile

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


def write_legacy_manifest(
    version: str, notes: str, checksum: str, installer_sha: str | None
) -> dict:
    from app.update.update_channel import (
        INSTALLER_OBJECT_NAME,
        fetch_json_url,
        resolve_github_repo,
        resolve_update_base_url,
    )

    history: list[dict] = []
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


def blob_reuse_url(previous: dict | None, local_path: Path, digest: str) -> str | None:
    """Reuse a published blob only when its URL, digest and size all match the local file."""
    if not isinstance(previous, dict):
        return None
    url = str(previous.get("url") or "")
    if not url or url.startswith("empty://"):
        return None
    if str(previous.get("sha256") or "").lower() != digest.lower():
        return None
    try:
        declared = int(previous.get("size"))
    except (TypeError, ValueError):
        return None
    if not local_path.is_file() or local_path.stat().st_size != declared:
        return None
    return url


def git_head() -> str:
    proc = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or "git rev-parse HEAD failed")
    sha = proc.stdout.strip()
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha):
        raise RuntimeError(f"unexpected commit sha: {sha!r}")
    return sha


def github_download_url(repo: str, tag: str, asset_name: str) -> str:
    return f"https://github.com/{repo}/releases/download/{tag}/{asset_name}"


def asset_name_for_hash(digest: str) -> str:
    return f"sha256-{digest}.bin"


# GitHub Releases reject zero-byte assets (HTTP 400 Bad Content-Length).
EMPTY_BLOB_URL = "empty://"


def _gh() -> str:
    if GH_EXE.is_file():
        return str(GH_EXE)
    found = shutil.which("gh")
    if found:
        return found
    raise RuntimeError("GitHub CLI (gh) not found. Install: winget install GitHub.cli")


def _gh_json(args: list[str]) -> dict | list:
    gh = _gh()
    proc = subprocess.run(
        [gh, *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or "gh failed")
    return json.loads(proc.stdout)


def load_previous_signed_manifest(repo: str) -> dict | None:
    try:
        release = _gh_json(["api", f"repos/{repo}/releases/latest"])
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(release, dict):
        return None
    assets = release.get("assets") or []
    url = ""
    for asset in assets:
        if str(asset.get("name") or "").lower() == "manifest.json":
            url = str(asset.get("browser_download_url") or "")
            break
    if not url:
        return None
    req = urllib.request.Request(url, headers={"User-Agent": "LocalSearch-build"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data if isinstance(data, dict) else None


def _list_release_asset_names(repo: str, tag: str) -> set[str]:
    """Return asset names on a release tag, including drafts.

    ``GET /releases/tags/{tag}`` 404s for unpublished drafts, so use
    ``gh release view`` which resolves draft tags by name.
    """
    view = _run_gh(["release", "view", tag, "--repo", repo, "--json", "assets"])
    if view.returncode != 0:
        return set()
    try:
        data = json.loads(view.stdout or "{}")
    except json.JSONDecodeError:
        return set()
    if not isinstance(data, dict):
        return set()
    names: set[str] = set()
    for asset in data.get("assets") or []:
        name = str(asset.get("name") or "")
        if name:
            names.add(name)
    return names


def ensure_payload_assets(
    repo: str,
    version: str,
    needed: dict[str, Path],
    previous: dict | None,
) -> dict[str, str]:
    """Upload missing sha256-*.bin to payload prereleases. Return digest→url."""
    urls: dict[str, str] = {}
    prev_files = []
    if previous:
        prev_files = list(previous.get("files") or []) + list(
            previous.get("bootstrap_files") or []
        )
    prev_by_hash = {
        str(item.get("sha256") or "").lower(): item
        for item in prev_files
        if isinstance(item, dict) and item.get("sha256")
    }

    missing: dict[str, Path] = {}
    for digest, path in needed.items():
        digest_l = digest.lower()
        # Zero-byte files cannot be GitHub release assets.
        if path.is_file() and path.stat().st_size == 0:
            urls[digest] = EMPTY_BLOB_URL
            continue
        old = blob_reuse_url(prev_by_hash.get(digest_l), path, digest_l)
        if old:
            urls[digest] = old
        else:
            missing[digest] = path

    if not missing:
        print(f"[*] Reusing all {len(urls)} content blobs (no new uploads)")
        return urls

    print(f"[*] Uploading up to {len(missing)} new content blobs…")
    items = list(missing.items())
    chunk_size = 500
    group = 1
    for offset in range(0, len(items), chunk_size):
        chunk = items[offset : offset + chunk_size]
        tag = f"payload-v{version}-{group:03d}"
        view = subprocess.run(
            [_gh(), "release", "view", tag, "--repo", repo],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
        )
        if view.returncode != 0:
            proc = subprocess.run(
                [
                    _gh(),
                    "release",
                    "create",
                    tag,
                    "--repo",
                    repo,
                    "--prerelease",
                    "--title",
                    f"Payload {tag}",
                    "--notes",
                    "Internal content-addressed assets for incremental updates. Not a product release.",
                ],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr or proc.stdout)

        existing = _list_release_asset_names(repo, tag)
        staging = ROOT / "build" / "payload_upload"
        staging.mkdir(parents=True, exist_ok=True)
        uploaded = 0
        reused = 0
        for digest, path in chunk:
            name = asset_name_for_hash(digest)
            download = github_download_url(repo, tag, name)
            if name in existing:
                urls[digest] = download
                reused += 1
                continue
            tmp = staging / name
            shutil.copy2(path, tmp)
            # Upload with retries for rate limits
            for attempt in range(6):
                up = subprocess.run(
                    [
                        _gh(),
                        "release",
                        "upload",
                        tag,
                        str(tmp),
                        "--repo",
                        repo,
                        "--clobber",
                    ],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                )
                if up.returncode == 0:
                    break
                err = (up.stderr or up.stdout or "").lower()
                if "rate" in err or "403" in err:
                    time.sleep(2 ** attempt)
                    continue
                raise RuntimeError(up.stderr or up.stdout)
            else:
                raise RuntimeError(f"upload failed after retries: {name}")
            urls[digest] = download
            existing.add(name)
            uploaded += 1
        print(f"[*] Payload {tag}: uploaded {uploaded}, reused {reused}")
        group += 1
    return urls


def write_signed_manifest(
    *,
    version: str,
    notes: str,
    repo: str,
    tag: str,
    payload_files: list[dict],
    bootstrap_files: list[dict],
    zip_sha: str,
    zip_size: int,
    zip_url: str,
    file_urls: dict[str, str],
) -> dict:
    from app.update.manifest import canonical_manifest_bytes, dump_manifest
    from app.update.signature import sign_bytes

    def with_url(entry: dict) -> dict:
        digest = entry["sha256"].lower()
        return {
            "path": entry["path"],
            "size": int(entry["size"]),
            "sha256": digest,
            "url": file_urls[digest],
        }

    manifest = {
        "schema_version": 2,
        "version": version,
        "repository": repo,
        "tag": tag,
        "bootstrap_protocol": 1,
        "release_notes": notes,
        "files": [with_url(e) for e in payload_files],
        "bootstrap_files": [with_url(e) for e in bootstrap_files],
        "full": {
            "url": zip_url,
            "size": zip_size,
            "sha256": zip_sha.lower(),
        },
    }
    sig = sign_bytes(canonical_manifest_bytes(manifest))
    MANIFEST_NAME.write_text(dump_manifest(manifest), encoding="utf-8")
    MANIFEST_SIG_NAME.write_text(sig + "\n", encoding="utf-8")
    print(f"[*] Wrote {MANIFEST_NAME} + {MANIFEST_SIG_NAME}")
    return manifest


def _run_gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_gh(), *args],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )


def _require_gh(args: list[str]) -> subprocess.CompletedProcess[str]:
    proc = _run_gh(args)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr or proc.stdout or f"gh failed: {' '.join(args)}")
    return proc


def publish_github_release(
    version: str,
    notes: str,
    *,
    repo: str,
    target_commit: str,
) -> None:
    """Create a draft, confirm every asset is on that draft, then mark it stable.

    An already published tag is left untouched. A fix ships as a new version.
    """
    if not repo or "/" not in repo:
        raise RuntimeError("explicit GitHub repo owner/name is required")
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", target_commit or ""):
        raise RuntimeError("explicit target commit is required")
    tag = f"v{version}"
    assets = [
        str(ZIP_NAME),
        str(JSON_NAME),
        str(MANIFEST_NAME),
        str(MANIFEST_SIG_NAME),
    ]
    installer_path = installer_asset_path()
    if not installer_path.is_file():
        raise RuntimeError(f"missing {installer_path}")
    assets.append(str(installer_path))
    for asset in assets:
        if not Path(asset).is_file():
            raise RuntimeError(f"missing release asset {asset}")

    view = _run_gh(
        ["release", "view", tag, "--repo", repo, "--json", "isDraft,tagName"]
    )
    if view.returncode == 0:
        info = json.loads(view.stdout or "{}")
        if not info.get("isDraft"):
            raise RuntimeError(
                f"Release {tag} is already published. Ship a new version instead of replacing it."
            )
        for asset in assets:
            _require_gh(
                ["release", "upload", tag, asset, "--repo", repo, "--clobber"]
            )
    else:
        print(f"[*] Creating draft GitHub release {tag} at {target_commit} …")
        _require_gh(
            [
                "release",
                "create",
                tag,
                *assets,
                "--repo",
                repo,
                "--target",
                target_commit,
                "--title",
                f"LocalSearch {version}",
                "--notes",
                notes,
                "--draft",
            ]
        )

    remote = _list_release_asset_names(repo, tag)
    missing = [Path(asset).name for asset in assets if Path(asset).name not in remote]
    if missing:
        raise RuntimeError(
            f"draft {tag} is missing assets, left unpublished: {', '.join(missing)}"
        )
    _require_gh(["release", "edit", tag, "--repo", repo, "--draft=false"])
    print(f"[OK] Published GitHub release {tag}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="LocalSearch release packager")
    parser.add_argument("--notes", default="Оновлення LocalSearch", help="Release notes")
    parser.add_argument("--set-version", default=None, help="Force version X.Y.Z")
    parser.add_argument(
        "--no-bump",
        action="store_true",
        help="Read app/__init__.py and do not change it. This is the default.",
    )
    parser.add_argument(
        "--publish",
        action="store_true",
        help="Publish to GitHub Releases. Never implied by a logged-in gh.",
    )
    parser.add_argument(
        "--publish-r2",
        action="store_true",
        help="Ignored. Cloudflare R2 is no longer an update channel.",
    )
    parser.add_argument(
        "--skip-publish",
        action="store_true",
        help="Never upload (local artifacts only)",
    )
    args = parser.parse_args(argv)

    mismatches = lock_mismatches(ROOT / "requirements.txt", ROOT / "requirements.lock.txt")
    if mismatches:
        print("[!] requirements.lock.txt does not match requirements.txt:", file=sys.stderr)
        for item in mismatches:
            print(f"    {item}", file=sys.stderr)
        return 1

    version, rewrite_source = resolve_release_version(
        set_version=args.set_version,
        no_bump=args.no_bump,
    )
    print(f"[*] Release version {version}")
    if rewrite_source:
        print("[!] --set-version rewrites app/__init__.py. Compile only after this step.")
        sync_init_version(version)

    from app.update.update_channel import resolve_github_repo

    repo = resolve_github_repo() or "GoodAlex83/LocalSearch"
    tag = f"v{version}"

    payload_root = find_payload_dir()
    print(f"[*] Payload inventory from {payload_root}")
    payload_files = inventory_tree(payload_root)
    print(f"[*] Payload files: {len(payload_files)}")

    bootstrap_files = inventory_bootstrap(SOURCE_DIR)

    build_zip()
    assert_no_secrets(ZIP_NAME)
    checksum = file_sha256(ZIP_NAME)
    zip_size = ZIP_NAME.stat().st_size
    print(f"[*] SHA-256: {checksum} ({zip_size} bytes)")

    installer_path = installer_asset_path()
    installer_sha = file_sha256(installer_path) if installer_path.is_file() else None
    if installer_path.is_file():
        print(f"[*] Found installer {installer_path}")
    else:
        print("[!] Installer not built yet — run build_installer.bat to include it")

    write_legacy_manifest(version, args.notes, checksum, installer_sha)
    print(f"[*] Wrote {JSON_NAME}")

    # Local signed manifest with provisional GitHub URLs (valid after publish)
    needed: dict[str, Path] = {}
    for entry in payload_files + bootstrap_files:
        needed[entry["sha256"].lower()] = Path(entry["local_path"])

    # Placeholder URLs for local artifact; replaced during publish
    provisional_urls = {
        digest: github_download_url(repo, f"payload-v{version}-001", asset_name_for_hash(digest))
        for digest in needed
    }
    zip_url = github_download_url(repo, tag, "update.zip")
    try:
        write_signed_manifest(
            version=version,
            notes=args.notes,
            repo=repo,
            tag=tag,
            payload_files=payload_files,
            bootstrap_files=bootstrap_files,
            zip_sha=checksum,
            zip_size=zip_size,
            zip_url=zip_url,
            file_urls=provisional_urls,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[!] Signed manifest failed: {exc}", file=sys.stderr)
        print("    Set LOCALSEARCH_UPDATE_SIGNING_KEY or keys/update_signing.pem", file=sys.stderr)
        for stale in (MANIFEST_NAME, MANIFEST_SIG_NAME):
            try:
                stale.unlink()
            except OSError:
                pass
        return 1

    if args.skip_publish:
        print("[*] Local artifacts only (--skip-publish)")
        print(f"    {ZIP_NAME}")
        print(f"    {JSON_NAME}")
        print(f"    {MANIFEST_NAME}")
        print(f"    {MANIFEST_SIG_NAME}")
        return 0

    # Publishing is explicit. A logged-in gh CLI must not upload by itself.
    do_github = bool(args.publish)

    if do_github:
        if not installer_path.is_file():
            print(
                "[!] Refusing to publish without dist/LocalSearch_Installer.exe",
                file=sys.stderr,
            )
            return 1
        try:
            commit = git_head()
            previous = load_previous_signed_manifest(repo)
            urls = ensure_payload_assets(repo, version, needed, previous)
            write_signed_manifest(
                version=version,
                notes=args.notes,
                repo=repo,
                tag=tag,
                payload_files=payload_files,
                bootstrap_files=bootstrap_files,
                zip_sha=checksum,
                zip_size=zip_size,
                zip_url=zip_url,
                file_urls=urls,
            )
            publish_github_release(
                version,
                args.notes,
                repo=repo,
                target_commit=commit,
            )
        except Exception as exc:  # noqa: BLE001
            print(f"[!] GitHub publish failed: {exc}", file=sys.stderr)
            return 1

    if args.publish_r2:
        print("[!] --publish-r2 ignored: updates are published only to GitHub Releases")

    if not do_github:
        print("[*] Local artifacts only. Pass --publish to upload a reviewed release.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
