# _writer.json_: node patches -> the whole document, the inverse of ``_reader.json_``.

"""JSON has no comments and no line-oriented structure worth preserving, so the merge
is done at the *document* level: parse what is on disk, set the paths that changed,
dump it back. Untouched keys keep their value and order, and the indentation the file
was written with is detected and reused.

A container row is one entry here, not several: the reader handed the whole subtree
over, so writing it back sets the subtree in one go — what ``WriterSpec.flat = False``
tells the caller.

A removal is the mirror image of that entry: the key at the path is deleted, and so
are the levels the deletion leaves empty (an object with no keys left is a level
that only existed to hold the removed key). Whatever else the document holds is
untouched, exactly as for a value.
"""

from __future__ import annotations

import json
from typing import Any, Iterable

from ..exceptions import WriterError
from ..types import _DELETED, _MISSING, NodeKey
from .events import Patch

__all__ = ["rewrite"]

#: "the key was not there"; a plain ``None`` default cannot tell it from a null.
_ABSENT = object()


def rewrite(entries: Iterable[Patch], *, base: str) -> str:
    """Apply ``entries`` to the JSON document in ``base``.

    ``base`` is the file on disk at flush time; a blank one means "no document yet",
    and the patches then build one. Only the paths named in the patches are touched,
    so a key this flush was not asked about keeps the value the file holds.

    Removals are applied before values, so a value written under a deleted path
    survives the removal: "this must be here" is the more specific answer, and the
    caller handed it later.
    """
    entries = list(entries)
    tree = _parse(base)
    for entry in entries:
        if entry.value is _DELETED:
            tree = _remove(tree, entry.path)
    for entry in entries:
        if entry.value is _MISSING or entry.value is _DELETED:
            continue                           # nothing to write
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


def _remove(tree: Any, path: NodeKey) -> Any:
    """``tree`` without the node at ``path``; returns the (maybe new) root.

    The mirror of :func:`_assign`, down to the two edge cases: the root path is the
    whole document, so removing it leaves the empty one, and a path the document
    does not hold is already removed — no error, nothing to do.

    Levels the removal empties are dropped as well, and only those: an object that
    still has keys stays, so a hand-written ``"empty": {}`` survives a flush that
    removed a sibling.
    """
    if not path:
        return {}
    if not isinstance(tree, dict):
        return tree                            # nothing to remove from
    parents: list[tuple[dict[str, Any], str]] = []
    node = tree
    for key in path[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):
            return tree                        # the path is not in the document
        parents.append((node, key))
        node = child
    if node.pop(path[-1], _ABSENT) is _ABSENT:
        return tree
    for parent, key in reversed(parents):
        if node:                               # something is still under it
            break
        parent.pop(key, None)
        node = parent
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
