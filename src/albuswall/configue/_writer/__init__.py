# _writer: rows -> sources. The mirror image of ``_reader``.

"""One package per concern: ``events`` (the ``Patch`` protocol), ``source`` (text <->
lines, and the one atomic way a file is replaced), ``ini/`` (line index over the
reader's lexer, plus rewrite), ``json_.py`` (whole-tree merge).

Two rules keep it a mirror rather than a copy: it speaks the reader's vocabulary
(the INI dialect and lexer come from ``_reader.ini``; a container row is scattered
with ``_reader.transform.flatten``, whose inverse ``collect`` built it), and every
writer *rewrites from the text on disk*, so untouched lines survive by construction.
"""

from __future__ import annotations

from .events import Patch
from .source import newline_of, split_lines, write_atomic

__all__ = [
    "Patch",
    "newline_of",
    "split_lines",
    "write_atomic",
]
