"""Unit tests for signed manifests, plans, safe paths/zip, slots."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from app.update.hashing import sha256_file
from app.update.manifest import (
    ManifestError,
    canonical_manifest_bytes,
    verify_signed_manifest,
)
from app.update.paths import UnsafePathError, normalize_rel_path, resolve_under
from app.update.plan import build_update_plan
from app.update.safe_zip import extract_zip_safe
from app.update.signature import generate_signing_keypair, sign_bytes, verify_bytes
from app.update.slots import is_user_path, write_active, read_active


@pytest.fixture()
def signing_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    priv, pub = generate_signing_keypair(tmp_path)
    monkeypatch.setenv("LOCALSEARCH_UPDATE_SIGNING_KEY", priv.read_text(encoding="utf-8"))
    # Point packaged public key to temp copy used by verify
    from app.update import signature as sigmod

    monkeypatch.setattr(sigmod, "public_key_pem", lambda: pub.read_bytes())
    return priv, pub


def _sample_manifest(files: list[dict], full: dict, repo: str = "acme/LocalSearch") -> dict:
    return {
        "schema_version": 2,
        "version": "2.0.0",
        "repository": repo,
        "bootstrap_protocol": 1,
        "release_notes": "test",
        "files": files,
        "full": full,
    }


def test_normalize_rejects_traversal():
    with pytest.raises(UnsafePathError):
        normalize_rel_path("../x")
    with pytest.raises(UnsafePathError):
        normalize_rel_path("C:/Windows/x")
    assert normalize_rel_path("_internal/a.dll") == "_internal/a.dll"


def test_resolve_under(tmp_path: Path):
    target = resolve_under(tmp_path, "_internal/a.dll")
    assert tmp_path in target.parents or target.parent == tmp_path


def test_safe_zip_blocks_slip(tmp_path: Path):
    zpath = tmp_path / "evil.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("../escape.txt", b"nope")
    dest = tmp_path / "out"
    with pytest.raises(UnsafePathError):
        extract_zip_safe(zpath, dest)


def test_signature_roundtrip(signing_keys):
    data = b'{"version":"1"}'
    sig = sign_bytes(data)
    verify_bytes(data, sig)
    with pytest.raises(Exception):
        verify_bytes(b"tampered", sig)


def test_signed_manifest_and_partial_plan(tmp_path: Path, signing_keys):
    local = tmp_path / "slot"
    local.mkdir()
    keep = local / "keep.bin"
    keep.write_bytes(b"AAAA")
    change = local / "change.bin"
    change.write_bytes(b"OLD")

    keep_sha = sha256_file(keep)
    new_change = b"NEWDATA"
    change_sha = __import__("hashlib").sha256(new_change).hexdigest()
    files = [
        {
            "path": "keep.bin",
            "size": 4,
            "sha256": keep_sha,
            "url": "https://example.test/keep",
        },
        {
            "path": "change.bin",
            "size": len(new_change),
            "sha256": change_sha,
            "url": "https://example.test/change",
        },
        {
            "path": "new.bin",
            "size": 3,
            "sha256": __import__("hashlib").sha256(b"NEW").hexdigest(),
            "url": "https://example.test/new",
        },
    ]
    full = {
        "url": "https://example.test/update.zip",
        "size": 10_000_000,
        "sha256": "a" * 64,
    }
    manifest = _sample_manifest(files, full)
    sig = sign_bytes(canonical_manifest_bytes(manifest))
    trusted = verify_signed_manifest(manifest, signature_b64=sig, expected_repository="acme/LocalSearch")
    assert trusted["version"] == "2.0.0"

    plan = build_update_plan(
        manifest=manifest,
        local_root=local,
        signature_b64=sig,
        expected_repository="acme/LocalSearch",
    )
    assert plan.mode == "partial"
    assert plan.files_replace == 2
    fetched = {f.path for f in plan.to_fetch}
    assert "change.bin" in fetched or any(f.sha256 == change_sha for f in plan.to_fetch)
    assert "keep.bin" not in fetched


def test_bad_signature_rejected(signing_keys):
    files = [
        {
            "path": "a.bin",
            "size": 1,
            "sha256": "b" * 64,
            "url": "https://example.test/a",
        }
    ]
    full = {"url": "https://example.test/z", "size": 10, "sha256": "c" * 64}
    manifest = _sample_manifest(files, full)
    with pytest.raises(ManifestError):
        verify_signed_manifest(manifest, signature_b64="AAAA")


def test_is_user_path_and_active(tmp_path: Path):
    assert is_user_path("config.json")
    assert is_user_path("data/x.db")
    assert not is_user_path("_internal/x.dll")
    write_active(tmp_path, {"slot": "s1", "version": "1.2.3", "confirmed": True})
    assert read_active(tmp_path)["version"] == "1.2.3"


def test_force_full_plan(tmp_path: Path, signing_keys):
    local = tmp_path / "slot"
    local.mkdir()
    (local / "a.bin").write_bytes(b"A")
    sha = sha256_file(local / "a.bin")
    files = [
        {"path": "a.bin", "size": 1, "sha256": sha, "url": "https://example.test/a"}
    ]
    full = {"url": "https://example.test/z", "size": 100, "sha256": "d" * 64}
    manifest = _sample_manifest(files, full)
    sig = sign_bytes(canonical_manifest_bytes(manifest))
    plan = build_update_plan(
        manifest=manifest,
        local_root=local,
        signature_b64=sig,
        force_full=True,
    )
    assert plan.mode == "full"
    assert plan.to_fetch[0].path == "update.zip"


def test_tampered_plan_urls_are_ignored(tmp_path: Path, signing_keys):
    from app.update.plan import load_trusted_plan

    local = tmp_path / "slot"
    local.mkdir()
    (local / "a.bin").write_bytes(b"A")
    sha = sha256_file(local / "a.bin")
    files = [
        {"path": "a.bin", "size": 1, "sha256": sha, "url": "https://example.test/a"}
    ]
    full = {"url": "https://example.test/z", "size": 10, "sha256": "c" * 64}
    manifest = _sample_manifest(files, full)
    sig = sign_bytes(canonical_manifest_bytes(manifest))
    manifest["_manifest_sig"] = sig
    tampered = {
        "version": "2.0.0",
        "mode": "partial",
        "manifest": manifest,
        "to_fetch": [
            {
                "path": "a.bin",
                "size": 1,
                "sha256": sha,
                "url": "https://evil.example/a",
                "reason": "changed",
            }
        ],
    }
    plan = load_trusted_plan(
        tampered, local_root=local, expected_repository="acme/LocalSearch"
    )
    assert all("evil.example" not in item.url for item in plan.to_fetch)
    assert plan.files_replace == 0


def test_download_empty_blob_without_http(tmp_path: Path):
    from app.update.plan import FileNeed, UpdatePlan
    from app.update.updater_main import download_plan_files

    empty_path = tmp_path / "empty"
    empty_path.write_bytes(b"")
    empty_sha = sha256_file(empty_path)
    plan = UpdatePlan(
        version="2.0.0",
        mode="partial",
        manifest={},
        to_fetch=[
            FileNeed(
                path="marker",
                size=0,
                sha256=empty_sha,
                url="empty://",
                reason="missing",
            )
        ],
        download_bytes=0,
    )
    blobs = download_plan_files(plan, tmp_path / "work")
    dest = blobs / empty_sha
    assert dest.is_file()
    assert dest.stat().st_size == 0
    assert sha256_file(dest) == empty_sha


def test_frozen_public_key_prefers_embedded_over_env(monkeypatch):
    import sys

    from app.update import signature as sigmod

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALSEARCH_UPDATE_PUBLIC_KEY_PEM", "-----BEGIN PUBLIC KEY-----\nFAKE\n-----END PUBLIC KEY-----")
    assert sigmod.public_key_pem() == sigmod._EMBEDDED_PUBLIC_KEY_PEM
