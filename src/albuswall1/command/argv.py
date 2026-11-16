# -*- coding: utf-8 -*-
"""命令行 / argv 解析：POSIX sh 风格切词 + Python 字面量取值。

**唯一标准**：任何入口（CLI 客户端、将来的 GUI 命令面板、脚本）把「一行
命令」变成 ``(cmd, args, kwargs)`` 都走本模块，不要各自再写一份。
规则只有两类：切词（POSIX sh）与取值（Python 字面量）。

切词（:func:`tokenize`，POSIX sh 规则）
---------------------------------------
* 空白（空格 / 制表符 / 换行）分隔；引号可跨越空白；
* ``'...'`` 内部原样，不做任何转义（``'`` 自身不能出现在其中）；
* ``"..."`` 内部只有 ``\\`` ``"`` ``$`` ``` `` 换行 需要转义，其余反斜杠原样；
* 引号外 ``\\<char>`` 转义该字符；``\\`` + 换行 = 续行（两者都丢掉）；
* 片段可拼接：``a"b c"d`` → ``ab cd``；``''`` 保留为空串；
* 不做变量展开 / 通配 / 命令替换 / 注释——本模块是分词器，不是 shell；
* 引号不闭合 → :class:`ArgvError`。

取值（Python 字面量）
---------------------
每个字词交给 ``ast.literal_eval``；失败则保留原字符串，空串保留 ``""``。
``"a"`` 经切词去掉引号后是裸词 ``a``（不是合法字面量）→ 字符串 ``"a"``；
``1`` → 整数 ``1``；``True`` / ``None`` / ``[1,2]`` / ``{"k":1}`` 同样可用。
注意 Python 没有小写字面量：``--k=false`` 是字符串 ``"false"``（用 ``bool``
判断时为真）。取反请写 ``--no-k``，或写 ``--k=False``。

选项（POSIX 风格 + 多值约定）
-----------------------------
* ``--name=value``   → ``kwargs["name"] = value``（值取一个词，按字面量解释）
* ``--name a b c``   → 取其后**连续的非选项字词**作为值（遇到下一个选项、
  ``--`` 或结尾即停）：0 个 → ``True``；1 个 → 该值；多个 → 列表（保序）
* ``-x`` / ``-xyz``  → 单横线选项，名字就是横线后的全部字符。**不做**短选项
  聚合（``-abc`` 不拆成 ``a``/``b``/``c``）：聚合需要 schema 才能判定「哪个
  字母吃值」，本层没有 schema。取值规则同 ``--name``
* ``--no-name``      → ``kwargs["name"] = False``（本项目既有约定；只对
  **不带 ``=``** 的写法生效，``--no-name=x`` 是名为 ``no-name`` 的普通选项）
* ``--``             → 其后全部是位置参数（开关/取值截止）
* 负数（``-1`` / ``-2.5`` / ``-.5`` / ``1e-3`` 带符号形式）按字面量当位置
  参数或值，不算选项（与 ``argparse`` 对负数的处理一致）
* 同一个名字出现多次 → 按出现顺序收成列表：``--k 1 --k 2`` → ``[1, 2]``

``cmd`` 是第一个字词（**原样字符串**，不做字面量解释）；没有字词时为
``None``。

多值会「吃」掉后面的字词，所以开关要么写在最后，要么写成 ``--flag=true``：

    cmd 1 "a" --k=1 --k1 2 2   →  cmd="cmd", args=[1, "a"],
                                   kwargs={"k": 1, "k1": [2, 2]}
    help parse --all           →  args=["parse"], kwargs={"all": True}
    help --all parse           →  kwargs={"all": "parse"}（parse 被当作 all 的值）
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass, field
from typing import Any, Sequence

__all__ = [
    "ArgvError",
    "ParsedArgs",
    "parse_argv",
    "parse_command_line",
    "tokenize",
]

#: 切词用的空白（POSIX 的 ``IFS`` 默认值里与本模块相关的部分）
_WHITESPACE = " \t\n\r\f\v"

#: 双引号内 ``\`` 能转义的字符（POSIX 规定其余反斜杠原样保留）
_DQ_ESCAPABLE = '\\"$`\n'

#: 负数形态的字词：按字面量当值，不当选项。
_NEGATIVE = re.compile(r"^-(?:(?:\d+(?:\.\d*)?)|(?:\.\d+))(?:[eE][-+]?\d+)?$")


class ArgvError(ValueError):
    """命令行无法解析（引号不闭合、选项名为空等）。"""


@dataclass
class ParsedArgs:
    """解析结果：``{cmd, args, kwargs}``。"""

    cmd: str | None = None
    args: list[Any] = field(default_factory=list)
    kwargs: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """``{"cmd": ..., "args": [...], "kwargs": {...}}``。"""
        return {"cmd": self.cmd, "args": list(self.args),
                "kwargs": dict(self.kwargs)}

    def params(self) -> dict[str, Any]:
        """IPC 请求里的 ``params`` 形状：``{"args": [...], "kwargs": {...}}``。"""
        return {"args": list(self.args), "kwargs": dict(self.kwargs)}


# ==================== 切词 ====================

def tokenize(line: str) -> list[str]:
    """把一行命令按 POSIX sh 规则切成字词（不做任何取值解释）。

    :raises ArgvError: 引号不闭合。
    """
    words: list[str] = []
    buf: list[str] = []
    started = False  # 已经开始一个词？用于保留 '' / "" 这种空串
    i, n = 0, len(line)

    def flush() -> None:
        nonlocal started
        words.append("".join(buf))
        buf.clear()
        started = False

    while i < n:
        ch = line[i]

        if ch in _WHITESPACE:
            if started:
                flush()
            i += 1
            continue

        if ch == "'":
            started = True
            i += 1
            end = line.find("'", i)
            if end < 0:
                raise ArgvError("unterminated single quote")
            buf.append(line[i:end])
            i = end + 1
            continue

        if ch == '"':
            started = True
            i += 1
            while True:
                if i >= n:
                    raise ArgvError("unterminated double quote")
                c = line[i]
                if c == '"':
                    i += 1
                    break
                if c == "\\" and i + 1 < n and line[i + 1] in _DQ_ESCAPABLE:
                    if line[i + 1] != "\n":  # 双引号内续行同样被丢弃
                        buf.append(line[i + 1])
                    i += 2
                    continue
                buf.append(c)
                i += 1
            continue

        if ch == "\\":
            started = True
            if i + 1 < n:
                if line[i + 1] != "\n":  # 续行：反斜杠与换行都丢掉
                    buf.append(line[i + 1])
                i += 2
            else:
                buf.append("\\")  # 末尾孤立反斜杠按原样保留
                i += 1
            continue

        started = True
        buf.append(ch)
        i += 1

    if started:
        flush()
    return words


# ==================== 取值 ====================

def _literal(word: str) -> Any:
    """字词 → Python 字面量；不是字面量就保留原字符串。"""
    if word == "":
        return ""
    try:
        return ast.literal_eval(word)
    except (ValueError, SyntaxError, RecursionError, MemoryError):
        return word


def _is_option(tok: str) -> bool:
    """``tok`` 是否作为选项处理（单横线 ``-`` 与负数不算）。"""
    return (len(tok) > 1 and tok.startswith("-")
            and not _NEGATIVE.match(tok))


def _set(kwargs: dict[str, Any], key: str, value: Any) -> None:
    """写入一个选项值；同名重复出现按出现顺序合并成列表。"""
    if key not in kwargs:
        kwargs[key] = value
        return
    merged = kwargs[key]
    if not isinstance(merged, list):
        merged = [merged]
    else:
        merged = list(merged)
    if isinstance(value, list):
        merged.extend(value)
    else:
        merged.append(value)
    kwargs[key] = merged


def _collect_values(tokens: Sequence[str], i: int) -> tuple[list[Any], int]:
    """从 ``i`` 起收集连续的非选项字词作为选项值。"""
    values: list[Any] = []
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if tok == "--" or _is_option(tok):
            break
        values.append(_literal(tok))
        i += 1
    return values, i


def _sequence(values: list[Any]) -> Any:
    """0 个 → ``True``；1 个 → 该值；多个 → 列表。"""
    if not values:
        return True
    if len(values) == 1:
        return values[0]
    return values


def _split_option(tok: str) -> tuple[str, str | None]:
    """选项 token → ``(name, raw_value|None)``；名字为空则 :class:`ArgvError`。"""
    body = tok[2:] if tok.startswith("--") else tok[1:]
    name, sep, raw = body.partition("=")
    if not name:
        raise ArgvError(f"empty option name in {tok!r}")
    return name, (raw if sep else None)


# ==================== 入口 ====================

def parse_argv(argv: Sequence[str]) -> ParsedArgs:
    """解析**已切好**的 argv（``sys.argv[1:]`` 这种，引号已由调用方摘掉）。"""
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
            args.append(_literal(tok))
            i += 1
            continue

        if tok == "--":
            end_of_flags = True
            i += 1
            continue

        if not _is_option(tok):
            args.append(_literal(tok))
            i += 1
            continue

        name, raw = _split_option(tok)
        if raw is not None:
            _set(kwargs, name, _literal(raw))
            i += 1
            continue

        if name.startswith("no-") and len(name) > 3:
            _set(kwargs, name[3:], False)
            i += 1
            continue

        values, i = _collect_values(tokens, i + 1)
        _set(kwargs, name, _sequence(values))

    return ParsedArgs(cmd=cmd, args=args, kwargs=kwargs)


def parse_command_line(line: str) -> ParsedArgs:
    """解析一整行命令：先按 POSIX sh 切词，再走 :func:`parse_argv`。"""
    return parse_argv(tokenize(line))
