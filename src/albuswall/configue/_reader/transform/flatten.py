# _reader.transform.flatten: expand dict subtrees until is_leaf stops the walk.

"""The top-down half of the boundary rule: a reader that hands over a whole tree
(JSON) is truncated here at the first declared leaf. The bottom-up half — flat
entries rebuilt into a dict at a declared leaf — is ``collect``; both are driven by
the same predicate.
"""

from __future__ import annotations

from typing import Any, Iterator

from ...types import LeafPredicate, NodeKey


def flatten(
    path: NodeKey,
    value: Any,
    is_leaf: LeafPredicate | None = None,
) -> Iterator[tuple[NodeKey, Any]]:
    """Yield (path, value) leaves.

    is_leaf(path) → the whole subtree is one leaf; else dicts unfold by key;
    anything else (list / scalar) is a leaf by itself.
    """
    if is_leaf is not None and is_leaf(path):
        yield path, value
        return
    if isinstance(value, dict):
        for k, v in value.items():
            yield from flatten(path + (str(k),), v, is_leaf)
        return
    yield path, value
