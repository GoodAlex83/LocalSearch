"""Signed update manifest (manifest.json) schema and helpers."""

from __future__ import annotations

import json
from typing import Any

from app.update.signature import SignatureError, verify_bytes

MANIFEST_SCHEMA_VERSION = 2
BOOTSTRAP_PROTOCOL = 1

REQUIRED_TOP = ("schema_version", "version", "repository", "files", "full")


class ManifestError(ValueError):
    """Invalid or untrusted update manifest."""


def canonical_manifest_bytes(manifest: dict) -> bytes:
    """Stable UTF-8 JSON used for Ed25519 signing (no signature field)."""
    payload = {k: v for k, v in manifest.items() if k != "signature"}
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def dump_manifest(manifest: dict) -> str:
    """Pretty JSON for on-disk / GitHub asset (includes signature if present)."""
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n"


def _require_file_entry(entry: Any, *, field: str) -> dict:
    if not isinstance(entry, dict):
        raise ManifestError(f"{field} entry must be object")
    for key in ("path", "size", "sha256", "url"):
        if key not in entry:
            raise ManifestError(f"{field} missing {key}")
    path = str(entry["path"]).replace("\\", "/")
    size = int(entry["size"])
    sha = str(entry["sha256"]).strip().lower()
    url = str(entry["url"]).strip()
    if size < 0:
        raise ManifestError(f"negative size for {path}")
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise ManifestError(f"bad sha256 for {path}")
    if not url:
        raise ManifestError(f"empty url for {path}")
    return {"path": path, "size": size, "sha256": sha, "url": url}


def validate_manifest_structure(manifest: dict) -> dict:
    """Validate schema; return normalized copy (without verifying signature)."""
    if not isinstance(manifest, dict):
        raise ManifestError("manifest must be object")
    for key in REQUIRED_TOP:
        if key not in manifest:
            raise ManifestError(f"missing field: {key}")
    schema = int(manifest["schema_version"])
    if schema != MANIFEST_SCHEMA_VERSION:
        raise ManifestError(f"unsupported schema_version: {schema}")
    version = str(manifest["version"]).strip()
    if not version:
        raise ManifestError("empty version")
    if "bootstrap_protocol" in manifest and manifest["bootstrap_protocol"] is not None:
        protocol = int(manifest["bootstrap_protocol"])
        if protocol != BOOTSTRAP_PROTOCOL:
            raise ManifestError(f"unsupported bootstrap_protocol: {protocol}")
    repo = str(manifest["repository"]).strip().strip("/")
    if not repo:
        raise ManifestError("empty repository")
    files_raw = manifest["files"]
    if not isinstance(files_raw, list) or not files_raw:
        raise ManifestError("files must be non-empty list")
    files = [_require_file_entry(item, field="files") for item in files_raw]
    paths = [f["path"] for f in files]
    folded = {}
    for p in paths:
        k = p.casefold()
        if k in folded:
            raise ManifestError(f"duplicate path: {p}")
        folded[k] = p
    full_raw = manifest["full"]
    if not isinstance(full_raw, dict):
        raise ManifestError("full must be object")
    for key in ("url", "size", "sha256"):
        if key not in full_raw:
            raise ManifestError(f"full missing {key}")
    full = {
        "url": str(full_raw["url"]).strip(),
        "size": int(full_raw["size"]),
        "sha256": str(full_raw["sha256"]).strip().lower(),
    }
    if not full["url"] or full["size"] < 0 or len(full["sha256"]) != 64:
        raise ManifestError("invalid full package descriptor")
    out = {
        "schema_version": schema,
        "version": version,
        "repository": repo,
        "bootstrap_protocol": int(manifest.get("bootstrap_protocol") or BOOTSTRAP_PROTOCOL),
        "release_notes": str(manifest.get("release_notes") or ""),
        "files": files,
        "full": full,
    }
    if "bootstrap_files" in manifest and manifest["bootstrap_files"] is not None:
        boot = manifest["bootstrap_files"]
        if not isinstance(boot, list):
            raise ManifestError("bootstrap_files must be list")
        out["bootstrap_files"] = [
            _require_file_entry(item, field="bootstrap_files") for item in boot
        ]
    if "signature" in manifest and manifest["signature"] is not None:
        out["signature"] = str(manifest["signature"])
    if "tag" in manifest and manifest["tag"] is not None:
        out["tag"] = str(manifest["tag"])
    return out


def verify_signed_manifest(
    manifest: dict,
    *,
    expected_repository: str | None = None,
    expected_tag: str | None = None,
    signature_b64: str | None = None,
) -> dict:
    """Validate structure + Ed25519 signature over canonical bytes."""
    normalized = validate_manifest_structure(manifest)
    sig = signature_b64 if signature_b64 is not None else normalized.get("signature")
    if not sig:
        # Allow signature as sibling file content passed in
        raise ManifestError("missing signature") from None
    try:
        verify_bytes(canonical_manifest_bytes(normalized), str(sig))
    except SignatureError as exc:
        raise ManifestError(str(exc)) from exc
    if expected_repository:
        want = expected_repository.strip().strip("/").casefold()
        got = normalized["repository"].casefold()
        if want != got:
            raise ManifestError(f"repository mismatch: {got} != {want}")
    if expected_tag:
        tag = str(normalized.get("tag") or f"v{normalized['version']}")
        if tag.lstrip("v") != expected_tag.lstrip("v"):
            # Compare without forcing v prefix equality on both forms
            if tag != expected_tag and f"v{normalized['version']}" != expected_tag:
                raise ManifestError(f"tag mismatch: {tag} != {expected_tag}")
    normalized["signature"] = str(sig)
    return normalized


def load_manifest_json(text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ManifestError(f"invalid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ManifestError("manifest root must be object")
    return data
