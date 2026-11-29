#
"""配置层的**端口**：协议 + 删除哨兵 + 后端注册表。

本模块是「新配置管道」的契约层，只 import stdlib——它同时被
``configue``（序列化 / 业务）与 ``infrastructure``（codec 落盘）两侧依赖，
所以**不允许**出现任何 albuswall 内部 import：一旦它拖起别的包，两侧就都
被绑死了。

本模块定义的契约（全部是 ``Protocol`` + 一个具体的小注册表）：

``ParserBackend``
    一个**格式 codec**：把「文件文本」翻成结构树、把编辑树翻回文本、按后缀
    规则解析真实文件。codec **不做类型语义**（那是 ``Serializer`` 的事），
    只决定「这个值在这个格式里长什么样」。

``Serializer``
    typed ⇄ 结构树。``deserialize`` 合并默认值并按 schema / 默认值推断类型；
    ``serialize`` 反向把 typed 值降成 codec 能渲染的形态。

``BackendRegistry``
    以 ``name`` 为键的后端表（同名覆盖）。**故意**做成实例而不是全局表：
    装配层建一份、注入给运行期，测试与多实例互不干扰。

``ValueCodec``
    「文本 ⇄ typed 值」的类型转换原语。``Serializer`` **不自己实现**类型
    语义、也不 import 任何具体转换实现，只按本协议调用注入进来的 codec
    （默认实现是 :class:`configue.coercion.IniValueCodec`，由装配层选择）。

``TextStore``
    文件文本的读写原语（缺文件 / 编码 / 换行 / 权限 / 陈旧检测属于实现）。
    ``Configue`` 因此不直接碰 ``pathlib`` 的读写，落盘实现（
    ``infrastructure.config.textstore``）由装配层注入。

``DeclarationSource``
    声明表的最小只读视图（``registered_files`` / ``declarations``）。
    ``Configue`` 只认这两个方法，不认全局表长什么样。

``ConfigResolver``
    ``_ConfigSlot`` 描述符**唯一**允许调用的运行期面（读 / 写 / 类型 / 注入 /
    落盘调度）。它存在的作用是给 C9 那条约束一个类型表达：描述符只按公开面
    调用注入进来的 Resolver，不碰它的内部结构，因此 Resolver 可替换——而
    「当前 Resolver 是哪一个」由 ``configue.registry.use_config`` 的上下文决定，
    不是本协议的事。

不变量（下游实现依赖）：

R1
    所有方法**返回新对象**，绝不把入参的容器原地改掉再返回（调用方常常把
    自己缓存的树直接传进来）。
R2
    ``Serializer.deserialize`` 不得修改 ``defaults``——内部必须先
    ``deepcopy``，因为深度合并会就地往复制体里塞 override 的子对象。
R3
    ``defaults=None`` 与 ``defaults={}`` **完全等价**。
"""

from __future__ import annotations

from pathlib import Path
from typing import (
    Any,
    Callable,
    Final,
    Mapping,
    Protocol,
    runtime_checkable,
)

__all__ = [
    "ConfigTree",
    "Schema",
    "DeleteType",
    "DELETE",
    "EditLeaf",
    "EditTree",
    "ParserBackend",
    "Serializer",
    "BackendRegistry",
    "ValueCodec",
    "TextStore",
    "DeclarationSource",
    "ConfigResolver",
]

#: 解析结果 / typed 树：`{section: {key: value}}`（键可以是嵌套的 dict）
ConfigTree = dict[str, Any]

#: 类型声明表：`("core", "debug") -> bool`
Schema = Mapping[tuple[str, ...], type]


class DeleteType:
    """``DELETE`` 的类型。

    唯一存在意义是给编辑器 / 类型检查一个具体名字；实例只有 :data:`DELETE`
    一个（见 :func:`__reduce__`，pickle / deepcopy 之后仍是同一个单例）。

    语义：**falsy**。codec 侧拿到的编辑树里，值为它的叶子表示「删掉这个键」
    而不是「写一个空值」——两者在 INI 里都是 ``key =``，必须能区分。
    """

    __slots__ = ()

    _instance: DeleteType | None = None

    def __new__(cls) -> DeleteType:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return "DELETE"

    def __reduce__(self) -> Any:
        # pickle / deepcopy 都走这里：复制之后仍是同一个单例，
        # ``value is DELETE`` 这类身份判断才不会在深拷贝后静默失效。
        return (_get_delete, ())


def _get_delete() -> DeleteType:
    return DELETE


#: 编辑树里的「删除这个键」哨兵（falsy 单例）
DELETE: Final = DeleteType()

#: 编辑树的叶子：任何值，或 :data:`DELETE`
EditLeaf = Any | DeleteType

#: 编辑树：`{section: {key: EditLeaf}}`
EditTree = dict[str, Any]


@runtime_checkable
class ParserBackend(Protocol):
    """一个配置文件**格式**的 codec。

    只做形态转换，不做类型语义：

    * ``parse_text``：文本 → ``ConfigTree``（含格式内插值展开）。空文本 → ``{}``。
    * ``render_text``：``EditTree`` → 文本（``value is DELETE`` 表示删键）；
      写出去之前必须自校验**可回读性**，读不回来的值宁可报错。
    * ``resolve``：把「用户写的路径」解析成唯一存在的文件。
    """

    #: 注册表键（``"ini"`` / ``"json"`` / ...）
    name: str

    def parse_text(self, text: str) -> ConfigTree:
        """文本 → 结构树；不做类型转换。"""
        ...

    def render_text(
            self,
            tree: EditTree,
            *,
            original: str | None = None,
    ) -> str:
        """编辑树 → 文本；``value is DELETE`` 表示删除该键。

        ``original`` 是当前文件原文（有就逐行编辑，保留注释 / 顺序 / 排版；
        没有就按结构树重新排版）。格式不认识注释（JSON）时可以忽略它。
        """
        ...

    def resolve(self, base: Path) -> Path:
        """把 base 解析成唯一存在的文件路径。"""
        ...


@runtime_checkable
class Serializer(Protocol):
    """typed 树 ⇄ 结构树。"""

    def deserialize(
            self,
            str_tree: ConfigTree,
            *,
            schema: Schema | None = None,
            defaults: Mapping[str, Any] | None = None,
    ) -> ConfigTree:
        """结构树 → typed 树（含默认值合并与类型推断）。"""
        ...

    def serialize(
            self,
            typed_tree: EditTree,
            *,
            schema: Schema | None = None,
    ) -> EditTree:
        """typed 树 → codec 可渲染的形态；``DELETE`` 原样透传。"""
        ...


@runtime_checkable
class ValueCodec(Protocol):
    """「文本 ⇄ typed 值」的类型转换原语（与文件格式无关的那一半）。

    ``Serializer`` 只认这三个方法：格式 codec（``ParserBackend``）负责
    「值在这个格式里长什么样」，本协议负责「这段文本是什么类型」。**实现
    必须由装配层注入**——序列化器自己不 import 任何具体转换实现。

    三个方法都刻意不做 IO、不认文件、不缓存状态：纯函数语义（R1/R2 同样
    适用：返回新对象，不改入参）。
    """

    def to_typed(
            self,
            raw: str,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
    ) -> Any:
        """一段文本 → 声明类型的值。"""
        ...

    def coerce_native(
            self,
            value: Any,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
    ) -> Any:
        """已经解析成原生类型的值（JSON 的 ``true`` / ``1`` / 列表）→ 声明类型的值。"""
        ...

    def to_text(
            self,
            value: Any,
            declared: Any,
            *,
            converters: Mapping[Any, Callable[[str], Any]] | None = None,
            serializers: Mapping[Any, Callable[[Any], str]] | None = None,
    ) -> str:
        """typed 值 → 可落盘的文本形态（与 :meth:`to_typed` 对称）。"""
        ...


@runtime_checkable
class TextStore(Protocol):
    """配置文件**文本**的读写原语。

    ``Configue`` 只按本协议读写盘，因此「怎么读」（编码 / BOM / 换行 / 权限
    / 陈旧检测）完全由注入的实现决定；装配层的默认实现是
    ``infrastructure.config.textstore.TextFileStore``。

    R1：``read_text`` 返回新字符串（``str`` 不可变，天然满足）；``write_text``
    不得返回旧内容，写完即可视为落盘完成（实现负责原子性）。
    """

    def exists(self, path: Path) -> bool:
        """文件是否已经存在（缺文件与「读出来是空串」必须能区分）。"""
        ...

    def read_text(self, path: Path) -> str:
        """读全文；不存在的文件由调用方先用 :meth:`exists` 排除。"""
        ...

    def write_text(self, path: Path, text: str) -> None:
        """整篇写回（实现负责原子写 / 换行 / 权限）。"""
        ...


@runtime_checkable
class DeclarationSource(Protocol):
    """声明表的**只读**最小视图。

    ``Configue`` 需要的全部信息就这两项：登记了哪些文件、声明了哪些字段。
    具体实现通常是 ``configue.registry`` 模块本身（全局登记表），但也可以是
    测试里的一棵固定树——运行期不假设它是全局表。
    """

    # noinspection PyProtocol
    def registered_files(self) -> tuple[Any, ...]:
        """已 ``reg()`` 的文件（``FileInfo``），按 ``order`` 升序。"""
        ...

    # noinspection PyProtocol
    def declarations(self) -> tuple[Any, ...]:
        """已 ``@configclass`` 的声明（``ClassInfo``）。"""
        ...


@runtime_checkable
class ConfigResolver(Protocol):
    """描述符路由面：``_ConfigSlot`` **只**能调这几个方法。

    为什么要单独一个协议：``configue.registry`` 描述符需要运行期实例，但
    **不能** import ``configue.configue``（运行期实现，装配层才认识它）；
    同时它的调用面必须收窄，否则「Resolver 可替换」就成了一句空话。方法
    集合就是 C9 列出的那几项，一个不多（``register_default`` 之类的历史
    成员不在其中：描述符不用它）。

    ``node`` 的类型是 ``NodeKey = (file,) + field_path``（``tuple[str, ...]``），
    这里按 stdlib 类型标注，避免本模块拖起上层包（C1）。
    """

    def __contains__(self, node: object) -> bool:
        """节点有值（已声明默认值 / 文件里写了 / 运行期 ``set`` 过）。"""
        ...

    def get(self, node: tuple[str, ...]) -> Any:
        """按 ``NodeKey`` 取值；未命中抛 ``ConfigMissingError``。"""
        ...

    def set(self, node: tuple[str, ...], value: Any) -> None:
        """写值并标脏（落盘由 Resolver 自己安排）。"""
        ...

    def converter_of(self, node: tuple[str, ...]) -> Any:
        """节点声明的类型（没有声明时 ``None``）。"""
        ...

    def register_type(self, node: tuple[str, ...], type_: Any) -> None:
        """运行期补一个节点的声明类型。"""
        ...

    def inject_raw(
            self,
            node: tuple[str, ...],
            value: Any,
            *,
            overwrite: bool = True,
    ) -> None:
        """注入一个值（默认值补注入走这里）。"""
        ...

    def schedule_persist(self, file_name: str) -> None:
        """标记某个文件需要落盘。"""
        ...


class BackendRegistry:
    """后端注册表：``name`` → 后端实例，同名覆盖。

    只用 stdlib 的 dict，无锁——注册发生在装配期（单线程），运行期只读。
    实例由装配层持有并注入（``configue.bootstrap``），运行期读不到任何全局
    注册表。
    """

    __slots__ = ("_backends",)

    def __init__(self) -> None:
        self._backends: dict[str, ParserBackend] = {}

    def register(self, backend: ParserBackend) -> None:
        """登记一个后端；同名覆盖（幂等重注册不会报错）。"""
        name = getattr(backend, "name", None)
        if not isinstance(name, str) or not name:
            raise ValueError(
                f"backend must expose a non-empty str 'name', got {name!r} "
                f"({type(backend).__name__})"
            )
        self._backends[name] = backend

    def get(self, name: str) -> ParserBackend:
        """按名字取后端；未注册 → ``KeyError``。"""
        try:
            return self._backends[name]
        except KeyError:
            raise KeyError(
                f"no parser backend registered as {name!r}; "
                f"registered: {sorted(self._backends)}"
            ) from None

    def clear(self) -> None:
        """清空（测试 / 重新装配用；不动全局对象本身）。"""
        self._backends.clear()

    def names(self) -> tuple[str, ...]:
        """已注册的名字（注册顺序）。"""
        return tuple(self._backends)

    def __contains__(self, name: object) -> bool:
        return name in self._backends

    def __len__(self) -> int:
        return len(self._backends)

    def __repr__(self) -> str:
        return f"BackendRegistry({', '.join(self._backends) or 'empty'})"
