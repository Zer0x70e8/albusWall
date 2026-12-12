# loader: readers -> transforms -> registry.

"""Two entry points, one implementation: :func:`load` is the guard (a file read
already is left alone), :func:`reload` is the same read entered past it, and
``_apply_load`` is what "loading a file" *is*. Formats are pluggable through
:func:`register_reader` and withdrawable through :func:`unregister_reader`;
:mod:`albuswall.configue.registration` installs both halves of a parse type (read
*and* write) in one call, which is the seam an external plugin should use.

A format is a :class:`FormatSpec`: a reader plus the three facts the loader cannot
infer — the annotation an auto-registered row gets, and which shape-dependent
passes the reader's output needs. That is how format knowledge stays in the
format's row instead of becoming an ``if fmt == ...`` in the pipeline.
"""

from __future__ import annotations

import logging
from functools import partial
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, NamedTuple, Optional, cast

from albuswall.utils.normalize import normalize_path

from ._path import _base_of, _full_path, as_base_dir
from ._reader.events import Include, Raw
from ._reader.ini import read_ini_events
from ._reader.json_ import read_json_events
from ._reader.transform import collect, expand, flatten
from .models import ConfigItem, DEFAULTS, FileRecord, Namespace
from .registry import (
    _leaf_test,
    _write_loaded,
    get_file,
    get_item,
    is_file_loaded,
    mark_file_loaded,
    register_file,
    register_item,
)
from .types import (
    _MISSING,
    _NOT_GIVEN,
    ROOT,
    ROOT_NAME,
    ConfigFile,
    LeafPredicate,
    NodeKey,
    Source,
    fold_root,
)

__all__ = [
    "as_base_dir",
    "base_dir_of",
    "file_format",
    "load",
    "load_ini",
    "load_json",
    "register_reader",
    "reload",
    "reload_ini",
    "reload_json",
    "resolve_path",
    "resolve_source",
    "set_base_dir",
    "set_file_path",
    "clear_file_path",
    "file_path_of",
    "unregister_reader",
]

#: Reported, never raised: a file left alone is worth one line.
_log = logging.getLogger(__name__)

#: A format reader: ``reader(source, root=ROOT)`` -> stream of protocol events.
#: ``Include`` is part of the contract, not an INI detail: any format with a
#: reference construct may emit it (see :attr:`FormatSpec.references`).
Reader = Callable[..., Iterator[Raw | Include]]

#: How a format folds a node path into the one spelling the tables hold.
PathNormalizer = Callable[[NodeKey], NodeKey]


def _identity_path(path: NodeKey) -> NodeKey:
    """The default :data:`PathNormalizer`: nothing to fold."""
    return path


class FormatSpec(NamedTuple):
    """One format: its reader and the facts the loader cannot infer.

    :annotation: annotation an **auto-registered** row of this format gets — what
        the reader writes: ``str`` for INI, ``object`` (nothing to convert) for
        JSON. Resolving a value on read is the resolver's job, so this is the only
        typing fact a format has.
    :references: the reader may emit ``Include``; when False the reference pass
        (:func:`albuswall.configue._reader.transform.expand`) is skipped.
    :flat: the reader emits one value per entry, which may therefore sit *under* a
        declared leaf; when True the gather pass
        (:func:`albuswall.configue._reader.transform.collect`) may rebuild a dict
        there. A format that hands over a tree sets this False.
    :suffixes: file suffixes that select this format; feeding the index below.
    :normalize_path: the format's spelling rule, applied to the paths of its
        *items* so one node has one key in the tables. INI sets it to
        :func:`albuswall.configue.types.fold_root`; everything else keeps the
        identity.
    """
    reader: Reader
    annotation: Any = object
    references: bool = True
    flat: bool = True
    suffixes: tuple[str, ...] = ()
    normalize_path: PathNormalizer = _identity_path


#: format name -> spec. Plugins add or replace rows through register_reader.
READERS: dict[str, FormatSpec] = {
    "ini": FormatSpec(
        reader=partial(read_ini_events, key_sep="."),   # dotted keys unfold too
        annotation=str,                                 # the reader writes text
        references=True,                                # @include
        flat=True,                                      # one Raw per key
        suffixes=(".ini", ".cfg", ".conf"),
        normalize_path=partial(fold_root, root_name=ROOT_NAME),
    ),
    "json": FormatSpec(
        reader=read_json_events,
        annotation=object,                              # native values already
        references=False,                               # no reference construct
        flat=False,                                     # one Raw for the whole tree
    ),
}

#: suffix -> format name, consulted when ``format`` is not given. Derived from
#: the specs (:func:`_reindex_suffixes`), never edited by hand: the spec is the
#: declaration, this is the lookup.
SUFFIXES: dict[str, str] = {}


def _reindex_suffixes() -> None:
    """Rebuild :data:`SUFFIXES` from the suffixes the specs declare.

    Called after any change to :data:`READERS`, so re-registering a format also
    replaces its suffixes and a later registration still wins for a suffix it
    names.
    """
    SUFFIXES.clear()
    for name, spec in READERS.items():
        for suffix in spec.suffixes:
            SUFFIXES[suffix.lower()] = name


_reindex_suffixes()

#: Format assumed for sources without a known suffix.
DEFAULT_FORMAT = "json"


def base_dir_of(namespace: Namespace) -> Optional[Path]:
    """Base dir of ``namespace``: its own one first, else the process-wide default.

    The ranking lives in :func:`albuswall.configue._path._base_of`, which
    :func:`resolve_path` uses too — one order, no second opinion.
    """
    return _base_of(namespace, DEFAULTS.base_dir)


def set_base_dir(base_dir: Any) -> Optional[Path]:
    """Set the process-wide default base dir; returns it in coerced form.

    :func:`albuswall.configue.bootstrap.declare_config` calls this. ``None`` and a
    blank string both clear the default.
    """
    DEFAULTS.base_dir = as_base_dir(base_dir)
    return DEFAULTS.base_dir


def set_file_path(file: ConfigFile, path: Any) -> Path:
    """Pin one file key to an explicit location; returns the location.

    A pin says "this **key** lives exactly here", which a base dir cannot express:
    a base only ever joins a *relative* spelling, so a file named ``config.ini`` can
    only be read from ``<base>/config.ini``. Applications that let a user point at a
    config file elsewhere (``--config <file>``) keep the key — every
    ``@configclass(file="config.ini")`` declaration, every ``${files.log}``
    interpolation and the whole write-back chain still name the same row — and move
    only the location through this verb.

    The key side is the caller's spelling normalized
    (:func:`albuswall.utils.normalize.normalize_path`), so ``./config.ini`` and
    ``config.ini`` are one pin. The path side is a place, so it is made absolute
    here — a relative spelling joins the cwd **once** (the process's path
    namespace, the only base a location can have) and is resolved
    (``strict=False``): after this nothing joins a base to it again, so a later
    ``chdir`` cannot re-point it.

    Args:
        file: the file key (its registered spelling, e.g. ``"config.ini"``).
        path: where that key reads and writes; relative to the cwd, or absolute.

    Returns:
        The pinned location (resolved). Use :func:`clear_file_path` to unpin.

    Raises:
        ValueError: ``path`` is blank. On POSIX ``""`` is the cwd, never a file.
    """
    if isinstance(path, str) and not path.strip():
        raise ValueError(
            "blank path is not a config file: on POSIX '' means the cwd"
        )
    location = Path(path).expanduser()
    if not location.is_absolute():
        location = Path.cwd() / location
    location = location.resolve(strict=False)
    DEFAULTS.file_paths[normalize_path(file)] = location
    return location


def clear_file_path(file: ConfigFile) -> None:
    """Drop the pin on one file key (a no-op when it has none)."""
    DEFAULTS.file_paths.pop(normalize_path(file), None)


def file_path_of(file: ConfigFile) -> Optional[Path]:
    """The location pinned for ``file``, or ``None`` when the key is base-bound."""
    pinned = DEFAULTS.file_paths.get(normalize_path(file))
    return None if pinned is None else Path(pinned)


def resolve_path(
    source: ConfigFile,
    namespace: Optional[Namespace] = None,
    default_base: Any = _NOT_GIVEN,
) -> Path:
    """Full path of one config file spelling — the public face of the resolver.

    The **only** way a path is produced in this package: a table key, a ``load``, a
    ``reload`` and a ``flush`` all end up here (through :func:`resolve_source`), so
    they cannot disagree about which file they mean.

    The three arguments are the three truths of a base dir, in priority order:
    ``source`` (the spelling), then ``namespace.base_dir`` (a base only), then
    ``default_base`` — omitted means :attr:`albuswall.configue.models.DEFAULTS.base_dir`,
    ``None`` explicitly means "no default base".

    With no usable base, a relative spelling stays relative: nothing is invented
    here, and the caller's ``open`` reports its own error.

    :raises ValueError: the source is blank. On POSIX ``""`` is the cwd, so
        resolving it would mean "the base dir itself" — never a config file.
    :raises TypeError: the source is not a path; use :func:`resolve_source` for
        the non-path sources (an open file, an iterable of lines).
    """
    if isinstance(source, str) and not source.strip():
        raise ValueError(
            "blank path is not a config file: on POSIX '' means the cwd"
        )
    if default_base is _NOT_GIVEN:
        default_base = DEFAULTS.base_dir
    return _full_path(source, namespace, default_base)


def resolve_source(namespace: Namespace, source: Source) -> Source:
    """Bind a path source to its full path; every other source passes through.

    The ``Source``-shaped wrapper around :func:`resolve_path`: an already-bound
    source (open file / iterable) and a blank string stay as they are.
    """
    if not isinstance(source, (str, Path)):
        return source
    if isinstance(source, str) and not source.strip():    # "" is the cwd on POSIX
        return source
    return resolve_path(source, namespace)


def register_reader(
    name: str,
    reader: Reader,
    *,
    suffixes: tuple[str, ...] = (),
    annotation: Any = object,
    references: bool = True,
    flat: bool = True,
    normalize_path: PathNormalizer = _identity_path,
) -> None:
    """Add or replace a format; ``suffixes`` also feed format detection.

    A plugin reader only parses: it yields ``Raw`` entries — or ``Include`` ones
    when the format describes a *reference* between parts of the source. Inclusion,
    registration and value writing stay in :func:`load`::

        def read_kv(source, *, root=ROOT):
            for line in source:
                k, _, v = line.partition("=")
                yield Raw(root + (k.strip(),), v.strip(), Origin("<kv>"))

        register_reader("kv", read_kv, suffixes=(".kv",))
        load(ns, "app.kv")                    # picked up by suffix
        load(ns, ["a=1"], format="kv")        # or explicitly

    The keyword capabilities are the format's own answers (see
    :class:`FormatSpec`) and only ever *remove* work. The defaults are the
    permissive ones because a reference-bearing reader registered with
    ``references=False`` has its Includes dropped instead of resolved.

    ``normalize_path`` is for a format that lets the same node be *spelled* two
    ways (INI's ``[DEFAULT]`` vs no header), so a declaration and a load cannot
    become two rows.
    """
    fmt = name.lower()
    READERS[fmt] = FormatSpec(
        reader=reader,
        annotation=annotation,
        references=references,
        flat=flat,
        suffixes=tuple(suffixes),
        normalize_path=normalize_path,
    )
    _reindex_suffixes()


def unregister_reader(name: str) -> bool:
    """Withdraw a read format; returns whether a row was there.

    The twin of :func:`register_reader`, and the verb a format registered by a
    plugin's ``setup`` needs when that setup fails: the table is module state, so
    nothing else can undo it. Withdrawing a format *gives its suffixes back* —
    :func:`_reindex_suffixes` rebuilds the index from the remaining specs in table
    order, so a suffix an earlier format also names returns to that format instead
    of disappearing with the row.

    Lenient about absence, like the registry's ``unregister_*`` twins: an unknown
    name is a no-op reporting ``False``, never an error. Withdrawing
    :data:`DEFAULT_FORMAT` itself is allowed and leaves suffix-less sources
    unreadable — the caller asked for it. Replacing a format is
    :func:`register_reader`'s (last wins); installing both halves of a parse type in
    one call is :func:`albuswall.configue.registration.register_format`'s.
    """
    if READERS.pop(name.lower(), None) is None:
        return False
    _reindex_suffixes()
    return True


def _detect_format(source: Source) -> str:
    """Format from the suffix; non-path sources fall back to the default."""
    if isinstance(source, (str, Path)):
        return SUFFIXES.get(Path(source).suffix.lower(), DEFAULT_FORMAT)
    return DEFAULT_FORMAT


def file_format(
    namespace: Namespace,
    file: ConfigFile | FileRecord,
    *,
    source: Source | None = None,
) -> str:
    """The format one file is read *and written* as: recorded first, suffix second.

    The **one** answer to "which parse type is this file", and the reason the
    answer is stored rather than derived twice: a suffix is a guess, and the read
    side and the write side must not guess differently. Precedence:

    1. the format the file row recorded — a ``format=`` argument to
       :func:`load` / :func:`reload`, or a declaration through
       :func:`albuswall.configue.registry.register_file`;
    2. the suffix (:func:`_detect_format`), else
       :data:`DEFAULT_FORMAT`.

    ``source`` is the thing actually being read, for a caller that has one and
    whose spelling may differ from the registered key
    (``load(ns, "/tmp/app.kv", file="app.conf")``): the suffix of *that* is the
    guess, because that is the file whose syntax is about to be parsed. Omit it
    and the key's own suffix answers — which is what everyone except ``load`` and
    ``flush`` wants.

    So a ``store.dat`` registered as ``"kv"`` is read *and written* as ``kv``, and
    a ``.json`` file a caller deliberately read as another format is written back
    as that format — or refused with
    :class:`~albuswall.configue.exceptions.FormatNotWritableError`, instead of being
    silently re-encoded as JSON.

    A renamed file needs no special handling: the row is keyed by the registered
    spelling, so this answers for the key, not for whatever the path resolves to.
    """
    row = get_file(namespace, file)
    return _recorded_or_detected(row if row is not None else file, source)


def _recorded_or_detected(
    file: ConfigFile | FileRecord,
    source: Source | None = None,
) -> str:
    """The one format answer: what the row recorded, else what its suffix says.

    Every caller goes through it, so a recorded format cannot mean one thing to
    ``flush`` and another to the item table; ``source`` only overrides the *guess*
    (:func:`file_format`).
    """
    if isinstance(file, FileRecord) and file.format:
        return file.format
    guess_at = source if source is not None else (
        file.path if isinstance(file, FileRecord) else file
    )
    return _detect_format(guess_at)


def _item_path_normalizer(
    file: ConfigFile | FileRecord,
) -> PathNormalizer:
    """The spelling rule of one file's format: ``NodeKey`` -> the table's key.

    The registry applies it so the item table has one spelling per node. The file
    is identified the way a writer is chosen (:func:`_recorded_or_detected`: the
    recorded format, else the suffix), so reading, declaring and writing cannot
    each spell a node differently — and an unknown format is the caller's mistake,
    not a file's (:func:`_spec_of`).
    """
    return _spec_of(_recorded_or_detected(file)).normalize_path


def _leaf_boundary(
    declared: Optional[LeafPredicate],
    is_leaf: Optional[LeafPredicate],
) -> Optional[LeafPredicate]:
    """Where the events of one file stop expanding into rows.

    The **item table** is the authority (:func:`albuswall.configue.registry._leaf_test`);
    ``is_leaf`` may add boundaries of its own but never removes one. ``None`` means
    "no boundary at all", and the passes below are then not built.
    """
    if is_leaf is None:
        return declared
    if declared is None:
        return is_leaf
    return lambda path: declared(path) or is_leaf(path)


def _spec_of(fmt: str) -> FormatSpec:
    """The spec of ``fmt``; an unknown format is the caller's mistake, not a file's."""
    try:
        return READERS[fmt]
    except KeyError:
        raise ValueError(f"unsupported config format: {fmt!r}") from None


def _events(
    spec: FormatSpec,
    source: Source,
    stop: Optional[LeafPredicate],
) -> Iterator[Raw | Include]:
    """Event stream of one format: its reader, then exactly the passes it needs.

    The only place a format is wired to the transform layer, and the passes are
    chosen from what the format *declares*: ``expand`` for ``spec.references``,
    ``collect`` for ``spec.flat`` and only when a boundary exists at all.
    ``flatten`` stays in :func:`_apply_load`'s loop — every format's value may be a
    tree the boundary has to cut.
    """
    events: Iterator[Raw | Include] = spec.reader(source, root=ROOT)
    if spec.references:
        events = expand(events)             # Includes inlined: Raws from here on
    if spec.flat and stop is not None:
        # ``collect`` gathers Raws; the stream it returns is the one ``_apply_load``
        # reads, and that loop already skips a non-Raw event it is handed.
        events = collect(cast("Iterable[Raw]", events), stop)
    return events


def _file_of(source: Source, file: Optional[str]) -> str:
    """Files-table key of this call: the caller's spelling, or the source's.

    The guard asks the tables, not the disk, so it needs this before the file is
    touched; the read needs the same string. Both go through here so they cannot
    drift.
    """
    return file if file is not None else str(source)


#: How many skipped paths one WARNING spells out; the rest are counted.
_SKIPPED_REPORTED: int = 5


def _report_skipped(file: str, skipped: list[NodeKey]) -> None:
    """One WARNING per file for the entries its declaration does not know.

    ``auto_register=False`` skips a path without a word, and a skipped path is
    almost always a typo (``levle``) or a leftover from an older version, so the
    file says *what* it dropped instead of leaving the user to diff the tables.
    Aggregated per file: a large file must not turn this into one line per key.
    """
    shown = ", ".join(".".join(str(part) for part in p) for p in skipped[:_SKIPPED_REPORTED])
    rest = len(skipped) - _SKIPPED_REPORTED
    tail = f" (and {rest} more)" if rest > 0 else ""
    _log.warning(
        "%s: %d entr%s not declared; skipped: %s%s",
        file,
        len(skipped),
        "y" if len(skipped) == 1 else "ies",
        shown,
        tail,
    )


def load(
    namespace: Namespace,
    source: Source,
    *,
    format: Optional[str] = None,
    file: Optional[str] = None,
    annotation: Any = None,
    default: Any = _MISSING,
    auto_register: bool = False,
    force_file: bool = True,
    is_leaf: Optional[LeafPredicate] = None,
) -> int:
    """Read one config file into ``namespace``; returns applied leaf count.

    The **guard**: a file already read into this namespace is left alone — 0
    leaves, one INFO line — so calling this twice cannot double-apply a file. The
    check runs before the source is even resolved, so a file deleted after it was
    loaded does not turn a repeated call into an error either. ``force_file`` has
    nothing to do with this: it decides whether the *files-table row* may be
    re-registered, and it defaults to ``True`` because a file read by a loader is
    normally one the caller (or ``declare_config``) registered first. Reading again
    on purpose is :func:`reload`'s job.

    What a read guarantees about spelling, and what it does not:

    - one node, one path: a declaration may use either spelling of the root
      (``("DEFAULT", "x")`` and ``("x",)`` are one row, see
      :func:`albuswall.configue.types.fold_root`);
    - **not** which of two duplicate entries survives. The value that wins is
      whatever the reader did with the duplicates (INI keeps the last one it met);
      that is the reader's leniency, not a contract. A config that depends on
      repeating a key is out of scope — spell distinct paths instead.

    A file only ever *fills* the item table; it never seeds it. ``auto_register``
    is the exception and it is off by default: an entry whose path no declaration
    (or earlier row) knows is **skipped** — no row, no value — and the skipped
    paths are reported with one WARNING per file, so a typo in the file is visible
    instead of silently becoming a setting. With ``auto_register=True`` the loader
    registers such a path itself, annotated ``spec.annotation`` (``str`` for INI,
    ``object`` for JSON) and asking ``default`` for its default; that is a plugin
    escape hatch, not the normal shape of a config.
    """
    key = _file_of(source, file)
    if is_file_loaded(namespace, key):
        _log.info(
            "%s: already loaded into namespace %r; left alone (use reload() to "
            "read it again)",
            key, namespace.id,
        )
        return 0
    return _apply_load(
        namespace,
        source,
        format=format,
        file=file,
        annotation=annotation,
        default=default,
        auto_register=auto_register,
        force_file=force_file,
        is_leaf=is_leaf,
    )


def reload(
    namespace: Namespace,
    source: Source,
    *,
    format: Optional[str] = None,
    file: Optional[str] = None,
    annotation: Any = None,
    default: Any = _MISSING,
    auto_register: bool = False,
    force_file: bool = True,
    is_leaf: Optional[LeafPredicate] = None,
) -> int:
    """Read one config file *again*, overwriting what the tables hold.

    :func:`_apply_load` entered **past** the guard, so a file that changed on disk
    (or grew new declarations) is picked up; a file never loaded is simply loaded.
    Rows end ``loaded=True, dirty=False``, like any read, and the spelling rules
    and their limits are :func:`load`'s.

    A re-read applies only the file's own content: a row that vanished from the
    file keeps its old value and its ``loaded`` flag. Nothing guesses "this key was
    removed". ``auto_register`` is :func:`load`'s: off by default, so a key the
    item table does not know is skipped on every read, not only on the first one.
    """
    return _apply_load(
        namespace,
        source,
        format=format,
        file=file,
        annotation=annotation,
        default=default,
        auto_register=auto_register,
        force_file=force_file,
        is_leaf=is_leaf,
    )


def _apply_load(
    namespace: Namespace,
    source: Source,
    *,
    format: Optional[str] = None,
    file: Optional[str] = None,
    annotation: Any = None,
    default: Any = _MISSING,
    auto_register: bool = False,
    force_file: bool = True,
    is_leaf: Optional[LeafPredicate] = None,
) -> int:
    """The read itself, without the already-loaded guard.

    Values are written verbatim — INI yields str, JSON native types — and
    resolution happens on *read* (:func:`albuswall.configue.registry.get_value`),
    so a loader never has to know the declared type. ``Include`` events are
    resolved by the expander before anything is written.

    Expansion stops at the **declared leaves** of the file: a path the item table
    holds as one value gets the whole subtree, so ``db: dict`` turns a JSON object
    or an INI section into one dict row. Only the *structure* is unified — what is
    stored is exactly what the reader wrote.

    A path source becomes its full path through :func:`resolve_path`; the file
    *key* stays ``file or str(source)`` untouched, and is base-free on purpose, so
    this call recomputes the path from the two bases instead of trusting a frozen
    one.

    Every leaf is written through ``registry._write_loaded``, i.e. the row ends
    clean. The file itself is marked loaded at the very end — after the leaves, so a
    read that failed halfway is not remembered as done, and even a read that applied
    nothing is recorded.

    Skipped paths (``auto_register=False`` and the table does not know them) are
    collected and reported once per file, after the read: one WARNING naming the
    file and up to :data:`_SKIPPED_REPORTED` paths, plus a count of the rest. The
    row set is a declaration, so "the file wrote a key nobody declared" is a
    problem to surface, not one to absorb — see :func:`load`.
    """
    resolved = resolve_source(namespace, source)
    file_path = _file_of(source, file)
    # Explicit ``format=`` wins, then what the row already recorded, then the
    # suffix: a ``reload`` of a file read by an explicit format must not silently
    # switch to the suffix's format, and neither may the write-back.
    fmt = format.lower() if format else file_format(
        namespace, file_path, source=resolved,
    )
    spec = _spec_of(fmt)
    ann = annotation if annotation is not None else spec.annotation

    # Taken *before* the first write: the rows this load registers must not move
    # the boundary they are read through.
    stop = _leaf_boundary(_leaf_test(namespace, file_path), is_leaf)
    events = _events(spec, resolved, stop)
    frow = register_file(namespace, file_path, force=force_file)

    # The format is recorded *before* the leaves are written, because the item
    # table spells every path with it (`registry._table_path`); a read that raises
    # puts the row back, so a half-done read leaves the file no more marked than
    # `mark_file_loaded` does — and a later reload may still re-establish it.
    recorded = frow.format
    frow.format = fmt

    applied = 0
    skipped: list[NodeKey] = []
    try:
        for event in events:
            if not isinstance(event, Raw):    # collected before it is delivered
                continue
            for path, value in flatten(event.path, event.value, stop):
                # The row stands for the file from here on: same key, no re-spelling.
                if get_item(namespace, frow, path) is None:
                    if not auto_register:
                        skipped.append(path)
                        continue
                    register_item(
                        namespace,
                        ConfigItem(
                            path=path, file=frow.path, annotation=ann, default=default,
                        ),
                    )
                _write_loaded(namespace, frow, path, value)
                applied += 1
    except BaseException:
        frow.format = recorded             # a read that raised records nothing
        raise

    if skipped:
        _report_skipped(file_path, skipped)
    mark_file_loaded(namespace, frow)               # the reading happened
    return applied


def load_ini(namespace: Namespace, source: Source, **kwargs: Any) -> int:
    kwargs["format"] = "ini"
    return load(namespace, source, **kwargs)


def load_json(namespace: Namespace, source: Source, **kwargs: Any) -> int:
    kwargs["format"] = "json"
    return load(namespace, source, **kwargs)


def reload_ini(namespace: Namespace, source: Source, **kwargs: Any) -> int:
    kwargs["format"] = "ini"
    return reload(namespace, source, **kwargs)


def reload_json(namespace: Namespace, source: Source, **kwargs: Any) -> int:
    kwargs["format"] = "json"
    return reload(namespace, source, **kwargs)
