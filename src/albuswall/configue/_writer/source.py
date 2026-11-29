# _writer/source: the one place that turns text back into a file.

"""The twin of ``_reader.source``: line splitting keeps the endings, so an untouched
line is re-emitted byte for byte, and the replacement is atomic, so a crash mid-write
cannot leave a half-written config behind.
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

__all__ = ["newline_of", "split_lines", "write_atomic"]


def split_lines(text: str) -> list[str]:
    """Lines with their endings kept: re-emitting an untouched line is exact.

    ``keepends=True`` is the whole point — a writer that re-joins lines without their
    ``\\n`` (or rewrites ``\\r\\n`` as ``\\n``) would reformat the file it was only
    asked to change one value of.
    """
    return text.splitlines(keepends=True)


def newline_of(text: str) -> str:
    """Line ending the text uses; ``\\r\\n`` when it uses any, else ``\\n``."""
    return "\r\n" if "\r\n" in text else "\n"


def write_atomic(path: str | Path, text: str, *, encoding: str = "utf-8") -> None:
    """Replace ``path`` with ``text`` in one step, keeping its mode.

    A sibling temporary file plus ``os.replace``: the target is either the old
    content or the new one, never a truncation in between. The mode is copied from
    the file being replaced (``0o644`` when it is about to be created), so writing
    back a ``0600`` config does not make it world-readable.

    The parent directory is created when missing: the first write is how a config
    file appears on a fresh install, and failing on the *directory* would make "the
    file was never there" indistinguishable from "the path is wrong".
    """
    target = Path(path)
    parent = target.parent if str(target.parent) else Path(".")
    parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=str(parent), prefix=f".{target.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(text.encode(encoding))
            fh.flush()
            os.fsync(fh.fileno())
        if target.exists():
            shutil.copymode(target, tmp)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:          # already gone / never created: nothing to undo
            pass
        raise
