# -*- coding: utf-8 -*-
"""默认布局：说明 label 在左、控件在右的几种常见排法。

所有预设共用**一套基准线**（:func:`~.geometry.check_layout` 会逐条检查），
这就是"一份表看起来是一份表"的全部来源：

* 说明文字（``kind="label"`` + 静态 ``text``）只从两个位置之一起：``col 0`` 或
  双栏的 ``SPLIT_COL``，宽度恒为 :data:`~.geometry.CAPTION_COLS` 列 —— 于是
  **所有控件的左端点都在同一条竖线上**；
* 内容一直排到第 12 列 —— 于是**所有行的右端点也在同一条竖线上**，没有"残行"；
* 同一行相邻的两个部件首尾相接，中间不留空洞 —— 行内的缝只有一种宽度；
* 一行要放两组时，分割点恒为 :data:`~.geometry.SPLIT_COL`（内容列正中）。

于是只有两种骨架（外加"上下两行"与"分组标题"两种结构行）::

    单栏  说明 0-1 │ 内容 1-12                     (1 + 11)
    双栏  说明 0-1 │ 内容 1-6 ‖ 说明 6-7 │ 内容 7-12   (1+5 ‖ 1+5)

说明文字用 ``variant`` 区分场合：``caption``（字段名）、``value``（只读值）、
``group``（分组标题，跨列、不属于说明槽）。它们都是 ``kind="label"``，样式由
QSS 的 ``QLabel[variant="..."]`` 决定，不必为每种外观再拆一个 ``kind``。

**一行只放一个"带按钮的控件"**：颜色（色块）、路径（浏览按钮）、快捷键（录制）
各占一行 —— 两个带按钮的控件挤在一行时，"哪个按钮属于哪个字段"很容易看错。

    PRESET_INPUT      名称：[input──────────────────────────]
    PRESET_INPUT_NOTE 名称：[input──────]  备注：[只读值────]
    PRESET_SPLIT      名称：[input──────]  备注：[input────]
    PRESET_STACKED    名称：[input──────────────────────────]
                      描述：[只读值────────────────────────]
    PRESET_TOGGLES    启用：[✓]            质量：[ 42 ]
    PRESET_CHOICES    模式：[自动 ▾]        方向：( )左 (•)中 ( )右
    PRESET_CANDIDATE  主题：[✓自定义] [深色 ▾] [深色（高对比）──]
    PRESET_SLOT       外部：[（这一格留给外面摆的真控件）──────]
    PRESET_RANGE      质量：[ 42 ]         音量：[───●────] 42
    PRESET_RULES      分组一 ──────────────────────────────────
    PRESET_NOTES      备注：[多行文本（占两个纵向单位）       ]
    PRESET_COLOR      主题色：[#3A7BD5                ■]
    PRESET_PATH       路径：[…/a.png                  …]
    PRESET_RAW_PATH   原文：[${path:cache}/a.png    ⇄ …]
    PRESET_KEYSEQ     快捷键：[Ctrl+Q                  ]
    PRESET_SECRET     口令：[••••••]        备注：[只读值────]
"""

from __future__ import annotations

from .geometry import CAPTION_COLS, GRID_COLS, SPLIT_COL
from .spec import (
    BROWSE_DIR,
    KIND_CANDIDATE,
    KIND_CHECK,
    KIND_COLOR,
    KIND_COMBO,
    KIND_INPUT,
    KIND_KEYSEQ,
    KIND_LABEL,
    KIND_MULTILINE,
    KIND_NUMBER,
    KIND_PASSWORD,
    KIND_PATH,
    KIND_RADIO,
    KIND_RAW_PATH,
    KIND_SEPARATOR,
    KIND_SLIDER,
    KIND_SLOT,
    VARIANT_CAPTION,
    VARIANT_GROUP,
    VARIANT_VALUE,
    GridSpec,
)

# ---- 唯一的一套基准线（别在这些数字之外再写别的 col/w）----------------
#: 说明槽：从 0 列起，宽度固定。
_CAPTION = CAPTION_COLS
#: 内容槽：紧跟说明槽。
_CONTENT = CAPTION_COLS
#: 双栏：第二栏的说明槽 / 内容槽（分割点恒为 SPLIT_COL）。
_HALF_CAPTION = SPLIT_COL
_HALF_CONTENT = SPLIT_COL + CAPTION_COLS
#: 单栏内容宽 / 双栏内容宽。
_W_FULL = GRID_COLS - CAPTION_COLS
_W_HALF = SPLIT_COL - CAPTION_COLS


def _caption(text: str, *, col: int = 0, row: int = 0, h: int = 1, field: str = ""):
    """一行左边的说明文字（宽度恒为 :data:`~.geometry.CAPTION_COLS`）。"""
    return GridSpec(
        field,
        col,
        row,
        _CAPTION,
        h,
        KIND_LABEL,
        text=text,
        variant=VARIANT_CAPTION,
    )


def _value(field: str, *, col: int, row: int = 0, h: int = 1, w: int = _W_HALF):
    """只读值（``variant="value"``）：跟随内容槽左缘，不参与编辑。"""
    return GridSpec(field, col, row, w, h, KIND_LABEL, variant=VARIANT_VALUE)


#: 最常见的一种：左侧说明 + 右侧占满剩余宽度的输入栏。
PRESET_INPUT: tuple[GridSpec, ...] = (
    _caption("名称：", field="name"),
    GridSpec("name", _CONTENT, 0, _W_FULL, 1, KIND_INPUT),
)

#: 说明 + 输入 + 同一行里带自己说明的只读补充（不给"没有名字的第二字段"）。
PRESET_INPUT_NOTE: tuple[GridSpec, ...] = (
    _caption("名称：", field="name"),
    GridSpec("name", _CONTENT, 0, _W_HALF, 1, KIND_INPUT),
    _caption("备注：", col=_HALF_CAPTION, field="extra"),
    _value("extra", col=_HALF_CONTENT),
)

#: 一行里两组「说明 + 控件」，像传统表单的左右两列。
PRESET_SPLIT: tuple[GridSpec, ...] = (
    _caption("名称：", field="name"),
    GridSpec("name", _CONTENT, 0, _W_HALF, 1, KIND_INPUT),
    _caption("备注：", col=_HALF_CAPTION, field="extra"),
    GridSpec("extra", _HALF_CONTENT, 0, _W_HALF, 1, KIND_INPUT),
)

#: 两个纵向栅格单位：上面一行是输入，下面一行是只读描述。
PRESET_STACKED: tuple[GridSpec, ...] = (
    _caption("名称：", field="name", h=1),
    GridSpec("name", _CONTENT, 0, _W_FULL, 1, KIND_INPUT),
    _caption("描述：", field="desc", row=1),
    _value("desc", col=_CONTENT, row=1, w=_W_FULL),
)

#: 勾选框 + 数值：勾选框只管"开 / 关"，称名交给左边的说明槽（不重复写一遍）。
PRESET_TOGGLES: tuple[GridSpec, ...] = (
    _caption("启用：", field="enabled"),
    GridSpec("enabled", _CONTENT, 0, _W_HALF, 1, KIND_CHECK),
    _caption("质量：", col=_HALF_CAPTION, field="quality"),
    GridSpec(
        "quality",
        _HALF_CONTENT,
        0,
        _W_HALF,
        1,
        KIND_NUMBER,
        limits=(0.0, 100.0),
        step=5.0,
    ),
)

#: 下拉 + 单选：两种「从固定集合里挑一个」。
PRESET_CHOICES: tuple[GridSpec, ...] = (
    _caption("模式：", field="mode"),
    GridSpec("mode", _CONTENT, 0, _W_HALF, 1, KIND_COMBO, options=("手动", "自动", "定时")),
    _caption("方向：", col=_HALF_CAPTION, field="direction"),
    GridSpec("direction", _HALF_CONTENT, 0, _W_HALF, 1, KIND_RADIO, options=("左", "中", "右")),
)

#: **默认候选 + 自定义**：一行里「勾选框 + 候选下拉 + 自定义输入」。
#:
#: 值就是一段文本（见 :data:`~.spec.KIND_CANDIDATE`）：等于候选之一 → 候选模式，
#: 否则 → 自定义模式。所以同一格既能"从固定几档里挑"，也允许自己写一段 ——
#: 这是"有默认值、但不必受限"的那类设置最常见的形状。勾选框右侧的文字来自
#: ``GridSpec.text``（缺省「自定义」）。
PRESET_CANDIDATE: tuple[GridSpec, ...] = (
    _caption("主题：", field="theme"),
    GridSpec(
        "theme",
        _CONTENT,
        0,
        _W_FULL,
        1,
        KIND_CANDIDATE,
        options=("跟随系统", "浅色", "深色"),
    ),
)

#: 数值 + 滑块：同一个量，两种手感（数值只在滑块右侧显示一次）。
PRESET_RANGE: tuple[GridSpec, ...] = (
    _caption("质量：", field="quality"),
    GridSpec(
        "quality",
        _CONTENT,
        0,
        _W_HALF,
        1,
        KIND_NUMBER,
        limits=(0.0, 100.0),
        step=5.0,
    ),
    _caption("音量：", col=_HALF_CAPTION, field="volume"),
    GridSpec("volume", _HALF_CONTENT, 0, _W_HALF, 1, KIND_SLIDER, limits=(0.0, 100.0), step=1.0),
)

#: 分组：**只有**「分组标题 + 到底的横线」，不放任何字段。
#: 标题在左、横线补满剩余列 —— 它是一条分隔行，不是一行字段。
PRESET_RULES: tuple[GridSpec, ...] = (
    GridSpec("", 0, 0, _CAPTION, 1, KIND_LABEL, text="分组一", variant=VARIANT_GROUP),
    GridSpec("", _CAPTION, 0, GRID_COLS - _CAPTION, 1, KIND_SEPARATOR),
)

#: 多行文本：说明和输入一起占两个纵向单位，高度自然翻倍。
PRESET_NOTES: tuple[GridSpec, ...] = (
    _caption("备注：", field="desc", h=2),
    GridSpec("notes", _CONTENT, 0, _W_FULL, 2, KIND_MULTILINE),
)

#: 颜色：一行只放这一个带按钮的控件（色块在内容列右端）。
PRESET_COLOR: tuple[GridSpec, ...] = (
    _caption("主题色：", field="accent"),
    GridSpec("accent", _CONTENT, 0, _W_FULL, 1, KIND_COLOR),
)

#: 路径：说明在左，右边是「路径 + 浏览按钮」（按钮贴内容列右端）。
PRESET_PATH: tuple[GridSpec, ...] = (
    _caption("路径：", field="target"),
    GridSpec("target", _CONTENT, 0, _W_FULL, 1, KIND_PATH),
)

#: 原文路径：说明在左，右边是「原文 + ⇄ 解析预览 + 浏览按钮」。
#:
#: 这一份模板同时服务**目录**和**文件**：点开的是哪种对话框由 ``GridSpec.browse``
#: 决定（见 :func:`~.fields.choose_path`），格子本身不变 —— 预设里给的是目录那种，
#: 因为原文路径最常见的用法就是配置目录。
PRESET_RAW_PATH: tuple[GridSpec, ...] = (
    _caption("原文：", field="target"),
    GridSpec("target", _CONTENT, 0, _W_FULL, 1, KIND_RAW_PATH, browse=BROWSE_DIR),
)

#: **空地**：说明在左，右边这一块委托不画，留给外面摆真控件。
#:
#: 布局这边只声明"这里有一块 11 列的地"（见 :data:`~.spec.KIND_SLOT`）；
#: 里面放什么由视图那一侧决定（:meth:`~.view.GridTable.set_slot_widget`）。
#: 没人往里摆东西时它就是一条空白行 —— 不会崩，也不会冒充某种控件。
PRESET_SLOT: tuple[GridSpec, ...] = (
    _caption("外部：", field=""),
    GridSpec("", _CONTENT, 0, _W_FULL, 1, KIND_SLOT),
)

#: 快捷键：说明在左，右边是键位录制框。
PRESET_KEYSEQ: tuple[GridSpec, ...] = (
    _caption("快捷键：", field="shortcut"),
    GridSpec("shortcut", _CONTENT, 0, _W_FULL, 1, KIND_KEYSEQ),
)

#: 口令：说明在左，右边是掩码输入；同一行再跟一组「说明 + 只读值」。
PRESET_SECRET: tuple[GridSpec, ...] = (
    _caption("口令：", field="secret"),
    GridSpec("secret", _CONTENT, 0, _W_HALF, 1, KIND_PASSWORD),
    _caption("备注：", col=_HALF_CAPTION, field="extra"),
    _value("extra", col=_HALF_CONTENT),
)

#: 所有默认布局，按顺序循环使用。
DEFAULT_LAYOUTS: tuple[tuple[GridSpec, ...], ...] = (
    PRESET_INPUT,
    PRESET_INPUT_NOTE,
    PRESET_SPLIT,
    PRESET_STACKED,
    PRESET_TOGGLES,
    PRESET_CHOICES,
    PRESET_CANDIDATE,
    PRESET_SLOT,
    PRESET_RANGE,
    PRESET_RULES,
    PRESET_NOTES,
    PRESET_COLOR,
    PRESET_PATH,
    PRESET_RAW_PATH,
    PRESET_KEYSEQ,
    PRESET_SECRET,
)
"""默认布局集合（:func:`layout_at` 就是在这上面取模）。"""


def layout_at(index: int) -> tuple[GridSpec, ...]:
    """按行号循环取一份默认布局（负数也安全）。"""
    return DEFAULT_LAYOUTS[index % len(DEFAULT_LAYOUTS)]
