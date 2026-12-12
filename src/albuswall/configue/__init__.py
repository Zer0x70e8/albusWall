# configue: declarative config registry plus loaders.

"""``import albuswall.configue`` imports no submodule; it only builds a name table
(``_TABLE``) and resolves names lazily through PEP 562 ``__getattr__``.

That laziness is an **internal optimization, not a contract**: it keeps a bare
import cheap, and the test suite pins its current shape, but no caller may depend
on "no submodule is imported". Every package-wide sentinel lives in ``types``, and
the lazy cache uses its own ``_resolved`` flag, so nothing needs importing up front
today.

The value is fetched by ``_LazyExport``, a real descriptor, so it also works as a
lazy class attribute::

    class App:
        DB = _LazyExport("albuswall.configue.registry", "DefaultNamespace")

Module objects do not follow the descriptor protocol, so module-level names go
through ``__getattr__``.

Convention: adding or renaming a public name means touching ``_TABLE`` and
``__all__`` (and ``_stub.pyi``, which the tests keep in sync).
"""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:                        # static view only; never executed
    from ._stub import (
        DEFAULT_NAMESPACE_NAME,
        MAIN_FILE,
        NAMESPACE_MODIFIER_PREFIX,
        MISSING,
        DELETED,
        ROOT,
        CACHE_NAMESPACE_NAME,
        ChoiceProvider,
        CONFIG_FILE_NAME,
        CONFIG_KEY,
        CONFIG_SPEC_KEY,
        CONFIGUE_KEY,
        CircularReferenceError,
        ConfigFile,
        ConfigItem,
        ConfigSpec,
        Configue,
        ConfigueError,
        ConversionError,
        DeclarationError,
        DefaultNamespace,
        FactoryError,
        FileWriteError,
        FieldSpec,
        Format,
        FormatNotWritableError,
        FileAlreadyRegisteredError,
        FileHasDependentItemsError,
        FileNotRegisteredError,
        FileRecord,
        Include,
        IniParseError,
        InterpolationError,
        ItemAlreadyRegisteredError,
        ItemHasDependentItemsError,
        ItemHasNoValueError,
        ItemKey,
        ItemNotRegisteredError,
        ItemState,
        LeafPredicate,
        LoadErrorReporter,
        Namespace,
        Origin,
        Raw,
        ReaderError,
        RedeclarationError,
        ReferenceNotFoundError,
        RegistryError,
        ResolutionError,
        Source,
        NodeKey,
        clear_dirty,
        configclass,
        delete_value,
        convert,
        current_nw_id,
        field,
        declare_config,
        declared_choices,
        declared_leaves,
        flush,
        get_choices,
        get_file,
        get_item,
        get_raw,
        get_value,
        interpolate,
        is_deleted,
        is_dirty,
        is_file_loaded,
        is_loaded,
        is_raw,
        items_of,
        iter_all,
        iter_dirty,
        iter_lines,
        iter_unloaded,
        known_paths,
        load,
        load_ini,
        load_json,
        mark_file_loaded,
        new_namespace,
        node_key,
        read_ini_events,
        read_text,
        register_choices,
        register_converter,
        register_factory,
        register_file,
        register_format,
        register_item,
        register_reader,
        register_writer,
        registered_formats,
        registry_config,
        reload,
        reload_ini,
        reload_json,
        resolve_path,
        require_item,
        require_value,
        set_text,
        set_value,
        setup_config,
        state_namespace,
        unregister_choices,
        unregister_converter,
        unregister_factory,
        unregister_file,
        unregister_format,
        unregister_item,
        unregister_reader,
        unregister_writer,
        APP_AUTHOR,
        APP_NAME,
        BUILTIN_CONVERTERS,
        PATH_BUILDERS,
        SHIPPED_ITEMS,
        STATE_NAMESPACE_NAME,
        Writer,
        WriterError,
        as_base_dir,
        base_dir_of,
        file_format,
        resolve_source,
        set_base_dir,
        set_file_path,
        clear_file_path,
        file_path_of,
    )

__all__ = [
    # facade
    "Configue",
    "DEFAULT_NAMESPACE_NAME",
    "NAMESPACE_MODIFIER_PREFIX",
    "LoadErrorReporter",
    # bootstrap: the application's own declarations
    "declare_config",
    "state_namespace",
    "APP_NAME",
    "APP_AUTHOR",
    "CONFIG_FILE_NAME",
    "PATH_BUILDERS",
    "SHIPPED_ITEMS",
    "STATE_NAMESPACE_NAME",
    "CACHE_NAMESPACE_NAME",
    # bootstrap: the container wiring (two boot phases)
    "registry_config",
    "setup_config",
    "ConfigSpec",
    "CONFIG_KEY",
    "CONFIGUE_KEY",
    "CONFIG_SPEC_KEY",
    # decorator / field declaration
    "configclass",
    "field",
    "FieldSpec",
    # namespaces and table rows
    "Namespace",
    "DefaultNamespace",
    "new_namespace",
    "current_nw_id",
    "ConfigItem",
    "FileRecord",
    "ItemState",
    # files table
    "register_file",
    "unregister_file",
    "get_file",
    # items table
    "register_item",
    "get_item",
    "unregister_item",
    "require_item",
    "items_of",
    # runtime value / load flag / write-back change set
    "get_value",
    "get_raw",
    "require_value",
    "set_value",
    "set_text",
    "delete_value",
    "is_file_loaded",
    "is_loaded",
    "is_dirty",
    "is_raw",
    "is_deleted",
    "mark_file_loaded",
    "iter_dirty",
    "clear_dirty",
    # bulk reads / leaf test
    "iter_all",
    "iter_unloaded",
    "known_paths",
    "declared_leaves",
    # loaders
    "load",
    "load_ini",
    "load_json",
    "register_reader",
    "unregister_reader",
    "file_format",
    # writers: the change set back to the file
    "flush",
    "register_writer",
    "unregister_writer",
    "Writer",
    "reload",
    "reload_ini",
    "reload_json",
    # the one path resolver: key -> full path (three base truths)
    "resolve_path",
    "resolve_source",
    # the base dir every relative source is read through
    "as_base_dir",
    "base_dir_of",
    "set_base_dir",
    # a key pinned to an explicit location (``--config <file>``)
    "set_file_path",
    "clear_file_path",
    "file_path_of",
    # value resolution: interpolate, then convert
    "interpolate",
    "convert",
    "register_converter",
    "unregister_converter",
    "register_factory",
    "unregister_factory",
    "BUILTIN_CONVERTERS",
    # candidates: where the answers a chooser offers come from
    "ChoiceProvider",
    "register_choices",
    "unregister_choices",
    "declared_choices",
    "get_choices",
    # parse types: one declaration, one install verb, one way back out
    "Format",
    "register_format",
    "unregister_format",
    "registered_formats",
    # reader protocol, for plugin readers
    "Raw",
    "Include",
    "Origin",
    "read_ini_events",
    "read_text",
    "iter_lines",
    "node_key",
    # errors
    "ConfigueError",
    "DeclarationError",
    "RedeclarationError",
    "RegistryError",
    "ReaderError",
    "IniParseError",
    "ItemNotRegisteredError",
    "FileNotRegisteredError",
    "FileAlreadyRegisteredError",
    "ItemAlreadyRegisteredError",
    "FileHasDependentItemsError",
    "ItemHasDependentItemsError",
    "ItemHasNoValueError",
    "ResolutionError",
    "InterpolationError",
    "ReferenceNotFoundError",
    "CircularReferenceError",
    "ConversionError",
    "FactoryError",
    "WriterError",
    "FileWriteError",
    "FormatNotWritableError",
    # types and sentinel
    "ConfigFile",
    "NodeKey",
    "ItemKey",
    "Source",
    "LeafPredicate",
    "ROOT",
    "MAIN_FILE",
    "MISSING",
    "DELETED",
]

#: public name -> (submodule, attribute); attribute None means the submodule itself.
_TABLE: dict[str, tuple[str, str | None]] = {
    # ── submodules, lazily exposed so ``albuswall.configue.xxx`` keeps working ──
    "types": ("types", None),
    "models": ("models", None),
    "registry": ("registry", None),      # tables: the module that owns them
    "loader": ("loader", None),
    "registration": ("registration", None),
    "choices": ("choices", None),
    "writer": ("writer", None),
    "decorator": ("decorator", None),
    "resolver": ("resolver", None),
    "exceptions": ("exceptions", None),
    "configue": ("configue", None),
    "bootstrap": ("bootstrap", None),
    # ── types ──
    "ConfigFile": ("types", "ConfigFile"),
    "NodeKey": ("types", "NodeKey"),
    "ItemKey": ("types", "ItemKey"),
    "Source": ("types", "Source"),
    "LeafPredicate": ("types", "LeafPredicate"),
    "ROOT": ("types", "ROOT"),
    "MAIN_FILE": ("types", "MAIN_FILE"),
    "MISSING": ("types", "MISSING"),
    "DELETED": ("types", "DELETED"),
    "node_key": ("types", "node_key"),
    # ── plugin reader protocol and helpers ──
    "Raw": ("_reader.events", "Raw"),
    "Include": ("_reader.events", "Include"),
    "Origin": ("_reader.events", "Origin"),
    "read_ini_events": ("_reader.ini", "read_ini_events"),
    "read_text": ("_reader.source", "read_text"),
    "iter_lines": ("_reader.source", "iter_lines"),
    # ── exceptions ──
    "ConfigueError": ("exceptions", "ConfigueError"),
    "DeclarationError": ("exceptions", "DeclarationError"),
    "RedeclarationError": ("exceptions", "RedeclarationError"),
    "RegistryError": ("exceptions", "RegistryError"),
    "ReaderError": ("exceptions", "ReaderError"),
    "IniParseError": ("exceptions", "IniParseError"),
    "ItemNotRegisteredError": ("exceptions", "ItemNotRegisteredError"),
    "FileNotRegisteredError": ("exceptions", "FileNotRegisteredError"),
    "FileAlreadyRegisteredError": ("exceptions", "FileAlreadyRegisteredError"),
    "ItemAlreadyRegisteredError": ("exceptions", "ItemAlreadyRegisteredError"),
    "FileHasDependentItemsError": ("exceptions", "FileHasDependentItemsError"),
    "ItemHasDependentItemsError": ("exceptions", "ItemHasDependentItemsError"),
    "ItemHasNoValueError": ("exceptions", "ItemHasNoValueError"),
    "ResolutionError": ("exceptions", "ResolutionError"),
    "InterpolationError": ("exceptions", "InterpolationError"),
    "ReferenceNotFoundError": ("exceptions", "ReferenceNotFoundError"),
    "CircularReferenceError": ("exceptions", "CircularReferenceError"),
    "ConversionError": ("exceptions", "ConversionError"),
    "FactoryError": ("exceptions", "FactoryError"),
    "WriterError": ("exceptions", "WriterError"),
    "FileWriteError": ("exceptions", "FileWriteError"),
    "FormatNotWritableError": ("exceptions", "FormatNotWritableError"),
    # ── models ──
    "ConfigItem": ("models", "ConfigItem"),
    "FileRecord": ("models", "FileRecord"),
    "ItemState": ("models", "ItemState"),
    "FieldSpec": ("models", "FieldSpec"),
    "Namespace": ("models", "Namespace"),
    "field": ("models", "field"),
    # ── decorator ──
    "configclass": ("decorator", "configclass"),
    # ── registry: namespaces ──
    "DefaultNamespace": ("registry", "DefaultNamespace"),
    "new_namespace": ("registry", "new_namespace"),
    "current_nw_id": ("registry", "current_nw_id"),
    # ── registry: files table ──
    "register_file": ("registry", "register_file"),
    "unregister_file": ("registry", "unregister_file"),
    "get_file": ("registry", "get_file"),
    # ── registry: items table ──
    "register_item": ("registry", "register_item"),
    "get_item": ("registry", "get_item"),
    "unregister_item": ("registry", "unregister_item"),
    "require_item": ("registry", "require_item"),
    "items_of": ("registry", "items_of"),
    # ── registry: runtime value / state ──
    "get_value": ("registry", "get_value"),
    "get_raw": ("registry", "get_raw"),
    "require_value": ("registry", "require_value"),
    "set_value": ("registry", "set_value"),
    "set_text": ("registry", "set_text"),
    "delete_value": ("registry", "delete_value"),
    "is_file_loaded": ("registry", "is_file_loaded"),
    "is_loaded": ("registry", "is_loaded"),
    "is_dirty": ("registry", "is_dirty"),
    "is_raw": ("registry", "is_raw"),
    "is_deleted": ("registry", "is_deleted"),
    "mark_file_loaded": ("registry", "mark_file_loaded"),
    "iter_dirty": ("registry", "iter_dirty"),
    "clear_dirty": ("registry", "clear_dirty"),
    # ── registry: bulk reads / leaf test ──
    "iter_all": ("registry", "iter_all"),
    "iter_unloaded": ("registry", "iter_unloaded"),
    "known_paths": ("registry", "known_paths"),
    "declared_leaves": ("registry", "declared_leaves"),
    # ── loader ──
    "load": ("loader", "load"),
    "load_ini": ("loader", "load_ini"),
    "load_json": ("loader", "load_json"),
    "register_reader": ("loader", "register_reader"),
    "file_format": ("loader", "file_format"),
    "unregister_reader": ("loader", "unregister_reader"),
    # ── writer ──
    "flush": ("writer", "flush"),
    "register_writer": ("writer", "register_writer"),
    "unregister_writer": ("writer", "unregister_writer"),
    "Writer": ("writer", "Writer"),
    "reload": ("loader", "reload"),
    "reload_ini": ("loader", "reload_ini"),
    "reload_json": ("loader", "reload_json"),
    "resolve_path": ("loader", "resolve_path"),
    "resolve_source": ("loader", "resolve_source"),
    # ── loader: the base dir of every relative source ──
    "as_base_dir": ("loader", "as_base_dir"),
    "base_dir_of": ("loader", "base_dir_of"),
    "set_base_dir": ("loader", "set_base_dir"),
    "set_file_path": ("loader", "set_file_path"),
    "clear_file_path": ("loader", "clear_file_path"),
    "file_path_of": ("loader", "file_path_of"),
    # ── facade ──
    "Configue": ("configue", "Configue"),
    "DEFAULT_NAMESPACE_NAME": ("configue", "DEFAULT_NAMESPACE_NAME"),
    "NAMESPACE_MODIFIER_PREFIX": ("configue", "NAMESPACE_MODIFIER_PREFIX"),
    "LoadErrorReporter": ("configue", "LoadErrorReporter"),
    # ── bootstrap: the application's own declarations ──
    "declare_config": ("bootstrap", "declare_config"),
    "state_namespace": ("bootstrap", "state_namespace"),
    "APP_NAME": ("bootstrap", "APP_NAME"),
    "APP_AUTHOR": ("bootstrap", "APP_AUTHOR"),
    "CONFIG_FILE_NAME": ("bootstrap", "CONFIG_FILE_NAME"),
    "PATH_BUILDERS": ("bootstrap", "PATH_BUILDERS"),
    "SHIPPED_ITEMS": ("bootstrap", "SHIPPED_ITEMS"),
    "STATE_NAMESPACE_NAME": ("bootstrap", "STATE_NAMESPACE_NAME"),
    "CACHE_NAMESPACE_NAME": ("bootstrap", "CACHE_NAMESPACE_NAME"),
    # ── bootstrap: the container wiring (two boot phases) ──
    "registry_config": ("bootstrap", "registry_config"),
    "setup_config": ("bootstrap", "setup_config"),
    "ConfigSpec": ("bootstrap", "ConfigSpec"),
    "CONFIG_KEY": ("bootstrap", "CONFIG_KEY"),
    "CONFIGUE_KEY": ("bootstrap", "CONFIGUE_KEY"),
    "CONFIG_SPEC_KEY": ("bootstrap", "CONFIG_SPEC_KEY"),
    # ── registration: a parse type declared, installed and withdrawn ──
    "Format": ("registration", "Format"),
    "register_format": ("registration", "register_format"),
    "unregister_format": ("registration", "unregister_format"),
    "registered_formats": ("registration", "registered_formats"),
    # ── resolver: interpolate, then convert ──
    "interpolate": ("resolver", "interpolate"),
    "convert": ("resolver", "convert"),
    "register_converter": ("resolver", "register_converter"),
    "unregister_converter": ("resolver", "unregister_converter"),
    "register_factory": ("resolver", "register_factory"),
    "unregister_factory": ("resolver", "unregister_factory"),
    "BUILTIN_CONVERTERS": ("resolver", "BUILTIN_CONVERTERS"),
    # ── choices: the candidates a chooser may offer for one item ──
    "ChoiceProvider": ("choices", "ChoiceProvider"),
    "register_choices": ("choices", "register_choices"),
    "unregister_choices": ("choices", "unregister_choices"),
    "declared_choices": ("choices", "declared_choices"),
    "get_choices": ("choices", "get_choices"),
}


class _LazyExport:
    """Lazy export: import on first ``__get__`` / :meth:`resolve`, then cache.

    Module access goes through PEP 562 ``__getattr__`` (modules are not
    descriptors); ``__get__`` keeps it usable inside a class body::

        class App:
            DB = _LazyExport("albuswall.configue.registry", "DefaultNamespace")
    """

    __slots__ = ("_module", "_attr", "_value", "_resolved")

    def __init__(self, module: str, attr: str | None = None) -> None:
        self._module = module
        self._attr = attr
        # The ``_resolved`` flag *is* the "unresolved" marker, so ``_value`` is
        # never read before it flips and no shared sentinel is needed — a sentinel
        # would live in ``types``, i.e. it would import a submodule up front.
        self._value: Any = None
        self._resolved = False

    def resolve(self) -> Any:
        """Target object; the import happens once."""
        if not self._resolved:
            module = importlib.import_module(self._module)
            self._value = module if self._attr is None else getattr(module, self._attr)
            self._resolved = True
        return self._value

    def __get__(self, obj: Any, objtype: type | None = None) -> Any:
        return self.resolve()

    def __repr__(self) -> str:
        target = self._module if self._attr is None else f"{self._module}.{self._attr}"
        return f"<lazy export {target!r}>"


#: name -> lazy export; building this table imports nothing.
_LAZY: dict[str, _LazyExport] = {
    name: _LazyExport(f"{__name__}.{module}", attr)
    for name, (module, attr) in _TABLE.items()
}


def __getattr__(name: str) -> Any:
    """PEP 562 fallback: resolve a name, then cache it in globals()."""
    try:
        lazy = _LAZY[name]
    except KeyError:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}") from None
    value = lazy.resolve()
    globals()[name] = value          # cached: later access skips __getattr__
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_TABLE))

