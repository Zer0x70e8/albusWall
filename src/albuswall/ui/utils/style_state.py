#
"""Qt 动态属性驱动的「样式状态」：让 QSS 选择器能选中控件的运行时状态。

界面里有不少**同一个控件、不同形态**的场景（详情页的浏览 / 编辑 / 整理、
按钮的普通 / 占位 / 危险态……）。Qt 的惯用做法不是每种形态造一个类，而是

1. 用 :meth:`QWidget.setProperty` 写一个动态属性（本项目统一叫 ``state``）；
2. 让样式表按属性选择器命中：``QFrame#DetailStatusBar[state="edit"] { … }``；
3. 改完属性后 **重新 polish**，否则样式表不会立刻重算（Qt 只在控件的
   polish 时机应用选择器）。

第 3 步是最容易漏的一步，所以收敛到这里：:func:`set_widget_state` 一次做完
「写属性 + 重算样式 + 重绘」。

注意两点：

* 动态属性**不是** ``Q_PROPERTY``：它不参与信号、不进元对象表，只供 QSS /
  程序读取；本模块也只管这一个用途；
* 样式表里的后代选择器依赖祖先的属性值，所以默认**递归**重算整棵子树
  （``#DetailStatusBar[state="organize"] #DetailStatusOrganizePage`` 这类
  写法需要有这一层）。

本模块不依赖任何业务层，只用 Qt。
"""

from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QWidget

__all__ = [
    "STATE_PROPERTY",
    "repolish",
    "set_widget_state",
    "widget_state",
]

#: 本项目用来表达「状态」的动态属性名（QSS 里写 ``[state="browse"]``）。
STATE_PROPERTY = "state"


def repolish(widget: QWidget, *, recursive: bool = True) -> None:
    """让 ``widget``（默认连同整棵子树）重新走一遍样式表计算并重绘。

    只做了 ``unpolish`` → ``polish``：不重建控件、不动布局，因此可以在
    ``setProperty`` 之后随手调用。
    """
    targets: list[QWidget] = [widget]
    if recursive:
        targets.extend(widget.findChildren(QWidget))
    for target in targets:
        style = target.style()
        style.unpolish(target)
        style.polish(target)
    widget.update()


def set_widget_state(
        widget: QWidget,
        state: Any,
        *,
        name: str = STATE_PROPERTY,
        recursive: bool = True,
) -> str:
    """把「状态」写进 ``widget`` 的动态属性，并立刻重算样式。

    :param widget: 目标控件。
    :param state: 状态值；``None`` 写成空串（等价于「没有状态」）。枚举成员
        自动取 :meth:`~enum.StrEnum.value`，其它值一律 ``str()``。
    :param name: 属性名，默认 :data:`STATE_PROPERTY`（``"state"``）。
    :param recursive: 是否连带子树一起重算（后代选择器需要）。
    :returns: 写入的属性值（字符串）。
    """
    value = "" if state is None else str(getattr(state, "value", state))
    widget.setProperty(name, value)
    repolish(widget, recursive=recursive)
    return value


def widget_state(widget: QWidget, *, name: str = STATE_PROPERTY) -> str:
    """读回 :func:`set_widget_state` 写进去的状态值（没有时为空串）。"""
    return str(widget.property(name) or "")
