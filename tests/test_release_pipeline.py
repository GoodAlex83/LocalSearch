"""Release packaging publishes only an explicit draft that matches one version."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

import build_release
from scripts import predeploy_check


class _Proc:
    def __init__(self, code: int, stdout: str = "", stderr: str = ""):
        self.returncode = code
        self.stdout = stdout
        self.stderr = stderr


def _isolate_outputs(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    archive = tmp_path / "update.zip"
    archive.write_bytes(b"zip-bytes")
    monkeypatch.setattr(build_release, "ZIP_NAME", archive)
    monkeypatch.setattr(build_release, "JSON_NAME", tmp_path / "version.json")
    monkeypatch.setattr(build_release, "MANIFEST_NAME", tmp_path / "manifest.json")
    monkeypatch.setattr(build_release, "MANIFEST_SIG_NAME", tmp_path / "manifest.sig")
    installer = tmp_path / "LocalSearch_Installer.exe"
    installer.write_bytes(b"MZ")
    monkeypatch.setattr(build_release, "installer_asset_path", lambda: installer)
    monkeypatch.setattr(build_release, "find_payload_dir", lambda: tmp_path)
    monkeypatch.setattr(build_release, "inventory_tree", lambda root: [])
    monkeypatch.setattr(build_release, "build_zip", lambda: None)
    monkeypatch.setattr(build_release, "assert_no_secrets", lambda path: None)
    monkeypatch.setattr(build_release, "file_sha256", lambda path: "ab" * 32)


def test_version_comes_from_source_and_is_not_rewritten():
    version, rewrite = build_release.resolve_release_version(set_version=None, no_bump=True)
    assert version == build_release.source_version()
    assert rewrite is False
    forced, rewrite_forced = build_release.resolve_release_version(
        set_version="9.9.9", no_bump=True
    )
    assert forced == "9.9.9"
    assert rewrite_forced is True


def test_local_build_does_not_call_gh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    calls: list[list[str]] = []
    init_path = build_release.INIT_PY
    before = init_path.read_text(encoding="utf-8")

    def run(cmd, **kwargs):
        calls.append([str(part) for part in cmd])
        return _Proc(0)

    def write_manifest(**kwargs):
        build_release.MANIFEST_NAME.write_text("{}", encoding="utf-8")
        build_release.MANIFEST_SIG_NAME.write_text("sig\n", encoding="utf-8")
        return {}

    _isolate_outputs(monkeypatch, tmp_path)
    monkeypatch.setattr(build_release.subprocess, "run", run)
    monkeypatch.setattr(build_release, "write_signed_manifest", write_manifest)
    monkeypatch.setattr(
        build_release,
        "sync_init_version",
        lambda version: (_ for _ in ()).throw(AssertionError("version rewritten")),
    )

    assert build_release.main(["--skip-publish"]) == 0
    assert init_path.read_text(encoding="utf-8") == before
    assert calls == []
    joined = "\n".join(" ".join(cmd) for cmd in calls)
    assert "release" not in joined


def test_signing_failure_deletes_stale_manifest(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append([str(part) for part in cmd])
        return _Proc(0)

    def boom(**kwargs):
        raise RuntimeError("no signing key")

    _isolate_outputs(monkeypatch, tmp_path)
    build_release.MANIFEST_NAME.write_text("old", encoding="utf-8")
    build_release.MANIFEST_SIG_NAME.write_text("old", encoding="utf-8")
    monkeypatch.setattr(build_release.subprocess, "run", run)
    monkeypatch.setattr(build_release, "write_signed_manifest", boom)

    assert build_release.main(["--skip-publish"]) == 1
    assert not build_release.MANIFEST_NAME.exists()
    assert not build_release.MANIFEST_SIG_NAME.exists()
    assert calls == []


def test_publish_creates_draft_then_verifies_then_publishes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    calls: list[list[str]] = []
    uploaded: list[str] = []

    def run(cmd, **kwargs):
        parts = [str(part) for part in cmd]
        calls.append(parts)
        action = parts[1:3]
        if action == ["release", "view"]:
            # Draft listing uses --json assets; existence check uses isDraft.
            if any(part == "assets" or part.startswith("assets") for part in parts):
                payload = {"assets": [{"name": name} for name in uploaded]}
                return _Proc(0, json.dumps(payload))
            return _Proc(1, "", "not found")
        if action == ["release", "create"]:
            for part in parts[4:]:
                if part.startswith("--"):
                    break
                uploaded.append(Path(part).name)
            return _Proc(0)
        if action == ["release", "edit"]:
            return _Proc(0)
        return _Proc(1, "", "unexpected")

    _isolate_outputs(monkeypatch, tmp_path)
    monkeypatch.setattr(build_release.subprocess, "run", run)
    monkeypatch.setattr(build_release, "_gh", lambda: "gh")
    for name in (
        build_release.ZIP_NAME,
        build_release.JSON_NAME,
        build_release.MANIFEST_NAME,
        build_release.MANIFEST_SIG_NAME,
    ):
        name.write_bytes(b"asset")

    build_release.publish_github_release(
        "9.9.9",
        "notes",
        repo="GoodAlex83/LocalSearch",
        target_commit="abcdef1",
    )
    create = next(cmd for cmd in calls if cmd[1:3] == ["release", "create"])
    edit = next(cmd for cmd in calls if cmd[1:3] == ["release", "edit"])
    assert calls.index(create) < calls.index(edit)
    assert "--repo" in create and "GoodAlex83/LocalSearch" in create
    assert "--target" in create and "abcdef1" in create
    assert "--draft" in create
    assert "--draft=false" in edit
    assert "--repo" in edit
    assert "release upload" not in [" ".join(cmd[1:3]) for cmd in calls]


def test_published_release_is_not_replaced(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        parts = [str(part) for part in cmd]
        calls.append(parts)
        if parts[1:3] == ["release", "view"]:
            return _Proc(0, json.dumps({"isDraft": False, "tagName": "v1.2.3"}))
        return _Proc(1, "", "should not run")

    _isolate_outputs(monkeypatch, tmp_path)
    monkeypatch.setattr(build_release.subprocess, "run", run)
    monkeypatch.setattr(build_release, "_gh", lambda: "gh")
    for name in (
        build_release.ZIP_NAME,
        build_release.JSON_NAME,
        build_release.MANIFEST_NAME,
        build_release.MANIFEST_SIG_NAME,
    ):
        name.write_bytes(b"asset")

    with pytest.raises(RuntimeError, match="already published"):
        build_release.publish_github_release(
            "1.2.3",
            "notes",
            repo="GoodAlex83/LocalSearch",
            target_commit="abcdef1",
        )
    assert [cmd[1:3] for cmd in calls] == [["release", "view"]]


def test_gh_failure_stops_before_publish(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    def run(cmd, **kwargs):
        parts = [str(part) for part in cmd]
        if parts[1:3] == ["release", "view"]:
            return _Proc(1, "", "not found")
        if parts[1:3] == ["release", "create"]:
            return _Proc(1, "", "create failed")
        return _Proc(1, "", "edit should not run")

    _isolate_outputs(monkeypatch, tmp_path)
    monkeypatch.setattr(build_release.subprocess, "run", run)
    monkeypatch.setattr(build_release, "_gh", lambda: "gh")
    for name in (
        build_release.ZIP_NAME,
        build_release.JSON_NAME,
        build_release.MANIFEST_NAME,
        build_release.MANIFEST_SIG_NAME,
    ):
        name.write_bytes(b"asset")

    with pytest.raises(RuntimeError, match="create failed"):
        build_release.publish_github_release(
            "9.9.9",
            "notes",
            repo="GoodAlex83/LocalSearch",
            target_commit="abcdef1",
        )


def test_six_rate_limits_do_not_record_a_url(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    blob = tmp_path / "blob.bin"
    blob.write_bytes(b"abc")
    digest = hashlib.sha256(b"abc").hexdigest()
    uploads = 0

    def run(cmd, **kwargs):
        nonlocal uploads
        parts = [str(part) for part in cmd]
        if parts[1:3] == ["release", "view"]:
            return _Proc(0, "", "")
        if parts[1] == "api":
            return _Proc(0, json.dumps({"assets": []}))
        if parts[1:3] == ["release", "upload"]:
            uploads += 1
            return _Proc(1, "", "API rate limit exceeded")
        return _Proc(0)

    monkeypatch.setattr(build_release.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(build_release.subprocess, "run", run)
    monkeypatch.setattr(build_release, "_gh", lambda: "gh")
    with pytest.raises(RuntimeError, match="upload failed after retries"):
        build_release.ensure_payload_assets(
            "GoodAlex83/LocalSearch",
            "9.9.9",
            {digest: blob},
            None,
        )
    assert uploads == 6


def test_reused_blob_must_match_size(tmp_path: Path):
    local = tmp_path / "blob.bin"
    local.write_bytes(b"hello")
    digest = hashlib.sha256(b"hello").hexdigest()
    url = "https://github.com/GoodAlex83/LocalSearch/releases/download/payload-v1/sha256-x.bin"
    assert (
        build_release.blob_reuse_url(
            {"sha256": digest, "size": 5, "url": url}, local, digest
        )
        == url
    )
    assert (
        build_release.blob_reuse_url(
            {"sha256": digest, "size": 4, "url": url}, local, digest
        )
        is None
    )


def _release_tree(root: Path, version: str) -> None:
    (root / "app").mkdir(parents=True)
    (root / "app" / "__init__.py").write_text(
        f'__version__ = "{version}"\n', encoding="utf-8"
    )
    install = root / "dist" / "LocalSearch"
    (install / ".updates").mkdir(parents=True)
    (install / ".updates" / "active.json").write_text(
        json.dumps({"version": version, "confirmed": True}), encoding="utf-8"
    )
    for name in ("LocalSearch.exe", "LocalSearchAgent.exe", "LocalSearchIndexer.exe"):
        (install / name).write_bytes(b"MZ")
    (root / "version.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    (root / "manifest.json").write_text(json.dumps({"version": version}), encoding="utf-8")
    archive = root / "update.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(".updates/active.json", json.dumps({"version": version}))


def test_version_identity_accepts_one_version(tmp_path: Path):
    _release_tree(tmp_path, "1.2.3")
    report = predeploy_check.version_report(tmp_path, tag="v1.2.3")
    assert report["ok"] is True
    assert report["errors"] == []


def test_version_identity_blocks_a_mismatch(tmp_path: Path):
    _release_tree(tmp_path, "1.2.3")
    version_json = tmp_path / "version.json"
    version_json.write_text(json.dumps({"version": "1.2.2"}), encoding="utf-8")
    report = predeploy_check.version_report(tmp_path, tag="v1.2.4", require_installer=True)
    assert report["ok"] is False
    text = " ".join(report["errors"])
    assert "version_json 1.2.2" in text
    assert "tag v1.2.4" in text
    assert "LocalSearch_Installer.exe" in text


def test_requirements_match_the_lock():
    mismatches = build_release.lock_mismatches(
        build_release.ROOT / "requirements.txt",
        build_release.ROOT / "requirements.lock.txt",
    )
    assert mismatches == []


def test_version_check_does_not_need_a_private_key(tmp_path: Path):
    _release_tree(tmp_path, "1.2.3")
    report = predeploy_check.version_report(tmp_path)
    assert "signing" not in json.dumps(report)
    assert report["ok"] is True
