#
"""远端命令的**域清单**：``albuswall <域> [<子命令>] ...`` 的第一段。

这里只有一份静态清单，用途是客户端 ``help`` 的发现（客户端不 import 服务端
注册表——那会把整个 service 层拖进启动路径）。命令名与说明的真值在
``cli/commands/<域>.py`` 的 ``setup`` 里，两侧一致由
``tests/test_cli/test_commands.py`` 钉住（漏加一行就会红）。

客户端**不做**动词折行：``config list`` 原样发给实例，由实例侧的 ``<域>``
命名空间入口转发到 ``config.list``（见
:func:`albuswall.cli.remote.forward.resolve`）。
"""

from __future__ import annotations

__all__ = ["COMMAND_DOMAINS"]

#: 实例侧的业务命令域（``cli/commands/__init__.py`` 的 ``MODULES`` 的镜像）。
COMMAND_DOMAINS: tuple[str, ...] = (
    "album",
    "asset",
    "config",
    "dedupe",
    "import",
    "job",
    "keymap",
    "source",
    "tag",
    "task",
    "thumbnail",
    "trash",
    "ui",
)
