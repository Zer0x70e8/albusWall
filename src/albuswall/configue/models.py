# models: rows of the registry tables.

from __future__ import annotations

import datetime
import decimal
import fractions
import types
import uuid
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any, Callable, Optional

from albuswall.utils.count import IdCounter

from .resolver._convert import BUILTIN_CONVERTERS
from .types import _MISSING, ConfigFile, ItemKey, NodeKey

__all__ = [
    "ConfigItem",
    "Defaults",
    "DEFAULTS",
    "ItemState",
    "FileRecord",
    "FieldSpec",
    "Namespace",
    "field",
    "normalize_choices",
    "snapshot",
]

#: Values needing no copy, so a declaration does not pay for one. A ``tuple`` is
#: deliberately absent: immutable itself, it may still hold mutables.
IMMUTABLE_TYPES = (
    int,
    float,
    complex,
    bool,
    str,
    bytes,
    frozenset,
    range,
    type(None),
    type(...),
    type(NotImplemented),
    decimal.Decimal,
    fractions.Fraction,
    datetime.date,
    datetime.time,
    datetime.datetime,
    datetime.timedelta,
    datetime.tzinfo,
    uuid.UUID,
    types.MappingProxyType,   # read-only, and deepcopy cannot rebuild it
)

#: Namespace id sequence, global. DefaultNamespace stays out of it (id == -1).
_ns_ids = IdCounter()


def _fresh_converters() -> dict[Any, Callable[[Any], Any]]:
    """A namespace's own copy of :data:`BUILTIN_CONVERTERS` (never shared)."""
    return dict(BUILTIN_CONVERTERS)


def snapshot(value: Any) -> Any:
    """Detached copy, so callers mutating the original cannot reach the registry."""
    if isinstance(value, IMMUTABLE_TYPES) or value is _MISSING:
        return value
    return deepcopy(value)


def normalize_choices(choices: Any) -> Any:
    """One candidate source in the shape the tables store: provider, tuple, MISSING.

    The single implementation of the ``choices`` contract, so a spec and a
    :func:`albuswall.configue.register_choices` call cannot disagree:

    ==================  ====================================================
    ``MISSING``/``None``  nothing declared → :data:`_MISSING`
    callable            kept as it is: a **provider**, asked again on every read
    any other iterable  frozen into a ``tuple`` here (a *static* candidate list)
    ==================  ====================================================

    A ``str`` / ``bytes`` / ``bytearray`` is refused rather than read as a
    sequence of characters. ``choices="en_US"`` almost certainly means *one*
    candidate, and a declaration silently split into five would only be noticed by
    a dropdown nobody can choose from; write ``("en_US",)`` for one candidate.
    Nothing here evaluates a provider — a candidate set is only answered when it
    is asked for (see :func:`albuswall.configue.get_choices`).
    """
    if choices is _MISSING or choices is None:
        return _MISSING
    if callable(choices):
        return choices
    if isinstance(choices, (str, bytes, bytearray)):
        raise TypeError(
            "choices must be a provider or a sequence of candidates, got "
            f"{choices!r}: write ({choices!r},) for a single candidate"
        )
    if not isinstance(choices, Iterable):
        raise TypeError(
            "choices must be a provider (callable) or an iterable of candidates, "
            f"got {type(choices).__name__}"
        )
    return tuple(choices)


def new_namespace_id() -> int:
    """Next namespace id."""
    return _ns_ids.issue()


def current_namespace_id() -> int:
    """Last issued namespace id."""
    return _ns_ids.current


@dataclass(frozen=True, slots=True)
class ConfigItem:
    """Row of the items table (static declaration).

    :path: node only, in the one spelling the file's format folds it to
        (:func:`albuswall.configue.types.fold_root`), so declaring a node by any
        of the format's spellings lands on one row.
    :file: owning file, normalized key.
    :annotation: declared type.
    :default: declared default, stored as a snapshot.
    """
    path: NodeKey
    file: ConfigFile
    annotation: Any
    default: Any = _MISSING


@dataclass(slots=True)
class ItemState:
    """Runtime state of one row, created lazily; the single truth of its flags.

    Six facts, and three *answers* for the row's content — a value, a text, or
    "not in the file", never two at once (``text is not None`` implies ``raw``,
    ``deleted`` implies neither, and all of them are written by the one
    implementation, ``registry._write``, so setting one clears the others):

    ==================  =========================================================
    no content          ``value is _MISSING`` and ``text is None``: the row reads
                        as ``ConfigItem.default``
    value               a loader mirrored the file, or a caller wrote a value;
                        the reader converts it to ``ConfigItem.annotation``
    text (``raw``)      a caller wrote *text* (``registry.set_text``): the reader
                        interpolates it and applies **no** conversion, and the
                        write-back puts that exact text in the file
    deleted             a caller asked for the entry to be **removed**
                        (``registry.delete_value``): the write-back deletes the
                        entry from the file, and the row reads as its default
    ==================  =========================================================

    :value: the value channel; _MISSING means "no value" (falls back to
        ``ConfigItem.default``) and is also what a text write leaves behind
    :loaded: whether the loader wrote it at least once
    :dirty: whether a *caller* wrote it and the file was not written back yet.
        A change set, not a diff: re-writing the same content keeps it set, and a
        loader write clears it.
    :raw: the row is in text mode: the content is ``text`` and must not be
        converted to the declared annotation. False for every row written through
        ``set_value`` or mirrored from a file.
    :text: the content of a text-mode row, and literally the text the writer puts
        in the file (untouched by interpolation — templates are never baked).
        ``None`` = the value channel, which the writer renders itself.
    :deleted: the row must not be in the file: a caller asked for its entry to be
        removed (``registry.delete_value``). It is a *content* answer like the
        other two channels — the row itself stays declared, so it reads as its
        ``ConfigItem.default`` again — while ``dirty`` is what says the removal has
        not reached the disk yet. Clearing it (any value write, or a loader
        mirroring the file) makes the row ordinary again.
    """
    value: Any = _MISSING
    loaded: bool = False
    dirty: bool = False
    raw: bool = False
    text: Optional[str] = None
    deleted: bool = False


@dataclass
class FileRecord:
    """Row of the files table; items are partitioned by its id.

    :path: the normalized key. Its own shape decides how it is read: a relative
        key is joined to the base dir, an absolute key is its own mode.
    :absolute: whether the key is absolute; such a row is never re-based.
    :manual: whether an explicit caller named this file. Only explicit rows are
        loaded by :class:`albuswall.configue.configue.Configue`.
    :loaded: whether this file has been read. On the row, not on the items,
        because a file may be read with nothing applied (empty, or every key
        filtered out).
    :format: the parse type this file is read *and written* as, once something
        knew it — a ``format=`` argument, or a declaration
        (:func:`albuswall.configue.registry.register_file`). ``None`` means
        "nobody said", and the suffix decides. Recorded here because the two sides
        of a read-modify-write must not disagree: a suffix is a guess, and this is
        what the last guess actually was (see
        :func:`albuswall.configue.loader.file_format`).
    """
    id: int
    path: str                 # normalized key, unique (``registry._file_key``)
    meta: dict[str, Any] = dc_field(default_factory=dict)
    manual: bool = False
    absolute: bool = False
    loaded: bool = False      # runtime: the file has been read
    format: str | None = None # the format it is read and written as, when known


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Declaration metadata of one class field; derives ConfigItem rows.

    Mirrors ``dataclasses.field``: ``default`` and ``default_factory`` are
    exclusive, and the factory is called once at declaration time. The name-keyed
    factories of :func:`albuswall.configue.register_factory` are *not* a
    declaration concept; they are reached at value resolution.

    :default: bare default
    :default_factory: called once when the declaration is processed
    :choices: where this field's **candidates** come from — the answers a chooser
        (a settings page's dropdown, a CLI's ``choices=``) may offer for the value.
        :data:`_MISSING` (the default) means the declaration names none. Two forms,
        normalized by :func:`normalize_choices`:

        - a **provider** — ``provider() -> Iterable[candidate]``, called *every*
          time the candidates are asked for, so a set that only exists at run time
          (the plugins that registered an implementation, the files a directory
          happens to hold) is never frozen at declaration time;
        - a **static** sequence of candidates, frozen into a ``tuple`` here.

        The source itself is stored on the *item*, in the namespace's own table
        (:attr:`Namespace.item_choices`), through
        :func:`albuswall.configue.register_choices` — so it can be installed,
        replaced or withdrawn *after* the declaration by whoever owns the
        candidates, and read back with :func:`albuswall.configue.get_choices`.
        Candidates are a **hint for choosers**, never a validation rule: the
        configurator still reads and writes any value the annotation converts.
    """
    default: Any = _MISSING
    default_factory: Callable = _MISSING
    choices: Any = _MISSING

    def __post_init__(self) -> None:
        if self.default is not _MISSING and self.default_factory is not _MISSING:
            raise ValueError(
                "cannot specify both 'default' and 'default_factory'"
            )
        factory = self.default_factory
        # ``choices`` is normalized here (once), so every reader of the spec sees
        # one shape; ``object.__setattr__`` because the spec is frozen.
        object.__setattr__(self, "choices", normalize_choices(self.choices))
        if factory is _MISSING or callable(factory):
            return
        raise TypeError(
            f"default_factory must be callable, got {factory!r}"
        )

    @property
    def has_default(self) -> bool:
        return self.default is not _MISSING or self.default_factory is not _MISSING

    @property
    def has_choices(self) -> bool:
        """Whether the declaration names a candidate source at all."""
        return self.choices is not _MISSING


def field(
        *,
        default: Any = _MISSING,
        default_factory: Any = _MISSING,
        choices: Any = _MISSING,
) -> FieldSpec:
    """dataclass-style field declaration; one spec per class field.

    Every argument is taken as given: ``FieldSpec`` validates them, so a
    non-callable factory is a ``TypeError`` here rather than a type error, and
    ``choices`` is normalized there (:func:`normalize_choices`).
    """
    return FieldSpec(
        default=default, default_factory=default_factory, choices=choices)


@dataclass(slots=True)
class Namespace:
    """One library instance: files / items / states, plus its own id sequences.

    :id: -1 for DefaultNamespace, which takes no id.
    :base_dir: base relative file sources are read from — *only* a base: the full
        path comes from :func:`albuswall.configue.loader.resolve_path`, which
        ranks the registered spelling first, then this, then
        ``Defaults.base_dir``.
    :main_file: file whose items are also the namespace-wide ``${name}`` fallback
        layer; ``None`` falls back to :data:`albuswall.configue.types.MAIN_FILE`.
    :converters: target -> converter, owned here so one library's registrations
        cannot leak into another's.
    :factories: name -> factory, same ownership rule.
    :item_choices: item key -> where that item's **candidates** come from (a
        provider, or a tuple of values), as :func:`normalize_choices` stores them.
        Owned here for the same reason as the two tables above: two libraries must
        never see each other's candidate lists. It is *not* part of the item row:
        candidates are a hint for the choosers of a value, not a fact about the
        value, so they can be installed or withdrawn after the declaration without
        touching the row or its runtime state (see
        :mod:`albuswall.configue.choices`).
    """
    id: int = -1
    files: dict[str, FileRecord] = dc_field(default_factory=dict)
    config_items: dict[ItemKey, ConfigItem] = dc_field(default_factory=dict)
    item_states: dict[ItemKey, ItemState] = dc_field(default_factory=dict)
    file_ids: IdCounter = dc_field(default_factory=IdCounter)
    base_dir: ConfigFile | None = None
    main_file: ConfigFile | None = None
    converters: dict[Any, Callable[[Any], Any]] = dc_field(
        default_factory=_fresh_converters
    )
    factories: dict[str, Callable[..., Any]] = dc_field(default_factory=dict)
    item_choices: dict[ItemKey, Any] = dc_field(default_factory=dict)

    def new_file_id(self) -> int:
        """Next file id of this namespace."""
        return self.file_ids.issue()

    def clear(self) -> None:
        """Drop all rows and restart the file id sequence.

        ``id`` / ``base_dir`` / ``main_file`` are kept: they describe the library,
        not a row of it, and re-declaring them is ``declare_config``'s job.
        """
        self.files.clear()
        self.config_items.clear()
        self.item_states.clear()
        self.item_choices.clear()
        self.file_ids = IdCounter()
        self.converters = _fresh_converters()
        self.factories.clear()


@dataclass(slots=True)
class Defaults:
    """The two process-wide defaults no single namespace owns.

    :base_dir: default base dir of
        :func:`albuswall.configue.loader.resolve_path`, for namespaces that name
        none. ``None`` / blank mean "no default", and that is the starting state;
        :func:`albuswall.configue.bootstrap.declare_config` makes it the platform
        **config** directory. Step to it with
        :func:`albuswall.configue.loader.set_base_dir`, read it through
        :func:`albuswall.configue.loader.base_dir_of`.
    :state_namespace: the application's state namespace, created on first use by
        :func:`albuswall.configue.bootstrap.state_namespace`.
    :file_paths: per-file **location** overrides, ``{files-table key: full path}``
        (:func:`albuswall.utils.normalize.normalize_path` spelling on the
        key side). Normally a key is base-free and the base dir decides where the
        file is read (see :func:`albuswall.configue._path._full_path`); a key
        listed here is read and written at exactly that path instead. That is what
        a "use this config file" command-line switch needs: the file keeps the
        identity ``config.ini`` — so every ``@configclass(file="config.ini")``
        declaration still matches — while its location is somewhere else. Step to
        it with :func:`albuswall.configue.loader.set_file_path`, read it through
        :func:`albuswall.configue.loader.file_path_of`, drop it with
        :func:`albuswall.configue.loader.clear_file_path`.
    """

    base_dir: ConfigFile | None = None
    state_namespace: Namespace | None = None
    file_paths: dict[str, Path] = dc_field(default_factory=dict)

    def clear(self) -> None:
        """Drop all three defaults: a fresh process state."""
        self.base_dir = None
        self.state_namespace = None
        self.file_paths.clear()


#: The one process-wide defaults row. Reachable through the verbs that own each
#: field, and imported directly only to reset it.
DEFAULTS = Defaults()
