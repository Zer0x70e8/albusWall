# test_viewer_navigation: 详情页 presenter 的导航接口（相册顺序上的翻页）。

"""``ViewerPresenter`` 的导航是「相册顺序」上的，不是「邻居」上的：

* ``navigate_to_index(row)`` / ``first_asset()`` / ``last_asset()`` /
  ``navigate_relative(offset)`` 都按 ``_nav_uuids``（
  ``ViewService.get_asset_uuids`` 的顺序）算目标；
* ``position`` 把「第几张 / 共几张」暴露出来，和详情页状态栏说的是同一件事；
* 全部返回 ``bool``（真的翻动了没有），可以被快捷键槽直接当处理函数用。

这里刻意**不装任何服务**（容器空、``ViewService`` 缺席）：presenter 的设计
就是「缺服务时功能退化，不崩」，导航的索引算术也只有在这种情况下才能被测
得干净。``get_loader`` 换成 ``None``，免得为一次翻页拉起解码线程池。
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from albuswall.core.container import Container
from albuswall.ui.presenter import viewer_presenter as viewer_module
from albuswall.ui.presenter.viewer_presenter import ViewerContext, ViewerPresenter
from albuswall.ui.window.window import Window

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 一小相册（顺序即 ``get_asset_uuids`` 的顺序）。
ALBUM = ("u-1", "u-2", "u-3")


@pytest.fixture
def viewer(qapp, monkeypatch: pytest.MonkeyPatch) -> Iterator[ViewerPresenter]:
    """一个接好视图、但没有任何服务的详情页 presenter。"""
    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)

    window = Window()
    window.resize(800, 600)
    window.overlay.setCurrentWidget(window.detail)

    presenter = ViewerPresenter(Container(), window=window)
    presenter.on_start()
    presenter._nav_uuids = list(ALBUM)
    presenter._ctx = ViewerContext(
        album_uuid="album", current_asset_uuid="u-2")
    # 视图侧也装上同一份顺序：整条导航链（视图 → presenter）都能跑
    window.detail.set_navigation_items(
        [(uuid, None) for uuid in ALBUM], current="u-2")
    yield presenter
    window.overlay.show_blank()
    window.deleteLater()


# ---------------------------------------------------------------------------
# 位置
# ---------------------------------------------------------------------------
def test_position_matches_the_album_order(viewer: ViewerPresenter) -> None:
    assert viewer.position == (1, 3)


def test_position_is_unknown_without_a_context(viewer: ViewerPresenter) -> None:
    viewer.close()

    assert viewer.position == (-1, 3)


def test_position_is_unknown_for_an_asset_outside_the_album(
        viewer: ViewerPresenter) -> None:
    viewer._ctx = ViewerContext(album_uuid="album", current_asset_uuid="gone")

    assert viewer.position == (-1, 3)


# ---------------------------------------------------------------------------
# 翻页
# ---------------------------------------------------------------------------
def test_navigate_to_index_opens_that_asset(viewer: ViewerPresenter) -> None:
    assert viewer.navigate_to_index(0) is True
    assert viewer.current_asset_uuid == "u-1"
    assert viewer.position == (0, 3)


def test_first_and_last_asset(viewer: ViewerPresenter) -> None:
    assert viewer.last_asset() is True
    assert viewer.current_asset_uuid == "u-3"

    assert viewer.first_asset() is True
    assert viewer.current_asset_uuid == "u-1"


def test_navigation_relative_walks_the_album(viewer: ViewerPresenter) -> None:
    assert viewer.navigate_relative(1) is True
    assert viewer.current_asset_uuid == "u-3"

    # 已经最后一张：不环绕
    assert viewer.navigate_relative(1) is False
    assert viewer.current_asset_uuid == "u-3"

    assert viewer.navigate_relative(-2) is True
    assert viewer.current_asset_uuid == "u-1"

    assert viewer.navigate_relative(0) is False
    assert viewer.navigate_relative("x") is False       # type: ignore[arg-type]


def test_navigation_rejects_out_of_range_indices(viewer: ViewerPresenter) -> None:
    assert viewer.navigate_to_index(3) is False
    assert viewer.navigate_to_index(-1) is False
    assert viewer.navigate_to_index("x") is False      # type: ignore[arg-type]
    assert viewer.current_asset_uuid == "u-2"


def test_navigation_needs_the_detail_page(viewer: ViewerPresenter) -> None:
    """详情页收起后，``viewer.*`` 一律 no-op（快捷键槽靠这个返回值判断）。"""
    viewer._window.overlay.show_blank()

    assert viewer.is_detail_open is False
    assert viewer.navigate_to_index(0) is False
    assert viewer.first_asset() is False
    assert viewer.last_asset() is False
    assert viewer.navigate_relative(1) is False


def test_navigation_without_album_order_falls_back_to_neighbours(
        viewer: ViewerPresenter) -> None:
    """视图服务缺席时拿不到相册顺序：退回上/下一张这两个邻居。"""
    viewer._nav_uuids = []
    viewer._prev_uuid, viewer._next_uuid = "u-1", "u-3"
    viewer._ctx = ViewerContext(album_uuid="album", current_asset_uuid="u-2")

    assert viewer.position == (-1, 0)          # 没有顺序就没有「第几张」
    assert viewer.navigate_relative(1) is True
    assert viewer.current_asset_uuid == "u-3"


# ---------------------------------------------------------------------------
# 导航条：翻页不重推整表
# ---------------------------------------------------------------------------
class _FakeViewService:
    """只提供「相册顺序」的假视图服务（其余方法缺省返回空）。"""

    def __init__(self, uuids: tuple[str, ...] = ALBUM) -> None:
        self.uuids = list(uuids)
        self.calls: list[str] = []

    # ---- 导航条需要的 ----
    def get_asset_uuids(self, _album_uuid) -> list[str]:
        self.calls.append("get_asset_uuids")
        return list(self.uuids)

    def get_asset_neighbours(self, _album_uuid, asset_uuid):
        row = self.uuids.index(asset_uuid)
        prev_uuid = self.uuids[row - 1] if row > 0 else None
        next_uuid = self.uuids[row + 1] if row + 1 < len(self.uuids) else None
        return prev_uuid, next_uuid, row, len(self.uuids)

    # ---- open() 会顺手问的（有值才不刷一堆异常日志）----
    def get_scope(self, _album_uuid) -> str:
        return "album"

    def get_asset(self, _asset_uuid, include_deleted: bool = False):
        return None

    def get_asset_full_path(self, _asset_uuid, include_deleted: bool = False):
        return None


def test_paging_does_not_rebuild_the_navigation_strip(
        viewer: ViewerPresenter) -> None:
    """同一相册翻页只挪当前项：整表重推会把已解码的缩略图全丢掉。

    而且整本相册的序列**只查一次** —— 那份查询是整库扫描（20k 资产 + 组展开
    约 180ms），翻页只需要"当前是哪张"，不能每按一次方向键就付一次。
    """
    service = _FakeViewService()
    viewer._view_service = service
    detail = viewer._window.detail
    model = detail.navigation_model()

    viewer.navigate_to_index(0)                  # u-2 → u-1
    viewer.navigate_to_index(2)                  # u-1 → u-3

    # 模型对象没被换掉 = 没重建（缩略图还在）
    assert detail.navigation_model() is model
    assert detail.navigation_count() == 3
    assert detail.current_navigation_id() == "u-3"
    # 两次翻页只拉了一次整本相册的序列
    assert service.calls == ["get_asset_uuids"]


def test_a_changed_album_rebuilds_the_navigation_strip_after_invalidation(
        viewer: ViewerPresenter) -> None:
    """相册的成员 / 顺序变了：作废缓存之后下一次翻页就重建（缩略图重铺）。

    「变了」这件事由**信号**告知（``invalidate_navigation``：资产写 /
    去重重算 / 换相册），不是靠每次翻页都重查一遍换来的。
    """
    service = _FakeViewService()
    viewer._view_service = service
    detail = viewer._window.detail
    model = detail.navigation_model()

    viewer.navigate_to_index(0)                  # u-2 → u-1
    assert detail.navigation_model() is model    # 顺序没变：没重建

    service.uuids = ["u-2", "u-1"]               # 相册变了（顺序 / 成员变了）
    viewer.invalidate_navigation()               # 数据面变了的信号
    viewer.navigate_to_index(1)                  # u-1 → u-2

    assert detail.navigation_count() == 2
    assert detail.current_navigation_id() == "u-2"
    assert detail.navigation_index_of("u-2") == 0
    assert viewer.position == (0, 2)


# ---------------------------------------------------------------------------
# 快捷键槽：命令 → presenter 方法
# ---------------------------------------------------------------------------
def test_the_detail_page_keys_left_the_slot_table() -> None:
    """详情页的键位归它自己的 ``[viewer]`` 声明，旧「命令 → 槽」表里不该再有。

    两边都留会**双触发**（同一个键既进全局绑定表又被 presenter 的 ``QShortcut``
    接走），所以 ``view.*`` / ``viewer.*`` 七条命令搬走了；落点仍是本模块的公开
    方法（零参、返回 ``bool``），见 ``test_viewer_shortcuts.py``。
    """
    from albuswall.ui.presenter.shortcuts import UI_SLOTS

    commands = {spec.command for spec in UI_SLOTS}
    for command in (
        "view.zoom_in",
        "view.zoom_out",
        "view.reset",
        "viewer.next",
        "viewer.prev",
        "viewer.first",
        "viewer.last",
    ):
        assert command not in commands

    for method in (
        "next_asset",
        "previous_asset",
        "first_asset",
        "last_asset",
        "zoom_in",
        "zoom_out",
        "reset_zoom",
    ):
        assert callable(getattr(ViewerPresenter, method, None))


# ---------------------------------------------------------------------------
# 视图 → presenter 的整条链
# ---------------------------------------------------------------------------
def test_view_side_navigation_reaches_the_presenter(
        viewer: ViewerPresenter) -> None:
    """状态栏箭头 / 导航键只发意图：真正取数换图的是 presenter。"""
    viewer._window.detail.status_bar.next_button.click()

    assert viewer.current_asset_uuid == "u-3"
    assert viewer._window.detail.current_navigation_id() == "u-3"


def test_view_side_keyboard_navigation_reaches_the_presenter(
        viewer: ViewerPresenter) -> None:
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent
    from PySide6.QtWidgets import QApplication

    event = QKeyEvent(
        QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(viewer._window.detail, event)

    assert event.isAccepted() is True
    assert viewer.current_asset_uuid == "u-1"
