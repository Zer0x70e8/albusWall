# test_commands: the local / remote command subpackages.

"""``cli`` 的命令面按「在哪执行」分成两个子包，这里钉住三件事：

* ``cli.commands``：命令**实现**（一个业务域一个模块）。清单是显式的：
  ``LOCAL_MODULES`` / ``REMOTE_MODULES`` 必须覆盖目录里的每个模块——加模块
  忘了登记会在这里红，而不是在用户敲命令时才发现；
* ``cli.local``：命令名 → handler 的注册表，内建 ``help`` / ``version``；
  登记重复要报错，``lookup`` 查不到给 ``None``（查表 ≠ 执行）；handler 的入参
  是 ``{"args", "kwargs"}``，返回值由 ``cli.cli`` 的 phase 6 输出。
* ``cli.remote``：知道远端命令名、把解析结果翻成 IPC 请求
  （``{"v", "method", "params"}``）、转发。

两边都不执行探活、不做输出——那是 ``cli.cli`` 的阶段职责。
"""

from __future__ import annotations

import importlib
import subprocess
import sys
from pathlib import Path

import pytest

import albuswall
import albuswall.cli.commands as commands
import albuswall.cli.local as local
import albuswall.cli.remote as remote
from albuswall.cli.argv import parse_command_line

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"


class _Sentinel:
    """任何属性都返回自己、还能被调用：给「只验证注册期」的容器用。"""

    def __getattr__(self, name: str) -> "_Sentinel":
        return self

    def __call__(self, *args: object, **kwargs: object) -> "_Sentinel":
        return self

    def __iter__(self):
        return iter(())


_SENTINEL = _Sentinel()


class _FakeContainer:
    """缺什么 key 就给哨兵：业务命令的 ``require`` 与 ``configue`` 门面一律通过。

    只用来验证**注册期**（import、``Param`` 构造、命名空间顺序、重名冲突）。
    真跑命令需要真 service，那属于领域测试，不在这一层。
    """

    def __init__(self) -> None:
        self.required: list[str] = []

    def get(self, key: str, default: object = None) -> object:
        return _SENTINEL if default is None else default

    def require(self, key: str) -> _Sentinel:
        self.required.append(key)
        return _SENTINEL

    def set(self, key: str, value: object) -> None:
        pass


# ---------------------------------------------------------------------------
# 命令实现子包（cli.commands）
# ---------------------------------------------------------------------------

def _command_modules() -> set[str]:
    """``cli/commands/`` 下的命令实现模块（去掉 ``_`` 辅助模块与 ``__init__``）。"""
    directory = Path(commands.__file__).parent
    return {
        path.stem
        for path in directory.glob("*.py")
        if path.stem != "__init__" and not path.stem.startswith("_")
    }


def _listed_modules() -> set[str]:
    return (
        {module.__name__.rsplit(".", 1)[-1] for module in commands.MODULES}
        | set(commands.LOCAL_MODULES)
    )


def test_every_command_module_is_listed_in_the_catalogue():
    """显式清单是装配的唯一入口：目录里多出来的模块必须先登记。"""
    assert _command_modules() == _listed_modules()


def test_listed_command_modules_are_importable():
    for name in commands.LOCAL_MODULES:
        assert importlib.import_module(f"albuswall.cli.commands.{name}")
    for module in commands.MODULES:
        assert importlib.import_module(module.__name__)


def test_help_domains_match_the_registered_modules():
    """客户端 ``help`` 用的域清单不能和实例侧模块漂移（漏加一行就红）。"""
    domains = {
        module.__name__.rsplit(".", 1)[-1].rstrip("_")
        for module in commands.MODULES
    }
    assert set(remote.COMMAND_DOMAINS) == domains


def test_business_modules_implement_the_handler_contract():
    """业务域模块只暴露 ``setup(registry, container)``，装配点因此只有一处。"""
    from albuswall.cli.commands._protocol import HandlerModule

    for module in commands.MODULES:
        assert isinstance(module, HandlerModule), module.__name__
        assert callable(module.setup)


def test_config_is_a_regular_domain_in_the_registry():
    """``config.*`` 与 album / source 一样：``Param`` + 命名空间入口 + 注册表。"""
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.commands import config as config_commands

    registry = CommandRegistry()
    config_commands.setup(registry, _FakeContainer())
    registry.freeze()

    names = set(registry.names(include_hidden=True, subject=frozenset({"admin"})))
    assert {
        "config", "config.list", "config.get", "config.set",
        "config.reset", "config.unset", "config.status", "config.flush",
        "config.files",
    } <= names


def test_config_domain_is_skipped_without_a_facade():
    """没有 ``configue`` 门面：整域不登记（而不是让装配失败）。"""
    from albuswall.cli.command import CommandRegistry
    from albuswall.cli.commands import config as config_commands
    from albuswall.core import Container

    registry = CommandRegistry()
    config_commands.setup(registry, Container())
    assert not registry.names(include_hidden=True, subject=frozenset({"admin"}))


def test_importing_local_alone_registers_the_builtin_commands():
    """``cli.local`` 是唯一的装配点：单独导入它也要拿到 ``help`` / ``version``。"""
    code = "import albuswall.cli.local as m; print(sorted(m.LOCAL_COMMANDS))"
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=SRC_ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "['help', 'version']"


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
    assert result["domains"] == list(remote.COMMAND_DOMAINS)
    assert "usage" in result and "hint" in result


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

def test_remote_sends_the_command_name_verbatim():
    """客户端**不折行**：``config list`` 原样发，交给实例的 ``<域>`` 入口。"""
    method, params = remote.resolve(
        {"cmd": "config", "args": ["list", "a.b"], "kwargs": {"namespace": "all"}},
    )
    assert method == "config"
    assert params == {"args": ["list", "a.b"], "kwargs": {"namespace": "all"}}


def test_resolve_keeps_a_dotted_name_as_is():
    method, params = remote.resolve({"cmd": "config.list", "args": [], "kwargs": {}})
    assert method == "config.list"
    assert params == {"args": [], "kwargs": {}}


def test_method_of_is_the_command_name():
    assert remote.method_of(
        {"cmd": "config", "args": ["list"], "kwargs": {}},
    ) == "config"
    assert remote.method_of({"cmd": None, "args": [], "kwargs": {}}) == ""
    assert remote.method_of({}) == ""


def test_build_request_matches_the_ipc_wire_shape():
    request = parse_command_line("config list --x=1")
    wire = remote.build_request(request)

    from albuswall.infrastructure.ipc import PROTOCOL_VERSION

    assert wire["method"] == "config"
    assert wire["params"] == {"args": ["list"], "kwargs": {"x": 1}}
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

        def call_raw(self, req, timeout=None, on_progress=None):
            calls.append((req["method"], req["params"], req.get("stream")))
            return {"from": "instance", "method": req["method"]}

    monkeypatch.setattr(forward, "IpcClient", FakeClient)
    request = parse_command_line("config list --x=1")

    assert forward.execute(request) == {"from": "instance", "method": "config"}
    # 第三个元素是 ``stream``：新客户端一律要求多段回传（老实例忽略它）
    assert calls == [("config", {"args": ["list"], "kwargs": {"x": 1}}, True)]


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

        def call_raw(self, req, timeout=None, on_progress=None):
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
