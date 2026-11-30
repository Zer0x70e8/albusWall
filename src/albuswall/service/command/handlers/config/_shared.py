#
"""``config`` 子包的共用件：一项设置的两种视图（JSON / 人类可读）+ 参数。

三个理由单独成文件：

* ``_query`` / ``_mutate`` 都要返回"一行设置"，视图形状必须**只有一份**——
  ``config.get`` 与 ``config.set`` 的字段名不能各自演化；
* 七个命令的 ``--human`` 排版只能有一处：哪个命令显示哪几列是**本域的**决定，
  但"怎么对齐、值怎么显示"是 :mod:`...humanize` 的通用实现，这里只填内容；
* 值在 handler 这里就转干净：响应要过 ``json.dumps``（IPC 不带 ``default=``），
  ``Path`` / ``tuple`` / ``set`` 直接发会炸在服务端。

JSON 视图（:func:`setting_view`）与文本视图（:func:`settings_text` 等）读的是
**同一份** :class:`~albuswall.service.config_settings.Setting`，因此两种输出不会
互相说谎。
"""

from __future__ import annotations

from typing import Any, Sequence

from albuswall.command import Param
from albuswall.service.config_settings import (
    ALL_NAMESPACES,
    DEFAULT_NAMESPACE,
    Setting,
)

from ...humanize import format_value, jsonable, text_fields, text_table, truncate

__all__ = [
    "ALL_NAMESPACES",
    "DEFAULT_NAMESPACE",
    "NAMESPACES",
    "files_text",
    "flush_text",
    "namespace_param",
    "setting_text",
    "setting_view",
    "settings_text",
    "status_text",
    "write_text",
]

#: 门面里真正装东西的命名空间（``setup_config`` 的 default + cache + state）。
NAMESPACES: tuple[str, ...] = ("default", "cache", "state")

#: 表格里 VALUE 列的展示上限：``path.*`` 是绝对路径，整条铺开会把表撑到一百多列。
VALUE_WIDTH: int = 46

#: 落盘状态的两种说法：表格、字段块、清单共用同一套词。
_DIRTY = "待落盘"
_CLEAN = "已落盘"


# ==================== 参数 ====================

def namespace_param(
        *, default: str = DEFAULT_NAMESPACE, all_scopes: bool = False,
) -> Param:
    """``--namespace`` 参数：``choices`` 让 ``_bind`` 当场拒掉拼错的名字。

    ``all_scopes`` 为真时额外接受 ``all``——只有**读全部 / 落盘全部**这两个语义用
    得到它；``get`` / ``set`` 面对 ``all`` 无从下手，因此不给这个选项。
    """
    choices = (*NAMESPACES, ALL_NAMESPACES) if all_scopes else NAMESPACES
    return Param(
        "namespace", kind="opt", type=str, default=default,
        choices=choices, help=f"命名空间（默认 {default}）",
    )


# ==================== JSON 视图 ====================

def setting_view(setting: Setting) -> dict[str, Any]:
    """一条 :class:`Setting` → IPC 响应里的一行（字段名面向用户，不是内部表名）。"""
    return {
        "name": setting.name,
        "namespace": setting.namespace,
        "file": setting.file,
        "type": setting.type_name,
        "value": jsonable(setting.value),
        "default": jsonable(setting.default) if setting.has_default else None,
        "has_default": setting.has_default,
        "loaded": setting.loaded,
        "dirty": setting.dirty,
    }


# ==================== 文本视图（--human） ====================
#
# 排版本身（补列、对齐、行尾清理）在 ``service/command/humanize.py``；这里只决定
# "每条命令显示哪几列、用哪种版式"，所以七个命令不会各写一套 ljust。

def settings_text(items: Sequence[Setting], *, namespace: str) -> str:
    """``config.list --human``：按命名空间分组的两列对齐表。"""
    lines = [f"设置项（namespace={namespace}，共 {len(items)} 项）"]
    if not items:
        lines.append("  (无设置项)")
        return "\n".join(lines)

    groups: dict[str, list[Setting]] = {}
    for item in items:
        groups.setdefault(item.namespace, []).append(item)

    for scope in sorted(groups):
        members = sorted(groups[scope], key=lambda row: row.name)
        rows = [
            [
                item.name,
                truncate(format_value(item.value), VALUE_WIDTH),
                item.type_name,
                _DIRTY if item.dirty else "",
            ]
            for item in members
        ]
        lines.append("")
        lines.append(f"[{scope}]")
        lines.append(text_table(("NAME", "VALUE", "TYPE", "FLAG"), rows, rule=True))
    return "\n".join(lines)


def setting_text(setting: Setting) -> str:
    """``config.get --human``：一项设置的全部字段。"""
    return "\n".join([
        f"{setting.name}  ({setting.namespace} / {setting.file})",
        text_fields([
            ("当前值", format_value(setting.value)),
            ("类型", setting.type_name),
            ("默认值",
             format_value(setting.default) if setting.has_default else "(未声明)"),
            ("来源", "已从文件读取" if setting.loaded else "仅有声明"),
            ("落盘", _DIRTY if setting.dirty else _CLEAN),
        ]),
    ])


def files_text(files: Sequence[dict[str, Any]], *, namespace: str) -> str:
    """``config.files --human``：配置文件的位置与读取状态。"""
    lines = [f"配置文件（namespace={namespace}，共 {len(files)} 个）"]
    if not files:
        lines.append("  (无配置文件)")
        return "\n".join(lines)
    rows = [
        [
            row["namespace"],
            row["file"],
            "已读取" if row["loaded"] else "未读取",
            row["path"],
        ]
        for row in files
    ]
    lines.append(text_table(("NAMESPACE", "FILE", "LOADED", "PATH"), rows, rule=True))
    return "\n".join(lines)


def status_text(status: dict[str, Any]) -> str:
    """``config.status --human``：待落盘清单 + 默认落盘时机的说明。"""
    if not status["pending"]:
        body = "落盘情况：没有待落盘的改动（内存与文件一致）。"
    else:
        rows = [
            [
                row["name"],
                truncate(format_value(row["value"]), VALUE_WIDTH),
                row["file"],
            ]
            for row in status["dirty"]
        ]
        body = "\n".join([
            f"落盘情况：{status['pending']} 项待落盘",
            "",
            text_table(("NAME", "VALUE", "FILE"), rows, rule=True),
        ])
    return f"{body}\n\n提示: {status['note']}"


def write_text(result: dict[str, Any]) -> str:
    """``config.set`` / ``config.reset --human``：一行结论 + 待落盘数 + 提示。"""
    setting = result["setting"]
    value = truncate(format_value(setting["value"]), VALUE_WIDTH)
    return "\n".join([
        f"{setting['name']} = {value}  ({setting['type']}, {setting['file']})",
        f"待落盘: {result['pending']} 项",
        f"提示: {result['note']}",
    ])


def flush_text(result: dict[str, Any]) -> str:
    """``config.flush --human``：写回了什么；没脏行时原样给服务的说明。"""
    if not result["total"]:
        return result["note"]
    written = ", ".join(
        f"{scope}={count}" for scope, count in result["written"].items()
    )
    return "\n".join([
        f"已写回 {result['total']} 项（{written}）",
        f"剩余待落盘: {result['pending']} 项",
    ])
