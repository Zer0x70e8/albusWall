#
"""设置项的**组件决策层**：一条声明的类型 → 用哪个栅格组件画、**能不能改**。

为什么单独一层
=============

"类型是 ``bool``" 与 "这一格摆勾选框" 是两个决定：前者来自配置器的声明，后者是
本页的**展示策略**。把它压在绘制里（``if type_name == "bool": ...``）会有两个
后果：策略散在视图各处；想给它加单测就得先建 Qt 控件。

所以这里只做纯事（不 import QWidget、不认识 ``SettingEntry``）：

1. **声明 → 形状**（:func:`_shape_of`）：声明可能是类型对象、``typing`` 构造，
   也可能只是一个**名字字符串**（configue 允许注解写成名字，例如 ``"KeyBindings"``；
   ``from __future__ import annotations`` 的模块里**每个**注解都是字符串）——
   先把三种拼写归一成同一种形状；
2. **形状 → 计划**（:func:`plan_for`）：用哪个组件、能不能改、候选是什么、数值约束；
3. **计划 → 规格**（:func:`value_spec`）：版位（占几列）不在这里，由
   :mod:`albuswall.ui.setting.rows` 给。

"能不能改"不是保守做法，是**事实**
==================================

组件是通的，值却写不回去 —— 这两种情况都在现场出现过，所以只读不是保险，是事实：

* **容器**（``list[str]`` / ``dict[str, int]`` / ``tuple``）：值在格子里显示成
  ``["a", "b"]``（:func:`~albuswall.ui.setting.entries.format_value` 的写法），
  而配置器把文本按分隔符**拆元素**（``_split``）—— 原样写回会得到
  ``['["a"', ' "b"]']`` 这种脏数据；
* **名字解析不了的字符串声明**（``"Path"`` / ``"Decimal"`` —— 配置器只认小写的
  ``path`` / ``decimal``）：configue 的字符串注解先**按名字**查转换器，再按"成员
  全是内置名的类型表达式"读；两样都对不上就是一段读得回、写不回的文本 —— 写回必
  被拒（``InvalidSettingValue``），只弹一个报错；
* **``bytes`` / 未知构造器**：``repr`` 形态写不回 ``bytes``；不认识的构造器
  语义不明，给个编辑器只会换来一次失败。

复合表达式（``"Optional[bool]"`` / ``"int | None"`` / ``"Dict[str, int]"``）**不在**
只读之列：``from __future__ import annotations`` 让每个注解都是文本，配置器为这些
文本补了同一条表达式解析（见 :func:`_text_shape`），所以"声明写成文本"不再等于
"页面只能看"——同一种语义，对象写法和文本写法给同一个格子。

于是页面上一部分是"可改的格子"，一部分是"只读的值"（``KIND_LABEL`` +
``VARIANT_VALUE``，不可点、不开编辑器）。两者在同一列对齐，视觉上只差一份颜色。

几条产品决定（改这些等于改页面行为）
==================================

* ``int`` 用数值格，范围放宽到 32 位全幅 —— 配置里没有"数值范围"这类声明，
  默认的 ``0..99`` 会把真实值静默截断；
* ``float`` / ``Decimal`` 同样用数值格，**小数位跟着值走**（``0.25`` → 2 位、
  ``600.0`` → 整数位）；表示不了的值（科学计数法、超出精度、超出范围）由
  :func:`~albuswall.ui.setting.rows.numeric_plan` 退回文本 —— spinbox 会把
  ``0.5`` 显示成 ``0``，宁可不给数值格，也不能"编辑一次就改了值"；
* ``Optional[int]`` / ``Optional[float]`` 用**可禁用的数值格**
  （``KIND_NULLABLE_NUMBER``）：取消"启用"就是未设（``None``），因为数值格本身
  没有第三态；
* 固定候选按**数量**选控件：两个候选 = 勾选框（两态），三个以上 = 下拉。
  候选有两个来源而规则只有这一条 —— 声明在注解里的（``Literal[...]`` / 全文本
  值的 ``Enum``）与声明在**配置项**上的（``field(choices=...)``，见
  :mod:`albuswall.configue.choices`，经 ``SettingEntry.choices`` 进来）。两者
  只在"两个以上"时才用控件表达：注解只有一个值 = 那个值是**唯一合法值**（只读是
  对的），而配置项只有一个候选 = "现在没得挑"，格子仍按注解给控件（候选表随时
  会长：用户丢一套主题进目录、插件登记一个界面实现）；
* 数值格的排法和文本格**完全一致**（左对齐、无框、同一字号）：这一列是"一列
  对齐的值"，一半靠左一半靠右反而散（对齐那件事由
  :class:`~albuswall.ui.widgets.delegate.NumberComponent` 一处决定，渲染与编辑器
  共用，所以点开前后不会跳）；
* ``Optional[bool]`` 仍是勾选框：勾选框没有第三态，``None`` 显示成未勾选 ——
  这是"可选布尔"唯一能用的控件，代价写在用例里；
* **路径格编辑原文，不编辑解析后的路径**（``KIND_RAW_PATH``）：``[path]`` 的值是
  ``${path:preference}/theme`` 这种模板、``[files]`` 的值是 ``log_config.ini``
  这种相对名 —— 那些就是文件里真正的那段文本，替用户换算成绝对路径等于悄悄改掉
  设置的意思。所以格子里是原文，写回去也是原文（详见
  :mod:`albuswall.ui.setting.rows` 的浏览策略）；
* 单键类型（``Shortcut`` / ``SingleKey`` / ``KeyChord`` / ``KeyBinding`` 及它们的
  小写拼写）用**键位格**（按下去就录一个键）；
* ``KeyBindings``（一组键）用**一行几个**键位格：一条键一个格子、末尾再留一格录
  新键（见 :meth:`albuswall.ui.setting.rows.SettingForm.key_row`）。一个键位格
  录不下多条，而"多条"又不能拼成一行文本 —— 逗号是**和弦**分隔符，``G, G`` 是
  一个键位而不是两个。于是版位解决它，值仍然是那个 JSON 数组写法。
"""

from __future__ import annotations

import ast
import types
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePath
from typing import Any, Literal, Union, get_args, get_origin

from ..widgets.delegate import (
    BROWSE_FILE,
    KIND_CHECK,
    KIND_COMBO,
    KIND_INPUT,
    KIND_KEYSEQ,
    KIND_LABEL,
    KIND_NUMBER,
    KIND_RAW_PATH,
    VARIANT_CAPTION,
    VARIANT_VALUE,
    GridSpec,
)

__all__ = [
    "DEFAULT_LIMITS",
    "EXTERNAL_KINDS",
    "INT_LIMITS",
    "KIND_CHOICE",
    "KIND_NULLABLE_NUMBER",
    "ValuePlan",
    "as_read_only",
    "is_key_collection",
    "kind_for",
    "label_spec",
    "plan_for",
    "value_spec",
]

# ---- 本页自己注册的两种组件（本体见 :mod:`albuswall.ui.setting.fields`）--
#: 可禁用的数值格：勾上 = 有值，取消勾选 = 这个值就是 ``None``。
#: 共享的 delegate 包不认得它 —— 设置页把组件注册进委托的 ``components`` 表，
#: 于是"多一种控件"不需要改那个包（见 :func:`fields.install`）。
KIND_NULLABLE_NUMBER = "nullable_number"
#: 两候选的选择 = 一个勾选框（勾上 = 第二个候选）。候选多于两个时用下拉。
KIND_CHOICE = "choice"

#: 本页在共享包里新增的种类。
EXTERNAL_KINDS: tuple[str, ...] = (KIND_CHOICE, KIND_NULLABLE_NUMBER)

# ---- 形状（内部用语）--------------------------------------------------
#: 文本：原样显示、原样写回。
SHAPE_TEXT = "text"
#: 整数：数值格。
SHAPE_INT = "int"
#: 浮点（``float`` / ``Decimal`` / ``complex``）：数值格，小数位按值定。
SHAPE_FLOAT = "float"
#: 布尔：勾选框。
SHAPE_BOOL = "bool"
#: 路径：**原文** + 浏览（目录 / 文件由设置本身定）。
SHAPE_PATH = "path"
#: 单键键位：录制控件。
SHAPE_KEY = "key"
#: 一组键位（``KeyBindings``）：一条键一个键位格，条数由 rows 看值决定。
SHAPE_BINDINGS = "bindings"
#: 固定候选（``Literal`` / 全是文本值的 ``Enum``）：下拉。
SHAPE_OPTIONS = "options"
#: 容器：只读。
SHAPE_CONTAINER = "container"
#: 字节串：只读（repr 写不回）。
SHAPE_BYTES = "bytes"
#: ``None`` / ``NoneType``：只读。
SHAPE_NONE = "none"
#: 声明里没有类型（空注解 / 空名字）：按文本处理。
SHAPE_EMPTY = "empty"
#: 认不出的声明：只读。
SHAPE_UNKNOWN = "unknown"

#: 名字 → 形状。键要覆盖三种拼写：类型名（``Path``）、``typing`` 别名
#: （``List`` / ``Optional``）、configue 里**用名字登记转换器**的那些名字
#: （``"KeyBindings"`` 之类，见 ``albuswall.configue.bootstrap``）。
_NAME_SHAPES: dict[str, str] = {
    # 文本
    "str": SHAPE_TEXT,
    "Text": SHAPE_TEXT,
    "String": SHAPE_TEXT,
    # 浮点：小数位按**值**定（见 rows.numeric_plan），表示不了才退回文本
    "float": SHAPE_FLOAT,
    "Decimal": SHAPE_FLOAT,
    "decimal": SHAPE_FLOAT,
    "complex": SHAPE_FLOAT,
    # 数值
    "int": SHAPE_INT,
    "Int": SHAPE_INT,
    # 布尔
    "bool": SHAPE_BOOL,
    "Bool": SHAPE_BOOL,
    # 路径（pathlib 全家：PurePath / PosixPath / WindowsPath 都算路径格）
    "Path": SHAPE_PATH,
    "PurePath": SHAPE_PATH,
    "PosixPath": SHAPE_PATH,
    "PurePosixPath": SHAPE_PATH,
    "WindowsPath": SHAPE_PATH,
    "PureWindowsPath": SHAPE_PATH,
    "path": SHAPE_PATH,
    # 单键键位（见 albuswall.ui.keymap.value_types 的登记名）
    "Shortcut": SHAPE_KEY,
    "shortcut": SHAPE_KEY,
    "SingleKey": SHAPE_KEY,
    "single_key": SHAPE_KEY,
    "KeyChord": SHAPE_KEY,
    "key_chord": SHAPE_KEY,
    "KeyBinding": SHAPE_KEY,
    "key_binding": SHAPE_KEY,
    # 一组键位：条数只有值知道，先按"一条键"给键位格（rows 会按值收口）
    "KeyBindings": SHAPE_BINDINGS,
    "key_bindings": SHAPE_BINDINGS,
    # 字节串
    "bytes": SHAPE_BYTES,
    "bytearray": SHAPE_BYTES,
    # 空值
    "None": SHAPE_NONE,
    "NoneType": SHAPE_NONE,
    "none": SHAPE_NONE,
}

#: 容器名：一律只读（见模块文档"能不能改不是保守做法"）。
_CONTAINER_NAMES: frozenset[str] = frozenset({
    "list", "List", "set", "Set", "frozenset", "FrozenSet",
    "tuple", "Tuple", "dict", "Dict", "Mapping", "MutableMapping",
    "OrderedDict", "defaultdict", "Sequence", "MutableSequence",
    "Iterable", "Collection",
})

#: 可选 / 联合：成员逐个归一，没有 ``None`` 的那个成员说了算。
_UNION_NAMES: frozenset[str] = frozenset({"Optional", "Union"})
#: 固定候选。
_LITERAL_NAMES: frozenset[str] = frozenset({"Literal"})

#: configue **按名字**能配出转换器 / 工厂的那些名字：内置的
#: ``_NAMED_TARGETS``（小写标量 + 容器）加上项目自己登记的名字
#: （键位类型见 ``albuswall.ui.keymap.value_types``）。
#:
#: 字符串注解里出现的**每个**名字都得在这张表里；其余拼写（``"Path"`` /
#: ``"Decimal"`` / ``"Mapping[str, int]"`` …）配置器查不到 —— 写回必被拒。
#: 复合表达式里的 ``Optional`` / ``Literal`` / ``Dict`` 这类**语法关键字**不在这张
#: 表里，见 :data:`_STRUCTURE_NAMES`。
#: 这张表与配置器实际登记的那份由用例交叉验证（见 ``test_setting_kinds``）。
_SERVABLE_NAMES: frozenset[str] = frozenset({
    "str", "int", "float", "complex", "bool", "bytes",
    "decimal", "path", "none",
    "list", "tuple", "set", "frozenset", "dict",
    "Shortcut", "shortcut", "SingleKey", "single_key",
    "KeyChord", "key_chord", "KeyBinding", "key_binding",
    "KeyBindings", "key_bindings",
})

#: 复合表达式里**不由配置器按名字解析**的那几个：``Optional[X]`` / ``Union[...]`` /
#: ``Literal[...]`` 是语法，容器名（``Dict`` / ``List`` …）是 ``_CONTAINER_NAMES``
#: 的拼写。它们出现在表达式里不要求可写，形状自己会说话（容器照样只读）。
_STRUCTURE_NAMES: frozenset[str] = (
    _UNION_NAMES | _LITERAL_NAMES | _CONTAINER_NAMES
)

#: 名字没被登记成转换器时的原因模板。
_UNREGISTERED_NOTE = (
    "只读：%r 不是配置器认得的类型名（写回会被拒）")

#: ``X | Y`` 的两种 origin（``typing.Union`` 与 PEP 604 的 ``types.UnionType``）。
_UNION_ORIGINS: tuple[Any, ...] = (Union,) + (
    (types.UnionType,) if hasattr(types, "UnionType") else ()
)

#: 数值格的默认范围（栅格委托的缺省值，非数值种类原样带着）。
DEFAULT_LIMITS: tuple[float, float] = (0.0, 99.0)
#: 数值格的取值范围：32 位整数全幅（够装下所有"没有声明范围"的整数字段）。
INT_LIMITS: tuple[float, float] = (-2147483648.0, 2147483647.0)


@dataclass(frozen=True, slots=True)
class _Shape:
    """归一化后的"声明形状"：标量种类 + 可选的固定候选 + 是否带 ``None``。"""

    shape: str
    options: tuple[str, ...] = ()
    optional: bool = False
    #: 认不出时的原因（只进 :attr:`ValuePlan.reason`，不参与形状比较）。
    note: str = field(default="", compare=False)


@dataclass(frozen=True, slots=True)
class ValuePlan:
    """一条设置的**取值组件计划**：画什么、能不能改、候选与数值约束。"""

    kind: str
    """渲染种类（``KIND_*``；``KIND_LABEL`` = 只读显示）。"""

    options: tuple[str, ...] = ()
    """固定候选（只有 ``combo`` / ``radio`` 用）。"""

    limits: tuple[float, float] = DEFAULT_LIMITS
    """数值范围（只有 ``number`` / ``slider`` 用）。"""

    step: float = 1.0
    """数值步长。"""

    decimals: int = 0
    """小数位数（``0`` = 整数格）。"""

    target: str = ""
    """数值目标（``"int"`` / ``"float"``）—— 决定小数位要不要跟着值算。"""

    browse: str = ""
    """路径格的浏览按钮开哪种对话框：``"dir"`` / ``"file"`` / ``"name"``（空 = 文件）。

    一个种类服务目录与文件两种路径，区别只在这一格点开的是哪种对话框、以及选中的
    结果怎么写进原文（``"name"`` = 只写文件名，给 ``[files]`` 那种"会被模板拼进
    目录"的值）—— 所以它是**计划**的一部分（
    :func:`albuswall.ui.setting.rows.browse_of` 按设置是谁来定），而不是多一个
    ``KIND_*``。
    """

    resolved: str = ""
    """路径格的原文解析之后是什么（``${path:cache}/thumbs`` → ``/…/thumbs``）。

    路径格平时编辑**原文**，「⇄」用它做一眼预览。由 rows 按这一行的值填。
    """

    reason: str = ""
    """为什么这么定（一句人话：诊断、用例、日志都读它）。"""

    @property
    def read_only(self) -> bool:
        """只读：值只显示，没有编辑器、也不参与"点一下改值"。"""
        return self.kind == KIND_LABEL


# ---- 计划表（形状 → 计划）---------------------------------------------
_PLANS: dict[str, ValuePlan] = {
    SHAPE_EMPTY: ValuePlan(
        KIND_INPUT, reason="没有声明类型：值本来就是文本"),
    SHAPE_TEXT: ValuePlan(
        KIND_INPUT, reason="文本：原样显示、原样写回"),
    SHAPE_BOOL: ValuePlan(
        KIND_CHECK, reason="勾选框：点一下直接翻值"),
    SHAPE_INT: ValuePlan(
        KIND_NUMBER, limits=INT_LIMITS, step=1.0, decimals=0, target="int",
        reason="数值格：32 位全幅（配置里没有范围声明）"),
    SHAPE_FLOAT: ValuePlan(
        KIND_NUMBER, limits=INT_LIMITS, target="float",
        reason="数值格：小数位跟着值走，超出精度就退回文本"),
    SHAPE_PATH: ValuePlan(
        KIND_RAW_PATH, browse=BROWSE_FILE,
        reason="路径格：原文 + 浏览按钮（目录 / 文件由设置本身定）"),
    SHAPE_KEY: ValuePlan(
        KIND_KEYSEQ, reason="键位格：按下去就录一个键"),
    SHAPE_BINDINGS: ValuePlan(
        KIND_KEYSEQ,
        reason="键位格：一条键一个格子，末尾留一格录新键（见 rows.key_row）"),
    SHAPE_CONTAINER: ValuePlan(
        KIND_LABEL,
        reason="只读：容器值按分隔符拆分，文本写回会拆错元素"),
    SHAPE_BYTES: ValuePlan(
        KIND_LABEL, reason="只读：bytes 的 repr 写不回去"),
    SHAPE_NONE: ValuePlan(
        KIND_LABEL, reason="只读：声明的类型就是 None"),
    SHAPE_UNKNOWN: ValuePlan(
        KIND_LABEL, reason="只读：不认识的声明，写回只会换来一次报错"),
}

#: 带 ``None`` 时要换一种组件的形状：数值换成"可禁用"的数值格（禁用 = 未设）。
_OPTIONAL_PLANS: dict[str, ValuePlan] = {
    SHAPE_INT: ValuePlan(
        KIND_NULLABLE_NUMBER, limits=INT_LIMITS, target="int",
        reason="可禁用数值格：不勾'启用'就是未设（None）"),
    SHAPE_FLOAT: ValuePlan(
        KIND_NULLABLE_NUMBER, limits=INT_LIMITS, target="float",
        reason="可禁用数值格：不勾'启用'就是未设（None）"),
}

def _options_plan(options: tuple[str, ...]) -> ValuePlan:
    """固定候选的计划：**按候选数量**选控件（候选由声明给，不在这张常量表里）。

    * 一个候选 —— 没有可选的，只读；
    * 两个候选 —— 就是一个两态开关，勾选框比下拉少一步；
    * 三个以上 —— 下拉（候选再多也放得下）。
    """
    count = len(options)
    if count <= 1:
        return ValuePlan(
            KIND_LABEL, options=options,
            reason="只读：只有一个候选，没有可选的")
    if count == 2:
        return ValuePlan(
            KIND_CHOICE, options=options,
            reason=f"勾选框：两个候选（勾 = {options[-1]}，不勾 = {options[0]}）")
    return ValuePlan(
        KIND_COMBO, options=options,
        reason=f"下拉：{count - 2} 个以上候选，勾选框表示不了")


def _unknown_plan(shape: _Shape) -> ValuePlan:
    """认不出的形状 → 只读（``note`` 说清楚为什么认不出）。"""
    return ValuePlan(KIND_LABEL,
                     reason=shape.note or _PLANS[SHAPE_UNKNOWN].reason)


def as_read_only(plan: ValuePlan, reason: str) -> ValuePlan:
    """把一份计划降级成只读（值不在声明的候选里之类，见 rows 模块）。"""
    return ValuePlan(KIND_LABEL, reason=reason)


# ---- 声明 → 形状 ------------------------------------------------------
def _name_shape(name: str) -> _Shape:
    """名字（类型名 / 别名 / 登记的转换器名）→ 形状。"""
    key = (name or "").strip()
    if not key:
        return _Shape(SHAPE_EMPTY)
    if key in _CONTAINER_NAMES:
        return _Shape(SHAPE_CONTAINER)
    shape = _NAME_SHAPES.get(key)
    return _Shape(shape) if shape else _Shape(SHAPE_UNKNOWN)


def _merge_union(shapes: list[_Shape], optional: bool) -> _Shape:
    """联合成员归一：成员形状一致才认，不一致（``str | int``）当认不出。"""
    if not shapes:
        return _Shape(SHAPE_NONE, optional=True)
    head = shapes[0]
    if all(shape == head for shape in shapes[1:]):
        return _Shape(head.shape, options=head.options,
                      optional=optional or head.optional)
    return _Shape(SHAPE_UNKNOWN, optional=optional)


def _shape_of_object(annotation: Any) -> _Shape:
    """类型对象 / ``typing`` 构造 → 形状。"""
    if annotation is None:
        return _Shape(SHAPE_EMPTY)
    if isinstance(annotation, str):
        return _text_shape(annotation)
    origin = get_origin(annotation)
    if origin is Literal:
        return _Shape(SHAPE_OPTIONS,
                      options=tuple(str(value) for value in get_args(annotation)))
    if origin in _UNION_ORIGINS:
        members = get_args(annotation)
        optional = any(member is type(None) for member in members)
        return _merge_union(
            [_shape_of_object(member) for member in members
             if member is not type(None)],
            optional,
        )
    if origin is not None:                      # list[str] / dict[str, int] / ...
        return _name_shape(getattr(origin, "__name__", "") or
                           str(getattr(annotation, "_name", "")))
    if isinstance(annotation, type):
        try:
            if issubclass(annotation, Enum):
                # Enum 的构造器只认成员值：全是文本才画得成下拉，否则只读
                values = tuple(member.value for member in annotation)
                if values and all(isinstance(value, str) for value in values):
                    return _Shape(SHAPE_OPTIONS, options=values)
                return _Shape(SHAPE_UNKNOWN)
            if issubclass(annotation, bool):
                return _Shape(SHAPE_BOOL)
            if issubclass(annotation, PurePath):
                return _Shape(SHAPE_PATH)
            if issubclass(annotation, (bytes, bytearray)):
                return _Shape(SHAPE_BYTES)
            # str / int / float 的子类：配置器会用构造器转换（``MyStr(text)``），
            # 所以按父类型的组件处理（bool 已在上面挡掉，它是 int 的子类）。
            if issubclass(annotation, str):
                return _Shape(SHAPE_TEXT)
            if issubclass(annotation, int):
                return _Shape(SHAPE_INT)
            if issubclass(annotation, float):
                return _Shape(SHAPE_FLOAT)
        except TypeError:                       # 有些元类不给 issubclass 面子
            return _Shape(SHAPE_UNKNOWN)
        return _name_shape(annotation.__name__)
    name = getattr(annotation, "__name__", "")
    return _name_shape(str(name)) if name else _Shape(SHAPE_UNKNOWN)


def _node_name(node: ast.AST) -> str:
    """``Name`` / ``Attribute`` 节点 → 末段名字（``typing.Optional`` → ``Optional``）。"""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _is_none_node(node: ast.AST) -> bool:
    """这个节点是不是 ``None``（``Optional[X]`` / ``X | None`` 里的空值成员）。"""
    return isinstance(node, ast.Constant) and node.value is None


def _shape_of_union_nodes(
        nodes: tuple[ast.AST, ...], *, optional: bool = False,
) -> _Shape:
    """联合的成员节点 → 形状（去掉 ``None`` 成员，它只留一个 ``optional`` 标记）。

    ``optional`` 给 ``Optional[X]`` 用：那个 ``None`` 住在头上，不在参数里
    （``X | None`` 才是自己带一个 ``None`` 成员）。
    """
    return _merge_union(
        [_shape_of_node(node) for node in nodes if not _is_none_node(node)],
        optional or any(_is_none_node(node) for node in nodes),
    )


def _literal_text(node: ast.AST) -> str:
    """``Literal`` 里的一个候选 → 写回时要用的文本。"""
    if isinstance(node, ast.Constant):
        return str(node.value)
    return ast.unparse(node)


def _subscript_args(node: ast.Subscript) -> tuple[ast.AST, ...]:
    """下标里的参数列表（``Optional[int]`` → ``(Name('int'),)``）。"""
    inner = node.slice
    if isinstance(inner, ast.Tuple):
        return tuple(inner.elts)
    return (inner,)


def _shape_of_node(node: ast.AST) -> _Shape:
    """注解表达式的语法树 → 形状。"""
    if isinstance(node, (ast.Name, ast.Attribute)):
        return _name_shape(_node_name(node))
    if isinstance(node, ast.Constant):
        if node.value is None:
            return _Shape(SHAPE_NONE)
        return _name_shape(str(node.value))     # 旧式字符串注解：'"int"'
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        members = (node.left, node.right)
        return _shape_of_union_nodes(members)
    if isinstance(node, ast.Subscript):
        head = _node_name(node.value)
        if head in _UNION_NAMES:
            return _shape_of_union_nodes(
                _subscript_args(node), optional=head == "Optional")
        if head in _LITERAL_NAMES:
            return _Shape(SHAPE_OPTIONS,
                          options=tuple(_literal_text(arg)
                                        for arg in _subscript_args(node)))
        return _name_shape(head)                # list[str] / dict[str, int] → 容器
    return _Shape(SHAPE_UNKNOWN)


def _expression_names(node: ast.AST) -> list[str]:
    """注解表达式里出现的**名字**（``Optional[int]`` → ``["Optional", "int"]``）。

    只看 ``Name`` / ``Attribute``：常量的值（``None`` / ``"a"`` / ``1``）不是名字，
    ``X | Y`` 与 ``Dict[K, V]`` 的参数都要走一遍 —— 表达式里每个名字都得是配置器
    认得的，少一个就整条写不回去。
    """
    if isinstance(node, ast.Attribute):        # ``typing.Optional`` → Optional
        return [node.attr]
    if isinstance(node, ast.Name):
        return [node.id]
    if isinstance(node, ast.Subscript):
        return _expression_names(node.value) + _expression_names(node.slice)
    if isinstance(node, ast.Tuple):
        return [name for elt in node.elts for name in _expression_names(elt)]
    if isinstance(node, ast.BinOp):
        return _expression_names(node.left) + _expression_names(node.right)
    return []                                   # 常量 / 其它：没有名字


def _unservable_name(node: ast.AST) -> str:
    """表达式里第一个配置器不认的名字（全认得 → 空串）。"""
    for name in _expression_names(node):
        if name not in _SERVABLE_NAMES and name not in _STRUCTURE_NAMES:
            return name
    return ""


def _text_shape(text: str) -> _Shape:
    """**字符串注解** → 形状（配置器对同一段文本的读法是这层的依据）。

    ``from __future__ import annotations`` 让每个注解都以文本到达，所以"写法是
    字符串"本身说明不了什么，能说明问题的是**文本里有什么名字**：

    * 单个名字 —— configue 按名字查转换器 / 工厂，名字在
      :data:`_SERVABLE_NAMES` 里才可写；
    * 复合表达式（``"Optional[bool]"`` / ``"int | None"`` /
      ``"Dict[str, int]"``）—— configue 把文本当**类型表达式**读回来
      （``configue.resolver._annotation``），于是这里也按表达式归一：成员名字全认得
      就照常给形状（``Optional[bool]`` → 勾选框，与 ``bool | None`` 的对象写法
      一致），有一个不认得就整条只读。

    表达式只影响"哪些名字得认得"，不改变形状本身的策略：容器仍是只读（那是值
    显示与拆分的限制，跟注解怎么写无关）。
    """
    source = (text or "").strip()
    if not source:
        return _Shape(SHAPE_EMPTY)
    try:
        node = ast.parse(source, mode="eval").body
    except SyntaxError:
        return _Shape(SHAPE_UNKNOWN)
    if isinstance(node, (ast.Name, ast.Attribute)):
        name = _node_name(node)
        if name not in _SERVABLE_NAMES:
            return _Shape(SHAPE_UNKNOWN, note=_UNREGISTERED_NOTE % (name,))
        return _name_shape(name)
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return _text_shape(node.value)          # 旧式字符串注解："'int'"
    missing = _unservable_name(node)
    if missing:
        return _Shape(SHAPE_UNKNOWN, note=_UNREGISTERED_NOTE % (missing,))
    return _shape_of_node(node)


def _shape_of_expression(text: str) -> _Shape:
    """**只有展示名**时的宽松解析：把 ``type_name`` 当类型表达式读。

    和 :func:`_text_shape` 的差别是**证据不同**：这里手上只有
    ``SettingEntry.type_name``（``str(annotation)`` 的化名），不能据此断定"声明是
    配不出转换器的字符串"，所以 Optional / 容器这些构造照常认。真声明拿得到时
    必须先传 ``annotation``（``type_name`` 只是给用户看的）。
    """
    source = (text or "").strip()
    if not source:
        return _Shape(SHAPE_EMPTY)
    try:
        node = ast.parse(source, mode="eval").body
    except SyntaxError:
        return _Shape(SHAPE_UNKNOWN)
    return _shape_of_node(node)


def _shape_of(annotation: Any) -> _Shape:
    """声明 → 形状（字符串注解与对象注解在 :func:`_text_shape` 分岔）。"""
    if isinstance(annotation, str):
        return _text_shape(annotation)
    return _shape_of_object(annotation)


def _plan_of(shape: _Shape) -> ValuePlan:
    """形状 → 计划（``None`` 成员只对个别形状有用，见 :data:`_OPTIONAL_PLANS`）。"""
    if shape.shape == SHAPE_OPTIONS:
        if not shape.options:
            return _unknown_plan(shape)
        return _options_plan(shape.options)
    if shape.shape == SHAPE_UNKNOWN and shape.note:
        return _unknown_plan(shape)
    plan = _PLANS.get(shape.shape, _PLANS[SHAPE_UNKNOWN])
    if not shape.optional:
        return plan
    return _OPTIONAL_PLANS.get(shape.shape, plan)


# ---- 对外 ------------------------------------------------------------
def plan_for(
        annotation: Any = None,
        type_name: str = "",
        options: tuple[str, ...] = (),
) -> ValuePlan:
    """一条声明的类型（和它的候选）→ :class:`ValuePlan`。

    ``annotation`` 是声明本身（类型对象 / ``typing`` 构造 / 名字字符串）；
    拿不到它时（只有展示用的名字）退回解析 ``type_name``。

    ``options`` 是**声明的候选**（``field(choices=...)`` 的当下答案，已落成文本），
    来自 :attr:`~albuswall.ui.setting.entries.SettingEntry.choices`。两个以上时它
    **优先于注解**：注解只说"这是个 ``str``"（文本框），候选说的是"这个 ``str``
    能取哪几个值"（下拉 / 两态勾选），后者才是选择器的依据。

    只剩一个（或一个都没有）时**不接管**，照注解的日常形状走，两条理由：

    * 候选是**提示**、而且常常是**动态**的（随包主题 + 用户主题目录、以后插件
      登记的界面实现）。"现在只有一个"是"现在没得挑"，不是"只许这一个" —— 把它
      锁成只读（``KIND_LABEL``）会让一个马上就会变长的候选表看起来是坏的；
    * 真要"只许这一个"，该写在**注解**里（``Literal["builtin"]`` / 单值 ``Enum``），
      那仍然按 :func:`_options_plan` 给只读。

    空元组同理：配置器不拦"不在候选里的值"，界面也不该因为候选暂时是空的就锁格子。
    """
    if len(options) > 1:
        return _options_plan(options)
    shape = _shape_of(annotation)
    if annotation is None and type_name:
        # 只有展示名：当类型表达式读（见 _shape_of_expression 关于证据的说明）
        shape = _shape_of_expression(type_name)
    return _plan_of(shape)


def kind_for(
        type_name: str = "",
        annotation: Any = None,
        options: tuple[str, ...] = (),
) -> str:
    """:func:`plan_for` 的简写：只要组件种类。"""
    return plan_for(annotation, type_name, options).kind


def is_key_collection(
        annotation: Any = None,
        type_name: str = "",
) -> bool:
    """这条声明是「一**组**键位」（``KeyBindings``）还是「一个键位」。

    两者都画成键位格（:data:`SHAPE_KEY` / :data:`SHAPE_BINDINGS` 都落
    ``KIND_KEYSEQ``），差别只在**写回什么**：

    * 一组键位 → 绑定表里的 JSON 数组（``["Left", "H"]``），空格子就是"去掉这个键"；
    * 一个键位（``Shortcut`` / ``SingleKey`` / ``KeyChord`` / ``KeyBinding``）→
      那一条键的文本，多出来的格子没有意义（写了也只会被转换器拒掉）。

    判据与 :func:`plan_for` 同源（``annotation`` 优先，只有展示名时才读
    ``type_name``），不另立一套。
    """
    shape = _shape_of(annotation)
    if annotation is None and type_name:
        shape = _shape_of_expression(type_name)
    return shape.shape == SHAPE_BINDINGS


def value_spec(
        plan: ValuePlan,
        field: str,
        *,
        col: int,
        w: int,
        row: int = 0,
        h: int = 1,
        elide: str = "",
) -> GridSpec:
    """值槽的规格：种类 / 候选 / 约束都来自 ``plan``。

    ``field`` 是 ``DataRole`` 里取值用的键名（见
    :mod:`albuswall.ui.setting.rows`），不是设置项的点号名。只读的值走
    ``label`` + ``VARIANT_VALUE``（不可点、不开编辑器），版位与可改的值完全一致。

    ``elide`` 只对只读值（``label``）有意义：可编辑的值是 ``QLineEdit``，超宽时
    靠光标滚动看全，没有省略号可加。默认右侧省略，见
    :data:`~albuswall.ui.widgets.delegate.GridSpec.elide`。
    """
    if plan.read_only:
        return GridSpec(field, col, row, w, h, KIND_LABEL,
                        variant=VARIANT_VALUE, elide=elide)
    return GridSpec(
        field, col, row, w, h, plan.kind,
        options=plan.options,
        limits=plan.limits,
        step=plan.step,
        decimals=plan.decimals,
        browse=plan.browse,
        resolved=plan.resolved,
    )


def label_spec(
        field: str,
        *,
        col: int,
        w: int,
        variant: str = VARIANT_CAPTION,
        row: int = 0,
        h: int = 1,
) -> GridSpec:
    """说明文字的规格：名字 / 分组标题都是 ``label``，``variant`` 决定样式。

    文字来自 ``field``（数据里的键）而不是静态 ``text`` —— 这样"说明槽宽度
    恒为 ``CAPTION_COLS``"那条基准线不参与校验（它只约束带静态文案的 label），
    设置项的名字才能占得比 1 列宽。
    """
    return GridSpec(field, col, row, w, h, KIND_LABEL, variant=variant)
