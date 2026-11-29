# normalize: path spelling -> one canonical form; a pure lexical standard.

"""This module knows nothing about config files: no base dir, no cwd, no filesystem.
It answers one question — "are these two spellings the same path?" — and it answers
with a *string*, because the answer doubles as a table key.

The standard (:func:`normalize_path`), applied lexically:

- ``/`` is the separator: ``Path(p).as_posix()`` decides it, so a backslash spelling
  folds to the same text;
- ``.`` components and repeated separators are dropped: ``./text.txt``, ``text.txt``
  and ``sub/../text.txt`` are all ``text.txt``;
- a trailing separator is dropped (``a/`` -> ``a``), except the root itself;
- ``..`` is collapsed lexically and never climbs past the root: ``/../a`` is ``/a``,
  while ``../../a`` stays ``../../a`` — without a base there is nothing further to
  climb;
- an empty spelling becomes ``.`` (POSIX reads ``""`` as the cwd; saying so is
  honest, resolving it is not this module's job);
- case is folded by the platform's rule (Windows only).

What is deliberately *not* here: resolving to an absolute path. Nothing is joined,
nothing is looked up — symlinks, existence and the cwd belong to
:func:`albuswall.configue.loader.resolve_path`. A key is an identity (this module); a
full path is a location (the resolver).
"""

import os
import posixpath
from pathlib import Path

__all__ = ["is_normalized", "normalize_path", "same_path"]


def _text(p: str | Path) -> str:
    """Spelling as text: a string stays exactly as written, a Path as posix."""
    return p if isinstance(p, str) else Path(p).as_posix()


def normalize_path(p: str | Path) -> str:
    """Spelling -> canonical form; the rules are the module's, applied lexically."""
    text = Path(_text(p)).as_posix()      # separators, '.' and repeated '/'
    text = posixpath.normpath(text)       # collapse '..' lexically
    if os.name == "nt":                   # the platform's case rule, and only that
        text = text.lower()
    return text


def is_normalized(p: str | Path) -> bool:
    """Whether :func:`normalize_path` would leave this spelling alone."""
    return normalize_path(p) == _text(p)


def same_path(a: str | Path, b: str | Path) -> bool:
    """Whether two spellings name the same (lexical) path."""
    return normalize_path(a) == normalize_path(b)
