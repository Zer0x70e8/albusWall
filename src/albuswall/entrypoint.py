# -*- coding: utf-8 -*-
"""入口决策树：``--cli`` / ``--main`` 两个**强制开关** + 自动判断。

=====================  =====================================================
裸调用 / 普通参数       自动判断（见 :func:`should_launch_main`）
``--cli``              强制客户端：不探活、不看终端，直接交给 ``cli.cli``
``--main``             强制主实例：**已有实例就报错退出**，绝不降级、不唤醒
``--cli --main``       自相矛盾 → 用法错误（退出码 64）
=====================  =====================================================

两个开关是给「自动判断猜错」的场景用的：自动那套（有没有实例、是不是交互
终端、有没有桌面）只在**没给开关**时生效。开关本身不参与 CLI 的 argv
（:func:`dispatch_argv` 会摘掉它们），所以 ``python -m albuswall --cli help``
等价于 ``python -m albuswall help``。

``--main`` 的语义是「我就是主实例」：端点已被占用时**报错退出**（退出码 1），
而不是像自动分支那样降级成客户端或静默退出——那是用户明确否决的行为。
"""

from __future__ import annotations

import sys

from albuswall.core import ExitCode
from albuswall.log import getLogger

_logger = getLogger(__name__)

#: 强制客户端的开关。
MODE_CLI: str = "--cli"

#: 强制主实例的开关。
MODE_MAIN: str = "--main"

#: 两个强制开关（从 CLI 的 argv 里摘掉的就是它们）。
MODE_FLAGS: frozenset[str] = frozenset({MODE_CLI, MODE_MAIN})

#: 自动判断时算作「客户端请求」的 flag（``--cli`` 由 :data:`MODE_FLAGS` 处理）。
_CLIENT_FLAGS = frozenset({"-h", "--help"})


def should_launch_main(argv: list[str] | None = None) -> bool:
    """决定当前进程走主程序还是 CLI 客户端。

    Args:
        argv: 命令行参数（不含程序名）；``None`` → ``sys.argv[1:]``。

    Returns
    -------
    bool
        True  → 启动 ``main()``，本进程作为主实例。
        False → 交给 ``albuswall.cli.cli``。

    Raises
    ------
    SystemExit
        * ``--cli`` 与 ``--main`` 同时给：用法错误，退出码
          ``int(ExitCode.USAGE_ERROR)``；
        * ``--main`` 但已有实例：报错退出，退出码 ``int(ExitCode.ERROR)``；
        * 自动分支：已有实例且当前非交互、无桌面：提示/日志后退出（0）。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)

    forced = _forced_mode(tokens)
    if forced == MODE_CLI:
        return False
    if forced == MODE_MAIN:
        _require_no_running_instance()
        return True

    rest = dispatch_argv(tokens)
    if _is_client_request(rest):
        return False

    from albuswall.infrastructure.ipc import (
        InstanceKind, classify_instance,
    )

    kind = classify_instance()
    if kind is InstanceKind.NONE:
        # 交给 main 内部 bind 端点做第二道竞争保护
        return True

    # ALIVE / STALLED 都视为已有实例
    if kind is InstanceKind.STALLED:
        _logger.warning("IPC 端点在手但业务无响应，保守判定为已有实例。")

    from albuswall.infrastructure.platform import (
        has_desktop, is_interactive, notify_already_running,
    )

    if is_interactive():
        # 有终端：降级为客户端，让用户拿得到应答而不是静默失败。
        return False

    # 既没交互终端、也没桌面：没有地方能展示客户端的输出，提示一句就退出。
    if has_desktop():
        notify_already_running()
    else:
        _logger.warning("已有实例在运行，且当前无交互环境，静默退出。")
    raise SystemExit(0)


def dispatch_argv(argv: list[str]) -> list[str]:
    """摘掉入口开关，剩下的才是要交给命令行的参数。

    ``--cli`` / ``--main`` 是给 :func:`should_launch_main` 看的，不是命令：
    ``python -m albuswall --cli help`` 的客户端拿到的是 ``["help"]``。
    """
    return [token for token in argv if token not in MODE_FLAGS]


def force_mode(argv: list[str] | None = None) -> str | None:
    """``--cli`` / ``--main`` 里给了哪个（都没给 → ``None``）。

    Raises:
        SystemExit: 两个都给（自相矛盾，用法错误，退出码 64）。
    """
    tokens = list(sys.argv[1:] if argv is None else argv)
    return _forced_mode(tokens)


# ---------------------------------------------------------------------------
# 内部
# ---------------------------------------------------------------------------

def _forced_mode(argv: list[str]) -> str | None:
    """扫描 argv 找强制开关；两个都给就报用法错误。"""
    modes = {token for token in argv if token in MODE_FLAGS}
    if len(modes) > 1:
        _logger.error(
            "conflicting entry flags: %s; give at most one of --cli / --main",
            " ".join(sorted(modes)),
        )
        raise SystemExit(int(ExitCode.USAGE_ERROR))
    return next(iter(modes), None)


def _require_no_running_instance() -> None:
    """``--main`` 的前置条件：端点必须没人占，否则报错退出。"""
    from albuswall.infrastructure.ipc import probe_instance

    info = probe_instance()
    if info is None:
        return

    if info.get("stalled"):
        _logger.error(
            "instance already holds the endpoint but does not answer "
            "(endpoint=%s); --main refuses to start a second one",
            info.get("endpoint"),
        )
    else:
        _logger.error(
            "instance already running (pid=%s, endpoint=%s); "
            "--main refuses to start a second one",
            info.get("pid"), info.get("endpoint"),
        )
    raise SystemExit(int(ExitCode.ERROR))


def _is_client_request(argv: list[str]) -> bool:
    """最小实现的判定：**任何**参数都算客户端请求。

    主程序用「已知子命令 + 客户端 flag」白名单来判断，是因为它还有一整套
    主实例启动参数要解析。本包没有启动参数，所以 ``python -m albuswall``
    裸调用 = 启动主实例，带任何参数 = 发一次 IPC 请求。这样
    ``python -m albuswall nope`` 也会得到远端的 ``unknown_command``，
    而不是在本地悄悄起一个服务。

    传入的是 :func:`dispatch_argv` 摘掉强制开关之后的参数。
    """
    return bool(argv) or any(tok in _CLIENT_FLAGS for tok in argv)
