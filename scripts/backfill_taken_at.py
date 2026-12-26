#!/usr/bin/env python3
"""回填 ``assets.taken_at``（以及 ``album_assets.asset_taken_at``）。

为什么需要它
============
``taken_at`` 是导入那一刻算好写死的：老版本读 Exif 只遍历 IFD0，而
``DateTimeOriginal`` 住在 Exif 子 IFD(0x8769) 里 —— 于是带拍摄时间的照片在
库里全是 NULL，默认排序（``taken_at IS NULL`` 打头）退化成按 id 排。
导入链路修好之后，**已经入库**的那批行不会自己重算，这个脚本把它们补齐。

口径与 ``service/importer/processing.py::process_candidate`` 同源：
先用 :func:`extract_image_metadata` / :func:`extract_video_metadata` 读文件
自己的时间，读不到再用 :func:`_taken_at_from_path` 从目录名推（``YYYY-MM-DD/``），
都没有就继续留 NULL —— 不猜。**只填空值**，已有值一律不动。

用法::

    python3 scripts/backfill_taken_at.py                     # 只看统计
    python3 scripts/backfill_taken_at.py --apply             # 真写库
    python3 scripts/backfill_taken_at.py --db test_dir/db.db --apply

* 库路径默认取平台数据目录，``--db`` 可以指到别处（``test_dir/`` 之类）；
* 重复跑是幂等的（只填空值是它幂等的原因）；
* 一个事务提交，中途失败什么都不写。
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from albuswall.repositories.utils.exif import (  # noqa: E402
    extract_image_metadata,
    extract_video_metadata,
)
from albuswall.service.importer.processing import (  # noqa: E402
    _taken_at_from_path,
)

VIDEO_SUFFIXES = {
    ".mp4", ".mov", ".m4v", ".3gp", ".mkv", ".avi", ".wmv", ".flv",
    ".webm", ".ts", ".mts", ".m2ts", ".mpg", ".mpeg", ".qt", ".mk3d",
}


def platform_db() -> Path:
    """默认库路径：平台数据目录（唯一的推导源是 ``infrastructure.platform``）。

    不在这里另写一套 ``XDG_DATA_HOME`` + vendor 的分支 —— 漂移了就找不到
    用户的库。文件名取 ``config.ini`` 里 ``[files] db`` 的默认值（``db.db``）。
    """
    from albuswall.infrastructure.platform.paths import DATA

    return Path(DATA) / "db.db"


def resolve_taken_at(abs_path: Path, rel_path: str) -> tuple[str | None, str]:
    """``(taken_at, 依据)``；与导入链路同源。"""
    try:
        if abs_path.suffix.lower() in VIDEO_SUFFIXES:
            meta = extract_video_metadata(abs_path)
        else:
            meta = extract_image_metadata(abs_path)
    except Exception:  # noqa: BLE001 - 单个坏文件不该中断整个回填
        meta = None
    taken = (meta or {}).get("taken_at")
    if taken:
        return str(taken), "file-metadata"
    from_path = _taken_at_from_path(rel_path)
    if from_path:
        return from_path, "path-date"
    return None, "none"


def main() -> int:
    parser = argparse.ArgumentParser(
        description="backfill assets.taken_at from file metadata / path date")
    parser.add_argument("--db", type=Path, default=None, help="db.db 路径")
    parser.add_argument("--apply", action="store_true", help="真的写库")
    parser.add_argument("--workers", type=int, default=8, help="并行度")
    parser.add_argument("--limit", type=int, default=None, help="只处理前 N 行")
    args = parser.parse_args()

    db_path = args.db or platform_db()
    if not db_path.exists():
        print(f"database not found: {db_path}", file=sys.stderr)
        return 2
    print(f"db: {db_path}")

    conn = sqlite3.connect(str(db_path), timeout=30)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT a.id           AS id,
               a.uuid         AS uuid,
               a.file_path    AS file_path,
               a.taken_at     AS taken_at,
               a.source_id    AS source_id,
               s.source_path  AS source_path
          FROM assets a
          LEFT JOIN ingest_source s ON s.id = a.source_id
         WHERE a.taken_at IS NULL
         ORDER BY a.id
        """,
    ).fetchall()
    if args.limit:
        rows = rows[: args.limit]

    print(f"assets with taken_at IS NULL: {len(rows)}")
    if not rows:
        print("nothing to backfill")
        return 0

    jobs = []
    for row in rows:
        base = row["source_path"] or ""
        rel = row["file_path"] or ""
        abs_path = Path(base) / rel if base else Path(rel)
        jobs.append((row["id"], abs_path, rel))

    def work(job):
        asset_id, abs_path, rel = job
        try:
            if not abs_path.exists():
                return asset_id, None, "missing"
        except OSError:
            return asset_id, None, "missing"
        taken, basis = resolve_taken_at(abs_path, rel)
        return asset_id, taken, basis

    updates: list[tuple[str, int]] = []
    basis_counter: Counter[str] = Counter()
    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        for asset_id, taken, basis in pool.map(work, jobs):
            basis_counter[basis] += 1
            if taken:
                updates.append((taken, asset_id))

    for basis, count in sorted(basis_counter.items()):
        print(f"  {basis:14s} {count:8d}")
    print(f"rows to update: {len(updates)}")

    if not args.apply:
        sample = updates[:5]
        if sample:
            print("sample:", ", ".join(f"#{i}->{t}" for t, i in sample))
        print("dry-run: nothing written (add --apply)")
        return 0

    with conn:  # 一个事务
        conn.executemany(
            "UPDATE assets SET taken_at = ? WHERE id = ? AND taken_at IS NULL",
            updates,
        )
        conn.executemany(
            """UPDATE album_assets SET asset_taken_at = ?
                WHERE asset_id = ? AND asset_taken_at IS NULL""",
            updates,
        )
    left = conn.execute(
        "SELECT COUNT(*) FROM assets WHERE taken_at IS NULL").fetchone()[0]
    print(f"written; assets with taken_at IS NULL now: {left}")
    conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
