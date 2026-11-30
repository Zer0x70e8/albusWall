# test_settings_commands: the ``config.*`` settings CLI over a real config.ini.

"""设置命令子包的行为测试：装配方式与 ``main._boot`` 一致。

``registry_config`` + ``setup_config`` 把门面装进容器，``handlers.setup`` 注册
全部命令，``CommandService``（挂上 ``dispatch_errors.translate``）当入口——即
``albusctl config ...`` 走的那条路，只是绕过了 IPC 传输。

覆盖三条契约：

* **命令面**：``config`` 是命名空间，七条子命令各自注册且互相不重名；
* **落盘语义**：``set`` / ``reset`` 只改内存（文件逐字节不变），``flush`` 只写脏
  行（注释与未改内容保留），``status`` 是"还有什么没落盘"的唯一出口；
* **错误协议**：项名不认识 / 值转换失败 / 命名空间拼错，各自带正确的 ``code`` 与
  ``exit_code``——这是翻译表存在的理由，``albusctl`` 按 ``exit_code`` 退出；
* **两种输出**：默认与 ``--json`` 都是 JSON（``json.dumps`` 得通），``--human``
  换成排好版的文本，两者互斥（一起给 = ``bad_args`` / 64），且**互斥校验在动状态
  之前**——``config.set --human --json`` 不会先写一半内存；
* **``-h`` / ``-j``**：经 ``command.argv`` 与 ``Param.short`` 归一到 ``human`` /
  ``json``，不需要 handler 认识短名字。
"""

import json

import pytest

from albuswall.command import CommandRegistry
from albuswall.command.argv import parse_argv
from albuswall.configue import ConfigItem, DefaultNamespace, register_item
from albuswall.configue.bootstrap import registry_config, setup_config
from albuswall.core import Container, ExitCode
from albuswall.service.command.dispatch_errors import translate
from albuswall.service.command.exceptions import (
    ArgumentBindingError,
    DispatchError,
)
from albuswall.service.command.handlers import setup as setup_handlers
from albuswall.service.command.service import CommandService
from albuswall.service.config_settings import ConfigSettingsService

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 本子包必须注册的命令（少一条或多一条都说明命令面变了）。
COMMANDS = (
    "config.files", "config.flush", "config.get", "config.list",
    "config.reset", "config.set", "config.status",
)


@pytest.fixture
def cli(tmp_path):
    """(命令服务, config.ini 的真实路径)：门面与命令都按 ``_boot`` 的顺序装好。"""
    container = Container()
    registry_config(
        container,
        config_dir=tmp_path / "config",
        cache_dir=tmp_path / "cache",
    )
    facade = setup_config(container)          # 播种 + 读取，写进容器的 configue 键
    container.set("config_settings", ConfigSettingsService(facade))

    registry = CommandRegistry()
    setup_handlers(registry, container)       # 即 MODULES 里的 builtin + config
    service = CommandService(registry, exception_translator=translate)
    return service, tmp_path / "config" / "config.ini"


# ===========================================================================
# 命令面
# ===========================================================================

def test_config_is_a_namespace_with_its_subcommands(cli):
    service, _ = cli
    registry = service.registry

    node = registry.get("config")
    assert node is not None and node.func is None      # 纯命名空间
    assert node.help                                  # 有面向用户的说明
    assert set(registry.get("config").children) == set(COMMANDS)


def test_every_settings_command_is_public(cli):
    """CLI 不发送 subject（匿名），带 groups 的命令它根本执行不了。"""
    service, _ = cli
    for path in COMMANDS:
        cmd = service.registry.get(path)
        assert not cmd.groups, f"{path} 必须公开，否则 albusctl 用不了"
        assert not cmd.pass_raw, f"{path} 是业务命令，必须用 Param 声明参数"


def test_every_settings_command_declares_the_output_pair(cli):
    """``--json`` / ``--human`` 是成对出现的：漏一个就没有默认值可回退。"""
    service, _ = cli
    for path in COMMANDS:
        params = {p.name: p for p in service.registry.get(path).params}
        assert {"human", "json"} <= set(params), f"{path} 缺输出开关"
        assert params["human"].short == "h"
        assert params["json"].short == "j"
        assert params["human"].default is False       # 两个都不给 → JSON
        assert params["json"].default is False


# ===========================================================================
# 读
# ===========================================================================

def test_list_reports_settings_with_declared_types(cli):
    service, _ = cli
    result = service.execute("config.list", [], {})

    assert result["count"] == len(result["items"]) > 0
    by_name = {row["name"]: row for row in result["items"]}
    # ``path.cache`` 是 declare_config 声明的项：有默认值、类型是 Path。
    assert by_name["path.cache"]["type"] == "Path"
    assert by_name["path.cache"]["has_default"] is True
    # ``ui.theme`` 只活在文件里：没有声明默认值。
    assert by_name["ui.theme"]["value"] == "default"
    assert by_name["ui.theme"]["has_default"] is False
    assert by_name["ui.theme"]["dirty"] is False
    # 响应要能原样过 IPC：json.dumps 不允许 Path / tuple 混进来。
    json.dumps(result)


def test_get_reads_the_resolved_value(cli):
    service, _ = cli
    row = service.execute("config.get", ["ui.theme"], {})

    assert row["name"] == "ui.theme"
    assert row["namespace"] == "default"
    assert row["file"] == "config.ini"
    assert row["value"] == "default"


def test_get_rejects_an_unknown_name(cli):
    service, _ = cli
    with pytest.raises(DispatchError) as excinfo:
        service.execute("config.get", ["ui.nope"], {})

    assert excinfo.value.code == "config_setting_unknown"


def test_files_reports_the_editable_absolute_path(cli):
    service, config_ini = cli
    result = service.execute("config.files", [], {})
    rows = {row["file"]: row for row in result["files"]}

    assert rows["config.ini"]["namespace"] == "default"
    assert rows["config.ini"]["path"] == str(config_ini)
    assert rows["config.ini"]["loaded"] is True


# ===========================================================================
# 写：内存 → 落盘
# ===========================================================================

def test_set_is_memory_only_until_flush(cli):
    service, config_ini = cli
    before = config_ini.read_text(encoding="utf-8")

    result = service.execute("config.set", ["ui.theme", "dark"], {})
    assert result["setting"]["value"] == "dark"
    assert result["setting"]["dirty"] is True
    assert result["pending"] == 1
    assert "自动落盘" in result["note"]
    # 只改内存：文件逐字节不变。
    assert config_ini.read_text(encoding="utf-8") == before

    status = service.execute("config.status", [], {})
    assert status["pending"] == 1
    assert status["dirty"] == [{
        "namespace": "default", "name": "ui.theme",
        "file": "config.ini", "value": "dark",
    }]
    assert "自动写回" in status["note"]

    flushed = service.execute("config.flush", [], {})
    assert flushed["total"] == 1
    assert flushed["written"]["default"] == 1
    assert flushed["pending"] == 0
    # 写回是合并：只有这一行变，注释与其它值原样保留。
    after = config_ini.read_text(encoding="utf-8")
    assert "theme = dark" in after
    assert "albuswall configuration file" in after   # 文件头注释还在
    assert service.execute("config.status", [], {})["pending"] == 0


def test_flush_with_nothing_dirty_does_not_touch_the_file(cli):
    service, config_ini = cli
    before = config_ini.read_text(encoding="utf-8")

    result = service.execute("config.flush", [], {})

    assert result["total"] == 0
    assert "未触碰" in result["note"]
    assert config_ini.read_text(encoding="utf-8") == before


def test_set_converts_to_the_declared_type(cli):
    """``path.cache`` 声明成 Path：写进去的是 Path，回来的视图是字符串。"""
    service, _ = cli
    result = service.execute("config.set", ["path.cache", "/tmp/elsewhere"], {})

    assert result["setting"]["type"] == "Path"
    assert result["setting"]["value"] == "/tmp/elsewhere"


def test_reset_restores_the_declared_default(cli):
    service, _ = cli
    original = service.execute("config.get", ["path.cache"], {})["default"]

    service.execute("config.set", ["path.cache", "/tmp/elsewhere"], {})
    result = service.execute("config.reset", ["path.cache"], {})

    assert result["setting"]["value"] == original
    assert result["setting"]["dirty"] is True


def test_reset_refuses_a_setting_without_a_default(cli):
    """``ui.theme`` 是文件里读出来的，没有"默认"可恢复。"""
    service, _ = cli
    with pytest.raises(DispatchError) as excinfo:
        service.execute("config.reset", ["ui.theme"], {})

    assert excinfo.value.code == "config_setting_invalid"
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR


# ===========================================================================
# 错误协议：code / exit_code 由服务层声明，翻译表原样带出
# ===========================================================================

def test_unknown_setting_keeps_its_protocol_code(cli):
    service, _ = cli
    with pytest.raises(DispatchError) as excinfo:
        service.execute("config.set", ["nope.nothing", "x"], {})

    assert excinfo.value.code == "config_setting_unknown"
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert "config.list" in str(excinfo.value)      # 消息里给出下一步


def test_bad_value_is_reported_at_set_time(cli):
    """转换失败当场报错，而不是把读不回的文本塞进文件。"""
    service, config_ini = cli
    # 播种的配置项全是 str / Path，两种都能吃下任何值；声明一个 int 项来验证
    # 「按注解转换」这条路径（装配代码注册项与命令层无关）。
    register_item(
        DefaultNamespace,
        ConfigItem(path=("ui", "limit"), file="config.ini", annotation=int),
    )
    before = config_ini.read_text(encoding="utf-8")

    assert service.execute(
        "config.set", ["ui.limit", "10"], {},
    )["setting"]["value"] == 10                # 文本按 int 转换

    with pytest.raises(DispatchError) as excinfo:
        service.execute("config.set", ["ui.limit", "not-a-number"], {})

    assert excinfo.value.code == "config_setting_invalid"
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert config_ini.read_text(encoding="utf-8") == before


def test_unknown_namespace_is_a_usage_error(cli):
    service, _ = cli
    with pytest.raises(ArgumentBindingError) as excinfo:
        service.execute("config.get", ["ui.theme"], {"namespace": "bogus"})

    assert excinfo.value.code == "bad_args"
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR


# ===========================================================================
# --human：IPC 把 str 原样带回，文本由服务端排版
# ===========================================================================

@pytest.mark.parametrize(
    ("path", "args", "expect"),
    [
        ("config.list", [], ("NAME", "ui.theme", "[default]")),
        ("config.get", ["ui.theme"], ("ui.theme", "当前值", "已从文件读取")),
        ("config.files", [], ("NAMESPACE", "config.ini")),
        ("config.status", [], ("没有待落盘的改动", "提示:")),
    ],
)
def test_human_switches_to_text(cli, path, args, expect):
    service, _ = cli
    text = service.execute(path, args, {"human": True})

    assert isinstance(text, str)
    for needle in expect:
        assert needle in text
    assert "{" not in text.split("\n")[0]      # 不是被 str 化过的 JSON


def test_human_write_commands_report_the_pending_state(cli):
    service, config_ini = cli

    text = service.execute("config.set", ["ui.theme", "dark"], {"human": True})
    assert "ui.theme = dark" in text
    assert "待落盘: 1 项" in text
    assert "自动落盘" in text

    flushed = service.execute("config.flush", [], {"human": True})
    assert "已写回 1 项" in flushed
    assert "剩余待落盘: 0 项" in flushed

    # 没有脏行时 flush 只给一句说明，且确实没碰文件。
    before = config_ini.read_text(encoding="utf-8")
    assert "没有待落盘的改动" in service.execute("config.flush", [], {"human": True})
    assert config_ini.read_text(encoding="utf-8") == before


def test_short_h_is_the_same_switch(cli):
    """``-h`` 在子命令参数位上是 ``--human``；顶层 ``albusctl -h`` 仍是帮助。"""
    service, _ = cli
    parsed = parse_argv(["config.list", "-h"])

    assert parsed.cmd == "config.list"
    assert parsed.kwargs == {"h": True}
    assert isinstance(
        service.execute(parsed.cmd, parsed.args, parsed.kwargs), str,
    )
    # 默认（不带开关）还是结构化的 JSON。
    assert isinstance(service.execute("config.list", [], {}), dict)
    # 顶层第一个词 ``-h`` 由 cli.run_cli 拦成帮助，不会走到这里。


def test_json_is_the_default_and_explicit_flag_agrees(cli):
    """默认与显式 ``--json`` 是同一种输出（同一个 dict 结构）。"""
    service, _ = cli

    default = service.execute("config.get", ["ui.theme"], {})
    explicit = service.execute("config.get", ["ui.theme"], {"json": True})

    assert isinstance(default, dict)
    assert default == explicit


def test_human_and_json_are_mutually_exclusive(cli):
    """两个开关一起给 = 用法错误；且**在动状态之前**就报出来。"""
    service, config_ini = cli
    before = config_ini.read_text(encoding="utf-8")

    with pytest.raises(ArgumentBindingError) as excinfo:
        service.execute(
            "config.set", ["ui.theme", "dark"], {"human": True, "json": True},
        )

    assert excinfo.value.code == "bad_args"
    assert excinfo.value.exit_code == ExitCode.USAGE_ERROR
    assert "mutually exclusive" in str(excinfo.value)
    # 没写内存、没落盘：校验在 ``settings.set`` 之前。
    assert config_ini.read_text(encoding="utf-8") == before
    assert service.execute("config.status", [], {})["pending"] == 0


def test_short_j_is_the_json_switch(cli):
    service, _ = cli
    parsed = parse_argv(["config.get", "ui.theme", "-j"])

    assert parsed.kwargs == {"j": True}
    assert isinstance(
        service.execute(parsed.cmd, parsed.args, parsed.kwargs), dict,
    )


def test_set_with_json_flag_still_writes(cli):
    """互斥校验不能把正常写入也挡掉。"""
    service, _ = cli
    result = service.execute("config.set", ["ui.theme", "dark"], {"json": True})

    assert result["setting"]["dirty"] is True
    assert result["pending"] == 1


# ===========================================================================
# help：默认文本，--json 才是机器可读那份
# ===========================================================================

def test_help_defaults_to_text_and_offers_json(cli):
    service, _ = cli

    assert isinstance(service.execute("help", [], {}), str)
    assert isinstance(service.execute("help", [], {"human": True}), str)
    assert isinstance(service.execute("help", [], {"json": True}), dict)


def test_help_rejects_the_same_exclusive_pair(cli):
    service, _ = cli

    with pytest.raises(ArgumentBindingError) as excinfo:
        service.execute("help", [], {"human": True, "json": True})

    assert excinfo.value.code == "bad_args"


def test_human_output_is_not_json(cli):
    """``--human`` 的返回值必须能直接当终端文本用：没有配额外的引号/转义。"""
    service, _ = cli
    text = service.execute("config.get", ["ui.theme"], {"human": True})

    assert not text.startswith(("{", "[", '"'))
    assert text.splitlines()[0].startswith("ui.theme")


# ===========================================================================
# humanize：通用排版工具（唯一实现，help 与 config 共用）
# ===========================================================================

def test_text_table_aligns_columns_without_trailing_spaces():
    from albuswall.service.command.humanize import text_table

    out = text_table(("A", "B"), [["x", "1"], ["long", ""]], rule=True)

    assert out.splitlines() == [
        "  A     B",
        "  ────  ─",
        "  x     1",
        "  long",
    ]


def test_text_table_without_header_or_rows():
    from albuswall.service.command.humanize import text_table

    assert text_table(None, []) == ""
    assert text_table(("A",), [["x"]]) == "  A\n  x"


def test_text_fields_align_to_the_widest_key():
    from albuswall.service.command.humanize import text_fields

    assert text_fields([("当前值", "dark"), ("类型", "str")]).splitlines() == [
        "  当前值  dark",
        "  类型   str",
    ]


def test_format_value_covers_the_display_cases():
    from pathlib import Path

    from albuswall.service.command.humanize import format_value

    assert format_value(None) == "—"
    assert format_value(True) == "true"
    assert format_value("") == '""'
    assert format_value("plain") == "plain"
    assert format_value(Path("/tmp/x")) == "/tmp/x"
    assert format_value({"b": 1, "a": [2]}) == '{"b": 1, "a": [2]}'
    assert format_value({1}) == "[1]"


def test_jsonable_keeps_types_and_normalizes_containers():
    import json
    from pathlib import Path

    from albuswall.service.command.humanize import jsonable

    assert jsonable(3) == 3
    assert jsonable(False) is False
    assert jsonable(Path("/tmp/x")) == "/tmp/x"
    assert jsonable((1, Path("/y"))) == [1, "/y"]
    assert jsonable(frozenset({"b", "a"})) == ["a", "b"]     # 集合排序后才稳定
    assert json.dumps({"v": jsonable({"k": {1, 2}})})         # 结果永远可序列化


def test_output_mode_resolver_and_exclusivity():
    from albuswall.command.exceptions import ArgumentBindingError
    from albuswall.service.command.humanize import (
        check_exclusive,
        human_output,
    )

    assert human_output() is False                      # 默认 JSON
    assert human_output(json=True) is False
    assert human_output(human=True) is True
    check_exclusive(json=True)                          # 单个开关不报错
    with pytest.raises(ArgumentBindingError):
        check_exclusive(human=True, json=True)
    with pytest.raises(ArgumentBindingError):
        human_output(human=True, json=True)


def test_truncate_marks_the_cut():
    from albuswall.service.command.humanize import truncate

    assert truncate("abcdef", 10) == "abcdef"
    assert truncate("abcdef", 4) == "abc…"
    assert len(truncate("x" * 40, 46)) == 40
