"""Assemble install-root layout: bootstrap wrappers + version slot + Updater.exe."""

from __future__ import annotations

import argparse
import json
import shutil
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _version() -> str:
    init = (ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
    for line in init.splitlines():
        if line.startswith("__version__"):
            return line.split("=", 1)[1].strip().strip("\"'")
    return "0.0.0"


def assemble(
    *,
    payload_dir: Path,
    wrappers_dir: Path,
    updater_exe: Path,
    out_dir: Path,
    version: str | None = None,
) -> Path:
    ver = version or _version()
    stamp = time.strftime("%Y%m%d%H%M%S")
    slot_id = f"{ver}-{stamp}-{uuid.uuid4().hex[:8]}"

    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)

    slot = out_dir / ".updates" / "slots" / slot_id
    slot.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(payload_dir, slot)

    # Prefer onedir wrapper trees (dist/bootstrap_wrappers/<Name>/), fall back to bare EXE.
    root_internal = out_dir / "_internal"
    for name in ("LocalSearch.exe", "LocalSearchAgent.exe", "LocalSearchIndexer.exe"):
        stem = name[:-4]
        onedir = wrappers_dir / stem
        bare = wrappers_dir / name
        if (onedir / name).is_file():
            shutil.copy2(onedir / name, out_dir / name)
            src_internal = onedir / "_internal"
            if src_internal.is_dir():
                if not root_internal.exists():
                    shutil.copytree(src_internal, root_internal)
                else:
                    for path in src_internal.rglob("*"):
                        rel = path.relative_to(src_internal)
                        dest = root_internal / rel
                        if path.is_dir():
                            dest.mkdir(parents=True, exist_ok=True)
                        else:
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            if not dest.exists():
                                shutil.copy2(path, dest)
        elif bare.is_file():
            shutil.copy2(bare, out_dir / name)
        else:
            raise SystemExit(f"Missing wrapper: {onedir / name} or {bare}")

    if not updater_exe.is_file():
        raise SystemExit(f"Missing Updater.exe: {updater_exe}")
    shutil.copy2(updater_exe, out_dir / "Updater.exe")

    active = {
        "slot": slot_id,
        "version": ver,
        "confirmed": True,
        "previous_slot": slot_id,
        "previous_version": ver,
    }
    active_path = out_dir / ".updates" / "active.json"
    active_path.write_text(
        json.dumps(active, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"[OK] Assembled {out_dir} slot={slot_id}")
    return out_dir


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument(
        "--payload",
        default=str(ROOT / "dist" / "LocalSearch_payload"),
        help="Shared onedir payload from LocalSearch.spec (renamed)",
    )
    p.add_argument(
        "--wrappers",
        default=str(ROOT / "dist" / "bootstrap_wrappers"),
        help="Directory containing bootstrap onedir folders (or bare EXEs)",
    )
    p.add_argument(
        "--updater",
        default=str(ROOT / "dist" / "Updater.exe"),
    )
    p.add_argument(
        "--out",
        default=str(ROOT / "dist" / "LocalSearch"),
    )
    p.add_argument("--version", default="")
    args = p.parse_args(argv)
    assemble(
        payload_dir=Path(args.payload),
        wrappers_dir=Path(args.wrappers),
        updater_exe=Path(args.updater),
        out_dir=Path(args.out),
        version=args.version or None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
