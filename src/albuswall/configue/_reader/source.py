# _reader.source: the one place that turns a Source into text or lines.

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from ..types import Source


def source_name(source: Source) -> str:
    """Name used in events and errors; iterables are anonymous."""
    return str(source) if isinstance(source, (str, Path)) else "<inline>"


def iter_lines(source: Source) -> Iterator[str]:
    """Lines of a path / open file / iterable; files opened here are closed here."""
    if isinstance(source, (str, Path)):
        with open(source, "r", encoding="utf-8") as fh:
            yield from fh
        return
    yield from source            # open file or iterable: owned by the caller


def read_text(source: Source) -> str:
    """Whole text of a path / open file / iterable of lines."""
    return "".join(iter_lines(source))
