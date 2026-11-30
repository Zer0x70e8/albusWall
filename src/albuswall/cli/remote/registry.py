#
"""远端命令名表：客户端知道有哪些命令在实例那边执行。

这张表是 **动词解析** 的唯一真值来源：``config list`` 能拼成 ``config.list``，
是因为 ``"config.list"`` 在这里登记过（见 ``cli.remote.forward.resolve``）；
没登记的拼写一律原样当方法名发给实例。

命令的实现都在实例那一侧（``cli._config`` → ``service.config_settings``），
这里只有名字与一句话说明，用于 ``help`` 提示。新增远端命令要同时改两处：
本表 + ``cli._config`` 的 ``_COMMANDS``。
"""

from __future__ import annotations

__all__ = ["REMOTE_COMMANDS"]

#: 命令名 → 一句话说明。
REMOTE_COMMANDS: dict[str, str] = {
    "config.list": "列出设置项与当前值（--namespace=all 覆盖全部命名空间）",
    "config.get": "读取一项设置：config get <name> [--namespace=default]",
    "config.set": "修改一项设置（只改内存，标记待落盘）：config set <name> <value>",
    "config.reset": "把一项设置恢复成声明的默认值（同样只改内存）",
    "config.status": "落盘情况：哪些改动还没写回文件",
    "config.flush": "立即把待落盘的行写回文件",
    "config.files": "配置文件在哪、读没读到",
}
