#
"""内置本地命令：``help`` / ``version``。

都在客户端进程里回答，不需要运行中的实例（排在探活之前，见
``cli.cli`` 的 phase 3）。导入即登记——装配点只有一个：``cli.local`` 在
包初始化时 ``from ..commands import builtin``。

新增本地命令照这个形状写——``@register("名字")`` + ``fn(params) -> str | JSON``，
然后把模块加进 ``cli.commands`` 的 :data:`~cli.commands.LOCAL_MODULES`。
"""

from __future__ import annotations

from typing import Any

import albuswall
from albuswall.infrastructure.ipc import PROTOCOL_VERSION

from ..local.registry import LOCAL_COMMANDS, register
from ..remote import COMMAND_DOMAINS

__all__ = ["cmd_help", "cmd_version"]


@register("help")
def cmd_help(params: dict[str, Any]) -> dict[str, Any]:
    """``help``：有哪些本地 / 远端命令、怎么调。"""
    return {
        "commands": sorted(LOCAL_COMMANDS),
        "domains": list(COMMAND_DOMAINS),
        "usage": "albuswall <域> <子命令> [args...] [--key=value ...]",
        "note": "本地命令在本进程执行；其余命令转发给运行中的实例执行",
        "hint": "`albuswall <域>` 列该域的子命令与说明，如 `albuswall album`",
        "output": "所有命令都只返回结构；默认排版给人看，--json 给脚本",
    }


@register("version")
def cmd_version(params: dict[str, Any]) -> dict[str, Any]:
    """``version``：项目版本 + IPC 协议版本（两者独立，见各自的 ``__about__``）。"""
    return {
        "version": albuswall.__version__,
        "protocol_version": PROTOCOL_VERSION,
    }
