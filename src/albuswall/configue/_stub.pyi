#
"""Type stub for the public surface of ``albuswall.configue`` (PEP 484).

Never imported at runtime: ``albuswall/configue/__init__.py`` pulls these names only
inside ``if TYPE_CHECKING``, while real values are resolved lazily by
PEP 562 ``__getattr__`` on first access.

Keep in sync with ``albuswall/configue/__init__.py``: ``_TABLE`` and ``__all__``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, NamedTuple

from . import bootstrap as bootstrap
from . import choices as choices
from . import exceptions as exceptions
from . import loader as loader
from . import models as models
from . import registration as registration
from . import registry as registry
from . import resolver as resolver
from . import types as types
from . import writer as writer

# ── types ────────────────────────────────────────────────────────────────
NodeKey = tuple[str, ...]
ItemKey = tuple[int, NodeKey]
ConfigFile = Path | str
Source = str | Path | Iterable[str]
LeafPredicate = Callable[[NodeKey], bool]
ROOT: NodeKey
MAIN_FILE: str
MISSING: Any
DELETED: Any

def node_key(path: str | Iterable[str], sep: str | None = ...) -> NodeKey: ...
def iter_lines(source: Source) -> Iterator[str]: ...
def read_text(source: Source) -> str: ...
def read_ini_events(
    source: Source,
    *,
    root: NodeKey = ...,
    root_name: str = ...,
    section_sep: str = ...,
    key_sep: str | None = ...,
    include_key: str = ...,
    collect_comments: bool = ...,
    strict: bool = ...,
    on_error: Callable[[IniParseError], None] | None = ...,
) -> Iterator[Raw | Include]: ...

# ── models ───────────────────────────────────────────────────────────────
class ConfigItem:
    path: NodeKey
    file: ConfigFile
    annotation: Any
    default: Any
    def __init__(
        self,
        path: NodeKey,
        file: ConfigFile,
        annotation: Any,
        default: Any = ...,
    ) -> None: ...

class ItemState:
    value: Any
    loaded: bool
    dirty: bool
    raw: bool
    text: str | None
    deleted: bool
    def __init__(
        self,
        value: Any = ...,
        loaded: bool = ...,
        dirty: bool = ...,
        raw: bool = ...,
        text: str | None = ...,
        deleted: bool = ...,
    ) -> None: ...

class FileRecord:
    id: int
    path: ConfigFile
    meta: dict[str, Any]
    manual: bool
    absolute: bool
    loaded: bool
    format: str | None
    def __init__(
        self,
        id: int,
        path: ConfigFile,
        meta: dict[str, Any] = ...,
        manual: bool = ...,
        absolute: bool = ...,
        loaded: bool = ...,
        format: str | None = ...,
    ) -> None: ...

class FieldSpec:
    default: Any
    default_factory: Callable
    choices: Any
    def __init__(
        self,
        default: Any = ...,
        default_factory: Callable = ...,
        choices: Any = ...,
    ) -> None: ...
    @property
    def has_default(self) -> bool: ...
    @property
    def has_choices(self) -> bool: ...

def field(
    *,
    default: Any = ...,
    default_factory: Callable = ...,
    choices: Any = ...,
) -> FieldSpec: ...

class Namespace:
    id: int
    files: dict[str, FileRecord]
    config_items: dict[ItemKey, ConfigItem]
    item_states: dict[ItemKey, ItemState]
    file_ids: Any
    base_dir: ConfigFile | None
    main_file: ConfigFile | None
    converters: dict[Any, Any]
    factories: dict[str, Any]
    item_choices: dict[ItemKey, Any]
    def __init__(
        self,
        id: int = ...,
        files: dict[str, FileRecord] = ...,
        config_items: dict[ItemKey, ConfigItem] = ...,
        item_states: dict[ItemKey, ItemState] = ...,
        file_ids: Any = ...,
        base_dir: ConfigFile | None = ...,
        main_file: ConfigFile | None = ...,
        converters: dict[Any, Any] = ...,
        factories: dict[str, Any] = ...,
        item_choices: dict[ItemKey, Any] = ...,
    ) -> None: ...
    def new_file_id(self) -> int: ...
    def clear(self) -> None: ...

# ── reader protocol: what a plugin reader yields ─────────────────────────
class Origin(NamedTuple):
    source: str
    line_no: int | None = ...
    section: str | None = ...

class Raw(NamedTuple):
    path: NodeKey
    value: Any
    origin: Origin
    comment: str | None = ...

class Include(NamedTuple):
    """``@include`` directive: the sections named here are inlined into ``section``."""
    section: NodeKey
    targets: tuple[NodeKey, ...]
    origin: Origin

# ── errors ───────────────────────────────────────────────────────────────
class ConfigueError(Exception): ...
class DeclarationError(ConfigueError, ValueError): ...
class RegistryError(ConfigueError): ...
class ReaderError(ConfigueError, ValueError): ...

class IniParseError(ReaderError):
    line_no: int
    line: str
    reason: str
    src_name: str | None
    def __init__(
        self,
        line_no: int,
        line: str,
        reason: str,
        src_name: str | None = ...,
    ) -> None: ...

class ItemNotRegisteredError(RegistryError, LookupError): ...
class FileNotRegisteredError(RegistryError, LookupError): ...
class FileAlreadyRegisteredError(RegistryError, RuntimeError): ...
class ItemAlreadyRegisteredError(RegistryError, RuntimeError): ...
class FileHasDependentItemsError(RegistryError, RuntimeError): ...

class ItemHasDependentItemsError(RegistryError, RuntimeError):
    file: str
    path: NodeKey
    count: int
    def __init__(self, file: str, path: NodeKey, count: int) -> None: ...

class RedeclarationError(DeclarationError, ItemAlreadyRegisteredError):
    file: str
    path: NodeKey
    reason: str
    def __init__(self, file: str, path: NodeKey, reason: str) -> None: ...

class ItemHasNoValueError(RegistryError, LookupError):
    file: str
    path: NodeKey
    def __init__(self, file: str, path: NodeKey) -> None: ...

class ResolutionError(ConfigueError): ...

class InterpolationError(ResolutionError, ValueError):
    expression: str
    reason: str
    position: int | None
    def __init__(
        self, expression: str, reason: str, position: int | None = ...
    ) -> None: ...

class ReferenceNotFoundError(ResolutionError, LookupError):
    name: str
    def __init__(self, name: str) -> None: ...

class CircularReferenceError(ResolutionError, ValueError):
    chain: tuple[str, ...]
    def __init__(self, chain: tuple[str, ...]) -> None: ...

class ConversionError(ResolutionError, ValueError):
    value: Any
    target: str
    reason: str
    def __init__(self, value: Any, target: str, reason: str) -> None: ...

class FactoryError(ResolutionError, RuntimeError):
    name: str
    reason: str
    def __init__(self, name: str, reason: str) -> None: ...

# ── writing sources back ─────────────────────────────────────────────────
class WriterError(ConfigueError, RuntimeError): ...

class FileWriteError(WriterError, OSError):
    path: str
    reason: str
    def __init__(self, path: str, reason: str) -> None: ...

class FormatNotWritableError(WriterError, ValueError):
    fmt: str
    path: str
    def __init__(self, fmt: str, path: str) -> None: ...

# ── bootstrap: the application's own declarations ────────────────────────
APP_NAME: str
APP_AUTHOR: str | None
CONFIG_FILE_NAME: str
PATH_BUILDERS: tuple[tuple[str, Callable[..., Path]], ...]
SHIPPED_ITEMS: tuple[tuple[NodeKey, str], ...]
STATE_NAMESPACE_NAME: str
CACHE_NAMESPACE_NAME: str
def state_namespace(namespace: object = ...) -> Namespace: ...
def declare_config(
    namespace: Namespace | None = ...,
    *,
    file: ConfigFile = ...,
    main_file: ConfigFile | None = ...,
    app: str | None = ...,
    author: str | None = ...,
    builders: Iterable[tuple[str, Callable[..., Path]]] = ...,
    shipped: Iterable[tuple[NodeKey, str]] = ...,
    ui_file: ConfigFile | None = ...,
    ui_shipped: Iterable[tuple[NodeKey, str]] = ...,
    viewer_keys: Iterable[tuple[str, str]] = ...,
    detail_keys: Iterable[tuple[str, str]] = ...,
    base: ConfigFile | None = ...,
    state: Namespace | None = ...,
    path_overrides: Mapping[str, str | Path] | None = ...,
) -> Namespace: ...

# ── bootstrap: the container wiring (two boot phases) ────────────────────
CONFIG_KEY: str
CONFIGUE_KEY: str
CONFIG_SPEC_KEY: str

class ConfigSpec:
    namespace: Namespace
    cache_namespace: Namespace
    config_file: str
    cache_file: str
    cache_dir: Path

def registry_config(
    container: Any,
    *,
    namespace: Namespace | None = ...,
    config_file_name: ConfigFile = ...,
    config_file: str | Path | None = ...,
    cache_file_name: str | None = ...,
    config_dir: ConfigFile | None = ...,
    cache_dir: ConfigFile | None = ...,
    app: str | None = ...,
    author: str | None = ...,
    builders: Iterable[tuple[str, Callable[..., Path]]] = ...,
    path_overrides: Mapping[str, str | Path] | None = ...,
) -> ConfigSpec: ...
def setup_config(container: Any) -> Configue: ...

# ── registry: namespaces ─────────────────────────────────────────────────
DefaultNamespace: Namespace
def new_namespace(base_dir: ConfigFile | None = ...) -> Namespace: ...
def current_nw_id() -> int: ...

# ── registry: files table ────────────────────────────────────────────────
def register_file(
    namespace: Namespace,
    path: ConfigFile,
    *,
    meta: dict | None = ...,
    force: bool = ...,
    format: str | None = ...,
) -> FileRecord: ...
def get_file(namespace: Namespace, path: ConfigFile) -> FileRecord | None: ...
def unregister_file(
    namespace: Namespace, path: ConfigFile, *, cascade: bool = ...
) -> FileRecord | None: ...

# ── registry: items table ────────────────────────────────────────────────
def register_item(
    namespace: Namespace, item: ConfigItem, *, force: bool = ...
) -> ConfigItem: ...
def get_item(
    namespace: Namespace, file: ConfigFile, path: NodeKey
) -> ConfigItem | None: ...
def require_item(
    namespace: Namespace, file: ConfigFile, path: NodeKey
) -> ConfigItem: ...
def unregister_item(
    namespace: Namespace,
    file: ConfigFile,
    path: NodeKey,
    *,
    cascade: bool = ...,
) -> ConfigItem | None: ...
def items_of(namespace: Namespace, file: ConfigFile) -> dict[NodeKey, ConfigItem]: ...

# ── registry: runtime value / state ──────────────────────────────────────
def get_value(namespace: Namespace, file: ConfigFile, path: NodeKey) -> Any: ...
def get_raw(namespace: Namespace, file: ConfigFile, path: NodeKey) -> Any: ...
def require_value(namespace: Namespace, file: ConfigFile, path: NodeKey) -> Any: ...
def set_value(
    namespace: Namespace, file: ConfigFile, path: NodeKey, value: Any
) -> None: ...
def set_text(
    namespace: Namespace, file: ConfigFile, path: NodeKey, text: str
) -> None: ...
def delete_value(
    namespace: Namespace, file: ConfigFile, path: NodeKey
) -> None: ...
def is_file_loaded(namespace: Namespace, file: ConfigFile) -> bool: ...
def is_loaded(namespace: Namespace, file: ConfigFile, path: NodeKey) -> bool: ...
def is_dirty(namespace: Namespace, file: ConfigFile, path: NodeKey) -> bool: ...
def is_raw(namespace: Namespace, file: ConfigFile, path: NodeKey) -> bool: ...
def is_deleted(namespace: Namespace, file: ConfigFile, path: NodeKey) -> bool: ...
def mark_file_loaded(namespace: Namespace, file: ConfigFile) -> bool: ...
def iter_dirty(
    namespace: Namespace, file: ConfigFile | None = ...
) -> Iterator[tuple[ConfigItem, Any]]: ...
def clear_dirty(
    namespace: Namespace,
    file: ConfigFile | None = ...,
    *,
    paths: Iterable[NodeKey] | None = ...,
) -> int: ...

# ── registry: bulk reads / leaf test ─────────────────────────────────────
def iter_all(
    namespace: Namespace, file: ConfigFile | None = ...
) -> Iterator[tuple[ConfigItem, Any, bool]]: ...
def iter_unloaded(
    namespace: Namespace, file: ConfigFile | None = ...
) -> Iterator[ConfigItem]: ...
def known_paths(namespace: Namespace, file: ConfigFile) -> set[NodeKey]: ...
def declared_leaves(namespace: Namespace, file: ConfigFile) -> set[NodeKey]: ...

# ── decorator ────────────────────────────────────────────────────────────
# The decorated class is also given three classmethods (types cannot express the
# injection, so they are documented instead):
#   current(name, default=None) -> Any   # dict.get semantics: no error for an
#                                        # unknown name, and none for a declared
#                                        # field that holds no value yet
#   require(name) -> Any                 # strict read: ItemNotRegisteredError
#                                        # when unknown, ItemHasNoValueError when
#                                        # the field has no value
#   set_current(name, value) -> None     # writes the registry slot
#
# Reading a field off an instance (``Cls().field``) uses ``require``: a config
# field reads like an ordinary attribute, so an unset field raises instead of
# yielding None.
#
# Sharing: a field of a second declaration of the same (file, path) points at the
# same ConfigItem — one row, one value — and adopts it: a default the row already
# carries (frozen by the first declaration, or registered by a loader /
# ``setup_config``) makes the field optional here too, and a slot that already
# holds a value needs no argument at ``Cls()``. Required means *an empty slot*:
# no default on the row and no value read into it. Annotation comparison tolerates
# a string forward reference (``"Path"`` vs ``pathlib.Path``).
#
# The dunders behind that (__init__ / __repr__ / __eq__ / __hash__ /
# __setattr__ / __getattribute__) follow one rule: each is injected only when
# the class does not already define its own, so a hand-written one always wins
# (a hand-written __getattribute__ turns the instance field routing off; use
# current / require then).
def configclass(
    file: ConfigFile,
    path: NodeKey | str,
    namespace: Namespace | None = ...,
    *,
    reset_runtime: bool = ...,
) -> Callable[[type], type]: ...

# ── loader ───────────────────────────────────────────────────────────────
def as_base_dir(value: Any) -> Path | None: ...
def file_format(
    namespace: Namespace, file: ConfigFile, *, source: Source | None = ...
) -> str: ...
def base_dir_of(namespace: Namespace) -> Path | None: ...
def set_base_dir(base_dir: Any) -> Path | None: ...
def resolve_source(namespace: Namespace, source: Source) -> Source: ...
def resolve_path(
    source: ConfigFile,
    namespace: Namespace | None = ...,
    default_base: Any = ...,
) -> Path: ...
def set_file_path(file: ConfigFile, path: Any) -> Path: ...
def clear_file_path(file: ConfigFile) -> None: ...
def file_path_of(file: ConfigFile) -> Path | None: ...
def register_reader(
    name: str,
    reader: Callable[..., Iterator[Raw | Include]],
    *,
    suffixes: tuple[str, ...] = ...,
    annotation: Any = ...,
    references: bool = ...,
    flat: bool = ...,
    normalize_path: Callable[[NodeKey], NodeKey] = ...,
) -> None: ...
def unregister_reader(name: str) -> bool: ...
def load(
    namespace: Namespace,
    source: Source,
    *,
    format: str | None = ...,
    file: str | None = ...,
    annotation: Any = ...,
    default: Any = ...,
    auto_register: bool = ...,
    force_file: bool = ...,
    is_leaf: LeafPredicate | None = ...,
) -> int: ...
def load_ini(namespace: Namespace, source: Source, **kwargs: Any) -> int: ...
def load_json(namespace: Namespace, source: Source, **kwargs: Any) -> int: ...

# ── writer: the change set back to the file ──────────────────────────────
#: ``writer(entries, *, base: str) -> str``: the whole new text of one file.
Writer = Callable[..., str]

def register_writer(
    name: str, writer: Writer, *, flat: bool = ...
) -> None: ...
def unregister_writer(name: str) -> bool: ...
def flush(namespace: Namespace, file: ConfigFile) -> int: ...
def reload(
    namespace: Namespace,
    source: Source,
    *,
    format: str | None = ...,
    file: str | None = ...,
    annotation: Any = ...,
    default: Any = ...,
    auto_register: bool = ...,
    force_file: bool = ...,
    is_leaf: LeafPredicate | None = ...,
) -> int: ...
def reload_ini(namespace: Namespace, source: Source, **kwargs: Any) -> int: ...
def reload_json(namespace: Namespace, source: Source, **kwargs: Any) -> int: ...

# ── resolver: interpolate, then convert ──────────────────────────────────
BUILTIN_CONVERTERS: Mapping[Any, Callable[[Any], Any]]
def interpolate(
    template: str,
    context: Mapping[str, Any] | Iterable[Mapping[str, Any]] | None = ...,
    *,
    sep: str | Iterable[str] = ...,
) -> str: ...
def convert(
    namespace: Namespace,
    value: Any,
    target: Any = ...,
    *,
    separator: str = ...,
) -> Any: ...
def register_converter(
    namespace: Namespace, target: Any, converter: Callable[[Any], Any]
) -> None: ...
def unregister_converter(namespace: Namespace, target: Any) -> bool: ...
def register_factory(
    namespace: Namespace, name: str, factory: Callable[..., Any]
) -> None: ...
def unregister_factory(namespace: Namespace, name: str) -> bool: ...

# ── choices: the candidates a chooser may offer for one item ────────────
#: ``provider() -> Iterable[candidate]``: asked again on every read.
ChoiceProvider = Callable[[], Iterable[Any]]

def register_choices(
    namespace: Namespace, file: ConfigFile, path: NodeKey, choices: Any
) -> Any: ...
def unregister_choices(
    namespace: Namespace, file: ConfigFile, path: NodeKey
) -> bool: ...
def declared_choices(
    namespace: Namespace, file: ConfigFile, path: NodeKey
) -> Any: ...
def get_choices(
    namespace: Namespace, file: ConfigFile, path: NodeKey
) -> tuple[Any, ...] | None: ...

# ── registration: a parse type declared, installed and withdrawn ────────
class Format:
    name: str
    reader: Callable[..., Iterator[Raw | Include]]
    suffixes: tuple[str, ...]
    annotation: Any
    references: bool
    flat: bool
    normalize_path: Callable[[NodeKey], NodeKey]
    writer: Writer | None
    writer_flat: bool
    def __init__(
        self,
        name: str,
        reader: Callable[..., Iterator[Raw | Include]],
        suffixes: tuple[str, ...] = ...,
        annotation: Any = ...,
        references: bool = ...,
        flat: bool = ...,
        normalize_path: Callable[[NodeKey], NodeKey] = ...,
        writer: Writer | None = ...,
        writer_flat: bool = ...,
    ) -> None: ...

def register_format(format: Format) -> Format: ...
def unregister_format(name: str) -> bool: ...
def registered_formats() -> dict[str, Format]: ...

# ── facade ───────────────────────────────────────────────────────────────
DEFAULT_NAMESPACE_NAME: str
NAMESPACE_MODIFIER_PREFIX: str

#: ``report(namespace_label, file_key, exc)`` for a file that could not be read.
LoadErrorReporter = Callable[[str, str, BaseException], None]

class Configue:
    def __init__(
        self,
        namespaces: Any = ...,
        *,
        base_dir: ConfigFile | None = ...,
    ) -> None: ...
    @property
    def namespaces(self) -> dict[str, Namespace]: ...
    def get_namespace(self, ref: Namespace | str) -> Namespace: ...
    def new_namespace(
        self,
        new_ns: Namespace | None = ...,
        name: str | None = ...,
        *,
        base_dir: ConfigFile | None = ...,
    ) -> Namespace: ...
    def load(
        self,
        namespaces: Any = ...,
        *,
        force_file: bool = ...,
        on_error: LoadErrorReporter | None = ...,
        **loader_kwargs: Any,
    ) -> dict[str, int]: ...
    def flush(
        self,
        namespaces: Any = ...,
        *,
        on_error: LoadErrorReporter | None = ...,
    ) -> dict[str, int]: ...
    def reload(
        self,
        namespaces: Any = ...,
        *,
        force_file: bool = ...,
        on_error: LoadErrorReporter | None = ...,
        **loader_kwargs: Any,
    ) -> dict[str, int]: ...
    def __contains__(self, ref: object) -> bool: ...
    def __len__(self) -> int: ...
    def __iter__(self) -> Iterator[str]: ...

