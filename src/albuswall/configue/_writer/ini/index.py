# _writer.ini.index: where each INI node lives, per the file as it is *now*.

"""The mirror of ``_reader.ini``'s semantic layer: that layer turns sections/keys
into ``NodeKey`` paths, this one turns the same lexer events back into line numbers.
It uses the lexer (``read_ini``) and **not** ``read_ini_events``: expansion
(``@include``) and gathering (declared leaves) are read-time views, and a write-back
must patch the line that literally holds the entry. A path that only exists through
an include therefore has no span here, which is what makes it materialize as an
override on write.

No line number is cached between calls: the index is built from the bytes on disk at
flush time, so shifts caused by reloads or other editors are never stale.
"""

from __future__ import annotations

from dataclasses import dataclass, field as dc_field
from typing import Iterable, NamedTuple

from ..._reader.ini import read_ini
from ..._reader.ini.events import KeyValue, Section
from ...types import ROOT, ROOT_NAME, NodeKey, fold_root, node_key

__all__ = ["IniIndex", "SectionBlock", "Span", "build_index"]


class Span(NamedTuple):
    """Lines one entry occupies, 1-based and inclusive on both ends."""
    start: int
    end: int


@dataclass(slots=True)
class SectionBlock:
    """Where one ``[section]`` sits and where a new key of it belongs.

    :header: 1-based line of the header, ``None`` for the header-less root
    :tail: number of lines kept before a new key is inserted — i.e. the last
        line of the section's latest block. A section may be reopened later in
        the file; the reader keeps the *last* value written, so the append point
        follows the last block, never the first.
    :directive: the block holds an ``@include`` line. Not a value, and *meaning*
        rather than layout: a write-back that deletes the section's keys must keep
        the header then, or the directive would silently change scope (from this
        section to the file's top level).
    """
    header: int | None
    tail: int
    directive: bool = False


@dataclass(slots=True)
class IniIndex:
    """Everything a rewrite needs to know about the file it is about to patch.

    :paths: node path -> span of its last occurrence (last wins, like the tables)
    :blocks: section path -> block, including the header-less root section
    :lines: the lines the index was built from, endings kept, for convenience
    """
    paths: dict[NodeKey, Span] = dc_field(default_factory=dict)
    blocks: dict[NodeKey, SectionBlock] = dc_field(default_factory=dict)
    lines: list[str] = dc_field(default_factory=list)


def build_index(
    lines: Iterable[str],
    *,
    root: NodeKey = ROOT,
    root_name: str = ROOT_NAME,
    section_sep: str = ".",
    key_sep: str | None = ".",
    include_key: str = "@include",
) -> IniIndex:
    """Index the lines exactly the way ``read_ini_events`` would read them.

    The spelling rules have to match the reader's, or a path would be looked up
    at a different place than the one it was read from: sections unfold with
    ``section_sep`` and a leading root name is folded away
    (:func:`albuswall.configue.types.fold_root`), keys with ``key_sep``, and the
    header-less root is ``ROOT``, with an explicit ``[DEFAULT]`` header
    recognised by name as the same section. Both spellings therefore index the
    same block, and a new key of the root goes below the *last* one — inside
    ``[DEFAULT]`` when the file has that section, at the top of the file when it
    does not (that is exactly what the reader would give back for both).

    A header with an *empty* name (``[]``, which an older write-back could add)
    is the same root level for the same reason: a section has no empty name, so
    the reader folds it away and this index does too.

    ``@include`` lines are directives, not values, so they are never indexed as
    paths — but they *do* move the append point forward, so a new key of an
    including section lands after the directive and therefore wins over what the
    include brings in.
    """
    lines = list(lines)
    index = IniIndex(lines=lines)
    # The header-less root starts at the top of the file; a leading comment run is
    # part of the file, not of the section, so new root keys go below it.
    index.blocks[root] = SectionBlock(
        header=None, tail=_leading_comment_run(lines)
    )

    def _sec_path(name: str) -> NodeKey:
        if name == root_name:                      # the root's other spelling
            return root
        return fold_root(node_key(name, section_sep), root_name)

    current = root
    # ``str`` decoders: the index works on the text the lexer read, and asking for
    # them keeps the lexer's two generic parameters from staying unsolved.
    for event in read_ini(
        lines, root_name=root_name, key_decoder=str, value_decoder=str
    ):
        if isinstance(event, Section):
            current = _sec_path(event.name)
            if event.line_no is None:              # the implicit leading root
                index.blocks.setdefault(
                    current,
                    SectionBlock(None, _leading_comment_run(lines)),
                )
            else:
                index.blocks[current] = SectionBlock(event.line_no, event.line_no)
            continue

        if not isinstance(event, KeyValue):        # a lone comment line
            continue

        end = event.end_line_no if event.end_line_no is not None else event.line_no
        if event.line_no is None or end is None:
            continue

        block = index.blocks.get(current)
        if event.key == include_key:
            if block is not None:                  # a Section always came first
                block.directive = True
        else:
            index.paths[current + node_key(event.key, key_sep)] = Span(
                event.line_no, end
            )
        if block is not None:
            block.tail = end
    return index


def _leading_comment_run(lines: list[str]) -> int:
    """How many leading blank/comment lines to keep above a new root key."""
    run = 0
    for line in lines:
        stripped = line.strip()
        if stripped and stripped[0] not in ("#", ";"):
            break
        run += 1
    return run
