# registration: one external seam for installing a parse type.

"""A config value is read and written through three tables, and they do not share a
scope:

- a **reader** and the suffixes that pick it — ``loader.READERS`` / ``SUFFIXES``,
  process-global: one suffix means the same thing to every namespace;
- a **writer** for the format — ``writer.WRITERS``, process-global too;
- a **converter** or **factory** — ``Namespace.converters`` / ``.factories``, one
  namespace: two libraries must never see each other's tables.

The two halves of *one parse type* (its read side and its write side) are different
tables that agree by nothing but the format's **name**: a suffix picks the format,
the format's name picks the writer. That coupling is expressed nowhere else, so it is
expressed here, by :class:`Format` — one declaration an external caller hands over as
a whole:

    register_format(Format(
        name="kv",
        reader=read_kv,
        suffixes=(".kv",),
        annotation=str,
        writer=write_kv,
    ))

Three facts follow, and they are why this module exists:

1. a format installed here is readable **and** writable by construction, because one
   name is used for both rows, and a caller cannot register one half and forget the
   other;
2. :func:`unregister_format` withdraws both halves and re-indexes the suffixes, so a
   format installed by a plugin ``setup`` that then failed leaves nothing behind —
   the tables are module state and no fixture resets them for a plugin;
3. :func:`registered_formats` reads the tables back, so "what does this process
   read, and can it write it" is an answer rather than an inspection.

The value vocabulary keeps its own verbs, because its scope differs:
:func:`albuswall.configue.register_converter` / ``register_factory`` and their
``unregister_*`` twins take a namespace. This module does not re-export them under a
second name — one verb, one name — it only points at them.

Nothing here is a second truth: :func:`register_format` writes through
:func:`albuswall.configue.loader.register_reader` and
:func:`albuswall.configue.writer.register_writer`, and the four tables stay the
implementation.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .loader import (
    READERS,
    SUFFIXES,
    PathNormalizer,
    Reader,
    _identity_path,
    register_reader,
    unregister_reader,
)
from .writer import WRITERS, Writer, register_writer, unregister_writer

__all__ = [
    "Format",
    "register_format",
    "registered_formats",
    "unregister_format",
]


@dataclass(frozen=True, slots=True)
class Format:
    """One parse type, declared whole: how it is read, and how it is written back.

    The fields are :class:`albuswall.configue.loader.FormatSpec`'s facts plus the
    write half, because a format is one concept and the two tables holding it are an
    implementation detail. Every default is the permissive one the loader documents
    — a reader may emit references and one value per entry, and an ``object``
    annotation converts nothing it reads.

    :name: the format's name. Detection is by suffix, so this is how a suffix and a
        writer meet: both rows are spelled with it, which is exactly what
        :func:`register_format` guarantees and a direct ``register_reader`` /
        ``register_writer`` pair does not.
    :reader: ``reader(source, *, root=ROOT)`` -> ``Raw`` / ``Include`` events. It
        only parses: inclusion, flattening and registration stay in ``load``.
    :suffixes: file suffixes that select this format, leading dot included.
    :annotation: the annotation an **auto-registered** row of this format gets —
        ``str`` when the reader writes text, ``object`` when it writes native values.
    :references: the reader may emit ``Include``; False skips the expansion pass.
    :flat: the reader emits one value per entry, which may therefore sit *under* a
        declared leaf, so the gather pass may rebuild a dict there; False for a
        reader that hands over a tree.
    :normalize_path: the format's spelling rule (one node, one key in the tables).
        The identity by default; INI is the format that folds (``[DEFAULT]``).
    :writer: ``writer(entries, *, base)`` -> the whole new text, where ``base`` is
        the file as it is on disk. ``None`` keeps the format readable-only, and
        ``flush`` then raises
        :class:`~albuswall.configue.exceptions.FormatNotWritableError`.
    :writer_flat: whether the writer spells one entry per leaf (True) or can place a
        whole container at one path (False).
    """
    name: str
    reader: Reader
    suffixes: tuple[str, ...] = ()
    annotation: Any = object
    references: bool = True
    flat: bool = True
    normalize_path: PathNormalizer = _identity_path
    writer: Writer | None = None
    writer_flat: bool = True

    def __post_init__(self) -> None:
        """Reject a declaration nobody could register.

        The same shape of guard ``register_converter`` applies to its arguments, and
        for the same reason: a blank name or a non-callable half is a caller's bug,
        and the first read is a bad place to learn about it.
        """
        if not isinstance(self.name, str) or not self.name.strip():
            raise TypeError(f"format name must be a non-blank str, got {self.name!r}")
        for label, fn in (("reader", self.reader), ("writer", self.writer)):
            if fn is not None and not callable(fn):
                raise TypeError(
                    f"format {label} must be callable, got {type(fn).__name__}"
                )
        if not isinstance(self.suffixes, tuple) or not all(
            isinstance(suffix, str) for suffix in self.suffixes
        ):
            raise TypeError("format suffixes must be a tuple of str, e.g. ('.kv',)")
        if self.normalize_path is None or not callable(self.normalize_path):
            raise TypeError(
                "format normalize_path must be callable (identity folds nothing)"
            )


def register_format(format: Format) -> Format:
    """Install one parse type: its reader, its suffixes, and — if declared — its writer.

    The one call :func:`albuswall.configue.loader.register_reader` and
    :func:`albuswall.configue.writer.register_writer` cannot replace on their own,
    because the two halves agree by name only. Both rows are written here, reader
    first, so the format can never end up readable-but-unwritable through a caller
    who forgot the second call::

        register_format(Format(name="kv", reader=read_kv, suffixes=(".kv",)))
        load(ns, "app.kv")                    # selected by suffix, no format=

    A name already installed is replaced, halves included — the tables are last-wins,
    and the suffix index is rebuilt from the new row, so the suffix this declaration
    names follows it. Returns the declaration, so a caller can keep what it installed
    (``unregister_format`` takes the name back).

    :raises TypeError: ``format`` is not a :class:`Format`. The declaration *is* the
        unit — a ``(name, reader)`` pair is what leaves half a format behind.
    """
    if not isinstance(format, Format):
        raise TypeError(
            f"expected a Format declaration, got {type(format).__name__}: build one "
            "with Format(name=..., reader=..., suffixes=..., writer=...)"
        )
    register_reader(
        format.name,
        format.reader,
        suffixes=format.suffixes,
        annotation=format.annotation,
        references=format.references,
        flat=format.flat,
        normalize_path=format.normalize_path,
    )
    if format.writer is not None:
        register_writer(format.name, format.writer, flat=format.writer_flat)
    return format


def unregister_format(name: str) -> bool:
    """Withdraw a parse type — reader, suffixes and writer in one verb.

    Returns whether anything was there. Both halves go: a caller who asks for the
    format to be withdrawn did not ask for half of it to stay. The suffix index is
    rebuilt from the readers that remain (see
    :func:`albuswall.configue.loader.unregister_reader`), so a suffix this format had
    taken from an earlier one is **given back** to that format rather than lost with
    the row.

    Lenient about absence, like the registry's ``unregister_*`` twins: an unknown
    name is a no-op reporting ``False``, never an error. It is not a way to "restore
    a builtin you replaced" either — re-register the original with
    :func:`register_format` for that. Withdrawing ``"json"`` also withdraws the
    fallback of :data:`albuswall.configue.loader.DEFAULT_FORMAT`, so a suffix-less
    source stops being readable; that is the caller's own doing, and the reason this
    verb is documented instead of guarded.
    """
    if not isinstance(name, str) or not name.strip():
        raise TypeError(f"format name must be a non-blank str, got {name!r}")
    had_reader = unregister_reader(name)
    had_writer = unregister_writer(name)
    return had_reader or had_writer


def registered_formats() -> dict[str, Format]:
    """Every installed parse type, read back from the tables.

    The suffix list is the **effective** one, not the declared one: a suffix belongs
    to the format that registered it last, and a row shows only the suffixes it would
    actually be selected by *now*. ``writer=None`` means the format is readable and
    not writable — the same answer ``flush`` gives.

    Reconstructed rather than remembered on purpose: the tables are the only truth
    about what this process reads, so a second registry of declarations could only
    drift from them.
    """
    return {
        name: Format(
            name=name,
            reader=spec.reader,
            suffixes=tuple(
                suffix for suffix, owner in SUFFIXES.items() if owner == name
            ),
            annotation=spec.annotation,
            references=spec.references,
            flat=spec.flat,
            normalize_path=spec.normalize_path,
            writer=WRITERS[name].writer if name in WRITERS else None,
            writer_flat=WRITERS[name].flat if name in WRITERS else True,
        )
        for name, spec in READERS.items()
    }
