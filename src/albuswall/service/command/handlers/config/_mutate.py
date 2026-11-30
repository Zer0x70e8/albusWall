#
"""``config`` 的写命令：修改、恢复默认、立即落盘。

与 :mod:`._query` 的分界是一条**承诺**：``set`` / ``reset`` 只改内存并标脏，返回
的 ``pending`` 是"还没写回文件"的行数，``note`` 明确告诉用户默认要等主进程退出
才落盘；``flush`` 才是唯一立即写磁盘的动词。把这条界线画在命令层（而不是"set 顺
手 flush"），是因为设置常常成组改——改三项落三次盘既慢又会把中间态写进文件。

``--json`` / ``--human`` 与只读命令同一套（互斥、默认 JSON）：排版在
:mod:`._shared`，这里只选版式。开关在**动状态之前**解析，所以"两个都给"不会先写
一半内存再报错。
"""

from __future__ import annotations

from typing import Any

from albuswall.command import CommandRegistry, Param
from albuswall.service.config_settings import (
    ALL_NAMESPACES,
    DEFAULT_NAMESPACE,
    ConfigSettingsService,
)

from ...humanize import human_flag, human_output, json_flag
from ._shared import flush_text, namespace_param, setting_view, write_text

__all__ = ["OUTPUT_FLAGS", "setup"]

#: 写类命令的固定说明：一次只改内存，落盘是显式/退出时的事。
_PENDING_NOTE = (
    "已改内存，尚未写回文件；`config.flush` 立即落盘，"
    "或关闭主进程时自动落盘。"
)

#: 两个输出开关：所有设置类命令共用的同一对参数。
OUTPUT_FLAGS = (human_flag(), json_flag())

#: ``reset`` 的参数面：项名 + 命名空间 + 输出开关。
_RESET_PARAMS = (
    Param("name", kind="pos", required=True,
          help="设置项名；只有声明了默认值的项可恢复"),
    namespace_param(),
    *OUTPUT_FLAGS,
)


def setup(registry: CommandRegistry, settings: ConfigSettingsService) -> None:
    """注册三条写命令（依赖已在 handle 里闭包捕获）。"""

    @registry.command(
        "config.set",
        help_="修改一项设置（只改内存并标记待落盘；落盘见 config.flush / config.status）",
        params=(
            Param("name", kind="pos", required=True,
                  help="设置项名，点号分隔，如 ui.theme / log.level"),
            Param("value", kind="pos", required=True,
                  help="新值；按该设置的声明类型转换（int / bool / 路径 …）"),
            namespace_param(),
            *OUTPUT_FLAGS,
        ),
    )
    def config_set(
            name: str, value: Any, namespace: str = DEFAULT_NAMESPACE,
            human: bool = False, json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        updated = settings.set(name, value, namespace=namespace)
        result = {
            "setting": setting_view(updated),
            "pending": settings.status(namespace=namespace)["pending"],
            "note": _PENDING_NOTE,
        }
        return write_text(result) if text else result

    @registry.command(
        "config.reset",
        help_="把一项设置恢复成声明的默认值（同样只改内存并标记待落盘）",
        params=_RESET_PARAMS,
    )
    def config_reset(
            name: str, namespace: str = DEFAULT_NAMESPACE, human: bool = False,
            json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        updated = settings.reset(name, namespace=namespace)
        result = {
            "setting": setting_view(updated),
            "pending": settings.status(namespace=namespace)["pending"],
            "note": _PENDING_NOTE,
        }
        return write_text(result) if text else result

    @registry.command(
        "config.flush",
        help_="立即把待落盘的设置写回文件"
              "（只写脏行，文件里的注释与未改内容原样保留）",
        params=(
            namespace_param(default=ALL_NAMESPACES, all_scopes=True),
            *OUTPUT_FLAGS,
        ),
    )
    def config_flush(
            namespace: str = ALL_NAMESPACES, human: bool = False,
            json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        result = settings.flush(namespace=namespace)
        result["namespace"] = namespace
        result["note"] = (
            "已写回。" if result["total"] else "没有待落盘的改动，文件未触碰。"
        )
        return flush_text(result) if text else result
