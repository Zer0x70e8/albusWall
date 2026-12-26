# test_groups: 「资产分组」—— 展开流（item 源）的契约。

"""这个模块钉住「组」的读路径契约（groups / group_assets，schema v2）。

组是什么
--------
比相册更轻的**有序**容器：有组内顺序（``sort_order``）、有代表
（``is_primary``：排序锚点 + 封面 + 默认元数据源）、可软删（残留标记）。
用户只看资产**平铺流** —— 组以"连续块"的形态出现在流里，没有组列表 / 组详情。

展开流的三条硬规矩
------------------
1. 块出现在**代表资产**在全局排序中的位置；块内成员按 ``sort_order, asset_id``
   （一期"代表排最前"由应用层保证：建组时代表的 ``sort_order`` 最小）；
2. 成员从各自**原位置移除** —— 否则同一张图会在流里出现两次（跨组重复除外）；
3. 代表不可见 → 整组进不了 ``visible_groups`` → 成员**散开**各自出现
   （不是整组消失）。

两条约束互为对偶
----------------
* ``uq_group_assets_primary``：一组至多一个代表；
* ``uq_group_assets_primary_asset``：一个资产至多当一组的代表 ——
  两个块共享代表 = 排序键撞车 = 块交错（实测复现过）。

default 是 flat
---------------
``AssetSet.groups`` 默认 ``"flat"``：搜索 / 回收站 / CLI 计数自动不受组影响。
只有显式 ``"expand"`` 的集合才付展开流的代价，而且库里没有可见组时还有
短路探针（:func:`~albuswall.repositories.utils.item_source.has_visible_group_sql`）。
"""

from __future__ import annotations

import sqlite3
from uuid import UUID, uuid4

import pytest

from albuswall.common.constants.albums import VIRTUAL_ALBUM_ALL_UUID
from albuswall.dto.asset_set import (
    GROUPS_EXPAND,
    GROUPS_FLAT,
    TRASH_SET,
    AssetSet,
)
from albuswall.dto.item import ItemRow
from albuswall.dto.source.command import IngestSourceCreate
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    Connector,
)
from albuswall.repositories.source import IngestSourceRepository
from albuswall.repositories.utils.item_source import has_visible_group_sql
from albuswall.repositories.view import ViewRepository
from albuswall.service.view.service import ViewService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

EXPAND = AssetSet(groups=GROUPS_EXPAND)
FLAT = AssetSet(groups=GROUPS_FLAT)


# --------------------------------------------------------------------------- #
# 夹具：一个真库 + 几个"往组里放东西"的小工具
# --------------------------------------------------------------------------- #

@pytest.fixture()
def db(tmp_path):
    connector = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    try:
        yield connector
    finally:
        connector.close()


@pytest.fixture()
def view_repo(db):
    return ViewRepository(db)


@pytest.fixture()
def source_id(db):
    return IngestSourceRepository(db).create(
        IngestSourceCreate(title="lib", source_path="/tmp/groups-lib"))


def _add_asset(db, source_id: int, name: str, taken_at: str, *,
               is_deleted: int = 0) -> tuple[int, str]:
    """插一张资产，返回 ``(assets.id, uuid)``（组表按 id 关联）。"""
    uuid = str(uuid4())
    conn = db.connect()
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name,"
        " mime_type, file_hash, taken_at, is_deleted)"
        " VALUES (?, ?, ?, ?, 'image/jpeg', ?, ?, ?)",
        (uuid, f"d/{name}", source_id, name, uuid, taken_at, is_deleted),
    )
    conn.commit()
    row = conn.execute("SELECT id FROM assets WHERE uuid = ?", (uuid,)).fetchone()
    return int(row["id"]), uuid


def _add_group(db, *, is_deleted: int = 0) -> tuple[int, str]:
    """建一个组，返回 ``(groups.id, uuid)``。"""
    uuid = str(uuid4())
    conn = db.connect()
    conn.execute("INSERT INTO groups (uuid, is_deleted) VALUES (?, ?)",
                 (uuid, is_deleted))
    conn.commit()
    row = conn.execute("SELECT id FROM groups WHERE uuid = ?",
                       (uuid,)).fetchone()
    return int(row["id"]), uuid


def _add_member(db, group_id: int, asset_id: int, *, sort_order: int,
                is_primary: int = 0) -> None:
    db.connect().execute(
        "INSERT INTO group_assets (group_id, asset_id, is_primary, sort_order)"
        " VALUES (?, ?, ?, ?)",
        (group_id, asset_id, is_primary, sort_order),
    )
    db.connect().commit()


def _names(repo: ViewRepository, asset_set: AssetSet) -> list[str]:
    return [a.original_name for a in repo.list_assets(asset_set)]


# --------------------------------------------------------------------------- #
# schema：组的形状（没有 title/description、资产侧唯一）
# --------------------------------------------------------------------------- #

def test_groups_table_has_no_title_or_description(db):
    """组**没有** title / description：用户只看资产流，不展示组、不进搜索。

    组从建表那天起就没有这两列（表由 ``migrations/v1_to_v2.py`` 建出来，
    见它的模块文档）。
    """
    columns = {row[1] for row in db.connect().execute(
        "PRAGMA table_info(groups)")}
    assert "title" not in columns
    assert "description" not in columns
    assert columns == {
        "id", "uuid", "is_deleted", "deleted_at", "created_at", "modified_at",
    }


def test_primary_asset_is_unique_across_groups(db, source_id):
    """一个资产至多当**一组**的代表 —— 否则两个块的排序键撞车、块交错。

    与 ``uq_group_assets_primary``（一组至多一个代表）互为对偶。
    """
    a1, _ = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    g1, _ = _add_group(db)
    g2, _ = _add_group(db)
    _add_member(db, g1, a1, sort_order=0, is_primary=1)

    with pytest.raises(sqlite3.IntegrityError):
        _add_member(db, g2, a1, sort_order=0, is_primary=1)

    # 同一个资产**当成员**进第二个组是合法的（跨组是预期行为）
    _add_member(db, g2, a1, sort_order=0, is_primary=0)


# --------------------------------------------------------------------------- #
# 块内序 + 成员离场
# --------------------------------------------------------------------------- #

def test_block_sits_at_the_representative_position_and_members_leave_their_slots(
        db, view_repo, source_id):
    """块在代表的位置、成员按 ``sort_order, asset_id``、成员从原位置消失。"""
    ids = {}
    for index, name in enumerate(["a0", "a1", "a2", "a3", "a4"], start=1):
        ids[name] = _add_asset(db, source_id, f"{name}.jpg",
                               f"2024-01-0{index}T00:00:00")
    a0, a1, a2, a3, a4 = (ids[n][0] for n in ("a0", "a1", "a2", "a3", "a4"))
    group_id, _ = _add_group(db)
    # 成员序：a1(代表) → a3 → a2
    _add_member(db, group_id, a1, sort_order=0, is_primary=1)
    _add_member(db, group_id, a3, sort_order=1)
    _add_member(db, group_id, a2, sort_order=2)

    # flat：不看组，顺序就是 taken_at DESC
    assert _names(view_repo, FLAT) == [
        "a4.jpg", "a3.jpg", "a2.jpg", "a1.jpg", "a0.jpg"]
    # expand：块落在 a1（代表）那一格，块内 a1 a3 a2，a0 仍在自己位置
    assert _names(view_repo, EXPAND) == [
        "a4.jpg", "a1.jpg", "a3.jpg", "a2.jpg", "a0.jpg"]

    rows = view_repo.list_item_rows(EXPAND)
    assert [row.item_kind for row in rows] == [0, 1, 1, 1, 0]
    assert [row.group_block_pos for row in rows] == [None, 1, 2, 3, None]
    assert [row.group_block_size for row in rows] == [None, 3, 3, 3, None]
    # 块行都指向同一个组
    assert len({str(row.group_uuid) for row in rows[1:4]}) == 1


def test_item_rows_and_uuids_share_one_source_and_order(db, view_repo, source_id):
    """``list_item_rows`` / ``list_asset_uuids`` / ``list_assets`` 同源同序。"""
    a1, u1 = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, u2 = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    a3, u3 = _add_asset(db, source_id, "a3.jpg", "2024-01-03T00:00:00")
    group_id, _ = _add_group(db)
    _add_member(db, group_id, a3, sort_order=0, is_primary=1)
    _add_member(db, group_id, a1, sort_order=1)

    rows = view_repo.list_item_rows(EXPAND)
    uuids = [str(u) for u in view_repo.list_asset_uuids(EXPAND)]
    assets = [_ for _ in view_repo.list_assets(EXPAND)]
    assert [str(row.uuid) for row in rows] == uuids
    assert [str(a.uuid) for a in assets] == uuids
    # 块内序：代表（sort_order=0）排最前
    assert [a.original_name for a in assets] == ["a3.jpg", "a1.jpg", "a2.jpg"]


def test_block_can_be_split_by_offset_and_limit(db, view_repo, source_id):
    """分页在**展开后的行流**上切片 —— 块可以被 offset/limit 切到两页上。"""
    ids = [_add_asset(db, source_id, f"a{i}.jpg", f"2024-01-0{i}T00:00:00")
           for i in range(1, 6)]
    group_id, _ = _add_group(db)
    # 代表 = a4（第 4 天），成员 a4, a1, a5 —— 块内序刻意与 taken_at 相反，
    # 这样"块内按 sort_order"和"块落在代表那一格"两件事都能被看出来。
    _add_member(db, group_id, ids[3][0], sort_order=0, is_primary=1)
    _add_member(db, group_id, ids[0][0], sort_order=1)
    _add_member(db, group_id, ids[4][0], sort_order=2)

    # 流 = [a4 a1 a5] a3 a2：块（3 行）在最前，a3/a2 留在自己位置
    assert _names(view_repo, EXPAND) == [
        "a4.jpg", "a1.jpg", "a5.jpg", "a3.jpg", "a2.jpg"]
    full = [row.row_key for row in view_repo.list_item_rows(EXPAND)]

    page1 = view_repo.list_assets(EXPAND, offset=0, limit=2)
    page2 = view_repo.list_assets(EXPAND, offset=2, limit=2)
    page3 = view_repo.list_assets(EXPAND, offset=4, limit=2)
    assert [a.original_name for a in page1] == ["a4.jpg", "a1.jpg"]
    assert [a.original_name for a in page2] == ["a5.jpg", "a3.jpg"]
    assert [a.original_name for a in page3] == ["a2.jpg"]
    # 三页拼起来正好是整条流，一格不多一格不少
    assert ([a.original_name for a in page1 + page2 + page3]
            == _names(view_repo, EXPAND))
    # 行键也拼得上：块内的 (pos, size) 跨页仍是同一组值
    rows = view_repo.list_item_rows(EXPAND)
    assert [row.row_key for row in rows] == full
    assert [row.group_block_size for row in rows[:3]] == [3, 3, 3]


# --------------------------------------------------------------------------- #
# 代表不可见 → 散开
# --------------------------------------------------------------------------- #

def test_invisible_representative_scatters_the_block(db, view_repo, source_id):
    """代表不可见 → 整组进不了 ``visible_groups`` → 成员**散开**各自出现。"""
    a1, _ = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, _ = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    a3, _ = _add_asset(db, source_id, "a3.jpg", "2024-01-03T00:00:00")
    group_id, _ = _add_group(db)
    _add_member(db, group_id, a2, sort_order=0, is_primary=1)   # 代表
    _add_member(db, group_id, a1, sort_order=1)

    assert _names(view_repo, EXPAND) == ["a3.jpg", "a2.jpg", "a1.jpg"]

    # 代表被软删：整组不再是"可见组"，成员回到各自的位置（散开）
    db.connect().execute(
        "UPDATE assets SET is_deleted = 1 WHERE id = ?", (a2,))
    db.connect().commit()
    assert _names(view_repo, EXPAND) == ["a3.jpg", "a1.jpg"]
    # 而且没有任何块行
    assert [row.item_kind for row in view_repo.list_item_rows(EXPAND)] == [0, 0]


def test_invisible_member_is_skipped_inside_the_block(db, view_repo, source_id):
    """块内不可见成员直接跳过，块大小按**可见**成员数算。"""
    a1, _ = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, _ = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    a3, _ = _add_asset(db, source_id, "a3.jpg", "2024-01-03T00:00:00")
    group_id, _ = _add_group(db)
    _add_member(db, group_id, a3, sort_order=0, is_primary=1)
    _add_member(db, group_id, a2, sort_order=1)
    _add_member(db, group_id, a1, sort_order=2)

    db.connect().execute(
        "UPDATE assets SET is_deleted = 1 WHERE id = ?", (a2,))
    db.connect().commit()

    assert _names(view_repo, EXPAND) == ["a3.jpg", "a1.jpg"]
    rows = view_repo.list_item_rows(EXPAND)
    assert [row.group_block_pos for row in rows] == [1, 2]
    assert [row.group_block_size for row in rows] == [2, 2]


def test_soft_deleted_group_leaves_its_members_in_place(db, view_repo,
                                                        source_id):
    """组软删 = 残留标记：整组立刻从流里消失，成员回原位置（成员行不删）。"""
    a1, _ = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, _ = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    group_id, group_uuid = _add_group(db)
    _add_member(db, group_id, a2, sort_order=0, is_primary=1)
    _add_member(db, group_id, a1, sort_order=1)
    assert _names(view_repo, EXPAND) == ["a2.jpg", "a1.jpg"]

    db.connect().execute(
        "UPDATE groups SET is_deleted = 1 WHERE uuid = ?", (group_uuid,))
    db.connect().commit()
    # 成员行还在，但都回到普通行
    assert [row.item_kind for row in view_repo.list_item_rows(EXPAND)] == [0, 0]
    assert _names(view_repo, EXPAND) == ["a2.jpg", "a1.jpg"]
    assert db.connect().execute(
        "SELECT COUNT(*) FROM group_assets WHERE group_id = ?",
        (group_id,)).fetchone()[0] == 2


# --------------------------------------------------------------------------- #
# 跨组重复 + total 拆算
# --------------------------------------------------------------------------- #

def test_one_asset_can_appear_twice_and_total_counts_rows(db, view_repo,
                                                          source_id):
    """一张资产属于两个组 → 它在流里出现**两次**（预期行为），total 按行数算。

    ``_count_rows`` 保持 flat（一张资产算一行），``count_items`` 才是展示行数
    = flat + 跨组冗余。
    """
    a1, u1 = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, u2 = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    a3, u3 = _add_asset(db, source_id, "a3.jpg", "2024-01-03T00:00:00")
    g1, gu1 = _add_group(db)
    g2, gu2 = _add_group(db)
    # 两个组都把 a2 当成员（不是代表，代表资产唯一性不会挡）
    _add_member(db, g1, a3, sort_order=0, is_primary=1)
    _add_member(db, g1, a2, sort_order=1)
    _add_member(db, g2, a1, sort_order=0, is_primary=1)
    _add_member(db, g2, a2, sort_order=1)

    assert _names(view_repo, EXPAND) == [
        "a3.jpg", "a2.jpg", "a1.jpg", "a2.jpg"]
    rows = view_repo.list_item_rows(EXPAND)
    # 两行的 uuid 相同，但行键不同（键里带组）
    assert str(rows[1].uuid) == str(rows[3].uuid) == u2
    assert rows[1].row_key != rows[3].row_key
    assert len({row.row_key for row in rows}) == len(rows)

    # total：flat 数资产（3），count_items 数行（4 = 3 + 1 重复）
    assert view_repo._count_rows("assets.is_deleted = 0", ()) == 3
    assert view_repo.count_items(FLAT) == 3
    assert view_repo.count_items(EXPAND) == 4


def test_flat_total_equals_expanded_total_without_overlap(db, view_repo,
                                                          source_id):
    """没有跨组重复时，展开行数**恰好等于**可见资产数（total 拆算退化成 0）。"""
    ids = [_add_asset(db, source_id, f"a{i}.jpg", f"2024-01-0{i}T00:00:00")
           for i in range(1, 5)]
    g1, _ = _add_group(db)
    g2, _ = _add_group(db)
    _add_member(db, g1, ids[0][0], sort_order=0, is_primary=1)
    _add_member(db, g1, ids[1][0], sort_order=1)
    _add_member(db, g2, ids[2][0], sort_order=0, is_primary=1)
    _add_member(db, g2, ids[3][0], sort_order=1)

    assert view_repo.count_items(EXPAND) == view_repo.count_items(FLAT) == 4
    assert view_repo._group_surplus(EXPAND) == 0


# --------------------------------------------------------------------------- #
# 短路：没有可见组 → 走 flat 路径
# --------------------------------------------------------------------------- #

def test_no_visible_group_short_circuits_to_the_flat_path(db, view_repo,
                                                          source_id):
    """库里没有可见组 → 探针为假 → 不构造 item 源，直接查 assets。"""
    a1, _ = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, _ = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")

    probe_sql, probe_params = has_visible_group_sql(EXPAND.visibility)
    assert db.connect().execute(probe_sql, probe_params).fetchone()[0] == 0
    assert view_repo._has_visible_group(EXPAND) is False

    cte, from_sql, _where, _params, prefix = view_repo._read_source(
        EXPAND, "assets.is_deleted = 0", ())
    assert (cte, from_sql, prefix) == ("", "FROM assets", "")
    assert _names(view_repo, EXPAND) == _names(view_repo, FLAT)

    # 代表不可见时也**不算**有可见组（探针与 item 源同一份 visible_where）
    group_id, _ = _add_group(db)
    _add_member(db, group_id, a1, sort_order=0, is_primary=1)
    assert view_repo._has_visible_group(EXPAND) is True
    db.connect().execute(
        "UPDATE assets SET is_deleted = 1 WHERE id = ?", (a1,))
    db.connect().commit()
    assert view_repo._has_visible_group(EXPAND) is False


def test_flat_is_the_default_and_expand_is_opt_in(db, view_repo, source_id):
    """默认 flat：裸 ``AssetSet()`` 不看组；只有显式 expand 才展开。"""
    a1, _ = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, _ = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    group_id, _ = _add_group(db)
    _add_member(db, group_id, a2, sort_order=0, is_primary=1)
    _add_member(db, group_id, a1, sort_order=1)

    assert AssetSet().groups == GROUPS_FLAT
    assert AssetSet().expands_groups is False
    assert _names(view_repo, AssetSet()) == ["a2.jpg", "a1.jpg"]
    # 回收站集合也不展开（组软删不删成员行，展开会带出已删的组）
    assert TRASH_SET.groups == GROUPS_FLAT
    # 覆盖开关：同一个相册可以是 flat，也可以 expand
    assert AssetSet().with_groups(GROUPS_EXPAND).expands_groups is True
    assert AssetSet().with_groups(None).groups == GROUPS_FLAT


# --------------------------------------------------------------------------- #
# 邻居定位：同 uuid 两行靠块身份消歧；index/total 同一把尺子
# --------------------------------------------------------------------------- #

def test_neighbours_disambiguates_rows_by_block_identity(db, view_repo,
                                                         source_id):
    """展开流里同 uuid 是两行：``group_uuid`` + ``block_pos`` 决定是哪一行。"""
    a1, u1 = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, u2 = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    a3, u3 = _add_asset(db, source_id, "a3.jpg", "2024-01-03T00:00:00")
    a4, u4 = _add_asset(db, source_id, "a4.jpg", "2024-01-04T00:00:00")
    g1, gu1 = _add_group(db)
    g2, gu2 = _add_group(db)
    # g1: [a1(代表) a2 a3]（块在 a1 的位置，最旧那天偏后）
    # g2: [a4(代表) a2]    （块在 a4 的位置，最新那天在最前）
    # → 流: [a4 a2] [a1 a2 a3]
    _add_member(db, g1, a1, sort_order=0, is_primary=1)
    _add_member(db, g1, a2, sort_order=1)
    _add_member(db, g1, a3, sort_order=2)
    _add_member(db, g2, a4, sort_order=0, is_primary=1)
    _add_member(db, g2, a2, sort_order=1)

    assert _names(view_repo, EXPAND) == [
        "a4.jpg", "a2.jpg", "a1.jpg", "a2.jpg", "a3.jpg"]

    # a2 的第一处（g2 块内第 2 行 = 流里第 2 行）
    prev, nxt, index, total = view_repo.get_neighbours(
        EXPAND, u2, group_uuid=gu2, block_pos=2)
    assert (str(prev), str(nxt), index, total) == (u4, u1, 2, 5)
    # a2 的第二处（g1 块内第 2 行 = 流里第 4 行）
    prev, nxt, index, total = view_repo.get_neighbours(
        EXPAND, u2, group_uuid=gu1, block_pos=2)
    assert (str(prev), str(nxt), index, total) == (u1, u3, 4, 5)
    # 不给块身份：退回"第一处"，total 仍是**行数**（5 ≠ 资产 4）
    prev, nxt, index, total = view_repo.get_neighbours(EXPAND, u2)
    assert (str(prev), str(nxt), index, total) == (u4, u1, 2, 5)

    # flat 集合里 total 数的是资产：4
    assert view_repo.get_neighbours(FLAT, u2)[3] == 4


def test_neighbours_index_and_total_use_one_scale(db, view_repo, source_id):
    """``index`` 走展开流的行数、``total`` 走 flat + 冗余 —— 两者必须同量纲。"""
    ids = [_add_asset(db, source_id, f"a{i}.jpg", f"2024-01-0{i}T00:00:00")
           for i in range(1, 5)]
    group_id, _ = _add_group(db)
    # 代表 = a4（排序最前），成员 a4, a1, a2  → 流: [a4 a1 a2] a3
    _add_member(db, group_id, ids[3][0], sort_order=0, is_primary=1)
    _add_member(db, group_id, ids[0][0], sort_order=1)
    _add_member(db, group_id, ids[1][0], sort_order=2)

    assert _names(view_repo, EXPAND) == [
        "a4.jpg", "a1.jpg", "a2.jpg", "a3.jpg"]
    # 最后一行（a3）：index = 4/4（展开行），不是 flat 的 3/4
    prev, nxt, index, total = view_repo.get_neighbours(
        EXPAND, ids[2][1])
    assert (nxt, index, total) == (None, 4, 4)
    assert str(prev) == ids[1][1]


# --------------------------------------------------------------------------- #
# 服务层：相册口径带着 expand，CLI 覆盖成 flat
# --------------------------------------------------------------------------- #

def test_service_album_set_carries_expand_and_can_be_overridden(db, view_repo,
                                                                source_id):
    """scope 型虚拟相册口径是 expand；``groups`` 参数可覆盖（CLI 传 flat）。"""
    a1, u1 = _add_asset(db, source_id, "a1.jpg", "2024-01-01T00:00:00")
    a2, u2 = _add_asset(db, source_id, "a2.jpg", "2024-01-02T00:00:00")
    group_id, _ = _add_group(db)
    # 代表 = a1（较旧那张）：块内序 [a1 a2]，与 flat 的 taken_at DESC [a2 a1] 相反
    _add_member(db, group_id, a1, sort_order=0, is_primary=1)
    _add_member(db, group_id, a2, sort_order=1)
    service = ViewService(view_repo)

    # 「全部」相册：expand；CLI 可以把它按 flat 覆盖掉
    assert service.album_set(VIRTUAL_ALBUM_ALL_UUID).groups == GROUPS_EXPAND
    expanded = [str(u) for u in service.get_asset_uuids(
        VIRTUAL_ALBUM_ALL_UUID)]
    flat = [str(u) for u in service.get_asset_uuids(
        VIRTUAL_ALBUM_ALL_UUID, groups=GROUPS_FLAT)]
    assert expanded == [u1, u2]      # 块内按 sort_order：代表 a1 排最前
    assert flat == [u2, u1]          # flat：taken_at DESC
    assert service.count_assets(
        VIRTUAL_ALBUM_ALL_UUID) == service.count_assets(
        VIRTUAL_ALBUM_ALL_UUID, groups=GROUPS_FLAT) == 2
    # 行键 = ``<uuid>#<组>#<块内行号>``：uuid 之外还带组与行号（跨组重复时必需）
    rows = service.list_items(VIRTUAL_ALBUM_ALL_UUID)
    keys = [row.row_key for row in rows]
    group_uuid = str(rows[0].group_uuid)
    assert keys == [f"{u1}#{group_uuid}#1", f"{u2}#{group_uuid}#2"]
    assert [ItemRow.uuid_of_key(key) for key in keys] == [u1, u2]
    assert rows[0].group_block_size == 2


# --------------------------------------------------------------------------- #
# 搜索词：组 + 尺寸
# --------------------------------------------------------------------------- #

@pytest.fixture()
def query_service(db, view_repo):
    from albuswall.repositories.tag import TagRepository
    from albuswall.service.query.service import QueryService
    from albuswall.service.tag.service import TagService

    return QueryService(ViewService(view_repo), TagService(TagRepository(db)))


def _sized_asset(db, source_id: int, name: str, *, taken_at: str,
                 width: int, height: int, file_size: int) -> int:
    """插一张带尺寸的资产，返回 ``assets.id``。"""
    conn = db.connect()
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name,"
        " mime_type, file_hash, taken_at, width, height, file_size)"
        " VALUES (?,?,?,?, 'image/jpeg', ?, ?, ?, ?, ?)",
        (str(uuid4()), f"d/{name}", source_id, name, name, taken_at,
         width, height, file_size),
    )
    conn.commit()
    row = conn.execute("SELECT id FROM assets WHERE original_name = ?",
                       (name,)).fetchone()
    return int(row["id"])


@pytest.fixture()
def sized_world(db, source_id):
    """四张尺寸 / 大小各不相同的资产（搜索词的靶子）。"""
    _sized_asset(db, source_id, "tiny.jpg", taken_at="2024-01-01T00:00:00",
                 width=640, height=480, file_size=512)
    _sized_asset(db, source_id, "small.jpg", taken_at="2024-01-02T00:00:00",
                 width=800, height=600, file_size=1000)
    _sized_asset(db, source_id, "full.jpg", taken_at="2024-01-03T00:00:00",
                 width=1920, height=1080, file_size=2 * 1024 * 1024)
    _sized_asset(db, source_id, "uhd.jpg", taken_at="2024-01-04T00:00:00",
                 width=3840, height=2160, file_size=5 * 1024 * 1024)
    return True


def _hits(query_service, text: str) -> list[str]:
    """一行查询命中的文件名（按集合顺序）。"""
    page = query_service.run(text, limit=50)
    return [asset.original_name for asset in page.items]


def test_size_search_understands_units_and_ranges(query_service, sized_world):
    """``size:`` 是文件大小：不带单位是字节，带单位按 1024 进位；支持比较与区间。"""
    assert sorted(_hits(query_service, "size:>1mb")) == ["full.jpg", "uhd.jpg"]
    assert _hits(query_service, "size:>5000kb") == ["uhd.jpg"]
    assert sorted(_hits(query_service, "size:<=1kb")) == ["small.jpg", "tiny.jpg"]
    assert _hits(query_service, "size:1kb..3mb") == ["full.jpg"]
    assert _hits(query_service, "size=512") == ["tiny.jpg"]
    assert _hits(query_service, "filesize:>2gb") == []
    # 不认识的单位要报错（不静默当成 0）
    with pytest.raises(ValueError):
        query_service.run("size:10zb")


def test_dimension_search_uses_width_and_height(query_service, sized_world):
    """``width:`` / ``height:`` / ``dim:WxH``（两侧各自可比，留空 = 不设限）。"""
    assert sorted(_hits(query_service, "width:>=1920")) == ["full.jpg", "uhd.jpg"]
    assert _hits(query_service, "h:1080") == ["full.jpg"]
    assert _hits(query_service, "w:640") == ["tiny.jpg"]
    assert _hits(query_service, "dim:1920x1080") == ["full.jpg"]
    assert sorted(_hits(query_service, "dim:>=1000x>=1000")) == [
        "full.jpg", "uhd.jpg"]
    assert _hits(query_service, "dim:3840x") == ["uhd.jpg"]     # 只管宽
    assert _hits(query_service, "dim:480x") == []               # 宽不对
    assert _hits(query_service, "dimensions:800x600") == ["small.jpg"]
    with pytest.raises(ValueError):
        query_service.run("dim:1920")            # 缺 WxH 分隔符


def test_group_search_terms(query_service, db, source_id):
    """``group:`` 按组 uuid 找成员，``grouped:`` 问"在不在任意组里"。"""
    in_a = _sized_asset(db, source_id, "in-group.jpg", taken_at="2024-01-01T00:00:00",
                        width=10, height=10, file_size=10)
    _sized_asset(db, source_id, "solo.jpg", taken_at="2024-01-02T00:00:00",
                 width=10, height=10, file_size=10)
    group_id, group_uuid = _add_group(db)
    _add_member(db, group_id, in_a, sort_order=0, is_primary=1)

    assert _hits(query_service, "grouped:true") == ["in-group.jpg"]
    assert _hits(query_service, "grouped:false") == ["solo.jpg"]
    assert _hits(query_service, f"group:{group_uuid[:8]}") == ["in-group.jpg"]
    assert _hits(query_service, f"group={group_uuid}") == ["in-group.jpg"]
    assert _hits(query_service, "group:deadbeef") == []
    # 两个条件可以叠起来
    assert _hits(query_service, f"group:{group_uuid[:8]} AND size:>5") == [
        "in-group.jpg"]
    # 组软删之后不再是"有组"（组软删不删成员行，所以必须过滤 is_deleted）
    db.connect().execute(
        "UPDATE groups SET is_deleted = 1 WHERE uuid = ?", (group_uuid,))
    db.connect().commit()
    assert _hits(query_service, "grouped:true") == []
    assert _hits(query_service, f"group:{group_uuid[:8]}") == []


def test_group_search_terms_are_rejected_when_malformed(query_service):
    """空的 ``group:`` 报错（要 uuid 前缀）；``grouped:`` 只吃布尔词。"""
    with pytest.raises(ValueError):
        query_service.run("group:")
    with pytest.raises(ValueError):
        query_service.run("grouped:maybe")


# --------------------------------------------------------------------------- #
# 邻居定位：单位序列 vs 展开流（逐行交叉验证）
# --------------------------------------------------------------------------- #

def _expand_rows(db, view_repo, asset_set):
    """展开流的每一行：``[(uuid, group_uuid, block_pos)]``（与 list_item_rows 同序）。"""
    return [
        (str(row.uuid),
         None if row.group_uuid is None else str(row.group_uuid),
         row.group_block_pos)
        for row in view_repo.list_item_rows(asset_set)
    ]


def _check_walk(view_repo, asset_set, rows) -> None:
    """对展开流里的**每一行**断言：prev / next / index / total 与行流一致。"""
    total = len(rows)
    for index, (uuid, group_uuid, block_pos) in enumerate(rows, start=1):
        prev, nxt, got_index, got_total = view_repo.get_neighbours(
            asset_set, uuid, group_uuid=group_uuid, block_pos=block_pos)
        expected_prev = rows[index - 2][0] if index > 1 else None
        expected_next = rows[index][0] if index < total else None
        assert (str(prev) if prev else None) == expected_prev, (
            f"第 {index} 行的上一张不对（{uuid} / {group_uuid} / {block_pos}）")
        assert (str(nxt) if nxt else None) == expected_next, (
            f"第 {index} 行的下一张不对（{uuid} / {group_uuid} / {block_pos}）")
        assert got_index == index, f"第 {index} 行的位置不对：{got_index}"
        assert got_total == total, f"第 {index} 行的总数不对：{got_total}"


def test_every_row_of_the_expanded_flow_walks_correctly(db, view_repo, source_id):
    """把一个块的表、成员顺序、跨组重复全摆出来，逐行走一遍。

    这条是「单位序列」那条捷径的**对账**：``get_neighbours`` 现在不重跑展开流，
    而是在"单位序列 + 块内成员表"上算 —— 它必须与真正的展开流逐行一致。
    """
    ids = {name: _add_asset(db, source_id, f"{name}.jpg",
                            f"2024-01-0{i}T00:00:00")
           for i, name in enumerate(["a1", "a2", "a3", "a4", "a5", "a6"], start=1)}
    g1, _ = _add_group(db)
    g2, _ = _add_group(db)
    # g1：代表 a2（**不是** sort_order 最小的成员 —— 块首是 a1，专门钉这一条）
    _add_member(db, g1, ids["a1"][0], sort_order=1)
    _add_member(db, g1, ids["a2"][0], sort_order=2, is_primary=1)
    _add_member(db, g1, ids["a3"][0], sort_order=3)
    # g2：代表 a5，成员 a4 + **a3**（a3 同时是 g1 的非代表成员 → 跨组重复）
    _add_member(db, g2, ids["a5"][0], sort_order=0, is_primary=1)
    _add_member(db, g2, ids["a4"][0], sort_order=1)
    _add_member(db, g2, ids["a3"][0], sort_order=2)
    # a6 是普通行

    rows = _expand_rows(db, view_repo, EXPAND)
    assert len(rows) == 7          # [g1: a1 a2 a3] [g2: a5 a4 a3] a6 的某处排位
    _check_walk(view_repo, EXPAND, rows)


def test_the_walk_also_holds_when_a_representative_is_invisible(db, view_repo,
                                                               source_id):
    """代表不可见 → 整组散开：那些行回到普通行，walk 照样逐行一致。"""
    ids = {name: _add_asset(db, source_id, f"{name}.jpg",
                            f"2024-01-0{i}T00:00:00")
           for i, name in enumerate(["b1", "b2", "b3", "b4"], start=1)}
    group_id, _ = _add_group(db)
    _add_member(db, group_id, ids["b2"][0], sort_order=0, is_primary=1)
    _add_member(db, group_id, ids["b1"][0], sort_order=1)
    _add_member(db, group_id, ids["b3"][0], sort_order=2)

    _check_walk(view_repo, EXPAND, _expand_rows(db, view_repo, EXPAND))

    db.connect().execute(
        "UPDATE assets SET is_deleted = 1 WHERE id = ?", (ids["b2"][0],))
    db.connect().commit()
    rows = _expand_rows(db, view_repo, EXPAND)
    assert all(group is None for _uuid, group, _pos in rows)   # 散开了
    _check_walk(view_repo, EXPAND, rows)


def test_the_walk_holds_for_a_manual_group_whose_rep_is_not_first(
        db, view_repo, source_id):
    """手工组的代表未必是块内第一行 —— 跨块时要落在块的**最后/第一**行。"""
    ids = {name: _add_asset(db, source_id, f"{name}.jpg",
                            f"2024-01-0{i}T00:00:00")
           for i, name in enumerate(["c1", "c2", "c3"], start=1)}
    group_id, _ = _add_group(db)
    # sort_order 最大的那个当代表（块内顺序仍是 c1 c3 c2，代表 c2 排最后）
    _add_member(db, group_id, ids["c1"][0], sort_order=0)
    _add_member(db, group_id, ids["c3"][0], sort_order=1)
    _add_member(db, group_id, ids["c2"][0], sort_order=2, is_primary=1)

    rows = _expand_rows(db, view_repo, EXPAND)
    assert len(rows) == 3
    _check_walk(view_repo, EXPAND, rows)

# =========================================================================== #
# 七、查询路径的展开流（``groups:`` 修饰符 —— Web / 搜索走的就是这条路）
# =========================================================================== #

"""为什么这条路要单独钉：**Web 相册页不读集合，它读一行表达式**。

``in:<相册 uuid> order:taken_at_asc`` 走的是 ``QueryService`` → ``list_query``。
在 ``groups:`` 之前那条路径**永远** flat（条件只能落在外层 WHERE 上），于是
「可能重复」相册在 Web 里是一串按时间打散的重复项 —— 后端明明有展开流，前端
从来不吃。现在折叠是表达式里的一条**修饰符**：

* 它不决定正逆方向（块内顺序 = ``sort_order, asset_id``，块排位 = 代表资产的
  排序键），所以与四档 ``order:`` / ``sort:`` 链**正交**，随便搭；
* 它只作用于**在组里的那部分资产**（不在任何可见组里的资产照旧各占一行）；
* 没写这一条 = 用相册自己的口径（scope 型虚拟相册 expand，物理相册 flat）；
* 带查询条件时**显式报错**，不静默降级成 flat（那正是这一路踩过的坑）。
"""


@pytest.fixture()
def grouped_world(db, source_id):
    """一组两张重复 + 一张夹在中间的空档图：块落在哪儿一眼看得出来。"""
    first = _add_asset(db, source_id, "alpha.jpg", "2024-01-02T00:00:00")
    copy = _add_asset(db, source_id, "alpha-copy.jpg", "2024-01-01T00:00:00")
    solo = _add_asset(db, source_id, "beta.jpg", "2024-01-03T00:00:00")
    group_id, group_uuid = _add_group(db)
    _add_member(db, group_id, first[0], sort_order=0, is_primary=1)
    _add_member(db, group_id, copy[0], sort_order=1)
    return {"group": group_uuid, "first": first[1], "copy": copy[1],
            "solo": solo[1], "first_id": first[0], "copy_id": copy[0],
            "solo_id": solo[0]}


def _query_names(query_service, text: str) -> list[str]:
    """一行查询命中的文件名（集合顺序）。"""
    return [a.original_name for a in query_service.run(text, limit=50).items]


@pytest.mark.parametrize("order", ["taken_at_asc", "taken_at_desc",
                                   "id_asc", "id_desc"])
@pytest.mark.parametrize("groups", [GROUPS_EXPAND, GROUPS_FLAT])
def test_the_query_path_reads_the_same_sequence_as_the_collection(
        query_service, view_repo, grouped_world, order, groups):
    """``in:<相册> order:<档> groups:<档>`` = 同一个集合读的**逐行同序**。

    四档排序 × 两档折叠一共八种组合，每一种都必须与集合读（``list_assets``）
    一个字不差 —— 网格按表达式取页、详情页按集合定位，两边分叉就会出现
    "第 3 张"对不上"翻到第 4 张"。
    """
    view = ViewService(view_repo)
    asset_set = view.album_set(VIRTUAL_ALBUM_ALL_UUID) \
        .with_order(order).with_groups(groups)
    expected = [a.original_name for a in view_repo.list_assets(asset_set)]
    assert _query_names(
        query_service,
        f"in:{VIRTUAL_ALBUM_ALL_UUID} order:{order} groups:{groups}") == expected


def test_groups_makes_a_block_without_touching_the_direction(
        query_service, grouped_world):
    """展开 = 把组摊成连续块；**方向还是排序那一档说了算**。

    平铺（taken_at_asc）：alpha-copy(01-01) → alpha(01-02) → beta(01-03)。
    展开后块落在代表 alpha 的位置，块内按 ``sort_order``：alpha → alpha-copy，
    于是整条流变成 alpha → alpha-copy → beta（beta 仍在最后：方向没动）。
    """
    assert _query_names(
        query_service,
        f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc groups:flat") == [
        "alpha-copy.jpg", "alpha.jpg", "beta.jpg"]
    assert _query_names(
        query_service,
        f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc groups:expand") == [
        "alpha.jpg", "alpha-copy.jpg", "beta.jpg"]
    # 反过来排：块还是挨在一起，但整条流倒过来
    assert _query_names(
        query_service,
        f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_desc groups:expand") == [
        "beta.jpg", "alpha.jpg", "alpha-copy.jpg"]


def test_without_the_modifier_the_album_keeps_its_own_switch(
        query_service, grouped_world):
    """没写 ``groups:`` 时跟随相册口径：scope 型虚拟相册本来就是展开的。

    这条是 Web 相册页那个 bug 的回归钉子：不写修饰符时「全部」/「可能重复」
    也必须按块出来（相册 spec 说了算），写 ``groups:flat`` 才平铺。
    """
    assert _query_names(
        query_service, f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc") == [
        "alpha.jpg", "alpha-copy.jpg", "beta.jpg"]
    assert _query_names(
        query_service, f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc "
                       f"groups:flat") == [
        "alpha-copy.jpg", "alpha.jpg", "beta.jpg"]


def test_groups_expand_and_a_condition_are_refused_not_silently_flat(
        query_service, grouped_world):
    """条件只能落在外层 WHERE 上 —— 两个一起出现就**报错**，不静默降级。"""
    with pytest.raises(ValueError):
        query_service.run(f"in:{VIRTUAL_ALBUM_ALL_UUID} mime:image/jpeg "
                          f"groups:expand")
    # 反过来：只带条件（没写 groups:）时它自己就是 flat，不报错也不展开
    assert _query_names(
        query_service, f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc "
                       f"mime:image/jpeg") == [
        "alpha-copy.jpg", "alpha.jpg", "beta.jpg"]


def test_the_query_total_counts_expanded_rows(query_service, db, source_id,
                                              grouped_world):
    """总数与网格同一把尺子：跨组重复时展开行数 = 资产数 + 冗余。"""
    # alpha 同时进第二个组（跨组重复，设计 §2.8 的预期行为）。代表只能是
    # 一组的代表（``uq_group_assets_primary_asset``），所以第二个组由 gamma
    # 当代表、alpha 当普通成员。
    other = _add_asset(db, source_id, "gamma.jpg", "2024-01-04T00:00:00")
    second, _ = _add_group(db)
    _add_member(db, second, other[0], sort_order=0, is_primary=1)
    _add_member(db, second, grouped_world["first_id"], sort_order=1)

    flat = query_service.run(
        f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc groups:flat",
        limit=50)
    expanded = query_service.run(
        f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc groups:expand",
        limit=50)
    assert flat.total == 4                     # 四张资产
    assert expanded.total == 5                 # alpha 在两个块里各占一行
    assert [a.original_name for a in expanded.items].count("alpha.jpg") == 2


def test_cursor_paging_walks_across_a_block_boundary(query_service,
                                                     grouped_world):
    """cursor 分页也吃得到块：一页两行，翻页后不重复也不漏。"""
    expr = f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc groups:expand"
    seen: list[str] = []
    cursor = None
    for _ in range(4):
        page = query_service.run(expr, limit=2, cursor=cursor)
        seen.extend(a.original_name for a in page.items)
        if not page.next_cursor:
            break
        cursor = page.next_cursor
    assert seen == ["alpha.jpg", "alpha-copy.jpg", "beta.jpg"]


def test_neighbours_agree_with_the_expanded_grid(query_service, grouped_world):
    """详情页翻页与网格同一口径：展开时 index / total 是**行的**位置。"""
    expr = f"in:{VIRTUAL_ALBUM_ALL_UUID} order:taken_at_asc groups:expand"
    page = query_service.run(expr, limit=50)
    assert page.total == 3
    first = page.items[0]
    prev_uuid, next_uuid, index, total = query_service.neighbours(
        expr, first.uuid)
    assert (prev_uuid, index, total) == (None, 1, 3)
    assert next_uuid == UUID(grouped_world["copy"])
