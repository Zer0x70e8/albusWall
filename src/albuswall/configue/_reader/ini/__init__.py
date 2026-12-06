# _reader.ini: the INI format — lexer (``.lexer``) plus this semantic layer.

"""Two layers on purpose: the lexer reports *lines* (``.events``), and this layer is
the only one that knows INI is a config language — it turns ``[section]`` into a
``NodeKey``, ``@include`` into an ``Include`` event (a reference the middle layer
resolves), and dotted keys/sections into the paths the item table is keyed by.

One spelling rule lives here: the file may write its header-less top level either
with no header at all or as an explicit ``[DEFAULT]`` section, and both are the same
paths (see ``types.fold_root``). A repeated key or a section opened twice is *not* a
spelling of two entries: it is tolerated, and the value that survives is the one met
last — convenience, not a contract of the format.
"""

from __future__ import annotations

from typing import Callable, Iterator

from ..events import Include, Origin, Raw
from ...exceptions import IniParseError
from ..source import source_name
from ...types import ROOT, ROOT_NAME, NodeKey, Source, fold_root, node_key
from .lexer import Comment, Section, read_ini

__all__ = ["IniParseError", "read_ini", "read_ini_events"]


def read_ini_events(
    source: Source,
    *,
    root: NodeKey = ROOT,
    root_name: str = ROOT_NAME,
    section_sep: str = ".",
    key_sep: str | None = None,
    include_key: str = "@include",
    collect_comments: bool = True,
    strict: bool = False,
    on_error: Callable[[IniParseError], None] | None = None,
) -> Iterator[Raw | Include]:
    """Lexer events translated to NodeKey paths.

    :root: path of the header-less top level, i.e. of the ``[DEFAULT]`` section
    :section_sep: dotted section names unfold with this separator
    :key_sep: ``None`` keeps a dotted key as one node
    :include_key: key that yields an Include instead of a Raw
    """
    src_name = source_name(source)

    def _sec_path(name: str) -> NodeKey:
        if name == root_name:                      # the root's other spelling
            return root
        return fold_root(node_key(name, section_sep), root_name)

    def _emit_error(line_no: int, line: str, reason: str) -> None:
        err = IniParseError(line_no, line, reason, src_name)
        if on_error is not None:
            on_error(err)
            return
        if strict:
            raise err

    # two registers of the state machine
    current: NodeKey = root
    pending_comment: str | None = None

    # read_ini owns lexing / continuations / line numbers / error policy;
    # this layer only translates its events.
    for ev in read_ini(
        source,
        root_name=root_name,
        collect_comments=collect_comments,
        strict=False,
        on_error=lambda e: _emit_error(e.line_no, e.line, e.reason),
        # The lexer is generic over its key / value types; this layer works on the
        # text it reads, so it asks for ``str`` explicitly instead of leaving the
        # two parameters unsolved.
        key_decoder=str,
        value_decoder=str,
    ):
        if isinstance(ev, Section):
            current = _sec_path(ev.name)
            if collect_comments and ev.comment_text is not None:
                pending_comment = ev.comment_text
            continue

        if isinstance(ev, Comment):
            if collect_comments:
                pending_comment = ev.text
            continue

        line_no = ev.line_no or 0
        origin = Origin(src_name, line_no, ".".join(current) or None)

        if ev.key == include_key:
            targets = tuple(
                _sec_path(t.strip())
                for t in ev.value.split(",")
                if t.strip()
            )
            if not targets:
                _emit_error(line_no, f"{include_key} = {ev.value}",
                            f"empty {include_key}")
                pending_comment = None
                continue
            yield Include(current, targets, origin)
            pending_comment = None
            continue

        yield Raw(
            path=current + node_key(ev.key, key_sep),
            value=ev.value,
            origin=origin,
            comment=pending_comment,
        )
        pending_comment = None
