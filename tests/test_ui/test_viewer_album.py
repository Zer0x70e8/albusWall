# test_viewer_album: 详情页整理态的「相册归属」（挪到另一个相册）。

"""``ViewerPresenter`` 的相册归属是**服务层搬家**，不是本地改字段：

* :meth:`ViewerPresenter.album_choices` 只列**可写**的物理相册（虚拟 / 系统
  相册由 ``ViewService.get_scope`` 判掉，搬进去会被守卫拒绝）；
* :meth:`ViewerPresenter.move_current_to_album` 调
  ``AssetOpsService.move_between_albums``，成功后广播 ``assets_changed`` 并
  跟着翻到下一张（没有下一张就收起详情页）—— 停在一张已经不在本相册里的图上
  没有意义；
* 视图侧只负责展示：列表由 :meth:`Detail.set_album_choices` 推进来，选中后发
  ``album_move_requested``。

这里用假的 ``view_service`` / ``asset_ops_service``，不碰数据库；``get_loader``
换成 ``None``，免得翻页拉解码线程池。
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import pytest

from albuswall.core.container import Container
from albuswall.ui.presenter import viewer_presenter as viewer_module
from albuswall.ui.presenter.viewer_presenter import ViewerContext, ViewerPresenter
from albuswall.ui.window.window import Window

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 相册顺序：``u-1`` 在 ``al-a`` 里，``u-2`` / ``u-3`` 在 ``al-b`` 里。
ASSETS = {"al-a": ["u-1"], "al-b": ["u-2", "u-3"]}
TITLES = {"al-a": "旅行", "al-b": "工作"}
#: ``get_scope`` 有值的相册是虚拟 / 系统相册（不能搬进去）。
VIRTUAL = {"al-all": "all"}
#: 虚拟相册的标题（``get_album`` 要用）。
VIRTUAL_TITLES = {"al-all": "All"}


@dataclass
class _Album:
    uuid: str
    title: str


class FakeViewService:
    """只实现详情页用到的那些读接口。"""

    def list_album_uuids(self) -> list[str]:
        return [*VIRTUAL, *TITLES]

    def get_scope(self, album_uuid: Any) -> str | None:
        return VIRTUAL.get(str(album_uuid))

    def get_album(self, album_uuid: Any) -> _Album | None:
        text = str(album_uuid)
        title = TITLES.get(text) or VIRTUAL_TITLES.get(text)
        return None if title is None else _Album(uuid=text, title=title)

    def get_asset_uuids(self, album_uuid: Any) -> list[str]:
        return list(ASSETS.get(str(album_uuid), []))

    def get_asset(self, asset_uuid: Any, *, include_deleted: bool = False):
        return {"uuid": str(asset_uuid), "title": f"{asset_uuid}.png"}

    def get_asset_full_path(
            self, asset_uuid: Any, *, include_deleted: bool = False):
        return None

    def get_asset_neighbours(self, album_uuid: Any, asset_uuid: Any):
        uuids = ASSETS.get(str(album_uuid), [])
        text = str(asset_uuid)
        if text not in uuids:
            return None, None, -1, len(uuids)
        index = uuids.index(text)
        previous = uuids[index - 1] if index > 0 else None
        following = uuids[index + 1] if index + 1 < len(uuids) else None
        return previous, following, index, len(uuids)


@dataclass
class _MoveResult:
    """``AssetOpsService.move_between_albums`` 的返回值替身。"""

    moved: tuple[str, ...]


class FakeAssetOps:
    """记录 ``move_between_albums`` 的调用。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []
        self.fail: Exception | None = None

    def move_between_albums(self, source, target, asset_uuids):
        if self.fail is not None:
            raise self.fail
        self.calls.append(
            (str(source), str(target), [str(u) for u in asset_uuids]))

        return _MoveResult(moved=tuple(str(u) for u in asset_uuids))


@pytest.fixture
def ops() -> FakeAssetOps:
    return FakeAssetOps()


@pytest.fixture
def viewer(
        qapp, monkeypatch: pytest.MonkeyPatch, ops: FakeAssetOps,
) -> Iterator[ViewerPresenter]:
    """接好视图 + 假服务的详情页 presenter，当前停在 ``u-1``（``al-a``）。"""
    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)

    container = Container()
    container.set("view_service", FakeViewService())
    container.set("asset_ops_service", ops)

    window = Window()
    window.resize(800, 600)
    window.overlay.setCurrentWidget(window.detail)

    presenter = ViewerPresenter(container, window=window)
    presenter.on_start()
    presenter._nav_uuids = list(ASSETS["al-a"])
    presenter._ctx = ViewerContext(album_uuid="al-a", current_asset_uuid="u-1")
    window.detail.set_navigation_items(
        [("u-1", None)], current="u-1")
    yield presenter
    window.overlay.show_blank()
    window.deleteLater()


# ---------------------------------------------------------------------------
# 列表
# ---------------------------------------------------------------------------
def test_choices_only_list_writable_albums(viewer: ViewerPresenter) -> None:
    assert viewer.album_choices() == [("al-a", "旅行"), ("al-b", "工作")]


def test_refresh_pushes_the_list_and_marks_the_current_album(
        viewer: ViewerPresenter) -> None:
    detail = viewer._detail

    choices = viewer.refresh_album_choices()

    assert detail.album_choices() == choices
    assert detail.album_picker.current_album_id() == "al-a"


def test_no_view_service_means_no_choices(
        qapp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)
    window = Window()
    presenter = ViewerPresenter(Container(), window=window)

    assert presenter.album_choices() == []
    assert presenter.refresh_album_choices() == []
    window.deleteLater()


# ---------------------------------------------------------------------------
# 搬家
# ---------------------------------------------------------------------------
def test_move_calls_the_service_and_broadcasts(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    changed: list[Any] = []
    notices: list[Any] = []
    viewer.assets_changed.connect(changed.append)
    viewer.notice.connect(notices.append)

    assert viewer.move_current_to_album("al-b") is True
    assert ops.calls == [("al-a", "al-b", ["u-1"])]
    assert changed == [["u-1"]]
    assert notices == ["Moved to another album"]


def test_move_refuses_the_current_album(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    assert viewer.move_current_to_album("al-a") is False
    assert ops.calls == []


def test_move_refuses_an_empty_target(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    assert viewer.move_current_to_album("") is False
    assert ops.calls == []


def test_move_surfaces_a_service_error(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    errors: list[Any] = []
    viewer.error.connect(errors.append)
    ops.fail = RuntimeError("album is read-only")

    assert viewer.move_current_to_album("al-b") is False
    assert errors and "read-only" in errors[0]


def test_move_without_a_context_is_a_noop(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    viewer.close()

    assert viewer.move_current_to_album("al-b") is False
    assert ops.calls == []


def test_move_leaves_the_current_album_then_follows_the_next(
        viewer: ViewerPresenter, ops: FakeAssetOps,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """搬走的那张已经不在本相册里：跟着翻到下一张，不能停在它上面。"""
    # u-1 之后还有一张（用邻居信息模拟「本相册里还有别的图」）
    viewer._next_uuid = "u-2"
    navigated: list[str] = []

    def fake_navigate(asset_uuid: str) -> bool:
        navigated.append(str(asset_uuid))
        return True

    monkeypatch.setattr(viewer, "navigate", fake_navigate)

    assert viewer.move_current_to_album("al-b") is True
    assert navigated == ["u-2"]


def test_move_to_the_last_asset_closes_the_page(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    closed: list[Any] = []
    viewer._detail.close_requested.connect(lambda: closed.append(1))
    viewer._next_uuid = None
    viewer._prev_uuid = None

    assert viewer.move_current_to_album("al-b") is True
    assert closed == [1]


# ---------------------------------------------------------------------------
# 视图侧的相册名
# ---------------------------------------------------------------------------
def test_open_pushes_the_album_name(viewer: ViewerPresenter) -> None:
    viewer.open(ViewerContext(album_uuid="al-b", current_asset_uuid="u-2"))

    assert viewer._detail.album_name == "工作"


# ---------------------------------------------------------------------------
# [detail]：详情页键层由 presenter 推进视图
# ---------------------------------------------------------------------------
def test_apply_detail_keys_pushes_the_configured_table(
        viewer: ViewerPresenter, monkeypatch: pytest.MonkeyPatch) -> None:
    from albuswall.ui.presenter import viewer_presenter as module

    monkeypatch.setattr(
        module, "configured_detail_bindings",
        lambda conf=None: {"next": ("N",), "favorite": ()})

    assert viewer.apply_detail_keys() == []

    bindings = viewer._detail.key_bindings()
    assert bindings["next"] == ("N",)
    assert bindings["favorite"] == ()
    assert bindings["previous"] == ("Left", "Up", "PgUp", "H", "K")   # 未提到的保持默认


def test_apply_detail_keys_reports_unknown_action_names(
        viewer: ViewerPresenter, monkeypatch: pytest.MonkeyPatch,
        caplog) -> None:
    from albuswall.ui.presenter import viewer_presenter as module

    monkeypatch.setattr(
        module, "configured_detail_bindings",
        lambda conf=None: {"nope": ("N",)})

    assert viewer.apply_detail_keys() == ["nope"]
    assert any(
        "unknown action name" in record.getMessage()
        for record in caplog.records
        if record.levelname == "WARNING"
    )


def test_starting_the_presenter_installs_the_default_key_layer(
        viewer: ViewerPresenter) -> None:
    """``on_start`` 已经把 ``[detail]``（默认值）装进视图。"""
    assert viewer._detail.key_bindings()["organize"] == ("V",)
    assert viewer._detail.key_bindings()["album"] == ("A",)
