#!/usr/bin/env python3
"""把 ``assets.taken_at`` 统一改成文件夹日期（= 导入规则 ``set_from`` 的回填版）。

为什么需要它
============
``taken_at`` 是导入那一刻算好写死的，而规则
``{"set_from": {"taken_at": "parent_date"}}`` 只对**之后**导入的资产生效。
已经入库的那批不会自己重算 —— 这个脚本把它们按同一口径补齐。

与 ``backfill_taken_at.py`` 的区别（两个脚本回答两个不同的问题）
--------------------------------------------------------------
``backfill_taken_at.py``  只填空值，且**文件自己的时间优先**（Exif / ffprobe
                          读得到就用它）—— 那是"自动兜底"那一路的回填；
本脚本                    **以文件夹日期为准**，覆盖已有的值 —— 那是"规则
                          显式覆盖"那一路的回填。所以它会改掉
                          ``2022-04-25/**`` 里写着 ``2022-04-28`` 的那些行：
                          那正是要"按文件夹归档"时想改掉的东西。

口径只有一份
------------
日期怎么从路径里算出来**不在这里**：用
:func:`albuswall.service.rule_match.day_taken_at`，与导入规则 ``set_from``
的 ``parent_date`` 逐字同源（最深一层 ``YYYY-MM-DD`` 目录、只认真实日期、
年份 1990–2035、时间固定 ``T00:00:00``）。路径里没有日期目录的资产**不动**
（规则也是"取不到就不写"）。

写了哪两张表
------------
* ``assets.taken_at``；``assets`` 上的 ``idx_assets_taken`` 索引跟着走；
* ``album_assets.asset_taken_at`` —— 冗余列，按 ``asset_id`` 全量同步（那条
  索引 ``idx_album_assets_taken`` 就是按它排的，不同步相簿内排序会错）。

用法::

    python3 scripts/backfill_taken_at_from_folder.py              # 只看统计
    python3 scripts/backfill_taken_at_from_folder.py --apply      # 真写库
    python3 scripts/backfill_taken_at_from_folder.py --source-id 1 --apply
    python3 scripts/backfill_taken_at_from_folder.py --db test_dir/data/db.db

**跑之前先停掉主实例**（``scripts/albuswall-web.sh stop``）：它在跑时会持有
连接、可能正在导入，两个写者抢同一个库没有必要。写完再起回来。

* 库路径默认取平台数据目录，``--db`` 可以指到别处；
* 只改**真的不一样**的行，所以重复跑是幂等的（第二次是 0 条）；
* 一个事务提交，中途失败什么都不写。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from albuswall.service.rule_match import day_taken_at  # noqa: E402


def platform_db() -> Path:
    """默认库路径：平台数据目录（唯一的推导源是 ``infrastructure.platform``）。"""
    from albuswall.infrastructure.platform.paths import DATA

    return Path(DATA) / "db.db"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="set assets.taken_at from the folder date (same rule as "
                    "import_rules set_from parent_date)")
    parser.add_argument("--db", type=Path, default=None, help="db.db 路径")
    parser.add_argument("--source-id", type=int, default=None,
                        help="只处理这一个源的资产（默认：全部）")
    parser.add_argument("--apply", action="store_true", help="真的写库")
    parser.add_argument("--day-only", action="store_true",
                        help="只改**日期对不上**的行（同一天的保留它的时分秒）；"
                             "默认与规则 set_from 完全一致：一律写成目录日期")
    parser.add_argument("--limit", type=int, default=None, help="只取出前 N 行处理")
    parser.add_argument("--rare", type=int, default=25,
                        help="dry-run 时最多列几条要改的行")
    args = parser.parse_args()

    db_path = args.db or platform_db()
    if not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    print(f"db: {db_path}")

    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row

    sql = """
        SELECT a.id AS id, a.file_path AS file_path, a.taken_at AS taken_at
          FROM assets a
    """
    params: list[object] = []
    if args.source_id is not None:
        sql += " WHERE a.source_id = ?"
        params.append(int(args.source_id))
    sql += " ORDER BY a.id"
    if args.limit:
        sql += " LIMIT ?"
        params.append(int(args.limit))

    rows = conn.execute(sql, params).fetchall()
    scope = "all sources" if args.source_id is None else f"source {args.source_id}"
    print(f"assets scanned ({scope}): {len(rows)}")

    # 四种去向：要改 / 已经一致 / 无日期目录（不动）/ 原本为空但这次填上
    unchanged = 0
    no_date: list[int] = []
    updates: list[tuple[str, int]] = []
    filled: list[tuple[str, int]] = []
    samples: list[tuple[str, str, str]] = []

    for row in rows:
        day = day_taken_at(row["file_path"] or "")
        if day is None:
            no_date.append(int(row["id"]))
            continue
        current = row["taken_at"]
        if current == day:
            unchanged += 1
            continue
        if args.day_only and current is not None and str(current)[:10] == day[:10]:
            # ``--day-only``：日期已经一致，只是时分秒不同 —— 那不是"日期"
            # 的问题，不动它（保住文件自己的钟点）。
            unchanged += 1
            continue
        if current is None:
            filled.append((day, int(row["id"])))
        else:
            samples.append((row["file_path"], str(current), day))
        updates.append((day, int(row["id"])))

    print(f"  already right      {unchanged:8d}")
    print(f"  no date directory  {len(no_date):8d}   (left untouched)")
    print(f"  rows to update     {len(updates):8d}"
          f"   (of which fill a NULL taken_at: {len(filled)})")

    if samples:
        print("\nchanges (path: taken_at → folder date):")
        for file_path, current, day in samples[: args.rare]:
            print(f"  {file_path}\n      {current}  ->  {day}")
        if len(samples) > args.rare:
            print(f"  … and {len(samples) - args.rare} more")

    if not updates:
        print("nothing to update")
        conn.close()
        return 0

    if not args.apply:
        print("\ndry-run: nothing written (add --apply)")
        conn.close()
        return 0

    with conn:  # 一个事务：资产表 + 相簿冗余列一起提交
        conn.executemany(
            "UPDATE assets SET taken_at = ? WHERE id = ?",
            updates,
        )
        conn.executemany(
            "UPDATE album_assets SET asset_taken_at = ? WHERE asset_id = ?",
            updates,
        )

    changed = Counter(old[:10] for _p, old, _d in samples)
    if changed:
        print("\nthe old dates that got replaced most often:")
        for old, count in changed.most_common(10):
            print(f"  {old}  x{count}")
    print(f"\nwritten: {len(updates)} row(s) in assets (+ album_assets)")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
