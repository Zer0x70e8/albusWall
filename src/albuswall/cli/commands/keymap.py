#
"""快捷键层内省命令：``keymap.slots``（只读）。

列出运行实例里登记过的所有 ``ShortcutSlot``（id / help / 兜底键位），并顺带
给出「同一组键位绑了多条命令」的冲突对。只返回结构，排版交给 ``cli.render``。

初始化契约
----------
keymap 注册表由 UI 启动流程经 ``albuswall.ui.keymap.registry_shortcut_registry``
写进容器的 ``"shortcuts"`` 键，晚于命令装配——所以这里**每个命令体内懒取**，
取不到就提示「本进程没有注册表」并返回（退出码 0）。仅装配（``setup``）不会
往注册表里塞任何东西，``load_shortcuts()`` 的时机仍归调用方。

依赖纪律：只按属性读容器里的对象（鸭子类型），**不 import**
``albuswall.ui.keymap`` —— 命令层不反向依赖 UI 层，也就不引入 Qt。

CLI 示例::

    albuswall keymap slots               # 表格：id / help / default_keys
    albuswall keymap slots --json        # 同样的数据，JSON
"""

from __future__ import annotations

from typing import Any

from albuswall.core import Container

from ..command import CommandRegistry
from ._namespace import register_namespace

__all__: list[str] = []

#: 容器里 keymap 注册表的 key（由 ``registry_shortcut_registry`` 写入）。
SHORTCUT_REGISTRY_KEY = "shortcuts"

_NOT_WIRED = (
    "shortcut registry is not registered in this process: nothing called "
    "registry_shortcut_registry(container) yet. Start the GUI (or wire the "
    "container) and retry."
)


def _shortcuts(container: Container) -> Any | None:
    """懒取 keymap 注册表；本进程没有就是 ``None``（不是错误）。"""
    return container.get(SHORTCUT_REGISTRY_KEY)


def _conflicts(reg: Any) -> list[dict[str, list[str]]]:
    """一键多命令的冲突对（keymap 的 ``conflicts()`` 只返回长度 > 1 的项）。"""
    result: list[dict[str, list[str]]] = []
    for keys, commands in (reg.conflicts() or {}).items():
        slot_ids = [str(c) for c in commands]
        if len(slot_ids) < 2:
            continue
        result.append({"keys": [str(keys)], "slot_ids": slot_ids})
    return result


def setup(registry: CommandRegistry, container: Container) -> None:
    # 不在这里解析 keymap 注册表：它由 UI 启动流程后注册（见模块 docstring）。
    _ = container

    @registry.command(
        "keymap.slots",
        help_="列出快捷键槽与冲突（只读）",
        params=(),
    )
    def keymap_slots() -> dict[str, Any]:
        shortcuts = _shortcuts(container)
        if shortcuts is None:
            return {"slots": [], "conflicts": [], "notice": _NOT_WIRED}

        slots = list(shortcuts.slots())
        entries = [
            {
                "id": str(getattr(slot, "id", "?")),
                "help": str(getattr(slot, "help", "") or ""),
                "default_keys": [
                    str(k) for k in (getattr(slot, "default_keys", ()) or ())
                ],
            }
            for slot in slots
        ]
        payload: dict[str, Any] = {
            "slots": entries,
            "conflicts": _conflicts(shortcuts),
        }
        if not entries:
            payload["notice"] = "no slots registered"
        return payload

    register_namespace(
        registry,
        "keymap",
        help_="快捷键层内省（slots；只读）",
    )
