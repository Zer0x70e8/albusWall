#
"""``coercion`` 内部的 TRACE 垫片（TRACE = 5，只服务于排错）。

本包保持叶子依赖（不 import ``albuswall1.log``），TRACE 直接交给 stdlib
logger。单独一个模块是为了让其它子模块都能拿到 ``logger`` 而不互相 import。
"""

from __future__ import annotations

import logging
from typing import Any

__all__ = ["logger", "_TraceLogger"]


class _TraceLogger:
    """``logger.trace`` 的薄垫片（TRACE = 5，只服务于排错）。

    本模块保持叶子依赖（不 import ``albuswall1.log``），TRACE 直接交给
    stdlib logger。
    """

    __slots__ = ("_logger",)

    def __init__(self, logger: logging.Logger) -> None:
        self._logger = logger

    def trace(self, msg: str, *args: Any) -> None:
        self._logger.log(5, msg, *args)

_logger = logging.getLogger(__name__)

logger = _TraceLogger(_logger)
