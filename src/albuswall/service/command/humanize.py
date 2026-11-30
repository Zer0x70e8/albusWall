#
"""输出模式（``--json`` / ``--human``）：参数工厂 + 值格式化 + 表格 / 字段排版。

**两条通道，一个默认**：命令的返回值是协议契约。默认（两个开关都不给）返回结构化
JSON——脚本、GUI、``json.tool`` 都能直接吃；``--human`` / ``-h`` 换成排好版的文本，
给人看。``--json`` 只是把默认显式说出来，它和 ``--human`` **互斥**（同时给是用法
错误，见 :func:`check_exclusive`）。例外是内置的 ``help``：它默认给文本（帮助本来就
是给人看的），``--json`` 才是机器可读那份。

**为什么文本在服务端生成**，而不是让 CLI 自己排版：CLI 拿到的只是 JSON 里的值，要
在终端里看到对齐的表格，文本必须由**掌握 schema 的那一侧**生成——也就是 handler，
而不是一个连"这一行有几个字段"都不知道的客户端。IPC 天然支持这条：handler 返回
``str`` 时它作为 JSON 字符串进帧（``json.dumps`` 转义换行，客户端解出后逐字还原），
``albusctl`` 的 ``_emit_result`` 对 ``str`` 原样打印、对 dict/list 才做 JSON 美化
——所以"文本输出"不需要协议改动。

**为什么不写在 CLI 里**：``albusctl`` 只做 argv → 请求 → 响应的搬运，不认识任何
业务命令（见 ``cli.py`` 的架构说明）。把排版写进 CLI 等于让客户端知道
``config.list`` 有哪些列，GUI / 脚本走同一套命令时就拿不到同样的视图。

本模块只提供**通用**工具（两个开关与互斥规则、标量格式化、两张版式）；"哪几列、
什么表头"是各命令域自己的事（见 ``handlers/config/_shared.py``）。同一份对齐逻辑
只此一处：``handlers/builtin.py`` 的 ``help`` 列表也走这里的 ``first_line`` /
``text_table``，不再各写一遍 ``ljust``。

``-h`` 的边界：``albusctl -h``（第一个词是 ``-h``）仍然是**帮助**，由
``cli.run_cli`` 在解析前拦下；``-h`` 出现在子命令参数里时才是 ``--human`` 的短选项
（``parse_argv`` 把它解析成 ``kwargs["h"]``，再由 ``Param.short`` 归一到 ``human``）。
所以下面 :func:`human_flag` 的 ``short="h"`` 只在命令参数位置生效。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Sequence

from albuswall.command import Param
from albuswall.command.exceptions import ArgumentBindingError

__all__ = [
    "check_exclusive",
    "first_line",
    "format_value",
    "human_flag",
    "human_output",
    "json_flag",
    "jsonable",
    "text_fields",
    "text_table",
    "truncate",
]


# ==================== 参数与模式 ====================

def human_flag(
        help_: str = "人类可读的文本输出（对齐表格 / 字段块）；与 --json 互斥",
) -> Param:
    """统一的 ``--human`` / ``-h`` 开关：所有设置类命令共用同一个名字与说明。"""
    return Param(
        "human", kind="flag", type=bool, default=False, short="h", help=help_,
    )


def json_flag(
        help_: str = "机器可读的 JSON 输出（默认即是）；与 --human 互斥",
) -> Param:
    """显式要求 JSON 的开关：值等于默认行为，作用是**互斥检查**与可读性。

    有了它，「我要 JSON」和「我要文本」才是两个对等的说法，而不是"多一个开关"与
    "什么都不给"；`--json` 出现在用法行里也顺便告诉用户默认是哪种。
    """
    return Param(
        "json", kind="flag", type=bool, default=False, short="j", help=help_,
    )


def check_exclusive(*, human: bool = False, json: bool = False) -> None:
    """两个输出开关不能同时给：给了就是用法错误（``bad_args`` / 64）。

    失败形态是 :class:`~albuswall.command.exceptions.ArgumentBindingError`——它
    就是"参数组合不合法"，与 ``_bind`` 报的缺参 / 未知选项同一棵树，因此
    ``albusctl`` 的退出码仍是 ``USAGE_ERROR``，翻译表不用多一条规则。
    """
    if human and json:
        raise ArgumentBindingError(
            "--human and --json are mutually exclusive: pick one output mode"
        )


def human_output(*, human: bool = False, json: bool = False) -> bool:
    """两个开关 → 是否输出人类可读文本。

    默认（都不给）是 ``False``，即 JSON；``--json`` 只是把这个默认说出来，与
    ``--human`` 同时出现时按 :func:`check_exclusive` 报错。
    """
    check_exclusive(human=human, json=json)
    return bool(human)


# ==================== 值 → 展示 / 协议 ====================

def jsonable(value: Any) -> Any:
    """递归转成 ``json.dumps`` 认得的形状；认不出的退化成 ``str``。

    ``Path`` → 字符串（``path.*`` 八项都是它），容器按元素递归，集合排序后成列表
    （集合本身无序，排序让同一份配置的两次输出逐字相同）。``int`` / ``bool`` /
    ``None`` / 字符串原样通过——把数字转成字符串会让 GUI 拿到假类型。
    """
    if value is None or isinstance(value, bool | int | float | str):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [jsonable(v) for v in value]
    if isinstance(value, set | frozenset):
        return sorted(jsonable(v) for v in value) if value else []
    return str(value)


def format_value(value: Any, *, none: str = "—") -> str:
    """一个值 → 表格/字段块里的短文本。

    与 :func:`jsonable` 的分工：那个是给机器看的（保留类型），这个是给人看的
    （``True`` → ``true``，空串 → ``""``，``None`` → ``—``，容器压成紧凑 JSON）。
    """
    if value is None:
        return none
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return value if value else '""'
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict | list | tuple | set | frozenset):
        return json.dumps(jsonable(value), ensure_ascii=False)
    return str(value)


def first_line(text: str) -> str:
    """多行帮助/说明的第一行（空文本给空串）。"""
    return text.split("\n", 1)[0] if text else ""


def truncate(text: str, width: int, *, ellipsis: str = "…") -> str:
    """把超宽的值截断成一个带省略号的前缀；``width<=0`` 视为不限制。"""
    if width <= 0 or len(text) <= width:
        return text
    if width <= len(ellipsis):
        return ellipsis[:width]
    return text[: width - len(ellipsis)] + ellipsis


# ==================== 版式 ====================

def text_table(
        header: Sequence[str] | None,
        rows: Iterable[Sequence[str]],
        *,
        indent: str = "  ",
        gap: int = 2,
        rule: bool = False,
) -> str:
    """按列对齐的纯文本表：每列补到该列最宽者，行尾不留空格。

    - ``header=None`` → 无表头（``help`` 的命令列表就是这种两列版式）；
    - ``rule=True`` → 表头下画一行 ``─``，视觉上把表头与数据分开；
    - 每行的**最后一个**单元格不补齐，之后直接 rstrip，所以短行（例如没有别名的
      命令）不会被拉出一串尾随空格。

    宽度按 ``len`` 计算（CJK 全角算 1 个字符宽度，和 ``help`` 现有输出一致）：终端
    里含中文的行会略为参差，但同一列的**数据结构**对齐，脚本 diff 也稳定。
    """
    body = [[str(cell) for cell in row] for row in rows]
    if header is not None:
        body.insert(0, [str(cell) for cell in header])
    if not body:
        return ""

    ncols = max(len(row) for row in body)
    widths = [
        max((len(row[i]) for row in body if i < len(row)), default=0)
        for i in range(ncols)
    ]
    joiner = " " * gap

    lines: list[str] = []
    for index, row in enumerate(body):
        cells = [
            cell if i + 1 == len(row) else cell.ljust(widths[i])
            for i, cell in enumerate(row)
        ]
        lines.append((indent + joiner.join(cells)).rstrip())
        if rule and header is not None and index == 0:
            lines.append((indent + joiner.join(
                "─" * width for width in widths
            )).rstrip())
    return "\n".join(lines)


def text_fields(pairs: Iterable[tuple[str, str]], *, indent: str = "  ") -> str:
    """``键: 值`` 的对齐字段块（键按最长者补齐，值对齐到同一列）。"""
    items = [(str(key), str(value)) for key, value in pairs]
    if not items:
        return ""
    width = max(len(key) for key, _ in items)
    return "\n".join(
        f"{indent}{key.ljust(width)}  {value}".rstrip() for key, value in items
    )
