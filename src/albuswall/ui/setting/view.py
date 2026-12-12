#
"""设置页的被动视图：一个列出**全部配置项**的表单表格 + 搜索跳转。

版面（自上而下）::

    ┌──────────────────────────────────────────────┐
    │ Settings   12 sections · 73 settings      ⟳  │  页头（标题 / 计数 / 重载）
    ├──────────────────────────────────────────────┤
    │ 🔍 Search settings…                          │  搜索框（过滤 + 跳转）
    ├──────────────────────────────────────────────┤
    │ Interface                                    │  段标题（分组行，不可选）
    │   ui.theme            │ default              │  名字槽 + 值（栅格委托）
    │ …                                            │
    ├──────────────────────────────────────────────┤
    │ 73 settings       Type to filter · Enter …   │  页脚（状态 / 提示）
    └──────────────────────────────────────────────┘

绘制交给了 :class:`~albuswall.ui.widgets.delegate.dual_render_delegate.GridTable`：
每行按 :data:`~albuswall.ui.setting.model.LayoutRole` 里的 ``GridSpec`` 摆子部件，
点中值 → 换成真编辑器，提交走 :meth:`~albuswall.ui.setting.model.SettingListModel.setData`
→ :attr:`SettingView.value_edited`（写回是 presenter 的事，见该信号的文档）。

右键某一条设置 → :attr:`SettingView.context_menu_requested`（带着那条设置；空白处
右键带 ``None``）。菜单本身由 presenter 建（文案与动作都在那边），和素材网格的
右键菜单同一条约定：视图只把"用户点了哪一条"说出去。

视图仍然**不认识配置器**：它只吃 ``SettingEntry`` 列表、只发意图信号。

单条设置的"特殊行"
==================

有些设置项需要值以外的东西（最右边一个真按钮、整格换成自己造的控件）。
那条路走 :mod:`.overrides`：一张 ``点号名 → RowOverride`` 的表由**认识业务的那
一侧**注入（:meth:`SettingView.set_row_overrides`），本视图只负责：

* 命中的行按例外给的版位画（版位里的 ``KIND_SLOT`` 是留给真控件的空地，
  委托不画它）；
* 按 ``slot_factory`` 造控件，用**委托算出来的同一个矩形**把它摆成视口的真子
  控件（见 :meth:`SettingView.set_row_overrides` 下面的那几条约定）；
* 每次模型重建（搜索 / 折叠 / 写回后重读）按**设置名**把控件重新摆到新行号上，
  行被筛掉时先摘下来 —— 控件实例因此不会在刷新中丢失。

默认没有这张表：所有行都照"类型 → 组件"的判断走。

搜索的两步语义
==============

1. **输入即过滤**：每次按键重算可见行，并把第一个命中行选中 + 滚到中间
   ——焦点留在输入框，边打边看；
2. **回车 = 跳过去**：把键盘焦点交给表格并停在第一个命中行（``↓`` 再往下走）。

``Esc`` 分两层：输入框里清空搜索词（已是空则交给外层关闭页面）；
表格里退回输入框。

样式
====

表格自带一份样式表（:data:`~albuswall.ui.setting.grid_style.GRID_QSS`）：委托铺
底用的是行调色板，而离屏渲染组件收不到视图 QSS —— 这两件事都由
``GridTable.setStyleSheet`` 转发同一份字符串解决。
"""

from __future__ import annotations

import weakref
from collections.abc import Callable, Sequence

from PySide6.QtCore import QModelIndex, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHeaderView,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from ..i18n import Retranslatable
from ..i18n_keys import translate as translate_key
from . import _paint_trace
from ..widgets.delegate import KIND_SLOT, DualRenderDelegate, GridTable
from .entries import SettingEntry, section_title
from .fields import install as install_components
from .grid_style import GRID_QSS, row_palette
from .model import SettingListModel
from .overrides import RowOverrides
from .render_mode import current_mode, install_grab_painter
from .rows import SettingForm

__all__ = ["SettingView"]


class _SearchEdit(QLineEdit):
    """搜索框：``Esc`` 单独发信号（清空 / 退出由视图决定）。"""

    escape_pressed = Signal()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 命名
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.escape_pressed.emit()
            return
        super().keyPressEvent(event)


class _SettingGrid(GridTable):
    """表单表格：``Esc`` 退回搜索框，且**不**默认选中第 0 行。

    ``GridTable`` 的默认选中是为演示（第 0 行就是数据行）设的；这里的第 0 行
    可能是段标题（``NoItemFlags``），让它当选只会让"当前行"落在一个点不动的
    分组上。焦点落点由 :meth:`SettingView._sync_selection` 决定。
    """

    escape_pressed = Signal()

    def setModel(self, model) -> None:  # noqa: N802 - Qt 命名
        QTableView.setModel(self, model)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 命名
        # 编辑器开着时按键落在编辑器上，走不到这里 —— 所以 ``Esc`` 恒可用。
        if event.key() == Qt.Key.Key_Escape:
            event.accept()
            self.escape_pressed.emit()
            return
        super().keyPressEvent(event)


class SettingView(Retranslatable, QWidget):
    """设置页的整页被动视图（表单 + 搜索跳转）。"""

    #: 用户点页头的 ⟳：请求 presenter 重新读一遍配置。
    reload_requested = Signal()
    #: 某个设置项被改成了新值：``(点号名, 新值)``。
    #:
    #: 视图只发意图；写回（校验 → 落盘 → 运行期生效）在
    #: :class:`~albuswall.ui.presenter.settings_presenter.SettingsPresenter`。
    value_edited = Signal(str, object)
    #: 一行被右键：带上那一行的 :class:`~albuswall.ui.setting.entries.SettingEntry`。
    #:
    #: 点在空白处（没有行）时带 ``None`` —— 菜单由 presenter 决定要不要弹。
    context_menu_requested = Signal(object)
    #: 页头概览（``11 sections · 91 settings``）变了：标题栏拿它当副标题。
    #:
    #: 页名与计数**不画在页面里**：四个浮层页的"页名"都在标题栏（相册页由
    #: ``AlbumPresenter._apply_chrome`` 写，详情页干脆没有页名）。设置页照同一条
    #: 约定走，视图只把算好的文字说出去，写标题栏是 presenter 的事。
    summary_changed = Signal(str)
    #: 请求撤销 / 重做上一次改动（页面层 ``settings.undo`` / ``settings.redo``
    #: 两个动作转来这里，见 ``SettingsPage.request_undo``）。
    #:
    #: 视图**不认识历史**：这一步能不能撤、要重放什么，全在 presenter 手里的
    #: ``SettingHistory``（视图只把"用户按了 U"说出去）。
    undo_requested = Signal()
    redo_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SettingSetting")
        # 样式表给这一页的「浮岛卡片」底（主题 main_window.qss §1.13）。裸
        # QWidget **不画**样式表背景 —— 没有这个属性，`#SettingSetting` 的
        # background / border-radius 全都不落地（v2 那条浅色渐变就是这么失效的）。
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self._summary_text = ""
        #: 单条设置的例外（默认空表 = 全部照类型判断；由 :meth:`set_row_overrides` 注入）。
        self._row_overrides = RowOverrides()
        #: 例外行里那些**视图自己造的**真控件：``点号名 -> 控件``。
        #: 按名字缓存，模型重建（行号全变）时只是换个位置，不重造。
        self._row_widgets: dict[str, QWidget] = {}
        self.model = SettingListModel(
            title_resolver=self._title_resolver(),
            form=SettingForm(overrides=self._row_overrides),
            parent=self)

        self._build_ui()
        self._connect()
        self.retranslate_ui()

        # 排错用：``ALBUSWALL_TRACE_SETTINGS_PAINT=1`` 时把绘制流程打进日志 +
        # 打开看门狗（墨量骤降时自动把现场存下来，见 ``_paint_trace``）。
        if _paint_trace.enabled():
            _paint_trace.install()
            self.watchdog = _paint_trace.PaintWatchdog(self, parent=self)

    # ------------------------------------------------------------------ #
    # 版面
    # ------------------------------------------------------------------ #
    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        # 卡片自己的内边距：页面框（OverlayPage.body）已经给了 9px，这里再来 9px，
        # 合计 18px —— 与改版前的观感一致，但"框"那 9px 由四页共用。
        outer.setContentsMargins(9, 9, 9, 9)
        outer.setSpacing(8)

        # ---- 搜索行：搜索框 + 重读（页名与计数在标题栏，见 SettingView.summary_text）----
        search_row = QHBoxLayout()
        search_row.setContentsMargins(0, 0, 0, 0)
        search_row.setSpacing(8)

        self.search_edit = _SearchEdit(self)
        self.search_edit.setObjectName("SettingSearch")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.reload_button = QPushButton("\u27f3", self)
        self.reload_button.setObjectName("SettingReloadButton")
        self.reload_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self.reload_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.reload_button)
        outer.addLayout(search_row)

        # ---- 表单表格 ----
        self.list_view = _SettingGrid(self)
        self.list_view.setObjectName("SettingGrid")
        self.list_view.setModel(self.model)
        self.list_view.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection)
        # 列宽恒等视口宽：栅格按 option.rect.width()/12 算，列比视口宽一点就会把
        # 右边的子部件画到可视区外（"超出渲染范围被裁切"）。
        self.list_view.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.list_view.horizontalHeader().setStretchLastSection(True)
        self.list_view.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeMode.Stretch)
        self.list_view.setFrameShape(QTableView.Shape.NoFrame)
        self.list_view.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 同 minimal：去掉 ``AnyKeyPressed``，免得随手按键开出一个编辑器盖住行内容。
        self.list_view.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked)
        # 行的三色 + 两种字色走调色板（委托从 option.palette 取），其余形态走
        # 样式表；两者都必须显式给 —— 主题里那套默认值会把悬停行涂成不透明白。
        self.list_view.setPalette(row_palette(self.list_view.palette()))
        # 本页自己的两种控件（可禁用数值格 / 两态勾选框）在这里登记：样式表与
        # grab 绘制都是"遍历组件表"，所以必须排在下面两步之前。
        # 右键菜单：位置 → 行是视图的事（它有模型），菜单内容与动作是 presenter 的。
        self.list_view.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        install_components(self.list_view.render_delegate.components)
        self.list_view.setStyleSheet(GRID_QSS)
        if current_mode() == "grab":
            # 现场验证过的默认：render() 在部分 Qt 上不落笔，grab() 正常
            install_grab_painter(self.list_view.render_delegate)
        outer.addWidget(self.list_view, 1)

        # ---- 底部状态行：命中计数 + 可用键（与详情页的 vim statusline 同一语言）----
        footer = QHBoxLayout()
        footer.setContentsMargins(0, 0, 0, 0)
        footer.setSpacing(10)
        self.status_label = QLabel(self)
        self.status_label.setObjectName("SettingFooterStatus")
        self.hint_label = QLabel(self)
        self.hint_label.setObjectName("SettingFooterHint")
        footer.addWidget(self.status_label)
        footer.addStretch(1)
        footer.addWidget(self.hint_label)
        outer.addLayout(footer)

    def _connect(self) -> None:
        self.reload_button.clicked.connect(self.reload_requested.emit)
        self.search_edit.textChanged.connect(self._on_query_changed)
        self.search_edit.returnPressed.connect(self.jump_to_first_match)
        self.search_edit.escape_pressed.connect(self._on_search_escape)
        self.list_view.escape_pressed.connect(self.search_edit.setFocus)
        self.list_view.customContextMenuRequested.connect(self._on_context_menu)
        # 段标题不可选（``NoItemFlags``），所以折叠只能靠点：单击标题 = 收/展。
        self.list_view.clicked.connect(self._on_row_clicked)
        # 委托的提交 → 模型 → 视图信号（presenter 接最后一棒）。
        self.model.value_edited.connect(self.value_edited.emit)
        # 每次重建（搜索 / 折叠 / 写回后重读）行号都会变，例外行里的真控件要跟着走。
        self.model.modelReset.connect(self._refresh_row_widgets)

    def _on_row_clicked(self, index) -> None:
        """点段标题 → 收起 / 展开这一段（点设置项照旧是选中 / 编辑）。"""
        header = self.model.header_at(index.row()) if index.isValid() else None
        if header is None:
            return
        viewport = self._capture_viewport()
        self.model.toggle_collapsed(header.section, header.file)
        self._restore_viewport(viewport, self.current_entry())
        self._update_labels()

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        """关页时把"特殊行"里的真控件一起收掉。

        它们是本视图按 ``slot_factory`` **造的**（不是借的），所以由本视图负责
        删：先摘下来再 ``deleteLater()``，免得留下指向已删 C++ 对象的 Python 壳子。
        """
        grid = self.list_view
        grid.clear_slot_widgets()
        for widget in self._row_widgets.values():
            widget.deleteLater()
        self._row_widgets.clear()
        super().closeEvent(event)

    # ------------------------------------------------------------------ #
    # 数据入口（presenter 调的）
    # ------------------------------------------------------------------ #
    def set_entries(self, entries: Sequence[SettingEntry]) -> None:
        """整表替换：重建模型并把计数 / 状态刷新一遍。

        ⚠️ 一次写回之后 presenter 会**立刻重读整表**（勾选框点一下、或者关掉
        文本框提交），于是这个方法在一次交互里会被调用一遍：``set_entries`` →
        ``beginResetModel`` → 模型复位。复位会把**滚动位置和选中行一起清掉**
        （界面表现就是"改了一格，页面自己弹回顶部"）。所以换表之前先把「用户
        看到哪儿 / 选中的是哪一条」记下来，换完再放回去 —— 见
        :meth:`_capture_viewport` / :meth:`_restore_viewport`。
        """
        viewport = self._capture_viewport()
        current = self.current_entry()
        self.model.set_entries(list(entries))
        self._restore_viewport(viewport, current)
        self._update_labels()

    @property
    def entries(self) -> tuple[SettingEntry, ...]:
        """全部配置项（未过滤）。"""
        return self.model.entries

    # ------------------------------------------------------------------ #
    # 单条设置的"特殊行"（见模块文档与 overrides 模块）
    # ------------------------------------------------------------------ #
    def set_row_overrides(self, overrides: RowOverrides | None = None) -> None:
        """换一张"例外表"（``None`` = 空表，回到一切照类型判断）。

        表由**认识业务的那一侧**给（本项目是
        :mod:`albuswall.ui.presenter.settings_rows`）：本视图不认识主题、也不
        认识 presenter，它只照着表干活。换表会重建可见行，于是 :

        * 命中的行按例外的版位画（值槽宽 / 空地 / 要不要注解）；
        * 有 ``slot_factory`` 的行，视图造一个真控件摆进那块空地 —— 它是
          ``viewport()`` 的**真子控件**：自己的事件、自己的样式，点它不会选中
          行、也不会开编辑器（委托不知道它存在）。矩形用的是委托的
          ``spec_rect``，所以和同一行的其它子部件严丝合缝；
        * 控件归**本视图**（它按工厂造的）：``close()`` 时跟着页面一起删；
          行被搜索词筛掉 / 折叠掉时只是先摘下来（``setParent(None)``），
          实例留着，重新出现时原地复用（菜单展开、按下动画这些状态不会丢）；
          反过来，换了表 / 撤了工厂 / 那条设置没了 —— 控件立刻删掉（没人会再用）。
        """
        table = overrides if overrides is not None else RowOverrides()
        self._row_overrides = table
        self.model.set_form(SettingForm(overrides=table))
        self._refresh_row_widgets()

    def row_action_widget(self, name: str) -> QWidget | None:
        """``name`` 那一行例外里的真控件（没造过 → ``None``）。诊断 / 用例用。"""
        return self._row_widgets.get(name)

    def _slot_spec(self, row: int):
        """第 ``row`` 行版位里那块空地（``KIND_SLOT``）；没有 → ``None``。"""
        form = self.model.form_of(row)
        if form is None:
            return None
        return next(
            (spec for spec in form.layout if spec.kind == KIND_SLOT), None)

    def _refresh_row_widgets(self) -> None:
        """按当前可见行重摆例外行里的真控件（模型每重建一次就调一次）。

        顺序有讲究：先让行号 → 几何落地（``executeDelayedItemsLayout``），再把
        旧的**全部**收回（模型复位之后旧的持久索引已经作废，留着只会指到错的
        行），最后按新的行号逐行摆回去。控件实例来自 :attr:`_row_widgets`，
        所以这中间不重造控件。
        """
        # 表空了但手上还留着控件（刚撤掉例外 / 上次摆了没人要）→ 得走一遍清理
        if not self._row_overrides and not self._row_widgets:
            return
        grid = self.list_view
        grid.executeDelayedItemsLayout()
        grid.clear_slot_widgets()

        placed: set[str] = set()
        for row in range(self.model.rowCount()):
            entry = self.model.entry_at(row)
            if entry is None:
                continue
            override = self._row_overrides.for_entry(entry)
            if override is None or override.slot_factory is None:
                continue
            spec = self._slot_spec(row)
            if spec is None:                 # 版位里没留空地：工厂无处安放
                continue
            widget = self._row_widgets.get(entry.name)
            if widget is None:
                widget = override.slot_factory(entry)
                self._row_widgets[entry.name] = widget
            placed.add(entry.name)
            grid.set_slot_widget(self.model.index(row, 0), spec, widget)

        # 不再需要的那几个：控件是**视图造的**，由视图删。
        #
        # "还需要"= 这个名字**现在仍然**有例外、仍然有工厂、而且那条设置还在
        # （只是被搜索词筛掉了也算需要 —— 筛回来还要用同一个实例）。
        # 三个条件任一不成立就删：换了表 / 撤了工厂 / 设置项没了。
        alive = {entry.name for entry in self.model.entries}
        for name in list(self._row_widgets):
            if name in placed:
                continue
            override = self._row_overrides.for_name(name)
            still_wanted = (
                name in alive
                and override is not None
                and override.slot_factory is not None
            )
            if not still_wanted:
                self._row_widgets.pop(name).deleteLater()

    @property
    def delegate(self) -> DualRenderDelegate:
        """表单的绘制委托（调试用：``show_grid`` / ``edit_spec``）。"""
        return self.list_view.render_delegate

    def current_entry(self) -> SettingEntry | None:
        """列表里当前选中的设置项；没有选中 → ``None``。"""
        index = self.list_view.currentIndex()
        if not index.isValid():
            return None
        return self.model.entry_at(index.row())

    # ------------------------------------------------------------------ #
    # 搜索 / 跳转
    # ------------------------------------------------------------------ #
    @property
    def search_text(self) -> str:
        """当前搜索词。"""
        return self.search_edit.text()

    def set_search_text(self, text: str) -> None:
        """设置搜索词（与用户输入走同一条路径）。"""
        self.search_edit.setText(text)

    def jump_to_first_match(self) -> bool:
        """把焦点交给表格并停在第一个命中行；没有命中 → ``False``。"""
        row = self.model.first_entry_row()
        if row < 0:
            return False
        index = self.model.index(row, 0)
        self.list_view.setCurrentIndex(index)
        self.list_view.scrollTo(
            index, QAbstractItemView.ScrollHint.PositionAtCenter)
        self.list_view.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    # ------------------------------------------------------------------ #
    # 右键
    # ------------------------------------------------------------------ #
    def _on_context_menu(self, pos) -> None:
        """右键：先让那一行成为当前行（动作作用在看得见的那一条上），再发意图。

        空白处不算选错行：不带行发出去，presenter 那边不会弹菜单，也不会去动
        当前行 —— 右键一块空白不该顺手删掉任何东西。
        """
        index = self.list_view.indexAt(pos)
        entry = self.model.entry_at(index.row()) if index.isValid() else None
        if entry is not None:
            self.list_view.setCurrentIndex(index)
        self.context_menu_requested.emit(entry)

    def _on_query_changed(self, text: str) -> None:
        """输入即过滤：重算可见行，并让第一个命中行"看起来被跳到了"。"""
        self.model.set_query(text)
        self._sync_selection()
        self._update_labels()

    # -- 整表重建前后的观感保持 ------------------------------------------
    def _capture_viewport(self) -> tuple[object, int] | None:
        """换表之前：视口最上面那一行的身份 + 它现在挂在视口里的 y 坐标。

        **按行锚定，而不是记滚动条的数值**：设置的顺序由名字决定，一次写回
        不会改变行序，但记行号 / 记像素都能被"行数变了"打翻；记「这一行是谁 +
        它原来在视口的哪个高度」则在行序稳定时给出像素级一致的结果。
        """
        grid = self.list_view
        row = grid.rowAt(0)
        if row < 0:
            return None
        key = self.model.row_key(row)
        if key is None:
            return None
        return key, grid.rowViewportPosition(row)

    def _restore_viewport(
            self,
            viewport: tuple[object, int] | None,
            current: SettingEntry | None,
    ) -> None:
        """换表之后：选中行按名字找回、视口滚回换表前的那个位置。

        找不到原来那条（被别处删掉了 / 被搜索词筛掉了）就退回老规矩：
        选中第一个命中行。
        """
        grid = self.list_view
        row = self.model.row_of(current.name) if current is not None else -1
        if row >= 0:
            grid.setCurrentIndex(self.model.index(row, 0))
            grid.selectRow(row)
        else:
            self._sync_selection()

        if viewport is None:
            return
        key, offset = viewport
        row = self.model.row_of_key(key)
        if row < 0:
            return
        # 复位后的重排是**延迟**的（Qt 留到下一次事件循环），现在量出来的是旧
        # 几何 —— 先让它落地，否则算出来的差值是假的。
        grid.executeDelayedItemsLayout()
        delta = grid.rowViewportPosition(row) - offset
        if delta:
            bar = grid.verticalScrollBar()
            bar.setValue(bar.value() - delta)

    def _sync_selection(self) -> None:
        """选中第一个命中行（只是视觉指示；焦点仍留在输入框）。"""
        row = self.model.first_entry_row()
        if row < 0:
            self.list_view.clearSelection()
            self.list_view.setCurrentIndex(QModelIndex())
            return
        index = self.model.index(row, 0)
        self.list_view.setCurrentIndex(index)
        self.list_view.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)

    def _on_search_escape(self) -> None:
        """输入框里按 Esc：先清空搜索词，已经空了就把焦点交给表格。"""
        if self.search_edit.text():
            self.search_edit.clear()
            return
        if self.model.first_entry_row() >= 0:
            self.list_view.setFocus(Qt.FocusReason.OtherFocusReason)

    # ------------------------------------------------------------------ #
    # 焦点（页面进入时的落点）
    # ------------------------------------------------------------------ #
    def focus_first(self) -> bool:
        """焦点落点：有配置项时落在搜索框（"边打边筛"是主要用法）。"""
        if self.model.total_count <= 0:
            return False
        self.search_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        self.search_edit.selectAll()
        return True

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def _title_resolver(self) -> Callable[[str], str]:
        """段名 → 分组标题的解析器，两级译文都在这里。

        段标题是**数据表**里的字符串（``SECTION_TITLES``），``lupdate`` 抓不到
        ``tr(变量)``，所以 ``.qm`` 里没有它们 —— 第一级先问纯 key 的补充表
        （``resources/i18n/keys.ini`` 的 ``section.<段>``，见
        :mod:`albuswall.ui.i18n_keys`），第二级才是 ``tr(英文源文)``：将来有人把
        这些字面量写进 ``.ts``，照样生效。

        **只拿视图的弱引用**：模型把这个解析器攥在手里，模型又是视图的子对象 ——
        直接把 ``self.tr``（绑定方法）塞过去，就凑成「视图 → 模型 → 视图」的引用环。
        环里的 Qt 对象只能等循环 GC 回收，而回收顺序不确定：模型 / 委托的 C++ 对象
        可能先被父控件带走、Python 壳子后被 GC —— 实测表现为解释器收尾时的
        segment fault。弱引用让视图正常被引用计数回收，环就不存在了。
        """
        view_ref = weakref.ref(self)

        def resolve(section: str) -> str:
            source = section_title(section)
            translated = translate_key(f"section.{section}", "")
            if translated:
                return translated
            view = view_ref()
            # 视图已经没了（回收中途被问一次）就退回英文源文，不要炸。
            return view.tr(source) if view is not None else source

        return resolve

    def retranslate_ui(self) -> None:
        """重新应用文案；段标题也跟着换语言（重建可见行）。"""
        self.search_edit.setPlaceholderText(self.tr("Search settings…"))
        self.reload_button.setToolTip(self.tr("Read the settings again"))
        self.hint_label.setText(
            self.tr("Type to filter · Enter jumps to the first match"))
        # 段标题是模型在建行时解析的：重跑一次同一查询让它们换语言。
        self.model.set_query(self.model.query)
        self._sync_selection()
        self._update_labels()

    def _update_labels(self) -> None:
        """页头概览 + 页脚状态（两者都由模型算）。

        * **概览**（段数 · 条数）走 :attr:`summary_changed`，由 presenter 写进
          标题栏的副标题；
        * **状态**留在这页的状态行里：它是随搜索实时变的，标题栏离眼睛太远。
        """
        total = self.model.total_count
        shown = self.model.match_count
        summary = self.tr("{sections} sections · {settings} settings").format(
            sections=self.model.section_count, settings=shown)
        if summary != self._summary_text:
            self._summary_text = summary
            self.summary_changed.emit(summary)

        if total <= 0:
            self.status_label.setText(self.tr("No settings to show"))
        elif shown == total:
            self.status_label.setText(
                self.tr("{count} settings").format(count=total))
        elif shown == 0:
            self.status_label.setText(self.tr("No match"))
        else:
            self.status_label.setText(
                self.tr("{shown}/{total} matched").format(shown=shown, total=total))
        self.status_label.setProperty("level", "" if shown or not total else "warning")
        self.status_label.style().unpolish(self.status_label)
        self.status_label.style().polish(self.status_label)

    @property
    def summary_text(self) -> str:
        """当前页头概览（``11 sections · 91 settings``）；presenter 拿它写标题栏。"""
        return self._summary_text
