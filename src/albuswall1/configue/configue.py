#
"""配置器运行期（薄实现）。

依赖注入
========

本类**不自己找任何依赖**，四件协作者全部由构造参数注入：

==================  =============================================  ==================
``registry``        声明表**快照**（``registry.Declarations``）：     ``DeclarationRegistry.snapshot()``
                    ``registered_files()`` / ``declarations()``      或测试里的固定树
``backends``        格式 codec 表（``ports.BackendRegistry``）     ini / json codec
``serializer``      typed ⇄ 结构树（``ports.Serializer``）        ``DefaultSerializer``
``textstore``       文件**文本**读写（``ports.TextStore``）        ``TextFileStore``
==================  =============================================  ==================

第一个参数接受任何满足 ``ports.DeclarationSource`` 的对象，但**只在构造时
读一次**（收口成 ``Declarations`` 冻结快照）：之后的 ``reg()`` /
``@configclass`` 不会悄悄改变一个已装配实例的行为，多实例之间也不会通过
模块级登记表互相污染。晚注册的类走 ``register_type`` / ``inject_raw`` 这条
显式通道（见 ``registry._inject_defaults_for_late_class``）。

另有可选的 ``serializers``（``{格式名: Serializer}``）：不同格式的**落盘形态**
不一样（INI 只认文本叶子，JSON 认原生 ``true`` / ``1`` / 数组），所以按文件
后端名选序列化器，缺省回落到 ``serializer``。同样是注入，不是本类自己挑。

四个都是**必填**关键字参数：缺一个就 ``ValueError``，本类不会退回任何
「默认实现」（那等于把实现选择偷偷搬回领域层）。唯一装配点是
``configue.bootstrap.setup_config()``。

构造函数**没有全局副作用**：它既不写 ``_current`` 也不写 ``Configue._instance``。
「谁是当前 Resolver」是上下文（``contextvars``）的事实，由装配层显式建立：

* :meth:`Configue.bind`：常驻绑定（``setup_config`` 用），token 记下来给
  :meth:`Configue.close` 还原；
* ``registry.use_config(cfg)``：作用域绑定（测试 / 嵌套 / 并发任务用）。

两者写的是**同一个** ContextVar，所以单实例与多实例走同一条路径：单实例
只是「在最外层绑一次」。``Configue._instance`` 退化成遗留观测点，不参与
任何取值路由。

键空间
======

运行期 Resolver 的键空间是 ``NodeKey = (file,) + field_path``（见
``registry.NodeKey``）。``field_path`` 由 ``@configclass(path=...)`` 的前缀 +
字段名组成，**长度任意**：

* ``node in config`` / ``config.get(node)`` / ``config.set(node, value)``；
* 人写的键：``config.get_item("main.log.level")`` / ``"main/log/level"`` /
  ``"log.level"``（省略文件名时按 ``field_path`` 唯一匹配，重名即报歧义）；
* ``config.keys()`` / ``config.nodes()`` 列出现有键；
* ``resolver`` 协议面：``get_typed`` / ``converter_of`` / ``register_type`` /
  ``inject_raw`` / ``schedule_persist``（``_ConfigSlot`` 的描述符路由）。

它做什么
========

1. 读盘：按 ``FileInfo.order`` **升序**逐个读已登记的配置文件（路径解析归
   codec，读文本归注入的 ``textstore``），把每棵树按 ``@configclass`` 声明的
   类型 / 默认值定型后逐 ``NodeKey`` 合并（order 大的后写入、赢）；
2. 定型：默认值只填空，文件值优先；
3. 值访问：``get`` / ``get_item`` / ``set`` / ``__contains__`` / ``values`` /
   ``keys``；
4. 脏标记 + 落盘：``set()`` 标脏，``flush()`` 把脏文件的当前值按 codec
   ``render_text``（带原文时保留注释 / 排版）写回，失败的文件保持脏。

它**不做什么**
==============

* 不选实现（codec / serializer / textstore 都是注入的）；
* 不做 schema 内省面、``tree`` 三层视图、``unload()`` / ``reset()``；
* 不做 autosave 调度：``flush()`` 只在被显式调用时落盘。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Mapping

from .errors import (
    ConfigAmbiguousKey,
    ConfigError,
    ConfigMissingError,
)
from .registry import Declarations, NodeKey
from .strictness import DEFAULT_STRICTNESS, Strictness

if TYPE_CHECKING:  # 只做注解：四种协作者都是注入进来的
    from .ports import (
        BackendRegistry,
        DeclarationSource,
        Serializer,
        TextStore,
    )
    from .registry import ClassInfo, FileInfo

__all__ = ["Configue"]

_logger = logging.getLogger(__name__)

#: 内部缺失标记：``get()`` 未命中且没给 default 时用来区分「没给」
_UNSET: Any = object()

#: 键的分隔符（``main.log.level`` / ``main/log/level`` 等价）
_SEPARATORS = (".", "/")


def _as_declarations(source: Any) -> Declarations:
    """把注入的声明源收口成冻结快照（``Declarations`` 原样返回）。

    只做**派生**，不做**兜底**：拿不到 ``registered_files`` /
    ``declarations`` 就说明注入的东西不是声明源，直接报错——本类不会自己
    去摸模块级登记表（那会把全局性请回来）。
    """
    if isinstance(source, Declarations):
        return source
    try:
        files = tuple(source.registered_files())
        classes = tuple(source.declarations())
    except AttributeError as exc:
        raise ValueError(
            "Configue requires a declaration source exposing "
            "registered_files() / declarations() (or a Declarations "
            f"snapshot); got {type(source).__name__}"
        ) from exc
    return Declarations(files=files, classes=classes)


def _check_strictness_agrees(
        strictness: Strictness,
        serializer: Any,
        serializers: Mapping[str, Any] | None,
) -> None:
    """``Configue`` 声明的级别必须与注入的 codec 一致（否则就是两套说法）。

    转换发生在 codec 里，而 ``strictness`` 是架构级决策：两处不一致时「配置
    说要 fail-fast、实际却吞掉错误」这类漂移最难查。装配层（``ConfigAssembler``）
    用同一个 ``spec.strictness`` 构造两边，所以正常装配永远一致；这条校验是给
    手工注入／测试替身的护栏。注入对象没有 ``strictness`` 时跳过（只校验
    「说得出来」的那些）。
    """
    candidates: list[Any] = [serializer]
    candidates.extend((serializers or {}).values())
    for item in candidates:
        codec = getattr(item, "codec", item)
        declared = getattr(codec, "strictness", None)
        if declared is not None and declared is not strictness:
            raise ValueError(
                f"Configue: strictness={strictness.value} disagrees with the "
                f"injected codec's strictness={getattr(declared, 'value', declared)!r}; "
                "build the codec with the same Strictness (assembly does this "
                "from ConfigSpec.strictness)"
            )


class Configue:
    """薄配置运行期：多文件合并 + typed 值 + 键查询 + 落盘（全注入）。"""

    #: 当前实例。**只有** :meth:`bind` 会写它（装配层显式调用），构造函数
    #: 绝不产生全局副作用。运行期路由走 ``registry._current``（见
    #: ``registry.use_config``），这个类属性只是**遗留观测点**（日志装配 /
    #: 测试读它），不参与任何取值路径。
    _instance: ClassVar["Configue | None"] = None

    def __init__(
            self,
            registry: "Declarations | DeclarationSource",
            *,
            backends: "BackendRegistry",
            serializer: "Serializer",
            textstore: "TextStore",
            base_dir: str | Path | None = None,
            serializers: Mapping[str, "Serializer"] | None = None,
            strictness: Strictness = DEFAULT_STRICTNESS,
    ) -> None:
        missing = [
            name for name, value in (
                ("registry", registry),
                ("backends", backends),
                ("serializer", serializer),
                ("textstore", textstore),
            )
            if value is None
        ]
        if missing:
            raise ValueError(
                "Configue requires injected dependencies: "
                f"{', '.join(missing)}; assembly belongs to "
                "configue.bootstrap.setup_config()"
            )

        if not isinstance(strictness, Strictness):
            raise ValueError(
                f"Configue: strictness must be a Strictness member, "
                f"got {strictness!r} ({type(strictness).__name__})"
            )
        _check_strictness_agrees(strictness, serializer, serializers)

        #: 声明表**冻结快照**（构造时收口一次；之后 registry 再变也不回灌）
        self._decls = _as_declarations(registry)
        #: 读方向的容错级别（转换的执行点在注入的 codec 上，这里只是声明 +
        #: 一致性校验：装配层把同一个值同时交给 codec 与 Configue）
        self._strictness = strictness
        self._backends = backends
        self._serializer = serializer
        #: 按格式名覆盖的序列化器（INI / JSON 的落盘形态不同）
        self._serializers: dict[str, Serializer] = dict(serializers or {})
        self._textstore = textstore
        self._base_dir = (
            Path(base_dir).expanduser().resolve() if base_dir is not None else None
        )
        self._lock = threading.RLock()
        #: ``bind()`` 的 ContextVar token（``close()`` 用它还原上一个 Resolver）
        self._bind_token: Any = None

        #: 已读入的结构树：``file name → tree``（按 load 顺序）
        self._trees: dict[str, Mapping[str, Any]] = {}
        #: 读盘时的原文：``file name → text``（落盘时逐行编辑用，保留注释）
        self._texts: dict[str, str] = {}
        #: 文件里写过的 raw 值：``NodeKey → value``（合并后，仅作调试）
        self._raw: dict[NodeKey, Any] = {}
        #: typed 值（唯一真值来源）：``NodeKey → value``
        self._flat: dict[NodeKey, Any] = {}
        #: 已加载文件：``name → FileInfo(loaded=True, resolved_path=...)``
        self._loaded: dict[str, "FileInfo"] = {}
        #: 运行期补的类型（``register_type``）
        self._types: dict[NodeKey, Any] = {}
        #: 运行期注入的值（``inject_raw``，例如默认值补注入）
        self._injected: dict[NodeKey, Any] = {}
        #: 待落盘的文件名
        self._dirty: set[str] = set()

    # ------------------------------------------------------------------
    # 绑定 / 基本属性
    # ------------------------------------------------------------------

    def bind(self) -> "Configue":
        """把 ``self`` 设为**当前作用域**的 Resolver（装配层显式调用）。

        等价于对当前上下文执行一次常驻的 ``use_config(self)``：token 记下来，
        :meth:`close` 时还原（于是「装第二个 → 关第二个」会退回第一个，而不是
        回到空）。构造**不做**这件事（构造函数无全局副作用，C4）。

        返回 ``self``，便于容器 / 装配代码的链式书写。
        """
        from .registry import _current  # noqa: PLC0415  延迟 import 避免环

        self._bind_token = _current.set(self)
        # 遗留观测点（日志装配 / 存量测试读它）；不参与任何取值路由。
        Configue._instance = self
        return self

    def close(self) -> None:
        """清脏标记 + 撤销**本上下文内**的绑定 + 清掉全局观测点。

        三件事，边界很清楚：

        * 脏标记：本实例自己的状态；
        * ``_current``：只撤销 ``bind()`` 那次（``reset(token)``，嵌套时恢复到
          外层 Resolver）；
        * ``_instance``：进程级观测点，无条件清掉（它不参与任何路由）。

        **跨上下文关实例是调用方 bug，本方法不负责修它**：``bind()`` 在 A
        上下文、``close()`` 在 B 上下文时，``reset(token)`` 必然失败（token 属于
        另一个 Context）。此时**只清 ``_instance``，不碰 ``_current``**——
        B 上下文里的 ``_current`` 是 B 自己的局部状态，B 里该生效哪个 Resolver
        只有 B 知道；在这里 ``set(None)`` 会把 B 里另一个 Configue 的绑定一起
        抹掉。A 里这个实例「还挂着」正是事实：要撤，得在 A 里关。

        多实例顺序
        ----------
        ``_current`` 是单个 ``ContextVar``，``reset(token)`` **不**校验 token 是否
        来自最近一次 ``set``：它只是把值还原成该 token 创建时的旧值。所以
        「A ``bind()`` → B ``bind()`` → A ``close()``」不会抛，但 ``_current`` 会被
        还原成 **A bind 之前**的值（不是 B）；接着 B ``close()`` 再把 ``_current``
        还原成 A——一个已经关闭的实例。

        结论：同一上下文内多次 ``bind()`` 时，``close()`` **必须按 bind 的反序**
        （后 bind 的先 close）。``setup_config(close_previous=False)`` 的多实例
        场景由调用方自己保证反序；违反时不会抛异常，只是 ``_current`` 会指向
        已关闭的实例。``ChainResolver``（见 ``registry._current`` 的 TODO）落地前
        这是已知约束。
        """
        from .registry import _current  # noqa: PLC0415  延迟 import 避免环

        with self._lock:
            self._dirty.clear()

        token = self._bind_token
        self._bind_token = None
        if token is not None:
            try:
                _current.reset(token)
            except (RuntimeError, ValueError) as exc:
                # 跨上下文（或 token 已被 reset 过）：_current 属于那个上下文，
                # 本方法无权改写它——只留下可诊断的日志，不动 _current。
                _logger.debug(
                    "Configue.close(): cannot reset the binding of %r from this "
                    "context (%s); leaving _current untouched (close it in the "
                    "context that bound it)",
                    self, exc,
                )

        if Configue._instance is self:
            Configue._instance = None

    @property
    def base_dir(self) -> Path | None:
        """配置文件所在目录。"""
        return self._base_dir

    @property
    def strictness(self) -> Strictness:
        """读方向的容错级别（语义见 ``configue.strictness``）。

        执行点在注入的 ``ValueCodec`` 上（``serializer.codec.strictness``）；
        本属性是「这个实例被声明成什么级别」的只读视图，构造时已校验两者一致。
        """
        return self._strictness

    @property
    def registry(self) -> Declarations:
        """装配时收口的**声明快照**（只读；内省 / 测试用）。

        想要「活表」看 ``config_registry`` 容器键（那是 ``DeclarationRegistry``
        或等价的 ``DeclarationSource``），本实例只认自己的快照。
        """
        return self._decls

    @property
    def resolver(self) -> "Configue":
        """``registry._ConfigSlot`` 兼容视图。

        本类自己就实现了 ``_ConfigSlot`` 需要的那几个成员（``__contains__``
        / ``get_typed`` / ``set`` / ``converter_of`` / ``register_type`` /
        ``inject_raw`` / ``schedule_persist``），所以这里返回 ``self`` 而不是
        再造一个中间视图对象——少一层间接，依赖也只有一份。
        """
        return self

    @property
    def dirty(self) -> tuple[str, ...]:
        """被 ``set()`` 标脏、尚未落盘的文件名。"""
        with self._lock:
            return tuple(sorted(self._dirty))

    def files(self) -> tuple["FileInfo", ...]:
        """已登记的配置文件（按 ``order`` 升序；加载过的带 ``resolved_path``）。"""
        infos = tuple(sorted(self._decls.registered_files(), key=lambda f: f.order))
        return tuple(self._loaded.get(f.name, f) for f in infos)

    def classes(self) -> tuple["ClassInfo", ...]:
        """已登记的配置类声明。"""
        return tuple(self._decls.declarations())

    # ------------------------------------------------------------------
    # 加载：多文件合并
    # ------------------------------------------------------------------

    def load(self, *, partial: bool = False) -> tuple[str, ...]:
        """读入全部未加载的文件并重建值表；幂等。

        合并规则：按 ``FileInfo.order`` 升序逐个文件读盘，把每棵树定型后逐
        ``NodeKey`` 写入（后读的赢）——``NodeKey[0]`` 是源文件，跨文件同名
        ``field_path`` 因此在 Resolver 里是**不同节点**，不会互相覆盖。

        Args:
            partial: ``True`` 时读盘错误不抛异常（跳过并记 warning）。

        Returns:
            本次真正读入的文件名（按加载顺序）。
        """
        errors: list[str] = []
        loaded: list[str] = []

        with self._lock:
            for finfo in sorted(
                    self._decls.registered_files(), key=lambda f: f.order,
            ):
                if finfo.name in self._loaded:
                    continue
                try:
                    path, tree = self._read_one(finfo)
                except FileNotFoundError as exc:
                    if finfo.optional:
                        # optional：缺文件不算错，用占位路径标成已加载
                        path, tree = self._placeholder(finfo), {}
                    else:
                        errors.append(f"[{finfo.name}] {exc}")
                        continue
                except Exception as exc:  # noqa: BLE001  读盘/解析失败不炸整个 load
                    errors.append(f"[{finfo.name}] {exc}")
                    continue

                self._trees[finfo.name] = tree
                self._loaded[finfo.name] = replace(
                    finfo, loaded=True, resolved_path=path,
                )
                loaded.append(finfo.name)

            if errors and not partial:
                raise ConfigError("config load failed: " + "; ".join(errors))
            for message in errors:
                _logger.warning("config load skipped %s", message)

            self._rebuild()

        if loaded:
            _logger.debug(
                "config loaded: files=%r keys=%d", loaded, len(self._flat),
            )
        return tuple(loaded)

    def _read_one(self, finfo: "FileInfo") -> tuple[Path, Mapping[str, Any]]:
        """解析路径（codec）→ 读文本（注入的 textstore）→ 结构树（codec）。"""
        backend = self._backend_for(finfo)
        base = Path(
            finfo.file_path
            if Path(finfo.file_path).is_absolute()
            else (self._base_dir or Path.cwd()) / finfo.file_path
        )
        path = backend.resolve(base) if hasattr(backend, "resolve") else base
        if not self._textstore.exists(path):
            raise FileNotFoundError(f"config file not found: {path}")
        text = self._textstore.read_text(path)
        tree = backend.parse_text(text)
        self._texts[finfo.name] = text
        return Path(path), tree if isinstance(tree, Mapping) else {}

    def _serializer_for(self, finfo: "FileInfo") -> "Serializer":
        """按文件格式选序列化器（注入的映射优先，否则用默认那个）。"""
        name = getattr(finfo.backend, "value", finfo.backend)
        return self._serializers.get(str(name), self._serializer)

    def _backend_for(self, finfo: "FileInfo") -> Any:
        """取文件格式对应的后端（**必须**已注入对应 codec）。"""
        name = getattr(finfo.backend, "value", finfo.backend)
        try:
            return self._backends.get(str(name))
        except KeyError:
            raise ConfigError(
                f"no parser backend registered as {name!r} "
                f"for config file {finfo.name!r}"
            ) from None

    def _placeholder(self, finfo: "FileInfo") -> Path:
        return (self._base_dir or Path.cwd()) / finfo.file_path

    def _rebuild(self) -> None:
        """结构树 + 声明类型/默认值 → typed 值表（NodeKey 键空间）。"""
        schemas = self._schema_by_file()
        defaults = self._defaults_by_file()
        flat: dict[NodeKey, Any] = {}
        raw: dict[NodeKey, Any] = {}

        for name, tree in self._trees.items():
            finfo = self._loaded.get(name)
            serializer = (
                self._serializer if finfo is None
                else self._serializer_for(finfo)
            )
            typed = serializer.deserialize(
                tree,
                schema=schemas.get(name, {}),
                defaults=defaults.get(name, {}),
            )
            for path, value in _flatten(typed).items():
                flat[(name,) + path] = value
            for path, value in _flatten(tree).items():
                raw[(name,) + path] = value

        flat.update(self._injected)  # 运行期注入的值优先
        self._raw = raw
        self._flat = flat

    def _schema(self) -> dict[NodeKey, Any]:
        """``NodeKey → 声明类型``（含运行期 ``register_type`` 补的）。"""
        schema: dict[NodeKey, Any] = {}
        for info in self._decls.declarations():
            for f in info.fields:
                schema[(info.file,) + f.path] = f.type
        schema.update(self._types)
        return schema

    def _schema_by_file(self) -> dict[str, dict[tuple[str, ...], type]]:
        """``file name → {field_path: 类型}``（过滤掉别的文件的声明）。"""
        out: dict[str, dict[tuple[str, ...], type]] = {}
        for info in self._decls.declarations():
            bucket = out.setdefault(info.file, {})
            for f in info.fields:
                bucket[f.path] = f.type
        return out

    def _defaults_by_file(self) -> dict[str, dict[str, Any]]:
        """``file name → 嵌套默认值树``（只收写了默认值的字段）。

        嵌套结构按完整 ``field_path`` 展开，因此任意深度都能落到同一棵树里。
        """
        out: dict[str, dict[str, Any]] = {}
        for info in self._decls.declarations():
            for f in info.fields:
                if f.has_default:
                    _nest_into(out.setdefault(info.file, {}), f.path, f.default)
        return out

    # ------------------------------------------------------------------
    # 值访问（键是 ``NodeKey``）
    # ------------------------------------------------------------------

    def get(self, node: NodeKey, default: Any = _UNSET) -> Any:
        """按 ``NodeKey`` 取值；未命中时返回 ``default``，没给则抛错。"""
        key = tuple(node)
        with self._lock:
            if key in self._flat:
                return self._flat[key]
        if default is not _UNSET:
            return default
        file = key[0] if key else None
        raise ConfigMissingError(
            f"[{file}] {'/'.join(key[1:])} has no value",
            path=key[1:], file=file,
        )

    def get_item(self, spec: str, default: Any = _UNSET) -> Any:
        """按**人写的键**取值：``"main.log.level"`` / ``"main/log/level"`` /
        ``"log.level"``（省略文件名时按 ``field_path`` 唯一匹配）。

        ``default`` 未给时，未命中 / 歧义都抛 ``ConfigError`` 子类（见
        :meth:`find_node`）；给了就返回 ``default``，不抛。
        """
        try:
            node = self.find_node(spec)
        except ConfigError:
            if default is _UNSET:
                raise
            return default
        return self.get(node) if default is _UNSET else self.get(node, default)

    def find_node(self, spec: str) -> NodeKey:
        """把 ``spec`` 解析成唯一的 ``NodeKey``。

        匹配顺序（每一档内部先命中先返回）：

        1. 精确节点（``("main", "log", "level")``）；
        2. ``field_path`` 精确匹配（``"log.level"``，不含文件名）；
        3. ``NodeKey`` 后缀匹配（``"level"``）——最短写法。

        命中多个节点时：若其中恰好有一个属于 ``spec`` 首段那个**已登记的
        文件名**，取它（显式文件名优先）；否则抛 :class:`ConfigAmbiguousKey`
        （报出全部候选，让调用方补全文件名）。一个都没命中时，``spec`` 首段
        是文件名就按文件报缺失，否则抛通用的 :class:`ConfigMissingError`。
        声明了但文件里没值的字段同样算命中，``get()`` 会给出「无值」。
        """
        parts = _split_key(spec)
        if not parts:
            raise ConfigMissingError(f"{spec!r} is not a config key")

        with self._lock:
            pool = set(self._flat)
        pool.update(self._declared_nodes())
        file_names = set(self._decls.file_names)

        matches = _match_nodes(parts, pool)
        if len(matches) == 1:
            return matches[0]

        if not matches:
            if parts[0] in file_names:
                raise ConfigMissingError(
                    f"[{parts[0]}] {'/'.join(parts[1:])} has no value",
                    path=tuple(parts[1:]), file=parts[0],
                )
            raise ConfigMissingError(
                f"no config key matches {spec!r}; "
                f"run `config keys` to list available keys",
                path=tuple(parts),
            )

        # 多个候选：显式写了文件名就优先它（``main.core.port`` 里 ``main``）
        in_file = [node for node in matches if node[0] == parts[0]]
        if len(in_file) == 1:
            return in_file[0]
        raise ConfigAmbiguousKey(
            f"config key {spec!r} is ambiguous; candidates: "
            + ", ".join(".".join(node) for node in matches),
            path=tuple(parts),
            candidates=tuple(matches),
        )

    def _declared_nodes(self) -> tuple[NodeKey, ...]:
        """声明了（``@configclass``）的全部节点，无论文件里有没有值。

        取快照里的声明 + 运行期 ``register_type`` 补进来的节点：晚于装配才
        装饰的类虽然不在快照里，但它们的节点是真实存在的配置项
        （``keys(include_unset=True)`` 不该把它们漏掉）。
        """
        declared = [
            (info.file,) + f.path
            for info in self._decls.declarations()
            for f in info.fields
        ]
        known = set(declared)
        declared.extend(node for node in self._types if node not in known)
        return tuple(declared)

    def set(self, node: NodeKey, value: Any, *, persist: bool = True) -> None:
        """写入一个值并标脏（落盘由 :meth:`flush` 完成）。"""
        key = tuple(node)
        with self._lock:
            self._flat[key] = value
            if persist and key:
                self._dirty.add(key[0])
        _logger.debug("config set: %r = %r", key, value)

    def __contains__(self, node: object) -> bool:
        try:
            key = tuple(node)  # type: ignore[arg-type]
        except TypeError:
            return False
        with self._lock:
            return key in self._flat

    def nodes(self) -> tuple[NodeKey, ...]:
        """有值的全部节点（``NodeKey``）。"""
        with self._lock:
            return tuple(self._flat)

    def keys(self, *, include_unset: bool = False) -> tuple[str, ...]:
        """全部配置项的键（展示形态：``"main.log.level"``）。

        ``include_unset=True`` 时把「已声明但文件里没有值」的键也算进来
        （它们仍然是配置项，只是取不到值）。
        """
        with self._lock:
            valued = set(self._flat)
        nodes = set(valued)
        if include_unset:
            nodes.update(self._declared_nodes())
        return tuple(".".join(node) for node in sorted(nodes))

    def values(self) -> dict[str, dict[str, Any]]:
        """typed 值的嵌套快照：``{file: field_path 展开的嵌套树}``（副本）。

        键空间是 ``NodeKey = (file,) + field_path``，所以外层恒为文件名，
        内层按完整 ``field_path`` 逐级嵌套（深度任意）。
        """
        tree: dict[str, dict[str, Any]] = {}
        with self._lock:
            for node, value in self._flat.items():
                if not node:
                    continue
                _nest_into(tree.setdefault(node[0], {}), node[1:], value)
        return tree

    def key_count(self) -> int:
        """typed 值的条目数（``values()`` 里的叶子数）。"""
        with self._lock:
            return len(self._flat)

    def converter_of(self, node: NodeKey) -> Any:
        """节点声明的类型（没有声明 / 未补注册时 ``None``）。"""
        return self._schema().get(tuple(node))

    def register_type(self, node: NodeKey, type_: Any) -> None:
        """运行期补一个节点的声明类型（晚于 ``load()`` 的 ``@configclass``）。"""
        self._types[tuple(node)] = type_

    def inject_raw(
            self, node: NodeKey, value: Any, *, overwrite: bool = True,
    ) -> None:
        """注入一个值（默认值补注入走这里；``overwrite=False`` 不顶替已值）。"""
        key = tuple(node)
        with self._lock:
            if overwrite or key not in self._flat:
                self._injected[key] = value
                self._flat[key] = value

    def register_default(self, node: NodeKey, value: Any) -> None:
        """声明默认值（当前只记日志）。

        薄实现没有「删掉文件里那行后回退默认值」的 reset 路径，所以这里不写
        任何状态；保留方法是为了 ``_ConfigSlot`` 的路由面完整。
        """
        _logger.debug("resolver.register_default(%r)", (tuple(node),))

    def get_typed(self, node: NodeKey) -> Any:
        """``_ConfigSlot`` 的读取路由（同一份 ``get``）。"""
        return self.get(node)

    def schedule_persist(self, file_name: str) -> None:
        """标记某个文件需要落盘（``_ConfigSlot.__set__`` 的回调）。"""
        with self._lock:
            self._dirty.add(file_name)
        _logger.debug("config dirty: %s", file_name)

    # ------------------------------------------------------------------
    # 落盘
    # ------------------------------------------------------------------

    def flush(self) -> tuple[str, ...]:
        """把脏文件的当前值写回盘，返回**成功落盘**的文件名。

        每个文件独立处理：typed 值 → ``serializer.serialize``（带 schema）→
        codec ``render_text``（带原文时逐行编辑，保留注释 / 顺序 / 排版）→
        ``textstore.write_text``（原子写 / 换行 / 权限）。

        失败的文件**保持脏标记**并把错误汇总成 ``ConfigError``：半途放弃写入
        不会让「已改的值」变成「已经存了」。
        """
        with self._lock:
            pending = tuple(sorted(self._dirty))
            self._dirty.difference_update(pending)
        if not pending:
            return ()

        errors: list[str] = []
        for name in pending:
            try:
                self._persist_file(name)
            except Exception as exc:  # noqa: BLE001  单文件失败不影响别的文件
                with self._lock:
                    self._dirty.add(name)
                errors.append(f"[{name}] {exc}")

        if errors:
            raise ConfigError("config flush failed: " + "; ".join(errors))
        return pending

    def _persist_file(self, name: str) -> None:
        """写回一个文件（见 :meth:`flush`）。"""
        finfo = self._loaded.get(name)
        if finfo is None:
            known = {f.name: f for f in self._decls.registered_files()}
            finfo = known.get(name)
        if finfo is None:
            raise ConfigError(f"cannot persist unknown config file {name!r}")
        if finfo.resolved_path is None:
            base = Path(
                finfo.file_path
                if Path(finfo.file_path).is_absolute()
                else (self._base_dir or Path.cwd()) / finfo.file_path
            )
            backend = self._backend_for(finfo)
            path = Path(
                backend.resolve(base) if hasattr(backend, "resolve") else base
            )
        else:
            path = Path(finfo.resolved_path)

        schema = self._schema_by_file().get(name, {})
        typed_tree = self._typed_tree_of(name)
        edits = self._serializer_for(finfo).serialize(typed_tree, schema=schema)
        backend = self._backend_for(finfo)
        text = backend.render_text(edits, original=self._texts.get(name))

        self._textstore.write_text(path, text)
        with self._lock:
            self._texts[name] = text
            self._loaded[name] = replace(
                finfo, loaded=True, resolved_path=path,
            )
        _logger.debug("config persisted: %s → %s", name, path)

    def _typed_tree_of(self, name: str) -> dict[str, Any]:
        """一个文件的当前 typed 值（嵌套树，按 ``field_path`` 分层）。"""
        tree: dict[str, Any] = {}
        with self._lock:
            for node, value in self._flat.items():
                if node and node[0] == name:
                    _nest_into(tree, node[1:], value)
        return tree

    def __repr__(self) -> str:
        return (
            f"Configue(base_dir={self._base_dir!r}, "
            f"files={[f.name for f in self.files()]}, keys={len(self._flat)})"
        )


# ---------------------------------------------------------------------------
# 键解析 / 结构树 ↔ 扁平表
# ---------------------------------------------------------------------------

def _split_key(spec: str) -> tuple[str, ...]:
    """``"main.log.level"`` / ``"main/log/level"`` → ``("main","log","level")``。

    两种分隔符混用也可以；空段被忽略（``"main..level"`` 与
    ``"main.level"`` 等价），纯空白返回空元组。传 ``tuple`` 时原样返回
    （便利：调用方手里已经有 ``NodeKey`` 时不必自己拼）。
    """
    if not isinstance(spec, str):
        return tuple(spec)  # type: ignore[arg-type]  兼容传 tuple 的调用方
    text = spec.strip()
    if not text:
        return ()
    for sep in _SEPARATORS[1:]:
        text = text.replace(sep, _SEPARATORS[0])
    return tuple(part for part in text.split(_SEPARATORS[0]) if part)


def _match_nodes(
        parts: tuple[str, ...],
        pool: set[NodeKey],
) -> list[NodeKey]:
    """按「精确节点 → ``field_path`` → 后缀」三档匹配，返回第一档的命中。"""
    key = tuple(parts)
    exact = [node for node in pool if node == key]
    if exact:
        return exact
    by_path = [node for node in pool if tuple(node[1:]) == key]
    if by_path:
        return by_path
    return [node for node in pool if tuple(node[-len(key):]) == key]


def _flatten(
        tree: Mapping[str, Any],
        prefix: tuple[str, ...] = (),
) -> dict[tuple[str, ...], Any]:
    """结构树 → ``{field_path: 叶子值}``；容器递归，深度任意。"""
    out: dict[tuple[str, ...], Any] = {}
    for key, value in tree.items():
        here = prefix + (str(key),)
        if isinstance(value, Mapping):
            out.update(_flatten(value, here))
        else:
            out[here] = value
    return out


def _nest_into(tree: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """把 ``path → value`` 塞进嵌套 dict（沿路径惰性建中间层）。"""
    if not path:  # 空路径：整棵树就是值（理论上不会出现）
        tree[""] = value
        return
    current = tree
    for part in path[:-1]:
        nested = current.get(part)
        if not isinstance(nested, dict):
            nested = {}
            current[part] = nested
        current = nested
    current[path[-1]] = value
