#
"""远端命令的转发：解析结果 → IPC 请求 → 运行中实例 → 结果。

数据路径只有这一条::

    argv ──► cli.argv.parse_argv ──► {"cmd", "args", "kwargs"}
                                      │
             :func:`resolve`（方法名就是 cmd，**不折行**）
                                      ▼
             IpcClient.call(method, {"args": [...], "kwargs": {...}})
                                      │
             实例里的 cli._service：方法表命中，否则交给命令注册表
                                      ▼
             result（JSON）──► cli.render 输出（表格 / --json）

**为什么不在客户端折行**：``config list`` 该不该变成 ``config.list``，只有实例
的注册表知道。客户端猜一次就要维护一张与注册表平行的名字表（``REMOTE_COMMANDS``
时代的漂移源），而实例侧每个域都有 ``<域>`` 命名空间入口，原样转发即可命中。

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

__all__ = ["build_request", "execute", "method_of", "resolve"]

logger = getLogger(__name__)

#: 一次远端调用的超时（秒）：比探活宽松，但别让 CLI 挂死。
_CALL_TIMEOUT = 5.0


def resolve(request: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """解析结果 → ``(method, params)``：**原样**，方法名就是 ``cmd``。

    ``config list`` 与 ``config.list`` 两种写法都能用：前者由实例侧的
    ``<域>`` 命名空间入口转发，后者直接命中叶子命令。客户端不猜方法名，
    也就不需要维护一张与服务端注册表平行的名字表。
    """
    cmd = str(request.get("cmd") or "")
    return cmd, {
        "args": list(request.get("args") or []),
        "kwargs": dict(request.get("kwargs") or {}),
    }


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
