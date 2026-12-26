#
"""Global hook registry."""

from .types import HooksMap, Hooks, HookNames

__all__ = ["hooks_map", "register", "unregister"]

#: 事件表。``select_config`` / ``select_plugins`` 是那两个 host-only 槽位在
#: resolve 之前跑一次的钩子（见 :mod:`albuswall.core.slot`）。主循环不再有
#: ``select_loop``：它已经是选项注册表的 key，插件在 ``setup`` 里登记候选就行，
#: 不需要等到「选择那一刻」——选谁由配置决定（:mod:`albuswall.core.options`）。
hooks_map: HooksMap = {
    "boot": [], "init": [],
    "loop": [], "exit": [],
    "on_error": [], "on_fatal": [],
    "select_config": [], "select_plugins": [],
}


def register(event: HookNames, hook: Hooks, *, first: bool = False) -> None:
    """Append a hook. No dedup — call it once per hook.

    ``first=True`` 插到表头而不是表尾：给「别人读我之前得先有我的东西」这类
    插件用（``builtin_ui`` 的 ``init`` 装配就是这样：其它插件的 ``on_init``
    一上来就 ``container.get("main_window")``）。插到哪儿是**顺序**问题，撤销
    仍然是按 hook 本体摘（见 :func:`unregister`），所以不会因为位置变了撤不掉。
    """
    hooks = hooks_map[event]
    if first:
        hooks.insert(0, hook)  # type: ignore[arg-type]
    else:
        hooks.append(hook)  # type: ignore[arg-type]


def unregister(event: HookNames, hook: Hooks) -> bool:
    """Remove a hook. Returns True if removed.

    撤销是插件回滚的唯一手段：``PluginContext`` 记录自己追加的每个 hook，
    setup 失败时逐个撤销。同一个 hook 重复登记时只会撤销一个（与 ``register``
    不去重的语义对称）。
    """
    try:
        hooks_map[event].remove(hook)  # type: ignore[arg-type]
        return True
    except ValueError:
        return False
