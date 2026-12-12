# test_content_album_menu: 网格右键菜单里的「移动」与「也加入」.
"""物理相册里的右键菜单现在有两条写入路径：

* **移动到指定相册** —— ``move_between_albums``（搬走：从本相册摘掉）；
* **也加入指定相册** —— ``add_to_album``（多挂：本相册的成员关系一行不动）。

为什么要有第二条：``album_assets`` 的主键是 ``(album_id, asset_id)``，一张图
本来就可以同时属于多个相册。早先菜单里只有"移动"，等于在界面上强制单归属。

这个用例只碰 presenter 的菜单装配（不 exec 菜单），服务层用替身记录调用。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from PySide6.QtWidgets import QMenu

from albuswall.core.container import Container
from albuswall.ui.presenter.content_presenter import ContentPresenter
from albuswall.ui.window.window import Window

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 「全部」视图的哨兵标识（虚拟聚合，没有成员关系）。
ALL_UUID = "00000000-0000-0000-0000-000000000001"


@dataclass
class _Album:
    uuid: str
    title: str


class _FakeViewService:
    """两个物理相册 + 一个虚拟「全部」。"""

    def __init__(self) -> None:
        self.albums = {
            "al-a": _Album("al-a", "旅行"),
            "al-b": _Album("al-b", "工作"),
        }

    def list_album_uuids(self) -> list[str]:
        return [ALL_UUID, *self.albums]

    def get_scope(self, album_uuid: Any) -> str | None:
        return "active" if str(album_uuid) == ALL_UUID else None

    def get_album(self, album_uuid: Any) -> _Album | None:
        if str(album_uuid) == ALL_UUID:
            return _Album(ALL_UUID, "All")
        return self.albums.get(str(album_uuid))

    def get_asset_uuids(self, album_uuid: Any, **_kw) -> list[str]:
        return ["u-1"]


class _FakeOps:
    """记录 add / move / remove 的调用顺序。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, list[str]]] = []

    def add_to_album(self, album_uuid: Any, asset_uuids: Any):
        self.calls.append(("add", str(album_uuid), [str(u) for u in asset_uuids]))
        return _Result(added=tuple(str(u) for u in asset_uuids))

    def move_between_albums(self, source: Any, target: Any, asset_uuids: Any):
        self.calls.append(("move", str(target), [str(u) for u in asset_uuids]))
        return _Result(moved=tuple(str(u) for u in asset_uuids))

    def remove_from_album(self, album_uuid: Any, asset_uuids: Any):
        self.calls.append(
            ("remove", str(album_uuid), [str(u) for u in asset_uuids]))
        return _Result(removed=tuple(str(u) for u in asset_uuids))


@dataclass
class _Result:
    added: tuple[str, ...] = ()
    existing: tuple[str, ...] = ()
    moved: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()
    not_present: tuple[str, ...] = ()


@pytest.fixture
def ops() -> _FakeOps:
    return _FakeOps()


@pytest.fixture
def content(qapp, ops: _FakeOps):
    window = Window()
    container = Container()
    view = _FakeViewService()
    container.set("view_service", view)
    container.set("asset_ops_service", ops)
    presenter = ContentPresenter(container, window=window, parent=None)
    yield presenter, window
    window.deleteLater()


def _menu(presenter: ContentPresenter, asset_uuid: str = "u-1") -> QMenu:
    return presenter.build_asset_menu(asset_uuid)


def _submenu(menu: QMenu, object_name: str) -> QMenu | None:
    for action in menu.actions():
        sub = action.menu()
        if sub is not None and sub.objectName() == object_name:
            return sub
    return None


def _album_actions(menu: QMenu) -> list[str]:
    """菜单里的**相册名**（末尾那条「新建相册并…」不算目标相册）。"""
    return [
        action.text() for action in menu.actions()
        if action.text() and not action.text().startswith("New album")
    ]


def _action(menu: QMenu, text: str):
    for action in menu.actions():
        if action.text() == text:
            return action
    return None


def test_physical_album_offers_both_move_and_add(content, ops: _FakeOps) -> None:
    presenter, _window = content
    presenter._album_uuid = "al-a"

    menu = _menu(presenter)
    move_menu = _submenu(menu, "ContentContextMenuMoveMenu")
    add_menu = _submenu(menu, "ContentContextMenuAddMenu")

    assert move_menu is not None and add_menu is not None
    # 目标列表都不含当前相册 al-a
    assert _album_actions(move_menu) == ["工作"]
    assert _album_actions(add_menu) == ["工作"]

    _action(move_menu, "工作").trigger()
    _action(add_menu, "工作").trigger()
    assert ops.calls == [("move", "al-b", ["u-1"]), ("add", "al-b", ["u-1"])]


def test_add_menu_does_not_send_the_photo_out_of_the_current_album(
        content, ops: _FakeOps) -> None:
    """「也加入」走 add_to_album：不会调 move / remove。"""
    presenter, _window = content
    presenter._album_uuid = "al-a"

    add_menu = _submenu(_menu(presenter), "ContentContextMenuAddMenu")
    _action(add_menu, "工作").trigger()

    assert [call[0] for call in ops.calls] == ["add"]


def test_aggregate_view_only_offers_add(content, ops: _FakeOps) -> None:
    """「全部」是聚合视图：菜单只有"添加到"，也没有第二个子菜单。"""
    presenter, _window = content
    presenter._album_uuid = ALL_UUID

    menu = _menu(presenter)
    assert _submenu(menu, "ContentContextMenuAddMenu") is None
    move_menu = _submenu(menu, "ContentContextMenuMoveMenu")
    assert move_menu is not None
    assert _album_actions(move_menu) == ["旅行", "工作"]

    _action(move_menu, "旅行").trigger()
    assert ops.calls == [("add", "al-a", ["u-1"])]
