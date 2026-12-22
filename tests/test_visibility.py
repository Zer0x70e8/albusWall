# test_visibility: 「资产为什么看不见」只有一个定义、一个参数、一处实现。

"""这个模块钉住**统一可见性**架构的四层契约。

四种隐藏原因（``HiddenReason``）：

===========================  ========  =============================================
``DELETED``                  持久      ``assets.is_deleted``（回收站）
``SOURCE_DELETED``           持久      ``ingest_source.is_deleted``（整源下线）
``USER_HIDDEN``              持久      ``assets.is_hidden``（用户主动隐藏）
``SOURCE_OFFLINE``           运行时    ``SourceAvailability``（拔盘 / 挂载失败 / 目录消失）
===========================  ========  =============================================

分层：

* **一条定义**：:class:`~albuswall.dto.visibility.AssetVisibility`（放行哪些原因）；
* **一处实现**：``repositories/utils/visibility.visible_where`` /
  ``deleted_where`` —— 持久原因拼进默认谓词，运行时原因按快照拼 ``NOT IN``；
* **一个参数**：仓储 / 服务 / 命令的读接口统一收 ``visibility``，不再有
  ``include_deleted`` / ``include_offline`` 这类逐项布尔；
* **数据不丢**：默认过滤，``ALLOW_ALL`` 与各旗标随时能查到（CLI 全都能查）。
"""

from __future__ import annotations

from uuid import UUID, uuid4

import pytest

from albuswall.common.constants.albums import (
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
)
from albuswall.common.enums import SourceAvailability
from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.album import Asset
from albuswall.dto.source.command import IngestSourceCreate
from albuswall.dto.source.query import MANUAL_SOURCE_ID, IngestSource
from albuswall.dto.visibility import (
    ALLOW_ALL,
    TRASH,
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
    deleted_where,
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
        "allow=deleted,source_deleted; only=-; offline=2")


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
    assert "a.is_hidden = 0" in clause
    assert "EXISTS (SELECT 1 FROM ingest_source AS s" in clause
    # 没有离线快照就不拼第 4 段
    assert "NOT IN" not in clause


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
    assert "is_hidden = 0" in clause
    assert "NOT IN" in clause
    # 只放行拔盘 → 删除 / 隐藏照样过滤，且不再拼排除集
    clause, params = visible_where("", VISIBLE_IF_ONLINE.with_offline([9]))
    assert params == ()
    assert "is_deleted = 0" in clause and "NOT IN" not in clause


def test_deleted_where_flips_only_the_lifecycle_clause():
    clause, params = deleted_where("", TRASH.with_offline([4]))
    assert "is_deleted = 1" in clause
    assert "is_hidden = 0" in clause        # 隐藏的资产在回收站里也不出现
    assert params == (4,)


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
    assert "a.is_hidden" not in clause
    assert "NOT IN" not in clause
    # 旧名字仍然指向同一段（兼容既有调用点）
    assert active_asset_where("a") == clause
    # 与读路径口径的差别恰好是"隐藏"那一段
    assert visible_where("a")[0] == f"a.is_deleted = 0 AND a.is_hidden = 0 AND " \
        f"EXISTS (SELECT 1 FROM ingest_source AS s " \
        f"        WHERE s.id = a.source_id AND s.is_deleted = 0)"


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


def _add_asset(connector, *, source_id: int, name: str,
               taken_at: str = "2024-01-01T00:00:00",
               album_id: int | None = None,
               is_deleted: int = 0, is_hidden: int = 0) -> str:
    uuid = str(uuid4())
    # Connector 的连接是**线程本地长连接**：不要 with closing() 它。
    conn = connector.connect()
    conn.execute(
        """
        INSERT INTO assets (uuid, file_path, source_id, original_name,
                            mime_type, file_hash, width, height,
                            taken_at, is_deleted, is_hidden)
        VALUES (?, ?, ?, ?, 'image/jpeg', ?, 100, 100, ?, ?, ?)
        """,
        (uuid, name, source_id, name, uuid, taken_at, is_deleted, is_hidden),
    )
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
                             album_id=album_id, is_hidden=1),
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


# --------------------------------------------------------------------------- #
# 仓储层：一个参数控制四段可见性
# --------------------------------------------------------------------------- #

def test_repository_default_hides_every_hidden_reason(view_repo, seeded):
    visible = _offline_view(seeded)
    uuids = {str(u) for u in view_repo.list_asset_uuids_by_scope(
        "active", visibility=visible)}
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
    assert {str(u) for u in view_repo.list_asset_uuids_by_scope(
        "active", visibility=hidden_only)} == {seeded["ok"], seeded["hidden"]}

    # 回收站口径：只有软删那一张（离线 + 软删的那张被离线段挡住）
    trash = TRASH.with_offline([seeded["src_offline"]])
    assert {str(u) for u in view_repo.list_asset_uuids_by_scope(
        "deleted", visibility=trash)} == {seeded["deleted"]}

    # 什么都放行 → 五张全在（含软删 / 隐藏 / 离线）
    assert len(view_repo.list_asset_uuids_by_scope(
        "active", visibility=ALLOW_ALL)) == 5


def test_repository_counts_and_neighbours_share_the_same_filter(view_repo,
                                                               seeded):
    visible = _offline_view(seeded)
    assert view_repo.count_assets(seeded["album_uuid"], visibility=visible) == 1
    assert view_repo.count_assets(
        seeded["album_uuid"], visibility=ALLOW_ALL) == 5

    prev, nxt, index, total = view_repo.get_neighbours_by_album(
        seeded["album_uuid"], seeded["ok"], visibility=visible)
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
        members = {str(u) for u in view_repo.list_asset_uuids_by_album(
            album_uuid, visibility=ALLOW_ALL)}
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

def test_asset_dto_exposes_the_hidden_fields(media_db, view_repo, seeded):
    asset = view_repo.get_asset(seeded["hidden"], visibility=ALLOW_ALL)
    assert isinstance(asset, Asset)
    assert asset.is_hidden is True
    assert asset.is_deleted is False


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
    stored = view_repo.get_asset(seeded["ok"], visibility=ALLOW_ALL)
    assert stored.is_hidden is True and stored.hidden_at is not None

    # 幂等：再隐藏一次不算变更、不广播
    again = ops.set_hidden([seeded["ok"]], hidden=True)
    assert again.changed == ()
    assert again.unchanged == (UUID(seeded["ok"]),)
    assert len(seen) == 1

    # 取消隐藏：回到可见
    back = ops.set_hidden([seeded["ok"]], hidden=False)
    assert back.changed == (UUID(seeded["ok"]),)
    assert seen[-1] == ((seeded["ok"],), "unhidden")
    restored = view_repo.get_asset(seeded["ok"], visibility=visible)
    assert restored is not None and restored.is_hidden is False
    assert restored.hidden_at is None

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


def test_hidden_asset_is_hidden_even_in_trash_view(view_repo, seeded):
    """隐藏是"哪儿都别出现"：回收站里也不列（CLI 用 --hidden 才能捞）。"""
    manifest = TRASH.with_offline([seeded["src_offline"]])
    assert seeded["deleted"] in {
        str(u) for u in view_repo.list_asset_uuids_by_scope(
            "deleted", visibility=manifest)
    }
    # 把回收站里那张也隐藏掉
    view_repo._execute(
        "UPDATE assets SET is_hidden = 1 WHERE uuid = ?", (seeded["deleted"],))
    assert seeded["deleted"] not in {
        str(u) for u in view_repo.list_asset_uuids_by_scope(
            "deleted", visibility=manifest)
    }
    assert seeded["deleted"] in {
        str(u) for u in view_repo.list_asset_uuids_by_scope(
            "deleted", visibility=ALLOW_ALL)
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


def test_virtual_albums_include_the_three_library_views(view_repo, seeded):
    view = _view_service(view_repo, seeded)
    scopes = {str(u): view.get_scope(u) for u in view.list_album_uuids()}
    assert scopes[str(VIRTUAL_ALBUM_ALL_UUID)] == "active"
    assert scopes[str(VIRTUAL_ALBUM_TRASH_UUID)] == "deleted"
    assert scopes[str(VIRTUAL_ALBUM_OFFLINE_UUID)] == "offline"
    assert scopes[str(VIRTUAL_ALBUM_HIDDEN_UUID)] == "hidden"
    # 三个库视图 + All = 四个虚拟相册，物理相册只有夹具那一个
    assert len(scopes) == 5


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


def test_hidden_view_is_empty_when_nothing_is_hidden(view_repo, seeded, media_db):
    media_db.connect().execute("UPDATE assets SET is_hidden = 0")
    media_db.connect().commit()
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

def test_schema_version_covers_the_hidden_columns(media_db):
    """``is_hidden`` 是 schema 的一部分：版本号必须跟着走。

    版本号从 v1 重新起算（v1 = 第一个带迁移通道的版本），``is_hidden`` 就在这个
    形态里；此后每次结构变更都要 +1 并配一个 ``v{旧}_to_v{新}.py``。
    """
    assert SCHEMA_VERSION >= 1
    columns = {
        row["name"] for row in media_db.connect().execute(
            "PRAGMA table_info(assets)").fetchall()
    }
    assert {"is_hidden", "hidden_at"} <= columns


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
