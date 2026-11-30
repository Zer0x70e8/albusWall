# test_service: server-side command methods and the round trip to a real instance.

"""服务端这一层把 ``ConfigSettingsService`` 包成 ``config.*``，客户端经
``cli.remote`` 转发过来。分两段钉住：

* **方法层**（不起套接字）：``build_methods`` 组装方法表、``_config`` 的七个
  命令各自读写正确、参数缺失报 ``bad_request``、配置类异常原样翻成
  ``IpcRemoteError``（code / exit_code 一起走）；
* **整条链路**（真端点）：把平台目录指到 ``tmp_path``，用 ``registry_cli`` +
  ``Application`` 钩子起一个真实例，然后 ``cli.main(["config", "list"])`` 真的
  连上去、拿到 JSON、正常退出；出错时（未知设置项）退出码跟服务端走。

整条链路的用例把 ``XDG_RUNTIME_DIR`` 指到 tmp，不碰用户真实的运行时目录；
``Application.on_*`` 是全局的，用 autouse fixture 还原。
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

import albuswall.cli.cli as cli
from albuswall.cli._config import (
    config_get,
    config_methods,
    config_set,
    setting_view,
)
from albuswall.cli._service import CliService, build_methods, build_service
from albuswall.cli.bootstrap import CLI_SERVICE_KEY, registry_cli
from albuswall.cli.errors import BadRequest
from albuswall.cli.remote import REMOTE_COMMANDS
from albuswall.configue import registry_config, setup_config
from albuswall.core import Container, ExitCode, hooks_map
from albuswall.infrastructure.ipc import IpcRemoteError
from albuswall.service.config_settings import (
    ConfigSettingsService,
    UnknownSetting,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

_HOOK_NAMES = ("init", "loop", "exit")


@pytest.fixture(autouse=True)
def clean_app_hooks() -> Iterator[None]:
    saved = {name: list(hooks_map[name]) for name in _HOOK_NAMES}
    yield
    for name, hooks in saved.items():
        hooks_map[name][:] = hooks


@pytest.fixture
def config_container(tmp_path) -> Container:
    """一个装好配置门面的容器（相当于 ``main._boot`` 的前两个阶段）。"""
    container = Container()
    registry_config(
        container,
        config_dir=tmp_path / "config",
        cache_dir=tmp_path / "cache",
    )
    setup_config(container)
    return container


@pytest.fixture
def settings(config_container) -> ConfigSettingsService:
    return ConfigSettingsService(config_container.require("configue"))


# ---------------------------------------------------------------------------
# 方法表
# ---------------------------------------------------------------------------

def test_build_methods_without_a_facade_has_only_help_and_version():
    assert sorted(build_methods()) == ["help", "version"]


def test_build_methods_with_a_facade_adds_every_config_command(settings):
    methods = build_methods(settings)
    assert set(REMOTE_COMMANDS) <= set(methods)
    assert "help" in methods and "version" in methods


def test_help_lists_every_mounted_method(settings):
    methods = build_methods(settings)
    result = methods["help"]({})
    assert result["methods"] == sorted(methods)
    assert "config.list" in result["methods"]


def test_build_service_picks_up_the_facade(config_container):
    service: CliService = build_service(config_container)
    assert "config.list" in service.methods


def test_build_service_without_a_facade_only_has_help_and_version():
    service = CliService()
    assert service.methods == ("help", "version")


# ---------------------------------------------------------------------------
# config.* 命令（ConfigSettingsService 的用法）
# ---------------------------------------------------------------------------

def test_config_list_covers_the_path_items(settings):
    methods = config_methods(settings)
    result = methods["config.list"]({"args": [], "kwargs": {}})

    names = [item["name"] for item in result["items"]]
    assert "path.cache" in names
    assert result["count"] == len(result["items"])
    assert result["namespace"] == "all"


def test_config_get_returns_a_json_view(settings):
    row = config_get(settings, {"args": ["path.cache"], "kwargs": {}})
    assert row["name"] == "path.cache"
    assert row["type"] == "Path"
    assert isinstance(row["value"], str)              # Path 已转字符串
    assert row["namespace"] == "default"


def test_config_set_marks_dirty_then_flush_writes_it(config_container, settings, tmp_path):
    methods = config_methods(settings)

    updated = methods["config.set"](
        {"args": ["path.cache", str(tmp_path / "cache2")], "kwargs": {}},
    )
    assert updated["setting"]["dirty"] is True
    assert updated["pending"] == 1
    assert "config.flush" in updated["note"]

    status = methods["config.status"]({"args": [], "kwargs": {}})
    assert status["pending"] == 1
    assert status["dirty"][0]["name"] == "path.cache"

    flushed = methods["config.flush"]({"args": [], "kwargs": {}})
    assert flushed["pending"] == 0
    assert flushed["total"] >= 1
    written = (Path(config_container.require("config_spec").namespace.base_dir)
               / "config.ini")
    assert written.is_file()


def test_config_reset_restores_the_declared_default(settings):
    methods = config_methods(settings)
    original = config_get(settings, {"args": ["path.log"], "kwargs": {}})["value"]

    methods["config.set"]({"args": ["path.log", "/tmp/elsewhere"], "kwargs": {}})
    reset = methods["config.reset"]({"args": ["path.log"], "kwargs": {}})

    assert reset["setting"]["value"] == original
    # 仍是一行「脏」数据：内存里已是默认值，但还没写回文件。
    assert reset["setting"]["dirty"] is True


def test_config_files_reports_absolute_paths(settings):
    result = config_methods(settings)["config.files"]({"args": [], "kwargs": {}})
    paths = [row["path"] for row in result["files"]]
    assert paths and all(Path(path).is_absolute() for path in paths)


def test_config_unknown_setting_raises_the_shared_error(settings):
    with pytest.raises(UnknownSetting):
        config_get(settings, {"args": ["nope.nope"], "kwargs": {}})


def test_config_set_needs_a_value(settings):
    with pytest.raises(BadRequest, match="missing argument: value"):
        config_set(settings, {"args": ["path.cache"], "kwargs": {}})


def test_setting_view_is_json_ready(settings):
    view = setting_view(settings.get("path.cache"))
    assert set(view) >= {"name", "namespace", "file", "type", "value", "dirty"}


def test_service_translates_config_errors_to_remote_errors(settings):
    service = CliService(methods=build_methods(settings))

    with pytest.raises(IpcRemoteError) as caught:
        service({"method": "config.get", "params": {"args": ["nope"], "kwargs": {}}})

    assert caught.value.code == "config_setting_unknown"
    assert caught.value.exit_code == int(ExitCode.USAGE_ERROR)


def test_service_rejects_a_missing_method(settings):
    service = CliService(methods=build_methods(settings))
    with pytest.raises(IpcRemoteError) as caught:
        service({"params": {}})
    assert caught.value.code == "bad_request"


# ---------------------------------------------------------------------------
# 整条链路：客户端 → 真实端点 → 服务端 → 配置门面
# ---------------------------------------------------------------------------

@pytest.fixture
def instance(tmp_path, monkeypatch, config_container):
    """起一个真实例（端点 + handler），用例结束按 exit 钩子收掉。"""
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))

    marks = {name: len(hooks_map[name]) for name in _HOOK_NAMES}
    registry_cli(config_container)                    # 平台端点 + 自动 authkey
    for hook in list(hooks_map["init"])[marks["init"]:]:
        hook()
    for hook in list(hooks_map["loop"])[marks["loop"]:]:
        hook(object())
    try:
        yield config_container.require(CLI_SERVICE_KEY)
    finally:
        for hook in list(hooks_map["exit"])[marks["exit"]:]:
            hook()


def test_config_list_end_to_end(instance, capsys):
    result = cli.main(["config", "list", "--namespace=default"])

    assert result == ExitCode.OK
    out = capsys.readouterr().out
    assert '"path.cache"' in out
    assert '"loaded"' in out


def test_config_set_status_flush_end_to_end(instance, capsys):
    assert cli.main(["config", "set", "path.cache", "/tmp/e2e-cache"]) == ExitCode.OK
    assert cli.main(["config", "status"]) == ExitCode.OK
    assert cli.main(["config", "flush"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert '"pending": 1' in out
    assert '"pending": 0' in out
    assert '"total": 1' in out or '"total": 2' in out


def test_config_error_exit_code_comes_from_the_instance(instance, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["config", "get", "nope.nope"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR) == 64
    assert "unknown setting" in capsys.readouterr().err


def test_unknown_remote_command_reports_unknown_command(instance, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["config", "nope"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR)
    assert "unknown method" in capsys.readouterr().err
