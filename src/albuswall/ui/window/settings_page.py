#
"""设置页容器：浮层里的一块「模糊背景 + 全宽关闭条 + 被动视图」。

它只负责**视图**的事：

1. 套与相册页 / 导入源页一致的框（:class:`~albuswall.ui.window.overlay_page.
   OverlayPage`：磨砂背景 + 全宽关闭条 + 9px 内容区）；
2. 把设置视图装进来（:class:`~albuswall.ui.setting.view.SettingView`），并把
   「进入页面时焦点落在哪」收口成 :meth:`focus_initial`；
3. 维护**本页自己的两种模式**（``normal`` / ``edit``）：模式只影响这一页的
   焦点范围与操作入口，窗口不读它。

页名与计数**不在这页**：跟相册页一样由标题栏承载（``SettingsPresenter.
apply_chrome`` 写 ``TitleBar``），所以这里没有页头。

数据全部在 presenter（``SettingsPresenter``）里：本模块不 import 配置器、
不认识 ``SettingEntry`` 从哪来。
"""

from __future__ import annotations

from enum import StrEnum

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QApplication, QWidget

from albuswall.log import getLogger

from ..keymap.navigation import NavContext, action, context, table
from ..state import StateMachine
from ..utils import set_widget_state

# 正式版（带搜索框 / 段标题 / 写回）：
from ..setting import SettingView
# 排错用最简版（原装 GridTable + QStandardItemModel + DEMO_QSS）：
# from ..setting.minimal import MinimalSettingView as SettingView
from .overlay_page import OverlayPage

__all__ = ["SettingMode", "SettingsPage"]

#: 设置页日志：模式迁移与 dump 都走这里（``[log] level = TRACE`` 可看）。
logger = getLogger(__name__)


class SettingMode(StrEnum):
    """设置页的两种模式。

    成员的值就是写进动态属性 / QSS 选择器里的字符串（``#SettingsPage
    [state="edit"]``），所以**不要改值**。

    * ``normal`` —— 行导航：``j/k`` 移动当前行、``/`` 聚焦搜索、``Esc`` 关页；
    * ``edit`` —— 焦点在某一行编辑器上：``Tab`` 在编辑器之间移动、``Esc``
      取消本次编辑、``Enter`` 提交。
    """

    NORMAL = "normal"
    EDIT = "edit"

    @classmethod
    def coerce(cls, value: "SettingMode | str") -> "SettingMode":
        """接受成员或字符串（大小写不敏感）；认不出时回退 ``NORMAL``。"""
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError:
            return cls.NORMAL


class SettingsPage(OverlayPage):
    """``overlay`` 里的设置页。"""

    CLOSE_OBJECT_NAME = "SettingCloseButton"

    def __init__(
            self,
            target: QWidget | None = None,
            parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent, target=target)

        self.view = SettingView(self)
        self.body_layout.addWidget(self.view, 1)

        #: 本页模式（页面自有状态，窗口不读）。
        self._mode: SettingMode = SettingMode.NORMAL
        self._mode_machine = StateMachine(
            "settings.mode",
            (SettingMode.NORMAL.value, SettingMode.EDIT.value),
            transitions={
                SettingMode.NORMAL.value: (SettingMode.EDIT.value,),
                SettingMode.EDIT.value: (SettingMode.NORMAL.value,),
            },
            initial=SettingMode.NORMAL.value,
        )
        set_widget_state(self, self._mode)

        # 编辑器关闭（提交 / Esc 取消）→ 回到普通模式；模式跟着编辑器走，
        # 不依赖调用方记得拨回来。``closeEditor`` 是**委托**的信号（表格视图
        # 上同名的是槽，不能 connect）。
        self.view.delegate.closeEditor.connect(self._on_editor_closed)

        self.retranslate_ui()

    # ------------------------------------------------------------------ #
    # 焦点
    # ------------------------------------------------------------------ #
    def focus_initial(self) -> bool:
        """进入设置页时的焦点落点：搜索框；没有可显示的项时落到关闭按钮。"""
        if self.view.focus_first():
            return True
        self.close_button.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    # ------------------------------------------------------------------ #
    # 模式（页面自有状态）
    # ------------------------------------------------------------------ #
    @property
    def mode(self) -> SettingMode:
        """当前模式（``normal`` / ``edit``）。"""
        return self._mode

    def set_mode(self, mode: "SettingMode | str") -> SettingMode:
        """切到 ``mode``；同时写动态属性 ``state`` 供样式表区分。

        Returns:
            规范化后的模式。
        """
        mode = SettingMode.coerce(mode)
        if mode is self._mode:
            return mode
        self._mode_machine.go(mode.value)
        self._mode = SettingMode(self._mode_machine.current)
        set_widget_state(self, self._mode)
        logger.trace("settings: %s", self.dump_state())
        return self._mode

    def dump_state(self) -> str:
        """一行状态摘要（模式机 + 编辑器是否打开），供日志与排错。"""
        return (
            f"{self._mode_machine.dump()}; "
            f"search={self.view.search_text!r}")

    def _on_editor_closed(self, *_args) -> None:
        """编辑器关闭（提交 / 取消）→ 回普通模式。"""
        self.set_mode(SettingMode.NORMAL)

    # ------------------------------------------------------------------ #
    # 操作入口（导航上下文）
    # ------------------------------------------------------------------ #
    def navigation_context(self) -> NavContext:
        """设置页的操作入口：``normal`` / ``edit`` 两种模式。

        行导航、编辑器内的移动仍归视图自己（``QTableView`` + 委托编辑器）；
        这里声明页面级动作。``edit`` 覆盖表暂时为空：编辑态的键盘行为还没
        落地，等落地时只往覆盖表里加动作，基线表不用动。

        ``U`` / ``Shift+U`` 是撤销 / 重做：用 ``U`` 而不是 ``Ctrl+Z``，是因为
        焦点落在行内编辑器（``QLineEdit`` / ``QKeySequenceEdit``）时那个组合会被
        控件自己抢走（撤销一次输入），而没有任何控件会去抢裸的 ``U``。焦点在
        文本框里时无修饰键本来就不进分发链（打字归控件），所以编辑态里按 ``U``
        是输入字母 —— 正是想要的。
        """
        return context(
            "settings",
            baseline=table(
                action(
                    "settings.close", ("Q",),
                    handler=self.request_close,
                    description="Close the settings page",
                    claim_navigation=True,
                ),
                action(
                    "settings.search", ("/",),
                    handler=self.focus_search,
                    description="Focus the settings search box",
                ),
                action(
                    "settings.next_row", ("J",),
                    handler=lambda: self.move_rows(1),
                    description="Next setting",
                ),
                action(
                    "settings.previous_row", ("K",),
                    handler=lambda: self.move_rows(-1),
                    description="Previous setting",
                ),
                action(
                    "settings.edit_current", ("Enter",),
                    handler=self.edit_current_row,
                    description="Edit the current setting",
                ),
                action(
                    "settings.undo", ("U",),
                    handler=self.request_undo,
                    description="Undo the last change",
                ),
                action(
                    "settings.redo", ("Shift+U",),
                    handler=self.request_redo,
                    description="Redo the last undone change",
                ),
                action(
                    "settings.reload", ("R",),
                    handler=self.request_reload,
                    description="Reload the settings",
                ),
            ),
            modes={
                SettingMode.NORMAL.value: table(),
                SettingMode.EDIT.value: table(),
            },
        )

    @property
    def navigation_mode(self) -> str:
        """当前模式名（供调度器取模式表）。"""
        return self._mode_machine.current

    # ------------------------------------------------------------------ #
    # 行导航 / 编辑器（``normal`` 模式的动作）
    # ------------------------------------------------------------------ #
    def _view_has_focus(self) -> bool:
        """焦点是否在表单上（行导航 / 回车开编辑器只在这种时候生效）。"""
        app = QApplication.instance()
        focused = app.focusWidget() if isinstance(app, QApplication) else None
        view = self.view.list_view
        if focused is None:
            return False
        return focused is view or view.isAncestorOf(focused)

    def move_rows(self, delta: int) -> bool:
        """``settings.next_row`` / ``previous_row``：当前行 ±1（跳过分组标题）。

        方向键仍归表格自己；这里补的是 ``j`` / ``k`` 的 vim 语义。到头 /
        到尾停住，不环绕。
        """
        if not self._view_has_focus():
            return False
        view = self.view.list_view
        model = view.model()
        if model is None or model.rowCount() <= 0:
            return False
        current = view.currentIndex().row()
        step = 1 if int(delta) > 0 else -1
        row = 0 if current < 0 else current
        row += step
        while 0 <= row < model.rowCount():
            index = model.index(row, 0)
            if index.flags() & Qt.ItemFlag.ItemIsSelectable:
                view.setCurrentIndex(index)
                view.scrollTo(
                    index, QAbstractItemView.ScrollHint.EnsureVisible)
                return True
            row += step
        return False

    def edit_current_row(self) -> bool:
        """``settings.edit_current``：在当前行打开编辑器（进入 ``edit`` 模式）。

        ``GridTable.edit`` 只在「鼠标刚命中某个可编辑子部件」时放行（那是为了挡住
        ``SelectedClicked`` 把编辑器弹到说明文字上），所以键盘进来必须走
        :meth:`~...GridTable.edit_cell`：由它按 ``first_editor_spec`` 选目标。
        编辑器真的开出来了才切模式；这一行没有可编辑子部件（勾选框 / 段标题）
        就什么都不做。
        """
        if not self._view_has_focus():
            return False
        view = self.view.list_view
        index = view.currentIndex()
        if not index.isValid():
            return False
        if not index.flags() & Qt.ItemFlag.ItemIsEditable:
            return False
        if not view.edit_cell(index):
            return False
        if self._mode is not SettingMode.EDIT:
            self.set_mode(SettingMode.EDIT)
        return True

    def request_close(self) -> bool:
        """``settings.close`` 的统一出口（与关闭条同一个信号）。"""
        self.close_requested.emit()
        return True

    def focus_search(self) -> bool:
        """``/``：把焦点交给搜索框（与进入页面时的焦点落点同一路径）。"""
        return self.view.focus_first()

    def request_reload(self) -> bool:
        """``settings.reload``：请求 presenter 重新读一遍配置。

        这也是**清空撤销栈**的那个动作（见 presenter 的
        ``reload_and_clear_history``）：文件是唯一事实来源，重读之后手上的历史
        与屏幕上的值不再有连续关系。
        """
        self.view.reload_requested.emit()
        return True

    def request_undo(self) -> bool:
        """``U``：请求撤销上一次改动（历史与重放都在 presenter 里）。

        信号住在**视图**上（与 ``reload_requested`` / ``value_edited`` 同一条约定）：
        页面只把键位转成意图，presenter 接的是视图那条线。
        """
        self.view.undo_requested.emit()
        return True

    def request_redo(self) -> bool:
        """``Shift+U``：请求重做上一次被撤销的改动。"""
        self.view.redo_requested.emit()
        return True
