#
"""输出友好化：命令结果（JSON 结构）→ 人读文本 / 机器可读 JSON。

本模块是 CLI **唯一的渲染层**（``cli.cli`` 的 phase 6 调它）。规矩只有一条：
**命令只返回结构，排版只在这里**。所以 ``cli.commands`` 里没有任何
``render_table`` / ``fmt == "json"`` 分支——同一份数据既能排版给人看，也能
``--json`` 给脚本。

两种格式（``--format=json`` / ``--format json`` / ``--json`` 都认）::

    table   默认，给人看：``key: value`` 对齐块、同构 dict 列表 → 表格、
            嵌套容器缩进展开（CJK 按显示宽度补空格，不依赖颜色）
    json    ``json.dumps(..., ensure_ascii=False, indent=2)`` —— **自动美化**：
            结果里若是 JSON 文本（命令把 JSON 当字符串返回，或某列存的是 JSON），
            解析出来再按缩进美化；解不成 JSON 就原样输出（"字符串就是最终输出"
            的惯例不变）
    compact 与 ``json`` 同源，只是不缩进（``--compact``）：给脚本 / 管道用

递归规则（``table``）：

* ``str`` 原样；标量 ``str``；``None`` → ``-``；布尔在**表格单元格**里是
  ``✓`` / ``-``（:func:`mark`）；
* ``Mapping`` → 对齐的 ``key: value``，值有多行就缩进到键下面；
* ``list`` 里同构的 ``Mapping`` → 表；全标量的列表 → 逗号连接一行；其余 → 编号块；
* 空容器 → ``-``。

输出选项的摘除也在这里（:func:`output_options`）：``--json`` / ``--format`` /
``--compact`` 是**客户端**的显示选项，不该转发给实例，也不该出现在 handler 的
参数里::

    fmt, request = output_options(parse_argv(argv))

本模块只处理字符串与结构：**不** import service / 容器 / Qt，也不碰终端能力
检测——输出走 ``cli.cli`` 的 logger，那才是 stdout / stderr 的分界。
"""

from __future__ import annotations

import json
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .argv import ArgvError

__all__ = [
    "DEFAULT_FORMAT",
    "FORMATS",
    "display_width",
    "mark",
    "output_options",
    "progress_line",
    "render",
    "render_table",
]

#: ``--format`` 的合法取值（顺序即错误提示里的顺序）。``compact`` 就是
#: "不缩进的 json"（``--compact`` 也落到它上面），与 ``json`` 同一份渲染。
FORMATS: tuple[str, ...] = ("table", "json", "compact")

#: 缺省格式：给人看。要机器可读就在命令行加 ``--json``。
DEFAULT_FORMAT = "table"

#: 位置参数里被当成「格式提示」的词：``--format json`` 会拆成
#: ``kwargs["format"]=True`` + 位置参数 ``"json"``（见 ``cli.argv`` 的规则）。
_FORMAT_HINTS: tuple[str, ...] = FORMATS

_MARK_ON = "✓"
_MARK_OFF = "-"
_INDENT = "  "

#: 空容器的占位（与 ``None`` 的占位一致，读起来不占眼）。
_EMPTY = "-"


# ==================== 入参归一 ====================

def _as_bool(value: Any) -> bool:
    """选项值 → 布尔：``--json=false`` 这类写法按字符串解释（同 argv 的字面量规则）。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in ("false", "0", "no", "off", "")
    return bool(value)


def output_options(
        request: Mapping[str, Any],
) -> tuple[str, dict[str, Any]]:
    """解析结果 → ``(format, 去掉输出选项的请求)``。

    输出选项是**客户端**的事，所以这里既解析它们，也把它们从请求里摘掉：
    转发给实例的 ``params`` 与本地 handler 收到的参数里都不该出现
    ``format`` / ``json``。

    Args:
        request: ``cli.argv.parse_argv`` 的结果（``{"cmd", "args", "kwargs"}``）。

    Returns:
        ``format`` 是 :data:`FORMATS` 之一；第二个元素是**新 dict**（不改入参），
        可以直接交给 ``local`` / ``remote``。

    Raises:
        ArgvError: ``--format`` 给了不认识的值（用法错误，退出码 64）。
    """
    kwargs = dict(request.get("kwargs") or {})
    fmt = kwargs.pop("format", None)
    if _as_bool(kwargs.pop("json", False)):
        fmt = "json"
    # ``--compact`` 就是"不缩进的 json"：与 ``--json`` 同时给时它赢（更具体的
    # 那一个，与书写顺序无关），所以放在最后判。
    if _as_bool(kwargs.pop("compact", False)):
        fmt = "compact"

    positional: list[Any] = []
    for token in request.get("args") or []:
        lowered = str(token).strip().lower()
        if lowered in _FORMAT_HINTS:
            fmt = lowered                       # --format json 的写法
        else:
            positional.append(token)

    if fmt is None or fmt is True:              # 只写了 --format，没给值
        fmt = DEFAULT_FORMAT
    fmt = str(fmt).strip().lower()
    if fmt not in FORMATS:
        raise ArgvError(
            f"unknown --format {fmt!r}; expected one of {', '.join(FORMATS)}"
        )
    return fmt, {
        "cmd": request.get("cmd"),
        "args": positional,
        "kwargs": kwargs,
    }


# ==================== 渲染 ====================

def mark(flag: Any) -> str:
    """布尔 → ``✓`` / ``-``（不依赖颜色 / 终端能力）。"""
    return _MARK_ON if flag else _MARK_OFF


def render(value: Any, fmt: str = DEFAULT_FORMAT) -> str:
    """结果 → 文本。

    * ``json``：容器按 JSON 缩进（``ensure_ascii=False``，中文原样）；``str``
      若本身就是 JSON 文本就先解析再美化（:func:`_maybe_json`），否则原样返回
      —— 命令行工具的惯例是「字符串就是最终输出」；
    * ``compact``：与 ``json`` 同源但不缩进（``--compact``，给脚本 / 管道）；
    * ``table``（默认）：见模块 docstring 的递归规则。
    """
    if fmt == "compact":
        return _json(value, compact=True)
    if fmt == "json":
        return _json(value)
    return _human(value)


def render_table(
        headers: Sequence[str],
        rows: Iterable[Sequence[Any]],
) -> str:
    """渲染成等宽文本表；空 ``rows`` 也会给出表头。"""
    head = [str(header) for header in headers]
    body = [[_cell(value) for value in row] for row in rows]
    widths = [_display_width(header) for header in head]
    for row in body:
        for index, cell in enumerate(row):
            if index < len(widths):
                widths[index] = max(widths[index], _display_width(cell))

    lines = [
        "  ".join(_pad(header, widths[i]) for i, header in enumerate(head)).rstrip(),
        "  ".join("-" * width for width in widths),
    ]
    for row in body:
        cells = [
            _pad(cell, widths[i]) if i < len(widths) else cell
            for i, cell in enumerate(row)
        ]
        lines.append("  ".join(cells).rstrip())
    return "\n".join(lines)


def _json(value: Any, *, compact: bool = False) -> str:
    """JSON 文本：``str`` 自动美化（见 :func:`_maybe_json`），其余 ``json.dumps``。"""
    indent = None if compact else 2
    if isinstance(value, str):
        if compact:
            return value
        decoded = _maybe_json(value)
        if decoded is None:
            return value
        return json.dumps(decoded, ensure_ascii=False, indent=indent,
                          default=str)
    return json.dumps(value, ensure_ascii=False, indent=indent, default=str)


def _maybe_json(text: str) -> Any:
    """``str`` → 解析出来的 JSON **容器**；不是 JSON / 只是标量 → ``None``。

    只认 ``dict`` / ``list``：``"123"`` / ``"true"`` / ``""abc""`` 这种合法但
    没有形状的标量 JSON 不该被"美化"（一行 JSON 美化完还是一行，只会白改一遍
    输出）；普通文本（命令的最终输出）自然解析失败 → ``None`` → 原样返回。
    """
    stripped = text.strip()
    if not stripped or stripped[0] not in "[{":
        return None                     # 快筛：容器 JSON 一定以 [ 或 { 开头
    try:
        decoded = json.loads(stripped)
    except (ValueError, TypeError):
        return None
    return decoded if isinstance(decoded, (dict, list)) else None


def _compact(value: Any) -> str:
    """单行 JSON：标量列表 / 表格里的容器单元格用。"""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, default=str)


def _human(value: Any) -> str:
    """人读格式的总入口。"""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return _mapping(value)
    if isinstance(value, (list, tuple)):
        return _sequence(list(value))
    return _scalar(value)


def _mapping(value: Mapping[Any, Any]) -> str:
    """``key: value`` 对齐块；值是容器就缩进到键下面。"""
    items = [(str(key), item) for key, item in value.items()]
    if not items:
        return _EMPTY
    width = max(_display_width(key) for key, _ in items)
    lines: list[str] = []
    for key, item in items:
        if _is_inline(item):
            # 一行能放下：按最长的键对齐冒号
            lines.append(_pad(key, width) + ": " + _inline(item))
            continue
        # 多行块：键后面直接冒号，别被对齐出来的空格撑开
        lines.append(f"{key}:")
        lines.extend(_INDENT + line for line in _human(item).splitlines())
    return "\n".join(lines)


def _is_inline(value: Any) -> bool:
    """这个值能否挤在一行里：标量、空容器、全标量的列表。"""
    if not isinstance(value, (Mapping, list, tuple)):
        return True
    if not value:
        return True                     # 空容器 → ``-``
    if isinstance(value, Mapping):
        return False
    return all(not isinstance(item, (Mapping, list, tuple)) for item in value)


def _inline(value: Any) -> str:
    """一行的表示：标量走 ``_scalar``；标量列表用逗号连；其余单行 JSON。"""
    if isinstance(value, (list, tuple)):
        if not value:
            return _EMPTY
        if all(not isinstance(item, (Mapping, list, tuple)) for item in value):
            return ", ".join(_scalar(item) for item in value)
        return _compact(value)
    if isinstance(value, Mapping):
        return _compact(value) if value else _EMPTY
    return _scalar(value)


def _sequence(value: list[Any]) -> str:
    """列表：同构 dict → 表格；标量 → 一行一个；其余 → 编号块。"""
    if not value:
        return _EMPTY
    if all(isinstance(item, Mapping) for item in value):
        keys = list(value[0].keys())
        if all(list(item.keys()) == keys for item in value):
            return render_table(
                [str(key) for key in keys],
                [[item[key] for key in keys] for item in value],
            )
    if all(not isinstance(item, (Mapping, list, tuple)) for item in value):
        return "\n".join(_scalar(item) for item in value)

    blocks: list[str] = []
    for index, item in enumerate(value, start=1):
        lines = _human(item).splitlines() or [""]
        blocks.append(f"{index}. {lines[0]}")
        blocks.extend(_INDENT + line for line in lines[1:])
    return "\n".join(blocks)


def _scalar(value: Any) -> str:
    """标量：``None`` 是 ``-``，其余 ``str``。"""
    if value is None:
        return _EMPTY
    return str(value)


def _cell(value: Any) -> str:
    """表格单元格：``None`` → ``-``，布尔 → ``✓`` / ``-``，列表 → 逗号连，其余单行 JSON。"""
    if value is None:
        return _EMPTY
    if isinstance(value, bool):
        return mark(value)
    if isinstance(value, (Mapping, list, tuple)):
        return _inline(value)
    return str(value)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _display_width(text))


def display_width(text: str) -> int:
    """终端显示宽度：东亚宽字符（W/F）算 2 列，其余算 1 列。

    表格对齐与进度条裁剪都按它算：拿 ``len()`` 会在一行中文上把表格 / 进度条
    撑歪（"一个汉字占两格"）。
    """
    return sum(
        2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        for char in text
    )


#: 内部别名（历史写法：本模块一直叫它 ``_display_width``）。
_display_width = display_width


# ==================== 进度条（多段回传的可视化） ====================

#: 进度条的填充字符。
_BAR_FULL = "#"
_BAR_EMPTY = "-"
#: 进度条宽度范围（窄了看不出来，宽了挤掉文字）。
_BAR_MIN = 10
_BAR_MAX = 28


def progress_line(
        payload: Mapping[str, Any],
        *,
        width: int = 80,
        fallback_label: str = "",
) -> str:
    """一条进度帧 → **一行**文本（不换行、不超过 ``width`` 显示宽度）。

    ``payload`` 的形状由发送方定（见 ``albuswall.cli.progress``），这里只认三个
    常见字段，其余忽略::

        {"label": "送进回收站", "current": 500, "total": 5435, "message": "3.2 GB"}

    * ``total`` 有值 → ``label [####------] 500/5435  9%  message``；
    * ``total`` 缺省 / 0 → 没有条（不知道总量就别假装知道）：
      ``label 500  message``；
    * ``label`` 缺省 → 用 ``fallback_label``（通常是命令名）。

    纯字符串函数：**不**探测终端、**不**判断 tty —— 那两件事在 ``cli.cli``。
    """
    label = str(payload.get("label") or fallback_label or "")
    message = str(payload.get("message") or "")
    try:
        current = int(payload.get("current") or 0)
    except (TypeError, ValueError):
        current = 0
    raw_total = payload.get("total")
    try:
        total = int(raw_total) if raw_total is not None else 0
    except (TypeError, ValueError):
        total = 0

    head = f"{label} " if label else ""
    tail = f" {message}" if message else ""

    if total > 0:
        percent = max(0, min(100, int(current * 100 / total)))
        fixed = (
            display_width(head) + len(tail)
            + 2                              # ``[]``
            + len(str(current)) + len(str(total)) + 1   # ``500/5435``
            + 6                              # ``  9% `` 这类百分比位
        )
        bar_width = max(_BAR_MIN, min(_BAR_MAX, width - fixed))
        filled = int(bar_width * percent / 100)
        body = "[" + _BAR_FULL * filled + _BAR_EMPTY * (bar_width - filled) + "]" \
            + f" {current}/{total} {percent:>3}%"
    else:
        body = str(current)

    return _truncate(head + body + tail, width)


def _truncate(text: str, width: int) -> str:
    """按**显示宽度**截断（超出时末尾补 ``…``）。"""
    if width <= 0 or display_width(text) <= width:
        return text
    out: list[str] = []
    used = 0
    for char in text:
        char_width = display_width(char)
        if used + char_width > width - 1:
            break
        out.append(char)
        used += char_width
    return "".join(out) + "…"
