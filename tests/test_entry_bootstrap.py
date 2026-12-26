# test_entry_bootstrap: argv 的容器薄封装 + 它的两个读方。

"""``entry.bootstrap.setup_argv(container)`` 是 argv 与装配之间的那层薄翻译，
这里钉住它两头：

* **写进去的是事实**：``setup_argv`` 把解析结果放进容器的 ``argv``，外加
  ``headless`` 与（只在给了 ``--main-loop`` 时）``main_loop_choice`` 两个键 ——
  键都是魔术字符串，值与 ``entrypoint.HEADLESS_KEY`` /
  ``plugin.conf.MAIN_LOOP_CHOICE_KEY`` 同一个词；
* **读的人从容器拿**：``configue.bootstrap.registry_config(container)`` 不传
  ``config_file`` / ``path_overrides`` 时就读容器里那份 ``argv``（显式参数照旧
  压过它），于是 ``main._boot`` 的 phase 1 只需要
  ``registry_config(container)`` 这一句；
* ``plugin.bootstrap.setup_main_loop(container)`` 是 phase 4 的那一句：按
  ``main_loop`` 这个 key 让宿主 ``resolve_option`` 选一个候选。

坏参数（缺值、目录名不认识、配置文件不存在）在 **写容器之前** 就已经变成
``SystemExit(USAGE_ERROR)``：解析失败不该在容器里留半份事实。
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

from albuswall.configue import DefaultNamespace, get_value, registry_config
from albuswall.configue.bootstrap import CONFIG_FILE_NAME
from albuswall.core import Container, ExitCode
from albuswall.core.errors import MissingDependencyError
from albuswall.entry.argv import Startup
from albuswall.entry.bootstrap import setup_argv
from albuswall.plugin.bootstrap import setup_main_loop

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]


@pytest.fixture
def container() -> Container:
    return Container()


def _sandbox_argv(monkeypatch: pytest.MonkeyPatch, *args: str) -> None:
    """把 ``sys.argv`` 换成给定的一行（``sys.argv[0]`` 是程序名）。"""
    monkeypatch.setattr(sys, "argv", ["albuswall", *args])


# ===========================================================================
# 写：setup_argv
# ===========================================================================

def test_setup_argv_puts_the_facts_in_the_container(
    container: Container, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """三条开关 → 容器里三个键：``argv`` / ``headless`` / ``main_loop_choice``。"""
    data = tmp_path / "data"
    _sandbox_argv(monkeypatch, "--headless", "--main-loop", "web",
                  "--path", f"data={data}")

    where = setup_argv(container)

    assert isinstance(where, Startup)
    # 解析结果本体就是容器里那一份（事实只有一处）
    assert container.get("argv") is where
    assert where.main_loop == "web"
    assert dict(where.paths) == {"data": data.resolve()}
    # 与 entrypoint.HEADLESS_KEY / plugin.conf.MAIN_LOOP_CHOICE_KEY 同一个词
    assert container.get("headless") is True
    assert container.get("main_loop_choice") == "web"


def test_setup_argv_without_flags_records_no_choice(
    container: Container, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """一条开关都没给：``argv`` 与 ``headless`` 照旧，``main_loop_choice`` 不存在。

    「命令行没表态」必须是**没有这个键**，不能是空串 ——
    ``command_line_main_loop`` 会把空串归一成「没意见」，但这个键本身不该出现，
    免得读者以为用户写过 ``--main-loop ""``。
    """
    _sandbox_argv(monkeypatch)

    where = setup_argv(container)

    assert container.get("argv") is where
    assert container.get("headless") is False
    assert container.get("main_loop_choice") is None
    assert "main_loop_choice" not in container


def test_bad_arguments_fail_before_anything_reaches_the_container(
    container: Container, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """解析失败 = 用法错误，而且容器里一个键都没多。"""
    _sandbox_argv(monkeypatch, "--main", "--path", "nope=/tmp")

    with pytest.raises(SystemExit) as excinfo:
        setup_argv(container)

    assert excinfo.value.code == int(ExitCode.USAGE_ERROR)
    assert "argv" not in container
    assert "headless" not in container


# ===========================================================================
# 读：registry_config 从容器拿位置
# ===========================================================================

def test_registry_config_reads_the_location_from_the_container(
    container: Container, tmp_path: Path,
) -> None:
    """不传位置参数 → 读容器里的 ``argv``：文件按 pin 读，目录跟着它走。"""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    config = run_dir / CONFIG_FILE_NAME
    config.write_text("[s]\na = 1\n", encoding="utf-8")
    container.set("argv", Startup(
        config_file=config,
        paths={"config": run_dir, "cache": tmp_path / "cache"},
    ))

    spec = registry_config(container)

    assert spec.namespace.base_dir == run_dir.resolve()
    assert spec.cache_dir == (tmp_path / "cache").resolve()


def test_an_explicit_argument_beats_the_container(
    container: Container, tmp_path: Path,
) -> None:
    """显式参数压过容器那份 ``argv``：函数签名仍然是调用方说了算。"""
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    from_argv = tmp_path / "from_argv.ini"
    from_argv.write_text("[s]\na = argv\n", encoding="utf-8")
    from_argument = run_dir / CONFIG_FILE_NAME
    from_argument.write_text("[s]\na = argument\n", encoding="utf-8")
    container.set("argv", Startup(config_file=from_argv))

    spec = registry_config(container, config_file=from_argument)

    assert spec.namespace.base_dir == run_dir.resolve()


def test_a_container_without_argv_keeps_the_platform_defaults(
    container: Container, tmp_path: Path,
) -> None:
    """容器里没有 ``argv``（单测 / 最小装配）→ 什么都没说，走平台默认。"""
    spec = registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    assert spec.namespace.base_dir == tmp_path.resolve()


def test_argv_does_not_leak_into_a_second_call(
    container: Container, tmp_path: Path,
) -> None:
    """``argv`` 是**读时求值**的：换掉容器里那一份，下一次调用就跟着换。"""
    first = tmp_path / "first"
    second = tmp_path / "second"
    for directory in (first, second):
        directory.mkdir()
        (directory / CONFIG_FILE_NAME).write_text("[s]\na = 1\n", encoding="utf-8")

    container.set("argv", Startup(config_file=first / CONFIG_FILE_NAME))
    assert registry_config(container).namespace.base_dir == first.resolve()

    container.set("argv", Startup(config_file=second / CONFIG_FILE_NAME))
    assert registry_config(container).namespace.base_dir == second.resolve()


# ===========================================================================
# 读：setup_main_loop
# ===========================================================================

class _FakeApp:
    """只认 ``resolve_option`` 的宿主替身。"""

    def __init__(self) -> None:
        self.resolved: list[str] = []

    def resolve_option(self, key: str) -> Any:
        self.resolved.append(key)
        return "the-loop"


def test_setup_main_loop_resolves_through_the_host(container: Container) -> None:
    """phase 4：宿主 ``resolve_option("main_loop")`` 一次，返回值透传出去。"""
    app = _FakeApp()
    container.set("app", app)

    loop = setup_main_loop(container)

    assert app.resolved == ["main_loop"]
    assert loop == "the-loop"
    # 本函数自己不写容器：那个键是 resolve_option 写的（宿主是唯一碰容器的一方）
    assert container.get("main_loop") is None


def test_setup_main_loop_needs_the_host(container: Container) -> None:
    """容器里没有宿主 → 缺依赖错误，不猜一个默认主循环。"""
    with pytest.raises(MissingDependencyError):
        setup_main_loop(container)


# ===========================================================================
# 收尾：容器里的 argv 事实与配置行读得一致
# ===========================================================================

def test_the_container_facts_line_up_with_the_config_readers(
    container: Container, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``setup_argv`` 写的 ``main_loop_choice`` 正是 ``configured_main_loop`` 读的键。"""
    from albuswall.plugin.conf import command_line_main_loop

    _sandbox_argv(monkeypatch, "--main-loop", "headless")
    setup_argv(container)

    assert command_line_main_loop(container) == "headless"


def test_registry_config_still_takes_the_platform_defaults_for_untouched_dirs(
    container: Container, tmp_path: Path,
) -> None:
    """``--path`` 只换了它点名的目录，其余仍按平台默认（这里只看有没有被写死）。"""
    data = tmp_path / "data"
    container.set("argv", Startup(
        paths={"config": tmp_path, "cache": tmp_path / "cache", "data": data},
    ))

    registry_config(container)

    assert get_value(DefaultNamespace, CONFIG_FILE_NAME, ("path", "data")) == (
        data.resolve())
