#
"""参数解析：一行命令 / argv → JSON 就绪的 ``{"cmd", "args", "kwargs"}``。

标准只有两条，都照 Python 自己的来：

* **切词**用 :func:`shlex.split`——POSIX 规则：``''`` / ``""`` 去引号、``\\``
  转义、引号可跨空白、空引号保留为空词；引号不闭合抛 :class:`ArgvError`。
* **取值**用 :func:`ast.literal_eval`——``3`` → 整数、``1.5`` → 浮点、
  ``True`` / ``None`` / ``[1, 2]`` / ``{"k": 1}`` / ``'x'`` 都是 Python 字面量；
  不是字面量的词原样保留成字符串（``a`` → ``"a"``），空词是 ``""``。
  注意 Python 没有小写字面量：``false`` 是字符串，布尔要写 ``False``。

**列表**（``[...]``）：一个值以 ``[`` 开头就以 ``]`` 结尾，可以跨多个词。
能当 Python 列表字面量读就照读（``[6]`` → ``[6]``，``[[1], [2]]`` 也认）；
读不出来时按逗号 / 空白切元素，每个元素再按字面量解释，裸词成为字符串::

    --l1 a 2          →  ["a", 2]
    --l2 [e, "d"]     →  ["e", "d"]      （引号已在切词时去掉，元素是裸词）
    --l3=[6]          →  [6]

所以「逗号分隔」只是读不成字面量时的兜底；元素里要带逗号，就把整个列表写成
合法字面量再引起来：``--k='["a,b", "c"]'``。

选项规则（POSIX 风格，和 ``argparse`` 一致的部分照抄）：

* ``--name=value``   → ``kwargs["name"]`` 取一个词并按字面量解释；
* ``--name a b c``   → 吃掉其后**连续的非选项**词：0 个 → ``True``，
  1 个 → 该值，多个 → 列表（保序）。所以 ``--h True`` → ``True``，
  ``--h 1 2`` → ``[1, 2]``；
* ``-x`` / ``-xyz``  → 单横线选项，名字是横线后的全部字符（**不做**短选项
  聚合：聚合要先知道哪个字母吃值，本层没有 schema）；
* ``--``             → 其后全部按位置参数处理；
* 负数（``-1`` / ``-2.5`` / ``-1e-3``）是值不是选项（同 ``argparse``）；
* 同一个名字出现多次 → 按出现顺序合并成列表（``--k 1 --k 2`` → ``[1, 2]``）。

``cmd`` 是第一个词，**原样字符串**（不取字面量）：``cmd list`` 的 ``cmd`` 就是
``"cmd"``；没有词时为 ``None``。

返回值只用 JSON 原生类型（``str`` / ``int`` / ``float`` / ``bool`` / ``None`` /
``list`` / ``dict``），所以可以直接 ``json.dumps``（:func:`dumps` 是它的薄包装）::

    >>> parse_command_line('cmd a "b" 3 -e --f --g=True --h True')
    {"cmd": "cmd",
     "args": ["a", "b", 3],
     "kwargs": {"e": True, "f": True, "g": True, "h": True}}
"""

from __future__ import annotations

import ast
import json
import re
import shlex
from collections.abc import Mapping, Sequence
from typing import Any

__all__ = [
    "ArgvError",
    "dumps",
    "literal",
    "params",
    "parse_argv",
    "parse_command_line",
    "tokenize",
]

#: 负数形态的词：按字面量当值，不当选项（与 ``argparse`` 对负数的处理一致）。
_NEGATIVE = re.compile(r"^-(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eE][-+]?\d+)?$")

#: 列表元素的分隔：逗号与任意空白（读不成 Python 字面量时才用）。
_LIST_SEP = re.compile(r"[,\s]+")


class ArgvError(ValueError):
    """命令行无法解析：引号不闭合、选项名为空等。

    派生自 ``ValueError``：这就是「输入不合法」的标准语义，调用方按
    ``ValueError`` 捕获也不会漏。
    """


# ==================== 切词 ====================

def tokenize(line: str) -> list[str]:
    """把一行命令切成词（POSIX ``shlex`` 规则，不做取值解释）。

    Raises:
        ArgvError: 引号不闭合。
    """
    try:
        return shlex.split(line)
    except ValueError as e:                 # shlex 抛的 "No closing quotation"
        raise ArgvError(str(e)) from e


# ==================== 取值 ====================

def literal(word: str) -> Any:
    """一个词 → Python 字面量；不是字面量就保留原字符串。"""
    if word == "":
        return ""
    try:
        return ast.literal_eval(word)
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return word


def _list_value(text: str) -> list[Any]:
    """``[...]`` 文本 → 列表。

    先当 Python 列表字面量读（嵌套、字典元素、引号里的逗号都照 Python 走）；
    读不出来才按逗号 / 空白切元素，每个元素再按字面量解释。
    """
    try:
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        inner = text.strip()[1:-1]
        return [literal(part) for part in _LIST_SEP.split(inner) if part]
    if isinstance(value, list):
        return value
    raise ArgvError(f"not a list: {text!r}")


def _value(word: str) -> Any:
    """一个词 → 值：列表优先看 ``[...]``，其余按 Python 字面量。"""
    stripped = word.rstrip()
    if stripped.startswith("["):
        if not stripped.endswith("]"):
            raise ArgvError(f"unterminated list: {word!r}")
        return _list_value(stripped)
    return literal(word)


def _list_text(tokens: Sequence[str], i: int, first: str) -> tuple[str, int]:
    """从 ``first`` 起往后吃词，直到某个词以 ``]`` 结尾；返回 (文本, 下一个下标)。"""
    parts = [first]
    n = len(tokens)
    while not parts[-1].rstrip().endswith("]"):
        if i >= n:
            raise ArgvError(f"unterminated list: {' '.join(parts)!r}")
        parts.append(tokens[i])
        i += 1
    return " ".join(parts), i


def _next_value(tokens: Sequence[str], i: int) -> tuple[Any, int]:
    """读 ``tokens[i]`` 起的一个值；``[`` 开头且没闭合就接着吃后面的词。"""
    tok = tokens[i]
    stripped = tok.rstrip()
    if stripped.startswith("[") and not stripped.endswith("]"):
        text, i = _list_text(tokens, i + 1, tok)
        return _list_value(text), i
    return _value(tok), i + 1


def _is_option(tok: str) -> bool:
    """``tok`` 是否按选项处理（单横线 ``-`` 与负数不算）。"""
    return (len(tok) > 1 and tok.startswith("-")
            and not _NEGATIVE.match(tok))


def _split_option(tok: str) -> tuple[str, str | None]:
    """选项词 → ``(name, raw_value|None)``；名字为空就报错。"""
    body = tok[2:] if tok.startswith("--") else tok[1:]
    name, sep, raw = body.partition("=")
    if not name:
        raise ArgvError(f"empty option name in {tok!r}")
    return name, (raw if sep else None)


def _set(kwargs: dict[str, Any], name: str, value: Any) -> None:
    """写入一个选项值；同名重复出现按出现顺序合并成列表。"""
    if name not in kwargs:
        kwargs[name] = value
        return
    merged = kwargs[name]
    if not isinstance(merged, list):
        merged = [merged]
    else:
        merged = list(merged)
    if isinstance(value, list):
        merged.extend(value)
    else:
        merged.append(value)
    kwargs[name] = merged


def _collect_values(tokens: Sequence[str], i: int) -> tuple[list[Any], int]:
    """从 ``i`` 起收集连续的非选项词，作为上一个选项的值。"""
    values: list[Any] = []
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "--" or _is_option(tok):
            break
        value, i = _next_value(tokens, i)
        values.append(value)
    return values, i


def _sequence(values: list[Any]) -> Any:
    """0 个 → ``True``；1 个 → 该值；多个 → 列表。"""
    if not values:
        return True
    if len(values) == 1:
        return values[0]
    return values


# ==================== 入口 ====================

def parse_argv(argv: Sequence[str]) -> dict[str, Any]:
    """解析**已切好**的 argv（``sys.argv[1:]``：引号已由 shell 摘掉）。

    Returns:
        ``{"cmd": str | None, "args": list, "kwargs": dict}``——JSON 原生类型。
    """
    tokens = [t if isinstance(t, str) else str(t) for t in argv]
    cmd: str | None = tokens[0] if tokens else None
    args: list[Any] = []
    kwargs: dict[str, Any] = {}
    end_of_flags = False
    i = 1 if tokens else 0
    n = len(tokens)

    while i < n:
        tok = tokens[i]

        if end_of_flags:
            value, i = _next_value(tokens, i)
            args.append(value)
            continue

        if tok == "--":
            end_of_flags = True
            i += 1
            continue

        if not _is_option(tok):
            value, i = _next_value(tokens, i)
            args.append(value)
            continue

        name, raw = _split_option(tok)
        if raw is not None:
            # 内联写法：`--k=[6]` 是闭合的；`--k=[a,` 还得接着吃后面的词。
            stripped = raw.rstrip()
            if stripped.startswith("[") and not stripped.endswith("]"):
                text, i = _list_text(tokens, i + 1, raw)
                _set(kwargs, name, _list_value(text))
                continue
            _set(kwargs, name, _value(raw))
            i += 1
            continue

        values, i = _collect_values(tokens, i + 1)
        _set(kwargs, name, _sequence(values))

    return {"cmd": cmd, "args": args, "kwargs": kwargs}


def parse_command_line(line: str) -> dict[str, Any]:
    """解析一整行命令：先按 POSIX 规则切词，再走 :func:`parse_argv`。"""
    return parse_argv(tokenize(line))


def params(parsed: Mapping[str, Any]) -> dict[str, Any]:
    """解析结果 → 命令参数：``{"args": [...], "kwargs": {...}}``。

    与 IPC 请求里的 ``params`` 同形，所以 ``cli.local`` 的 handler 入参、
    ``cli.remote`` 的请求体、服务端 ``_service`` 解出来的东西是同一个形状。
    """
    return {
        "args": list(parsed.get("args") or []),
        "kwargs": dict(parsed.get("kwargs") or {}),
    }


def dumps(parsed: Mapping[str, Any], *, indent: int | None = 2) -> str:
    """把解析结果打成 JSON 文本（``ensure_ascii=False``，中文原样保留）。"""
    return json.dumps(parsed, ensure_ascii=False, indent=indent)

