# writer: rows -> files. The mirror image of ``loader``.

"""One entry point, one implementation: :func:`flush` writes back the rows a caller
changed, and nothing else.

There is deliberately no bypass verb (no ``loader.reload`` twin): "write every row
whether dirty or not" would mean re-rendering the rows the registry did *not*
change, and re-rendering is what the merge exists to avoid. A file is written from
the text on disk, one value at a time, so untouched lines survive by dragging them
along rather than by putting them back.

A change is not always a value: a row a caller *deleted*
(:func:`albuswall.configue.registry.delete_value`) is handed to the format as a
removal, and the writer takes the entry — and everything under a container path —
out of the file. Which is the only way the file and the item table can agree again
after a deletion: writing nothing would leave the line behind, and writing a blank
value would leave the *key* behind.

A format is a :class:`WriterSpec`: the writer plus the one fact the pipeline cannot
infer — whether a container row has to be scattered into the format's entries. That
mirrors ``loader.FormatSpec``. *Which* format a file is comes from the loader alone
(:func:`albuswall.configue.loader.file_format`: the format the file row recorded,
else the suffix), so reader and writer cannot disagree about what a file is;
``WRITERS`` only adds "and how to write it back". :func:`unregister_writer` is the
way back out, and :func:`albuswall.configue.registration.register_format` installs
this half together with the reader's, under the one name the two tables share.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

from ._reader.transform import flatten
from ._writer import Patch, write_atomic
from ._writer import ini as ini_writer
from ._writer import json_ as json_writer
from .exceptions import FileWriteError, FormatNotWritableError
from .loader import file_format, resolve_source
from .models import Namespace
from .registry import clear_dirty, iter_dirty
from .types import _DELETED, _MISSING, ConfigFile

__all__ = [
    "WRITERS",
    "Writer",
    "WriterSpec",
    "flush",
    "register_writer",
    "unregister_writer",
]

#: Reported, never raised: a file with nothing to write back is worth one line.
_log = logging.getLogger(__name__)

#: A format writer: ``writer(entries, *, base)`` -> the whole new text.
Writer = Callable[..., str]


class WriterSpec(NamedTuple):
    """One format's way back: its writer, plus whether containers must be split.

    :writer: called as ``writer(entries, base=text)``; ``base`` is the file as it
        is on disk, and the return value replaces it whole.
    :flat: whether the format spells a value as one entry per leaf (INI) or can hold
        a container at one path (JSON). When True a container row is scattered with
        the same ``flatten`` the loader uses to cut a tree.
    """
    writer: Writer
    flat: bool = True


#: format name -> spec. Plugins add rows through register_writer.
WRITERS: dict[str, WriterSpec] = {
    "ini": WriterSpec(writer=ini_writer.rewrite, flat=True),
    "json": WriterSpec(writer=json_writer.rewrite, flat=False),
}


def register_writer(
    name: str,
    writer: Writer,
    *,
    flat: bool = True,
) -> None:
    """Add or replace the way a format is written back.

    The name is the one ``register_reader`` uses, and it ties the two halves of a
    format together: a file's suffix picks the *format*, the format's name picks the
    writer. A format that is only readable stays readable and refuses to be written
    (:class:`~albuswall.configue.exceptions.FormatNotWritableError`) until a writer
    is registered under its name::

        register_writer("kv", write_kv, flat=True)

    ``flat`` is the format's own answer about container values: True when one leaf
    is one line, False when the writer can place a subtree under a path as it stands.
    """
    WRITERS[name.lower()] = WriterSpec(writer=writer, flat=flat)


def unregister_writer(name: str) -> bool:
    """Withdraw the way a format is written back; returns whether a row was there.

    The twin of :func:`register_writer`. Only the write half goes: the reader of the
    same name stays, so the format keeps being readable and refuses the write-back
    with :class:`~albuswall.configue.exceptions.FormatNotWritableError` — which is
    exactly the state a format only ever registered as readable is in. There is no
    suffix index here to rebuild: a suffix selects a *format*, and the name is what
    this table answers.

    Lenient about absence, like :func:`albuswall.configue.loader.unregister_reader`.
    """
    return WRITERS.pop(name.lower(), None) is not None


def flush(namespace: Namespace, file: ConfigFile) -> int:
    """Write back the dirty rows of one registered file; returns entries written.

    The **guard**, mirroring the loader's already-loaded check: a file with nothing
    dirty is left alone — 0 entries, one INFO line — so calling this after nothing
    changed cannot touch the disk, let alone change its mtime.

    Everything else follows from the change set being per row: each dirty row's
    **raw** value is written (``registry.get_raw``), never the resolved one; a
    container row of a flat format is scattered into its leaves first; a row holding
    ``MISSING`` is not written and its flag is cleared up front
    (:func:`_partition_dirty`), because a pending write that can never be spelled
    would be permanent; and the written rows are cleared only *after* the file was
    replaced, so a failed write stays retryable.

    A row a caller *deleted* is the fourth kind of change and is not a value at
    all: it goes to the format as ``DELETED`` and the entry (or, for a container
    path, the whole subtree) is **removed** from the file. The removal counts as an
    entry written, and a file whose only pending change is a removal is still
    written — its dirty flag clears only after the removal reached the disk, like
    every other change.

    The file is re-read from disk now and only the changed values are spliced in, so
    comments, layout and every value this flush was not asked about survive — a
    duplicate entry, though, is **not** preserved as one: the read already collapsed
    it, and which duplicate survives is the reader's leniency.

    Per-file error isolation belongs to the caller that loops over files
    (:meth:`albuswall.configue.configue.Configue.flush`); this raises
    :class:`~albuswall.configue.exceptions.FormatNotWritableError`,
    :class:`~albuswall.configue.exceptions.FileWriteError`, or ``WriterError`` for a
    row the format cannot spell at all.
    """
    rows, deletions, valueless = _partition_dirty(namespace, file)
    if valueless:
        # Nothing to write, so nothing can fail: clear them right away, before
        # the write below can raise and leave them dirty for another run.
        clear_dirty(namespace, file, paths=[item.path for item in valueless])
        _log.warning(
            "%s: %d row(s) hold no value; dropped from the change set",
            file,
            len(valueless),
        )
    if not rows and not deletions:
        _log.info("%s: nothing to write back; left alone", file)
        return 0

    resolved = resolve_source(namespace, file)
    fmt = file_format(namespace, file, source=resolved)  # recorded first, then suffix
    if fmt not in WRITERS:
        raise FormatNotWritableError(fmt, str(file))
    spec = WRITERS[fmt]

    base = _read_base(resolved, str(file))
    entries = list(_patches(rows, deletions, spec))
    new_text = spec.writer(entries, base=base)
    if new_text != base:                 # nothing changed: do not touch the file
        _write(resolved, str(file), new_text)
    clear_dirty(
        namespace,
        file,
        paths=[item.path for item, _ in rows] + [item.path for item in deletions],
    )
    return len(entries)


# ── internals ────────────────────────────────────────────────────────────

def _partition_dirty(
    namespace: Namespace,
    file: ConfigFile,
) -> tuple[list[tuple[Any, Any]], list[Any], list[Any]]:
    """The change set split into "has a value", "must be removed" and "has nothing".

    A row can be dirty with a raw change of ``MISSING`` — ``set_value(...,
    MISSING)`` resets a slot to "no value" instead of storing one. Such a row has
    nothing a writer could spell, so the caller skips it *and* clears its flag;
    filtering it out silently would make it permanent.

    ``DELETED`` is the other wordless answer and the one that must **not** be
    skipped the same way: it carries a real instruction about the file (drop the
    entry), so it becomes a removal.
    """
    rows: list[tuple[Any, Any]] = []
    deletions: list[Any] = []
    valueless: list[Any] = []
    for item, raw in iter_dirty(namespace, file):
        if raw is _DELETED:
            deletions.append(item)
        elif raw is _MISSING:
            valueless.append(item)
        else:
            rows.append((item, raw))
    return rows, deletions, valueless


def _patches(
    rows: list[tuple[Any, Any]],
    deletions: list[Any],
    spec: WriterSpec,
) -> Iterator[Patch]:
    """The entries this flush writes: one per row, or one per scattered leaf.

    Scattering is ``flatten`` — the pass whose inverse, ``collect``, built the
    container row in the first place. A removal is never scattered: it names a
    path that must *not* be there, and every format can read that as "everything
    at or under it goes".

    Removals come first so that a value the same flush writes under a removed path
    is applied *after* the removal — last answer wins, and a value is the more
    specific statement about what the file must say.
    """
    for item in deletions:
        yield Patch(item.path, _DELETED)
    for item, raw in rows:
        if spec.flat and isinstance(raw, dict):
            for path, value in flatten(item.path, raw):
                yield Patch(path, value)
        else:
            yield Patch(item.path, raw)


def _read_base(resolved: Any, key: str) -> str:
    """The file as it is on disk; missing is an empty base, not an error.

    A file that does not exist yet is a normal merge base for a declaration that was
    never loaded: the flush then creates it holding exactly the changed rows. A file
    that exists but cannot be read is a failure — the merge base is unknown, so
    writing anything would be a guess.
    """
    path = Path(resolved)
    if not path.exists():
        return ""
    try:
        with open(path, "r", encoding="utf-8", newline="") as fh:
            return fh.read()             # newline="": keep CRLF as written
    except OSError as exc:
        raise FileWriteError(key, str(exc)) from exc


def _write(resolved: Any, key: str, text: str) -> None:
    """Replace the file atomically, wrapping an OS failure in a writer error."""
    try:
        write_atomic(resolved, text)
    except OSError as exc:
        raise FileWriteError(key, str(exc)) from exc
