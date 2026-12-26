# test_cli: the client entry's phases and the entrypoint's client branch.

"""客户端六个阶段的冒烟：解析 → 日志 → 本地命令 → 探活 → 远端执行 → 输出。

三件事一起钉住：

1. phase 1 走 ``cli.argv.parse_argv``（规则本身在 ``tests/test_cli/test_argv.py``
   钉住）；phase 3 是 ``cli.local`` 的命令表（``help`` / ``version``）：命中就执行 +
   输出 + ``SystemExit(OK)``，没命中才落到探活与 phase 5 的远端执行（``cli.remote``，
   目前只回显参数）；
2. 探活失败抛 :class:`NoInstance`（``core.AppError`` 派生），由 ``main`` 翻译成
   ``SystemExit(int(exit_code))``——进程退出只认 ``SystemExit`` 这一族；
3. 本地命令（``help`` / ``version``）排在探活**之前**：本地命令不需要实例，
   用例直接让探活爆炸，证明它压根没被调用；非本地命令才需要实例。
5. phase 6 的输出走 ``cli.render``：默认给人看（对齐的 ``key: value`` / 表格），
   ``--json`` 才输出 JSON；``--json`` / ``--format`` 是客户端
   显示选项，转发给实例前会被摘掉（格式写错是用法错误 64）。
4. ``entrypoint`` 的决策树：带参数 → 客户端，裸调用 → 主实例，已有实例 + 交互
   终端 → 降级为客户端，已有实例 + 无终端无桌面 → ``SystemExit(0)``；``--cli`` /
   ``--main`` 两个开关强制指定且不参与 CLI 的 argv（``--main`` 撞上已有实例 → 报错
   退出 1，两个开关同时给 → 用法错误 64）；并用子进程验证真实入口。

探活用例一律 monkeypatch ``cli.cli.probe_instance``；子进程用例把 XDG 目录全指到
``tmp_path``，不碰用户真实的运行时目录。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

import albuswall.cli.cli as cli
import albuswall.infrastructure.ipc as ipc
import albuswall.infrastructure.platform as platform
from albuswall.core import ExitCode
from albuswall.entry.entrypoint import (
    dispatch_argv,
    force_mode,
    should_launch_main,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src"

#: 探活成功时的元信息（形状同 ``probe_instance`` 的返回值）。
ALIVE = {
    "pid": 4242,
    "endpoint": "/tmp/fake-ipc.sock",
    "endpoint_kind": "socket",
    "protocol_version": "1.1.1",
    "handler_enabled": True,
}


@pytest.fixture
def alive(monkeypatch):
    """把探活固定成「有实例」，不连真实端点。"""
    monkeypatch.setattr(cli, "probe_instance", lambda **_: dict(ALIVE))


@pytest.fixture
def dead(monkeypatch):
    """把探活固定成「没实例」。"""
    monkeypatch.setattr(cli, "probe_instance", lambda **_: None)


@pytest.fixture
def probe_forbidden(monkeypatch):
    """探活一旦被调用就让用例失败：本地命令排在探活之前。"""

    def boom(**_):
        pytest.fail("internal commands must run before the probe")

    monkeypatch.setattr(cli, "probe_instance", boom)


# ---------------------------------------------------------------------------
# phase 2：日志（log 包里专给 cli 的那套）
# ---------------------------------------------------------------------------

def test_logging_uses_the_cli_logger_with_two_streams(capsys):
    logger = cli._setup_logging()

    assert logger.name == "albuswall.cli"
    assert logger is cli._logger
    assert len(logger.handlers) == 2

    logger.info("to stdout")
    logger.warning("to stderr")

    captured = capsys.readouterr()
    assert "to stdout" in captured.out
    assert "to stderr" not in captured.out
    assert "to stderr" in captured.err


def test_logging_format_is_message_only(capsys):
    logger = cli._setup_logging()
    logger.info("plain message")
    assert capsys.readouterr().out == "plain message\n"


# ---------------------------------------------------------------------------
# phase 3：探活失败 → NoInstance（core.AppError 派生）
# ---------------------------------------------------------------------------

def test_no_instance_raises_system_exit(dead, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["ping"])

    assert isinstance(caught.value, SystemExit)
    assert caught.value.code == int(ExitCode.ERROR) == 1
    assert "no running instance" in capsys.readouterr().err


def test_no_instance_is_a_core_app_error():
    from albuswall.core import AppError

    error = cli.NoInstance("/tmp/x.sock")
    assert isinstance(error, AppError)
    assert error.code == "no_instance"
    assert error.exit_code == ExitCode.ERROR


def test_probe_failure_is_not_swallowed(monkeypatch, capsys):
    """探活内部炸掉也不能变成「静默成功」：异常照旧往上传。"""

    def boom(**_):
        raise RuntimeError("endpoint layout broken")

    monkeypatch.setattr(cli, "probe_instance", boom)
    with pytest.raises(RuntimeError, match="endpoint layout broken"):
        cli.main(["ping"])


# ---------------------------------------------------------------------------
# phase 3：本地命令（命中 → 执行 + 输出 + 退出）
# ---------------------------------------------------------------------------

def test_internal_help_runs_locally_and_exits(probe_forbidden, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["help"])

    assert caught.value.code == int(ExitCode.OK) == 0
    out = capsys.readouterr().out
    assert "commands" in out
    assert "help" in out and "version" in out
    # 命中的本地命令不走 phase 5：没有远端执行那一行
    assert "no commands registered" not in out


def test_internal_version_reports_both_versions(probe_forbidden, capsys):
    import albuswall

    with pytest.raises(SystemExit) as caught:
        cli.main(["version"])

    assert caught.value.code == 0
    out = capsys.readouterr().out
    assert "version" in out
    assert albuswall.__version__ in out


def test_internal_version_json(probe_forbidden, capsys):
    """``--json`` 是客户端显示选项：本地命令也吃，输出仍是 JSON。"""
    import albuswall

    with pytest.raises(SystemExit):
        cli.main(["version", "--json"])

    result = json.loads(capsys.readouterr().out)
    assert result["version"] == albuswall.__version__
    assert result["protocol_version"]


def test_internal_commands_ignore_extra_arguments(probe_forbidden, capsys):
    """``help --x=1`` 也算命中：查表只看 ``cmd``。"""
    with pytest.raises(SystemExit) as caught:
        cli.main(["help", "x", "--x=1"])

    assert caught.value.code == 0
    assert "commands" in capsys.readouterr().out


def test_internal_commands_work_without_an_instance(dead, capsys):
    """本地命令排在探活之前：没实例也照常执行（不抛 NoInstance）。"""
    with pytest.raises(SystemExit) as caught:
        cli.main(["version"])

    assert caught.value.code == 0
    assert "version" in capsys.readouterr().out


def test_unknown_command_still_needs_an_instance(dead, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["config", "list"])

    assert caught.value.code == int(ExitCode.ERROR)
    assert "no running instance" in capsys.readouterr().err


def test_unknown_command_is_forwarded_to_the_instance(alive, monkeypatch, capsys):
    """非本地命令交给 phase 5：``cli.remote.execute`` 收到**解析结果本身**。"""
    seen = {}

    def fake_execute(request, on_progress=None):
        seen["request"] = request
        return {"from": "instance", "args": request["args"]}

    monkeypatch.setattr(cli.remote, "execute", fake_execute)
    result = cli.main(["config", "list", "--x=1", "3", "-e", "--json"])

    assert result == ExitCode.OK
    assert seen["request"] == {
        "cmd": "config", "args": ["list", 3], "kwargs": {"x": 1, "e": True},
    }
    out = capsys.readouterr().out
    assert json.loads(out) == {"from": "instance", "args": ["list", 3]}


def test_output_options_are_stripped_before_the_instance(alive, monkeypatch, capsys):
    """``--json`` / ``--format`` 只属于客户端，不转发给实例。"""
    seen = {}

    def fake_execute(request, on_progress=None):
        seen["request"] = request
        return {"ok": True}

    monkeypatch.setattr(cli.remote, "execute", fake_execute)
    cli.main(["config", "list", "a", "--format=table"])

    assert seen["request"] == {
        "cmd": "config", "args": ["list", "a"], "kwargs": {},
    }
    assert "ok" in capsys.readouterr().out


def test_unknown_format_is_a_usage_error(alive, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["config", "list", "--format=yaml"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR) == 64
    assert "unknown --format" in capsys.readouterr().err


def test_local_command_table_only_has_local_commands():
    from albuswall.cli.local import LOCAL_COMMANDS

    assert set(LOCAL_COMMANDS) == {"help", "version"}


def test_bad_arguments_exit_with_usage_error(alive, capsys):
    """``cmd --=1``：空选项名，用法错误——退出码 USAGE_ERROR，不是 traceback。"""
    with pytest.raises(SystemExit) as caught:
        cli.main(["cmd", "--=1"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR) == 64
    assert "bad arguments" in capsys.readouterr().err


def test_stalled_instance_only_warns(alive, monkeypatch, capsys):
    """端点在手但没响应：保守判活，客户端警告后照常走完。"""
    monkeypatch.setattr(
        cli, "probe_instance",
        lambda **_: {**ALIVE, "pid": None, "stalled": True},
    )
    monkeypatch.setattr(
        cli.remote, "execute",
        lambda request, on_progress=None: {"stalled": True},
    )

    assert cli.main(["ping"]) == ExitCode.OK
    assert "unresponsive" in capsys.readouterr().err


def test_emit_prints_strings_as_is(capsys):
    cli._setup_logging()
    cli._emit("plain string")
    assert capsys.readouterr().out == "plain string\n"


def test_emit_defaults_to_human_output(capsys):
    """默认给人看：``key: value`` 对齐块，不是 JSON。"""
    cli._setup_logging()
    cli._emit({"a": [1, 2], "b": "x"})
    assert capsys.readouterr().out == 'a: 1, 2\nb: x\n'


def test_emit_prints_json_when_asked(capsys):
    cli._setup_logging()
    cli._emit({"a": [1, 2], "b": "x"}, "json")
    out = capsys.readouterr().out
    assert json.loads(out) == {"a": [1, 2], "b": "x"}


def test_emit_falls_back_to_str(capsys):
    cli._setup_logging()
    cli._emit(7)
    assert capsys.readouterr().out == "7\n"





# ---------------------------------------------------------------------------
# entrypoint：自动判断 + --cli / --main 两个强制开关
# ---------------------------------------------------------------------------

def test_any_argument_is_a_client_request(monkeypatch):
    for argv in (["ping"], ["config", "list"], ["--help"]):
        monkeypatch.setattr(sys, "argv", ["albuswall", *argv])
        assert should_launch_main() is False, argv


def test_bare_call_starts_the_main_instance(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["albuswall"])
    monkeypatch.setattr(
        ipc, "classify_instance", lambda *a, **k: ipc.InstanceKind.NONE,
    )
    assert should_launch_main() is True


def test_existing_instance_on_a_terminal_degrades_to_client(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["albuswall"])
    monkeypatch.setattr(
        ipc, "classify_instance", lambda *a, **k: ipc.InstanceKind.ALIVE,
    )
    monkeypatch.setattr(platform, "is_interactive", lambda: True)
    assert should_launch_main() is False


def test_existing_instance_without_terminal_exits_quietly(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["albuswall"])
    monkeypatch.setattr(
        ipc, "classify_instance", lambda *a, **k: ipc.InstanceKind.ALIVE,
    )
    monkeypatch.setattr(platform, "is_interactive", lambda: False)
    monkeypatch.setattr(platform, "has_desktop", lambda: False)
    with pytest.raises(SystemExit) as caught:
        should_launch_main()
    assert caught.value.code == 0


# -- --cli：强制客户端 ------------------------------------------------------

def test_cli_flag_forces_the_client_without_probing(monkeypatch):
    """``--cli`` 不探活、不看终端：自动判断被完全跳过。"""
    monkeypatch.setattr(
        ipc, "probe_instance",
        lambda *a, **k: pytest.fail("--cli must not probe"),
    )
    monkeypatch.setattr(
        ipc, "classify_instance",
        lambda *a, **k: pytest.fail("--cli must not classify"),
    )
    assert should_launch_main(["--cli"]) is False


def test_cli_flag_wins_over_auto_detection_of_a_running_instance(monkeypatch):
    monkeypatch.setattr(
        ipc, "classify_instance", lambda *a, **k: ipc.InstanceKind.ALIVE,
    )
    monkeypatch.setattr(platform, "is_interactive", lambda: False)
    assert should_launch_main(["--cli", "ping"]) is False


def test_cli_flag_is_not_a_command(monkeypatch):
    """入口开关在分派前被摘掉：``--cli help`` → 客户端拿到 ``["help"]``。"""
    monkeypatch.setattr(
        ipc, "probe_instance", lambda *a, **k: pytest.fail("--cli must not probe"),
    )
    assert should_launch_main(["--cli", "help"]) is False
    assert dispatch_argv(["--cli", "help"]) == ["help"]


def test_dispatch_argv_strips_both_mode_flags():
    assert dispatch_argv(["--cli", "config", "list", "--main"]) == ["config", "list"]
    assert dispatch_argv(["--main"]) == []
    assert dispatch_argv(["config", "list"]) == ["config", "list"]


# -- --main：强制主实例 -----------------------------------------------------

def test_main_flag_starts_the_main_instance_when_nothing_runs(monkeypatch):
    monkeypatch.setattr(ipc, "probe_instance", lambda *a, **k: None)
    assert should_launch_main(["--main"]) is True
    monkeypatch.setattr(sys, "argv", ["albuswall", "--main"])
    assert should_launch_main() is True


def test_main_flag_refuses_when_an_instance_is_running(monkeypatch, caplog):
    caplog.set_level(logging.ERROR)
    monkeypatch.setattr(
        ipc, "probe_instance",
        lambda *a, **k: {"pid": 4242, "endpoint": "/tmp/x.sock"},
    )
    with pytest.raises(SystemExit) as caught:
        should_launch_main(["--main"])

    assert caught.value.code == int(ExitCode.ERROR) == 1
    assert "pid=4242" in caplog.text and "--main refuses" in caplog.text


def test_main_flag_refuses_when_the_instance_is_stalled(monkeypatch, caplog):
    caplog.set_level(logging.ERROR)
    monkeypatch.setattr(
        ipc, "probe_instance",
        lambda *a, **k: {"pid": None, "endpoint": "/tmp/x.sock", "stalled": True},
    )
    with pytest.raises(SystemExit) as caught:
        should_launch_main(["--main"])

    assert caught.value.code == int(ExitCode.ERROR)
    assert "does not answer" in caplog.text


def test_main_flag_does_not_degrade_to_client(monkeypatch):
    """自动分支会降级成客户端；``--main`` 明确否决了那个行为。"""
    monkeypatch.setattr(
        ipc, "probe_instance",
        lambda *a, **k: {"pid": 1, "endpoint": "/tmp/x.sock"},
    )
    monkeypatch.setattr(platform, "is_interactive", lambda: True)
    with pytest.raises(SystemExit):
        should_launch_main(["--main"])


# -- 两个开关一起给：用法错误 ------------------------------------------------

def test_cli_and_main_together_are_a_usage_error(caplog):
    caplog.set_level(logging.ERROR)
    with pytest.raises(SystemExit) as caught:
        should_launch_main(["--cli", "--main"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR) == 64
    assert "conflicting entry flags" in caplog.text


def test_force_mode_reports_the_flag():
    assert force_mode(["--cli", "help"]) == "--cli"
    assert force_mode(["--main"]) == "--main"
    assert force_mode(["help"]) is None


# ---------------------------------------------------------------------------
# 子进程：真实入口真的走客户端分支
# ---------------------------------------------------------------------------

def _isolated_env(tmp_path: Path) -> dict[str, str]:
    """把 XDG 目录全部指到 tmp_path，别碰用户真实目录。"""
    env = {**os.environ, "PYTHONPATH": str(SRC_ROOT)}
    for var in ("XDG_RUNTIME_DIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME",
                "XDG_DATA_HOME", "XDG_STATE_HOME"):
        env[var] = str(tmp_path / var.lower())
    return env


@pytest.mark.parametrize(
    ("module", "argv"),
    [
        ("albuswall", ["ping"]),               # __main__ 的客户端分支
        ("albuswall.cli.cli", ["ping"]),       # 客户端模块自己也能跑
    ],
)
def test_python_dash_m_with_an_argument_uses_the_client(
        tmp_path, module: str, argv: list[str],
):
    result = subprocess.run(
        [sys.executable, "-m", module, *argv],
        cwd=REPO_ROOT,
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == int(ExitCode.ERROR), result.stderr
    assert "no running instance" in result.stderr


@pytest.mark.parametrize(
    "argv",
    [
        ["--cli", "help"],       # 开关摘掉 → 本地 help，不需要实例
        ["--cli"],               # 空命令 → 帮助
    ],
)
def test_python_dash_m_cli_flag_prints_help_without_an_instance(tmp_path, argv):
    result = subprocess.run(
        [sys.executable, "-m", "albuswall", *argv],
        cwd=REPO_ROOT,
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    # 默认输出给人看（``key: value`` 对齐块），JSON 要显式 ``--json``
    assert "commands" in result.stdout
    assert "help" in result.stdout


def test_python_dash_m_conflicting_flags_exit_64(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "albuswall", "--cli", "--main"],
        cwd=REPO_ROOT,
        env=_isolated_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 64, result.stderr
    assert "conflicting entry flags" in result.stderr
