#
"""命令层：注册表 + 参数 / 命令名解析。

``argv`` 子模块是**唯一**的命令行解析标准（POSIX sh 切词 + Python
字面量取值）：CLI 客户端、GUI 命令面板、脚本都应当从这里取
``parse_command_line`` / ``parse_argv`` / ``tokenize``，不要各写一份。
"""

from typing import TYPE_CHECKING

from .argv import (
    ArgvError, ParsedArgs, parse_argv, parse_command_line, tokenize,
)
from .exceptions import (
    CommandRegistryError, DuplicateCommand, RegistryFrozen, InvalidCommandName,
)
from .types import Authorizer, Handler, _EMPTY
from .model import Param, Command, ExecutionVerdict
from .registry import (
    CommandRegistry, resolve, get_default_registry, list_commands, command, _default,
)

if TYPE_CHECKING:
    from albuswall1.core import Container


def registry_command_registry(container: "Container"):
    container.register(
        "command_registry",
        get_default_registry,
        returns=CommandRegistry
    )
