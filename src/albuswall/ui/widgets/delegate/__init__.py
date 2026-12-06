# -*- coding: utf-8 -*-
"""委托与「真控件」混排的表格控件（``widgets.delegate``）。

这里放的是**自带排版能力的委托**：单元格里不画死一块内容，而是按一份布局
描述摆多个真实控件。目前只有一种：

``dual_render_delegate``
    12 栅格 + 离屏渲染。一格可以摆任意多个子部件（label / input / combo /
    candidate / check / slider / radio / color / path / raw_path / keyseq /
    multiline / slot / separator），
    平时把离屏控件 ``render()`` 进格子、点击时换成真编辑器，
    两边共用同一套几何与样式，所以点开编辑不跳位。

样式只有一处：``view.setStyleSheet(qss)`` 会转发给离屏渲染组件，``variant``
配合属性选择器区分同种控件的不同场合（详见子包文档）。

``slot`` 是个例外：那一格委托**什么都不画**，真控件由视图自己摆
（``view.set_slot_widget(index, spec, widget)``）—— 布局归委托、控件归视图，
"里面是什么东西"委托一概不问。

用法::

    from albuswall.ui.widgets.delegate import GridTable, GridSpec, DEFAULT_LAYOUTS

    view = GridTable()
    view.setModel(model)          # 每行的 DataRole / LayoutRole 决定内容和排版
    view.set_show_grid(True)      # 调试：把 12 栅格线画出来

也可以显式走子包（名字同 PEP 562 惰性解析）::

    from albuswall.ui.widgets.delegate import dual_render_delegate as drd
    drd.build_demo_view(drd.build_demo_model(20))

名字按需解析（见 :mod:`albuswall.ui.widgets._lazy`）：只取 ``GridSpec`` 就只
import ``spec.py``，不会把视图 / 委托一起拉起来。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .._lazy import install

# ============================================================
# 公开名 -> 定义它的模块（相对本包）
# ============================================================
_LAZY: dict[str, str] = {
    # ---- 数据契约 ----
    "DataRole": "dual_render_delegate.spec",
    "LayoutRole": "dual_render_delegate.spec",
    "GridSpec": "dual_render_delegate.spec",
    "KINDS": "dual_render_delegate.spec",
    "KIND_LABEL": "dual_render_delegate.spec",
    "KIND_INPUT": "dual_render_delegate.spec",
    "KIND_PASSWORD": "dual_render_delegate.spec",
    "KIND_MULTILINE": "dual_render_delegate.spec",
    "KIND_NUMBER": "dual_render_delegate.spec",
    "KIND_SLIDER": "dual_render_delegate.spec",
    "KIND_COMBO": "dual_render_delegate.spec",
    "KIND_CANDIDATE": "dual_render_delegate.spec",
    "KIND_RADIO": "dual_render_delegate.spec",
    "KIND_CHECK": "dual_render_delegate.spec",
    "KIND_COLOR": "dual_render_delegate.spec",
    "KIND_PATH": "dual_render_delegate.spec",
    "KIND_RAW_PATH": "dual_render_delegate.spec",
    "BROWSE_DIR": "dual_render_delegate.spec",
    "BROWSE_FILE": "dual_render_delegate.spec",
    "BROWSE_NAME": "dual_render_delegate.spec",
    "KIND_KEYSEQ": "dual_render_delegate.spec",
    "KIND_SLOT": "dual_render_delegate.spec",
    "KIND_SEPARATOR": "dual_render_delegate.spec",
    "VARIANT_CAPTION": "dual_render_delegate.spec",
    "VARIANT_FIELD": "dual_render_delegate.spec",
    "VARIANT_VALUE": "dual_render_delegate.spec",
    "VARIANT_GROUP": "dual_render_delegate.spec",
    "ELIDE_RIGHT": "dual_render_delegate.spec",
    "ELIDE_MIDDLE": "dual_render_delegate.spec",
    "ELIDE_LEFT": "dual_render_delegate.spec",
    "ELIDE_NONE": "dual_render_delegate.spec",
    # ---- 几何 ----
    "GRID_COLS": "dual_render_delegate.geometry",
    "PAD": "dual_render_delegate.geometry",
    "row_units": "dual_render_delegate.geometry",
    "spec_rect": "dual_render_delegate.geometry",
    "check_layout": "dual_render_delegate.geometry",
    # ---- 绘制组件 ----
    "DualRenderDelegate": "dual_render_delegate.delegate",
    "OffscreenComponent": "dual_render_delegate.components",
    "LabelComponent": "dual_render_delegate.components",
    "InputComponent": "dual_render_delegate.components",
    "PasswordComponent": "dual_render_delegate.components",
    "MultilineComponent": "dual_render_delegate.components",
    "NumberComponent": "dual_render_delegate.components",
    "SliderComponent": "dual_render_delegate.components",
    "ComboComponent": "dual_render_delegate.components",
    "CandidateComponent": "dual_render_delegate.components",
    "RadioComponent": "dual_render_delegate.components",
    "CheckComponent": "dual_render_delegate.components",
    "ColorComponent": "dual_render_delegate.components",
    "PathComponent": "dual_render_delegate.components",
    "RawPathComponent": "dual_render_delegate.components",
    "KeySeqComponent": "dual_render_delegate.components",
    "SlotComponent": "dual_render_delegate.components",
    "SeparatorComponent": "dual_render_delegate.components",
    "PaintContext": "dual_render_delegate.components",
    "as_offscreen_renderer": "dual_render_delegate.components",
    "default_components": "dual_render_delegate.components",
    "CLICK_EDITOR": "dual_render_delegate.components",
    "CLICK_TOGGLE": "dual_render_delegate.components",
    "CLICK_NONE": "dual_render_delegate.components",
    # ---- 复合字段 ----
    "SeparatorLine": "dual_render_delegate.fields",
    "FittedField": "dual_render_delegate.fields",
    "SliderField": "dual_render_delegate.fields",
    "CandidateField": "dual_render_delegate.fields",
    "RadioField": "dual_render_delegate.fields",
    "ColorField": "dual_render_delegate.fields",
    "PathField": "dual_render_delegate.fields",
    "RawPathField": "dual_render_delegate.fields",
    "BrowseCallback": "dual_render_delegate.fields",
    "choose_path": "dual_render_delegate.fields",
    "choose_color": "dual_render_delegate.fields",
    "ColorPick": "dual_render_delegate.fields",
    # ---- 视图 ----
    "GridTable": "dual_render_delegate.view",
    # ---- 默认布局 ----
    "PRESET_INPUT": "dual_render_delegate.layouts",
    "PRESET_INPUT_NOTE": "dual_render_delegate.layouts",
    "PRESET_SPLIT": "dual_render_delegate.layouts",
    "PRESET_STACKED": "dual_render_delegate.layouts",
    "PRESET_TOGGLES": "dual_render_delegate.layouts",
    "PRESET_CHOICES": "dual_render_delegate.layouts",
    "PRESET_CANDIDATE": "dual_render_delegate.layouts",
    "PRESET_SLOT": "dual_render_delegate.layouts",
    "PRESET_RANGE": "dual_render_delegate.layouts",
    "PRESET_RULES": "dual_render_delegate.layouts",
    "PRESET_NOTES": "dual_render_delegate.layouts",
    "PRESET_COLOR": "dual_render_delegate.layouts",
    "PRESET_PATH": "dual_render_delegate.layouts",
    "PRESET_RAW_PATH": "dual_render_delegate.layouts",
    "PRESET_KEYSEQ": "dual_render_delegate.layouts",
    "PRESET_SECRET": "dual_render_delegate.layouts",
    "DEFAULT_LAYOUTS": "dual_render_delegate.layouts",
    "layout_at": "dual_render_delegate.layouts",
    # ---- 演示 ----
    "DEMO_QSS": "dual_render_delegate.demo",
    "row_data": "dual_render_delegate.demo",
    "build_demo_model": "dual_render_delegate.demo",
    "build_demo_view": "dual_render_delegate.demo",
    "fill_slot_widgets": "dual_render_delegate.demo",
}

__all__ = [
    "BROWSE_DIR",
    "BROWSE_FILE",
    "BROWSE_NAME",
    "BrowseCallback",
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
    "dual_render_delegate",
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
    "VARIANT_CAPTION",
    "VARIANT_FIELD",
    "VARIANT_GROUP",
    "VARIANT_VALUE",
    "ELIDE_LEFT",
    "ELIDE_MIDDLE",
    "ELIDE_NONE",
    "ELIDE_RIGHT",
    "KeySeqComponent",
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
    "PathField",
    "RawPathField",
    "RadioComponent",
    "RadioField",
    "SlotComponent",
    "SeparatorComponent",
    "FittedField",
    "SeparatorLine",
    "SliderComponent",
    "SliderField",
    "as_offscreen_renderer",
    "build_demo_model",
    "build_demo_view",
    "fill_slot_widgets",
    "check_layout",
    "choose_path",
    "choose_color",
    "ColorPick",
    "default_components",
    "dual_render_delegate",
    "layout_at",
    "row_data",
    "row_units",
    "spec_rect",
]

if TYPE_CHECKING:  # pragma: no cover - 仅供 IDE / 类型检查器
    from . import dual_render_delegate
    from .dual_render_delegate.components import (
        CLICK_EDITOR,
        CLICK_NONE,
        CLICK_TOGGLE,
        CheckComponent,
        ColorComponent,
        CandidateComponent,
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
        RadioComponent,
        RawPathComponent,
        SlotComponent,
        SeparatorComponent,
        SliderComponent,
        as_offscreen_renderer,
        default_components,
    )
    from .dual_render_delegate.delegate import (
        DualRenderDelegate,
    )
    from .dual_render_delegate.demo import (
        DEMO_QSS,
        build_demo_model,
        build_demo_view,
        fill_slot_widgets,
        row_data,
    )
    from .dual_render_delegate.fields import (
        BrowseCallback,
        CandidateField,
        ColorField,
        PathField,
        RadioField,
        RawPathField,
        SeparatorLine,
        SliderField,
        choose_color,
        choose_path,
    )
    from .dual_render_delegate.geometry import (
        GRID_COLS,
        PAD,
        check_layout,
        row_units,
        spec_rect,
    )
    from .dual_render_delegate.layouts import (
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
    from .dual_render_delegate.spec import (
        DataRole,
        GridSpec,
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
        LayoutRole,
    )
    from .dual_render_delegate.view import (
        GridTable,
    )

#: 顶层子包（按名字导入也行：``from albuswall.ui.widgets.delegate import ...``）
_SUBPACKAGES: tuple[str, ...] = ("dual_render_delegate",)

install(__name__, globals(), _LAZY, _SUBPACKAGES)
