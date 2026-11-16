#! /usr/bin/python3
# -*- coding: utf-8 -*-
"""``python -m albuswall1`` 入口。

两条分支（与主程序同构）：

* 无客户端参数 → 本进程作为**主实例**启动 IPC 服务；
* 带子命令 / 客户端 flag → 作为纯客户端，只向运行中的实例发请求。
"""
from __future__ import annotations

import sys

from albuswall1.cli import run_cli
from albuswall1.entrypoint import should_launch_main
from albuswall1.main import main

if __name__ == "__main__":
    if should_launch_main():
        raise SystemExit(main())
    raise SystemExit(run_cli(sys.argv[1:]))
