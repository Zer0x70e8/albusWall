#
"""IPC 请求处理：``method`` → handler 的分派点（服务端一侧）。

IPC 层（:class:`albuswall.infrastructure.ipc.EndpointService`）已经自己回掉
``ping``（端点健康检查不依赖任何业务层），本模块只负责**有名字的方法**：

    req = {"v": <protocol>, "method": "album.list", "params": {...}}

handler 的形状由 IPC 层定死：``fn(req: dict) -> Any``（这里挂的是
:class:`CliService` 实例），返回值作为 ``result`` 原样回给客户端；抛
:class:`~albuswall.core.AppError` 时由本模块翻译成
:class:`~albuswall.infrastructure.ipc.IpcRemoteError`（``code`` / ``exit_code``
一起带过去），IPC 层只负责序列化成 ``{"ok": false, "code": ..., ...}``。

两条通路：

1. **内建方法表**（:func:`build_methods`）：只有 ``help`` / ``version``——
   它们回答的是「本实例能做什么」，不依赖任何业务 service；
2. **命令注册表**（:mod:`albuswall.cli.commands`）：``album.*`` / ``config.*`` /
   ``source.*`` … 全部业务命令都注册在这里，``method`` 不在方法表里就交给
   :class:`~.command.Dispatcher`。``asset list`` 这类「空格分域」写法由
   ``cli.commands._namespace`` 的 ``<域>`` 入口命令转成 ``asset.list``。

注册表在 :func:`build_service` 里装配并 ``freeze()``（早于 handler 上线）。
装配是**逐域容错**的：容器缺某个域的依赖就跳过那个域（warning），其余照常
上线——「只有 ``help`` / ``version`` / ``config.*``」也是合法形态，测试与最小
装配就是这种形态。

命令的**实现**都在 ``cli.commands``（一个业务域一个模块），本模块只认方法名，
不认业务：新增命令 = 新模块 + ``commands/__init__.py`` 的 ``MODULES`` 加一行。

异常分两棵：请求形状用 :class:`~.errors.CliCommandError`（``bad_request`` /
``unknown_command``），命令自己抛的异常（业务服务、``service.config_settings``、
``cli.command`` 的 ``DispatchError`` 家族）都是 ``AppError`` 派生，本模块
**原样转发**它们的 code / exit_code，不另建映射表。
业务命令抛的服务层异常（``ServiceError`` 家族）没有协议码，由
:func:`~.dispatch_errors.translate_service_error` 在 ``Dispatcher`` 的兜底分支
翻成带 ``code`` / ``exit_code`` 的 ``DispatchError``——同样是 ``AppError`` 派生，
到这里一并转发。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from typing import Any

import albuswall
from albuswall.core import AppError, Container
from albuswall.infrastructure.ipc import (
    PROTOCOL_VERSION,
    IpcError,
    IpcManager,
    IpcRemoteError,
)
from albuswall.log import getLogger

from . import commands as modules
from . import progress
from .command import CommandRegistry, Dispatcher
from .command import exceptions as command_errors
from .dispatch_errors import translate_service_error
from .errors import BadRequest, CliCommandError, UnknownCommand

__all__ = [
    "CliCommandError",
    "BadRequest",
    "UnknownCommand",
    "build_methods",
    "build_service",
    "CliService",
]

logger = getLogger(__name__)

#: 一个方法：参数对象（``{"args": [...], "kwargs": {...}}``）进，结果（JSON）出。
Handler = Callable[[dict[str, Any]], Any]


def _version(params: dict[str, Any]) -> dict[str, Any]:
    """``version``：项目版本 + IPC 协议版本（两者独立，见各自的 ``__about__``）。"""
    return {
        "version": albuswall.__version__,
        "protocol_version": PROTOCOL_VERSION,
    }


#: ``help`` / ``names`` 用的身份：业务命令目前都没有 ``groups`` / ``acl``，
#: 用 admin 视图保证「列得全」（可见性判定与执行判定是两件事）。
_ADMIN: frozenset[str] = frozenset({"admin"})


def help_payload(
        methods: Mapping[str, Handler],
        registry: CommandRegistry | None = None,
) -> dict[str, Any]:
    """``help`` 的结果：方法名 ∪ 注册表里的命令名。

    注册表里的业务命令也一并列出——``help`` 是「这个实例能做什么」的唯一
    入口，漏掉那 85 条等于没答。注册表可能**晚于**方法表就位（插件在
    ``start()`` 里才装配），所以调用方传进来的是**当前**值，不做快照。
    """
    names = set(methods)
    if registry is not None:
        names |= set(registry.names(include_hidden=True, subject=_ADMIN))
    return {
        "methods": sorted(names),
        "protocol_version": PROTOCOL_VERSION,
        "pid": os.getpid(),
    }


def _help_for(
        methods: Mapping[str, Handler],
        registry: CommandRegistry | None = None,
) -> Handler:
    """``help`` 的闭包形态（方法表与注册表都已固定时用；测试 / 诊断用）。"""

    def help_(params: dict[str, Any]) -> dict[str, Any]:
        return help_payload(methods, registry)

    return help_


def build_methods(
        registry: CommandRegistry | None = None,
) -> dict[str, Handler]:
    """内建方法表：``help`` / ``version``（业务命令在注册表里，不在这里）。"""
    methods: dict[str, Handler] = {}
    methods["help"] = _help_for(  # 闭包持有同一个 dict，后填也能看到
        methods, registry,
    )
    methods["version"] = _version
    return methods


def _split_params(params: Mapping[str, Any]) -> tuple[list[Any], dict[str, Any]]:
    """``{"args": [...], "kwargs": {...}}`` → ``(args, kwargs)``。

    也接受平坦写法（``{"limit": 20}`` → 全是 kwargs）与 ``{"args": [...]}``，
    与旧的 ``CommandService.split_params`` 同一套宽松语义：客户端已经归一到
    第一种形态，宽松只是为了兼容手写请求与测试。
    """
    raw_args = params.get("args")
    raw_kwargs = params.get("kwargs")
    if raw_args is None and raw_kwargs is None:
        return [], dict(params)
    args = [] if raw_args is None else list(raw_args)
    kwargs = {} if raw_kwargs is None else dict(raw_kwargs)
    extra = {
        key: value for key, value in params.items()
        if key not in ("args", "kwargs")
    }
    kwargs.update(extra)
    return args, kwargs


def _params(raw: Any) -> dict[str, Any]:
    """``req["params"]`` → 参数字典；缺省是 ``{}``，非对象直接报错。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise BadRequest(f"'params' must be an object, got {type(raw).__name__}")
    return dict(raw)


# ---------------------------------------------------------------------------
# 服务本体
# ---------------------------------------------------------------------------

class CliService:
    """IPC 请求处理本体，容器单例友好（``manager`` / 注册表都可以晚到）。

    生命周期是两段：

    * :meth:`mount` —— 装配业务命令注册表（``_boot`` 跑完、服务都在容器里时
      才能调；由 ``plugins.cli`` 在 loop 阶段触发）；
    * :meth:`start` / :meth:`shutdown` —— 把 ``self`` 挂成 / 摘掉端点 handler。
      只登记不 start 的端点并非半成品：它照常回 ``ping``，非 ping 请求由 IPC
      层回 ``no_handler``。
    """

    def __init__(
            self,
            manager: IpcManager | None = None,
            *,
            methods: Mapping[str, Handler] | None = None,
            registry: CommandRegistry | None = None,
            log: Any = None,
    ) -> None:
        self._manager = manager
        self._registry = registry
        self._methods: dict[str, Handler] = (
            dict(methods) if methods is not None
            else {"help": self._help, "version": _version}
        )
        #: 注册表命令的分派器：参数绑定 + ``groups`` / ``acl`` 判定 + 服务层
        #: 异常翻译（``translate_service_error``）都在这一层，本类不重复实现。
        self._dispatcher = (
            None if registry is None else Dispatcher(
                registry, exception_translator=translate_service_error,
            )
        )
        self._log = logger if log is None else log
        self._lock = threading.Lock()
        self._started = False

    # ---- 装配 ----

    def mount(self, container: Container) -> CommandRegistry:
        """装配业务命令注册表并接上分派器（幂等：重复调用重新装配）。

        必须在 ``_boot`` 之后调用：``cli.commands`` 的域模块在 ``setup`` 顶部
        ``container.require`` 各自的服务，容器里没有工厂就整域跳过（见
        :func:`_build_registry`）。``help`` 读的是**当前**注册表，所以晚装配
        也能立刻列出来。
        """
        registry = _build_registry(container)
        self._registry = registry
        self._dispatcher = Dispatcher(
            registry, exception_translator=translate_service_error,
        )
        self._log.info(
            "command registry mounted: %d commands",
            len(registry.names(include_hidden=True, subject=_ADMIN)),
        )
        return registry

    # ---- 生命周期 ----

    def start(self) -> None:
        """把 ``self`` 挂成端点管理器的 handler。幂等。"""
        with self._lock:
            if self._started:
                return
            self._require_manager().set_handler(self)
            self._started = True
            self._log.info(
                "IPC request handler mounted: methods=%s",
                ", ".join(self.methods),
            )

    def shutdown(self) -> None:
        """摘掉 handler。幂等，可挂在 ``on_exit``。"""
        with self._lock:
            if not self._started:
                return
            self._require_manager().clear_handler()
            self._started = False
            self._log.info("IPC request handler unmounted.")

    @property
    def started(self) -> bool:
        return self._started

    @property
    def methods(self) -> tuple[str, ...]:
        return tuple(sorted(self._methods))

    def _help(self, params: dict[str, Any]) -> dict[str, Any]:
        """``help``：方法表 ∪ **当前**注册表（注册表可能晚于本对象就位）。"""
        return help_payload(self._methods, self._registry)

    # ---- 方法表扩展 ----

    def add_methods(self, methods: Mapping[str, Handler]) -> None:
        """并入若干方法（装配期登记；同名覆盖，后登记者赢）。"""
        self._methods.update(methods)

    @property
    def registry(self) -> CommandRegistry | None:
        """业务命令注册表（没有业务 service 时为 ``None``）。"""
        return self._registry

    # ---- handler 入口 ----

    def __call__(self, req: dict[str, Any], emit: Any = None) -> Any:
        """IPC 层的 handler：异常在这里翻译，别让它们裸奔到连接线程。

        ``emit`` 是端点服务给的**进度出口**（``emit(payload)`` → 一帧中间帧），
        只在客户端要求了 ``stream`` 时才不为 ``None``（见
        ``infrastructure/ipc/_service``）。它被装进 :mod:`albuswall.cli.progress`
        的上下文，命令 / 服务层从那里取 —— handler 签名因此一个都没变。
        """
        # 别把整个 ``req`` 打成一行 ``%r``（params 里可能有长文本 / 令牌）：
        # 只报方法 + 参数键名，够定位「哪条命令」。
        params = req.get("params") if isinstance(req, dict) else None
        self._log.debug(
            "IPC request: method=%s params_keys=%s",
            req.get("method") if isinstance(req, dict) else "-",
            sorted(params) if isinstance(params, dict) else type(params).__name__,
        )
        try:
            with progress.use(progress.Reporter(emit)):
                return self._dispatch(req)
        except IpcRemoteError:
            raise
        except AppError as e:
            # code 由异常类声明；exit_code 一并带过去，客户端据此定自己的退出码。
            raise IpcRemoteError(
                str(e),
                code=e.code,
                exit_code=getattr(e, "exit_code", None),
            ) from e
        except Exception as e:  # noqa: BLE001  一条请求不该掀掉服务
            # 回溯里没有方法名 —— 而「哪条命令把服务打崩了」正是这里最该答的问题。
            self._log.exception(
                "cli service crashed: method=%s params_keys=%s",
                req.get("method") if isinstance(req, dict) else "-",
                sorted(req.get("params") or {}) if isinstance(req, dict) else "-",
            )
            raise IpcRemoteError(
                f"{type(e).__name__}: {e}", code="internal_error",
            ) from e

    def _dispatch(self, req: Any) -> Any:
        if not isinstance(req, dict):
            raise BadRequest("request must be a dict")
        method = req.get("method")
        if not isinstance(method, str) or not method:
            raise BadRequest("missing or invalid 'method'")
        params = _params(req.get("params"))

        handler = self._methods.get(method)
        if handler is not None:
            return handler(params)

        if self._dispatcher is None:
            raise UnknownCommand(method)
        args, kwargs = _split_params(params)
        try:
            return self._dispatcher.dispatch(method, args, kwargs)
        except command_errors.UnknownCommand as e:
            # 对外只有**一个**「没有这个方法」的协议码（``unknown_command``）：
            # 注册表那棵树的 ``command_unknown_command`` 是内部细节，别漏给客户端。
            # 名字用解析后的路径（``config nope`` → ``config.nope``），这样报错
            # 指的是用户真正敲错的那一段。
            raise UnknownCommand(getattr(e, "path", None) or method) from e

    def _require_manager(self) -> IpcManager:
        if self._manager is None:
            raise IpcError(
                "cli service has no ipc manager; "
                "build it from the container (see cli.bootstrap.registry_cli)"
            )
        return self._manager


def build_service(container: Container) -> CliService:
    """容器工厂：把 ``ipc`` 端点与业务命令注册表交给服务。

    管理器是可选的（``container.get``）：没有它服务构造成功、``start()`` 报错。
    这里**不装配命令注册表**——那要等 ``_boot`` 把服务都登记完，由
    :meth:`CliService.mount` 在 loop 阶段做（插件 ``start()`` 触发）。所以工厂
    可以在任何阶段被 ``require``：拿到的是一个还没挂命令的空壳。
    """
    manager = container.get("ipc")
    return CliService(manager if isinstance(manager, IpcManager) else None)


def _build_registry(container: Container) -> CommandRegistry:
    """装配业务命令注册表：**逐域**容错，缺依赖的域整体跳过。

    每个域模块都在 ``setup`` 顶部用 ``container.require`` 解析依赖（约定见
    ``cli.commands._protocol``），所以缺 key 时**一条命令都还没登记**——跳过
    这个域是干净的，不会留下一半注册的残局。已有的域照常上线：

    * 最小装配（只有 ``configue``）→ 只挂 ``config`` 域；
    * 单测里手搓容器 → 挂得上哪个算哪个；
    * 真实例 → 十一个域全在。

    缺的 key 逐个进 warning，所以「配置写错导致某个域消失」仍然一眼可见。
    """
    registry = CommandRegistry()
    missing: list[str] = []
    for module in modules.MODULES:
        try:
            module.setup(registry, container)
        except KeyError as e:            # MissingDependencyError 是 KeyError 子类
            missing.append(f"{module.__name__.rsplit('.', 1)[-1]}({e})")
    registry.freeze()
    if missing:
        logger.warning(
            "command domains skipped (missing container keys): %s",
            ", ".join(missing),
        )
    return registry
