"""Installer accepts only a signed GitHub package and leaves the old tree alone on failure."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

import pytest


def _zip_with_exe(path: Path, payload: bytes = b"MZ-localsearch") -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("LocalSearch.exe", payload)
        zf.writestr("sentinel-from-zip.txt", b"inside")


class _KillLog(list):
    """Kill targets as a list; also records _run_hidden argv for schtasks checks."""

    def __init__(self) -> None:
        super().__init__()
        self.hidden: list[list[str]] = []


@pytest.fixture()
def quiet_installer(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    import installer.web_installer as inst

    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(profile))
    monkeypatch.setenv("APPDATA", str(profile))
    killed = _KillLog()
    monkeypatch.setattr(inst, "_kill_app_processes", lambda target=None: killed.append(str(target or "")))
    monkeypatch.setattr(
        inst,
        "_run_hidden",
        lambda args, *a, **k: killed.hidden.append(list(args)) or type("R", (), {"returncode": 0})(),
    )
    monkeypatch.setattr(inst, "_popen_gui", lambda *a, **k: type("P", (), {"poll": lambda self: None})())
    monkeypatch.setattr(inst, "create_desktop_shortcut", lambda *a, **k: None)
    return killed


def test_unsigned_release_does_not_stop_processes(quiet_installer, tmp_path, monkeypatch):
    import installer.web_installer as inst

    def boom(config=None):
        raise RuntimeError("Реліз без дійсного manifest.sig")

    monkeypatch.setattr("app.update.update_channel.fetch_github_update_manifest", boom)
    target = tmp_path / "LocalSearch"
    target.mkdir()
    (target / "LocalSearch.exe").write_bytes(b"old")
    (target / "_internal").mkdir()
    ok, msg = inst.download_and_install(str(target), False, start_app=False)
    assert ok is False
    assert "manifest.sig" in msg
    assert quiet_installer == []
    assert (target / "LocalSearch.exe").read_bytes() == b"old"


def test_bad_hash_keeps_previous_copy(quiet_installer, tmp_path, monkeypatch):
    import installer.web_installer as inst

    payload = b"good-bytes"
    digest = hashlib.sha256(payload).hexdigest()
    manifest = {
        "version": "9.9.9",
        "full": {"url": "https://github.com/GoodAlex83/LocalSearch/releases/download/v9/update.zip", "size": len(payload), "sha256": digest},
        "checksum": digest,
        "_update_zip_url": "https://github.com/GoodAlex83/LocalSearch/releases/download/v9/update.zip",
        "_protocol": 2,
    }
    monkeypatch.setattr("app.update.update_channel.fetch_github_update_manifest", lambda config=None: manifest)

    def fake_download(url, dest, progress_callback=None, timeout=600):
        assert "r2.dev" not in url
        Path(dest).write_bytes(b"tampered")
        return 8

    monkeypatch.setattr(inst, "download_http_file", fake_download)
    target = tmp_path / "LocalSearch"
    target.mkdir()
    (target / "LocalSearch.exe").write_bytes(b"old")
    (target / "_internal").mkdir()
    ok, msg = inst.download_and_install(str(target), False, start_app=False)
    assert ok is False
    assert "не збігається" in msg
    assert quiet_installer == []
    assert (target / "LocalSearch.exe").read_bytes() == b"old"


def test_signed_zip_installs_without_touching_foreign_file(quiet_installer, tmp_path, monkeypatch):
    import installer.web_installer as inst

    blob = b"MZ-new"
    zpath = tmp_path / "src.zip"
    _zip_with_exe(zpath, blob)
    data = zpath.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    manifest = {
        "version": "9.9.9",
        "full": {
            "url": "https://github.com/GoodAlex83/LocalSearch/releases/download/v9/update.zip",
            "size": len(data),
            "sha256": digest,
        },
        "checksum": digest,
        "_update_zip_url": "https://github.com/GoodAlex83/LocalSearch/releases/download/v9/update.zip",
    }
    monkeypatch.setattr("app.update.update_channel.fetch_github_update_manifest", lambda config=None: manifest)

    def fake_download(url, dest, progress_callback=None, timeout=600):
        assert "r2.dev" not in url and "cloudflare" not in url
        Path(dest).write_bytes(data)
        return len(data)

    monkeypatch.setattr(inst, "download_http_file", fake_download)
    target = tmp_path / "empty-install"
    ok, msg = inst.download_and_install(str(target), False, start_app=False)
    assert ok is True, msg
    assert (target / "LocalSearch.exe").read_bytes() == blob
    assert quiet_installer  # processes stopped only after the hash matched
    # Success path must not ENABLE/Run the elevated NTFS helper (End/DISABLE only if needed).
    assert not any(
        c and c[0] == "schtasks" and any(a in ("/ENABLE", "/Run") for a in c)
        for c in quiet_installer.hidden
    )


def test_unknown_nonempty_dir_rejected_before_network(quiet_installer, tmp_path, monkeypatch):
    import installer.web_installer as inst

    called = []
    monkeypatch.setattr(
        "app.update.update_channel.fetch_github_update_manifest",
        lambda config=None: called.append(1),
    )
    foreign = tmp_path / "Downloads"
    foreign.mkdir()
    (foreign / "photo.jpg").write_bytes(b"img")
    ok, msg = inst.download_and_install(str(foreign), False, start_app=False)
    assert ok is False
    assert called == []
    assert quiet_installer == []
    assert (foreign / "photo.jpg").is_file()
