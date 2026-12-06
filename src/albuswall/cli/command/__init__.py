#
"""命令机制：模型（``Command`` / ``Param``）+ 注册表 + 分派器 + 异常。

这是 ``cli`` 里**唯一**的「命令长什么样」的定义处，实现命令的模块
（:mod:`albuswall.cli.commands`）只从这里取 ``Command`` / ``Param`` / ``setup``
所需的类型，不再各自发明一套参数声明。

======================  ======================================================
:class:`Param`          一个参数：``pos`` / ``opt`` / ``flag`` + 类型 / 缺省 / 选择集
:class:`Command`        一条命令：路径、handler、``groups`` / ``acl``、
                        ``params``、``pass_raw`` / ``pass_subject`` / ``external``
:class:`CommandRegistry` 注册 + 冻结 + 解析（别名 / 命名空间）+ 可执行性判定
:class:`Dispatcher`     ``(path, args, kwargs)`` → 参数绑定 → 调 handler → 异常收口
======================  ======================================================

分派器与注册表都不碰协议、不碰终端、不碰容器：**协议**属于 ``cli._service``，
**渲染**属于 ``cli.render``，**装配**属于 ``cli.bootstrap``。所以同一套命令既能
被 IPC 调用，也能在测试里直接 ``Dispatcher(registry).dispatch(...)``。
"""

from __future__ import annotations

from .dispatcher import Dispatcher
from .exceptions import (
    ArgumentBindingError,
    BadRequest,
    CommandFailed,
    CommandNotExecutable,
    CommandRegistryError,
    DispatchError,
    DispatchTimeout,
    DispatchUnavailable,
    DuplicateCommand,
    InvalidCommandName,
    RegistryFrozen,
    UnknownCommand,
)
from .model import Command, ExecutionVerdict, Param
from .registry import (
    CommandRegistry,
    command,
    get_default_registry,
    list_commands,
    resolve,
)
from .types import Authorizer, Handler

__all__ = [
    # 模型
    "Command",
    "ExecutionVerdict",
    "Param",
    "Authorizer",
    "Handler",
    # 注册表
    "CommandRegistry",
    "command",
    "get_default_registry",
    "list_commands",
    "resolve",
    # 分派
    "Dispatcher",
    # 注册期异常
    "CommandRegistryError",
    "DuplicateCommand",
    "RegistryFrozen",
    "InvalidCommandName",
    # 执行期异常
    "DispatchError",
    "BadRequest",
    "UnknownCommand",
    "CommandNotExecutable",
    "ArgumentBindingError",
    "CommandFailed",
    "DispatchTimeout",
    "DispatchUnavailable",
]
