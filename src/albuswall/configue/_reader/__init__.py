# _reader: sources -> readers -> transforms.

"""One package per concern:

- ``events`` — the reader protocol (``Raw`` / ``Include`` / ``Origin``);
- ``source`` — Source -> text / lines (path, open file, iterable);
- ``transform/`` — the format-neutral passes: expand, collect, flatten;
- ``ini/`` — the INI format: lexer + semantic layer;
- ``json_.py`` — the JSON format: one Raw for the whole tree.

Formats live in their own modules and speak only the protocol; which passes a
format's output needs is declared by the loader's ``FormatSpec``, not guessed here.
"""

from __future__ import annotations

from .events import Include, Origin, Raw
from .ini import read_ini, read_ini_events
from .json_ import read_json_events
from .source import iter_lines, read_text, source_name
from .transform import collect, expand, flatten

__all__ = [
    "Include",
    "Origin",
    "Raw",
    "collect",
    "expand",
    "flatten",
    "iter_lines",
    "read_ini",
    "read_ini_events",
    "read_json_events",
    "read_text",
    "source_name",
]
