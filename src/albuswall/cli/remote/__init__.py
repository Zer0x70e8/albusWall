#
"""远端命令子包：需要交给**运行中的实例**执行的命令。

契约（与 ``albuswall.cli.local`` 对称）：

================================  ============================================
:data:`COMMAND_DOMAINS`           实例侧的业务命令域（``help`` 的发现用）
:func:`resolve`                   解析结果 → ``(method, params)``，原样转发不折行
:func:`method_of`                 ``cmd`` → 方法名
:func:`build_request`             解析结果 → IPC 请求 ``{"v", "method", "params"}``
:func:`execute`                   发出去并拿回结果（真实 ``IpcClient`` 调用）
================================  ============================================

分工：本子包只负责「远端」这一侧——域清单、请求形状、转发与错误翻译；
**不**做探活（``cli.cli`` 的 phase 4）、**不**做输出（``cli.render``）、也**不**
决定进程退出码（``cli.cli.main`` 把 ``AppError`` 翻成 ``SystemExit``）。
"""

from __future__ import annotations

from . import forward, registry
from .forward import build_request, execute, method_of, resolve
from .registry import COMMAND_DOMAINS

__all__ = [
    "COMMAND_DOMAINS",
    "build_request",
    "execute",
    "forward",
    "method_of",
    "registry",
    "resolve",
]
