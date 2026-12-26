#! /usr/bin/python3
# -*- coding: utf-8 -*-
"""``python -m albuswall`` 入口，同时是 ``albuswall`` 控制台脚本的入口。

本模块只做**分派**：把"这一次进程到底当主实例还是当客户端"交给
:func:`~albuswall.entry.entrypoint.should_launch_main`，两条分支的出口都是
``SystemExit``，退出码因此直接落到 shell。控制台脚本（``[project.scripts]``
``albuswall``）指向的就是这里的 :func:`main`，所以 ``albuswall help`` 与
``python -m albuswall help`` 走的是同一段代码、同一个判定。

三种进入方式：

* 裸调用 → 自动判断，没有实例就作为**主实例**启动（``albuswall.entry.main.main``）；
* 带子命令 / 客户端 flag → 交给客户端入口 ``albuswall.cli.cli.main``
  （解析 → 日志 → 本地命令 → 探活 → 远端执行 → 输出）；
* ``--cli`` / ``--main`` → **强制**走客户端 / 主实例（``--main`` 撞上已有实例就
  报错退出）。两个开关在分派前由
  :func:`~albuswall.entry.entrypoint.dispatch_argv` 摘掉，所以
  ``python -m albuswall --cli help`` 与 ``python -m albuswall help`` 等价。
* ``--headless`` → 强制主实例，界面照常装配但**不显示主窗口**（完整主实例，
  IPC 照常应答；界面侧的实现见 :mod:`albuswall.plugins.builtin_ui`）。

两条分支的模块都是**在分支里**导入的：客户端不需要 ``albuswall.entry.main`` 的整棵
装配图（configue / 基础设施 / service），主实例也不需要命令面的客户端那一套。
"""
from __future__ import annotations

import sys
from collections.abc import Sequence

from albuswall.entry import dispatch_argv, should_launch_main


def main(argv: Sequence[str] | None = None) -> int:
    """分派一次进程调用，返回退出码。

    :param argv: 命令行参数（不含程序名）；``None`` 表示取 :data:`sys.argv`。
        模块自带的 ``__main__`` 段与控制台脚本都传 ``None``，给它们同一份事实。
    """
    arguments = list(sys.argv[1:] if argv is None else argv)
    if should_launch_main(arguments):
        # 主实例：整棵装配图在这条分支里才需要。
        from albuswall.entry.main import main as run_main_instance

        return int(run_main_instance())

    from albuswall.cli.cli import main as run_cli

    return int(run_cli(dispatch_argv(arguments)))


if __name__ == "__main__":
    raise SystemExit(main())
