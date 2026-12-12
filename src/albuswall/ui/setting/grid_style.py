#
"""设置表单表格的样式：**行的底色**与**控件的形态**分开管，各自只有一个来源。

两个坑（都是实测出来的，不是猜的）
==================================

**坑一：选中行的底色会被画两遍。** 委托自己用 ``palette.highlight()`` 铺一遍，
Qt 给 item 画背景时再用同一个角色铺一遍（实测：调色板 alpha 96 → 画面 alpha 156；
把两边都设成全透明 → 画面 alpha 0，证明就是这两笔，没有第三笔）。

主题那条 ``rgba(0,122,255,0.55)`` 叠两层 = 80%（``rgba(0,122,255,203)``），整行
变成一块浓稠蓝，压得文字看不清 —— 这就是"选中后被 view 的背景盖掉"的真身。

所以 :data:`SELECTION_COLOR` 的 alpha 按**目标观感反解**：:data:`SELECTION_COVERAGE`
是"最后想看到多少蓝"，除以 :data:`SELECTION_LAYERS` 层数才是要声明的值。改观看
感只动 ``SELECTION_COVERAGE`` 一个数。

**坑二：悬停行的底色不能交给主题。** 主题里没有 ``alternate-background-color``，
Qt 就用默认的 ``AlternateBase`` = ``(247,247,247)`` —— 一块**不透明的浅灰**直接
盖住整行，而文字是近白色，看起来就是"背景把内容盖掉了"。所以悬停底由
:func:`row_palette` 显式指定成一层很淡的白。

为什么行级三色不全部走 QSS
=========================

QSS 的 ``background`` / ``color`` 会映射到 item view 的调色板角色，但实测会被
主题（应用级样式表）里更宽的选择器覆盖成别的值。显式 ``setPalette`` 对那些主题
**没**声明的角色（``AlternateBase`` / ``Base``）有效，对声明了的（``Highlight``）
无效 —— 于是分工变成：**主题没声明的角色由调色板给，声明了的由下面这份 QSS 给**。
每个角色都只有一个来源，不会出现两份色值打架。

为什么一份 QSS 喂三处
====================

格子里的东西是**离屏控件**，它们不是视图的子控件，视图 QSS 到不了；点开编辑之后
换成真编辑器，又不该换一副长相。``GridTable.setStyleSheet`` 会把同一份字符串转发
给所有组件与编辑器 —— 所以这里只需要维护一个字符串。
"""

from __future__ import annotations

from PySide6.QtGui import QColor, QPalette

from ..widgets.delegate import SeparatorLine

__all__ = [
    "GRID_QSS",
    "ROW_ACTION_NAME",
    "ROW_HOVER",
    "ROW_PLAIN",
    "ROW_SELECTED",
    "SELECTION_ALPHA",
    "SELECTION_COLOR",
    "SELECTION_COVERAGE",
    "SELECTION_LAYERS",
    "TEXT",
    "TEXT_SELECTED",
    "row_palette",
]

#: 特殊行右端那个**动作按钮**的 ``objectName``。
#:
#: 它是视图摆进来的真控件（见 :mod:`albuswall.ui.setting.overrides` 与
#: :meth:`~albuswall.ui.setting.view.SettingView.set_row_overrides`），造它的
#: 代码在 presenter 层（``ui/presenter/settings_rows.py``）—— 两边共用这一个
#: 字符串：这边写 QSS，那边给控件命名。
ROW_ACTION_NAME = "SettingRowAction"

#: 普通行的底色：全透明 —— 页面面板的渐变（``#SettingSetting``）透出来。
ROW_PLAIN = QColor(0, 0, 0, 0)
#: 悬停行：一层很淡的白（够看出"鼠标在这一行"，又不压住文字）。
ROW_HOVER = QColor(255, 255, 255, 26)
#: 选中行的底色：**交给 QSS 画**（见文件头"坑一"），所以这里是全透明。
ROW_SELECTED = QColor(0, 122, 255, 0)
#: 普通行文字。
TEXT = QColor(238, 238, 238, 242)
#: 选中行文字（只影响调色板；值控件的颜色由 QSS 显式给）。
TEXT_SELECTED = QColor(255, 255, 255)

#: 选中行最终**看起来**的蓝色覆盖度（0..1）。调这个数就够，别去调 alpha。
SELECTION_COVERAGE = 0.36
#: 选中底会被画几遍：委托一次 + Qt 给 item 画背景一次（见文件头"坑一"）。
SELECTION_LAYERS = 2
#: 选中行底色要声明的 alpha：按"叠 N 层后正好是 SELECTION_COVERAGE"反解。
SELECTION_ALPHA = 1 - (1 - SELECTION_COVERAGE) ** (1 / SELECTION_LAYERS)
#: 选中行底色的实际色值：**只在这里出现一次**（``GRID_QSS`` 用它）。
SELECTION_COLOR = f"rgba(0, 122, 255, {SELECTION_ALPHA:.3f})"


def row_palette(base: QPalette | None = None) -> QPalette:
    """表格的调色板：行的底色 + 两种文字色，其余角色沿用 ``base``。

    委托从这份调色板取色（``Base`` 普通行 / ``AlternateBase`` 悬停行 /
    ``Highlight`` 选中行），格子里的离屏控件也吃它的文字色。``Highlight``
    留全透明是"不去掺和"：选中行的底色只认 :data:`SELECTION_COLOR` 那一条。
    """
    palette = QPalette(base) if base is not None else QPalette()
    palette.setColor(QPalette.ColorRole.Base, ROW_PLAIN)
    palette.setColor(QPalette.ColorRole.AlternateBase, ROW_HOVER)
    palette.setColor(QPalette.ColorRole.Highlight, ROW_SELECTED)
    palette.setColor(QPalette.ColorRole.HighlightedText, TEXT_SELECTED)
    for role in (
        QPalette.ColorRole.Text,
        QPalette.ColorRole.WindowText,
        QPalette.ColorRole.ButtonText,
    ):
        palette.setColor(role, TEXT)
    return palette


#: 表单表格的样式表（一次性 ``setStyleSheet`` 到 ``#SettingGrid`` 上，
#: ``GridTable`` 再转发给离屏渲染组件与编辑器）。
#:
#: 分段作用：
#:
#: ``QTableView``
#:     容器（透明底 / 无边框）+ **选中行的底色与文字色**（唯一来源，见文件头
#:     "坑一"）。普通行与悬停行的底色在 :func:`row_palette` 里。
#: ``QLineEdit`` / ``QPlainTextEdit`` / ``QComboBox`` / ``QDoubleSpinBox`` /
#: ``QKeySequenceEdit``
#:     值控件与它们的编辑器同款：透明底、无边框、显式文字色（不继承主题那条
#:     ``rgba(240,240,240,0.92)``，否则叠在浅色行底上会淡到看不见）；只有
#:     **真编辑器**会命中 ``:focus``（离屏渲染器没有焦点），于是"看起来的格子"
#:     和"点开后的输入框"只在焦点边框上不同。
#: ``QCheckBox``
#:     勾选框：透明底 + 同一档文字色。
#: ``QLabel[variant=...]``
#:     同一种 ``label`` 的三种场合：``caption``（字段名，压暗）、``group``
#:     （段标题，加粗着色）、``value``（只读值）。
#: ``QToolButton#SettingRowAction``
#:     特殊行最右边那个**真按钮**（不是离屏渲染组件：它是视图摆进来的子控件，
#:     所以视图的 QSS 直接命中它）。裸态、压暗，悬停才亮 —— 和格子里的值同一套
#:     视觉重量，不抢戏。
#: ``QFrame#dualSeparatorLine``
#:     段标题那条分隔线（分割线控件自己不带样式表，才盖得住）。
GRID_QSS = f"""
QTableView {{
    background: transparent;
    border: none;
    outline: none;
    selection-background-color: {SELECTION_COLOR};
    selection-color: #FFFFFF;
}}
QLineEdit, QPlainTextEdit, QComboBox, QDoubleSpinBox, QKeySequenceEdit {{
    background: transparent;
    border: none;
    padding: 0px;
    color: rgba(238, 238, 238, 242);
    selection-background-color: rgba(0, 122, 255, 180);
    selection-color: #FFFFFF;
}}
QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus,
QDoubleSpinBox:focus, QKeySequenceEdit:focus {{
    border: 1px solid rgba(0, 122, 255, 0.85);
    border-radius: 6px;
}}
/* 禁用的值控件（"可禁用数值格"取消勾选时）：明确灰掉，别让人以为那是个 0。 */
QLineEdit:disabled, QPlainTextEdit:disabled, QComboBox:disabled,
QDoubleSpinBox:disabled, QKeySequenceEdit:disabled {{
    color: rgba(140, 140, 140, 0.75);
}}
QCheckBox {{
    background: transparent;
    color: rgba(238, 238, 238, 242);
    padding-left: 2px;
}}
/* 勾选框的指示器：默认样式画出来是深灰小方块，在深色面板上几乎看不见
   （选中行蓝底上更看不见）。这里显式给它一个浅色描边 + 选中时填充。 */
QCheckBox::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid rgba(255, 255, 255, 0.45);
    border-radius: 4px;
    background: rgba(0, 0, 0, 0.28);
}}
QCheckBox::indicator:hover {{
    border: 1px solid rgba(120, 200, 255, 0.85);
}}
QCheckBox::indicator:checked {{
    background: rgba(0, 122, 255, 0.90);
    border: 1px solid rgba(150, 215, 255, 0.95);
}}
/* 已勾选的悬停 / 按下，以及三态里的"半选"：与主题 §1.7 的指示器四态同款，
   只是这里必须重写一遍 —— 本页的值控件都在离屏渲染里，收不到视图那层 QSS。 */
QCheckBox::indicator:checked:hover {{
    background: rgba(0, 122, 255, 1.0);
    border: 1px solid rgba(170, 225, 255, 0.98);
}}
QCheckBox::indicator:pressed {{
    background: rgba(255, 255, 255, 0.22);
    border: 1px solid rgba(0, 122, 255, 0.90);
}}
QCheckBox::indicator:indeterminate {{
    background: rgba(0, 122, 255, 0.55);
    border: 1px solid rgba(150, 215, 255, 0.85);
}}
QCheckBox::indicator:disabled {{
    background: rgba(0, 0, 0, 0.20);
    border: 1px solid rgba(255, 255, 255, 0.22);
}}
QCheckBox:disabled {{
    color: rgba(140, 140, 140, 0.75);
}}
QLabel[variant="caption"] {{
    color: rgba(178, 178, 178, 0.92);
    padding-left: 2px;
}}
/* 表单字段名：与 caption 同色，只是对齐方式不同（左对齐在代码里给，见
   LabelComponent._alignment）。分成两个变体是因为 caption 的右对齐属于
   "窄槽 + 短标签"的场合，表单槽宽是它的三四倍。 */
QLabel[variant="field"] {{
    color: rgba(178, 178, 178, 0.92);
    padding-left: 2px;
}}
QLabel[variant="group"] {{
    color: rgba(120, 200, 255, 0.95);
    font-weight: bold;
}}
QLabel[variant="value"] {{
    color: rgba(150, 150, 150, 205);      /* 右侧灰注解 */
    padding-left: 2px;
}}
QLabel[variant="dirty"] {{
    color: rgba(255, 205, 120, 235);      /* 有改动没落盘：琥珀色 */
    padding-left: 2px;
}}
/* 特殊行右端的动作按钮（视图摆进来的真控件，见 setting/overrides + 视图）。 */
QToolButton#{ROW_ACTION_NAME} {{
    background: transparent;
    border: none;
    color: rgba(150, 150, 150, 205);
    padding: 0px;
    font-size: 14px;
}}
QToolButton#{ROW_ACTION_NAME}:hover {{
    color: rgba(120, 200, 255, 0.95);
}}
QToolButton#{ROW_ACTION_NAME}:pressed {{
    color: rgba(255, 255, 255, 0.95);
}}
QFrame#{SeparatorLine.LINE_NAME} {{
    background-color: rgba(255, 255, 255, 0.14);
    border: none;
}}
"""
