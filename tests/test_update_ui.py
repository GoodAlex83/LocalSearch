"""Update prompt decisions shared by the window and the tray."""

from __future__ import annotations

from app.update.session import (
    UpdateCoordinator,
    cancel_allowed,
    decision_result,
    format_progress,
    read_progress,
    request_cancel,
    search_available,
    ui_version,
)


def test_installed_build_shows_the_confirmed_version():
    assert (
        ui_version(frozen=True, package_version="1.2.9", confirmed="1.2.3", config_version="1.1.9")
        == "1.2.3"
    )
    assert ui_version(frozen=False, package_version="1.2.3", confirmed="9.9.9") == "1.2.3"


def test_dialog_choices_stay_distinct():
    assert decision_result("download") == "accepted"
    assert decision_result("later") == "postponed"
    assert decision_result("skip") == "declined"
    assert decision_result("other") == "error"


def test_second_check_is_rejected_and_skip_is_remembered(tmp_path):
    coordinator = UpdateCoordinator(tmp_path)
    assert coordinator.begin_check() is True
    assert coordinator.begin_check() is False
    coordinator.end_check()
    assert coordinator.decide("skip", "1.2.4") == "declined"
    assert coordinator.is_skipped("1.2.4") is True
    assert coordinator.is_skipped("1.2.5") is False


def test_search_stays_available_until_restart():
    assert search_available("downloading") is True
    assert search_available("ready") is True
    assert search_available("switching") is False
    assert cancel_allowed("downloading") is True
    assert cancel_allowed("switching") is False
    text = format_progress(phase="downloading", transferred=50, total=100, mode="partial")
    assert "50 / 100" in text
    assert "Пошук доступний" in text
    restart = format_progress(phase="switching", transferred=100, total=100, mode="full")
    assert "Потрібен перезапуск" in restart


def test_cancel_is_visible_in_progress(tmp_path):
    request_cancel(tmp_path)
    (tmp_path / "progress.json").write_text(
        '{"phase":"downloading","percent":50,"transferred":50,"total":100,"message":"Завантаження"}',
        encoding="utf-8",
    )
    data = read_progress(tmp_path)
    assert data["transferred"] == 50
    assert cancel_allowed(data["phase"]) is True
    assert search_available(data["phase"]) is True
    assert (tmp_path / "cancel.json").is_file()
