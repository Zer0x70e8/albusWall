#
"""v1 → v2：本轮的全部结构变更，一步到位。

为什么是**一个**脚本而不是一串
----------------------------
v1 是第一个「有迁移通道」的版本，也是**眼下唯一真实存在**的版本：用户库（含云端
那份）全都停在 v1，中间没有哪一版曾经落到过磁盘。既然如此，把改动拆成
v1→v2→v3→v4→v5 四步只是在给不存在的库写搬家代码，还会把一次升级变成四次事务、
四段日志。所以整轮的形状变化都收在这一个脚本里，``SCHEMA_VERSION`` = 2。

它做的五件事（与 ``resources/sql/media_library_schema.sql`` 的当前形态对齐）：

1. **``ingest_source.dedupe_rules``** —— 按**源**配置去重规则的 JSON 数组，形态
   与 ``import_rules`` 同源（``match`` 三个条件组 + 动作），语义见
   ``service/dedupe/rules.py``。默认 ``'[]'`` = 该源用默认口径去重。
2. **系统标签种子行** —— ``hidden``（总根下）、``__system__`` 根、
   ``__system__/duplicate``、``__system__/keep``，uuid 用
   ``common/constants/tags.py`` 里的哨兵常量。
   老库里 ``__system__`` 那两个标签是去重服务**按路径**自建的（uuid 随机），
   所以这里要**沿用旧行并改写 uuid**：同一事务里改 ``tags.uuid`` 之后还必须手动
   改 ``asset_tags.tag_uuid`` —— 那条外键只有 ``ON DELETE CASCADE``，**没有**
   ``ON UPDATE CASCADE``（见建表脚本），漏了绑定就全断。
3. **隐藏数据搬家** —— ``assets.is_hidden = 1`` 的行变成 ``asset_tags`` 绑定
   （时间取 ``hidden_at``，空则 ``modified_at``）。
4. **重建 ``assets``** —— 一次重建同时办两件事：删掉 ``is_hidden`` /
   ``hidden_at`` 两列，加上查询语法要用的 ``stem`` / ``ext`` / ``duration`` 三个
   VIRTUAL 生成列，并把 ``is_favorite`` 的 CHECK 从 ``IN (0,1)`` 放宽到 ``0..5``。
   SQLite 的 ``DROP COLUMN`` 动不了被 ``CHECK`` 引用的列（也加不了 STORED 生成
   列），所以只能整表重建：连接器已在迁移期间关掉外键，跑完由
   ``PRAGMA foreign_key_check`` 验收；``id`` 原样搬过去，``album_assets`` /
   ``asset_tags`` 的引用不受影响。重建后**必须**把 ``assets`` 的索引与触发器原样
   补回去（``DROP TABLE`` 会连它们一起带走）。
5. **两张新表** —— 内置虚拟相册的种子行（uuid = 哨兵常量、``album_type`` = 2..6、
   ``sort_order`` 取负值，永远排在用户相册前面）+ ``idx_albums_type``；「组」
   （``groups`` / ``group_assets``，比相册更轻的有序容器）及其索引与触发器；
   以及 ``tag_aliases.display_name``（别名节点也参与"名称模式"搜索）。

``stem`` / ``ext`` 的表达式**只在** ``utils/filename.py`` 里维护一份，这里的建表
语句由它生成（不是手抄）。``duration`` 直接从 ``exif_json.duration`` 取
（ffprobe 写入的字段，秒）。

内置相册的**规则**（哪些资产属于 All / Trash / …）**不写进库**：
``service/view/service.py`` 的 ``_VIRTUAL`` 常量表是唯一规则来源，种子行只承载
展示面（title / description / sort_order / cover）—— 用户能改的就是这几样。
「组」则完全不记录用途 / 类型：去重集只是它的使用方，"这个组归谁管"由使用方
自己的 uuid 约定表达（派生组用 uuid5 按稳定键算，用户建的组用 uuid4）。

每一步都自带幂等门（列已在 / 表已在就跳过），所以这个脚本既能搬一个完整的 v1
库，也能把一个"手工迁过一半"的库补齐。
"""

from __future__ import annotations

import logging
import unicodedata
from typing import Any, Optional

from albuswall.common.constants.albums import (
    BUILTIN_ALBUM_TYPES,
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
)
from albuswall.common.constants.dedupe import (
    DUPLICATE_TAG_NAME,
    KEEP_TAG_NAME,
    SYSTEM_TAG_ROOT,
)
from albuswall.common.constants.tags import (
    DUPLICATE_TAG_UUID,
    HIDDEN_TAG_DISPLAY,
    HIDDEN_TAG_NAME,
    HIDDEN_TAG_UUID,
    KEEP_TAG_UUID,
    SYSTEM_TAG_ROOT_UUID,
)
from albuswall.utils.filename import ext_sql, stem_sql

__all__ = ["upgrade"]

_logger = logging.getLogger(__name__)


def _norm(name: str) -> str:
    """``tags.norm_name`` 的归一化：与 ``dto/utils/convert.py::normalize_tag_name``
    同口径（NFKC + strip + lower）。

    迁移脚本是历史产物，只依赖 ``common`` 的常量（不 import dto/repositories），
    所以这一个表达式在这里重写一遍。
    """
    return unicodedata.normalize("NFKC", name).strip().lower()


# ===========================================================================
# DDL（与建表脚本逐字同源）
# ===========================================================================

#: ``assets`` 的当前形态（整表重建用）。
_ASSETS_DDL: str = f"""
CREATE TABLE assets__new (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid             TEXT    NOT NULL UNIQUE,
    file_path        TEXT    NOT NULL,
    source_id        INTEGER NOT NULL DEFAULT 0,
    thumb_path        TEXT,
    thumb_small_path  TEXT,
    thumb_medium_path TEXT,
    thumb_large_path  TEXT,
    original_name    TEXT    NOT NULL,
    stem             TEXT GENERATED ALWAYS AS ({stem_sql()}) VIRTUAL,
    ext              TEXT GENERATED ALWAYS AS ({ext_sql()}) VIRTUAL,
    duration         REAL GENERATED ALWAYS AS (
        CASE WHEN json_valid(exif_json)
             THEN CAST(json_extract(exif_json, '$.duration') AS REAL) END
    ) VIRTUAL,
    mime_type        TEXT    NOT NULL,
    file_hash        TEXT    NOT NULL,
    file_size        INTEGER NOT NULL DEFAULT 0,
    width            INTEGER NOT NULL DEFAULT 0,
    height           INTEGER NOT NULL DEFAULT 0,
    taken_at         TEXT,
    city             TEXT,
    exif_json        TEXT,
    is_favorite      INTEGER NOT NULL DEFAULT 0,
    is_deleted       INTEGER NOT NULL DEFAULT 0,
    deleted_at       TEXT,
    created_at       TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at      TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),

    CONSTRAINT chk_assets_favorite_range CHECK (is_favorite BETWEEN 0 AND 5),
    CONSTRAINT chk_assets_deleted_bool  CHECK (is_deleted  IN (0,1)),
    FOREIGN KEY (source_id) REFERENCES ingest_source(id) ON DELETE RESTRICT
);
"""

#: 重建时**可以**搬过去的列（= 当前 ``assets`` 的基础列，按顺序；生成列由原列
#: 算出来，不搬）。实际搬哪些还要跟旧表的列取交集 —— 老库少一列不该让整步失败。
_ASSET_COLUMNS: tuple[str, ...] = (
    "id", "uuid", "file_path", "source_id",
    "thumb_path", "thumb_small_path", "thumb_medium_path", "thumb_large_path",
    "original_name", "mime_type", "file_hash", "file_size",
    "width", "height", "taken_at", "city", "exif_json",
    "is_favorite", "is_deleted", "deleted_at", "created_at", "modified_at",
)

#: ``assets`` 重建后要补回的索引（与建表脚本逐字同源）。
_ASSETS_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_assets_active_taken_id "
    "ON assets(taken_at DESC, id DESC) WHERE is_deleted = 0",
    "CREATE INDEX IF NOT EXISTS idx_assets_deleted_deleted_at_id "
    "ON assets(deleted_at DESC, id DESC) WHERE is_deleted = 1",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_assets_source_file_path_active "
    "ON assets(source_id, file_path) WHERE is_deleted = 0",
    "CREATE INDEX IF NOT EXISTS idx_assets_source_id ON assets(source_id)",
    "CREATE INDEX IF NOT EXISTS idx_assets_dedupe_hash "
    "ON assets(source_id, file_hash, file_size) WHERE is_deleted = 0",
    "CREATE INDEX IF NOT EXISTS idx_assets_favorite "
    "ON assets(is_favorite) WHERE is_favorite = 1",
    "CREATE INDEX IF NOT EXISTS idx_assets_deleted "
    "ON assets(is_deleted) WHERE is_deleted = 1",
    "CREATE INDEX IF NOT EXISTS idx_assets_thumb_pending "
    "ON assets(modified_at) WHERE is_deleted = 0 "
    "AND (thumb_path IS NULL OR thumb_small_path IS NULL "
    "OR thumb_medium_path IS NULL OR thumb_large_path IS NULL)",
    "CREATE INDEX IF NOT EXISTS idx_assets_name_nocase "
    "ON assets(original_name COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS idx_assets_stem_nocase "
    "ON assets(stem COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS idx_assets_ext_nocase "
    "ON assets(ext COLLATE NOCASE)",
    "CREATE INDEX IF NOT EXISTS idx_assets_duration ON assets(duration)",
)

#: ``assets`` 上那条 ``modified_at`` 触发器（重建后必须补回）。
_ASSETS_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS trg_assets_modified_at "
    "AFTER UPDATE ON assets FOR EACH ROW "
    "WHEN NEW.modified_at = OLD.modified_at BEGIN "
    "UPDATE assets SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now') "
    "WHERE id = NEW.id; END"
)

#: 内置相册的**展示面**：uuid → (title, description, sort_order)。
#: ``album_type`` 不在这里 —— 它从 ``BUILTIN_ALBUM_TYPES`` 取，避免把 2..6 抄两遍。
_BUILTIN_ALBUM_DISPLAY: dict[Any, tuple[str, str, int]] = {
    VIRTUAL_ALBUM_ALL_UUID: ("All", "All active albums", -5),
    VIRTUAL_ALBUM_TRASH_UUID: ("Trash", "Deleted albums", -4),
    VIRTUAL_ALBUM_OFFLINE_UUID: (
        "Offline", "Assets whose source is not mounted right now", -3),
    VIRTUAL_ALBUM_HIDDEN_UUID: ("Hidden", "Assets you hid yourself", -2),
    VIRTUAL_ALBUM_DUPLICATE_UUID: (
        "Duplicates",
        "Assets the dedupe service marked as possibly duplicated", -1),
}

#: 落库用的元组：(uuid 字符串, album_type, title, description, sort_order)。
_BUILTIN_ALBUMS: tuple[tuple[str, int, str, str, int], ...] = tuple(
    (str(uuid), BUILTIN_ALBUM_TYPES[uuid], title, description, sort_order)
    for uuid, (title, description, sort_order) in _BUILTIN_ALBUM_DISPLAY.items()
)

#: 「组」两张表的 DDL（与建表脚本逐字同源）。
_GROUPS_DDL: str = """
CREATE TABLE IF NOT EXISTS groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    uuid        TEXT    NOT NULL UNIQUE,
    is_deleted  INTEGER NOT NULL DEFAULT 0,
    deleted_at  TEXT,
    created_at  TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    modified_at TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    CONSTRAINT chk_groups_deleted_bool CHECK (is_deleted IN (0,1))
)
"""

_GROUP_ASSETS_DDL: str = """
CREATE TABLE IF NOT EXISTS group_assets (
    group_id   INTEGER NOT NULL,
    asset_id   INTEGER NOT NULL,
    is_primary INTEGER NOT NULL DEFAULT 0,
    sort_order INTEGER NOT NULL DEFAULT 0,
    added_at   TEXT    NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%f','now')),
    PRIMARY KEY (group_id, asset_id),
    CONSTRAINT chk_group_assets_primary CHECK (is_primary IN (0,1)),
    FOREIGN KEY (group_id) REFERENCES groups(id) ON DELETE CASCADE,
    FOREIGN KEY (asset_id) REFERENCES assets(id) ON DELETE CASCADE
)
"""

#: 组侧的索引（与建表脚本逐字同源）。
_GROUP_INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_group_assets_asset "
    "ON group_assets(asset_id)",
    "CREATE INDEX IF NOT EXISTS idx_group_assets_order "
    "ON group_assets(group_id, sort_order, asset_id)",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_group_assets_primary "
    "ON group_assets(group_id) WHERE is_primary = 1",
    "CREATE UNIQUE INDEX IF NOT EXISTS uq_group_assets_primary_asset "
    "ON group_assets(asset_id) WHERE is_primary = 1",
    "CREATE INDEX IF NOT EXISTS idx_groups_active "
    "ON groups(id) WHERE is_deleted = 0",
    "CREATE INDEX IF NOT EXISTS idx_groups_deleted "
    "ON groups(deleted_at DESC, id DESC) WHERE is_deleted = 1",
)

#: ``groups`` 上那条 ``modified_at`` 触发器（与 albums / tags 同一份）。
_GROUPS_TRIGGER = (
    "CREATE TRIGGER IF NOT EXISTS trg_groups_modified_at "
    "AFTER UPDATE ON groups FOR EACH ROW "
    "WHEN NEW.modified_at = OLD.modified_at BEGIN "
    "UPDATE groups SET modified_at = strftime('%Y-%m-%dT%H:%M:%f','now') "
    "WHERE id = NEW.id; END"
)


# ===========================================================================
# 入口
# ===========================================================================

def upgrade(conn: Any) -> None:
    """把 v1 的主库搬到 v2（事务由 ``Connector`` 托管，这里不 BEGIN / COMMIT）。"""
    _add_dedupe_rules(conn)
    hidden_uuid = _seed_system_tags(conn)
    _migrate_hidden_flags(conn, hidden_uuid)
    _rebuild_assets(conn)
    _create_album_index(conn)
    _seed_builtin_albums(conn)
    _add_alias_display_name(conn)
    _create_groups(conn)
    _logger.info(
        "schema v1→v2: dedupe_rules + 系统标签 + 隐藏搬家 + assets 重建"
        "（生成列 stem/ext/duration，收藏 0..5）+ 内置相册种子行 + "
        "tag_aliases.display_name + groups")


# ===========================================================================
# 1. ingest_source.dedupe_rules + 同源去重的扫描索引
# ===========================================================================

def _add_dedupe_rules(conn: Any) -> None:
    """``dedupe_rules`` 列：``ALTER TABLE ADD COLUMN`` 就够（不需要重建表）。"""
    if not _has_column(conn, "ingest_source", "dedupe_rules"):
        conn.execute(
            "ALTER TABLE ingest_source "
            "ADD COLUMN dedupe_rules TEXT NOT NULL DEFAULT '[]'")
    # 同源去重的分组扫描索引。正常情况下它随第 4 步的 assets 重建一起补回
    # （DROP TABLE 会把索引带走），这里再建一遍是为了"不需要重建"的半成品库。
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_assets_dedupe_hash "
        "ON assets(source_id, file_hash, file_size) WHERE is_deleted = 0")


# ===========================================================================
# 2. 系统标签种子行
# ===========================================================================

def _seed_system_tags(conn: Any) -> str:
    """插/接四行系统标签，返回 ``hidden`` 标签的 uuid（字符串）。"""
    root_uuid = _adopt_or_insert(
        conn, str(SYSTEM_TAG_ROOT_UUID), None, SYSTEM_TAG_ROOT, "系统")
    duplicate_uuid = _adopt_or_insert(
        conn, str(DUPLICATE_TAG_UUID), root_uuid, DUPLICATE_TAG_NAME, "重复")
    keep_uuid = _adopt_or_insert(
        conn, str(KEEP_TAG_UUID), root_uuid, KEEP_TAG_NAME, "保留")
    _ = (duplicate_uuid, keep_uuid)  # 只为把两行建出来（身份由常量给出）

    # 「被隐藏」在**总根**下。根层同层同名唯一（idx_tags_parent_norm_uq），
    # 万一用户已经有同名的根标签，就换一个段名插进去 —— 绝不"认领"用户的
    # 标签（那会让它下面的资产一夜之间全变成隐藏）。
    name = _free_root_name(conn, HIDDEN_TAG_NAME)
    if name != HIDDEN_TAG_NAME:
        _logger.warning(
            "schema v2: 根层已有标签 %r，系统隐藏标签改用段名 %r"
            "（展示名仍是 %r，身份按 uuid）", HIDDEN_TAG_NAME, name, HIDDEN_TAG_DISPLAY)
    return _adopt_or_insert(conn, str(HIDDEN_TAG_UUID), None, name, HIDDEN_TAG_DISPLAY)


def _free_root_name(conn: Any, preferred: str) -> str:
    """根层可用的段名：``preferred`` 被占就追加下划线，直到空出来。"""
    name = preferred
    while _find_tag(conn, None, name) is not None:
        name += "_"
    return name


def _find_tag(conn: Any, parent_uuid: Optional[str], name: str) -> Optional[Any]:
    """按（父 uuid, 段名）找一条**未被软删**的标签行（任意 uuid）。"""
    norm = _norm(name)
    if parent_uuid is None:
        return conn.execute(
            "SELECT id, uuid FROM tags "
            "WHERE parent_id IS NULL AND norm_name = ? AND is_deleted = 0 "
            "LIMIT 1", (norm,)).fetchone()
    return conn.execute(
        "SELECT t.id, t.uuid FROM tags AS t "
        "JOIN tags AS p ON p.id = t.parent_id "
        "WHERE p.uuid = ? AND t.norm_name = ? AND t.is_deleted = 0 "
        "LIMIT 1", (parent_uuid, norm)).fetchone()


def _adopt_or_insert(
        conn: Any,
        sentinel_uuid: str,
        parent_uuid: Optional[str],
        name: str,
        display_name: str,
) -> str:
    """保证 ``sentinel_uuid`` 那一行存在，返回它的 uuid。

    * 行已在（uuid 命中）→ 什么都不做；
    * 同位置有一行旧标签（老库的 ``__system__/duplicate`` 是随机 uuid）→
      **沿用那一行**，把它的 uuid 改成哨兵值，并同步改 ``asset_tags.tag_uuid``
      （那条外键没有 ``ON UPDATE CASCADE``，必须手改）；
    * 都没有 → 插一行。
    """
    existing = conn.execute(
        "SELECT id FROM tags WHERE uuid = ?", (sentinel_uuid,)).fetchone()
    if existing is not None:
        return sentinel_uuid

    old = _find_tag(conn, parent_uuid, name)
    if old is not None:
        old_id, old_uuid = old[0], old[1]
        conn.execute("UPDATE tags SET uuid = ? WHERE id = ?",
                     (sentinel_uuid, old_id))
        conn.execute("UPDATE asset_tags SET tag_uuid = ? WHERE tag_uuid = ?",
                     (sentinel_uuid, old_uuid))
        return sentinel_uuid

    norm = _norm(name)
    if parent_uuid is None:
        conn.execute(
            "INSERT INTO tags (uuid, parent_id, name, norm_name, display_name, "
            "sort_order) VALUES (?, NULL, ?, ?, ?, 0)",
            (sentinel_uuid, name, norm, display_name))
    else:
        conn.execute(
            "INSERT INTO tags (uuid, parent_id, name, norm_name, display_name, "
            "sort_order) SELECT ?, p.id, ?, ?, ?, 0 FROM tags AS p "
            "WHERE p.uuid = ?",
            (sentinel_uuid, name, norm, display_name, parent_uuid))
    return sentinel_uuid


# ===========================================================================
# 3. 隐藏数据搬家
# ===========================================================================

def _columns(conn: Any, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(f"PRAGMA table_info({table})")}


def _has_column(conn: Any, table: str, column: str) -> bool:
    return column in _columns(conn, table)


def _migrate_hidden_flags(conn: Any, hidden_uuid: str) -> None:
    """``assets.is_hidden = 1`` → ``asset_tags`` 绑定隐藏标签（幂等）。"""
    columns = _columns(conn, "assets")
    if "is_hidden" not in columns:
        return
    stamp = "COALESCE(hidden_at, modified_at, created_at)" if "hidden_at" in columns \
        else "COALESCE(modified_at, created_at)"
    conn.execute(
        f"INSERT OR IGNORE INTO asset_tags (asset_id, tag_uuid, created_at) "
        f"SELECT id, ?, {stamp} FROM assets WHERE is_hidden = 1",
        (hidden_uuid,))


# ===========================================================================
# 4. 重建 assets（去隐藏列 + 生成列 + 放宽收藏 CHECK）
# ===========================================================================

def _rebuild_assets(conn: Any) -> None:
    """整表重建 ``assets``：一条路同时办完两件事。

    需要重建的两种情形（都靠"老表缺哪一列"判断，因此天然幂等）：

    * 老表还有 ``is_hidden`` —— ``DROP COLUMN`` 动不了被 ``CHECK`` 引用的列；
    * 老表没有 ``stem`` —— 加不了 STORED 生成列，VIRTUAL 生成列也只能建表时写。

    两条都不成立 = 已经是当前形态，直接返回。外键在迁移期间由 ``Connector``
    关掉（否则 DROP TABLE 会连带触发别的表的级联动作）；``id`` 原样搬过去，所以
    ``album_assets`` / ``asset_tags`` 的引用不受影响 —— 跑完由
    ``PRAGMA foreign_key_check`` 验收。``AUTOINCREMENT`` 的计数器随行一起搬
    （新表也是 AUTOINCREMENT，随后 RENAME 时 SQLite 会同步 ``sqlite_sequence``）。
    """
    old_columns = _columns(conn, "assets")
    if "is_hidden" not in old_columns and "stem" in old_columns:
        return

    conn.execute(_ASSETS_DDL)
    # 只搬两边都有的列：手工迁过一半的库缺列也不该让整步失败。
    columns = [c for c in _ASSET_COLUMNS if c in old_columns]
    cols = ", ".join(columns)
    conn.execute(f"INSERT INTO assets__new ({cols}) SELECT {cols} FROM assets")
    conn.execute("DROP TABLE assets")
    conn.execute("ALTER TABLE assets__new RENAME TO assets")
    for statement in _ASSETS_INDEXES:
        conn.execute(statement)
    conn.execute(_ASSETS_TRIGGER)


# ===========================================================================
# 5. 内置相册种子行
# ===========================================================================

def _create_album_index(conn: Any) -> None:
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_albums_type "
        "ON albums(album_type, sort_order, id) WHERE album_type != 0")


def _seed_builtin_albums(conn: Any) -> None:
    """五个内置虚拟相册的展示面（uuid = 哨兵，album_type = 2..6）。"""
    for uuid, album_type, title, description, sort_order in _BUILTIN_ALBUMS:
        conn.execute(
            "INSERT OR IGNORE INTO albums "
            "(uuid, title, description, album_type, sort_order) "
            "VALUES (?, ?, ?, ?, ?)",
            (uuid, title, description, album_type, sort_order))


# ===========================================================================
# 6. tag_aliases.display_name
# ===========================================================================

def _add_alias_display_name(conn: Any) -> None:
    """别名也参与"名称模式"搜索 → 需要一个展示名列（可空）。"""
    if _has_column(conn, "tag_aliases", "display_name"):
        return
    conn.execute("ALTER TABLE tag_aliases ADD COLUMN display_name TEXT")


# ===========================================================================
# 7. 「组」：groups / group_assets
# ===========================================================================

def _create_groups(conn: Any) -> None:
    """只建表：没有数据搬家、没有回填（全部语句 ``IF NOT EXISTS``，幂等）。"""
    conn.execute(_GROUPS_DDL)
    conn.execute(_GROUP_ASSETS_DDL)
    for statement in _GROUP_INDEXES:
        conn.execute(statement)
    conn.execute(_GROUPS_TRIGGER)
