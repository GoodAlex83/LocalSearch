"""HTTPS update channel for LocalSearch (GitHub Releases)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from typing import Callable, Optional
from urllib.parse import urljoin

# Default public GitHub repo for Releases (owner/name). Override via config / env.
DEFAULT_GITHUB_REPO = (
    os.environ.get("LOCALSEARCH_GITHUB_REPO", "").strip() or "GoodAlex83/LocalSearch"
)

# Brand download page on Fin-zvit (path may change when the page is published).
DEFAULT_INSTALLER_PAGE_URL = "https://fin-zvit.kyiv.ua/tools/localsearch"
INSTALLER_OBJECT_NAME = "LocalSearch_Installer.exe"

HTTP_TIMEOUT_MANIFEST = 30
HTTP_TIMEOUT_DOWNLOAD = 600
HTTP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)
ProgressCallback = Callable[[int, int], None]


def normalize_base_url(url: str) -> str:
    return (url or "").strip().rstrip("/")


def resolve_update_source(config: Optional[dict] = None) -> str:
    """GitHub Releases is the only channel. Old r2/cloudflare values migrate to github."""
    del config
    return "github"


def resolve_github_repo(config: Optional[dict] = None) -> str:
    cfg = dict(config or {})
    for key in ("github_repo", "github_repository"):
        value = str(cfg.get(key) or "").strip().strip("/")
        if value:
            return value
    env = os.environ.get("LOCALSEARCH_GITHUB_REPO", "").strip().strip("/")
    if env:
        return env
    return (DEFAULT_GITHUB_REPO or "").strip().strip("/")


def resolve_update_base_url(config: Optional[dict] = None) -> str:
    """Legacy helper. Automatic installs no longer call Cloudflare R2."""
    del config
    return ""


def resolve_installer_page_url(config: Optional[dict] = None) -> str:
    cfg = dict(config or {})
    for key in ("installer_download_url", "installer_page_url"):
        value = normalize_base_url(str(cfg.get(key) or ""))
        if value:
            return value
    env = normalize_base_url(os.environ.get("LOCALSEARCH_INSTALLER_PAGE_URL", ""))
    if env:
        return env
    return normalize_base_url(DEFAULT_INSTALLER_PAGE_URL)


def resolve_installer_object_url(config: Optional[dict] = None) -> str:
    """Official installer asset on the latest GitHub Release."""
    repo = resolve_github_repo(config)
    return (
        f"https://github.com/{repo}/releases/latest/download/{INSTALLER_OBJECT_NAME}"
    )


def update_object_url(base_url: str, name: str) -> str:
    base = normalize_base_url(base_url) + "/"
    return urljoin(base, name.lstrip("/"))


def fetch_json_url(url: str, *, timeout: int = HTTP_TIMEOUT_MANIFEST) -> dict:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": HTTP_USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object from {url}")
    return data


def _github_api_headers() -> dict[str, str]:
    headers = {
        "User-Agent": HTTP_USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (
        os.environ.get("GH_TOKEN", "").strip()
        or os.environ.get("GITHUB_TOKEN", "").strip()
    )
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_github_latest_release(repo: str, *, timeout: int = HTTP_TIMEOUT_MANIFEST) -> dict:
    """GET /repos/{owner}/{repo}/releases/latest → JSON object."""
    repo = (repo or "").strip().strip("/")
    if "/" not in repo:
        raise ValueError(f"Invalid github_repo (expected owner/name): {repo!r}")
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers=_github_api_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(
            f"GitHub Releases API failed for {repo}: HTTP {exc.code} {detail}"
        ) from exc
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError(f"Expected JSON object from {url}")
    return data


def _asset_url_by_name(release: dict, name: str) -> str:
    assets = release.get("assets") or []
    if not isinstance(assets, list):
        return ""
    wanted = name.lower()
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        if str(asset.get("name") or "").lower() == wanted:
            return str(asset.get("browser_download_url") or "").strip()
    return ""


def fetch_text_url(url: str, *, timeout: int = HTTP_TIMEOUT_MANIFEST) -> str:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": HTTP_USER_AGENT, "Accept": "*/*"},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8")


def fetch_github_update_manifest(config: Optional[dict] = None) -> dict:
    """
    Load update metadata from the latest GitHub Release.

    Prefer signed ``manifest.json`` + ``manifest.sig`` (protocol v2). Fall back to
    legacy ``version.json`` + ``update.zip`` for older releases.
    Embeds ``_update_zip_url``, ``_manifest_sig``, ``_release_tag`` for callers.
    """
    repo = resolve_github_repo(config)
    if not repo:
        raise RuntimeError("github_repo is not set")
    release = fetch_github_latest_release(repo)
    tag = str(release.get("tag_name") or "").strip()
    zip_url = _asset_url_by_name(release, "update.zip")
    signed_url = _asset_url_by_name(release, "manifest.json")
    sig_url = _asset_url_by_name(release, "manifest.sig")
    release_id = release.get("id")
    if signed_url and sig_url:
        manifest = fetch_json_url(signed_url)
        if not isinstance(manifest, dict):
            raise ValueError("Invalid manifest.json from GitHub release")
        sig = fetch_text_url(sig_url).strip()
        # Verify the file as published, before any display-only fields are added.
        from app.update.manifest import ManifestError, verify_signed_manifest

        try:
            trusted = verify_signed_manifest(
                manifest,
                expected_repository=repo,
                expected_tag=tag,
                signature_b64=sig,
            )
        except ManifestError as exc:
            raise RuntimeError(f"Підпис оновлення відхилено: {exc}") from exc
        display = {
            "history": [],
            "github_body": str(release.get("body") or "").strip(),
        }
        version_url = _asset_url_by_name(release, "version.json")
        if version_url:
            try:
                legacy = fetch_json_url(version_url)
                if isinstance(legacy, dict):
                    trusted.setdefault("checksum", legacy.get("checksum") or "")
                    display["history"] = list(legacy.get("history") or [])
            except Exception:  # noqa: BLE001
                pass
        trusted["_display"] = display
        trusted["_manifest_sig"] = sig
        trusted["_protocol"] = 2
        trusted["_release_tag"] = tag
        trusted["_release_id"] = release_id
        trusted["_github_repo"] = repo
        if zip_url:
            trusted["_update_zip_url"] = zip_url
        return trusted

    installer = (
        "https://github.com/GoodAlex83/LocalSearch/releases/latest/download/"
        "LocalSearch_Installer.exe"
    )
    raise RuntimeError(
        "Реліз без дійсного manifest.sig. Автоматичне встановлення зупинено. "
        f"Відновіть копію перевіреним інсталятором: {installer}"
    )


def updates_configured(config: Optional[dict] = None) -> bool:
    """True if the selected update source has enough settings to check."""
    cfg = dict(config or {})
    source = resolve_update_source(cfg)
    if source == "github":
        return bool(resolve_github_repo(cfg))
    return bool(resolve_update_base_url(cfg))


def download_http_file(
    url: str,
    dest_path: str,
    *,
    progress_callback: Optional[ProgressCallback] = None,
    timeout: int = HTTP_TIMEOUT_DOWNLOAD,
) -> int:
    if not str(url or "").strip().lower().startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS download URL: {url}")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": HTTP_USER_AGENT, "Accept": "*/*"},
        method="GET",
    )
    os.makedirs(os.path.dirname(os.path.abspath(dest_path)) or ".", exist_ok=True)
    bytes_written = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        with open(dest_path, "wb") as out:
            while True:
                chunk = resp.read(1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                bytes_written += len(chunk)
                if progress_callback:
                    progress_callback(bytes_written, total or bytes_written)
    if total and bytes_written != total:
        raise OSError(f"Incomplete download {url}: {bytes_written} of {total} bytes")
    return bytes_written
