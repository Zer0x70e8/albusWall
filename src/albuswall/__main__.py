#! /usr/bin/python3
# -*- coding: utf-8 -*-
"""``python -m albuswall`` 入口。

三种进入方式，由 :func:`albuswall.entrypoint.should_launch_main` 决定：

* 裸调用 → 自动判断，没有实例就作为**主实例**启动（``albuswall.main.main``）；
* 带子命令 / 客户端 flag → 交给客户端入口 ``albuswall.cli.cli.main``
  （解析 → 日志 → 本地命令 → 探活 → 远端执行 → 输出）；
* ``--cli`` / ``--main`` → **强制**走客户端 / 主实例（``--main`` 撞上已有实例就
  报错退出）。两个开关在分派前由
  :func:`~albuswall.entrypoint.dispatch_argv` 摘掉，所以
  ``python -m albuswall --cli help`` 与 ``python -m albuswall help`` 等价。

两条分支的出口都是 ``SystemExit``，退出码因此直接落到 shell。
"""
from __future__ import annotations

import sys

from albuswall.cli.cli import main as cli_main
from albuswall.entrypoint import dispatch_argv, should_launch_main
from albuswall.main import main

if __name__ == "__main__":
    if should_launch_main():
        raise SystemExit(main())
    raise SystemExit(cli_main(dispatch_argv(sys.argv[1:])))
