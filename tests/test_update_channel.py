"""Unit tests for update channel / PortableUpdater (no live R2)."""

from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

from app.update import update_channel as uc
from app.update.updater import PortableUpdater, should_skip_extract


def test_resolve_update_base_url_default():
    assert uc.resolve_update_base_url({}) == ""


def test_resolve_update_base_url_from_config():
    assert uc.resolve_update_base_url({"update_base_url": "https://example.test/updates/"}) == ""


def test_resolve_update_source_default_github():
    assert uc.resolve_update_source({}) == "github"
    assert uc.resolve_update_source({"update_source": "r2"}) == "github"
    assert uc.resolve_update_source({"update_source": "GitHub"}) == "github"


def test_resolve_github_repo():
    assert uc.resolve_github_repo({"github_repo": "acme/LocalSearch/"}) == "acme/LocalSearch"


def test_updates_configured(monkeypatch):
    monkeypatch.setattr(uc, "DEFAULT_GITHUB_REPO", "")
    monkeypatch.delenv("LOCALSEARCH_GITHUB_REPO", raising=False)
    assert uc.updates_configured({"update_source": "github", "github_repo": "a/b"})
    assert not uc.updates_configured({"update_source": "github", "github_repo": ""})
    assert not uc.updates_configured(
        {"update_source": "r2", "update_base_url": "https://pub.example"}
    )


def test_fetch_github_update_manifest(monkeypatch):
    release = {
        "tag_name": "v2.0.0",
        "body": "notes",
        "assets": [
            {
                "name": "version.json",
                "browser_download_url": "https://example.test/version.json",
            },
            {
                "name": "update.zip",
                "browser_download_url": "https://example.test/update.zip",
            },
        ],
    }
    manifest = {
        "version": "2.0.0",
        "checksum": "abc",
        "release_notes": "from asset",
    }
    monkeypatch.setattr(uc, "fetch_github_latest_release", lambda repo: release)
    monkeypatch.setattr(uc, "fetch_json_url", lambda url: dict(manifest))
    try:
        uc.fetch_github_update_manifest({"github_repo": "acme/LocalSearch"})
        raise AssertionError("unsigned release must be refused")
    except RuntimeError as exc:
        assert "manifest.sig" in str(exc)


def test_check_update_via_github(monkeypatch):
    manifest = {
        "version": "3.0.0",
        "checksum": "abc",
        "_update_zip_url": "https://example.test/update.zip",
    }
    monkeypatch.setattr(
        "app.update.updater.fetch_github_update_manifest",
        lambda config: manifest,
    )
    updater = PortableUpdater(
        config={"update_source": "github", "github_repo": "acme/LocalSearch"}
    )
    assert updater.check_update("1.0.0") == manifest
    assert updater.check_update("3.0.0") is None


def test_installer_urls():
    page = uc.resolve_installer_page_url({})
    assert "fin-zvit.kyiv.ua" in page
    obj = uc.resolve_installer_object_url({"github_repo": "acme/LocalSearch"})
    assert obj == (
        "https://github.com/acme/LocalSearch/releases/latest/download/"
        "LocalSearch_Installer.exe"
    )


def test_should_skip_extract():
    assert should_skip_extract("config.json")
    assert should_skip_extract("data/file_cache.db")
    assert should_skip_extract("logs/app.log")
    assert should_skip_extract("keys/r2_updates.json")
    assert not should_skip_extract("LocalSearch.exe")
    assert not should_skip_extract("_internal/foo.pyd")


def test_check_update_version_diff(monkeypatch):
    manifest = {
        "version": "1.2.3",
        "checksum": "abc",
        "release_notes": "test",
        "installer": "LocalSearch_Installer.exe",
    }

    monkeypatch.setattr(
        "app.update.updater.fetch_github_update_manifest", lambda config: manifest
    )
    updater = PortableUpdater(
        config={"update_source": "r2", "github_repo": "acme/LocalSearch"}
    )
    assert updater.check_update("1.0.0") == manifest
    assert updater.check_update("1.2.3") is None
    # Older remote must not be offered as an "update" (R2 lag / local ahead)
    assert updater.check_update("1.9.0") is None


def test_download_and_verify_checksum(tmp_path, monkeypatch):
    payload = b"hello-update-zip"
    digest = hashlib.sha256(payload).hexdigest()
    manifest = {
        "version": "9.9.9",
        "checksum": digest,
        "_update_zip_url": "https://github.com/acme/LocalSearch/releases/download/v9.9.9/update.zip",
    }

    def fake_download(url, dest_path, progress_callback=None, timeout=600):
        Path(dest_path).write_bytes(payload)
        if progress_callback:
            progress_callback(len(payload), len(payload))
        return len(payload)

    monkeypatch.setattr(
        "app.update.updater.download_http_file", fake_download
    )
    updater = PortableUpdater(
        config={"update_base_url": "https://pub.example"},
        base_dir=str(tmp_path),
    )
    zip_path = updater.download_and_verify(manifest)
    assert zip_path is not None
    assert Path(zip_path).read_bytes() == payload


def test_extract_skips_config(tmp_path):
    zpath = tmp_path / "u.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("LocalSearch.exe", b"exe")
        zf.writestr("config.json", b'{"keep":false}')
        zf.writestr("data/file_cache.db", b"db")
    out = tmp_path / "extracted"
    # Seed local config that must survive
    (tmp_path / "config.json").write_text('{"keep":true}', encoding="utf-8")
    updater = PortableUpdater(base_dir=str(tmp_path))
    updater.extract_zip(str(zpath), str(out))
    assert (out / "LocalSearch.exe").is_file()
    assert not (out / "config.json").exists()
    assert not (out / "data").exists()


def test_build_client_config_has_update_url(monkeypatch):
    from installer.web_installer import build_client_config

    monkeypatch.setattr(
        "app.update.update_channel.resolve_github_repo",
        lambda config=None: "acme/LocalSearch",
    )
    cfg = build_client_config("1.0.0", r"C:\Temp\LocalSearch")
    assert cfg["version"] == "1.0.0"
    assert cfg["update_base_url"].startswith("https://")
    assert "installer_download_url" in cfg
    assert cfg["update_channel"] == "https"
    assert cfg["update_source"] == "github"
    assert cfg["github_repo"] == "acme/LocalSearch"


def test_version_json_schema():
    root = Path(__file__).resolve().parents[1]
    path = root / "version.json"
    if not path.is_file():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "version" in data
    assert data.get("installer") == "LocalSearch_Installer.exe"
    assert isinstance(data.get("history"), list)


def test_download_http_file_rejects_non_https(tmp_path: Path) -> None:
    import pytest

    with pytest.raises(ValueError, match="non-HTTPS"):
        uc.download_http_file("http://example.com/a.zip", str(tmp_path / "a.zip"))


def test_ps_single_quote_escapes_apostrophes() -> None:
    from app.update.updater import _ps_single_quote

    assert _ps_single_quote(r"C:\Users\O'Brien\app") == r"C:\Users\O''Brien\app"
