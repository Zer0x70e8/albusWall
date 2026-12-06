#
"""``[cli]`` 段的声明：命令面开关。

**声明必须早于 ``setup_config`` 的那次 load**：配置器只填充"已声明"的行，
晚于 load 才声明的键会被跳过（运行时值等于没写）。所以本模块独立成文件，
由 ``main._boot`` 的**模块级 import** 登记——命令面的装配（端点 / 注册表 /
handler）依旧全在 ``albuswall.plugins.cli``，本模块只声明一个布尔开关。

``false`` 只关命令面（``help`` / ``version`` 与业务命令都不挂），**不**关 IPC
端点——端点是否 bind 由 ``[ipc] enabled`` 单独决定（``infrastructure.ipc``）。
"""

from __future__ import annotations

from typing import Final

from albuswall.__about__ import __config_file_name__
from albuswall.configue import (
    MISSING,
    DefaultNamespace,
    Namespace,
    configclass,
    get_value,
)

__all__ = ["CLI_ENABLED_KEY", "CLI_SECTION", "CliConf", "cli_enabled"]

#: 配置段名：``[cli]``。
CLI_SECTION: Final[str] = "cli"

#: 开关字段名：``enabled``。
CLI_ENABLED_KEY: Final[str] = "enabled"

#: 声明绑定的配置文件：``albuswall.__about__`` 定死的主配置文件。
_CONFIG_FILE_NAME: Final[str] = __config_file_name__

#: 声明绑定的命名空间：与 ``[log]`` 同为主配置文件的默认命名空间。
_NAMESPACE = DefaultNamespace


# noinspection bad-assignment
@configclass(_CONFIG_FILE_NAME, (CLI_SECTION,), namespace=_NAMESPACE)
class CliConf:
    """``[cli]`` 段的声明视图。

    ``enabled``：是否启用命令面（``help`` / ``version`` / ``config.*`` 以及
    ``album.*`` / ``source.*`` 这些经 IPC 提供的方法）。``false`` 只关命令面，
    **不**关 IPC 端点——端点是否 bind 由 ``[ipc] enabled`` 单独决定。
    """

    enabled: bool = True


def cli_enabled(namespace: Namespace | None = None) -> bool:
    """``[cli] enabled``：命令面是否启用。

    未声明或没有值（配置文件没读 / 没有默认值）按**启用**处理：禁用必须由用户
    显式写出。
    """
    ns = _NAMESPACE if namespace is None else namespace
    value = get_value(ns, _CONFIG_FILE_NAME, (CLI_SECTION, CLI_ENABLED_KEY))
    return True if value is MISSING else bool(value)
