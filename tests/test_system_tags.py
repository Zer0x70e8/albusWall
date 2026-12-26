# test_system_tags: 焊死在库里的四个系统标签 + 焊死在库里的五个内置相册。

"""这个模块钉住 ``docs/ALBUM_QUERY.md`` 期 1 的两条"焊死"契约。

系统标签（``common/constants/tags.py::PROTECTED_TAG_UUIDS``）
-------------------------------------------------------------
``hidden``（**总根**下）、系统根 ``__system__``、``__system__/duplicate``、
``__system__/keep`` —— 建库 / 迁移时插种子行，**按 uuid 认身份**：

* **禁删**（软删 / 硬删都不行）：硬删会 ``ON DELETE CASCADE`` 清掉
  ``asset_tags`` 绑定，被隐藏的资产会全部重现、重复标记会全部消失；
* **禁移动**：``hidden`` 必须在总根下、``duplicate`` 必须在系统根下；
* **允许改名**：身份按 uuid，展示名随用户 —— 而按路径查的老做法一改名就断。

内置虚拟相册（``albums`` 的种子行，``album_type`` = 2..6）
---------------------------------------------------------
从 schema v2 起它们在 ``albums`` 里有自己的行（展示面：title / description /
sort_order / cover），于是：

* **可改名 / 可调排序 / 可设封面**（"不做限制"）；
* **不可删**（守卫照旧按哨兵 uuid 拒）；
* **不可改 ``album_type``**（那是焊死的语义位）；
* 规则仍然只在 ``_VIRTUAL`` 常量表里，不进库。
"""

from __future__ import annotations

from uuid import UUID

import pytest

from albuswall.common.constants.albums import (
    ALBUM_TYPE_NORMAL,
    BUILTIN_ALBUM_TYPES,
    USER_ALBUM_TYPES,
)
from albuswall.common.constants.tags import (
    DUPLICATE_TAG_UUID,
    HIDDEN_TAG_NAME,
    HIDDEN_TAG_UUID,
    KEEP_TAG_UUID,
    PROTECTED_TAG_UUIDS,
    SYSTEM_TAG_ROOT_UUID,
)
from albuswall.dto.album.command import AlbumCreate, AlbumUpdate
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    Connector,
)
from albuswall.repositories.album import AlbumRepository
from albuswall.repositories.tag import TagRepository
from albuswall.repositories.view import ViewRepository
from albuswall.service.album.service import AlbumService
from albuswall.service.errors import AlbumNotFound, NotAMutableAlbum
from albuswall.service.tag import (
    TagNameConflict,
    TagNotFound,
    TagProtected,
    TagService,
)
from albuswall.service.view.service import ViewService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

VIRTUAL_ALL = "00000000-0000-0000-0000-000000000001"
VIRTUAL_TRASH = "00000000-0000-0000-0000-000000000002"
VIRTUAL_HIDDEN = "00000000-0000-0000-0000-000000000004"


@pytest.fixture()
def db(tmp_path):
    """一个真库：种子行是建库脚本插的，不靠测试自己造。"""
    connector = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    try:
        yield connector
    finally:
        connector.close()


@pytest.fixture()
def tags(db):
    return TagService(TagRepository(db))


@pytest.fixture()
def albums(db):
    return AlbumService(AlbumRepository(db), ViewRepository(db))


# =========================================================================== #
# 一、系统标签：禁删 / 禁移动 / 可改名
# =========================================================================== #
@pytest.mark.parametrize("uuid", sorted(PROTECTED_TAG_UUIDS, key=str))
def test_a_system_tag_cannot_be_deleted(tags, uuid):
    """四个焊死的标签：软删（含 cascade）一律拒。"""
    with pytest.raises(TagProtected) as caught:
        tags.delete(uuid)
    assert caught.value.tag_uuid == str(uuid)
    # 还在树上（守卫是"拒绝"，不是"删了再报错"）
    assert tags.get(uuid) is not None


def test_a_system_tag_cannot_be_deleted_with_cascade(tags):
    """``cascade=True`` 也拦 —— 递归软删会连系统根一起端掉。"""
    with pytest.raises(TagProtected):
        tags.delete(SYSTEM_TAG_ROOT_UUID, cascade=True)


@pytest.mark.parametrize("uuid", sorted(PROTECTED_TAG_UUIDS, key=str))
def test_a_system_tag_cannot_be_moved(tags, uuid):
    """移出去会让「总根下的 hidden / 系统根」这个约定失效。"""
    target = tags.create("elsewhere")
    with pytest.raises(TagProtected):
        tags.move(uuid, target)


def test_a_system_tag_can_be_renamed(tags):
    """改名允许：身份是 uuid，展示名随用户。"""
    tags.rename(HIDDEN_TAG_UUID, "concealed")
    tag = tags.get(HIDDEN_TAG_UUID)
    assert tag is not None
    assert tag.name == "concealed"
    # 身份没变 —— 绑定还在它身上
    assert tag.uuid == HIDDEN_TAG_UUID


def test_the_hidden_tag_lives_at_the_root_and_is_seeded(db, tags):
    """``hidden`` 在**总根**下（不在 ``__system__`` 里），且一建库就在。"""
    tag = tags.get(HIDDEN_TAG_UUID)
    assert tag is not None
    assert tag.parent_uuid is None
    assert tag.name == HIDDEN_TAG_NAME

    # 根层的名字被它占了：再建一个同名根标签会撞唯一约束
    with pytest.raises(TagNameConflict):
        tags.create(HIDDEN_TAG_NAME)


def test_the_system_root_keeps_its_two_children(db, tags):
    """``__system__`` 根下挂着 duplicate / keep 两个子标签。"""
    root = tags.get(SYSTEM_TAG_ROOT_UUID)
    assert root is not None and root.parent_uuid is None
    for child_uuid in (DUPLICATE_TAG_UUID, KEEP_TAG_UUID):
        child = tags.get(child_uuid)
        assert child is not None
        assert child.parent_uuid == SYSTEM_TAG_ROOT_UUID


# =========================================================================== #
# 二、内置虚拟相册：是行、可改名、不可删、不可改 album_type
# =========================================================================== #
def test_the_builtin_albums_are_rows_with_their_type(db):
    """五个内置相册在 ``albums`` 里有行，``album_type`` = 2..6，排在最前。"""
    view = ViewService(ViewRepository(db))
    rows = db.connect().execute(
        "SELECT uuid, album_type, sort_order FROM albums "
        "WHERE album_type != 0 ORDER BY sort_order").fetchall()
    assert {r["uuid"] for r in rows} == {
        str(u) for u in BUILTIN_ALBUM_TYPES}
    # 相册列表就是表里的顺序：内置的（sort_order 负）排前面
    assert [str(u) for u in view.list_album_uuids()][:5] == [
        r["uuid"] for r in rows]


def test_a_builtin_album_can_be_renamed(albums, db):
    """"不做限制"：内置相册能改名 / 调排序 —— 展示面就存在那行里。"""
    assert albums.rename(VIRTUAL_ALL, "Everything") is True
    album = albums.get(VIRTUAL_ALL)
    assert album.title == "Everything"

    assert albums.update(VIRTUAL_TRASH, AlbumUpdate(sort_order=-9)) is True


def test_a_builtin_album_cannot_have_its_type_changed(albums):
    """``album_type`` 是焊死的语义位：内置相册不许改。"""
    with pytest.raises(NotAMutableAlbum):
        albums.update(VIRTUAL_ALL, AlbumUpdate(album_type=ALBUM_TYPE_NORMAL))


def test_a_builtin_album_cannot_be_deleted(albums):
    """内置相册不可删（守卫按哨兵 uuid 拒，与成员写入同一道门）。"""
    with pytest.raises(NotAMutableAlbum):
        albums.delete(VIRTUAL_ALL)


def test_the_hidden_view_album_is_welded(db):
    """「被隐藏」库视图同样是一行（album_type = 5）。"""
    row = db.connect().execute(
        "SELECT album_type, title FROM albums WHERE uuid = ?",
        (VIRTUAL_HIDDEN,)).fetchone()
    assert row is not None
    assert row["album_type"] == BUILTIN_ALBUM_TYPES[UUID(VIRTUAL_HIDDEN)]


# =========================================================================== #
# 三、album_type 的白名单
# =========================================================================== #
@pytest.mark.parametrize("bad", [2, 3, 4, 5, 6, -1, 99])
def test_a_user_album_cannot_be_created_with_a_builtin_type(bad):
    """2..6 是内置相册专用的语义位，用户建相册写不进去。"""
    with pytest.raises(ValueError):
        AlbumCreate(title="x", album_type=bad)


@pytest.mark.parametrize("bad", [2, 5, -1])
def test_a_user_album_cannot_be_patched_into_a_builtin_type(bad):
    with pytest.raises(ValueError):
        AlbumUpdate(album_type=bad).derived_album_type


def test_only_normal_is_open_to_users_for_now():
    """查询型（1）要等 ``query_spec`` 落地（期 2）才开放。"""
    assert USER_ALBUM_TYPES == frozenset({ALBUM_TYPE_NORMAL})


# =========================================================================== #
# 四、隐藏 = 标签：读路径与写路径同源
# =========================================================================== #
def test_hiding_an_asset_binds_it_to_the_hidden_tag(db, tags):
    """``set_hidden`` 写的是 ``asset_tags`` 绑定（列已经没有了）。"""
    from uuid import uuid4

    from albuswall.repositories.asset import AssetRepository

    conn = db.connect()
    src = conn.execute("SELECT id FROM ingest_source").fetchone()["id"]
    uuid = str(uuid4())
    conn.execute(
        "INSERT INTO assets (uuid, file_path, source_id, original_name, "
        "mime_type, file_hash) VALUES (?, 'a.png', ?, 'a.png', "
        "'image/png', 'h')", (uuid, src))
    conn.commit()

    repo = AssetRepository(db)
    changed = repo.set_hidden_by_uuids([uuid], True)
    assert {str(u) for u in changed} == {uuid}
    row = conn.execute(
        "SELECT 1 FROM asset_tags AS at JOIN assets AS a ON a.id = at.asset_id "
        "WHERE a.uuid = ? AND at.tag_uuid = ?",
        (uuid, str(HIDDEN_TAG_UUID))).fetchone()
    assert row is not None
    # 幂等：再藏一次没有"真的变了"的 uuid
    assert repo.set_hidden_by_uuids([uuid], True) == set()
    # 取消隐藏 = 摘掉绑定
    assert {str(u) for u in repo.set_hidden_by_uuids([uuid], False)} == {uuid}
    assert conn.execute(
        "SELECT 1 FROM asset_tags AS at JOIN assets AS a ON a.id = at.asset_id "
        "WHERE a.uuid = ? AND at.tag_uuid = ?",
        (uuid, str(HIDDEN_TAG_UUID))).fetchone() is None
