# bootstrap: the application's declarations, and the container wiring around them.

"""This module is the only place that knows who the application is: the name and
author for the platform directories come from ``albuswall.__about__`` /
``albuswall.infrastructure.platform.app``, and so does the main config file's name.
``Configue`` stays generic (namespaces, files, loading) and never learns an app
name, so a second application can boot with its own copy of this module.

Two layers live here:

**declarations** — pure library calls, no container, no I/O

* :func:`declare_config` registers the config file, its built-in ``path.*`` items
  and the two base dirs;
* :func:`state_namespace` owns the state namespace.

**wiring** — what ``main.py`` calls, in two phases

* :func:`registry_config` — phase 1: decide the environment (which directories,
  which file names), run the declarations, create the ``cache`` namespace, seed the
  two directories with the shipped defaults (never overwriting a file) and put the
  resulting :class:`ConfigSpec` in the container; the identity comes from
  :data:`APP_NAME` / :data:`APP_AUTHOR`, i.e. ``albuswall.__about__``;
* :func:`setup_config` — phase 2: build the :class:`~.configue.Configue` facade over
  three namespaces (``default`` = main config, ``cache`` = cache metadata, ``state``
  = runtime state), load every explicitly registered file and put the facade in the
  container under ``config`` / ``configue``.

The container is used as a **duck-typed mapping** (``set`` / ``get`` /
``require``), so this package imports no application module at import time: a
standalone copy of it still works.

Order contract::

    registry_config(container, ...)     # phase 1: paths + declarations
    setup_config(container)             # phase 2: facade + load + container keys

The two phases are not merged because the container is what carries the decision
from one to the other: phase 2 re-derives nothing, it reads :data:`CONFIG_SPEC_KEY`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from albuswall.__about__ import __author__, __config_file_name__, __title__
from albuswall.utils import platform_path

from .configue import DEFAULT_NAMESPACE_NAME, Configue
from .loader import set_base_dir
from .models import DEFAULTS, ConfigItem, Namespace
from .registry import (
    DefaultNamespace,
    get_item,
    get_value,
    new_namespace,
    register_file,
    register_item,
)
from .types import _MISSING, _NOT_GIVEN, MAIN_FILE, ConfigFile, NodeKey

if TYPE_CHECKING:                        # static view only; never executed
    from albuswall.core import Container

__all__ = [
    "APP_AUTHOR",
    "APP_NAME",
    "CACHE_NAMESPACE_NAME",
    "CONFIG_FILE_NAME",
    "CONFIG_KEY",
    "CONFIG_SPEC_KEY",
    "CONFIGUE_KEY",
    "ConfigSpec",
    "PATH_BUILDERS",
    "SHIPPED_ITEMS",
    "STATE_NAMESPACE_NAME",
    "declare_config",
    "registry_config",
    "setup_config",
    "state_namespace",
]

_logger = logging.getLogger(__name__)

#: Application name and author, used as the ``platform_path`` app/author pair.
#:
#: ``albuswall.__about__`` is the single definition site; the wrapper below passes
#: this pair to every builder, so the 8 ``path.*`` items and the two base dirs can
#: never be computed from two different identities.
APP_NAME: str = __title__
APP_AUTHOR: str | None = __author__

#: The main config file's name: **the** application config, registered by
#: :func:`declare_config` and the ``file`` key every ``@configclass`` declares
#: against. The name itself is defined once, in ``albuswall.__about__``.
CONFIG_FILE_NAME: str = __config_file_name__

#: The eight per-user directories of :mod:`albuswall.utils.platform_path`, as
#: ``(item name, builder)``: they become ``("path", <name>)`` config items.
#:
#: Two names carry a second meaning, and their builders are reused for it:
#: ``config`` is the global default base dir, ``state`` is the base dir of the
#: state namespace.
#:
#: The items are ordinary declarations, so a ``@configclass(file, ("path",))`` may
#: declare the same fields and *share* them: one row per name, the value here is
#: the default, and a field declared without a default is optional because the row
#: already has one.
PATH_BUILDERS: tuple[tuple[str, Callable[..., Path]], ...] = (
    ("cache", platform_path.cache_dir),
    ("temp", platform_path.temp_dir),
    ("config", platform_path.config_dir),
    ("data", platform_path.data_dir),
    ("state", platform_path.state_dir),
    ("log", platform_path.log_dir),
    ("runtime", platform_path.runtime_dir),
    ("preference", platform_path.preference_dir),
)

#: Rows the shipped ``conf.ini`` writes but ``PATH_BUILDERS`` does not: the
#: ``(path, default text)`` of every *live* entry of the packaged template that is
#: not already declared by an app module (``[log]`` belongs to
#: :class:`albuswall.log.bootstrap.LogConf`).
#:
#: They are declarations like any other, and a read only ever *fills* a declared
#: row — :func:`albuswall.configue.loader.load` skips a path the table does not
#: know — so without them the shipped file's own entries would be dropped on the
#: first boot. The default text is the template's text, templates included: the
#: resolver expands ``${path:preference}`` / ``${ui:theme}`` when the value is
#: read, so a file that does not mention the key still answers the shipped value.
SHIPPED_ITEMS: tuple[tuple[NodeKey, str], ...] = (
    (("path", "theme"), "${path:preference}/theme"),
    (("path", "icons"), "${path:theme}/${ui:theme}/icons"),
    (("files", "log"), "log_config.ini"),
    (("files", "db"), "db.db"),
    (("files", "main_window_qss"), "main_window.qss"),
    (("files", "app_icon"), "albuswall.svg"),
    (("files", "album_button"), "album_button.svg"),
    (("files", "search_button"), "search_button.svg"),
    (("files", "more_button"), "more_button.svg"),
    (("files", "favorite_icon"), "favorite_icon.svg"),
    (("ui", "language"), "en_US"),
    (("ui", "theme"), "default"),
    (("ui", "ui"), "builtin"),
)

#: Name of the state namespace inside a facade, next to ``"default"``.
STATE_NAMESPACE_NAME: str = "state"

#: Name of the cache namespace inside a facade: the cache directory's own metadata
#: file, registered as a separate namespace so its items never mix with the user's
#: ``[section]`` declarations.
CACHE_NAMESPACE_NAME: str = "cache"

#: Container key of the facade (the ``config`` slot's candidate factory reads it).
CONFIG_KEY: str = "config"

#: Second container key for the same facade: the name of the package it is.
CONFIGUE_KEY: str = "configue"

#: Container key of the :class:`ConfigSpec` phase 1 hands to phase 2.
CONFIG_SPEC_KEY: str = "config_spec"


# ---------------------------------------------------------------------------
# the application's identity and the cache seeder (deferred imports)
# ---------------------------------------------------------------------------

def _cache_file_name() -> str:
    """The cache namespace's file name: owned by the cache seeder, not by us."""
    from albuswall.infrastructure.cache import CACHE_FILE_NAME  # noqa: PLC0415

    return CACHE_FILE_NAME


def _ensure_config_dir_ready(config_dir: Path) -> None:
    """Seed the config directory: the shipped defaults, never an existing file.

    A fresh install has no ``config.ini``; without this step the first boot would run
    on declared defaults and the next one would still have no file to read. The user's
    directory is only ever *added to*: a file that is already there is left untouched.
    """
    from albuswall.infrastructure.seed import ensure_config_files  # noqa: PLC0415

    ensure_config_files(config_dir)


def _ensure_cache_dir_ready(cache_dir: Path) -> None:
    """Seed the cache directory before the ``cache`` namespace is read.

    Missing templates are copied in, existing files are never overwritten, so after
    this call the cache file exists (or the copy itself failed loudly).
    """
    from albuswall.infrastructure.cache import ensure_cache_files  # noqa: PLC0415

    ensure_cache_files(cache_dir)


def _path_item(namespace: Namespace, file: ConfigFile, name: str) -> Path | None:
    """Value of the ``("path", <name>)`` item, or ``None`` when it has none.

    The platform directories belong to the configurator: this is how the wiring
    reads them back instead of computing a directory of its own.
    """
    value = get_value(namespace, file, ("path", name))
    return None if value is _MISSING else value


# ---------------------------------------------------------------------------
# declarations: the application's own config file and built-in items
# ---------------------------------------------------------------------------

def state_namespace(namespace: object = _NOT_GIVEN) -> Namespace:
    """The application's state namespace: created on first use, then reused.

    Stored in :attr:`albuswall.configue.models.DEFAULTS.state_namespace` — the one
    declared place for the package's process-wide defaults — so "which namespace is
    the state one" has a single definition site and a test can reset it with
    ``DEFAULTS.clear()``.

    - no argument → the current one, creating it (and caching it) on first call;
    - a :class:`~albuswall.configue.models.Namespace` → installed as *the* state
      namespace and returned, so a second application boots its own;
    - ``None`` → forgotten; the next call creates a fresh one.

    The namespace carries no files or items of its own: it is the base dir
    declaration (:func:`declare_config` writes it), and the application registers
    its state files on it.
    """
    if namespace is None:
        DEFAULTS.state_namespace = None
    elif namespace is not _NOT_GIVEN:
        if not isinstance(namespace, Namespace):
            raise TypeError(
                f"state namespace must be a Namespace, "
                f"got {type(namespace).__name__}"
            )
        DEFAULTS.state_namespace = namespace
    if DEFAULTS.state_namespace is None:
        DEFAULTS.state_namespace = new_namespace()
    return DEFAULTS.state_namespace


def declare_config(
    namespace: Namespace | None = None,
    *,
    file: ConfigFile = MAIN_FILE,
    main_file: ConfigFile | None = None,
    app: str | None = None,
    author: str | None = None,
    builders: Iterable[tuple[str, Callable[..., Path]]] = PATH_BUILDERS,
    shipped: Iterable[tuple[NodeKey, str]] = SHIPPED_ITEMS,
    base: ConfigFile | None = None,
    state: Namespace | None = None,
) -> Namespace:
    """Register the config file and its built-in items; return the namespace.

    - ``file`` (``config.ini`` by default) is registered explicitly, so
      :meth:`albuswall.configue.configue.Configue.load` will read it;
    - the platform directories of ``builders`` become ``("path", "cache")`` …
      ``("path", "preference")`` items of that file, annotated :class:`pathlib.Path`
      and keeping the native :mod:`albuswall.utils.platform_path` value;
    - ``shipped`` (the rows the packaged file writes, :data:`SHIPPED_ITEMS`) are
      declared as **text** items whose default is the template's own text, so the
      file only has to *fill* them: a read never invents a row, a missing entry
      falls back to the shipped default, and the ${...} references in those
      defaults are expanded on read like any other value;
    - the file whose items also answer ``${name}`` for every other file (the
      interpolation default layer, see
      :func:`albuswall.configue.registry.get_value`) is recorded as the namespace's
      ``main_file``: ``main_file`` when given, else ``file``;
    - the *global* default base dir becomes the platform **config** directory —
      ``${path.config}``, the ``config`` builder, or ``platform_path.config_dir``
      when ``builders`` carries no ``config`` row — written through
      :func:`albuswall.configue.loader.set_base_dir` **and** into the returned
      namespace's ``base_dir``, so it keeps reading there even when something later
      retargets the process-wide default;
    - the state namespace (:func:`state_namespace`, or ``state`` when passed) gets
      the platform **state** directory as its own ``base_dir``.

    Every value that used to be a module constant is overridable here; passing
    ``None`` means "keep the default", except ``base``, where a blank string clears
    both bases.

    Idempotent and non-destructive: calling it again leaves already-registered items
    alone — their runtime values are never thrown away.

    The state namespace is not put into a facade by this function: register it where
    names are needed, e.g.
    ``cfg.new_namespace(state_namespace(), name=STATE_NAMESPACE_NAME)``.
    """
    ns = DefaultNamespace if namespace is None else namespace
    app_name = APP_NAME if app is None else app
    app_author = APP_AUTHOR if author is None else author
    layer = file if main_file is None else main_file

    register_file(ns, file, force=True)
    if layer != file:                       # a separate default layer is read too
        register_file(ns, layer, force=True)
    ns.main_file = layer

    # Built once: the items and the two bases below share the same values.
    paths = {name: build(app_name, app_author) for name, build in builders}

    for name, value in paths.items():
        if get_item(ns, file, ("path", name)) is not None:
            continue
        register_item(
            ns,
            ConfigItem(
                path=("path", name),
                file=file,
                annotation=Path,
                default=value,
            ),
        )

    # The entries the packaged file writes: declarations, not rows the read builds
    # for itself (``loader.load`` skips an undeclared path and says so).
    for path, value in shipped:
        if get_item(ns, file, path) is not None:
            continue
        register_item(
            ns,
            ConfigItem(path=path, file=file, annotation=str, default=value),
        )

    # The total base of the platform paths: the config directory, on the namespace
    # and on the process-wide default alike.
    config_path = base if base is not None else (
        paths.get("config") or platform_path.config_dir(app_name, app_author)
    )
    ns.base_dir = config_path
    set_base_dir(config_path)

    # The state namespace owns the state directory, so the global base above cannot
    # move its files.
    state_dir = paths.get("state") or platform_path.state_dir(app_name, app_author)
    state_ns = state_namespace(state)
    state_ns.base_dir = state_dir

    return ns


# ---------------------------------------------------------------------------
# wiring: phase 1 — decide the environment, run the declarations
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ConfigSpec:
    """What phase 1 decided; phase 2 re-derives none of it.

    :namespace: the main namespace (``DefaultNamespace`` unless one was passed),
        carrying the ``path.*`` items and the ``${name}`` default layer;
    :cache_namespace: the cache directory's own namespace: one manually registered
        file and nothing else;
    :config_file: the main config file's key;
    :cache_file: the cache namespace's file key;
    :cache_dir: resolved cache directory, the base dir of ``cache_file``.
    """
    namespace: Namespace
    cache_namespace: Namespace
    config_file: str
    cache_file: str
    cache_dir: Path


def registry_config(
    container: Container,
    *,
    namespace: Namespace | None = None,
    config_file_name: ConfigFile = CONFIG_FILE_NAME,
    cache_file_name: str | None = None,
    config_dir: ConfigFile | None = None,
    cache_dir: ConfigFile | None = None,
    app: str | None = None,
    author: str | None = None,
    builders: Iterable[tuple[str, Callable[..., Path]]] = PATH_BUILDERS,
) -> ConfigSpec:
    """Phase 1: register the config files and collect the spec in the container.

    Steps, in dependency order:

    1. the application identity (``app`` / ``author``): the caller's, else
       :data:`APP_NAME` / :data:`APP_AUTHOR` (``albuswall.__about__``);
    2. :func:`declare_config` — main file, ``path.*`` items, the two base dirs;
    3. the cache directory: ``cache_dir``, else the ``("path", "cache")`` item the
       declaration just registered (the platform cache directory by default);
    4. the cache namespace: a fresh :class:`~.models.Namespace` with one manually
       registered file and the cache directory as its base;
    5. both directories are **seeded**: the shipped ``config.ini`` /
       ``log_config.ini`` and the cache template are copied in when missing, and an
       existing file is never overwritten;
    6. ``container.set(CONFIG_SPEC_KEY, spec)``.

    No config file is *read* here: the first read happens in :func:`setup_config`.

    That ordering is also a limit worth knowing: the two directories come from a
    *config item's current value at phase 1*, i.e. its declared default, because the
    user's file is not read yet. A ``[path] config`` / ``[path] cache`` line in
    ``config.ini`` cannot move the directory the file is read from — that is the
    chicken-and-egg every config loader has, and the honest answer is "pass
    ``config_dir`` / ``cache_dir``" rather than reading twice.

    Args:
        container: duck-typed mapping (``set`` at minimum).
        namespace: main namespace; ``None`` → :data:`DefaultNamespace`.
        config_file_name: main config file key (``__about__``'s name by default).
        cache_file_name: cache file key; ``None`` → the cache seeder's
            ``CACHE_FILE_NAME``.
        config_dir: main config directory override; ``None`` → the platform one.
        cache_dir: cache directory override; ``None`` → the ``path.cache`` item.
        app / author: identity overrides for the directory builders.
        builders: the ``(item name, builder)`` table of :func:`declare_config`.

    Returns:
        The :class:`ConfigSpec`, also stored under :data:`CONFIG_SPEC_KEY`.
    """
    app_name = APP_NAME if app is None else app
    app_author = APP_AUTHOR if author is None else author

    main_ns = DefaultNamespace if namespace is None else namespace
    declare_config(
        main_ns,
        file=config_file_name,
        app=app_name,
        author=app_author,
        builders=builders,
        base=config_dir,
    )

    selected_cache = (
        Path(cache_dir) if cache_dir is not None
        else _path_item(main_ns, config_file_name, "cache")
    )
    resolved_cache = selected_cache or platform_path.cache_dir(app_name, app_author)

    cache_ns = new_namespace()
    resolved_cache_file = cache_file_name or _cache_file_name()
    register_file(cache_ns, resolved_cache_file, force=True)
    cache_ns.base_dir = resolved_cache

    # Prepare the two directories this phase just decided: the platform layers may
    # create them (``platform_path.setup(create=True)``), but the *files* are ours —
    # only a missing file is written, never an existing one.
    base_dir = main_ns.base_dir
    if base_dir is not None:
        _ensure_config_dir_ready(Path(base_dir))
    _ensure_cache_dir_ready(Path(resolved_cache))

    spec = ConfigSpec(
        namespace=main_ns,
        cache_namespace=cache_ns,
        config_file=str(config_file_name),
        cache_file=resolved_cache_file,
        cache_dir=Path(resolved_cache),
    )
    container.set(CONFIG_SPEC_KEY, spec)
    return spec


# ---------------------------------------------------------------------------
# wiring: phase 2 — build the facade, load, hand it to the container
# ---------------------------------------------------------------------------

def _report_load_failure(label: str, path: str, exc: BaseException) -> None:
    """Report one file that could not be read.

    A file that is not there yet is a **warning**: ``config.ini`` is the user's own
    file, and a fresh install has none — the declared defaults are the whole config
    in that case. Everything else is a real read failure and is reported as such.
    """
    if isinstance(exc, FileNotFoundError):
        _logger.warning(
            "namespace %r: file %r does not exist yet: %s", label, path, exc,
        )
        return
    _logger.error(
        "namespace %r: file %r could not be loaded: %s",
        label, path, exc, exc_info=exc,
    )


def setup_config(container: Container) -> Configue:
    """Phase 2: assemble the facade over main + cache + state and read its files.

    Steps, in dependency order:

    1. :data:`CONFIG_SPEC_KEY` must be in the container (:func:`registry_config`
       ran): a missing spec is a boot-order error, not something to guess;
    2. the facade is built over three namespaces: ``default`` (main config),
       ``cache`` and ``state``;
    3. ``facade.load()`` reads every manually registered file; a file that cannot be
       read is reported and skipped (:func:`_report_load_failure`), so one bad file
       never costs the rest of the boot (after seeding, only a *deleted* file or an
       unreadable one gets here);
    4. the facade goes into the container under ``config`` and ``configue`` — what
       the ``config`` slot and every consumer read.

    Args:
        container: duck-typed mapping (``set`` / ``require``).

    Returns:
        The :class:`~.configue.Configue` facade, also stored in the container.

    Raises:
        MissingDependencyError: phase 1 has not run.
    """
    spec: ConfigSpec = container.require(CONFIG_SPEC_KEY)

    facade = Configue({
        DEFAULT_NAMESPACE_NAME: spec.namespace,
        CACHE_NAMESPACE_NAME: spec.cache_namespace,
        STATE_NAMESPACE_NAME: state_namespace(),
    })
    facade.load(on_error=_report_load_failure)

    container.set(CONFIG_KEY, facade)
    container.set(CONFIGUE_KEY, facade)
    return facade
