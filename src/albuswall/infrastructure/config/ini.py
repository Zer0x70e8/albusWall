#
"""INI codec：文本 ⇄ 结构树，逐行编辑保留注释。

三块内容，都是**拷贝**（``configue`` 侧的旧文件一个字符不动，它继续给旧
调用方用）：

1. 解析（源自 ``configue/utils/ini_parser.py``）：``RawINIParser`` 的「无节头
   自动补 ``__default__``」、``optionxform = str``（键名大小写原样保留）。
   **不**拷贝 ``_convert`` / ``_deconvert``——那是类型语义，属于
   ``Serializer``，codec 只认文本。
2. 逐行编辑（源自 ``configue/utils/ini_transform.py``）：``_transform`` 保留
   注释 / 顺序 / 缩进续行 / 原换行符，``value`` 为删除标记表示删掉该键。
3. 本层新增：``parse_text`` / ``render_text`` 两个**纯函数**、``${section:key}``
   插值展开、点号展开成嵌套、以及 ``render_text`` 里的**可回读性校验**。

结构树形状：``{section: {key: value}}``，``section`` 名原样保留（含点也
不拆），键里的 ``.`` 展开成嵌套 dict::

    [path]
    theme.path = /x      →  {"path": {"theme": {"path": "/x"}}}

删除标记
    本层不能 import ``configue.ports``（分层约束：``infrastructure/config/**``
    不许 import ``configue/**``），所以不按身份判断，而按**契约**判断：
    ``DELETE`` 是 falsy 单例，既不是 ``None`` / 标量 / 路径，也不是容器。
    （见 :func:`is_delete` 与 ``ports.DeleteType``。）
"""

from __future__ import annotations

import io
import re
from collections.abc import Mapping
from configparser import ConfigParser, Error as ConfigParserError
from pathlib import Path
from typing import Any

from .resolve import resolve_candidates
from .textstore import ConfigEncodingError

__all__ = [
    "DEFAULT_SECTION",
    "IniBackend",
    "is_delete",
    "parse_text",
    "render_text",
    "expand_interpolation",
    "expand_dots",
]

#: 没有节头的键归到这个 section（与旧解析器一致）
DEFAULT_SECTION = "__default__"

_SUFFIX = ".ini"

#: ``${section:key}`` / ``${key}``
_REF_RE = re.compile(r"\$\{([^}]*)}")

#: 叶子容器的透传白名单（不是删除标记的一切）
_NATIVE_LEAVES = (str, bytes, bool, int, float, complex, type(None), Path)


# ---------------------------------------------------------------------------
# 删除标记
# ---------------------------------------------------------------------------

def is_delete(value: Any) -> bool:
    """识别 ``DELETE`` 哨兵（falsy 单例，见模块 docstring）。"""
    if value is None or isinstance(
            value, (*_NATIVE_LEAVES, Mapping, list, tuple, set, frozenset)
    ):
        return False
    return not bool(value)


# ---------------------------------------------------------------------------
# 解析：文本 → {(section, key): 原始文本}
# ---------------------------------------------------------------------------

def _needs_default_section(content: str) -> bool:
    """第一行有效内容不是节头时返回 True。"""
    for line in content.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        return not stripped.startswith("[")
    return False


class _RawParser(ConfigParser):
    """``configparser`` 的薄封装：无节头补 ``__default__``、不做插值。

    插值必须关掉（``interpolation=None``）：本模块自己展开 ``${...}``，
    ``configparser`` 的 ``BasicInterpolation`` 还额外认 ``%``，两者叠在一起
    会让 ``%`` 变成「必须写两个」的东西。
    """

    def __init__(self, *, missing_section_head: str = DEFAULT_SECTION) -> None:
        super().__init__(interpolation=None)
        self._missing_section_head = missing_section_head

    # 键名大小写原样保留（默认实现会 lower()，往返会把用户写的键名改掉）
    optionxform = str  # noqa: N815  configparser 的钩子名

    def read_file(self, f, source=None):  # noqa: D401  沿用父类签名
        content = f.read()
        if _needs_default_section(content):
            content = f"[{self._missing_section_head}]\n" + content
        super().read_file(io.StringIO(content), source)

    def to_flat(self) -> dict[tuple[str, str], str]:
        out: dict[tuple[str, str], str] = {}
        for section in self.sections():
            for key, value in self.items(section):
                out[(section, key)] = value
        return out


def _parse_flat(text: str) -> dict[tuple[str, str], str]:
    """文本 → ``{(section, key): 原始值}``（不插值、不展开点号）。"""
    parser = _RawParser()
    try:
        parser.read_string(text or "")
    except ConfigParserError as exc:  # 重复节 / 重复键 / 缺节头 / 语法错误
        raise ConfigEncodingError(f"invalid INI text: {exc}") from exc
    return parser.to_flat()


# ---------------------------------------------------------------------------
# 插值展开
# ---------------------------------------------------------------------------

def _split_ref(token: str, section: str) -> tuple[str, str]:
    """``section:key`` / ``key``（同 section）→ ``(section, key)``。"""
    if ":" in token:
        head, _, tail = token.partition(":")
        if head and tail:
            return head, tail
    return section, token


def expand_interpolation(
        flat: Mapping[tuple[str, str], str],
        *,
        strict: bool = False,
) -> dict[tuple[str, str], str]:
    """展开 ``${section:key}`` 与 ``${key}``（后者指**同 section**）。

    环状引用**任何模式都报错**（它没有「合理的兜底值」）；未定义引用只在
    ``strict=True`` 时报错，否则原样留着——随包 ``conf.ini`` 里的
    ``${path:config}`` 就是这种：它由启动期注入，读文件时还不存在，把它当
    错误会让用户一装就跑不起来。

    所有问题**一次性**收集到同一个 :class:`ConfigEncodingError` 里，而不是
    遇到第一个就抛：一次把用户文件里的问题指全。
    """
    done: dict[tuple[str, str], str] = {}
    cycles: list[str] = []
    undefined: list[str] = []

    def resolve(target: tuple[str, str], stack: tuple[tuple[str, str], ...]) -> str:
        if target in done:
            return done[target]
        if target in stack:
            path = " / ".join(f"[{s}] {k}" for s, k in (*stack, target))
            message = f"circular reference: {path}"
            if message not in cycles:
                cycles.append(message)
            return flat[target]

        here = (*stack, target)

        def _sub(match: re.Match[str]) -> str:
            token = match.group(1).strip()
            ref = _split_ref(token, target[0])
            if ref not in flat:
                message = (
                    f"undefined interpolation ${{{token}}} "
                    f"referenced by [{target[0]}] {target[1]}"
                )
                if message not in undefined:
                    undefined.append(message)
                return match.group(0)
            return resolve(ref, here)

        resolved = _REF_RE.sub(_sub, flat[target])
        done[target] = resolved
        return resolved

    for target in flat:
        resolve(target, ())

    problems = list(cycles) + (list(undefined) if strict else [])
    if problems:
        raise ConfigEncodingError(
            "invalid INI interpolation: " + "; ".join(problems)
        )
    # ``done`` 是全部键的展开结果；用 ``flat`` 打底只为兜住「没被访问到」的键
    return {**flat, **done}


# ---------------------------------------------------------------------------
# 点号展开 → 嵌套
# ---------------------------------------------------------------------------

def expand_dots(flat: Mapping[tuple[str, str], Any]) -> dict[str, dict[str, Any]]:
    """``key.with.dots`` → 嵌套 dict；section 名原样。

    键里出现空段（``a..b`` / 以点开头）时不展开，按字面键保留——那种键本来
    就不是「路径」，硬拆只会丢信息。
    """
    tree: dict[str, dict[str, Any]] = {}
    for (section, key), value in flat.items():
        body = tree.setdefault(section, {})
        parts = key.split(".")
        if len(parts) == 1 or any(not part for part in parts):
            node = body
            if isinstance(node.get(key), dict):
                raise ConfigEncodingError(
                    f"[{section}] {key!r}: key collides with a dotted sibling"
                )
            node[key] = value
            continue

        node = body
        for part in parts[:-1]:
            nxt = node.get(part)
            if nxt is None:
                nxt = node[part] = {}
            elif not isinstance(nxt, dict):
                raise ConfigEncodingError(
                    f"[{section}] {'/'.join(parts)!r}: {part!r} is a scalar, "
                    f"cannot also be a section of keys"
                )
            node = nxt
        leaf = parts[-1]
        if isinstance(node.get(leaf), dict):
            raise ConfigEncodingError(
                f"[{section}] {'/'.join(parts)!r}: {leaf!r} is already a group"
            )
        node[leaf] = value
    return tree


# ---------------------------------------------------------------------------
# 逐行编辑（拷贝自 configue/utils/ini_transform.py）
# ---------------------------------------------------------------------------

_SECTION_RE = re.compile(r"^\[([^]]+)]\s*(?:[#;].*)?$")
_KEY_RE = re.compile(
    r"^(?P<prefix>(?P<key>[^=:#\s][^=:#]*?)\s*[=:]\s*)(?P<value>.*)$"
)
_COMMENT_RE = re.compile(r"^\s*[#;]")
_BLANK_RE = re.compile(r"^\s*$")


def _section_name(line: str) -> str | None:
    match = _SECTION_RE.match(line)
    return match.group(1).strip() if match else None


def _match_key(line: str) -> tuple[str, str] | None:
    if _COMMENT_RE.match(line) or _BLANK_RE.match(line):
        return None
    match = _KEY_RE.match(line)
    if not match:
        return None
    return match.group("key").strip(), match.group("prefix")


def _transform(lines, edits, eol: str = "\n"):
    """惰性生成器：消费原始行，yield 修改后的行。

    ``edits``: ``{section: {key: value 或 删除标记}}``。

    与拷贝源的唯一差异：删除标记按 :func:`is_delete` 判定，而不是
    ``value is DELETE``——哨兵由上层（``configue.ports``）定义，本层不能
    import 它，只能按契约识别。
    """
    current_section: str | None = None
    pending: dict[str, Any] = {}
    seen_sections: set[str] = set()
    skip_continuation = False
    blank_buffer: list[str] = []  # 暂存「还没决定去留」的空行

    for line in lines:
        is_blank = line.strip() == ""

        # 1. skip 模式：吞掉被删 / 被替换 key 的续行
        if skip_continuation:
            if is_blank:
                blank_buffer.append(line)
                continue
            if line[:1] in (" ", "\t"):
                blank_buffer.clear()
                continue
            skip_continuation = False

        # 2. section 头
        section = _section_name(line)
        if section is not None:
            for key, value in pending.items():
                if not is_delete(value):
                    yield f"{key} = {value}{eol}"
            pending.clear()
            for blank in blank_buffer:
                yield blank
            blank_buffer.clear()

            current_section = section
            seen_sections.add(section)
            if section in edits:
                pending.update(edits[section])
            yield line
            continue

        # 3. 空行先攒着
        if is_blank:
            blank_buffer.append(line)
            continue

        # 4. 非空行：先吐出攒下的空行
        for blank in blank_buffer:
            yield blank
        blank_buffer.clear()

        # 5. 命中待编辑 key
        if current_section is not None and pending:
            matched = _match_key(line)
            if matched is not None:
                key, prefix = matched
                if key in pending:
                    action = pending.pop(key)
                    skip_continuation = True
                    if is_delete(action):
                        continue
                    yield f"{prefix}{action}{eol}"
                    continue

        # 6. 其他原样
        yield line

    # EOF：先补 pending，再吐空行
    for key, value in pending.items():
        if not is_delete(value):
            yield f"{key} = {value}{eol}"
    pending.clear()
    for blank in blank_buffer:
        yield blank
    blank_buffer.clear()

    # 追加文件中不存在的 section
    for section, kvs in edits.items():
        if section in seen_sections:
            continue
        yield f"{eol}[{section}]{eol}"
        for key, value in kvs.items():
            if not is_delete(value):
                yield f"{key} = {value}{eol}"


# ---------------------------------------------------------------------------
# 结构树 → {(section, key): 文本}
# ---------------------------------------------------------------------------

def _as_text(value: Any, where: str) -> str:
    """叶子 → 单行文本；容器 / 多行值一律报错（写出去读不回来）。"""
    if isinstance(value, str):
        text = value
    elif isinstance(value, bool):
        text = "true" if value else "false"
    elif value is None:
        text = ""
    elif isinstance(value, (int, float, Path)):
        text = str(value)
    elif isinstance(value, Mapping):
        raise ConfigEncodingError(
            f"{where}: nested mapping must be flattened before rendering"
        )
    elif isinstance(value, (list, tuple, set, frozenset)):
        raise ConfigEncodingError(
            f"{where}: sequences have no single-line INI form; "
            f"serialize them first"
        )
    else:
        text = str(value)

    # D1：值必须是单行。换行会凭空造出一条新行 / 一个新的键，读回来就变了。
    if "\n" in text or "\r" in text:
        raise ConfigEncodingError(
            f"{where}: value contains a line break, INI cannot represent it: "
            f"{text!r}"
        )
    return text


def _flatten(tree: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """结构树 → ``{section: {dotted_key: 文本 or 删除标记}}``。"""
    out: dict[str, dict[str, Any]] = {}
    for raw_section, body in tree.items():
        section = str(raw_section)
        if not isinstance(body, Mapping):
            raise ConfigEncodingError(
                f"[{section}]: section body must be a mapping, "
                f"got {type(body).__name__}"
            )
        flat: dict[str, Any] = {}
        _flatten_body(section, body, "", flat)
        out[section] = flat
    return out


def _flatten_body(
        section: str,
        body: Mapping[str, Any],
        prefix: str,
        out: dict[str, Any],
) -> None:
    for raw_key, value in body.items():
        key = f"{prefix}{raw_key}"
        if is_delete(value):
            out[key] = value
            continue
        if isinstance(value, Mapping):
            _flatten_body(section, value, f"{key}.", out)
            continue
        out[key] = _as_text(value, f"[{section}] {key}")


# ---------------------------------------------------------------------------
# 公开的纯函数
# ---------------------------------------------------------------------------

def parse_text(text: str, *, strict_interpolation: bool = False) -> dict[str, dict[str, Any]]:
    """INI 文本 → 结构树（插值展开 + 点号展开）。

    ``strict_interpolation=False``（默认）时未定义的 ``${...}`` 原样保留：随包
    ``conf.ini`` 的 ``${path:config}`` 依赖启动期注入，读文件时还没有值。
    """
    flat = _parse_flat(text)
    flat = expand_interpolation(flat, strict=strict_interpolation)
    return expand_dots(flat)


def render_text(
        tree: Mapping[str, Any],
        *,
        original: str | None = None,
) -> str:
    """编辑树 → INI 文本。

    ``original`` 给了就**逐行编辑**它（注释 / 顺序 / 缩进续行原样保留，
    只在必要时改动目标行）；没给就按结构树重新排版。

    写出去之前做两件事，宁可在这一步失败也不要把用户的配置写坏：

    * **D1**：值里含换行 → :class:`ConfigEncodingError`（INI 表达不了）；
    * **D2**：把渲染结果重新解析一遍，逐个对比期望值 → 不一致就报错。
    """
    edits = _flatten(tree)

    eol = "\n"
    if original:
        lines = original.splitlines(keepends=True)
        if lines and not lines[-1].endswith(("\n", "\r")):
            # _transform 追加新键时假定每行自带换行，这里补齐最后一行
            lines[-1] += eol
    else:
        lines = []

    out = "".join(_transform(lines, edits, eol=eol))
    if not (original or "").strip():
        # 新建文件时 _transform 会先吐一个空行，清掉
        out = out.lstrip("\r\n")

    _verify_roundtrip(out, edits)
    return out


def _verify_roundtrip(out: str, edits: Mapping[str, Mapping[str, Any]]) -> None:
    """D2：渲染结果必须能被 ``parse_text`` 读回同样的值。

    只校验**本次写出去的键**：文件里原有的、我们没碰过的键应当原样存在，
    它们不在 ``edits`` 里，自然不参与比较。值里的插值引用在两侧都展开之后
    再比（原文是 ``${ui:theme}``，读回来已经变成 ``default``，直接比会误判）。
    """
    expected = expand_interpolation(
        {
            (section, key): ("" if is_delete(value) else str(value))
            for section, kv in edits.items()
            for key, value in kv.items()
            if not is_delete(value)
        },
        strict=False,
    )
    if not expected:
        return
    actual = _parse_flat(out)

    problems: list[str] = []
    for (section, key), want in expected.items():
        if (section, key) not in actual:
            problems.append(f"[{section}] {key}: missing after render")
        elif actual[(section, key)] != want:
            problems.append(
                f"[{section}] {key}: renders as {actual[(section, key)]!r}, "
                f"expected {want!r}"
            )
    for section, kv in edits.items():
        for key, value in kv.items():
            if is_delete(value) and (section, key) in actual:
                problems.append(f"[{section}] {key}: still present after delete")

    if problems:
        raise ConfigEncodingError(
            "rendered INI is not readable back: " + "; ".join(problems)
        )


# ---------------------------------------------------------------------------
# 后端
# ---------------------------------------------------------------------------

class IniBackend:
    """``.ini`` 的 codec：``parse_text`` / ``render_text`` / ``resolve``。"""

    name = "ini"

    def parse_text(self, text: str) -> dict[str, dict[str, Any]]:
        return parse_text(text)

    def render_text(
            self,
            tree: Mapping[str, Any],
            *,
            original: str | None = None,
    ) -> str:
        return render_text(tree, original=original)

    def resolve(self, base: Path) -> Path:
        """``config`` / ``config.conf`` 这类写法允许补全成 ``config.ini``。"""
        return resolve_candidates(base, _SUFFIX)

    def __repr__(self) -> str:
        return "IniBackend()"
