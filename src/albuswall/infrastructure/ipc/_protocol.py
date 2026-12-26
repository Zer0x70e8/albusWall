#
"""JSON 帧编解码（不使用 pickle）。"""
from __future__ import annotations

import json

from albuswall.log import getLogger

from ._constants import MAX_FRAME, PROTOCOL_VERSION
from ._errors import IpcProtocolError, IpcUnavailable

__all__ = ["send", "recv", "safe_send"]

logger = getLogger(__package__)


def send(conn, obj: dict) -> None:
    obj.setdefault("v", PROTOCOL_VERSION)
    try:
        data = json.dumps(
            obj, ensure_ascii=False, separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as e:
        # 结果里有 json 编不出来的东西（Path / bytes / 自定义对象…）：
        # 这是**服务端**的错，必须带得出原因，不能让它变成"连接被对端关闭"。
        raise IpcProtocolError(f"frame not serializable: {e}") from e
    if len(data) > MAX_FRAME:
        raise IpcProtocolError(
            f"frame too large: {len(data)} bytes (limit {MAX_FRAME})",
        )
    conn.send_bytes(data)


def recv(conn) -> dict:
    try:
        data = conn.recv_bytes(MAX_FRAME)
    except EOFError as e:
        raise IpcUnavailable("connection closed by peer") from e
    except OSError as e:
        raise IpcUnavailable(f"recv failed: {e}") from e

    try:
        obj = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise IpcProtocolError(f"invalid frame: {e}") from e
    if not isinstance(obj, dict):
        raise IpcProtocolError("frame must be a JSON object")
    return obj


# noinspection broad-exception
def safe_send(conn, obj) -> None:
    """尽量把帧发出去；**发不出去也不许抛**（调用方在 ``_handle`` 的收尾处）。

    为什么不再静默 ``pass``：编不出帧（不可序列化 / 超过 ``MAX_FRAME``）时
    连接会被对端关掉，客户端在 ``IpcUnavailable`` 那张表里被翻译成
    "no running instance at …" —— 一个**方向完全相反**的结论（实例明明活着）。
    日志是这条链路上唯一还能说真话的地方。
    """
    try:
        send(conn, obj)
    except Exception as e:  # noqa: BLE001 - 收尾阶段不允许再抛
        logger.warning("IPC frame dropped (%s): %s", type(e).__name__, e)
        logger.debug("IPC frame dropped", exc_info=True)
