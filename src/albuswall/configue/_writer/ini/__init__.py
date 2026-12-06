# _writer.ini: node patches -> lines, the inverse of ``_reader.ini``.

"""Where the reader turns INI spelling into ``NodeKey`` paths, this layer turns a
path back into spelling: which section it lives in, which text names the key, and —
for a path the file already holds — which characters of which line are the value.
Everything else stays untouched: the rewrite walks the lines on disk and only
replaces the value region of the entries it was handed, so comments, blank lines,
unknown keys, ``:`` separators, ordering and the newline style survive.

A removal (``DELETED``) is the one entry that is not a value: every line of every
entry at or under the path is dropped — a container row is a section, so removing it
removes its keys — and a section whose *last* entry went with it loses its header
too, because a header nobody's keys live under is the write-back inventing a section
the item table no longer declares. A section that still has keys (or receives a new
one from the same flush) keeps its header, and so does the header-less root.

Spelling is not lossy: both the section and the key unfold with ``.`` when read, so
a ``NodeKey`` *is* the concatenation of the two, and that path is what gets written
back (canonically: last component is the key, the rest is the section header). The
root is the one place where the reader folds a spelling away, so this layer folds it
away too (see :func:`albuswall.configue.types.fold_root`); the only cost is style,
never meaning.
"""

from __future__ import annotations

from typing import Any, Iterable

from ...exceptions import WriterError
from ...types import _DELETED, _MISSING, ROOT, ROOT_NAME, NodeKey
from ..events import Patch
from ..source import newline_of, split_lines
from .index import IniIndex, build_index

__all__ = ["rewrite"]


def rewrite(entries: Iterable[Patch], *, base: str) -> str:
    """Apply ``entries`` to ``base`` and return the whole new text.

    ``base`` is the file as it is on disk right now, not a snapshot from load
    time: that is what makes the write a merge — a patch only rewrites the value
    it owns, and every other line (including edits somebody else made since the
    load) is re-emitted verbatim.

    Three things can happen to an entry: it already lives in the file, and its value
    region is replaced in place over the lines its multi-line value occupied; it does
    not but its section does, and it is appended at the end of that section's last
    block (below any ``@include`` directive, so it wins over what the include brings
    in); or neither, and its section is created at the end of the file.

    A fourth answer is a removal: the entry is deleted instead of rewritten, its
    continuation lines included, and an emptied section takes its header with it.

    A *container* row never reaches this function as one entry: the caller scatters it
    first (``writer._patches``), because that is what the reader gathered.
    """
    index = build_index(split_lines(base))
    lines = index.lines
    nl = newline_of(base)

    # One answer per path: a later patch of the same path wins, like the tables do.
    plan: dict[NodeKey, Any] = {}
    for entry in entries:
        plan[entry.path] = entry.value

    wanted = {
        path: value
        for path, value in plan.items()
        if value is not _MISSING and value is not _DELETED
    }
    removed = _removed_paths(index, [
        path for path, value in plan.items() if value is _DELETED
    ], written=wanted)

    replacements: dict[int, tuple[int, list[str]]] = {}
    for path in removed:                      # the entries that go, line ranges kept
        span = index.paths[path]
        replacements[span.start - 1] = (span.end, [])

    appends: dict[NodeKey, list[str]] = {}
    for path, value in wanted.items():
        span = index.paths.get(path)
        if span is not None:
            start = span.start - 1
            replacements[start] = (
                span.end,
                _replaced(index, start, value, nl),
            )
            continue
        section, key = _spell(path)
        appends.setdefault(section, []).extend(_new_pair(key, value, nl))

    inserts: dict[int, list[str]] = {}
    new_sections: list[tuple[NodeKey, list[str]]] = []
    for section, pairs in appends.items():
        block = index.blocks.get(section)
        if block is None:
            new_sections.append((section, pairs))
        else:
            inserts.setdefault(block.tail, []).extend(pairs)

    for header in _emptied_headers(index, removed, kept=set(appends)):
        replacements[header] = (header + 1, [])

    out = _assemble(lines, replacements, inserts, new_sections, nl)
    return "".join(out)


# ── removal ──────────────────────────────────────────────────────────────

def _removed_paths(
    index: IniIndex,
    targets: list[NodeKey],
    *,
    written: dict[NodeKey, Any],
) -> set[NodeKey]:
    """The entries of the file that a set of removal paths takes with it.

    A removal names a path that must be gone, and a path can name a whole section
    (a container row is one entry to the item table but many lines in the file), so
    the answer is every indexed entry **at or under** a target. The empty path is
    refused: an INI file's top level is not a single entry, and "remove the file"
    is a different verb (:func:`albuswall.configue.registry.unregister_file`).

    A path the same flush also wrote a value for is kept: the value is the more
    specific statement, and it was decided last (``wanted`` already lost every path
    whose last patch was the removal).
    """
    for target in targets:
        if not target:
            raise WriterError(
                "cannot delete the root path of an INI file: a removal needs a "
                "key, so it needs a path of at least one component"
            )
    return {
        path
        for path in index.paths
        if path not in written and any(_covers(target, path) for target in targets)
    }


def _covers(target: NodeKey, path: NodeKey) -> bool:
    """Whether removing ``target`` removes ``path`` too: equal, or strictly under."""
    return len(target) <= len(path) and path[:len(target)] == target


def _emptied_headers(
    index: IniIndex,
    removed: set[NodeKey],
    *,
    kept: set[NodeKey],
) -> list[int]:
    """0-based lines of section headers every entry under which is being removed.

    Only a block that *had* indexed entries qualifies: a section written empty by
    hand is the file's business, not this flush's. A block that receives an appended
    key of the same flush stays too — its header is about to have a body again — and
    so does a block holding an ``@include``: removing its header would move the
    directive to the top level, which is a change of *meaning*, not of layout.
    """
    headers: list[int] = []
    for section, block in index.blocks.items():
        if block.header is None or section in kept:      # root / about to refill
            continue
        if block.directive:                              # the include needs its scope
            continue
        inside = [
            path
            for path, span in index.paths.items()
            if block.header <= span.start and span.end <= block.tail
        ]
        if inside and all(path in removed for path in inside):
            headers.append(block.header - 1)
    return headers


# ── assembly ─────────────────────────────────────────────────────────────

def _assemble(
    lines: list[str],
    replacements: dict[int, tuple[int, list[str]]],
    inserts: dict[int, list[str]],
    new_sections: list[tuple[NodeKey, list[str]]],
    nl: str,
) -> list[str]:
    """Walk the lines once, emitting replacements and insertions in order.

    One pass keeps every index valid by construction: a replaced span is emitted
    and skipped over, so a later edit cannot be shifted by an earlier one. An
    insertion point inside a replaced span cannot happen — spans are disjoint and
    an append point is the *end* of a different entry's span — but a tail that
    lands on the last replaced line still works, because the span ends exactly
    there and the loop resumes at the insertion point.
    """
    out: list[str] = []
    i = 0
    total = len(lines)
    while i < total:
        pending = inserts.pop(i, ())
        if pending:
            out.extend(_detach(out, nl))
            out.extend(pending)
        replaced = replacements.pop(i, None)
        if replaced is not None:
            end, new_lines = replaced
            out.extend(new_lines)
            i = end
            continue
        out.append(lines[i])
        i += 1
    pending = inserts.pop(total, ())
    if pending:
        out.extend(_detach(out, nl))
        out.extend(pending)

    for section, pairs in new_sections:
        out.extend(_before_section(out, nl))
        out.append(f"[{'.'.join(section)}]{nl}")
        out.extend(pairs)
    return out


def _detach(out: list[str], nl: str) -> list[str]:
    """What it takes to start a new line after ``out``.

    An insertion that lands on the file's last line has to cope with that line
    having no line ending — otherwise the appended key would be glued onto it.
    """
    return [nl] if out and not out[-1].endswith(("\n", "\r")) else []


def _before_section(out: list[str], nl: str) -> list[str]:
    """Blank line separating a freshly created section from what precedes it."""
    if not out:
        return []
    if not out[-1].endswith(("\n", "\r")):     # file's last line had no newline
        return [nl]
    if not out[-1].strip():                    # already separated
        return []
    return [nl]


# ── one entry ────────────────────────────────────────────────────────────

def _replaced(index: IniIndex, start: int, value: Any, nl: str) -> list[str]:
    """New lines for an entry the file already holds: only its value changes.

    Everything before the value — indentation, the key as it was spelled, the
    separator and the spaces after it — is kept, so a file written with ``:``
    stays written with ``:`` and a dotted key stays dotted.
    """
    original = index.lines[start]
    body = original.rstrip("\r\n")
    ending = original[len(body):]
    split = _value_offset(body)
    if split is None:                          # unparsable line: the reader skipped it
        return [original]
    prefix = body[:split]
    first, *rest = _text_of(value).split("\n")
    parts = [prefix + first]
    parts.extend(_continuation(part, body) for part in rest)
    out = [part + nl for part in parts]
    out[-1] = parts[-1] + ending                # keep "no newline at EOF" as is
    return out


def _new_pair(key: str, value: Any, nl: str) -> list[str]:
    """Lines of an entry the file does not hold yet."""
    first, *rest = _text_of(value).split("\n")
    return [f"{key} = {first}{nl}"] + [f"\t{part}{nl}" for part in rest]


def _value_offset(body: str) -> int | None:
    """Offset where the value region starts: right after the separator's spaces.

    The same separator rule the lexer splits on (first ``=`` or ``:`` after the
    key), applied to the raw line so the prefix can be kept byte for byte.
    """
    first = 0
    while first < len(body) and body[first] in " \t":
        first += 1
    sep = None
    for i in range(first, len(body)):
        if body[i] in "=:":
            sep = i
            break
    if sep is None:
        return None
    j = sep + 1
    while j < len(body) and body[j] in " \t":
        j += 1
    return j


def _continuation(part: str, body: str) -> str:
    """One more line of a multi-line value, indented so the lexer reads it back.

    The lexer treats an indented non-empty line as a continuation and joins the
    stripped parts with ``\\n``, so the indentation only has to be *something*:
    the key's own indentation when it has one, a tab otherwise.
    """
    indent = body[: len(body) - len(body.lstrip())]
    return (indent or "\t") + part


def _text_of(value: Any) -> str:
    """Text a value is written as: the stored text, ``str()`` of anything else.

    No conversion and no template expansion — what the caller stored is what the
    file gets (writing back is not a place that re-decides a type). ``None`` is the
    one value that is not ``str()``-ed, and the exception is a round trip rather than
    a style choice: the blank spelling is what the reader maps back to ``None``
    (``_to_none``), so resetting an optional row writes ``level =`` — writing
    ``level = None`` would have the next start read the *text* ``"None"``.
    """
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


# ── spelling ─────────────────────────────────────────────────────────────

def _spell(path: NodeKey) -> tuple[NodeKey, str]:
    """``(section path, key text)`` of a path: last component is the key.

    Both sides of the split unfold with ``.`` on read, so this is a canonical
    spelling rather than a reconstruction: whatever split is chosen, the path
    read back is the same one. ``("a", "host")`` may therefore be written as
    ``[a] host`` even when the file spells it ``a.host`` at the top — same path,
    different style, and style is preserved on the line that already exists.

    Two shapes have no section: a one-component path is a key at the top of the
    file (the header-less root), and a path under an explicit root name spells
    the same thing — the reader folds that name away, so writing it back has to
    spell it away too, or the file would gain a ``[DEFAULT]`` header the path
    does not have (see :func:`albuswall.configue.types.fold_root`). A *lone*
    root name is a key called ``DEFAULT``, not a section, and is spelled as one.
    The empty path is the file itself, which an INI entry cannot be.

    Empty components are dropped for the same reason: a section has no empty
    name, so ``("", "debug")`` *is* the sectionless ``debug`` — spelling it as
    ``[]`` would add a header the file has no section for. The tables fold such
    a spelling on the way in (:func:`albuswall.configue.types.fold_root`); this
    fold is the guard for a path that reaches the writer some other way.
    """
    path = tuple(part for part in path if part)
    if not path:
        raise WriterError(
            "cannot write back the root path of an INI file: a value needs a "
            "key, so it needs a path of at least one component"
        )
    if len(path) > 1 and path[0] == ROOT_NAME:   # the reader folds this away
        return ROOT, ".".join(path[1:])
    if len(path) == 1:
        return ROOT, path[0]
    return path[:-1], path[-1]
