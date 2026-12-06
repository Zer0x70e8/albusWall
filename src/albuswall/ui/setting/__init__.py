#
"""``albuswall.ui.setting`` —— 设置页的**被动视图**（栅格表单 + 搜索跳转 + 改值意图）。

一条边，两个方向
================

::

    presenter ──set_entries([SettingEntry, …])──▶ SettingView
              ◀──value_edited──────────────────┘

视图吃的是 :class:`~albuswall.ui.setting.entries.SettingEntry` 列表（纯数据），
自己不读配置、不认识配置器、不 import presenter / service —— 依赖方向仍然
是"视图在上游、presenter 在下游"（``tests/test_ui/test_layering.py`` 钉着这条线）。

模块分工
========

===========================  ==========================================
模块                           职责
===========================  ==========================================
``entries.py``                行数据 + 值的文本形态 + 段标题/顺序/键序 + 名字与说明
``kinds.py``                  组件决策层：声明的类型 → 渲染种类 / 组件约束
``rows.py``                   产出层：一条配置 → ``(data, layout)``；段 = 分组
``overrides.py``              单条设置的例外：点号名 → 计划 / 版位 / 最右一块真控件
``history.py``                撤销 / 重做栈（纯数据：两步一条记录，重放在 presenter）
``model.py``                  ``QAbstractListModel``：段标题 + 行，可筛选，收编辑提交
``grid_style.py``             表单表格的 QSS（视图 / 离屏组件 / 编辑器共用一份）
``render_mode.py``            渲染实现：``grab``（默认）/ ``offscreen`` / ``native``
``view.py``                   整页：页头 / 搜索框 / 表格 / 页脚
===========================  ==========================================

``kinds`` 是 ``rows`` 的**上游**：前者回答"这类值该用什么组件画"（拿类型名就能
单测），后者决定"摆在哪几列、值整理成什么形态"。绘制本身在
:class:`~albuswall.ui.widgets.delegate.dual_render_delegate.GridTable` 里 ——
本包不画像素。

``overrides`` 是那条线的**例外**，而且只认"哪一条"：命中的设置不走类型判断，
版位里还能留一块空地（``KIND_SLOT``）给视图摆真控件。表由认识业务的一侧注入
（``SettingView.set_row_overrides``）—— 本包自己不认识主题、也不认识 presenter。

``delegate.py`` 是上一版手绘两行文本的委托，**已停用**（无人引用），保留只为
留着当初那几条"为什么自己画 / 颜色取自哪档主题"的理由。

什么进表单
==========

全部**参与设置操作**的配置项（``ui`` / ``viewer`` / ``detail`` / ``log`` /
``import`` / ``thumbnail`` / ``source_trash`` / ``task`` / ``db`` / ``ipc`` /
``cli`` / ``path`` / ``files``），按段分组、段名做标题。只在文件里、由程序自己
读写的内部段（``window`` 界面状态）不进表单 —— 标准是
:data:`~albuswall.ui.setting.entries.INTERNAL_SECTIONS` 这一个元组。
``files``（资源文件名）曾经在这里，现在用路径格编辑（原文 + 浏览），所以放出来了。

路径型设置（``[path]`` / ``[files]`` / ``log.config`` / ``session_marker_path``）的
值编辑的是**原文**，不是解析后的绝对路径 —— 见
:func:`~albuswall.ui.setting.rows.browse_of` 与 ``kinds`` 里的路径格说明。

渲染走哪条路
============

设置页的格子是**离屏控件**（``dual_render_delegate``）。实测 ``QWidget::render()``
把离屏控件画进别人的 painter，在部分 Qt / 平台上**一个像素都不落**（而点开编辑后
的真编辑器正常），所以默认走 :data:`~albuswall.ui.setting.render_mode.DEFAULT_MODE`
= ``grab``：先 ``grab()`` 成 pixmap 再 ``drawPixmap``（按内容缓存）。

改值走哪条路
============

格子里的编辑器提交 → ``SettingListModel.setData`` → :attr:`SettingView.value_edited`
→ :class:`~albuswall.ui.presenter.settings_presenter.SettingsPresenter` →
``MainPresenter.update_settings``（校验 → 写内存 → 落盘 → 重读本页）。视图与模型
都**不**自己写配置；这条链没有第二条分支。

改错了怎么办：撤销 / 重做
=========================

栈住在 :mod:`albuswall.ui.setting.history`（纯数据）：一次成功的写入记一条
:class:`~albuswall.ui.setting.history.SettingEdit`，里面是**两步** —— 撤销一步、
重做一步（「设置为默认」撤销时要写回一个值、重做时要再发一次意图，两个方向不是
同一条路）。怎么重放是 presenter 的事（三条写路径各调各的），视图只把"用户按了
``U`` / ``Shift+U``"变成 :attr:`SettingView.undo_requested` /
:attr:`SettingView.redo_requested` 两个意图信号。
"""

from __future__ import annotations

from .delegate import SettingRowDelegate
from .entries import (
    INTERNAL_SECTIONS,
    KEY_ORDER,
    SECTION_ORDER,
    SECTION_TITLES,
    SETTING_DESCRIPTIONS,
    SETTING_LABELS,
    SettingEntry,
    filter_entries,
    format_value,
    group_entries,
    is_internal,
    key_rank,
    section_files,
    section_title,
    sort_key,
)
from .history import (
    HISTORY_LIMIT,
    KIND_DEFAULTS,
    KIND_RESETS,
    KIND_VALUE,
    EditStep,
    SettingEdit,
    SettingHistory,
)
from .grid_style import GRID_QSS
from .kinds import (
    DEFAULT_LIMITS,
    INT_LIMITS,
    ValuePlan,
    as_read_only,
    kind_for,
    label_spec,
    plan_for,
    value_spec,
)
from .model import (
    DataRole,
    EntryRole,
    HeaderCountRole,
    HeaderRole,
    LayoutRole,
    SettingHeader,
    SettingListModel,
)
from .overrides import RowOverride, RowOverrides, SlotFactory
from .render_mode import MODES, current_mode, install_grab_painter
from .rows import (
    FIELD_COUNT,
    FIELD_META,
    FIELD_NAME,
    FIELD_TITLE,
    FIELD_VALUE,
    META_COLS,
    NAME_COLS,
    VALUE_COLS,
    FormRow,
    SettingForm,
    current_value,
)
from .view import SettingView

__all__ = [
    "DataRole",
    "EntryRole",
    "FIELD_COUNT",
    "FIELD_META",
    "FIELD_NAME",
    "FIELD_TITLE",
    "FIELD_VALUE",
    "FormRow",
    "GRID_QSS",
    "HeaderCountRole",
    "HeaderRole",
    "DEFAULT_LIMITS",
    "EditStep",
    "HISTORY_LIMIT",
    "KIND_DEFAULTS",
    "KIND_RESETS",
    "KIND_VALUE",
    "KEY_ORDER",
    "INT_LIMITS",
    "INTERNAL_SECTIONS",
    "LayoutRole",
    "META_COLS",
    "RowOverride",
    "RowOverrides",
    "MODES",
    "NAME_COLS",
    "SECTION_ORDER",
    "SECTION_TITLES",
    "SETTING_DESCRIPTIONS",
    "SETTING_LABELS",
    "SettingEdit",
    "SettingEntry",
    "SettingHistory",
    "ValuePlan",
    "SettingForm",
    "SettingHeader",
    "SettingListModel",
    "SettingRowDelegate",
    "SettingView",
    "SlotFactory",
    "VALUE_COLS",
    "as_read_only",
    "current_mode",
    "current_value",
    "filter_entries",
    "format_value",
    "group_entries",
    "install_grab_painter",
    "is_internal",
    "key_rank",
    "kind_for",
    "label_spec",
    "plan_for",
    "section_files",
    "section_title",
    "sort_key",
    "value_spec",
]
