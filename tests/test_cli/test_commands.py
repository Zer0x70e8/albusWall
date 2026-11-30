# test_commands: the local / remote command subpackages.

"""``cli`` 的命令面按「在哪执行」分成两个子包，这里钉住两边的契约：

* ``cli.local``：命令名 → handler 的注册表，内建 ``help`` / ``version``；
  登记重复要报错，``lookup`` 查不到给 ``None``（查表 ≠ 执行）；handler 的入参
  是 ``{"args", "kwargs"}``，返回值由 ``cli.cli`` 的 phase 6 输出。
* ``cli.remote``：知道远端命令名（现在空表）、把解析结果翻成 IPC 请求
  （``{"v", "method", "params"}``）、转发（当前占位：回显）。

两边都不执行探活、不做输出——那是 ``cli.cli`` 的阶段职责。
"""

from __future__ import annotations

import pytest

import albuswall
import albuswall.cli.local as local
import albuswall.cli.remote as remote
from albuswall.cli.argv import parse_command_line

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


# ---------------------------------------------------------------------------
# 本地命令
# ---------------------------------------------------------------------------

def test_builtin_local_commands_are_help_and_version():
    assert sorted(local.LOCAL_COMMANDS) == ["help", "version"]


def test_local_lookup_finds_and_misses():
    assert local.lookup("help") is local.LOCAL_COMMANDS["help"]
    assert local.lookup("version") is local.LOCAL_COMMANDS["version"]
    assert local.lookup("nope") is None
    assert local.lookup(None) is None


def test_local_handlers_take_params_and_return_json():
    request = parse_command_line("help")
    handler = local.lookup("help")
    assert handler is not None
    result = handler({"args": request["args"], "kwargs": request["kwargs"]})
    assert result["commands"] == ["help", "version"]
    assert result["remote_commands"] == sorted(remote.REMOTE_COMMANDS)
    assert "usage" in result


def test_version_handler_reports_both_versions():
    result = local.lookup("version")({"args": [], "kwargs": {}})  # type: ignore[misc]
    assert result["version"] == albuswall.__version__
    assert result["protocol_version"]


def test_register_adds_a_local_command():
    @local.register("test-hello")
    def handler(params):
        return {"hello": params["args"]}

    try:
        assert local.lookup("test-hello") is handler
        assert handler({"args": ["x"], "kwargs": {}}) == {"hello": ["x"]}
    finally:
        local.LOCAL_COMMANDS.pop("test-hello", None)


def test_register_refuses_a_duplicate_name():
    with pytest.raises(ValueError, match="duplicate local command"):
        local.register("help")(lambda params: None)


# ---------------------------------------------------------------------------
# 远端命令
# ---------------------------------------------------------------------------

def test_remote_commands_lists_the_config_commands():
    """远端命令名表是动词解析的唯一真值来源。"""
    assert {
        "config.list", "config.get", "config.set", "config.reset",
        "config.status", "config.flush", "config.files",
    } <= set(remote.REMOTE_COMMANDS)


def test_method_of_folds_a_known_verb_into_the_method():
    assert remote.method_of({"cmd": "config", "args": ["list"], "kwargs": {}}) == "config.list"
    assert remote.method_of({"cmd": "config", "args": ["get", "a.b"], "kwargs": {}}) == "config.get"
    # 已写全名也认
    assert remote.method_of({"cmd": "config.list", "args": [], "kwargs": {}}) == "config.list"
    # 不认识的动词原样当方法名
    assert remote.method_of({"cmd": "config", "args": ["nope"], "kwargs": {}}) == "config"
    assert remote.method_of({"cmd": None, "args": [], "kwargs": {}}) == ""
    assert remote.method_of({}) == ""


def test_resolve_drops_the_verb_from_the_arguments():
    method, params = remote.resolve({"cmd": "config", "args": ["get", "a.b"], "kwargs": {"namespace": "all"}})
    assert method == "config.get"
    assert params == {"args": ["a.b"], "kwargs": {"namespace": "all"}}


def test_resolve_keeps_arguments_when_no_verb_matches():
    method, params = remote.resolve({"cmd": "config", "args": ["nope", 1], "kwargs": {}})
    assert method == "config"
    assert params == {"args": ["nope", 1], "kwargs": {}}


def test_build_request_matches_the_ipc_wire_shape():
    request = parse_command_line("config list --x=1")
    wire = remote.build_request(request)

    from albuswall.infrastructure.ipc import PROTOCOL_VERSION

    assert wire["method"] == "config.list"          # 动词已并进方法名
    assert wire["params"] == {"args": [], "kwargs": {"x": 1}}
    assert wire["v"] == PROTOCOL_VERSION


def test_execute_forwards_through_ipc(monkeypatch):
    """真的走 ``IpcClient``：方法名与参数就是实例收到的那个请求。"""
    import albuswall.cli.remote.forward as forward

    calls: list[tuple[str, dict]] = []

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def call(self, method, params, timeout=None):
            calls.append((method, params))
            return {"from": "instance", "method": method}

    monkeypatch.setattr(forward, "IpcClient", FakeClient)
    request = parse_command_line("config list --x=1")

    assert forward.execute(request) == {"from": "instance", "method": "config.list"}
    assert calls == [("config.list", {"args": [], "kwargs": {"x": 1}})]


def test_execute_translates_a_remote_error(monkeypatch):
    """服务端的 code / exit_code 原样进 ``RemoteFailed``。"""
    import albuswall.cli.remote.forward as forward
    from albuswall.cli.errors import RemoteFailed
    from albuswall.infrastructure.ipc import IpcRemoteError

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def call(self, method, params, timeout=None):
            raise IpcRemoteError(
                "unknown setting", code="config_setting_unknown", exit_code=64,
            )

    monkeypatch.setattr(forward, "IpcClient", FakeClient)
    with pytest.raises(RemoteFailed) as caught:
        forward.execute(parse_command_line("config get nope"))

    assert caught.value.code == "config_setting_unknown"
    assert caught.value.exit_code == 64


def test_execute_turns_an_unreachable_instance_into_no_instance(monkeypatch):
    import albuswall.cli.remote.forward as forward
    from albuswall.cli.errors import NoInstance
    from albuswall.infrastructure.ipc import IpcUnavailable

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            raise IpcUnavailable("no socket")

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(forward, "IpcClient", FakeClient)
    with pytest.raises(NoInstance):
        forward.execute(parse_command_line("config list"))
