# test_detail_nav_thumbs: 详情页的导航缩略图**按需**加载（大相册不再卡死）。

"""导航条放的是**整个相册**的顺序（「全部」动辄上万格），所以这条链上任何一处
「按相册大小付出代价」的东西都会表现成"打开详情页就无响应"：

* 打开详情页时**遍历整条导航条**去要缩略图（每格一次查库 + 一次生成请求，
  上万格就是上万次查询 + 上万个后台任务）；
* ``row_of`` 线性扫描，而它被"每加载完一格""每生成完一格"的回调调到
  —— 那是 O(n²)；
* ``asset_uuid in self._nav_uuids`` 也是线性扫描，同样的 O(n²)。

现在的约定：

1. 缩略图只由 ``NavigationModel.lazy_provider`` 触发 —— 视图**真的**要画那一格
   才问，所以打开一次的代价跟**屏幕宽度**成正比，不跟**相册大小**成正比；
2. ``row_of`` 走模型自己维护的索引（O(1)），改表后重建；
3. 缩略图生成完成只清掉那一格的"问过了"账本并通知那一行变了 —— 不可见的格子
   没人问，也就不会白解码。
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QPixmap

from albuswall.core.container import Container
from albuswall.dto.visibility import VISIBLE
from albuswall.ui.model.navigation_model import NavigationEntry, NavigationModel
from albuswall.ui.presenter import viewer_presenter as viewer_module
from albuswall.ui.presenter.viewer_presenter import ViewerContext, ViewerPresenter
from albuswall.ui.window.window import Window

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 相册里有多少张：够大，才看得出"是不是按相册大小付代价"。
ASSETS = 500
ALBUM = "al-all"


# ===========================================================================
# 替身
# ===========================================================================
class _FakeCache:
    """解码缓存：只认 ``(路径, 边长)`` 这一把键。"""

    def __init__(self) -> None:
        self.thumbs: dict[tuple[str, int], QPixmap] = {}

    def get_thumb(self, path: str, size: int) -> QPixmap | None:
        return self.thumbs.get((path, size))

    def get_full(self, path: str) -> QPixmap | None:
        return None


class _FakeLoader(QObject):
    """只记录"排了几次解码"，不发任何真结果。"""

    full_loaded = Signal(str, QPixmap)
    thumb_loaded = Signal(str, QPixmap)
    load_failed = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self.cache = _FakeCache()
        #: 排过的解码：``(路径, 边长, 令牌)``
        self.loads: list[tuple[str, int, str]] = []

    def load_thumb(self, path: str, size: int, token: str) -> None:
        self.loads.append((path, size, token))

    def load_full(self, path: str, token: str, *, video_frame: bool = False) -> None:
        pass

    def prefetch_full(self, path: str, *, video_frame: bool = False) -> None:
        pass

    def cancel(self, token: str) -> None:
        pass


class _FakeThumbService:
    """记录"查了几次路径 / 排了几次生成"；``ready`` 里的资产才算有缩略图。"""

    def __init__(self) -> None:
        self.ready: set[str] = set()
        self.path_calls: list[str] = []
        self.request_calls: list[str] = []

    def path_of(self, asset_uuid: str) -> str:
        return f"/thumbs/{asset_uuid}.png"

    def get_thumbnail_path(self, asset_uuid: Any, spec: Any, **_kw) -> str | None:
        text = str(asset_uuid)
        self.path_calls.append(text)
        return self.path_of(text) if text in self.ready else None

    def request(self, asset_uuid: Any, **_kw) -> bool:
        self.request_calls.append(str(asset_uuid))
        return True


class _FakeViewService:
    """相册里固定 ``ASSETS`` 张；其余读接口只要够详情页走完 ``open``。"""

    def __init__(self, uuids: list[str]) -> None:
        self._uuids = list(uuids)

    def scope_visibility(self, album_uuid: Any):
        return VISIBLE

    def get_scope(self, album_uuid: Any) -> str | None:
        return "active"

    def get_asset(self, asset_uuid: Any, *, visibility: Any = None):
        return None

    def get_asset_full_path(self, asset_uuid: Any, *, visibility: Any = None):
        return None

    def get_asset_neighbours(self, album_uuid: Any, asset_uuid: Any):
        return None, None, -1, len(self._uuids)

    def get_asset_uuids(self, album_uuid: Any) -> list[str]:
        return list(self._uuids)

    def list_asset_album_uuids(self, asset_uuid: Any) -> list[str]:
        return []

    def get_album(self, album_uuid: Any):
        return None


def _uuids(count: int = ASSETS) -> list[str]:
    return [f"u-{index:04d}" for index in range(count)]


@pytest.fixture
def loader() -> _FakeLoader:
    return _FakeLoader()


@pytest.fixture
def thumbs() -> _FakeThumbService:
    return _FakeThumbService()


@pytest.fixture
def viewer(
        qapp,
        monkeypatch: pytest.MonkeyPatch,
        loader: _FakeLoader,
        thumbs: _FakeThumbService,
) -> Iterator[ViewerPresenter]:
    """详情页 presenter（真视图 + 假服务），相册是「全部」那 500 张。"""
    monkeypatch.setattr(viewer_module, "get_loader", lambda: loader)

    container = Container()
    container.set("view_service", _FakeViewService(_uuids()))
    container.set("thumbnail_service", thumbs)

    window = Window()
    window.resize(1200, 800)
    window.overlay.setCurrentWidget(window.detail)
    presenter = ViewerPresenter(container, window=window)
    presenter.on_start()
    yield presenter
    window.overlay.show_blank()
    window.deleteLater()


def _open(presenter: ViewerPresenter, asset_uuid: str) -> None:
    presenter.open(ViewerContext(
        album_uuid=ALBUM, current_asset_uuid=asset_uuid))


def _open_and_forget(
        presenter: ViewerPresenter,
        asset_uuid: str,
        thumbs: _FakeThumbService,
        loader: _FakeLoader,
) -> None:
    """打开详情页，然后清掉这次打开留下的记录。

    ``set_navigation_items`` 里的 ``scrollTo`` 会让 Qt 顺手问一下**最后一格**
    的数据（``QListView`` 算滚动范围时的已知行为，一格，与相册大小无关）。
    下面的用例关心的是"之后某一格该不该被问"，所以把这段噪声先清掉；
    "打开时碰了几格"本身由上一条用例盯着。
    """
    _open(presenter, asset_uuid)
    thumbs.path_calls.clear()
    thumbs.request_calls.clear()
    loader.loads.clear()


def _paint(entry_id: str, presenter: ViewerPresenter) -> Any:
    """让模型**像视图那样**要一次这一格的缩略图（``DecorationRole``）。"""
    model = presenter._nav_model
    row = model.row_of(entry_id)
    assert row >= 0
    return model.data(
        model.index(row, 0), int(Qt.ItemDataRole.DecorationRole))


# ===========================================================================
# 打开详情页：只拿列表，不铺缩略图
# ===========================================================================
def test_opening_a_large_album_does_not_touch_the_whole_album(
        viewer: ViewerPresenter, thumbs: _FakeThumbService,
        loader: _FakeLoader) -> None:
    uuids = _uuids()

    _open(viewer, uuids[ASSETS // 2])

    # 导航条里就是整个相册的顺序
    assert viewer._nav_model.rowCount() == ASSETS
    # 但缩略图只碰了**个位数**的格子（详情页此刻还没画出任何一格，nav 条本身
    # 也被 HUD 收起）—— 而不是 500 次查库 + 500 个生成任务
    assert len(thumbs.path_calls) <= 2
    assert len(thumbs.request_calls) <= 2
    assert len(loader.loads) == 0


def test_a_row_is_asked_for_its_thumbnail_once(
        viewer: ViewerPresenter, thumbs: _FakeThumbService,
        loader: _FakeLoader) -> None:
    uuids = _uuids()
    _open_and_forget(viewer, uuids[0], thumbs, loader)
    thumbs.ready.add(uuids[7])

    assert _paint(uuids[7], viewer) is None          # 还没解码：先返回空
    assert _paint(uuids[7], viewer) is None
    assert _paint(uuids[7], viewer) is None

    # 同一格只问一次（否则每次重绘都在排解码任务）
    assert thumbs.path_calls == [uuids[7]]
    assert loader.loads == [(thumbs.path_of(uuids[7]), 80, f"nav:{uuids[7]}")]

    # 解码完成后由 ``thumb_loaded`` 回填成方图
    square = QPixmap(80, 80)
    square.fill()
    loader.thumb_loaded.emit(f"nav:{uuids[7]}", square)
    assert viewer._nav_model.pixmap_at(viewer._nav_model.row_of(uuids[7])) is not None


def test_a_pixmap_that_is_already_decoded_is_handed_over_without_a_load(
        viewer: ViewerPresenter, thumbs: _FakeThumbService,
        loader: _FakeLoader) -> None:
    uuids = _uuids()
    _open_and_forget(viewer, uuids[0], thumbs, loader)
    thumbs.ready.add(uuids[3])
    cached = QPixmap(80, 80)
    cached.fill()
    loader.cache.thumbs[(thumbs.path_of(uuids[3]), 80)] = cached

    pixmap = _paint(uuids[3], viewer)

    assert pixmap is not None and not pixmap.isNull()
    assert loader.loads == []                        # 有缓存就不排任务


def test_a_missing_thumbnail_requests_generation_once_per_row(
        viewer: ViewerPresenter, thumbs: _FakeThumbService,
        loader: _FakeLoader) -> None:
    uuids = _uuids()
    _open_and_forget(viewer, uuids[0], thumbs, loader)

    _paint(uuids[9], viewer)
    _paint(uuids[9], viewer)

    assert thumbs.request_calls == [uuids[9]]


# ===========================================================================
# 生成完成：只让看得见的那一格重下一次
# ===========================================================================
def test_thumbnail_ready_only_rearms_the_row_it_belongs_to(
        viewer: ViewerPresenter, thumbs: _FakeThumbService,
        loader: _FakeLoader) -> None:
    uuids = _uuids()
    _open_and_forget(viewer, uuids[100], thumbs, loader)
    seen = uuids[100]
    unseen = uuids[250]

    # 这一格被画过（还没生成 → 排了生成请求）
    _paint(seen, viewer)
    assert thumbs.request_calls == [seen]

    # 生成完成：重问一次就解码了
    thumbs.ready.add(seen)
    viewer._on_thumbnail_ready(asset_uuid=seen)
    _paint(seen, viewer)
    assert loader.loads == [(thumbs.path_of(seen), 80, f"nav:{seen}")]

    # 没人画过的格子生成完成 → 不做任何事（不解码、不查路径）
    before = len(thumbs.path_calls)
    thumbs.ready.add(unseen)
    viewer._on_thumbnail_ready(asset_uuid=unseen)
    assert len(thumbs.path_calls) == before
    assert len(loader.loads) == 1


def test_thumbnail_ready_for_an_asset_outside_the_album_is_ignored(
        viewer: ViewerPresenter, thumbs: _FakeThumbService,
        loader: _FakeLoader) -> None:
    _open_and_forget(viewer, _uuids()[0], thumbs, loader)

    thumbs.ready.add("u-outside")
    viewer._on_thumbnail_ready(asset_uuid="u-outside")

    assert thumbs.path_calls == []


# ===========================================================================
# 标识 → 行号：索引一致 + 换表后重置
# ===========================================================================
def test_row_of_follows_the_index_through_structural_changes() -> None:
    model = NavigationModel()
    model.set_items([("a", None), ("b", None), ("c", None)])
    assert [model.row_of(key) for key in "abc"] == [0, 1, 2]
    assert model.row_of("missing") == -1

    assert model.insert_entries(0, [NavigationEntry(id="x")]) is True
    assert model.row_of("x") == 0
    assert model.row_of("a") == 1

    assert model.remove_rows(1, 1) is True          # 删掉 "a"
    assert model.row_of("a") == -1
    assert model.row_of("c") == 2

    assert model.append(NavigationEntry(id="d")) == 3
    assert model.row_of("d") == 3

    assert model.update_entry(0, NavigationEntry(id="y")) is True
    assert model.row_of("y") == 0
    assert model.row_of("x") == -1

    model.clear()
    assert model.row_of("y") == -1


def test_duplicate_ids_resolve_to_the_first_row() -> None:
    model = NavigationModel()
    model.set_items([("a", None), ("a", None)])

    assert model.row_of("a") == 0


def test_a_reset_forgets_which_rows_were_asked() -> None:
    asked: list[str] = []
    model = NavigationModel()
    model.set_lazy_provider(lambda nav_id: asked.append(nav_id))
    model.set_items([("a", None)])

    model.data(model.index(0, 0), int(Qt.ItemDataRole.DecorationRole))
    assert asked == ["a"]

    # 换表之后"第 0 行"已经是另一张图了：账本不能沿用（否则永远空白）
    model.set_items([("b", None), ("a", None)])
    model.data(model.index(1, 0), int(Qt.ItemDataRole.DecorationRole))
    assert asked == ["a", "a"]

    model.data(model.index(1, 0), int(Qt.ItemDataRole.DecorationRole))
    assert asked == ["a", "a"]
