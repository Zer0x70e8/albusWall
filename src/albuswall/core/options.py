#
"""应用级选项：选项注册表 → 「容器里那几个可替换项」。

分两层，本模块是第二层：

* :mod:`albuswall.utils.options` —— 通用工具：``key -> 多个选项``，按配置选一个，
  不 import ``core``、不 import ``configue``；
* 本模块 —— 应用自己的那几项：谁的 key 叫什么、默认选项是谁、配置从哪条读。

目前只有一个可替换项，也就是「主循环用哪个实现」：

=========================  ==================================================
容器键 / 选项 key           ``main_loop``（``[plugin] main_loop`` 决定选哪个）
默认选项                    ``headless``（core 自己登记，永远可用）
选项                        ``headless``（core）/ ``builtin``（``plugins.builtin_ui``）
=========================  ==================================================

**为什么默认选项是 headless 而不是 builtin**：默认选项是「配置没表态、或者点
名的选项没人登记」时的兜底，所以它必须是**某个总能提供它的主体**登记的那一个
——core 能保证 ``HeadlessMainLoop`` 存在，界面插件不能保证 PySide6 装过。
「装了界面就用界面」这件事写在 ``[plugin] main_loop`` 的**默认值**里
（:data:`albuswall.plugin.conf.BUILTIN_OPTION`），不写在注册表的兜底里：兜底
负责「一定能起来」，配置负责「选哪个」。

本模块只 import ``core`` 内部与 ``utils``：``[plugin] main_loop`` 的读取在选项
选择器里**延迟 import**（:mod:`albuswall.plugin.conf` 认 ``configue``，而
``core`` 不在 import 期认识 ``configue``）。
"""

from __future__ import annotations

from typing import Any

from albuswall.utils.options import OptionRegistry

from .main_loop import HeadlessMainLoop

__all__ = [
    "HEADLESS_OPTION",
    "MAIN_LOOP_KEY",
    "build_default_options",
]

#: 容器里主循环那一项的键名（也是选项注册表的 key、``[plugin]`` 段的字段名）。
MAIN_LOOP_KEY = "main_loop"

#: 主循环的默认选项：无界面主循环，core 自己提供，永远可用。
HEADLESS_OPTION = "headless"


def _select_main_loop(container: Any) -> str | None:
    """读 ``[plugin] main_loop``，回答主循环要选哪个选项。

    延迟 import：本模块的 import 期不认识 ``configue``（见模块 docstring），
    而这条读取只在**解析主循环**那一刻发生一次。

    配置不可读（没有声明过 ``[plugin]``，比如单测或不带配置器的宿主）时返回
    ``None`` = 没有意见 → 用默认选项（headless）。
    """
    try:
        from albuswall.plugin.conf import configured_main_loop
    except ImportError:                      # 配置层被剥掉的最小宿主
        return None
    return configured_main_loop(container)


def build_default_options() -> OptionRegistry:
    """构造应用默认的选项注册表：只有 ``main_loop`` 一项，兜底是 headless。

    插件在此之上登记自己的候选（``plugins.builtin_ui`` 登记的 ``builtin`` 就是
    主循环的第二个选项，写法是 ``@app.option("main_loop", "builtin")``）；宿主
    可以 ``set_explicit`` 直接指定。
    """
    registry = OptionRegistry()
    registry.define(
        MAIN_LOOP_KEY,
        default=HEADLESS_OPTION,
        select=_select_main_loop,
    )

    @registry.register(MAIN_LOOP_KEY, HEADLESS_OPTION, source="core")
    def make_headless(_container: Any) -> HeadlessMainLoop:
        """默认选项的工厂：无界面主循环。

        core 自己就是它的提供者，所以「配置没表态」和「点名的选项没人登记」
        这两条路都一定有得可回落。
        """
        return HeadlessMainLoop()

    return registry
