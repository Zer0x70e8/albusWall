# test_visibility: 「资产为什么看不见」只有一个定义、一个参数、一处实现。

"""这个模块钉住**统一可见性**架构的四层契约。

四种隐藏原因（``HiddenReason``）：

===========================  ========  =============================================
``DELETED``                  持久      ``assets.is_deleted``（回收站）
``SOURCE_DELETED``           持久      ``ingest_source.is_deleted``（整源下线）
``USER_HIDDEN``              持久      ``hidden`` 系统标签的绑定（总根下）
``SOURCE_OFFLINE``           运行时    ``SourceAvailability``（拔盘 / 挂载失败 / 目录消失）
===========================  ========  =============================================

分层：

* **一条定义**：:class:`~albuswall.dto.visibility.AssetVisibility`（放行哪些原因）；
* **一处实现**：``repositories/utils/visibility.visible_where`` ——
  持久原因拼进默认谓词，运行时原因按快照拼 ``NOT IN``。回收站不再是反面
  特例：它是 ``AssetVisibility.TRASH_VIEW``（``only={DELETED}`` 切片），
  原来的 ``deleted_where`` 已随极性翻转一起退役；
* **一个参数**：仓储 / 服务 / 命令的读接口统一收 ``visibility``，不再有
  ``include_deleted`` / ``include_offline`` 这类逐项布尔；
* **数据不丢**：默认过滤，``ALLOW_ALL`` 与各旗标随时能查到（CLI 全都能查）。
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from albuswall.common.constants.albums import (
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
)
from albuswall.common.constants.tags import HIDDEN_TAG_UUID
from albuswall.common.enums import SourceAvailability
from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.album import Asset
from albuswall.dto.asset_set import TRASH_SET, AssetSet
from albuswall.dto.source.command import IngestSourceCreate
from albuswall.dto.source.query import MANUAL_SOURCE_ID, IngestSource
from albuswall.dto.visibility import (
    ALLOW_ALL,
    TRASH,
    TRASH_VIEW,
    VISIBLE,
    VISIBLE_IF_ONLINE,
    AssetVisibility,
    visibility_for,
)
from albuswall.infrastructure.database.connector import (
    DEFAULT_SCHEMA_FILE,
    SCHEMA_VERSION,
    Connector,
)
from albuswall.repositories.asset import AssetRepository
from albuswall.repositories.source import IngestSourceRepository
from albuswall.repositories.utils.visibility import (
    active_asset_where,
    lifecycle_asset_where,
    visible_where,
)
from albuswall.repositories.view import ViewRepository
from albuswall.service.asset.command.ops import AssetOpsService
from albuswall.service.availability import AvailabilityService
from albuswall.service.source.state.service import SourceStateService
from albuswall.service.thumbnail.service import ThumbnailService
from albuswall.service.view.service import ViewService
from albuswall.utils.signals import Signal, SignalDescriptor

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

VIRTUAL_ALL = "00000000-0000-0000-0000-000000000001"


# --------------------------------------------------------------------------- #
# 枚举 / 过滤器：口径本身
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("reason, runtime, persistent", [
    (HiddenReason.DELETED, False, True),
    (HiddenReason.SOURCE_DELETED, False, True),
    (HiddenReason.USER_HIDDEN, False, True),
    (HiddenReason.SOURCE_OFFLINE, True, False),
])
def test_hidden_reason_splits_persistent_from_runtime(reason, runtime, persistent):
    """持久 vs 运行时：决定了谁能进默认谓词、谁必须由服务注入。"""
    assert reason.is_runtime is runtime
    assert reason.is_persistent is persistent


def test_visibility_allows_only_what_it_lists():
    assert VISIBLE.hides_everything is True
    for reason in HiddenReason:
        assert VISIBLE.allows(reason) is False

    trash = AssetVisibility.TRASH
    assert trash.allows(HiddenReason.DELETED) is True
    assert trash.allows(HiddenReason.SOURCE_DELETED) is True
    assert trash.allows(HiddenReason.USER_HIDDEN) is False
    assert trash.include_deleted is True

    assert AssetVisibility.ALLOW_ALL.allows(HiddenReason.USER_HIDDEN) is True
    # 只放行拔盘：软删 / 隐藏仍算看不见（"离线影响面"的口径）
    assert VISIBLE_IF_ONLINE.allows(HiddenReason.SOURCE_OFFLINE) is True
    assert VISIBLE_IF_ONLINE.allows(HiddenReason.DELETED) is False


def test_visibility_with_offline_is_a_new_snapshot():
    base = TRASH
    merged = base.with_offline([3, 3, 7])
    assert merged.allow is base.allow              # 策略不变
    assert merged.offline_sources == (3, 7)        # 事实去重保序
    assert base.offline_sources == ()              # 原对象不可变
    assert merged.describe() == (
        "allow=deleted,source_deleted; only=-; offline=2; members=-; albums=-")


def test_visibility_for_translates_the_three_cli_flags():
    assert visibility_for() == VISIBLE
    assert visibility_for(deleted=True) == TRASH
    everything = visibility_for(deleted=True, offline=True, hidden=True)
    assert everything.allow == frozenset(HiddenReason)


# --------------------------------------------------------------------------- #
# SQL：一处实现、四段条件
# --------------------------------------------------------------------------- #

def test_visible_where_emits_the_three_persistent_clauses():
    clause, params = visible_where("a")
    assert params == ()
    assert "a.is_deleted = 0" in clause
    # 第 3 段：隐藏标签闭包的否定（不是列检查 —— 隐藏是标签绑定）
    assert "a.id NOT IN (SELECT at.asset_id FROM asset_tags AS at" in clause
    assert "EXISTS (SELECT 1 FROM ingest_source AS s" in clause
    # 没有离线快照就不拼第 4 段（第 3 段的 NOT IN 是隐藏闭包，不是它）
    assert "source_id NOT IN" not in clause


def test_visible_where_injects_the_runtime_exclusion():
    clause, params = visible_where(
        "a", VISIBLE.with_offline([2, 5]))
    assert "a.source_id NOT IN (?, ?)" in clause
    assert params == (2, 5)


def test_visible_where_respects_the_allow_set():
    # 放行一切 → 没有任何条件（调用方必须容忍空串）
    assert visible_where("", ALLOW_ALL) == ("", ())
    # 只放行删除 → 隐藏与离线仍然生效
    clause, _ = visible_where("", TRASH.with_offline([9]))
    assert "is_deleted" not in clause
    assert "asset_tags AS at" in clause          # 隐藏那一段照旧在
    assert "source_id NOT IN" in clause
    # 只放行拔盘 → 删除 / 隐藏照样过滤，且不再拼排除集
    clause, params = visible_where("", VISIBLE_IF_ONLINE.with_offline([9]))
    assert params == ()
    assert "is_deleted = 0" in clause
    assert "source_id NOT IN" not in clause      # 不放行拔盘也不拼排除集


def test_trash_view_is_a_slice_not_a_polarity_flip():
    """回收站集合口径 = ``only={DELETED}`` 切片（极性翻转已退役）。

    切片产出 ``is_deleted = 1``，其余三段照旧：隐藏的资产在回收站里也不出现，
    源已删放行（``allow`` 里有 ``SOURCE_DELETED``），离线源按快照排除。
    """
    assert TRASH_VIEW.only == frozenset({HiddenReason.DELETED})
    clause, params = visible_where("", TRASH_VIEW.with_offline([4]))
    assert "is_deleted = 1" in clause
    assert "asset_tags AS at" in clause          # 隐藏的资产在回收站里也不出现
    assert "EXISTS (SELECT 1 FROM ingest_source" not in clause   # 源已删放行
    assert params == (4,)
    # 集合口径与调用方口径是两件事：TRASH 放行已删除但不切片
    assert TRASH.only is None
    assert TRASH_SET.visibility.only == frozenset({HiddenReason.DELETED})


def test_visible_where_chunks_large_offline_sets():
    ids = list(range(1, 1001))
    clause, params = visible_where("", VISIBLE.with_offline(ids))
    assert clause.count("NOT IN") >= 2
    assert params == tuple(ids)


def test_visible_where_rejects_unknown_alias():
    with pytest.raises(ValueError):
        visible_where("evil")


def test_lifecycle_where_asks_only_whether_the_row_is_alive():
    """写路径 / 统计用的谓词：**不含**用户隐藏，也不含运行时那一段。

    隐藏是"别显示"，不是"别动" —— 相册成员写入、打标签、移动相册不该因为
    用户把一张图藏起来就失败。
    """
    clause = lifecycle_asset_where("a")
    assert "a.is_deleted = 0" in clause
    assert "asset_tags" not in clause            # 隐藏（标签绑定）不算"死"
    assert "NOT IN" not in clause
    # 旧名字仍然指向同一段（兼容既有调用点）
    assert active_asset_where("a") == clause
    # 与读路径口径的差别恰好是「隐藏」与「源在线」那两段
    read_path = visible_where("a")[0]
    assert read_path.startswith("a.is_deleted = 0 AND a.id NOT IN (")
    assert read_path.endswith(
        "AND EXISTS (SELECT 1 FROM ingest_source AS s "
        "        WHERE s.id = a.source_id AND s.is_deleted = 0)")


# --------------------------------------------------------------------------- #
# 判定层：SourceStateService（拔盘）
# --------------------------------------------------------------------------- #

class _FakeRuntime:
    def __init__(self) -> None:
        self.plans: list[dict] = []

    def reconcile(self, **plan) -> None:
        self.plans.append(plan)

    def rescan(self, source_id: int) -> None:  # pragma: no cover
        pass

    def shutdown(self) -> None:  # pragma: no cover
        pass


class _FakeMounter:
    def __init__(self, *, present: bool = True, fail: bool = False) -> None:
        self.present = present
        self.fail = fail

    def is_device_present(self, device: str | None) -> bool:
        return self.present

    def mount(self, device, mount_point, *, fs_type=None, options=None):
        from albuswall.infrastructure.mount import MountError

        if self.fail:
            raise MountError("boom", device=device, mount_point=mount_point,
                             reason="denied")
        return None


@pytest.fixture()
def media_db(tmp_path):
    """主库：源 / 资产 / 相簿（schema 版本见 ``SCHEMA_VERSION``）。"""
    connector = Connector(tmp_path / "data" / "db.db",
                         schema_file=DEFAULT_SCHEMA_FILE)
    try:
        yield connector
    finally:
        connector.close()


@pytest.fixture()
def source_repo(media_db):
    return IngestSourceRepository(media_db)


@pytest.fixture()
def view_repo(media_db):
    return ViewRepository(media_db)


@pytest.fixture()
def asset_repo(media_db):
    return AssetRepository(media_db)


def _make_state(source_repo, mounter) -> SourceStateService:
    return SourceStateService(
        source_repo,
        _FakeRuntime(),
        source_created=Signal("created"),
        source_changed=Signal("changed"),
        source_deleted=Signal("deleted"),
        trash_changed=Signal("trash"),
        mounter=mounter,
    )


def _device_source(**overrides) -> IngestSource:
    kwargs = dict(
        id=1,
        title="lib",
        source_path="/media/data/album/library",
        device="UUID=4329425C354C6A25",
        mount_point="/media/data",
        auto_mount=True,
    )
    kwargs.update(overrides)
    return IngestSource(**kwargs)


def _plane_source(tmp_path, **overrides) -> IngestSource:
    library = tmp_path / "library"
    library.mkdir(exist_ok=True)
    kwargs = dict(id=2, title="plain", source_path=str(library), device=None)
    kwargs.update(overrides)
    return IngestSource(**kwargs)


def test_evaluate_classifies_each_offline_reason(source_repo, tmp_path):
    state = _make_state(source_repo, _FakeMounter(present=False))
    assert state._evaluate(1, _device_source()) is \
        SourceAvailability.DEVICE_OFFLINE

    failing = _make_state(source_repo, _FakeMounter(fail=True))
    assert failing._evaluate(1, _device_source()) is \
        SourceAvailability.MOUNT_FAILED

    library = tmp_path / "library"
    library.mkdir()
    online = _make_state(source_repo, _FakeMounter())
    assert online._evaluate(
        1, _device_source(source_path=str(library))) is \
        SourceAvailability.ONLINE
    assert online._evaluate(
        3, _plane_source(tmp_path, source_path=str(tmp_path / "gone"))
    ) is SourceAvailability.PATH_MISSING


def test_evaluate_separates_disabled_from_invalid(source_repo, tmp_path):
    state = _make_state(source_repo, _FakeMounter())
    assert state._evaluate(1, _plane_source(tmp_path, disabled=True)) is \
        SourceAvailability.DISABLED
    assert state._evaluate(1, _plane_source(tmp_path, source_path="")) is \
        SourceAvailability.INVALID


def test_device_offline_source_is_not_tracked_but_reported(source_repo, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    source_id = source_repo.create(IngestSourceCreate(
        title="data", source_path=str(library),
        device="UUID=4329425C354C6A25", mount_point=str(tmp_path / "mnt"),
        auto_mount=True,
    ))

    state = _make_state(source_repo, _FakeMounter(present=False))
    state.start()
    assert state.is_tracked(source_id) is False
    assert state.availability_of(source_id) is SourceAvailability.DEVICE_OFFLINE
    assert state.offline_source_ids() == (source_id,)

    state._mounter = _FakeMounter(present=True)
    state.refresh_source(source_id)
    assert state.availability_of(source_id) is SourceAvailability.ONLINE
    assert state.offline_source_ids() == ()


def test_availability_changed_is_broadcast_on_flip(source_repo, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    source_id = source_repo.create(IngestSourceCreate(
        title="data", source_path=str(library),
        device="UUID=4329425C354C6A25", mount_point=str(tmp_path / "mnt"),
        auto_mount=True,
    ))

    seen: list[tuple[int, ...]] = []
    state = _make_state(source_repo, _FakeMounter(present=True))
    state.availability_changed.connect(
        lambda _sender, *, source_ids: seen.append(tuple(source_ids)))
    state.start()
    assert seen == [(source_id,)]        # 首轮判定也广播一次

    state._mounter = _FakeMounter(present=False)
    state.refresh_source(source_id)
    assert seen[-1] == (source_id,)

    before = len(seen)                   # 状态没变就不该反复广播
    state.refresh_source(source_id)
    assert len(seen) == before


def test_virtual_source_never_enters_availability(source_repo):
    state = _make_state(source_repo, _FakeMounter())
    state.start()
    assert MANUAL_SOURCE_ID not in state.availability_snapshot()
    assert state.availability_of(MANUAL_SOURCE_ID) is \
        SourceAvailability.UNKNOWN


# --------------------------------------------------------------------------- #
# 数据夹具：两个源 + 四种隐藏状态各一张
# --------------------------------------------------------------------------- #

def _add_source(repo, title: str, path: str, **overrides) -> int:
    return repo.create(IngestSourceCreate(title=title, source_path=path,
                                          **overrides))


def _hide(connector, asset_uuid: str) -> None:
    """把一张资产"隐藏"—— 打上总根下的 ``hidden`` 系统标签（schema v2 起）。"""
    conn = connector.connect()
    conn.execute(
        "INSERT OR IGNORE INTO asset_tags (asset_id, tag_uuid) "
        "SELECT id, ? FROM assets WHERE uuid = ?",
        (str(HIDDEN_TAG_UUID), asset_uuid))
    conn.commit()


def _unhide_all(connector) -> None:
    """摘掉全部隐藏绑定（"没人被隐藏"的场景）。"""
    conn = connector.connect()
    conn.execute("DELETE FROM asset_tags WHERE tag_uuid = ?",
                 (str(HIDDEN_TAG_UUID),))
    conn.commit()


def _is_hidden(connector, asset_uuid: str) -> bool:
    """这张资产挂着隐藏标签吗（直查绑定，不走可见性口径）。"""
    row = connector.connect().execute(
        "SELECT 1 FROM asset_tags AS at JOIN assets AS a ON a.id = at.asset_id "
        "WHERE a.uuid = ? AND at.tag_uuid = ?",
        (asset_uuid, str(HIDDEN_TAG_UUID))).fetchone()
    return row is not None


def _add_asset(connector, *, source_id: int, name: str,
               taken_at: str = "2024-01-01T00:00:00",
               album_id: int | None = None,
               is_deleted: int = 0, hidden: bool = False) -> str:
    uuid = str(uuid4())
    # Connector 的连接是**线程本地长连接**：不要 with closing() 它。
    conn = connector.connect()
    conn.execute(
        """
        INSERT INTO assets (uuid, file_path, source_id, original_name,
                            mime_type, file_hash, width, height,
                            taken_at, is_deleted)
        VALUES (?, ?, ?, ?, 'image/jpeg', ?, 100, 100, ?, ?)
        """,
        (uuid, name, source_id, name, uuid, taken_at, is_deleted),
    )
    if hidden:
        _hide(connector, uuid)
    if album_id is not None:
        row = conn.execute("SELECT id FROM assets WHERE uuid = ?",
                           (uuid,)).fetchone()
        conn.execute(
            "INSERT INTO album_assets (album_id, asset_id, asset_taken_at) "
            "VALUES (?, ?, ?)", (album_id, row[0], taken_at),
        )
    conn.commit()
    return uuid


def _add_album(connector, title: str = "trip") -> tuple[int, str]:
    uuid = str(uuid4())
    conn = connector.connect()
    cursor = conn.execute("INSERT INTO albums (uuid, title) VALUES (?, ?)",
                          (uuid, title))
    conn.commit()
    return int(cursor.lastrowid), uuid


@pytest.fixture()
def seeded(media_db, source_repo):
    """一个相册里放五种资产，恰好覆盖四种隐藏原因 + 一张正常。"""
    src_online = _add_source(source_repo, "online", "/tmp/avail-online")
    src_offline = _add_source(source_repo, "ejected", "/tmp/avail-offline")
    album_id, album_uuid = _add_album(media_db)

    return {
        "src_online": src_online,
        "src_offline": src_offline,
        "album_id": album_id,
        "album_uuid": album_uuid,
        # 正常可见
        "ok": _add_asset(media_db, source_id=src_online, name="ok.jpg",
                         taken_at="2024-01-05T00:00:00", album_id=album_id),
        # 用户主动隐藏
        "hidden": _add_asset(media_db, source_id=src_online, name="hidden.jpg",
                             taken_at="2024-01-04T00:00:00",
                             album_id=album_id, hidden=True),
        # 软删（回收站）
        "deleted": _add_asset(media_db, source_id=src_online, name="trash.jpg",
                              taken_at="2024-01-03T00:00:00",
                              album_id=album_id, is_deleted=1),
        # 源离线
        "offline": _add_asset(media_db, source_id=src_offline,
                              name="offline.jpg",
                              taken_at="2024-01-02T00:00:00",
                              album_id=album_id),
        # 离线 + 软删（两个原因叠加）
        "offline_deleted": _add_asset(media_db, source_id=src_offline,
                                      name="offline-trash.jpg",
                                      taken_at="2024-01-01T00:00:00",
                                      album_id=album_id, is_deleted=1),
    }


def _offline_view(seeded) -> AssetVisibility:
    """默认口径 + "当前离线源"快照（等价于 ViewService._visibility 的产物）。"""
    return VISIBLE.with_offline([seeded["src_offline"]])


def _trash_set(*, offline=()) -> AssetSet:
    """回收站**集合**口径（``TRASH_VIEW`` 切片 + 离线快照）。"""
    return TRASH_SET.with_visibility(
        TRASH_SET.visibility.with_offline(offline))


def _album_set(album_uuid, visibility=None) -> AssetSet:
    """物理相册的集合口径：调用方口径 + 成员切片。

    与 ``ViewService._album_set`` 同构（那层分派在服务里，仓储只认 AssetSet）。
    """
    base = visibility or VISIBLE
    return AssetSet(visibility=base.with_member_albums([album_uuid]))


# --------------------------------------------------------------------------- #
# 仓储层：一个参数控制四段可见性
# --------------------------------------------------------------------------- #

def test_repository_default_hides_every_hidden_reason(view_repo, seeded):
    visible = _offline_view(seeded)
    uuids = {str(u) for u in view_repo.list_asset_uuids(
        AssetSet(visibility=visible))}
    assert uuids == {seeded["ok"]}

    # 单条读取同一口径（不会"列表里没有、按 uuid 却能打开"）
    assert view_repo.get_asset(seeded["hidden"], visibility=visible) is None
    assert view_repo.get_asset(seeded["offline"], visibility=visible) is None
    assert view_repo.get_asset(seeded["ok"], visibility=visible) is not None
    assert view_repo.get_asset_path(
        seeded["offline"], visibility=visible) is None
    assert view_repo.get_asset_path(
        seeded["offline"], visibility=ALLOW_ALL) is not None


def test_repository_visibility_can_select_one_reason(view_repo, seeded):
    # 只看被用户隐藏的那批
    hidden_only = AssetVisibility.of(HiddenReason.USER_HIDDEN)
    hidden_only = hidden_only.with_offline([seeded["src_offline"]])
    assert {str(u) for u in view_repo.list_asset_uuids(
        AssetSet(visibility=hidden_only))} == {seeded["ok"], seeded["hidden"]}
    # 回收站**集合**口径：只有软删那一张（离线 + 软删的那张被离线段挡住）
    trash = _trash_set(offline=[seeded["src_offline"]])
    assert {str(u) for u in view_repo.list_asset_uuids(trash)} == {
        seeded["deleted"]}

    # 什么都放行 → 五张全在（含软删 / 隐藏 / 离线）
    assert len(view_repo.list_asset_uuids(
        AssetSet(visibility=ALLOW_ALL))) == 5


def test_a_hidden_asset_can_still_have_its_thumbnail_generated(media_db, seeded):
    """「被隐藏」库视图里看得见 → 缩略图得能按需生成。

    生成侧（``ThumbnailRepository.get_task_input``）按可见性口径过滤资产；老口径
    ``VISIBLE`` / ``TRASH`` 都不放行 ``USER_HIDDEN``，于是隐藏的资产永远排不上
    生成任务 —— 界面上那一页全是占位图，清过缓存之后再也回不来。按需口径
    ``THUMBNAIL_ON_DEMAND`` 放行"隐藏"，但不放行"拔盘"。
    """
    from albuswall.dto.visibility import THUMBNAIL_ON_DEMAND, TRASH
    from albuswall.repositories.thumbnail import ThumbnailRepository

    repo = ThumbnailRepository(media_db)

    assert repo.get_task_input(seeded["hidden"], visibility=VISIBLE) is None
    assert repo.get_task_input(seeded["hidden"], visibility=TRASH) is None
    assert repo.get_task_input(
        seeded["hidden"], visibility=THUMBNAIL_ON_DEMAND) is not None
    # 回收站里的照样能出图（"删除"这一原因一直放行）
    assert repo.get_task_input(
        seeded["deleted"], visibility=THUMBNAIL_ON_DEMAND) is not None
    # 「拔盘不放行」是**策略**层的事（``request_bulk`` 的 ``_hidden_now`` 按
    # ``allows(SOURCE_OFFLINE)`` 决定要不要跳过离线源），SQL 侧只有把
    # ``offline_sources`` 注入进去才认得它 —— 这里验策略，不验 SQL：
    assert THUMBNAIL_ON_DEMAND.allows(HiddenReason.USER_HIDDEN)
    assert THUMBNAIL_ON_DEMAND.allows(HiddenReason.DELETED)
    assert not THUMBNAIL_ON_DEMAND.allows(HiddenReason.SOURCE_OFFLINE)


def test_repository_list_and_neighbours_share_the_same_filter(view_repo,
                                                              seeded):
    """列表与邻居定位认的是同一个 ``AssetSet``：同一个 WHERE、同一个排序键。"""
    visible = _offline_view(seeded)
    album = seeded["album_uuid"]
    assert view_repo.list_asset_uuids(_album_set(album, visible)) == [
        UUID(seeded["ok"])]
    assert len(view_repo.list_asset_uuids(_album_set(album, ALLOW_ALL))) == 5

    prev, nxt, index, total = view_repo.get_neighbours(
        _album_set(album, visible), seeded["ok"])
    assert (prev, nxt, index, total) == (None, None, 1, 1)


def test_repository_by_source_diagnosis_defaults_to_allow_all(view_repo, seeded):
    """按源捞资产是诊断查询：源本来就可能是离线的，默认可见性下会恒空。"""
    offline = (seeded["src_offline"],)
    assert {str(u) for u in view_repo.list_asset_uuids_by_sources(
        offline, limit=0)} == {seeded["offline"], seeded["offline_deleted"]}
    assert view_repo.count_assets_by_sources(offline) == 2
    # 也可以显式收窄
    assert {str(u) for u in view_repo.list_asset_uuids_by_sources(
        offline, visibility=VISIBLE_IF_ONLINE, limit=0)} == {
        seeded["offline"]}

    mapping = view_repo.source_ids_by_uuids([seeded["ok"], "junk"])
    assert mapping == {seeded["ok"]: seeded["src_online"]}


def test_repository_classify_ignores_hidden_and_offline(view_repo, seeded):
    """分类回答"能不能当写目标"，隐藏 / 拔盘都不算删除。"""
    classified = view_repo.classify_by_uuids(
        [seeded["ok"], seeded["hidden"], seeded["deleted"], seeded["offline"]])
    assert classified[seeded["ok"]] == "active"
    assert classified[seeded["hidden"]] == "active"     # 隐藏仍可写
    assert classified[seeded["offline"]] == "active"    # 拔盘仍可写
    assert classified[seeded["deleted"]] == "deleted"


# --------------------------------------------------------------------------- #
# 反向查询：这张图在哪些相册里（多对多，见 album_assets）
# --------------------------------------------------------------------------- #

def test_asset_albums_is_the_mirror_of_album_assets(view_repo, seeded):
    assert [str(u) for u in view_repo.list_album_uuids_for_asset(
        seeded["ok"])] == [seeded["album_uuid"]]


def test_asset_can_belong_to_several_albums(media_db, view_repo, seeded):
    """同一张图放进第二个相册：两行成员关系，两头都查得到。"""
    second_id, second_uuid = _add_album(media_db, "wallpapers")
    conn = media_db.connect()
    asset_row = conn.execute(
        "SELECT id FROM assets WHERE uuid = ?", (seeded["ok"],)).fetchone()
    conn.execute(
        "INSERT INTO album_assets (album_id, asset_id, asset_taken_at) "
        "VALUES (?, ?, ?)", (second_id, asset_row[0], "2024-01-05T00:00:00"))
    conn.commit()

    albums = [str(u) for u in view_repo.list_album_uuids_for_asset(
        seeded["ok"])]
    assert set(albums) == {seeded["album_uuid"], second_uuid}
    # 反向也成立：两个相册里都能查到这一张
    for album_uuid in (seeded["album_uuid"], second_uuid):
        members = {str(u) for u in view_repo.list_asset_uuids(
            _album_set(album_uuid, ALLOW_ALL))}
        assert seeded["ok"] in members


def test_asset_albums_ignores_visibility_but_not_soft_deleted_albums(
        media_db, view_repo, seeded):
    """组织事实 ≠ 可见性：隐藏 / 软删的图照样报归属；软删的相册不报。"""
    for key in ("hidden", "deleted", "offline"):
        assert [str(u) for u in view_repo.list_album_uuids_for_asset(
            seeded[key])] == [seeded["album_uuid"]]

    conn = media_db.connect()
    conn.execute("UPDATE albums SET is_deleted = 1 WHERE uuid = ?",
                 (seeded["album_uuid"],))
    conn.commit()
    assert view_repo.list_album_uuids_for_asset(seeded["ok"]) == []


def test_asset_albums_is_empty_for_unknown_or_invalid_uuid(view_repo, seeded):
    orphan = _add_asset(
        view_repo._db, source_id=seeded["src_online"],
        name="orphan.jpg")
    assert view_repo.list_album_uuids_for_asset(orphan) == []
    assert view_repo.list_album_uuids_for_asset("not-a-uuid") == []
    assert view_repo.list_album_uuids_for_asset(None) == []


# --------------------------------------------------------------------------- #
# 用户隐藏：写路径 + 往返
# --------------------------------------------------------------------------- #

def test_hidden_is_a_tag_binding_not_a_column(media_db, view_repo, seeded):
    """「被隐藏」= 挂上总根下的 ``hidden`` 系统标签（v3 起不是资产的一列）。"""
    asset = view_repo.get_asset(seeded["hidden"], visibility=ALLOW_ALL)
    assert isinstance(asset, Asset)
    assert asset.is_deleted is False
    assert not hasattr(asset, "is_hidden")          # 列没了，DTO 字段也没了
    assert _is_hidden(media_db, seeded["hidden"]) is True
    assert _is_hidden(media_db, seeded["ok"]) is False


def test_set_hidden_hides_and_unhides_round_trip(
        media_db, asset_repo, view_repo, seeded,
):
    ops = AssetOpsService(asset_repo, view_repo, trash_service=None)
    seen: list[tuple[tuple[str, ...], str]] = []
    ops.assets_changed.connect(
        lambda _sender, *, asset_uuids, kind: seen.append(
            (tuple(asset_uuids), kind)))

    visible = _offline_view(seeded)
    assert view_repo.get_asset(seeded["ok"], visibility=visible) is not None

    # 隐藏：真的写库、真的从读路径消失、并广播
    result = ops.set_hidden([seeded["ok"]], hidden=True)
    assert result.hidden is True
    assert result.changed == (UUID(seeded["ok"]),)   # 与 TrashResult 同口径
    assert seen == [((seeded["ok"],), "hidden")]
    assert view_repo.get_asset(seeded["ok"], visibility=visible) is None
    assert _is_hidden(media_db, seeded["ok"]) is True

    # 幂等：再隐藏一次不算变更、不广播
    again = ops.set_hidden([seeded["ok"]], hidden=True)
    assert again.changed == ()
    assert again.unchanged == (UUID(seeded["ok"]),)
    assert len(seen) == 1

    # 取消隐藏：回到可见
    back = ops.set_hidden([seeded["ok"]], hidden=False)
    assert back.changed == (UUID(seeded["ok"]),)
    assert seen[-1] == ((seeded["ok"],), "unhidden")
    assert view_repo.get_asset(seeded["ok"], visibility=visible) is not None
    assert _is_hidden(media_db, seeded["ok"]) is False

    # 不存在的 uuid 归进 missing
    ghost = str(uuid4())
    assert ops.set_hidden([ghost]).missing == (UUID(ghost),)


def test_hidden_assets_stay_writable(media_db, asset_repo, view_repo, seeded):
    """隐藏是"别显示"，不是"别动"：写路径（相册成员 / 移动）照样成立。

    这条边界如果破了，用户唯一能做的就是把图 unhide 回来再操作 —— 而
    界面上本来就不显示它，等于没有任何入口。
    """
    ops = AssetOpsService(asset_repo, view_repo, trash_service=None)
    empty_id, empty_uuid = _add_album(media_db, "target")

    result = ops.add_to_album(empty_uuid, [seeded["hidden"]])
    assert [str(u) for u in result.added] == [seeded["hidden"]]

    members = media_db.connect().execute(
        "SELECT asset_id FROM album_assets WHERE album_id = ?", (empty_id,)
    ).fetchall()
    assert len(members) == 1
    # 加进相册之后它仍然是"隐藏"的：可见性由 assets.is_hidden 决定，
    # 与成员关系无关。
    assert view_repo.get_asset(seeded["hidden"], visibility=_offline_view(
        seeded)) is None


def test_hidden_asset_is_hidden_even_in_trash_view(media_db, view_repo, seeded):
    """隐藏是"哪儿都别出现"：回收站里也不列（CLI 用 --hidden 才能捞）。"""
    manifest = _trash_set(offline=[seeded["src_offline"]])
    assert seeded["deleted"] in {
        str(u) for u in view_repo.list_asset_uuids(manifest)
    }
    # 把回收站里那张也隐藏掉
    _hide(media_db, seeded["deleted"])
    assert seeded["deleted"] not in {
        str(u) for u in view_repo.list_asset_uuids(manifest)
    }
    assert seeded["deleted"] in {
        str(u) for u in view_repo.list_asset_uuids(
            AssetSet(visibility=ALLOW_ALL, order_key="deleted_at_desc"))
    }


# --------------------------------------------------------------------------- #
# 服务层：ViewService / ThumbnailService 只多一个参数
# --------------------------------------------------------------------------- #

class _AvailabilityStub:
    """ViewService / ThumbnailService 只按鸭子类型要两个方法。"""

    def __init__(self, offline=(), states=None) -> None:
        self._offline = tuple(offline)
        self._states = dict(states or {})

    def offline_source_ids(self):
        return self._offline

    def is_source_online(self, source_id):
        return int(source_id) not in self._offline

    def asset_states(self, uuids):
        return {
            str(u): self._states.get(
                str(u), SourceAvailability.DEVICE_OFFLINE
                if int(self._states.get(str(u), 0) or 0) else
                SourceAvailability.ONLINE)
            for u in uuids
        } if self._states else {}


def test_view_service_hides_hidden_and_offline_by_default(view_repo, seeded):
    view = ViewService(view_repo, availability=_AvailabilityStub(
        offline=[seeded["src_offline"]]))
    names = [a.original_name for a in view.list_assets(seeded["album_uuid"])]
    assert names == ["ok.jpg"]

    # 三种旗标依次放行
    assert len(view.list_assets(
        seeded["album_uuid"],
        visibility=visibility_for(hidden=True))) == 2
    assert [a.original_name for a in view.list_assets(
        VIRTUAL_ALL, visibility=visibility_for(hidden=True, offline=True))
    ] == ["ok.jpg", "hidden.jpg", "offline.jpg"]

    # 单条 / 路径同口径
    assert view.get_asset(seeded["hidden"]) is None
    assert view.get_asset(
        seeded["hidden"], visibility=ALLOW_ALL) is not None
    assert view.get_asset_full_path(seeded["offline"]) is None


def test_view_service_without_availability_keeps_persistent_filters(
        view_repo, seeded,
):
    """没有可用性服务：运行时那一段无从谈起，持久原因照样生效。"""
    view = ViewService(view_repo)
    names = [a.original_name for a in view.list_assets(seeded["album_uuid"])]
    assert names == ["ok.jpg", "offline.jpg"]      # 离线源不再被排除


class _FakeThumbRepo:
    def __init__(self, paths: dict[str, str]) -> None:
        self._paths = paths

    def get_paths(self, asset_uuid):
        return _Paths(self._paths.get(str(asset_uuid)))

    def get_paths_bulk(self, uuids):
        return {u: _Paths(self._paths.get(str(u))) for u in uuids}


class _Paths:
    def __init__(self, path: str | None) -> None:
        self._path = path

    def resolve(self, _spec):
        return self._path


class _ThumbAvailability:
    def __init__(self, offline_states: dict[str, SourceAvailability]) -> None:
        self._states = offline_states

    def asset_states(self, uuids):
        return {str(u): self._states.get(str(u), SourceAvailability.ONLINE)
                for u in uuids}

    def asset_state_of(self, asset_uuid):
        return self._states.get(str(asset_uuid), SourceAvailability.ONLINE)

    def is_source_online(self, source_id):
        return True

    def offline_source_ids(self):
        return ()


def _make_thumb_service(repo, availability) -> ThumbnailService:
    class _Task:
        def submit(self, *args, **kwargs):
            raise AssertionError("should not submit for offline assets")

    return ThumbnailService(_Task(), repo, None, availability=availability)


def test_thumbnail_paths_follow_the_same_visibility():
    repo = _FakeThumbRepo({"a1": "/t/a1.png", "b1": "/t/b1.png"})
    availability = _ThumbAvailability(
        {"b1": SourceAvailability.DEVICE_OFFLINE})
    thumbs = _make_thumb_service(repo, availability)

    assert thumbs.get_thumbnail_path("a1") == "/t/a1.png"
    assert thumbs.get_thumbnail_path("b1") is None          # 默认不交旧图
    assert thumbs.get_thumbnail_path(
        "b1", visibility=ALLOW_ALL) == "/t/b1.png"          # 诊断能拿

    assert thumbs.get_thumbnail_paths(["a1", "b1"]) == {"a1": "/t/a1.png"}
    assert thumbs.request_bulk(["b1"], visibility=VISIBLE) == 0
    assert thumbs._hidden_now(["a1", "b1"], VISIBLE) == {"b1"}
    assert thumbs._hidden_now(["a1", "b1"], ALLOW_ALL) == set()


# --------------------------------------------------------------------------- #
# AvailabilityService：离线影响面
# --------------------------------------------------------------------------- #

class _SourceStateStub:
    def __init__(self, states: dict[int, SourceAvailability]) -> None:
        self.states = states
        self.refreshed = 0
        self.availability_changed = Signal("availability_changed")

    def availability_snapshot(self):
        return dict(self.states)

    def availability_of(self, source_id: int) -> SourceAvailability:
        return self.states.get(int(source_id), SourceAvailability.UNKNOWN)

    def offline_source_ids(self):
        return tuple(sorted(
            sid for sid, state in self.states.items() if state.hides_assets))

    def summary(self):
        counts: dict[str, int] = {}
        for state in self.states.values():
            counts[state.value] = counts.get(state.value, 0) + 1
        return counts

    def refresh_all(self):
        self.refreshed += 1
        return dict(self.states)


def test_availability_service_reports_the_offline_impact(view_repo, seeded):
    state = _SourceStateStub({
        seeded["src_online"]: SourceAvailability.ONLINE,
        seeded["src_offline"]: SourceAvailability.DEVICE_OFFLINE,
    })
    availability = AvailabilityService(state, view_repo)

    assert availability.offline_source_ids() == (seeded["src_offline"],)
    assert availability.is_source_online(seeded["src_online"]) is True
    assert availability.is_source_online(seeded["src_offline"]) is False

    # 资产视角
    assert availability.asset_state_of(seeded["offline"]) is \
        SourceAvailability.DEVICE_OFFLINE
    assert availability.asset_states(
        [seeded["ok"], seeded["offline"], "junk"]) == {
        seeded["ok"]: SourceAvailability.ONLINE,
        seeded["offline"]: SourceAvailability.DEVICE_OFFLINE,
    }

    # 影响面默认只算"源要是在线就看得见的那批"（软删那张不算）
    assert [str(u) for u in availability.offline_asset_uuids(limit=0)] == [
        seeded["offline"],
    ]
    assert availability.offline_asset_count() == 1
    assert availability.offline_asset_count(
        visibility=ALLOW_ALL) == 2


def test_availability_service_refresh_and_forward(view_repo, seeded):
    state = _SourceStateStub({seeded["src_offline"]:
                             SourceAvailability.DEVICE_OFFLINE})
    availability = AvailabilityService(state, view_repo)
    seen: list[tuple[int, ...]] = []
    availability.availability_changed.connect(
        lambda _sender, *, source_ids: seen.append(tuple(source_ids)))
    availability.start()
    try:
        availability.refresh()
        assert state.refreshed == 1
        state.availability_changed.emit(state, source_ids=(2, 1))
        assert seen == [(1, 2)]
    finally:
        availability.shutdown()


# --------------------------------------------------------------------------- #
# 库视图：相册页底部的「回收站 / 未挂载 / 被隐藏」
# --------------------------------------------------------------------------- #

def _view_service(view_repo, seeded) -> ViewService:
    return ViewService(view_repo, availability=_AvailabilityStub(
        offline=[seeded["src_offline"]]))


def test_virtual_albums_include_the_library_views(view_repo, seeded):
    view = _view_service(view_repo, seeded)
    scopes = {str(u): view.get_scope(u) for u in view.list_album_uuids()}
    assert scopes[str(VIRTUAL_ALBUM_ALL_UUID)] == "active"
    assert scopes[str(VIRTUAL_ALBUM_TRASH_UUID)] == "deleted"
    assert scopes[str(VIRTUAL_ALBUM_OFFLINE_UUID)] == "offline"
    assert scopes[str(VIRTUAL_ALBUM_HIDDEN_UUID)] == "hidden"
    assert scopes[str(VIRTUAL_ALBUM_DUPLICATE_UUID)] == "duplicate"
    # 四个库视图 + All = 五个虚拟相册，物理相册只有夹具那一个
    assert len(scopes) == 6


def test_virtual_album_listing_paginates_like_a_physical_one(view_repo, seeded):
    """虚拟相册的 ``offset`` / ``limit`` 也要生效 —— 不能全量返回。

    真事：两万行的库上 ``list_assets(VIRTUAL_ALL)`` 把整张表都读出来，
    JSON 序列化后超过 ipc 的 4 MiB 帧上限，CLI 那条链路直接断掉（客户端还会
    把它翻译成"没有运行中的实例"）。分页口径必须和物理相册一致。
    """
    view = _view_service(view_repo, seeded)
    full = view.list_assets(VIRTUAL_ALBUM_ALL_UUID, offset=0, limit=100)
    assert len(full) == 1                      # 夹具里只有这张是可见的

    # 分页 = 全量按序切片，越界页是空的而不是"全量"
    assert [a.uuid for a in view.list_assets(
        VIRTUAL_ALBUM_ALL_UUID, offset=0, limit=1)] == [
        a.uuid for a in full[:1]]
    assert view.list_assets(VIRTUAL_ALBUM_ALL_UUID, offset=1, limit=1) == []
    assert view.list_assets(VIRTUAL_ALBUM_ALL_UUID, offset=0, limit=0) == []


def test_library_views_list_only_their_own_slice(view_repo, seeded):
    view = _view_service(view_repo, seeded)

    def uuids(album_uuid):
        return {str(u) for u in view.get_asset_uuids(album_uuid)}

    assert uuids(VIRTUAL_ALBUM_ALL_UUID) == {seeded["ok"]}
    assert uuids(VIRTUAL_ALBUM_TRASH_UUID) == {seeded["deleted"]}
    assert uuids(VIRTUAL_ALBUM_OFFLINE_UUID) == {seeded["offline"]}
    assert uuids(VIRTUAL_ALBUM_HIDDEN_UUID) == {seeded["hidden"]}
    # 物理相册仍按默认口径（离线 / 隐藏 / 软删都不在）
    assert uuids(seeded["album_uuid"]) == {seeded["ok"]}


def test_library_view_assets_are_readable_inside_their_view(view_repo, seeded):
    """「未挂载」页里的资产必须**在页内**能取到 DTO 与路径 —— 这正是该视图
    的意义（"盘拔了，这些是你看不见的东西"），口径靠 ``only`` 切片放行。"""
    view = _view_service(view_repo, seeded)
    offline_view = VIRTUAL_ALBUM_OFFLINE_UUID

    assets = view.list_assets(offline_view)
    assert [a.original_name for a in assets] == ["offline.jpg"]
    assert view.get_asset_full_path(seeded["offline"]) is None   # 默认口径仍不给

    scope_visibility = view.scope_visibility(offline_view)
    assert scope_visibility.allows(HiddenReason.SOURCE_OFFLINE) is True
    assert scope_visibility.only == frozenset({HiddenReason.SOURCE_OFFLINE})
    assert view.get_asset(
        seeded["offline"], visibility=scope_visibility) is not None


def test_view_service_exposes_the_reverse_membership(view_repo, seeded):
    """详情页回显"这张图在哪些相册里"走的就是这个出口（物理相册口径）。"""
    view = _view_service(view_repo, seeded)
    assert [str(u) for u in view.list_asset_album_uuids(
        seeded["ok"])] == [seeded["album_uuid"]]
    # 虚拟相册不参与成员关系
    assert all(view.get_scope(u) is None
               for u in view.list_asset_album_uuids(seeded["deleted"]))


def test_library_view_cover_and_neighbours_use_the_same_slice(view_repo, seeded):
    view = _view_service(view_repo, seeded)

    cover = view.get_album_cover(VIRTUAL_ALBUM_HIDDEN_UUID)
    assert cover is not None and cover.uuid == UUID(seeded["hidden"])
    # ``get_cover_asset`` 是同一份解析的"资产"出口（封面该解哪个文件看类型，
    # 视频封面要走缩略图，那时候需要 uuid 而不是路径）
    assert view.get_cover_asset(VIRTUAL_ALBUM_HIDDEN_UUID).uuid == cover.uuid
    # 封面路径同理：库视图的封面本来就在"那一类隐藏原因"里，默认口径会把它
    # 二次过滤成空白格（磁盘路径仍然取自 assets 行，不碰文件系统）
    assert view.get_cover_full_path(VIRTUAL_ALBUM_HIDDEN_UUID) is not None
    assert view.get_cover_full_path(VIRTUAL_ALBUM_OFFLINE_UUID) is not None

    prev, nxt, index, total = view.get_asset_neighbours(
        VIRTUAL_ALBUM_OFFLINE_UUID, seeded["offline"])
    assert (prev, nxt, index, total) == (None, None, 1, 1)


def _add_member(connector, *, album_id: int, asset_uuid: str,
                added_at: str) -> None:
    """把一张资产放进相簿，并钉死 ``album_assets.added_at``（封面兜底靠它）。"""
    conn = connector.connect()
    row = conn.execute("SELECT id, taken_at FROM assets WHERE uuid = ?",
                       (asset_uuid,)).fetchone()
    conn.execute(
        "INSERT INTO album_assets (album_id, asset_id, asset_taken_at,"
        " added_at) VALUES (?, ?, ?, ?)",
        (album_id, row[0], row[1], added_at),
    )
    conn.commit()


def _album_cover_fixture(media_db, source_repo):
    """一个相簿 + 两张「拍摄时间」与「加入时间」相反序的成员。

    返回 ``(album_uuid, 拍得晚但先加入, 拍得早但后加入)`` —— 封面该取后者
    （「最新加入」），而不是列表首项（``taken_at DESC`` 会给出前者）。
    """
    src = _add_source(source_repo, "cover-src", "/tmp/avail-cover")
    album_id, album_uuid = _add_album(media_db, "cover-order")
    shot_late = _add_asset(media_db, source_id=src, name="shot-late.jpg",
                           taken_at="2024-06-01T00:00:00")
    shot_early = _add_asset(media_db, source_id=src, name="shot-early.jpg",
                            taken_at="2020-01-01T00:00:00")
    _add_member(media_db, album_id=album_id, asset_uuid=shot_late,
                added_at="2024-01-01T00:00:00")
    _add_member(media_db, album_id=album_id, asset_uuid=shot_early,
                added_at="2024-02-01T00:00:00")
    return album_uuid, shot_late, shot_early


def test_album_cover_is_the_newest_added_member(media_db, source_repo, view_repo):
    """没有显式封面的物理相簿：封面取**最新加入**的成员，不是最旧 / 拍得最晚的。

    同一条口径在三个出口上必须一致：相簿 DTO 的 ``cover``（Web 页头 / 相簿卡片）、
    ``ViewService.get_cover_asset``（桌面端封面）、仓储的兜底查询。
    """
    album_uuid, shot_late, shot_early = _album_cover_fixture(
        media_db, source_repo)

    album = view_repo.get_album(album_uuid)
    assert album is not None
    assert str(album.cover) == shot_early
    # 按标题找相簿（导入规则的入口）走同一份封面解析
    assert str(view_repo.find_album_by_title("cover-order").cover) == shot_early

    assert str(view_repo.get_newest_member_asset(album_uuid).uuid) == shot_early
    assert str(ViewService(view_repo).get_cover_asset(album_uuid).uuid) == (
        shot_early)
    # 反证：网格首项（taken_at DESC）是另一张 —— 封面与列表顺序本来就不同源
    assert str(view_repo.list_assets(_album_set(album_uuid))[0].uuid) == (
        shot_late)


def test_explicit_album_cover_wins_and_a_hidden_one_falls_back(
        media_db, source_repo, view_repo):
    """显式封面优先；它一旦不可见就退回「最新加入」的可见成员（不落空）。"""
    album_uuid, shot_late, shot_early = _album_cover_fixture(
        media_db, source_repo)
    conn = media_db.connect()
    conn.execute(
        "UPDATE albums SET cover_asset_id = "
        "(SELECT id FROM assets WHERE uuid = ?)", (shot_late,))
    conn.commit()
    assert str(view_repo.get_album(album_uuid).cover) == shot_late

    _hide(media_db, shot_late)
    assert str(view_repo.get_album(album_uuid).cover) == shot_early


def test_hidden_view_is_empty_when_nothing_is_hidden(view_repo, seeded, media_db):
    _unhide_all(media_db)
    view = _view_service(view_repo, seeded)
    assert view.list_assets(VIRTUAL_ALBUM_HIDDEN_UUID) == []


def test_offline_view_is_empty_without_an_offline_source(view_repo, seeded):
    """没有离线源时切片是**空集**而不是"全都算"（``1 = 0`` 那段）。"""
    view = ViewService(view_repo, availability=_AvailabilityStub(offline=[]))
    assert view.list_assets(VIRTUAL_ALBUM_OFFLINE_UUID) == []


# --------------------------------------------------------------------------- #
# 命令面：三个旗标 + hide/unhide 真的挂上去了
# --------------------------------------------------------------------------- #

class _PermissiveContainer:
    class _Sentinel:
        def __getattr__(self, name):
            return self

        def __call__(self, *args, **kwargs):
            return self

        def __iter__(self):
            return iter(())

    def __init__(self) -> None:
        self._sentinel = self._Sentinel()

    def get(self, key, default=None):
        return self._sentinel if default is None else default

    def require(self, key):
        return self._sentinel

    def set(self, key, value):
        pass


def test_visibility_commands_and_flags_are_registered():
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.commands import album as album_commands
    from albuswall.cli.commands import asset as asset_commands
    from albuswall.cli.commands import source as source_commands
    from albuswall.cli.commands import thumbnail as thumbnail_commands

    registry = CommandRegistry()
    container = _PermissiveContainer()
    for module in (source_commands, asset_commands, thumbnail_commands,
                   album_commands):
        module.setup(registry, container)
    registry.freeze()

    names = set(registry.names(include_hidden=True, subject=frozenset({"admin"})))
    assert {
        "source.availability", "asset.offline", "asset.hide", "asset.unhide",
        "album.library",
    } <= names

    expectations = {
        "asset.list": {"deleted", "hidden", "offline"},
        "asset.get": {"deleted", "hidden", "offline"},
        "asset.uuids": {"deleted", "hidden", "offline"},
        "asset.path": {"deleted", "hidden", "offline"},
        "asset.thumbnail-path": {"hidden", "offline"},
        "asset.thumbnail-request": {"deleted", "hidden", "offline"},
        "thumbnail.paths": {"hidden", "offline"},
    }
    for path, wanted in expectations.items():
        command = registry.get(path)
        assert command is not None, path
        assert wanted <= {p.name for p in command.params}, path


# --------------------------------------------------------------------------- #
# 装配：一个 key 注入两个消费者，schema 版本跟上
# --------------------------------------------------------------------------- #

def test_schema_moved_hidden_into_tags_and_welded_the_builtin_albums(
        media_db,
):
    """当前形态（schema v2）：隐藏是系统标签、内置虚拟相册是 ``albums`` 的行。

    版本号从 v1 重新起算（v1 = 第一个带迁移通道的版本）；每次结构变更都要
    +1 并配一个 ``v{旧}_to_v{新}.py``（这次是 ``v1_to_v2.py``）。
    """
    from albuswall.common.constants.tags import (
        DUPLICATE_TAG_UUID,
        HIDDEN_TAG_NAME,
        KEEP_TAG_UUID,
        SYSTEM_TAG_ROOT_UUID,
    )

    assert SCHEMA_VERSION >= 2
    conn = media_db.connect()
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(assets)")}
    assert "is_hidden" not in columns and "hidden_at" not in columns

    # 四个系统标签焊死在库里：hidden 在**总根**，其余三个在 __system__ 下
    tags = {row["uuid"]: (row["parent_id"], row["name"])
            for row in conn.execute("SELECT uuid, parent_id, name FROM tags")}
    assert str(HIDDEN_TAG_UUID) in tags
    assert tags[str(HIDDEN_TAG_UUID)][0] is None            # 总根
    assert tags[str(HIDDEN_TAG_UUID)][1] == HIDDEN_TAG_NAME
    assert str(SYSTEM_TAG_ROOT_UUID) in tags
    root_id = conn.execute("SELECT id FROM tags WHERE uuid = ?",
                           (str(SYSTEM_TAG_ROOT_UUID),)).fetchone()["id"]
    for uuid in (DUPLICATE_TAG_UUID, KEEP_TAG_UUID):
        assert tags[str(uuid)][0] == root_id

    # 五个内置相册是 albums 的行，album_type 2..6、排在最前
    rows = conn.execute(
        "SELECT uuid, album_type, sort_order FROM albums "
        "WHERE album_type != 0 ORDER BY sort_order").fetchall()
    assert [r["album_type"] for r in rows] == [2, 3, 4, 5, 6]
    assert all(r["sort_order"] < 0 for r in rows)


def test_availability_service_is_wired_into_both_consumers(tmp_path):
    from albuswall.core import Container
    from albuswall.repositories.candidate import CandidateRepository
    from albuswall.repositories.import_ import ImportRepository
    from albuswall.repositories.thumbnail import ThumbnailRepository
    from albuswall.service import register_service

    main_conn = Connector(tmp_path / "data" / "db.db",
                          schema_file=DEFAULT_SCHEMA_FILE)
    cache_conn = Connector(tmp_path / "cache" / "cache.db")

    class _Task:
        def submit(self, *args, **kwargs):
            raise AssertionError("no submit")

    class _Trigger:
        def start(self, *args, **kwargs):
            pass

        def stop(self, *args, **kwargs):
            pass

    class _Reconciler:
        def register(self, *args, **kwargs):
            pass

        def unregister(self, *args, **kwargs):
            pass

    container = Container()
    container.set("ingest_source_repo", IngestSourceRepository(main_conn))
    container.set("view_repo", ViewRepository(main_conn))
    container.set("thumbnail_repo", ThumbnailRepository(main_conn))
    container.set("import_repo", ImportRepository(main_conn))
    container.set("candidate_repo", CandidateRepository(cache_conn))
    container.set("task_service", _Task())
    container.set("trigger_facade", _Trigger())
    container.set("reconciler", _Reconciler())
    container.set("ipc_service", None)
    try:
        register_service(container)

        availability = container.get("availability_service")
        assert isinstance(availability, AvailabilityService)
        assert container.get("view_service")._availability is availability
        assert container.get("thumbnail_service")._availability is availability
    finally:
        main_conn.close()
        cache_conn.close()
