#
"""IPC 客户端。"""

from __future__ import annotations

import time
from multiprocessing.connection import Client
from multiprocessing.context import AuthenticationError
from typing import Any, Callable

from albuswall.log import getLogger

from ._constants import PROTOCOL_VERSION
from ._endpoints import get_authkey, get_endpoint
from ._errors import (
    IpcError,
    IpcProtocolError,
    IpcRemoteError,
    IpcTimeout,
    IpcUnavailable,
)
from ._protocol import recv, send

_CONNECT_ERRORS = (
    FileNotFoundError,
    ConnectionRefusedError,
    ConnectionResetError,
    BrokenPipeError,
    OSError,
    EOFError,
    AuthenticationError,
)

# 慢请求升 logging.WARNING 阈值；默认 200ms
_SLOW_CALL_SECONDS = 0.2

#: 中间帧（多段回传）的回调：``cb(payload: dict) -> None``，payload 是
#: ``{"label": str, "current": int, "total": int | None, "message": str}`` 这种
#: 形状，但不强制——它原样来自服务端，客户端只负责展示。
ProgressCallback = Callable[[dict], Any]

_logger = getLogger(__package__)


class IpcClient:
    slow_call_seconds: float = _SLOW_CALL_SECONDS

    def __init__(self, endpoint: str | None = None,
                 authkey: bytes | None = None,
                 timeout: float = 5.0):
        self.endpoint = endpoint or get_endpoint()
        self.authkey = authkey or get_authkey(create=False)
        self.timeout = timeout
        self._conn = None

    def connect(self) -> "IpcClient":
        if self.authkey is None:
            raise IpcUnavailable("authkey not found")
        try:
            self._conn = Client(self.endpoint, authkey=self.authkey)
        except _CONNECT_ERRORS as e:
            raise IpcUnavailable(str(e)) from e
        return self

    def call(self, method: str, params: dict | None = None,
             timeout: float | None = None,
             on_progress: "ProgressCallback | None" = None):
        """便利方法：构造 {"method": ..., "params": ...} 后走 call_raw。

        method/params 只是客户端侧的常见请求形状，服务端若使用其它形状，
        请改用 call_raw 自行构造 request dict。
        """
        return self.call_raw({"method": method, "params": params or {}},
                             timeout=timeout, on_progress=on_progress)

    def call_raw(self, req: dict, timeout: float | None = None,
                 on_progress: "ProgressCallback | None" = None):
        """发送原始 request dict；除 v 外的字段由业务层解释。

        ``on_progress`` 收到的是**多段回传**里的中间帧（见 :meth:`_do_call`）：
        长命令可以边跑边报进度，回调每帧调一次，最终结果仍由本方法的返回值给出。
        """
        start = time.perf_counter()
        ok = False
        partial = 0
        try:
            result, partial = self._do_call(req, timeout, on_progress)
            ok = True
            return result
        finally:
            elapsed = time.perf_counter() - start
            # 有中间帧 = 服务端一直在说话（进度是用户可见的），不算"慢得可疑"。
            if ok and not partial and elapsed >= self.slow_call_seconds:
                # 「慢」必须能落到**哪个方法**上：只报耗时与协议键名，等于没报
                # （``req_keys`` 永远是那三个字段）。params 只打键名，值里可能有 token。
                params = req.get("params")
                _logger.warning(
                    "Slow IPC call: method=%s elapsed=%.3fs timeout=%s "
                    "params_keys=%s endpoint=%s",
                    req.get("method"), elapsed, timeout,
                    sorted(params.keys()) if isinstance(params, dict) else "-",
                    self.endpoint,
                )

    def _do_call(self, req: dict, timeout: float | None = None,
                 on_progress: "ProgressCallback | None" = None):
        """一次请求的完整往返：发一帧请求，收**若干**帧（返回 ``(result, 中间帧数)``）。

        帧流语义（多段回传，见 ``_service.EndpointService._handle``）：

        * 先到的是零到多帧 ``{"ok": true, "partial": true, "progress": {...}}``
          —— 中间进度，**交回调后继续等**；
        * 最后一帧是既有的终帧：``{"ok": true, "result": ...}`` 或
          ``{"ok": false, "code": ..., "error": ...}``。

        超时是**每帧**的（``poll(effective)`` 在循环里重置）：一条长命令只要持续
        报进度就不会超时，真正卡死（一声不吭）仍是 ``IpcTimeout`` —— 这正是
        "多段回传"顺带修掉的那个毛病（以前 5 秒的调用超时会把长命令读成失败）。
        老服务端不会发中间帧，循环只转一圈，行为与以前完全一致。
        """
        if self._conn is None:
            self.connect()
        effective = self.timeout if timeout is None else timeout
        req = dict(req)
        req.setdefault("v", PROTOCOL_VERSION)
        try:
            send(self._conn, req)
        except IpcError:
            raise
        except _CONNECT_ERRORS as e:
            raise IpcUnavailable(str(e)) from e
        except Exception as e:
            raise IpcProtocolError(str(e)) from e

        partial = 0
        while True:
            try:
                if not self._conn.poll(effective):
                    raise IpcTimeout(
                        f"{req.get('method')!r} timed out after {effective}s")
            except IpcError:
                raise
            except _CONNECT_ERRORS as e:
                raise IpcUnavailable(str(e)) from e
            except Exception as e:
                raise IpcProtocolError(str(e)) from e

            resp = recv(self._conn)
            if resp.get("v") != PROTOCOL_VERSION:
                raise IpcProtocolError(
                    f"protocol mismatch: server={resp.get('v')!r} "
                    f"client={PROTOCOL_VERSION!r}"
                )
            if resp.get("partial"):
                partial += 1
                if on_progress is not None:
                    on_progress(resp.get("progress") or {})
                continue
            if not resp.get("ok"):
                # 服务端对业务异常会带上「建议退出码」，纯 IPC 层错误没有该字段
                # → None，由调用方用自己的默认值。exit_code 是构造参数（见
                # _errors.IpcRemoteError），不再事后挂属性。
                raise IpcRemoteError(
                    resp.get("error", "unknown"),
                    code=resp.get("code", "remote_error"),
                    exit_code=resp.get("exit_code"),
                )
            return resp.get("result"), partial

    def ping(self, timeout: float | None = None) -> dict:
        return self.call("ping", timeout=timeout)

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def __enter__(self) -> "IpcClient":
        return self.connect()

    def __exit__(self, *exc):
        self.close()
