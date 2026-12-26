#
"""``MainPresenter`` —— presenter 树的根：编排子 presenter + 接线 + 主题。

职责
====

1. **编排**：按 :func:`~albuswall.ui.presenter.base.register_presenter` 的登记
   顺序，用依赖容器构造子 presenter（``factory(container, parent)``），并让
   ``start()`` / ``stop()`` 级联到整棵树；
2. **接线**：子 presenter 彼此不 import、不互相持有，跨 presenter 的流程
   全部在这里用 Qt 信号连起来（见 :meth:`MainPresenter._wire`）：
   相册切换 → 内容网格 / 搜索作用域；网格激活 → 详情页；当前资产
   （网格光标 / 详情页翻页）→ 标签栏；标签点击 → 搜索过滤；标签结构编辑
   意图 → 标签编辑器 …… 错误统一转成窗口 toast；
3. **配置**：唯一写配置的入口是 :meth:`MainPresenter.update_settings`
   —— 站 :func:`albuswall.ui.window.settings.update_settings` 上（校验后统一
   落盘），并把「主题 / 语言」这类需要**立刻生效**的键分发给对应 presenter；
   退出时 :meth:`persist_ui_state` 汇总各子 presenter 的 ``ui_state()``
   一次提交（窗口几何 / 上次相册 / 网格列数 → ``[window]`` 段）。
   读配置的入口是 :mod:`albuswall.ui.window.settings`（``window_state``）；
4. **语言**：窗口收到 ``LanguageChange`` 后让每个 presenter 重算自己持有的
   文案 / 数据（控件由 Qt 自己刷新，presenter 收不到那条事件）。

子 presenter 一览
=================

===========================  =====================================
``window``（WindowPresenter） 浮层焦点调度、窗口级 toast
``album``（AlbumPresenter）   相册列表 / 当前相册 / 标题栏
``content``（ContentPresenter） 主内容网格（按需缩略图 + 标签过滤）
``viewer``（ViewerPresenter） 详情页（大图 / 导航 / 收藏 / 软删恢复）
``tagbar``（TagBarPresenter） 当前资产的标签 chip + 标签树
``tag_editor``（TagEditorPresenter） 标签新建 / 重命名 / 删除
``source``（SourcePresenter） 导入源页（卡片 + 表单）
``search``（SearchPresenter） 浮动搜索栏（按标签过滤）
``settings``（SettingsPresenter） 设置页（配置行 ⇄ 只读表单 + 搜索跳转）
===========================  =====================================

构造 / 启动顺序 = 各 presenter 模块的 **import 顺序**（每个模块在 import 期
用 ``register_presenter`` 自登记，见本模块顶部 import 块）。启动顺序不影响
正确性：接线发生在所有子节点构造完成之后，子节点启动期发出的信号也已被
连上，不会漏接。

和界面 boot 层的关系
====================

:meth:`MainPresenter.bootstrap` 是**唯一**入口 —— boot 层
(:func:`albuswall.ui.bootstrap.setup_ui`) 建好主窗口后调用它：

.. code-block:: python

    self.presenter = MainPresenter.bootstrap(
        container, app=app, window=window)

``bootstrap`` 做四件事（全部幂等）：

1. 从容器取 ``presenter``（没有就新建一个）—— 插件可以在
   ``init`` 阶段用 ``container.get("presenter")`` 直接拿到它；
2. 把 ``presenter`` / ``main_presenter`` 两个别名登记进容器；
3. 绑定 QApplication 与主窗口，并挂上 ``aboutToQuit`` → ``stop()``；
4. ``start()`` 整棵树。

依赖注入的边界在这里收口：子 presenter **不** import 主 presenter 的类型，
只通过 ``factory(container, parent)`` 这层契约被构造；本模块 import 具体
presenter 类**仅**用于接线时的类型定位（``_child_of``）与 ``isinstance`` 判断，
不参与构造 —— 构造永远走登记表。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication

from albuswall.configue.exceptions import ConfigueError as ConfigError
from albuswall.log import getLogger
from albuswall.ui.window import settings as ui_settings
from albuswall.ui.window.detail_status_bar import DetailState

from .album_presenter import AlbumPresenter
from .base import Presenter, registered_presenters
from .content_presenter import ContentPresenter
from .media_placeholder import PLACEHOLDER_SETTINGS
from .search_presenter import SearchPresenter
from .settings_presenter import SettingsPresenter
from .source_presenter import SourcePresenter
from .tag_editor_presenter import TagEditorPresenter
from .tagbar_presenter import TagBarPresenter
from .theme import Theme, ThemeConfig, resolve_theme
from .viewer_presenter import ViewerContext, ViewerPresenter
from .window_presenter import WindowPresenter

if TYPE_CHECKING:
    from albuswall.core.container import Container
    from albuswall.ui.window.window import Window

__all__ = ["MainPresenter"]

# ``albuswall.log.getLogger``：带上带类型的 ``trace()``，不依赖
# 「别人先补过丁」这种 import 顺序。
logger = getLogger(__package__)


def _setting_name(key: Any) -> str:
    """报告里的键拼法 → 点号名（``[ui]theme`` / ``("ui", "theme")`` → ``ui.theme``）。

    ``MainPresenter.update_settings`` 的报告（以及 ``config.*`` 命令的结果）用
    ``[section]key`` 这种给人看的拼法（见 ``ui/window/settings._node_text``），而
    运行期生效的那张表按点号名判断。两套拼法在这里归一 —— 拼不出来的（空键、
    怪形状）原样返回，于是它只是**不会命中**，不会误命中。

    无段的行（``debug``）就是一个点号名，一段路径拼出来也是它自己。
    """
    path = ui_settings._split_setting_key(key)
    if path is None:
        return str(key)
    return ".".join(path)


class MainPresenter(Presenter):
    """presenter 树的根。

    * ``bootstrap()`` 之前：只是一个拿着容器的空壳；
    * ``bootstrap()`` 之后：``app`` / ``window`` 已绑定、主题已套上、子
      presenter 已启动。
    """

    name = "main"

    #: 容器里的主键 / 别名（插件通过它们拿主 presenter）。
    CONTAINER_KEY = "presenter"
    CONTAINER_ALIASES = ("presenter", "main_presenter")

    #: 主题被重新应用（载荷：``Theme``）。
    theme_changed = Signal(object)

    def __init__(
            self,
            container: Container,
            *,
            parent: Presenter | None = None,
            app: QApplication | None = None,
            window: Window | None = None,
    ) -> None:
        super().__init__(container, parent=parent)
        self._app: QApplication | None = None
        self._window: Window | None = None
        self._theme: Theme | None = None
        self._shutdown_hooked = False
        self._wired = False
        self.attach(app, window)

    # ------------------------------------------------------------------ #
    # 依赖注入入口
    # ------------------------------------------------------------------ #
    @classmethod
    def bootstrap(
            cls,
            container: Container,
            *,
            app: QApplication | None = None,
            window: Window | None = None,
    ) -> "MainPresenter":
        """UI 应用类的入口：注册 → 绑定 → 启动，返回主 presenter。

        Args:
            container: 依赖容器（``Application`` 持有同一个对象）。
            app: 宿主 ``QApplication``；``None`` 时主题只会在有
                ``QApplication.instance()`` 时应用。
            window: 主窗口（视图层对象）。主题默认套到整个应用上，这里只
                作为「没有 QApplication 时」的兜底目标，并供子 presenter 取用。

        Raises:
            TypeError: 容器里的 ``presenter`` 不是 :class:`MainPresenter`
                （别的插件塞了不兼容的对象）。
        """
        presenter = container.get(cls.CONTAINER_KEY)
        if presenter is None:
            presenter = cls(container)
            logger.debug("presenter: main presenter created")
        elif not isinstance(presenter, cls):
            raise TypeError(
                f"container[{cls.CONTAINER_KEY!r}] must be a "
                f"{cls.__name__}, got {type(presenter).__name__}")

        for alias in cls.CONTAINER_ALIASES:
            container.set(alias, presenter)

        presenter.attach(app, window)
        presenter.start()
        return presenter

    # ------------------------------------------------------------------ #
    # 宿主绑定
    # ------------------------------------------------------------------ #
    def attach(
            self,
            app: QApplication | None = None,
            window: Window | None = None,
    ) -> None:
        """绑定宿主应用 / 主窗口（重复调用只覆盖非 ``None`` 的那几个）。"""
        if app is not None:
            self._app = app
        if window is not None:
            self._window = window
            logger.debug(
                "presenter: window bound (%s)", type(window).__name__)
        self._connect_shutdown()

    @property
    def app(self) -> QApplication | None:
        """绑定过的宿主应用；没有时退回 ``QApplication.instance()``。"""
        if self._app is not None:
            return self._app
        instance = QApplication.instance()
        return instance if isinstance(instance, QApplication) else None

    @property
    def window(self) -> Window | None:
        """主窗口（视图层对象，presenter 只往里写，不读业务数据）。"""
        return self._window

    def _connect_shutdown(self) -> None:
        """``aboutToQuit`` → ``stop()``：事件循环退出前收起整棵树。

        幂等；没有 Qt 应用（单测直接构造）时静默跳过。
        """
        app = self._app
        if app is None or self._shutdown_hooked:
            return
        try:
            # 先存界面状态、再收树：``aboutToQuit`` 按连接顺序回调，
            # ``persist_ui_state`` 要赶在各子 presenter 的 ``on_stop`` 之前
            # （那里会断开信号、丢引用；控件本身还在，但早点读更稳）。
            app.aboutToQuit.connect(self.persist_ui_state)
            app.aboutToQuit.connect(self.stop)
        except (AttributeError, RuntimeError) as exc:
            logger.debug("presenter: cannot hook aboutToQuit (%s)", exc)
            return
        self._shutdown_hooked = True
        logger.debug("presenter: shutdown hooked on aboutToQuit")

    # ------------------------------------------------------------------ #
    # 生命周期
    # ------------------------------------------------------------------ #
    def on_start(self) -> None:
        """套主题 → 构造并接线子 presenter → 挂语言监听。

        子 presenter 的 ``on_start`` 在 ``on_start`` 返回后由基类按登记顺序
        级联调用，因此这里接线时拿到的子节点还没启动：**信号先连上**，
        子节点启动期自己发出的信号（例如相册首刷）不会漏接。
        """
        self.apply_theme()
        self._install_children()
        self._wire()
        self._bind_backend()
        self._install_language_filter()

    def on_stop(self) -> None:
        """退出路径：存界面状态 → 摘掉语言监听；样式表保持不动。

        ``persist_ui_state`` 在这里再调一次是**幂等**兜底：没有 ``QApplication``
        （headless / 单测）时 ``aboutToQuit`` 不会触发，但状态仍然该落盘。
        值没变时配置器不会重复写文件（``save_values`` 跳过相同的值）。
        """
        self.persist_ui_state()
        self._remove_language_filter()

    def _install_children(self) -> None:
        """按登记顺序构造子 presenter（失败一个不影响其它）。"""
        for factory in registered_presenters():
            try:
                child = factory(self._container, self)
                if child is None:
                    continue
                # 工厂里已经 ``parent=`` 挂上的情况：同一对象是 no-op。
                self.add_child(child)
            except Exception:  # noqa: BLE001 - 单个 presenter 坏了不拖垮整棵 UI
                logger.exception(
                    "presenter: failed to build child via %r", factory)

    # ------------------------------------------------------------------ #
    # 子节点定位
    # ------------------------------------------------------------------ #
    def _child_of(self, cls: type) -> Any | None:
        """按类型取直接子节点（找不到返回 ``None``）。"""
        for child in self._children.values():
            if isinstance(child, cls):
                return child
        return None

    # ------------------------------------------------------------------ #
    # 接线（跨 presenter 的唯一落点）
    # ------------------------------------------------------------------ #
    def _wire(self) -> None:
        """把子 presenter 之间的流程接起来（幂等）。"""
        if self._wired:
            return
        self._wired = True

        album = self._child_of(AlbumPresenter)
        content = self._child_of(ContentPresenter)
        viewer = self._child_of(ViewerPresenter)
        tagbar = self._child_of(TagBarPresenter)
        tag_editor = self._child_of(TagEditorPresenter)
        source = self._child_of(SourcePresenter)
        search = self._child_of(SearchPresenter)
        settings = self._child_of(SettingsPresenter)
        window_p = self._child_of(WindowPresenter)

        # ---- 错误 / 提示 → 窗口 toast ----
        for presenter in self._children.values():
            for signal_name in ("error", "notice"):
                signal = getattr(presenter, signal_name, None)
                if signal is not None:
                    signal.connect(self._on_notice)

        # ---- 相册 → 内容网格 / 搜索作用域 ----
        if album is not None and content is not None:
            album.album_changed.connect(content.set_album)
            album.album_list_changed.connect(content.refresh)
        if album is not None and search is not None:
            album.album_changed.connect(search.set_album)
        if album is not None:
            album.album_changed.connect(self._on_album_changed)

        # ---- 内容网格 → 详情页 / 标签作用对象 ----
        if content is not None and viewer is not None:
            content.asset_activated.connect(
                lambda asset_uuid: self._open_detail(asset_uuid))
            # 空格 = 快速预览（HUD 收起），回车 / 点击 = 完整详情：两条出口
            # 都进同一页，但预览模式下再按空格就退出预览。
            content.asset_previewed.connect(
                lambda asset_uuid: self._open_detail(asset_uuid, preview=True))
        if content is not None and tagbar is not None:
            content.selection_changed.connect(self._on_selection_changed)
        if content is not None and album is not None:
            content.assets_changed.connect(album.reload_covers)

        # ---- 详情页写操作 → 网格 / 相册封面 / 标签刷新 ----
        if viewer is not None and content is not None:
            viewer.assets_changed.connect(self._on_assets_changed)

        # ---- 标签：chip 点击过滤、结构编辑 ----
        if tagbar is not None and search is not None:
            tagbar.tag_activated.connect(search.apply_filter)
        # 详情页翻页 / 打开 = 「当前资产」变了：标签栏必须跟着换对象，
        # 否则详情里左右翻页后标签栏还停在上一个资产上。
        if viewer is not None and tagbar is not None:
            viewer.asset_changed.connect(tagbar.set_current_asset)
        if tagbar is not None and tag_editor is not None:
            tagbar.tag_create_requested.connect(tag_editor.create)
            tagbar.tag_rename_requested.connect(tag_editor.rename)
            tagbar.tag_delete_requested.connect(tag_editor.delete)
        if tag_editor is not None and tagbar is not None:
            tag_editor.changed.connect(tagbar.refresh_tree)
        if search is not None and content is not None:
            search.filter_requested.connect(content.set_tag_filter)
        # 内容页的 ``T`` / ``A``：打开当前资产详情并直接进入「打标签 / 改相册」
        # 的形态（视图只发意图，具体编排在这里）。
        if content is not None and viewer is not None:
            content_view = getattr(self._window, "content", None)
            if content_view is not None:
                tag_signal = getattr(content_view, "tag_input_requested", None)
                if tag_signal is not None:
                    tag_signal.connect(
                        lambda: self._open_content_asset(viewer, "tags"))
                album_signal = getattr(
                    content_view, "album_move_requested", None)
                if album_signal is not None:
                    album_signal.connect(
                        lambda: self._open_content_asset(viewer, "album"))
        # 内容页的 ``/``（页面级操作入口）→ 搜索栏：视图只发意图，接线在这里。
        if search is not None:
            content_view = getattr(self._window, "content", None)
            search_signal = getattr(content_view, "search_requested", None)
            if search_signal is not None:
                search_signal.connect(search.focus_search)

        # ---- 主题变化 → 窗口 presenter 重新装图标 ----
        if window_p is not None:
            self.theme_changed.connect(window_p.apply_theme)

        # ---- 窗口菜单 / 快捷键「设置」→ 设置页 presenter ----
        if window_p is not None and settings is not None:
            window_p.settings_requested.connect(settings.open)

        # ---- 浮层切页 → 标题栏归谁 ----
        # 相册页 / 设置页共用标题栏的「主标题 + 副标题」：设置页打开时写的是
        # ``Settings`` / ``91 settings``，切走（含收起浮层）必须把相册那一套写回去。
        overlay = getattr(self._window, "overlay", None)
        if overlay is not None:
            overlay.currentChanged.connect(
                lambda _index: self._sync_page_chrome(album, settings))

        # ---- 详情页关闭 → 收起浮层 + 标签作用对象回到网格光标 ----
        if viewer is not None and window_p is not None:
            viewer.closed.connect(window_p.hide_detail)
            viewer.closed.connect(viewer.close)
        if viewer is not None:
            viewer.closed.connect(self._on_detail_closed)
        if source is not None:
            source.sources_changed.connect(self._on_sources_changed)

        logger.debug("presenter: wiring complete (%d children)",
                     len(self._children))

    # ------------------------------------------------------------------ #
    # 服务信号（外部改了配置 / 源 → 运行期立刻生效 / 视图追平）
    # ------------------------------------------------------------------ #
    def _bind_backend(self) -> None:
        """订阅两条跨 presenter 的服务信号（缺服务时静默降级）。

        **配置**（``ConfigSettingsService.settings_changed``）：界面里的写走
        :meth:`update_settings`（门面 → 运行期分发），而命令行 / IPC 的
        ``config.set`` 走 :class:`~albuswall.service.config_settings.
        ConfigSettingsService`。不订阅这条信号，就只有"下次启动"才生效：

        * ``ui.theme``  —— 样式表不换，图标也停在旧主题；
        * ``ui.language`` —— 界面语言不换；
        * ``log.level`` —— 日志级别不动（服务自己已经 apply 过一次，这里
          幂等地再来一次，保证"界面侧也认过这条变更"）。

        **导入源**（``SourceService.source_deleted`` /
        ``SourceTrashService.sources_changed``）：源是资产可见性的一段
        （``repositories/utils/visibility.active_asset_where``：源 ``is_deleted=1``
        即整源资产不可见），所以删 / 恢复 / 硬清一个源就是"一批资产消失或
        回来"。这条事实归源域发射、消费方是**所有展示资产的地方**（内容网格 /
        相册封面 / 标签栏），因此在这里统一扇出 —— 不这么做就会出现
        "删掉源之后缩略图网格里全是已经不该存在的图"。

        **源可用性**（``AvailabilityService.availability_changed``）：同一段
        可见性的**运行时**版本 —— 拔盘不改任何一行配置，但整源资产已经读不
        出来，服务层默认把它们从读路径过滤掉。界面因此必须在收到这条信号时
        重拉：否则网格里留着的还是拔盘前那批缩略图，看起来一切正常、点开却
        什么都没有（这正是加这条订阅要修的现象）。

        ``queued=True``：``sources_changed`` 的 ``purged`` 分支在 TaskService
        工作线程上发射（``SourceTrashService._purge_batch``），而槽里要动
        Qt 模型；配置写也可能来自 IPC 线程。
        """
        self.subscribe(
            self.service("config_settings_service"), "settings_changed",
            self._on_backend_settings_changed, queued=True)
        self.subscribe(
            self.service("source_service"), "source_deleted",
            self._on_backend_sources_changed, queued=True)
        self.subscribe(
            self.service("source_trash_service"), "sources_changed",
            self._on_backend_sources_changed, queued=True)
        self.subscribe(
            self.service("availability_service"), "availability_changed",
            self._on_backend_availability_changed, queued=True)

    def _on_backend_sources_changed(self, **kwargs: Any) -> None:
        """源没了 / 回来了 / 被硬清：旗下资产的可见性跟着变 → 视图扇出。

        不区分 ``kind``（``soft_delete`` / ``restore`` / ``purged``）：三种情况
        都会让「当前相册里有哪些资产」发生变化，而 :meth:`_on_assets_changed`
        做的正是这件事的完整扇出（网格重拉 → 相册封面 → 标签栏跟随光标）。
        源没动资产的时候（改标题之类）多刷一次，代价只是一次轻量查询。
        """
        logger.debug(
            "presenter: source changed (%s) -> refresh asset views",
            kwargs.get("kind") or "source_deleted")
        self._on_assets_changed(())

    def _on_backend_availability_changed(self, **kwargs: Any) -> None:
        """源上线 / 掉线：整源资产的可见性翻转 → 视图扇出。

        与 :meth:`_on_backend_sources_changed` 同样的扇出（网格重拉 → 相册
        封面 → 标签栏跟随），区别只在触发源：这条来自运行时事实（设备拔插），
        那条来自配置写（源的软删 / 恢复）。
        """
        source_ids = tuple(kwargs.get("source_ids") or ())
        logger.debug(
            "presenter: source availability changed (%s) -> refresh asset views",
            source_ids)
        self._on_assets_changed(())

    def _on_backend_settings_changed(self, **kwargs: Any) -> None:
        """别处改了配置：把「改完就该生效」的那几个键分发一遍。"""
        names = tuple(kwargs.get("names") or ())
        if not names:
            return
        logger.debug(
            "presenter: configuration changed elsewhere (%s) -> apply", names)
        self._apply_setting_changes(names)

    # ------------------------------------------------------------------ #
    # 接线槽
    # ------------------------------------------------------------------ #
    def _open_content_asset(self, viewer, mode: str) -> None:
        """内容页页面级入口：打开光标这格的详情，并进入 ``tags`` / ``album`` 形态。

        * ``tags`` —— 整理态 + 焦点直接落标签输入框（打开就能打标签）；
        * ``album`` —— 整理态 + 弹出相册选择浮层（数据由 viewer presenter 填）。
        """
        content = self._child_of(ContentPresenter)
        asset_uuid = content.current_asset_uuid if content is not None else None
        if not asset_uuid:
            logger.trace("flow: content.%s skipped (no current asset)", mode)
            return
        logger.trace(
            "flow: content.%s asset=%s -> detail organize + %s",
            mode, asset_uuid,
            "tag input" if mode == "tags" else "album picker")
        self._open_detail(str(asset_uuid))
        detail = getattr(self._window, "detail", None)
        if detail is None:
            return
        detail.set_state(DetailState.ORGANIZE)
        if mode == "tags":
            detail.focus_tag_input()
        else:
            detail.open_album_picker()

    def _open_detail(self, asset_uuid: str, *, preview: bool = False) -> None:
        """网格激活 / 外部请求 → 打开详情页。

        ``preview=True`` 是内容网格的空格「快速预览」：同一页、收起 HUD；
        预览里的空格（退出预览）/ 回车（升级成完整详情）由
        :class:`~albuswall.ui.window.detail.Detail` 自己的 ``eventFilter``
        处理，这里只负责进入。
        """
        viewer = self._child_of(ViewerPresenter)
        album = self._child_of(AlbumPresenter)
        window_p = self._child_of(WindowPresenter)
        if viewer is None or album is None or album.current_uuid is None:
            logger.trace(
                "flow: open detail skipped (viewer=%s album=%s uuid=%s)",
                viewer is not None, album is not None,
                album.current_uuid if album is not None else None)
            return
        logger.trace(
            "flow: open detail asset=%s album=%s preview=%s",
            asset_uuid, album.current_uuid, preview)
        # ``viewer.open`` 自己会广播 ``asset_changed``（打开 / 翻页同一条路），
        # 标签栏由那里的接线跟随，这里不再单独 set_current_asset。
        viewer.open(ViewerContext(
            album_uuid=album.current_uuid,
            current_asset_uuid=str(asset_uuid),
        ))
        if window_p is not None:
            window_p.show_detail()
        if preview:
            detail = getattr(self._window, "detail", None)
            if detail is not None:
                detail.set_preview_mode(True)

    def _sync_page_chrome(
            self,
            album: AlbumPresenter | None,
            settings: SettingsPresenter | None,
    ) -> None:
        """浮层切页后把标题栏交给当前页（见 ``_wire`` 里那条连接）。

        * 设置页在前台 → 设置页写自己的页名与概览；
        * 其它任何情况（相册 / 导入源 / 详情 / 空白页）→ 相册那一套写回去，
          别让标题栏停在 ``Settings`` 上。
        """
        settings_page = getattr(self._window, "settings_page", None)
        overlay = getattr(self._window, "overlay", None)
        if overlay is None:
            return
        try:
            current = overlay.currentWidget()
        except (AttributeError, RuntimeError):
            return
        if settings is not None and settings_page is not None and current is settings_page:
            settings.apply_chrome()
            return
        if album is not None:
            album.apply_chrome()

    def _on_album_changed(self, _album: Any) -> None:
        """相册切换后标签作用对象跟到新相册的第一个光标资产。"""
        self._sync_tagbar_to_grid()

    def _on_detail_closed(self) -> None:
        """详情页关闭：标签作用对象回到网格光标（可能为空）。"""
        self._sync_tagbar_to_grid()

    def _sync_tagbar_to_grid(self) -> None:
        """标签栏的"当前资产"跟到内容网格光标（两级都缺就静默跳过）。

        两个入口（换相册 / 关详情）的期望完全一致：标签栏永远作用于
        "网格光标上那一张"，所以只保留这一份实现。
        """
        tagbar = self._child_of(TagBarPresenter)
        content = self._child_of(ContentPresenter)
        if tagbar is not None and content is not None:
            tagbar.set_current_asset(content.current_asset_uuid)

    def _on_selection_changed(self, asset_uuid: str) -> None:
        tagbar = self._child_of(TagBarPresenter)
        if tagbar is not None:
            tagbar.set_current_asset(asset_uuid or None)

    def _on_assets_changed(self, asset_uuids: Any) -> None:
        """资产被写操作改过：内容网格 / 相册封面 / 标签都要重新对齐。"""
        content = self._child_of(ContentPresenter)
        album = self._child_of(AlbumPresenter)
        tagbar = self._child_of(TagBarPresenter)
        viewer = self._child_of(ViewerPresenter)
        if viewer is not None:
            # 详情页的导航条序列是缓存的（否则每翻一页都要拉整本相册）——
            # 资产被写过就作废，下一次翻页自己重查。
            viewer.invalidate_navigation()
        if content is not None:
            content.refresh()
        if album is not None:
            album.reload_covers()
        if tagbar is not None and content is not None:
            tagbar.set_current_asset(content.current_asset_uuid)
            tagbar.refresh()
        logger.debug("presenter: assets changed %s", asset_uuids)

    def _on_sources_changed(self) -> None:
        """导入源页自己广播的 ``sources_changed``（本地写成功）。

        真正的扇出在 :meth:`_on_backend_sources_changed`（订阅服务信号）：
        那条路径连"命令行 / IPC 改源"也覆盖，这里只留一条诊断日志，避免
        同一次写触发两遍完整刷新。
        """
        logger.debug("presenter: import sources changed")

    def _on_notice(self, message: str) -> None:
        """任何 presenter 的 ``error`` / ``notice`` → 窗口 toast。"""
        window_p = self._child_of(WindowPresenter)
        if window_p is not None:
            window_p.toast(str(message))
            return
        logger.warning("presenter error: %s", message)

    # ------------------------------------------------------------------ #
    # 语言
    # ------------------------------------------------------------------ #
    def _install_language_filter(self) -> None:
        window = self._window
        if window is None:
            return
        window.installEventFilter(self)

    def _remove_language_filter(self) -> None:
        window = self._window
        if window is None:
            return
        try:
            window.removeEventFilter(self)
        except (RuntimeError, TypeError):
            pass

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        """窗口收到 ``LanguageChange`` → 让每个 presenter 重算文案。"""
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslate()
        return super().eventFilter(watched, event)

    def retranslate(self) -> None:
        """逐个调用子 presenter 的 ``retranslate()``（单个失败不影响其它）。"""
        for child in self._children.values():
            try:
                child.retranslate()
            except Exception:  # noqa: BLE001 - 一个 presenter 的文案失败不该崩
                logger.exception(
                    "presenter: %r.retranslate failed", child.name)

    # ------------------------------------------------------------------ #
    # 主题
    # ------------------------------------------------------------------ #
    @property
    def theme(self) -> Theme | None:
        """当前生效的主题；``start()`` 之前为 ``None``。"""
        return self._theme

    @property
    def theme_name(self) -> str:
        """当前生效的主题名；还没套过主题时返回 ``""``。"""
        return self._theme.name if self._theme is not None else ""

    def apply_theme(self, name: str | None = None) -> Theme:
        """解析并应用主题，返回解析结果。

        Args:
            name: 主题名；``None`` → 按 ``[ui]`` 配置解析：``[ui] style_sheet``
                展开出的用户主题文件优先，其次随包 ``resources/themes/<name>/``
                （路径由配置器的 ``${...}`` 组合，见
                :mod:`albuswall.ui.presenter.theme`）。

        不写回配置：启动时套主题是「读」，不是「用户改」。要切换并记住，
        用 :meth:`set_theme`。
        """
        theme = resolve_theme(name)
        self._theme = theme
        self._apply_style_sheet(theme.style_sheet)
        logger.debug(
            "presenter: theme %r applied (source=%s, qss=%s)",
            theme.name, theme.source,
            theme.qss_path if theme.qss_path is not None else "-")
        self.theme_changed.emit(theme)
        return theme

    def set_theme(self, name: str) -> Theme:
        """切换主题并回写 ``[ui] theme``（配置器负责落盘）。

        只有**真正生效**的主题名才回写：请求了不存在的主题时
        :func:`resolve_theme` 会回退到 ``default``，此时保持用户配置原样，
        只记 WARNING —— 静默把用户的错别字改写成 ``default`` 会让人
        找不到自己写的那一行。
        """
        requested = str(name or "").strip()
        theme = self.apply_theme(requested or None)
        if requested and theme.name == requested and theme.source != "empty":
            self._persist_theme(theme.name)
        elif requested:
            logger.warning(
                "presenter: theme %r did not take effect (resolved to %r, "
                "source=%s); config left untouched",
                requested, theme.name, theme.source)
        return theme

    def reload_theme(self) -> Theme:
        """重新按配置解析主题（设置页改完 ``[ui]`` 后调用）。"""
        return self.apply_theme()

    def _apply_style_sheet(self, style_sheet: str) -> None:
        """把 QSS 套到应用（没有应用时退到窗口），都没有则只记录。"""
        target = self.app
        if target is not None:
            target.setStyleSheet(style_sheet)
            return
        if self._window is not None:
            self._window.setStyleSheet(style_sheet)
            return
        logger.debug(
            "presenter: no QApplication/window bound; theme not applied")

    def _persist_theme(self, name: str) -> None:
        """把主题名写进 ``[ui] theme``（走唯一的配置更新入口）。

        不再直接 ``ThemeConfig().theme = name``：那条路绕过了「先全量校验、
        后统一落盘」，也绕过了 ``MainPresenter.update_settings`` 的运行期
        分发。``apply=False`` 是因为调用方（:meth:`set_theme`）已经套过主题，
        再套一次只会重复发 ``theme_changed``。
        """
        try:
            self.update_settings({"ui.theme": name}, apply=False)
        except (ConfigError, AttributeError, ValueError) as exc:
            logger.warning(
                "presenter: cannot persist theme %r (%s: %s)",
                name, type(exc).__name__, exc)
            return
        logger.debug("presenter: theme %r persisted to [ui] theme", name)

    # ------------------------------------------------------------------ #
    # 配置：最终更新入口 + 界面状态
    # ------------------------------------------------------------------ #
    def update_settings(
            self,
            values: Any,
            *,
            defaults: Any = (),
            resets: Any = (),
            dry_run: bool = False,
            strict: bool = False,
            collect_errors: bool = False,
            flush: bool = True,
            apply: bool = True,
    ) -> dict[str, Any]:
        """**界面侧唯一的配置更新入口**：校验 → 写盘 → 运行期生效。

        三种写法一起走这一条路（设置页的右键菜单用的就是后两条）：

        * ``values`` —— 把一行**写成一个值**；
        * ``defaults`` —— **设置为默认**：文件里那一行删掉，回落成声明的默认值；
        * ``resets`` —— **重设**：把声明默认值的原文当成当前值写一遍。

        Args:
            values: ``{"<section>.<key>": 值}``（也接受 ``("section", "key")``
                元组 / ``"[section]key"`` 文本，规则见 :func:`save_values`）。
            defaults: 要"设置为默认"的键（写法同 ``values`` 的键）。
            resets: 要"重设成声明默认值"的键（写法同上）。
            dry_run: 只校验 + 预览，不写内存也不写盘。
            strict: 写盘失败立即抛 ``ConfigError``。
            collect_errors: 收集**全部**校验错误（不抛第一个）；设置页保存用。
            flush: ``False`` 时只写内存、不落盘（草稿模式）。
            apply: 是否让改动**立刻生效**（见 :meth:`_apply_setting_changes`）。
                退出前批量落盘这类场景传 ``False``。

        Returns:
            报告字典（``applied`` / ``written`` / ``pending`` / ``ok`` / …），
            与 ``setting.set`` 的返回值同形。设置页的「保存 / 草稿 / 预览」
            直接 ``return self.update_settings(changes, ...)`` 即可。

        Raises:
            ConfigError: 进程没有配置单例 / ``strict=True`` 且写盘失败。
            ValueError: 键未声明 / 值转不过去 / 叶子没有归属文件。
        """
        report = ui_settings.update_settings(
            values, defaults=defaults, resets=resets,
            dry_run=dry_run, strict=strict,
            collect_errors=collect_errors, flush=flush,
        )
        if apply and not report.get("dry_run") and not report.get(
                "validation_errors"):
            self._apply_setting_changes(report.get("applied") or ())
        return report

    def _apply_setting_changes(self, applied: Any) -> None:
        """把「已写入的配置键」分发给真正拥有运行期状态的地方。

        只处理**现在就能安全热切换**的三类：

        * ``ui.theme`` —— 重新解析并套样式表（图标由 ``theme_changed`` 带动）；
        * ``ui.language`` —— 交给容器里的 ``i18n``（缺这个依赖就跳过）；
        * ``log.level`` —— 重新应用日志级别覆盖。``conf.ini`` 就是这么向用户承诺的
          （「运行期改了立即生效」），而 ``setup_log`` 只在启动时调一次
          ``apply_log_level``：不在写完之后补这一次，那句承诺就永远不成立。

        ``[window]`` 段不在这里处理：它是**下次启动**才生效的状态，热改一个
        几何没有意义。别的新键（``[thumbnail]`` 之类）属于服务层，由各自的
        服务自己重读配置。

        键的拼写先归一：``update_settings`` 的报告用的是给人看的 ``[ui]theme``
        （见 ``ui/window/settings._node_text``），而这张表按点号名（``ui.theme``，
        与 ``config.*`` 命令同一套）判断 —— 不归一就一个键都命中不了。
        """
        keys = {_setting_name(key) for key in applied}
        if "ui.theme" in keys:
            theme = self._configured_theme_name()
            # 镜像行先跟上：主配置的 ``[path] icons`` 靠它展开 ``${ui:theme}``，
            # 而图标目录随主题走 —— 晚一步就会用旧主题的图标目录。
            _mirror_ui_theme(self.container, theme)
            if theme and theme != self.theme_name:
                self.apply_theme(theme)
        if "ui.language" in keys:
            self._apply_language()
        if "log.level" in keys:
            self._apply_log_level()
        if keys & set(PLACEHOLDER_SETTINGS):
            # 占位的**外观**（图标 + 文案模板）改了：立刻推给网格委托与详情页。
            # 判定（能不能预览）不在这里 —— 那是资产类型服务的结论。
            self._apply_placeholder_style()

    def _apply_placeholder_style(self) -> None:
        """把 ``[ui]`` 的占位外观重新推给子 presenter（缺子节点就跳过）。

        只影响"没有预览时的占位长什么样"：图标（``unsupported_media_icon``，
        走主题图标链）与文案模板（``unsupported_media_text``）。
        """
        content = self._child_of(ContentPresenter)
        reload_style = getattr(content, "reload_placeholder_style", None)
        if callable(reload_style):
            try:
                reload_style()
            except Exception:  # noqa: BLE001 - 换外观失败不该掀掉这次保存
                logger.exception(
                    "presenter: cannot refresh the grid placeholder style")
        viewer = self._child_of(ViewerPresenter)
        apply_style = getattr(viewer, "_apply_placeholder_style", None)
        if callable(apply_style):
            try:
                apply_style()
            except Exception:  # noqa: BLE001
                logger.exception(
                    "presenter: cannot refresh the detail placeholder style")

    def _apply_log_level(self) -> None:
        """让 ``[log] level`` 的当前值立刻生效（缺配置门面时静默跳过）。

        ``apply_log_level`` 省略 ``namespace`` 时会用**声明时**绑定的那个命名空间
        （``DefaultNamespace`` 这个常量），而不是本次运行装配出来的实例 —— 所以这里
        把容器里的门面带过去，与 ``setup_log`` 读的是同一个。
        """
        from albuswall.configue.bootstrap import CONFIGUE_KEY
        from albuswall.log.bootstrap import apply_log_level

        try:
            apply_log_level(namespace=self.container.get(CONFIGUE_KEY))
        except Exception as exc:  # noqa: BLE001 - 改级别失败不该掀掉这次保存
            logger.warning("presenter: cannot apply [log] level (%s)", exc)

    @staticmethod
    def _configured_theme_name() -> str:
        """``[ui] theme`` 的当前值（读不到 → 空串）。"""
        try:
            return str(ThemeConfig().theme or "").strip()
        except (ConfigError, AttributeError, KeyError) as exc:
            logger.debug("presenter: cannot read [ui] theme (%s)", exc)
            return ""

    def _apply_language(self) -> None:
        """让 i18n 切到 ``[ui] language``（没有 i18n 依赖时静默跳过）。

        ``configured_language`` 住在 :mod:`albuswall.ui.bootstrap`，而那个模块
        在 import 期就 import 了本类 —— 所以只能**函数内** import（此时它早已
        加载完毕，不会再触发循环）。
        """
        i18n = self.service("i18n")
        set_language = getattr(i18n, "set_language", None)
        if not callable(set_language):
            return
        try:
            from albuswall.ui.bootstrap import configured_language

            language = configured_language()
        except Exception:  # noqa: BLE001 - 读配置失败就不切
            logger.exception("presenter: cannot resolve [ui] language")
            return
        if not language:
            return
        try:
            set_language(language)
        except Exception:  # noqa: BLE001 - 语言切换失败不该影响其它键
            logger.exception("presenter: cannot apply language %r", language)

    def persist_ui_state(self) -> dict[str, Any]:
        """汇总各子 presenter 的 :meth:`Presenter.ui_state` 并一次提交。

        退出路径与「设置页立刻记住」共用这一个入口：

        * 每个子 presenter 只负责自己那几条（窗口几何在 ``window``、
          上次相册在 ``album``、网格列数在 ``content``）；
        * 汇总后**一次**提交 —— 一次校验、一次落盘，不会每个 presenter
          各写一遍文件；
        * 单个 presenter 抛异常只记日志：退出路径不允许崩。
        """
        merged: dict[str, Any] = {}
        for child in self._children.values():
            getter = getattr(child, "ui_state", None)
            if not callable(getter):
                continue
            try:
                state = getter() or {}
            except Exception:  # noqa: BLE001 - 一个 presenter 坏了不影响其它
                logger.exception(
                    "presenter: %r.ui_state() failed", child.name)
                continue
            if not isinstance(state, dict):
                # 契约是 ``dict[str, object]``；别的形状直接跳过（不猜语义）
                logger.warning(
                    "presenter: %r.ui_state() is not a dict; ignored",
                    child.name)
                continue
            for key, value in state.items():
                merged[str(key)] = value

        if not merged:
            return {}
        try:
            report = self.update_settings(merged, apply=False)
        except (ConfigError, AttributeError, KeyError, TypeError, ValueError) as exc:
            logger.warning(
                "presenter: cannot persist UI state (%s: %s)",
                type(exc).__name__, exc)
            return {}
        logger.debug(
            "presenter: UI state persisted (%d fields, applied=%s)",
            len(merged), report.get("applied"))
        return report


def _mirror_ui_theme(container: object, theme: str) -> None:
    """把 ``[ui] theme`` 的当前值同步进主配置的镜像行（只为插值，不落盘）。

    放在模块级而不是方法上：``_apply_setting_changes`` 在单测里是拿一个
    ``SimpleNamespace`` 冒充 presenter 调的（见 ``tests/test_ui/test_log_config``），
    方法一旦被抽出来，那些 stub 就不必跟着长一条不再是"分发"的方法。

    配置读不到（没有门面 / 单测环境）时静默跳过：镜像只影响 ``${ui:theme}``
    的展开，缺了它主题仍然照常套。
    """
    try:
        from albuswall.ui.bootstrap import default_config_namespace
        from albuswall.ui.presenter.theme import mirror_ui_theme

        mirror_ui_theme(default_config_namespace(container), theme=theme)
    except Exception as exc:  # noqa: BLE001 - 镜像失败不影响这次保存
        logger.debug("presenter: cannot mirror [ui] theme (%s)", exc)
