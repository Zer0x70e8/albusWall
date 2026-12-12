# test_signal_sync: 服务信号 → 界面状态同步（presenter 订阅 service）。

"""界面刷新必须由**服务的事实**驱动，而不是"谁改的谁刷新"。

这条约定拆成三层，本模块各钉一段：

1. **service** 声明并发射信号（``album_changed`` / ``tags_changed`` /
   ``assets_changed`` / ``settings_changed`` …）；
2. **ui/utils** 的 :class:`SignalAdapter` 负责转接（含「工作线程 → 主线程」
   排队），工具本体是 ``albuswall.utils.signals``；
3. **presenter** 用 :meth:`Presenter.subscribe` 订阅，``stop()`` 时统一断开。

回归点（本次修的问题）：界面里改一个导入源会自己 ``reload()``，但命令层 /
IPC 通过同一个 ``SourceService`` 改源时界面没人听 —— 于是"命令行加了个源，
窗口里看不到"。现在 ``source_created`` / ``source_changed`` /
``source_deleted`` / ``sources_changed`` 都会让导入源页重新拉列表。

用例只用假的 service（不碰数据库 / 配置），窗口取离屏的 ``Window()``。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from albuswall.core.container import Container
from albuswall.service.album.service import AlbumService
from albuswall.service.asset.command.ops import AssetOpsService
from albuswall.service.tag.service import TagService
from albuswall.ui.presenter.base import Presenter
from albuswall.ui.presenter.source_presenter import SourcePresenter
from albuswall.ui.window.window import Window
from albuswall.utils.signals import SignalDescriptor

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ---------------------------------------------------------------------------
# 夹具 / 假件
# ---------------------------------------------------------------------------
@pytest.fixture
def window(qapp) -> Iterator[Window]:
    widget = Window()
    yield widget
    widget.deleteLater()


class _Probe(Presenter):
    """一个只用来验证订阅机制的最小 presenter。"""

    name = "probe"


class _FakeSource:
    source_created = SignalDescriptor("source_created")
    source_changed = SignalDescriptor("source_changed")
    source_deleted = SignalDescriptor("source_deleted")

    def __init__(self) -> None:
        self.rows: list[Any] = []

    def list_sources(self) -> list[Any]:
        return list(self.rows)


class _FakeTrash:
    sources_changed = SignalDescriptor("sources_changed")


class _SourceRow:
    """够 :class:`SourceCardModel` 读的导入源行。"""

    def __init__(self, source_id: int, title: str) -> None:
        self.id = source_id
        self.uuid = str(source_id)
        self.title = title
        self.description = ""
        self.source_path = f"/tmp/{title}"
        self.disabled = False


def _process(qapp) -> None:
    """把排队到主线程的槽跑掉（``queued=True`` 的语义）。"""
    for _ in range(3):
        qapp.processEvents()


# ---------------------------------------------------------------------------
# 1) 订阅机制本身
# ---------------------------------------------------------------------------
class _SignalOwner:
    changed = SignalDescriptor("changed")


def test_subscribe_delivers_on_the_main_thread(qapp) -> None:
    owner = _SignalOwner()
    presenter = _Probe(Container())
    presenter.start()

    seen: list[dict[str, Any]] = []
    connection = presenter.subscribe(
        owner, "changed", lambda **kw: seen.append(kw), queued=True)

    assert connection is not None
    owner.changed.emit(owner, source_id=7)
    assert seen == []                 # 排队中，还没到主线程
    _process(qapp)
    assert seen == [{"source_id": 7}]

    presenter.stop()


def test_stop_releases_every_subscription(qapp) -> None:
    owner = _SignalOwner()
    presenter = _Probe(Container())
    presenter.start()

    seen: list[dict[str, Any]] = []
    presenter.subscribe(
        owner, "changed", lambda **kw: seen.append(kw), queued=True)
    presenter.stop()

    owner.changed.emit(owner, source_id=1)
    _process(qapp)
    assert seen == []
    assert len(presenter.signals) == 0


def test_subscribe_tolerates_missing_service_and_signal() -> None:
    presenter = _Probe(Container())
    assert presenter.subscribe(None, "changed", lambda **_: None) is None
    assert presenter.subscribe(object(), "changed", lambda **_: None) is None
    assert presenter.subscribe(_SignalOwner(), "missing", lambda **_: None) is None


# ---------------------------------------------------------------------------
# 2) 导入源页（本次修的 bug）
# ---------------------------------------------------------------------------
def _source_presenter(window: Window) -> tuple[SourcePresenter, _FakeSource, _FakeTrash]:
    container = Container()
    service = _FakeSource()
    trash = _FakeTrash()
    container.set("source_service", service)
    container.set("source_trash_service", trash)
    presenter = SourcePresenter(container, window=window)
    presenter.start()
    return presenter, service, trash


def test_source_page_reloads_when_the_service_creates_a_source(qapp, window) -> None:
    presenter, service, _trash = _source_presenter(window)
    assert presenter.model.rowCount() == 0

    # 命令层 / IPC 的写：只发信号，没有本地 reload()
    service.rows.append(_SourceRow(3, "added-from-cli"))
    service.source_created.emit(service, source_id=3)
    _process(qapp)

    assert presenter.model.rowCount() == 1
    presenter.stop()


def test_source_page_reloads_when_the_trash_purges_a_source(qapp, window) -> None:
    presenter, service, trash = _source_presenter(window)
    service.rows.append(_SourceRow(4, "gone"))
    service.source_created.emit(service, source_id=4)
    _process(qapp)
    assert presenter.model.rowCount() == 1

    service.rows.clear()
    trash.sources_changed.emit(trash, source_id=4, kind="purged")
    _process(qapp)
    assert presenter.model.rowCount() == 0
    presenter.stop()


def test_source_page_stops_listening_after_stop(qapp, window) -> None:
    presenter, service, _trash = _source_presenter(window)
    presenter.stop()

    calls: list[int] = []
    original = presenter.reload
    presenter.reload = lambda: (calls.append(1), original())[1]

    service.source_created.emit(service, source_id=5)
    _process(qapp)
    assert calls == []


# ---------------------------------------------------------------------------
# 3) 服务信号：真的在写成功之后才发
# ---------------------------------------------------------------------------
#: 假件里的 uuid 必须是**合法 UUID**：服务层的 ``to_uuid`` 会真解析。
ALBUM_UUID = "11111111-1111-1111-1111-111111111111"
TAG_UUID = "22222222-2222-2222-2222-222222222222"
ASSET_UUID = "33333333-3333-3333-3333-333333333333"


class _FakeAlbumRepo:
    def __init__(self) -> None:
        self.created: list[Any] = []

    def create(self, album: Any) -> Any:
        self.created.append(album)
        return ALBUM_UUID

    def update(self, album_uuid: Any, patch: Any) -> bool:
        return True

    def soft_delete(self, album_uuid: Any, cascade: bool = False) -> bool:
        return True

    def restore(self, album_uuid: Any) -> bool:
        return True


class _FakeViewRepo:
    class _Album:
        uuid = ALBUM_UUID
        title = "t"

    def get_album(self, album_uuid: Any) -> Any:
        return self._Album()

    def is_trash_album(self, album_uuid: Any) -> bool:
        return False

    def is_system_album(self, album_uuid: Any) -> bool:
        return False

    def album_exists(self, album_uuid: Any) -> bool:
        return True


def test_album_service_broadcasts_writes() -> None:
    from albuswall.dto.album.command import AlbumCreate

    service = AlbumService(_FakeAlbumRepo(), _FakeViewRepo())
    seen: list[tuple[str, str]] = []

    def collect(_sender: Any, *, album_uuid: str, kind: str) -> None:
        seen.append((album_uuid, kind))

    AlbumService.album_changed.connect(collect)
    try:
        service.create(AlbumCreate(title="x"))
        service.rename(ALBUM_UUID, "y")
        service.delete(ALBUM_UUID)
        service.restore(ALBUM_UUID)
    finally:
        AlbumService.album_changed.disconnect(collect)

    assert seen == [
        (ALBUM_UUID, "created"),
        (ALBUM_UUID, "updated"),
        (ALBUM_UUID, "deleted"),
        (ALBUM_UUID, "restored"),
    ]


class _FakeTagRepo:
    def __init__(self) -> None:
        self.created: list[Any] = []

    def find_by_name(self, parent: Any, name: str) -> None:
        return None

    def create(self, tag: Any) -> str:
        self.created.append(tag)
        return TAG_UUID

    def exists(self, tag_uuid: Any) -> bool:
        return True

    def update(self, tag_uuid: Any, patch: Any) -> bool:
        return True

    def get_tag(self, tag_uuid: Any) -> Any:
        return type("Tag", (), {
            "uuid": TAG_UUID, "parent_uuid": None, "name": "n",
            "display_name": "n",
        })()

    def list_tags(self) -> list[Any]:
        return []

    def restore(self, tag_uuid: Any) -> bool:
        return True


def test_tag_service_broadcasts_writes() -> None:
    service = TagService(_FakeTagRepo())
    seen: list[tuple[str, str]] = []

    def collect(_sender: Any, *, tag_uuid: str, kind: str) -> None:
        seen.append((tag_uuid, kind))

    TagService.tags_changed.connect(collect)
    try:
        service.create("cat")
        service.rename(TAG_UUID, "cat2")
        service.update(TAG_UUID, sort_order=3)
    finally:
        TagService.tags_changed.disconnect(collect)

    assert seen == [
        (TAG_UUID, "created"),
        (TAG_UUID, "renamed"),
        (TAG_UUID, "updated"),
    ]


class _FakeAssetRepo:
    def set_favorite(self, asset_uuid: Any, favorite: bool) -> None:
        return None


class _FakeAssetViewRepo:
    class _Asset:
        is_favorite = False

    def get_asset(self, asset_uuid: Any, **kwargs: Any) -> Any:
        return self._Asset()


def test_asset_ops_broadcasts_only_real_changes() -> None:
    service = AssetOpsService(
        _FakeAssetRepo(), _FakeAssetViewRepo(), trash_service=None)
    seen: list[tuple[tuple[str, ...], str]] = []

    def collect(_sender: Any, *, asset_uuids: Any, kind: str) -> None:
        seen.append((tuple(asset_uuids), kind))

    AssetOpsService.assets_changed.connect(collect)
    try:
        # 值是改的：发
        service.set_favorite(ASSET_UUID, True)
        # 值没变：不写库、不发
        service.set_favorite(ASSET_UUID, False)
    finally:
        AssetOpsService.assets_changed.disconnect(collect)

    assert seen == [((ASSET_UUID,), "favorite")]


# ---------------------------------------------------------------------------
# 4) 源没了 → 资产视图（网格 / 相册封面 / 标签栏）必须追平
# ---------------------------------------------------------------------------
class _FakeSourceSignals:
    """只有信号的源服务：删除走回收站路径，所以两条信号都要有。"""

    source_created = SignalDescriptor("source_created")
    source_changed = SignalDescriptor("source_changed")
    source_deleted = SignalDescriptor("source_deleted")


def test_main_refreshes_asset_views_when_a_source_disappears(qapp, window) -> None:
    """删源 = 整源资产不可见（``active_asset_where`` 联查源），网格必须重拉。

    回归点：源域的信号以前只有导入源页在听，内容网格完全不知道
    "我刚看到的一整屏缩略图已经不成立了"。
    """
    from albuswall.ui.presenter.content_presenter import ContentPresenter
    from albuswall.ui.presenter.main import MainPresenter

    container = Container()
    service = _FakeSourceSignals()
    trash = _FakeTrash()
    container.set("source_service", service)
    container.set("source_trash_service", trash)

    main = MainPresenter(container, window=window)
    content = ContentPresenter(container, window=window, parent=main)
    main.add_child(content)

    refreshes: list[str] = []
    content.refresh = lambda: refreshes.append("refresh")

    main._bind_backend()
    try:
        # UI 删源（软删，主线程发射）
        trash.sources_changed.emit(trash, source_id=1, kind="soft_delete")
        _process(qapp)
        assert refreshes == ["refresh"]

        # 异步硬清（工作线程发射）
        refreshes.clear()
        trash.sources_changed.emit(trash, source_id=1, kind="purged")
        _process(qapp)
        assert refreshes == ["refresh"]

        # 命令层硬删
        refreshes.clear()
        service.source_deleted.emit(service, source_id=1)
        _process(qapp)
        assert refreshes == ["refresh"]
    finally:
        main.unsubscribe_all()


class _FakeAvailabilitySignals:
    """只有信号的可用性服务（真服务的判定链在源域，这里只关心广播）。"""

    availability_changed = SignalDescriptor("availability_changed")


def test_main_refreshes_asset_views_when_a_drive_is_ejected(qapp, window) -> None:
    """拔盘 = 整源资产不可见（运行时事实，与软删同构），网格必须重拉。

    回归点：可用性变化以前没有任何界面订阅者，于是拔盘之后网格里留着的还是
    拔盘前那批缩略图 —— 看起来一切正常，点开却什么都没有。服务层已经把这些
    资产从读路径过滤掉了，界面要做的就是重拉。
    """
    from albuswall.ui.presenter.content_presenter import ContentPresenter
    from albuswall.ui.presenter.main import MainPresenter

    container = Container()
    availability = _FakeAvailabilitySignals()
    container.set("source_service", _FakeSourceSignals())
    container.set("source_trash_service", _FakeTrash())
    container.set("availability_service", availability)

    main = MainPresenter(container, window=window)
    content = ContentPresenter(container, window=window, parent=main)
    main.add_child(content)

    refreshes: list[str] = []
    content.refresh = lambda: refreshes.append("refresh")

    main._bind_backend()
    try:
        # 设备拔掉（源域在主线程重判后广播）
        availability.availability_changed.emit(availability, source_ids=(2,))
        _process(qapp)
        assert refreshes == ["refresh"]

        # 插回去同理
        refreshes.clear()
        availability.availability_changed.emit(availability, source_ids=(2,))
        _process(qapp)
        assert refreshes == ["refresh"]
    finally:
        main.unsubscribe_all()


class _VanishingViewService:
    """``get_asset`` 只在 ``alive`` 为真时给东西（模拟源被删后资产消失）。"""

    def __init__(self) -> None:
        self.alive = True

    def get_asset(self, asset_uuid: Any, **kwargs: Any) -> Any:
        return object() if self.alive else None

    def get_scope(self, album_uuid: Any) -> str | None:
        return None


def test_viewer_leaves_an_asset_that_vanished_with_its_source(
        qapp, window, monkeypatch) -> None:
    """详情页开着的那张图随源消失：翻到邻居，没有邻居就收起详情页。"""
    from albuswall.ui.presenter import viewer_presenter as viewer_module
    from albuswall.ui.presenter.viewer_presenter import (
        ViewerContext,
        ViewerPresenter,
    )

    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)

    container = Container()
    service = _FakeSourceSignals()
    trash = _FakeTrash()
    view = _VanishingViewService()
    container.set("source_service", service)
    container.set("source_trash_service", trash)
    container.set("view_service", view)

    window.overlay.setCurrentWidget(window.detail)
    presenter = ViewerPresenter(container, window=window)
    presenter._bind_backend()
    presenter._ctx = ViewerContext(
        album_uuid="album", current_asset_uuid="u-1")
    presenter._next_uuid = "u-2"

    navigated: list[str] = []
    presenter.navigate = lambda asset_uuid: navigated.append(asset_uuid) or True

    # 资产还在：只追平数据面，不翻页
    view.alive = True
    trash.sources_changed.emit(trash, source_id=1, kind="soft_delete")
    _process(qapp)
    assert navigated == []

    # 资产没了：翻到邻居
    view.alive = False
    service.source_deleted.emit(service, source_id=1)
    _process(qapp)
    assert navigated == ["u-2"]

    presenter.unsubscribe_all()
    window.overlay.show_blank()


# ---------------------------------------------------------------------------
# 5) 「没有当前源」这个状态：右侧必须收起，左侧补选相邻项
# ---------------------------------------------------------------------------
class _SelectableSourceService(_FakeSourceSignals):
    """带 ``list_sources`` / ``get_source`` 的假源服务（删掉某条就返回少一条）。"""

    def __init__(self, rows: list[Any]) -> None:
        self.rows = list(rows)

    def list_sources(self) -> list[Any]:
        return list(self.rows)

    def get_source(self, source_id: Any) -> Any:
        for row in self.rows:
            if row.id == int(source_id):
                return row
        return None


def _source_page(window, rows: list[Any]):
    """装好一页导入源（容器里只有源服务，其余服务缺席 → 静默降级）。"""
    container = Container()
    service = _SelectableSourceService(rows)
    container.set("source_service", service)
    container.set("source_trash_service", _FakeTrash())
    presenter = SourcePresenter(container, window=window)
    presenter.start()
    return presenter, service


def test_dropping_the_current_source_closes_the_detail_and_selects_a_neighbour(
        qapp, window) -> None:
    """当前源被删掉：右侧表单收起，左侧光标落在**原行号**上（下一项顶上来）。"""
    rows = [_SourceRow(1, "a"), _SourceRow(2, "b"), _SourceRow(3, "c")]
    presenter, service = _source_page(window, rows)
    view = presenter._view

    # 打开第 2 条（详情模式开着，表单是它的）
    presenter._open_row(1)
    assert presenter._current_id == 2
    assert view._detail_mode is True

    # 外部把它删了（命令层 / 回收站异步 purge 都是这条路）
    service.rows = [rows[0], rows[2]]
    presenter.reload()

    assert presenter._current_id == 3, "应补选下一项"
    assert view._detail_mode is False, "没有当前源时右侧必须收起"
    assert view.current_row() == 1, "光标停在原行号（下一项顶上来）"
    presenter.stop()


def test_dropping_the_last_source_falls_back_to_the_previous_row(
        qapp, window) -> None:
    """删掉的是最后一项：光标退到上一行（vim 里 ``dd`` 到末行的行为）。"""
    rows = [_SourceRow(1, "a"), _SourceRow(2, "b")]
    presenter, service = _source_page(window, rows)
    view = presenter._view

    presenter._open_row(1)
    assert presenter._current_id == 2

    service.rows = [rows[0]]
    presenter.reload()

    assert presenter._current_id == 1
    assert view.current_row() == 0
    assert view._detail_mode is False
    presenter.stop()


def test_emptying_the_list_leaves_no_selection_and_no_detail(qapp, window) -> None:
    rows = [_SourceRow(1, "a")]
    presenter, service = _source_page(window, rows)
    presenter._open_row(0)

    service.rows = []
    presenter.reload()

    assert presenter._current_id is None
    assert presenter._view._detail_mode is False
    assert presenter._view.current_row() == -1
    presenter.stop()


def test_apply_without_a_current_source_closes_the_pane(qapp, window) -> None:
    """「应用」在无当前源时不再静默 no-op：收敛到「收起右侧 + 补选相邻项」。"""
    rows = [_SourceRow(1, "a"), _SourceRow(2, "b")]
    presenter, _service = _source_page(window, rows)

    presenter._current_id = None          # 界面停在坏状态上
    presenter._current_row = 0
    presenter._on_apply_requested()

    assert presenter._view._detail_mode is False
    assert presenter._current_id == 1     # 补选到原行号那一项
    presenter.stop()


def test_closing_the_detail_keeps_a_selection(qapp, window) -> None:
    """收起表单 ≠ 这条源没了：左侧仍有一项选中，且不重开表单。"""
    rows = [_SourceRow(1, "a"), _SourceRow(2, "b"), _SourceRow(3, "c")]
    presenter, _service = _source_page(window, rows)
    view = presenter._view

    presenter._open_row(1)
    assert view._detail_mode is True

    view.close_detail()                   # 用户按 ✕

    assert view._detail_mode is False
    assert presenter._current_id == 2, "同一条源仍然选中"
    assert view.current_row() == 1
    presenter.stop()
