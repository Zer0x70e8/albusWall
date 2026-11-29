# _reader.transform: the three format-neutral passes between a reader and rows.

"""Each pass is driven by the same *declared* boundary
(``registry.declared_leaves``) in a different direction, which is why they are
separate modules instead of one switch:

- ``expand`` — reference (``Include``) -> the entries it stands for [reference formats]
- ``collect`` — flat entries under a declared leaf -> one dict [flat formats]
- ``flatten`` — a value tree -> leaves, cut at a declared leaf [tree formats]

The loader picks the passes from the ``FormatSpec`` a format declares, so a format
never pays for a pass whose shape it cannot produce.
"""

from __future__ import annotations

from .collect import collect
from .expand import expand
from .flatten import flatten

__all__ = ["collect", "expand", "flatten"]
