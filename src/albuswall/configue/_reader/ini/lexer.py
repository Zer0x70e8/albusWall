# _reader.ini.lexer: INI text -> line-level events (sections, comments, pairs).

"""The half that knows *syntax* and nothing else: line numbers, continuations,
comment prefixes and the error policy. It never builds a ``NodeKey`` and never
decides what a section means — that is the semantic layer next door.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import TypeVar, cast

from ...exceptions import IniParseError
from ...types import ROOT_NAME, Source
from ..source import iter_lines
from .events import Comment, CommentPrefix, KeyValue, KeyValueSeparator, Section

__all__ = ["read_ini", "Comment", "CommentPrefix", "KeyValue", "KeyValueSeparator", "Section"]

K = TypeVar("K")
V = TypeVar("V")


# ── lexer helpers ────────────────────────────────────────────────────────

def _decode_comment(rest: str) -> tuple[CommentPrefix | None, str | None]:
    """Trailing ``# text`` / ``; text`` after a section header."""
    if rest and rest[0] in ("#", ";"):
        return CommentPrefix(rest[0]), rest[1:].strip()
    return None, None


def _split_kv(s: str) -> tuple[KeyValueSeparator | None, str, str]:
    """Split on the first ``=`` or ``:``."""
    for i, c in enumerate(s):
        if c == "=":
            return KeyValueSeparator.EQUALS, s[:i].strip(), s[i + 1:].strip()
        if c == ":":
            return KeyValueSeparator.COLON, s[:i].strip(), s[i + 1:].strip()
    return None, s, ""


# ── lexer ────────────────────────────────────────────────────────────────

def read_ini(
    source: Source,
    *,
    root_name: str = ROOT_NAME,
    collect_comments: bool = True,
    strict: bool = False,
    on_error: Callable[[IniParseError], None] | None = None,
    key_decoder: Callable[[str], K] = cast(Callable[[str], K], str),
    value_decoder: Callable[[str], V] = cast(Callable[[str], V], str),
) -> Iterator[Section | KeyValue[K, V] | Comment]:
    """Event stream: one item per section / key-value / comment.

    Error policy, highest priority first:
    1. ``on_error`` → callback per bad line, parsing continues;
    2. ``strict=True`` → raise IniParseError on the first bad line;
    3. otherwise → skip silently (decoder errors still raise).

    The first event is always the implicit root section, spelled ``root_name``.
    """
    yield Section(root_name)

    def _handle_error(line_no: int, line: str, reason: str) -> None:
        err = IniParseError(line_no, line, reason)
        if on_error is not None:
            on_error(err)
            return
        if strict:
            raise err

    it = enumerate(iter_lines(source), 1)
    pending: tuple[int, str] | None = None
    while True:
        if pending is not None:
            (line_no, raw), pending = pending, None
        else:
            try:
                line_no, raw = next(it)
            except StopIteration:
                break

        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        stripped = line.strip()

        # ---- [section] ----
        if stripped.startswith("["):
            end = stripped.find("]")
            if end < 0:
                _handle_error(line_no, line, "section header missing ']'")
                continue

            name = stripped[1:end].strip()
            if not name:
                _handle_error(line_no, line, "empty section name")
                continue

            rest = stripped[end + 1:].strip()
            if rest:
                cp, ct = _decode_comment(rest)
                if cp is None:
                    _handle_error(
                        line_no, line,
                        f"unexpected text after section header: {rest!r}",
                    )
                    continue
            else:
                cp, ct = None, None

            if collect_comments:
                yield Section(name, cp, ct, line_no)
            else:
                yield Section(name, line_no=line_no)
            continue

        # ---- whole-line comment ----
        if stripped[0] in ("#", ";"):
            if collect_comments:
                yield Comment(CommentPrefix(stripped[0]), stripped[1:].strip())
            continue

        # ---- key = v / key : v ----
        sep, raw_key, raw_val = _split_kv(stripped)
        if sep is None:
            _handle_error(
                line_no, line,
                "expected 'key = value' or 'key : value'",
            )
            continue

        if not raw_key:
            _handle_error(line_no, line, "empty key")
            continue

        # continuation lines: indented non-empty lines extend the value
        parts = [raw_val]
        end_line_no = line_no
        while True:
            try:
                nxt_no, nxt = next(it)
            except StopIteration:
                break
            if not nxt.strip():
                break
            if nxt[0] in (" ", "\t"):
                parts.append(nxt.strip())
                end_line_no = nxt_no
            else:
                pending = (nxt_no, nxt)
                break

        # decoder errors are the caller's declared intent: always raise
        try:
            key = key_decoder(raw_key)
        except Exception as e:
            raise IniParseError(
                line_no, line, f"key_decoder failed: {e!r}"
            ) from e

        try:
            value = value_decoder("\n".join(parts))
        except Exception as e:
            raise IniParseError(
                line_no, line, f"value_decoder failed: {e!r}"
            ) from e

        yield KeyValue(key, sep, value, line_no, end_line_no)
