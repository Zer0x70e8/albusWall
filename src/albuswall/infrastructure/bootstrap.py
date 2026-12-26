#
"""兼容门面：基础设施的登记表**只有一份**，在包的 ``__init__.py`` 里。

这里以前另抄了一张 ``_REG_MAP``（还多一个 ``ipc``）。两张表的实际后果是：往一处
加基础设施（比如 ``job_service``），真启动的实例读的却是另一处 —— key 变成"没
登记"，而 ``cli._service`` 只会打一条 warning 就把整个命令域跳过（表现是
``albuswall job list`` → ``unknown method: 'job'``）。

所以这份文件现在只做转发：表与函数都指向 :mod:`albuswall.infrastructure` 里那
唯一的实现。``register_ipc`` 不在那张表里 —— IPC 端点的装配归 ``cli.bootstrap``
（见包的 docstring），要单独取就直接 import 它。
"""

from __future__ import annotations

from . import _REG_MAP, registry_infrastructure

__all__ = ["_REG_MAP", "registry_infrastructure"]
