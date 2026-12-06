"""日志类型：``logging.Logger`` + ``trace()``。

只做类型标注用：``trace`` 是 ``getLogger()`` 在实例上挂出来的，所以这里声明成
可调用的**类变量**（方法在实例上不可重新赋值，声明成 ``def trace(...)`` 会让
``logger.trace = ...`` 报 reportAttributeAccessIssue）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable


class Logger(logging.Logger):
    trace: Callable[..., None]
