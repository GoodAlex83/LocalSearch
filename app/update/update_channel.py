"""HTTPS update channels for LocalSearch (GitHub Releases + optional Cloudflare R2)."""

from __future__ import annotations

import datetime as _dt
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote, urljoin

# Public Development URL for bucket localsearch-updates (same CF account as PDF Portal).
DEFAULT_UPDATE_BASE_URL = "https://pub-220a0e66afa04cf2967c9e64be00f07c.r2.dev"

DEFAULT_R2_BUCKET = "localsearch-updates"
DEFAULT_R2_ACCOUNT_ID = "bc820c1a9031881d7514820eb6a925d9"
DEFAULT_R2_S3_ENDPOINT = (
    f"https://{DEFAULT_R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
)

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


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def load_r2_publish_config() -> dict:
    """Credentials for publish: env → keys/r2_updates.json."""
    cfg: dict = {
        "bucket": os.environ.get("R2_BUCKET", DEFAULT_R2_BUCKET),
        "account_id": os.environ.get("R2_ACCOUNT_ID", DEFAULT_R2_ACCOUNT_ID),
        "s3_endpoint": os.environ.get("R2_S3_ENDPOINT", DEFAULT_R2_S3_ENDPOINT),
        "public_base_url": os.environ.get(
            "R2_PUBLIC_BASE_URL", DEFAULT_UPDATE_BASE_URL
        ),
        "access_key_id": os.environ.get("R2_ACCESS_KEY_ID", "").strip(),
        "secret_access_key": os.environ.get("R2_SECRET_ACCESS_KEY", "").strip(),
    }

    keys_path = Path(
        os.environ.get("LOCALSEARCH_R2_KEYS", "")
        or (_project_root() / "keys" / "r2_updates.json")
    )
    if keys_path.is_file():
        try:
            with open(keys_path, encoding="utf-8") as f:
                file_cfg = json.load(f)
            for key in (
                "bucket",
                "account_id",
                "s3_endpoint",
                "public_base_url",
                "access_key_id",
                "secret_access_key",
            ):
                if not cfg.get(key) and file_cfg.get(key):
                    cfg[key] = str(file_cfg[key]).strip()
        except Exception as exc:
            raise RuntimeError(f"Cannot read {keys_path}: {exc}") from exc

    if not cfg.get("access_key_id") or not cfg.get("secret_access_key"):
        raise RuntimeError(
            "Missing R2 credentials. Set R2_ACCESS_KEY_ID / R2_SECRET_ACCESS_KEY "
            "or place keys/r2_updates.json"
        )
    if cfg.get("account_id") and (
        not cfg.get("s3_endpoint")
        or "r2.cloudflarestorage.com" not in str(cfg.get("s3_endpoint"))
    ):
        cfg["s3_endpoint"] = (
            f"https://{cfg['account_id']}.r2.cloudflarestorage.com"
        )
    cfg["s3_endpoint"] = normalize_base_url(cfg["s3_endpoint"])
    cfg["public_base_url"] = normalize_base_url(cfg["public_base_url"])
    return cfg


def try_load_r2_publish_config() -> dict | None:
    try:
        return load_r2_publish_config()
    except RuntimeError:
        return None


def _sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file_hex(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def file_sha256(path: str | Path) -> str:
    return _sha256_file_hex(str(path))


def _sign(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _signing_key(secret: str, datestamp: str, region: str, service: str) -> bytes:
    k_date = _sign(("AWS4" + secret).encode("utf-8"), datestamp)
    k_region = _sign(k_date, region)
    k_service = _sign(k_region, service)
    return _sign(k_service, "aws4_request")


def put_r2_object(
    *,
    local_path: str,
    key: str,
    content_type: str,
    cfg: Optional[dict] = None,
) -> None:
    """PutObject on R2 via S3-compatible API (SigV4), no boto3."""
    import http.client

    cfg = cfg or load_r2_publish_config()
    bucket = cfg["bucket"]
    endpoint = normalize_base_url(cfg["s3_endpoint"])
    access_key = cfg["access_key_id"]
    secret_key = cfg["secret_access_key"]
    region = "auto"
    service = "s3"

    payload_hash = _sha256_file_hex(local_path)
    size = os.path.getsize(local_path)
    host = endpoint.split("://", 1)[-1]
    canonical_uri = f"/{bucket}/{quote(key, safe='/')}"

    now = _dt.datetime.now(tz=_dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")

    headers = {
        "content-type": content_type,
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    signed_header_keys = sorted(headers)
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in signed_header_keys)
    signed_headers = ";".join(signed_header_keys)
    canonical_request = "\n".join(
        [
            "PUT",
            canonical_uri,
            "",
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    credential_scope = f"{datestamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            credential_scope,
            _sha256_hex(canonical_request.encode("utf-8")),
        ]
    )
    signature = hmac.new(
        _signing_key(secret_key, datestamp, region, service),
        string_to_sign.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    authorization = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{credential_scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )

    conn = http.client.HTTPSConnection(host, timeout=HTTP_TIMEOUT_DOWNLOAD)
    try:
        with open(local_path, "rb") as body:
            conn.request(
                "PUT",
                canonical_uri,
                body=body,
                headers={
                    "Authorization": authorization,
                    "Content-Type": content_type,
                    "Content-Length": str(size),
                    "x-amz-content-sha256": payload_hash,
                    "x-amz-date": amz_date,
                    "Host": host,
                },
            )
            resp = conn.getresponse()
            detail = resp.read().decode("utf-8", "replace")[:500]
            if resp.status not in (200, 201):
                raise RuntimeError(
                    f"R2 PutObject failed for {key}: HTTP {resp.status} {detail}"
                )
    finally:
        conn.close()


def upload_release_to_r2(
    *,
    version_json_path: str,
    update_zip_path: str,
    installer_path: str | None = None,
    cfg: Optional[dict] = None,
) -> str:
    """Upload version.json + update.zip (+ optional installer). Returns public base URL."""
    cfg = cfg or load_r2_publish_config()
    put_r2_object(
        local_path=version_json_path,
        key="version.json",
        content_type="application/json; charset=utf-8",
        cfg=cfg,
    )
    put_r2_object(
        local_path=update_zip_path,
        key="update.zip",
        content_type="application/zip",
        cfg=cfg,
    )
    if installer_path and os.path.isfile(installer_path):
        put_r2_object(
            local_path=installer_path,
            key=INSTALLER_OBJECT_NAME,
            content_type="application/octet-stream",
            cfg=cfg,
        )
    return cfg["public_base_url"]
