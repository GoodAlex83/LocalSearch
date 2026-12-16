"""Windows update installer must not flash console windows."""

from __future__ import annotations

import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.update.updater import PortableUpdater


def test_windows_install_uses_hidden_powershell(tmp_path: Path) -> None:
    base = tmp_path / "app"
    base.mkdir()
    zpath = tmp_path / "update.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("LocalSearch.exe", b"fake")
        zf.writestr("_internal/libssl-3.dll", b"dll")

    updater = PortableUpdater(base_dir=str(base))
    pops: list[tuple] = []

    def fake_popen(args, **kwargs):  # noqa: ANN001, ANN003
        pops.append((list(args), kwargs))
        return MagicMock()

    with (
        patch("app.update.updater.platform.system", return_value="Windows"),
        patch("app.update.updater.subprocess.Popen", side_effect=fake_popen),
        patch("app.update.updater.sys.exit", side_effect=SystemExit),
    ):
        updater.is_windows = True
        try:
            updater.apply_update_and_restart(str(zpath), "LocalSearch.exe")
        except SystemExit:
            pass

    assert len(pops) == 1
    args, kwargs = pops[0]
    assert args[0].lower().endswith("powershell.exe")
    assert "-WindowStyle" in args
    assert "Hidden" in args
    assert "-File" in args
    assert kwargs.get("stdin") is not None
    assert kwargs.get("stdout") is not None
    assert kwargs.get("stderr") is not None
    # No .bat launcher — cmd.exe is what flashed consoles.
    assert not any(str(a).lower().endswith(".bat") for a in args)
    ps1 = Path(args[args.index("-File") + 1])
    text = ps1.read_text(encoding="utf-8")
    assert "Copy-Item" in text
    assert "Start-Process" in text
    assert "cmd.exe" not in text.lower()
    assert "timeout" not in text.lower()
