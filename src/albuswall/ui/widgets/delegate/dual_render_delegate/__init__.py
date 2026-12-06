# -*- coding: utf-8 -*-
"""``dual_render_delegate`` 子包：12 栅格 + 离屏渲染的子部件排版表格。

排版只有**一套基准线**（``geometry.check_layout`` 逐条检查）：说明槽恒为
``CAPTION_COLS`` 列、内容一直排到第 12 列、行内相邻件首尾相接、双栏的分割点
恒为 ``SPLIT_COL``。所以任意两份预设叠在一起，控制器的左右端点都重合。

**组件种类**（``GridSpec.kind``；加一种 = 写一个组件类 + 在
:func:`~.components.default_components` 里登记）:

=============  ===========================  ====================  ======================
kind           QT 控件                      值类型                点击行为
=============  ===========================  ====================  ======================
``label``      QLabel                       任意（转文本）        —
``input``      QLineEdit                    str                   开编辑器
``password``   QLineEdit(Password)          str                   开编辑器
``multiline``  QPlainTextEdit               str                   开编辑器
``number``     QDoubleSpinBox               int / float           开编辑器
``slider``     QSlider + 数值（复合）       int                   开编辑器，失焦提交
``combo``      QComboBox                    str（选项文本）       开编辑器
``candidate``  勾选框+下拉+输入（复合）     str（候选 / 自定义）  开编辑器
``radio``      QRadioButton 组（复合）      str（选项文本）       开编辑器，选中即提交
``check``      QCheckBox                    bool                  直接翻值（不开编辑器）
``color``      色值 + 可点色块（拾色）      str ``#RRGGBB``       开编辑器
``path``       路径 + 浏览按钮（复合）      str                   开编辑器
``raw_path``   原文 + ⇄预览 + 浏览（复合）  str                   开编辑器
``keyseq``     QKeySequenceEdit             str ``Ctrl+Q``        开编辑器
``slot``       空地（内容是视图摆的真控件）  —                     —
``separator``  1px 横线                     —                     —
=============  ===========================  ====================  ======================

**样式**：一份 QSS 就够 —— ``GridTable.setStyleSheet(...)`` 会同时下发给视图和
所有离屏渲染组件（含编辑器）。同一种 ``kind`` 的不同场合用 ``GridSpec.variant``
区分，QSS 用属性选择器定位::

    QLabel[variant="caption"] { color: #6B6B6B; }   # 字段名
    QLabel[variant="value"]   { color: #222222; }   # 只读值

模块分工：

``spec.py``         数据契约：``DataRole`` / ``LayoutRole`` / ``KIND_*`` / ``GridSpec``
``geometry.py``     栅格几何与布局体检：``row_units`` / ``spec_rect`` / ``check_layout``
``fields.py``       复合字段控件：滑块 / 候选 / 单选 / 颜色 / 路径 / 原文路径 / 分割线
``components.py``   组件注册表：``OffscreenComponent`` 及 16 个子类
``delegate.py``     ``DualRenderDelegate``（绘制 + 编辑目标 + 编辑器提交）
``view.py``         ``GridTable``（把点击翻译成「开编辑器 / 直接改值」）
``layouts.py``      16 份默认布局预设（一套基准线：说明槽 1 列 + 内容到底）
``demo.py``         演示数据 / 样式（``__main__`` 与测试共用）
``__main__.py``     启动流程（选平台 / 开窗 / 事件循环）；断言在测试里

运行演示（``__main__`` 只负责把窗口开起来）::

    python -m albuswall.ui.widgets.delegate.dual_render_delegate
    python -m albuswall.ui.widgets.delegate.dual_render_delegate --grid

断言由 ``tests/test_ui/widgets/delegate/test_dual_render_window.py`` 负责：它真的
把 ``__main__`` 的窗口开起来，再用 ``QTest`` 自动点。

名字按需解析（PEP 562，见 :mod:`albuswall.ui.widgets._lazy`），
所以 ``import dual_render_delegate`` 不会立刻把整棵 Qt 控件树拉起来。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..._lazy import install

# ============================================================
# 公开名 -> 定义它的模块（相对本包）
# ============================================================
_LAZY: dict[str, str] = {
    # ---- 数据契约 ----
    "DataRole": "spec",
    "LayoutRole": "spec",
    "GridSpec": "spec",
    "KINDS": "spec",
    "VARIANT_CAPTION": "spec",
    "VARIANT_FIELD": "spec",
    "VARIANT_VALUE": "spec",
    "VARIANT_GROUP": "spec",
    "ELIDE_RIGHT": "spec",
    "ELIDE_MIDDLE": "spec",
    "ELIDE_LEFT": "spec",
    "ELIDE_NONE": "spec",
    "KIND_LABEL": "spec",
    "KIND_INPUT": "spec",
    "KIND_PASSWORD": "spec",
    "KIND_MULTILINE": "spec",
    "KIND_NUMBER": "spec",
    "KIND_SLIDER": "spec",
    "KIND_COMBO": "spec",
    "KIND_CANDIDATE": "spec",
    "KIND_RADIO": "spec",
    "KIND_CHECK": "spec",
    "KIND_COLOR": "spec",
    "KIND_PATH": "spec",
    "KIND_RAW_PATH": "spec",
    "BROWSE_DIR": "spec",
    "BROWSE_FILE": "spec",
    "BROWSE_NAME": "spec",
    "KIND_KEYSEQ": "spec",
    "KIND_SLOT": "spec",
    "KIND_SEPARATOR": "spec",
    # ---- 几何 ----
    "GRID_COLS": "geometry",
    "CAPTION_COLS": "geometry",
    "SPLIT_COL": "geometry",
    "PAD": "geometry",
    "MARGIN": "geometry",
    "row_units": "geometry",
    "spec_rect": "geometry",
    "check_layout": "geometry",
    # ---- 绘制 / 编辑 ----
    "DualRenderDelegate": "delegate",
    "OffscreenComponent": "components",
    "LabelComponent": "components",
    "InputComponent": "components",
    "PasswordComponent": "components",
    "MultilineComponent": "components",
    "NumberComponent": "components",
    "SliderComponent": "components",
    "ComboComponent": "components",
    "CandidateComponent": "components",
    "RadioComponent": "components",
    "CheckComponent": "components",
    "ColorComponent": "components",
    "PathComponent": "components",
    "RawPathComponent": "components",
    "KeySeqComponent": "components",
    "SlotComponent": "components",
    "SeparatorComponent": "components",
    "PaintContext": "components",
    "as_offscreen_renderer": "components",
    "default_components": "components",
    "CLICK_EDITOR": "components",
    "CLICK_TOGGLE": "components",
    "CLICK_NONE": "components",
    # ---- 复合字段 ----
    "SeparatorLine": "fields",
    "FittedField": "fields",
    "SliderField": "fields",
    "CandidateField": "fields",
    "RadioField": "fields",
    "ColorField": "fields",
    "PathField": "fields",
    "RawPathField": "fields",
    "BrowseCallback": "fields",
    "choose_path": "fields",
    "choose_color": "fields",
    "ColorPick": "fields",
    # ---- 视图 ----
    "GridTable": "view",
    # ---- 默认布局 ----
    "DEFAULT_LAYOUTS": "layouts",
    "PRESET_INPUT": "layouts",
    "PRESET_INPUT_NOTE": "layouts",
    "PRESET_SPLIT": "layouts",
    "PRESET_STACKED": "layouts",
    "PRESET_TOGGLES": "layouts",
    "PRESET_CHOICES": "layouts",
    "PRESET_CANDIDATE": "layouts",
    "PRESET_SLOT": "layouts",
    "PRESET_RANGE": "layouts",
    "PRESET_RULES": "layouts",
    "PRESET_NOTES": "layouts",
    "PRESET_COLOR": "layouts",
    "PRESET_PATH": "layouts",
    "PRESET_RAW_PATH": "layouts",
    "PRESET_KEYSEQ": "layouts",
    "PRESET_SECRET": "layouts",
    "layout_at": "layouts",
    # ---- 演示 ----
    "DEMO_QSS": "demo",
    "row_data": "demo",
    "build_demo_model": "demo",
    "build_demo_view": "demo",
    "fill_slot_widgets": "demo",
}

__all__ = [
    "BROWSE_DIR",
    "BROWSE_FILE",
    "BROWSE_NAME",
    "CAPTION_COLS",
    "CLICK_EDITOR",
    "CLICK_NONE",
    "CLICK_TOGGLE",
    "CandidateComponent",
    "CandidateField",
    "CheckComponent",
    "ColorComponent",
    "ColorField",
    "ComboComponent",
    "DEFAULT_LAYOUTS",
    "DEMO_QSS",
    "DataRole",
    "DualRenderDelegate",
    "GRID_COLS",
    "GridSpec",
    "GridTable",
    "InputComponent",
    "KINDS",
    "KIND_CANDIDATE",
    "KIND_CHECK",
    "KIND_COLOR",
    "KIND_COMBO",
    "KIND_INPUT",
    "KIND_KEYSEQ",
    "KIND_LABEL",
    "KIND_MULTILINE",
    "KIND_NUMBER",
    "KIND_PASSWORD",
    "KIND_PATH",
    "KIND_RAW_PATH",
    "KIND_RADIO",
    "KIND_SEPARATOR",
    "KIND_SLIDER",
    "KIND_SLOT",
    "KeySeqComponent",
    "MARGIN",
    "LabelComponent",
    "LayoutRole",
    "MultilineComponent",
    "NumberComponent",
    "OffscreenComponent",
    "PAD",
    "PRESET_CANDIDATE",
    "PRESET_CHOICES",
    "PRESET_SLOT",
    "PRESET_INPUT",
    "PRESET_INPUT_NOTE",
    "PRESET_COLOR",
    "PRESET_PATH",
    "PRESET_RAW_PATH",
    "PRESET_KEYSEQ",
    "PRESET_SECRET",
    "PRESET_NOTES",
    "PRESET_RANGE",
    "PRESET_RULES",
    "PRESET_SPLIT",
    "PRESET_STACKED",
    "PRESET_TOGGLES",
    "PaintContext",
    "PasswordComponent",
    "PathComponent",
    "RawPathComponent",
    "SlotComponent",
    "PathField",
    "RawPathField",
    "RadioComponent",
    "RadioField",
    "SeparatorComponent",
    "SPLIT_COL",
    "FittedField",
    "SeparatorLine",
    "SliderComponent",
    "SliderField",
    "as_offscreen_renderer",
    "build_demo_model",
    "build_demo_view",
    "check_layout",
    "choose_path",
    "choose_color",
    "ColorPick",
    "ELIDE_LEFT",
    "ELIDE_MIDDLE",
    "ELIDE_NONE",
    "ELIDE_RIGHT",
    "VARIANT_CAPTION",
    "VARIANT_FIELD",
    "VARIANT_GROUP",
    "VARIANT_VALUE",
    "default_components",
    "fill_slot_widgets",
    "layout_at",
    "row_data",
    "row_units",
    "spec_rect",
]

if TYPE_CHECKING:  # pragma: no cover - 仅供 IDE / 类型检查器
    from .components import (
        CLICK_EDITOR,
        CLICK_NONE,
        CLICK_TOGGLE,
        CandidateComponent,
        CheckComponent,
        ColorComponent,
        ComboComponent,
        InputComponent,
        KeySeqComponent,
        LabelComponent,
        MultilineComponent,
        NumberComponent,
        OffscreenComponent,
        PaintContext,
        PasswordComponent,
        PathComponent,
        RawPathComponent,
        SlotComponent,
        RadioComponent,
        SeparatorComponent,
        SliderComponent,
        as_offscreen_renderer,
        default_components,
    )
    from .delegate import DualRenderDelegate
    from .demo import (
        DEMO_QSS,
        build_demo_model,
        build_demo_view,
        fill_slot_widgets,
        row_data,
    )
    from .fields import (
        CandidateField,
        ColorField,
        PathField,
        RawPathField,
        RadioField,
        SeparatorLine,
        SliderField,
        choose_path,
        choose_color,
    )
    from .geometry import (
        CAPTION_COLS,
        GRID_COLS,
        MARGIN,
        PAD,
        SPLIT_COL,
        check_layout,
        row_units,
        spec_rect,
    )
    from .layouts import (
        DEFAULT_LAYOUTS,
        PRESET_CANDIDATE,
        PRESET_CHOICES,
        PRESET_SLOT,
        PRESET_INPUT,
        PRESET_INPUT_NOTE,
        PRESET_COLOR,
        PRESET_PATH,
        PRESET_RAW_PATH,
        PRESET_KEYSEQ,
        PRESET_SECRET,
        PRESET_NOTES,
        PRESET_RANGE,
        PRESET_RULES,
        PRESET_SPLIT,
        PRESET_STACKED,
        PRESET_TOGGLES,
        layout_at,
    )
    from .spec import (
        KINDS,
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
        KIND_RAW_PATH,
        BROWSE_DIR,
        BROWSE_FILE,
        BROWSE_NAME,
        KIND_RADIO,
        KIND_SEPARATOR,
        KIND_SLIDER,
        KIND_SLOT,
        VARIANT_CAPTION,
        VARIANT_FIELD,
        VARIANT_GROUP,
        VARIANT_VALUE,
        ELIDE_LEFT,
        ELIDE_MIDDLE,
        ELIDE_NONE,
        ELIDE_RIGHT,
        DataRole,
        GridSpec,
        LayoutRole,
    )
    from .view import GridTable

install(__name__, globals(), _LAZY)
