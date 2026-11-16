#
"""``albuswall1.log.bootstrap``：与 ``albuswall`` 同一套日志配置语义。

钉死的语义（改实现前先看这里）：

* ``log_config.ini`` 决定**结构**（handler / formatter / 各 logger 的 level），
  且**与是否挂了 ``MemoryCacheHandler`` 无关**；
* ``[log] level`` 非空 = 覆盖根 logger；空 / 缺省 = 交给 ``log_config.ini``；
* 两份来源都没有（配置文件不存在 + ``level`` 留空）→ 落到 ``INFO``；
* ``[log] config`` 的相对路径与兜底路径都按 ``Configue.base_dir`` 解析；
* **没有** ``ALBUSWALL1_LOG_LEVEL``：级别只认配置文件。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Iterator

import pytest

from albuswall1.configue import Configue
from albuswall1.configue import bootstrap as cfg_bootstrap
from albuswall1.configue.registry import _CLASSES, _FILES
from albuswall1.core import Container
from albuswall1.log import bootstrap as log_bootstrap
from albuswall1.log.common import TRACE
from albuswall1.log.handlers import MemoryCacheHandler

APP = "albuswall1"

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
qualname=albuswall1

[handler_consoleHandler]
class=StreamHandler
level=WARNING
formatter=plain
args=()

[formatter_plain]
format=%(message)s
"""


#: 本文件直接 import 的**已废弃观测点**（不是路由机制）。
#:
#: ``_FILES`` / ``_CLASSES`` 是 ``registry._default`` 两张表的兼容别名；
#: ``Configue._instance`` 是 bind() 维护的进程级观测点。改造后运行期路由走
#: ``registry._current``（contextvars）+ ``Declarations`` 冻结快照，这三个名字
#: **不参与任何取值路径**——它们在这里只用于「清场」与「等价性断言」。
#:
#: TODO(migrate next release)：随别名一起删掉时，本文件的 fixture 改成
#:     ``default_registry().clear()`` + ``Configue.close()``（或直接
#:     ``with use_config(None)`` 清上下文），断言改成
#:     ``default_registry().fork()`` / ``current_config()``。那之前别在这里加
#:     新用例依赖这三个名字。
_DEPRECATED_OBSERVATION_POINTS = ("registry._FILES", "registry._CLASSES", "Configue._instance")


@pytest.fixture(autouse=True)
def isolate() -> Iterator[None]:
    """配置登记表是进程全局、logging 也是：用例前后都还原。

    **清场方式依赖已废弃的观测点**（见上一条注释）：直接 clear 默认登记表的
    两张表、并调用 ``Configue._instance.close()`` 解绑。改造前这测的是「单例
    路由」，改造后 close() 走 contextvars token（reset 失败时只清观测点），
    所以这里断言的是「观测点被清 + 表被清」这一等价结果，不是「单例路由」。
    """
    root = logging.getLogger()
    app = logging.getLogger(APP)
    saved_root = (root.level, list(root.handlers))
    saved_app = (app.level, list(app.handlers), app.propagate, app.disabled)

    _CLASSES.clear()
    _FILES.clear()
    if Configue._instance is not None:  # noqa: SLF001
        Configue._instance.close()  # noqa: SLF001
    log_bootstrap._reset_module_state()  # noqa: SLF001
    try:
        yield
    finally:
        log_bootstrap._reset_module_state()  # noqa: SLF001
        if Configue._instance is not None:  # noqa: SLF001
            Configue._instance.close()  # noqa: SLF001
        _CLASSES.clear()
        _FILES.clear()
        root.setLevel(saved_root[0])
        root.handlers[:] = saved_root[1]
        app.setLevel(saved_app[0])
        app.handlers[:] = saved_app[1]
        app.propagate = saved_app[2]
        app.disabled = saved_app[3]


def _boot(
        tmp_path: Path,
        config_text: str | None = "[log]\nlevel =\n",
        log_config_text: str | None = PLAIN_LOG_CONFIG,
) -> tuple[Container, Any]:
    # 本包的登记表被上面清空了，重放一次「导入期装饰」
    from albuswall1.configue import configclass

    configclass(("log",), "main")(log_bootstrap.LogConf)

    if config_text is not None:
        (tmp_path / "config.ini").write_text(config_text, encoding="utf-8")
    if log_config_text is not None:
        (tmp_path / "log_config.ini").write_text(
            log_config_text, encoding="utf-8",
        )

    container = Container()
    cfg_bootstrap.registry_config(container, tmp_path, "config.ini")
    cfg_bootstrap.setup_config(container)
    log_bootstrap.registry_log(container)
    log_bootstrap.setup_log(container)
    return container, container.get("config")


# ---------------------------------------------------------------------------
# 结构
# ---------------------------------------------------------------------------

def test_log_config_applies_from_the_config_dir(tmp_path: Path) -> None:
    _boot(tmp_path)

    assert log_bootstrap.log_config_file() == tmp_path / "log_config.ini"
    assert logging.getLogger().level == TRACE
    assert logging.getLogger(APP).level == logging.NOTSET  # 留空 = 不干预


def test_missing_log_config_falls_back_with_the_default_level(
        tmp_path: Path,
) -> None:
    """两份来源都没有时落到 INFO，而不是继承 root 的 TRACE 猛刷。"""
    _boot(tmp_path, log_config_text=None)

    app = logging.getLogger(APP)
    assert app.level == logging.INFO
    assert sum(
        isinstance(h, logging.StreamHandler) for h in app.handlers
    ) == 1


def test_blank_level_keeps_the_log_config_decision(tmp_path: Path) -> None:
    _boot(tmp_path, log_config_text=APP_LOGGER_LOG_CONFIG)

    assert logging.getLogger(APP).level == logging.INFO


# ---------------------------------------------------------------------------
# [log] level 覆盖
# ---------------------------------------------------------------------------

def test_explicit_level_overrides_log_config(tmp_path: Path) -> None:
    _boot(tmp_path, "[log]\nlevel = warning\n")

    assert logging.getLogger(APP).level == logging.WARNING


def test_invalid_level_only_warns(tmp_path: Path) -> None:
    _boot(tmp_path, "[log]\nlevel = LOUD\n")

    assert logging.getLogger(APP).level == logging.NOTSET


def test_relative_log_config_resolves_against_base_dir(tmp_path: Path) -> None:
    (tmp_path / "custom_logs.ini").write_text(
        PLAIN_LOG_CONFIG, encoding="utf-8",
    )
    _boot(
        tmp_path,
        "[log]\nlevel =\nconfig = custom_logs.ini\n",
        log_config_text=None,
    )

    assert log_bootstrap.log_config_file() == tmp_path / "custom_logs.ini"
    assert logging.getLogger().level == TRACE


# ---------------------------------------------------------------------------
# 没有环境变量开关
# ---------------------------------------------------------------------------

def test_level_env_var_is_gone(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ALBUSWALL1_LOG_LEVEL", "ERROR")
    assert not hasattr(log_bootstrap, "LOG_LEVEL_ENV")

    _boot(tmp_path, "[log]\nlevel =\n")

    assert logging.getLogger(APP).level == logging.NOTSET


# ---------------------------------------------------------------------------
# 重复装配
# ---------------------------------------------------------------------------

def test_setup_log_is_repeatable(tmp_path: Path) -> None:
    container, _ = _boot(tmp_path, "[log]\nlevel = ERROR\n", APP_LOGGER_LOG_CONFIG)
    app = logging.getLogger(APP)
    assert app.level == logging.ERROR

    # 撤销覆盖后重复装配：回到 log_config.ini 的 INFO，不漂移
    config = container.get("config")
    config.set(("main", "log", "level"), "")
    log_bootstrap.setup_log(container)
    assert app.level == logging.INFO

    # 兜底 handler 不会重复挂
    assert sum(
        isinstance(h, logging.StreamHandler) for h in app.handlers
    ) <= 1


def test_no_buffer_handler_still_loads_the_log_config(tmp_path: Path) -> None:
    assert not any(
        isinstance(h, MemoryCacheHandler) for h in logging.getLogger(APP).handlers
    )

    _boot(tmp_path, log_config_text=APP_LOGGER_LOG_CONFIG)

    assert logging.getLogger(APP).level == logging.INFO
