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

**wiring** — what ``entry/main.py`` calls, in two phases

* :func:`registry_config` — phase 1: decide the environment (which directories,
  which file names), run the declarations, create the ``cache`` namespace, seed the
  two directories with the shipped defaults (never overwriting a file) and put the
  resulting :class:`ConfigSpec` in the container; the identity comes from
  :data:`APP_NAME` / :data:`APP_AUTHOR`, i.e. ``albuswall.__about__``. Where this
  run reads its config from comes from the container: ``"argv"`` holds the parsed
  entry flags (``entry.bootstrap.setup_argv`` put it there) and supplies
  ``config_file`` / ``path_overrides`` when the caller does not pass them;
* :func:`setup_config` — phase 2: build the :class:`~.configue.Configue` facade over
  three namespaces (``default`` = main config, ``cache`` = cache metadata, ``state``
  = runtime state), load every explicitly registered file and put the facade in the
  container under ``config`` / ``configue``. It also closes the facade's own
  lifecycle: the ``on_exit`` **flush** hook and the ``config`` slot resolution, so a
  boot only has to call the two phases, not re-wire them.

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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from albuswall.__about__ import (
    __author__,
    __config_file_name__,
    __title__,
    __ui_config_file_name__,
)
from albuswall.utils import platform_path

from .configue import DEFAULT_NAMESPACE_NAME, Configue
from .loader import clear_file_path, set_base_dir, set_file_path
from .models import DEFAULTS, ConfigItem, Namespace
from .registry import (
    DefaultNamespace,
    delete_value,
    get_item,
    get_value,
    is_deleted,
    is_loaded,
    new_namespace,
    register_file,
    register_item,
    require_value,
    set_value,
)
from .types import _MISSING, _NOT_GIVEN, MAIN_FILE, ConfigFile, NodeKey

if TYPE_CHECKING:                        # static view only; never executed
    from albuswall.core import Container
    from albuswall.entry.argv import Startup

__all__ = [
    "APP_AUTHOR",
    "APP_NAME",
    "CACHE_NAMESPACE_NAME",
    "CONFIG_FILE_NAME",
    "CONFIG_KEY",
    "CONFIG_SPEC_KEY",
    "CONFIGUE_KEY",
    "ConfigSpec",
    "Files",
    "PATH_BUILDERS",
    "Paths",
    "SHIPPED_ITEMS",
    "SHIPPED_UI_ITEMS",
    "STATE_NAMESPACE_NAME",
    "UI_FILE",
    "UI_LEGACY_ITEMS",
    "UI_MIRROR_FILE",
    "UI_MIRROR_ITEMS",
    "UiSelection",
    "adopt_legacy_ui_rows",
    "is_ui_mirror",
    "DETAIL_KEY_DEFAULTS",
    "DETAIL_SECTION",
    "VIEWER_KEY_DEFAULTS",
    "VIEWER_SECTION",
    "declare_config",
    "namespace_of",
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
    (("files", "cache_db"), "cache.db"),
    (("files", "main_window_qss"), "main_window.qss"),
    (("files", "app_icon"), "albuswall.svg"),
    (("files", "album_button"), "album_button.svg"),
    (("files", "search_button"), "search_button.svg"),
    (("files", "more_button"), "more_button.svg"),
    (("files", "favorite_icon"), "favorite_icon.svg"),
    # 相册页底栏（库视图）的行首图标。
    (("files", "library_deleted"), "library_deleted.svg"),
    (("files", "library_offline"), "library_offline.svg"),
    (("files", "library_hidden"), "library_hidden.svg"),
    (("files", "library_duplicate"), "library_duplicate.svg"),
    # 没有预览时的占位图（视频 / 音频 / 文档 / 解不开的图片格式）。
    (("files", "unsupported_media_icon"), "unsupported_media_icon.svg"),
)

#: The interface-preferences file: ``[ui]`` lives in its own file
#: (:data:`albuswall.__about__.__ui_config_file_name__`), not in the main config.
#:
#: 拆分只动了**偏好**：``[ui]``（语言 / 主题 / 图标组合式）是用户会改的东西，
#: 和 ``[path]`` / ``[files]`` / ``[log]`` 这些"装配接线"分开，于是重置偏好不会
#: 顺手动到接线，反之亦然。它和主配置在**同一个命名空间**里，所以两边都是普通
#: 声明、同一个加载/落盘链路，设置页看到的仍是同一张表。
UI_FILE: ConfigFile = __ui_config_file_name__

#: Rows the shipped ``ui.ini`` writes: the ``[ui]`` entries of the packaged
#: template. Same contract as :data:`SHIPPED_ITEMS`, one file over — declared
#: before the first read so a user's ``[ui]`` row is not "undeclared" on boot.
SHIPPED_UI_ITEMS: tuple[tuple[NodeKey, str], ...] = (
    (("ui", "language"), "en_US"),
    (("ui", "theme"), "default"),
    (("ui", "ui"), "builtin"),
)

#: File the **interpolation mirrors** are declared on: the main config.
UI_MIRROR_FILE: ConfigFile = CONFIG_FILE_NAME

#: Mirror rows: declared on the main config only so that ``${...}`` references
#: located there keep resolving after the real row moved to :data:`UI_FILE`.
#:
#: 为什么需要它：``${name}`` 的可见范围是"值所在文件 + ``main_file``"
#: （见 :func:`albuswall.configue.registry._interpolation_layers`），文件之间不
#: 互相引用。主配置里的 ``[path] icons`` 是 ``${path:theme}/${ui:theme}/icons``，
#: 而 ``[ui] theme`` 已经搬到 :data:`UI_FILE` —— 不给主配置留一条同名行，
#: 那条组合式就永远展开不出主题名。
#:
#: 于是主配置里有一条 ``[ui] theme`` 的**镜像行**：值由界面层在启动时、以及每次
#: 切主题后从 :data:`UI_FILE` 抄过来（内存里，**不标脏**，所以永远不落盘）；
#: 它只服务插值，不是一条设置 —— :func:`is_ui_mirror` 是"这一行别当真"的唯一
#: 判据，设置页据此把它挡掉，写回链路据此跳过它（否则同名两行会写到错的文件）。
UI_MIRROR_ITEMS: tuple[NodeKey, ...] = (("ui", "theme"),)

#: Rows that were declared on the main config **before** ``[ui]`` moved to
#: :data:`UI_FILE`, and may still be sitting in a user's ``config.ini``.
#:
#: 主配置里这两行是拆分之前写的（:data:`SHIPPED_UI_ITEMS` 里前两条的前身）。用户
#: 的 ``config.ini`` 我们从不改写，所以旧文件里那两条会一直在——不声明它们，每次
#: 读盘都会被报成 "not declared; skipped" 然后丢掉；声明了又当成普通设置，就成了
#: 「同名两行、写回写错文件」。
#:
#: 所以它们走**镜像行**的同一条通道：只在主配置上声明，:func:`is_ui_mirror` 一律
#: 回答 True（不是设置、不参与按名字查找、不落盘），真值在 :data:`UI_FILE` 上。
#: 与镜像不同的是它们会被**搬一次家**：读盘之后 :func:`adopt_legacy_ui_rows` 把
#: 旧值抄进偏好文件、再把主配置那条登记成"删除"，于是下一次写回就把它从
#: ``config.ini`` 里拿掉——迁移只发生一次，之后文件里只剩真值那一条。
UI_LEGACY_ITEMS: tuple[NodeKey, ...] = (("ui", "language"), ("ui", "ui"))


def is_ui_mirror(
        file: ConfigFile,
        path: NodeKey,
        namespace: Namespace | None = None,
) -> bool:
    """这一行是不是「主配置上的同名行」——镜像行，或者搬家前的遗留行。

    判据是「文件 + 路径」**且**偏好文件里同时声明了同名行：这两种行之所以存在，
    都是因为真行搬去了 :data:`UI_FILE`（镜像为了 ``${ui:theme}`` 还能展开，遗留行
    是旧文件里没搬走的那一条）。所以：

    * 文件不是主配置，或路径不在 :data:`UI_MIRROR_ITEMS` / :data:`UI_LEGACY_ITEMS`
      里 → 不是；
    * 给了 ``namespace`` 时还要看偏好文件那边有没有这一行 —— 没有就说明这个
      装配里根本不存在"两份同名行"，主配置那一条就是普通设置（单测里只注册
      ``config.ini`` 的装配就是这样）；
    * 不给 ``namespace`` → 按静态名单回答（只看文件 + 路径）。

    两种行对调用方是一个意思：**主配置上的这一条别当真，真值在偏好文件里**。
    """
    if str(file) != UI_MIRROR_FILE:
        return False
    if tuple(path) not in UI_MIRROR_ITEMS and tuple(path) not in UI_LEGACY_ITEMS:
        return False
    if namespace is None:
        return True
    return get_item(namespace, UI_FILE, path) is not None


def adopt_legacy_ui_rows(
        namespace: Namespace | None = None,
        *,
        file: ConfigFile = CONFIG_FILE_NAME,
        ui_file: ConfigFile = UI_FILE,
) -> list[NodeKey]:
    """把旧 ``config.ini`` 里的 :data:`UI_LEGACY_ITEMS` 搬进偏好文件。

    调用时机是**读盘之后**（:func:`setup_config` 里）：那时候才知道旧文件里到底写
    了什么。规则对每一条遗留行都成立：

    1. 主配置里**没有**这一条 → 什么都不做（绝大多数用户：新播种的 ``config.ini``
       里根本没有 ``[ui]`` 段）；
    2. 主配置里有 → 主配置那条登记成删除（下一次写回把这一行从旧文件里拿掉）；
    3. 顺手把**值**交给偏好文件，但只在它还没说过话的时候：偏好文件里没有这一行，
       或者那一行还是随包模板的默认文本（升级路径上 ``ui.ini`` 是这次才播种出来
       的，那里的 ``en_US`` 不是用户的意图），旧值就是用户的意图，抄过去；
    4. 偏好文件里已经是一个**别的**值 → 它赢（那才是真值所在，用户也可能在设置页
       改过），旧值丢弃并记一条 WARNING，不静默丢东西。

    写盘不在这里做：本函数只登记（值写进偏好文件、旧行登记成删除），
    :func:`setup_config` 紧接着调 :func:`_flush_moved_rows` 把它落盘——晚一步就
    会被界面阶段那次 ``reload()`` 从旧文件里读回来。函数本身因此可以随便重跑：
    搬过的那一条带着删除标记（:func:`~.registry.is_deleted`），再跑就是空转。

    Args:
        namespace: 命名空间；``None`` → :data:`~.registry.DefaultNamespace`。
        file: 遗留行所在的主配置文件。
        ui_file: 真值所在的偏好文件。

    Returns:
        真的处理过的遗留路径（按 :data:`UI_LEGACY_ITEMS` 的顺序）。
    """
    ns = DefaultNamespace if namespace is None else namespace
    migrated: list[NodeKey] = []
    for path in UI_LEGACY_ITEMS:
        # 主配置里没有这一条：没有要搬的东西，也没有要删的行。
        # 已经登记过删除的也不再碰：搬过一次了，这一行只是还等着写回。
        if get_item(ns, file, path) is None or is_deleted(ns, file, path):
            continue
        if not is_loaded(ns, file, path):
            continue
        legacy = get_value(ns, file, path)
        text = "" if legacy is _MISSING else str(legacy).strip()
        if text and get_item(ns, ui_file, path) is not None:
            kept = "" if not is_loaded(ns, ui_file, path) else str(
                get_value(ns, ui_file, path) or "").strip()
            if kept == text:
                pass                                  # 两边一致，删掉旧行就行
            elif kept in ("", dict(SHIPPED_UI_ITEMS).get(tuple(path), "")):
                # 偏好文件还没说过话（或只是模板的默认文本）：旧值就是意图。
                set_value(ns, ui_file, path, text)
                _logger.info(
                    "%s [%s] %s = %r moved to %s",
                    file, path[0], path[1], text, ui_file,
                )
            else:
                _logger.warning(
                    "%s [%s] %s = %r ignored: %s holds %r; "
                    "the preferences file wins",
                    file, path[0], path[1], text, ui_file, kept,
                )
        delete_value(ns, file, path)      # write-back drops the old entry
        migrated.append(tuple(path))
    return migrated


#: Section of the detail page's own keys (``[viewer]``).
#:
#: Declared **before** ``load()`` on purpose: the UI package is imported in the
#: plugin phase, i.e. after the first read, so a ``[viewer]`` row a user wrote
#: would otherwise be reported as "not declared" and skipped on that first read
#: (and only picked up by the UI's re-read). Declaring here keeps one boot with no
#: noise — the row exists, the file fills it.
#:
#: The annotation is the **string** ``"KeyBindings"``: ``albuswall.configue`` must
#: not import the UI (Qt), and every annotation reaches the configurator as a
#: string anyway. The UI registers that name with
#: :func:`albuswall.ui.keymap.register_key_value_types`, so a read converts the
#: text into a **set** of ``SingleKey`` / ``Shortcut`` / ``KeyChord`` values
#: (one action, several keys; ``[]`` unbinds it).
VIEWER_SECTION: str = "viewer"

#: ``(key, default text)`` of the ``[viewer]`` rows, in declaration order.
#:
#: The defaults live here so the early declaration and
#: :class:`albuswall.ui.presenter.viewer_presenter.ViewerConf` — the same rows,
#: declared again by the presenter that owns them — cannot drift apart: a second
#: declaration with a different default is a ``RedeclarationError``.
VIEWER_KEY_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("next_asset", "Ctrl+Alt+N"),
    ("previous_asset", "Ctrl+Alt+P"),
    ("first_asset", "Ctrl+Alt+Home"),
    ("last_asset", "Ctrl+Alt+End"),
    ("zoom_in", "Ctrl++"),
    ("zoom_out", "Ctrl+-"),
    ("reset_zoom", "Ctrl+0"),
)

#: Section of the **detail page's own key layer** (``[detail]``).
#:
#: Same reason as ``[viewer]``: the rows must be declared before the first read,
#: because the UI package (which owns the action names) is imported later. The
#: annotation is the string ``"KeyBindings"`` — a **collection**: one action may
#: hold several keys (``["Left", "H"]``), and an empty list unbinds it.
DETAIL_SECTION: str = "detail"

#: ``(action, default text)`` of the ``[detail]`` rows, in declaration order.
#:
#: The action names are the ones
#: :data:`albuswall.ui.window.detail.DEFAULT_KEY_BINDINGS` /
#: :data:`~albuswall.ui.window.detail.DEFAULT_EDIT_ACTION_BINDINGS` use; the
#: texts here are the same defaults, written in the JSON-list notation
#: :class:`albuswall.ui.keymap.KeyBindings` reads. Keeping them here lets the
#: early declaration and the view's own defaults be compared (a drift is caught
#: by ``tests/test_ui/test_detail_keys.py``).
DETAIL_KEY_DEFAULTS: tuple[tuple[str, str], ...] = (
    ("previous", '["Left", "Up", "PgUp", "H", "K"]'),
    ("next", '["Right", "Down", "PgDown", "L", "J"]'),
    ("first", '["Home", "G"]'),
    ("last", '["End", "Shift+G"]'),
    ("zoom_in", '["+", "="]'),
    ("zoom_out", '["-"]'),
    ("zoom_fit", '["0"]'),
    ("organize", '["V"]'),
    ("edit", '["E"]'),
    ("information", '["I"]'),
    ("favorite", '["F"]'),
    ("trash", '["X"]'),
    ("tag_input", '["T"]'),
    ("album", '["A"]'),
    ("close", '["Q"]'),
    ("crop", '["C"]'),
    ("rotate", '["R"]'),
    ("adjust", '["A"]'),
    ("filter", '["F"]'),
    ("save", '["S"]'),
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
# the class views over the built-in sections (``[path]`` / ``[files]`` / ``[ui]``)
# ---------------------------------------------------------------------------

#: The file the section views read from: the last one :func:`declare_config` saw.
#:
#: The views are **thin readers**, not ``@configclass`` declarations: the rows are
#: already declared by :func:`declare_config` (with the platform directory as the
#: default), and a second ``@configclass`` on the same ``(file, path)`` would have
#: to restate that default — which it cannot, because the directories depend on the
#: app identity and are computed there. Reading the registry directly keeps one
#: declaration and gives callers the same ``Paths().data`` shape.
_VIEW_FILE: ConfigFile = MAIN_FILE


class _SectionView:
    """Base of the three section views: attribute → a declared row's value.

    A field reads the row through :func:`albuswall.configue.registry.require_value`
    (the strict read: no such row, or no value for it, is an error), so a typo in a
    caller surfaces immediately instead of returning ``None``. On a *class*, the
    same names answer through ``Cls.current(name, default)``.
    """

    #: Section the view covers (``"path"`` / ``"files"`` / ``"ui"``).
    _section: str = ""
    #: File this section lives in; ``None`` → the main config
    #: (:data:`_VIEW_FILE`, i.e. whatever :func:`declare_config` registered).
    #: ``[ui]`` overrides it: preferences moved to :data:`UI_FILE`.
    _file: ConfigFile | None = None

    @classmethod
    def _file_of(cls) -> ConfigFile:
        """This view's file: its own override, else the main config."""
        return _VIEW_FILE if cls._file is None else cls._file

    def __getattr__(self, name: str) -> object:
        if name.startswith("_"):
            raise AttributeError(name)
        return require_value(
            DefaultNamespace, type(self)._file_of(), (self._section, name))

    @classmethod
    def current(cls, name: str, default: object = None) -> object:
        """``dict.get`` semantics: no such row / no value → ``default``."""
        value = get_value(
            DefaultNamespace, cls._file_of(), (cls._section, name))
        return default if value is _MISSING else value

    @classmethod
    def require(cls, name: str) -> object:
        """Strict twin of :meth:`current`: a missing row / value raises."""
        return require_value(
            DefaultNamespace, cls._file_of(), (cls._section, name))


class Paths(_SectionView):
    """``[path]``: the application's directories plus the user theme directories.

    ``theme`` / ``icons`` are the two shipped combination-string rows
    (``${path:preference}/theme``, ``${path:theme}/${ui:theme}/icons``); they read
    back as text, so a caller wanting a directory does ``Path(Paths().theme)``.

    Example (after the boot):

        from albuswall.configue.bootstrap import Paths

        db_file = Paths().data / "db.db"
        theme_dir = Path(Paths().theme) / "default"
    """

    _section = "path"


class Files(_SectionView):
    """``[files]``: file names, relative to ``[path]``."""

    _section = "files"


class UiSelection(_SectionView):
    """``[ui]``: the section whose ``theme`` row every combination string needs.

    Only ``theme`` is declared before the UI package is imported — the rest of
    ``[ui]`` belongs to :class:`albuswall.ui.bootstrap.UIConf`.

    It reads :data:`UI_FILE` (the preferences file), not the main config: that is
    where the real ``[ui]`` rows live. The main file keeps ``[ui] theme`` only as
    an interpolation mirror (:data:`UI_MIRROR_ITEMS`), which is *not* what this
    view answers — ``UiSelection().theme`` is the user's row.
    """

    _section = "ui"
    _file = UI_FILE


def _declare_section_views(file: ConfigFile) -> None:
    """Point the section views at the file ``declare_config`` just declared.

    No row is registered here (``declare_config`` already did that); this only
    records which file the thin readers should read.
    """
    global _VIEW_FILE
    _VIEW_FILE = file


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


def _mirror_default(
        namespace: Namespace,
        source_file: ConfigFile,
        path: NodeKey,
) -> str:
    """镜像行的默认值：真行**声明**的默认文本（此刻文件还没读，只能拿到这份）。

    读盘之后界面层会把它覆盖成 ``[ui] theme`` 的实际值（见
    :func:`albuswall.ui.presenter.theme.mirror_ui_theme`），所以这里只需要一个
    在"第一版配置还没读"时也说得通的文本。
    """
    item = get_item(namespace, source_file, path)
    default = getattr(item, "default", _MISSING)
    return "" if default is _MISSING else str(default)


def declare_config(
    namespace: Namespace | None = None,
    *,
    file: ConfigFile = MAIN_FILE,
    main_file: ConfigFile | None = None,
    app: str | None = None,
    author: str | None = None,
    builders: Iterable[tuple[str, Callable[..., Path]]] = PATH_BUILDERS,
    shipped: Iterable[tuple[NodeKey, str]] = SHIPPED_ITEMS,
    ui_file: ConfigFile | None = UI_FILE,
    ui_shipped: Iterable[tuple[NodeKey, str]] = SHIPPED_UI_ITEMS,
    viewer_keys: Iterable[tuple[str, str]] = VIEWER_KEY_DEFAULTS,
    detail_keys: Iterable[tuple[str, str]] = DETAIL_KEY_DEFAULTS,
    base: ConfigFile | None = None,
    state: Namespace | None = None,
    path_overrides: Mapping[str, str | Path] | None = None,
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
    - ``ui_file`` (:data:`UI_FILE`, the preferences file) is registered and read
      the same way, and ``ui_shipped`` (:data:`SHIPPED_UI_ITEMS`) declares its
      ``[ui]`` rows. It stays in the **same namespace**, so the rows are ordinary
      declarations of the one table — only the file changed. ``[path] icons``
      still expands ``${ui:theme}``, so :data:`UI_MIRROR_ITEMS` declares that one
      row on ``file`` as well (an interpolation mirror the UI keeps in sync, never
      written to disk), and :data:`UI_LEGACY_ITEMS` declares the ``[ui]`` rows that
      moved out of ``file`` so an old copy of it is not reported as undeclared
      (both are the "do not take this main-file row seriously" channel,
      :func:`is_ui_mirror`); ``None`` for either argument means "no preferences
      file";
    - ``viewer_keys`` (:data:`VIEWER_KEY_DEFAULTS`) are declared the same way but
      annotated ``"KeyBinding"``: the detail page's keys are values, not text, and
      declaring them here keeps a user's ``[viewer]`` rows from being skipped as
      undeclared on the first read (the UI is imported later);
    - ``detail_keys`` (:data:`DETAIL_KEY_DEFAULTS`) are the detail page's **own**
      key layer, annotated ``"KeyBindings"``: one action per row, each holding a
      *set* of keys (one-to-many; an empty list unbinds the action);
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
      the platform **state** directory as its own ``base_dir``;
    - ``path_overrides`` replaces the platform default of one or more directories
      *before* anything is registered, so the ``("path", <name>)`` items, every
      ``${path:<name>}`` reference, the main config's base dir (``config``) and the
      state namespace's base (``state``) all follow — the one way a caller moves a
      directory without any consumer knowing (``--path data=<dir>``, a sandboxed
      test run). A name no builder declares is a ``ValueError``: a typo must not
      silently add a ``[path]`` row nobody reads.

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
    if ui_file is not None and str(ui_file) != str(file):
        # The preferences file joins the same namespace: registered explicitly,
        # so load() reads it and flush() writes it back like the main one.
        register_file(ns, ui_file, force=True)
    ns.main_file = layer

    # Built once: the items and the two bases below share the same values.
    paths = {name: build(app_name, app_author) for name, build in builders}
    if path_overrides:
        # The caller's statement beats the platform default: an overridden
        # directory becomes the *item's default*, so every consumer that reads
        # ``[path] <name>`` (and every ``${path:<name>}`` reference) follows it
        # without the consumer knowing anything changed.
        unknown = sorted(set(path_overrides) - set(paths))
        if unknown:
            raise ValueError(
                f"no such platform directory: {', '.join(unknown)}; "
                f"the names are {', '.join(sorted(paths))}"
            )
        for name, value in path_overrides.items():
            paths[name] = Path(value).expanduser()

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

    # ``[ui]``: the preferences file's own rows, plus the interpolation mirrors on
    # the main file (see UI_MIRROR_ITEMS — ``[path] icons`` composes ${ui:theme}
    # and a reference cannot cross files).
    if ui_file is not None:
        ui_target = file if str(ui_file) == str(file) else ui_file
        for path, value in ui_shipped:
            if get_item(ns, ui_target, path) is not None:
                continue
            register_item(
                ns,
                ConfigItem(path=path, file=ui_target, annotation=str,
                           default=value),
            )
        # A mirror only makes sense when the real row lives in another file.
        if str(ui_target) != str(file):
            for path in UI_MIRROR_ITEMS:
                if get_item(ns, file, path) is not None:
                    continue
                default = _mirror_default(ns, ui_target, path)
                register_item(
                    ns,
                    ConfigItem(path=path, file=file, annotation=str,
                               default=default),
                )
            # The rows that moved out of the main file may still be in a user's
            # copy of it: declared here (same channel as the mirrors, see
            # UI_LEGACY_ITEMS) so the first read is silent, then moved over by
            # adopt_legacy_ui_rows.
            for path in UI_LEGACY_ITEMS:
                if get_item(ns, file, path) is not None:
                    continue
                default = _mirror_default(ns, ui_target, path)
                register_item(
                    ns,
                    ConfigItem(path=path, file=file, annotation=str,
                               default=default),
                )

    # ``[viewer]``: the detail page's keys. Declared here, before the first read,
    # for the reason given on :data:`VIEWER_KEY_DEFAULTS` — the annotation is the
    # name the UI registers later (``"KeyBinding"``), so a read is typed while
    # ``configue`` still imports no Qt.
    for name, text in viewer_keys:
        path = (VIEWER_SECTION, name)
        if get_item(ns, file, path) is not None:
            continue
        register_item(
            ns,
            ConfigItem(
                path=path, file=file, annotation="KeyBindings", default=text),
        )

    # ``[detail]``: the page's own key layer — one **set** of keys per action.
    for name, text in detail_keys:
        path = (DETAIL_SECTION, name)
        if get_item(ns, file, path) is not None:
            continue
        register_item(
            ns,
            ConfigItem(
                path=path, file=file, annotation="KeyBindings", default=text),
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

    # The class views over the three sections: declared after the rows above exist,
    # so each field shares the row that already carries the computed default.
    _declare_section_views(file)

    return ns


# ---------------------------------------------------------------------------
# wiring: phase 1 — decide the environment, run the declarations
# ---------------------------------------------------------------------------

def _main_file_location(config_file: str | Path | None) -> Path | None:
    """The caller's config-file spelling as an absolute location, or ``None``.

    The path namespace of a process is its cwd, so a relative spelling is read
    against it here — once, and never again: after this the location is absolute, so
    a later ``os.chdir`` cannot re-point a key that was already decided. The result
    is resolved (``strict=False``), so ``.`` / ``..`` collapse and the file a read
    opens is the file a write-back replaces.
    """
    if config_file is None:
        return None
    location = Path(config_file).expanduser()
    if not location.is_absolute():
        location = Path.cwd() / location
    return location.resolve(strict=False)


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


def _argv_of(container: Container) -> Startup | None:
    """容器里的 ``"argv"``（入口那一层的解析结果）；没有 → ``None``。

    :func:`registry_config` 的 ``config_file`` / ``path_overrides`` 缺省时从这里
    读：「这次启动读哪份配置」是 ``entry.bootstrap.setup_argv`` 解析 argv 之后
    写进容器的事实，配置层不重新解析命令行、也不认识它的语法 —— 它只认那个对象
    上的两个字段（duck-typed）。容器可能是个只有 ``set`` 的最小假件（单测），
    所以按「有没有 ``get``」来问，而不是假设类型。
    """
    getter = getattr(container, "get", None)
    if getter is None:
        return None
    return getter("argv")


def registry_config(
    container: Container,
    *,
    namespace: Namespace | None = None,
    config_file_name: ConfigFile = CONFIG_FILE_NAME,
    config_file: str | Path | None = None,
    cache_file_name: str | None = None,
    config_dir: ConfigFile | None = None,
    cache_dir: ConfigFile | None = None,
    app: str | None = None,
    author: str | None = None,
    builders: Iterable[tuple[str, Callable[..., Path]]] = PATH_BUILDERS,
    path_overrides: Mapping[str, str | Path] | None = None,
) -> ConfigSpec:
    """Phase 1: register the config files and collect the spec in the container.

    Steps, in dependency order:

    1. the application identity (``app`` / ``author``): the caller's, else
       :data:`APP_NAME` / :data:`APP_AUTHOR` (``albuswall.__about__``);
    2. the *location* of the main config file: when ``config_file`` is given, that
       path is pinned on the main file's key (:func:`set_file_path`) and its
       directory becomes the ``config`` directory of step 3, so a file outside the
       platform config directory is read, written and re-seeded where it lives
       while every ``@configclass(file=...)`` declaration keeps matching;
    3. :func:`declare_config` — main file, ``path.*`` items, the two base dirs;
    4. the cache directory: ``cache_dir``, else the ``("path", "cache")`` item the
       declaration just registered (the platform cache directory by default);
    5. the cache namespace: a fresh :class:`~.models.Namespace` with one manually
       registered file and the cache directory as its base;
    6. both directories are **seeded** (:func:`albuswall.infrastructure.seed.
       ensure_config_files`): the shipped ``config.ini`` / ``ui.ini`` /
       ``log_config.ini`` and the cache template are copied in when missing, an
       existing file is never overwritten, and a directory seeded by an older config
       *resource version* gets the files that version did not have yet;
    7. ``container.set(CONFIG_SPEC_KEY, spec)``.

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
        config_file: the main config file's **location** — a file path, relative
            to the cwd or absolute. ``None`` → the container's ``"argv"``, else the
            key stays base-bound, i.e. read from ``<config_dir>/<config_file_name>``. When given, the path's
            directory also becomes the config directory (unless ``config_dir`` says
            otherwise), so the files next to it (``ui.ini``, ``log_config.ini`` via
            ``${path:config}``, the theme root) are resolved there too — the whole
            point of a self-contained run directory. ``None`` also drops a pin
            left by an earlier call, so "no file given" means "read it from the
            base dir", never "keep whatever that other boot decided".
        cache_file_name: cache file key; ``None`` → the cache seeder's
            ``CACHE_FILE_NAME``.
        config_dir: main config directory override; ``None`` → the platform one
            (or ``config_file``'s directory when that was given).
        cache_dir: cache directory override; ``None`` → the ``path.cache`` item.
        app / author: identity overrides for the directory builders.
        builders: the ``(item name, builder)`` table of :func:`declare_config`.
        path_overrides: per-directory overrides, ``{name: directory}`` over
            :data:`PATH_BUILDERS`' names (``config`` / ``data`` / ``cache`` /
            ``state`` / ``log`` / ``runtime`` / ``temp`` / ``preference``);
            ``None`` → the container's ``"argv"``, else the platform directories. ``{"config": <dir>}`` is the same
            statement as ``config_dir``.

    Returns:
        The :class:`ConfigSpec`, also stored under :data:`CONFIG_SPEC_KEY`.
    """
    app_name = APP_NAME if app is None else app
    app_author = APP_AUTHOR if author is None else author

    # 位置的两个来源：显式参数压过容器里那份 argv 解析结果（后者由
    # ``entry.bootstrap.setup_argv`` 写进容器）。都没给 = 平台默认 + 不在文件里
    # 钉位置。
    where = _argv_of(container)
    if where is not None:
        if config_file is None:
            config_file = where.config_file
        if path_overrides is None:
            path_overrides = where.paths or None

    overrides: dict[str, Path] = {
        name: Path(value).expanduser() for name, value in (path_overrides or {}).items()
    }
    main_path = _main_file_location(config_file)
    if main_path is not None:
        # The pinned location *is* the config directory: a file the caller pointed
        # at carries its neighbours with it (ui.ini, log config, themes).
        overrides.setdefault("config", main_path.parent)

    main_ns = DefaultNamespace if namespace is None else namespace
    declare_config(
        main_ns,
        file=config_file_name,
        app=app_name,
        author=app_author,
        builders=builders,
        base=config_dir,
        path_overrides=overrides or None,
    )
    # After the declaration, never before: declare_config owns the key's default
    # spelling, the pin only moves its location.
    if main_path is not None:
        set_file_path(config_file_name, main_path)
    else:
        clear_file_path(config_file_name)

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

def setup_config(container: Container) -> Configue:
    """Phase 2: assemble the facade over main + cache + state and read its files.

    Steps, in dependency order:

    1. :data:`CONFIG_SPEC_KEY` must be in the container (:func:`registry_config`
       ran): a missing spec is a boot-order error, not something to guess;
    2. the facade is built over three namespaces: ``default`` (main config),
       ``cache`` and ``state``;
    3. ``facade.load()`` reads every manually registered file; a file that cannot be
       read is reported and skipped (the facade's own reporter: a file that is not
       on disk is a warning, everything else an error with its traceback), so one
       bad file never costs the rest of the boot (after seeding, only a *deleted*
       file or an unreadable one gets here);
    4. :func:`adopt_legacy_ui_rows` moves the ``[ui]`` rows an old ``config.ini``
       still carries into the preferences file, and the move is written back
       **right away** (:func:`_flush_moved_rows`): a later ``reload()`` — the UI
       package re-reads the files in the plugin phase — would otherwise find the old
       lines still on disk and put them back;
    5. the facade goes into the container under ``config`` and ``configue`` — what
       the ``config`` slot and every consumer read;
    6. the facade's **lifecycle** closes here too, so the boot does not re-wire it:

       * ``on_exit`` → :meth:`~.configue.Configue.flush`: write back only the rows
         a caller changed (nobody changed anything → not one byte moves, ``load``
         wrote a clean file);
       * the ``config`` slot is resolved (:meth:`CoreApplication.resolve_slot
         <albuswall.core.application.CoreApplication.resolve_slot>`): the facade is
         already in the container, this runs the ``select_config`` hooks that can
         still replace it.

       Both need the **host** object, which lives in the container under ``"app"``
       (``CoreApplication`` puts itself there). No ``app`` — a bare container in a
       unit test — and they are simply not registered: the facade is still built,
       loaded and handed over.

    Args:
        container: duck-typed mapping (``set`` / ``require`` / ``get``).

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
    facade.load()
    if adopt_legacy_ui_rows(spec.namespace):
        _flush_moved_rows(facade)

    container.set(CONFIG_KEY, facade)
    container.set(CONFIGUE_KEY, facade)
    _close_facade(container, facade)
    return facade


def _close_facade(container: Container, facade: Configue) -> None:
    """把门面的收尾挂上宿主：``on_exit`` 写回 + 解析 ``config`` 槽位。

    两个动作的宿主对象就在容器的 ``"app"`` 项里（``CoreApplication`` 在构造时
    写进去）：

    * ``on_exit`` 是 ``Application`` 门面的 classmethod（挂钩子的唯一公开口，
      写的是同一张进程级表），在**函数里**延迟 import —— 本包在 import 期不认
      应用层的任何模块（见模块 docstring 的那条自足性承诺），而这一句要的正是
      那个门面；
    * ``resolve_slot("config")`` 用容器里那个宿主自己的方法，跑
      ``select_config`` 钩子（宿主可以在这里换掉门面，所以必须在门面已经进容器
      之后）。

    容器里没有宿主（单测直接调 :func:`setup_config` 的那种）就两样都不挂：门面
    照样造好、load 好、交给容器。
    """
    getter = getattr(container, "get", None)
    app = getter("app") if getter is not None else None
    if app is None:
        return
    from albuswall.core import Application

    Application.on_exit(facade.flush)
    app.resolve_slot("config")


def namespace_of(
    container: object,
    *,
    name: str = DEFAULT_NAMESPACE_NAME,
) -> Namespace | None:
    """容器里那个 ``Configue`` 门面的某个命名空间（默认 ``default``）；没有门面 → ``None``。

    **这是「容器 → 命名空间」唯一的一份实现**：装配路径上读配置的每一处
    （``cli.bootstrap`` 的两个开关、``plugin.conf`` 的 ``[plugin] main_loop``、
    ``ui.bootstrap`` 的界面声明、以及任何插件）都走它，免得「门面没建好 / 没有
    门面 / 命名空间不在里面」这三种边界各写一遍、各有一份不同的兜底。

    门面取 :data:`CONFIGUE_KEY`（``setup_config`` 写进去的那个键）。两种「拿不到」
    都返回 ``None``，由调用方决定什么意思：读开关的一方退回
    :data:`~albuswall.configue.registry.DefaultNamespace`（配置项无值 → 按启用 /
    默认处理），要「必须有个门面」的一方自己 ``require``。

    Args:
        container: duck-typed mapping（``get`` 就够；没有 ``get`` → ``None``）。
        name: 命名空间名；默认 ``default``（主配置文件那个）。

    Returns:
        那个 :class:`~.models.Namespace`，或者 ``None``。
    """
    getter = getattr(container, "get", None)
    facade = getter(CONFIGUE_KEY) if getter is not None else None
    if facade is None:
        return None

    # 真门面（``Configue``）走 ``get_namespace``；只暴露 ``namespaces`` 的替身
    # （单测里那两个假件）走映射 —— 两种都是「门面」这一层的合法形状。
    get_namespace = getattr(facade, "get_namespace", None)
    if callable(get_namespace):
        try:
            namespace: Namespace = get_namespace(name)
        except Exception:
            logging.getLogger(__name__).debug(
                "namespace_of: facade has no %r namespace", name, exc_info=True)
            return None
        return namespace
    namespaces = getattr(facade, "namespaces", None)
    if not isinstance(namespaces, Mapping):
        return None
    found = namespaces.get(name)
    return found if isinstance(found, Namespace) else None


def _flush_moved_rows(facade: Configue) -> None:
    """写回刚搬完家的那几行（只此一次，失败只记警告）。

    迁移不是"配置改坏了"，所以写不进去也不该炸启动：行还留着脏标记，进程退出时
    那次 ``flush`` 会再试一遍，而"搬过了"这件事由 :func:`is_deleted` 记住。
    """
    def warn(label: str, path: str, exc: BaseException) -> None:
        _logger.warning(
            "namespace %r: file %r could not be written back after the [ui] move: %s",
            label, path, exc, exc_info=exc,
        )

    try:
        facade.flush(on_error=warn)
    except Exception:                        # noqa: BLE001 - 迁移失败不该拦住启动
        _logger.warning("writing back the moved [ui] rows failed", exc_info=True)
