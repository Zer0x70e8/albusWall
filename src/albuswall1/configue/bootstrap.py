#
"""配置装配（bootstrap）：本包的**唯一组装点**。

两个阶段，一个模块——边界是「谁声明、谁装配」：

================================  =============================================
1. ``registry_config(container,   **登记**：把「要什么」压成 :class:`ConfigSpec`
   config_dir, file_name)``        （目录 / 文件名 / 注册名 / 格式集合 / 显式
                                   实现覆盖），按 spec 登记配置文件。不构造
                                   ``Configue``、**不注册** ``config`` 别名。
2. ``setup_config(container)``    **组装**：从容器取 spec →
                                   ``ConfigAssembler.assemble(spec)`` → ``load()``
                                   → ``bind()`` → 写进容器
                                   （``config`` / ``configue``）。
================================  =============================================

顺序契约::

    registry_config(container, config_dir, config_file_name)   # 阶段 1
    setup_config(container)                                    # 阶段 2

两个阶段**不合并**（C2）：阶段 1 在 import 期被调，那时 ``@configclass`` 已经
执行完，声明必须先于装配；合并成一步会让「import 期声明」失去落脚点。

要什么 vs 用什么
================

:class:`ConfigSpec` 只声明**要什么能力**（``formats=("ini", "toml")``），
**不**声明实现（不写 ``codec=IniValueCodec()``）。实现选择归两处：

* :meth:`ConfigAssembler.register` 注册的**默认工厂**（模块级注册一次）；
* ``spec.overrides`` 里的**显式覆盖**（测试替身 / 单个装配点的替换）。

加一个能力的边际成本因此是 O(1)：``register(name, factory)`` 一行（+ 若它真是
``Configue`` 的新依赖，就给 ``Configue.__init__`` 加一个必填 kwarg——那是真实
的新依赖，Assembler 不隐藏它）。加一个**格式**是 ``register_format(name, ...)``
一行 + ``spec.formats`` 里多一个名字。

``ConfigAssembler`` **不是** Service Locator：它有 ``register`` / ``assemble``
/ 内省，没有 ``get("codec")`` 这种运行期可查的入口。它只做
「spec → 完整依赖集 → ``Configue``」，一次性。

默认能力
========

==================  =============================================  =====================
能力名              消费方                                          默认实现（本文件选）
==================  =============================================  =====================
``registry``        ``Configue(registry=...)``（声明快照）          ``DeclarationRegistry.snapshot()``
``codec``           ``serializer`` / ``serializers``（内部件，        ``IniValueCodec``
                    不直接给 ``Configue``）
``backends``        ``Configue(backends=...)``                      ``spec.formats`` 逐格式的 codec
``serializer``      ``Configue(serializer=...)``                    ``DefaultSerializer(codec)``
``serializers``     ``Configue(serializers=...)``                   ``{fmt: Serializer}``
``textstore``       ``Configue(textstore=...)``                     ``TextFileStore``
``strictness``      ``Configue(strictness=...)`` / codec 的容错档位   ``ConfigSpec.strictness``
==================  =============================================  =====================

``Configue`` 的四个协作者仍然是**必填**关键字参数（C3）：Assembler 只负责
「从 spec 推导出这些依赖」，不改变必填契约，也不给任何默认实现兜底。

延迟 import（C8）
=================

``Configue`` 与具体实现（INI/JSON codec / ``IniValueCodec`` /
``DefaultSerializer`` / ``TextFileStore``）都**不在模块导入期** import——
实现选择只发生在 :func:`default_assembler` 的函数体内，装配点之外没人需要
认识它们。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field as dataclass_field
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Callable,
    Mapping,
)

from .registry import (
    AutosavePolicy,
    ConfigFile,
    DeclarationRegistry,
    default_registry,
    reg,
)
from .strictness import SPEC_STRICTNESS, Strictness

if TYPE_CHECKING:  # 只做注解，运行期不 import（容器 / 主类由调用方注入）
    from albuswall1.core import Container

    from .configue import Configue
    from .ports import BackendRegistry, DeclarationSource, Serializer

__all__ = [
    "DEFAULT_FILE_NAME",
    "MAIN_FILE_NAME",
    "DEFAULT_FORMATS",
    "CONFIG_DIR_KEY",
    "CONFIG_FILE_NAME_KEY",
    "CONFIG_REGISTRY_KEY",
    "CONFIG_SPEC_KEY",
    "ConfigSpec",
    "ConfigAssembler",
    "default_assembler",
    "registry_config",
    "setup_config",
]

_logger = logging.getLogger(__name__)

#: 默认主配置文件名（落在 ``CONFIG_DIR`` 下）。
DEFAULT_FILE_NAME = "config.ini"

#: 默认注册名（``FileInfo.name``，也是 ``NodeKey[0]``；供 ``classes_in`` /
#: ``@configclass(file=...)`` 使用，与容器 key 无关）。
MAIN_FILE_NAME = "main"

#: 默认登记策略（本实现不自动落盘：``Configue.flush()`` 由调用方显式触发）。
DEFAULT_AUTOSAVE: AutosavePolicy = "debounce"

#: ``FileInfo.order``：多文件时 ``load()`` 按升序合并（大者赢）。
DEFAULT_FILE_ORDER = 10

#: 默认声明的格式集合。与历史行为一致：INI 主配置 + 允许 JSON 文件加入。
DEFAULT_FORMATS: tuple[str, ...] = ("ini", "json")

# ---------------------------------------------------------------------------
# 容器 key —— 两个阶段之间**唯一**的交接面（阶段 1 写、阶段 2 读）
# ---------------------------------------------------------------------------

#: 配置文件目录（``pathlib.Path``，已 ``expanduser().resolve()``）。
CONFIG_DIR_KEY = "config_dir"
#: 配置文件名（相对 ``CONFIG_DIR``）。
CONFIG_FILE_NAME_KEY = "config_file_name"
#: 声明表（``DeclarationRegistry`` 或等价的 ``ports.DeclarationSource``）。
#: 自省命令（``config.registry``）读它；装配期由它 ``snapshot()`` 出快照。
CONFIG_REGISTRY_KEY = "config_registry"
#: 装配规格（:class:`ConfigSpec`）：阶段 2 的**唯一**输入。
CONFIG_SPEC_KEY = "config_spec"


# ===========================================================================
# 装配规格
# ===========================================================================

@dataclass(frozen=True)
class ConfigSpec:
    """「一次装配要什么」：阶段 1 交给阶段 2 的全部事实。

    刻意只放**能力**（格式集合）与**显式覆盖**，不放实现选择：写
    ``formats=("ini", "toml")`` 是「我要 TOML」，写 ``codec=IniValueCodec()``
    是「我用哪个类」——后者属于 ``overrides``，是单个装配点的临时替换。

    字段：

    ``config_dir``
        配置文件目录（``str`` / ``Path``；``Configue`` 侧再 ``expanduser`` 解析）。
    ``file_name``
        主配置文件名（相对 ``config_dir``）。
    ``main_file``
        ``reg(name=...)`` 的注册名，也是 ``NodeKey[0]``。
    ``formats``
        要声明的格式集合（每个都必须有已注册的格式工厂）。
    ``overrides``
        ``{能力名: 实例}``：显式指定实现，跳过默认工厂。键必须是已注册的能力名。
    ``registry``
        声明表（默认模块级 ``DeclarationRegistry``）；装配时取一次快照。
    ``autosave`` / ``file_order`` / ``optional``
        ``reg()`` 的登记参数（语义见 ``configue.registry.reg``）。
    ``strictness``
        读方向的容错级别（语义见 ``configue.strictness``）。**装配层默认
        ``STRICT``**（``SPEC_STRICTNESS``）——新装配产出的 ``Configue`` 是严格读，
        与 ``Configue.__init__`` 的遗留默认（``LEGACY``）是**两个**默认值。
        它同时交给 ``IniValueCodec`` 与 ``Configue``：一个 spec 字段，两处一致，
        不存在「声明的级别」与「实际执行的级别」漂移。
    """

    config_dir: str | Path
    file_name: str = DEFAULT_FILE_NAME
    main_file: str = MAIN_FILE_NAME
    formats: tuple[str, ...] = DEFAULT_FORMATS
    registry: "DeclarationRegistry | DeclarationSource | None" = None
    autosave: AutosavePolicy = DEFAULT_AUTOSAVE
    file_order: int = DEFAULT_FILE_ORDER
    optional: bool = True
    overrides: Mapping[str, Any] = dataclass_field(default_factory=dict)
    strictness: Strictness = SPEC_STRICTNESS

    def __post_init__(self) -> None:
        if not self.file_name:
            raise ValueError("ConfigSpec: file_name must be non-empty")
        if not self.main_file:
            raise ValueError("ConfigSpec: main_file must be non-empty")
        if not self.formats:
            raise ValueError(
                "ConfigSpec: formats must name at least one format "
                "(the main file needs a parser backend)"
            )
        if not isinstance(self.strictness, Strictness):
            raise ValueError(
                "ConfigSpec: strictness must be a Strictness member, got "
                f"{self.strictness!r}"
            )
        object.__setattr__(self, "formats", tuple(self.formats))
        object.__setattr__(self, "overrides", dict(self.overrides))

    @property
    def directory(self) -> Path:
        """``config_dir`` 解析后的路径（不存在也照样返回）。"""
        return Path(self.config_dir).expanduser().resolve()

    @property
    def main_backend(self) -> ConfigFile:
        """主配置文件按后缀推出的格式（未知后缀一律当 INI，与历史行为一致）。"""
        return _backend_of(self.file_name)


# ===========================================================================
# 装配器
# ===========================================================================

#: 能力工厂签名：``(spec, 已解析的依赖) -> 该能力的实例``。
CapabilityFactory = Callable[[ConfigSpec, Mapping[str, Any]], Any]

#: 格式工厂签名：零参后端工厂 / 收 codec 的序列化器工厂。
BackendFactory = Callable[[], Any]
SerializerFactory = Callable[[Any], Any]


class ConfigAssembler:
    """把 :class:`ConfigSpec` 翻译成 ``Configue`` 的**一次性**装配器。

    两类注册：

    * :meth:`register` —— 能力（= ``Configue`` 的一个依赖，或喂给其它工厂的
      内部件）。``expose=True``（默认）的能力会被展开成 ``Configue`` 的关键字
      参数；``expose=False`` 的只在工厂之间可见（例如 ``codec``）。
    * :meth:`register_format` —— 一个文件格式：解析后端 + 该格式的序列化器。

    注册顺序即解析顺序（工厂可以读到先前能力的实例，例如 ``serializer`` 读
    ``codec``）。``spec.overrides`` 里的条目**优先于**工厂，且不参与解析顺序。
    """

    __slots__ = (
        "_factories",
        "_expose",
        "_order",
        "_format_backends",
        "_format_serializers",
    )

    def __init__(self) -> None:
        self._factories: dict[str, CapabilityFactory] = {}
        self._expose: dict[str, bool] = {}
        self._order: list[str] = []
        self._format_backends: dict[str, BackendFactory] = {}
        self._format_serializers: dict[str, SerializerFactory] = {}

    # ---- 注册 ---------------------------------------------------------------

    def register(
            self,
            name: str,
            factory: CapabilityFactory,
            *,
            expose: bool = True,
    ) -> "ConfigAssembler":
        """登记一个能力工厂（同名覆盖，``names()`` 顺序不变）。

        Args:
            name: 能力名。``expose=True`` 时它必须与 ``Configue.__init__`` 的
                某个关键字参数同名（除非该类改了签名——那时该改的是
                ``Configue``，不是这里偷偷改名）。
            factory: ``(spec, deps) -> 实例``；``deps`` 是**先前已解析**的能力。
            expose: 是否作为 ``Configue`` 的关键字参数传下去。
        """
        if not name:
            raise ValueError("ConfigAssembler.register: name must be non-empty")
        if not callable(factory):
            raise TypeError(
                f"ConfigAssembler.register: factory for {name!r} must be callable"
            )
        self._factories[name] = factory
        self._expose[name] = bool(expose)
        if name not in self._order:
            self._order.append(name)
        return self

    def register_format(
            self,
            name: str,
            *,
            backend: BackendFactory,
            serializer: SerializerFactory | None = None,
    ) -> "ConfigAssembler":
        """登记一个文件**格式**（解析后端 + 该格式的序列化器）。

        ``backend`` 是零参工厂（每次装配一个实例）；``serializer`` 收「已解析的
        codec」，返回该格式的落盘形态（INI 文本 / JSON 原生）。``serializer=None``
        表示该格式没有专用序列化器（``serializers`` 映射里就不出现它，回落到
        ``Configue.serializer``）。

        加 TOML 就是这里一行 + ``spec.formats`` 里多一个 ``"toml"``。
        """
        if not name:
            raise ValueError(
                "ConfigAssembler.register_format: name must be non-empty"
            )
        for label, factory in (("backend", backend), ("serializer", serializer)):
            if factory is not None and not callable(factory):
                raise TypeError(
                    f"ConfigAssembler.register_format: {label} for {name!r} "
                    f"must be callable"
                )
        self._format_backends[name] = backend
        if serializer is not None:
            self._format_serializers[name] = serializer
        else:
            self._format_serializers.pop(name, None)
        return self

    # ---- 内省 ---------------------------------------------------------------

    def names(self) -> tuple[str, ...]:
        """已注册的能力名（注册顺序）。"""
        return tuple(self._order)

    def formats(self) -> tuple[str, ...]:
        """已注册的格式名（注册顺序）。"""
        return tuple(self._format_backends)

    def __repr__(self) -> str:
        return (
            f"ConfigAssembler(capabilities={list(self._order)}, "
            f"formats={list(self._format_backends)})"
        )

    # ---- 装配 ---------------------------------------------------------------

    def assemble(self, spec: ConfigSpec) -> "Configue":
        """``spec`` → 完整依赖集 → ``Configue``（唯一的一次性翻译）。

        Raises:
            TypeError: ``spec`` 不是 :class:`ConfigSpec`。
            ValueError: ``spec.overrides`` / ``spec.formats`` 里有未注册的名字。
        """
        from .configue import Configue  # noqa: PLC0415  延迟 import（C8）

        if not isinstance(spec, ConfigSpec):
            raise TypeError(
                f"ConfigAssembler.assemble expects a ConfigSpec, got "
                f"{type(spec).__name__}"
            )

        deps = self._resolve(spec)
        exposed = {
            name: value for name, value in deps.items()
            if self._expose.get(name, True)
        }
        try:
            return Configue(**exposed, base_dir=spec.config_dir)
        except TypeError as exc:
            raise ValueError(
                "ConfigAssembler: assembled capabilities do not match "
                f"Configue.__init__ ({sorted(exposed)}); a brand-new capability "
                "needs a matching Configue keyword parameter"
            ) from exc

    def _resolve(self, spec: ConfigSpec) -> dict[str, Any]:
        """按注册顺序解析能力；``overrides`` 优先。"""
        unknown_overrides = set(spec.overrides) - set(self._factories)
        if unknown_overrides:
            raise ValueError(
                f"ConfigSpec.overrides names unknown capabilities "
                f"{sorted(unknown_overrides)}; registered: {sorted(self._factories)}"
            )
        missing_formats = set(spec.formats) - set(self._format_backends)
        if missing_formats:
            raise ValueError(
                f"ConfigSpec.formats names unknown formats "
                f"{sorted(missing_formats)}; "
                f"registered: {sorted(self._format_backends)}"
            )

        deps: dict[str, Any] = {}
        for name in self._order:
            if name in spec.overrides:
                deps[name] = spec.overrides[name]
                continue
            deps[name] = self._factories[name](spec, deps)
        return deps

    # ---- 供格式工厂使用 -------------------------------------------------------

    def backend_for(self, format_name: str) -> Any:
        """实例化一个格式的解析后端（``register_format`` 登记的工厂）。"""
        try:
            factory = self._format_backends[format_name]
        except KeyError:
            raise ValueError(
                f"no format registered as {format_name!r}; "
                f"registered: {sorted(self._format_backends)}"
            ) from None
        return factory()

    def serializer_for(self, format_name: str, codec: Any) -> Any:
        """实例化一个格式的序列化器；该格式没登记时返回 ``None``。"""
        factory = self._format_serializers.get(format_name)
        return None if factory is None else factory(codec)


def default_assembler() -> ConfigAssembler:
    """取模块级默认装配器（首次调用时注册默认能力与内置格式）。

    **注册在函数体内**（C8）：本模块导入期不 import ``infrastructure.config``，
    也不 import 具体 serializer / codec 实现——因此 ``configue`` 与
    ``infrastructure`` 之间没有导入期依赖，``ports.py`` 才能被两侧同时依赖。
    """
    global _ASSEMBLER
    if _ASSEMBLER is not None:
        return _ASSEMBLER

    # 延迟 import：实现选择只发生在这里
    from albuswall1.infrastructure.config import (  # noqa: PLC0415
        IniBackend,
        JsonBackend,
        TextFileStore,
    )

    from .coercion import IniValueCodec  # noqa: PLC0415
    from .ports import BackendRegistry  # noqa: PLC0415
    from .serializer import DefaultSerializer  # noqa: PLC0415

    assembler = ConfigAssembler()

    def _registry(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        return _snapshot_of(spec.registry)

    def _codec(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        return IniValueCodec(strictness=spec.strictness)

    def _strictness(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        return spec.strictness

    def _backends(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        backends = BackendRegistry()
        for name in spec.formats:
            backends.register(assembler.backend_for(name))
        return backends

    def _serializer(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        return DefaultSerializer(deps["codec"])

    def _serializers(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        serializers: dict[str, Serializer] = {}
        for name in spec.formats:
            built = assembler.serializer_for(name, deps["codec"])
            if built is not None:
                serializers[name] = built
        return serializers

    def _textstore(spec: ConfigSpec, deps: Mapping[str, Any]) -> Any:
        return TextFileStore()

    assembler.register_format(
        "ini",
        backend=IniBackend,
        serializer=lambda codec: DefaultSerializer(codec),
    )
    assembler.register_format(
        "json",
        backend=JsonBackend,
        serializer=lambda codec: DefaultSerializer(codec, native=True),
    )

    # 顺序即解析顺序：codec 先于 serializer / serializers
    assembler.register("registry", _registry)
    assembler.register("codec", _codec, expose=False)
    assembler.register("backends", _backends)
    assembler.register("serializer", _serializer)
    assembler.register("serializers", _serializers)
    assembler.register("textstore", _textstore)
    # Step 4 的新依赖：新增能力 = 一行 register + Configue 一个 kwarg，
    # bootstrap 的两个阶段函数体一个字不用改
    assembler.register("strictness", _strictness)

    _ASSEMBLER = assembler
    return assembler


#: 模块级默认装配器（``default_assembler()`` 的缓存；首次调用才创建）。
_ASSEMBLER: ConfigAssembler | None = None


def _snapshot_of(source: Any) -> Any:
    """声明源 → ``Declarations`` 快照（``snapshot()`` 优先，否则读两个只读方法）。"""
    from .registry import Declarations  # noqa: PLC0415  仅为本函数

    if source is None:
        return default_registry().snapshot()
    snapshot = getattr(source, "snapshot", None)
    if callable(snapshot):
        return snapshot()
    return Declarations(
        files=tuple(source.registered_files()),
        classes=tuple(source.declarations()),
    )


def _backend_of(file_name: str) -> ConfigFile:
    """按文件名后缀推格式（未知后缀当 INI，保持历史行为）。"""
    try:
        return ConfigFile(Path(file_name).suffix.lower().lstrip("."))
    except ValueError:
        return ConfigFile.INI


# ===========================================================================
# 阶段 1：登记（registry）——只出 spec
# ===========================================================================

def registry_config(
        container: "Container",
        config_dir: str | Path,
        config_file_name: str,
        *,
        registry: "DeclarationRegistry | DeclarationSource | None" = None,
        backends: "BackendRegistry | None" = None,
        codec: Any = None,
        serializer: "Serializer | None" = None,
        serializers: "Mapping[str, Serializer] | None" = None,
        textstore: Any = None,
        formats: tuple[str, ...] = DEFAULT_FORMATS,
        main_file: str = MAIN_FILE_NAME,
        strictness: Strictness = SPEC_STRICTNESS,
        spec_key: str = CONFIG_SPEC_KEY,
        dir_key: str = CONFIG_DIR_KEY,
        file_name_key: str = CONFIG_FILE_NAME_KEY,
        registry_key: str = CONFIG_REGISTRY_KEY,
        optional: bool = True,
        autosave: AutosavePolicy = DEFAULT_AUTOSAVE,
        file_order: int = DEFAULT_FILE_ORDER,
) -> None:
    """登记引导期依赖：收两个事实，压成一个 :class:`ConfigSpec` 放进容器。

    做的事只有三件，都不涉及运行期：

    1. 按 ``config_file_name`` 把主配置登记进声明表（``reg()``；默认
       ``optional=True`` 首次启动即用）；
    2. 把「目录 / 文件名 / 注册名 / 格式集合 / 显式覆盖」压成 ``ConfigSpec``；
    3. 把 spec 与声明表写进容器（默认 ``config_spec`` / ``config_registry``），
       外加 ``config_dir`` / ``config_file_name`` 两个内省用 key。

    刻意**不**做：构造 ``Configue``、``load()``、注册 ``config`` / ``configue``。
    那些都是阶段 2（:func:`setup_config`）的事。

    多实例
    ======

    四个 ``*_key`` 决定阶段 1 与阶段 2 的交接面。同一容器里要跑第二个实例
    （例如主配置在 ``config/``、cache 配置在 ``cache/``）时，给两个实例各一组
    互不相同的 key（:func:`setup_config` 的 ``spec_key`` 必须与这里一致），并各
    注入 ``default_registry().fork()`` 的声明表——默认值下四个 key 与改动前
    逐字相同，单实例调用方零改动。

    ``main_file`` 是声明层的另一个隔离点：即便共用一个声明表（连 ``fork()``
    都不做），只要两个实例的 ``main_file`` 不同（``"main"`` / ``"cache"``），
    各自的 ``FileInfo.name`` 也不会互相覆盖。

    .. warning::
       ``_register_main_file`` 对**纯只读** ``DeclarationSource``（只有
       ``registered_files()`` / ``declarations()``，没有 ``reg()``）会静默回退到
       模块级 ``reg()``——也就是写 ``default_registry()``。多实例请注入
       ``DeclarationRegistry``（含 ``fork()`` 出来的），不要传只读替身。

    Args:
        container: 依赖容器。
        config_dir: 配置文件所在目录（``str`` / ``Path``）。
        config_file_name: 文件名（相对 ``config_dir``）。
        registry: 声明表（默认模块级 ``DeclarationRegistry``）。测试 / 多实例
            场景可注入自己的登记表（``default_registry().fork()``）。
        backends / codec / serializer / serializers / textstore: **显式覆盖**
            实现（等价于 ``spec.overrides``）；默认全部由
            :func:`default_assembler` 的工厂选择。
        formats: 要声明的格式集合（默认 ``("ini", "json")``）。
        main_file: 主配置的**注册名**（``FileInfo.name``，也是 ``NodeKey[0]``；
            默认 ``"main"``）。``@configclass(file=...)`` / ``tree.<name>`` /
            ``flush(file=...)`` 用它定位这个文件。
        strictness: 读方向的容错级别（默认 ``SPEC_STRICTNESS`` = ``STRICT``：
            新装配是严格读。「兼容默认 LEGACY」只属于直接构造 ``Configue``
            的遗留调用方，见 ``configue.strictness``）。
        spec_key: 装配规格写进容器的键（默认 ``config_spec``）；阶段 2 的
            ``setup_config(spec_key=...)`` 必须读到同一个键。
        dir_key: 配置文件目录的键（默认 ``config_dir``，内省用）。
        file_name_key: 配置文件名的键（默认 ``config_file_name``，内省用）。
        registry_key: 声明表的键（默认 ``config_registry``；``config.registry``
            这类自省命令读它）。
        optional: 主配置文件的登记策略（默认 ``True``：缺文件不算错）。
            ``False`` 时 ``load()`` 读不到文件会抛 ``ConfigError``——cache 这类
            「必须存在或重建」的文件由调用方决定何时收紧。
        autosave: 该文件的落盘策略（默认 ``DEFAULT_AUTOSAVE``，本实现不自动
            落盘：``Configue.flush()`` 由调用方显式触发）。
        file_order: 该文件的 ``FileInfo.order``（默认 ``DEFAULT_FILE_ORDER``；
            多文件 ``load()`` 按升序合并，大者赢）。

    Raises:
        ValueError: ``config_file_name`` 为空。
    """
    if not config_file_name:
        raise ValueError("registry_config: config_file_name must be non-empty")

    target_dir = Path(config_dir).expanduser().resolve()
    source = registry if registry is not None else default_registry()

    # 1) 声明层：登记配置文件（不需要任何运行期）
    _register_main_file(
        source, config_file_name,
        name=main_file,
        autosave=autosave,
        order=file_order,
        optional=optional,
    )

    # 2) 显式覆盖（None = 交给默认工厂；键是能力名）
    overrides: dict[str, Any] = {}
    for name, value in (
        ("backends", backends),
        ("codec", codec),
        ("serializer", serializer),
        ("serializers", serializers),
        ("textstore", textstore),
    ):
        if value is not None:
            overrides[name] = value

    # 3) 规格进容器（阶段 2 只认 spec）
    spec = ConfigSpec(
        config_dir=target_dir,
        file_name=config_file_name,
        main_file=main_file,
        formats=tuple(formats),
        registry=source,
        autosave=autosave,
        file_order=file_order,
        optional=optional,
        overrides=overrides,
        strictness=strictness,
    )
    container.set(dir_key, target_dir)
    container.set(file_name_key, config_file_name)
    container.set(registry_key, source)
    container.set(spec_key, spec)

    _logger.debug(
        "config declared: name=%r file=%r dir=%s formats=%r overrides=%r "
        "strictness=%s",
        main_file, config_file_name, target_dir, spec.formats,
        sorted(overrides), spec.strictness.value,
    )


def _register_main_file(
        source: Any,
        file_name: str,
        *,
        name: str,
        autosave: AutosavePolicy,
        order: int,
        optional: bool,
) -> None:
    """把主配置登记到注入的声明表上（不假设它一定是 ``DeclarationRegistry``）。"""
    backend = _backend_of(file_name)
    register = getattr(source, "reg", None)
    if callable(register):
        register(
            backend, file_name, name=name, autosave=autosave,
            order=order, optional=optional,
        )
        return
    # 注入的是纯 ``DeclarationSource``（只读替身）：登记落在默认表上
    reg(
        backend, file_name, name=name, autosave=autosave,
        order=order, optional=optional,
    )


# ===========================================================================
# 阶段 2：组装（setup）——从这里才开始造最终对象
# ===========================================================================

def setup_config(
        container: "Container",
        *,
        spec_key: str = CONFIG_SPEC_KEY,
        config_key: str = "config",
        configue_key: str = "configue",
        bind: bool = True,
        close_previous: bool = True,
) -> "Configue":
    """组装最终对象：取 spec → ``assemble`` → ``load()`` → 写进容器。

    原料全部来自 :func:`registry_config` 写进容器的 ``config_spec``（顺序错了
    就抛 ``MissingDependencyError``，不猜默认值——四个协作者都是**必填**的
    构造参数）。组装结果以两个键写进容器：``config`` / ``configue``（同一个
    实例）——**这是这两个键唯一的写入点**。

    组装完做两件「接线」：

    * ``config.bind()``（``bind=False`` 时跳过）：把实例设为**当前作用域**的
      Resolver（构造函数本身没有全局副作用）。这是 ``use_config(cfg)`` 的常驻
      版本——单实例就是「在最外层绑一次」，多实例（嵌套 / 协程）走同一条路径；
    * 把实例写进容器的 ``config`` / ``configue`` 两个键（阶段 2 的唯一写入点）。

    多实例
    ======

    ``spec_key`` / ``config_key`` / ``configue_key`` 让第二个实例写入另一组
    容器键（并与 :func:`registry_config` 的 ``spec_key`` 对齐），于是两个实例
    可以并存于同一容器。默认值与改动前逐字相同。

    同一组容器键上的**覆盖**则靠这两个开关：

    * ``bind=False``：不抢 ``_current``（描述符路由）也不写 ``Configue._instance``
      ——另立的实例（例如 cache）只进容器、不做「当前作用域 Resolver」，
      主配置的绑定不被顶掉；
    * ``close_previous=False``：被覆盖的旧实例**不被** ``close()``（脏标记与
      ``_bind_token`` 都留着）。**多实例场景调用方应传 ``close_previous=False``**，
      并在自己生命周期结束时显式 ``close()`` 各实例——谁装配的谁负责关，
      ``setup_config`` 不再替调用方决定旧实例的死活。

    Returns:
        组装好的 ``Configue`` 实例。

    Raises:
        MissingDependencyError: 没先调 ``registry_config()``（读 ``spec_key``）。
    """
    from .configue import Configue  # noqa: PLC0415  延迟 import

    spec: ConfigSpec = container.require(spec_key)

    previous = container.get(config_key)

    config = default_assembler().assemble(spec)
    config.load()

    # 接线：把实例设为当前 Resolver（显式注入，不是隐式全局）
    if bind:
        config.bind()

    container.set(config_key, config)
    container.set(configue_key, config)

    if (
            close_previous
            and isinstance(previous, Configue)
            and previous is not config
    ):
        previous.close()  # 只清脏标记 / 撤销自己的绑定，不会解绑新实例

    _logger.info(
        "config assembled: %s (dir=%s formats=%r files=%r keys=%d)",
        spec.file_name, spec.directory, spec.formats,
        [f.name for f in config.files()], config.key_count(),
    )
    return config
