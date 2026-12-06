#
"""本页的"单条设置例外"：目前是 ``ui.theme`` 那一行 —— 名字 │ 下拉 │ 按钮。

为什么住在 presenter 层
=======================

机制在 :mod:`albuswall.ui.setting.overrides`（视图层，只认数据），而这一条具体
例外要读**主题目录**（:mod:`albuswall.ui.presenter.theme`）—— 视图层不许 import
presenter（``tests/test_ui/test_layering.py`` 钉着），所以"哪一条设置特殊、特殊成
什么样"由本层决定，再把一张表交给视图::

    SettingsPresenter  ──default_overrides()──▶  SettingView.set_row_overrides()

视图只照着表干活：版位由表里的 ``RowOverride`` 给，最右边那块真按钮由
``slot_factory`` 造，摆在委托算出来的矩形上。视图不认识主题，本层也不画格子。

``ui.theme`` 这一行为什么是特殊的
==================================

它按类型判断也能过（``str`` + 候选 → 下拉），但那条路只能表达"值"。这一行还想
在旁边给一个**动作**：看一眼当前主题的样式表（要换肤 / 微调颜色，第一步就是打开
它）。动作不是值，所以不可能是 ``kinds`` 的一种；它是一块空地 + 一个真控件：:

    ui.theme    [default ▾]                                   [⋯]
                └── 值槽：下拉（委托画的，照旧可编辑）      └── 空地：真按钮

顺带把右侧灰注解（``str · ui.ini · default``）让给了值槽（``show_meta=False``），
于是按钮真的顶在最右一列 —— 注解仍然在按钮的 tooltip 里，信息没丢。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QUrl, Qt
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QToolButton, QWidget

from ..setting.grid_style import ROW_ACTION_NAME
from ..setting.kinds import ValuePlan
from ..setting.overrides import RowOverride, RowOverrides
from ..widgets.delegate import KIND_COMBO

if TYPE_CHECKING:  # pragma: no cover - 仅供类型检查器
    from ..setting.entries import SettingEntry

__all__ = [
    "ROW_ACTION_NAME",
    "THEME_SETTING",
    "ThemeRowButton",
    "default_overrides",
    "open_theme_style_sheet",
    "theme_style_sheet",
]

#: 特殊处理的那一条设置（点号名）。
THEME_SETTING = "ui.theme"

# ---------------------------------------------------------------------------
# 动作本身：打开当前主题的入口样式表
# ---------------------------------------------------------------------------
def theme_style_sheet() -> Path | None:
    """当前主题的入口样式表路径：**用户目录里的优先，没有就退回随包那份**。

    两种来源与主题解析同一条规矩（见 :mod:`albuswall.ui.presenter.theme`）：
    用户主题在 ``${path:theme}/<name>/`` 下，随包主题在 ``resources/themes/<name>/``。
    只是**推算**：文件不一定存在，找不到就返回 ``None``（不是错误 —— 用户还没
    做自己的主题就是常态）。
    """
    from .theme import (
        THEME_QSS_NAME,
        configured_theme,
        configured_theme_qss,
        themes_root,
    )

    user = configured_theme_qss()
    if user is not None and user.is_file():
        return user
    root = themes_root()
    if root is None:
        return None
    bundled = root / configured_theme() / THEME_QSS_NAME
    return bundled if bundled.is_file() else None


def open_theme_style_sheet() -> str:
    """用系统默认程序打开当前主题的样式表；返回打开的那个路径（没有 → 空串）。

    打开动作走 ``QDesktopServices``（"把这套主题交给用户的编辑器"），所以本函数
    在无桌面环境里只是返回空串 / 无事发生 —— 用例用 monkeypatch 盯它。
    """
    path = theme_style_sheet()
    if path is None:
        return ""
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))
    return str(path)


# ---------------------------------------------------------------------------
# 行尾那块真控件
# ---------------------------------------------------------------------------
class ThemeRowButton(QToolButton):
    """``ui.theme`` 那一行最右边的按钮：打开当前主题的样式表。

    它是**真控件**（视图摆在空地上），不是离屏渲染组件、也不是编辑器：
    委托不知道它存在，点它也不会选中 / 改写任何配置。想换成"任何东西"都是这里
    的事 —— 整个替换成自定义控件（甚至一条工具栏）即可，版位那边不用动。
    """

    def __init__(
        self,
        entry: "SettingEntry",
        parent: QWidget | None = None,
        action=None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(ROW_ACTION_NAME)
        self.setText("\u22ef")                       # ⋯
        self.setAutoRaise(True)
        # 不抢焦点：点完它焦点还留在表格 / 搜索框上，页面不会"跳一下"。
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(
            f"{entry.name}\n{entry.type_name} · {entry.file}\n"
            "打开这套主题的样式表"
        )
        self._action = action if action is not None else open_theme_style_sheet
        self.clicked.connect(self.run)

    def run(self) -> None:
        """执行动作（单独一个方法：用例可以直接调，不必造鼠标事件）。"""
        self._action()


# ---------------------------------------------------------------------------
# 例外表
# ---------------------------------------------------------------------------
def theme_plan(entry: "SettingEntry") -> ValuePlan:
    """``ui.theme`` 的值槽计划：**永远是下拉**，候选取这一行自己的。

    这就是"不走类型判断"的写法：类型判断在候选恰好两个时会给勾选框
    （见 :func:`~albuswall.ui.setting.kinds.kind_for`），而主题名用勾选框读不出
    "还有哪些可选"。候选仍由配置层给（``entry.choices``，来自主题目录的扫描），
    所以新丢进去一套主题，下次刷新就能选到。
    """
    return ValuePlan(
        KIND_COMBO,
        options=entry.choices,
        reason="下拉：主题名；候选由主题目录决定（这一行点名了组件，不走类型判断）",
    )


def make_theme_row_button(entry: "SettingEntry") -> QWidget:
    """``slot_factory``：造那一行最右边的真按钮。"""
    return ThemeRowButton(entry)


def default_overrides() -> RowOverrides:
    """本页现成的"特殊行"表。交给 :meth:`SettingView.set_row_overrides`。

    版位由 :class:`~albuswall.ui.setting.overrides.RowOverride` 描述，三段是
    ``名字 3 列 │ 值 8 列 │ 按钮 1 列``（注解槽让给值槽，按钮才顶到最右一列）。
    """
    return RowOverrides({
        THEME_SETTING: RowOverride(
            plan=theme_plan,
            slot_cols=1,
            show_meta=False,
            slot_factory=make_theme_row_button,
        ),
    })
