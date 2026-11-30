#
"""IPC 请求处理：``method`` → handler 的分派点（服务端一侧）。

IPC 层（:class:`albuswall.infrastructure.ipc.EndpointService`）已经自己回掉
``ping``（端点健康检查不依赖任何业务层），本模块只负责**有名字的方法**：

    req = {"v": <protocol>, "method": "config.list", "params": {"args": [...], "kwargs": {...}}}

handler 的形状由 IPC 层定死：``fn(req: dict) -> Any``（这里挂的是
:class:`CliService` 实例），返回值作为 ``result`` 原样回给客户端；抛
:class:`~albuswall.core.AppError` 时由本模块翻译成
:class:`~albuswall.infrastructure.ipc.IpcRemoteError`（``code`` / ``exit_code``
一起带过去），IPC 层只负责序列化成 ``{"ok": false, "code": ..., ...}``。

方法表由 :func:`build_methods` 组出来，两块：

=================================  ============================================
本模块内建                          ``help`` / ``version``
``cli._config``                     ``config.list`` / ``get`` / ``set`` /
                                    ``reset`` / ``status`` / ``flush`` / ``files``
=================================  ============================================

``config.*`` 只有在容器里有 ``configue`` 门面时才挂上（:func:`build_service`
从 ``container.get("configue")`` 取）；没有门面时它们就是 ``unknown_command``，
而不是启动期报错——测试 / 最小装配里只跑 ping 也应当是合法的。

异常分两棵：服务端用 :class:`~.errors.CliCommandError`（``bad_request`` /
``unknown_command``），配置类命令自己抛 ``service.config_settings`` 的
``AppError`` 派生，本模块**原样转发**它的 code / exit_code，不另建映射表。
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from typing import Any, Final

import albuswall
from albuswall.core import AppError, Container
from albuswall.infrastructure.ipc import (
    PROTOCOL_VERSION,
    IpcError,
    IpcManager,
    IpcRemoteError,
)
from albuswall.log import getLogger
from albuswall.service.config_settings import ConfigSettingsService

from ._config import config_methods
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


def _help_for(methods: Mapping[str, Handler]) -> Handler:
    """``help``：有哪些方法（表在组完之后才读，所以能看到全部）。"""

    def help_(params: dict[str, Any]) -> dict[str, Any]:
        return {
            "methods": sorted(methods),
            "protocol_version": PROTOCOL_VERSION,
            "pid": os.getpid(),
        }

    return help_


def build_methods(
        settings: ConfigSettingsService | None = None,
) -> dict[str, Handler]:
    """服务端的方法表：内建的 ``help`` / ``version`` + （有门面时）``config.*``。"""
    methods: dict[str, Handler] = {}
    methods["help"] = _help_for(methods)      # 闭包持有同一个 dict，后填也能看到
    methods["version"] = _version
    if settings is not None:
        methods.update(config_methods(settings))
    return methods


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
    """IPC 请求处理本体，容器单例友好（``manager`` 可以晚到）。

    生命周期是两端：:meth:`start` 把自己挂成端点管理器的 handler，
    :meth:`shutdown` 摘掉。只登记不 start 的端点并非半成品——它照常回
    ``ping``，非 ping 请求由 IPC 层回 ``no_handler``。
    """

    def __init__(
            self,
            manager: IpcManager | None = None,
            *,
            methods: Mapping[str, Handler] | None = None,
            settings: ConfigSettingsService | None = None,
            log: Any = None,
    ) -> None:
        self._manager = manager
        self._methods: dict[str, Handler] = dict(
            build_methods(settings) if methods is None else methods
        )
        self._log = logger if log is None else log
        self._lock = threading.Lock()
        self._started = False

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

    # ---- handler 入口 ----

    def __call__(self, req: dict[str, Any]) -> Any:
        """IPC 层的 handler：异常在这里翻译，别让它们裸奔到连接线程。"""
        self._log.debug("IPC request: %r", req)
        try:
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
            self._log.exception("cli service crashed")
            raise IpcRemoteError(
                f"{type(e).__name__}: {e}", code="internal_error",
            ) from e

    def _dispatch(self, req: Any) -> Any:
        if not isinstance(req, dict):
            raise BadRequest("request must be a dict")
        method = req.get("method")
        if not isinstance(method, str) or not method:
            raise BadRequest("missing or invalid 'method'")
        handler = self._methods.get(method)
        if handler is None:
            raise UnknownCommand(method)
        return handler(_params(req.get("params")))

    def _require_manager(self) -> IpcManager:
        if self._manager is None:
            raise IpcError(
                "cli service has no ipc manager; "
                "build it from the container (see cli.bootstrap.registry_cli)"
            )
        return self._manager


def build_service(container: Container) -> CliService:
    """容器工厂：把 ``ipc`` 端点与 ``configue`` 门面交给服务。

    两者都是可选的（``container.get``）：没有管理器就造不出可挂的服务（构造
    成功、``start()`` 报错）；没有门面则只有 ``help`` / ``version``——``config.*``
    不会登记，请求会得到 ``unknown_command``。
    """
    manager = container.get("ipc")
    configue = container.get("configue")
    settings = (
        None if configue is None else ConfigSettingsService(configue)
    )
    return CliService(
        manager if isinstance(manager, IpcManager) else None,
        settings=settings,
    )
