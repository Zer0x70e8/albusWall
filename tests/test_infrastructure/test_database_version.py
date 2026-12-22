# test_database_version: schema 版本闸门、迁移脚本、元数据、缓存库重建。

"""版本契约：库比代码旧就升级（并打印警告），比代码新就拒绝，缓存库只管重建。

这个模块钉住 ``connector`` 的版本策略本身：

* 新建库盖 ``PRAGMA user_version`` = ``SCHEMA_VERSION``，并写 ``schema_meta``
  元数据（schema_version / created_at / schema_updated_at / app_version）；
* 重开一个当前版本的库**不会**刷新元数据时间戳（没升级就是没升级）；
* 旧库按 ``v{旧}_to_v{新}.py`` 一步步升级，每一步一个事务、失败整步回滚，
  每次升级都打印 WARNING 并记进 ``schema_migrations``；
* 缺迁移脚本 = ``MigrationPathError``（不猜、不跳版本）；
* 库比代码新 = ``SchemaVersionError``（不提供降级）；
* 缓存库有**自己的**版本号，版本对不上就整份删掉重建（并打印警告），
  不写迁移脚本。
"""

from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

from albuswall import __version__
from albuswall.infrastructure.database.connector import (
    CACHE_SCHEMA_FILE,
    CACHE_SCHEMA_VERSION,
    DEFAULT_SCHEMA_FILE,
    META_KEY_APP_VERSION,
    META_KEY_CREATED_AT,
    META_KEY_SCHEMA_UPDATED_AT,
    META_KEY_SCHEMA_VERSION,
    META_TABLE,
    MIGRATION_HISTORY_TABLE,
    SCHEMA_VERSION,
    Connector,
    MigrationError,
    MigrationPathError,
    SchemaVersionError,
)
from albuswall.infrastructure.database.migrations import (
    Migration,
    discover,
    plan,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: connector 用的 logger 名（``getLogger(__package__)``），caplog 按它取记录。
LOGGER_NAME = "albuswall.infrastructure.database"


@pytest.fixture(autouse=True)
def clean_initialized_dbs():
    """``Connector._initialized_dbs`` 是进程级记忆，清干净免得跨用例串味。"""
    Connector._initialized_dbs.clear()
    yield
    Connector._initialized_dbs.clear()


def _version(path: Path) -> int:
    conn = sqlite3.connect(path)
    try:
        return int(conn.execute("PRAGMA user_version").fetchone()[0])
    finally:
        conn.close()


def _set_version(path: Path, version: int) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute(f"PRAGMA user_version = {version}")
        conn.commit()
    finally:
        conn.close()


def _meta(conn: sqlite3.Connection) -> dict[str, str]:
    rows = conn.execute(f"SELECT key, value FROM {META_TABLE}").fetchall()
    return {row["key"]: row["value"] for row in rows}


def _columns(conn: sqlite3.Connection, table: str) -> list[str]:
    return [row["name"] for row in conn.execute(f"PRAGMA table_info({table})")]


def _write_migration(directory: Path, name: str, body: str) -> None:
    """放一个迁移脚本：``body`` 写 ``upgrade(conn)`` 的函数体。"""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        "def upgrade(conn):\n" + body, encoding="utf-8"
    )


def _main_connector(db_path: Path, **kwargs) -> Connector:
    return Connector(db_path, schema_file=DEFAULT_SCHEMA_FILE, **kwargs)


def _cache_connector(db_path: Path) -> Connector:
    return Connector(
        db_path,
        schema_file=CACHE_SCHEMA_FILE,
        schema_version=CACHE_SCHEMA_VERSION,
        rebuild_on_mismatch=True,
    )


# --------------------------------------------------------------- 新建 / 重开
def test_fresh_database_stamps_version_and_metadata(tmp_path: Path):
    db_path = tmp_path / "db.db"
    connector = _main_connector(db_path)
    conn = connector.connect()
    try:
        assert SCHEMA_VERSION == 1
        assert _version(db_path) == SCHEMA_VERSION
        meta = _meta(conn)
        assert meta[META_KEY_SCHEMA_VERSION] == str(SCHEMA_VERSION)
        assert meta[META_KEY_APP_VERSION] == __version__
        assert meta[META_KEY_CREATED_AT]
        assert meta[META_KEY_SCHEMA_UPDATED_AT]
        # 建库不是迁移：历史表为空
        rows = conn.execute(f"SELECT * FROM {MIGRATION_HISTORY_TABLE}").fetchall()
        assert rows == []
    finally:
        connector.close()


def test_reopening_current_database_does_not_refresh_metadata(tmp_path: Path):
    db_path = tmp_path / "db.db"
    connector = _main_connector(db_path)
    conn = connector.connect()
    before = _meta(conn)
    connector.close()

    # 新的进程 / 新的 Connector 再打开同一个库
    Connector._initialized_dbs.clear()
    reopened = _main_connector(db_path)
    conn = reopened.connect()
    try:
        assert _version(db_path) == SCHEMA_VERSION
        assert _meta(conn) == before, "没升级就不该改元数据时间戳"
    finally:
        reopened.close()


# ------------------------------------------------------------------ 拒绝启动
def test_newer_database_is_refused(tmp_path: Path):
    db_path = tmp_path / "db.db"
    connector = _main_connector(db_path)
    connector.connect()
    connector.close()
    Connector._initialized_dbs.clear()

    _set_version(db_path, SCHEMA_VERSION + 5)
    with pytest.raises(SchemaVersionError) as excinfo:
        _main_connector(db_path).connect()

    assert excinfo.value.found == SCHEMA_VERSION + 5
    assert excinfo.value.expected == SCHEMA_VERSION
    assert _version(db_path) == SCHEMA_VERSION + 5, "拒绝启动的库不该被动过"


# -------------------------------------------------------------------- 升级
def test_older_database_is_upgraded_with_warnings(tmp_path: Path, caplog):
    db_path = tmp_path / "db.db"
    created = _main_connector(db_path, schema_version=1)
    conn = created.connect()
    conn.execute("INSERT INTO albums (uuid, title) VALUES ('u1', 'Albus')")
    conn.commit()
    created.close()
    Connector._initialized_dbs.clear()

    migrations = tmp_path / "migrations"
    _write_migration(
        migrations, "v1_to_v2.py",
        "    conn.execute(\"ALTER TABLE albums ADD COLUMN color TEXT "
        "NOT NULL DEFAULT ''\")\n",
    )
    _write_migration(
        migrations, "v2_to_v3.py",
        "    conn.execute(\"ALTER TABLE albums ADD COLUMN weight INTEGER "
        "NOT NULL DEFAULT 0\")\n",
    )

    caplog.set_level(logging.WARNING, logger=LOGGER_NAME)
    upgraded = _main_connector(db_path, schema_version=3,
                               migrations_dir=migrations)
    conn = upgraded.connect()
    try:
        assert _version(db_path) == 3
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 3

        # 结构真的变了，数据还在
        columns = _columns(conn, "albums")
        assert "color" in columns and "weight" in columns
        assert conn.execute("SELECT title FROM albums").fetchone()[0] == "Albus"

        # 元数据跟着走，历史表记下每一步
        meta = _meta(conn)
        assert meta[META_KEY_SCHEMA_VERSION] == "3"
        assert meta[META_KEY_APP_VERSION] == __version__
        history = [
            (row["from_version"], row["to_version"], row["script"])
            for row in conn.execute(
                f"SELECT * FROM {MIGRATION_HISTORY_TABLE} ORDER BY id"
            )
        ]
        assert history == [(1, 2, "v1_to_v2.py"), (2, 3, "v2_to_v3.py")]
    finally:
        upgraded.close()

    # 一旦跑了更新脚本就一定有 WARNING（升级前 / 每个脚本 / 升级后）
    warnings = [
        record.getMessage() for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name == LOGGER_NAME
    ]
    assert any("旧版本 v1" in message for message in warnings)
    assert any("v1_to_v2.py" in message for message in warnings)
    assert any("v2_to_v3.py" in message for message in warnings)
    assert any("已从 schema v1 升级到 v3" in message for message in warnings)


def test_missing_migration_script_raises_path_error(tmp_path: Path):
    db_path = tmp_path / "db.db"
    connector = _main_connector(db_path, schema_version=1)
    connector.connect()
    connector.close()
    Connector._initialized_dbs.clear()

    migrations = tmp_path / "migrations"
    # 只有 v2 -> v3，缺 v1 -> v2：不猜、不跳版本
    _write_migration(migrations, "v2_to_v3.py", "    pass\n")

    with pytest.raises(MigrationPathError) as excinfo:
        _main_connector(db_path, schema_version=3,
                        migrations_dir=migrations).connect()

    assert "v1" in str(excinfo.value)
    assert _version(db_path) == 1


def test_failed_migration_step_rolls_back(tmp_path: Path):
    db_path = tmp_path / "db.db"
    connector = _main_connector(db_path, schema_version=1)
    connector.connect()
    connector.close()
    Connector._initialized_dbs.clear()

    migrations = tmp_path / "migrations"
    _write_migration(
        migrations, "v1_to_v2.py",
        "    conn.execute(\"CREATE TABLE scratch (x INTEGER)\")\n"
        "    conn.execute(\"INSERT INTO scratch VALUES (1)\")\n"
        "    raise RuntimeError('boom')\n",
    )

    with pytest.raises(MigrationError) as excinfo:
        _main_connector(db_path, schema_version=2,
                        migrations_dir=migrations).connect()

    assert "boom" in str(excinfo.value)
    # 整步回滚：版本号没变，脚本建的表也没留下
    assert _version(db_path) == 1
    conn = sqlite3.connect(db_path)
    try:
        leftover = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'scratch'"
        ).fetchone()
    finally:
        conn.close()
    assert leftover is None


def test_migration_without_scripts_is_refused_when_disabled(tmp_path: Path):
    """``migrate=False`` 的库不迁移（重建通道之外的第二条路都不走）。"""
    db_path = tmp_path / "db.db"
    connector = _main_connector(db_path, schema_version=1)
    connector.connect()
    connector.close()
    Connector._initialized_dbs.clear()

    with pytest.raises(MigrationPathError):
        _main_connector(db_path, schema_version=2, migrate=False).connect()

    assert _version(db_path) == 1


# ------------------------------------------------------------------ 缓存库
def test_cache_database_has_its_own_version(tmp_path: Path):
    cache_path = tmp_path / "cache.db"
    connector = _cache_connector(cache_path)
    conn = connector.connect()
    try:
        assert CACHE_SCHEMA_VERSION == 1
        assert _version(cache_path) == CACHE_SCHEMA_VERSION
        assert _meta(conn)[META_KEY_SCHEMA_VERSION] == str(CACHE_SCHEMA_VERSION)
    finally:
        connector.close()


@pytest.mark.parametrize("stale_version", [CACHE_SCHEMA_VERSION + 7, 0])
def test_cache_database_is_rebuilt_when_version_differs(
        tmp_path: Path, caplog, stale_version):
    """缓存库版本对不上 = 整份删掉重建（旧或新都一样），并打印警告。"""
    cache_path = tmp_path / "cache.db"
    connector = _cache_connector(cache_path)
    conn = connector.connect()
    conn.execute(
        "INSERT INTO asset_candidate_cache (uuid, path, source_id) "
        "VALUES ('u1', 'a.jpg', 0)"
    )
    conn.commit()
    connector.close()
    Connector._initialized_dbs.clear()

    _set_version(cache_path, stale_version)

    caplog.set_level(logging.WARNING, logger=LOGGER_NAME)
    rebuilt = _cache_connector(cache_path)
    conn = rebuilt.connect()
    try:
        assert _version(cache_path) == CACHE_SCHEMA_VERSION
        # 派生数据：重建后是空表
        rows = conn.execute(
            "SELECT count(*) FROM asset_candidate_cache"
        ).fetchone()[0]
        assert rows == 0
        # 也不迁移：历史表永远是空的
        assert conn.execute(
            f"SELECT count(*) FROM {MIGRATION_HISTORY_TABLE}"
        ).fetchone()[0] == 0
        assert _meta(conn)[META_KEY_APP_VERSION] == __version__
    finally:
        rebuilt.close()

    warnings = [
        record.getMessage() for record in caplog.records
        if record.levelno == logging.WARNING
        and record.name == LOGGER_NAME
    ]
    assert any("重建" in message for message in warnings)


def test_cache_rebuild_does_not_touch_the_main_database(tmp_path: Path):
    main_path = tmp_path / "data" / "db.db"
    cache_path = tmp_path / "cache" / "cache.db"

    main = _main_connector(main_path)
    conn = main.connect()
    conn.execute("INSERT INTO albums (uuid, title) VALUES ('u1', 'Albus')")
    conn.commit()
    main.close()

    cache = _cache_connector(cache_path)
    cache.connect()
    cache.close()
    Connector._initialized_dbs.clear()

    _set_version(cache_path, CACHE_SCHEMA_VERSION + 1)
    rebuilt = _cache_connector(cache_path)
    rebuilt.connect()
    rebuilt.close()

    # 主库一个字节都没动：版本号、数据、元数据都还在
    assert _version(main_path) == SCHEMA_VERSION
    conn = sqlite3.connect(main_path)
    conn.row_factory = sqlite3.Row
    try:
        assert conn.execute("SELECT title FROM albums").fetchone()[0] == "Albus"
        assert _meta(conn)[META_KEY_SCHEMA_VERSION] == str(SCHEMA_VERSION)
    finally:
        conn.close()


# ------------------------------------------------------- 迁移脚本目录的契约
def test_migrations_package_ships_no_scripts_yet():
    """v1 是第一个支持迁移的版本，迁移目录里暂时没有脚本。"""
    assert discover() == ()


def test_discover_reads_the_version_range_from_the_filename(tmp_path: Path):
    migrations = tmp_path / "migrations"
    _write_migration(migrations, "v2_to_v5_backfill.py", "    pass\n")
    _write_migration(migrations, "v1_to_v2.py", "    pass\n")
    # 对不上号的文件（README / 私有 helper）一律跳过
    _write_migration(migrations, "_helpers.py", "    pass\n")
    _write_migration(migrations, "readme_notes.py", "    pass\n")

    found = discover(migrations)

    assert [(m.from_version, m.to_version, m.script) for m in found] == [
        (1, 2, "v1_to_v2.py"),
        (2, 5, "v2_to_v5_backfill.py"),
    ]


@pytest.mark.parametrize("name", ["v2_to_v2.py", "v3_to_v1.py"])
def test_discover_rejects_a_bad_range(tmp_path: Path, name: str):
    _write_migration(tmp_path, name, "    pass\n")
    with pytest.raises(ValueError):
        discover(tmp_path)


def test_discover_rejects_two_scripts_from_the_same_version(tmp_path: Path):
    _write_migration(tmp_path, "v1_to_v2_a.py", "    pass\n")
    _write_migration(tmp_path, "v1_to_v3_b.py", "    pass\n")
    with pytest.raises(ValueError):
        discover(tmp_path)


def test_plan_is_a_step_by_step_chain(tmp_path: Path):
    migrations = tmp_path / "migrations"
    _write_migration(migrations, "v1_to_v2.py", "    pass\n")
    _write_migration(migrations, "v2_to_v3.py", "    pass\n")

    assert plan(1, 3, migrations) == (
        Migration(1, 2, migrations / "v1_to_v2.py"),
        Migration(2, 3, migrations / "v2_to_v3.py"),
    )
    # 版本一致 = 无事可做
    assert plan(3, 3, migrations) == ()
    # 缺环 = 不猜
    with pytest.raises(MigrationPathError):
        plan(3, 4, migrations)
