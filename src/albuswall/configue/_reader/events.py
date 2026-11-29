# _reader.events: the reader protocol — the *only* vocabulary a format shares.

"""Three names, and no format owns any of them: ``Origin`` (where an entry came
from), ``Raw`` (one entry: path plus the value read), ``Include`` (a *reference*:
"the content of these sections belongs here too"). A format may emit ``Raw`` alone,
or ``Raw`` plus ``Include`` when it has a reference construct — which is what
``FormatSpec.references`` declares to the loader.

Everything format-specific stays inside its own package: an INI lexer's dialect
(sections, ``#`` comments, ``key = value``) is INI spelling, and a reader that is
not INI has no use for it.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from ..types import NodeKey

__all__ = ["Include", "Origin", "Raw"]


class Origin(NamedTuple):
    """Where an event came from."""
    source: str
    line_no: int | None = None
    section: str | None = None


class Raw(NamedTuple):
    """One config entry: node path plus its raw value."""
    path: NodeKey
    value: Any                    # whatever the format reads: text, or native
    origin: Origin
    comment: str | None = None    # attached comment, when the format has one;
    #                               carried for write-back, no loader reads it yet


class Include(NamedTuple):
    """``@include``-style directive: sections to inline (a reference, not a value)."""
    section: NodeKey              # section that starts the include
    targets: tuple[NodeKey, ...]  # sections to inline
    origin: Origin
