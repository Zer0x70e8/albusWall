#
"""命令适配层装配入口。

``MODULES`` 是**固定名单**：每个模块提供一个 ``setup(registry, container)``。

新增域时在 ``MODULES`` 里加一行，**不要**用目录扫描自动发现：注册顺序和
失败点都会变得不可预测。
"""

from __future__ import annotations

from albuswall.command import CommandRegistry
from albuswall.core import Container

from . import builtin
from ._protocol import HandlerModule

MODULES: tuple[HandlerModule, ...] = (builtin,)


def setup(registry: CommandRegistry, container: Container) -> None:
    """按 ``MODULES`` 顺序注册所有命令（``freeze()`` 之前调用恰好一次）。"""
    for module in MODULES:
        assert isinstance(module, HandlerModule), (
            f"{module.__name__} 未实现 HandlerModule 契约（缺 setup）"
        )
        module.setup(registry, container)
