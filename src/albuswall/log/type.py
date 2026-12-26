"""日志类型：``logging.Logger`` + ``trace()``。

只做类型标注用：``trace`` 由 :func:`albuswall.log.common.install_trace` 在**运行时**
挂到标准库的 ``logging.Logger`` 类上，typeshed 看不到它，所以这里声明成可调用的
**类变量**（声明成 ``def trace(...)`` 会与运行时那个动态方法打架）。
:func:`albuswall.log.getLogger` 因此只做一次类型收窄，不再逐实例打补丁。
"""

from __future__ import annotations

import logging
from collections.abc import Callable


class Logger(logging.Logger):
    trace: Callable[..., None]
