#
"""本地命令子包：不经过 IPC 就能回答的命令。

契约（与 :mod:`albuswall.cli.remote` 对称）：

======================  =====================================================
:data:`LOCAL_COMMANDS`  命令名 → handler；``cli.cli`` 的 phase 3 只查表
:func:`lookup`          查表，命中即执行（输出由 phase 6 统一做）
:func:`register`        登记新命令（``@register("名字")``）
:mod:`~.builtin`        内建的 ``help`` / ``version``
======================  =====================================================

本地命令**不碰 IPC、也不需要运行中的实例**——它们在探活之前执行（phase 3），
命中就输出并 ``SystemExit``，压根不会走到 phase 4。需要实例的命令放到
``albuswall.cli.remote``。

``from . import builtin`` 是**有副作用**的：内建命令靠 import 时登记。
"""

from __future__ import annotations

from . import builtin
from .registry import LOCAL_COMMANDS, Handler, lookup, register

__all__ = [
    "Handler",
    "LOCAL_COMMANDS",
    "builtin",
    "lookup",
    "register",
]
