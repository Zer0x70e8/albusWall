#
"""日志包：级别工具 + 根 logger 的「登记 / 装配」两个阶段。

* ``bootstrap.registry_log`` —— 把级别 / 格式 / 输出流 / 启动期缓冲放进容器
  （只登记默认依赖，不动 handler）；
* ``bootstrap.setup_log``    —— 按容器里的原料装 handler、设级别、重放缓冲，
  并把根 logger 放进容器（组装最终对象）。

两个名字都按需导入（``from albuswall1.log import registry_log, setup_log``
一样可用），这样 import 本包不会拉起 handler 组装。
"""

from typing import TYPE_CHECKING

from .common import TRACE, to_levelno
from .type import Logger
from .logger import getLogger

if TYPE_CHECKING:
    from albuswall1.core import Container


    def registry_log(_: "Container") -> None: ...


    def setup_log(_: "Container") -> None: ...


    # noinspection unused-parameter
    def setup_cli_logging(name: str = "", **kwargs) -> Logger: ...

# noinspection SpellCheckingInspection
__all__ = ["TRACE", "to_levelno", "Logger", "getLogger",
           "registry_log", "setup_log", "setup_cli_logging"]


def __getattr__(name):
    if name == "registry_log":
        from .bootstrap import registry_log
        return registry_log
    if name == "setup_log":
        from .bootstrap import setup_log
        return setup_log
    if name == "setup_cli_logging":
        from .cli import setup_cli_logging
        return setup_cli_logging
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
