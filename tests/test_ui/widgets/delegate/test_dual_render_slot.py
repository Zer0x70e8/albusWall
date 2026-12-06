# test_dual_render_slot: 空地（``KIND_SLOT``）—— 委托只出矩形，控件归视图。

"""这一格把职责分界钉住：**布局归委托，控件归视图**。

1. 空地是真的空：委托在那一格里一笔都不落、也点不动（不是"忘了画"）；
2. 摆进去的是**真子控件**：认 ``viewport()`` 当父、几何等于 ``spec_rect``、
   自己收到鼠标事件（里面的按钮真的能点）—— 与离屏渲染那套毫无关系；
3. 视图只**借**：滚动时跟着行走、滚出视口就收起来，``clear_slot_widgets`` /
   换模型时 ``setParent(None)`` 还回去，视图不删别人的控件；
4. 委托对这一切一无所知：编辑目标、命中测试都不认那一块。

所以"能不能点 / 长什么样 / 值怎么存"全是那一侧的决定 —— 委托连它是什么都
不问，这正是把控制权交出去的意思。
"""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QHBoxLayout, QLabel, QToolButton, QWidget

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]


class _Bar(QWidget):
    """外面造的"真控件"：自带布局 + 一个真的能点的按钮（本包完全不认识它）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.hint = QLabel("外来控件", self)
        self.button = QToolButton(self)
        self.button.setText("按我")
        layout.addWidget(self.hint, 0)
        layout.addWidget(self.button, 0)
        layout.addStretch(1)


def _slot_spec(drd, view, index):
    """这一行里那块空地的 spec。"""
    return next(
        spec for spec in view.render_delegate.layout_of(index)
        if spec.kind == drd.KIND_SLOT
    )


def _slot_rect(view, index, spec):
    """空地该占的矩形 —— 视图摆放控件时用的就是这一个（同一个函数）。"""
    delegate = view.render_delegate
    return delegate.spec_rect(
        view.visualRect(index), spec, delegate.row_units(delegate.layout_of(index))
    )


@pytest.fixture
def make_slot_view(qapp, drd, ensure_visible):
    """``make_slot_view(rows, size)``：全都是"空地行"的视图，每行一个控件。

    返回 ``(view, model, widgets)``；``widgets[row]`` 就是摆在那一行空地里的控件。
    """
    from PySide6.QtGui import QStandardItem, QStandardItemModel

    opened = []

    def _make(rows: int = 1, *, size=(600, 160)):
        model = QStandardItemModel()
        for row in range(rows):
            item = QStandardItem()
            item.setData({"name": f"行 {row}"}, drd.DataRole)
            item.setData(drd.PRESET_SLOT, drd.LayoutRole)
            model.appendRow(item)
        view = drd.GridTable()
        view.resize(*size)
        view.setModel(model)
        ensure_visible(view)

        widgets = []
        for row in range(rows):
            index = model.index(row, 0)
            bar = _Bar()
            view.set_slot_widget(index, _slot_spec(drd, view, index), bar)
            widgets.append(bar)
        opened.append(view)
        return view, model, widgets

    yield _make

    for view in opened:
        view.clear_slot_widgets()      # 先把借来的控件还回去，再拆视图
        view.close()
        view.deleteLater()
    qapp.processEvents()


# --------------------------------------------------------- 空地是真的空 --
def test_the_slot_paints_nothing_and_is_not_clickable(
    make_view, spec_rect, pixels, drd
) -> None:
    """委托在空地里一笔都不落，命中测试也不认它 —— 那块地不是它管的。"""
    view, model = make_view(drd.PRESET_SLOT, {"name": "示例"})
    index = model.index(0, 0)
    spec = _slot_spec(drd, view, index)
    rect = spec_rect(view, index, spec)
    delegate = view.render_delegate

    assert pixels.ink(pixels.grab(view), rect) == 0, "空地被画上了东西"
    assert delegate.hit_test(view.visualRect(index), index, rect.center()) is None
    assert delegate.click_action(spec) == "none"
    assert delegate.first_editor_spec(index) is not spec


# ----------------------------------------------------- 摆进去的是真控件 --
def test_a_widget_is_placed_exactly_on_the_slot_rect(
    make_view, spec_rect, pixels, drd
) -> None:
    """真子控件 + 同一个矩形：``spec_rect`` 算出来的地，就是它躺的地方。"""
    bar = _Bar()
    view, model = make_view(drd.PRESET_SLOT, {"name": "示例"})
    index = model.index(0, 0)
    spec = _slot_spec(drd, view, index)

    view.set_slot_widget(index, spec, bar)
    pixels.wait(30)

    assert view.slot_widgets(index) == (bar,)
    assert bar.parent() is view.viewport(), "摆进去的必须是视口里的真子控件"
    assert bar.geometry() == spec_rect(view, index, spec)
    assert bar.isVisible() is True
    assert pixels.ink(pixels.grab(view), bar.geometry()) > 0


def test_the_placed_widget_keeps_its_own_events(
    make_view, qapp, pixels, drd
) -> None:
    """工具栏里的按钮真的能点（离屏渲染器做不到这件事）；委托那边毫无反应。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    bar = _Bar()
    view, model = make_view(drd.PRESET_SLOT, {"name": "示例"})
    index = model.index(0, 0)
    view.set_slot_widget(index, _slot_spec(drd, view, index), bar)
    pixels.wait(30)

    clicked: list[int] = []
    bar.button.clicked.connect(lambda: clicked.append(1))
    QTest.mouseClick(
        bar.button, Qt.MouseButton.LeftButton, pos=bar.button.rect().center()
    )
    qapp.processEvents()

    assert clicked == [1], "控件自己的按钮没收到点击"
    assert view.render_delegate.edit_spec is None


# --------------------------------------------------------- 视图只是借用 --
def test_scrolling_carries_the_widget_with_its_row(make_slot_view, drd) -> None:
    """滚动只改绘制偏移，真子控件得自己跟着 —— 滚出视口就收起来。"""
    view, model, widgets = make_slot_view(rows=12, size=(600, 160))
    first = widgets[0]
    index = model.index(0, 0)
    assert first.isVisible() is True
    assert first.geometry() == _slot_rect(view, index, _slot_spec(drd, view, index))

    view.scrollToBottom()
    view.viewport().repaint()

    assert first.isVisible() is False, "第 0 行已经滚出去了，它的控件还留在视口里"
    assert first.parent() is view.viewport(), "收起 ≠ 拿走：只是隐藏"

    last = widgets[-1]
    last_index = model.index(11, 0)
    assert last.isVisible() is True
    assert last.geometry() == _slot_rect(
        view, last_index, _slot_spec(drd, view, last_index)
    )


def test_clearing_gives_the_widget_back(make_view, pixels, drd) -> None:
    """``clear_slot_widgets`` = ``setParent(None)``：还给你，**不删**它。"""
    bar = _Bar()
    view, model = make_view(drd.PRESET_SLOT, {"name": "示例"})
    index = model.index(0, 0)
    view.set_slot_widget(index, _slot_spec(drd, view, index), bar)
    pixels.wait(30)

    view.clear_slot_widgets(index)

    assert view.slot_widgets(index) == ()
    assert bar.parent() is None
    assert bar.isVisible() is False
    assert bar.width() >= 0                # 还活着（被删掉的话这句会抛 RuntimeError）


def test_placing_twice_replaces_and_returns_the_old_one(
    make_view, pixels, drd
) -> None:
    """同一个 spec 再摆一次 = 换掉：旧的还给调用方，新的就位。"""
    first, second = _Bar(), _Bar()
    view, model = make_view(drd.PRESET_SLOT, {"name": "示例"})
    index = model.index(0, 0)
    spec = _slot_spec(drd, view, index)

    view.set_slot_widget(index, spec, first)
    view.set_slot_widget(index, spec, second)
    pixels.wait(30)

    assert view.slot_widgets(index) == (second,)
    assert first.parent() is None
    assert second.parent() is view.viewport()


def test_swapping_the_model_detaches_everything(make_view, pixels, drd) -> None:
    """换模型时行都没了：先把控件还回去，再交给 Qt 换模型。"""
    from PySide6.QtGui import QStandardItemModel

    bar = _Bar()
    view, model = make_view(drd.PRESET_SLOT, {"name": "示例"})
    index = model.index(0, 0)
    view.set_slot_widget(index, _slot_spec(drd, view, index), bar)
    pixels.wait(30)

    view.setModel(QStandardItemModel())

    assert bar.parent() is None


# ------------------------------------------------------------- 预设 / 演示 --
def test_the_preset_row_is_laid_out_by_the_baseline(drd) -> None:
    """空地行与其它预设共用一套基准线：说明槽 1 列、地一直排到第 12 列。"""
    assert drd.check_layout(drd.PRESET_SLOT) == ()
    caption, slot = drd.PRESET_SLOT
    assert (caption.kind, slot.kind) == (drd.KIND_LABEL, drd.KIND_SLOT)
    assert slot.col == drd.CAPTION_COLS
    assert slot.w == drd.GRID_COLS - drd.CAPTION_COLS


def test_fill_slot_widgets_fills_every_slot(qapp, drd, ensure_visible, pixels) -> None:
    """演示页那条路：把每一块空地都摆上演示控件，返回摆了几个。"""
    model = drd.build_demo_model(len(drd.DEFAULT_LAYOUTS))
    view = drd.build_demo_view(model)
    ensure_visible(view)

    slots = [
        (row, spec)
        for row in range(model.rowCount())
        for spec in view.render_delegate.layout_of(model.index(row, 0))
        if spec.kind == drd.KIND_SLOT
    ]
    assert slots, "演示预设里应该至少有一行空地"

    try:
        assert drd.fill_slot_widgets(view) == len(slots)
        for row, _spec in slots:
            index = model.index(row, 0)
            assert len(view.slot_widgets(index)) == 1
            widget = view.slot_widgets(index)[0]
            assert widget.parent() is view.viewport()
    finally:
        view.clear_slot_widgets()
        view.close()
        view.deleteLater()
        qapp.processEvents()
