# -*- coding: utf-8 -*-
"""栅格几何：把 :class:`GridSpec` 换算成像素矩形（纯函数，只用 QRect）。

这里没有任何控件，因此布局是否成立可以完全不依赖 Qt 应用对象来验证
（见 :func:`check_layout` 与 ``tests/test_ui/widgets/delegate``）。

约定::

    ┌──────────── cell_rect ───────────────────────────────┐
    │←MARGIN→┌─ col 0 ─┬─1─┬─2─┬ ... ┬─11─┐←─ MARGIN ────→│
    │        │ 说明槽1列 │    内容列到第 12 列  │          │
    │        └────────┴───┴───┴─────┴────┘                 │
    │  纵向按 row_units 等分成 N 个单位（h 是跨单位数）      │
    └──────────────────────────────────────────────────────┘

``MARGIN`` 缩单元格的边缘、``PAD`` 缩相邻两件之间的边，于是**外边距 = 行内缝**。
基准线（说明槽宽度、双栏分割点）也定义在这里，布局与体检都从这里取，不许
另写数字 —— 这是"一份表看起来是一份表"的唯一来源。
"""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import QRect

from .spec import KIND_LABEL, KIND_SEPARATOR, VARIANT_GROUP, GridSpec

#: 横向栅格数。
GRID_COLS = 12
#: 说明槽宽度（列）。所有说明文字都用这个宽度 —— 它是「一列到底」的唯一来源。
#:
#: 只占 1 列（8.3%）：字段名都是 2–5 个字（≤ 60px），槽内可用约 63px 就够；
#: 槽再宽也只会变成空余量（标签不会随槽变长）。真遇到更长的标签，把它改成 2
#: 即可 —— 布局与体检都从这一个常量取，不会散。
CAPTION_COLS = 1
#: 一行里放两组「说明 + 控件」时的分割点（内容列的正中）。
SPLIT_COL = GRID_COLS // 2
#: 子部件四周内边距（像素）；相邻两件各缩一次，于是行内的缝 = 2 * PAD。
PAD = 4
#: 单元格边缘到内容的距离。取 ``2 * PAD``：**外边距 = 行内缝**，
#: 内容既不会"撑满格子"，内部也不会比外面松。
MARGIN = 2 * PAD


def row_units(layout: Sequence[GridSpec] | None) -> int:
    """这份布局纵向需要几个栅格单位（至少 1）。"""
    return max((spec.row + spec.h for spec in layout or ()), default=1)


def spec_rect(
    cell_rect: QRect,
    spec: GridSpec,
    units: int,
    *,
    cols: int = GRID_COLS,
    pad: int = PAD,
    margin: int | None = None,
) -> QRect:
    """单元格内的像素矩形。

    四条边缩进两个量：**贴着单元格边缘的那一边**缩 ``margin``（默认等于
    ``pad``），**和别的子部件相邻的那一边**缩 ``pad``。于是相邻两件之间的缝
    = ``2 * pad``，而单元格到内容的距离 = ``margin``；默认两者相等，内容既不
    往外撑，内部也不比外面松。
    """
    margin = pad if margin is None else margin
    col_w = cell_rect.width() / cols
    row_h = cell_rect.height() / units
    x0 = cell_rect.left() + round(spec.col * col_w)
    x1 = cell_rect.left() + round((spec.col + spec.w) * col_w)
    y0 = cell_rect.top() + round(spec.row * row_h)
    y1 = cell_rect.top() + round((spec.row + spec.h) * row_h)
    dx0 = margin if spec.col == 0 else pad
    dx1 = margin if spec.col + spec.w >= cols else pad
    return QRect(x0, y0, x1 - x0, y1 - y0).adjusted(dx0, pad, -dx1, -pad)


def _rows_overlap(a: GridSpec, b: GridSpec) -> bool:
    return a.row < b.row + b.h and b.row < a.row + a.h


def _cols_overlap(a: GridSpec, b: GridSpec) -> bool:
    return a.col < b.col + b.w and b.col < a.col + a.w


def check_layout(
    layout: Sequence[GridSpec], *, cols: int = GRID_COLS
) -> tuple[str, ...]:
    """校验一份布局，返回问题清单（空元组 = 合规）。

    规则分两组。

    **几何**：越界 / 无面积 / 同一行内矩形重叠都不行；带 ``text`` 的说明性
    ``label`` 不能是一行里最右边的部件 —— 它右边必须有别的部件（控件或只读
    文字），也就是「说明 label 在左、内容在右」。

    **视觉基准线**（这三条才是「一份表看起来是一份表」的来源，缺了就会
    每份预设各自对齐）：

    * 说明槽只有一种宽度（:data:`CAPTION_COLS`）—— 控件的左端点连成一条线；
    * 每一行的内容都走到最右一列 —— 没有半路停下的"残行"；
    * 同一行相邻的两个部件首尾相接 —— 行内没有来路不明的空洞。
    """
    specs = tuple(layout)
    if not specs:
        return ("布局为空",)

    problems: list[str] = []
    for spec in specs:
        if spec.w < 1 or spec.h < 1:
            problems.append(f"{spec.field}: w/h 必须 >= 1（w={spec.w}, h={spec.h}）")
        if spec.col < 0 or spec.row < 0:
            problems.append(f"{spec.field}: col/row 不能为负")
        if spec.col + max(spec.w, 1) > cols:
            problems.append(f"{spec.field}: col+w={spec.col + spec.w} 超出 {cols} 列")

    for i, a in enumerate(specs):
        for b in specs[i + 1 :]:
            if _rows_overlap(a, b) and _cols_overlap(a, b):
                problems.append(f"{a.field} / {b.field}: 矩形重叠")

    for caption in (s for s in specs if s.kind == KIND_LABEL and s.text):
        # 「说明 label 在左边」= 它永远不是一行里最右边的东西：
        # 同一行必须还有别的部件从它的右边缘之后开始（控件或只读文字都算）。
        neighbours = (
            s
            for s in specs
            if s is not caption
            and _rows_overlap(caption, s)
            and s.col >= caption.col + caption.w
        )
        if not any(neighbours):
            problems.append(
                f"{caption.text!r}: 右边没有内容（说明 label 应在左、内容在右）"
            )

    problems.extend(_check_baselines(specs, cols))
    return tuple(problems)


def _check_baselines(specs: Sequence[GridSpec], cols: int) -> list[str]:
    """三条基准线检查（详见 :func:`check_layout` 的文档）。"""
    problems: list[str] = []

    for caption in (
        s
        for s in specs
        if s.kind == KIND_LABEL and s.text and s.variant != VARIANT_GROUP
    ):
        if caption.col not in (0, SPLIT_COL):
            problems.append(
                f"{caption.text!r}: 说明文字只能从第 0 列或第 {SPLIT_COL} 列起"
                f"（col={caption.col}）"
            )
        if caption.w != CAPTION_COLS:
            problems.append(
                f"{caption.text!r}: 说明槽宽 {caption.w} 列，应为 {CAPTION_COLS} 列"
                "（说明槽只有一种宽度，控件左端点才连得成一条线）"
            )

    bands: dict[int, list[GridSpec]] = {}
    for spec in specs:
        bands.setdefault(spec.row, []).append(spec)

    for row in sorted(bands):
        band = sorted(bands[row], key=lambda s: s.col)
        if all(s.kind == KIND_SEPARATOR for s in band):
            continue  # 纯装饰行（分隔线 / 分组标题之外的装饰）没有内容基准线
        right = max(s.col + s.w for s in band)
        if right != cols:
            problems.append(
                f"行 {row}: 内容右缘停在 {right} 列，应到 {cols} 列"
                "（内容不留悬空）"
            )
        for left, other in zip(band, band[1:]):
            if left.col + left.w != other.col:
                problems.append(
                    f"行 {row}: {left.field or left.kind} 与 "
                    f"{other.field or other.kind} 之间有 "
                    f"{other.col - (left.col + left.w)} 列空洞"
                )
    return problems
