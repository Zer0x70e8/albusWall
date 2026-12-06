#
"""三种键位值类型 —— **Qt 支持的那三种形态** —— 以及把它们注册进配置器。

三种形态就是 :class:`albuswall.ui.keymap.sequence.ShortcutKind` 的三条，没有
第四种，也不自己另立一套写法（Qt PortableText）：

======================  =========================  ========================
类型                     Qt 形态                     例子
======================  =========================  ========================
:class:`SingleKey`      ``ShortcutKind.SINGLE``    ``F5`` / ``Space``
:class:`Shortcut`       ``ShortcutKind.MODIFIED``  ``Ctrl+N`` / ``Ctrl+Shift+P``
:class:`KeyChord`       ``ShortcutKind.CHORD``     ``G, G`` / ``Ctrl+K, Ctrl+C``
======================  =========================  ========================

:data:`KeyBinding` 是「三种之一」的类型别名。每个类都是**对
:class:`~albuswall.ui.keymap.sequence.KeySequence` 的形态约束**：解析、规范化、
别名（``Del`` / ``Return`` / ``Ctrl++``）、和弦步数上限、拒绝「只有修饰键」——
全部沿用 :mod:`albuswall.ui.keymap.sequence` 那一份实现，这里一个字都不重写。

为什么在 ``ui`` 而不是 ``common``
================================

因为「合法性」的定义就在 Qt 这边：哪一种文本算合法键位，只有 ``QKeySequence``
说了算。于是值类型也只能长在 UI 上，随之而来的约束是：**配置器不许 import
Qt**，所以这些类型不能由 ``configue`` 自己解析——注册动作必须由界面层发起
（:func:`register_key_value_types`），读值时才走这里。这正好符合「词汇表属于
谁，谁登记」：界面认识键位，界面登记键位。

登记的是**名字**，因为注解到达配置器时是字符串
=================================================

本仓库的模块都在 ``from __future__ import annotations`` 下，``@configclass`` 收
到的注解因此是**字符串**（``"KeyBinding"``），配置器按名字去 namespace 的转换器
表里找。所以三个类名与三个 snake 名都登记，且指向同一批转换器::

    #: 注解写类名（字符串）—— 声明里真正走的那条
    zoom_in: KeyBinding = "Ctrl+0"

    #: 注解写 snake 名 —— 前向引用 / dict[str, "shortcut"] 这种写法
    keys: dict[str, "shortcut"] = "{}"

``KeyBinding`` 的转换器额外接受**空值**（``""`` / 全空白）：读出 ``None``，
表示「这一项不绑键」。三个具体类型保持严格——空值对它们没有意义。

登记买到的是什么（以及没买到什么）
====================================

这三种类型**自己就会解析**：构造即 ``KeySequence.parse``，所以直接把类型写在
注解上时，即使一个字都没登记也能工作 ——::

    get_value(ns, "ui.ini", ("ui", "step"), annotation=Shortcut)   # 不需要登记

``register_key_value_types`` 补的是另外三件事：

1. **字符串别名**（``"shortcut"`` / ``"single_key"`` / ``"key_chord"``）：给
   前向引用（``dict[str, "shortcut"]``）与「注解写名字」的写法用；
2. 语义上的**归属**：哪个 namespace 认识键位，是界面层说了算，而不是每个
   namespace 都默默会；
3. 一个**入口**：界面 boot 调一次，之后所有界面侧的配置行都能用它们。

用法
====

.. code-block:: python

    from albuswall.ui.keymap import register_key_value_types
    register_key_value_types(config_namespace)      # 界面 boot 已经替你调了

    @configclass(file="ui.ini", path="ui")
    class UiConf:
        grid_step: Shortcut = field(default="Ctrl+Right")
        quick_key: SingleKey = field(default="Space")
        chord: KeyChord = field(default="G, G")
        any_key: KeyBinding = field(default="F5")

注解写类（``Shortcut``）或写名字（``"shortcut"`` / ``"single_key"`` /
``"key_chord"``）都行；写错了形态是 ``ConversionError``，不是降级。

一对多：:class:`KeyBindings`
===========================

上面三个类型都是「**一个**键位」。**一组**键位是 :class:`KeyBindings`：一个
配置项挂多个键（一个动作一对多），空集合 = 显式解绑。写法沿用
:func:`~albuswall.ui.keymap.sequence.parse_sequences` 那一份约定，不另立一套：

- 单个键位文本：``"Ctrl+N"`` → 一个元素（``G, G`` 仍然是**一个**和弦）；
- JSON 数组文本：``'["F11", "Ctrl+Shift+F"]'`` → 两个元素；
- 空串 / ``"[]"`` → ``()``，表示**这一项不绑键**；
- 可迭代对象（元素是文本 / ``KeySequence`` / 三个类型的实例）。

元素仍然是三种形态之一，所以「一组键」不引入第四种形态，只是把已有的值收进
一个集合。INI 里写回的形式是 JSON 数组（``to_text()``），与 ``shortcuts.ini``
里一组键位的老写法一致。

不在本模块的三件事
==================

- **固定实参**（触发时传给命令的 args / kwargs）是
  :class:`albuswall.common.keymap.ShortcutRecord` 的事，与「值能不能被解析」
  无关；
- **命令 → 一组键** 的登记表（哪个命令的默认键是什么）是
  ``shortcuts.ini`` / ``[viewer]`` / ``[detail]`` 那几处声明的事；
- **设置页控件**由声明决定（``ui.setting.kinds`` / ``ui.setting.rows``）：单键类型名
  （``Shortcut`` / ``SingleKey`` / ``KeyChord`` / ``KeyBinding`` 及小写拼写）配
  **一个**键位格（``KIND_KEYSEQ``，按下去就录一个键）；``KeyBindings``（一组键）
  配**一行几个**键位格 —— 一条键一个格子，末尾再留一格录新键（见
  :meth:`albuswall.ui.setting.rows.SettingForm.key_row`）。所以"多条"不再退回
  JSON 文本框，两种写回都走本模块的转换器（``[]`` = 显式解绑）。
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Callable, TypeAlias

from albuswall.configue import DefaultNamespace, register_converter

from .errors import InvalidKeySequence
from .sequence import MODIFIERS, KeySequence, ShortcutKind, parse_sequences

__all__ = [
    "KEY_VALUE_TYPES",
    "KeyBinding",
    "KeyBindings",
    "KeyChord",
    "Shortcut",
    "SingleKey",
    "key_binding_of",
    "key_bindings_of",
    "parse_key_binding",
    "register_key_value_types",
]


def _key_of(sequence: KeySequence) -> str:
    """单步序列里的那个按键：去掉前导修饰键后的原样文本。

    从左边挑修饰键而不是 ``split("+")[-1]``：``Ctrl++``（加号键）与 ``Ctrl+,``
    （逗号键）的按键本身就是符号，从右边切会把它们切碎。
    """
    step = sequence.chords[0] if sequence.chords else ""
    tokens = step.split("+")
    while len(tokens) > 1 and tokens[0].strip() in MODIFIERS:
        tokens.pop(0)
    return "+".join(tokens)


def _require_kind(sequence: KeySequence, kind: ShortcutKind) -> None:
    """形态必须是注解要的那一种；否则报错并说明当前是什么形态。"""
    if sequence.kind is kind:
        return
    raise InvalidKeySequence(
        f"expected a {kind.value} key, got {sequence.kind.value}: "
        f"{sequence.text!r}"
    )


class _KeyValue:
    """三种键位值类型的共同行为：一个规范化的 :class:`KeySequence`。

    不是公开类型：它只保证三件事的实现只有一份——构造即规范化、``to_text``
    与 ``__str__`` 同源、``key`` / ``modifiers`` 两个派生视图的口径一致。形态
    校验留给子类的 ``__post_init__``（每个类自己要 ``ShortcutKind`` 的哪一条，
    是那一行唯一要说的话）。
    """

    __slots__ = ()

    sequence: KeySequence

    def __post_init__(self) -> None:
        # 文本也收：构造即规范化，等于 KeySequence.parse 的语义。
        object.__setattr__(self, "sequence", KeySequence.parse(self.sequence))

    @property
    def text(self) -> str:
        """规范化的 PortableText 文本（写回配置用的就是它）。"""
        return self.sequence.text

    @property
    def key(self) -> str:
        """单步序列里的按键部分；和弦是**第一步**的按键。"""
        return _key_of(self.sequence)

    @property
    def modifiers(self) -> frozenset[str]:
        """用到的修饰键集合（``Ctrl`` / ``Shift`` / ``Alt`` / ``Meta``）。"""
        return self.sequence.modifiers

    def to_text(self) -> str:
        """PortableText 写法，可直接写回 INI（``_writer.ini`` 对值取 ``str()``）。"""
        return self.sequence.text

    def __str__(self) -> str:
        return self.to_text()

    def __repr__(self) -> str:  # pragma: no cover - 调试可读性
        return f"{type(self).__name__}({self.sequence.text!r})"


@dataclass(frozen=True, slots=True)
class SingleKey(_KeyValue):
    """单按键：Qt 的 ``SINGLE`` 形态——**没有**修饰键的一步（``F5`` / ``G``）。"""

    sequence: KeySequence

    def __post_init__(self) -> None:
        super().__post_init__()
        _require_kind(self.sequence, ShortcutKind.SINGLE)

    @classmethod
    def from_text(cls, text: str | KeySequence) -> "SingleKey":
        """解析文本；不是单按键形态时抛 :class:`InvalidKeySequence`。"""
        return cls(KeySequence.parse(text))


@dataclass(frozen=True, slots=True)
class Shortcut(_KeyValue):
    """快捷键：Qt 的 ``MODIFIED`` 形态——**修饰键 + 一个键**（``Ctrl+N``）。"""

    sequence: KeySequence

    def __post_init__(self) -> None:
        super().__post_init__()
        _require_kind(self.sequence, ShortcutKind.MODIFIED)

    @classmethod
    def from_text(cls, text: str | KeySequence) -> "Shortcut":
        """解析文本；不是「修饰键 + 键」形态时抛 :class:`InvalidKeySequence`。"""
        return cls(KeySequence.parse(text))


@dataclass(frozen=True, slots=True)
class KeyChord(_KeyValue):
    """组合键：Qt 的 ``CHORD`` 形态——**多步**序列（``G, G`` / ``Ctrl+K, Ctrl+C``）。"""

    sequence: KeySequence

    def __post_init__(self) -> None:
        super().__post_init__()
        _require_kind(self.sequence, ShortcutKind.CHORD)

    @classmethod
    def from_text(cls, text: str | KeySequence) -> "KeyChord":
        """解析文本；不是多步和弦时抛 :class:`InvalidKeySequence`。"""
        return cls(KeySequence.parse(text))


#: 「三种之一」：注解写这个就等于「任意 Qt 支持的键位」。
KeyBinding: TypeAlias = SingleKey | Shortcut | KeyChord

#: 三种键位类型，顺序即文档顺序（单按键 → 快捷键 → 组合键）。
KEY_VALUE_TYPES: tuple[type, ...] = (SingleKey, Shortcut, KeyChord)


def _to_binding(value: Any) -> KeyBinding:
    """任意写法 → 三种形态之一（集合元素也走这一条，不做第二套解析）。"""
    binding = key_binding_of(value)
    if binding is None:                      # 空元素：调用方已经滤掉了
        raise InvalidKeySequence("empty key inside a key collection")
    return binding


def _dedupe(bindings: Iterable[KeyBinding]) -> tuple[KeyBinding, ...]:
    """去重且保持顺序：同一个键写两遍没有意义。"""
    out: list[KeyBinding] = []
    seen: set[str] = set()
    for binding in bindings:
        text = binding.to_text()
        if text in seen:
            continue
        seen.add(text)
        out.append(binding)
    return tuple(out)


@dataclass(frozen=True, slots=True)
class KeyBindings:
    """**一组**键位（一对多）：一个配置项挂多个键，空集合 = 显式解绑。

    写法见模块 docstring：单个键位文本 / JSON 数组文本 / 可迭代对象都收，
    元素仍然是三种形态之一（所以这里没有第四种形态，只是把值收进集合）。

    ::

        #: 注解写类名（字符串）—— ``[detail]`` / ``[viewer]`` 里真正走的那条
        next_asset: KeyBindings = '["Ctrl+Alt+N", "Ctrl+Right"]'
    """

    items: tuple[KeyBinding, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "items", _normalize_bindings(self.items))

    # ---- 构造 ----
    @classmethod
    def from_text(cls, text: "str | KeySequence | Iterable[Any]") -> "KeyBindings":
        """从文本 / 序列构造（空文本 → 空集合，不是错误）。"""
        return cls(_normalize_bindings(text))   # type: ignore[arg-type]

    @classmethod
    def empty(cls) -> "KeyBindings":
        """空集合（= 这一项不绑键）。"""
        return cls(())

    # ---- 读取 ----
    @property
    def bindings(self) -> tuple[KeyBinding, ...]:
        """集合里的键位（已规范化、已去重，保持书写顺序）。"""
        return self.items

    @property
    def texts(self) -> tuple[str, ...]:
        """集合里每个键位的 PortableText 文本。"""
        return tuple(binding.to_text() for binding in self.items)

    def __iter__(self):
        return iter(self.items)

    def __len__(self) -> int:
        return len(self.items)

    def __bool__(self) -> bool:
        """有没有键（``False`` = 显式解绑）。"""
        return bool(self.items)

    def __getitem__(self, index):
        return self.items[index]

    def __str__(self) -> str:
        return self.to_text()

    def to_text(self) -> str:
        """JSON 数组写法（写回 INI 用；空集合写 ``[]``）。"""
        return json.dumps(list(self.texts), ensure_ascii=False)

    def __repr__(self) -> str:  # pragma: no cover - 调试可读性
        return f"KeyBindings({self.to_text()})"


def _normalize_bindings(value: Any) -> tuple[KeyBinding, ...]:
    """任意写法 → ``(三种形态之一, ...)``：解析交给 :func:`parse_sequences`。

    ``parse_sequences`` 已经管住了「单值 / JSON 数组 / 空值 / 可迭代」四种写法
    与和弦边界，这里只做两件它不做的事：把元素升成三种形态之一；去重。
    """
    if isinstance(value, KeyBindings):
        return value.items
    if isinstance(value, _KeyValue):                  # 单个已解析的键位
        value = value.sequence
    elif isinstance(value, (list, tuple, set, frozenset)):
        value = [
            item.sequence if isinstance(item, _KeyValue) else item
            for item in value
        ]
    return _dedupe(_to_binding(item) for item in parse_sequences(value))

#: 形态 → 类型：解析结果的唯一去处（Qt 判形态，这里只是查表）。
_TYPE_OF_KIND: dict[ShortcutKind, type] = {
    ShortcutKind.SINGLE: SingleKey,
    ShortcutKind.MODIFIED: Shortcut,
    ShortcutKind.CHORD: KeyChord,
}

#: 类型 → 字符串别名：注解写类型或写名字都能解析到同一个转换器。
#:
#: 类名那一条是给 ``@configclass`` 用的：``from __future__ import annotations``
#: 让注解以字符串形式到达配置器，``"Shortcut"`` 这才是一个可解析的目标名。
_KEY_VALUE_NAMES: dict[type, tuple[str, ...]] = {
    SingleKey: ("SingleKey", "single_key"),
    Shortcut: ("Shortcut", "shortcut"),
    KeyChord: ("KeyChord", "key_chord"),
}

#: 「三种之一」的登记名：含空值语义（``""`` → ``None``），见
#: :func:`register_key_value_types`。
_KEY_BINDING_NAMES: tuple[str, ...] = ("KeyBinding", "key_binding")

#: 「一组键位」的登记名：空值语义是**空集合**（显式解绑），不是 ``None``。
_KEY_BINDINGS_NAMES: tuple[str, ...] = ("KeyBindings", "key_bindings")


def parse_key_binding(value: str | KeySequence | _KeyValue) -> KeyBinding:
    """把一段键位文本判成三种形态之一（已解析的值原样返回）。

    Qt 判形态，本函数只是把 ``ShortcutKind`` 翻译成类型——所以「哪种文本算
    合法」与绑定表用的是同一套规则，不存在两份判断。

    Raises:
        InvalidKeySequence: Qt 不认这个键位（空串、未知键名、只有修饰键、
            超过四步和弦）。
    """
    if isinstance(value, (SingleKey, Shortcut, KeyChord)):
        return value
    sequence = KeySequence.parse(value)
    return _TYPE_OF_KIND[sequence.kind](sequence)       # type: ignore[return-value]


def key_binding_of(value: Any) -> KeyBinding | None:
    """文本（或已解析的值）→ 三种键位类型之一；空文本 → ``None``（不绑键）。

    :func:`parse_key_binding` 的宽松入口：接受任何 ``str()`` 出来有意义的对象
    （例如从设置页控件里拿到的东西）。``None`` 是「这一项没配键」，不是错误。
    """
    if value is None or isinstance(value, (SingleKey, Shortcut, KeyChord)):
        return value
    text = str(value)
    if not text.strip():
        return None
    return parse_key_binding(KeySequence.parse(text))


def key_bindings_of(value: Any) -> KeyBindings:
    """任意写法 → :class:`KeyBindings`（空值 → 空集合，不是 ``None``）。

    :func:`key_binding_of` 的「一对多」版本：``""`` / ``"[]"`` / ``[]`` 都是
    「这一项不绑键」，读出来是空集合而不是 ``None`` —— 集合类型自己就能表达
    「空」，不需要再多一个 ``None`` 的语义。
    """
    if isinstance(value, KeyBindings):
        return value
    return KeyBindings(_normalize_bindings(value))


def _converter(kind: type) -> Callable[[Any], Any]:
    """某一种键位类型的转换器：先规范化解析，再要求**恰好**是这一种形态。"""

    def convert(value: Any) -> Any:
        binding = key_binding_of(value)
        if not isinstance(binding, kind):
            raise InvalidKeySequence(
                f"expected a {kind.__name__}, got {type(binding).__name__}: "
                f"{binding.to_text()!r}"
            )
        return binding

    return convert


def register_key_value_types(namespace: Any = None) -> None:
    """把三种键位值类型登记进 ``namespace``（默认 ``DefaultNamespace``）。

    登记两组 key，指向同一批转换器：类型本身（注解写 ``Shortcut``）与字符串
    别名（``"shortcut"`` / ``"single_key"`` / ``"key_chord"``，给前向引用和
    ``Literal`` 那种写名字的场景）。:data:`KeyBinding` 不必单独登记——配置器的
    联合分派会依次试三个成员，第一个接得住的就是答案。

    幂等（``register_converter`` 是 last-wins），界面 boot 阶段调用一次即可。

    Args:
        namespace: 目标 namespace；``None`` = :data:`DefaultNamespace`。传
            namespace 而不是全局登记，是因为转换器表**属于 namespace**：两个库
            的词汇表互不可见，这是 ``register_converter`` 的既定语义。
    """
    ns = DefaultNamespace if namespace is None else namespace
    for kind in KEY_VALUE_TYPES:
        converter = _converter(kind)
        register_converter(ns, kind, converter)
        for name in _KEY_VALUE_NAMES[kind]:
            register_converter(ns, name, converter)

    #: 「三种之一」多一个空值语义：``""`` 读出 ``None``（不绑键）。
    for name in _KEY_BINDING_NAMES:
        register_converter(ns, name, key_binding_of)
    register_converter(ns, KeyBinding, key_binding_of)

    #: 「一组键位」：空值读出**空集合**（显式解绑）。
    for name in _KEY_BINDINGS_NAMES:
        register_converter(ns, name, key_bindings_of)
    register_converter(ns, KeyBindings, key_bindings_of)
