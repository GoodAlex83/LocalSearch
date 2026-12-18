"""Report onedir / zip sizes and largest entries (before/after slim builds)."""

from __future__ import annotations

import argparse
import os
import zipfile
from pathlib import Path


def dir_size(path: Path) -> tuple[int, int]:
    total = 0
    count = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            fp = Path(root) / name
            try:
                total += fp.stat().st_size
                count += 1
            except OSError:
                pass
    return total, count


def largest_files(path: Path, limit: int = 15) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    for root, _dirs, files in os.walk(path):
        for name in files:
            fp = Path(root) / name
            try:
                items.append((fp.stat().st_size, str(fp.relative_to(path)).replace("\\", "/")))
            except OSError:
                pass
    items.sort(reverse=True)
    return items[:limit]


def zip_report(path: Path, limit: int = 15) -> None:
    with zipfile.ZipFile(path, "r") as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]
        unc = sum(i.file_size for i in infos)
        comp = sum(i.compress_size for i in infos)
        print(f"ZIP {path.name}: files={len(infos)} uncompressed={unc} compressed={comp}")
        top = sorted(infos, key=lambda i: i.compress_size, reverse=True)[:limit]
        for i in top:
            print(f"  {i.compress_size:12d}  {i.filename}")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--dir", default="dist/LocalSearch")
    p.add_argument("--zip", default="update.zip")
    args = p.parse_args()
    d = Path(args.dir)
    if d.is_dir():
        total, count = dir_size(d)
        print(f"DIR {d}: files={count} bytes={total}")
        for size, rel in largest_files(d):
            print(f"  {size:12d}  {rel}")
    z = Path(args.zip)
    if z.is_file():
        zip_report(z)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
