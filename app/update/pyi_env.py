"""Sanitize PyInstaller private env when spawning an independent frozen EXE."""

from __future__ import annotations

import os
from typing import Mapping


def env_for_independent_frozen(
    base: Mapping[str, str] | None = None,
    *,
    extra: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy env for a new top-level frozen process (not a worker via sys.executable).

    PyInstaller onefile children require ``_PYI_APPLICATION_HOME_DIR``. When an
    old process overwrites LocalSearch.exe in place and relaunches it while still
    exporting ``_PYI_ARCHIVE_FILE`` for that same path, the new onefile bootloader
    treats itself as a child and crashes with that missing-var error. Resetting
    the private ``_PYI_*`` vars (and setting ``PYINSTALLER_RESET_ENVIRONMENT``)
    forces a clean top-level start.
    """
    env = dict(os.environ if base is None else base)
    for k in [k for k in env if k.startswith("_PYI_")]:
        env.pop(k, None)
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    if extra:
        env.update({str(k): str(v) for k, v in extra.items()})
    return env
