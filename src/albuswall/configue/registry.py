# registry: file-first table operations (heap-style: namespace comes first).

"""Three tables live here — files / config_items / item_states — and each concept
has exactly one implementation:

- every insert is ``_insert_file`` or the item branch of :func:`register_item`;
- every lookup is ``_locate`` (``file row -> item key``), read leniently by
  :func:`get_value` / :func:`get_raw` / :func:`is_loaded` / :func:`is_dirty` and
  strictly by ``_item_key``;
- every value write is ``_write``, wrapped by :func:`set_value` (a caller wrote
  a value), :func:`set_text` (a caller wrote *text*), :func:`delete_value` (a
  caller asked for the entry to leave the file) and ``_write_loaded`` (a loader
  mirrored the file);
- every *row* deletion is ``_delete_item`` — one row deep, so the two unregister
  verbs differ only in how far they reach; a deletion of the row's *entry in the
  file* is the third content answer of ``_write``, not a row deletion.

Value *reads* are resolved here too: :func:`get_value` is the one place that
applies the resolver (interpolate -> convert) to a stored value, so point reads
and bulk reads agree; :func:`get_raw` is its unresolved twin.
"""

from __future__ import annotations

from typing import Iterable, Iterator, Optional, cast

from albuswall.utils.normalize import normalize_path

from ._path import _is_absolute_key
from .exceptions import (
    FileAlreadyRegisteredError,
    FileHasDependentItemsError,
    FileNotRegisteredError,
    ItemAlreadyRegisteredError,
    ItemHasDependentItemsError,
    ItemHasNoValueError,
    ItemNotRegisteredError,
)
from .models import (
    ConfigItem,
    FileRecord,
    ItemState,
    Namespace,
    current_namespace_id,
    new_namespace_id,
    snapshot,
)
from .resolver import _serves_key, convert, convert_container, interpolate
from .types import (
    _DELETED,
    _MISSING,
    MAIN_FILE,
    ConfigFile,
    ItemKey,
    LeafPredicate,
    NodeKey,
)

__all__ = [
    "DefaultNamespace",
    "new_namespace",
    "current_nw_id",
    "register_file",
    "get_file",
    "unregister_file",
    "register_item",
    "get_item",
    "unregister_item",
    "items_of",
    "require_item",
    "get_value",
    "get_raw",
    "require_value",
    "set_value",
    "set_text",
    "delete_value",
    "is_file_loaded",
    "mark_file_loaded",
    "is_loaded",
    "is_dirty",
    "is_raw",
    "is_deleted",
    "iter_all",
    "iter_unloaded",
    "iter_dirty",
    "clear_dirty",
    "known_paths",
    "declared_leaves",
]

# ---------------------------------------------------------------------------
# namespace
# ---------------------------------------------------------------------------

def new_namespace(base_dir: Optional[ConfigFile] = None) -> Namespace:
    """A fresh namespace with its own id and, optionally, its base dir."""
    return Namespace(id=new_namespace_id(), base_dir=base_dir)


def current_nw_id() -> int:
    """Last issued namespace id."""
    return current_namespace_id()


DefaultNamespace = Namespace()

# ---------------------------------------------------------------------------
# shared lookups
# ---------------------------------------------------------------------------

def _file_row(
        namespace: Namespace,
        path: ConfigFile | FileRecord,
) -> Optional[FileRecord]:
    """Row of the files table; a spelling is normalized exactly once.

    Accepting a row as well as a spelling lets the loader resolve the position
    once per file instead of once per leaf. The row is still looked up by its
    key, so a dropped row cannot be resurrected by holding on to it.
    """
    if isinstance(path, FileRecord):
        return namespace.files.get(path.path)
    return namespace.files.get(_file_key(path))


def _file_key(path: ConfigFile) -> str:
    """Files-table key: the canonical spelling, and nothing more.

    One pure lexical rule (:func:`albuswall.utils.normalize.normalize_path`)
    collapses equivalent spellings and keeps the absolute-or-relative shape of
    the caller's spelling, because that shape *is* part of the identity: an
    absolute key names itself and is never joined to a base, a relative key is
    deliberately base-free.

    Neither is a location: no cwd, no symlink, no lookup — that is
    :func:`albuswall.configue.loader.resolve_path`. So this answers *who was
    registered* and the resolver answers *which file that is now*. The two shapes
    never merge: an absolute key must not collapse into the relative key of a
    same-named file, which would resolve against a different directory.
    """
    return normalize_path(path)


def _proper_prefixes(path: NodeKey) -> Iterator[NodeKey]:
    """Every strictly shorter path above ``path`` — the keys it makes non-leaves.

    The **one** definition of "strictly under", hence the one leaf rule: a path is
    a leaf when no other path of the same file has it among its proper prefixes.
    :func:`_leaf_paths` reads it over a set, :func:`_leaf_test` point-wise.
    """
    for i in range(1, len(path)):
        yield path[:i]


def _leaf_paths(paths: Iterable[NodeKey]) -> set[NodeKey]:
    """Leaf subset of one file's paths: no path in ``paths`` is strictly longer."""
    paths = set(paths)
    return paths - {pre for path in paths for pre in _proper_prefixes(path)}

# ---------------------------------------------------------------------------
# files table
# ---------------------------------------------------------------------------

def _insert_file(
        namespace: Namespace,
        path: ConfigFile,
        *,
        meta: Optional[dict] = None,
        force: bool = False,
        manual: bool,
        format: Optional[str] = None,
) -> FileRecord:
    """The only place a files-table row is created or re-used.

    The normalized key is the unique id. An implicit row (``manual=False``) is
    re-used and promoted when the caller is explicit; an explicit row plus
    ``force=False`` is :class:`~albuswall.configue.exceptions.FileAlreadyRegisteredError`;
    ``force=True`` re-uses it keeping its id (items hang off it) and merges
    ``meta``.

    ``format`` is recorded, never inferred: it is the format the caller *knows*
    this file is, and ``None`` leaves the row's own answer alone, so re-registering
    a file for another reason cannot forget what the last read established.
    """
    key = _file_key(path)
    row = namespace.files.get(key)
    if row is not None:
        if row.manual and not force:
            raise FileAlreadyRegisteredError(key)
        if meta:
            row.meta.update(meta)
        if manual:
            row.manual = True
        if format is not None:
            row.format = format
        return row
    row = FileRecord(
        id=namespace.new_file_id(),
        path=key,
        meta=dict(meta or {}),
        manual=manual,
        absolute=_is_absolute_key(key),
        format=format,
    )
    namespace.files[key] = row
    return row


def register_file(
        namespace: Namespace,
        path: ConfigFile,
        *,
        meta: Optional[dict] = None,
        force: bool = False,
        format: Optional[str] = None,
) -> FileRecord:
    """Register a file explicitly ("manual" registration).

    Only such a row is read by :meth:`albuswall.configue.configue.Configue.load`.
    Declaring an item on an unregistered file still works (see
    :func:`register_item`), but that row stays implicit until something calls
    this.

    ``format`` pins the parse type of this file, for a name whose suffix does not
    say it (``store.dat`` read as ``"kv"``) or for a format a plugin installed
    earlier under several names. Passing it here means
    :class:`~albuswall.configue.configue.Configue` — which calls ``load`` with no
    ``format`` — still reads and writes the right thing; omit it and the suffix
    decides.
    """
    return _insert_file(
        namespace, path, meta=meta, force=force, manual=True, format=format,
    )


def get_file(namespace: Namespace, path: ConfigFile | FileRecord) -> Optional[FileRecord]:
    """File row, or None — a row passed in is looked up by its own key."""
    return _file_row(namespace, path)


def unregister_file(
        namespace: Namespace,
        path: ConfigFile,
        *,
        cascade: bool = True,
) -> Optional[FileRecord]:
    """Drop a file row; items, states and the ``main_file`` reference go with it.

    ``namespace.main_file`` is cleared when it names this file: the interpolation
    default layer is *that* file's items, so a leftover key would silently empty
    every ``${name}`` that falls back to it. ``base_dir`` and the converters are
    not per file and stay.

    ``cascade=False`` refuses the drop while items hang off the row
    (``ON DELETE RESTRICT``); nothing is removed then. Unknown file → ``None``.
    """
    row = _file_row(namespace, path)
    if row is None:
        return None
    key = row.path
    fid = row.id
    victims = [k for k in namespace.config_items if k[0] == fid]
    if victims and not cascade:                       # emulate FK RESTRICT
        raise FileHasDependentItemsError(key, len(victims))
    for k in victims:                                 # emulate ON DELETE CASCADE
        _delete_item(namespace, k)
    del namespace.files[key]
    if namespace.main_file is not None and _file_key(namespace.main_file) == key:
        namespace.main_file = None                    # no dangling default layer
    return row

# ---------------------------------------------------------------------------
# items table
# ---------------------------------------------------------------------------

def _table_path(frow: FileRecord, path: NodeKey) -> NodeKey:
    """``path`` as the item table spells it: the file format's folding applied.

    A format may spell one node two ways (an INI file's header-less top level and
    its explicit ``[DEFAULT]`` section), and its reader emits one of them, so a
    declaration of the other spelling has to land on the same row — otherwise a
    write-back re-read leaves the old row behind and the next flush appends the
    value a second time.

    The rule belongs to the format, so it is asked for instead of restated:
    :func:`albuswall.configue.loader._item_path_normalizer` picks it from the row
    — the format the file is known to be (a recorded ``format=``), else its suffix.
    """
    from .loader import _item_path_normalizer    # lazy: loader imports this module
    return _item_path_normalizer(frow)(path)


def register_item(
        namespace: Namespace,
        item: ConfigItem,
        *,
        force: bool = False,
) -> ConfigItem:
    """Insert an item row; ``default`` is snapshotted here, so callers never copy.

    The file row is materialized on demand (implicit), so declarations may come
    before the file is registered. The stored ``file`` is the row's normalized key
    and the stored ``path`` its format spelling (see :func:`_table_path`), so
    neither ``./conf.ini`` / ``conf.ini`` nor ``("DEFAULT", "x")`` / ``("x",)``
    can become two rows. ``force=True`` replaces the row and drops its runtime
    state.
    """
    frow = _file_row(namespace, item.file)
    if frow is None:
        frow = _insert_file(namespace, item.file, manual=False)

    key, path = _row_key(frow, item.path)
    if key in namespace.config_items:
        if not force:
            raise ItemAlreadyRegisteredError(frow.path, path)
        namespace.item_states.pop(key, None)          # re-declaration resets runtime
    stored = snapshot(item.default)
    canonical = frow.path                             # normalized files-table key
    if stored is not item.default or item.file != canonical or path != item.path:
        item = ConfigItem(
            path=path,
            file=canonical,
            annotation=item.annotation,
            default=stored,
        )
    namespace.config_items[key] = item
    return item


def _row_key(frow: FileRecord, path: NodeKey) -> tuple[ItemKey, NodeKey]:
    """The item-table key of ``path`` in this row, plus the folded path it spells.

    The one place a ``(file row, path)`` becomes an item key.
    """
    table_path = _table_path(frow, path)
    return (frow.id, table_path), table_path


def _locate(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> tuple[Optional[FileRecord], Optional[ItemKey]]:
    """The one "file row -> item key" position: the single lookup both twins use.

    Every read starts here, so the lenient answers ("not there") and the strict
    ones (an error naming *which* part is missing) cannot disagree:

    ==================  ==========================================
    ``(None, None)``    the file is not registered
    ``(row, None)``     the file is registered, the path is not an item of it
    ``(row, key)``      the item exists
    ==================  ==========================================
    """
    frow = _file_row(namespace, file)
    if frow is None:
        return None, None
    key, _ = _row_key(frow, path)
    return frow, (key if key in namespace.config_items else None)


def get_item(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> Optional[ConfigItem]:
    """Item row, or None — either spelling of the format's path finds the row."""
    frow, key = _locate(namespace, file, path)
    return None if key is None else namespace.config_items[key]


def _item_key(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> ItemKey:
    """Key of a registered item — the one "must exist" check (strict twin of get_item)."""
    frow, key = _locate(namespace, file, path)
    if frow is None:
        # A row given as the file already spells its own key; a caller's
        # spelling goes through the one lexical rule.
        missing = file.path if isinstance(file, FileRecord) else _file_key(file)
        raise FileNotRegisteredError(missing)
    if key is None:
        raise ItemNotRegisteredError(frow.path, _table_path(frow, path))
    return key


def require_item(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> ConfigItem:
    """Item row, or File-/ItemNotRegisteredError."""
    return namespace.config_items[_item_key(namespace, file, path)]


def _delete_item(namespace: Namespace, key: ItemKey) -> ConfigItem:
    """The only place an item row is dropped: the row *and* what hangs off it.

    A state row left behind would be a row with no declaration to explain it,
    still answering :func:`is_loaded` / :func:`is_dirty` — and a ``dirty`` one
    would come back in every change set, unwritable, forever. A candidate source
    (:mod:`albuswall.configue.choices`) would be the same mistake from the other
    side: candidates of a row nobody declares any more.
    """
    item = namespace.config_items.pop(key)
    namespace.item_states.pop(key, None)
    namespace.item_choices.pop(key, None)
    return item


def _dependents_of(
        namespace: Namespace,
        fid: int,
        path: NodeKey,
) -> list[NodeKey]:
    """Stored paths of one file strictly *under* ``path`` — that row's children.

    "Dependent" and "non-leaf" are one relation read twice, so this asks the
    prefix question of :func:`_proper_prefixes` from the parent's side instead of
    defining a second subtree rule.
    """
    width = len(path)
    items = namespace.config_items
    return [
        p
        for (fid_, p) in items
        if fid_ == fid and len(p) > width and p[:width] == path
    ]


def unregister_item(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
        *,
        cascade: bool = True,
) -> Optional[ConfigItem]:
    """Drop one item row; its declared children and runtime state go with it.

    The item-table twin of :func:`unregister_file`, and the verb a declaration had
    no other way to express: a row nothing withdraws cannot be un-declared, and it
    keeps answering :func:`get_value`, keeps shortening
    :func:`declared_leaves`, and keeps being written back while ``dirty``.

    ``cascade=False`` refuses the drop while children hang off the row
    (``ON DELETE RESTRICT``, :class:`~albuswall.configue.exceptions.ItemHasDependentItemsError`);
    nothing is removed then. The file row, the converters and
    ``namespace.main_file`` are not per-item and stay: a ``${...}`` that still
    names the removed row fails at its own resolution.

    Lenient about absence: an unregistered file or path → ``None``, nothing raised.
    """
    frow = _file_row(namespace, file)
    if frow is None:
        return None
    key, table_path = _row_key(frow, path)
    if key not in namespace.config_items:
        return None
    dependents = _dependents_of(namespace, frow.id, table_path)
    if dependents and not cascade:                    # emulate FK RESTRICT
        raise ItemHasDependentItemsError(frow.path, table_path, len(dependents))
    for child in dependents:                          # emulate ON DELETE CASCADE
        _delete_item(namespace, (frow.id, child))
    return _delete_item(namespace, key)


def items_of(namespace: Namespace, file: ConfigFile | FileRecord) -> dict[NodeKey, ConfigItem]:
    """Items of one file, as a snapshot.

    TODO: O(n) scan; add ``namespace.file_index: dict[int, set[NodeKey]]`` if item
    count ever matters. The main table stays one dict.
    """
    frow = _file_row(namespace, file)
    if frow is None:
        return {}
    fid = frow.id
    return {
        p: item
        for (fid_, p), item in namespace.config_items.items()
        if fid_ == fid
    }

# ---------------------------------------------------------------------------
# runtime state (value / loaded / dirty)
# ---------------------------------------------------------------------------

def _stored(
        namespace: Namespace,
        key: ItemKey,
        item: ConfigItem,
) -> object:
    """The row's content as written: its text, else its value, else the default.

    One answer out of three channels: a text-mode row stores no value
    (``set_text`` leaves ``value`` _MISSING), so the text is what every reader —
    the resolver, the write-back, ``get_raw`` — sees. Falling back to
    ``ConfigItem.default`` is unchanged, and a row with no content at all — never
    written, or deleted (``delete_value``) — answers the default, text-free: a
    deletion is a fact about the *file*, which is why it is reported by
    ``iter_dirty`` rather than spelled here.
    """
    st = namespace.item_states.get(key)
    if st is not None:
        if st.text is not None:                   # text mode: the text *is* the content
            return st.text
        if st.value is not _MISSING:
            return st.value
    return item.default


def _state_of(namespace: Namespace, key: ItemKey) -> ItemState:
    """The row's state, created on first use (the only place one is inserted)."""
    st = namespace.item_states.get(key)
    if st is None:
        st = ItemState()
        namespace.item_states[key] = st
    return st


def _write(
        namespace: Namespace,
        key: ItemKey,
        value,
        *,
        loaded: Optional[bool] = None,
        dirty: bool = False,
        raw: bool = False,
        text: Optional[str] = None,
        deleted: bool = False,
) -> ItemState:
    """The single implementation of "write one content"; every caller wraps it.

    The flags land in the same state insert as the content, so a write that also
    knows the load flag builds one ``ItemState``. ``loaded=None`` means "leave the
    flag alone" (a caller's write does not un-read a row); ``dirty`` is always
    written, because both callers know it; ``raw`` / ``text`` / ``deleted`` are
    always written too, because they are the row's *other* content answers —
    anything that writes a value closes the text channel *and* the deletion, and
    :func:`set_text` (which stores no value) and :func:`delete_value` (which stores
    neither) are the two callers that open one of them. Who passes what is the
    *only* difference between :func:`set_value`, :func:`set_text`,
    :func:`delete_value` and ``_write_loaded``.
    """
    st = _state_of(namespace, key)
    st.value = value
    st.raw = raw
    st.text = text
    st.dirty = dirty
    st.deleted = deleted
    if loaded is not None:
        st.loaded = loaded
    return st


def _template_context(
        namespace: Namespace,
        fid: int,
        cache: Optional[dict[int, dict[NodeKey, object]]] = None,
) -> dict[NodeKey, object]:
    """Raw values of one file by path: the names a ``${...}`` may reference.

    *Raw* means "as stored": a value that is itself a template is expanded by the
    interpolator, which is what makes chains and cycles visible to it.

    Scope is deliberately **one file**. ``(file_id, path)`` is the unique key of an
    item, so a placeholder can never be ambiguous when a namespace holds several
    files with the same path; files cannot cross-reference. An item with no value
    is left *out*, so the name resolves nowhere instead of leaking ``MISSING``
    into the text.

    ``cache`` lets a bulk caller (:func:`iter_all`) build one context per file.
    """
    if cache is not None and fid in cache:
        return cache[fid]
    out = _values_by_path(namespace, fid)
    if cache is not None:
        cache[fid] = out
    return out


def _values_by_path(namespace: Namespace, fid: int) -> dict[NodeKey, object]:
    """Raw values of one file id by path; names with no value are left out."""
    out: dict[NodeKey, object] = {}
    for key, item in namespace.config_items.items():
        if key[0] != fid:
            continue
        value = _stored(namespace, key, item)
        if value is not _MISSING:                 # no value: not a referenceable name
            out[key[1]] = value
    return out


def _main_context(namespace: Namespace) -> dict[NodeKey, object]:
    """Items of the main config file: the namespace-wide fallback layer.

    The namespace's own ``main_file``, else :data:`albuswall.configue.types.MAIN_FILE`;
    ``${name}`` looks in the value's own file first, then here. They are ordinary
    config items, so no second table exists.

    :func:`unregister_file` clears ``main_file`` when the file it names is
    dropped, so this layer never points at a missing key.
    """
    frow = _file_row(namespace, namespace.main_file or MAIN_FILE)
    if frow is None:
        return {}
    return _values_by_path(namespace, frow.id)


def _interpolation_layers(
        namespace: Namespace,
        fid: int,
        cache: Optional[dict[int, dict[NodeKey, object]]] = None,
) -> list[dict[NodeKey, object]]:
    """Context layers, highest priority first: own file, then the default layer."""
    layers = [_template_context(namespace, fid, cache)]
    defaults = _main_context(namespace)
    if defaults:
        layers.append(defaults)
    return layers


def _resolve(
        namespace: Namespace,
        fid: int,
        item: ConfigItem,
        value: object,
        cache: Optional[dict[int, dict[NodeKey, object]]] = None,
) -> object:
    """Interpolate a template, then convert the text to the declared type.

    Resolution happens on *read*, so the stored value stays exactly what the
    loader wrote and the row can be re-read after its references change.

    - a non-str value is already typed: JSON natives and Python defaults are never
      re-parsed. A container is the only value walked, and only into its **text
      leaves** (:func:`albuswall.configue.resolver.convert_container`);
    - a str without ``$`` is plain text, converted but never rescanned;
    - a str with ``$`` goes through the interpolator, which owns *every* dollar's
      meaning (``${name}`` expands, ``$$`` is one literal ``$``, a lone ``$``
      stays). The fast path is therefore ``"$" in value``, not ``"${" in value``;
    - a str annotation is normally an unresolved forward reference, but this
      namespace may carry it as a target name; a name the resolver cannot serve
      falls back to the raw text. A *deferred annotation* spelled as a type
      expression of builtin names (``"int | None"`` / ``"Dict[str, int]"``, what
      ``from __future__ import annotations`` makes of every declaration) is served
      like the type it spells, not left as text;
    - a **text-mode** row (:func:`set_text`) interpolates and then stops: the
      caller wrote text, not a value, so the annotation is not applied and the
      answer stays a str. Every other step — the ``$`` scan, the layers, the
      cycle and missing-reference errors — is the same code path.
    """
    if not isinstance(value, str):
        return convert_container(namespace, value, item.annotation)
    if "$" in value:                            # the interpolator owns every '$'
        value = interpolate(value, _interpolation_layers(namespace, fid, cache))
    state = namespace.item_states.get((fid, item.path))
    if state is not None and state.raw:         # text mode: never converted
        return value
    annotation = item.annotation
    if isinstance(annotation, str) and not _serves_key(namespace, annotation):
        return value
    return convert(namespace, value, annotation)


def get_value(
        namespace: Namespace,
        file: ConfigFile,
        path: NodeKey,
) -> object:
    """Current value, resolved: interpolated, then converted.

    Falls back to ``ConfigItem.default``, and returns ``_MISSING`` when the file or
    the item is not registered — the lenient twin of :func:`require_value`.
    ``item.annotation`` decides the final type, so a field annotated ``int`` reads
    an int from an INI string.

    ``${name}`` is scoped to the item's own file, plus the default layer of
    ``namespace.main_file`` (else :data:`albuswall.configue.types.MAIN_FILE`); the
    value's own file always wins.

    A **text-mode** row (:func:`set_text`) is interpolated but never converted, so
    it answers a str whatever ``item.annotation`` says; :func:`is_raw` is how a
    caller tells the two shapes apart.

    The path is an item path in any spelling the format folds together, so
    ``("DEFAULT", "x")`` and ``("x",)`` of an INI file are one row. A file that
    spells one entry twice was already collapsed when it was read: *which*
    occurrence survives is the reader's business, never a promise of this function.
    """
    frow, key = _locate(namespace, file, path)
    if key is None:
        return _MISSING
    item = namespace.config_items[key]
    return _resolve(namespace, frow.id, item, _stored(namespace, key, item))


def require_value(
        namespace: Namespace,
        file: ConfigFile,
        path: NodeKey,
) -> object:
    """Current value of a registered item that has one — the strict twin of get_value.

    Two guards, in this order: the row must be registered
    (``FileNotRegisteredError`` / ``ItemNotRegisteredError``), and it must hold a
    value — a declared default, or something a loader wrote — else
    :class:`~albuswall.configue.exceptions.ItemHasNoValueError`.

    For callers that read a declared field as an ordinary attribute: a field nobody
    set is an error where it is read. Everything else — interpolation, conversion,
    the default layer — is ``get_value``'s path.
    """
    key = _item_key(namespace, file, path)
    item = namespace.config_items[key]
    value = _resolve(namespace, key[0], item, _stored(namespace, key, item))
    if value is _MISSING:                      # declared, but nobody ever set it
        # A stored row's ``file`` is the files-table key (``register_item``
        # canonicalizes it), and the error names it exactly as it is stored.
        raise ItemHasNoValueError(cast(str, item.file), path)
    return value


def get_raw(
        namespace: Namespace,
        file: ConfigFile,
        path: NodeKey,
) -> object:
    """Stored value as written: no interpolation, no conversion.

    The twin of :func:`get_value` for read-modify-write by a caller. The
    package's own write-back reads its change set through :func:`iter_dirty`,
    which yields the same raw value without a per-row lookup — plus the one answer
    that is not a value at all, ``DELETED``, for a row :func:`delete_value` asked
    to remove from the file. Fallbacks, path spellings and the duplicate rule are
    :func:`get_value`'s.

    A text-mode row (:func:`set_text`) answers its *text*: that is the content the
    writer will put in the file, templates and all.
    """
    frow, key = _locate(namespace, file, path)
    if key is None:
        return _MISSING
    item = namespace.config_items[key]
    return _stored(namespace, key, item)


def set_value(
    namespace: Namespace,
    file: ConfigFile,
    path: NodeKey,
    value,
) -> None:
    """Write the current value; the item must be registered.

    The value is stored verbatim (a loader writes the text it read) and
    :func:`get_value` resolves it on read. This is the *caller's* write path: the
    value is trusted as given, and the row is marked dirty unconditionally — "the
    caller wrote it" is the fact recorded, and the write-back run decides for
    itself whether the file already agrees.

    One content answer at a time: this write closes text mode and a pending
    deletion, so a row a caller previously gave with :func:`set_text` — or asked to
    remove with :func:`delete_value` — reads (and writes) as a value again.
    """
    st = _write(namespace, _item_key(namespace, file, path), value, dirty=True)


def set_text(
    namespace: Namespace,
    file: ConfigFile,
    path: NodeKey,
    text: str,
) -> None:
    """Write the row as *text*: stored verbatim, written back as-is, read back
    interpolated but **not** converted.

    The advanced twin of :func:`set_value`, for a caller that means "the file
    should contain exactly this text" — a ``${name}`` template, a hand-tuned
    expression, a value that is not yet a valid instance of the declared type.
    ``${name}`` still expands on read (same interpolator, same layers, same cycle
    and missing-reference errors); what changes is the last step of
    :func:`get_value`: the declared annotation is **not** applied, so a ``Path``
    row reads back a str and an ``int`` row is not parsed. A caller that also wants
    the value can read it after the write; the write itself validates nothing, like
    :func:`set_value`.

    Text mode is the second content channel: it stores no value (``value`` ends
    _MISSING), the write-back emits this exact text (via :func:`iter_dirty` /
    :func:`get_raw`), and a later :func:`set_value` / :func:`delete_value` — or a
    loader re-reading the file — closes it.

    :raises TypeError: ``text`` is not a str.
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    _write(
        namespace,
        _item_key(namespace, file, path),
        _MISSING,
        dirty=True,
        raw=True,
        text=text,
    )


def delete_value(
    namespace: Namespace,
    file: ConfigFile,
    path: NodeKey,
) -> None:
    """Ask for the row's **entry to be removed from its file**; the item stays.

    The third content answer of a row, next to a value (:func:`set_value`) and a
    text (:func:`set_text`): the caller says "this node must not be in the file",
    and the write-back (:func:`albuswall.configue.writer.flush`) deletes it —
    the entry itself, and for a container row the whole subtree under its path.
    Nothing touches the disk here: like every caller's write, this only marks the
    row (``dirty``) and waits for a flush.

    Deleting is *not* the same as :func:`set_value` with ``MISSING``: that one says
    "this row has no value to write", so the line on disk is left exactly as it
    was, while this one says the line has to go. It is also not
    :func:`unregister_item`: the declaration survives, which is what keeps the row
    readable — with no entry in the file it falls back to ``ConfigItem.default``
    again — and keeps the format's spelling (a later :func:`set_value` writes the
    entry back at the same path).

    A row with no content at all (never written, or already deleted) cannot be
    deleted twice: it has no entry anywhere, so the second call is still a plain
    state write, and the flush that finds no line to remove is a no-op.

    :raises FileNotRegisteredError: the file is not registered.
    :raises ItemNotRegisteredError: the path is not an item of that file.
    """
    _write(
        namespace,
        _item_key(namespace, file, path),
        _MISSING,
        dirty=True,
        deleted=True,
    )


def _write_loaded(
    namespace: Namespace,
    file: ConfigFile | FileRecord,
    path: NodeKey,
    value,
) -> None:
    """Write a value a loader just read: the same write, clean, and loaded.

    Private and absent from ``__all__``: it is not a second public way to write a
    value, it is :func:`albuswall.configue.loader.load` mirroring a file. The value
    comes *from* the file, so the row ends ``loaded=True, dirty=False`` — and the
    text channel closes, because the file, not a caller's text, is now the truth.
    A pending deletion closes too: the entry is back in the file, so the row is an
    ordinary row again.
    """
    _write(
        namespace,
        _item_key(namespace, file, path),
        value,
        loaded=True,
        dirty=False,
    )


def is_file_loaded(namespace: Namespace, file: ConfigFile | FileRecord) -> bool:
    """Whether ``file`` has been read into this namespace.

    The file-level twin of :func:`is_loaded`, and the flag the loader's guard asks
    before touching the disk. It lives on the file row rather than being derived
    from the items because a file may legitimately be read with nothing applied
    (an empty file, or every key filtered out). Unregistered file → False.
    """
    frow = _file_row(namespace, file)
    return frow is not None and frow.loaded


def mark_file_loaded(namespace: Namespace, file: ConfigFile | FileRecord) -> bool:
    """Record that ``file`` was read; returns whether the flag flipped.

    Called by the loader after the leaves, never before, so a read that raised
    leaves the file unmarked and retryable. Unknown file → False, nothing created.
    """
    frow = _file_row(namespace, file)
    if frow is None:
        return False
    flipped = not frow.loaded
    frow.loaded = True
    return flipped


def is_loaded(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> bool:
    """Loaded flag; unregistered or state-less counts as False."""
    _, key = _locate(namespace, file, path)
    if key is None:
        return False
    st = namespace.item_states.get(key)
    return st is not None and st.loaded


def is_dirty(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> bool:
    """Dirty flag: the row has a caller-written value still to be written back."""
    _, key = _locate(namespace, file, path)
    if key is None:
        return False
    st = namespace.item_states.get(key)
    return st is not None and st.dirty


def is_raw(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> bool:
    """Text-mode flag: the row's content is the text a caller wrote, not a value.

    The twin of :func:`is_dirty` for the *content* channel, and the question a
    caller asks before trusting the type of :func:`get_value`: a text-mode row
    answers a str whatever its annotation says. Unregistered or state-less counts
    as False (the :func:`is_loaded` rule).
    """
    _, key = _locate(namespace, file, path)
    if key is None:
        return False
    st = namespace.item_states.get(key)
    return st is not None and st.raw


def is_deleted(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        path: NodeKey,
) -> bool:
    """Deletion flag: the row's entry must not be in the file.

    The third content answer, next to the value and the text mode, and what
    :func:`delete_value` writes. It stays set after the flush that removed the
    entry (the file still does not hold it), so the flag answers "the row has no
    line in the file", not "a removal is pending" — that second question is
    :func:`is_dirty` combined with this one, and it is what the write-back's change
    set reports. A value write (:func:`set_value` / :func:`set_text`) or a loader
    mirroring the file clears it.

    Unregistered or state-less counts as False (the :func:`is_loaded` rule).
    """
    _, key = _locate(namespace, file, path)
    if key is None:
        return False
    st = namespace.item_states.get(key)
    return st is not None and st.deleted


def _mark_loaded(
        namespace: Namespace,
        file: ConfigFile | FileRecord,
        paths: Iterable[NodeKey],
) -> int:
    """Bulk form of the load flag: registered paths -> ``loaded=True``.

    Private: the public author of the load flag is the loader, which has the values
    too and therefore writes value and flag in one insert (:func:`_write_loaded`).
    This is the primitive for "these rows were read, I only have the paths".
    """
    frow = _file_row(namespace, file)
    if frow is None:
        return 0
    items = namespace.config_items
    hit = 0
    for p in paths:
        k, _ = _row_key(frow, p)
        if k not in items:
            continue
        st = _state_of(namespace, k)
        if not st.loaded:
            st.loaded = True
            hit += 1
    return hit

# ---------------------------------------------------------------------------
# bulk reads
# ---------------------------------------------------------------------------

def iter_all(
        namespace: Namespace,
        file: Optional[ConfigFile | FileRecord] = None,
) -> Iterator[tuple[ConfigItem, object, bool]]:
    """(item, resolved_value, loaded) for every item; value already falls back.

    ``resolved_value`` is what :func:`get_value` would return, so a bulk caller
    never sees a different value than a point read.
    """
    fid: Optional[int] = None
    if file is not None:
        frow = _file_row(namespace, file)
        if frow is None:
            return
        fid = frow.id

    states = namespace.item_states
    contexts: dict[int, dict[NodeKey, object]] = {}
    for k, item in namespace.config_items.items():
        if fid is not None and k[0] != fid:
            continue
        st = states.get(k)
        value = _resolve(namespace, k[0], item, _stored(namespace, k, item), contexts)
        yield item, value, st is not None and st.loaded


def iter_unloaded(
        namespace: Namespace,
        file: Optional[ConfigFile | FileRecord] = None,
) -> Iterator[ConfigItem]:
    """Every item never written by a loader."""
    fid: Optional[int] = None
    if file is not None:
        frow = _file_row(namespace, file)
        if frow is None:
            return
        fid = frow.id
    states = namespace.item_states
    for k, item in namespace.config_items.items():
        if fid is not None and k[0] != fid:
            continue
        st = states.get(k)
        if st is None or not st.loaded:
            yield item


def iter_dirty(
        namespace: Namespace,
        file: Optional[ConfigFile | FileRecord] = None,
) -> Iterator[tuple[ConfigItem, object]]:
    """(item, change) for every row a caller changed and nothing wrote back.

    The change set of a write-back run. ``change`` is the **raw** value
    (:func:`get_raw`): what gets written back is the text the caller stored,
    templates and all — and for a text-mode row (:func:`set_text`) that is
    literally the text it holds, not a rendering of a value. The one other answer
    is :data:`albuswall.configue.types.DELETED`, for a row :func:`delete_value` asked
    to remove from the file: that change has no value to spell, it says the entry
    must go, so it must not be reported as ``MISSING`` (which means "write
    nothing at all").

    O(n) over the items table — a second index would be a second truth about
    dirtiness.
    """
    fid: Optional[int] = None
    if file is not None:
        frow = _file_row(namespace, file)
        if frow is None:
            return
        fid = frow.id
    states = namespace.item_states
    for k, item in namespace.config_items.items():
        if fid is not None and k[0] != fid:
            continue
        st = states.get(k)
        if st is not None and st.dirty:
            yield item, (_DELETED if st.deleted else _stored(namespace, k, item))


def clear_dirty(
        namespace: Namespace,
        file: Optional[ConfigFile | FileRecord] = None,
        *,
        paths: Optional[Iterable[NodeKey]] = None,
) -> int:
    """Clear the dirty flag; returns how many rows actually flipped.

    Where a write-back run lands after a successful write. Three scopes: no
    ``file`` and no ``paths`` clears everything; a ``file`` alone clears that
    file's rows; ``paths`` narrows it (of that file, or of every file when no
    ``file`` is given). Unknown file / path is skipped, never an error.

    Only dirtiness goes: text mode and deletion are *content*, not a pending
    change, so a cleared text-mode row still reads (and re-writes) its text, and a
    cleared deleted row still holds no entry in the file.
    """
    states = namespace.item_states
    if file is None and paths is None:
        victims = list(states.values())
    else:
        fid: Optional[int] = None
        frow: Optional[FileRecord] = None
        if file is not None:
            frow = _file_row(namespace, file)
            if frow is None:
                return 0
            fid = frow.id
        if paths is None:
            victims = [st for k, st in states.items() if k[0] == fid]
        else:
            wanted = (
                set(paths) if frow is None
                else {_row_key(frow, p)[1] for p in paths}
            )
            victims = [
                states[k]
                for k in states
                if k[1] in wanted and (fid is None or k[0] == fid)
            ]
    hit = 0
    for st in victims:
        if st.dirty:
            st.dirty = False
            hit += 1
    return hit


def known_paths(namespace: Namespace, file: ConfigFile | FileRecord) -> set[NodeKey]:
    """Declared paths of one file, the whole subtree included.

    The allow-list shape of "what this file declares"; what bounds a loader's
    expansion is its leaf subset, :func:`declared_leaves`.
    """
    frow = _file_row(namespace, file)
    if frow is None:
        return set()
    fid = frow.id
    return {k[1] for k in namespace.config_items if k[0] == fid}

# ---------------------------------------------------------------------------
# leaf test: per file, a path is a leaf iff no longer path sits under it.
# Two shapes, one rule — the declared set (public: what the loader bounds with)
# and the predicate the readers ask it point-wise (_leaf_test, internal).
# ---------------------------------------------------------------------------

def declared_leaves(namespace: Namespace, file: ConfigFile | FileRecord) -> set[NodeKey]:
    """Paths of one file that the item table holds as *leaves*.

    The set a loader bounds its expansion with: a path in it is **one value**, so
    the content the file puts under it — a JSON subtree, or every entry of an INI
    section — belongs to that single row.

    Leaf-ness is the registry's own definition, not the annotation's: a path is a
    leaf when no registered path is strictly longer under it, so declaring ``db``
    as a ``dict`` and then ``db.host`` keeps ``db`` a non-leaf. The set describes
    the item table *as it is now*, which is why a dict leaf is declared before the
    file that fills it is read.

    Returned as a snapshot (a new set): loaders take it once, before they register
    what they read, so a row appearing mid-stream cannot move the boundary.
    Unknown file → empty set.
    """
    return _leaf_paths(known_paths(namespace, file))


def _leaf_test(
    namespace: Namespace,
    file: ConfigFile | FileRecord,
) -> Optional[LeafPredicate]:
    """One file's leaf rule in the shape a reader asks it: ``path -> bool``.

    ``flatten`` cuts a subtree at it, ``collect`` gathers an entry into it — the
    same set as :func:`declared_leaves`, read by membership. ``None`` means the
    file declares nothing, which lets a loader skip buffering a flat stream.

    Internal: the public answer to "what does this file declare" is the set.
    """
    declared = declared_leaves(namespace, file)
    if not declared:
        return None
    return lambda path: path in declared
