# _reader.transform.collect: the inverse of flatten — Raws under a leaf become one dict.

"""A reader that emits one Raw per entry (INI, and any key/value plugin) hands over
entries that are *already* flat, so there is nothing for ``flatten`` to unfold: when
the item table declares an ancestor path as one leaf, the entries below it are
gathered back into one nested mapping.

Hence a layer of its own instead of a flag on ``flatten``: ``flatten`` *truncates* a
dict subtree at a boundary, ``collect`` *rebuilds* one below it, both answering the
same predicate — so a tree format (JSON) and a flat one (INI) end up with the same row
for the same declaration.
"""

from __future__ import annotations

from typing import Any, Iterable, Iterator

from ...types import LeafPredicate, NodeKey
from ..events import Origin, Raw

__all__ = ["collect"]


def collect(
    events: Iterable[Raw],
    is_leaf: LeafPredicate | None = None,
) -> Iterator[Raw]:
    """Gather the Raws that sit under a leaf path into one nested-dict Raw.

    ``is_leaf`` being None means "no boundaries": the stream passes through.

    An event whose path is itself a leaf is **not** gathered (the reader already handed
    over exactly that value), and a group is emitted at the position of its *first*
    entry — so the stream is buffered for the call, a group being complete only at its
    end. The group carries that entry's origin and no ``comment``: a dict spanning
    several lines has no trailing comment of its own. Lenient like the parser: two
    entries disagreeing about the shape of a level keep the later one.
    """
    if is_leaf is None:
        yield from events
        return

    #: Raw events, and NodeKeys standing for a gathered group, in document order.
    pending: list[Raw | NodeKey] = []
    groups: dict[NodeKey, dict[str, Any]] = {}
    origins: dict[NodeKey, Origin] = {}

    for event in events:
        prefix = _boundary(event.path, is_leaf)
        if prefix is None:
            pending.append(event)
            continue
        group = groups.get(prefix)
        if group is None:                          # first entry of this leaf
            group = groups[prefix] = {}
            origins[prefix] = event.origin         # the line the dict starts on
            pending.append(prefix)
        _assign(group, event.path[len(prefix):], event.value)

    for item in pending:
        if isinstance(item, Raw):
            yield item
        else:
            yield Raw(item, groups[item], origins[item])


def _boundary(path: NodeKey, is_leaf: LeafPredicate) -> NodeKey | None:
    """Shallowest *strict* prefix of ``path`` that is a leaf; None when there is none.

    Strict because a path that is itself a leaf needs no gathering; shallowest
    because nested boundaries mean the outer one owns everything below it.
    """
    for depth in range(1, len(path)):
        prefix = path[:depth]
        if is_leaf(prefix):
            return prefix
    return None


def _assign(group: dict[str, Any], suffix: NodeKey, value: Any) -> None:
    """Write ``value`` at ``suffix`` inside ``group``, creating the dict levels.

    ``suffix`` is never empty: :func:`_boundary` only accepts strict prefixes, so the
    entry's own key is always left to name.
    """
    node = group
    for key in suffix[:-1]:
        child = node.get(key)
        if not isinstance(child, dict):            # absent, or a scalar to replace
            child = node[key] = {}
        node = child
    node[suffix[-1]] = value
