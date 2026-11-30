#
"""远端命令子包：需要交给**运行中的实例**执行的命令。

契约（与 ``albuswall.cli.local`` 对称）：

================================  ============================================
:data:`REMOTE_COMMANDS`           客户端知道的远端命令名（唯一真值来源，动词解析靠它）
:func:`resolve`                   解析结果 → ``(method, params)``，``config list`` → ``config.list``
:func:`method_of`                 ``cmd``（+ 动词）→ 方法名
:func:`build_request`             解析结果 → IPC 请求 ``{"v", "method", "params"}``
:func:`execute`                   发出去并拿回结果（真实 ``IpcClient`` 调用）
================================  ============================================

分工：本子包只负责「远端」这一侧——名字表、动词解析、请求形状、转发与错误
翻译；**不**做探活（``cli.cli`` 的 phase 4）、**不**做输出（phase 6）、也**不**
决定进程退出码（``cli.cli.main`` 把 ``AppError`` 翻成 ``SystemExit``）。
"""

from __future__ import annotations

from . import forward, registry
from .forward import build_request, execute, method_of, resolve
from .registry import REMOTE_COMMANDS

__all__ = [
    "REMOTE_COMMANDS",
    "build_request",
    "execute",
    "forward",
    "method_of",
    "registry",
    "resolve",
]
