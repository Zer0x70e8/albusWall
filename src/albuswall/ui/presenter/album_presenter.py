#
"""相册 presenter：相册列表 + 当前相册 + 标题栏文案。

一块状态、多处呈现
==================

``_current`` 是唯一事实来源：

* 相册页顶部网格（``Album.album_view``）与底部回收站（``Album.trash_view``）
  的高亮；
* 标题栏的主标题 / 副标题 / 封面图标（``TitleBar.set_*``）。

所以「切换相册」只有一条路径：:meth:`set_album`。它广播
``album_changed``，由主 presenter 把新相册转给内容网格 / 详情页。

相册页的两个列表按 scope 分流：**库视图放底部**（``trash_view``），其余相册
（含虚拟 All）放顶部网格（``album_view``）。

"库视图"是**虚拟相册里去掉 All 的那几个**（见
``common/constants/albums.py`` 的 ``LIBRARY_ALBUM_UUIDS``）：

============  =============  ================================================
scope         标题           内容
============  =============  ================================================
``deleted``   回收站         ``assets.is_deleted = 1``
``offline``   未挂载         源此刻离线（拔盘 / 挂载失败 / 目录消失）
``hidden``    被隐藏         用户主动隐藏（挂着总根下的 ``hidden`` 标签）
``duplicate`` 可能重复       挂着系统「重复」标签（去重服务打的）
============  =============  ================================================

底栏就放这四条，图标逐条给（:data:`LIBRARY_ICONS` 把 scope 映到**主题图标
逻辑名**，路径经 :meth:`Theme.icon` 解析后写进 ``ItemRole.Icon``），标题走
``i18n_keys`` 的 ``library.<scope>`` 纯 key 通道（源文是服务层给的英文）。
主题里没有那三张图时 ``ItemRole.Icon`` 是空串，委托退回「什么都不画」
（图标是装饰，缺了不该让行错位）；见 :meth:`apply_theme`。
两份模型都用 :class:`~albuswall.ui.model.AlbumModel`，共用同一份封面缓存。

封面是派生数据（虚拟相册取 scope 首项、物理相册取 ``cover_asset_id``
或最新资产），资产集合一变就要重新解析 —— 见 :meth:`reload_covers`。
解码走 :class:`~albuswall.ui.widgets.widget.image_loader.ImageLoader`（后台线程），
路径解析留在主线程，回填按 uuid 对齐。

刷新由服务的事实驱动
====================

``AlbumService.album_changed``（契约 ``cb(sender, *, album_uuid, kind)``）是
相册列表的**唯一**外部变更源：界面里的新建 / 改名 / 删除，与命令层 / IPC 里
的同一操作，都会沿这条信号走到 ``_on_backend_album_changed`` —— 它经
:class:`~albuswall.ui.utils.signal_adapter.SignalAdapter`（``queued=True``）
排队回主线程，再 ``refresh()`` 一次。旧实现只在自己的写方法里刷新，于是
"命令行建了个相册，窗口里看不到"。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from PySide6.QtCore import QItemSelectionModel, QModelIndex, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QDialog, QInputDialog, QMessageBox

from albuswall.common.enums import ThumbSpec
from albuswall.dto.album.command import AlbumCreate
from albuswall.log import getLogger
from albuswall.ui.model import AlbumEntry, AlbumModel, AlbumRole
from albuswall.ui.window.settings import window_state

from ..i18n_keys import translate
from ..widgets import get_loader
from .base import Presenter, register_presenter
from .thumbnails import square_pixmap

if TYPE_CHECKING:
    from albuswall.core.container import Container
    from albuswall.ui.window.window import Window

    from .main import MainPresenter

__all__ = ["AlbumPresenter"]

# ``albuswall.log.getLogger``：带上带类型的 ``trace()``，不依赖
# 「别人先补过丁」这种 import 顺序。
logger = getLogger(__package__)

#: 封面缩略图的解码边长（短边），paint 时不再放大。
COVER_EDGE = 512
#: 封面用哪个缩略图档位：与解码边长同档（``COVER_EDGE``），Covers 是方的。
COVER_SPEC = ThumbSpec.MEDIUM

#: 库视图的行首图标：``scope → 主题图标逻辑名``（``[ui]`` / ``[files]`` 的键，
#: 见 ``common/constants/ui.py`` 的 ``ICON_KEYS``）。逻辑名在这里只出现一次，
#: 路径由 :meth:`AlbumPresenter.apply_theme` 从当前主题解析（用户主题覆盖
#: 同名图时自动跟着换）。
LIBRARY_ICONS: dict[str, str] = {
    "deleted": "library_deleted",       # 回收站
    "offline": "library_offline",       # 未挂载：源不在场 / 没挂上
    "hidden": "library_hidden",         # 被隐藏：看得见但被用户收起来了
    "duplicate": "library_duplicate",   # 可能重复：去重服务打了「重复」标签
}

#: 兼容旧名（回收站图标）—— 外部若还引着它不会断。值现在是**图标逻辑名**。
TRASH_ALBUM_ICON = LIBRARY_ICONS["deleted"]


class AlbumPresenter(Presenter):
    """相册列表 / 当前相册的 presenter。"""

    name = "album"

    #: 当前相册发生变化（载荷是 ``Album | None``）。
    album_changed = Signal(object)
    #: 相册列表本身发生变化（新增 / 删除 / 重排）。
    album_list_changed = Signal()
    #: 面向用户的操作结果 / 错误（窗口 toast）。
    error = Signal(str)
    #: 成功类提示（窗口 toast）。
    notice = Signal(str)

    def __init__(
            self,
            container: Container,
            *,
            window: Window,
            parent: MainPresenter | None = None,
    ) -> None:
        super().__init__(container, parent=parent)
        self._window = window
        self._page = window.album
        self._title_bar = window.title_bar
        self._view_service = self.service("view_service")
        self._album_service = self.service("album_service")
        #: 封面该解哪个文件要看资产类型（视频不能按图解码）→ 类型服务的口径。
        self._media = self.service("media_type_service")
        #: 视频封面的那张图来自缩略图链路（ffmpeg 抽的一帧）。
        self._thumb_service = self.service("thumbnail_service")

        self._model = AlbumModel(parent=self)
        self._trash_model = AlbumModel(parent=self)
        self._current: Any | None = None

        # 封面状态（只在主线程读写）：
        #   _cover_paths    —— uuid → 当前"想要的"封面路径（None = 无封面）
        #   _cover_inflight —— uuid → 正在后台解码的路径（避免重复入队）
        self._cover_paths: dict[str, str | None] = {}
        self._cover_inflight: dict[str, str] = {}
        self._loader = get_loader()
        # 库视图图标：scope → 图标文件的绝对路径（主题换了要重新解析）。
        self._library_icon_paths: dict[str, str] = {}
        self._theme_signal = None

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        # 顶部：相册网格；底部：回收站（页面负责缺省委托装配）
        self._page.set_album_model(self._model)
        self._page.set_trash_model(self._trash_model)
        for view in (self._page.album_view, self._page.trash_view):
            view.clicked.connect(self._on_album_clicked)
            view.activated.connect(self._on_album_clicked)
        self._page.edit_button.clicked.connect(self.rename_current)
        self._page.add_button.clicked.connect(self.create_album)
        self._page.delete_requested.connect(self.delete_current)

        if self._loader is not None:
            self._loader.thumb_loaded.connect(self._on_cover_loaded)

        # 图标先跟主题对齐，再刷列表：refresh() 会把 ItemRole.Icon 写进去。
        self._wire_theme()
        self._bind_backend()
        self.refresh()
        # 恢复上次退出时的相册（``refresh`` 已经选好默认相册，这里再覆盖）。
        self.restore_state()

    def on_stop(self) -> None:
        if self._loader is not None:
            try:
                self._loader.thumb_loaded.disconnect(self._on_cover_loaded)
            except (RuntimeError, TypeError):
                pass
        signal = self._theme_signal
        self._theme_signal = None
        if signal is not None:
            try:
                signal.disconnect(self.apply_theme)
            except (RuntimeError, TypeError):
                pass

    # ------------------------------------------------------------------ #
    # 服务信号（UI 状态同步）
    # ------------------------------------------------------------------ #
    def _bind_backend(self) -> None:
        """订阅 ``AlbumService.album_changed``（缺服务时静默降级）。

        ``queued=True``：相册写虽然目前总在主线程，但队列跳一次能让
        「一次写操作引发的多次信号」合并成下一轮事件循环里的一次刷新，
        也顺手挡住将来把写入口挪进工作线程的情况。
        """
        self.subscribe(
            self._album_service, "album_changed",
            self._on_backend_album_changed, queued=True)
        # 视频封面的那张图来自缩略图链路：帧生成完要回来重刷封面（工作线程
        # 发射，排队回主线程 —— 槽里要写 Qt 模型）。
        self.subscribe(
            self._thumb_service, "thumbnail_ready",
            self._on_thumbnail_ready, queued=True)

    def _on_backend_album_changed(self, **kwargs: Any) -> None:
        """服务说相册变了（主线程排队执行）：列表 / 当前相册 / 封面刷一次。

        * ``album_uuid`` 是变动的相册（``reordered`` 时为空串）；
        * ``kind`` ∈ ``created`` / ``updated`` / ``deleted`` / ``restored`` /
          ``reordered``。

        按 kind 分两档，差别只在**要不要广播 ``album_changed``**：

        * ``updated``（改名 / 换封面 / 换描述）—— 只有相册自己的展示字段变了，
          资产集合没动：刷新列表与标题栏即可。走 ``refresh()`` 会顺带广播
          ``album_changed``，而内容网格把它理解成"换相册"（会清掉标签过滤、
          重拉列表）—— 改个相册名不该有这种副作用；
        * 其余（新建 / 删除 / 恢复 / 重排）—— 列表本身或可见性变了：走
          ``refresh()``，它自己会处理"当前相册还在不在"（不在了就回退到默认
          相册），与用户手动删除相册后的表现一致。
        """
        kind = str(kwargs.get("kind") or "")
        logger.debug(
            "album presenter: backend change uuid=%s kind=%s",
            kwargs.get("album_uuid"), kind)
        if kind == "updated":
            self._populate_list()
            self._apply_chrome(self._current)
            self._sync_selection(self._current)
            self.album_list_changed.emit()
            return
        self.refresh()
        self.album_list_changed.emit()

    def retranslate(self) -> None:
        """语言切换：相册列表的封面 / 标题都要重刷（默认标题是译文）。"""
        self.refresh()

    # ------------------------------------------------------------------ #
    # 当前相册
    # ------------------------------------------------------------------ #
    @property
    def model(self) -> AlbumModel:
        """顶部相册网格的模型（全部相册，含虚拟 All）。"""
        return self._model

    @property
    def trash_model(self) -> AlbumModel:
        """底栏模型：库视图（回收站 / 未挂载 / 被隐藏）。

        名字沿用 ``trash_model``（页面控件就叫 ``trash_view``），内容早就不止
        回收站了 —— 见模块 docstring 的表格。
        """
        return self._trash_model

    @property
    def library_model(self) -> AlbumModel:
        """``trash_model`` 的别名（按语义取名，新代码用这个）。"""
        return self._trash_model

    @property
    def current(self) -> Any | None:
        return self._current

    @property
    def current_uuid(self) -> UUID | None:
        return None if self._current is None else self._current.uuid

    def set_album(self, album: Any | None) -> None:
        """切换当前相册：状态、标题栏、网格高亮一起变（单向出口）。"""
        if album is self._current:
            return
        if (
                album is not None
                and self._current is not None
                and str(album.uuid) == str(self._current.uuid)
        ):
            # 同一相册的新 DTO（标题等可能变了）：刷新展示但不广播切换
            self._current = album
            self._apply_chrome(album)
            return
        self._current = album
        self._apply_chrome(album)
        self._sync_selection(album)
        self.album_changed.emit(album)

    def set_album_uuid(self, album_uuid: Any) -> None:
        """按 uuid 切换相册（找不到时记日志并忽略）。"""
        album = self._get_album(album_uuid)
        if album is None:
            return
        self.set_album(album)

    def _get_album(self, album_uuid: Any) -> Any | None:
        if self._view_service is None:
            return None
        try:
            return self._view_service.get_album(album_uuid)
        except Exception:  # noqa: BLE001 - 读相册失败按"不存在"处理
            logger.exception("album presenter: get_album failed: %s", album_uuid)
            return None

    # ------------------------------------------------------------------ #
    # 界面状态（``[window] album_uuid``）
    # ------------------------------------------------------------------ #
    def restore_state(self) -> None:
        """按 ``[window] album_uuid`` 恢复上次的相册（找不到就保持默认相册）。

        「找不到」包括：从没存过、uuid 非法、相册已被删除 ——
        :meth:`set_album_uuid` 对不存在相册只记日志并忽略，正好是想要的语义。
        """
        saved = str(window_state().album_uuid or "").strip()
        if not saved:
            return
        if self.current_uuid is not None and str(self.current_uuid) == saved:
            return
        self.set_album_uuid(saved)
        logger.debug("album presenter: album %s restored from config", saved)

    def ui_state(self) -> dict[str, object]:
        """要跨会话记住的相册（空串 = 没有当前相册）。"""
        current = self.current_uuid
        return {"window.album_uuid": "" if current is None else str(current)}

    # ------------------------------------------------------------------ #
    # 列表
    # ------------------------------------------------------------------ #
    def refresh(self) -> None:
        """全量刷新：列表 → 当前相册 → 封面 → 标题栏 / 高亮。"""
        self._populate_list()
        current_uuid = self.current_uuid
        album = self._get_album(current_uuid) if current_uuid is not None else None
        if album is None:
            album = self._default_album()
        self._refresh_current(album)

    def _refresh_current(self, album: Any | None) -> None:
        """只更新当前相册（不重建列表）。"""
        if album is None:
            self._current = None
            self._apply_chrome(None)
            self.album_changed.emit(None)
            return
        self._current = album
        self._apply_chrome(album)
        self._sync_selection(album)
        self.album_changed.emit(album)

    def _populate_list(self) -> None:
        """拉相册 uuid 列表 → 按 scope 分流成「相册」与「库视图」两组。

        判定口径是 **scope**：``None``（物理相册）与 ``active``（虚拟 All）
        进顶部网格；其余 scope（``deleted`` / ``offline`` / ``hidden``）进
        底栏。这样加库视图不需要改这里 —— 服务层多一个虚拟相册就多一行。
        封面在两类之间共用一份缓存。
        """
        if self._view_service is None:
            logger.warning("album presenter: view_service unavailable")
            return
        try:
            uuids = self._view_service.list_album_uuids()
        except Exception:  # noqa: BLE001
            logger.exception("album presenter: list_album_uuids failed")
            return

        albums: list[Any] = []
        library: list[Any] = []
        for album_uuid in uuids:
            album = self._get_album(album_uuid)
            if album is None:
                continue
            scope = self._scope_of(album_uuid)
            if scope is None or scope == "active":
                albums.append(album)
            else:
                library.append(album)

        self._cover_paths.clear()
        self._cover_inflight.clear()
        self._model.set_albums([self._display_entry(a) for a in albums])
        # 底栏是单行列表（左图标 / 弹簧 / 右名称）：图标逐条给。
        self._trash_model.set_albums(
            [self._display_entry(a) for a in library])
        self.reload_covers()
        logger.debug(
            "album presenter: %d albums + %d library view(s) loaded",
            len(albums), len(library))

    def _scope_of(self, album_uuid: Any) -> str | None:
        """相册 scope（``None`` = 物理相册，``"deleted"`` = 回收站）。"""
        if self._view_service is None:
            return None
        try:
            return self._view_service.get_scope(album_uuid)
        except Exception:  # noqa: BLE001
            logger.exception("album presenter: get_scope failed")
            return None

    def _display_title(self, album: Any) -> str:
        """相册的**展示**标题：虚拟相册走译文，物理相册是用户起的名字。

        译文走 ``i18n_keys`` 的纯 key 通道（``library.<scope>``）——
        这些标题是服务层给的数据（``ViewService._VIRTUAL``），``.ts`` 的
        ``tr("字面量")`` 抓不到它们。
        """
        title = str(getattr(album, "title", "") or "")
        scope = self._scope_of(album.uuid)
        if scope is None:
            return title
        key_scope = "all" if scope == "active" else scope
        return translate(f"library.{key_scope}", default=title)

    def _display_entry(self, album: Any) -> Any:
        """相册 DTO → 一行展示条目（虚拟相册补图标 + 译文标题）。

        只对**虚拟相册**动手：物理相册的标题是用户起的名字，不能碰。
        """
        scope = self._scope_of(album.uuid)
        if scope is None:
            return album
        return AlbumEntry(
            uuid=str(album.uuid),
            title=self._display_title(album),
            description=str(getattr(album, "description", "") or ""),
            icon=self._icon_path(scope),
        )

    def _default_album(self) -> Any | None:
        """当前相册缺失时的兜底：顶部相册网格的第一个。"""
        if self._model.rowCount() <= 0:
            return None
        return self._get_album(self._model.uuid_at(0))

    # ------------------------------------------------------------------ #
    # 主题：库视图图标
    # ------------------------------------------------------------------ #
    def _wire_theme(self) -> None:
        """跟主 presenter 的主题走：首次装图标 + 主题切换时重装。

        与内容网格的收藏角标（``ContentPresenter._wire_theme``）同一条约定：
        图标不写死在代码里，主题说什么就是什么；用户主题只换了两三张图时，
        其余图标仍落到随包主题（:meth:`Theme.icon` 的目录兜底）。
        """
        parent = self.parent
        signal = getattr(parent, "theme_changed", None)
        if signal is not None:
            try:
                signal.connect(self.apply_theme)
                self._theme_signal = signal
            except (RuntimeError, TypeError):
                logger.warning("album presenter: cannot hook theme_changed")
        self.apply_theme(getattr(parent, "theme", None))

    def apply_theme(self, theme: Any | None) -> None:
        """按当前主题解析三个库视图图标，并把已经在屏幕上的行改过来。

        ``theme`` 为 ``None``（单测直接构造 presenter / 还没套主题）时图标全
        为空串 —— 委托退化成「只有名称」，不会画一个错位置的方块。
        """
        lookup = getattr(theme, "icon", None) if theme is not None else None
        paths: dict[str, str] = {}
        for scope, key in LIBRARY_ICONS.items():
            path = None
            if callable(lookup):
                try:
                    path = lookup(key)
                except Exception:  # noqa: BLE001 - 主题坏了不该拖垮相册页
                    logger.exception(
                        "album presenter: theme icon lookup failed: %s", key)
                    path = None
            if path is not None:
                paths[scope] = str(path)
        if paths == self._library_icon_paths:
            return
        self._library_icon_paths = paths
        logger.debug(
            "album presenter: library icons resolved: %s", paths or "-")
        self.reload_icons()

    def reload_icons(self) -> None:
        """把已解析的图标路径重新写进两份模型（按 scope 对齐，不重建列表）。"""
        for model in (self._model, self._trash_model):
            for row in range(model.rowCount()):
                scope = self._scope_of(model.uuid_at(row))
                if scope is None:
                    continue
                model.set_icon(row, self._icon_path(scope))

    def _icon_path(self, scope: str) -> str:
        """某个 scope 的图标文件绝对路径；主题里没有这张图时是空串。"""
        if scope not in LIBRARY_ICONS:
            return ""
        return self._library_icon_paths.get(scope, "")

    # ------------------------------------------------------------------ #
    # 封面
    # ------------------------------------------------------------------ #
    def reload_covers(self) -> None:
        """重新解析并回填全部封面（资产集合变化后调用，幂等、可高频调）。"""
        if self._view_service is None:
            return
        for model in (self._model, self._trash_model):
            for row in range(model.rowCount()):
                album_uuid = model.uuid_at(row)
                if not album_uuid:
                    continue
                path = self._resolve_cover_path(album_uuid)
                current = self._cover_paths.get(album_uuid)
                if path == current and (
                        path is None or model.pixmap_at(row) is not None
                ):
                    continue
                self._cover_paths[album_uuid] = path
                if path is None:
                    self._cover_inflight.pop(album_uuid, None)
                    model.set_pixmap(row, None)
                    continue
                if self._cover_inflight.get(album_uuid) == path:
                    continue
                self._cover_inflight[album_uuid] = path
                if self._loader is not None:
                    self._loader.load_thumb(
                        path, COVER_EDGE, f"cover:{album_uuid}")

    def _resolve_cover_path(self, album_uuid: Any) -> str | None:
        """封面该解哪个文件。

        图片：原图路径（与改造前一致，``ImageLoader`` 直接解它）。
        视频：**换成它那张缩略图** —— ``QImageReader`` 读不了容器格式，解原图
        只会得到一张空白，而那一帧现在已经由 ffmpeg 抽出来了。缩略图还没生成
        时顺手请求一次，好了之后 ``thumbnail_ready`` 会带回来重刷（见
        :meth:`_on_thumbnail_ready`）。
        """
        cover = self._cover_asset(album_uuid)
        if cover is not None and self._cover_needs_thumbnail(cover):
            return self._cover_thumbnail_path(cover)
        try:
            raw = self._view_service.get_cover_full_path(album_uuid)
        except Exception:  # noqa: BLE001 - 封面解析失败按"无封面"处理
            logger.exception(
                "album presenter: resolve cover failed: %s", album_uuid)
            return None
        return str(raw) if raw else None

    def _cover_asset(self, album_uuid: Any) -> Any | None:
        """封面资产 DTO（取不到按"没有封面"处理，不抛）。"""
        getter = getattr(self._view_service, "get_cover_asset", None)
        if not callable(getter):
            return None
        try:
            return getter(album_uuid)
        except Exception:  # noqa: BLE001
            logger.exception(
                "album presenter: cover asset lookup failed: %s", album_uuid)
            return None

    def _cover_needs_thumbnail(self, cover: Any) -> bool:
        """这条封面资产能不能按图解码；不能（视频）就得走缩略图。

        类型服务缺席时按"能"处理 —— 退回改造前的行为，不擅自换文件。
        """
        if self._media is None:
            return False
        try:
            return not self._media.plan_for_asset(cover).can_preview
        except Exception:  # noqa: BLE001 - 类型判断失败按老路走
            logger.exception("album presenter: cover plan failed")
            return False

    def _cover_thumbnail_path(self, cover: Any) -> str | None:
        """封面的缩略图路径；还没生成就请求一次，返回 ``None``（等广播）。"""
        if self._thumb_service is None:
            return None
        asset_uuid = str(getattr(cover, "uuid", "") or "")
        if not asset_uuid:
            return None
        try:
            path = self._thumb_service.get_thumbnail_path(
                asset_uuid, COVER_SPEC)
        except Exception:  # noqa: BLE001
            logger.exception("album presenter: cover thumbnail path failed")
            return None
        if path:
            return str(path)
        try:
            self._thumb_service.request(asset_uuid)
        except Exception:  # noqa: BLE001
            logger.exception("album presenter: cover thumbnail request failed")
        return None

    def _on_thumbnail_ready(self, *, asset_uuid: str) -> None:
        """某个资产的缩略图就绪：它可能就是某个相册的封面，重刷一遍封面。

        按 uuid 过滤没有意义 —— 封面是按相册解析的（显式封面 / 排序兜底），
        而 :meth:`reload_covers` 本身幂等且只对"路径变了 / 还没有图"的格子动作，
        所以直接整体过一遍最省心。
        """
        self.reload_covers()

    def _on_cover_loaded(self, token: str, pixmap: QPixmap) -> None:
        if not token.startswith("cover:"):
            return
        album_uuid = token[len("cover:"):]
        self._cover_inflight.pop(album_uuid, None)
        if self._cover_paths.get(album_uuid) is None:
            return
        square = square_pixmap(pixmap, edge=COVER_EDGE)
        for model in (self._model, self._trash_model):
            row = model.row_of(album_uuid)
            if row >= 0:
                model.set_pixmap(row, square)

    # ------------------------------------------------------------------ #
    # 标题栏
    # ------------------------------------------------------------------ #
    def apply_chrome(self) -> None:
        """把**当前相册**重新写进标题栏。

        公共入口，给"别的浮层页也用过标题栏"的场合复位用：设置页打开时标题栏
        写的是 ``Settings`` / ``91 settings``，收起设置页得把相册那一套写回来
        （接线在 ``MainPresenter._on_overlay_changed``）。
        """
        self._apply_chrome(self._current)

    def _apply_chrome(self, album: Any | None) -> None:
        """把当前相册写进标题栏的工具栏（主标题 / 副标题 / 封面）。

        窗口标题（``Window.windowTitle``）是**应用级**信息，由 boot 设置并
        可能被配置覆盖；相册只是业务文案，只进 ``TitleBar.title_label`` /
        ``sub_title``，不参与窗口标题 —— 否则操作栏会把相册名当成窗口名。
        """
        title = "" if album is None else self._display_title(album)
        description = (
            "" if album is None else str(getattr(album, "description", "") or "")
        )
        self._title_bar.set_title(title)
        self._title_bar.set_description(description)

        cover = None if album is None else self._cover_paths.get(str(album.uuid))
        self._title_bar.set_icon(cover)

    def _sync_selection(self, album: Any | None) -> None:
        """让网格（或底部回收站）高亮 / 滚动到当前相册。"""
        for model, view in (
                (self._model, self._page.album_view),
                (self._trash_model, self._page.trash_view),
        ):
            if album is None:
                view.clearSelection()
                continue
            row = model.row_of(str(album.uuid))
            if row < 0:
                view.clearSelection()
                continue
            index = model.index(row, 0)
            view.setCurrentIndex(index)
            selection = view.selectionModel()
            if selection is not None:
                selection.select(
                    index,
                    QItemSelectionModel.SelectionFlag.ClearAndSelect
                    | QItemSelectionModel.SelectionFlag.Rows,
                )
            view.scrollTo(index)

    # ------------------------------------------------------------------ #
    # 相册的增 / 改
    # ------------------------------------------------------------------ #
    def create_album(self) -> None:
        """新建相册（标题从输入框拿，创建成功后切到新相册）。"""
        if self._album_service is None:
            self.error.emit(self.tr("The album service is unavailable"))
            return
        title = self._ask_title(self.tr("New album"))
        if not title:
            return
        try:
            album = self._album_service.create(AlbumCreate(title=title))
        except Exception as exc:  # noqa: BLE001
            logger.exception("album presenter: create album failed")
            self.error.emit(str(exc))
            return
        logger.trace(
            "flow: album created title=%r uuid=%s", title, album.uuid)
        self.refresh()
        self.set_album(album)
        self.album_list_changed.emit()

    def rename_current(self) -> None:
        """重命名当前相册。"""
        if self._album_service is None or self._current is None:
            return
        album = self._current
        title = self._ask_title(
            self.tr("Rename album"),
            initial=str(getattr(album, "title", "") or ""),
        )
        if not title or title == getattr(album, "title", ""):
            return
        try:
            self._album_service.rename(album.uuid, title)
        except Exception as exc:  # noqa: BLE001
            logger.exception("album presenter: rename album failed")
            self.error.emit(str(exc))
            return
        logger.trace(
            "flow: album renamed uuid=%s old=%r new=%r",
            album.uuid, getattr(album, "title", ""), title)
        self.refresh()

    def delete_current(self) -> None:
        """删除当前相册（软删：成员行保留，恢复时原样回来）。

        确认框是关键：``D`` / ``Delete`` 是单键动作，没有确认就太容易误触。
        虚拟相册（回收站）与系统相册（全部）交给服务侧守卫拒绝。
        """
        if self._album_service is None or self._current is None:
            return
        album = self._current
        if self._scope_of(album.uuid) is not None:
            self.error.emit(self.tr("This album cannot be deleted"))
            return
        title = str(getattr(album, "title", "") or "")
        answer = QMessageBox.question(
            self._window,
            self.tr("Delete album"),
            self.tr(
                "Delete the album “{album}”? Its members are kept and "
                "come back if the album is restored.").format(album=title)
            if title else self.tr("Delete the current album?"),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            logger.trace("flow: album delete cancelled uuid=%s", album.uuid)
            return
        try:
            self._album_service.delete(album.uuid)
        except Exception as exc:  # noqa: BLE001 - 服务守卫 / 写库失败都走 toast
            logger.exception("album presenter: delete album failed")
            self.error.emit(str(exc))
            return
        logger.trace(
            "flow: album deleted uuid=%s title=%r (soft delete)",
            album.uuid, title)
        self.refresh()
        self.set_album(self._default_album())
        self.album_list_changed.emit()
        self.notice.emit(
            self.tr("Album deleted") if not title
            else self.tr("Deleted “{album}”").format(album=title))

    def _ask_title(self, title: str, *, initial: str = "") -> str:
        """弹一个「相册标题」输入框；取消 / 空输入返回空串。"""
        dialog = QInputDialog(self._window)
        dialog.setWindowTitle(title)
        dialog.setLabelText(self.tr("Album title:"))
        dialog.setTextValue(initial)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return ""
        return dialog.textValue().strip()

    # ------------------------------------------------------------------ #
    # 槽
    # ------------------------------------------------------------------ #
    def _on_album_clicked(self, index: QModelIndex) -> None:
        album_uuid = index.data(int(AlbumRole.Uuid))
        if not album_uuid:
            return
        self.set_album_uuid(album_uuid)


# --------------------------------------------------------------------------- #
# 登记
# --------------------------------------------------------------------------- #

@register_presenter
def _build_album_presenter(
        container: Container,
        main: MainPresenter,
) -> Presenter | None:
    window = main.window
    if window is None:
        logger.warning("album presenter skipped: no window bound")
        return None
    return AlbumPresenter(container, window=window, parent=main)
