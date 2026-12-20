"""One install lock, no image-name kill, and enough free disk for a full extract."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.bootstrap.launcher import recover_if_needed
from app.update.install_lock import InstallLock, read_lock_pid
from app.update.plan import required_free_bytes
from app.update.slots import write_active


def test_empty_lock_text_has_no_pid():
    assert read_lock_pid("") is None
    assert read_lock_pid("\n\n") is None
    assert read_lock_pid("not-a-pid\n") is None


def test_second_acquire_is_refused_while_the_handle_is_held(tmp_path: Path):
    root = tmp_path / "LocalSearch"
    (root / ".updates").mkdir(parents=True)
    first = InstallLock(root)
    first.acquire()
    try:
        with pytest.raises(RuntimeError, match="вже триває"):
            InstallLock(root).acquire()
    finally:
        first.release()


def test_empty_lock_file_does_not_crash_and_can_be_taken(tmp_path: Path):
    root = tmp_path / "LocalSearch"
    lock = root / ".updates" / "update.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")
    held = InstallLock(root)
    held.acquire()
    try:
        text = lock.read_text(encoding="utf-8")
        assert read_lock_pid(text) is not None
    finally:
        held.release()


def test_live_owner_does_not_lose_the_active_slot(tmp_path: Path):
    root = tmp_path / "LocalSearch"
    previous = root / ".updates" / "slots" / "old"
    previous.mkdir(parents=True)
    (root / ".updates" / "slots" / "new").mkdir()
    write_active(
        root,
        {
            "slot": "new",
            "version": "1.2.4",
            "confirmed": False,
            "previous_slot": "old",
            "previous_version": "1.2.3",
        },
    )
    held = InstallLock(root)
    held.acquire()
    try:
        recover_if_needed(root)
        active = json.loads((root / ".updates" / "active.json").read_text(encoding="utf-8"))
        assert active["slot"] == "new"
        assert active["confirmed"] is False
    finally:
        held.release()


def test_stale_switch_restores_the_previous_slot(tmp_path: Path):
    root = tmp_path / "LocalSearch"
    (root / ".updates" / "slots" / "old").mkdir(parents=True)
    write_active(
        root,
        {
            "slot": "new",
            "version": "1.2.4",
            "confirmed": False,
            "previous_slot": "old",
            "previous_version": "1.2.3",
        },
    )
    (root / ".updates" / "update.lock").write_text("not-a-pid\n", encoding="utf-8")
    recover_if_needed(root)
    active = json.loads((root / ".updates" / "active.json").read_text(encoding="utf-8"))
    assert active["slot"] == "old"
    assert active["confirmed"] is True


def test_full_update_reserves_more_than_the_published_zip_pair():
    download = 111_278_146
    unpacked = 226_134_611
    need = required_free_bytes(download, unpacked)
    assert need > download + unpacked
    assert need > download + download + 64 * 1024 * 1024


def test_updater_does_not_taskkill_by_image_name(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from app.update import updater_main

    calls: list[list[str]] = []

    def run(cmd, **kwargs):
        calls.append([str(part) for part in cmd])

    monkeypatch.setattr(updater_main.subprocess, "run", run)
    updater_main._kill_install_processes(tmp_path)
    assert calls == []


def test_ready_flag_before_the_event_loop_is_rejected():
    from app.update.probe import dump_ready, probe_should_publish, ready_document, ready_is_accepted

    assert probe_should_publish(
        loop_started=False, window_ready=True, ipc_ready=True, db_ready=True
    ) is False
    old = "txn-1\n1.2.4\n12345\n"
    assert ready_is_accepted(old, transaction="txn-1", version="1.2.4", slot="slot-a", pid=10) is False
    early = dump_ready(
        ready_document(
            transaction="txn-1",
            version="1.2.4",
            slot="slot-a",
            pid=10,
            loop_started=True,
            window_ready=False,
            ipc_ready=True,
            db_ready=True,
        )
    )
    assert ready_is_accepted(early, transaction="txn-1", version="1.2.4", slot="slot-a", pid=10) is False


def test_ready_flag_accepts_only_a_live_matching_start():
    from app.update.probe import dump_ready, ready_document, ready_is_accepted

    text = dump_ready(
        ready_document(
            transaction="txn-1",
            version="1.2.4",
            slot="slot-a",
            pid=42,
            loop_started=True,
            window_ready=True,
            ipc_ready=True,
            db_ready=True,
        )
    )
    assert ready_is_accepted(text, transaction="txn-1", version="1.2.4", slot="slot-a", pid=42)
    assert ready_is_accepted(text, transaction="txn-1", version="1.2.4", slot="slot-a", pid=7) is False
    assert ready_is_accepted(text, transaction="other", version="1.2.4", slot="slot-a", pid=42) is False


def test_database_check_does_not_create_a_file(tmp_path: Path):
    import sqlite3

    from app.update.probe import database_is_available

    missing = tmp_path / "missing.db"
    assert database_is_available(missing) is False
    assert not missing.exists()
    present = tmp_path / "file_cache.db"
    with sqlite3.connect(present) as conn:
        conn.execute("create table files (id integer)")
    assert database_is_available(present) is True


def test_probe_resolves_database_when_updater_omits_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import sqlite3

    from app.update.probe import database_ready_for_probe, resolve_probe_database

    profile = tmp_path / "profile"
    db = profile / "LocalSearch" / "data" / "file_cache.db"
    db.parent.mkdir(parents=True)
    with sqlite3.connect(db) as conn:
        conn.execute("create table files (id integer)")
    cfg = profile / "LocalSearch" / "config.json"
    cfg.write_text(
        json.dumps({"database_path": str(db)}),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOCALAPPDATA", str(profile))
    assert resolve_probe_database("") == str(db)
    assert database_ready_for_probe("", attempts=1, delay_s=0) is True
    assert database_ready_for_probe(None, attempts=1, delay_s=0) is True


def test_probe_allows_missing_database_on_fresh_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from app.update.probe import database_ready_for_probe

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "empty-profile"))
    assert database_ready_for_probe("", attempts=1, delay_s=0) is True


def test_failed_probe_restores_previous_slot(tmp_path: Path):
    from app.update.updater_main import restore_previous_activation

    root = tmp_path / "LocalSearch"
    (root / ".updates" / "slots" / "old").mkdir(parents=True)
    (root / ".updates" / "slots" / "new").mkdir()
    write_active(
        root,
        {
            "slot": "new",
            "version": "1.2.4",
            "confirmed": False,
            "previous_slot": "old",
            "previous_version": "1.2.3",
        },
    )
    assert restore_previous_activation(
        root, {"previous_slot": "old", "previous_version": "1.2.3"}
    ) == "restored"
    active = json.loads((root / ".updates" / "active.json").read_text(encoding="utf-8"))
    assert active["slot"] == "old"
    assert active["confirmed"] is True


def test_failed_first_install_clears_unconfirmed_activation(tmp_path: Path):
    from app.update.updater_main import restore_previous_activation

    root = tmp_path / "LocalSearch"
    (root / ".updates").mkdir(parents=True)
    write_active(root, {"slot": "new", "version": "1.2.4", "confirmed": False})
    assert restore_previous_activation(root, {}) == "cleared"
    assert not (root / ".updates" / "active.json").exists()


def test_cleanup_error_keeps_the_confirmed_slot(tmp_path: Path):
    from app.update.updater_main import finalize_confirmed, switch_active

    root = tmp_path / "LocalSearch"
    (root / ".updates").mkdir(parents=True)

    def switch() -> None:
        switch_active(
            root,
            previous_slot="old",
            previous_version="1.2.3",
            target_slot="new",
            version="1.2.4",
            confirmed=True,
        )

    def cleanup() -> None:
        raise OSError("blob locked")

    finalize_confirmed(switch, cleanup)
    active = json.loads((root / ".updates" / "active.json").read_text(encoding="utf-8"))
    assert active["slot"] == "new"
    assert active["confirmed"] is True


def test_busy_database_postpones_the_switch(tmp_path: Path):
    import sqlite3

    from app.update.quiesce import wait_until_quiet

    database = tmp_path / "file_cache.db"
    held = sqlite3.connect(database)
    held.execute("BEGIN IMMEDIATE")
    try:
        assert (
            wait_until_quiet(
                database=database,
                queue=None,
                timeout_s=0.4,
                sleep=lambda _seconds: None,
            )
            == "postpone"
        )
    finally:
        held.close()
    assert wait_until_quiet(database=database, queue=None, timeout_s=1) == "ready"


def test_growing_queue_postpones_the_switch(tmp_path: Path):
    from app.update.quiesce import wait_until_quiet

    queue = tmp_path / "usn_queue.jsonl"
    queue.write_text('{"op":"upsert"}\n', encoding="utf-8")

    def grow(_seconds: float) -> None:
        with queue.open("a", encoding="utf-8") as handle:
            handle.write('{"op":"upsert"}\n')

    assert (
        wait_until_quiet(database=None, queue=queue, timeout_s=1, sleep=grow)
        == "postpone"
    )


def test_every_unconfirmed_phase_rolls_back(tmp_path: Path):
    from app.update.journal import load_journal, new_journal
    from app.update.updater_main import apply_phase_failure, remember_running

    phases = ["downloading", "verified", "assembling", "ready", "switching", "probing"]
    for phase in phases:
        root = tmp_path / phase
        (root / ".updates" / "slots" / "old").mkdir(parents=True)
        work = root / ".updates" / "work_phase"
        journal = remember_running(
            new_journal(
                version="1.2.4",
                mode="partial",
                previous_slot="old",
                target_slot="new",
            ),
            gui=True,
            agent=False,
            helper=False,
        )
        journal["previous_version"] = "1.2.3"
        write_active(
            root,
            {
                "slot": "new",
                "version": "1.2.4",
                "confirmed": False,
                "previous_slot": "old",
                "previous_version": "1.2.3",
            },
        )
        assert apply_phase_failure(root, work, journal, phase) == "rollback"
        active = json.loads((root / ".updates" / "active.json").read_text(encoding="utf-8"))
        assert active["slot"] == "old"
        assert active["confirmed"] is True
        saved = load_journal(work)
        assert saved is not None
        assert saved["failed_phase"] == phase
        assert saved["was_running"] == {"gui": True, "agent": False, "helper": False}


def test_confirmed_phase_is_kept(tmp_path: Path):
    from app.update.updater_main import apply_phase_failure

    root = tmp_path / "kept"
    (root / ".updates").mkdir(parents=True)
    work = root / ".updates" / "work_done"
    write_active(root, {"slot": "new", "version": "1.2.4", "confirmed": True})
    assert apply_phase_failure(root, work, {"previous_slot": "old"}, "confirmed") == "keep"
    active = json.loads((root / ".updates" / "active.json").read_text(encoding="utf-8"))
    assert active["slot"] == "new"
    assert active["confirmed"] is True


def test_install_does_not_kill_processes_by_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import installer.web_installer as inst

    calls: list[object] = []
    monkeypatch.setattr(inst, "_run_hidden", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(inst, "_exe_is_locked", lambda path: False)
    inst._kill_app_processes(str(tmp_path))
    monkeypatch.setattr(inst, "_exe_is_locked", lambda path: True)
    with pytest.raises(PermissionError, match="ще відкритий"):
        inst._kill_app_processes(str(tmp_path))
    assert calls == []


def test_quit_command_is_not_a_show_command():
    from app.gui.single_instance import is_quit_command

    assert is_quit_command(b"QUIT\n") is True
    assert is_quit_command(b"SHOW\n") is False
    assert is_quit_command(b"SHOW\nQUIT\n") is False


def test_bootstrap_list_includes_root_internal_without_a_new_field(tmp_path: Path):
    import build_release
    from app.update.manifest import validate_manifest_structure

    root = tmp_path / "LocalSearch"
    (root / "_internal").mkdir(parents=True)
    (root / "_internal" / "python311.dll").write_bytes(b"dll")
    slot = root / ".updates" / "slots" / "1"
    slot.mkdir(parents=True)
    (slot / "hidden.bin").write_bytes(b"no")
    for name in build_release.BOOTSTRAP_NAMES:
        (root / name).write_bytes(b"MZ" + name.encode("ascii"))

    rows = build_release.inventory_bootstrap(root)
    paths = [row["path"] for row in rows]
    assert set(build_release.BOOTSTRAP_NAMES) <= set(paths)
    assert "_internal/python311.dll" in paths
    assert all(".updates" not in path for path in paths)

    sample = next(row for row in rows if row["path"] == "_internal/python311.dll")
    manifest = {
        "schema_version": 2,
        "version": "1.2.4",
        "repository": "GoodAlex83/LocalSearch",
        "bootstrap_protocol": 1,
        "files": [
            {
                "path": "LocalSearch.exe",
                "size": sample["size"],
                "sha256": sample["sha256"],
                "url": "https://github.com/GoodAlex83/LocalSearch/releases/download/v1.2.4/a.bin",
            }
        ],
        "bootstrap_files": [
            {
                "path": sample["path"],
                "size": sample["size"],
                "sha256": sample["sha256"],
                "url": "https://github.com/GoodAlex83/LocalSearch/releases/download/payload/a.bin",
            }
        ],
        "full": {
            "url": "https://github.com/GoodAlex83/LocalSearch/releases/download/v1.2.4/update.zip",
            "size": 10,
            "sha256": "ab" * 32,
        },
    }
    trusted = validate_manifest_structure(manifest)
    assert "installer_components" not in trusted
    assert trusted["bootstrap_files"][0]["path"] == "_internal/python311.dll"


def test_send_local_quit_reaches_qt_local_server():
    import os
    import threading
    import time

    if os.name != "nt":
        pytest.skip("Windows named pipe IPC")

    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtNetwork import QLocalServer
    from PySide6.QtWidgets import QApplication

    from app.gui.single_instance import is_quit_command
    from app.update.ipc import send_local_quit

    app = QApplication.instance() or QApplication([])
    name = f"LocalSearchQuitTest-{os.getpid()}-{time.time_ns()}"
    QLocalServer.removeServer(name)
    server = QLocalServer()
    assert server.listen(name)
    received: list[bool] = []

    def on_conn() -> None:
        while server.hasPendingConnections():
            sock = server.nextPendingConnection()
            if sock is None:
                continue
            sock.waitForReadyRead(1000)
            data = bytes(sock.readAll())
            if is_quit_command(data):
                received.append(True)
            sock.disconnectFromServer()

    server.newConnection.connect(on_conn)
    sent: list[bool] = []

    def sender() -> None:
        sent.append(send_local_quit(name, timeout_ms=2000))

    thread = threading.Thread(target=sender, daemon=True)
    thread.start()
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline and not received:
        app.processEvents()
        time.sleep(0.01)
    thread.join(timeout=2)
    server.close()
    assert sent == [True]
    assert received == [True]


def test_launch_updated_app_closes_old_then_starts_new_gui_and_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from app.update import updater_main

    root = tmp_path / "LocalSearch"
    slot = root / ".updates" / "slots" / "1.2.8"
    slot.mkdir(parents=True)
    gui = slot / "LocalSearch.exe"
    agent = slot / "LocalSearchAgent.exe"
    gui.write_bytes(b"gui")
    agent.write_bytes(b"agent")

    order: list[tuple[str, object]] = []

    def fake_shutdown(target_root, *, stop_agent=True, timeout_s=8.0):
        order.append(("shutdown", (target_root, stop_agent)))
        return True

    def fake_popen(argv, **kwargs):
        order.append(("popen", list(argv)))

        class _Proc:
            pass

        return _Proc()

    monkeypatch.setattr("app.update.ipc.request_graceful_shutdown", fake_shutdown)
    monkeypatch.setattr(updater_main.subprocess, "Popen", fake_popen)

    updater_main.launch_updated_app(root, slot, also_start_agent=False)
    assert order[0][0] == "shutdown"
    assert order[1] == ("popen", [str(gui)])
    assert order[2] == ("popen", [str(agent)])


def test_installer_sends_graceful_quit_when_exe_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import installer.web_installer as inst

    state = {"locked": True, "quit_calls": 0}
    run_calls: list[object] = []

    def fake_locked(_path: str) -> bool:
        return state["locked"]

    def fake_quit(name: str, *, timeout_ms: int = 1000) -> bool:
        state["quit_calls"] += 1
        state["locked"] = False
        return True

    monkeypatch.setattr(inst, "_exe_is_locked", fake_locked)
    monkeypatch.setattr(inst, "_run_hidden", lambda *a, **k: run_calls.append(a))
    monkeypatch.setattr("app.update.ipc.send_local_quit", fake_quit)

    inst._kill_app_processes(str(tmp_path))
    assert state["quit_calls"] >= 1
    assert run_calls == []
