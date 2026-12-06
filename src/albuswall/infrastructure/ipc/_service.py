#
"""端点服务：单实例锁 + 连接处理 + ping 快速路径。

平台差异只在两处，且都来自 ``platform`` 层：

* 端点建在哪（套接字文件 vs 命名管道）—— ``platform.endpoints``；
* 套接字文件要不要 ``chmod`` / ``unlink`` —— :class:`Endpoint.is_filesystem`
  配上 ``platform.secure``（Windows 管道没有文件系统对象，硬做只会在
  ``Listener`` 失败时把异常混成「已有实例」）。
"""
from __future__ import annotations

import errno
import os
import time
import threading
from multiprocessing.connection import Listener

from albuswall.infrastructure.platform import endpoints as platform_endpoints
from albuswall.infrastructure.platform import secure
from albuswall.infrastructure.platform.endpoints import (
    Endpoint,
    classify_endpoint,
)

from ._constants import PROTOCOL_VERSION
from ._endpoints import get_authkey, get_endpoint
from ._errors import IpcError, InstanceAlreadyRunning
from ._protocol import recv, safe_send
from ._probe import probe_instance

from albuswall.log import getLogger

logger = getLogger(__package__)


# noinspection broad-exception
class EndpointService:
    """端点服务：bind 成功即单实例锁。

    ping 由本类直接响应，不依赖 handler。
    非 ping 请求原样交给 handler；未设置 handler 时返回 no_handler。
    """

    def __init__(self, endpoint: str | Endpoint | None = None,
                 authkey: bytes | None = None,
                 meta: dict | None = None):
        self._endpoint = classify_endpoint(
            get_endpoint() if endpoint is None else endpoint
        )
        self.authkey = authkey or get_authkey(create=True)
        if not self.authkey:
            raise IpcError("authkey unavailable")
        self._meta = dict(meta or {})
        self._started_at = time.time()
        self._listener: Listener | None = None
        self._running = False
        self._accept_thread: threading.Thread | None = None
        self._handler = None
        self._handler_lock = threading.Lock()

    # ---- 端点 ----

    @property
    def endpoint(self) -> str:
        """端点地址（套接字路径 / 命名管道名）。"""
        return self._endpoint.address

    @property
    def endpoint_kind(self):
        """端点类型（``socket`` / ``pipe``）。"""
        return self._endpoint.kind

    @property
    def is_filesystem_endpoint(self) -> bool:
        """端点是否落在文件系统上（决定要不要 chmod / unlink）。"""
        return self._endpoint.is_filesystem

    # ---- 生命周期 ----

    def bind(self) -> None:
        """绑定端点。失败抛 InstanceAlreadyRunning 或 IpcError。"""
        if self._endpoint.is_filesystem:
            # 套接字的父目录必须先存在。只有父目录**就是本应用的运行时目录**时
            # 才顺便把权限收到 0700（别人进不来，也就没法抢先放一个自己的
            # authkey / 同名套接字）；调用方显式指定别的路径（``/tmp/x.sock``、
            # 测试用临时目录）时只建目录，绝不 chmod 人家的父目录。
            parent = self._endpoint.path.parent
            secure.ensure_private_dir(
                parent,
                chmod_existing=parent == platform_endpoints.runtime_dir(),
            )
        try:
            self._listener = Listener(self._endpoint.address, authkey=self.authkey)
            logger.info("IPC endpoint bound: %s", self.endpoint)
        except OSError as e:
            if not self._endpoint.is_filesystem:
                # 命名管道：bind 失败只能是「别人占着」，没有僵尸残留可清
                raise InstanceAlreadyRunning(self.endpoint) from e
            if e.errno != errno.EADDRINUSE:
                # 只读文件系统 / 没权限 / 目录不存在…… 都不是「已有实例」，
                # 报成 InstanceAlreadyRunning 只会让用户去杀一个不存在的进程
                raise IpcError(
                    f"cannot bind IPC endpoint {self.endpoint}: {e}"
                ) from e
            self._listener = self._bind_after_zombie_cleanup(e)

        if self._endpoint.is_filesystem:
            secure.chmod_private(self.endpoint, mode=secure.PRIVATE_FILE_MODE)

    def _bind_after_zombie_cleanup(self, original: OSError) -> Listener:
        if probe_instance(self.endpoint, self.authkey, timeout=0.5):
            logger.info("IPC endpoint %s held by live instance.", self.endpoint)
            raise InstanceAlreadyRunning(self.endpoint) from original
        time.sleep(0.2)
        if probe_instance(self.endpoint, self.authkey, timeout=0.5):
            logger.info("IPC endpoint %s held by live instance (race).", self.endpoint)
            raise InstanceAlreadyRunning(self.endpoint) from original
        logger.warning("cleaning up stale socket: %s", self.endpoint)
        try:
            secure.remove_file(self.endpoint)
        except OSError as e:
            raise IpcError(
                f"cannot remove stale IPC endpoint {self.endpoint}: {e}"
            ) from e
        try:
            listener = Listener(self._endpoint.address, authkey=self.authkey)
            logger.info("IPC endpoint re-bound after cleanup: %s", self.endpoint)
            return listener
        except OSError as e:
            raise InstanceAlreadyRunning(self.endpoint) from e

    def start(self) -> None:
        """bind 之后调用，启动 accept 线程。ping 即刻可用。"""
        if self._listener is None:
            raise IpcError("must bind() before start()")
        self._running = True
        self._accept_thread = threading.Thread(
            target=self._accept_loop, name="ipc-accept", daemon=True,
        )
        # noinspection unresolved-references
        self._accept_thread.start()
        logger.info("IPC service started (accept thread up).")

    def stop(self) -> None:
        self._running = False
        if self._listener is not None:
            try:
                self._listener.close()
            except Exception:
                pass
            self._listener = None
        if self._endpoint.is_filesystem:
            secure.remove_file(self.endpoint)
        logger.info("IPC service stopped.")

    # ---- 业务挂接点 ----

    def set_handler(self, fn) -> None:
        """fn(req: dict) -> Any。

        req 已过协议版本校验，未做任何业务语义解析——method/params 的
        含义完全由业务层决定。ping 由 IPC 层直接响应，不进 handler。
        未设置 handler 时，非 ping 请求返回 no_handler。
        调用方负责线程语义（本类在连接处理线程里调用它）。
        """
        with self._handler_lock:
            self._handler = fn

    def clear_handler(self) -> None:
        with self._handler_lock:
            self._handler = None

    @property
    def handler_enabled(self) -> bool:
        return self._handler is not None

    # ---- 元信息 ----

    def meta_snapshot(self) -> dict:
        return {
            "pid": os.getpid(),
            "endpoint": self.endpoint,
            "endpoint_kind": str(self.endpoint_kind),
            "started_at": self._started_at,
            "uptime": time.time() - self._started_at,
            "protocol_version": PROTOCOL_VERSION,
            "handler_enabled": self.handler_enabled,
            **self._meta,
        }

    # ---- 内部 ----

    def _accept_loop(self) -> None:
        while self._running:
            try:
                # noinspection unresolved-references
                conn = self._listener.accept()
            except (OSError, EOFError):
                if not self._running:
                    break
                continue
            logger.trace("IPC connection accepted.")
            threading.Thread(
                target=self._handle, args=(conn,),
                name="ipc-conn", daemon=True,
            ).start()

    def _handle(self, conn) -> None:
        with conn:
            try:
                req = recv(conn)
            except Exception as e:
                logger.debug("bad frame: %s", e, exc_info=True)
                return

            if req.get("v") != PROTOCOL_VERSION:
                safe_send(conn, {"ok": False, "code": "bad_version",
                                 "error": f"unsupported: {req.get('v')}"})
                return

            logger.trace("IPC request: keys=%r", list(req.keys()))

            # —— ping 快速路径：IPC 自身健康检查，不经 handler ——
            if req.get("method") == "ping":
                safe_send(conn, {"ok": True, "result": self.meta_snapshot()})
                return

            handler = self._handler
            if handler is None:
                safe_send(conn, {"ok": False, "code": "no_handler",
                                 "error": "no handler installed"})
                return

            try:
                # noinspection calling-non-callable
                result = handler(req)
                safe_send(conn, {"ok": True, "result": result})
            except IpcError as e:
                payload = {
                    "ok": False,
                    "code": getattr(e, "code", "error"),
                    "error": str(e),
                }
                # 「建议退出码」由抛出方直接写在异常属性上：业务侧
                # ``cli._service.CliService`` 构造 ``IpcRemoteError(..., exit_code=)``
                # 时带入（值来自 ``AppError.exit_code``，业务命令那棵是
                # ``DispatchError.exit_code``）。纯 IPC 层错误
                # 没有该值 → None，字段不出现，客户端用自己的默认值。
                exit_code = getattr(e, "exit_code", None)
                if exit_code is not None:
                    payload["exit_code"] = int(exit_code)
                safe_send(conn, payload)
            except Exception as e:
                logger.exception("handler failed")
                safe_send(conn, {"ok": False, "code": "internal_error",
                                 "error": str(e)})
