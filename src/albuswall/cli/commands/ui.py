#
"""界面配置内省命令：``ui.shortcuts`` / ``ui.state``（都只读）。

为什么放在命令层
================

「设置系统」给普通用户看的第一屏，是「我能配什么、现在配的是什么」。配置项
本身已经有 ``setting.schema``，但界面还有两块配置不在 ``config.ini`` 里：

* **快捷键** —— 独立的 ``shortcuts.ini``（随包默认表 + 用户覆盖表，见
  :mod:`albuswall.ui.keymap.config`）；
* **界面状态** —— ``[window]`` 段（窗口几何 / 上次相册 / 网格列数），由
  presenter 在退出时回写。

两条命令都站在 :mod:`albuswall.ui.window.settings`（界面层的配置使用接口）
上，不自己拼路径、不自己读 INI：命令层只做「取数据」，排版交给
``cli.render``（默认表格，``--json`` 给设置页 / 脚本）。

依赖纪律
========

keymap 注册表由 UI 启动流程经 ``registry_shortcut_registry`` 写进容器的
``"shortcuts"`` 键，晚于命令装配 —— 所以这里**每个命令体内懒取**，并把它
（可能为 ``None``）原样交给接口：没有注册表时接口照样能读出配置文件里的
内容，只是少了 ``help`` 与「运行期生效键位」。同理，配置接口本身也在函数体
里 import：命令模块的 ``setup`` 不引入 Qt / UI 依赖。

CLI 示例::

    albuswall ui shortcuts                  # 表格：命令 / 默认键 / 生效键 / 来源
    albuswall ui shortcuts --source=user    # 只看用户改过的条目
    albuswall ui shortcuts --json           # 同样的数据，机器可读（设置页直接吃）
    albuswall ui state                      # 已保存的界面状态
"""

from __future__ import annotations

from typing import Any

from albuswall.core import Container

from ..command import CommandRegistry
from ._namespace import register_namespace
from ._params import opt

__all__: list[str] = []

#: 容器里 keymap 注册表的 key（由 ``registry_shortcut_registry`` 写入）。
SHORTCUT_REGISTRY_KEY = "shortcuts"

#: ``--source`` 的合法取值（``ui.shortcuts`` 的过滤开关）。
SOURCES: tuple[str, ...] = ("all", "default", "user", "slot", "none")


def _settings_module() -> Any:
    """懒取界面层配置接口（命令模块 import 期不引入 UI / Qt）。"""
    from albuswall.ui.window import settings

    return settings


def _shortcuts(container: Container) -> Any | None:
    """懒取 keymap 注册表；本进程没有就是 ``None``（不是错误）。"""
    return container.get(SHORTCUT_REGISTRY_KEY)


def setup(registry: CommandRegistry, container: Container) -> None:
    # 不在 setup 里解析任何依赖：keymap 注册表由 UI 启动流程后注册，
    # 配置接口在命令体内才 import（见模块 docstring）。
    _ = container

    @registry.command(
        "ui.shortcuts",
        help_="列出快捷键配置（默认表 / 用户覆盖 / 生效键位 / 冲突）",
        params=(
            opt("source", default="all", choices=SOURCES,
                help="只看某一来源的条目：all / default / user / slot / none"),
        ),
    )
    def ui_shortcuts(source: str = "all") -> dict[str, Any]:
        """快捷键配置：配置文件（默认表 + 用户覆盖）与运行期注册表合并后的视图。

        数据来自 :func:`albuswall.ui.window.settings.shortcut_config_info`：
        ``--source=user`` 只看用户改过的条目，``--source=none`` 看还没绑键位的
        命令。返回结构化视图，排版交给 ``cli.render``。
        """
        filter_ = str(source).strip().lower()
        info = _settings_module().shortcut_config_info(_shortcuts(container))
        entries = list(info.get("commands") or ())
        if filter_ != "all":
            entries = [
                entry for entry in entries
                if str(entry.get("source")) == filter_
            ]
        payload = dict(info)
        payload["commands"] = entries
        payload["filter"] = filter_
        return payload

    @registry.command(
        "ui.state",
        help_="输出已保存的界面状态（窗口几何 / 上次相册 / 网格列数）",
        params=(),
    )
    def ui_state() -> dict[str, Any]:
        """``[window]`` 段里的界面状态（presenter 退出时回写的那份）。

        只读：想改就 ``albuswall config set window.maximized true``，想清掉窗口
        几何就 ``config set window.geometry ''``。
        """
        snapshot = _settings_module().window_state()
        payload = snapshot.to_dict()
        payload["empty"] = bool(snapshot.empty)
        return payload

    register_namespace(
        registry,
        "ui",
        help_="界面配置内省（快捷键 / 界面状态；只读）",
        hint="改配置用 `albuswall config set/fetch`；这里只读。",
    )
