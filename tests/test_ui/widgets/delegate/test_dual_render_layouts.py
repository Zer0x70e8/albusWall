# test_dual_render_layouts: 默认布局 + 栅格几何（纯数据，不起窗口）。

"""``dual_render_delegate/layouts.py`` 与 ``geometry.py`` 不碰任何控件，所以
这里押的全是**可离线算准**的东西：

1. 每个默认布局都过体检，尤其是「说明 label 在左、内容在右」这条不变式；
2. 12 列等分 + PAD 内缩的像素换算是精确的（含四舍五入与跨行单位）；
3. 体检本身真的会报错 —— 否则第 1 条就是空转。

本目录可以单独跑：

    pytest tests/test_ui/widgets/delegate
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QRect

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 默认布局的名字（``getattr(drd, name)`` 就能取到）。
_PRESETS = (
    "PRESET_INPUT",
    "PRESET_INPUT_NOTE",
    "PRESET_SPLIT",
    "PRESET_STACKED",
    "PRESET_TOGGLES",
    "PRESET_CHOICES",
    "PRESET_CANDIDATE",
    "PRESET_SLOT",
    "PRESET_RANGE",
    "PRESET_RULES",
    "PRESET_NOTES",
    "PRESET_COLOR",
    "PRESET_PATH",
    "PRESET_RAW_PATH",
    "PRESET_KEYSEQ",
    "PRESET_SECRET",
)


# ------------------------------------------------------------------ 布局 --
@pytest.mark.parametrize("name", _PRESETS)
def test_default_layout_is_valid(drd, name: str) -> None:
    """每个默认布局都合规：不越界、不重叠、说明 label 不在最右边。"""
    layout = getattr(drd, name)
    assert layout, f"{name} 不能为空"
    assert drd.check_layout(layout) == ()


def test_presets_cover_every_component_kind(drd) -> None:
    """默认布局合起来必须把每一种组件都用上（加组件时别只加注册表）。"""
    used = {spec.kind for layout in drd.DEFAULT_LAYOUTS for spec in layout}
    assert used == set(drd.KINDS)


def test_default_layouts_are_distinct_and_cycled(drd) -> None:
    """默认布局至少三份、互不相同，且 ``layout_at`` 按行号循环取。"""
    layouts = drd.DEFAULT_LAYOUTS
    assert len(layouts) == len(_PRESETS)
    assert len(set(layouts)) == len(layouts)
    assert drd.layout_at(0) is layouts[0]
    assert drd.layout_at(len(layouts)) is layouts[0]
    assert drd.layout_at(-1) is layouts[-1]


@pytest.mark.parametrize("name", _PRESETS)
def test_caption_sits_on_the_left_of_its_row(drd, name: str) -> None:
    """有内容的那一行最左边必定是说明 label（「label 在左、内容在右」的强形式）。

    纯装饰行（整行只有分割线）不适用这条 —— 它没有说明文字可放。
    """
    layout = getattr(drd, name)
    for row in range(drd.row_units(layout)):
        band = [spec for spec in layout if spec.row <= row < spec.row + spec.h]
        captions = [s for s in band if s.kind == drd.KIND_LABEL and s.text]
        leftmost = min(band, key=lambda spec: spec.col)
        if not captions:
            assert leftmost.kind == drd.KIND_SEPARATOR, (
                f"行 {row} 既没有说明 label 也不是装饰行：{band}"
            )
            continue
        assert leftmost.col == 0, f"行 {row} 不是从第 0 列开始：{leftmost}"
        assert leftmost.kind == drd.KIND_LABEL, (
            f"行 {row} 最左边应是说明 label：{leftmost}"
        )
        assert leftmost.text, f"行 {row} 最左边的 label 应带静态文案：{leftmost}"


def test_label_variants_are_used(drd) -> None:
    """``label`` 只有一种 kind，靠 variant 分场合 —— 预设里必须真的用上。

    这正是「不拆多种 label、也能分别设样式」的前提：
    QSS 用 ``QLabel[variant="caption"]`` 这种属性选择器定位。
    """
    labels = [
        spec
        for layout in drd.DEFAULT_LAYOUTS
        for spec in layout
        if spec.kind == drd.KIND_LABEL
    ]
    assert labels
    missing = [spec for spec in labels if not spec.variant]
    assert not missing, f"这些 label 没写 variant：{missing}"
    used = {spec.variant for spec in labels}
    assert {"caption", "value", "group"} <= used, used


def test_every_caption_has_content_on_its_right(drd) -> None:
    """说明 label 右边一定还有部件（控件或只读文字）。"""
    for layout in drd.DEFAULT_LAYOUTS:
        for caption in (
            s for s in layout if s.kind == drd.KIND_LABEL and s.text
        ):
            right = [
                spec
                for spec in layout
                if spec is not caption
                and spec.row < caption.row + caption.h
                and caption.row < spec.row + spec.h
                and spec.col >= caption.col + caption.w
            ]
            assert right, f"{caption.text!r} 右边什么都没有"


# ------------------------------------------------------------------ 几何 --
def test_row_units(drd) -> None:
    """纵向单位数取 ``row + h`` 的最大值，空布局兜底 1。"""
    assert drd.row_units(()) == 1
    assert drd.row_units(drd.PRESET_INPUT) == 1
    assert drd.row_units(drd.PRESET_STACKED) == 2


def test_spec_rect_columns_and_padding(drd) -> None:
    """12 列等分：col 3 / w 3 落在第 300–600 像素，四边各缩进 PAD。"""
    spec = drd.GridSpec("name", 3, 0, 3, 1, drd.KIND_INPUT)
    rect = drd.spec_rect(QRect(0, 0, 1200, 36), spec, 1)
    assert rect == QRect(304, 4, 292, 28)


def test_spec_rect_second_row_unit(drd) -> None:
    """第 1 个纵向单位从单元格顶部往下 36px 开始（cell 高 72 = 2 单位）。"""
    spec = drd.GridSpec("desc", 3, 1, 9, 1, drd.KIND_LABEL, text="描述：")
    rect = drd.spec_rect(QRect(100, 50, 1200, 72), spec, 2)
    assert rect.top() == 90
    assert rect.height() == 28
    assert rect.left() == 100 + 300 + 4


def test_spec_rect_rounds_column_edges(drd) -> None:
    """800px / 12 列不是整数：边界靠 round()，相邻两格不能重叠也不能留缝。"""
    cell = QRect(0, 0, 800, 36)
    first = drd.spec_rect(
        cell, drd.GridSpec("a", 0, 0, 1, 1, drd.KIND_INPUT), 1, pad=0
    )
    second = drd.spec_rect(
        cell, drd.GridSpec("b", 1, 0, 1, 1, drd.KIND_INPUT), 1, pad=0
    )
    assert first.left() == 0
    assert first.right() + 1 == second.left() == 67
    assert second.right() + 1 == 133  # 第三条边界 round(2 * 800 / 12)


# ------------------------------------------------------------------ 体检 --
def test_check_layout_rejects_overlap(drd) -> None:
    layout = (
        drd.GridSpec("a", 0, 0, 6, 1, drd.KIND_INPUT),
        drd.GridSpec("b", 3, 0, 6, 1, drd.KIND_INPUT),
    )
    assert any("重叠" in issue for issue in drd.check_layout(layout))


def test_check_layout_rejects_overflow(drd) -> None:
    layout = (drd.GridSpec("a", 11, 0, 4, 1, drd.KIND_INPUT),)
    assert any("超出" in issue for issue in drd.check_layout(layout))


def test_check_layout_rejects_caption_on_the_right(drd) -> None:
    """label 跑到控件右边 —— 正是「描述放左边」要防的那种写法。"""
    layout = (
        drd.GridSpec("name", 0, 0, 6, 1, drd.KIND_INPUT),
        drd.GridSpec("name", 6, 0, 6, 1, drd.KIND_LABEL, text="名称："),
    )
    assert any("右边没有内容" in issue for issue in drd.check_layout(layout))


def test_check_layout_rejects_empty_layout(drd) -> None:
    assert drd.check_layout(()) == ("布局为空",)
