#
"""远端命令的转发：解析结果 → IPC 请求 → 运行中实例 → 结果。

数据路径只有这一条::

    argv ──► cli.argv.parse_argv ──► {"cmd", "args", "kwargs"}
                                      │
             :func:`resolve` 查 :data:`~.registry.REMOTE_COMMANDS`
                                      │  ("config list" → "config.list")
                                      ▼
             IpcClient.call(method, {"args": [...], "kwargs": {...}})
                                      │
             实例里的 cli._service 分派（config.* → service.config_settings）
                                      ▼
             result（JSON）──► cli.cli 的 phase 6 输出

失败一律翻成 *本进程* 的错误家族（``cli.errors``）：远端拒绝 → :class:`RemoteFailed`
（**原样带服务端的 code / exit_code**），端点连不上 → :class:`NoInstance`。这样
``cli.cli.main`` 只有一条 ``except AppError`` 要写。
"""

from __future__ import annotations

from typing import Any

from albuswall.infrastructure.ipc import (
    PROTOCOL_VERSION,
    IpcClient,
    IpcProtocolError,
    IpcRemoteError,
    IpcTimeout,
    IpcUnavailable,
    get_endpoint,
)
from albuswall.log import getLogger

from ..errors import NoInstance, RemoteFailed
from .registry import REMOTE_COMMANDS

__all__ = ["build_request", "execute", "method_of", "resolve"]

logger = getLogger(__name__)

#: 一次远端调用的超时（秒）：比探活宽松，但别让 CLI 挂死。
_CALL_TIMEOUT = 5.0


def resolve(request: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """解析结果 → ``(method, params)``。

    动词规则：``cmd`` 后面那个位置参数如果是已知的 ``<cmd>.<verb>``，就把它并入
    方法名并从参数里摘掉（``config list`` → ``config.list``，参数里只剩真正的
    位置参数）；否则方法名就是 ``cmd`` 本身。``REMOTE_COMMANDS`` 是这张表的
    唯一真值来源——没登记的组合不会被「猜」成方法名。
    """
    cmd = str(request.get("cmd") or "")
    args = list(request.get("args") or [])
    if args and isinstance(args[0], str):
        candidate = f"{cmd}.{args[0]}"
        if candidate in REMOTE_COMMANDS:
            cmd, args = candidate, args[1:]
    return cmd, {"args": args, "kwargs": dict(request.get("kwargs") or {})}


def method_of(request: dict[str, Any]) -> str:
    """``cmd``（+ 动词）→ 方法名，如 ``config.list``。"""
    return resolve(request)[0]


def build_request(request: dict[str, Any]) -> dict[str, Any]:
    """解析结果 → IPC 请求：``{"v": 协议版本, "method": 方法名, "params": {...}}``。"""
    method, params = resolve(request)
    return {"v": PROTOCOL_VERSION, "method": method, "params": params}


def execute(request: dict[str, Any]) -> Any:
    """发一次远端请求并返回实例给的 ``result``。

    Raises:
        NoInstance: 连不上端点（实例没了 / authkey 缺失）。
        RemoteFailed: 实例回 ``ok=False``（``code`` / ``exit_code`` 来自服务端）。
    """
    method, params = resolve(request)
    logger.debug("remote request: method=%r params=%r", method, params)

    try:
        with IpcClient(timeout=_CALL_TIMEOUT) as client:
            return client.call(method, params, timeout=_CALL_TIMEOUT)
    except IpcRemoteError as e:
        raise RemoteFailed(
            str(e), code=e.code, exit_code=e.exit_code,
        ) from e
    except IpcUnavailable as e:
        raise NoInstance(get_endpoint()) from e
    except (IpcTimeout, IpcProtocolError) as e:
        # 连着但没回话 / 帧坏了：不是「没有实例」，但同样是 ERROR 级失败。
        raise RemoteFailed(str(e), code="ipc_error") from e
