# _writer.events: the writer protocol — the *only* vocabulary a format shares.

"""One name, and no format owns it: ``Patch`` — "this node path must hold this
value". Deliberately less than the reader's ``Raw``: a reader reports where a value
*was* found, a writer is told where it *must be* and finds the position in the file as
it is now. A cached load-time line number would go stale on the first reload or
external edit, so the writer builds its line index per flush.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ..types import NodeKey

__all__ = ["Patch"]


class Patch(NamedTuple):
    """One value to put back: ``path`` must hold ``value``.

    ``value`` is the **raw** stored value (``registry.get_raw``): writing a resolved
    one would bake ``${name}`` expansions and type conversions into the file.
    """
    path: NodeKey
    value: Any
