# -*- coding: utf-8 -*-
"""入口决策树。"""

from __future__ import annotations

import sys

from albuswall1.log import getLogger

_logger = getLogger(__name__)

_CLIENT_FLAGS = frozenset({"-h", "--help", "--cli"})


def should_launch_main() -> bool:
    """决定当前进程走主程序还是 CLI 客户端。

    Returns
    -------
    bool
        True  → 启动 main()，本进程作为主实例。
        False → 作为 CLI 客户端（带任何参数 / ``--cli``）。

    Raises
    ------
    SystemExit
        已有实例且当前非交互、无桌面：提示/日志后退出。
    """
    if _is_client_request(sys.argv[1:]):
        return False

    from albuswall1.infrastructure.ipc import (
        classify_instance, InstanceKind,
    )

    kind = classify_instance()
    if kind is InstanceKind.NONE:
        # 交给 main 内部 bind 端点做第二道竞争保护
        return True

    # ALIVE / STALLED 都视为已有实例
    if kind is InstanceKind.STALLED:
        _logger.warning("IPC 端点在手但业务无响应，保守判定为已有实例。")

    from albuswall1.infrastructure.platform import (
        has_desktop, is_interactive, notify_already_running,
    )

    if is_interactive():
        return False

    if has_desktop():
        notify_already_running()
    else:
        _logger.warning("已有实例在运行，且当前无交互环境，静默退出。")
    raise SystemExit(0)


def _is_client_request(argv: list[str]) -> bool:
    """最小实现的判定：**任何**参数都算客户端请求。

    主程序用「已知子命令 + 客户端 flag」白名单来判断，是因为它还有一整套
    主实例启动参数要解析。本包没有任何启动参数，所以 ``python -m albuswall1``
    裸调用 = 启动主实例，带任何参数 = 发一次 IPC 请求。这样
    ``python -m albuswall1 nope`` 也会得到远端的 ``unknown_command``，
    而不是在本地悄悄起一个服务。
    """
    return bool(argv) or any(tok in _CLIENT_FLAGS for tok in argv)
