# _writer.events: the writer protocol — the *only* vocabulary a format shares.

"""One name, two answers, and no format owns it: ``Patch`` — "this node path must
hold this value", or, when the value is the deletion sentinel, "this node path must
not be in the file".

Deliberately less than the reader's ``Raw``: a reader reports where a value *was*
found, a writer is told what the file *must say* and finds the position in the file
as it is now. A cached load-time line number would go stale on the first reload or
external edit, so the writer builds its line index per flush.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ..types import NodeKey

__all__ = ["Patch"]


class Patch(NamedTuple):
    """One change to put back: ``path`` must hold ``value`` — or must be gone.

    ``value`` is the **raw** stored value (``registry.get_raw``): writing a resolved
    one would bake ``${name}`` expansions and type conversions into the file.

    The one exception is :data:`albuswall.configue.types.DELETED`, the change set's
    deletion answer: the writer must **remove** the entry at ``path`` instead of
    writing anything — and, because a path may name a container row (``("db",)``
    for a whole section, a whole JSON object), *everything at or under* it. A
    writer that cannot spell a removal at all may skip it, but should not write a
    value for it: ``MISSING`` (not ``DELETED``) is the answer for "nothing to
    write, leave the line alone", and the two must not be confused.
    """
    path: NodeKey
    value: Any
