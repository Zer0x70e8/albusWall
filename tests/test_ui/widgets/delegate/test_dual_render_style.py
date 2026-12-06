# test_dual_render_style: 样式（QSS + variant）到底能不能设。

"""这套委托的样式分两条路走，本模块各押一条：

1. **一份样式表通吃**：``GridTable.setStyleSheet`` 会把 QSS 同时下发给视图和
   所有离屏渲染组件（编辑器也一样）。离屏控件不是视图的子控件，不转发就
   完全吃不到样式 —— 所以这条转发必须有用例盯着。
2. **``GridSpec.variant``**：同一种 ``kind``（尤其 ``label``）靠它分场合，
   QSS 用属性选择器 ``QLabel[variant="caption"]`` 定位。用例同时确认
   「QSS 里写 color 就是接管」和「不写 color 时走行调色板」这两半。

还有两件容易踩的：``:focus`` 只能命中真编辑器（渲染器永远没焦点），
以及分割线控件不带自带样式表（否则 CSS 盖不住）。
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QFont

pytestmark = [
    pytest.mark.bootstrap,
    pytest.mark.full,
    # 会真的把窗口显示出来（见根目录 conftest.py）：默认跳过，
    # ``-m headless`` / ``--gui-tests`` / 点名本文件才跑。
    pytest.mark.headless,
]

#: 一版只改 caption 颜色的样式表（验证「改样式 -> 画面跟着变」）。
_CAPTION_RED_QSS = 'QLabel[variant="caption"] { color: #C00000; }\n'


def _colors(image, rect) -> set[str]:
    """区域里出现过的颜色名。"""
    return {
        image.pixelColor(x, y).name()
        for y in range(rect.top(), rect.bottom() + 1)
        for x in range(rect.left(), rect.right() + 1)
    }


def _ink_colors(image, rect, background: str) -> set[str]:
    """区域里除背景色外的颜色（= 文字 / 线条用到的颜色）。"""
    return _colors(image, rect) - {background}


@pytest.fixture
def demo(qapp, drd, ensure_visible, pixels):
    """带演示样式、已显示的视图（前两行：caption 与 value 各占一行）。"""
    model = drd.build_demo_model(2)
    view = drd.build_demo_view(model)
    ensure_visible(view)
    pixels.wait(150)
    yield view, model
    view.close()
    view.deleteLater()
    qapp.processEvents()


def _rects(drd, view, model, row: int) -> dict:
    """第 ``row`` 行的 ``spec -> 矩形``。"""
    delegate = view.render_delegate
    index = model.index(row, 0)
    layout = delegate.layout_of(index)
    units = delegate.row_units(layout)
    cell = view.visualRect(index)
    return {spec: delegate.spec_rect(cell, spec, units) for spec in layout}


def _pick(specs, **match):
    """从一组 spec 里挑出属性全等的那一个（``_pick(layout, kind=..., variant=...)``）。"""
    return next(
        spec
        for spec in specs
        if all(getattr(spec, key) == value for key, value in match.items())
    )


# --------------------------------------------------- 一份样式表通吃 ----
def test_stylesheet_reaches_every_renderer(demo, drd) -> None:
    view, _model = demo
    for kind, component in view.render_delegate.components.items():
        assert component.stylesheet == drd.DEMO_QSS, f"{kind} 没拿到样式表"
        assert component.widget.styleSheet() == drd.DEMO_QSS, kind


def test_stylesheet_change_is_forwarded(demo) -> None:
    view, _model = demo
    view.setStyleSheet(_CAPTION_RED_QSS)
    for component in view.render_delegate.components.values():
        assert component.widget.styleSheet() == _CAPTION_RED_QSS


def test_editor_gets_the_same_stylesheet_and_variant(
    demo, drd, click, pixels
) -> None:
    from PySide6.QtWidgets import QLineEdit

    view, model = demo
    specs = _rects(drd, view, model, 0)
    spec = _pick(specs, kind=drd.KIND_INPUT)
    click(view.viewport(), specs[spec].center())
    pixels.wait(120)

    delegate = view.render_delegate
    editors = [
        c
        for c in view.findChildren(QLineEdit)
        if c.isVisible() and c is not delegate.components[drd.KIND_INPUT].widget
    ]
    assert len(editors) == 1
    assert editors[0].styleSheet() == drd.DEMO_QSS
    assert editors[0].property("variant") == spec.variant


# ----------------------------------------------------------- variant ----
def test_caption_and_value_labels_use_different_variants(
    demo, drd, pixels
) -> None:
    """同一个 ``label`` kind，靠 variant 分出「字段名」与「只读值」两种样子。"""
    view, model = demo
    image = pixels.grab(view)

    row0 = _rects(drd, view, model, 0)
    caption = _pick(row0, kind=drd.KIND_LABEL, variant="caption")
    row1 = _rects(drd, view, model, 1)
    value = _pick(row1, kind=drd.KIND_LABEL, variant="value")

    caption_colors = _ink_colors(image, row0[caption], "#ffffff")
    value_colors = _ink_colors(image, row1[value], "#ffffff")

    assert "#6b6b6b" in caption_colors, sorted(caption_colors)[:8]  # QSS 接管
    assert "#6b6b6b" not in value_colors  # value 没被 QSS 染色
    assert "#888888" in value_colors  # 它走的是行调色板


def test_variant_property_follows_the_spec(demo, drd) -> None:
    """渲染器是所有格子共用的，但每格都会把 ``variant`` 属性同步成当前 spec。"""
    view, model = demo
    label = view.render_delegate.components[drd.KIND_LABEL]
    layout = view.render_delegate.layout_of(model.index(1, 0))
    caption = _pick(layout, variant="caption")
    value = _pick(layout, variant="value")
    ctx = drd.PaintContext(QFont(), QColor("#888888"), QColor("#ffffff"))
    rect = QRect(0, 0, 120, 24)

    label.prepare(rect, ctx, "文案", caption)
    assert label.widget.property("variant") == "caption"
    label.prepare(rect, ctx, "文案", value)
    assert label.widget.property("variant") == "value"


def test_caption_restyle_shows_up_in_pixels(demo, drd, pixels) -> None:
    """改样式表 → 画面必须变（不只是控件属性变了）。"""
    view, model = demo
    row0 = _rects(drd, view, model, 0)
    rect = row0[_pick(row0, variant="caption")]

    before = _ink_colors(pixels.grab(view), rect, "#ffffff")
    view.setStyleSheet(_CAPTION_RED_QSS)
    pixels.wait(150)
    after = _ink_colors(pixels.grab(view), rect, "#ffffff")

    assert "#6b6b6b" in before
    assert "#c00000" in after, f"新样式没画出来：{sorted(after)[:8]}"


def test_focus_rule_only_matches_the_editor(demo, drd, click, pixels) -> None:
    """``:focus`` 只属于真编辑器；被绘制的格子永远没有焦点边框。"""
    view, model = demo
    view.setStyleSheet(
        drd.DEMO_QSS + "\nQLineEdit:focus { border: 4px solid #FF0000; }\n"
    )
    pixels.wait(150)

    specs = _rects(drd, view, model, 0)
    rect = specs[_pick(specs, kind=drd.KIND_INPUT)]
    painted = _colors(pixels.grab(view), rect)
    assert not any(color.startswith("#ff") for color in painted), painted

    click(view.viewport(), rect.center())  # 开编辑器 → 它拿到焦点
    pixels.wait(150)
    assert any(
        color.startswith("#ff") for color in _colors(pixels.grab(view), rect)
    ), "编辑器拿到焦点后应该出现 focus 边框"


def test_separator_line_can_be_restyled(demo, drd, pixels) -> None:
    """分割线控件不带自带样式表，QSS 才盖得住它。"""
    view, _model = demo
    view.setStyleSheet(
        f'QFrame#{drd.SeparatorLine.LINE_NAME} {{ background-color: #00A000; }}'
    )
    model = drd.build_demo_model(len(drd.DEFAULT_LAYOUTS))
    view.setModel(model)
    pixels.wait(200)

    delegate = view.render_delegate
    for row, layout in enumerate(drd.DEFAULT_LAYOUTS):
        specs = [s for s in layout if s.kind == drd.KIND_SEPARATOR]
        if not specs:
            continue
        index = model.index(row, 0)
        rect = delegate.spec_rect(
            view.visualRect(index), specs[0], delegate.row_units(layout)
        )
        assert "#00a000" in _ink_colors(pixels.grab(view), rect, "#ffffff")
        return
    pytest.fail("默认布局里没有分割线，无法验证它能不能被 QSS 改色")
