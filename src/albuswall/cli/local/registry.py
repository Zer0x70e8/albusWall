#
"""本地命令：名字 → handler 的注册表。

「本地」= 在**客户端进程**里就能回答、不需要运行中的实例（``help`` /
``version``）。远端命令不在这里，见 ``albuswall.cli.remote``。

注册表是模块级的一张表，不依赖容器：命令的实现在 :mod:`.builtin`，接回命令面
后新的本地命令也只要 ``@register("名字")`` 即可，``cli.cli`` 的 phase 3 不用改。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

__all__ = ["Handler", "LOCAL_COMMANDS", "lookup", "register"]

#: 一个命令：参数对象（``{"args": [...], "kwargs": {...}}``）进，结果出。
#:
#: 结果可以是 ``str``，也可以是 JSON 结构（``dict`` / ``list`` / 标量）——输出
#: 由 ``cli.cli`` 的 phase 6 统一负责，命令本身不打印。
Handler = Callable[[dict[str, Any]], Any]

#: 命令名 → handler。同名重复登记直接报错，不静默覆盖。
LOCAL_COMMANDS: dict[str, Handler] = {}


def register(name: str) -> Callable[[Handler], Handler]:
    """登记一个本地命令的装饰器。

    Raises:
        ValueError: 同一个名字登记第二次（且不是同一个函数）。
    """

    def decorator(handler: Handler) -> Handler:
        existing = LOCAL_COMMANDS.get(name)
        if existing is not None and existing is not handler:
            raise ValueError(f"duplicate local command {name!r}")
        LOCAL_COMMANDS[name] = handler
        return handler

    return decorator


def lookup(name: str | None) -> Handler | None:
    """查表；没有这个命令就是 ``None``（查表不执行，所以与「返回 None」无关）。"""
    return LOCAL_COMMANDS.get(name or "")
