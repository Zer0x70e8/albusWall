# test_viewer_album: 详情页整理态的「相册归属」（这张图放进哪些相册）。

"""``ViewerPresenter`` 的相册归属是**多对多**的差量写，不是本地改字段：

* 成员关系在库里是多对多（``album_assets`` 的联合主键是
  ``(album_id, asset_id)``），所以 presenter 记的是**一组**相册；
  回显靠 ``ViewService.list_asset_album_uuids``（反向查询）；
* 勾选集与当前归属求差：多出来的 ``add_to_album``，少掉的
  ``remove_from_album`` —— **不再**用 ``move_between_albums``（那是"换相册"，
  会把"加入第二个相册"变成"离开第一个"）；
* :meth:`ViewerPresenter.album_choices` 只列**可写**的物理相册（虚拟 / 系统
  相册由 ``ViewService.get_scope`` 判掉，写进去会被守卫拒绝）；
* 收尾：只有**当前浏览的物理相册被取消勾选**时，这张图才真的离开这次浏览，
  才跟着翻页 / 收起详情页；
* 视图侧只负责展示：列表由 :meth:`Detail.set_album_choices` 推进来，确认后发
  ``album_membership_requested``。

这里用假的 ``view_service`` / ``asset_ops_service``，不碰数据库；``get_loader``
换成 ``None``，免得翻页拉解码线程池。
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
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
#: ``get_scope`` 有值的相册是虚拟 / 系统相册（不能写进去）。
VIRTUAL = {"al-all": "all"}
#: 虚拟相册的标题（``get_album`` 要用）。
VIRTUAL_TITLES = {"al-all": "All"}


@dataclass
class _Album:
    uuid: str
    title: str


@dataclass
class FakeViewService:
    """只实现详情页用到的那些读接口。

    ``memberships`` 是「资产 → 所属相册」的可变快照：写操作（``FakeAssetOps``）
    会就地改它，于是 ``album_membership()`` / ``list_asset_album_uuids`` 在写
    之后能读到新状态 —— 与真服务「写完再反查」的用法一致。
    """

    memberships: dict[str, list[str]] = field(
        default_factory=lambda: {"u-1": ["al-a"], "u-2": ["al-b"]})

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

    def list_asset_album_uuids(self, asset_uuid: Any) -> list[str]:
        return list(self.memberships.get(str(asset_uuid), []))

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
class _WriteResult:
    """``add_to_album`` / ``remove_from_album`` 的返回值替身。"""

    added: tuple[str, ...] = ()
    existing: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    not_present: tuple[str, ...] = ()


class FakeAssetOps:
    """记录 ``add_to_album`` / ``remove_from_album`` 的调用，并改快照。"""

    def __init__(self, view: FakeViewService) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []
        self.fail: Exception | None = None
        self._view = view

    def add_to_album(self, album_uuid: Any, asset_uuids: Iterable[Any]):
        album, assets = str(album_uuid), [str(u) for u in asset_uuids]
        if self.fail is not None:
            raise self.fail
        self.calls.append(("add", album, assets))
        added, existing = [], []
        for asset in assets:
            owned = self._view.memberships.setdefault(asset, [])
            (existing if album in owned else added).append(asset)
            if album not in owned:
                owned.append(album)
        return _WriteResult(added=tuple(added), existing=tuple(existing))

    def remove_from_album(self, album_uuid: Any, asset_uuids: Iterable[Any]):
        album, assets = str(album_uuid), [str(u) for u in asset_uuids]
        if self.fail is not None:
            raise self.fail
        self.calls.append(("remove", album, assets))
        removed, missing = [], []
        for asset in assets:
            owned = self._view.memberships.setdefault(asset, [])
            if album in owned:
                owned.remove(album)
                removed.append(asset)
            else:
                missing.append(asset)
        return _WriteResult(removed=tuple(removed), not_present=tuple(missing))


@pytest.fixture
def view() -> FakeViewService:
    return FakeViewService()


@pytest.fixture
def ops(view: FakeViewService) -> FakeAssetOps:
    return FakeAssetOps(view)


@pytest.fixture
def viewer(
        qapp, monkeypatch: pytest.MonkeyPatch, view: FakeViewService,
        ops: FakeAssetOps,
) -> Iterator[ViewerPresenter]:
    """接好视图 + 假服务的详情页 presenter，当前停在 ``u-1``（``al-a``）。"""
    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)

    container = Container()
    container.set("view_service", view)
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
    # 反查出来的归属就是勾选集
    assert detail.album_picker.checked_album_ids() == ["al-a"]


def test_membership_reports_every_album_of_the_asset(
        viewer: ViewerPresenter, view: FakeViewService) -> None:
    view.memberships["u-1"] = ["al-a", "al-b"]

    assert viewer.album_membership() == ["al-a", "al-b"]


def test_no_view_service_means_no_choices(
        qapp, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(viewer_module, "get_loader", lambda: None)
    window = Window()
    presenter = ViewerPresenter(Container(), window=window)

    assert presenter.album_choices() == []
    assert presenter.refresh_album_choices() == []
    assert presenter.album_membership() == []
    window.deleteLater()


# ---------------------------------------------------------------------------
# 差量写：勾上 = 加入，取消勾 = 移出
# ---------------------------------------------------------------------------
def test_adding_an_album_keeps_the_current_one(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    changed: list[Any] = []
    notices: list[Any] = []
    viewer.assets_changed.connect(changed.append)
    viewer.notice.connect(notices.append)

    assert viewer.apply_album_membership(["al-a", "al-b"]) is True
    # 只加 al-b：al-a 的成员关系一行都没动（不是"搬走"）
    assert ops.calls == [("add", "al-b", ["u-1"])]
    assert viewer.album_membership() == ["al-a", "al-b"]
    assert changed == [["u-1"]]
    assert notices == ["Albums updated"]


def test_removing_an_album_only_drops_that_one(
        viewer: ViewerPresenter, ops: FakeAssetOps,
        view: FakeViewService) -> None:
    view.memberships["u-1"] = ["al-a", "al-b"]

    # 留下 al-b、去掉 al-a：当前浏览的是 al-a，所以这张图确实离开了本次浏览
    viewer._next_uuid = "u-2"
    assert viewer.apply_album_membership(["al-b"]) is True
    assert ops.calls == [("remove", "al-a", ["u-1"])]
    assert viewer.album_membership() == ["al-b"]


def test_no_change_is_a_noop(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    assert viewer.apply_album_membership(["al-a"]) is False
    assert ops.calls == []


def test_apply_without_a_context_is_a_noop(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    viewer.close()

    assert viewer.apply_album_membership(["al-b"]) is False
    assert ops.calls == []


def test_apply_surfaces_a_service_error(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    errors: list[Any] = []
    viewer.error.connect(errors.append)
    ops.fail = RuntimeError("album is read-only")

    assert viewer.apply_album_membership(["al-b"]) is False
    assert errors and "read-only" in errors[0]


# ---------------------------------------------------------------------------
# 收尾：只有"离开当前浏览的相册"才翻页
# ---------------------------------------------------------------------------
def test_staying_in_the_current_album_does_not_navigate(
        viewer: ViewerPresenter, ops: FakeAssetOps,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """加了第二个相册，但 al-a 还在：图没走，不能翻页换掉它。"""
    viewer._next_uuid = "u-2"
    navigated: list[str] = []
    monkeypatch.setattr(
        viewer, "navigate", lambda u: navigated.append(str(u)) or True)

    assert viewer.apply_album_membership(["al-a", "al-b"]) is True
    assert navigated == []


def test_leaving_the_current_album_then_follows_the_next(
        viewer: ViewerPresenter, ops: FakeAssetOps,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """取消勾选本相册之后这张图就不在列表里了：跟着翻到下一张。"""
    viewer._next_uuid = "u-2"
    navigated: list[str] = []
    monkeypatch.setattr(
        viewer, "navigate", lambda u: navigated.append(str(u)) or True)

    assert viewer.apply_album_membership(["al-b"]) is True
    assert navigated == ["u-2"]


def test_leaving_the_last_album_closes_the_page(
        viewer: ViewerPresenter, ops: FakeAssetOps) -> None:
    closed: list[Any] = []
    viewer._detail.close_requested.connect(lambda: closed.append(1))
    viewer._next_uuid = None
    viewer._prev_uuid = None

    assert viewer.apply_album_membership([]) is True
    assert closed == [1]


def test_aggregate_view_never_navigates(
        viewer: ViewerPresenter, ops: FakeAssetOps,
        monkeypatch: pytest.MonkeyPatch) -> None:
    """在「全部」里看：加减归属不影响这次浏览（它没有成员关系）。"""
    viewer._ctx = ViewerContext(
        album_uuid="al-all", current_asset_uuid="u-1")
    viewer._next_uuid = "u-2"
    navigated: list[str] = []
    monkeypatch.setattr(
        viewer, "navigate", lambda u: navigated.append(str(u)) or True)

    assert viewer.apply_album_membership(["al-b"]) is True
    assert navigated == []


# ---------------------------------------------------------------------------
# 视图侧的相册名
# ---------------------------------------------------------------------------
def test_open_pushes_the_album_name(viewer: ViewerPresenter) -> None:
    viewer.open(ViewerContext(album_uuid="al-b", current_asset_uuid="u-2"))

    assert viewer._detail.album_names == ["工作"]
    assert viewer._detail.album_button.text() == "Album: 工作"


def test_open_pushes_every_album_name(
        viewer: ViewerPresenter, view: FakeViewService) -> None:
    view.memberships["u-1"] = ["al-a", "al-b"]

    viewer.open(ViewerContext(album_uuid="al-a", current_asset_uuid="u-1"))

    assert viewer._detail.album_names == ["旅行", "工作"]
    assert viewer._detail.album_button.text() == "Album: 旅行 +1"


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
