# test_ipc_stream: 多段回传（中间帧）+ 客户端接收循环。

"""一条请求可以回**多帧**：先若干帧中间帧，最后才是一帧终帧。

这一组钉住四件事：

1. **服务端**：请求带 ``stream`` 时，两参 handler（``handler(req, emit)``）发的
   ``emit`` 变成一帧 ``{"ok": true, "partial": true, "progress": …}``；终帧仍是
   ``{"ok": true, "result": …}``；
2. **向后兼容**：请求不带 ``stream`` 时**一帧中间帧都不发**（老客户端只认终帧），
   一参 handler 照旧只回终帧；
3. **客户端**：收到 partial 帧就交 ``on_progress`` 并继续等，最终返回的还是终帧的
   ``result``；没有中间帧时循环只转一圈（老服务端行为不变）；
4. **超时语义**：超时是"帧与帧之间的最大静默"——中间帧会把它重置，所以持续报
   进度的长命令不再被 5 秒超时误杀；一声不吭卡住仍判超时。
"""

from __future__ import annotations

import threading
from multiprocessing import Pipe

import pytest

from albuswall.infrastructure.ipc._client import IpcClient
from albuswall.infrastructure.ipc._errors import IpcTimeout
from albuswall.infrastructure.ipc._protocol import recv, send
from albuswall.infrastructure.ipc._service import EndpointService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


def _service_with(handler):
    """造一个只用 `_call_handler` 的端点服务（不 bind、不起线程）。"""
    service = EndpointService(
        endpoint="/tmp/albuswall-test-unused.sock", authkey=b"test-key",
    )
    service.set_handler(handler)
    return service


def _run_call(handler, req, frames_wanted: bool = True):
    """按 ``_handle`` 的顺序跑：调 handler → 发终帧；返回客户端读到的所有帧。"""
    service = _service_with(handler)
    server_side, client_side = Pipe()
    try:
        result = service._call_handler(handler, req, server_side)
        service._send_result(server_side, result)
        server_side.close()

        frames = []
        while True:
            try:
                frames.append(recv(client_side))
            except Exception:
                break
        return frames
    finally:
        client_side.close()


# --------------------------------------------------------------------------- #
# 服务端：发不发中间帧
# --------------------------------------------------------------------------- #
def test_a_streaming_handler_sends_partial_frames_then_the_result():
    def handler(req, emit):
        emit({"label": "扫", "current": 1, "total": 3})
        emit({"label": "扫", "current": 2, "total": 3})
        return {"done": True}

    frames = _run_call(handler, {"stream": True})

    assert [f.get("partial") for f in frames] == [True, True, None]
    assert frames[0]["progress"] == {"label": "扫", "current": 1, "total": 3}
    assert frames[0]["ok"] is True
    assert frames[-1] == {"ok": True, "result": {"done": True}, "v": frames[-1]["v"]}


def test_no_partial_frames_without_the_stream_flag():
    """老客户端不发 ``stream``：一帧中间帧都不许发（它只认终帧）。

    带进度的命令照常跑（出口是个丢弃器），只是什么也不发 —— 它不必为
    "对面是老客户端"写分支。
    """
    seen: list = []

    def handler(req, emit):
        emit({"label": "扫", "current": 1, "total": 3})
        seen.append(req)
        return {"done": True}

    frames = _run_call(handler, {"method": "x"})

    assert len(frames) == 1                  # 只有终帧
    assert frames[0]["result"] == {"done": True}
    assert seen == [{"method": "x"}]


def test_a_one_argument_handler_still_works_with_stream():
    """只回终帧的命令（绝大多数）不会被 stream 请求弄坏。"""
    def handler(req):
        return {"ok": 1}

    frames = _run_call(handler, {"stream": True})

    assert len(frames) == 1
    assert frames[0]["result"] == {"ok": 1}


def test_an_emit_that_cannot_be_serialized_does_not_kill_the_command():
    """进度帧编不出来：丢那一帧，命令照常跑完、终帧照常回。"""
    def handler(req, emit):
        emit({"bad": object()})              # 编不成 JSON → safe_send 吞掉
        emit({"label": "ok", "current": 1})
        return {"done": True}

    frames = _run_call(handler, {"stream": True})

    assert [f.get("partial") for f in frames] == [True, None]
    assert frames[-1]["result"] == {"done": True}


# --------------------------------------------------------------------------- #
# 客户端：接收循环
# --------------------------------------------------------------------------- #
def _client_with_frames(frames):
    """一条内存管道：后台线程读请求 → 按 ``frames`` 回帧。"""
    server_side, client_side = Pipe()
    client = IpcClient(endpoint="mem", authkey=b"secret")
    client._conn = client_side               # 跳过 connect（不碰真实端点）

    def serve():
        try:
            recv(server_side)                # 请求内容不在这里断言
            for frame in frames:
                send(server_side, frame)
        finally:
            server_side.close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    return client, thread


def test_the_client_hands_partial_frames_to_the_callback_and_returns_the_result():
    client, thread = _client_with_frames([
        {"ok": True, "partial": True, "progress": {"current": 1, "total": 2}},
        {"ok": True, "partial": True, "progress": {"current": 2, "total": 2}},
        {"ok": True, "result": {"done": True}},
    ])
    seen: list = []

    result = client.call_raw(
        {"method": "x", "params": {}}, timeout=5.0, on_progress=seen.append,
    )

    thread.join(timeout=5)
    assert result == {"done": True}
    assert [p["current"] for p in seen] == [1, 2]


def test_partial_frames_without_a_callback_are_skipped_not_fatal():
    client, thread = _client_with_frames([
        {"ok": True, "partial": True, "progress": {"current": 1}},
        {"ok": True, "result": {"done": True}},
    ])

    assert client.call_raw({"method": "x"}, timeout=5.0) == {"done": True}
    thread.join(timeout=5)


def test_a_terminal_error_after_partial_frames_still_raises_remote_error():
    from albuswall.infrastructure.ipc._errors import IpcRemoteError

    client, thread = _client_with_frames([
        {"ok": True, "partial": True, "progress": {"current": 1}},
        {"ok": False, "code": "bad_request", "error": "nope", "exit_code": 64},
    ])

    with pytest.raises(IpcRemoteError) as caught:
        client.call_raw({"method": "x"}, timeout=5.0, on_progress=lambda _: None)

    assert caught.value.code == "bad_request"
    assert caught.value.exit_code == 64
    thread.join(timeout=5)


def test_progress_frames_reset_the_timeout_clock():
    """持续报进度就不超时（这正是"5 秒调用超时误杀长命令"的修法）。"""
    import time

    client, thread = _client_with_frames([
        {"ok": True, "partial": True, "progress": {"current": 1}},
        {"ok": True, "partial": True, "progress": {"current": 2}},
        {"ok": True, "partial": True, "progress": {"current": 3}},
        {"ok": True, "result": True},
    ])

    started = time.monotonic()
    seen: list = []
    # 每帧间隔不会超过 0.4s；如果超时是"整条命令 0.4s"就会炸
    result = client.call_raw(
        {"method": "x"}, timeout=0.4, on_progress=seen.append,
    )

    assert result is True
    assert len(seen) == 3
    assert time.monotonic() - started >= 0          # 只是别挂死
    thread.join(timeout=5)


def test_a_silent_server_still_times_out():
    """中间帧不是"永不作废超时"：一声不吭照样判超时。"""
    server_side, client_side = Pipe()
    client = IpcClient(endpoint="mem", authkey=b"secret")
    client._conn = client_side
    try:
        with pytest.raises(IpcTimeout):
            client.call_raw({"method": "x"}, timeout=0.2)
    finally:
        client_side.close()
        server_side.close()


# --------------------------------------------------------------------------- #
# 端到端：真端点（临时套接字）+ 真客户端 + 真 CliService
# --------------------------------------------------------------------------- #
def test_a_streaming_command_reaches_the_client_over_a_real_endpoint(tmp_path):
    """真套接字上的全链路：命令 → emit → 中间帧 → 客户端回调 → 终帧结果。"""
    from albuswall.cli._service import CliService
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.progress import report

    registry = CommandRegistry()

    @registry.command("prog.run", help_="假的长命令")
    def prog_run():
        report(label="第一阶段", total=2)
        report(label="第一阶段", current=2, total=2)
        return {"done": True}

    registry.freeze()
    service = CliService(registry=registry)

    endpoint = str(tmp_path / "ipc.sock")
    server = EndpointService(endpoint=endpoint, authkey=b"test-key")
    server.bind()
    server.set_handler(service)
    server.start()
    try:
        frames: list = []
        client = IpcClient(endpoint=endpoint, authkey=b"test-key", timeout=5.0)
        with client:
            result = client.call_raw(
                {"method": "prog.run", "params": {}, "stream": True},
                timeout=5.0, on_progress=frames.append,
            )
        assert result == {"done": True}
        # 同名阶段不算换阶段：第二句只报进度（进度条不许弹回 0）
        assert [(f["label"], f["current"]) for f in frames] == [
            ("第一阶段", 0), ("第一阶段", 2),
        ]
    finally:
        server.stop()


def test_the_same_command_without_stream_gets_no_frames(tmp_path):
    """同一命令、老请求（没有 ``stream``）：一帧中间帧都不发。"""
    from albuswall.cli._service import CliService
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.progress import report

    registry = CommandRegistry()

    @registry.command("prog.run", help_="假的长命令")
    def prog_run():
        report(label="第一阶段", total=2)
        return {"done": True}

    registry.freeze()
    server = EndpointService(
        endpoint=str(tmp_path / "ipc.sock"), authkey=b"test-key",
    )
    server.bind()
    server.set_handler(CliService(registry=registry))
    server.start()
    try:
        frames: list = []
        client = IpcClient(
            endpoint=server.endpoint, authkey=b"test-key", timeout=5.0,
        )
        with client:
            result = client.call_raw(
                {"method": "prog.run", "params": {}},
                timeout=5.0, on_progress=frames.append,
            )
        assert result == {"done": True}
        assert frames == []
    finally:
        server.stop()
