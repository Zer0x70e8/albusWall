#
"""内建的本地命令：``help`` / ``version``。

实现放这里而不是 ``cli.cli``：命令属于命令包，``cli.cli`` 只管阶段编排与输出。
新增本地命令照这个形状写——``@register("名字")`` + ``fn(params) -> str | JSON``，
然后在本模块里 import 一次（注册是 import 副作用）。
"""

from __future__ import annotations

from typing import Any

import albuswall
from albuswall.infrastructure.ipc import PROTOCOL_VERSION

from ..remote import REMOTE_COMMANDS
from .registry import LOCAL_COMMANDS, register

__all__ = ["cmd_help", "cmd_version"]


@register("help")
def cmd_help(params: dict[str, Any]) -> dict[str, Any]:
    """``help``：有哪些本地 / 远端命令、怎么调。"""
    return {
        "commands": sorted(LOCAL_COMMANDS),
        "remote_commands": sorted(REMOTE_COMMANDS),
        "usage": "albuswall <command> [args...] [--key=value ...]",
        "note": "本地命令在本进程执行；其余命令转发给运行中的实例执行",
    }


@register("version")
def cmd_version(params: dict[str, Any]) -> dict[str, Any]:
    """``version``：项目版本 + IPC 协议版本（两者独立，见各自的 ``__about__``）。"""
    return {
        "version": albuswall.__version__,
        "protocol_version": PROTOCOL_VERSION,
    }
