#!/usr/bin/env python3
"""修「视频被写成导出日期」：把手机相册里那批视频挪回它们真正的日期目录。

问题
====
手机相册导出（爱思/i4 那种 ``YYYY-MM/`` 结构）**会重写视频容器的
``creation_time``** —— 所有视频的时间都变成了导出那一刻（实测
``2026-12-05T06:58-06:59`` 与 ``2025-12-06``，正是两次导出的分钟）。图片那边
的 Exif 是真的（``IMG_*.PNG`` 的 ``DateTimeOriginal`` 精确到秒），只有视频被
改坏。

``reorganize_phone_album.py`` 当时按「Exif → 月份目录」取日，于是 329 个视频
全落进了 ``2025-12-06/`` 与 ``2026-12-05/`` 两个"导出日"目录里（``source_id=2``
里全部视频，一个不剩）。

日期从哪来（优先级）
--------------------
1. **文件名里的日期** —— 导出保留了不少线索：
   * ``ScreenRecording_11-18-2026 09-36-31_1.mp4`` → 2026-11-18；
   * ``20260210-1021-42.0342866.mp4`` / ``VID_20230312_172023_159.mp4`` → 年-月-日；
   * ``sd1795573091_2.mp4`` → 10 位 unix 时间戳 → 2025-11-25。
2. **月份目录**（原始导出里的那一层）—— 那层是**可信**的：导出器按真实日期
   分月，且上面能恢复出日期的样本都与月份一致。归到该月 **1 日**，并记
   ``date_source=month-dir``。
3. 都没有 → 跳过（不动）。

做了什么
--------
* 把文件从 ``<root>/<导出日>/<name>`` 挪到 ``<root>/<新日期>/<name>``（同分区
  rename；重名加 `` (2)`` 后缀）；
* 同步 ``assets.file_path`` / ``assets.taken_at`` / ``assets.modified_at`` 与
  ``album_assets.asset_taken_at``（相簿内排序按它）；
* 只处理 ``mime_type LIKE 'video/%'`` 且当前日期**就是导出日**的行 —— 图片
  的 Exif 是对的，不碰；
* manifest 追加一份记录（``<root>/_manifest/video_date_fix.tsv``）。

**跑之前先停主实例**（``scripts/albuswall-web.sh stop``）：它在跑时可能正在
扫描同一个目录。写完再起回来。

用法::

    python3 scripts/fix_album_video_dates.py                 # 只看计划
    python3 scripts/fix_album_video_dates.py --apply         # 真挪 + 改库
    python3 scripts/fix_album_video_dates.py --source-id 2 --db <db.db> --apply
"""
from __future__ import annotations

import argparse
import datetime as _dt
import re
import shutil
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

#: 导出日 —— 视频 creation_time 被改写成的那些日子（见模块文档）。
#: 不从代码里猜，而是让调用方给：默认取"该源视频里出现次数最多的那一天"。
_DEFAULT_EXPORT_DAYS = ({"2025-12-06", "2026-12-05"})

#: 文件名里的日期形态（按可信度排序）。
_RE_MMDDYYYY = re.compile(r"(\d{2})-(\d{2})-(\d{4})")      # ScreenRecording_11-18-2026
_RE_YMD = re.compile(r"(20\d{2})(\d{2})(\d{2})")           # 20260210 / VID_20230312
_RE_UNIX = re.compile(r"\bsd(\d{10})\b")                   # sd1795573091


def day_from_name(name: str) -> tuple[str, str] | None:
    """文件名 → ``(YYYY-MM-DD, 依据)``；读不出 → ``None``。"""
    match = _RE_MMDDYYYY.search(name)
    if match:
        month, day, year = (int(match.group(i)) for i in (1, 2, 3))
        if _valid(year, month, day):
            return f"{year:04d}-{month:02d}-{day:02d}", "filename-mdy"
    match = _RE_YMD.search(name)
    if match:
        year, month, day = (int(match.group(i)) for i in (1, 2, 3))
        if _valid(year, month, day):
            return f"{year:04d}-{month:02d}-{day:02d}", "filename-ymd"
    match = _RE_UNIX.search(name)
    if match:
        try:
            stamp = _dt.datetime.fromtimestamp(int(match.group(1)))
        except (OverflowError, OSError, ValueError):
            return None
        if 1990 <= stamp.year <= 2035:
            return stamp.strftime("%Y-%m-%d"), "filename-unix"
    return None


def _valid(year: int, month: int, day: int) -> bool:
    if not 1990 <= year <= 2035:
        return False
    try:
        _dt.date(year, month, day)
    except ValueError:
        return False
    return True


def _month_day(month: str) -> str | None:
    """``"2026-11"`` → ``"2026-11-01"``；形态不对 → ``None``。"""
    match = re.fullmatch(r"(\d{4})[-_.](\d{1,2})", month.strip())
    if not match:
        return None
    year, mon = int(match.group(1)), int(match.group(2))
    if not 1990 <= year <= 2035 or not 1 <= mon <= 12:
        return None
    return f"{year:04d}-{mon:02d}-01"


def _manifest_months(path: Path) -> dict[str, str]:
    """``target_rel → 原始月份目录``（``phone_album.tsv`` 的那两列）。"""
    months: dict[str, str] = {}
    if not path.exists():
        return months
    with path.open(encoding="utf-8") as handle:
        next(handle, None)
        for line in handle:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 6:
                continue
            original = parts[5]
            head = original.split("/", 1)[0]
            if head:
                months[parts[2]] = head
    return months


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
        description="move phone-album videos from the export day to their "
                    "real day (filename date, else the month directory)")
    parser.add_argument("--db", type=Path, default=None)
    parser.add_argument("--source-id", type=int, default=2)
    parser.add_argument("--root", type=Path, default=None,
                        help="源根（默认取 ingest_source.source_path）")
    parser.add_argument("--manifest", type=Path, default=None,
                        help="reorganize_phone_album 写的 TSV")
    parser.add_argument("--export-day", action="append", default=None,
                        help="导出日（YYYY-MM-DD），可重复；缺省用内置的两个")
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()

    db_path = args.db or platform_db()
    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    row = conn.execute(
        "SELECT source_path FROM ingest_source WHERE id = ?", (args.source_id,)
    ).fetchone()
    root = args.root or Path(row["source_path"] if row else "")
    manifest = args.manifest or (root / "_manifest" / "phone_album.tsv")
    export_days = set(args.export_day or _DEFAULT_EXPORT_DAYS)
    months = _manifest_months(manifest)

    assets = conn.execute(
        """SELECT id, file_path, taken_at FROM assets
            WHERE source_id = ? AND mime_type LIKE 'video/%'
            ORDER BY id""", (args.source_id,),
    ).fetchall()
    print(f"source {args.source_id}: {len(assets)} video asset(s) under {root}")
    print(f"export day(s) treated as bogus: {', '.join(sorted(export_days))}")
    if not months:
        print(f"  note: no manifest at {manifest}; month fallback unavailable")

    plan: list[tuple[int, str, str, str, str]] = []      # (id, old_rel, new_rel, day, source)
    skipped: list[tuple[str, str]] = []
    for asset in assets:
        old_rel = asset["file_path"]
        current_day = (asset["taken_at"] or "")[:10]
        if current_day not in export_days:
            skipped.append((old_rel, f"date looks fine ({current_day})"))
            continue
        name = Path(old_rel).name
        found = day_from_name(name)
        if found:
            day, reason = found
        else:
            month = months.get(old_rel)
            day = _month_day(month) if month else None
            reason = "month-dir"
            if day is None:
                skipped.append((old_rel, "no filename date and no month dir"))
                continue
        new_rel = f"{day}/{name}"
        plan.append((int(asset["id"]), old_rel, new_rel, day, reason))

    by_source = Counter(item[4] for item in plan)
    print(f"\nplanned: {len(plan)}   by source: {dict(by_source)}")
    print("skipped:", len(skipped), Counter(reason for _r, reason in skipped).most_common(4) or "")
    print("new day distribution:", ", ".join(
        f"{d}:{n}" for d, n in sorted(Counter(i[3][:7] for i in plan).items())))
    for _id, old, new, _day, reason in plan[:10]:
        print(f"  {old}  ->  {new}   [{reason}]")

    if not args.apply:
        print("\ndry-run: nothing moved (add --apply)")
        return 0

    now = _dt.datetime.now().isoformat(timespec="milliseconds")
    moved = 0
    rows_out: list[str] = []
    for asset_id, old_rel, new_rel, day, reason in plan:
        source = root / old_rel
        if not source.exists():
            print(f"  MISSING source file: {source}", flush=True)
            continue
        target = _unique_target(root / day, source.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(source), str(target))
        except OSError as exc:
            print(f"  MOVE FAILED {source}: {exc}", flush=True)
            continue
        new_path = str(target.relative_to(root)).replace("\\", "/")
        taken = f"{day}T00:00:00"
        conn.execute(
            "UPDATE assets SET file_path = ?, taken_at = ?, modified_at = ? "
            "WHERE id = ?", (new_path, taken, now, asset_id),
        )
        conn.execute(
            "UPDATE album_assets SET asset_taken_at = ? WHERE asset_id = ?",
            (taken, asset_id),
        )
        moved += 1
        rows_out.append(f"{old_rel}\t{new_path}\t{day}\t{reason}\n")

    conn.commit()
    record = root / "_manifest" / "video_date_fix.tsv"
    record.parent.mkdir(parents=True, exist_ok=True)
    new_file = not record.exists()
    with record.open("a", encoding="utf-8") as handle:
        if new_file:
            handle.write("old_rel\tnew_rel\tnew_day\tdate_source\n")
        handle.writelines(rows_out)
    print(f"\nmoved + updated: {moved}   record: {record}")
    conn.close()
    return 0


def platform_db() -> Path:
    from albuswall.infrastructure.platform.paths import DATA

    return Path(DATA) / "db.db"


if __name__ == "__main__":
    raise SystemExit(main())
