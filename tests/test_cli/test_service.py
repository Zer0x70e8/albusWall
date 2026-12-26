# test_service: server-side command methods and the round trip to a real instance.

"""``config.*`` 是**普通业务域**：注册在 ``cli.command`` 的注册表里，与
``album.*`` / ``source.*`` 走同一条分派通路。分两段钉住：

* **方法层**（不起套接字）：``_build_registry`` 装配出的注册表经
  ``CliService`` 分派——七个命令各自读写正确、参数缺失报 ``command_bad_request``、
  配置类异常原样翻成 ``IpcRemoteError``（code / exit_code 一起走）；
* **整条链路**（真端点）：把平台目录指到 ``tmp_path``，用 ``registry_cli`` +
  ``Application`` 钩子起一个真实例，然后 ``cli.main(["config", "list"])`` 真的
  连上去、拿到结果（默认人读格式，``--json`` 才给 JSON）、正常退出；出错时
  （未知设置项）退出码跟服务端走。

整条链路的用例把 ``XDG_RUNTIME_DIR`` 指到 tmp，不碰用户真实的运行时目录；
``Application.on_*`` 是全局的，用 autouse fixture 还原。
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import cast

import pytest

import albuswall.cli.cli as cli
import albuswall.log.bootstrap          # noqa: F401 - ``[log]`` 段的声明（下面要用）
from albuswall.cli._service import CliService, build_methods, build_service
from albuswall.cli.bootstrap import CLI_SERVICE_KEY, mount_cli, registry_cli
from albuswall.cli.command import CommandRegistry
from albuswall.cli.commands.config import setting_view
from albuswall.configue import DefaultNamespace, registry_config, setup_config
from albuswall.core import Application, Container, ExitCode, hooks_map
from albuswall.infrastructure.ipc import IpcRemoteError
from albuswall.service.config_settings import ConfigSettingsService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

_HOOK_NAMES = ("init", "loop", "exit")


@pytest.fixture(autouse=True)
def clean_app_hooks() -> Iterator[None]:
    saved = {name: list(hooks_map[name]) for name in _HOOK_NAMES}
    yield
    for name, hooks in saved.items():
        hooks_map[name][:] = hooks


#: 收集期抄下来的**真实声明**（行 + 条目 + id 序列，不含运行期的值）。
#:
#: ``tests/conftest.py`` 的 ``clean_default_namespace`` 每个用例前都会清空全局命名
#: 空间（单测自己声明就行），而 ``@configclass`` 只在模块 import 时登记一次 ——
#: 想测真实声明（``[log]`` / ``[thumbnail]`` / ``[task]`` 那几项）就得先抄一份，
#: 用例里并回去。与 ``tests/test_bootstrap.py`` 的 ``snapshot_declarations`` 是
#: 同一个理由；抄一份而不是跨模块 import，测试模块之间不互相依赖。
_DECLARED: dict = {
    "files": dict(DefaultNamespace.files),
    "config_items": dict(DefaultNamespace.config_items),
    "item_choices": dict(DefaultNamespace.item_choices),
    "file_id": DefaultNamespace.file_ids.current,
}


@pytest.fixture
def declared_rows() -> Iterator[None]:
    """把收集期抄下的真实声明并回（``clean_default_namespace`` 已经清过一遍）。

    只**并**不覆盖：``registry_config`` / ``setup_config`` 之后补登记的行照样在。
    ``file_ids`` 只往前推 —— 回退会让新文件拿到被占用过的 id。
    """
    DefaultNamespace.files.update(_DECLARED["files"])
    DefaultNamespace.config_items.update(_DECLARED["config_items"])
    DefaultNamespace.item_choices.update(_DECLARED["item_choices"])
    DefaultNamespace.file_ids.current = max(
        DefaultNamespace.file_ids.current, _DECLARED["file_id"])
    yield


@pytest.fixture
def config_container(tmp_path) -> Container:
    """一个装好配置门面的容器（相当于 ``entry.main._boot`` 的前两个阶段）。"""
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
# 注册表：config 是一个普通业务域
# ---------------------------------------------------------------------------

@pytest.fixture
def registry(config_container) -> CommandRegistry:
    """``config.*`` 装配进注册表（与 album/asset 同一条路）。"""
    from albuswall.cli._service import _build_registry

    built = _build_registry(config_container)
    assert built is not None
    return built


@pytest.fixture
def service(registry) -> CliService:
    return CliService(methods={}, registry=registry)


def _call(service: CliService, method: str, *args, **kwargs) -> object:
    return service({"method": method, "params": {"args": list(args),
                                                 "kwargs": dict(kwargs)}})


def test_build_methods_is_help_and_version_only():
    assert sorted(build_methods()) == ["help", "version"]


def test_help_lists_the_registry_commands(registry):
    """``help`` 是「这个实例能做什么」的唯一入口：注册表里的命令也要列。"""
    result = build_methods(registry)["help"]({})
    assert "help" in result["methods"] and "version" in result["methods"]
    assert "config.list" in result["methods"]
    assert "config" in result["methods"]         # 命名空间入口


def test_mount_assembles_the_registry(config_container):
    """工厂给的是空壳；``mount`` 才装配（loop 阶段、服务都在容器里时）。"""
    service: CliService = build_service(config_container)
    assert service.registry is None

    registry = service.mount(config_container)
    assert service.registry is registry
    assert "config.list" in registry.names(
        include_hidden=True, subject=frozenset({"admin"}),
    )


def test_mount_on_an_empty_container_skips_the_domains_that_need_services():
    """空容器：能自给自足的域（keymap / ui）在，依赖业务的域与 config 不在。"""
    service = build_service(Container())
    assert service.methods == ("help", "version")
    names = set(service.mount(Container()).names(
        include_hidden=True, subject=frozenset({"admin"}),
    ))
    assert not {"config", "album.list", "source.list"} & names
    assert {"keymap", "ui.state"} <= names


def test_the_domain_entry_forwards_to_the_leaf(service):
    """``albuswall config list`` → ``config`` 入口 → ``config.list``。"""
    result = _call(service, "config", "list")
    assert "items" in result


def test_config_list_covers_the_path_items(service):
    result = _call(service, "config.list")

    names = [item["name"] for item in result["items"]]
    assert "path.cache" in names
    assert result["count"] == len(result["items"])
    assert result["namespace"] == "all"


def test_config_get_returns_a_json_view(service):
    row = _call(service, "config.get", "path.cache")
    assert row["name"] == "path.cache"
    assert row["type"] == "Path"
    assert isinstance(row["value"], str)              # Path 已转字符串
    assert row["namespace"] == "default"


def test_config_get_rejects_a_bad_namespace(service):
    with pytest.raises(IpcRemoteError) as caught:
        _call(service, "config.get", "path.cache", namespace="")
    assert caught.value.code == "command_bad_request"
    assert caught.value.exit_code == int(ExitCode.USAGE_ERROR)


def test_config_set_marks_dirty_then_flush_writes_it(
        config_container, service, tmp_path,
):
    updated = _call(
        service, "config.set", "path.cache", str(tmp_path / "cache2"),
    )
    assert updated["setting"]["dirty"] is True
    assert updated["pending"] == 1
    assert "config.flush" in updated["note"]

    status = _call(service, "config.status")
    assert status["pending"] == 1
    assert status["dirty"][0]["name"] == "path.cache"

    flushed = _call(service, "config.flush")
    assert flushed["pending"] == 0
    assert flushed["total"] >= 1
    written = (Path(config_container.require("config_spec").namespace.base_dir)
               / "config.ini")
    assert written.is_file()


def test_config_reset_restores_the_declared_default(service):
    """「恢复默认」= 让文件里不再有这一行：没有配置就取默认。"""
    original = _call(service, "config.get", "path.log")["value"]

    _call(service, "config.set", "path.log", "/tmp/elsewhere")
    reset = _call(service, "config.reset", "path.log")

    assert reset["setting"]["value"] == original
    # 仍是一行「脏」数据：内存里已是默认值，但还没写回文件。
    assert reset["setting"]["dirty"] is True
    assert reset["setting"]["deleted"] is True


def test_config_unset_asks_for_the_entry_to_leave_the_file(service):
    """``config.unset`` 与 set/reset 同一条承诺：只改内存、标脏、等 flush。"""
    updated = _call(service, "config.unset", "path.temp")

    assert updated["setting"]["deleted"] is True
    assert updated["setting"]["dirty"] is True
    assert updated["pending"] == 1

    status = _call(service, "config.status")
    assert status["pending"] == 1
    assert status["dirty"][0]["deleted"] is True
    assert status["dirty"][0]["value"] is None       # 删除没有"值"

    flushed = _call(service, "config.flush")
    assert flushed["pending"] == 0
    row = _call(service, "config.get", "path.temp")
    assert row["dirty"] is False
    assert row["deleted"] is True


def test_config_unset_of_an_unknown_setting_is_a_usage_error(service):
    with pytest.raises(IpcRemoteError) as caught:
        _call(service, "config.unset", "nope.nothing")

    assert caught.value.code == "config_setting_unknown"
    assert caught.value.exit_code == int(ExitCode.USAGE_ERROR)


def test_set_after_unset_writes_the_value_back(service):
    """删掉的只是一行文件内容，声明还在：``set`` 照样能把它写回去。"""
    _call(service, "config.unset", "path.temp")
    restored = _call(service, "config.set", "path.temp", "/tmp/tmps")

    assert restored["setting"]["deleted"] is False
    assert restored["setting"]["value"] == "/tmp/tmps"


def test_config_files_reports_absolute_paths(service):
    result = _call(service, "config.files")
    paths = [row["path"] for row in result["files"]]
    assert paths and all(Path(path).is_absolute() for path in paths)


def test_config_set_needs_a_value(service):
    with pytest.raises(IpcRemoteError) as caught:
        _call(service, "config.set", "path.cache")
    assert caught.value.code == "bad_args"
    assert caught.value.exit_code == int(ExitCode.USAGE_ERROR)


def test_setting_view_is_json_ready(settings):
    view = setting_view(settings.get("path.cache"))
    assert set(view) >= {"name", "namespace", "file", "type", "value", "dirty"}


# ---------------------------------------------------------------------------
# 写：注解是**文本**的那几项（``from __future__ import annotations`` 的模块）
# ---------------------------------------------------------------------------
# 这些声明的注解在运行时是一段文本（``'int | None'`` / ``'Dict[str, int]'``），
# 配置器过去只按名字查转换器，于是"读得回、写不回"。这里钉住修好之后的事实：
# 文本写法的复合注解与对象写法是同一种语义，任何 API 都写得进去。

@pytest.mark.parametrize(("name", "text", "expected"), [
    ("thumbnail.specs", '{"small": 96}', {"small": 96}),
    ("thumbnail.xdg_spec_map", '{"small": "normal"}', {"small": "normal"}),
    ("source_trash.session_marker_path", "/tmp/marker", "/tmp/marker"),
    ("source_trash.xdg_compat", "false", False),
    ("task.max_concurrency", "8", 8),
])
def test_a_text_annotation_is_writable(declared_rows, settings, name, text,
                                       expected):
    assert settings.set(name, text).value == expected


def test_the_log_level_row_is_writable_and_takes_effect_now(
        declared_rows, settings):
    """``[log] level``：``conf.ini`` 承诺"运行期改了立即生效"。"""
    import logging

    app_logger = logging.getLogger("albuswall")
    before = app_logger.level
    try:
        assert settings.set("log.level", "DEBUG").value == "DEBUG"
        assert app_logger.level == logging.DEBUG

        settings.reset("log.level")
        assert app_logger.level == before          # 撤掉覆盖，回到原样
    finally:
        app_logger.setLevel(before)


def test_resetting_an_optional_row_deletes_the_line(
        declared_rows, settings, config_container):
    """``reset`` 不写回默认值，而是把那一行删掉 —— 文件里不留冗余配置。

    P1 的老问题（``reset`` 写出 ``level = None``，下次启动把 ``"None"`` 当级别）
    因此不存在了：可选行恢复默认时，文件里连键都没有，读回来自然是"没设"。
    """
    path = (Path(config_container.require("config_spec").namespace.base_dir)
            / "config.ini")
    settings.set("task.max_concurrency", "4")
    settings.flush()
    assert "max_concurrency = 4" in path.read_text(encoding="utf-8")

    settings.reset("task.max_concurrency")
    settings.flush()

    written = path.read_text(encoding="utf-8")
    assert "max_concurrency" not in written
    assert settings.get("task.max_concurrency").value is None   # 声明的默认值
    assert settings.get("task.max_concurrency").deleted is True


def test_resetting_the_default_of_path_rows_keeps_the_value_readable(
        service, config_container):
    """``path.*``：删掉用户那一行之后读到的仍是声明的默认值（八个平台目录）。"""
    original = _call(service, "config.get", "path.cache")["value"]
    _call(service, "config.set", "path.cache", "/tmp/elsewhere")
    _call(service, "config.flush")
    _call(service, "config.reset", "path.cache")
    flushed = _call(service, "config.flush")

    assert flushed["pending"] == 0
    row = _call(service, "config.get", "path.cache")
    assert row["value"] == original
    assert row["deleted"] is True
    assert row["dirty"] is False
    written = (Path(config_container.require("config_spec").namespace.base_dir)
               / "config.ini")
    assert "elsewhere" not in written.read_text(encoding="utf-8")


def test_service_translates_config_errors_to_remote_errors(service):
    """业务异常自带 code / exit_code：``CliService`` 原样转发，不另建映射表。"""
    with pytest.raises(IpcRemoteError) as caught:
        _call(service, "config.get", "nope.nope")

    assert caught.value.code == "config_setting_unknown"
    assert caught.value.exit_code == int(ExitCode.USAGE_ERROR)


def test_service_rejects_a_request_without_a_method(service):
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
    # 与 ``plugins.cli`` 的 ``start()`` 等价：loop 阶段装配命令表并挂 handler
    hooks_map["loop"].append(lambda _app: mount_cli(config_container))
    for hook in list(hooks_map["init"])[marks["init"]:]:
        hook()
    for hook in list(hooks_map["loop"])[marks["loop"]:]:
        # loop 钩子收 ``Application``，但这里只关心它的副作用（业务面上线），
        # 不起真 Application：给一个占位对象顶上。
        hook(cast(Application, object()))
    try:
        yield config_container.require(CLI_SERVICE_KEY)
    finally:
        for hook in list(hooks_map["exit"])[marks["exit"]:]:
            hook()


def test_config_list_end_to_end(instance, capsys):
    """默认人读格式：顶层 ``key: value``，``items`` 是同构 dict → 缩进子表。"""
    result = cli.main(["config", "list", "--namespace=default"])

    assert result == ExitCode.OK
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("namespace: default")
    assert lines[1].startswith("count")
    assert lines[2] == "items:"
    assert lines[3].split()[:3] == ["name", "namespace", "file"]
    assert lines[4].startswith("  ----")         # 子表的分隔行
    assert any("path.cache" in line for line in lines[5:])


def test_config_list_json_end_to_end(instance, capsys):
    """``--json`` 给脚本看：``--json`` 本身不会转发给实例（否则会变成
    ``config.list`` 的意外参数）。"""
    result = cli.main(["config", "list", "--namespace=default", "--json"])

    assert result == ExitCode.OK
    payload = json.loads(capsys.readouterr().out)
    assert payload["namespace"] == "default"
    assert "path.cache" in [item["name"] for item in payload["items"]]


def test_config_set_status_flush_end_to_end(instance, capsys):
    assert cli.main(
        ["config", "set", "path.cache", "/tmp/e2e-cache", "--json"],
    ) == ExitCode.OK
    assert cli.main(["config", "status", "--json"]) == ExitCode.OK
    assert cli.main(["config", "flush", "--json"]) == ExitCode.OK

    out = capsys.readouterr().out
    assert '"pending": 1' in out
    assert '"pending": 0' in out
    assert '"total": 1' in out or '"total": 2' in out


def test_config_error_exit_code_comes_from_the_instance(instance, capsys):
    with pytest.raises(SystemExit) as caught:
        cli.main(["config", "get", "nope.nope"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR) == 64
    assert "unknown setting" in capsys.readouterr().err


def test_unknown_subcommand_reports_unknown_command(instance, capsys):
    """``config nope`` → 命名空间入口报错，指到 ``config.nope``（用法错误 64）。"""
    with pytest.raises(SystemExit) as caught:
        cli.main(["config", "nope"])

    assert caught.value.code == int(ExitCode.USAGE_ERROR)
    assert "config.nope" in capsys.readouterr().err


def test_reset_value_writes_the_declared_default_as_the_current_value(
        settings, config_container):
    """重设：值回到默认，但这一行仍是普通配置（``deleted`` 为 False）。

    与 :meth:`reset`（设置为默认、写回时删掉那一行）正好相反：这里写回的就是
    声明默认值的原文，文件里照样有一行。
    """
    original = settings.get("path.cache").value
    settings.set("path.cache", "/tmp/elsewhere")
    settings.flush()

    reset = settings.reset_value("path.cache")

    assert reset.value == original
    assert reset.deleted is False
    assert reset.dirty is True

    settings.flush()
    row = settings.get("path.cache")
    assert row.deleted is False
    assert row.dirty is False
    path = (Path(config_container.require("config_spec").namespace.base_dir)
            / "config.ini")
    assert "elsewhere" not in path.read_text(encoding="utf-8")


def test_reset_value_needs_a_declared_default(settings, config_container):
    """没有默认值就无从"取默认"：明确报错，而不是写一个空值。"""
    from albuswall.configue import ConfigItem, register_item

    namespace = config_container.require("configue").get_namespace("default")
    register_item(
        namespace,
        ConfigItem(path=("nodefault", "value"), file="config.ini", annotation=str),
    )

    with pytest.raises(Exception) as caught:      # InvalidSettingValue
        settings.reset_value("nodefault.value")

    assert "no declared default" in str(caught.value)
