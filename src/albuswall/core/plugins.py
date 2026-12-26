#
"""插件系统：声明、发现、生命周期。

三层职责，互不越界：

===============  ==========================================================
层               职责
===============  ==========================================================
声明              ``@plugin`` 装饰器把工厂包成 :class:`Plugin`，追加到模块级
                  ``_pending``；发现层只负责 import（副作用即注册）
管理              :class:`PluginManager`（**实例级**）收集插件、拓扑排序、
                  跑三阶段 ``setup`` / ``start`` / ``stop``
上下文            :class:`PluginContext` 是插件唯一需要的 API（``@plugin`` 工厂
                  也收到它）：记录 ``provide`` / ``set`` / ``on`` /
                  ``provide_format`` 的产物，供 setup 失败时回滚
===============  ==========================================================

设计边界（刻意的选择，不是遗漏）：

* **不做权限围墙**：``ctx.container`` / ``ctx.app`` 直接给出真实对象，插件绕
  过 ``ctx.provide`` 直接 ``container.register`` 也允许——代价是回滚时不会被
  撤销（见 ``docs/plugin-author-guide.md``「hook 撤销」一节）。配置器的类型表
  同理：走 ``ctx.provide_format`` / ``provide_converter`` / ``provide_factory``
  才记进回滚账本，直接调 ``register_format`` 等不记。
* **不做 ServiceProxy**、**不做静态急切加载检测**：只在 ``setup_all`` 里量每
  个插件的 setup 耗时，超过 ``setup_slow_threshold_ms`` 打 warning。
* **工厂签名统一**为 ``Callable[[PluginContext], Any]``：``@plugin`` 工厂收到的
  是 :class:`PluginContext`（与 ``BasePlugin.setup(ctx)`` 同一个对象），不看
  ``_wants_container`` 的形参判断，形参名也无所谓。容器照样拿得到
  （``ctx.container``），只是**写**要走 ``ctx.set`` / ``ctx.provide`` 才记进回滚
  账本。上一版的 ``Callable[[Container], Any]`` 同样接受（``builtin_web`` 仍是
  那个签名），因为 ``ctx`` 在 ``get`` / ``require`` / ``set`` / ``register`` 上
  与容器同形。
* **要替换容器里某一项，走选项而不是改容器**：``ctx.provide_option`` 把候选
  登记进选项注册表（来源自动记成 ``plugin:<名字>``），由宿主按配置选一个再写
  进容器。容器自己的 last-wins 语义没变（后注册覆盖先注册），只是插件之间不
  再靠它分胜负——配置才是裁判。插件若绕过这条路直接 ``container.register``，
  仍然是「谁后 setup 谁赢」，而且回滚管不着。

顶层 import 限制：不允许 import ``albuswall1.core.application``（运行期会成环）、
``albuswall1.log`` / ``albuswall1.configue``（会拉入 configue + core）。
发现层在方法体里延迟 import，避免 import 期副作用。
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import (
    TYPE_CHECKING,
    Any,
    Protocol,
    TypeVar,
    cast,
    overload,
    runtime_checkable,
)

from albuswall.utils.options import UNSET

from .container import Container
from .registry import register, unregister
from .types import HookNames, SimpleHook

if TYPE_CHECKING:
    from .application import CoreApplication

__all__ = [
    "ENTRY_POINT_GROUP",
    "BasePlugin",
    "DuplicatePluginError",
    "MissingPluginError",
    "Plugin",
    "PluginContext",
    "PluginCycleError",
    "PluginError",
    "PluginManager",
    "plugin",
]

logger = logging.getLogger(__package__)

#: 第三方插件在 ``pyproject.toml`` 里声明的 entry point 组名。
ENTRY_POINT_GROUP = "albuswall1.plugins"

#: ``@plugin`` 工厂的签名约定。
#:
#: **新插件一律收 :class:`PluginContext`**（``def my_plugin(ctx: PluginContext)``）：
#: 工厂收到的就是这个对象，与 ``BasePlugin.setup(ctx)`` 同一个，``ctx.set`` /
#: ``ctx.provide`` / ``ctx.on`` 全部记在回滚账本上。
#:
#: 联合里的 ``Callable[[Container], Any]`` 是**过渡形态，不是长期契约**：它只为
#: 「按容器写的老工厂」留门（``ctx`` 在 ``get`` / ``require`` / ``set`` /
#: ``register`` 上与容器同形，所以那种工厂一个字节不改也能跑，只是它的写入不在
#: 账本上、要它自己保证幂等）。仓内插件已经全部迁到 ``ctx``；第三方按容器写的
#: 插件仍然能加载，但请改收 ``ctx``。
PluginFactory = (
        Callable[["PluginContext"], Any] | Callable[[Container], Any]
)

#: 插件 logger 的命名空间前缀：``albuswall1.plugins.<插件名>``。
_PLUGIN_LOGGER_ROOT = (
    f"{(__package__ or 'albuswall1.core').rsplit('.', 1)[0]}.plugins"
)


def _plugin_source(name: str) -> str:
    """本插件登记的东西的来源标识：``plugin:<插件名>``。

    选项注册表按它撤回一个插件登记的全部候选（setup 失败时的收尾），排障时也
    靠它回答「这个实现是谁放的」。
    """
    return f"plugin:{name}"


#: :meth:`PluginContext.set` 的写前状态之一：这个键**本来就不存在** —— 回滚时
#: 把它整个删掉（``container.unregister``）。
_ABSENT: Any = object()

#: :meth:`PluginContext.set` 的写前状态之一：键上有注册，但它是个**还没构造过
#: 的工厂**。容器没有「读回工厂本体」的公开接口，而为了拿旧值去构造它又会有
#: 副作用（工厂可能依赖此刻还没就位的东西），所以这种情况回滚不了 —— 见
#: :meth:`PluginContext._rollback`：只记一条 warning，插件写的值留在键上。
_UNRESTORABLE: Any = object()



# ===========================================================================
# 异常
# ===========================================================================

class PluginError(Exception):
    """插件系统异常基类。"""


class MissingPluginError(PluginError, KeyError):
    """``requires`` 里声明的插件没有注册。

    同时是 ``KeyError``（键就是缺失的插件名），方便调用方按 dict 语义处理。
    """


class PluginCycleError(PluginError, RuntimeError):
    """插件 ``requires`` 成环，无法拓扑排序。"""


class DuplicatePluginError(PluginError, ValueError):
    """同名插件被 ``add`` 了两次。"""


# ===========================================================================
# 协议与基类
# ===========================================================================

@runtime_checkable
class Plugin(Protocol):
    """插件协议：``name`` / ``version`` / ``requires`` + 三阶段方法。"""

    name: str
    version: str
    requires: tuple[str, ...]

    def setup(self, ctx: PluginContext) -> None:
        """注册依赖与 hook。此时 config 已就绪，logger 还没。"""
        ...

    def start(self) -> None:
        """启动。此时 hook 与 logger 都已就绪。"""
        ...

    def stop(self) -> None:
        """停止。异常会被 ``PluginManager`` 吞掉并记日志。"""
        ...


class BasePlugin:
    """插件基类：全部方法为空的默认实现。

    继承它只是省掉三个空方法；协议式实现（不继承、只提供同名方法）同样被
    :class:`PluginManager` 接受。
    """

    name: str = ""
    version: str = "0.0.0"
    requires: tuple[str, ...] = ()

    def setup(self, ctx: PluginContext) -> None:
        """默认空实现。"""

    def start(self) -> None:
        """默认空实现。"""

    def stop(self) -> None:
        """默认空实现。"""


# ===========================================================================
# 声明：@plugin 装饰器
# ===========================================================================

#: ``@plugin`` 的收集表。装饰时追加，``PluginManager.load_pending()`` 消费。
_pending: list[Plugin] = []


def _drain_pending() -> list[Plugin]:
    """取出并清空待收集表（返回值是快照，调用方可以放心遍历）。"""
    out = list(_pending)
    _pending.clear()
    return out


def _resolve_lifecycle(
        result: Any,
) -> tuple[Callable[[], None] | None, Callable[[], None] | None]:
    """把工厂返回值归一成 ``(start, stop)``。

    支持四种形态：

    * ``None`` —— 无 start / stop；
    * ``(start, stop)``（或只有 ``(start,)``）—— 直接取；
    * 对象带 ``.start`` / ``.stop`` 属性 —— 取方法；
    * 其他 —— 无 start / stop（只 log debug，不报错）。
    """
    if result is None:
        return None, None

    if isinstance(result, tuple):
        items = cast("tuple[Any, ...]", result)
        if len(items) == 2:
            start, stop = items
        elif len(items) == 1:
            start, stop = items[0], None
        else:
            logger.debug(
                "plugin factory returned a %d-tuple, expected (start, stop); "
                "ignoring lifecycle", len(items),
            )
            return None, None
        return _as_callback(start), _as_callback(stop)

    start = getattr(result, "start", None)
    stop = getattr(result, "stop", None)
    if start is None and stop is None:
        logger.debug(
            "plugin factory returned %r without .start/.stop; "
            "no lifecycle to run", type(result).__name__,
        )
        return None, None
    return _as_callback(start), _as_callback(stop)


def _as_callback(value: Any) -> Callable[[], None] | None:
    """callable 原样返回，其余（含 ``None``）当作「没有这个方法」。"""
    if callable(value):
        return value  # type: ignore[no-any-return]
    return None


class _DecoratedPlugin:
    """``@plugin`` 的适配器：把工厂函数包成 :class:`Plugin`。

    工厂在本对象 ``setup`` 时才执行（不是在装饰时），保证「import 只做声明，
    重依赖留到 setup」这条顶层轻量契约成立。
    """

    def __init__(
            self,
            name: str,
            factory: PluginFactory,
            *,
            version: str = "0.0.0",
            requires: tuple[str, ...] = (),
    ) -> None:
        self.name = name
        self.version = version
        self.requires = tuple(requires)
        self._factory = factory
        self._start: Callable[[], None] | None = None
        self._stop: Callable[[], None] | None = None

    def setup(self, ctx: PluginContext) -> None:
        # 工厂收到的是**上下文**（不是 ``ctx.container``）：插件作者因此不必为了
        # 「能回滚」去改写成 ``BasePlugin`` 子类。
        #
        # ``_ctx_factory()`` 那一步只是把 ``PluginFactory`` 这个「可调用联合」收窄
        # 成「收 ctx」的那一支：运行时两条签名收到的都是 ctx（``ctx`` 与容器在
        # ``get`` / ``require`` / ``set`` / ``register`` 上同形），pyright 对联合
        # 可调用的实参只认其中一支，所以要在这里收窄一次。
        result = self._ctx_factory()(ctx)
        self._start, self._stop = _resolve_lifecycle(result)

    def _ctx_factory(self) -> Callable[[PluginContext], Any]:
        """把工厂收窄成「收 ``PluginContext``」的那一支（见 :data:`PluginFactory`）。"""
        return cast("Callable[[PluginContext], Any]", self._factory)

    def start(self) -> None:
        if self._start is not None:
            self._start()

    def stop(self) -> None:
        if self._stop is not None:
            self._stop()

    def __repr__(self) -> str:
        factory = getattr(self._factory, "__qualname__", repr(self._factory))
        return f"<_DecoratedPlugin {self.name!r} factory={factory}>"


#: 装饰器保持被装饰函数的**原类型**：``plugin`` 本来就返回原函数（见下），返回
#: 类型写成 :data:`PluginFactory` 会把工厂的精确签名抹成「可调用联合」，于是
#: ``builtin_web(ctx)`` 这种直接调用在类型层面就变成「可能收容器」。
_FactoryT = TypeVar("_FactoryT", bound="Callable[..., Any]")


# noinspection overloads
@overload
def plugin(fn: _FactoryT, /) -> _FactoryT: ...


# noinspection overloads
@overload
def plugin(
        name: str,
        /,
        *,
        version: str = "0.0.0",
        requires: tuple[str, ...] = (),
) -> Callable[[_FactoryT], _FactoryT]: ...


def plugin(
        arg0: str | PluginFactory,
        *,
        version: str = "0.0.0",
        requires: tuple[str, ...] = (),
) -> Any:
    """声明插件：``@plugin`` / ``@plugin("name")``。

    两种形态：

    .. code-block:: python

        @plugin                       # 裸用：名字取函数名
        def my_plugin(ctx):
            ...

        @plugin("my-plugin", version="1.2.0", requires=("base",))
        def my_plugin(ctx):
            ctx.set("my_service", MyService())
            ctx.on("init", first=True)(my_init)
            ...

    ``ctx`` 是 :class:`PluginContext`（与 ``BasePlugin.setup(ctx)`` 同一个对象），
    按容器写的 ``def my_plugin(container)`` 也一样能跑（见 :data:`PluginFactory`）。

    装饰**返回原函数**（保持可调用，方便直接 import 后调用），真正的注册动作
    是「把 :class:`_DecoratedPlugin` 追加到 ``_pending``」。所以发现层只需要
    import 模块，由 ``PluginManager.load_pending()`` 统一收编。

    Args:
        arg0: 插件名（带名形态）或工厂函数（裸用形态）。
        version: 版本号，仅用于展示 / 排障。
        requires: 依赖的插件名；未注册会在 ``setup_all`` 的拓扑排序阶段报错。

    Raises:
        TypeError: ``arg0`` 既不是 ``str`` 也不是 callable。
    """
    if isinstance(arg0, str):
        name = arg0

        def decorator(fn: _FactoryT) -> _FactoryT:
            _pending.append(_DecoratedPlugin(
                name, cast("PluginFactory", fn),
                version=version, requires=tuple(requires),
            ))
            return fn

        return decorator

    if callable(arg0):
        fn = arg0
        _pending.append(_DecoratedPlugin(
            getattr(fn, "__name__", "<anonymous>"),
            cast("PluginFactory", fn),
            version=version,
            requires=tuple(requires),
        ))
        return fn

    raise TypeError(f"unsupported plugin() argument: {arg0!r}")


# ===========================================================================
# 上下文
# ===========================================================================

@dataclass
class PluginContext:
    """交给插件的上下文：最小 API，不做权限围墙。

    ``@plugin`` 工厂与 ``BasePlugin.setup`` 拿到的都是**这个对象**。字段
    ``container`` / ``app`` 是**真实对象**，插件可以直接操作；``provide`` /
    ``set`` / ``on`` / ``provide_format`` 等只是「顺手记一笔」，让
    :class:`PluginManager` 在 setup 失败时能撤销这个插件自己新增的东西。

    读用 :meth:`require` / :meth:`get`（与容器同一个口径，未注册一个抛错一个
    给默认值）。**写**有三种，按「会不会跟别人抢」选：

    ==========================  =============================================
    :meth:`set`                 一个常量值进容器（插件自己的资源，多数情况）；
                                回滚**还原写前状态**（删掉 / 放回旧值）
    :meth:`provide`             一个工厂进容器（延迟构造 / 需要注入容器）；
                                回滚只删自己新增的键
    :meth:`provide_option`      **可替换项**的候选：由配置选一个，宿主写容器
    ==========================  =============================================

    ``set`` 与 ``provide`` 的回滚语义不一样，因为容器读不回工厂本体（见各自
    的 docstring）；「多个插件写同一个键，谁说了算」这两条路都不回答 —— 那要走
    :meth:`provide_option`。

    **要换掉容器里某一项，用 :meth:`provide_option` 而不是改容器**：插件登记
    候选（带上自己的 ``source``），由宿主按配置选一个再写进容器。直接
    ``container.register`` 仍然是 last-wins，也正是这条路要避免的局面。

    配置器的类型表（格式 / 转换器 / 工厂）是另一类：格式表是**模块级全局状
    态**，插件直接往 ``loader.READERS`` 里写一行，回滚够不着。所以有
    ``provide_format`` / ``provide_converter`` / ``provide_factory`` 三个动词：
    它们把注册记在本对象里，setup 失败时随 ``_rollback`` 一起撤掉。

    同一个边界也说明**围墙不存在**：``ctx.container`` 就在这儿，绕过 ``ctx``
    直接 ``container.set`` 照样能写，代价只是回滚不认账（见 ``_rollback``）。

    Attributes:
        name: 本插件名。
        container: 依赖容器（``app.container``）。
        app: 应用实例（:class:`CoreApplication`）。
    """

    name: str
    container: Container
    app: CoreApplication
    _registered_services: list[str] = field(default_factory=list[str])
    #: :meth:`set` 写过的键 → **写前状态**。与 ``_registered_services`` 分开记：
    #: 一个是工厂（``provide``）、一个是常量（``set``）。值是要还原回去的东西：
    #: 真实旧值 / :data:`_ABSENT`（本来没有这个键）/ :data:`_UNRESTORABLE`。
    #: 用 ``dict`` 而不是 ``list``：同一个键被本对象写多次时只保留**第一次**的
    #: 写前状态，那才是「本插件动手之前」的样子。
    _written_keys: dict[str, Any] = field(default_factory=dict[str, Any])
    _registered_hooks: list[tuple[str, Callable[..., Any]]] = field(
        default_factory=list[tuple[str, Callable[..., Any]]],
    )
    #: 配置器类型表的新增项（见 ``provide_format`` / ``provide_converter`` /
    #: ``provide_factory``）：全局表回滚不到，只能由记录下它们的这里撤。
    #: 每项都带着「注册前那一行」，所以撤销是**复原**而不是「删掉」——一个插件
    #: setup 失败不该顺手删掉另一个插件注册的格式。
    _registered_formats: list[tuple[str, Any]] = field(
        default_factory=list[tuple[str, Any]],
    )
    _registered_converters: list[tuple[Any, Any, Any]] = field(
        default_factory=list[tuple[Any, Any, Any]],
    )
    _registered_factories: list[tuple[Any, str, Any]] = field(
        default_factory=list[tuple[Any, str, Any]],
    )

    # ---------------- 注册 ----------------
    def provide(
            self,
            name: str,
            factory: Any,
            *,
            singleton: bool = True,
            returns: Any = None,
    ) -> None:
        """向容器注册一个依赖，并记为「本插件新增」。

        工厂签名统一为 ``Callable[[Container], Any]``——永远收容器。零参工厂
        同样合法（``Container`` 的 ``_wants_container`` 不注入它）。
        """
        self.container.register(name, factory, singleton=singleton, returns=returns)
        if name not in self._registered_services:
            self._registered_services.append(name)

    def set(self, name: str, value: Any) -> None:
        """把一个**常量值**放进容器；setup 失败时**还原写前状态**。

        这是插件写自己资源的那条路（``ctx.set("my_service", svc)``）：与
        ``container.set`` 同一个动作，区别是这里记了一笔，:meth:`_rollback` 能
        把容器改回去。写前状态三种，还原方式对应三种：

        ==========================  =========================================
        键本来不存在                回滚时 ``container.unregister``（删掉）
        键上有实例（常量 / 已构造   回滚时 ``container.set(name, 旧值)``（放回去）
        的工厂 —— 例如 ``ui.bootstrap``
        也写 ``ui_app``）
        键上是还没构造的工厂        还原不了：只记 warning，插件写的值留在键上
        ==========================  =========================================

        同一键写多次时只记**第一次**的写前状态（账目是 ``dict``）：还原目标是
        「本插件动手之前」的样子，不是中间某一步。

        两条边界（刻意的，不是遗漏）：

        * **不做全局栈**。还原是「按自己动手那一刻的快照」，所以两个插件先后写
          同一个键时，只有在**逆序回滚**（``_rollback_setup`` 就是这个顺序）的
          前提下才逐层还原得对；宿主在这期间又改了这个键、或者有人手工乱序调
          ``_rollback``，还原出来的是陈旧值。需要跨插件仲裁的项请走
          :meth:`provide_option` —— 那才是「多个候选按配置选一个」的通道。
        * **还原的是值，不是注册方式**：一个已解析的工厂被放回去时变成常量
          （``container.set`` 强制单例），懒构造与 ``returns`` 元数据不保留。
          容器没有「读回工厂本体」的公开接口。
        """
        if name not in self._written_keys:
            self._written_keys[name] = self._previous_state_of(name)
        self.container.set(name, value)

    def _previous_state_of(self, name: str) -> Any:
        """读 :meth:`set` 要记的写前状态（见该方法的三种情形）。

        ``container.get`` 只在**已有缓存实例**时用：否则它会去调工厂，把一个还没
        就位的依赖提前构造出来（setup 阶段尤其不能这么干）。所以「有注册但没实
        例」这一支直接回答 :data:`_UNRESTORABLE`。
        """
        if name not in self.container:
            return _ABSENT
        if self.container.has_instance(name):
            return self.container.get(name)
        return _UNRESTORABLE

    def provide_option(
            self,
            key: str,
            name: str,
            factory: Any = UNSET,
            *,
            source: str | None = None,
    ) -> Any:
        """登记一个**候选选项**（``key`` 就是容器里那一项的键名）。

        与 :meth:`provide` 的区别正是这条接口存在的理由：``provide`` 直接写进
        容器（last-wins，谁后注册谁赢），而 ``provide_option`` 只是把候选放进
        选项注册表 —— 用哪个由配置决定，宿主负责写进容器。

        **省略 ``factory`` 时返回装饰器**（与 ``Container.register`` 同形）：：

            @ctx.provide_option("main_loop", "mine")
            def make_loop(container) -> MainLoop:
                ...

        ``source`` 省略时自动填成 ``plugin:<本插件名>``，所以 setup 失败时
        :meth:`_rollback` 能按来源把本插件登记的选项一起撤掉，插件自己不必记
        账 —— 显式给 ``source`` 只用在「两个插件共用一个实现来源」这类少见的
        场合（回滚会连带撤掉同来源的其他候选）。
        """
        real_source = _plugin_source(self.name) if source is None else source
        return self.app.provide_option(key, name, factory, source=real_source)

    def on(
            self,
            event: str,
            *,
            first: bool = False,
    ) -> Callable[[SimpleHook], SimpleHook]:
        """注册 hook 的装饰器形态。

        ``event`` 为 ``"loop"`` 时自动把零参回调包成 ``hook(app)``：插件作者
        不需要写 ``def fn(app)``，要 app 就 ``ctx.app``。

        ``first=True`` 把本 hook 插到该事件表的**表头**（别人跑之前先跑我）。
        需要它的只有一种情形：其它插件的 ``on_init`` 一上来就要用我在这个
        hook 里造出来的东西（``builtin_ui`` 的界面装配就是这样）。没有它，插件
        只能自己去 ``hooks_map[event].insert(0, ...)`` —— 那条路既不在回滚账本
        上，也让插件去碰全局表。

        .. code-block:: python

            @ctx.on("init")
            def init() -> None:
                ...

            @ctx.on("loop")          # 仍然是零参
            def loop() -> None:
                ...

            @ctx.on("init", first=True)   # 界面装配：插到 init 表头
            def assemble() -> None:
                ...
        """

        def decorator(fn: SimpleHook) -> SimpleHook:
            self.register(event, _wrap_hook(event, fn), first=first)
            return fn

        return decorator

    def register(
            self,
            event: str,
            hook: Callable[..., Any],
            *,
            first: bool = False,
    ) -> None:
        """直接注册一个 hook（已经是 hook 的最终形态，不再包装）。

        ``first=True`` 与 :meth:`on` 的同名参数同义：插到表头。撤销不看位置
        （:func:`~albuswall.core.registry.unregister` 按 hook 本体摘），所以插
        队登记的那些在 ``_rollback`` 里同样撤得掉。
        """
        register(_as_hook_name(event), hook, first=first)  # type: ignore[arg-type]
        self._registered_hooks.append((event, hook))

    # ---------------- 取用 ----------------
    def require(self, name: str) -> Any:
        """强依赖获取，未注册抛 ``MissingDependencyError``。"""
        return self.container.require(name)

    def get(self, name: str, default: Any = None) -> Any:
        """宽松获取，未注册返回 ``default``。"""
        return self.container.get(name, default)

    @property
    def log(self) -> logging.Logger:
        """本插件的 logger（命名空间 ``albuswall1.plugins.<name>``）。"""
        return logging.getLogger(f"{_PLUGIN_LOGGER_ROOT}.{self.name}")

    # ---------------- 回滚 ----------------
    def _rollback(self) -> None:
        """撤销本插件通过 ``provide*`` / ``set`` / ``on`` / ``register`` 新增的东西。

        仅供 :class:`PluginManager` 在 setup 失败时调用；幂等（记录会被消费）。

        三类资源的撤销方式各不相同，差别写在各自的记账处：

        * ``on`` / ``register`` —— 按 hook 本体摘（不看位置）；
        * ``provide`` —— ``container.unregister``，**只删本对象新增的键**：同一个
          名字被别人注册过时，覆盖不复原（容器读不回工厂本体）；
        * ``set`` —— 按**写前状态**还原（删掉 / 放回旧值 / 有一个还原不了），
          见 :meth:`set`。

        选项注册表那一类按 ``source`` 撤（:meth:`~albuswall.utils.options.
        OptionRegistry.revoke_source`）：插件不必自己记账，也不管它是从 ctx 还是
        从 ``container.require("app")`` 登记的 —— 来源就是它自己的名字。
        """
        while self._registered_hooks:
            event, hook = self._registered_hooks.pop()
            try:
                unregister(_as_hook_name(event), hook)  # type: ignore[arg-type]
            except Exception:  # noinspection PyBroadException
                logger.exception(
                    "plugin %r failed to unregister hook for %r", self.name, event)

        while self._registered_services:
            name = self._registered_services.pop()
            try:
                self.container.unregister(name)
            except Exception:  # noinspection PyBroadException
                logger.exception(
                    "plugin %r failed to unregister dependency %r", self.name, name)

        # :meth:`set` 写的常量值：按写前状态还原（删掉 / 放回旧值 / 还原不了）。
        # 后进先出（``popitem``），与 hooks / services 两段的逆序撤销一致。
        while self._written_keys:
            name, previous = self._written_keys.popitem()
            try:
                if previous is _ABSENT:
                    self.container.unregister(name)
                elif previous is _UNRESTORABLE:
                    logger.warning(
                        "plugin %r overwrote %r, which held an unconstructed "
                        "factory at that moment; the key cannot be restored and "
                        "keeps this plugin's value", self.name, name)
                else:
                    self.container.set(name, previous)
            except Exception:  # noinspection PyBroadException
                logger.exception(
                    "plugin %r failed to restore value %r", self.name, name)

        try:
            self.app.options.revoke_source(_plugin_source(self.name))
        except Exception:  # noinspection PyBroadException
            logger.exception(
                "plugin %r failed to revoke its options", self.name)

        # 配置器的类型表：全局/命名空间状态，只能靠本对象记的账撤回来。
        self._undo_types()

    # ---------------- 注册：配置器的类型表 ----------------
    def provide_format(self, format: Any) -> None:
        """登记一个解析类型，并记为「本插件新增」，setup 失败时撤回。

        参数是 :class:`albuswall.configue.Format`，与
        :func:`albuswall.configue.register_format` 同一张表；区别只在于这里记了
        一笔，所以 ``_rollback`` 能用 ``unregister_format`` 把读、写两半一起撤
        掉。登记前该名字若已有行，撤销时那一行会被**放回去**，而不是被删掉。

        .. code-block:: python

            ctx.provide_format(Format(name="kv", reader=read_kv,
                                      suffixes=(".kv",), writer=write_kv))

        直接调 ``register_format`` 也允许（回滚不管它）——这就是「不做权限围墙」
        的同一条边界，只是代价写在文档里。
        """
        from albuswall.configue import register_format, registered_formats

        previous = registered_formats().get(format.name)
        register_format(format)
        self._registered_formats.append((format.name, previous))

    def provide_converter(
            self,
            namespace: Any,
            target: Any,
            converter: Callable[[Any], Any],
    ) -> None:
        """登记一个转换器，并记为「本插件新增」。

        与 :func:`albuswall.configue.register_converter` 同一张表（``namespace``
        私有，所以跨库不会互相看见）。回滚时把注册前的那一行放回去：没有前一行
        就调 ``unregister_converter``，它会把被覆写的**内置**转换器还回去，所以
        撤掉一个 ``int`` 覆写不会让 ``int`` 字段失去转换能力。
        """
        from albuswall.configue import register_converter

        previous = namespace.converters.get(target)
        register_converter(namespace, target, converter)
        self._registered_converters.append((namespace, target, previous))

    def provide_factory(
            self,
            namespace: Any,
            name: str,
            factory: Callable[..., Any],
    ) -> None:
        """登记一个命名工厂，并记为「本插件新增」；回滚时复原注册前的那一行。"""
        from albuswall.configue import register_factory

        previous = namespace.factories.get(name)
        register_factory(namespace, name, factory)
        self._registered_factories.append((namespace, name, previous))

    def _undo_types(self) -> None:
        """撤销 :meth:`provide_format` 等登记的类型表行，逐类后进先出。

        单独一个方法，只为了让 :meth:`_rollback` 保持「一类资源一段循环」的形
        状：这里要拿回注册前的那一行，多一步还原，读起来比塞进主流程干净。
        """
        from albuswall.configue import (
            register_converter,
            register_factory,
            register_format,
            unregister_converter,
            unregister_factory,
            unregister_format,
        )

        while self._registered_formats:
            name, previous = self._registered_formats.pop()
            try:
                unregister_format(name)
                if previous is not None:
                    register_format(previous)      # 复原：这一行本来就在
            except Exception:  # noinspection PyBroadException
                logger.exception(
                    "plugin %r failed to withdraw format %r", self.name, name)

        while self._registered_converters:
            namespace, target, previous = self._registered_converters.pop()
            try:
                if previous is None:
                    unregister_converter(namespace, target)
                else:
                    register_converter(namespace, target, previous)
            except Exception:  # noinspection PyBroadException
                logger.exception(
                    "plugin %r failed to withdraw converter %r", self.name, target)

        while self._registered_factories:
            namespace, name, previous = self._registered_factories.pop()
            try:
                if previous is None:
                    unregister_factory(namespace, name)
                else:
                    register_factory(namespace, name, previous)
            except Exception:  # noinspection PyBroadException
                logger.exception(
                    "plugin %r failed to withdraw factory %r", self.name, name)


def _wrap_hook(event: str, fn: SimpleHook) -> Callable[..., Any]:
    """``loop`` hook 是 ``hook(app)``，其余是零参；``on`` 负责抹平差异。"""
    if event != "loop":
        return fn

    def wrapped(_app: object) -> None:
        fn()

    return wrapped


def _as_hook_name(event: str) -> HookNames:
    """把 ``str`` 收窄成 :data:`~albuswall1.core.types.HookNames`。

    不做白名单校验：``hooks_map`` 是 dict，未知事件名会以 ``KeyError`` 暴露，
    这比在这里维护第二份事件列表更不容易漂移。
    """
    return event  # type: ignore[return-value]


# ===========================================================================
# 管理器（实例级）
# ===========================================================================

class PluginManager:
    """插件管理器：收集 → 拓扑排序 → ``setup`` / ``start`` / ``stop``。

    实例级（挂在 ``app.plugins`` 上），不是全局单例。

    三阶段，失败语义各不相同：

    * ``setup_all`` 失败：撤销**本插件**的容器注册 + hooks，逆序停掉已 setup
      的插件，然后**原样抛出**；
    * ``start_all`` 失败：``_started`` 里已经记下该插件，异常**直接传播**，
      由主机侧的 ``finally_`` → ``stop_all`` 收拾残局；
    * ``stop_all`` 失败：**吞掉**并 ``logger.exception``，继续停下一个。
    """

    def __init__(self, app: CoreApplication) -> None:
        self._app = app
        self._declare: dict[str, Plugin] = {}
        self._order: list[str] = []
        self._started: list[str] = []
        self._contexts: dict[str, PluginContext] = {}
        self._setup_done = False
        self._start_done = False
        #: setup 耗时超过该值（毫秒）打 warning；实例属性，可随时改。
        self.setup_slow_threshold_ms: float = 200.0

    # ---------------- 状态 ----------------
    @property
    def setup_done(self) -> bool:
        """是否已经跑过 ``setup_all``。"""
        return self._setup_done

    @property
    def started(self) -> bool:
        """是否已经跑完 ``start_all``（哪怕一个插件都没 start 也算）。"""
        return self._start_done

    # ---------------- 收集 ----------------
    def add(self, plugin: Plugin) -> None:
        """登记一个插件。

        只检查「名字非空」和「不重名」；``requires`` 是否可满足留给
        :meth:`_topo_order`（那时才知道全集，且能区分「缺失」与「成环」）。
        """
        name = getattr(plugin, "name", None)
        if not name:
            raise PluginError(f"plugin {plugin!r} has an empty name")
        if name in self._declare:
            raise DuplicatePluginError(f"plugin {name!r} is already registered")
        self._declare[name] = plugin
        logger.debug("plugin %r collected", name)

    def extend(self, plugins: Iterable[Plugin]) -> None:
        """批量登记（遇到重名照常抛 ``DuplicatePluginError``）。"""
        for plugin_ in plugins:
            self.add(plugin_)

    def get(self, name: str) -> Plugin:
        """按名字取插件；未注册抛 ``KeyError``。"""
        return self._declare[name]

    def __contains__(self, name: object) -> bool:
        return name in self._declare

    def __iter__(self) -> Iterator[str]:
        """按**声明顺序**迭代插件名（不是拓扑序）。"""
        return iter(self._declare)

    def __len__(self) -> int:
        return len(self._declare)

    # ---------------- 发现层入口 ----------------
    def load_pending(self) -> int:
        """把模块级 ``_pending`` 收进管理器，返回新收了几个。

        ``_pending`` 会被清空（``_drain_pending``），所以重复调用不会重复收。
        """
        added = 0
        for plugin_ in _drain_pending():
            self.add(plugin_)
            added += 1
        if added:
            logger.debug("collected %d plugin(s) from @plugin declarations", added)
        return added

    def load_builtin(self, package: str) -> int:
        """import 第一方插件包并收编其中的 ``@plugin``。"""
        from albuswall.plugin.discovery import discover_package

        discover_package(package)
        return self.load_pending()

    def load_entry_points(self, group: str = ENTRY_POINT_GROUP) -> int:
        """加载第三方 ``entry_points`` 声明的插件。"""
        from albuswall.plugin.discovery import discover_entry_points

        discover_entry_points(group)
        return self.load_pending()

    def load_directory(self, path: Path | str) -> int:
        """加载用户插件目录下的 ``.py``。"""
        from albuswall.plugin.discovery import discover_directory

        discover_directory(Path(path))
        return self.load_pending()

    # ---------------- 生命周期 ----------------
    def setup_all(
            self,
            enabled: Iterable[str] | None = None,
            disabled: Iterable[str] | None = None,
    ) -> None:
        """拓扑序 ``setup``；失败回滚后原样抛出。

        Args:
            enabled: 白名单。名单里有未注册的名字 -> ``KeyError``。
            disabled: 黑名单。名单里有未注册的名字只记 debug。
                两者互斥，同时给 -> ``ValueError``。``dict`` 按 keys 处理。

        Raises:
            PluginError: 已经 setup 过（重复调用）。
            ValueError: ``enabled`` 与 ``disabled`` 同时给出。
            KeyError: ``enabled`` 里有未注册的名字。
            MissingPluginError: 某个插件 ``requires`` 了未注册的插件。
            PluginCycleError: ``requires`` 成环。
            Exception: 插件 ``setup`` 自己抛的异常（原样传播）。
        """
        if self._setup_done:
            raise PluginError("plugins are already set up")
        if enabled is not None and disabled is not None:
            raise ValueError("enabled and disabled cannot both be specified")

        allow = self._resolve_allow(enabled, disabled)
        self._order = self._topo_order()

        attempted: list[str] = []
        try:
            for name in self._order:
                if allow is not None and name not in allow:
                    logger.debug("plugin %r skipped", name)
                    continue
                plugin_ = self._declare[name]
                for dep in tuple(getattr(plugin_, "requires", ()) or ()):
                    if dep not in self._contexts:
                        logger.warning(
                            "plugin %r requires %r, which is not set up "
                            "(filtered out by enabled/disabled); "
                            "continuing anyway", name, dep,
                        )
                ctx = PluginContext(
                    name=name,
                    container=self._app.container,
                    app=self._app,
                )
                self._contexts[name] = ctx
                attempted.append(name)

                started_at = time.perf_counter()
                try:
                    plugin_.setup(ctx)
                except Exception:
                    logger.exception("plugin %r failed during setup", name)
                    # 失败者自己也要撤销，但不调它的 stop（从没 start 过）
                    attempted.pop()
                    self._contexts.pop(name, None)
                    # ``_rollback`` 是私有方法，而 PluginManager 就是它文档里写明
                    # 的那个唯一调用方（见 PluginContext._rollback）。
                    ctx._rollback()  # pyright: ignore[reportPrivateUsage]
                    raise
                elapsed_ms = (time.perf_counter() - started_at) * 1000.0
                if elapsed_ms > self.setup_slow_threshold_ms:
                    logger.warning(
                        "plugin %r setup took %.1f ms (threshold %.0f ms); "
                        "move heavy imports into the factory body or lazily",
                        name, elapsed_ms, self.setup_slow_threshold_ms,
                    )
                else:
                    logger.debug("plugin %r set up in %.1f ms", name, elapsed_ms)
        except BaseException:
            self._rollback_setup(attempted)
            raise

        self._setup_done = True

    def start_all(self) -> None:
        """按拓扑序 ``start``；异常原样传播（由 ``stop_all`` 收尾）。

        Raises:
            PluginError: 还没 ``setup_all`` 就调了本方法。
            Exception: 插件 ``start`` 自己抛的异常（原样传播）。
        """
        if not self._setup_done:
            raise PluginError("plugins must be set up before start_all()")

        for name in self._order:
            if name not in self._contexts:
                continue  # setup 阶段被 enabled/disabled 过滤掉
            plugin_ = self._declare[name]
            logger.debug("starting plugin %r", name)
            # 先登记再启动：start 抛异常时，stop_all 仍然会清理它
            self._started.append(name)
            plugin_.start()
        self._start_done = True

    def stop_all(self) -> None:
        """逆序 ``stop``；每个独立 try/except，绝不向外抛。"""
        for name in reversed(list(self._started)):
            self._safe_stop(name)
        self._started.clear()

    # ---------------- 内部 ----------------
    def _topo_order(self) -> list[str]:
        """按 ``requires`` 拓扑排序；依赖优先，同层保持声明顺序。

        Raises:
            MissingPluginError: ``requires`` 里出现未注册的名字。
            PluginCycleError: 依赖成环。
        """
        ordered: list[str] = []
        state: dict[str, int] = {}  # 0 = 访问中，1 = 已完成

        def visit(name: str, stack: list[str]) -> None:
            mark = state.get(name)
            if mark == 1:
                return
            if mark == 0:
                cycle = " -> ".join([*stack, name])
                raise PluginCycleError(
                    f"plugin dependency cycle detected: {cycle}")
            plugin_ = self._declare.get(name)
            if plugin_ is None:
                raise MissingPluginError(
                    f"required plugin {name!r} is not registered "
                    f"(required by {stack[-1]!r})" if stack
                    else f"required plugin {name!r} is not registered"
                )
            state[name] = 0
            stack.append(name)
            for dep in tuple(getattr(plugin_, "requires", ()) or ()):
                if dep not in self._declare:
                    raise MissingPluginError(
                        f"plugin {name!r} requires unknown plugin {dep!r}")
                visit(dep, stack)
            stack.pop()
            state[name] = 1
            ordered.append(name)

        for name in self._declare:
            visit(name, [])
        return ordered

    def _resolve_allow(
            self,
            enabled: Iterable[str] | None,
            disabled: Iterable[str] | None,
    ) -> set[str] | None:
        """把启用/禁用名单解析成允许集合（``None`` 表示全开）。

        语义照抄旧 ``plugin/manager.py``：白名单里的未知名报错（写错名字说明
        配置有 bug），黑名单里的未知名只 debug（插件卸掉后残留配置是常态）。
        ``set(dict)`` 自动取 keys，所以直接传配置段视图也可以。
        """
        declared = self._declare.keys()

        if enabled is not None:
            allow = set(enabled)
            unknown = allow - declared
            if unknown:
                raise KeyError(
                    f"unknown plugins in enabled list: {sorted(unknown)}")
            return allow

        if disabled is not None:
            deny = set(disabled)
            unknown = deny - declared
            if unknown:
                logger.debug(
                    "disabled list contains unknown plugins, ignored: %s",
                    sorted(unknown),
                )
            return set(declared) - deny

        return None

    def _rollback_setup(self, attempted: list[str]) -> None:
        """setup 失败后的统一收尾：逆序 stop + 撤销注册，然后清空状态。"""
        for name in reversed(attempted):
            self._safe_stop(name)
            ctx = self._contexts.pop(name, None)
            if ctx is not None:
                # 同 setup_all 里那一处：本类是 ``_rollback`` 的既定调用方。
                ctx._rollback()  # pyright: ignore[reportPrivateUsage]
        self._setup_done = False

    def _safe_stop(self, name: str) -> None:
        """调 ``stop`` 并吞掉异常（stop 阶段不允许把进程弄崩）。"""
        plugin_ = self._declare.get(name)
        try:
            if plugin_ is not None:
                plugin_.stop()
        except Exception:  # noinspection PyBroadException
            logger.exception("plugin %r failed during stop", name)
        finally:
            if name in self._started:
                self._started.remove(name)

    # ---------------- 调试 ----------------
    def __repr__(self) -> str:
        state = "setup" if self._setup_done else "declared"
        return (
            f"<PluginManager [{', '.join(self._declare)}] "
            f"{state}, started={len(self._started)}>"
        )
