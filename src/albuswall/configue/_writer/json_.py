# _writer.json_: node patches -> the whole document, the inverse of ``_reader.json_``.

"""JSON has no comments and no line-oriented structure worth preserving, so the merge
is done at the *document* level: parse what is on disk, set the paths that changed,
dump it back. Untouched keys keep their value and order, and the indentation the file
was written with is detected and reused.

A container row is one entry here, not several: the reader handed the whole subtree
over, so writing it back sets the subtree in one go — what ``WriterSpec.flat = False``
tells the caller.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from ..exceptions import WriterError
from ..types import _MISSING, NodeKey
from .events import Patch

__all__ = ["rewrite"]


def rewrite(entries: Iterable[Patch], *, base: str) -> str:
    """Apply ``entries`` to the JSON document in ``base``.

    ``base`` is the file on disk at flush time; a blank one means "no document yet",
    and the patches then build one. Only the paths named in the patches are assigned,
    so a key this flush was not asked about keeps the value the file holds.
    """
    tree = _parse(base)
    for entry in entries:
        if entry.value is _MISSING:            # nothing to write
            continue
        tree = _assign(tree, entry.path, entry.value)
    return _dump(tree, base)


def _parse(base: str) -> dict[str, Any]:
    """Document the patches are applied to: the file's, or an empty one."""
    if not base.strip():
        return {}
    try:
        parsed = json.loads(base)
    except json.JSONDecodeError as exc:
        raise WriterError(f"cannot write back malformed JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise WriterError(
            "cannot write back a JSON document whose root is not an object"
        )
    return parsed


def _assign(tree: Any, path: NodeKey, value: Any) -> Any:
    """``tree`` with ``path`` holding ``value``; returns the (maybe new) root.

    Intermediate levels that are missing — or hold a scalar where an object is needed
    — are created/replaced: a patch says the path must hold the value. A patch of the
    root path itself replaces the whole document.
    """
    if not path:
        if not isinstance(value, dict):
            raise WriterError(
                "cannot write back the root path of a JSON document: "
                f"it needs an object, got {type(value).__name__}"
            )
        return value
    if not isinstance(tree, dict):             # root replaced by an earlier patch
        tree = {}
    node = tree
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            child = node[key] = {}
        node = child
    node[path[-1]] = value
    return tree


def _dump(tree: Any, base: str) -> str:
    """Serialise with the indentation the file already uses.

    A compact file stays compact, an indented one keeps its width, and the trailing
    newline is preserved, so writing one key back does not reshuffle a file that was
    hand-edited.
    """
    indent = _indent_of(base)
    if indent is None:
        text = json.dumps(tree, ensure_ascii=False)
    else:
        text = json.dumps(tree, indent=indent, ensure_ascii=False)
    return text + "\n" if base.endswith("\n") else text


def _indent_of(base: str) -> int | str | None:
    """Indentation of the first indented line: width, a tab, or ``None``.

    ``None`` means the document is compact, which is a style of its own: the writer
    keeps it rather than turning a one-line file into a formatted one.
    """
    for line in base.splitlines():
        if not line or line[0] not in " \t":
            continue
        stripped = line.lstrip(" \t")
        if not stripped:
            continue
        if line[0] == "\t":
            return "\t"
        return len(line) - len(stripped)
    return None
