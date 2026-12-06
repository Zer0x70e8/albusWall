#

from logging import getLogger as _getLogger
from typing import Any, cast

from .common import TRACE
from .type import Logger


# noinspection pep8-naming, bad-assignment
def getLogger(name: str | None = None) -> Logger:
    logger = cast(Logger, _getLogger(name))

    def _trace(msg: object, *args: object, **kwargs: Any) -> None:
        logger.log(TRACE, msg, *args, **kwargs)

    logger.trace = _trace
    return logger
