#

from logging import getLogger as _getLogger
from typing import cast

from .type import Logger


# noinspection pep8-naming, bad-assignment
def getLogger(name: str | None = None) -> Logger:
    """标准库 ``getLogger`` + 一个**带类型**的 ``trace()``。

    ``trace`` 本身由 :func:`albuswall.log.common.install_trace` 装在
    ``logging.Logger`` **类**上（所以任何 logger 都有它，不依赖谁先补过丁）；
    这里只做类型收窄 —— pyright 看不到那个运行时挂上去的方法，所以返回类型标成
    :class:`~albuswall.log.type.Logger`（它把 ``trace`` 声明成可调用属性）。
    """
    return cast(Logger, _getLogger(name))
