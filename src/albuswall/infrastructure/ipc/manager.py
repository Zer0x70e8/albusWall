#
"""ipc/manager.py —— IPC 容器包装层 + 自注册钩子。"""
from __future__ import annotations

import threading
from typing import Final

from albuswall.__about__ import __config_file_name__
from albuswall.configue import (
    MISSING,
    DefaultNamespace,
    Namespace,
    configclass,
    get_value,
)
from albuswall.core import Application, Container
from albuswall.log import getLogger

from ._client import IpcClient
from ._errors import InstanceAlreadyRunning
from ._probe import probe_instance
from ._service import EndpointService

logger = getLogger(__package__)

# ---------------------------------------------------------------------------
# ``[ipc]``：端点开关（声明在这里，使用方只读值）
# ---------------------------------------------------------------------------

#: 配置段名：``[ipc]``。
IPC_SECTION: Final[str] = "ipc"

#: 开关字段名：``enabled``。
IPC_ENABLED_KEY: Final[str] = "enabled"

#: 声明绑定的配置文件：``albuswall.__about__`` 定死的主配置文件。
_IPC_FILE: Final[str] = __config_file_name__


# noinspection bad-assignment
@configclass(_IPC_FILE, (IPC_SECTION,), namespace=DefaultNamespace)
class IpcConf:
    """``[ipc]`` 段的声明视图。

    ``enabled``：是否启用本地 IPC 端点（单实例锁 + CLI 传输）。``false`` 时
    启动不再 bind 端点——没有套接字 / 管道，也不去唤醒已有实例。
    """

    enabled: bool = True


def ipc_enabled(namespace: Namespace | None = None) -> bool:
    """``[ipc] enabled``：IPC 端点是否启用。

    未声明（``configclass`` 没跑过）或没有值（配置文件没读、没有默认值）一律
    按**启用**处理：默认行为不变，禁用必须由用户显式写出。
    """
    ns = DefaultNamespace if namespace is None else namespace
    value = get_value(ns, _IPC_FILE, (IPC_SECTION, IPC_ENABLED_KEY))
    return True if value is MISSING else bool(value)


class IpcManager:
    """IPC 端点生命周期对象（容器单例）。"""

    def __init__(self, endpoint: str | None = None,
                 authkey: bytes | None = None,
                 meta: dict | None = None,
                 slow_call_seconds: float = 0.2):
        self._svc = EndpointService(endpoint=endpoint,
                                    authkey=authkey,
                                    meta=meta)
        self._lock = threading.Lock()
        self._started = False
        self._slow_call_seconds = slow_call_seconds

    # ---- 生命周期 ----

    def start(self) -> None:
        """bind + start。已有实例存活时抛 InstanceAlreadyRunning。幂等。"""
        with self._lock:
            if self._started:
                return
            self._svc.bind()
            self._svc.start()
            self._started = True

    def stop(self) -> None:
        """释放端点。幂等，可安全挂在 on_exit。"""
        with self._lock:
            if not self._started:
                return
            self._svc.stop()
            self._started = False

    # noinspection broad-exception
    def wake_up_or_quit(self, exit_code: int = 0) -> None:
        """已有实例存活时的统一处理：尝试唤醒，然后抛 SystemExit。"""
        try:
            c = self._svc_client(0.5)
            c.slow_call_seconds = float("inf")  # 唤醒不是用户请求，不报慢
            with c:
                c.ping()
            logger.info("Woke up existing IPC instance.")
        except Exception as exc:
            # 唤醒失败也不影响退出，但**不能安静**：用户敲了一条命令、结果什么都没
            # 发生（新实例退出、老实例没收到），这一句是唯一的线索 —— 所以是
            # WARNING 且带原因。
            logger.warning(
                "wake-up existing instance failed: endpoint=%s error=%s: %s",
                self.endpoint, type(exc).__name__, exc,
            )
        raise SystemExit(exit_code)

    # ---- 业务挂接 ----

    def set_handler(self, fn) -> None:
        self._svc.set_handler(fn)

    def clear_handler(self) -> None:
        self._svc.clear_handler()

    @property
    def handler_enabled(self) -> bool:
        return self._svc.handler_enabled

    # ---- 便捷方法 ----

    def probe(self, timeout: float = 1.5) -> dict | None:
        return probe_instance(self._svc.endpoint, self._svc.authkey, timeout)

    def _svc_client(self, timeout: float) -> IpcClient:
        c = IpcClient(self._svc.endpoint, self._svc.authkey, timeout)
        c.slow_call_seconds = self._slow_call_seconds
        return c

    def meta_snapshot(self) -> dict:
        return self._svc.meta_snapshot()

    @property
    def endpoint(self) -> str:
        return self._svc.endpoint

    @property
    def authkey(self) -> bytes:
        return self._svc.authkey


def register_ipc(container: Container,
                 *,
                 endpoint: str | None = None,
                 authkey: bytes | None = None,
                 meta: dict | None = None,
                 slow_call_seconds: float = 0.2,
                 namespace: Namespace | None = None,
                 enabled: bool | None = None) -> IpcManager:
    """创建 IpcManager 并挂到容器 + Application 生命周期钩子。

    register 阶段：只装配，不启动。
    启动时机：Application.on_boot（`_boot()` 完成、exec 之前）。
    停止时机：Application.on_exit。

    ``endpoint`` / ``authkey`` 缺省时走平台运行时目录
    （:func:`albuswall.infrastructure.ipc.get_endpoint` 与
    :func:`~albuswall.infrastructure.ipc.get_authkey`）；测试传临时值即可，
    不必碰用户真实的运行时目录。

    ``enabled`` 是 ``[ipc] enabled`` 的显式覆盖；``None`` → 读 ``namespace``
    （默认库）里的声明项。为 ``False`` 时 ``on_init`` 不 bind 端点，管理器照旧
    进容器、``on_exit`` 照旧是空操作。
    """
    # NOTE 急切创建貌似没问题，毕竟单实例检查需要这个
    manager = IpcManager(endpoint=endpoint, authkey=authkey, meta=meta,
                         slow_call_seconds=slow_call_seconds)
    container.register("ipc", manager, returns=IpcManager)
    # alias
    container.register(
        "ipc_service",
        lambda: container.require("ipc"),
        returns=IpcManager
    )

    ipc_on = ipc_enabled(namespace) if enabled is None else enabled

    # @Application.on_init
    def _setup() -> None:
        if not ipc_on:
            logger.info(
                "ipc disabled by config ([ipc] enabled = false); "
                "the endpoint is not bound."
            )
            return
        try:
            manager.start()
        except InstanceAlreadyRunning:
            logger.info(
                "Another instance owns the endpoint (%s); exiting.",
                manager.endpoint,
            )
            manager.wake_up_or_quit(0)  # 抛 SystemExit

    Application.on_init(_setup)
    Application.on_exit(manager.stop)
    return manager
