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
        assert SCHEMA_VERSION == 2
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
def test_shipped_v1_to_v2_adds_the_dedupe_column_and_index(tmp_path: Path):
    """出货的 ``v1_to_v2``（真实脚本，不是替身）把 v1 库补成当前形态。

    整轮的形状变化都收在这一个脚本里（中间的 v3/v4/v5 从未落到过库上），所以
    它既是"给导入源加去重规则列"，也是"隐藏搬成标签 / assets 重建 / 组建表"。
    ``test_shipped_v1_to_v2_moves_hidden_into_a_tag_and_welds_the_builtins`` 验后者，
    本用例只盯它最容易退化的那一处：加列 + 补索引。

    做法：先用**当前** schema 建库（v2 形态），再把它退回 v1 的样子
    （``DROP COLUMN`` + ``DROP INDEX`` + ``PRAGMA user_version = 1``），然后让
    ``Connector`` 按出货脚本升级上来。这样既验脚本、也验它幂等（列已在则不加）。
    """
    db_path = tmp_path / "db.db"
    created = _main_connector(db_path)
    conn = created.connect()
    conn.execute(
        "INSERT INTO ingest_source (title, source_path) VALUES ('lib', '/tmp/lib')"
    )
    conn.execute("ALTER TABLE ingest_source DROP COLUMN dedupe_rules")
    conn.execute("DROP INDEX idx_assets_dedupe_hash")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    created.close()
    Connector._initialized_dbs.clear()

    upgraded = _main_connector(db_path)
    conn = upgraded.connect()
    try:
        assert _version(db_path) == SCHEMA_VERSION == 2
        assert "dedupe_rules" in _columns(conn, "ingest_source")   # 列补上了
        # 索引也补上了（同源去重分组的扫描索引）
        indexes = {
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        assert "idx_assets_dedupe_hash" in indexes
        # 老数据没被搬丢，新列按默认值补齐
        assert conn.execute(
            "SELECT dedupe_rules FROM ingest_source WHERE title = 'lib'"
        ).fetchone()[0] == "[]"
    finally:
        upgraded.close()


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
        # 注意：`albums` 里现在还躺着五个内置虚拟相册的种子行（schema v2），
        # 所以按 uuid 取用户那一行，而不是"第一行"。
        assert conn.execute(
            "SELECT title FROM albums WHERE uuid = 'u1'").fetchone()[0] == "Albus"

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
        # 注意：`albums` 里现在还躺着五个内置虚拟相册的种子行（schema v2），
        # 所以按 uuid 取用户那一行，而不是"第一行"。
        assert conn.execute(
            "SELECT title FROM albums WHERE uuid = 'u1'").fetchone()[0] == "Albus"
        assert _meta(conn)[META_KEY_SCHEMA_VERSION] == str(SCHEMA_VERSION)
    finally:
        conn.close()


# ------------------------------------------------------- 迁移脚本目录的契约
def test_shipped_migrations_cover_every_step_up_to_the_current_version():
    """出货的迁移脚本要把 v1 一路铺到当前版本：不断档、不重号、不越界。

    v1 是第一个「有迁移通道」的版本，所以链条必须从 1 起步；``SCHEMA_VERSION``
    涨到几，目录里就得有到几的脚本（建表脚本永远只有当前形态，旧库只能靠这些
    脚本搬上来）。
    """
    chain = sorted(
        (m.from_version, m.to_version) for m in discover()
    )
    if SCHEMA_VERSION == 1:
        assert chain == []
        return
    assert chain, "SCHEMA_VERSION > 1 却没有迁移脚本"
    assert chain[0][0] == 1, "链条必须从 v1 起步"
    assert chain[-1][1] == SCHEMA_VERSION, "链条的终点必须正好是当前版本"
    # 首尾相接：上一步的 to 就是下一步的 from
    for (_, to_version), (from_version, _) in zip(chain, chain[1:]):
        assert from_version == to_version, f"迁移链条断档：{chain}"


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


# ------------------------------------------------------------- v1 → v2（出货脚本）
def _downgrade_to_v1(db_path: Path) -> None:
    """把当前 schema 建的库**退回 v1 的样子**，好让出货的 ``v1_to_v2`` 干活。

    退回的正是 v2 加的东西：隐藏列、系统标签种子行、内置相册种子行（索引
    ``idx_albums_type`` 一并删）。CHECK 约束加不回来（SQLite 不支持
    ``ALTER TABLE ADD CHECK``）—— 那正是迁移必须整表重建的原因，脚本里的
    重建分支会被走到。
    """
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys = OFF")
        conn.execute("DROP INDEX IF EXISTS idx_albums_type")
        conn.execute("DELETE FROM albums WHERE album_type != 0")
        conn.execute(
            "DELETE FROM tags WHERE uuid IN "
            "('00000000-0000-0000-0000-0000000000a1',"
            " '00000000-0000-0000-0000-0000000000a2',"
            " '00000000-0000-0000-0000-0000000000a3',"
            " '00000000-0000-0000-0000-0000000000a4')")
        conn.execute("ALTER TABLE assets ADD COLUMN is_hidden INTEGER "
                     "NOT NULL DEFAULT 0")
        conn.execute("ALTER TABLE assets ADD COLUMN hidden_at TEXT")
        conn.execute("PRAGMA user_version = 1")
        conn.commit()
    finally:
        conn.close()


def test_shipped_v1_to_v2_moves_hidden_into_a_tag_and_welds_the_builtins(
        tmp_path: Path,
):
    """出货的 ``v1_to_v2``（真实脚本）：列 → 标签、老 uuid 认领、种子行补齐。"""
    from albuswall.common.constants.albums import BUILTIN_ALBUM_TYPES
    from albuswall.common.constants.tags import (
        DUPLICATE_TAG_UUID,
        HIDDEN_TAG_UUID,
    )

    db_path = tmp_path / "db.db"
    created = _main_connector(db_path)
    conn = created.connect()
    try:
        src = conn.execute("SELECT id FROM ingest_source").fetchone()["id"]
        conn.execute(
            "INSERT INTO assets (uuid, file_path, source_id, original_name, "
            "mime_type, file_hash) VALUES "
            "('a1', 'a1.png', ?, 'a1.png', 'image/png', 'h1'),"
            "('a2', 'a2.png', ?, 'a2.png', 'image/png', 'h2'),"
            "('a3', 'a3.png', ?, 'a3.png', 'image/png', 'h3')",
            (src, src, src))
        conn.execute("INSERT INTO albums (uuid, title) VALUES ('u1', 'Albus')")
        conn.commit()
    finally:
        created.close()
    _downgrade_to_v1(db_path)

    # v1 形态下：隐藏还是列；系统标签是去重**按路径自建**的（随机 uuid）
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("UPDATE assets SET is_hidden = 1, "
                     "hidden_at = '2024-05-05T00:00:00' WHERE uuid = 'a1'")
        conn.execute("INSERT INTO tags (uuid, parent_id, name, norm_name) "
                     "VALUES ('legacy-root', NULL, '__system__', '__system__')")
        conn.execute(
            "INSERT INTO tags (uuid, parent_id, name, norm_name) "
            "VALUES ('legacy-dup', (SELECT id FROM tags "
            "WHERE uuid = 'legacy-root'), 'duplicate', 'duplicate')")
        conn.execute("INSERT INTO asset_tags (asset_id, tag_uuid) "
                     "SELECT id, 'legacy-dup' FROM assets WHERE uuid = 'a2'")
        conn.commit()
    finally:
        conn.close()
    Connector._initialized_dbs.clear()

    upgraded = _main_connector(db_path)
    conn = upgraded.connect()
    try:
        assert _version(db_path) == SCHEMA_VERSION == 2

        # 1) 隐藏列没了，数据搬成了隐藏标签上的绑定（时间取 hidden_at）
        assert "is_hidden" not in _columns(conn, "assets")
        assert "hidden_at" not in _columns(conn, "assets")
        bindings = {
            row["uuid"]: row["created_at"] for row in conn.execute(
                "SELECT a.uuid, at.created_at FROM asset_tags AS at "
                "JOIN assets AS a ON a.id = at.asset_id WHERE at.tag_uuid = ?",
                (str(HIDDEN_TAG_UUID),)).fetchall()
        }
        assert set(bindings) == {"a1"}
        assert bindings["a1"] == "2024-05-05T00:00:00"

        # 2) 老库里按路径自建的 __system__/duplicate 被**沿用并改写 uuid**
        #    （asset_tags.tag_uuid 没有 ON UPDATE CASCADE，所以绑定必须一起改）
        row = conn.execute(
            "SELECT uuid FROM tags WHERE uuid = ?",
            (str(DUPLICATE_TAG_UUID),)).fetchone()
        assert row is not None
        assert conn.execute(
            "SELECT COUNT(*) AS n FROM tags WHERE uuid = 'legacy-dup'"
        ).fetchone()["n"] == 0
        bound = {
            r["uuid"] for r in conn.execute(
                "SELECT a.uuid FROM asset_tags AS at "
                "JOIN assets AS a ON a.id = at.asset_id "
                "WHERE at.tag_uuid = ?", (str(DUPLICATE_TAG_UUID),)).fetchall()
        }
        assert bound == {"a2"}

        # 3) 内置相册种子行补齐，album_type 2..6 且排在最前
        rows = conn.execute(
            "SELECT uuid, album_type, sort_order FROM albums "
            "WHERE album_type != 0 ORDER BY sort_order").fetchall()
        assert {r["uuid"]: r["album_type"] for r in rows} == {
            str(k): v for k, v in BUILTIN_ALBUM_TYPES.items()
        }
        assert all(r["sort_order"] < 0 for r in rows)
        # 用户相册原样还在
        assert conn.execute(
            "SELECT album_type FROM albums WHERE uuid = 'u1'"
        ).fetchone()["album_type"] == 0

        # 4) 结构：索引回来了、没有外键违规
        indexes = {
            row["name"] for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'index'")
        }
        assert "idx_albums_type" in indexes
        assert "idx_assets_active_taken_id" in indexes
        assert "idx_assets_source_file_path_active" in indexes
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []

        # 5) 重建没把 AUTOINCREMENT 计数器弄坏（新资产 id 必须更大）
        conn.execute(
            "INSERT INTO assets (uuid, file_path, source_id, original_name, "
            "mime_type, file_hash) VALUES "
            "('a4', 'a4.png', ?, 'a4.png', 'image/png', 'h4')",
            (conn.execute("SELECT id FROM ingest_source").fetchone()["id"],))
        new_id = conn.execute(
            "SELECT id FROM assets WHERE uuid = 'a4'").fetchone()["id"]
        assert new_id > conn.execute(
            "SELECT MAX(id) AS m FROM assets WHERE uuid != 'a4'"
        ).fetchone()["m"]
        conn.commit()
    finally:
        upgraded.close()
