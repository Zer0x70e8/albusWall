"""一次性工具：把 test_dir 的库按当前 schema 重建（不做迁移，只搬运数据）。

用法：  .venv/bin/python scripts/rebuild_test_dir_db.py [--dry-run]

背景：仓库不再兼容旧库（见 ``connector.SchemaVersionError``），schema 一变
就必须删库重建。主库里的数据是有价值的（源配置 / 资产行），所以这里按"新
schema 建表 + 旧库逐表搬数据"来做，而不是真的删掉；缓存库是派生数据，直接
按缓存 schema 重新建一个空库。

被新 schema 删掉的旧列（历史上只有 ``ingest_source.target_path``）会被丢弃，
其余任何"旧列在新 schema 里不存在"的情况都会直接报错，要求人工决定。
"""

from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
TEST_DIR = REPO_ROOT / "test_dir"
SQL_DIR = REPO_ROOT / "src" / "albuswall" / "resources" / "sql"
BACKUP_DIR = TEST_DIR / ".db-backup"

#: 按外键依赖顺序复制（父表在前）。
COPY_ORDER = (
    "ingest_source",
    "assets",
    "albums",
    "album_assets",
    "tags",
    "tag_aliases",
    "asset_tags",
    "trash_state",
)

#: 允许被新 schema 丢弃的旧列 —— 加一项就等于承认一次"旧数据不要了"。
DROPPABLE_LEGACY_COLUMNS = {"target_path"}


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]


def _tables(conn: sqlite3.Connection) -> list[str]:
    rows = conn.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    return [row[0] for row in rows]


def _rebuild(
        db_path: Path,
        schema_path: Path,
        *,
        copy_tables: bool,
        dry_run: bool,
) -> dict[str, int]:
    staged = db_path.with_name(db_path.name + ".rebuild")
    if staged.exists():
        staged.unlink()

    new = sqlite3.connect(staged)
    try:
        new.executescript(schema_path.read_text(encoding="utf-8"))
        counts: dict[str, int] = {}

        if copy_tables and db_path.exists():
            old = sqlite3.connect(db_path)
            try:
                for table in COPY_ORDER:
                    old_columns = _columns(old, table)
                    if not old_columns:          # 旧库里没有这张表
                        counts[table] = 0
                        continue
                    new_columns = set(_columns(new, table))
                    dropped = {c for c in old_columns if c not in new_columns}
                    unexpected = dropped - DROPPABLE_LEGACY_COLUMNS
                    if unexpected:
                        raise SystemExit(
                            f"{table}: 旧列 {sorted(unexpected)} 在新 schema 里"
                            f"不存在，需要人工决定怎么处理（不要默默丢数据）。"
                        )
                    if dropped:
                        print(f"  {table}: 丢弃旧列 {sorted(dropped)}")
                    used = [c for c in old_columns if c in new_columns]
                    rows = old.execute(
                        f"SELECT {', '.join(used)} FROM {table}"
                    ).fetchall()
                    placeholders = ", ".join("?" * len(used))
                    new.executemany(
                        f"INSERT OR REPLACE INTO {table} ({', '.join(used)}) "
                        f"VALUES ({placeholders})",
                        rows,
                    )
                    counts[table] = len(rows)
                new.commit()
            finally:
                old.close()

        from albuswall.infrastructure.database.connector import SCHEMA_VERSION

        new.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        new.commit()
        for table in _tables(new):
            counts.setdefault(
                table, new.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            )
    finally:
        new.close()

    if dry_run:
        staged.unlink()
        return counts

    if db_path.exists():
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        shutil.copy2(db_path, BACKUP_DIR / db_path.name)
        for suffix in ("-wal", "-shm"):
            sidecar = db_path.with_name(db_path.name + suffix)
            if sidecar.exists():
                sidecar.unlink()
    staged.replace(db_path)
    return counts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", "--dry-run", action="store_true",
                       help="只建临时库并统计，不替换 test_dir 里的文件")
    args = parser.parse_args(argv)

    sys.path.insert(0, str(REPO_ROOT / "src"))

    print(f"主库  ：{TEST_DIR / 'data' / 'db.db'}")
    main_counts = _rebuild(
        TEST_DIR / "data" / "db.db",
        SQL_DIR / "media_library_schema.sql",
        copy_tables=True,
        dry_run=args.dry_run,
    )
    print(f"  行数: {main_counts}")

    print(f"缓存库：{TEST_DIR / 'cache' / 'cache.db'}（派生数据，重建为空）")
    cache_counts = _rebuild(
        TEST_DIR / "cache" / "cache.db",
        SQL_DIR / "cache_schema.sql",
        copy_tables=False,
        dry_run=args.dry_run,
    )
    print(f"  行数: {cache_counts}")
    print("完成" if not args.dry_run else "完成（dry-run，未改动文件）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
