# -*- coding: utf-8 -*-
"""演示数据 + 演示样式（给 ``__main__`` 和测试共用）。

每行的数据形状固定，覆盖全部组件种类：``name``（单行）、``desc``（长文本）、
``extra``（短备注）、``enabled``（bool）、``mode`` / ``direction``（选项）、
``theme``（默认候选 + 自定义）、``quality`` / ``volume``（数值）、``notes``
（多行）、``accent``（颜色）、``target``（路径）、``shortcut``（快捷键）、
``secret``（口令）。

布局从 :data:`~.layouts.DEFAULT_LAYOUTS` 里循环取，所以相邻行的排法不同 ——
正好能看出栅格是「按格对齐」而不是「按行写死」的。

其中 ``PRESET_SLOT`` 那一行是**空地**：布局只声明"这里有一块地"，里面摆什么由
视图那一侧决定。:func:`fill_slot_widgets` 给演示页把 :class:`DemoSlotWidget`
摆进去 —— 一个外面造的**真控件**，委托不知道它的存在。
"""

from __future__ import annotations

from PySide6.QtGui import QStandardItem, QStandardItemModel
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

from .fields import SPACING, SeparatorLine
from .layouts import layout_at
from .spec import KIND_SLOT, DataRole, LayoutRole

#: 演示用样式表 —— **一份就够，视图和格子共用**。
#:
#: :meth:`GridTable.setStyleSheet <~.view.GridTable.setStyleSheet>` 会把它同时
#: 下发给视图和所有离屏渲染组件（含之后创建的编辑器），所以这里不用再维护
#: 「编辑器一份、渲染器一份」。几段各自的作用：
#:
#: ``QTableView``
#:     行级配色。它进 ``option.palette``，委托再把颜色传给格子里的控件，
#:     所以选中行会自动换成 ``selection-color``；在这段里写 ``color`` 会
#:     **接管**这些文字色（明确想接管时才写）。
#: ``QLineEdit`` / ``QPlainTextEdit``
#:     文本类控件去边框 + 透明底，让格子的底色透出来；编辑器用同一份，
#:     所以点开编辑不跳。``:focus`` 只会命中真编辑器 —— 离屏渲染器没有焦点。
#: ``QLabel[variant=...]``
#:     同一个 ``label`` kind 的不同场合：``caption``（字段名）压暗、
#:     ``group``（分组标题）加粗着色、``value``（只读值）跟随调色板。
#: ``QFrame#dualSeparatorLine``
#:     分割线颜色（分割线控件自己不带样式表，才盖得住）。
DEMO_QSS = f"""
QTableView {{
    color: #888888;
    selection-color: #000000;
    selection-background-color: #E0F0FF;
    outline: none;
    background: #FFFFFF;
}}
QLineEdit, QPlainTextEdit {{
    color: #888888;
    selection-color: #000000;
    selection-background-color: #E0F0FF;
    background: transparent;
    border: none;
}}
QLineEdit:focus, QComboBox:focus, QDoubleSpinBox:focus, QKeySequenceEdit:focus {{
    border: 1px solid #0078D7;
    border-radius: 2px;
}}
QLineEdit:disabled, QComboBox:disabled {{
    color: #C8C8C8;         /* 候选 / 自定义两档里"此刻不用的那一档" */
}}
QLabel[variant="caption"] {{
    color: #6B6B6B;
    padding-left: 2px;
}}
QLabel[variant="group"] {{
    color: #0078D7;
    font-weight: bold;
}}
QLabel[variant="value"] {{
    padding-left: 2px;
}}
QFrame#{SeparatorLine.LINE_NAME} {{
    background-color: #D0D0D0;
    border: none;
}}
"""


def row_data(row: int) -> dict[str, object]:
    """第 ``row`` 行（0 起）的数据，覆盖全部组件种类。"""
    number = row + 1
    return {
        "name": f"配置项 {number}",
        "desc": f"这是第 {number} 项的详细描述说明信息。",
        "extra": f"备注 {number}",
        "enabled": number % 2 == 1,
        "mode": ("手动", "自动", "定时")[row % 3],
        "direction": ("左", "中", "右")[row % 3],
        # 每四行里有一行是"自定义值"（不在候选里）—— 正好演示候选 / 自定义两态
        "theme": (
            "深色（高对比）"
            if row % 4 == 3
            else ("跟随系统", "浅色", "深色")[row % 3]
        ),
        "quality": (row * 7) % 101,
        "volume": (row * 11) % 101,
        "notes": f"第 {number} 项的多行备注：\n第一行说明，第二行补充。",
        "accent": ("#3A7BD5", "#E0A020", "#41A05A")[row % 3],
        "target": f"/home/user/Pictures/shot_{number:03d}.png",
        "shortcut": "Ctrl+Shift+P",
        "secret": "hunter2",
    }


class DemoSlotWidget(QWidget):
    """演示"空地"里摆的那个**真控件**：外面造的、带事件的普通 QWidget。

    它完全不属于本包：自带布局、自带长相、按钮真的能点。布局只声明了这一行有
    一块地（``PRESET_SLOT``），地块的矩形是委托算的，控件是
    :func:`fill_slot_widgets` 交给
    :meth:`~.view.GridTable.set_slot_widget` 摆进去的。
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(SPACING)
        self.hint = QLabel("这一格是视图自己摆进来的真控件：", self)
        layout.addWidget(self.hint, 0)
        self.buttons: list[QToolButton] = []
        for text in ("预览", "收藏", "分享"):
            button = QToolButton(self)
            button.setText(text)
            button.setAutoRaise(True)     # 裸态：和格子里其它"小按钮"同一套语言
            layout.addWidget(button, 0)
            self.buttons.append(button)
        layout.addStretch(1)


def fill_slot_widgets(view, factory=DemoSlotWidget) -> int:
    """给视图里所有空地（``KIND_SLOT``）摆上 ``factory()`` 造的控件，返回摆了几个。

    这就是"把控制权交出去"的完整样板：在布局里找空地（``spec.kind``）→ 造控件 →
    ``view.set_slot_widget(index, spec, widget)``。摆进去之后控件归调用方，
    视图只借用来算位置。
    """
    delegate = view.render_delegate
    model = view.model()
    placed = 0
    for row in range(model.rowCount()):
        index = model.index(row, 0)
        for spec in delegate.layout_of(index):
            if spec.kind == KIND_SLOT:
                view.set_slot_widget(index, spec, factory())
                placed += 1
    return placed


def build_demo_model(rows: int = 50) -> QStandardItemModel:
    """造一个 ``rows`` 行的模型：数据固定形状，布局循环取默认预设。"""
    model = QStandardItemModel()
    for row in range(rows):
        item = QStandardItem()
        item.setData(row_data(row), DataRole)
        item.setData(layout_at(row), LayoutRole)
        model.appendRow(item)
    return model


def build_demo_view(model=None, *, fill_slots: bool = False):
    """造一个装好 ``model`` 的 :class:`~.view.GridTable`（样式 / 尺寸按演示来）。

    ``fill_slots=True`` 时把 :class:`DemoSlotWidget` 摆进各行的空地 —— 演示页一开
    就能看到"视图自己摆的真控件"与委托画的格子并排待在同一行里。

    需要已有 ``QApplication``（``QWidget`` 的前提），因此这里 import 放在函数内，
    让 ``import`` 本模块本身不需要 Qt 应用对象。
    """
    from .view import GridTable

    view = GridTable()
    view.resize(800, 560)
    view.setWindowTitle("栅格自由排版 - 离屏渲染")
    view.setStyleSheet(DEMO_QSS)  # 同时下发给离屏渲染组件
    view.setModel(model if model is not None else build_demo_model())
    if fill_slots:
        fill_slot_widgets(view)
    return view
