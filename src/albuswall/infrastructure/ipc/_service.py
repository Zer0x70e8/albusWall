#
"""端点服务：单实例锁 + 连接处理 + ping 快速路径 + 多段回传。

平台差异只在两处，且都来自 ``platform`` 层：

* 端点建在哪（套接字文件 vs 命名管道）—— ``platform.endpoints``；
* 套接字文件要不要 ``chmod`` / ``unlink`` —— :class:`Endpoint.is_filesystem`
  配上 ``platform.secure``（Windows 管道没有文件系统对象，硬做只会在
  ``Listener`` 失败时把异常混成「已有实例」）。

多段回传（streaming）
=====================
一条请求可以回**多帧**：先来零到多帧中间帧，最后一帧才是终帧::

    {"ok": true, "partial": true, "progress": {"label": …, "current": 3, "total": 10}}
    …
    {"ok": true, "result": …}                 # 或 {"ok": false, "code": …, "error": …}

为什么不在协议版本上分叉：中间帧是新客户端**主动要**才发的（请求里
``"stream": true``）。老客户端不设这个键 → 这里一帧中间帧都不发，行为与以前
一模一样；新客户端对老服务端也只收得到终帧（循环只转一圈）。两种组合都不会
读错帧，所以 ``PROTOCOL_VERSION`` 不动。

handler 的两种形态（:meth:`EndpointService._call_handler` 按签名分辨）::

    handler(req)            → 只回终帧（绝大多数命令）
    handler(req, emit)      → 可以边跑边 ``emit(payload)``（长命令 / 带进度的）
"""
from __future__ import annotations

import errno
import inspect
import os
import threading
import time
from multiprocessing.connection import Listener

from albuswall.infrastructure.platform import endpoints as platform_endpoints
from albuswall.infrastructure.platform import secure
from albuswall.infrastructure.platform.endpoints import (
    Endpoint,
    classify_endpoint,
)
from albuswall.log import getLogger

from ._constants import PROTOCOL_VERSION
from ._endpoints import get_authkey, get_endpoint
from ._errors import InstanceAlreadyRunning, IpcError
from ._probe import probe_instance
from ._protocol import recv, safe_send, send

logger = getLogger(__package__)


def _discard_progress(payload=None) -> None:
    """进度出口的"没人要"形态：收下就扔（不写连接，连日志都不写）。"""
    return None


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
        logger.info("IPC service stopped: endpoint=%s", self.endpoint)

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

    # ---- 对端身份（日志用） ----

    @staticmethod
    def _peer_of(conn: object) -> str:
        """对端是谁 —— 只为一件事：让「哪条连接发来的请求」在日志里对得上。

        Unix socket / 命名管道的 ``getpeername()`` 可能返回空串或直接抛
        （``OSError`` / ``AttributeError``），拿不到就报 ``"-"``：日志里少一个字段
        远好过因为打日志把请求弄挂。
        """
        try:
            peer = conn.getpeername()          # type: ignore[attr-defined]
        except Exception:
            return "-"
        if not peer:
            return "-"
        return str(peer)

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
            logger.trace("IPC connection accepted: peer=%s", self._peer_of(conn))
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

            # 每帧一条：**哪个方法**、参数有哪些键（值可能含 token，只打键名）。
            # 以前这条是 TRACE + ``list(req.keys())`` —— 永远是那三个协议键，
            # 等于什么都没记，而它又是唯一的 per-request 记录。
            params = req.get("params")
            logger.debug(
                "IPC request: method=%s params_keys=%s peer=%s",
                req.get("method"),
                sorted(params.keys()) if isinstance(params, dict) else type(params).__name__,
                self._peer_of(conn),
            )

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
                result = self._call_handler(handler, req, conn)
                self._send_result(conn, result)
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
                # 服务端这条 traceback 与客户端那句 ``remote error [internal_error]``
                # 是对同一件事的两头：带上 method 才拼得起来。
                logger.exception(
                    "IPC handler failed: method=%s peer=%s error=%s: %s",
                    req.get("method"), self._peer_of(conn),
                    type(e).__name__, e,
                )
                safe_send(conn, {"ok": False, "code": "internal_error",
                                 "error": str(e)})

    def _call_handler(self, handler, req, conn):
        """调 handler：两参（``handler(req, emit)``）就带上进度出口，否则照旧。

        出口**总是**给（两参 handler 一律拿得到）：没有订阅者时是个丢弃器，所以
        带进度的命令不用为"对面是老客户端"写分支 —— 老客户端不设 ``stream``，
        服务端因此一帧中间帧都不会多发（它那侧的接收循环只认终帧）。
        """
        emit = self._progress_emitter(req, conn)
        try:
            params = inspect.signature(handler).parameters
        except (TypeError, ValueError):     # 内建 / C 实现：按老的一参形态调
            return handler(req)
        if len(params) < 2:
            return handler(req)
        return handler(req, emit)

    def _progress_emitter(self, req: dict, conn):
        """进度出口：``emit(payload)`` → 一帧 ``{"ok": true, "partial": true, ...}``。

        请求没要进度（缺 ``stream``）时返回 :func:`_discard_progress`：**丢弃**，
        一帧都不发（老客户端只认终帧，多发一帧就把它读崩了）。

        发帧失败**不抛**（``safe_send``）：进度丢一帧不该让业务命令失败 —— 终帧
        仍在 ``_send_result`` 里，客户端那边该怎么收结果还怎么收。
        """
        if not req.get("stream"):
            return _discard_progress

        def emit(payload) -> None:
            safe_send(conn, {
                "ok": True,
                "partial": True,
                "progress": dict(payload or {}),
            })

        return emit

    @staticmethod
    def _send_result(conn, result) -> None:
        """回一帧 ``ok`` 结果；**编不出帧也要给客户端一个交代**。

        结果编不成 JSON（不可序列化的对象）或超过 :data:`MAX_FRAME` 时，
        原先的连接是"被对端关闭"：客户端只看到 ``IpcUnavailable``，
        在 CLI 那张映射表里等于"实例不存在"。这里改成回一帧 ``internal_error``，
        让真实的失败原因（编不出来 / 太大）原样走到用户面前，
        并把 ERROR 日志落在实例侧（``safe_send`` 也会警告）。
        """
        try:
            send(conn, {"ok": True, "result": result})
        except IpcError as e:
            logger.warning("IPC result not sendable: %s", e)
            safe_send(conn, {"ok": False, "code": "internal_error",
                             "error": f"response not sendable: {e}"})
