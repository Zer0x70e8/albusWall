#
"""Project app object."""

from __future__ import annotations

import logging
from typing import Self, Callable, Any

from albuswall.utils.hooks import run_hooks
from albuswall.utils.options import UNSET

from .builtin_hooks import register_builtin_hooks
from .container import Container
from .excepthook import install_excepthook
from .exit_codes import ExitCode
from .main_loop import MainLoop
from .options import MAIN_LOOP_KEY, build_default_options
from .plugins import PluginManager
from .registry import hooks_map, register
from .slot import SlotNotResolvedError, build_default_slots
from .types import HookNames, Hooks, LoopHook, SimpleHook

__all__ = ["Application", "CoreApplication"]

logger = logging.getLogger(__package__)

install_excepthook()


def _to_exit_code(code: int) -> ExitCode:
    """枚举内的值转为 ExitCode，其余（如 128+N 信号码）透传为 int。"""
    # if isinstance(code, ExitCode):
    #     return code
    # if isinstance(code, int) and code in ExitCode._value2member_map_:
    #     return ExitCode(code)
    # return ExitCode(code)
    return ExitCode(code)


class CoreApplication:
    _hooks_registered = False

    # 配置器不挂在这里：``configue.bootstrap.registry_config(container)`` 决定环境
    # 并登记声明，``setup_config(container)`` 造 ``Configue`` 门面、读出所有登记的
    # 文件并放进容器。取用方式：``container.require("config")``（也可写
    # ``container.require("configue")``）。

    def __init__(self, main_loop: MainLoop | None = None) -> None:
        if not CoreApplication._hooks_registered:
            register_builtin_hooks()
            CoreApplication._hooks_registered = True
        self._is_finally = False
        self.container = Container()
        self.container.set("app", self)  # 让 PluginManager 能从容器取
        # 两条「可替换」通道，职责不同：
        #   * ``slots``   —— 宿主的 host-only 槽位（config / plugins），插件碰不到；
        #   * ``options`` —— 插件**提供选项**、配置**选一个**的可替换项（main_loop）。
        self.slots = build_default_slots()
        self.options = build_default_options()
        if main_loop is not None:
            self.options.set_explicit(MAIN_LOOP_KEY, main_loop)

    # ---------------- 选项 API ----------------
    def provide_option(
            self,
            key: str,
            name: str,
            factory: Any = UNSET,
            *,
            source: str = "host",
    ) -> Any:
        """登记一个候选选项（``key`` 对应容器里那一项）。

        插件走这里提供自己的实现，**不碰容器**：容器里那一项由
        :meth:`resolve_option` 按配置选好之后写入，谁是赢家由配置决定、由
        ``source`` 记得清清楚楚。

        **省略 ``factory`` 时返回装饰器**（与 ``Container.register`` 同形），
        也就是插件里最常见的那种写法：

        .. code-block:: python

            @container.require("app").option("main_loop", "builtin",
                                             source="plugin:builtin_ui")
            def make_loop(c: Container) -> Any:
                ...

        装饰器把工厂原样返回，所以工厂可以有名字、有 docstring —— 日志与
        ``str(app.options)`` 里看到的就是它。
        """
        if factory is UNSET:
            def decorator(fn: Callable[[Container], Any]) -> Any:
                self.options.register(key, name, fn, source=source)
                return fn

            return decorator
        self.options.register(key, name, factory, source=source)
        return None

    #: 装饰器形态的别名：``@app.option("main_loop", "builtin")``。
    option = provide_option

    def set_option(self, key: str, value: Any) -> None:
        """显式指定某一项的值：跳过配置选择，直接定死。"""
        self.options.set_explicit(key, value)

    def resolve_option(self, key: str) -> Any:
        """按配置选一个选项构造出来，并**写进容器里那个键**。

        宿主是唯一碰容器的一方：插件登记选项、配置决定选谁，这一句把选中的
        东西放到 ``container[key]`` 上（可选一次，重复调用不会重新构造）。
        """
        value = self.options.resolve(key, self.container)
        self.container.set(key, value)
        return value

    # ---------------- 槽位 API ----------------
    def provide_slot(
            self,
            slot_name: str,
            name: str,
            factory: Callable[[Container], Any],
            *,
            priority: int = 0,
            source: str = "host",
    ) -> None:
        self.slots.get(slot_name).register(
            name, factory, priority=priority, source=source)

    def set_slot(self, slot_name: str, value: Any) -> None:
        """显式指定槽位 / 可替换项的值。

        主循环已从槽位改成**选项注册表**的 key（见 :mod:`albuswall.core.options`），
        这里因此先看名字是不是一个选项 key：是就转发到显式覆盖。形状不变，所以
        ``app.set_slot("main_loop", loop)`` 这类既有调用点一处都不用改。
        """
        if self.options.is_defined(slot_name):
            self.options.set_explicit(slot_name, value)
            return
        self.slots.get(slot_name).set_explicit(value)

    def resolve_slot(self, slot_name: str) -> Any:
        """解析槽位；名字若是一个选项 key，转发到 :meth:`resolve_option`。

        与 :meth:`set_slot` 对称：主循环这个可替换项换了实现所在的层，但
        ``resolve_slot("main_loop")`` 这个写法仍然认它，转发过去就是按配置选
        并把结果写进容器（它本来做的那件事）。
        """
        if self.options.is_defined(slot_name):
            return self.resolve_option(slot_name)
        slot = self.slots.get(slot_name)
        if slot.resolved is not None:
            return slot.resolved
        run_hooks(hooks_map[slot.select_hook])
        return slot.resolve(self.container)

        # ---------------- 便捷访问器 ----------------

    @property
    def plugins(self) -> PluginManager:
        resolved = self.slots.get("plugins").resolved
        if resolved is None:
            raise SlotNotResolvedError(
                "slot 'plugins' is not resolved; call "
                "app.resolve_slot('plugins') during boot")
        return resolved  # type: ignore[no-any-return]

    # ---------------- 生命周期 ----------------
    def exec(self) -> ExitCode | int:
        try:
            self.resolve_slot("config")
            self.resolve_slot("plugins")

            plugins = self.plugins
            if not plugins.setup_done:
                plugins.setup_all()
            run_hooks(hooks_map["boot"])
            run_hooks(hooks_map["init"])

            self.resolve_option(MAIN_LOOP_KEY)  # 按 [plugin] main_loop 选一个

            if not plugins.started:
                plugins.start_all()
            run_hooks(hooks_map["loop"], args=(self,))

            loop = self.options.resolved(MAIN_LOOP_KEY)
            assert loop is not None
            self.options.mark_started(MAIN_LOOP_KEY)
            return _to_exit_code(loop.run())
        finally:
            self.finally_()

    def finally_(self) -> None:
        """Graceful exit.

        先停插件，再跑 exit 钩子。不 return、不 raise，不修改退出码。

        插件先于 exit 钩子停止：内置 exit 钩子因此不能依赖「某插件的资源还活
        着」。exit 钩子抛异常只记日志——退出路径上不允许再把进程弄崩。
        """
        if self._is_finally:
            return
        self._is_finally = True
        plugins = self.slots.get("plugins").resolved
        if plugins is not None:
            plugins.stop_all()
        try:
            run_hooks(hooks_map["exit"])
        except Exception:
            logger.exception("exit hook failed")


class Application:
    _instance: CoreApplication | None = None
    _self: Application | None = None
    _is_init = False

    # noinspection bad-return
    def __new__(cls) -> Self:
        if cls._self is not None:
            return cls._self
        cls._instance = CoreApplication()
        cls._self = super().__new__(cls)
        return cls._self

    def __init__(self) -> None:
        if Application._is_init:
            return
        Application._is_init = True

    @classmethod
    def instance(cls) -> CoreApplication:
        assert cls._instance is not None
        return cls._instance

    @classmethod
    def register(cls, event: HookNames, hook: Hooks) -> None:
        register(event, hook)

    @classmethod
    def on_boot(cls, hook: SimpleHook) -> None:
        register("boot", hook)

    @classmethod
    def on_init(cls, hook: SimpleHook) -> None:
        register("init", hook)

    @classmethod
    def on_loop(cls, hook: LoopHook) -> None:
        register("loop", hook)

    @classmethod
    def on_exit(cls, hook: SimpleHook) -> None:
        register("exit", hook)

    @classmethod
    def container(cls):
        assert cls._instance is not None
        return cls._instance.container

    @classmethod
    def provide_slot(cls, slot_name, name, factory, *, priority=0, source="host"):
        cls._instance.provide_slot(slot_name, name, factory,
                                   priority=priority, source=source)

    @classmethod
    def set_slot(cls, slot_name, value):
        cls._instance.set_slot(slot_name, value)

    @classmethod
    def resolve_slot(cls, slot_name):
        return cls._instance.resolve_slot(slot_name)

    @classmethod
    def provide_option(cls, key, name, factory, *, source="host"):
        cls._instance.provide_option(key, name, factory, source=source)

    @classmethod
    def set_option(cls, key, value):
        cls._instance.set_option(key, value)

    @classmethod
    def resolve_option(cls, key):
        return cls._instance.resolve_option(key)

    @classmethod
    def on_select_config(cls, hook):
        register("select_config", hook)

    @classmethod
    def on_select_plugins(cls, hook):
        register("select_plugins", hook)

    @classmethod
    def plugins(cls) -> PluginManager:
        """取实例级插件管理器。"""
        assert cls._instance is not None
        return cls._instance.plugins

    @classmethod
    def load_plugins(cls, *, group: str = "albuswall1.plugins") -> PluginManager:
        """加载第三方 ``entry_points`` 声明的插件，返回管理器。"""
        manager = cls.plugins()
        manager.load_entry_points(group=group)
        return manager

    @classmethod
    def exec(cls) -> ExitCode:
        assert cls._instance is not None
        return ExitCode(cls._instance.exec())
