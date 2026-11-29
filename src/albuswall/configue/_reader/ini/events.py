# _reader.ini.events: the INI lexer's own vocabulary.

"""Deliberately **not** in ``_reader.events``: those three names are the *reader
protocol* every format speaks, while everything here is INI spelling — a section
header, ``#`` / ``;`` comments, a ``key = value`` pair.
"""

from __future__ import annotations

from enum import Enum
from typing import Generic, NamedTuple, TypeVar

K = TypeVar("K")
V = TypeVar("V")

__all__ = [
    "Comment",
    "CommentPrefix",
    "KeyValue",
    "KeyValueSeparator",
    "Section",
]


class CommentPrefix(Enum):
    HASH = "#"
    SEMICOLON = ";"

    def __str__(self) -> str:
        return self.value


class KeyValueSeparator(Enum):
    EQUALS = "="
    COLON = ":"

    def __str__(self) -> str:
        return self.value


class Section(NamedTuple):
    """One ``[section]`` header line, as written.

    :line_no: the header's line; ``None`` for the implicit root section the lexer
        yields before reading anything, which has no header of its own.
    """
    name: str
    comment_prefix: CommentPrefix | None = None
    comment_text: str | None = None
    line_no: int | None = None


class KeyValue(NamedTuple, Generic[K, V]):
    """One ``key = value`` pair, as written.

    :line_no: the line the pair starts on
    :end_line_no: the line it ends on; differs only for a value continued over
        indented lines. The lexer owns both numbers because it is the only layer
        that knows which lines it consumed: deriving the end from the *next* event
        would swallow the comments or blank lines that follow, which a write-back
        has to leave alone.
    """
    key: K
    separator: KeyValueSeparator | None
    value: V
    line_no: int | None = None
    end_line_no: int | None = None


class Comment(NamedTuple):
    prefix: CommentPrefix
    text: str
