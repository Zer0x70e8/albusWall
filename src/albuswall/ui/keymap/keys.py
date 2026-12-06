#
"""按键身份：一个物理键 = 一个枚举成员，成员上挂着它的**全部写法**。

为什么需要这一层
================

Qt 的 PortableText 会自己归一一批写法（``ctrl+n`` → ``Ctrl+N``、``Delete`` →
``Del``、``Insert`` → ``Ins``、``Escape`` → ``Esc``），所以这些拼写**不需要**
别名——``canonical_sequence`` 在进本模块之前就把它们收敛掉了。

但有两组它**不**归一，而它们又确实是同一把物理键：

===============  ==========================================  ==============
物理按键          ``QKeySequence`` 认的写法                    按键事件转出的文本
===============  ==========================================  ==============
``Shift+Tab``    ``Shift+Tab`` / ``Backtab`` / ``Shift+Backtab``  ``Shift+Backtab``
主回车 / 小键盘回车  ``Enter`` / ``Return``（Qt 里是**两把键**）   ``Return`` / ``Enter``
===============  ==========================================  ==============

所以绑定表**按身份比**，不按文本比：两侧都先过 :func:`step_identity`。于是
配置里写 ``Shift+Tab``、用户按出来的却是 ``Shift+Backtab`` 也能对上；写
``Enter`` 的主回车与小键盘回车都能触发。

:class:`KeyAlias` 的成员因此有两类用途：

1. **真别名**：``RETURN``（Enter/Return）、``BACKTAB``（Shift+Tab 的三种写法）；
2. **分类锚点**：:data:`NAVIGATION_KEYS` / :data:`WIDGET_KEYS` 要能按「这是
   哪把键」判定让渡，那几把键得有名字（``LEFT`` / ``HOME`` / ``SPACE`` …）。
   它们没有第二写法，身份就是键名本身，枚举只是让集合可读。

用法
====

.. code-block:: python

    >>> KeyAlias.BACKTAB.aliases
    ('Backtab', 'Shift+Tab', 'Shift+Backtab')
    >>> KeyAlias.of("Shift+Tab") is KeyAlias.BACKTAB
    True
    >>> step_identity("Ctrl+Shift+Tab")
    (frozenset({'Ctrl', 'Shift'}), <KeyAlias.BACKTAB: 'Backtab'>)
    >>> step_identity("Ctrl+F")          # 没有别名的按键：身份就是键名
    (frozenset({'Ctrl'}), 'F')

身份的形状
==========

``(修饰键集合, KeyAlias | str)``：修饰键是 **frozenset**（顺序无意义），
按键是 :class:`KeyAlias` 成员（有别名 / 需要分类）或原始键名（``F11`` / ``A``
/ ``+`` 这类两样都不是的）。
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .sequence import KeySequence

__all__ = [
    "NAVIGATION_KEYS",
    "WIDGET_KEYS",
    "KeyAlias",
    "is_navigation_step",
    "is_widget_step",
    "key_alias_of",
    "sequence_identity",
    "split_step",
    "step_identity",
]


class KeyAlias(str, Enum):
    """一个物理键的身份；成员值取 Qt 自己的规范写法。

    只收录**需要身份**的键：有别名的那两组，加上 :data:`NAVIGATION_KEYS` /
    :data:`WIDGET_KEYS` 要按名字分类的那些。其余按键（``F11`` / ``A`` /
    ``+``）的身份就是键名本身，不进枚举。
    """

    ESCAPE = "Esc"
    TAB = "Tab"
    BACKTAB = "Backtab"
    RETURN = "Return"
    SPACE = "Space"
    HOME = "Home"
    END = "End"
    PAGE_UP = "PgUp"
    PAGE_DOWN = "PgDown"
    LEFT = "Left"
    RIGHT = "Right"
    UP = "Up"
    DOWN = "Down"

    @property
    def aliases(self) -> tuple[str, ...]:
        """这个键的全部写法（纯键名 + 带修饰键的写法，含成员值本身）。"""
        return _ALIASES_BY_KEY[self]

    @classmethod
    def of(cls, text: str) -> KeyAlias | None:
        """任意写法（``Return`` / ``Shift+Tab`` …）→ 成员；无身份的键返回 ``None``。"""
        return key_alias_of(text)


#: 键名 → 身份。键是**不带修饰键**的写法，值是对应的枚举成员。
#:
#: ``Delete`` / ``Insert`` / ``Escape`` / ``PageUp`` 这类拼写不在这里：前三个
#: 已被 Qt 归一成 ``Del`` / ``Ins`` / ``Esc``，``PageUp`` 则根本解析不出来
#: （见 :mod:`albuswall.ui.keymap.sequence`）。
_ALIAS_TO_KEY: dict[str, KeyAlias] = {
    "Esc": KeyAlias.ESCAPE,
    "Tab": KeyAlias.TAB,
    "Backtab": KeyAlias.BACKTAB,
    "Return": KeyAlias.RETURN,
    "Enter": KeyAlias.RETURN,
    "Space": KeyAlias.SPACE,
    "Home": KeyAlias.HOME,
    "End": KeyAlias.END,
    "PgUp": KeyAlias.PAGE_UP,
    "PgDown": KeyAlias.PAGE_DOWN,
    "Left": KeyAlias.LEFT,
    "Right": KeyAlias.RIGHT,
    "Up": KeyAlias.UP,
    "Down": KeyAlias.DOWN,
}

#: 带修饰键的**完整写法** → 身份。
#:
#: 这是「别名」最需要枚举的地方：Qt 把物理的 ``Shift+Tab`` 当成 ``Backtab``
#: 键，事件转出来是 ``Shift+Backtab``；配置文件里却常写 ``Shift+Tab``。
#: 三种写法在这里收成同一个身份。
_COMPOSITE_ALIASES: dict[str, tuple[frozenset[str], KeyAlias]] = {
    "Backtab": (frozenset({"Shift"}), KeyAlias.BACKTAB),
    "Shift+Tab": (frozenset({"Shift"}), KeyAlias.BACKTAB),
    "Shift+Backtab": (frozenset({"Shift"}), KeyAlias.BACKTAB),
}

#: 成员 → 它的全部写法（纯键名在前，完整写法在后，去重保序）。
_ALIASES_BY_KEY: dict[KeyAlias, tuple[str, ...]] = {
    member: tuple(dict.fromkeys(
        [name for name, mapped in _ALIAS_TO_KEY.items() if mapped is member]
        + [spelling for spelling, (_, mapped) in _COMPOSITE_ALIASES.items()
           if mapped is member]
    ))
    for member in KeyAlias
}

#: Qt PortableText 认的修饰键名（也是规范顺序）。
_MODIFIERS: tuple[str, ...] = ("Ctrl", "Shift", "Alt", "Meta")

#: 永远交给控件自己处理的键：焦点 / 光标 / 取消。
#:
#: 即使配置文件里把它们绑成了快捷键，也是**告警并忽略**——Tab 与方向键是
#: Qt 的焦点链，Esc 是窗口自己的层级（``Window.keyPressEvent``），抢过来
#: 会让整个键盘导航失效。
NAVIGATION_KEYS: frozenset[KeyAlias] = frozenset({
    KeyAlias.TAB,
    KeyAlias.BACKTAB,
    KeyAlias.LEFT,
    KeyAlias.RIGHT,
    KeyAlias.UP,
    KeyAlias.DOWN,
    KeyAlias.HOME,
    KeyAlias.END,
    KeyAlias.PAGE_UP,
    KeyAlias.PAGE_DOWN,
    KeyAlias.ESCAPE,
})

#: 控件自己的「激活 / 预览」键：焦点在 ``keymap_passthrough`` 控件或文本
#: 输入上时让渡出去（按钮点空格、网格快速预览、文本输入）。
WIDGET_KEYS: frozenset[KeyAlias] = frozenset({
    KeyAlias.SPACE,
    KeyAlias.RETURN,
})


def split_step(step: str) -> tuple[tuple[str, ...], str]:
    """把一步按键拆成 ``(修饰键元组, 键名)``。

    ``Ctrl+Shift+P`` → ``(("Ctrl", "Shift"), "P")``；
    ``Ctrl++`` → ``(("Ctrl",), "+")``（``+`` 本身就是那个键）；
    ``Ctrl+,`` → ``(("Ctrl",), ",")``。
    """
    parts = step.split("+")
    modifiers: list[str] = []
    index = 0
    while index < len(parts) and parts[index] in _MODIFIERS:
        modifiers.append(parts[index])
        index += 1
    return tuple(modifiers), "+".join(parts[index:])


def key_alias_of(step: str) -> KeyAlias | None:
    """一步按键（任意写法）→ :class:`KeyAlias`；没有身份时 ``None``。"""
    composite = _COMPOSITE_ALIASES.get(step.strip())
    if composite is not None:
        return composite[1]
    _, name = split_step(step)
    return _ALIAS_TO_KEY.get(name)


def step_identity(step: str) -> tuple[frozenset[str], KeyAlias | str]:
    """一步按键的**身份**：``(修饰键集合, KeyAlias | 键名)``。

    ``Shift+Tab`` / ``Shift+Backtab`` / ``Backtab`` 三者同一身份：
    Qt 把「Shift+Tab」当成 ``Backtab`` 键，物理按键与配置写法必须能对上。
    """
    composite = _COMPOSITE_ALIASES.get(step.strip())
    if composite is not None:
        return composite

    modifiers, name = split_step(step)
    mods = set(modifiers)
    alias = _ALIAS_TO_KEY.get(name)
    if alias is KeyAlias.BACKTAB:
        # Qt 的 Backtab 就是 Shift+Tab：补上 Shift，三种写法才对得上
        mods.add("Shift")
    elif alias is KeyAlias.TAB and "Shift" in mods:
        # 「Tab + Shift」与「Backtab」是同一个物理键
        alias = KeyAlias.BACKTAB
    key: KeyAlias | str = name if alias is None else alias
    return frozenset(mods), key


def sequence_identity(
        sequence: KeySequence,
) -> tuple[tuple[frozenset[str], KeyAlias | str], ...]:
    """整条序列（可能带和弦）的身份元组；和弦逐步给出。"""
    return tuple(step_identity(step) for step in sequence.chords)


def is_navigation_step(step: str) -> bool:
    """这一步是否是「永远归控件」的导航 / 取消键。"""
    return key_alias_of(step) in NAVIGATION_KEYS


def is_widget_step(step: str) -> bool:
    """这一步是否是控件的「激活 / 预览」键（空格 / 回车）。"""
    return key_alias_of(step) in WIDGET_KEYS
