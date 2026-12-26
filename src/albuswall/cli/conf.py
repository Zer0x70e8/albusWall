"""``[cli]`` 段的声明：命令面开关（``enabled``）。

**声明必须早于 ``setup_config`` 的那次 load**：配置器只填充「已声明」的行，
晚于 load 才声明的键会被跳过（运行时值等于没写）—— ``[cli] enabled = false``
那时会静默失效。所以这一行要由某个**在 phase 1 之前就被 import 到的模块**声明：
``entry.main`` 的模块级 import（``from albuswall.cli.conf import CliConf``）。

**为什么不并进 ``cli/bootstrap.py``**（声明放在使用处那条一般规则的例外）：
声明可以放在使用它的地方，前提是那个模块在 load 之前能被 import 到。而
``cli.bootstrap`` 顶上就 import ``._service``，``_service`` 又 import
``.commands``（整棵命令面）—— 主实例 boot 时把命令面拉进进程，正是
``plugins/cli.py`` 那条「宿主 boot 不 import ``albuswall.cli`` 的任何装配函数」
要避免的事。代价最小的是让声明自己住在这里：它只认 ``configue``，不带任何装配。

命令面的装配（端点 / 注册表 / handler）全在 ``cli.bootstrap``（``registry_cli`` /
``mount_cli``，由插件 ``plugins.cli`` 装载）；它 import 本模块并再导出
``CliConf`` / ``cli_enabled`` / ``CLI_SECTION`` / ``CLI_ENABLED_KEY``，取用方
（``plugins.cli`` 以外的地方）因此不必认识 ``conf`` 这个文件名。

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
