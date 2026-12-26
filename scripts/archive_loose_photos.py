#!/usr/bin/env python3
"""把散落的图片归进相册库：按日期建目录，交给导入规则。

与 ``archive_loose_videos.py`` 同一套做法（搬进 ``<源根>/<YYYY-MM-DD>/``，
之后 ``source refresh <id>`` 让 ``set_from: {"taken_at": "parent_date"}``
规则把目录日期写进 ``taken_at``），差别只在**日期的三级来源**：

1. **图片自己的 Exif**（含子 IFD 的 ``DateTimeOriginal``，与导入链路同一套
   解析）—— 手机截图那批 537/543 都有；
2. **库里同名文件所在的那一天** —— 给没有 Exif 的图用：文件名被规范化
   （去掉 `` (2)`` / ``(0)`` 这类改名后缀）后，在库里找同名资产，取它的
   ``taken_at``。这批"同名但不同图"的未知图很多是同一台设备同一段时期的，
   同名的日期是最接近的线索（manifest 里记 ``library-name``，可复查）；
3. **文件 mtime** —— 最后的兜底（``mtime``）。

用法::

    python3 scripts/archive_loose_photos.py \
        --target /media/data/album/library/source_phone \
        /mnt/sdb3/saves/phone_screen /mnt/sdb3/saves/phone_landscape_screen \
        /mnt/sdb3/saves/Y_unknown /mnt/sdb3/saves/Z_unknown \
        /mnt/sdb3/saves/Z_unknown_JPG /mnt/sdb3/saves/Z_memes

    ... --apply
"""
from __future__ import annotations

import argparse
import datetime as _dt
import os
import re
import shutil
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from albuswall.common.media import MediaKind, format_for_path  # noqa: E402

_NUM_SUFFIX = re.compile(r"\s*\(\d+\)$")


def _norm_stem(name: str) -> str:
    """``IMG_2102 (2).JPG`` → ``img_2102``；库里因重名改过号的也能对上。"""
    return _NUM_SUFFIX.sub("", Path(name).stem.lower())


def _library_days(db: Path) -> dict[str, str]:
    """规范化 stem → 库内那条资产的日期（取第一条命中的）。"""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    days: dict[str, str] = {}
    for file_path, taken_at in conn.execute("SELECT file_path, taken_at FROM assets"):
        day = (taken_at or "")[:10]
        if day:
            days.setdefault(_norm_stem(file_path), day)
    conn.close()
    return days


def _exif_day(path: Path) -> str | None:
    from albuswall.repositories.utils.exif import extract_image_metadata

    try:
        meta = extract_image_metadata(path) or {}
    except Exception:  # noqa: BLE001
        return None
    taken = meta.get("taken_at")
    return str(taken)[:10] if taken else None


def _mtime_day(path: Path) -> str | None:
    try:
        return _dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d")
    except OSError:
        return None


def _unique_target(directory: Path, name: str) -> Path:
    target = directory / name
    if not target.exists():
        return target
    stem, suffix = Path(name).stem, Path(name).suffix
    index = 2
    while (directory / f"{stem} ({index}){suffix}").exists():
        index += 1
    return directory / f"{stem} ({index}){suffix}"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="archive loose photos into the album tree by date")
    parser.add_argument("sources", nargs="+", type=Path)
    parser.add_argument("--target", type=Path, required=True)
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--manifest", type=Path, default=None)
    args = parser.parse_args()

    if args.db is None:
        from albuswall.infrastructure.platform.paths import DATA

        args.db = Path(DATA) / "db.db"
    manifest = args.manifest or (args.target / "_manifest" / "loose_photos.tsv")

    files = [p for source in args.sources if source.exists()
             for p in sorted(source.rglob("*")) if p.is_file()]
    photos = []
    for path in files:
        fmt = format_for_path(path)
        if fmt is not None and fmt.kind is MediaKind.IMAGE:
            photos.append(path)
    print(f"files: {len(files)}   photos: {len(photos)}")

    lib_days = _library_days(args.db)

    def plan(path: Path):
        day = _exif_day(path)
        if day:
            return path, day, "exif"
        day = lib_days.get(_norm_stem(path.name))
        if day:
            return path, day, "library-name"
        day = _mtime_day(path)
        return path, day, "mtime" if day else "none"

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        planned = list(pool.map(plan, photos))

    by_source = Counter(why for _p, _d, why in planned)
    months = Counter(d[:7] for _p, d, _w in planned if d)
    print(f"date source: {dict(by_source)}")
    print(f"date range: {min(months)} … {max(months)}  ({len(months)} month(s))")
    print("per month:", ", ".join(f"{m}:{n}" for m, n in sorted(months.items())))
    for p, d, why in planned[:10]:
        print(f"  {p.name[:48]:48s} -> {d}  [{why}]")

    if not args.apply:
        print("\ndry-run: nothing moved (add --apply)")
        return 0

    moved = skipped = failed = 0
    rows: list[str] = []
    for path, day, why in planned:
        if not day:
            continue
        directory = args.target / day
        existing = directory / path.name
        if existing.exists() and existing.stat().st_size == path.stat().st_size:
            # 已经搬过（中断后重跑）：内容相同就删源，避免留两份
            try:
                path.unlink()
            except OSError:
                pass
            skipped += 1
            continue
        target = _unique_target(directory, path.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy2(path, target)
            if target.stat().st_size != path.stat().st_size:
                raise OSError("size mismatch after copy")
            path.unlink()
        except OSError as exc:
            failed += 1
            print(f"  FAILED {path}: {exc}", flush=True)
            continue
        moved += 1
        rows.append(f"{target.relative_to(args.target).as_posix()}\t{why}"
                    f"\t{target.stat().st_size}\t{path.parent}\n")

    manifest.parent.mkdir(parents=True, exist_ok=True)
    new_file = not manifest.exists()
    with manifest.open("a", encoding="utf-8") as handle:
        if new_file:
            handle.write("target_rel\tdate_source\tsize\tsource_dir\n")
        handle.writelines(rows)
    print(f"\nmoved: {moved}   skipped(already there): {skipped}   "
          f"failed: {failed}")
    print(f"manifest: {manifest}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
