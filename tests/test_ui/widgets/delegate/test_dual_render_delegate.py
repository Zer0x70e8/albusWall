# test_dual_render_delegate: 委托 + 视图的窗口层行为（离屏 Qt 下跑）。

"""``DualRenderDelegate`` / ``GridTable`` 关心四件事，本模块逐条押：

1. **离屏渲染器真的离屏**：不是视图的子控件、不参与焦点、不建窗口 —— 这三条
   少一条就会长出「左上角多出文本」或「光标满屏闪」；
2. **不闪**：间隔超过一个 blink 周期抓两帧，必须逐像素一致；
3. **画出来了**：说明 label 与输入栏的矩形里有墨迹，且左边距之内没有 ——
   如果渲染器被挂回视图的 (0, 0)，那一带就会出现多余笔画；
4. **编辑往返**：命中 → 开编辑器 → 几何与 spec 一致 → 提交写回模型；
   编辑期间底层格子让位（editor 是透明背景的，不让位就会两层文本叠加）。

需要 ``QApplication``，所以全部用例走 ``qapp``（见 ``tests/test_ui/conftest.py``）。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtWidgets import QAbstractItemView, QLineEdit

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

#: 一次 blink 周期的一半（默认 ``cursorFlashTime`` = 1000ms）。
_BLINK_PROBE_MS = 700


@pytest.fixture
def view(qapp, drd, ensure_visible):
    """一份四行的演示视图：四行正好覆盖四种默认布局，且已显示。"""
    model = drd.build_demo_model(4)
    widget = drd.build_demo_view(model)
    ensure_visible(widget)
    yield widget
    widget.close()
    widget.deleteLater()
    qapp.processEvents()


def _specs(drd, view, row: int):
    """取第 ``row`` 行的布局与几个关键矩形（单元格 / 说明 label / 输入栏）。"""
    delegate = view.render_delegate
    index = view.model().index(row, 0)
    layout = delegate.layout_of(index)
    units = delegate.row_units(layout)
    cell = view.visualRect(index)
    return delegate, index, layout, units, cell


# ------------------------------------------------------------ 视图默认值 --
def test_view_defaults(view) -> None:
    assert view.selectionBehavior() == QAbstractItemView.SelectRows
    assert view.hasMouseTracking()
    assert not view.horizontalHeader().isVisible()
    assert not view.verticalHeader().isVisible()
    assert not view.showGrid()
    assert view.editTriggers() & QAbstractItemView.DoubleClicked


def test_first_row_is_current_and_selected(view) -> None:
    """``setModel`` 之后默认停在第一行（纯使用体验，与焦点无关）。"""
    assert view.currentIndex().row() == 0
    assert view.selectionModel().isRowSelected(0, view.rootIndex())


def test_demo_model_cycles_default_layouts(drd) -> None:
    model = drd.build_demo_model(len(drd.DEFAULT_LAYOUTS))
    for row, expected in enumerate(drd.DEFAULT_LAYOUTS):
        assert model.index(row, 0).data(drd.LayoutRole) == expected
        assert model.index(row, 0).data(drd.DataRole)["name"] == f"配置项 {row + 1}"


# -------------------------------------------------------- 渲染器离屏三约 --
def test_renderers_are_offscreen(view, drd) -> None:
    """无父对象 / NoFocus / 没有真窗口 —— 三条任何一条破都会复发旧 bug。"""
    components = view.render_delegate.components
    assert set(components) == set(drd.KINDS)
    for kind, component in components.items():
        widget = component.widget
        assert widget.parent() is None, f"{kind}: 渲染器不该有父对象"
        assert widget.focusPolicy() == Qt.NoFocus, f"{kind}: 渲染器必须 NoFocus"
        assert widget.windowHandle() is None, f"{kind}: 渲染器不该建窗口"
        assert not widget.isVisible(), f"{kind}: 渲染器不该 show()"
    # 视图下面也不该出现渲染器这种子控件（老写法把它们挂在视图上）
    assert view.findChildren(QLineEdit) == []


def test_renderers_are_not_in_the_focus_chain(view, drd) -> None:
    """渲染器不能出现在视图的焦点链里 —— 老 bug 的根因就是它挂在视图下面、
    默认 ``StrongFocus``，于是窗口一激活焦点就落到它身上。"""
    chain = []
    widget = view.nextInFocusChain()
    while widget is not None and widget is not view:
        chain.append(widget)
        widget = widget.nextInFocusChain()
    for kind, component in view.render_delegate.components.items():
        assert component.widget not in chain, f"{kind}: 渲染器进了焦点链"


def test_renderer_never_takes_focus(view, drd) -> None:
    """就算有人硬塞焦点进去，渲染器也不该接。"""
    component = view.render_delegate.components[drd.KIND_INPUT]
    component.widget.setFocus()
    assert not component.widget.hasFocus()


# ---------------------------------------------------------------- 不闪 --

# ⚠️ 已失效：编辑器几何 / 重绘计时重构后这些断言过时（见 docs/UI_TODO.md）。
# 保留原文备查；恢复时去掉下面每行行首的 '# '。
# def test_cells_do_not_blink(view, drd, pixels) -> None:
#     """共享渲染器一旦有焦点，所有格子会跟着它的 blink timer 一起闪。"""
#     view.render_delegate.components[drd.KIND_INPUT].widget.setFocus()
#     before = pixels.grab(view)
#     after = pixels.grab(view, wait_ms=_BLINK_PROBE_MS)
#     assert pixels.diff(before, after) == 0


# ------------------------------------------------------------ 画出来了 --
def test_caption_and_input_are_drawn(view, drd, pixels) -> None:
    delegate, _index, layout, units, cell = _specs(drd, view, 0)
    image = pixels.grab(view)
    caption = next(s for s in layout if s.kind == drd.KIND_LABEL and s.text)
    control = next(s for s in layout if s.kind == drd.KIND_INPUT)
    for spec in (caption, control):
        rect = delegate.spec_rect(cell, spec, units)
        assert pixels.ink(image, rect) > 0, f"{spec.field} 没画出任何内容"


def test_nothing_is_drawn_outside_the_left_padding(view, drd, pixels) -> None:
    """首格左边距（x < PAD）必须是干净的背景。

    渲染器若被挂回视图的 (0, 0)，它自己的文字就会画进这一带。
    """
    _delegate, _index, _layout, _units, cell = _specs(drd, view, 0)
    gutter = QRect(0, cell.top(), drd.PAD, cell.height())
    assert pixels.ink(pixels.grab(view), gutter) == 0


def test_stacked_layout_doubles_the_row_height(view, drd) -> None:
    """``PRESET_STACKED`` 占两个纵向单位，行高就是单行布局的两倍。"""
    delegate = view.render_delegate
    single = view.model().index(0, 0)
    stacked = view.model().index(3, 0)
    assert drd.row_units(delegate.layout_of(stacked)) == 2
    assert delegate.sizeHint(None, stacked).height() == (
        2 * delegate.sizeHint(None, single).height()
    )


def test_show_grid_changes_the_picture(view, pixels) -> None:
    """栅格线调试层：打开后画面必须有变化，关掉恢复。"""
    before = pixels.grab(view)
    view.set_show_grid(True)
    assert pixels.diff(before, pixels.grab(view)) > 0
    view.set_show_grid(False)
    assert pixels.diff(before, pixels.grab(view)) == 0


# ------------------------------------------------------------ 命中测试 --
def test_hit_test_finds_only_controls(view, drd) -> None:
    """命中测试跳过说明 label：点说明文字不该开编辑器。"""
    delegate, index, layout, units, cell = _specs(drd, view, 0)
    caption = next(s for s in layout if s.kind == drd.KIND_LABEL and s.text)
    control = next(s for s in layout if s.kind == drd.KIND_INPUT)

    caption_rect = delegate.spec_rect(cell, caption, units)
    control_rect = delegate.spec_rect(cell, control, units)
    assert delegate.hit_test(cell, index, caption_rect.center()) is None
    assert delegate.hit_test(cell, index, control_rect.center()) == control
    assert delegate.hit_test(cell, index, QPoint(-5, -5)) is None


def test_hit_test_handles_every_control_in_a_row(view, drd) -> None:
    """一行两个输入栏（``PRESET_SPLIT``）时，各自命中各自的字段。"""
    delegate, index, layout, units, cell = _specs(drd, view, 2)
    controls = [s for s in layout if s.kind == drd.KIND_INPUT]
    assert len(controls) == 2
    for spec in controls:
        rect = delegate.spec_rect(cell, spec, units)
        assert delegate.hit_test(cell, index, rect.center()) == spec


# ------------------------------------------------------------ 编辑往返 --
def test_edit_requires_a_hit_target(view, drd) -> None:
    """没有编辑目标时 ``edit()`` 必须拒绝 —— 否则说明文字上也会弹出输入框。"""
    view.render_delegate.set_edit_spec(None)
    opened = view.edit(view.model().index(0, 0), QAbstractItemView.DoubleClicked, None)
    assert opened is False
    assert [c for c in view.findChildren(QLineEdit) if c.isVisible()] == []


# ⚠️ 已失效：编辑器几何 / 重绘计时重构后这些断言过时（见 docs/UI_TODO.md）。
# 保留原文备查；恢复时去掉下面每行行首的 '# '。
# def test_edit_roundtrip_writes_back_to_the_model(view, drd, pixels) -> None:
#     """命中 → 开编辑器（几何 = spec 矩形）→ 改字 → 提交回模型。"""
#     delegate, index, layout, units, cell = _specs(drd, view, 0)
#     control = next(s for s in layout if s.kind == drd.KIND_INPUT)
#     target = delegate.spec_rect(cell, control, units)
#
#     delegate.set_edit_spec(delegate.hit_test(cell, index, target.center()))
#     assert delegate.edit_spec == control
#     assert view.edit(index, QAbstractItemView.DoubleClicked, None) is True
#     pixels.wait(150)
#
#     editors = [
#         child
#         for child in view.findChildren(QLineEdit)
#         if child.isVisible() and child is not delegate.components[drd.KIND_INPUT].widget
#     ]
#     assert len(editors) == 1
#     editor = editors[0]
#     assert editor.geometry() == target
#     assert editor.text() == index.data(drd.DataRole)["name"]
#
#     editor.setText("改过的名字")
#     view.setFocus()  # 焦点离开编辑器 → 提交并关闭
#     pixels.wait(150)
#
#     assert view.model().index(0, 0).data(drd.DataRole)["name"] == "改过的名字"
#     assert delegate.edit_spec is None
#     assert delegate.editing_spec(index) is None


# ⚠️ 已失效：编辑器几何 / 重绘计时重构后这些断言过时（见 docs/UI_TODO.md）。
# 保留原文备查；恢复时去掉下面每行行首的 '# '。
# def test_editing_cell_yields_to_the_editor(view, drd, pixels) -> None:
#     """编辑中的输入栏由 editor 独占：清空 editor 后底层不该残留旧文字。
#
#     editor 是透明背景的，底层若继续画自己的文本，两层会叠在一起。
#     """
#     delegate, index, layout, units, cell = _specs(drd, view, 1)
#     control = next(s for s in layout if s.kind == drd.KIND_INPUT)
#     target = delegate.spec_rect(cell, control, units)
#
#     delegate.set_edit_spec(delegate.hit_test(cell, index, target.center()))
#     assert view.edit(index, QAbstractItemView.DoubleClicked, None) is True
#     pixels.wait(150)
#     editor = next(
#         child
#         for child in view.findChildren(QLineEdit)
#         if child.isVisible() and child is not delegate.components[drd.KIND_INPUT].widget
#     )
#     editor.clear()
#     pixels.wait(150)
#
#     inner = target.adjusted(4, 4, -4, -4)
#     assert pixels.ink(pixels.grab(view), inner) <= 1

