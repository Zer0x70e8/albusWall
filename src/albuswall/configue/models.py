# models: rows of the registry tables.

from __future__ import annotations

import datetime
import decimal
import fractions
import types
import uuid
from copy import deepcopy
from dataclasses import dataclass, field as dc_field
from typing import Any, Callable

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

    Three orthogonal facts, four states: no value; value from the file; value
    from the file but changed; value that only exists in memory.

    :value: current value; _MISSING falls back to ConfigItem.default
    :loaded: whether the loader wrote it at least once
    :dirty: whether a *caller* wrote it and the file was not written back yet.
        A change set, not a diff: re-writing the same value keeps it set, and a
        loader write clears it.
    """
    value: Any = _MISSING
    loaded: bool = False
    dirty: bool = False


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
    """
    id: int
    path: ConfigFile          # normalized, unique
    meta: dict[str, Any] = dc_field(default_factory=dict)
    manual: bool = False
    absolute: bool = False
    loaded: bool = False      # runtime: the file has been read


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Declaration metadata of one class field; derives ConfigItem rows.

    Mirrors ``dataclasses.field``: ``default`` and ``default_factory`` are
    exclusive, and the factory is called once at declaration time. The name-keyed
    factories of :func:`albuswall.configue.register_factory` are *not* a
    declaration concept; they are reached at value resolution.

    :default: bare default
    :default_factory: called once when the declaration is processed
    """
    default: Any = _MISSING
    default_factory: Callable = _MISSING

    def __post_init__(self) -> None:
        if self.default is not _MISSING and self.default_factory is not _MISSING:
            raise ValueError(
                "cannot specify both 'default' and 'default_factory'"
            )
        factory = self.default_factory
        if factory is _MISSING or callable(factory):
            return
        raise TypeError(
            f"default_factory must be callable, got {factory!r}"
        )

    @property
    def has_default(self) -> bool:
        return self.default is not _MISSING or self.default_factory is not _MISSING


def field(*, default=_MISSING, default_factory=_MISSING) -> FieldSpec:
    """dataclass-style field declaration; one spec per class field."""
    return FieldSpec(default=default, default_factory=default_factory)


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
    """

    base_dir: ConfigFile | None = None
    state_namespace: Namespace | None = None

    def clear(self) -> None:
        """Drop both defaults: a fresh process state."""
        self.base_dir = None
        self.state_namespace = None


#: The one process-wide defaults row. Reachable through the verbs that own each
#: field, and imported directly only to reset it.
DEFAULTS = Defaults()
