#
"""``log.bootstrap``：两份配置来源的优先级、装配顺序与路径基准。

这里钉死的行为（改实现前先看这里）：

* ``log_config.ini`` 决定**结构**（handler / formatter / 各 logger 的
  level），且**与是否挂了 ``MemoryCacheHandler`` 无关**——任何装配路径都
  必须真的读到它；
* ``[log] level`` 非空 = 覆盖 ``albuswall`` logger；空 / 缺省 = 一个字节都
  不改，级别交给 ``log_config.ini``；
* ``[log] config`` 的相对路径与兜底路径都按 ``[path] config`` 解析
  （``portable`` / 自定义 ``base_dir`` 时跟着走）；
* 运行期改 ``[log] level`` 立即生效（订阅事件），且**不**重建 handler；
* 配置文件缺失 / 坏掉时退回 stderr，兜底 handler 不重复挂。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

from albuswall.configue import configclass
from albuswall.configue.bootstrap import setup_config
from albuswall.core import Container
from albuswall.log import bootstrap as log_bootstrap
from albuswall.log.common import TRACE
from albuswall.log.handlers import MemoryCacheHandler

APP = "albuswall"

#: 只声明 root：结构最小，断言「log_config.ini 真的被读了」。
PLAIN_LOG_CONFIG = """\
[loggers]
keys=root

[handlers]
keys=consoleHandler

[formatters]
keys=plain

[logger_root]
level=TRACE
handlers=consoleHandler

[handler_consoleHandler]
class=StreamHandler
level=TRACE
formatter=plain
args=()

[formatter_plain]
format=%(message)s
"""

#: 额外声明 ``[logger_albuswall]``：用来验证「level 留空时不要把它改掉」。
APP_LOGGER_LOG_CONFIG = """\
[loggers]
keys=root,app

[handlers]
keys=consoleHandler

[formatters]
keys=plain

[logger_root]
level=WARNING
handlers=consoleHandler

[logger_app]
level=INFO
handlers=
qualname=albuswall

[handler_consoleHandler]
class=StreamHandler
level=WARNING
formatter=plain
args=()

[formatter_plain]
format=%(message)s
"""


@pytest.fixture(autouse=True)
def isolate_logging():
    """``fileConfig`` 改的是**进程全局** logging：用例前后完整还原。"""
    root = logging.getLogger()
    app = logging.getLogger(APP)
    saved_root = (root.level, list(root.handlers))
    saved_app = (app.level, list(app.handlers), app.propagate, app.disabled)

    log_bootstrap._reset_module_state()  # noqa: SLF001
    try:
        yield
    finally:
        log_bootstrap._reset_module_state()  # noqa: SLF001
        root.setLevel(saved_root[0])
        root.handlers[:] = saved_root[1]
        app.setLevel(saved_app[0])
        app.handlers[:] = saved_app[1]
        app.propagate = saved_app[2]
        app.disabled = saved_app[3]


def _boot(
        tmp_path: Path,
        config_text: str,
        log_config_text: str | None = PLAIN_LOG_CONFIG,
        *,
        portable: bool = True,
) -> tuple[Container, Any]:
    # 本包的 conftest 每个用例都清空 _CLASSES，而 ``LogConf`` 是导入期
    # 装饰的——重放一次，相当于「应用启动时的那一次装饰」。
    configclass("log", "main")(log_bootstrap.LogConf)

    (tmp_path / "config.ini").write_text(config_text, encoding="utf-8")
    if log_config_text is not None:
        (tmp_path / "log_config.ini").write_text(
            log_config_text, encoding="utf-8",
        )
    container = Container()
    setup_config(container, base_dir=tmp_path, portable=portable)
    log_bootstrap.setup_log(container)
    return container, container.get("config")


# ---------------------------------------------------------------------------
# 「结构」：log_config.ini 必须真的被装上
# ---------------------------------------------------------------------------

def test_log_config_applies_without_a_buffer_handler(tmp_path: Path) -> None:
    """没有 ``MemoryCacheHandler`` 时也必须 fileConfig —— 曾经的 bug。"""
    assert not any(
        isinstance(h, MemoryCacheHandler) for h in logging.getLogger(APP).handlers
    )

    _boot(tmp_path, "[log]\nlevel =\n")

    assert logging.getLogger().level == TRACE
    assert any(
        isinstance(h, logging.StreamHandler)
        for h in logging.getLogger().handlers
    )
    # 留空 = 不干预：albuswall 保持 NOTSET，继承 root 的 TRACE
    assert logging.getLogger(APP).level == logging.NOTSET


def test_broken_log_config_falls_back_to_stderr(tmp_path: Path) -> None:
    _boot(tmp_path, "[log]\nlevel =\n", "this is not a logging config\n")

    app = logging.getLogger(APP)
    streams = [h for h in app.handlers if isinstance(h, logging.StreamHandler)]
    assert len(streams) == 1


def test_missing_log_config_falls_back_to_stderr(tmp_path: Path) -> None:
    _boot(tmp_path, "[log]\nlevel =\n", None)

    app = logging.getLogger(APP)
    streams = [h for h in app.handlers if isinstance(h, logging.StreamHandler)]
    assert len(streams) == 1


def test_fallback_handler_is_not_duplicated(tmp_path: Path) -> None:
    container, _ = _boot(tmp_path, "[log]\nlevel =\n", None)
    app = logging.getLogger(APP)

    def streams() -> int:
        return sum(isinstance(h, logging.StreamHandler) for h in app.handlers)

    assert streams() == 1
    log_bootstrap.setup_log(container)
    log_bootstrap.setup_log(container)
    assert streams() == 1


# ---------------------------------------------------------------------------
# 「应用意图」：[log] level 的覆盖语义
# ---------------------------------------------------------------------------

def test_explicit_level_overrides_log_config(tmp_path: Path) -> None:
    """显式值优先——包括小写写法。"""
    _boot(tmp_path, "[log]\nlevel = warning\n")

    assert logging.getLogger(APP).level == logging.WARNING


def test_blank_level_leaves_the_log_config_decision_alone(
        tmp_path: Path,
) -> None:
    """留空时不能把 ``[logger_albuswall]`` 配好的级别改成 NOTSET。"""
    _boot(tmp_path, "[log]\nlevel =\n", APP_LOGGER_LOG_CONFIG)

    assert logging.getLogger(APP).level == logging.INFO


def test_missing_level_key_leaves_the_log_config_decision_alone(
        tmp_path: Path,
) -> None:
    _boot(tmp_path, "[ui]\ntheme = default\n", APP_LOGGER_LOG_CONFIG)

    assert logging.getLogger(APP).level == logging.INFO


def test_invalid_level_only_warns(tmp_path: Path) -> None:
    _boot(tmp_path, "[log]\nlevel = LOUD\n")

    # 笔误不该把级别写成垃圾值，也不该把日志变哑
    assert logging.getLogger(APP).level == logging.NOTSET


# ---------------------------------------------------------------------------
# 路径基准
# ---------------------------------------------------------------------------

def test_log_config_is_resolved_under_the_portable_base_dir(
        tmp_path: Path,
) -> None:
    """``portable=True`` 时日志配置跟着 ``base_dir`` 走，不是用户目录。"""
    _boot(tmp_path, "[log]\nlevel =\n")

    assert log_bootstrap.log_config_file() == tmp_path / "log_config.ini"
    assert logging.getLogger().level == TRACE


def test_relative_log_config_resolves_against_path_config(
        tmp_path: Path,
) -> None:
    (tmp_path / "custom_logs.ini").write_text(
        PLAIN_LOG_CONFIG, encoding="utf-8",
    )
    _boot(
        tmp_path,
        f"[log]\nlevel =\nconfig = custom_logs.ini\n",
        log_config_text=None,
    )

    assert log_bootstrap.log_config_file() == tmp_path / "custom_logs.ini"
    assert logging.getLogger().level == TRACE


def test_fallback_name_comes_from_the_files_section(tmp_path: Path) -> None:
    _boot(
        tmp_path,
        "[files]\nlog = my_logs.ini\n[log]\nlevel =\n",
        log_config_text=None,
    )

    assert log_bootstrap.log_config_file() == tmp_path / "my_logs.ini"


# ---------------------------------------------------------------------------
# 运行期：改级别不重建 handler
# ---------------------------------------------------------------------------

def test_runtime_level_change_applies_immediately(tmp_path: Path) -> None:
    _, config = _boot(tmp_path, "[log]\nlevel =\n")
    app = logging.getLogger(APP)
    handlers_before = tuple(logging.getLogger().handlers)

    config.tree.main.log.level = "ERROR"
    assert app.level == logging.ERROR
    # 只改级别，不重装结构
    assert tuple(logging.getLogger().handlers) == handlers_before

    # 清空 = 撤销覆盖，回到「继承 root」
    config.tree.main.log.level = ""
    assert app.level == logging.NOTSET


def test_removing_the_override_restores_the_log_config_level(
        tmp_path: Path,
) -> None:
    """撤销覆盖要回到 ``log_config.ini`` 配的级别，而不是一律打到 NOTSET。"""
    container, config = _boot(
        tmp_path, "[log]\nlevel = WARNING\n", APP_LOGGER_LOG_CONFIG,
    )
    assert logging.getLogger(APP).level == logging.WARNING

    config.tree.main.log.level = ""
    assert logging.getLogger(APP).level == logging.INFO

    # 重复装配也不漂移：先撤覆盖，再让 fileConfig 说话
    log_bootstrap.setup_log(container)
    assert logging.getLogger(APP).level == logging.INFO


def test_apply_log_level_accepts_explicit_arguments() -> None:
    assert log_bootstrap.apply_log_level("debug") is True
    assert logging.getLogger(APP).level == logging.DEBUG
    assert log_bootstrap.apply_log_level("") is True  # 撤销
    assert logging.getLogger(APP).level == logging.NOTSET
    assert log_bootstrap.apply_log_level("") is False  # 本来就没覆盖
