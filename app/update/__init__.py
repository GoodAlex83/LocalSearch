"""Update package.

Keep this module lightweight: bootstrap wrappers import ``app.update.slots``
and must not pull PySide6/cryptography via eager imports here.
"""

from __future__ import annotations

__all__ = ["PortableUpdater"]


def __getattr__(name: str):
    if name == "PortableUpdater":
        from app.update.updater import PortableUpdater

        return PortableUpdater
    raise AttributeError(name)
