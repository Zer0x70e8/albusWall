#
"""本地命令**机制**：不经过 IPC 就能回答的命令的注册表。

命令的实现在 :mod:`albuswall.cli.commands`（一个业务域一个模块），本子包只管
「名字 → handler」这张表：

======================  =====================================================
:data:`LOCAL_COMMANDS`  命令名 → handler；``cli.cli`` 的 phase 3 只查表
:func:`lookup`          查表，命中即执行（输出由 phase 6 统一做）
:func:`register`        登记新命令（``@register("名字")``）
======================  =====================================================

本地命令**不碰 IPC、也不需要运行中的实例**——它们在探活之前执行（phase 3），
命中就输出并 ``SystemExit``，压根不会走到 phase 4。需要实例的命令放到
``albuswall.cli.remote``。

装配：下面那次 ``commands.builtin`` 的 import 是**有意为之**的登记点——
``builtin`` 在导入时用 ``@register`` 登记 ``help`` / ``version``。装配点是
唯一的、显式的（``commands/__init__.py`` 的 ``LOCAL_MODULES`` 列着它），
不是目录扫描。
"""

from __future__ import annotations

from ..commands import builtin  # 导入即登记内建命令
from .registry import LOCAL_COMMANDS, Handler, lookup, register

__all__ = [
    "Handler",
    "LOCAL_COMMANDS",
    "lookup",
    "register",
]
