#
"""插件包：发现层 + ``[plugin]`` 段的声明。

两块东西：

* :mod:`albuswall.plugin.discovery` —— **发现**：「把模块 import 进来」，注册
  动作是 import 的副作用（模块顶层的 ``@plugin``）。它只依赖 stdlib，所以相对
  :class:`~albuswall.core.plugins.PluginManager` 是叶子；
* :mod:`albuswall.plugin.conf` —— **配置**：``[plugin]`` 段的声明与读取
  （``main_loop``：主循环那个容器键选哪个选项）。它认 ``configue``，因此**不**
  在本 ``__init__`` 里 import（那会让「只想要发现层」的调用方也拉起配置器）；
  需要它的一方（``main`` 的模块级 import、``core.options`` 的选择器、
  ``plugins.builtin_ui``）自己 import；
* :mod:`albuswall.plugin.bootstrap` —— **装配**：``entry.main._boot`` 里插件处理的
  那一块（读 ``[plugin_disables]`` + 发现并 ``setup`` 第一方插件包），入口是
  ``setup_plugins(container)``。它同样认 ``configue``（禁用列表在主配置里），
  所以也不在本 ``__init__`` 里 import。

历史说明：本包曾同时承载 ``declaration`` / ``manager`` 两个 UI 子插件模块，
它们在 ``wip/configue1-refactor`` 分支的重构里随 UI 子系统一起下线。新的插件
系统在 :mod:`albuswall.core.plugins`（``@plugin`` / ``PluginManager``）。

发现层只负责「import 模块」，注册动作来自模块顶层 ``@plugin`` 的副作用：

- :func:`discover_package` —— 第一方插件包（默认 ``albuswall.plugins``）；
- :func:`discover_entry_points` —— 第三方 ``entry_points`` 声明；
- :func:`discover_directory` —— 用户脚本目录；
- :func:`discover_all` —— 以上三者的便捷组合（**不推荐**，优先用
  ``PluginManager.load_builtin`` / ``load_entry_points`` / ``load_directory``，
  它们各自 ``import`` 完立刻把 ``_pending`` 收进管理器）。
"""

from .discovery import (
    ENTRY_POINT_GROUP,
    discover_all,
    discover_directory,
    discover_entry_points,
    discover_package,
)

__all__ = [
    "ENTRY_POINT_GROUP",
    "discover_all",
    "discover_directory",
    "discover_entry_points",
    "discover_package",
]
