# test_log_config: 随包的日志配置 + 界面层 trace 日志的开关行为。

"""界面层（``albuswall.ui``）的日志**默认关闭**，按需打开：

* ``resources/config/log_config.ini`` 声明了 ``albuswall.ui`` 这个 logger，
  level 留空（``NOTSET``）→ 跟着上游走，默认上游是 root 的 ``WARNING``，
  所以 INFO / DEBUG / TRACE 一条都不出；
* 把 ``[log] level`` 设成 ``TRACE``（或直接改这个 logger 的 level）就有输出 ——
  :func:`albuswall.log.bootstrap.apply_log_level` 会顺手把挡在前面的 handler
  级别放开，否则 ``handler_consoleHandler`` 的 ``level=WARNING`` 会把记录全拦掉。

两条都测在这里：配置文件本身（子进程里跑 ``fileConfig``，不污染本进程的全局
logging 状态）与 ``_loosen_handlers`` 的语义。
"""

from __future__ import annotations

import logging
import subprocess
import sys
from pathlib import Path

import pytest

from albuswall.log.bootstrap import _effective_handlers, _loosen_handlers

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: 随包的日志配置。
LOG_CONFIG = (
    Path(__file__).resolve().parents[2]
    / "src" / "albuswall" / "resources" / "config" / "log_config.ini"
)


# ---------------------------------------------------------------------------
# 随包配置：能装、默认静音、打开后有 trace
# ---------------------------------------------------------------------------
#: 在子进程里跑的探针：装配置 → 默认静音 → 打开界面层 → 有 trace。
_PROBE = """
import logging
import logging.config
import sys

from albuswall.log import getLogger

logging.config.fileConfig(sys.argv[1])

ui = logging.getLogger("albuswall.ui")
effective = ui.getEffectiveLevel()
print("effective", effective)
assert effective == logging.WARNING, effective

# 默认：界面层的 trace 不该出现
getLogger("albuswall.ui.window.detail").trace("detail: silent-by-default")

# 打开：与 [log] level = TRACE 等价（apply_log_level 做的也是这件事）
logging.getLogger("albuswall").setLevel(5)
getLogger("albuswall.ui.window.detail").trace("detail: trace-is-live")
"""


def test_shipped_log_config_keeps_the_ui_quiet_by_default() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(LOG_CONFIG)],
        capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "effective 30" in result.stdout
    assert "silent-by-default" not in result.stderr
    assert "TRACE" in result.stderr
    assert "detail: trace-is-live" in result.stderr


# ---------------------------------------------------------------------------
# handler 级别不能挡住 [log] level
# ---------------------------------------------------------------------------
def test_loosen_handlers_opens_a_stricter_handler() -> None:
    logger = logging.getLogger("test.log.bootstrap.loosen")
    logger.setLevel(logging.WARNING)
    strict = logging.StreamHandler()
    strict.setLevel(logging.WARNING)
    logger.addHandler(strict)
    try:
        _loosen_handlers(logger, 5)          # 5 = TRACE
        assert strict.level == logging.NOTSET
    finally:
        logger.removeHandler(strict)


def test_loosen_handlers_never_narrows() -> None:
    logger = logging.getLogger("test.log.bootstrap.narrow")
    loose = logging.StreamHandler()
    loose.setLevel(logging.NOTSET)
    logger.addHandler(loose)
    try:
        _loosen_handlers(logger, logging.WARNING)
        assert loose.level == logging.NOTSET

        _loosen_handlers(logger, logging.NOTSET)      # 不该被当成「更细」
        assert loose.level == logging.NOTSET
    finally:
        logger.removeHandler(loose)


def test_effective_handlers_walk_up_to_the_root() -> None:
    logger = logging.getLogger("test.log.bootstrap.walk")
    root_handlers = logging.getLogger().handlers

    assert set(_effective_handlers(logger)) <= set(root_handlers)


# ---------------------------------------------------------------------------
# 老配置 + [log] level = TRACE：级别覆盖必须穿透 handler
# ---------------------------------------------------------------------------
#: 用户机器上可能还留着**旧版**随包配置（handler ``level=WARNING``、没有
#: ``albuswall.ui`` 段）。``[log] level`` 是文档承诺的开关，它必须照样生效。
_LEGACY_LOG_CONFIG = """
[loggers]
keys=root,tzlocal,albuswall.configue

[handlers]
keys=consoleHandler

[formatters]
keys=detailedFormatter

[logger_root]
level=WARNING
handlers=consoleHandler

[logger_tzlocal]
level=WARNING
handlers=
qualname=tzlocal

[logger_albuswall.configue]
level=WARNING
handlers=
qualname=albuswall.configue

[handler_consoleHandler]
class=StreamHandler
level=WARNING
formatter=detailedFormatter
args=()

[formatter_detailedFormatter]
class=albuswall.log.formatters.MultilineFormatter
format=%(asctime)s - %(name)s - %(levelname)s - %(message)s
datefmt=%Y-%m-%d %H:%M:%S
"""

#: 在子进程里跑完整装配（:func:`setup_log` 会改全局 logging，不能在本进程做）。
_OVERRIDE_PROBE = """
import sys
from pathlib import Path

from albuswall.core.container import Container
from albuswall.configue import bootstrap as cb
from albuswall.log import bootstrap as lb

target = Path(sys.argv[1])
container = Container()
cb.registry_config(container, config_dir=target)
lb.registry_log(container)
cb.setup_config(container)
lb.setup_log(container)

from albuswall.log import getLogger
getLogger("albuswall.ui.window.detail").trace("detail: override-reached")
"""


def test_level_override_reaches_the_ui_logger_with_a_legacy_config(
        tmp_path: Path) -> None:
    (tmp_path / "config.ini").write_text("[log]\nlevel = TRACE\n", "utf-8")
    (tmp_path / "log_config.ini").write_text(_LEGACY_LOG_CONFIG, "utf-8")

    result = subprocess.run(
        [sys.executable, "-c", _OVERRIDE_PROBE, str(tmp_path)],
        capture_output=True, text=True, timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "TRACE" in result.stderr
    assert "detail: override-reached" in result.stderr


# ---------------------------------------------------------------------------
# [log] level 改完立刻生效：设置页 / 命令行的写入口
# ---------------------------------------------------------------------------
# ``conf.ini`` 对用户的承诺是「运行期改了立即生效（no restart）」，而
# ``setup_log`` 只在启动时调一次 ``apply_log_level``。所以"写完通知一次"由两个
# 写入口各做一遍：``ConfigSettingsService.set``（命令行 / ``config.set``）与
# ``MainPresenter._apply_setting_changes``（设置页）。这样那句承诺才成立。

def test_the_presenter_applies_the_level_after_a_settings_write(
        tmp_path: Path, make_ini) -> None:
    """写入口的报告用 ``[log]level`` 拼法，运行期生效按点号名判断 —— 这里验归一。"""
    from types import MethodType, SimpleNamespace

    from albuswall.configue import Configue, configclass, declare_config
    from albuswall.configue.bootstrap import CONFIG_FILE_NAME
    from albuswall.core.container import Container
    from albuswall.ui.presenter.main import MainPresenter

    make_ini("[log]\nlevel =\n", name="config.ini")
    declare_config(file="config.ini", base=tmp_path)

    @configclass(CONFIG_FILE_NAME, ("log",))
    class LogConf:                              # noqa: F841 - 声明即注册
        level: str | None = None

    facade = Configue()
    facade.load()
    container = Container()
    container.set("configue", facade)

    # 只测分发这一步：整棵 presenter 树要一个真窗口，而这里关心的是"哪个键
    # 交给谁"，所以只把 ``_apply_log_level`` 挂上去。
    stub = SimpleNamespace(container=container)
    stub._apply_log_level = MethodType(MainPresenter._apply_log_level, stub)

    app_logger = logging.getLogger("albuswall")
    before = app_logger.level
    try:
        from albuswall.configue import set_value

        namespace = facade.get_namespace("default")
        set_value(namespace, "config.ini", ("log", "level"), "DEBUG")

        MainPresenter._apply_setting_changes(stub, ["[log]level"])

        assert app_logger.level == logging.DEBUG
    finally:
        app_logger.setLevel(before)


def test_an_unrelated_key_does_not_touch_the_level(
        tmp_path: Path, make_ini) -> None:
    from types import MethodType, SimpleNamespace

    from albuswall.configue import Configue, configclass, declare_config
    from albuswall.configue.bootstrap import CONFIG_FILE_NAME
    from albuswall.core.container import Container
    from albuswall.ui.presenter.main import MainPresenter

    make_ini("[log]\nlevel =\n[ui]\ntheme = dark\n", name="config.ini")
    declare_config(file="config.ini", base=tmp_path)

    @configclass(CONFIG_FILE_NAME, ("log",))
    class LogConf:                              # noqa: F841 - 声明即注册
        level: str | None = None

    @configclass(CONFIG_FILE_NAME, ("ui",))
    class UiConf:                               # noqa: F841 - 声明即注册
        theme: str = "default"

    facade = Configue()
    facade.load()
    container = Container()
    container.set("configue", facade)

    stub = SimpleNamespace(container=container, theme_name="dark")
    stub._apply_log_level = MethodType(MainPresenter._apply_log_level, stub)
    stub._configured_theme_name = MainPresenter._configured_theme_name
    stub.apply_theme = lambda theme: None       # 主题这一段不是本用例的事

    app_logger = logging.getLogger("albuswall")
    before = app_logger.level
    try:
        MainPresenter._apply_setting_changes(stub, ["[ui]theme"])
        assert app_logger.level == before
    finally:
        app_logger.setLevel(before)
