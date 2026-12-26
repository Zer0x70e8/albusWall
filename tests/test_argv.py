# test_argv: ``--config`` / ``--config-name`` / ``--path`` / ``--main-loop``。

"""``albuswall.entry.argv`` 只有两件事，各测一层：

* **认得出来**：三条开关的两种写法（``--x v`` / ``--x=v``）、可重复的 ``--path``、
  相对路径按 cwd 展开成绝对路径；
* **不越界**：没有 ``--main`` / ``--headless`` 时它们**不生效**（``--path`` 可能是
  客户端命令的 kwargs，``source add --path <dir>`` 不能被当成启动开关）；
  摘掉开关之后 ``rest`` 里剩的是命令本身。

坏参数（缺值、目录名不认识、配置文件不存在）都抛 :class:`StartupError`
（``ValueError``）：``entrypoint`` 把它翻成 ``USAGE_ERROR``，本文件只关心判定。

这些用例不碰任何平台目录：只解析字符串，``tmp_path`` 里放的是空文件。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from albuswall.entry.argv import (
    CONFIG_FLAG,
    CONFIG_NAME_FLAG,
    MAIN_LOOP_FLAG,
    PATH_FLAG,
    PATH_NAMES,
    Startup,
    StartupError,
    parse,
    strip,
)

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    """A config file that exists, so ``--config`` has something to point at."""
    path = tmp_path / "config.ini"
    path.write_text("[s]\na = 1\n", encoding="utf-8")
    return path


# ===========================================================================
# 惰性：没有 --main / --headless 就什么都不做
# ===========================================================================

def test_no_main_flag_means_nothing_is_consumed():
    argv = ["source", "add", "--path", "/some/dir"]
    startup = parse(argv)

    assert startup.config_file is None
    assert dict(startup.paths) == {}
    assert startup.rest == argv


def test_rest_keeps_the_client_command_order(config_file: Path):
    startup = parse(["--main", CONFIG_FLAG, str(config_file), "config", "list"])

    assert startup.rest == ["--main", "config", "list"]


# ===========================================================================
# --config：文件形式 / 目录形式 / 内联写法
# ===========================================================================

def test_config_file_form(config_file: Path):
    startup = parse(["--main", CONFIG_FLAG, str(config_file)])

    assert startup.config_file == config_file.resolve()
    assert dict(startup.paths) == {}                 # 目录由装配层从文件推出来


def test_config_inline_form(config_file: Path):
    startup = parse(["--main", f"{CONFIG_FLAG}={config_file}"])

    assert startup.config_file == config_file.resolve()


def test_config_relative_to_the_cwd(config_file: Path, monkeypatch):
    monkeypatch.chdir(config_file.parent)

    startup = parse(["--main", CONFIG_FLAG, config_file.name])

    assert startup.config_file == config_file.resolve()
    assert startup.config_file.is_absolute()


def test_config_directory_form_uses_the_shipped_name(tmp_path: Path):
    (tmp_path / "config.ini").write_text("[s]\n", encoding="utf-8")

    startup = parse(["--main", CONFIG_FLAG, f"{tmp_path}{'/'}"])

    assert startup.config_file == (tmp_path / "config.ini").resolve()


def test_config_directory_form_with_an_explicit_name(tmp_path: Path):
    (tmp_path / "mine.ini").write_text("[s]\n", encoding="utf-8")

    startup = parse([
        "--main", CONFIG_FLAG, str(tmp_path),
        CONFIG_NAME_FLAG, "mine.ini",
    ])

    assert startup.config_file == (tmp_path / "mine.ini").resolve()


def test_config_name_with_path_config(tmp_path: Path):
    (tmp_path / "mine.ini").write_text("[s]\n", encoding="utf-8")

    startup = parse([
        "--main", CONFIG_NAME_FLAG, "mine.ini",
        PATH_FLAG, f"config={tmp_path}",
    ])

    assert startup.config_file == (tmp_path / "mine.ini").resolve()
    assert startup.paths["config"] == tmp_path.resolve()


# ===========================================================================
# --path：可重复、两种写法、名字必须认识
# ===========================================================================

def test_path_is_repeatable(tmp_path: Path):
    startup = parse([
        "--main",
        PATH_FLAG, f"data={tmp_path}/data",
        f"{PATH_FLAG}=cache={tmp_path}/cache",
    ])

    assert set(startup.paths) == {"data", "cache"}
    assert startup.paths["data"] == (tmp_path / "data").resolve()
    assert startup.paths["cache"] == (tmp_path / "cache").resolve()


def test_every_shipped_path_name_is_accepted(tmp_path: Path, config_file: Path):
    argv = ["--main", CONFIG_FLAG, str(config_file)]
    for name in PATH_NAMES:
        argv += [PATH_FLAG, f"{name}={tmp_path / name}"]

    startup = parse(argv)

    assert set(startup.paths) == set(PATH_NAMES)


def test_home_is_expanded(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("HOME", str(tmp_path))

    startup = parse(["--main", PATH_FLAG, "data=~/albums"])

    assert startup.paths["data"] == (tmp_path / "albums").resolve()


# ===========================================================================
# 坏参数：用法错误，而不是「悄悄按默认配置启动」
# ===========================================================================

def test_a_missing_config_file_is_an_error(tmp_path: Path):
    with pytest.raises(StartupError, match="no such config file"):
        parse(["--main", CONFIG_FLAG, str(tmp_path / "nope.ini")])


def test_a_directory_is_read_as_the_directory_form(tmp_path: Path):
    # 目录永远按目录处理（``--config <dir>``），于是它下面的那个名字才是文件：
    # 目录自己叫 config.ini 也一样，不是「把目录当配置文件」。
    directory = tmp_path / "config.ini"
    directory.mkdir()

    with pytest.raises(StartupError, match="no such config file"):
        parse(["--main", CONFIG_FLAG, str(directory)])

    (directory / "config.ini").write_text("[s]\n", encoding="utf-8")
    assert parse(["--main", CONFIG_FLAG, str(directory)]).config_file == (
        directory / "config.ini").resolve()


def test_a_directory_named_by_config_name_is_an_error(tmp_path: Path):
    (tmp_path / "mine.ini").mkdir()

    with pytest.raises(StartupError, match="not a config file"):
        parse(["--main", CONFIG_FLAG, f"{tmp_path}/", CONFIG_NAME_FLAG, "mine.ini"])


def test_config_without_a_value_is_an_error():
    with pytest.raises(StartupError, match="needs a value"):
        parse(["--main", CONFIG_FLAG])


def test_config_followed_by_another_flag_is_an_error():
    with pytest.raises(StartupError, match="needs a value"):
        parse(["--main", CONFIG_FLAG, PATH_FLAG, "data=/x"])


def test_an_unknown_directory_name_is_an_error():
    with pytest.raises(StartupError, match="no such platform directory"):
        parse(["--main", PATH_FLAG, "bogus=/x"])


def test_path_without_the_equals_sign_is_an_error():
    with pytest.raises(StartupError, match="NAME=DIR"):
        parse(["--main", PATH_FLAG, "/x"])


def test_config_name_alone_has_no_directory_to_name():
    with pytest.raises(StartupError, match="needs"):
        parse(["--main", CONFIG_NAME_FLAG, "mine.ini"])


# ===========================================================================
# 其余：strip / 真值
# ===========================================================================

def test_strip_is_parse_then_rest(config_file: Path):
    argv = ["--main", CONFIG_FLAG, str(config_file), PATH_FLAG, "data=/x", "list"]

    assert strip(argv) == ["--main", "list"]


def test_startup_is_false_only_when_nothing_changed():
    assert not Startup()
    assert not parse([])
    assert parse(["--main", PATH_FLAG, "data=/x"])


# ===========================================================================
# entrypoint 接线：开关被摘掉，坏参数是用法错误
# ===========================================================================

def test_dispatch_argv_drops_the_startup_flags(config_file: Path):
    from albuswall.entry.entrypoint import dispatch_argv

    assert dispatch_argv(
        ["--main", CONFIG_FLAG, str(config_file), "--headless"]) == []


def test_dispatch_argv_keeps_a_client_command_intact():
    """客户端拿到的永远是命令本身：``--path`` 在那边是普通 kwargs。"""
    from albuswall.entry.entrypoint import dispatch_argv

    assert dispatch_argv(["source", "add", "--path", "/albums"]) == [
        "source", "add", "--path", "/albums"]


def test_entrypoint_turns_a_bad_value_into_a_usage_error():
    from albuswall.core import ExitCode
    from albuswall.entry.entrypoint import startup

    with pytest.raises(SystemExit) as raised:
        startup(["--main", PATH_FLAG, "bogus=/x"])

    assert raised.value.code == int(ExitCode.USAGE_ERROR)


def test_cli_with_a_startup_flag_is_a_usage_error(monkeypatch):
    """``--cli`` 没有配置目录可换：那不是「让客户端多一个 kwargs」，是用法错误。"""
    import albuswall.infrastructure.ipc as ipc
    from albuswall.core import ExitCode
    from albuswall.entry.entrypoint import should_launch_main

    monkeypatch.setattr(ipc, "probe_instance", lambda: None)

    with pytest.raises(SystemExit) as raised:
        should_launch_main(["--cli", PATH_FLAG, "data=/x"])

    assert raised.value.code == int(ExitCode.USAGE_ERROR)


# ===========================================================================
# --main-loop：主循环选项名（``[plugin] main_loop`` 的命令行版）
# ===========================================================================

def test_main_loop_names_the_option_and_implies_a_main_instance():
    """写它就是在说「我要起主实例，而且主循环要这个」——不必再写 ``--main``。"""
    startup = parse([MAIN_LOOP_FLAG, "web"])

    assert startup.main_loop == "web"
    assert startup                      # 它自己就让 ``Startup`` 为真
    assert startup.rest == []


def test_main_loop_inline_form():
    assert parse([f"{MAIN_LOOP_FLAG}=web"]).main_loop == "web"


def test_main_loop_does_not_leak_into_the_client_argv():
    """客户端永远看不到它：开关和它的值一起被摘掉。"""
    from albuswall.entry.entrypoint import dispatch_argv

    assert dispatch_argv([MAIN_LOOP_FLAG, "web", "config", "list"]) == [
        "config", "list"]


def test_main_loop_is_inert_without_it():
    """没有本族的开关时它根本不看 argv（客户端里的同名 token 不是启动开关）。"""
    assert parse(["config", "list"]).main_loop is None


def test_main_loop_without_a_value_is_an_error():
    with pytest.raises(StartupError, match="needs a value"):
        parse([MAIN_LOOP_FLAG])


def test_main_loop_takes_no_other_flag_as_its_value():
    """``--main-loop --headless`` 不是在说「主循环叫 --headless」。"""
    with pytest.raises(StartupError, match="needs a value, got --headless"):
        parse([MAIN_LOOP_FLAG, "--headless"])


def test_main_loop_rejects_a_blank_name():
    # 单独一个词：值是空白 → 空词，不是选项名
    with pytest.raises(StartupError, match="non-empty"):
        parse([MAIN_LOOP_FLAG, "   "])
    # 内联写法：空白值连「有值」都不算（与 ``--config=`` 同一套判定）
    with pytest.raises(StartupError, match="needs a value"):
        parse([f"{MAIN_LOOP_FLAG}=   "])


def test_an_unknown_option_name_is_not_rejected_here():
    """名字认不认识由选项注册表判定（插件可以登记任何名字），入口只看形状。"""
    assert parse([MAIN_LOOP_FLAG, "my-plugin-loop"]).main_loop == "my-plugin-loop"


# ===========================================================================
# entrypoint：--main-loop 蕴含主实例，与 --cli 自相矛盾
# ===========================================================================

def test_main_loop_choice_reads_the_flag():
    from albuswall.entry.entrypoint import main_loop_choice

    assert main_loop_choice([MAIN_LOOP_FLAG, "web"]) == "web"
    assert main_loop_choice([MAIN_LOOP_FLAG, "web", "config", "list"]) == "web"
    assert main_loop_choice([]) is None
    assert main_loop_choice(["config", "list"]) is None


def test_main_loop_alone_launches_the_main_instance(monkeypatch):
    import albuswall.infrastructure.ipc as ipc
    from albuswall.entry.entrypoint import should_launch_main

    monkeypatch.setattr(ipc, "probe_instance", lambda: None)

    assert should_launch_main([MAIN_LOOP_FLAG, "web"]) is True


def test_main_loop_refuses_to_start_over_a_running_instance(monkeypatch):
    import albuswall.infrastructure.ipc as ipc
    from albuswall.core import ExitCode
    from albuswall.entry.entrypoint import should_launch_main

    monkeypatch.setattr(
        ipc, "probe_instance", lambda: {"pid": 4242, "endpoint": "/run/x"})

    with pytest.raises(SystemExit) as raised:
        should_launch_main([MAIN_LOOP_FLAG, "web"])

    assert raised.value.code == int(ExitCode.ERROR)


def test_cli_with_main_loop_is_a_usage_error(caplog):
    from albuswall.core import ExitCode
    from albuswall.entry.entrypoint import should_launch_main

    with pytest.raises(SystemExit) as raised:
        should_launch_main(["--cli", MAIN_LOOP_FLAG, "web"])

    assert raised.value.code == int(ExitCode.USAGE_ERROR)
