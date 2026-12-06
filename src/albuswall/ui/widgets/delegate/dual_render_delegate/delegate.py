# -*- coding: utf-8 -*-
"""``DualRenderDelegate``：单元格里按 12 栅格自由摆子部件的绘制委托。

「Dual」指两种渲染路径同时存在、共用**同一套几何**：

* 平时 —— 把离屏渲染组件（:mod:`~.components`）画进格子，一格可以摆任意多个
  子部件；
* 编辑时 —— 那个被点中的子部件让位给真正的 editor（组件造出来的控件，
  正常参与焦点 / QSS / IME），几何由 :meth:`updateEditorGeometry` 摆到同一个
  矩形上。

所以「看起来的格子」和「可编辑的控件」永远重合，切换时不会跳。

⚠️ **现场踩过的坑**：``QWidget::render(painter, …)`` 把离屏控件画进**别人的**
painter，在某些 Qt / 平台组合上**一个像素都不落**（委托照常被调用、日志里
矩形与文本全对、屏幕空白；而点开编辑后出现的**真编辑器**却正常，因为它是真子
控件）。绕法是把 ``OffscreenComponent.paint`` 换成"先 ``widget.grab()`` 成
pixmap，再 ``painter.drawPixmap()``" —— 见
:func:`albuswall.ui.setting.render_mode.install_grab_painter`（那里有按内容缓存
的实现）。要不要把这条并进本包，等包的主人定。

编辑目标（点中的是哪个子部件）是**委托自己的状态**：
:meth:`GridTable.mousePressEvent <~.view.GridTable.mousePressEvent>` 先做命中
测试、按组件的 ``click`` 决定「开编辑器 / 直接改值」，委托在
:meth:`createEditor` 里认下这个 spec。
"""

from __future__ import annotations

from collections.abc import Mapping

from PySide6.QtCore import QPersistentModelIndex, QPoint, QRect, QSize, QTimer, Qt
from PySide6.QtGui import QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QAbstractItemDelegate,
    QApplication,
    QStyle,
    QStyledItemDelegate,
    QWidget,
)

from .components import (
    CLICK_TOGGLE,
    OffscreenComponent,
    PaintContext,
    default_components,
)
from .geometry import GRID_COLS as _GRID_COLS
from .geometry import MARGIN as _MARGIN
from .geometry import PAD as _PAD
from .geometry import row_units as _row_units
from .geometry import spec_rect as _spec_rect
from .spec import KIND_LABEL, DataRole, GridSpec, LayoutRole


class DualRenderDelegate(QStyledItemDelegate):
    """按 ``LayoutRole`` 里的 :class:`GridSpec` 逐个子部件绘制的委托。"""

    GRID_COLS = _GRID_COLS
    """横向栅格数。"""

    GRID_ROW_H = 40
    """每个纵向栅格单位的最小像素高（:meth:`sizeHint` 用它定行高）。"""

    PAD = _PAD
    """子部件四周内边距（相邻两件各缩一次 = 行内缝）。"""

    MARGIN = _MARGIN
    """单元格边缘到内容的距离（= 行内缝，见 :func:`~.geometry.spec_rect`）。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        components: Mapping[str, OffscreenComponent] | None = None,
    ) -> None:
        super().__init__(parent)
        #: ``kind -> 组件``。默认见 :func:`~.components.default_components`。
        self._components: dict[str, OffscreenComponent] = dict(
            components if components is not None else default_components()
        )
        self._edit_spec: GridSpec | None = None
        #: 「哪个编辑器对应哪个子部件」—— 每个编辑器各记各的。
        #: 视图在旁边一格的点击会先把上一个编辑器关掉，这时如果共用一份
        #: 「当前 spec」，上一个编辑器的值就会被提交到下一个字段上
        #: （典型症状：颜色格里填了个路径）。所以读写都以编辑器自己为准。
        self._edit_state: dict[QWidget, tuple[GridSpec, OffscreenComponent]] = {}
        self._editor: QWidget | None = None
        # QAbstractItemView 不会在 option.state 里带 State_Editing，所以
        # 「正在编辑的格子让位给真实 editor」这件事只能自己记。
        self._editing_index = QPersistentModelIndex()
        #: 提交保护：编辑器自带的提交信号可能和焦点离开一起触发。
        self._committing = False
        #: 下发给离屏组件的样式表（``apply_stylesheet`` 设置；默认空）。
        self.stylesheet = ""
        #: 调试图层：把 12 栅格线画出来，便于核对每个子部件占了哪些格。
        self.show_grid = False

        # 复合编辑器（滑块 / 单选组…）的焦点是落在**子控件**上的，Qt 自带的
        # 「编辑器失焦即提交」只看编辑器本体，碰不到这种情况；所以自己盯一下
        # 全局焦点：焦点离开编辑器子树就提交。
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_focus_changed)

    # ------------------------------------------------------------- 组件表 --
    @property
    def components(self) -> dict[str, OffscreenComponent]:
        """``kind -> 渲染组件``（只读用途；加控件见 :func:`default_components`）。"""
        return self._components

    def component_for(self, spec: GridSpec | None) -> OffscreenComponent | None:
        """某个 spec 用哪个组件；``None`` 或未注册的种类返回 ``None``。"""
        if spec is None:
            return None
        return self._components.get(spec.kind)

    def apply_stylesheet(self, stylesheet: str) -> None:
        """把一份样式表下发给所有离屏组件（视图 QSS 到不了它们，见 ``components``）。

        编辑器走同一条路，所以「被绘制的格子」和「点开后的编辑器」永远同款。
        """
        self.stylesheet = stylesheet
        for component in self._components.values():
            component.apply_stylesheet(stylesheet)

    def _require_component(self, spec: GridSpec) -> OffscreenComponent:
        component = self._components.get(spec.kind)
        if component is None:
            raise ValueError(f"没有为 kind={spec.kind!r} 注册渲染组件")
        return component

    # ------------------------------------------------------------- 排版 --
    def layout_of(self, index) -> tuple[GridSpec, ...]:
        """这个单元格的布局（``LayoutRole``，缺省空）。"""
        return tuple(index.data(LayoutRole) or ())

    @staticmethod
    def row_units(layout) -> int:
        """这份布局纵向需要几个栅格单位。"""
        return _row_units(layout)

    def spec_rect(self, cell_rect: QRect, spec: GridSpec, units: int) -> QRect:
        """把 ``spec`` 换算成单元格内的像素矩形。"""
        return _spec_rect(
            cell_rect,
            spec,
            units,
            cols=self.GRID_COLS,
            pad=self.PAD,
            margin=self.MARGIN,
        )

    @staticmethod
    def _value_of(spec: GridSpec, data: Mapping[str, object]) -> object:
        """这个子部件该显示什么：``label`` 的静态文案优先，否则取字段值。"""
        if spec.kind == KIND_LABEL and spec.text:
            return spec.text
        return data.get(spec.field)

    # ------------------------------------------------------------- 绘制 --
    def paint(self, painter: QPainter, option, index) -> None:
        palette = option.palette
        selected = bool(option.state & QStyle.State_Selected)
        hovered = bool(option.state & QStyle.State_MouseOver)

        if selected:
            painter.fillRect(option.rect, palette.highlight())
        elif hovered:
            painter.fillRect(option.rect, palette.alternateBase())
        else:
            painter.fillRect(option.rect, palette.base())

        if self.show_grid:
            self._paint_grid(painter, option.rect, index)

        layout = self.layout_of(index)
        units = _row_units(layout)
        data = index.data(DataRole) or {}
        editing = self.editing_spec(index)
        ctx = PaintContext(
            font=option.font,
            text_color=(
                palette.color(QPalette.HighlightedText)
                if selected
                else palette.color(QPalette.Text)
            ),
            base_bg=(
                palette.color(QPalette.Highlight)
                if selected
                else palette.color(QPalette.Base)
            ),
        )

        for spec in layout:
            if spec == editing:  # 正在编辑的子部件让位给真实 editor
                continue
            rect = self.spec_rect(option.rect, spec, units)
            if rect.width() <= 0 or rect.height() <= 0:
                continue
            component = self._require_component(spec)
            component.prepare(rect, ctx, self._value_of(spec, data), spec)
            component.paint(painter, rect)

    def _paint_grid(self, painter: QPainter, rect: QRect, index) -> None:
        layout = self.layout_of(index)
        units = _row_units(layout)
        col_w = rect.width() / self.GRID_COLS
        row_h = rect.height() / units

        painter.save()
        painter.setPen(QPen(Qt.lightGray, 1, Qt.DashLine))
        for col in range(1, self.GRID_COLS):
            x = rect.left() + round(col * col_w)
            painter.drawLine(x, rect.top(), x, rect.bottom())
        for row in range(1, units):
            y = rect.top() + round(row * row_h)
            painter.drawLine(rect.left(), y, rect.right(), y)
        painter.restore()

    def sizeHint(self, option, index) -> QSize:  # noqa: N802 - Qt 命名
        units = _row_units(self.layout_of(index))
        return QSize(400, max(units * self.GRID_ROW_H, self.GRID_ROW_H))

    # --------------------------------------------------------- 命中测试 --
    def hit_test(self, cell_rect: QRect, index, pos: QPoint) -> GridSpec | None:
        """``pos`` 落在哪个**点得动**的子部件上（说明文字 / 分割线不参与）。"""
        layout = self.layout_of(index)
        units = _row_units(layout)
        for spec in layout:
            component = self.component_for(spec)
            if component is None or not component.interactive:
                continue
            if self.spec_rect(cell_rect, spec, units).contains(pos):
                return spec
        return None

    def click_action(self, spec: GridSpec | None) -> str:
        """这个子部件被点中之后该做什么：``"editor"`` / ``"toggle"`` / ``"none"``。"""
        component = self.component_for(spec)
        return component.click if component is not None else "none"

    def first_editor_spec(self, index) -> GridSpec | None:
        """这个格子里第一个能开编辑器的子部件（键盘触发编辑时用）。"""
        for spec in self.layout_of(index):
            component = self.component_for(spec)
            if component is not None and component.has_editor:
                return spec
        return None

    def toggle(self, index, spec: GridSpec) -> bool:
        """让「点一下改值」的组件翻一下值；改到了返回 ``True``。"""
        component = self._require_component(spec)
        if component.click != CLICK_TOGGLE:
            return False
        data = dict(index.data(DataRole) or {})
        data[spec.field] = component.next_value(data.get(spec.field), spec)
        return bool(index.model().setData(index, data, DataRole))

    # ----------------------------------------------------------- 编辑目标 --
    @property
    def open_editor(self) -> QWidget | None:
        """当前打开着的编辑器（视图要切格时先把它关掉）。"""
        return self._editor

    @property
    def edit_spec(self) -> GridSpec | None:
        """当前编辑目标（下一次 :meth:`createEditor` 会认下的子部件）。"""
        return self._edit_spec

    def set_edit_spec(self, spec: GridSpec | None) -> None:
        """指定编辑目标；``None`` 表示这一下点击不落在任何可编辑子部件上。"""
        self._edit_spec = spec

    def editing_spec(self, index) -> GridSpec | None:
        """``index`` 正在被编辑时返回它的 spec，否则 ``None``（供 paint 用）。"""
        if self._edit_spec is None:
            return None
        if not self._editing_index.isValid():
            return None
        if self._editing_index != index:
            return None
        return self._edit_spec

    # ------------------------------------------------------------- 编辑 --
    def createEditor(  # noqa: N802 - Qt 命名
        self, parent: QWidget, option, index
    ) -> QWidget:
        spec = self._edit_spec
        component = self.component_for(spec)
        if component is None or not component.has_editor:
            # 兜底（键盘触发编辑时没有鼠标命中）：用第一个能开编辑器的子部件
            spec = self.first_editor_spec(index)
            component = self.component_for(spec)
        if spec is None or component is None:
            raise RuntimeError("这个单元格没有可编辑的子部件")
        self._edit_spec = spec
        self._editing_index = QPersistentModelIndex(index)
        ctx = PaintContext(
            font=option.font,
            text_color=option.palette.color(QPalette.Text),
            base_bg=option.palette.color(QPalette.Base),
        )
        editor = component.make_editor(parent, ctx, spec)
        self._edit_state[editor] = (spec, component)
        self._editor = editor
        self._wire_commit(editor, component)
        return editor

    def _on_focus_changed(self, _old: QWidget | None, _now: QWidget | None) -> None:
        """焦点变了：推迟一拍再判断它是不是离开了编辑器子树。"""
        if self._editor is None or not self._editing_index.isValid():
            return
        QTimer.singleShot(0, self._commit_if_focus_left)

    def _commit_if_focus_left(self) -> None:
        editor = self._editor
        if editor is None or not self._editing_index.isValid():
            return
        if editor not in self._edit_state:
            return
        focus = QApplication.focusWidget()
        if focus is None:  # 说不清焦点去哪了（窗口切走），先不动
            return
        state = self._edit_state.get(editor)
        if state is not None and state[1].owns_focus(editor, focus):
            return
        self._commit_and_close(editor)

    def _wire_commit(self, editor: QWidget, component: OffscreenComponent) -> None:
        """组件自带「该提交了」信号时，接上提交 + 关闭。"""
        if component.commit_signal is None:
            return
        signal = getattr(editor, component.commit_signal, None)
        if signal is None:  # pragma: no cover - 组件把信号名写错才会走到这里
            return
        signal.connect(lambda: self._commit_and_close(editor))

    def _commit_and_close(self, editor: QWidget) -> None:
        if self._committing:
            return
        self._committing = True
        try:
            self.commitData.emit(editor)
            self.closeEditor.emit(editor, QAbstractItemDelegate.EndEditHint.NoHint)
        finally:
            self._committing = False

    def destroyEditor(self, editor: QWidget, index) -> None:  # noqa: N802
        self._editing_index = QPersistentModelIndex()
        self._edit_spec = None
        self._edit_state.pop(editor, None)
        self._editor = None
        super().destroyEditor(editor, index)

    def setEditorData(self, editor: QWidget, index) -> None:  # noqa: N802
        state = self._edit_state.get(editor)
        if state is None:
            return
        spec, component = state
        data = index.data(DataRole) or {}
        component.write_editor(editor, data.get(spec.field), spec)

    def setModelData(self, editor: QWidget, model, index) -> None:  # noqa: N802
        state = self._edit_state.get(editor)
        if state is None:
            return
        spec, component = state
        data = dict(index.data(DataRole) or {})
        data[spec.field] = component.read_editor(editor, spec)
        model.setData(index, data, DataRole)
        # _edit_spec / _editing_index 留到 destroyEditor 里清：提交之后到编辑器
        # 关闭之前，格子仍然让位给 editor（否则两层内容会叠在一起）。

    def updateEditorGeometry(  # noqa: N802 - Qt 命名
        self, editor: QWidget, option, index
    ) -> None:
        layout = self.layout_of(index)
        units = _row_units(layout)
        spec = self._edit_spec
        if spec is None:
            spec = self.first_editor_spec(index)
        if spec is None:
            return
        editor.setGeometry(self.spec_rect(option.rect, spec, units))
