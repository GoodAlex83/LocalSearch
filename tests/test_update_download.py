"""Resumable downloads stay on one release and do not treat a failed launch as success."""

from __future__ import annotations

import hashlib

import pytest

from app.update.plan import FileNeed, UpdatePlan
from app.update.transfer import (
    MissingBlob,
    download_verified,
    full_zip_fallback,
    pause_after,
    start_updater_process,
)
from app.update.updater_main import download_plan_files


def test_copy_file_hashed_reads_source_once(tmp_path):
    from app.update.hashing import copy_file_hashed

    src = tmp_path / "src.bin"
    dst = tmp_path / "dst.bin"
    payload = b"abc" * 1000
    src.write_bytes(payload)
    digest = copy_file_hashed(src, dst)
    assert dst.read_bytes() == payload
    assert digest == hashlib.sha256(payload).hexdigest()


def test_partial_file_resumes_and_a_finished_file_is_not_downloaded_again(tmp_path):
    payload = b"hello-world"
    digest = hashlib.sha256(payload).hexdigest()
    dest = tmp_path / digest
    part = tmp_path / (digest + ".part")
    part.write_bytes(payload[:4])
    calls = {"n": 0}

    def fetch(url: str, have: int):
        calls["n"] += 1
        assert have == 4
        return 206, payload[4:]

    download_verified(url="https://example.invalid/blob", dest=dest, size=len(payload), sha256=digest, fetch=fetch, sleep=lambda _s: None)
    assert dest.read_bytes() == payload
    assert not part.exists()
    download_verified(url="https://example.invalid/blob", dest=dest, size=len(payload), sha256=digest, fetch=fetch, sleep=lambda _s: None)
    assert calls["n"] == 1


def test_bad_hash_does_not_publish_the_file(tmp_path):
    dest = tmp_path / "blob"
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        download_verified(
            url="https://example.invalid/blob",
            dest=dest,
            size=4,
            sha256="ab" * 32,
            fetch=lambda url, have: (200, b"nope"),
            sleep=lambda _s: None,
        )
    assert not dest.exists()


def test_rate_limit_retries_and_forbidden_does_not(tmp_path):
    from app.update.transfer import retry_after_seconds

    assert pause_after(403, 0) is None
    assert pause_after(404, 0) is None
    assert pause_after(429, 1) == 2
    assert retry_after_seconds({"Retry-After": "12"}) == 12.0
    sleeps: list[float] = []
    payload = b"abcd"
    digest = hashlib.sha256(payload).hexdigest()
    state = {"n": 0}

    def fetch(url: str, have: int):
        state["n"] += 1
        if state["n"] == 1:
            return 429, b""
        return 200, payload

    download_verified(
        url="https://example.invalid/blob",
        dest=tmp_path / "ok",
        size=4,
        sha256=digest,
        fetch=fetch,
        sleep=sleeps.append,
    )
    assert sleeps == [1.0]
    with pytest.raises(RuntimeError, match="403"):
        download_verified(
            url="https://example.invalid/blob",
            dest=tmp_path / "denied",
            size=4,
            sha256=digest,
            fetch=lambda url, have: (403, b""),
            sleep=sleeps.append,
        )
    assert sleeps == [1.0]


def test_403_with_retry_after_waits_once(tmp_path):
    payload = b"abcd"
    digest = hashlib.sha256(payload).hexdigest()
    state = {"n": 0}
    sleeps: list[float] = []

    def fetch(url: str, have: int):
        state["n"] += 1
        if state["n"] == 1:
            return 403, b"", {"Retry-After": "3"}
        return 200, payload, {}

    download_verified(
        url="https://example.invalid/blob",
        dest=tmp_path / "ok",
        size=4,
        sha256=digest,
        fetch=fetch,
        sleep=sleeps.append,
    )
    assert sleeps == [3.0]
    assert (tmp_path / "ok").read_bytes() == payload


def test_missing_blob_offers_the_same_release_full_zip(tmp_path):
    offer = full_zip_fallback("1.2.4", 99, "https://github.com/GoodAlex83/LocalSearch/releases/download/v1.2.4/update.zip")
    assert offer["version"] == "1.2.4"
    plan = UpdatePlan(
        version="1.2.4",
        mode="partial",
        manifest={"full": {"url": offer["url"], "size": 99, "sha256": "ab" * 32}},
        to_fetch=[
            FileNeed(
                path="_internal/missing.dll",
                size=4,
                sha256="cd" * 32,
                url="https://github.com/GoodAlex83/LocalSearch/releases/download/v1.2.4/missing.bin",
                reason="missing",
            )
        ],
        full_bytes=99,
    )

    def boom(url, dest, *, size, sha256):
        raise MissingBlob(url)

    import app.update.transfer as transfer

    original = transfer.download_verified
    transfer.download_verified = boom  # type: ignore[assignment]
    try:
        with pytest.raises(RuntimeError, match="релізі 1.2.4") as caught:
            download_plan_files(plan, tmp_path / "work")
    finally:
        transfer.download_verified = original
    assert "99 байт" in str(caught.value)
    assert "1.2.5" not in str(caught.value)


def test_cancel_stops_before_the_next_file(tmp_path):
    from app.update.session import request_cancel

    work = tmp_path / "work"
    work.mkdir()
    request_cancel(work)
    plan = UpdatePlan(
        version="1.2.4",
        mode="partial",
        manifest={},
        to_fetch=[
            FileNeed(
                path="_internal/a.dll",
                size=4,
                sha256="ab" * 32,
                url="https://example.invalid/a.bin",
                reason="missing",
            )
        ],
        download_bytes=4,
    )
    with pytest.raises(RuntimeError, match="скасовано"):
        download_plan_files(plan, work)
    assert not (work / "blobs" / ("ab" * 32)).exists()


def test_launch_leaves_this_process_running(tmp_path, monkeypatch):
    from app.update.updater import PortableUpdater

    (tmp_path / "Updater.exe").write_bytes(b"MZ")
    started = {}

    class Alive:
        def poll(self):
            return None

    def fake_start(argv, **kwargs):
        started["argv"] = argv
        return Alive()

    monkeypatch.setattr("app.update.transfer.start_updater_process", fake_start)
    updater = PortableUpdater(config={}, base_dir=str(tmp_path))
    plan = UpdatePlan(version="1.2.4", mode="partial", manifest={}, download_bytes=8, full_bytes=8)
    work = updater.launch_updater(plan)
    assert work.is_dir()
    assert (work / "plan.json").is_file()
    assert started["argv"][0].endswith("Updater.exe")
    assert "--work-dir" in started["argv"]


def test_resume_reuses_unfinished_work(tmp_path, monkeypatch):
    from app.update.updater import PortableUpdater

    (tmp_path / "Updater.exe").write_bytes(b"MZ")
    old = tmp_path / "update_old"
    old.mkdir()
    (old / "blobs").mkdir()
    (old / "blobs" / ("ab" * 32)).write_bytes(b"data")
    (old / "plan.json").write_text(
        '{"version":"1.2.4","mode":"partial","manifest":{}}',
        encoding="utf-8",
    )
    (old / "progress.json").write_text(
        '{"phase":"downloading","percent":40}',
        encoding="utf-8",
    )
    started = {}

    class Alive:
        def poll(self):
            return None

    monkeypatch.setattr(
        "app.update.transfer.start_updater_process",
        lambda argv, **kwargs: started.setdefault("argv", argv) or Alive(),
    )
    updater = PortableUpdater(config={}, base_dir=str(tmp_path))
    plan = UpdatePlan(version="1.2.4", mode="partial", manifest={}, download_bytes=4, full_bytes=4)
    work = updater.launch_updater(plan)
    assert work == old
    assert "--resume" in started["argv"]


def test_updater_launch_failure_is_not_success():
    import app.update.transfer as transfer

    with pytest.raises(RuntimeError, match="Не вдалося запустити"):
        start_updater_process(["Z:\\no\\Updater.exe"])

    class Dead:
        def __init__(self, *args, **kwargs):
            self.returncode = 1

        def poll(self):
            return 1

    original = transfer.subprocess.Popen
    transfer.subprocess.Popen = Dead  # type: ignore[assignment]
    try:
        with pytest.raises(RuntimeError, match="завершився"):
            start_updater_process(["Updater.exe"])
    finally:
        transfer.subprocess.Popen = original


def test_download_verified_streams_chunks_and_reports_progress(tmp_path, monkeypatch) -> None:
    import io

    payload = b"0123456789abcdef" * 5
    digest = hashlib.sha256(payload).hexdigest()
    dest = tmp_path / "streamed.bin"
    seen: list[int] = []

    class FakeResp:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self, n=None):
            if n is None or n <= 0:
                raise AssertionError("Expected positive chunk size for streaming read")
            return self._buf.read(n)

    monkeypatch.setattr(
        "app.update.transfer.urllib.request.urlopen",
        lambda _req, timeout=120: FakeResp(payload),
    )

    download_verified(
        url="https://example.invalid/stream.bin",
        dest=dest,
        size=len(payload),
        sha256=digest,
        chunk_size=16,
        on_progress=lambda cur, _total: seen.append(cur),
    )
    assert dest.read_bytes() == payload
    assert len(seen) >= 4
    assert seen == sorted(seen)
    assert seen[-1] == len(payload)


def test_download_plan_files_emits_incremental_progress(tmp_path, monkeypatch) -> None:
    import io

    import app.update.transfer as transfer

    payload = b"A" * 1024
    digest = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(transfer, "CHUNK_SIZE", 128)

    class FakeResp:
        status = 200
        headers = {"Content-Length": str(len(payload))}

        def __init__(self, data: bytes) -> None:
            self._buf = io.BytesIO(data)

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self, n=None):
            if n is None or n <= 0:
                raise AssertionError("Expected positive chunk size")
            return self._buf.read(n)

    monkeypatch.setattr(
        "app.update.transfer.urllib.request.urlopen",
        lambda _req, timeout=120: FakeResp(payload),
    )

    plan = UpdatePlan(
        version="1.2.5",
        mode="partial",
        manifest={},
        to_fetch=[
            FileNeed(
                path="app.bin",
                size=len(payload),
                sha256=digest,
                url="https://example.invalid/app.bin",
                reason="missing",
            )
        ],
        download_bytes=len(payload),
    )
    percents: list[int] = []
    download_plan_files(
        plan,
        tmp_path / "work",
        on_progress=lambda _phase, pct, _msg, _cur, _total: percents.append(pct),
    )
    intermediate = [p for p in percents if 5 < p < 74]
    assert len(intermediate) >= 2
    assert percents[-1] == 74
    assert (tmp_path / "work" / "blobs" / digest).read_bytes() == payload
