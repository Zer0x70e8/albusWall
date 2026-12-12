# -*- coding: utf-8 -*-
"""``GridTable``：装 :class:`~.delegate.DualRenderDelegate` 的表格视图。

视图只负责**把「点在哪」翻译成「该做什么」**，绘制全在委托里：

* 命中一个子部件 → 按组件的 ``click`` 分三路：
  ``"toggle"`` 直接翻值（勾选框）、``"editor"`` 在当前格里开真编辑器、
  ``"none"`` 走普通点击（说明文字 / 分割线 → 只是选中行）；
* 动作在**鼠标抬起**时才执行（按下先记住目标）。这样编辑器是在抬起之后才
  出现的，抬起事件不会被刚创建的编辑器（尤其是滑块、单选组这类自带
  「松手即提交」信号的控件）当成一次交互，也不会在按下时就抢先开编辑器；
* 点空白处 → 清掉编辑目标再交给 Qt；
* ``edit()`` 会挡掉「没有编辑目标」的情况，否则 ``SelectedClicked`` /
  ``AnyKeyPressed`` 会在说明文字上也弹输入框。

**空地（``KIND_SLOT``）是个例外 —— 那一格视图自己管**：委托只把矩形算出来
（:meth:`~.delegate.DualRenderDelegate.spec_rect`），视图按同一个矩形把外面给的
**真控件**摆成视口里的子控件（:meth:`GridTable.set_slot_widget`）。于是那个控件
有自己的事件、自己的样式、自己的生命周期，跟本包的离屏渲染机制没有半点关系 ——
委托连它是什么都不问。这条分界是有意的：委托的职责是"把子部件画进格子"，
不是"替别人保管控件"。

视图本身不 show、不建窗口；「默认选中第一行」只是使用体验，和焦点无关。
"""

from __future__ import annotations

from PySide6.QtCore import QPersistentModelIndex, QPoint, QRect, Qt
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QAbstractItemView,
    QHeaderView,
    QTableView,
    QWidget,
)

from .components import CLICK_EDITOR, CLICK_TOGGLE
from .delegate import DualRenderDelegate
from .spec import GridSpec


class GridTable(QTableView):
    """12 栅格自由排版的表格：一行可以摆任意多个子部件。"""

    def __init__(
            self,
            parent: QWidget | None = None,
            *,
            delegate: DualRenderDelegate | None = None,
    ) -> None:
        """``delegate``：换一个**派生**委托（缺省用 :class:`DualRenderDelegate`）。

        为什么要有这个口子：``setStyleSheet`` / ``set_show_grid`` 都是转发给
        ``self._delegate`` 的，派生委托若用 ``setItemDelegate`` 另装一份，样式与
        调试开关就只作用于没在用的那一个。传进来则由本视图持有同一个实例
        （见 ``ui/delegate/import_rule_delegate.py``）。
        """
        super().__init__(parent)
        self._delegate = (
            delegate if delegate is not None else DualRenderDelegate(self)
        )
        if self._delegate.parent() is None:
            self._delegate.setParent(self)
        self.setItemDelegate(self._delegate)

        self.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.setMouseTracking(True)
        self.verticalHeader().hide()
        self.verticalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        self.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.horizontalHeader().setVisible(False)
        self.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.setShowGrid(False)
        self.setEditTriggers(
            QAbstractItemView.DoubleClicked
            | QAbstractItemView.SelectedClicked
            | QAbstractItemView.AnyKeyPressed
        )
        #: 按下时命中的 (index, spec)，抬起时决定动作（见 mouseReleaseEvent）。
        self._pressed: tuple[QPersistentModelIndex, object] | None = None
        #: 空地（``KIND_SLOT``）里摆着的真控件：``index -> [(spec, 控件), ...]``。
        #: 这些控件**归调用方**，视图只借用（做法见 :meth:`set_slot_widget`）。
        self._slots: dict[QPersistentModelIndex, list[tuple[GridSpec, QWidget]]] = {}

    # --------------------------------------------------------------- 配置 --
    @property
    def render_delegate(self) -> DualRenderDelegate:
        """本视图装着的委托（要调 ``show_grid`` / ``set_edit_spec`` 时用）。"""
        return self._delegate

    def set_show_grid(self, enabled: bool = True) -> None:
        """打开 / 关闭栅格线调试层。"""
        self._delegate.show_grid = enabled
        self.viewport().update()

    # --------------------------------------------------------------- 样式 --
    def setStyleSheet(self, stylesheet: str) -> None:  # noqa: N802 - Qt 命名
        """设置视图样式表，并**同步下发给离屏渲染组件**。

        被绘制的格子用的是离屏控件（不是本视图的子控件），视图自己的 QSS 到
        不了它；这里转发一份，于是「设一次样式，格子 / 编辑器 / 焦点态」全都有。
        两份样式表相同，所以 ``:focus`` 只会命中真编辑器（渲染器没有焦点）。
        """
        super().setStyleSheet(stylesheet)
        self._delegate.apply_stylesheet(stylesheet)
        self.viewport().update()

    # --------------------------------------------------------------- 数据 --
    def setModel(self, model) -> None:  # noqa: N802 - Qt 命名
        self.clear_slot_widgets()          # 老模型的行要没了：先把控件还回去
        super().setModel(model)
        # 默认选中第一行纯粹是使用体验上的选择：它改的是 current index /
        # selection，和键盘焦点、光标闪烁没有关系，所以这里不需要（也无法）
        # 靠 viewport().update() 去"压住"光标闪烁。
        if model is not None and model.rowCount() > 0:
            self.setCurrentIndex(model.index(0, 0))
            self.selectRow(0)

    # --------------------------------------------------------------- 空地 --
    # 这一节是**视图自己的事**：单元格里留出来的那块地（``KIND_SLOT``）摆什么
    # 控件由调用方给，委托只贡献矩形。四条约定（都是所有权问题，不是保险）：
    #
    # 1. 控件是**真子控件**：认 ``viewport()`` 当父，所以它有自己的事件、样式、
    #    焦点 —— 摆在里面的按钮真的能点（这和本包的离屏渲染完全是两条路）；
    # 2. 控件归**调用方**：视图不删它、不改它的样式、不接管它的信号；
    # 3. 视图只借：滚动 / 缩放 / 换模型时按同一份几何重摆；``clear_slot_widgets``
    #    或视图 ``close()`` 时 ``setParent(None)`` 还回去；
    # 4. 唯一要当心的是"谁活得久"：视图被**销毁**时，Qt 会连它的子控件一起删。
    #    所以想留着控件就自己持一份引用、并在丢视图之前 ``clear_slot_widgets()``。
    def set_slot_widget(self, index, spec: GridSpec, widget: QWidget) -> QWidget:
        """把 ``widget`` 摆到 ``index`` 那一行里 ``spec`` 占的矩形上。

        ``spec`` 就是那一行布局里的某个 ``GridSpec``（通常是 ``KIND_SLOT`` 那一格）
        —— 矩形的算法和格子里其它子部件**完全一样**，所以空地与旁边的说明文字
        天然对齐。同一个 ``spec`` 再摆一次会换掉旧的（旧的还给调用方）。
        返回传进来的控件，方便链式使用。
        """
        key = QPersistentModelIndex(index)
        entries: list[tuple[GridSpec, QWidget]] = []
        for old_spec, old_widget in self._slots.get(key, []):
            if old_spec == spec:
                old_widget.setParent(None)   # 这一格换人了：旧的还给调用方
                continue
            entries.append((old_spec, old_widget))
        entries.append((spec, widget))
        self._slots[key] = entries
        widget.setParent(self.viewport())
        widget.show()
        self._place_slot_widgets()
        return widget

    def slot_widgets(self, index) -> tuple[QWidget, ...]:
        """这一行空地里摆着的控件（按摆放顺序）。"""
        key = QPersistentModelIndex(index)
        return tuple(widget for _spec, widget in self._slots.get(key, []))

    def clear_slot_widgets(self, index=None) -> None:
        """收回空地里的控件（``index=None`` = 全部）：``setParent(None)`` 还给调用方。"""
        keys = (
            list(self._slots)
            if index is None
            else [QPersistentModelIndex(index)]
        )
        for key in keys:
            for _spec, widget in self._slots.pop(key, []):
                widget.setParent(None)

    def _slot_rect(self, index, spec: GridSpec) -> QRect:
        """空地在视口里的矩形 —— 与委托给其它子部件算的是**同一个**函数。"""
        layout = self._delegate.layout_of(index)
        return self._delegate.spec_rect(
            self.visualRect(index), spec, self._delegate.row_units(layout)
        )

    def _place_slot_widgets(self) -> None:
        """按当前滚动 / 行高把空地里的控件重摆一遍（不可见的那几行就收起来）。"""
        if not self._slots:
            return
        area = self.viewport().rect()
        for key in list(self._slots):
            if not key.isValid() or key.model() is not self.model():
                for _spec, widget in self._slots.pop(key, []):
                    widget.setParent(None)
                continue
            for spec, widget in self._slots[key]:   # QPersistentModelIndex 即 QModelIndex
                target = self._slot_rect(key, spec)
                visible = area.intersects(target)
                if widget.isVisible() is not visible:
                    widget.setVisible(visible)
                if visible and widget.geometry() != target:
                    widget.setGeometry(target)

    # --------------------------------------------------------------- 交互 --
    def _update_edit_target(self, pos: QPoint) -> None:
        """把视口坐标落点翻译成编辑目标（``None`` = 不落在可交互子部件上）。"""
        index = self.indexAt(pos)
        if not index.isValid():
            self._delegate.set_edit_spec(None)
            return
        rect = self.visualRect(index)
        self._delegate.set_edit_spec(self._delegate.hit_test(rect, index, pos))

    def _close_open_editor(self) -> None:
        """先把还开着的编辑器提交并关掉（切格时不能带着上一个编辑器走）。"""
        editor = self._delegate.open_editor
        if editor is not None:
            self.closeEditor(editor, QAbstractItemDelegate.EndEditHint.NoHint)

    def _open_editor(self, index, spec, event) -> bool:
        """在 ``index`` 的 ``spec`` 上开编辑器。"""
        self._close_open_editor()
        self._delegate.set_edit_spec(spec)
        opened = self.edit(index, QAbstractItemView.AllEditTriggers, event)
        if not opened:
            self._delegate.set_edit_spec(None)
        return opened

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        if index.isValid():
            spec = self._delegate.hit_test(self.visualRect(index), index, pos)
            if self._delegate.click_action(spec) in (CLICK_TOGGLE, CLICK_EDITOR):
                # 只记住目标：动作留到抬起时做（抬起事件不该落进新编辑器）
                self._pressed = (QPersistentModelIndex(index), spec)
                self.setCurrentIndex(index)
                self.selectRow(index.row())
                event.accept()
                return
        self._pressed = None
        self._update_edit_target(pos)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        pos = event.position().toPoint()
        pressed, self._pressed = self._pressed, None
        if pressed is not None and event.button() == Qt.MouseButton.LeftButton:
            index, spec = pressed
            if index.isValid() and self.indexAt(pos) == index:
                same = self._delegate.hit_test(self.visualRect(index), index, pos)
                if same == spec:
                    action = self._delegate.click_action(spec)
                    if action == CLICK_TOGGLE:
                        self._delegate.toggle(index, spec)
                        event.accept()
                        return
                    if action == CLICK_EDITOR and self._open_editor(index, spec, event):
                        event.accept()
                        return
        self._update_edit_target(pos)
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        self._update_edit_target(event.position().toPoint())
        super().mouseDoubleClickEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        index = self.currentIndex()
        if index.isValid():
            self._delegate.set_edit_spec(self._delegate.first_editor_spec(index))
        super().keyPressEvent(event)

    def edit(  # noqa: N802 - Qt 命名
            self,
            index,
            trigger=QAbstractItemView.EditTrigger.AllEditTriggers,
            event=None,
    ) -> bool:
        """只在**鼠标已经命中**某个可编辑子部件时放行（见模块文档）。

        参数带默认值，是为了保住 Qt 那条 ``edit(index)`` 的便捷重载：覆写这个
        方法会把 C++ 侧的重载签名一起吃掉，调用方只传 ``index`` 时就会撞上
        ``missing 2 required positional arguments``。

        程序化开编辑器（例如设置页的 ``Enter`` 动作）走 :meth:`edit_cell`：
        它自己挑子部件，不依赖上一次鼠标落点。
        """
        if self._delegate.edit_spec is None:
            return False
        return super().edit(index, trigger, event)

    def edit_cell(self, index=None) -> bool:
        """在 ``index``（默认当前行）的**第一个可编辑子部件**上开编辑器。

        与鼠标路径的区别只在于"编辑目标是谁"：鼠标由落点决定，这里由键盘
        语义决定 —— 取 :meth:`DualRenderDelegate.first_editor_spec`，和
        ``AnyKeyPressed`` 触发编辑时的兜底是同一条规则。没有可编辑子部件
        （说明文字 / 勾选框这类直接翻值的组件）时返回 ``False``，不开编辑器。
        """
        if index is None:
            index = self.currentIndex()
        if not index.isValid():
            return False
        spec = self._delegate.first_editor_spec(index)
        if spec is None:
            return False
        return self._open_editor(index, spec, None)

    # --------------------------------------------------- 空地的位置维护 --
    # 真子控件的几何**不会**跟着滚动自动变（滚动只改绘制偏移），所以三个时机
    # 都要重摆一次：滚动、改尺寸、要重画（行高一变、模型一变都会走到重画）。
    # 重摆本身是幂等的：几何没变就不碰，摆不动的（不在视口里）只是隐藏。
    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802
        super().scrollContentsBy(dx, dy)
        self._place_slot_widgets()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        super().resizeEvent(event)
        self._place_slot_widgets()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 行高是 ResizeToContents，模型一改就会变；重画前先对齐一次最省事
        self._place_slot_widgets()
        super().paintEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802 - Qt 命名
        # 关窗就把借来的控件还回去：不然它们会跟着 viewport 一起被删掉
        self.clear_slot_widgets()
        super().closeEvent(event)
