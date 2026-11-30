#
"""``config`` 命令子包：软件设置（``config.ini`` 等）的命令行入口。

命令面（``albusctl config.<verb>``）——刻意只覆盖「设置」，不暴露完整配置器::

    config.list                     列出设置项与当前值（含类型 / 待落盘）
    config.get     <name>           读一项设置
    config.set     <name> <value>   改一项（只改内存，标记待落盘）
    config.reset   <name>           恢复一项的声明默认值（同样只改内存）
    config.status                   落盘情况：哪些改动还没写回文件
    config.flush                    立即把待落盘的行写回文件
    config.files                    配置文件在哪、读没读到

**两种输出，一个默认**：不给开关、或显式 ``--json``（``-j``）→ 结构化 JSON（脚本 /
GUI）；``--human``（``-h``）→ 排好版的文本（表格 / 字段块）。两者**互斥**，同时给
是 ``bad_args`` / 64，且在**动状态之前**报出来（``config.set`` 不会先写一半内存）。
文本在**服务端**生成——IPC 把 ``str`` 结果当字符串传，``albusctl`` 原样打印，所以
不需要动协议；规则与排版实现只有一份，在 ``service/command/humanize.py``（两个开关
+ 互斥规则 + 通用版式）与 ``_shared.py``（各命令显示哪几列）。

内置 ``help`` 是唯一例外：默认就给文本（帮助本就给人看），``--json`` 才是机器可读
那份——但互斥规则与 ``config.*`` 共用同一份实现。注意 ``albusctl -h``（第一个词）
仍然是帮助，只有出现在子命令参数位上的 ``-h`` 才是 ``--human``。

**范围是有意的取舍**：``configue`` 的装配期动词（``register_item`` /
``unregister_file`` / ``new_namespace`` / 全量 ``reload`` / 直接读写原始条目表）不
映射成命令。它们是"配置器"的能力，属于装配代码与测试，不是用户的"设置"；一旦
暴露，命令面就从「软件设置」退化成「配置器调试壳」，还要为每种拼写维护一套校验。
这里每个命令都只回答用户会问的问题：有哪些、现在什么值、改成什么、落盘了没有。

**落盘语义**（三条命令共用一套说明）：``set`` / ``reset`` 只改内存并标脏，
``status`` 报告待落盘行数，落盘时机有两个——显式的 ``flush``，或主进程退出时的
``app.on_exit(facade.flush)``（见 ``main._boot``）。所以 CLI 里改完不立刻
``flush`` 也不会丢，只是文件要等进程退出才变。

装配：``handlers/__init__.py`` 的 ``MODULES`` 显式列出本包，``setup`` 被调用恰好
一次（``freeze()`` 之前）。依赖纪律与其它 handler 相同——本包只调
``config_settings`` 服务，不 import ``configue`` 的条目表，也**不**自己持有门面。
"""

from __future__ import annotations

from albuswall.command import CommandRegistry
from albuswall.core import Container
from albuswall.service.config_settings import ConfigSettingsService

from . import _mutate, _query

__all__ = ["setup"]


def setup(registry: CommandRegistry, container: Container) -> None:
    """注册 ``config`` 命名空间与它的全部子命令。

    ``container.require`` 在顶部解析一次、闭包捕获：缺 ``config_settings`` 时是
    启动期 ``MissingDependencyError``，而不是用户敲命令时才炸的 ``None``。
    """
    settings: ConfigSettingsService = container.require("config_settings")

    # 显式建父节点：``register`` 也会自动补，但那样 ``config`` 一行没有帮助文本，
    # ``help`` 列表里就只剩一串 ``config.xxx``。
    registry.namespace(
        "config",
        help_="软件设置：查看 / 修改 config.ini 里的项，并决定何时写回文件",
    )

    _query.setup(registry, settings)
    _mutate.setup(registry, settings)
