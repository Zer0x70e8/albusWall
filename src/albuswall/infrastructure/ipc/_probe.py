#
"""探活。"""

from __future__ import annotations

import logging
from enum import Enum

from ._client import IpcClient
from ._endpoints import get_authkey, get_endpoint
from ._errors import (
    IpcError,
    IpcProtocolError,
    IpcRemoteError,
    IpcTimeout,
    IpcUnavailable,
)

_logger = logging.getLogger(__name__)


def probe_instance(endpoint: str | None = None,
                   authkey: bytes | None = None,
                   timeout: float = 1.5) -> dict | None:
    """探活。

    返回 dict 表示存活（可能是 stalled=True 的保守判定）；
    返回 None 表示无实例。

    IpcTimeout → 视为存活：端点在手但业务卡住，仍不应允许开第二个实例。
    IpcUnavailable / IpcRemoteError → 视为无实例。
    """
    endpoint = endpoint or get_endpoint()
    authkey = authkey if authkey is not None else get_authkey(create=False)
    if authkey is None:
        # 没有 authkey = 这个用户从没起过实例（端点/密钥都还没生成）。
        _logger.debug("probe %s: no authkey yet; treating as no instance", endpoint)
        return None
    try:
        with IpcClient(endpoint, authkey, timeout=timeout) as c:
            return c.ping(timeout=timeout)
    except IpcTimeout:
        # 端点在手但不答：保守判为**有**实例，日志里必须留痕 —— 否则用户看到的是
        # 「第二个实例起来了」或「莫名其妙退出」，没人知道是卡住了。
        _logger.warning(
            "probe %s: endpoint is held but does not answer within %.1fs; "
            "treating it as a stalled instance (refusing a second one)",
            endpoint, timeout,
        )
        return {"pid": None, "stalled": True, "endpoint": endpoint}
    except (IpcUnavailable, IpcRemoteError, IpcProtocolError) as exc:
        # 「没有实例」和「探不动」在结论上一样，但原因必须留在日志里：单实例保护
        # 就架在这一句上，静默 return None 等于把保护失效的原因全丢掉。
        _logger.debug("probe %s: %s: %s; treating as no instance",
                      endpoint, type(exc).__name__, exc)
        return None
    except IpcError as exc:
        _logger.debug("probe %s: IPC error %s: %s; treating as no instance",
                      endpoint, type(exc).__name__, exc)
        return None


class InstanceKind(Enum):
    NONE = "none"
    ALIVE = "alive"
    STALLED = "stalled"


def classify_instance(timeout: float = 1.5) -> InstanceKind:
    """把 probe_instance 的返回值映射为状态枚举。

    - NONE    : 无实例，可以启动 main
    - ALIVE   : 有实例且响应正常
    - STALLED : 端点在手但业务卡住（保守判为存活，不允许再开第二个）
    """
    info = probe_instance(timeout=timeout)
    if info is None:
        return InstanceKind.NONE
    if info.get("stalled"):
        return InstanceKind.STALLED
    return InstanceKind.ALIVE
