#
"""命令适配层装配入口（最小实现）。

原包的 ``MODULES`` 里排了一长串业务域 handler；这里只留两个：

* ``builtin`` —— 诊断 / 自省命令（``ping`` / ``version`` / ``parse`` /
  ``help``），不依赖任何业务 service；
* ``config``  —— 配置自省命令（``config.registry`` / ``config.info`` /
  ``config.keys`` / ``config.get``，外加裸 ``config`` 入口），只看
  ``config_registry`` / ``config`` 两个容器键。

新增域时在 ``MODULES`` 里加一行，**不要**用目录扫描自动发现：注册顺序和
失败点都会变得不可预测。
"""

from __future__ import annotations

from albuswall1.command import CommandRegistry
from albuswall1.core import Container

from . import builtin, config
from ._protocol import HandlerModule

MODULES: tuple[HandlerModule, ...] = (builtin, config)


def setup(registry: CommandRegistry, container: Container) -> None:
    """按 ``MODULES`` 顺序注册所有命令（``freeze()`` 之前调用恰好一次）。"""
    for module in MODULES:
        assert isinstance(module, HandlerModule), (
            f"{module.__name__} 未实现 HandlerModule 契约（缺 setup）"
        )
        module.setup(registry, container)
