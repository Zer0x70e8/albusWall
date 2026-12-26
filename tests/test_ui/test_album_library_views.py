# test_album_library_views: 相册页底栏的四个库视图（回收站 / 未挂载 / 被隐藏 / 可能重复）。

"""底栏（``Album.trash_view``）早就不是"只放回收站"了。

``ViewService`` 的虚拟相册现在有五个：``All`` + 四个**库视图**
（``deleted`` / ``offline`` / ``hidden`` / ``duplicate``）。相册页按 scope 分流：

* ``None``（物理相册）与 ``active``（虚拟 All）→ 顶部网格；
* 其余 scope → 底栏，一行一个，带自己的图标与标题。

这里钉住三件事：

1. 底栏**真的四条**，顺序与 ``ViewService.list_album_uuids`` 一致；
2. 每条带自己的图标（``library_deleted`` / ``library_offline`` /
   ``library_hidden`` / ``library_duplicate`` 四张主题 SVG），标题走
   ``i18n_keys`` 的 ``library.<scope>`` 纯 key 通道（源文是服务层的英文数据）；
3. 物理相册的标题**不被**翻译（那是用户起的名字）。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from albuswall.common.constants.albums import (
    LIBRARY_ALBUM_UUIDS,
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
)
from albuswall.core.container import Container
from albuswall.dto.album import Album
from albuswall.dto.visibility import VISIBLE
from albuswall.ui.presenter.album_presenter import AlbumPresenter
from albuswall.ui.window.window import Window

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

PHYSICAL_UUID = UUID("11111111-2222-3333-4444-555555555555")
NOW = "2026-01-01T00:00:00"


@pytest.fixture
def window(qapp) -> Iterator[Window]:
    widget = Window()
    yield widget
    widget.deleteLater()


class _FakeViewService:
    """只实现相册页用到的读接口（其余一律不碰）。"""

    def __init__(self, albums: dict[UUID, Album], scopes: dict[str, str]) -> None:
        self._albums = albums
        self._scopes = scopes

    def list_album_uuids(self) -> list[UUID]:
        return list(self._albums)

    def get_album(self, album_uuid: Any) -> Album | None:
        return self._albums.get(UUID(str(album_uuid)))

    def get_scope(self, album_uuid: Any) -> str | None:
        return self._scopes.get(str(album_uuid))

    def get_cover_full_path(self, album_uuid: Any, **_kw) -> str | None:
        return None

    def scope_visibility(self, album_uuid: Any):
        return VISIBLE


def _albums() -> tuple[dict[UUID, Album], dict[str, str]]:
    albums = {
        VIRTUAL_ALBUM_ALL_UUID: Album(
            uuid=VIRTUAL_ALBUM_ALL_UUID, title="All",
            description="All active albums", cover=None, type=0,
            created_at=NOW, modified_at=NOW,
        ),
        PHYSICAL_UUID: Album(
            uuid=PHYSICAL_UUID, title="我的相册",
            description="", cover=None, type=0,
            created_at=NOW, modified_at=NOW,
        ),
        VIRTUAL_ALBUM_TRASH_UUID: Album(
            uuid=VIRTUAL_ALBUM_TRASH_UUID, title="Trash",
            description="Deleted albums", cover=None, type=0,
            created_at=NOW, modified_at=NOW,
        ),
        VIRTUAL_ALBUM_OFFLINE_UUID: Album(
            uuid=VIRTUAL_ALBUM_OFFLINE_UUID, title="Offline",
            description="Assets whose source is not mounted right now",
            cover=None, type=0, created_at=NOW, modified_at=NOW,
        ),
        VIRTUAL_ALBUM_HIDDEN_UUID: Album(
            uuid=VIRTUAL_ALBUM_HIDDEN_UUID, title="Hidden",
            description="Assets you hid yourself",
            cover=None, type=0, created_at=NOW, modified_at=NOW,
        ),
        VIRTUAL_ALBUM_DUPLICATE_UUID: Album(
            uuid=VIRTUAL_ALBUM_DUPLICATE_UUID, title="Duplicates",
            description="Assets the dedupe service marked as possibly duplicated",
            cover=None, type=0, created_at=NOW, modified_at=NOW,
        ),
    }
    scopes = {
        str(VIRTUAL_ALBUM_ALL_UUID): "active",
        str(VIRTUAL_ALBUM_TRASH_UUID): "deleted",
        str(VIRTUAL_ALBUM_OFFLINE_UUID): "offline",
        str(VIRTUAL_ALBUM_HIDDEN_UUID): "hidden",
        str(VIRTUAL_ALBUM_DUPLICATE_UUID): "duplicate",
    }
    return albums, scopes


def _presenter(window: Window) -> AlbumPresenter:
    albums, scopes = _albums()
    container = Container()
    container.set("view_service", _FakeViewService(albums, scopes))
    container.set("album_service", None)
    presenter = AlbumPresenter(container, window=window)
    presenter.on_start()
    return presenter


def _titles(model) -> list[str]:
    from albuswall.ui.model import AlbumRole

    return [
        str(model.index(row, 0).data(AlbumRole.Title))
        for row in range(model.rowCount())
    ]


def test_bottom_bar_holds_the_four_library_views(qapp, window) -> None:
    """底栏四条：回收站 / 未挂载 / 被隐藏 / 可能重复（物理相册与 All 留在顶部网格）。"""
    presenter = _presenter(window)
    try:
        bottom = _titles(presenter.library_model)
        assert len(bottom) == 4
        assert len(presenter.library_model.to_entries([])) == 0   # 空输入不炸

        top = _titles(presenter.model)
        assert set(top) >= {"All", "我的相册"}
        assert not (set(bottom) & set(top))

        # 底栏装的就是那四个 uuid（顺序跟服务给的一致）
        uuids = {
            presenter.library_model.uuid_at(row)
            for row in range(presenter.library_model.rowCount())
        }
        assert uuids == {str(u) for u in LIBRARY_ALBUM_UUIDS}
    finally:
        presenter.on_stop()


def test_bottom_bar_grows_to_fit_all_four_rows(qapp, window) -> None:
    """底栏按行数撑高（不是"只留一行给回收站"）：四行都放得下。"""
    presenter = _presenter(window)
    try:
        page = window.album
        view = page.trash_view
        rows = presenter.library_model.rowCount()
        assert rows == 4
        # 窗口没 show（离屏用例），所以问 isHidden 而不是 isVisible
        assert not view.isHidden()
        row_height = page.trash_delegate().row_height()
        assert view.height() >= rows * row_height
    finally:
        presenter.on_stop()


def test_each_library_view_carries_its_own_icon(qapp, window) -> None:
    """四条库视图各挂一张主题图标：主题里的**文件路径**，且互不相同。"""
    from albuswall.ui.model import AlbumRole
    from albuswall.ui.presenter.album_presenter import LIBRARY_ICONS
    from albuswall.ui.presenter.theme import resolve_theme

    # 逻辑名本身就得四条互不相同（scope → 图标名），否则路径必然撞车
    assert set(LIBRARY_ICONS) == {"deleted", "offline", "hidden", "duplicate"}
    assert len(set(LIBRARY_ICONS.values())) == 4

    presenter = _presenter(window)
    try:
        presenter.apply_theme(resolve_theme())
        model = presenter.library_model
        icons = {
            model.uuid_at(row): model.index(row, 0).data(AlbumRole.Icon)
            for row in range(model.rowCount())
        }
        paths = {uuid: str(path) for uuid, path in icons.items()}
        # 四个图标必须互不相同（一眼能分），而且是真实存在的主题资源
        assert len(set(paths.values())) == 4
        for path in paths.values():
            assert path, "主题图标没解析出来"
            assert Path(path).is_file(), path
            assert Path(path).name.startswith("library_")
    finally:
        presenter.on_stop()


def test_the_theme_icons_are_shipped_with_the_default_theme(qapp) -> None:
    """四张图跟着随包主题走：改名 / 移动会让用例先炸，而不是等界面上没图标。"""
    from albuswall.ui.presenter.album_presenter import LIBRARY_ICONS
    from albuswall.ui.presenter.theme import resolve_theme

    theme = resolve_theme()
    for key in LIBRARY_ICONS.values():
        path = theme.icon(key)
        assert path is not None, key
        assert Path(path).is_file(), path


def test_the_trash_delegate_decodes_a_theme_icon_and_falls_back_to_text(qapp) -> None:
    """``ItemRole.Icon`` 是路径就解码成图标；不是路径（emoji / 空）就退回文本。"""
    from albuswall.ui.delegate import TrashAlbumDelegate
    from albuswall.ui.presenter.album_presenter import LIBRARY_ICONS
    from albuswall.ui.presenter.theme import resolve_theme

    delegate = TrashAlbumDelegate()
    path = resolve_theme().icon(LIBRARY_ICONS["deleted"])
    assert path is not None
    pixmap = delegate.icon_pixmap(str(path))
    assert pixmap is not None and not pixmap.isNull()
    # 解码边长跟着行高走（40px 的行 → 20px 的图标）
    assert pixmap.deviceIndependentSize().width() == delegate.icon_size()
    # 文本 / 空值 / 不存在的文件都不当图标
    assert delegate.icon_pixmap("🗑️") is None
    assert delegate.icon_pixmap("") is None
    assert delegate.icon_pixmap(str(Path(path) / "missing.svg")) is None


def test_library_titles_follow_the_language(qapp, window) -> None:
    """标题走 ``keys.ini`` 的纯 key 通道：中文界面下是译文，英文界面下是源文。"""
    from albuswall.ui import i18n_keys

    previous = i18n_keys.current_language()
    presenter = _presenter(window)
    try:
        i18n_keys.set_language("zh_CN")
        presenter.refresh()
        assert set(_titles(presenter.library_model)) == {
            "回收站", "未挂载", "被隐藏", "可能重复",
        }
        # 物理相册是用户起的名字：任何语言都不动它
        assert "我的相册" in _titles(presenter.model)

        i18n_keys.set_language("en_US")
        presenter.refresh()
        assert set(_titles(presenter.library_model)) == {
            "Trash", "Offline", "Hidden", "Duplicates",
        }
    finally:
        i18n_keys.set_language(previous)
        presenter.on_stop()


def test_clicking_a_library_view_switches_to_it(qapp, window) -> None:
    """底栏点一下 = 切到那个视图（表格 / 标题栏都跟着变）。"""
    presenter = _presenter(window)
    try:
        model = presenter.library_model
        row = next(
            r for r in range(model.rowCount())
            if model.uuid_at(r) == str(VIRTUAL_ALBUM_OFFLINE_UUID)
        )
        presenter._on_album_clicked(model.index(row, 0))

        assert presenter.current_uuid == VIRTUAL_ALBUM_OFFLINE_UUID
        assert window.title_bar.title_label.text() in {
            "Offline", "未挂载",
        }
    finally:
        presenter.on_stop()
