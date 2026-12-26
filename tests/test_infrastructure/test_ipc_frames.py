# test_ipc_frames: 结果帧发不出去时，客户端要拿到原因（而不是"连接被对端关闭"）。

"""背景

一次真实故障：两万行的库上 ``asset.list`` 返回整张表，JSON 超过
``MAX_FRAME``（4 MiB），``send()`` 抛 ``IpcProtocolError`` —— 而调用它的
``safe_send`` 是 ``except Exception: pass``，于是连接被关掉、客户端只看到
``IpcUnavailable``，在 CLI 那张表里被翻译成 **"no running instance at …"**
（实例明明活着，方向完全相反）。

修法两层：

1. ``send()`` 给"编不出帧"与"帧太大"两类失败带上**原因**（``IpcProtocolError``）；
2. ``EndpointService._send_result`` 捕获它，回一帧 ``ok=false / internal_error``
   把原因交给客户端 —— 收尾阶段仍不许再抛。

这一组直接对帧层押这两条。
"""

from __future__ import annotations

from multiprocessing import Pipe

import pytest

from albuswall.infrastructure.ipc._constants import MAX_FRAME
from albuswall.infrastructure.ipc._errors import IpcProtocolError
from albuswall.infrastructure.ipc._protocol import recv, send
from albuswall.infrastructure.ipc._service import EndpointService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _pipe():
    server_side, client_side = Pipe()
    return server_side, client_side


def test_a_normal_result_goes_out_as_ok():
    server_side, client_side = _pipe()
    try:
        EndpointService._send_result(server_side, {"rows": [1, 2]})

        frame = recv(client_side)

        assert frame["ok"] is True
        assert frame["result"] == {"rows": [1, 2]}
    finally:
        server_side.close()
        client_side.close()


def test_an_unserializable_result_answers_with_an_internal_error():
    """编不出 JSON 也要**回话**：客户端要拿到原因，不是"连接被关"。"""
    server_side, client_side = _pipe()
    try:
        EndpointService._send_result(server_side, {"bad": object()})

        frame = recv(client_side)

        assert frame["ok"] is False
        assert frame["code"] == "internal_error"
        assert "not serializable" in frame["error"]
    finally:
        server_side.close()
        client_side.close()


def test_an_oversized_result_answers_with_an_internal_error():
    server_side, client_side = _pipe()
    try:
        EndpointService._send_result(
            server_side, {"blob": "x" * (MAX_FRAME + 1)})

        frame = recv(client_side)

        assert frame["ok"] is False
        assert frame["code"] == "internal_error"
        assert "too large" in frame["error"]
    finally:
        server_side.close()
        client_side.close()


def test_send_raises_a_protocol_error_with_a_reason():
    """帧层自己说得出两种失败（而不是静默返回）。"""
    server_side, client_side = _pipe()
    try:
        with pytest.raises(IpcProtocolError, match="not serializable"):
            send(server_side, {"bad": object()})
        with pytest.raises(IpcProtocolError, match="too large"):
            send(server_side, {"blob": "x" * (MAX_FRAME + 1)})
    finally:
        server_side.close()
        client_side.close()
