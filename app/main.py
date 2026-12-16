"""GUI entry point: python -m app.main / LocalSearch.exe

Flags:
  --indexer [...]  dispatch to indexer (frozen fallback)
  --show           raise existing instance or start GUI
"""

from __future__ import annotations

import argparse
import sys


def _run_indexer(argv: list[str]) -> int:
    from app.indexer.indexer import main as indexer_main

    return indexer_main(argv)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)

    if "--indexer" in argv:
        rest = [a for a in argv if a != "--indexer"]
        return _run_indexer(rest)

    # Elevated USN helper (scheduled task). Must bypass GUI mutex / Qt.
    if "--mft-daemon" in argv:
        from app.indexer.mft_service import run_daemon

        return run_daemon()

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--help", "-h", action="store_true")
    args, _unknown = parser.parse_known_args(argv)
    if args.help:
        print(
            "LocalSearch GUI\n"
            "  --show        Raise existing window or start\n"
            "  --mft-daemon  Elevated NTFS USN helper (task)\n"
            "  --indexer     Run indexer"
        )
        return 0

    from PySide6.QtWidgets import QApplication

    from app.core.config import load_config
    from app.gui.main_window import MainWindow
    from app.gui.single_instance import (
        SingleInstanceServer,
        ensure_single_gui_instance,
    )
    from app.gui.spotlight_overlay import SpotlightOverlay
    from app.gui.styles import apply_config_appearance, watch_system_theme
    from app.utils.logging_utils import setup_logging

    setup_logging("localsearch.app", logfile="application.log")

    # One GUI only: LocalSearch.exe and pythonw -m app.main share a Windows mutex.
    if not ensure_single_gui_instance():
        return 0

    config = load_config()
    app = QApplication(sys.argv)
    app.setApplicationName("LocalSearch")
    app.setOrganizationName("LocalSearch")
    app.setQuitOnLastWindowClosed(False)
    app.setStyle("Fusion")
    apply_config_appearance(app, config)
    from app.utils.app_icon import apply_app_icon

    apply_app_icon(app)

    window = MainWindow(config)
    apply_app_icon(window)
    overlay = SpotlightOverlay(window, config)
    use_overlay = bool(getattr(config, "overlay_on_hotkey", True))

    def on_system_theme_changed() -> None:
        if (window.config.theme or "").lower() == "system":
            window.apply_theme()

    watch_system_theme(app, on_system_theme_changed)

    def on_show_requested() -> None:
        if getattr(window.config, "overlay_on_hotkey", True):
            overlay.raise_and_focus()
        else:
            window.raise_and_focus()

    server = SingleInstanceServer(app)
    server.start()
    server.show_requested.connect(on_show_requested)

    # First-run / direct launch: full window. Hotkey/--show: compact overlay.
    if not config.first_run_completed:
        window.show()
        window.raise_and_focus()
    elif args.show and use_overlay:
        window.hide()
        overlay.raise_and_focus()
    else:
        window.show()
        window.raise_and_focus()

    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
