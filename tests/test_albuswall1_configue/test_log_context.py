#
"""Q5 验收：``log.bootstrap`` 读配置的**上下文边界**。

钉死的语义（改实现前先看这里）：

* **装配路径不依赖上下文**：``setup_log(container)`` 用
  ``container.require("config")`` 拿实例，再显式传给
  ``log_config_file(config)`` / ``apply_log_level(config=...)``——所以在任何
  线程 / 任务里都能跑（``main.py`` 就是这么用的）。
* **便捷重载（省略 ``config``）要求活动作用域**：``log_config_file()`` /
  ``apply_log_level()`` 与 ``@configclass`` 描述符同一条规则，跨线程不继承；
  拿不到就抛带指路的 ``RuntimeError``，不回落任何进程级单例。
* 结论：后台任务里读配置要么传 ``config=``，要么自己 ``with use_config(cfg):``。
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

from albuswall1.configue import (
    ConfigFile,
    DeclarationRegistry,
    current_config,
    registry_config,
    setup_config,
)
from albuswall1.core import Container
from albuswall1.log import bootstrap as log_bootstrap
from albuswall1.log.bootstrap import LOG_SECTION


class LogConf:
    """与 ``log.bootstrap.LogConf`` 同形的声明（只为本文件复现读路径）。"""

    config: str | None = None
    level: int | str | None = None


def _boot(tmp_path: Path) -> tuple[Container, Any]:
    """登记 [log] 段 + 组装配置器（绑定发生在**当前**上下文）。"""
    registry = DeclarationRegistry()
    container = Container()
    registry_config(container, tmp_path, "config.ini", registry=registry)
    registry.configclass((LOG_SECTION,), "main")(LogConf)
    (tmp_path / "config.ini").write_text("[log]\nlevel =\n", encoding="utf-8")
    return container, setup_config(container)


def test_assembly_path_works_from_another_thread(tmp_path: Path) -> None:
    """``setup_log`` 的读路径（显式 ``config=``）不依赖上下文。"""
    container, config = _boot(tmp_path)
    assert current_config() is config

    seen: dict[str, Any] = {}

    def worker() -> None:
        # setup_log 拿到的是 container.require("config")，与上下文无关
        seen["from_container"] = log_bootstrap.log_config_file(
            container.require("config"),
        )
        seen["context_here"] = current_config()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert seen["from_container"] == tmp_path.resolve() / "log_config.ini"
    assert seen["context_here"] is None      # 新线程不继承上下文（事实）


def test_convenience_overload_requires_an_active_scope(tmp_path: Path) -> None:
    """省略 ``config`` 的重载在作用域外**报错指路**，不回落到进程单例。"""
    _container, config = _boot(tmp_path)

    assert log_bootstrap.log_config_file() == tmp_path.resolve() / "log_config.ini"

    errors: list[BaseException] = []

    def worker() -> None:
        try:
            log_bootstrap.log_config_file()      # 省略 config
        except BaseException as exc:  # noqa: BLE001  收集异常回主线程断言
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert len(errors) == 1
    assert isinstance(errors[0], RuntimeError)
    message = str(errors[0])
    assert "no Configue in this context" in message
    assert "use_config(cfg)" in message
    assert "config=" in message

    # 同一线程里、作用域内则正常
    assert config is not None


def test_convenience_overload_works_inside_use_config(tmp_path: Path) -> None:
    """后台任务自己进入作用域后，省略 ``config`` 也能读。"""
    from albuswall1.configue import use_config

    _container, config = _boot(tmp_path)
    seen: dict[str, Any] = {}

    def worker() -> None:
        with use_config(config):
            seen["path"] = log_bootstrap.log_config_file()

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()

    assert seen["path"] == tmp_path.resolve() / "log_config.ini"
