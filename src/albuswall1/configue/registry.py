#
"""声明 → 信息登记层。

只负责数据结构、登记表（``DeclarationRegistry``）、``reg()``、``@configclass``、
``ROOT``、校验与覆盖语义，以及挂在这些数据结构上的 ``_ConfigSlot`` 描述符的
运行时取值 / 赋值。

**运行期由装配层注入**：``load()`` / ``flush()`` / ``keys()`` 等在
``configue.py``。本模块**不 import** 它（否则运行期实现就无法替换 / 单独
测试），而是通过 :func:`use_config` / :func:`set_config_provider` 建立
「当前配置器」的显式绑定（见 :func:`current_config`）。因此：

* 声明期完全可用（``reg`` / ``@configclass`` / ``field`` 及其冲突检测）；
* 读取期 ``_ConfigSlot.__get__`` / ``__set__`` 在拿不到配置器时抛
  ``ConfigMissingError``（见 ``_get_configue``），而不是 ``ImportError``；
* 描述符只按**公开面**调用配置器（``node in config`` / ``get`` / ``set`` /
  ``converter_of`` / ``register_type`` / ``inject_raw``），不碰它的内部结构。

**全局状态只有一份**：模块级 :data:`_default` 是一个 ``DeclarationRegistry``
实例。它是「默认实例」的便利入口，不是唯一实例——``fork()`` 出来的表与它
真隔离，``Declarations`` 则是运行期唯一该读的冻结快照。

命名约定：
- ``field_path`` —— 字段的声明路径，类型 ``tuple[str, ...]``，由
  ``@configclass(path=...)`` 的前缀 + 类体字段名拼接而成。**长度任意**，
  如 ``("database", "connection", "host")``。``configclass(path=...)``
  的前缀不再是 ``section``，只是字段前缀。
- ``NodeKey``    —— 节点唯一标识，``(file,) + field_path``，类型
  ``tuple[str, ...]``，如 ``("app.toml", "database", "connection", "host")``。
  ``NodeKey[0]`` 是文件逻辑名，``NodeKey[1:]`` 是 ``field_path``。
- ``file``       —— 由 ``reg(name=...)`` 登记、被 ``@configclass(file=...)``
  引用的逻辑名。
- ``file_path``  —— 文件系统路径，类型 ``str``。

**声明共享**：同一个 ``NodeKey`` 可以被任意多个 ``@configclass`` 声明——
它们读到 / 写到的是同一个 Resolver 节点。共享只发生在**同 file 内**；
不同 file 是不同 ``NodeKey``，不共享、不校验、不合并。共享的前提是声明
**等价**：

- 类型相同（``_same_converter`` 语义：``is`` 或 ``==``）；
- 默认值相同（都写了且相等，或都没写）；
- ``validators`` 相同（逐项 ``==``，见 ``_validators_equal``）；
- ``label`` / ``description`` / ``group`` / ``visibility`` / ``order`` 不参与
  判定——五个都是**纯展示信息**，各声明各渲染，不影响取值。

**展示元数据不进存储层**：``group`` / ``visibility`` / ``order`` 只改
**展示路径与渲染顺序**，``NodeKey = (file,) + class_path + (字段名,)`` 一个字
都不变，存储层（Resolver / codec / serializer）无感。渲染与 widget 推断全在
presenter 侧：presenter 只读 :func:`declarations`，**不维护「字段 → 组」映射
表**（映射表就是漂移源）。``widget`` 之类 Qt 概念**不进**声明层。

``label`` / ``description`` 可以是 ``str``，也可以是 ``Callable[[], str]``——
后者**在 presenter 每次渲染时求值**（不是装饰期，**本层也不缓存**），这样
「切了语言再渲染一次」就能拿到新文案；``albuswall1.ui.config_i18n.field``
就是把 i18n key 包成 callable 的薄封装（本层不认识翻译框架）。

任一不一致 → 装饰期抛 ``ConfigDeclarationConflict``，不让「同一个格子两种解释」
悄悄变成后写者赢。

契约（下游实现依赖，改动前请先读）：

- ``order`` 由调用方保证为 ``int``；本层只做透传，不做类型校验。
  ``FileInfo.order`` 仅用于**展示 / 加载排序**，不决定取值优先级
  （声明层不合并覆盖链，覆盖链是 Resolver 层的视图，不在本层范围）。
- ``FieldInfo.default`` 是**声明值**（类体里写的那个对象，``MISSING`` 表示未声明）。
  实例化时的复制 / 注入由访问层负责——不可变默认值可共享，可变默认值必须
  由写值方自行拷贝，本层不替任何人复制。
- ``_ConfigSlot.type`` / ``.default`` / ``.file`` / ``.owner`` 是**装饰时
  快照**；装饰完成后它们可能过期（重复装饰、类级覆盖）。描述符的寻址
  **只**用自己身上的快照（``(self.file,) + self.path``），不查任何登记表——
  所以 ``fork()`` 出来的隔离表、晚于 ``Configue`` 装配的类都走同一条路径。
  slot 上的字段同时是「该字段声明成什么」的调试 / 文档来源。
- ``DeclarationRegistry`` 以**类对象**为键，因此同名前缀的多个类并存；同一个
  类被重复装饰时原地覆盖它自己的条目（幂等）。``classes_in`` /
  ``declarations`` 都是它的派生视图；``snapshot()`` 是它们的冻结副本。
- 运行期 Resolver 的键空间是 ``NodeKey``：``node in resolver`` /
  ``get_typed(node)`` / ``set(node, ...)`` / ``register_type(node, ...)`` /
  ``converter_of(node)`` / ``inject_raw(node, ...)``。本层只负责构造
  ``NodeKey`` 并透传，不假设 Resolver 的内部结构。
- 后端 codec 自行声明支持的路径深度：例如 INI 只支持 ``len(field_path) == 2``，
  不符时由 codec 抛错，registry 不做截断。
"""

from __future__ import annotations

import logging
import types
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    ClassVar,
    Iterable,
    Iterator,
    Literal,
    Union,
    get_args,
    get_origin,
)

from .errors import (
    ConfigClassNotRegistered,
    ConfigDeclarationConflict,
    ConfigError,
    ConfigFileNotFound,
    ConfigMissingError,
)
from .utils.annotation import resolve_annotation

if TYPE_CHECKING:  # 只做注解：描述符路由面是协议，不在运行期 import 实现
    from .ports import ConfigResolver

__all__ = [
    "ROOT",
    "NodeKey",
    "reg",
    "configclass",
    "field",
    "classes_in",
    "declarations",
    "registered_files",
    "use_config",
    "set_config_provider",
    "current_config",
    "release_config_provider",
    "DeclarationRegistry",
    "Declarations",
    "default_registry",
    "fork_registry",
    "ConfigFile",
    "AutosavePolicy",
    "Visibility",
    "Validator",
    "FileInfo",
    "FieldInfo",
    "ClassInfo",
    "ConfigError",
    "ConfigFileNotFound",
    "ConfigDeclarationConflict",
    "MISSING",
]

_logger = logging.getLogger(__name__)

#: 本模块新建的哨兵，避免与 declaration.py 的循环 import。
_MISSING = object()
#: 公开哨兵别名。访问层用它判断 ``FieldInfo.default`` / ``_ConfigSlot.default``。
MISSING = _MISSING

#: 默认根路径名。
ROOT = "__default__"

# ---------------------------------------------------------------------------
# 枚举 / 类型别名 / 错误
# ---------------------------------------------------------------------------

# noinspection SpellCheckingInspection
AutosavePolicy = Literal["off", "manual", "atexit", "debounce", "now"]

#: 字段可见性（``field(visibility=...)``）。**谁决定**：
#:
#: - ``auto``     —— 由 presenter 按 ``group`` → ``class_path`` → ``file``
#:   自动推断（字段所在组默认落在哪儿）；
#: - ``common``   —— 声明方强制进「常用」；
#: - ``advanced`` —— 声明方强制进「高级」；
#: - ``hidden``   —— 不渲染，**字段仍然活着**：默认值照常注入、校验照常执行、
#:   ``get`` / ``set`` 照常可用（存储层无感）。
#:
#: 本层不知道「常用 / 高级」长什么样——它只是把声明方的话搬给 presenter。
Visibility = Literal["auto", "common", "advanced", "hidden"]

#: ``Visibility`` 的合法取值（``field()`` 在声明期据此校验，与 ``reg()``
#: 校验 ``AutosavePolicy`` 的做法一致）。
_VISIBILITY_VALUES: tuple[str, ...] = get_args(Visibility)

#: 字段校验器签名：**抛异常 = 非法，不抛 = 合法**。
#:
#: 刻意只约定这一个形态（不返回 bool、不返回错误消息）：校验器里最简单的
#: 写法就是 ``lambda v: (_ for _ in ()).throw(ValueError("..."))`` 或
#: ``assert``；异常消息就是给用户看的文案。写回层负责把它收口成
#: ``ConfigValidationError``（见 ``schema._save_entries``）。
Validator = Callable[[Any], None]


class ConfigFile(str, Enum):
    INI = "ini"
    JSON = "json"
    TOML = "toml"
    YAML = "yaml"


# ---------------------------------------------------------------------------
# 数据结构
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class FileInfo:
    """一个已 ``reg`` 的配置文件。

    ``resolved_path`` 是 ``load()`` 成功读盘后写入的绝对路径；``unload()``
    会把它置回 ``None``。未 ``load`` 时它恒为 ``None``——不要用它判断文件
    是否存在，用 ``loaded``。

    ``optional=True``（``reg(optional=True)``）：文件不存在**不算错误**，
    ``load()`` 会以 ``base_dir / file_path`` 作为占位路径把它标成已加载，
    于是默认值照常注入、``tree.<file>.save()`` 也能在首次写回时创建文件。
    注意 ``optional`` 只豁免「文件不存在」，**不豁免**歧义（多候选同时存在
    仍然是用户放错了文件）。

    ``order`` 仅用于**展示 / 加载排序**，不决定取值优先级——声明层不做
    跨文件合并 / 覆盖链（那是 Resolver 层的视图）。
    """

    name: str
    backend: ConfigFile
    file_path: str
    autosave: AutosavePolicy
    debounce: float
    order: int
    loaded: bool = False
    resolved_path: Path | None = None
    optional: bool = False


@dataclass(frozen=True)
class FieldInfo:
    """一个已声明的配置字段。

    ``path`` 是**完整 field_path**（``@configclass(path=...)`` 前缀 + 字段名），
    长度任意。``default`` 是声明值：``MISSING`` 表示「没写默认值」。访问层
    负责在实例化时决定是否复制它（本层不复制）。

    ``group`` / ``visibility`` / ``order`` 是**纯展示元数据**，与 ``label`` /
    ``description`` 同级：它们不改 ``NodeKey``、不影响取值 / 校验 / 落盘，
    也不参与共享声明的等价判定（见模块 docstring）。渲染归 presenter。

    - ``group``：展示分组路径。``None`` = **没写**，由 presenter 的 ``auto``
      规则回落到 ``path[:-1]``（按 ``group is not None`` 判断，空 tuple
      ``()`` 是合法的「根组」，**不回退**）。``str`` 在声明期已被归一成一级
      tuple，所以这里只会是 ``tuple[str, ...] | None``。
    - ``visibility``：见 :data:`Visibility`。``hidden`` 只是**不渲染**。
    - ``order``：纯排序轴，**降序**（大者在前），负数合法 = 排后。**不编码
      隐藏**——隐藏是 ``visibility="hidden"``；``order`` 的三态符号方案被
      否决（默认值 0 会把零配置的业务字段全推进「高级」，符号位征用则吃掉
      负数排序能力，且未来第四态无处安放）。
    """

    path: tuple[str, ...]
    type: Any
    default: Any
    #: 展示名。``str`` 或 ``Callable[[], str]``（**渲染时**才求值，不缓存）。
    label: str | Callable[[], str] = ""
    #: 说明文案，同上。
    description: str | Callable[[], str] = ""
    #: 字段级校验器（``field(validators=[...])``）。**写回时**在类型转换
    #: 之后执行：抛异常即非法，异常消息就是给用户的文案。本层只是搬运，
    #: 具体校验器由声明方提供（不内置 Range / Pattern 之类）。
    validators: tuple[Validator, ...] = ()
    #: 展示分组路径；``None`` = 没写（presenter 回落到 ``path[:-1]``）。
    group: tuple[str, ...] | None = None
    #: 可见性（见 :data:`Visibility`）；本层只透传。
    visibility: Visibility = "auto"
    #: 展示排序轴（降序）；本层只透传。
    order: int = 0

    @property
    def has_default(self) -> bool:
        """访问层可据此判断是否需要走「无默认值」分支，无需导入 MISSING。"""
        return self.default is not MISSING


@dataclass(frozen=True)
class ClassInfo:
    """一个已 ``@configclass`` 的类。

    ``path`` 是**字段前缀**（``@configclass(path=...)`` 归一后的结果），
    长度任意，不再被当作 ``section``。``fields`` 里每个 ``FieldInfo.path``
    都等于 ``self.path + (name,)``。
    """

    cls: type
    path: tuple[str, ...]
    file: str
    fields: tuple[FieldInfo, ...]
    order: int = 0


@dataclass(frozen=True)
class _FieldSpec:
    """``field()`` 的返回值，仅在 ``configclass`` 内被消费。"""

    default: Any = _MISSING
    #: 展示名：``str`` 或「返回译文的可调用对象」（渲染时求值）。
    label: str | Callable[[], str] = ""
    description: str | Callable[[], str] = ""
    #: 校验器元组（见 :data:`Validator`）；``field()`` 只做透传。
    validators: tuple[Validator, ...] = ()
    #: 展示分组路径；``str`` 已在 ``field()`` 里归一成一级 tuple。
    group: tuple[str, ...] | None = None
    #: 可见性（见 :data:`Visibility`）。
    visibility: Visibility = "auto"
    #: 展示排序轴（降序）。
    order: int = 0


def field(
        *,
        default: Any = _MISSING,
        label: str | Callable[[], str] = "",
        description: str | Callable[[], str] = "",
        validators: Iterable[Validator] = (),
        group: str | tuple[str, ...] | None = None,
        visibility: Visibility = "auto",
        order: int = 0,
) -> Any:
    """声明字段元数据，用法类似 ``dataclasses.field``。

    示例::

        @configclass("core", "app.toml")
        class Core:
            debug: bool = field(default=False, label="调试", description="打开调试日志")
            port: int = 8000  # 也可直接用普通默认值

    ``label`` / ``description`` 也可以传 ``Callable[[], str]``：它**不在装饰期
    求值**，而是在 presenter 每次渲染时求值——于是语言切了之后再渲染一次就是
    新文案（本层不缓存）。需要 i18n 时用
    :func:`albuswall1.ui.config_i18n.field`（把 i18n key 包成 callable，本层
    不 import 任何翻译框架）。

    ``validators`` 是一组 ``Callable[[Any], None]``：**抛异常 = 非法，不抛 =
    合法**。它们在 ``save_values`` / ``save_group`` 的**类型转换之后**执行，
    失败抛 :class:`~albuswall1.configue.errors.ConfigValidationError`（与
    ``ValueError`` 区分开）。本层**不内置**任何具体校验器（范围 / 正则 /
    长度……）——只有骨架，具体规则由声明方随用随加::

        def _port_range(value: int) -> None:
            if not 1 <= value <= 65535:
                raise ValueError("端口必须在 1-65535 之间")

        port: int = field(default=8000, validators=[_port_range])

    ``group`` / ``visibility`` / ``order`` 是**展示元数据**，与 ``label`` /
    ``description`` 同级（不参与共享声明的等价判定，不影响取值 / 校验 /
    ``get`` / ``set``）::

        @configclass("service_a", "services.toml")
        class ServiceA:
            # 零展示配置：presenter 的 auto 规则把 group 回落到 ("service_a",)
            endpoint: str = "http://localhost"
            # 手动指定展示分组（只改展示路径，NodeKey 不变）
            secret: str = field(default="", group=("service_a", "高级"), visibility="advanced")
            # 不渲染，但默认值 / 校验 / get / set 全部照常
            legacy_token: str = field(default="", visibility="hidden")
            # 纯排序轴：降序，负数合法（= 排后），不编码隐藏
            retries: int = field(default=3, order=-1)

    参数：
        group: 展示分组路径（``str`` 视为一级，``tuple`` 原样，``None`` =
            没写 → presenter 回落到 ``path[:-1]``）。**只改展示路径**，
            ``NodeKey`` 不变，存储层无感。
        visibility: 见 :data:`Visibility`；非法值在声明期抛 ``ValueError``。
        order: 纯排序轴，**降序**（大者在前），负数合法 = 排后；不编码隐藏。
    """
    return _FieldSpec(
        default=default,
        label=label,
        description=description,
        validators=_coerce_validators(validators),
        group=_normalize_group(group),
        visibility=_coerce_visibility(visibility),
        order=order,
    )


def _normalize_group(
        group: str | tuple[str, ...] | None,
) -> tuple[str, ...] | None:
    """``group`` 归一成展示路径：``str`` → 一级 tuple，``tuple`` → 原样。

    ``None`` 保持 ``None``（「没写」，presenter 回落到 ``path[:-1]``）；
    **空 tuple ``()`` 与 ``None`` 不同**：它是显式的「根组」，不回退。
    归一放在声明期（与 ``@configclass(path=...)`` 的 ``_normalize_path``
    同一约定），presenter 拿到的永远是 tuple 或 None，不需要自己再判类型。
    """
    if group is None:
        return None
    if isinstance(group, str):
        return (group,)
    if not isinstance(group, tuple):
        raise TypeError(
            f"field(group=...): expected str, tuple[str, ...] or None, "
            f"got {type(group).__name__}"
        )
    for segment in group:
        if not isinstance(segment, str):
            raise TypeError(
                f"field(group=...): every segment must be str, "
                f"got {segment!r}"
            )
    return group


def _coerce_visibility(visibility: Any) -> Visibility:
    """声明期校验 ``visibility`` 取值（与 ``reg()`` 校验 autosave 同一约定）。

    非法值**在这里就炸**，不留给 presenter 猜：一个拼错的
    ``visibility="hide"`` 静默退化成「按默认渲染」，会让字段该藏没藏。
    """
    if visibility not in _VISIBILITY_VALUES:
        raise ValueError(
            f"field: invalid visibility {visibility!r}; "
            f"expected one of {_VISIBILITY_VALUES}"
        )
    return visibility


def _coerce_validators(validators: Iterable[Validator]) -> tuple[Validator, ...]:
    """``None`` / 单个 callable / 任意可迭代 → 校验器元组（装饰期收口）。"""
    if validators is None:  # type: ignore[comparison-overlap]
        return ()
    if callable(validators):
        return (validators,)
    coerced = tuple(validators)
    for validator in coerced:
        if not callable(validator):
            raise TypeError(
                f"field(validators=...): {validator!r} is not callable; "
                f"a validator must be Callable[[Any], None]"
            )
    return coerced


# ---------------------------------------------------------------------------
# 节点标识
# ---------------------------------------------------------------------------

#: 节点唯一标识：``(file,) + field_path``。
#:
#: ``NodeKey[0]`` 是文件逻辑名，``NodeKey[1:]`` 是 ``field_path``。
#: 该形状是传给运行期 Resolver 的唯一寻址单位；不同 ``NodeKey``
#: 必然指向不同节点（含「不同 file 的同名 field_path」）。
NodeKey = tuple[str, ...]


def _node_key(file: str, field_path: tuple[str, ...]) -> NodeKey:
    """构造 ``NodeKey``：``file`` 是根上的直接子，``field_path`` 接在其后。"""
    return (file,) + field_path


# ---------------------------------------------------------------------------
# 声明表：快照 + 实例
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Declarations:
    """声明表的**冻结快照**：运行期唯一允许读的输入。

    ``files`` / ``classes`` 都是**已排好序**的元组（顺序契约见
    ``DeclarationRegistry.registered_files`` / ``.declarations``），因此
    ``Configue`` 拿它之后不再需要「再排一次」，也不会随之后的 ``reg()`` /
    ``@configclass`` 变化——**运行期的输入是冻结数据**，全局表只是 import 期
    的便利入口。

    它同时实现 ``ports.DeclarationSource`` 的两个只读方法，所以容器里的
    ``config_registry`` 放快照或放 ``DeclarationRegistry`` 都能被
    ``config.registry`` 命令消费（两者是同一契约的两种视角：活表 / 快照）。

    不用 ``slots``：frozen dataclass 已经拦下赋值，再加 slot 只会让
    ``dataclasses.replace`` 与 pickle 路径变复杂。
    """

    files: tuple[FileInfo, ...] = ()
    classes: tuple[ClassInfo, ...] = ()

    # ---- ports.DeclarationSource -------------------------------------------

    def registered_files(self) -> tuple[FileInfo, ...]:
        """已 ``reg()`` 的文件（``FileInfo``），按 ``order`` 升序。"""
        return self.files

    def declarations(self) -> tuple[ClassInfo, ...]:
        """已 ``@configclass`` 的声明（``ClassInfo``）。"""
        return self.classes

    # ---- 拒绝写入（语义收窄的显式化）----------------------------------------

    def reg(self, *args: Any, **kwargs: Any) -> None:
        """**快照不可登记**：这里收窄了 ``Configue.registry`` 的语义。

        改造前 ``Configue.registry`` 返回的是活表（模块 / 登记表对象），
        ``config.registry.reg(...)`` 真的能往里塞。现在运行期只持有冻结快照，
        想登记就去拿 ``DeclarationRegistry``（容器 ``config_registry``，或
        ``default_registry()`` / ``fork()``）。这里显式抛 ``TypeError``
        而不是让 ``AttributeError`` 去猜：调用方看得到「为什么不行、该改用什么」。
        """
        raise TypeError(
            "Declarations is a frozen snapshot and cannot be registered into; "
            "use the DeclarationRegistry instead (container key "
            "'config_registry', registry.default_registry() or .fork())"
        )

    def configclass(self, *args: Any, **kwargs: Any) -> Callable[[type], type]:
        """**快照不可登记**（同 :meth:`reg`）。"""
        raise TypeError(
            "Declarations is a frozen snapshot and cannot be registered into; "
            "use the DeclarationRegistry instead (container key "
            "'config_registry', registry.default_registry() or .fork())"
        )

    # ---- 便捷查询 -----------------------------------------------------------

    def file(self, name: str) -> FileInfo | None:
        """按逻辑名取 ``FileInfo``；没登记过就是 ``None``（不抛）。"""
        for info in self.files:
            if info.name == name:
                return info
        return None

    def classes_in(self, file: str) -> tuple[ClassInfo, ...]:
        """快照里登记到 ``file`` 下的声明，按 ``ClassInfo.order`` 降序。"""
        return tuple(
            sorted(
                (info for info in self.classes if info.file == file),
                key=lambda info: info.order,
                reverse=True,
            )
        )

    @property
    def file_names(self) -> frozenset[str]:
        """全部已登记的文件逻辑名（``Configue.find_node`` 用于「显式文件名优先」）。"""
        return frozenset(info.name for info in self.files)

    def __len__(self) -> int:
        return len(self.files) + len(self.classes)

    def __repr__(self) -> str:
        return (
            f"Declarations(files={[f.name for f in self.files]}, "
            f"classes={[c.cls.__qualname__ for c in self.classes]})"
        )


class DeclarationRegistry:
    """一份**可变**声明表（``reg()`` / ``@configclass`` 的落脚点）。

    故意做成实例而不是模块级 dict：装配层建一份（或 ``fork()`` 一份）注入给
    运行期，测试与多实例因此互不干扰。模块级 :data:`_default` 只是「默认
    实例」的便利入口，**不是**唯一实例。

    两类方法：

    * 写：:meth:`reg` / :meth:`configclass` / :meth:`clear`；
    * 读：:meth:`registered_files` / :meth:`declarations` / :meth:`classes_in`
      / :meth:`file`，以及 :meth:`snapshot`（冻结）与 :meth:`fork`（隔离副本）。

    ``fork()`` 复制的是**表**而不是条目：``FileInfo`` / ``ClassInfo`` 都是
    frozen dataclass，两个 registry 共享同一条目对象是安全的（谁也不会原地
    改它）；改动只发生在各自的 dict 上，因此真隔离。
    """

    __slots__ = ("_files", "_classes")

    def __init__(self) -> None:
        self._files: dict[str, FileInfo] = {}
        self._classes: dict[type, ClassInfo] = {}

    # ---- 写 -----------------------------------------------------------------

    def reg(
            self,
            backend: ConfigFile,
            file_path: str,
            *,
            name: str,
            autosave: AutosavePolicy = "debounce",
            debounce: float = 0.3,
            order: int = 0,
            exists_check: bool = False,
            optional: bool = False,
    ) -> None:
        """登记一个配置文件（完整语义见模块级 :func:`reg`）。"""
        _register_file(
            self, backend, file_path, name=name, autosave=autosave,
            debounce=debounce, order=order, exists_check=exists_check,
            optional=optional,
        )

    def configclass(
            self,
            path: str | tuple[str, ...],
            file: str,
            *,
            order: int = 0,
    ) -> Callable[[type], type]:
        """登记一个配置类（完整语义见模块级 :func:`configclass`）。"""
        return _decorate_class(self, path, file, order=order)

    def clear(self) -> None:
        """清空两张表（测试 / 重新装配用；不动对象本身）。"""
        self._files.clear()
        self._classes.clear()

    # ---- 读 -----------------------------------------------------------------

    def classes_in(self, file: str) -> tuple[type, ...]:
        """返回登记到指定文件 name 下的所有类，按 ``ClassInfo.order`` **降序**。

        大者在前：``order`` 越大越靠前（与「同文件多类、大者优先」的排序约定
        一致）。同 ``order`` 时按注册顺序（稳定排序）。同一个前缀的多份声明
        都会出现在这里（它们共享取值，只是各自的字段集合可能不同）。
        """
        return tuple(sorted(
            (cls for cls, info in self._classes.items() if info.file == file),
            key=lambda cls: self._classes[cls].order,
            reverse=True,
        ))

    def declarations(self) -> tuple[ClassInfo, ...]:
        """全部已登记声明的 ``ClassInfo``，按「稳定的全局顺序」排序。

        排序键（依次比较）：

        1. 所属 ``FileInfo.order`` **升序**——仅用于展示 / 加载排序，
           **不决定取值优先级**（声明层不做跨文件合并 / 覆盖链）；
        2. ``ClassInfo.order`` **降序**——同文件内大者优先（同 ``classes_in``）；
        3. 登记顺序（稳定排序兜底）。

        ``ClassInfo.file`` 引用了一个尚未 ``reg()`` 的名字时按 ``order=0``
        参与排序而不是抛错：schema / 文档生成这类只读消费方必须能在「声明先于
        注册」的中间态下工作。
        """

        def file_order(info: ClassInfo) -> int:
            finfo = self._files.get(info.file)
            return 0 if finfo is None else finfo.order

        indexed = list(enumerate(self._classes.values()))
        indexed.sort(key=lambda item: (
            file_order(item[1]), -item[1].order, item[0],
        ))
        return tuple(info for _index, info in indexed)

    def registered_files(self) -> tuple[FileInfo, ...]:
        """全部已 ``reg()`` 的配置文件，按 ``order`` **升序**。

        未 ``load()`` 的文件同样在里面（``FileInfo.loaded`` 为 ``False``）；
        需要「只列已加载」的调用方自己过滤 ``loaded`` / ``resolved_path``。
        """
        return tuple(sorted(self._files.values(), key=lambda f: f.order))

    def file(self, name: str) -> FileInfo | None:
        """按逻辑名取``FileInfo``；没登记过就是 ``None``。"""
        return self._files.get(name)

    # ---- 快照 / 隔离 ---------------------------------------------------------

    def snapshot(self) -> Declarations:
        """冻结当前两张表：运行期只读这份，之后再 ``reg()`` 也不会回灌。"""
        return Declarations(
            files=self.registered_files(),
            classes=self.declarations(),
        )

    def fork(self) -> DeclarationRegistry:
        """复制出一份**真隔离**的登记表（测试 / 多实例装配用）。

        条目对象共享（都是 frozen），表本身是新的：两条 registry 各自
        ``reg()`` / ``@configclass`` 互不可见。
        """
        clone = DeclarationRegistry()
        clone._files = dict(self._files)
        clone._classes = dict(self._classes)
        return clone

    def __len__(self) -> int:
        return len(self._files) + len(self._classes)

    def __contains__(self, name: object) -> bool:
        return name in self._files

    def __repr__(self) -> str:
        return (
            f"DeclarationRegistry(files={list(self._files)}, "
            f"classes={[c.__qualname__ for c in self._classes]})"
        )


#: 默认实例——**只是**「默认实例」的便利入口，不是唯一实例。
#: 模块级 ``reg()`` / ``@configclass`` / ``declarations()`` 等都转发到它；
#: 多实例 / 测试请用 :meth:`DeclarationRegistry.fork`。
_default = DeclarationRegistry()

#: 已废弃的兼容别名：``_FILES`` / ``_CLASSES`` 与默认实例的**同一份 dict**。
#:
#: 保留它们只为让存量代码（测试里的 ``_FILES.clear()`` 之类）继续工作；
#: 包内实现一律走 ``_default`` 的方法，**不再**直接读写这两个名字。
# TODO(remove next release): 外部代码改用 ``registry._default.clear()``。
_FILES = _default._files
_CLASSES = _default._classes


def default_registry() -> DeclarationRegistry:
    """返回模块级默认登记表（装配层的默认值；可 ``fork()`` 出隔离副本）。"""
    return _default


def fork_registry() -> DeclarationRegistry:
    """``default_registry().fork()`` 的便利封装。"""
    return _default.fork()


def classes_in(file: str) -> tuple[type, ...]:
    """返回登记到指定文件 name 下的所有类（见 ``DeclarationRegistry.classes_in``）。"""
    return _default.classes_in(file)


def declarations() -> tuple[ClassInfo, ...]:
    """返回全部已登记声明（见 ``DeclarationRegistry.declarations``）。"""
    return _default.declarations()


def registered_files() -> tuple[FileInfo, ...]:
    """返回全部已 ``reg()`` 的配置文件（见 ``DeclarationRegistry.registered_files``）。"""
    return _default.registered_files()


# ---------------------------------------------------------------------------
# _ConfigSlot 描述符
# ---------------------------------------------------------------------------

class _ConfigSlot:
    """类属性占位描述符。

    ``@configclass`` 把字段默认值替换为本类实例，用于拦截
    ``Config().debug = x`` 这类**实例级**赋值。

    重要边界：Python 没有 metaclass 拦截时，**类级赋值 ``Config.debug = x``
    会直接替换掉本描述符**。所以「类属性始终是 slot」不是可依赖的前提——谁被
    换掉了，谁就不在寻址范围内（``_slots_of`` 只看还剩哪些 slot）。

    ``type`` / ``default`` / ``file`` / ``owner`` 在 ``configclass`` 构造时即
    回填，是**装饰时快照**；访问层可直接 ``Config.debug.type`` 之类读取
    （在未被类级覆盖前）。运行时路由只用这四个快照字段，不查任何表。

    ``self.path`` 存**完整 field_path**（如 ``("database", "connection", "host")``）；
    节点标识由 ``_node_key(self.file, self.path)`` 组合而成，因此描述符的寻址
    不依赖任何登记表：多实例 / ``fork()`` 出来的登记表天然隔离。

    两条**语义收窄**（改造前的行为在括号里，改动前请先读）：

    1. **借用**（``class Stranger: x = Core.x``）：``owner`` 不匹配 →
       ``ConfigClassNotRegistered``（改造前也是报错，一致）。
    2. **继承**：字段只属于声明它的类。子类**没**装饰 → 报错（一致）；子类
       **装饰了但没重声明该字段** → 也报错（改造前会静默读**子类登记的文件**
       里的同名节点——那等于「同一个字段两种解释」，与 ``@configclass``
       「只读取自身注解，不收集父类字段」的契约相反）。要用就在子类文件里
       重声明：那时 slot 的 ``file`` / ``owner`` 都是子类自己的。
    """

    __slots__ = ("path", "type", "default", "file", "owner")

    def __init__(
            self,
            path: tuple[str, ...],
            *,
            type: Any = None,
            default: Any = _MISSING,
            file: str = "",
            owner: type | None = None,
    ) -> None:
        self.path = path  # 完整 field_path
        self.type = type
        self.default = default
        #: 所属文件的逻辑名（``@configclass(file=...)``），装饰期写入
        self.file = file
        #: 拥有这个字段的类（装饰期写入；判断「描述符被借用」）
        self.owner = owner

    def _node(self, instance: Any) -> NodeKey:
        """定位节点：先校验 ``owner``，再拼 ``(file,) + field_path``。"""
        if not self.file:
            raise ConfigClassNotRegistered(
                f"{type(instance).__qualname__}.{self.path[-1]} is not a "
                f"@configclass field (its descriptor was never bound to a file)"
            )
        if self.owner is not None and type(instance) is not self.owner:
            raise ConfigClassNotRegistered(
                f"{type(instance).__qualname__} is not the owner of "
                f"{self.path[-1]!r} (declared by {self.owner.__qualname__}); "
                f"is @configclass applied to it?"
            )
        return _node_key(self.file, self.path)

    def __get__(self, instance: Any, owner: type | None = None) -> Any:
        if instance is None:
            return self

        node = self._node(instance)
        config = _get_configue()
        if node not in config:
            raise ConfigMissingError(
                f"[{self.file}] {'/'.join(self.path)} has no value: "
                f"field has no default and is not present in config files "
                f"(call Configue.load() first)",
                path=self.path,
                file=self.file,
            )
        return config.get(node)

    def __set__(self, instance: Any, value: Any) -> None:
        node = self._node(instance)
        config = _get_configue()

        expected = self.type
        if expected is None or expected is Any:
            pass  # 无类型约束
        elif value is None:
            if not _is_optional(expected):
                raise TypeError(
                    f"[{self.file}] {'/'.join(self.path)}: "
                    f"expected {expected}, got None"
                )
        elif not _type_matches(value, expected):
            raise TypeError(
                f"[{self.file}] {'/'.join(self.path)}: "
                f"expected {expected}, got {type(value).__name__}"
            )

        # ``Configue.set`` 既写值也标脏（落盘由 ``flush()`` 负责）：
        # 描述符这一层不需要认识「脏标记」的内部结构。
        config.set(node, value)


# ---------------------------------------------------------------------------
# 访问层路由：当前 Resolver 放在 ContextVar 里（不 import 运行期实现）
# ---------------------------------------------------------------------------

#: 「当前 Resolver」的上下文位。存的是**Resolver 值本身**，不是「域 key」：
#: 域 → Resolver 的映射（如果有）属于装配层，且只在作用域进入时查一次。
#:
#: 为什么是 ContextVar 而不是模块级变量：嵌套 ``use_config`` 要能「退出恢复
#: 外层」，asyncio 任务之间要隔离，单实例场景又是同一条路径——``setup_config``
#: 调一次 ``Configue.bind()`` 就等价于在最外层 ``use_config``。模块级单槽位
#: 做不到这三点中的任何一个（两个 Configue 并存时描述符永远读后装配的那个）。
_current: ContextVar["ConfigResolver | None"] = ContextVar(
    "albuswall1_config_resolver", default=None,
)


@contextmanager
def use_config(resolver: "ConfigResolver | None") -> Iterator["ConfigResolver | None"]:
    """把 ``resolver`` 设为当前作用域的 Resolver（contextmanager）。

    ::

        with use_config(cfg):
            Conf.debug        # 读 cfg
        # 退出后恢复进入前的 Resolver（嵌套时是外层 Resolver，最外层是 None）

    传 ``None`` 就是「显式清空」——它和「从没设过」在语义上完全等价（都会被
    ``_get_configue`` 判成 ``ConfigMissingError``），这样测试可以手动模拟
    「还没装配」。

    这是**唯一**的运行期绑定入口；``Configue.bind()`` 是它的常驻版本（用
    token 记住上一个值，``close()`` 时还原）。
    """
    token = _current.set(resolver)
    try:
        yield resolver
    finally:
        _current.reset(token)


def current_config() -> "ConfigResolver | None":
    """返回当前 Resolver；没有时返回 ``None``（不抛）。"""
    return _current.get()


def set_config_provider(provider: "Callable[[], Any] | None") -> None:
    """已废弃：请改用 :func:`use_config`（或装配层调 ``Configue.bind()``）。

    旧语义是「注入一个取当前配置器的函数」，描述符每次读取都调它一次。新路由
    存的是 Resolver **值本身**，一次性求值即可，所以这里退化成「立刻求值再
    入上下文」——需要动态重读的旧调用方请改成在作用域进入处绑定一次。
    """
    if provider is None:
        _current_provider.set(None)
        _current.set(None)
        return
    _current_provider.set(provider)
    _current.set(provider())


#: 遗留 shim 的兜底位：只在 ``set_config_provider`` 路径上使用，
#: 让 ``release_config_provider`` 还能判断「撤销的是不是同一份绑定」。
# TODO(remove next release): 与 ``set_config_provider`` 一起删掉。
_current_provider: ContextVar["Callable[[], Any] | None"] = ContextVar(
    "albuswall1_config_provider", default=None,
)


def release_config_provider(instance: Any) -> bool:
    """已废弃：撤销 :func:`set_config_provider` 的绑定（仅当它指向 ``instance``）。

    返回是否真的撤销了——不指向它就什么也不做，避免误伤新装配的实例。
    """
    provider = _current_provider.get()
    if provider is None:
        return False
    try:
        current = provider()
    except Exception:  # noqa: BLE001  取值函数自己坏了：当作不指向
        current = None
    if current is not instance:
        return False
    _current_provider.set(None)
    if _current.get() is instance:
        _current.set(None)
    return True


# noinspection protected-member
def _get_configue() -> "ConfigResolver":
    """返回当前 Resolver；不可用时抛 ``ConfigMissingError``。

    **不回落到任何默认实例**：``_current.get()`` 是 ``None`` 就说明这个作用域
    里没人装配过配置（装配层忘了 ``bind()`` / ``use_config()``，或者已经
    ``close()``）——静默抓一个「某个曾经装配过的实例」只会把作用域 bug 变成
    读到别人的值。
    """
    inst = _current.get()
    if inst is not None:
        return inst
    raise ConfigMissingError(
        "no config resolver in this context; call "
        "configue.bootstrap.setup_config(container) or wrap the scope in "
        "configue.registry.use_config(cfg)"
    )


def _is_optional(type_: Any) -> bool:
    """``Optional[X]`` / ``X | None`` 判定。"""
    origin = get_origin(type_)
    if origin is Union or origin is getattr(types, "UnionType", Union):
        return type(None) in get_args(type_)
    return False


def _type_matches(value: Any, expected: Any) -> bool:
    """严格 ``isinstance`` 校验；无法静态判定的类型 fail-open。

    - ``Union`` / ``X | None``：任一分支命中即可（``Optional[bool]`` 不会被
      误判成「任意值都行」）；
    - 泛型别名（``list[str]``）不能直接 ``isinstance``，退化成对 ``origin``
      的判定（只校验容器种类，不校验元素类型——元素级校验交给读取期的
      ``_convert``）；
    - ``Literal[...]``：赋值必须是枚举出来的成员之一（不 fail-open——声明层
      已经列出了合法值，放过别的值会让「能显示」与「能写入」不一致）；
    - 其它无法 ``isinstance`` 的（``Any`` / 特殊形式）fail-open。
    """
    origin = get_origin(expected)
    if origin is Union or origin is getattr(types, "UnionType", Union):
        return any(_type_matches(value, arg) for arg in get_args(expected))

    if origin is Literal:
        try:
            return value in get_args(expected)
        except Exception:  # noqa: BLE001  不可哈希 / 比较异常 → 不匹配
            return False

    probe = origin if origin is not None else expected
    if probe is type(None):
        return value is None
    try:
        return isinstance(value, probe)
    except TypeError:
        return True


# ---------------------------------------------------------------------------
# 路径归一
# ---------------------------------------------------------------------------

def _normalize_path(path: str | tuple[str, ...]) -> tuple[str, ...]:
    """``str`` 视为一级前缀；``tuple`` 原样返回。深度不设上限。

    空 tuple（``()``）合法：表示「无前缀」，字段 ``path`` 就是字段名本身
    （长度 1，满足 ``len(field_path) >= 1`` 的约束）。
    """
    if isinstance(path, str):
        return (path,)
    return tuple(path)


# ---------------------------------------------------------------------------
# 延迟解析配置目录（运行时，不参与导入期）
# ---------------------------------------------------------------------------

# noinspection broad-exception,pep8-naming
def _resolve_base_dir() -> Path | None:
    """尽力取「当前配置器的 ``base_dir``」；不可用时返回 None。

    只在 ``exists_check=True`` 时调用；默认路径（``False``）下导入期零 IO。
    取值走 :func:`current_config`（注入的取值函数），不自己 import 运行期实现。
    """
    try:
        inst = current_config()
    except Exception:  # noqa: BLE001  「没有配置器」等同于没有基准目录
        return None
    base_dir = getattr(inst, "base_dir", None)
    if base_dir is None:
        return None
    return Path(base_dir)


# ---------------------------------------------------------------------------
# reg()
# ---------------------------------------------------------------------------

def reg(
        backend: ConfigFile,
        file_path: str,
        *,
        name: str,
        autosave: AutosavePolicy = "debounce",
        debounce: float = 0.3,
        order: int = 0,
        exists_check: bool = False,
        optional: bool = False,
) -> None:
    """登记一个配置文件。重名覆盖，loaded 重置为 False。

    默认 ``exists_check=False`` 时不做任何 IO，可在模块顶层安全调用；
    显式传入 ``exists_check=True`` 会立即检查文件系统，路径相对
    ``Configue.base_dir`` 解析。**此时必须已经有活动的 ``Configue`` 单例**，
    否则抛 ``ConfigError``——不再回退到 cwd，避免「相对谁的路径」这种
    隐式歧义（cwd 与 base_dir 不同时，静默回退会在别的地方炸）。

    参数：
        order: 仅用于**展示 / 加载排序**，不决定取值优先级（声明层不做
            跨文件合并 / 覆盖链）。
        optional: ``True`` 时「文件不存在」不算错误（见 ``FileInfo``）；
            与 ``exists_check=True`` 互斥（一个要求现在就存在，一个要求
            不存在也行），同时传抛 ``ValueError``。**歧义不受豁免**。

    这是 ``DeclarationRegistry.reg`` 的默认实例转发：多实例 / 测试请直接
    用 ``_default.fork()`` 拿一份隔离的登记表，别再往默认表里塞。
    """
    _register_file(
        _default, backend, file_path, name=name, autosave=autosave,
        debounce=debounce, order=order, exists_check=exists_check,
        optional=optional,
    )


def _register_file(
        registry: DeclarationRegistry,
        backend: ConfigFile,
        file_path: str,
        *,
        name: str,
        autosave: AutosavePolicy,
        debounce: float,
        order: int,
        exists_check: bool,
        optional: bool,
) -> None:
    """:func:`reg` 的实现（把「登记进哪张表」参数化）。"""
    if not name:
        raise ValueError("reg: name must be non-empty")
    if name.startswith("_"):
        raise ValueError(f"reg: name must not start with '_': {name!r}")

    valid_autosave = get_args(AutosavePolicy)
    if autosave not in valid_autosave:
        raise ValueError(
            f"reg: invalid autosave {autosave!r}; expected one of {valid_autosave}"
        )

    if debounce < 0:
        raise ValueError(f"reg: debounce must be >= 0, got {debounce!r}")

    if exists_check and optional:
        # 语义冲突：exists_check 要求「现在就必须存在」，optional 要求
        # 「不存在也行」。显式报错，别让调用方以为其中一个生效了。
        raise ValueError(
            "reg: exists_check=True and optional=True are mutually exclusive"
        )

    if exists_check:
        base_dir = _resolve_base_dir()
        if base_dir is None:
            raise ConfigError(
                "Configue not initialized; exists_check requires an active Configue"
            )
        check_path = base_dir / file_path
        if not check_path.exists():
            raise ConfigFileNotFound(f"config file not found: {file_path}")

    registry._files[name] = FileInfo(  # noqa: SLF001  登记表自己的私有表
        name=name,
        backend=backend,
        file_path=file_path,
        autosave=autosave,
        debounce=debounce,
        order=order,
        loaded=False,
        resolved_path=None,
        optional=optional,
    )


# ---------------------------------------------------------------------------
# @configclass
# ---------------------------------------------------------------------------

def configclass(
        path: str | tuple[str, ...],
        file: str,
        *,
        order: int = 0,
) -> Callable[[type], type]:
    """登记一个配置类。

    ``path`` 是**字段前缀**（不再是 ``section``）：允许 ``str``（视为一级
    前缀）或 ``tuple[str, ...]``（任意级）。``class_path + (字段名,)`` 构成
    完整的 ``field_path``，长度任意，中间层不会被压掉。

    只读取 ``cls.__dict__["__annotations__"]``（自身注解），**不收集父类字段**。
    需要复用字段请显式在子类重新声明。``file`` 此时不校验是否已 ``reg``，
    未注册引用留到 ``load()`` 时报错。

    **同 NodeKey 声明共享**：同一个 ``NodeKey = (file,) + field_path`` 可以被
    任意多个 ``@configclass`` 声明——它们读写的是同一个 Resolver 节点。
    共享只在**同 file 内**发生；不同 file 是不同 ``NodeKey``，不共享、
    不校验、不合并。

    - 字段集合可以不同（各声明各的，合并成一个节点的字段集）；
    - 同一个 ``NodeKey`` 被两处声明时，两处的**类型 / 默认值 / validators**
      必须等价，否则装饰期抛 ``ConfigDeclarationConflict``（不静默让后写者赢）；
    - 同一个类被重复装饰是幂等的：用新注解 / 默认值原地刷新它自己的登记。

    ``order`` 用于同文件多类的稳定排序（大者优先），与 ``FileInfo.order`` 独立；
    ``order`` 由调用方保证为 ``int``，本层只透传。

    装饰时机影响默认值注入：

    - ``Configue`` **未**构造：默认值等 ``load()`` 的 Step 4 注入（遍历
      声明快照，覆盖「声明先于加载」的常规路径）；
    - ``Configue`` **已**构造：装饰当下立即注入
      （``inject_raw(overwrite=False)``），**不覆盖**文件里写的值 / 运行期
      ``set`` 过的值。这是「插件 / UI 在 ``load()`` 之后才 import」的兜底，
      否则这些类的字段默认值永远进不了 Resolver。

    这是 ``DeclarationRegistry.configclass`` 的默认实例转发（见 :func:`reg`
    的同一约定）。
    """
    return _decorate_class(_default, path, file, order=order)


def _decorate_class(
        registry: DeclarationRegistry,
        path: str | tuple[str, ...],
        file: str,
        *,
        order: int,
) -> Callable[[type], type]:
    """:func:`configclass` 的实现（把「登记进哪张表」参数化）。"""
    class_path = _normalize_path(path)

    def decorator(cls: type) -> type:
        # 注意：**不能**用 ``cls.__dict__["__annotations__"]``——
        # 3.14 起类注解是 PEP 649 的惰性值（``__annotate_func__``），类字典里
        # 根本没有这个 key；必须走属性访问触发求值（3.11+ 对无注解的类返回
        # 空 dict，不会把父类注解带进来）。
        #
        # TODO(PEP 649 粒度)：惰性求值是**整体**求值——任意一个注解里的名字
        # import 失败会在这里整体抛异常，而不是「该字段退化为 Any」。目前退化为
        # 「整个类没有字段」并告警；将来要用 annotationlib 做逐字段求值，才能
        # 只让坏字段 fail-open。
        try:
            annotations_ = getattr(cls, "__annotations__", None) or {}
        except Exception as exc:  # noqa: BLE001  注解求值失败不能炸导入期
            _logger.warning(
                "configclass: failed to evaluate annotations for %s: %s; "
                "treating the class as having no fields",
                cls.__qualname__, exc,
            )
            annotations_ = {}

        fields: list[FieldInfo] = []
        for name, raw in annotations_.items():
            if name.startswith("_"):
                continue

            if isinstance(raw, str):
                resolved = resolve_annotation(raw, owner=cls)
                if resolved is None:
                    _logger.warning(
                        "configclass: failed to resolve annotation %r for %s.%s; "
                        "treating as Any",
                        raw, cls.__qualname__, name,
                    )
                    resolved = Any
            else:
                resolved = raw

            # 裸 ClassVar 的 get_origin 是 None，需要单独判断 is ClassVar
            if resolved is ClassVar or get_origin(resolved) is ClassVar:
                continue

            raw_default = cls.__dict__.get(name, _MISSING)
            if isinstance(raw_default, _FieldSpec):
                default = raw_default.default
                label = raw_default.label
                description = raw_default.description
                validators = raw_default.validators
                group = raw_default.group
                visibility = raw_default.visibility
                order = raw_default.order
            elif isinstance(raw_default, _ConfigSlot):
                # 重复装饰幂等：从已有 slot 恢复 default。展示元数据
                # （label / description / group / visibility / order）不在
                # slot 上，重装饰后一律退化为默认值——与 label 的历史行为
                # 一致：同一个类上重复挂 @configclass 会丢掉上一次的展示配置。
                default = raw_default.default
                label = ""
                description = ""
                validators = ()
                group = None
                visibility = "auto"
                order = 0
            else:
                default = raw_default
                label = ""
                description = ""
                validators = ()
                group = None
                visibility = "auto"
                order = 0

            field_path = class_path + (name,)
            fields.append(
                FieldInfo(
                    field_path, resolved, default, label, description, validators,
                    group=group,
                    visibility=visibility,
                    order=order,
                )
            )

        # 撞方法名检测
        for f in fields:
            last = f.path[-1]
            existing = cls.__dict__.get(last, _MISSING)
            if (
                    existing is not _MISSING
                    and callable(existing)
                    and not isinstance(existing, _ConfigSlot)
            ):
                raise ValueError(
                    f"configclass: field {last!r} on {cls.__qualname__} "
                    f"shadows an existing method"
                )

        # ── 共享声明校验 ────────────────────────────────────────────
        # 同一 NodeKey 允许多份声明（它们共享同一个 Resolver 节点），但同一个
        # NodeKey 的**类型 / 默认值 / validators 必须等价**。校验在任何全局表
        # 变更之前完成，冲突抛错时登记表保持原样——不留半登记状态。
        conflicts = _collect_declaration_conflicts(registry, cls, file, fields)
        if conflicts:
            raise ConfigDeclarationConflict("\n".join(conflicts))

        # 替换类属性为 _ConfigSlot。
        # 重复装饰时**不能** `continue`：注解类型 / 默认值可能已经变了，
        # 旧 slot 的快照必须跟着刷新（path / file 可能因重复装饰而变）。
        for f in fields:
            last = f.path[-1]
            existing = cls.__dict__.get(last)
            if isinstance(existing, _ConfigSlot):
                existing.path = f.path
                existing.type = f.type
                existing.default = f.default
                existing.file = file
                existing.owner = cls
                continue
            slot = _ConfigSlot(
                f.path, type=f.type, default=f.default, file=file, owner=cls,
            )
            setattr(cls, last, slot)

        class_info = ClassInfo(cls, class_path, file, tuple(fields), order)

        # 声明表以类对象为键：重复装饰或换 (file, path) 时直接覆盖旧登记，
        # 不需要额外的去重表；同前缀的其它类不受影响（并存的多份声明）。
        registry._classes[cls] = class_info  # noqa: SLF001  登记表私有表

        # 已装饰标记：`__repr__` 用它区分「装饰过但没字段」与「从没装饰」。
        cls.__configue_registered__ = True

        # 调试用 __repr__：只在用户没自定义时注入（用户写的永远优先）。
        # 重复装饰时替换掉我们自己上一次注入的那个（字段可能变了）。
        existing_repr = cls.__dict__.get("__repr__")
        if existing_repr is None or getattr(
                existing_repr, "_configue_generated", False,
        ):
            cls.__repr__ = _make_config_repr(cls)

        # 晚注册兜底：Configue 已构造时立即注入类型/默认值；早注册让
        # load() 的 Step 4 处理。必须在声明表更新之后。
        _inject_defaults_for_late_class(file, fields)

        return cls

    return decorator


# ---------------------------------------------------------------------------
# 共享声明：一致性校验
# ---------------------------------------------------------------------------

def _defaults_equal(one: Any, other: Any) -> bool:
    """两个声明默认值是否等价（``MISSING`` 只与 ``MISSING`` 等价）。"""
    if one is other:
        return True
    if one is _MISSING or other is _MISSING:
        return False
    try:
        return bool(one == other)
    except Exception:  # noqa: BLE001  比较不出来就当不一致
        return False


def _validators_equal(one: Any, other: Any) -> bool:
    """两组校验器是否等价（逐项 ``==``，**不比 identity**）。

    为什么不用 ``is``：共享声明要求「同一个格子的两种解释」完全一致，而
    ``lambda`` 每次求值都是新对象、且 ``==`` 恒假——**两个 lambda 永不相等
    是预期行为**：要共享声明就用可比较的校验器对象，即「同一个模块级函数」
    或「实现了 ``__eq__`` 的校验器类」（例：``@dataclass(frozen=True)`` 的
    ``Range``）。注意 ``functools.partial`` **不**实现 ``__eq__``（比较的是
    identity），它不能用来表达「等价的两份校验器」。

    比较本身抛异常当作「不一致」（宁可报冲突，也不能放过不一致的语义）。
    """
    one_items = tuple(one or ())
    other_items = tuple(other or ())
    if len(one_items) != len(other_items):
        return False
    for left, right in zip(one_items, other_items):
        if left is right:
            continue
        try:
            if not bool(left == right):
                return False
        except Exception:  # noqa: BLE001  比较不出来就当不一致
            return False
    return True


def _describe_declaration(cls: type, file: str, f: FieldInfo) -> str:
    """``Core (app.toml): bool = False`` 形式的一行声明摘要。

    路径信息已由 ``ClassInfo.path``（类级）或调用方的报错文案承载，这里不再
    重复打印 ``f.path``。
    """
    type_name = getattr(f.type, "__name__", None) or repr(f.type)
    default = "<no default>" if f.default is _MISSING else repr(f.default)
    return f"{cls.__qualname__} ({file}): {type_name} = {default}"


def _collect_declaration_conflicts(
        registry: DeclarationRegistry,
        cls: type,
        file: str,
        fields: list[FieldInfo],
) -> list[str]:
    """新声明与已登记声明之间的冲突描述（空列表 = 全部等价，可以共享）。

    比较键是 ``NodeKey = (file,) + field_path``：**不同 file 是不同节点**，
    天然互不校验。比较维度有三个：**类型**、**默认值**、**校验器**
    （``label`` / ``description`` / ``group`` / ``visibility`` / ``order``
    是纯展示信息，**不参与判定**——共享声明的两个类各渲染各自的展示元数据，
    谁也不会因此被静默丢弃：展示不决定「什么值能写进去」）。``validators``
    参与比较的原因：它决定「什么值能写进去」，两个类对同一节点给出不同
    校验规则时，自动建树只能选中一份（``_auto_groups`` 按节点去重，先声明
    者赢），另一份会被**静默丢弃**——那种「看起来都生效、实际只有一个生效」
    的状态正是本校验要防的。**不做并集合并**（那会掩盖冲突，且让「合法值
    集合」变成不可预测的推导结果）。

    同一个类自己的旧声明不参与比较——重复装饰允许改动注解、默认值与
    校验器，那是在刷新自己。
    """
    conflicts: list[str] = []
    reported: set[NodeKey] = set()
    for f in fields:
        node = _node_key(file, f.path)
        for other_cls, other_info in list(registry._classes.items()):  # noqa: SLF001
            if other_cls is cls:
                continue
            # 跨文件天然不同 NodeKey：显式跳过，省掉逐字段比较。
            if other_info.file != file:
                continue
            for other_f in other_info.fields:
                if _node_key(other_info.file, other_f.path) != node:
                    continue
                problems: list[str] = []
                if not _same_converter(f.type, other_f.type):
                    problems.append(
                        f"type {other_f.type!r} != {f.type!r}"
                    )
                if not _defaults_equal(f.default, other_f.default):
                    problems.append(
                        f"default {other_f.default!r} != {f.default!r}"
                    )
                if not _validators_equal(f.validators, other_f.validators):
                    problems.append(
                        f"validators {tuple(other_f.validators)!r} != "
                        f"{tuple(f.validators)!r}"
                    )
                if not problems:
                    continue
                # 同一节点只报第一个对不上的声明：多个类共享同一节点时，
                # 逐个罗列只会把同一条信息重复 N 遍。
                if node in reported:
                    break
                reported.add(node)
                # 报错文案展示完整 field_path（不含 file，file 已在方括号里）。
                conflicts.append(
                    f"configclass: conflicting declarations for "
                    f"[{file}] {'/'.join(f.path)} ({'; '.join(problems)})\n"
                    f"  + {_describe_declaration(cls, file, f)}\n"
                    f"  - {_describe_declaration(other_cls, other_info.file, other_f)}"
                )
    return conflicts


def _slots_of(cls: type) -> tuple[_ConfigSlot, ...]:
    """按声明顺序收集一个类（含基类）上的配置描述符。

    只认 ``_ConfigSlot``：类级覆盖（``Config.debug = True``）会把描述符换掉，
    被换掉的字段自然不在这里——与「类属性始终是 slot」的错误假设正好相反，
    本函数**不**假设它。子类同名字段覆盖基类（``path`` 去重，先出现者胜）。
    """
    seen: set[tuple[str, ...]] = set()
    out: list[_ConfigSlot] = []
    for base in cls.__mro__:
        for value in vars(base).values():
            if not isinstance(value, _ConfigSlot):
                continue
            if value.path in seen:
                continue
            seen.add(value.path)
            out.append(value)
    return tuple(out)


def _make_config_repr(cls: type) -> Callable[[Any], str]:
    """生成 ``Config()`` 的 ``__repr__``：列出每个字段的当前值。

    - ``Configue`` 未构造 → ``Config(<not initialized>)``（repr 永不抛异常）
    - 没被 ``@configclass`` 装饰过 → ``Config(<unregistered>)``
    - 字段没有值 → ``<missing>``
    - 取值 / 转换失败 → ``<error: ...>``
    - 值用 ``!r``（和 ``dataclass`` 一致；``bool`` / ``None`` 才看得出来）

    显示名用末级字段名（``slot.path[-1]``）——完整 field_path 前缀已在类级
    上下文里，逐字段重复打印前缀没有意义。**不查任何登记表**：描述符自带
    ``file`` / ``path``，repr 因此在 fork 出来的隔离表下也一样正确。
    """

    def __repr__(self) -> str:
        try:
            config = _get_configue()
        except ConfigMissingError:
            return f"{cls.__qualname__}(<not initialized>)"

        target = type(self)
        slots = _slots_of(target)
        if not slots and not getattr(target, "__configue_registered__", False):
            return f"{cls.__qualname__}(<unregistered>)"

        parts: list[str] = []
        for slot in slots:
            node = _node_key(slot.file, slot.path)
            if node not in config:
                parts.append(f"{slot.path[-1]}=<missing>")
                continue
            try:
                value = config.get(node)
            except Exception as exc:  # noqa: BLE001  repr 不能因为坏值炸掉
                parts.append(f"{slot.path[-1]}=<error: {exc}>")
                continue
            parts.append(f"{slot.path[-1]}={value!r}")

        return f"{cls.__qualname__}({', '.join(parts)})"

    __repr__._configue_generated = True  # type: ignore[attr-defined]
    return __repr__


def _same_converter(current: Any, wanted: Any) -> bool:
    """两个转换器是否等价。

    ``is`` 不够：``list[str]`` 这类泛型别名每次求值都是**新对象**，``is``
    永远为假，会让每次装饰都触发一次无意义的 ``register_type``（连带清缓存）。
    所以先比 ``is`` 再比 ``==``，比较本身抛异常就当作「不同」（宁可多注册一次，
    不能漏注册）。
    """
    if current is wanted:
        return True
    try:
        return bool(current == wanted)
    except Exception:  # noqa: BLE001  特殊形式比较不出来
        return False


def _inject_defaults_for_late_class(file: str, fields: list[FieldInfo]) -> None:
    """``configclass`` 在配置器已装配时，把字段的类型/默认值立即注入运行期。

    覆盖「晚于 ``load()`` 才注册的类」这一场景：``load()`` 只遍历**当时**的
    声明表，插件 / UI 模块通常在 ``load()`` 之后才被 import，装饰时若不做点
    什么，字段的默认值永远到不了运行期。

    「当前配置器」由 :func:`current_config` 给出（装配层注入的取值函数），
    本模块不 import 运行期实现：

    - 没有配置器：什么也不做，``load()`` 会处理；
    - 已存在值（文件里写了 / 运行期 ``set`` 过）：``overwrite=False``
      不覆盖；
    - 类型相同：不重复 ``register_type``，避免无意义的缓存失效。

    节点标识用 ``_node_key(file, f.path)``，与 ``_ConfigSlot`` / ``_make_config_repr``
    使用的完全一致。``file`` 由装饰器传入（即 ``@configclass(file=...)`` 的参数）。
    """
    inst = current_config()
    if inst is None:
        return

    for f in fields:
        node = _node_key(file, f.path)
        if not _same_converter(inst.converter_of(node), f.type):
            inst.register_type(node, f.type)
        # overwrite=False：文件值 / 运行期 set 过的值优先。没有 origin 的
        # 默认值与 load() 的默认值注入完全一致。
        if f.has_default and node not in inst:
            inst.inject_raw(node, f.default)
