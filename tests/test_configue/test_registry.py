# test_registry: single-table ops, runtime state, batch reads, leaf sets.
"""The three tables live in registry.py; this file only exercises them.

- ``files``        : normalized path -> FileRecord   (primary, path unique)
- ``config_items`` : (file_id, path) -> ConfigItem   (static declarations)
- ``item_states``  : (file_id, path) -> ItemState    (runtime, lazily created)

``get_value`` / ``iter_all`` run through the resolver: interpolate, then convert
by annotation with the namespace's own ``converters`` / ``factories``.
Decorator semantics: see test_decorator.py.
"""

from pathlib import Path
from typing import Any

import pytest

from albuswall.configue import (
    DELETED,
    MAIN_FILE,
    MISSING,
    CircularReferenceError,
    ConfigItem,
    ConversionError,
    DefaultNamespace,
    FileAlreadyRegisteredError,
    FileHasDependentItemsError,
    FileNotRegisteredError,
    ItemAlreadyRegisteredError,
    ItemHasDependentItemsError,
    ItemHasNoValueError,
    ItemNotRegisteredError,
    ReferenceNotFoundError,
    clear_dirty,
    current_nw_id,
    declared_leaves,
    delete_value,
    get_file,
    get_item,
    get_raw,
    get_value,
    is_deleted,
    is_dirty,
    is_file_loaded,
    is_loaded,
    is_raw,
    items_of,
    iter_all,
    iter_dirty,
    iter_unloaded,
    known_paths,
    mark_file_loaded,
    new_namespace,
    register_converter,
    register_factory,
    register_file,
    register_item,
    require_item,
    require_value,
    set_text,
    set_value,
    unregister_file,
    unregister_item,
)
from albuswall.configue.registry import _mark_loaded, _write_loaded


def mark_loaded(ns, file, paths):
    """Private batch primitive: marks items seen, never writes a value."""
    return _mark_loaded(ns, file, paths)


# Full suite: opted in with ``-m full`` (root conftest.py).
pytestmark = pytest.mark.full


def make_item(path, *, file="f", annotation: Any = str, default=MISSING) -> ConfigItem:
    """Build a ConfigItem; ``path`` accepts the ``"a.b"`` shorthand.

    ``annotation`` is an ``Any``: a declared type, a forward-reference string, or
    any other target name the resolver is registered for.
    """
    if isinstance(path, str):
        path = tuple(path.split("."))
    return ConfigItem(path=path, file=file, annotation=annotation, default=default)


# ===========================================================================
# files table
# ===========================================================================

def test_register_file_assigns_increasing_ids(ns):
    a = register_file(ns, "a")
    b = register_file(ns, "b")
    assert b.id == a.id + 1               # the ns fixture took one id ("f")
    assert a.path == "a" and b.path == "b"
    assert ns.files["a"] is a


def test_register_file_duplicate_raises(ns):
    register_file(ns, "a")
    with pytest.raises(FileAlreadyRegisteredError) as ei:
        register_file(ns, "a")
    assert ei.value.path == "a"


def test_register_file_normalizes_path(ns):
    row = register_file(ns, "sub/a")
    assert get_file(ns, "./sub/a") is row      # another spelling, same key
    assert get_file(ns, "sub/../sub/a") is row
    assert set(ns.files) == {"f", "sub/a"}     # one extra row only


def test_equivalent_spellings_share_one_row(ns):
    """Equivalent spellings, Path included, share one row."""
    row = register_file(ns, "conf.ini")

    for spelling in (
        "conf.ini",
        "./conf.ini",
        "sub/../conf.ini",
        "././conf.ini",
        Path("conf.ini"),
        Path("./conf.ini"),
    ):
        assert get_file(ns, spelling) is row
        assert register_file(ns, spelling, force=True) is row

    assert set(ns.files) == {"f", "conf.ini"}
    assert row.path == "conf.ini"


def test_absolute_path_keeps_absolute_key(ns, tmp_path):
    """An absolute path is stored verbatim and flagged ``absolute``."""
    target = tmp_path / "abs.ini"

    row = register_file(ns, str(target))

    assert row.absolute is True
    assert row.path == target.as_posix()
    assert get_file(ns, str(target)) is row
    assert get_file(ns, Path(target)) is row


def test_absolute_under_cwd_is_not_relativized(ns):
    """An absolute path under cwd stays absolute, never a relative key."""
    target = Path.cwd() / "conf" / "app.ini"

    row = register_file(ns, str(target))

    assert row.absolute is True
    assert row.path == target.as_posix()          # not 'conf/app.ini'
    assert get_file(ns, "conf/app.ini") is None   # the relative spelling is another row


def test_absolute_and_relative_spellings_stay_distinct(ns, tmp_path):
    """Absolute and relative keys never merge: each resolves on its own."""
    absolute = register_file(ns, str(tmp_path / "app.ini"))
    relative = register_file(ns, "app.ini")

    assert absolute is not relative
    assert absolute.absolute is True
    assert relative.absolute is False
    assert set(ns.files) == {"f", absolute.path, "app.ini"}


def test_absolute_spellings_share_one_row(ns, tmp_path):
    target = tmp_path / "conf.ini"
    row = register_file(ns, str(target))

    for spelling in (
        str(target),
        str(tmp_path / "conf" / ".." / "conf.ini"),
        str(tmp_path / "." / "conf.ini"),
        Path(target),
    ):
        assert register_file(ns, spelling, force=True) is row

    assert set(ns.files) == {"f", row.path}


def test_register_item_stores_canonical_file_key(ns):
    """The row stores the normalized file key, not the caller's spelling."""
    item = register_item(ns, make_item("p.x", file="./sub/../conf.ini", default=1))

    assert item.file == "conf.ini"
    assert get_item(ns, "./conf.ini", ("p", "x")) is item
    assert get_item(ns, Path("conf.ini"), ("p", "x")) is item
    assert items_of(ns, "conf.ini")[("p", "x")] is item
    assert get_file(ns, "conf.ini").manual is False  # row is still implicit


def test_an_ini_root_alias_declares_the_same_row(ns):
    """``("DEFAULT", "x")`` and ``("x",)`` are one INI top-level row."""
    item = register_item(ns, make_item(("DEFAULT", "x"), file="conf.ini", default=1))

    assert item.path == ("x",)                       # one spelling in the table
    assert get_item(ns, "conf.ini", ("x",)) is item
    assert get_item(ns, "conf.ini", ("DEFAULT", "x")) is item
    assert items_of(ns, "conf.ini") == {("x",): item}
    with pytest.raises(ItemAlreadyRegisteredError):
        register_item(ns, make_item("x", file="conf.ini"))     # already the same row


def test_a_single_default_component_is_not_an_alias(ns):
    """A top-level ``DEFAULT`` is just a key name: no suffix, no folding."""
    item = register_item(ns, make_item(("DEFAULT",), file="conf.ini", default=1))

    assert item.path == ("DEFAULT",)


def test_a_json_default_key_is_not_an_alias(ns):
    """Folding is the format's rule: JSON keeps a ``DEFAULT`` key as is."""
    item = register_item(ns, make_item(("DEFAULT", "x"), file="conf.json", default=1))

    assert item.path == ("DEFAULT", "x")
    assert get_item(ns, "conf.json", ("x",)) is None


def test_register_file_new_with_meta(ns):
    """A new file registered together with its meta keeps that meta."""
    row = register_file(ns, "a", meta={"format": "ini"})
    assert row.meta == {"format": "ini"}
    assert ns.files["a"] is row


def test_register_file_force_updates_meta(ns):
    row = register_file(ns, "a")
    again = register_file(ns, "a", meta={"k": "v"}, force=True)
    assert again is row
    assert row.meta == {"k": "v"}


def test_register_file_force_keeps_primary_key(ns):
    """``force`` keeps the row object, so registered items stay attached."""
    row = get_file(ns, "f")
    register_item(ns, make_item("p.x", default=1))
    assert get_item(ns, "f", ("p", "x")) is not None

    again = register_file(ns, "f", force=True)

    assert again is row
    assert again.id == row.id
    assert get_item(ns, "f", ("p", "x")) is not None      # item survives
    assert items_of(ns, "f") != {}


def test_get_file_unknown_returns_none(ns):
    assert get_file(ns, "nope") is None


def test_unregister_file_cascade_clears_items_and_states(ns):
    register_item(ns, make_item("p.x"))
    set_value(ns, "f", ("p", "x"), 1)
    assert ns.item_states

    row = unregister_file(ns, "f", cascade=True)

    assert row is not None
    assert ns.files == {}
    assert ns.config_items == {}
    assert ns.item_states == {}


def test_unregister_file_restrict_raises_and_keeps_state(ns):
    register_item(ns, make_item("p.x"))
    with pytest.raises(FileHasDependentItemsError) as ei:
        unregister_file(ns, "f", cascade=False)
    assert ei.value.path == "f"
    assert ei.value.count == 1
    assert get_item(ns, "f", ("p", "x")) is not None      # RESTRICT changes nothing


def test_unregister_missing_file_returns_none(ns):
    assert unregister_file(ns, "nope") is None


def test_unregistering_the_main_file_drops_the_reference(ns):
    """Dropping the main file empties it, which turns off the defaults layer."""
    ns.main_file = "./f"                          # another spelling, same row
    register_item(ns, make_item("p.x"))

    unregister_file(ns, "f")

    assert ns.main_file is None
    assert ns.config_items == {}


def test_unregistering_another_file_keeps_the_main_file(ns):
    register_file(ns, "g")
    ns.main_file = "f"

    unregister_file(ns, "g")

    assert ns.main_file == "f"


# ===========================================================================
# config_items table
# ===========================================================================

def test_register_item_materializes_missing_file(ns):
    """A declaration may precede registration: the file row appears implicit."""
    item = register_item(ns, make_item("p.x", file="nofile", default=1))

    row = get_file(ns, "nofile")

    assert row is not None
    assert row.manual is False                  # implicit row: nobody registered it
    assert row.path == "nofile"
    assert get_item(ns, "nofile", ("p", "x")) is item


def test_register_file_promotes_implicit_file(ns):
    """Explicit registration upgrades the implicit row in place, keeping id."""
    register_item(ns, make_item("p.x", file="nofile", default=1))
    implicit = get_file(ns, "nofile")

    row = register_file(ns, "nofile", meta={"format": "ini"})

    assert row is implicit                      # same row
    assert row.id == implicit.id
    assert row.manual is True
    assert row.meta == {"format": "ini"}
    assert get_item(ns, "nofile", ("p", "x")) is not None


def test_register_file_marks_row_manual(ns):
    assert register_file(ns, "a").manual is True
    assert get_file(ns, "f").manual is True     # the ns fixture registered it by hand


def test_register_item_duplicate_raises(ns):
    register_item(ns, make_item("p.x", default=1))
    with pytest.raises(ItemAlreadyRegisteredError) as ei:
        register_item(ns, make_item("p.x", default=1))
    assert ei.value.file == "f"
    assert ei.value.path == ("p", "x")


def test_register_item_force_replaces_and_resets_state(ns):
    register_item(ns, make_item("p.x", annotation=int, default=1))
    set_value(ns, "f", ("p", "x"), 42)
    assert get_value(ns, "f", ("p", "x")) == 42

    register_item(ns, make_item("p.x", annotation=int, default=2), force=True)

    item = get_item(ns, "f", ("p", "x"))
    assert item.default == 2
    assert get_value(ns, "f", ("p", "x")) == 2      # runtime state was reset
    assert not is_loaded(ns, "f", ("p", "x"))


def test_get_item_unknown_file_returns_none(ns):
    assert get_item(ns, "nofile", ("p", "x")) is None


def test_the_lenient_and_the_strict_lookup_agree(ns):
    """``get_item``'s None and ``require_item``'s raise are one lookup."""
    register_item(ns, make_item("p.x"))

    item = get_item(ns, "f", ("p", "x"))
    assert item is not None
    assert require_item(ns, "f", ("p", "x")) is item

    for file_key, path in (("f", ("p",)), ("nope", ("p", "x"))):
        assert get_item(ns, file_key, path) is None
        assert get_value(ns, file_key, path) is MISSING
        assert get_raw(ns, file_key, path) is MISSING
        assert is_loaded(ns, file_key, path) is False
        assert is_dirty(ns, file_key, path) is False
        with pytest.raises((FileNotRegisteredError, ItemNotRegisteredError)):
            require_item(ns, file_key, path)
        with pytest.raises((FileNotRegisteredError, ItemNotRegisteredError)):
            require_value(ns, file_key, path)


def test_require_value_is_the_strict_twin_of_get_value(ns):
    """Same row: ``get_value`` yields MISSING, ``require_value`` raises."""
    register_item(ns, make_item("p.x"))            # declared, but never given a value

    assert get_value(ns, "f", ("p", "x")) is MISSING
    with pytest.raises(ItemHasNoValueError):
        require_value(ns, "f", ("p", "x"))


def test_get_item_uses_file_id_not_path(ns):
    """Equal paths in two files never collide: the key holds file_id."""
    register_file(ns, "g")
    f_item = make_item("p.x", file="f", default=1)
    g_item = make_item("p.x", file="g", default=2)
    register_item(ns, f_item)
    register_item(ns, g_item)

    assert get_item(ns, "f", ("p", "x")) is f_item
    assert get_item(ns, "g", ("p", "x")) is g_item


def test_items_of_filters_by_file(ns):
    register_file(ns, "g")
    register_item(ns, make_item("p.x", file="f", default=1))
    register_item(ns, make_item("p.x", file="g", default=2))

    assert set(items_of(ns, "f")) == {("p", "x")}
    assert items_of(ns, "f")[("p", "x")].default == 1
    assert items_of(ns, "nofile") == {}


# ===========================================================================
# unregister_item: the dual of register_item (cascade / RESTRICT)
# ===========================================================================

def test_unregister_item_drops_the_row_and_its_state(ns):
    register_item(ns, make_item("p.x"))
    set_value(ns, "f", ("p", "x"), 1)
    assert ns.item_states

    row = unregister_item(ns, "f", ("p", "x"))

    assert row.path == ("p", "x")
    assert ns.config_items == {}
    assert ns.item_states == {}                    # state leaves with the declaration
    assert is_dirty(ns, "f", ("p", "x")) is False


def test_unregister_item_cascade_takes_the_children(ns):
    register_item(ns, make_item("db", annotation=dict))
    register_item(ns, make_item("db.host"))
    register_item(ns, make_item("db.port"))
    register_item(ns, make_item("other"))

    unregister_item(ns, "f", ("db",))

    assert known_paths(ns, "f") == {("other",)}    # the subtree goes; other rows stay


def test_unregister_item_restrict_raises_and_keeps_state(ns):
    register_item(ns, make_item("db", annotation=dict))
    register_item(ns, make_item("db.host"))

    with pytest.raises(ItemHasDependentItemsError) as ei:
        unregister_item(ns, "f", ("db",), cascade=False)

    assert (ei.value.file, ei.value.path, ei.value.count) == ("f", ("db",), 1)
    assert known_paths(ns, "f") == {("db",), ("db", "host")}   # RESTRICT: unchanged


def test_unregister_item_leaves_a_declared_child_position_alone_when_it_is_a_leaf(ns):
    """No child rows means it is not a parent, so RESTRICT does not raise."""
    register_item(ns, make_item("db.host"))
    register_item(ns, make_item("db.port"))

    assert unregister_item(ns, "f", ("db", "host"), cascade=False) is not None
    assert known_paths(ns, "f") == {("db", "port")}


def test_unregister_item_unknown_file_or_path_returns_none(ns):
    assert unregister_item(ns, "nofile", ("p", "x")) is None
    assert unregister_item(ns, "f", ("p", "x")) is None       # file present, row absent


def test_unregister_item_uses_either_spelling_of_the_format_root(ns):
    """Both root spellings name one row, so either one withdraws it."""
    register_item(ns, make_item("x"))
    register_item(ns, ConfigItem(path=("x",), file="conf.ini", annotation=str))

    assert unregister_item(ns, "conf.ini", ("DEFAULT", "x")) is not None
    assert get_item(ns, "conf.ini", ("x",)) is None


def test_unregister_item_keeps_the_file_row(ns):
    """Withdrawing a row keeps the file row and its file-level facts."""
    register_item(ns, make_item("p.x"))           # implicitly created file row
    register_file(ns, "f", force=True)

    unregister_item(ns, "f", ("p", "x"))

    row = get_file(ns, "f")
    assert row is not None and row.manual is True


def test_unregister_item_makes_the_parent_a_leaf_again(ns):
    """Removing the child makes the parent a leaf again: leaves are derived."""
    register_item(ns, make_item("db", annotation=dict))
    register_item(ns, make_item("db.host"))
    assert declared_leaves(ns, "f") == {("db", "host")}

    unregister_item(ns, "f", ("db", "host"))

    assert declared_leaves(ns, "f") == {("db",)}


def test_unregister_item_drops_its_dirty_change_from_the_change_set(ns):
    """A withdrawn row cannot be written back by the next flush."""
    register_item(ns, make_item("p.x"))
    set_value(ns, "f", ("p", "x"), 1)
    assert [item.path for item, _ in iter_dirty(ns, "f")] == [("p", "x")]

    unregister_item(ns, "f", ("p", "x"))

    assert list(iter_dirty(ns, "f")) == []


# ===========================================================================
# item_states: value / loaded
# ===========================================================================

def test_get_value_unknown_file_or_item_is_missing(ns):
    assert get_value(ns, "nofile", ("p", "x")) is MISSING
    assert get_value(ns, "f", ("p", "x")) is MISSING


def test_get_value_falls_back_to_default(ns):
    register_item(ns, make_item("p.x", default=7))
    assert get_value(ns, "f", ("p", "x")) == 7
    set_value(ns, "f", ("p", "x"), 8)
    assert get_value(ns, "f", ("p", "x")) == 8


def test_set_value_requires_file_and_item(ns):
    with pytest.raises(FileNotRegisteredError):
        set_value(ns, "nofile", ("p", "x"), 1)
    with pytest.raises(ItemNotRegisteredError) as ei:
        set_value(ns, "f", ("p", "x"), 1)
    assert ei.value.file == "f"
    assert ei.value.path == ("p", "x")


def test_set_value_keeps_loaded_flag(ns):
    register_item(ns, make_item("p.x", default=1))
    mark_loaded(ns, "f", [("p", "x")])
    set_value(ns, "f", ("p", "x"), 2)
    assert is_loaded(ns, "f", ("p", "x"))


# ===========================================================================
# require_value: the strict twin of get_value (two guards)
# ===========================================================================

def test_require_value_reads_a_default(ns):
    register_item(ns, make_item("p.x", annotation=int, default=7))

    assert require_value(ns, "f", ("p", "x")) == 7


def test_require_value_reads_what_a_caller_wrote(ns):
    register_item(ns, make_item("p.x", annotation=int, default=7))
    set_value(ns, "f", ("p", "x"), "8")

    assert require_value(ns, "f", ("p", "x")) == 8    # same path as get_value


def test_require_value_raises_for_an_unknown_file_or_item(ns):
    with pytest.raises(FileNotRegisteredError):
        require_value(ns, "nofile", ("p", "x"))

    register_item(ns, make_item("p.x", default=1))
    with pytest.raises(ItemNotRegisteredError) as ei:
        require_value(ns, "f", ("p", "y"))
    assert ei.value.path == ("p", "y")


def test_require_value_raises_when_the_item_has_no_value(ns):
    register_item(ns, make_item("p.x", annotation=str))       # default=MISSING

    assert get_value(ns, "f", ("p", "x")) is MISSING
    with pytest.raises(ItemHasNoValueError) as ei:
        require_value(ns, "f", ("p", "x"))
    assert ei.value.file == "f"
    assert ei.value.path == ("p", "x")


def test_require_value_still_raises_resolution_errors(ns):
    """The guard covers "no value" only; bad refs and casts still raise."""
    register_item(ns, make_item("p.x", annotation=int, default="${nope}"))
    with pytest.raises(ReferenceNotFoundError):
        require_value(ns, "f", ("p", "x"))

    register_item(ns, make_item("p.y", annotation=int, default=1), force=True)
    set_value(ns, "f", ("p", "y"), "not-an-int")
    with pytest.raises(ConversionError):
        require_value(ns, "f", ("p", "y"))


def test_require_value_sees_a_loaded_file_value(ns):
    register_item(ns, make_item("p.x", annotation=str, default="default"))
    set_value(ns, "f", ("p", "x"), "from-file")
    mark_loaded(ns, "f", [("p", "x")])

    assert require_value(ns, "f", ("p", "x")) == "from-file"


def test_file_loaded_flag_starts_false_and_flips_once(ns):
    """The file flag flips once, idempotently, and never creates a row."""
    assert is_file_loaded(ns, "f") is False

    assert mark_file_loaded(ns, "f") is True
    assert is_file_loaded(ns, "f") is True
    assert mark_file_loaded(ns, "f") is False            # already marked

    assert is_file_loaded(ns, "nofile") is False
    assert mark_file_loaded(ns, "nofile") is False       # no row created
    assert get_file(ns, "nofile") is None


def test_file_loaded_flag_uses_the_normalized_key(ns):
    """The flag keys on ``FileRecord.path``, not the caller's spelling."""
    mark_file_loaded(ns, "./f")

    assert is_file_loaded(ns, "f") is True
    assert is_file_loaded(ns, "./f") is True


def test_unregistering_a_file_drops_its_loaded_flag(ns):
    mark_file_loaded(ns, "f")
    unregister_file(ns, "f")

    assert get_file(ns, "f") is None
    assert is_file_loaded(ns, "f") is False              # no row, no flag


def test_the_file_flag_is_independent_of_its_items(ns):
    """Item marks never set the file flag; a file may load with no items."""
    assert mark_file_loaded(ns, "f") is True             # empty or fully filtered file
    assert ns.item_states == {}

    register_file(ns, "g")
    register_item(ns, make_item("p.x", file="g"))
    mark_loaded(ns, "g", [("p", "x")])

    assert is_file_loaded(ns, "g") is False


def test_is_loaded_defaults_false(ns):
    register_item(ns, make_item("p.x"))
    assert is_loaded(ns, "f", ("p", "x")) is False
    assert is_loaded(ns, "nofile", ("p", "x")) is False
    assert is_loaded(ns, "f", ("no", "such")) is False


# ===========================================================================
# Batch reads
# ===========================================================================

def test_iter_all_yields_effective_value_and_loaded(ns):
    register_item(ns, make_item("p.a", default=1))
    register_item(ns, make_item("p.b", default=2))
    set_value(ns, "f", ("p", "a"), 10)
    mark_loaded(ns, "f", [("p", "a")])

    got = {item.path: (value, loaded) for item, value, loaded in iter_all(ns)}
    assert got == {
        ("p", "a"): (10, True),
        ("p", "b"): (2, False),
    }


def test_iter_all_unknown_file_is_empty(ns):
    register_item(ns, make_item("p.a"))
    assert list(iter_all(ns, "nofile")) == []


def test_iter_all_file_filter(ns):
    register_file(ns, "g")
    register_item(ns, make_item("p.a", file="f"))
    register_item(ns, make_item("p.b", file="g"))

    only_f = [item.path for item, _, _ in iter_all(ns, "f")]
    assert only_f == [("p", "a")]


def test_iter_unloaded_reports_pending_items(ns):
    register_item(ns, make_item("p.a"))
    register_item(ns, make_item("p.b"))
    register_item(ns, make_item("p.c"))
    mark_loaded(ns, "f", [("p", "a")])

    assert {item.path for item in iter_unloaded(ns)} == {("p", "b"), ("p", "c")}

    mark_loaded(ns, "f", [("p", "b"), ("p", "c")])
    assert list(iter_unloaded(ns)) == []


def test_iter_unloaded_file_filter(ns):
    register_file(ns, "g")
    register_item(ns, make_item("p.a", file="f"))
    register_item(ns, make_item("p.b", file="g"))

    assert [item.path for item in iter_unloaded(ns, "f")] == [("p", "a")]
    assert list(iter_unloaded(ns, "nofile")) == []


def test_known_paths(ns):
    register_file(ns, "g")
    register_item(ns, make_item("p.a"))
    register_item(ns, make_item("p.b.c"))
    register_item(ns, make_item("p.a", file="g"))

    assert known_paths(ns, "f") == {("p", "a"), ("p", "b", "c")}
    assert known_paths(ns, "g") == {("p", "a")}
    assert known_paths(ns, "nofile") == set()


# ===========================================================================
# Leaf sets
# ===========================================================================

def test_declared_leaves_is_the_per_file_leaf_set(ns):
    """``declared_leaves``: declared paths no longer declared path extends."""
    register_file(ns, "g")
    register_item(ns, make_item("p"))
    register_item(ns, make_item("p.a"))
    register_item(ns, make_item("p.b.c"))
    register_item(ns, make_item("q.d", file="g"))

    assert declared_leaves(ns, "f") == {("p", "a"), ("p", "b", "c")}
    assert declared_leaves(ns, "g") == {("q", "d")}
    assert declared_leaves(ns, "nofile") == set()


def test_declared_leaves_is_a_snapshot(ns):
    """A fresh set: later registrations do not mutate the caller's copy."""
    register_item(ns, make_item("p"))

    snapshot = declared_leaves(ns, "f")
    register_item(ns, make_item("p.a"))

    assert snapshot == {("p",)}
    assert declared_leaves(ns, "f") == {("p", "a")}   # the parent is no longer a leaf


def test_known_paths_is_the_whole_subtree(ns):
    """``declared_leaves`` is a subset of ``known_paths``, not a second rule."""
    for path in ("p", "p.a", "p.a.b", "q"):
        register_item(ns, make_item(path))

    assert known_paths(ns, "f") == {("p",), ("p", "a"), ("p", "a", "b"), ("q",)}
    assert declared_leaves(ns, "f") == {("p", "a", "b"), ("q",)}
    assert declared_leaves(ns, "f") <= known_paths(ns, "f")


# ===========================================================================
# Namespaces
# ===========================================================================

def test_new_namespace_ids_are_monotonic():
    before = current_nw_id()
    first = new_namespace()
    second = new_namespace()

    assert first.id == before + 1
    assert second.id == first.id + 1
    assert current_nw_id() == second.id
    assert first is not second


def test_default_namespace_is_a_namespace():
    assert isinstance(DefaultNamespace, type(new_namespace()))
    assert DefaultNamespace.id == -1        # the default namespace is unnumbered


def test_namespaces_are_isolated():
    a = new_namespace()
    b = new_namespace()
    register_file(a, "f")
    register_file(b, "f")
    register_item(a, make_item("p.x", default=1))
    register_item(b, make_item("p.x", default=2))

    assert get_value(a, "f", ("p", "x")) == 1
    assert get_value(b, "f", ("p", "x")) == 2
    assert is_loaded(a, "f", ("p", "x")) is False


def test_items_of_returns_independent_snapshot(ns):
    register_item(ns, make_item("p.x", default=1))

    snapshot = items_of(ns, "f")
    unregister_file(ns, "f")

    assert ("p", "x") in snapshot                # the snapshot outlives the table
    assert items_of(ns, "f") == {}


def test_namespace_clear_resets_tables_and_id_sequence(ns):
    register_item(ns, make_item("p.x", default=1))
    set_value(ns, "f", ("p", "x"), 5)
    assert ns.files and ns.config_items and ns.item_states

    ns.clear()

    assert ns.files == {}
    assert ns.config_items == {}
    assert ns.item_states == {}
    assert register_file(ns, "f").id == 0        # id reset: IdCounter starts at 0


# ===========================================================================
# Value reads: get_value is the resolver's only wiring point
# ===========================================================================

def test_get_value_converts_text_to_the_annotation(ns):
    """The loader writes text; a read converts it to the annotation."""
    register_item(ns, make_item("p.port", annotation=int, default=80))
    set_value(ns, "f", ("p", "port"), "5432")

    value = get_value(ns, "f", ("p", "port"))
    assert value == 5432
    assert type(value) is int


def test_get_value_converts_the_declared_default_too(ns):
    register_item(ns, make_item("p.port", annotation=int, default="80"))
    assert get_value(ns, "f", ("p", "port")) == 80


def test_get_value_leaves_native_values_untouched(ns):
    """A native value is never re-stringified for ``annotation=str``."""
    register_item(ns, make_item("p.n", annotation=str, default=7))
    assert get_value(ns, "f", ("p", "n")) == 7


def test_get_value_converts_the_text_leaves_of_a_container(ns):
    """Containers are walked to their text leaves; natives stay untouched."""
    register_item(ns, make_item("p.opts", annotation=dict[str, int], default={}))
    set_value(ns, "f", ("p", "opts"), {"port": "5432", "retries": 3})

    value = get_value(ns, "f", ("p", "opts"))
    assert value == {"port": 5432, "retries": 3}
    assert type(value["port"]) is int


def test_get_value_never_reshapes_a_literal_inside_a_container(ns):
    """A literal is itself: an undescribed value is never re-shaped."""
    register_item(ns, make_item("p.text", annotation=dict[str, str], default={}))
    register_item(ns, make_item("p.ints", annotation=list[int], default=[]))
    set_value(ns, "f", ("p", "text"), {"n": 7})          # native int stays int
    set_value(ns, "f", ("p", "ints"), [1.5, 2])          # native float is not truncated

    assert get_value(ns, "f", ("p", "text")) == {"n": 7}
    assert type(get_value(ns, "f", ("p", "text"))["n"]) is int
    assert get_value(ns, "f", ("p", "ints")) == [1.5, 2]
    assert type(get_value(ns, "f", ("p", "ints"))[0]) is float


def test_get_value_leaves_a_container_alone_without_element_types(ns):
    """A bare or ``object`` annotation describes no element: return it as is."""
    register_item(ns, make_item("p.raw", annotation=dict, default={}))
    register_item(ns, make_item("p.any", annotation=object, default={}))
    set_value(ns, "f", ("p", "raw"), {"port": "5432"})
    set_value(ns, "f", ("p", "any"), {"port": "5432"})

    assert get_value(ns, "f", ("p", "raw")) == {"port": "5432"}
    assert get_value(ns, "f", ("p", "any")) == {"port": "5432"}


def test_get_value_keeps_a_missing_container_required(ns):
    """A container row without a value is MISSING, not an empty container."""
    register_item(ns, make_item("p.opts", annotation=dict[str, int]))

    assert get_value(ns, "f", ("p", "opts")) is MISSING


def test_get_value_unescapes_dollars_as_one_rule(ns):
    """``$$`` escapes a literal ``$``, with or without a ``${...}`` nearby."""
    register_item(ns, make_item("p.cmd", default="echo a$$b"))
    register_item(ns, make_item("p.bare", default="no dollar here"))
    register_item(ns, make_item("p.b", default="B"))
    register_item(ns, make_item("p.mixed", default="x$$y${p.b}"))

    assert get_value(ns, "f", ("p", "cmd")) == "echo a$b"
    assert get_value(ns, "f", ("p", "bare")) == "no dollar here"   # no '$': untouched
    assert get_value(ns, "f", ("p", "mixed")) == "x$yB"            # escaping is stable


def test_get_value_interpolates_against_the_same_file(ns):
    register_item(ns, make_item("db.host", default="localhost"))
    register_item(ns, make_item("db.port", annotation=int, default=5432))
    register_item(ns, make_item("db.url", default="postgres://${db.host}:${db.port}/app"))

    assert get_value(ns, "f", ("db", "url")) == "postgres://localhost:5432/app"


def test_get_value_resolves_chained_references(ns):
    register_item(ns, make_item("a", default="${b}"))
    register_item(ns, make_item("b", default="${c}"))
    register_item(ns, make_item("c", default="x"))
    assert get_value(ns, "f", ("a",)) == "x"


def test_get_value_detects_cycles_across_items(ns):
    register_item(ns, make_item("a", default="${b}"))
    register_item(ns, make_item("b", default="${a}"))

    with pytest.raises(CircularReferenceError) as exc:
        get_value(ns, "f", ("a",))
    assert exc.value.chain == ("b", "a", "b")


def test_get_value_reports_a_dangling_reference(ns):
    register_item(ns, make_item("url", default="http://${nope}/"))
    with pytest.raises(ReferenceNotFoundError) as exc:
        get_value(ns, "f", ("url",))
    assert exc.value.name == "nope"


def test_get_value_reports_conversion_failure(ns):
    register_item(ns, make_item("p.port", annotation=int, default="nope"))
    with pytest.raises(ConversionError) as exc:
        get_value(ns, "f", ("p", "port"))
    assert exc.value.target == "int"


def test_get_value_uses_the_namespace_converters(ns):
    register_converter(ns, int, lambda value: int(value) * 2)
    register_item(ns, make_item("p.port", annotation=int, default="21"))
    assert get_value(ns, "f", ("p", "port")) == 42


def test_get_value_does_not_see_another_namespaces_converters(ns):
    other = new_namespace()
    register_converter(other, int, lambda value: 0)
    register_item(ns, make_item("p.port", annotation=int, default="21"))
    assert get_value(ns, "f", ("p", "port")) == 21


def test_get_value_resolves_a_string_annotation_naming_a_registered_converter(ns):
    """A string annotation naming a registered converter converts with it."""
    register_converter(ns, "shout", str.upper)
    register_item(ns, make_item("p.x", annotation="shout", default="hi"))
    assert get_value(ns, "f", ("p", "x")) == "HI"


def test_get_value_resolves_a_string_annotation_naming_a_factory(ns):
    """A string annotation naming a factory yields the factory's product."""
    register_factory(ns, "session", lambda value: f"session<{value}>")
    register_item(ns, make_item("p.s", annotation="session", default="abc"))
    assert get_value(ns, "f", ("p", "s")) == "session<abc>"


def test_get_value_keeps_an_unservable_string_annotation_as_text(ns):
    """A name this namespace cannot serve stays text, like a forward ref."""
    register_item(ns, make_item("p.x", annotation="SomeForwardRef", default="80"))
    assert get_value(ns, "f", ("p", "x")) == "80"


def test_get_value_uses_a_builtin_spelling_annotation(ns):
    """A builtin spelling ("int") is servable, not a forward ref."""
    register_item(ns, make_item("p.port", annotation="int", default="5432"))
    assert get_value(ns, "f", ("p", "port")) == 5432


def test_iter_all_reports_the_same_values_as_get_value(ns):
    register_item(ns, make_item("db.host", default="h"))
    register_item(ns, make_item("db.port", annotation=int, default="5432"))
    register_item(ns, make_item("db.url", default="http://${db.host}:${db.port}"))

    got = {item.path: value for item, value, _ in iter_all(ns)}

    assert got[("db", "host")] == "h"
    assert got[("db", "port")] == 5432
    assert got[("db", "url")] == "http://h:5432"
    assert got[("db", "port")] == get_value(ns, "f", ("db", "port"))


# ===========================================================================
# Multiple files: placeholder scope is the item's own file
# ===========================================================================

def test_placeholders_are_scoped_per_file(ns):
    """Equal paths resolve per file: the context keys on file_id."""
    register_file(ns, "g")
    for file, host in (("f", "host-f"), ("g", "host-g")):
        register_item(ns, make_item("db.host", file=file, default=host))
        register_item(ns, make_item("url", file=file, default="http://${db.host}"))

    assert get_value(ns, "f", ("url",)) == "http://host-f"
    assert get_value(ns, "g", ("url",)) == "http://host-g"


def test_cross_file_reference_is_not_visible(ns):
    """A cross-file name does not resolve: scope is the file, so it raises."""
    register_file(ns, "g")
    register_item(ns, make_item("only-g", file="g", default="from-g"))
    register_item(ns, make_item("cross", file="f", default="x=${only-g}"))

    with pytest.raises(ReferenceNotFoundError) as exc:
        get_value(ns, "f", ("cross",))
    assert exc.value.name == "only-g"


def test_placeholder_without_a_value_is_a_missing_reference(ns):
    """A valueless item is not nameable: MISSING is never pasted into text."""
    register_item(ns, make_item("req"))                      # default=MISSING
    register_item(ns, make_item("uses", default="v=${req}"))

    with pytest.raises(ReferenceNotFoundError) as exc:
        get_value(ns, "f", ("uses",))
    assert exc.value.name == "req"


def test_iter_all_keeps_per_file_contexts_apart(ns):
    register_file(ns, "g")
    for file in ("f", "g"):
        register_item(ns, make_item("host", file=file, default=file))
        register_item(ns, make_item("url", file=file, default="<${host}>"))

    got = {(item.file, item.path[0]): value for item, value, _ in iter_all(ns)}

    assert got[("f", "url")] == "<f>"
    assert got[("g", "url")] == "<g>"


# ===========================================================================
# Defaults layer: items registered on MAIN_FILE
# ===========================================================================

def test_defaults_file_items_are_a_fallback_layer(ns):
    register_item(ns, make_item("env", file=MAIN_FILE, default="prod"))
    register_item(ns, make_item("tag", default="${env}-1"))

    assert get_value(ns, "f", ("tag",)) == "prod-1"


def test_a_files_own_item_shadows_the_defaults_file(ns):
    register_item(ns, make_item("env", file=MAIN_FILE, default="prod"))
    register_item(ns, make_item("env", default="dev"))
    register_item(ns, make_item("tag", default="${env}-1"))

    assert get_value(ns, "f", ("tag",)) == "dev-1"


def test_defaults_layer_is_per_namespace(ns):
    other = new_namespace()
    register_file(other, "f")
    register_item(ns, make_item("env", file=MAIN_FILE, default="prod"))
    register_item(other, make_item("tag", default="${env}"))

    with pytest.raises(ReferenceNotFoundError):
        get_value(other, "f", ("tag",))


def test_defaults_layer_values_may_be_templates(ns):
    register_item(ns, make_item("host", default="localhost"))
    register_item(ns, make_item("url", file=MAIN_FILE, default="http://${host}"))
    register_item(ns, make_item("api", default="${url}/api"))

    assert get_value(ns, "f", ("api",)) == "http://localhost/api"


def test_cycles_across_layers_are_detected(ns):
    register_item(ns, make_item("a", default="${b}"))
    register_item(ns, make_item("b", file=MAIN_FILE, default="${a}"))

    with pytest.raises(CircularReferenceError) as exc:
        get_value(ns, "f", ("a",))
    assert exc.value.chain == ("b", "a", "b")


def test_iter_all_sees_the_defaults_layer_too(ns):
    register_item(ns, make_item("env", file=MAIN_FILE, default="prod"))
    register_item(ns, make_item("tag", default="${env}-1"))

    got = {item.path: value for item, value, _ in iter_all(ns, "f")}

    assert got[("tag",)] == "prod-1"


def test_a_namespace_may_name_its_own_defaults_file(ns):
    """``Namespace.main_file`` overrides the hardcoded MAIN_FILE for the layer."""
    ns.main_file = "defaults.ini"
    register_item(ns, make_item("env", file="defaults.ini", default="prod"))
    register_item(ns, make_item("tag", default="${env}-1"))

    assert get_value(ns, "f", ("tag",)) == "prod-1"


def test_naming_a_defaults_file_replaces_the_main_file(ns):
    """Only ``main_file`` counts: MAIN_FILE items stop being the fallback."""
    ns.main_file = "defaults.ini"
    register_item(ns, make_item("env", file=MAIN_FILE, default="prod"))
    register_item(ns, make_item("tag", default="${env}"))

    with pytest.raises(ReferenceNotFoundError):
        get_value(ns, "f", ("tag",))


# ===========================================================================
# Colon separator: ``${db:host}`` and ``${db.host}`` are synonyms
# ===========================================================================

def test_colon_syntax_reaches_a_sibling_item(ns):
    register_item(ns, make_item("db.host", default="h"))
    register_item(ns, make_item("db.port", annotation=int, default="5432"))
    register_item(
        ns,
        make_item("db.url", default="postgres://${db:host}:${db:port}/app"),
    )

    assert get_value(ns, "f", ("db", "url")) == "postgres://h:5432/app"


def test_colon_syntax_reaches_the_defaults_layer(ns):
    register_item(ns, make_item("path.data", file=MAIN_FILE, default="/data"))
    register_item(ns, make_item("store", default="${path:data}/store"))

    assert get_value(ns, "f", ("store",)) == "/data/store"


# ===========================================================================
# Runtime: dirty is the write-back change set, not a diff
# ===========================================================================

def test_set_value_marks_the_row_dirty(ns):
    register_item(ns, make_item("host", default="unset"))

    set_value(ns, "f", ("host",), "localhost")

    assert get_raw(ns, "f", ("host",)) == "localhost"
    assert is_dirty(ns, "f", ("host",)) is True


def test_dirty_is_set_even_when_the_value_does_not_change(ns):
    """Writing is trusted: an unchanged value still marks the row dirty."""
    register_item(ns, make_item("host", default="localhost"))
    set_value(ns, "f", ("host",), "localhost")

    assert is_dirty(ns, "f", ("host",)) is True


def test_state_less_and_unknown_rows_are_not_dirty(ns):
    """Unwritten, undeclared, unregistered: all False, the is_loaded rule."""
    register_item(ns, make_item("host", default="unset"))

    assert is_dirty(ns, "f", ("host",)) is False
    assert is_dirty(ns, "f", ("nope",)) is False
    assert is_dirty(ns, "nope", ("host",)) is False


def test_loaded_and_dirty_are_orthogonal_four_cases(ns):
    """loaded and dirty combine into all four cases of the ItemState flags."""
    for name in ("plain", "from_file", "changed", "only_memory"):
        register_item(ns, make_item(name, default=name))

    mark_loaded(ns, "f", [("from_file",), ("changed",)])
    set_value(ns, "f", ("changed",), "new")
    set_value(ns, "f", ("only_memory",), "new")

    assert (is_loaded(ns, "f", ("from_file",)), is_dirty(ns, "f", ("from_file",))) == (True, False)
    assert (is_loaded(ns, "f", ("changed",)), is_dirty(ns, "f", ("changed",))) == (True, True)
    assert (is_loaded(ns, "f", ("only_memory",)), is_dirty(ns, "f", ("only_memory",))) == (False, True)
    assert (is_loaded(ns, "f", ("plain",)), is_dirty(ns, "f", ("plain",))) == (False, False)


def test_set_value_rejects_an_unregistered_item_without_state(ns):
    """Writing an unknown row raises and leaves no dirty state behind."""
    with pytest.raises(ItemNotRegisteredError):
        set_value(ns, "f", ("nope",), "x")

    assert ns.item_states == {}


def test_register_item_force_resets_dirty_with_the_rest_of_runtime(ns):
    """Re-declaring rebuilds the runtime state: value, loaded, dirty reset."""
    register_item(ns, make_item("host", default="unset"))
    set_value(ns, "f", ("host",), "localhost")

    register_item(ns, make_item("host", default="unset"), force=True)

    assert is_dirty(ns, "f", ("host",)) is False
    assert get_raw(ns, "f", ("host",)) == "unset"


def test_unregister_file_cascade_drops_dirty_rows(ns):
    register_item(ns, make_item("host", default="unset"))
    set_value(ns, "f", ("host",), "localhost")

    unregister_file(ns, "f")

    assert list(iter_dirty(ns)) == []
    assert ns.item_states == {}


# ===========================================================================
# get_raw: write-back needs the stored value, not the resolved one
# ===========================================================================

def test_get_raw_keeps_the_template_and_the_text(ns):
    """Interpolation and conversion belong to the read path; raw keeps text."""
    register_item(ns, make_item("host", default="localhost"))
    register_item(ns, make_item("port", annotation=int, default="5432"))
    register_item(ns, make_item("url", default="${host}:${port}"))

    assert get_value(ns, "f", ("port",)) == 5432        # read path: an int
    assert get_raw(ns, "f", ("port",)) == "5432"        # write path: still text
    assert get_raw(ns, "f", ("url",)) == "${host}:${port}"


def test_get_raw_falls_back_to_the_declared_default(ns):
    register_item(ns, make_item("host", default="unset"))

    assert get_raw(ns, "f", ("host",)) == "unset"


def test_get_raw_reports_missing_instead_of_raising(ns):
    register_item(ns, make_item("host", default="unset"))

    assert get_raw(ns, "f", ("nope",)) is MISSING
    assert get_raw(ns, "nope", ("host",)) is MISSING


# ===========================================================================
# iter_dirty / clear_dirty: scopes are library, file, path
# ===========================================================================

def test_iter_dirty_yields_items_and_their_raw_values(ns):
    register_item(ns, make_item("host", default="unset"))
    register_item(ns, make_item("port", annotation=int, default="5432"))
    register_item(ns, make_item("clean", default="x"))
    set_value(ns, "f", ("host",), "localhost")
    set_value(ns, "f", ("port",), "5433")

    got = {item.path[0]: raw for item, raw in iter_dirty(ns)}

    assert got == {"host": "localhost", "port": "5433"}     # the clean row is absent
    assert all(isinstance(raw, str) for raw in got.values())


def test_iter_dirty_is_scoped_to_one_file(ns):
    register_file(ns, "g")
    register_item(ns, make_item("host", default="unset"))
    register_item(ns, make_item("host", file="g", default="unset"))
    set_value(ns, "f", ("host",), "f-host")
    set_value(ns, "g", ("host",), "g-host")

    assert [item.file for item, _ in iter_dirty(ns, "f")] == ["f"]
    assert [item.file for item, _ in iter_dirty(ns, "g")] == ["g"]
    assert len(list(iter_dirty(ns))) == 2


def test_iter_dirty_skips_an_unknown_file(ns):
    register_item(ns, make_item("host", default="unset"))
    set_value(ns, "f", ("host",), "localhost")

    assert list(iter_dirty(ns, "nope")) == []


def test_clear_dirty_clears_all_and_counts_flips(ns):
    register_item(ns, make_item("host", default="unset"))
    register_item(ns, make_item("port", default="5432"))
    register_item(ns, make_item("clean", default="x"))
    set_value(ns, "f", ("host",), "localhost")
    set_value(ns, "f", ("port",), "5433")

    assert clear_dirty(ns) == 2          # only two flags really flip
    assert list(iter_dirty(ns)) == []
    assert clear_dirty(ns) == 0          # nothing left to flip


def test_clear_dirty_can_target_one_path(ns):
    register_item(ns, make_item("host", default="unset"))
    register_item(ns, make_item("port", default="5432"))
    set_value(ns, "f", ("host",), "localhost")
    set_value(ns, "f", ("port",), "5433")

    assert clear_dirty(ns, "f", paths=[("host",)]) == 1
    assert is_dirty(ns, "f", ("host",)) is False
    assert is_dirty(ns, "f", ("port",)) is True


def test_clear_dirty_can_target_one_file(ns):
    register_file(ns, "g")
    register_item(ns, make_item("host", default="unset"))
    register_item(ns, make_item("host", file="g", default="unset"))
    set_value(ns, "f", ("host",), "f-host")
    set_value(ns, "g", ("host",), "g-host")

    assert clear_dirty(ns, "g") == 1
    assert is_dirty(ns, "f", ("host",)) is True
    assert is_dirty(ns, "g", ("host",)) is False


def test_clear_dirty_skips_unknown_targets(ns):
    register_item(ns, make_item("host", default="unset"))
    set_value(ns, "f", ("host",), "localhost")

    assert clear_dirty(ns, "nope") == 0
    assert clear_dirty(ns, "f", paths=[("nope",)]) == 0
    assert is_dirty(ns, "f", ("host",)) is True


def test_clear_dirty_accepts_either_root_spelling(ns):
    """Clearing accepts either spelling of the INI top-level row."""
    item = register_item(ns, make_item(("DEFAULT", "x"), file="conf.ini", default="unset"))
    set_value(ns, "conf.ini", ("DEFAULT", "x"), "1")

    assert clear_dirty(ns, "conf.ini", paths=[("DEFAULT", "x")]) == 1
    assert is_dirty(ns, "conf.ini", ("x",)) is False
    assert item.path == ("x",)


def test_clear_dirty_without_file_covers_every_file(ns):
    """``paths`` without ``file`` matches that path in every file."""
    register_file(ns, "g")
    register_item(ns, make_item("host", default="unset"))
    register_item(ns, make_item("host", file="g", default="unset"))
    register_item(ns, make_item("port", default="5432"))
    set_value(ns, "f", ("host",), "f-host")
    set_value(ns, "g", ("host",), "g-host")
    set_value(ns, "f", ("port",), "5433")

    assert clear_dirty(ns, paths=[("host",)]) == 2
    assert is_dirty(ns, "f", ("host",)) is False
    assert is_dirty(ns, "g", ("host",)) is False
    assert is_dirty(ns, "f", ("port",)) is True


# ===========================================================================
# text mode: set_text writes the row as text, not as a value
# ===========================================================================
#
# Two content channels, one row. ``set_value`` writes a *value* (converted on
# read by the annotation); ``set_text`` writes *text* (interpolated on read, never
# converted) and is literally what the write-back puts in the file. The second
# channel exists so an advanced editor can say "this line, as I typed it" without
# the declared type having the last word — see ``_stored`` / ``_resolve``.

def test_set_text_stores_the_text_and_marks_it_dirty(ns):
    register_item(ns, make_item("host", default="localhost"))
    register_item(ns, make_item("url", default=""))

    set_text(ns, "f", ("url",), "http://${host}:5432")

    assert get_raw(ns, "f", ("url",)) == "http://${host}:5432"
    assert is_dirty(ns, "f", ("url",)) is True
    assert is_raw(ns, "f", ("url",)) is True
    assert get_value(ns, "f", ("url",)) == "http://localhost:5432"

    # A bulk read is the point read, text row or not.
    assert {item.path: value for item, value, _ in iter_all(ns)} == {
        ("host",): "localhost",
        ("url",): "http://localhost:5432",
    }


def test_set_text_reads_back_interpolated_without_converting(ns):
    """Text mode stops after interpolation: the annotation is never applied."""
    register_item(ns, make_item("n", annotation=int, default="8080"))
    register_item(ns, make_item("port", annotation=int, default="5432"))

    set_text(ns, "f", ("port",), "${n}")
    resolved = get_value(ns, "f", ("port",))

    assert resolved == "8080"          # interpolated ...
    assert isinstance(resolved, str)   # ... and still text, not the int 8080


def test_set_text_accepts_a_text_the_annotation_could_not_build(ns):
    """The point of the verb: "write this line", not "give me a value".

    ``set_value`` stores such a value and lets the *next read* raise
    (``test_write_side_trusts_the_caller_and_writes_a_value_as_given``); a text
    row answers its text instead, so a file may hold what no value can spell.
    """
    register_item(ns, make_item("port", annotation=int, default="5432"))

    set_text(ns, "f", ("port",), "not-an-int")

    assert get_value(ns, "f", ("port",)) == "not-an-int"
    assert get_raw(ns, "f", ("port",)) == "not-an-int"


def test_set_text_still_raises_for_a_bad_reference_and_a_cycle(ns):
    """Interpolation is the same code path; only the conversion step is skipped."""
    register_item(ns, make_item("host", default="localhost"))
    register_item(ns, make_item("url", default=""))

    set_text(ns, "f", ("url",), "${nope}")
    with pytest.raises(ReferenceNotFoundError):
        get_value(ns, "f", ("url",))

    set_text(ns, "f", ("host",), "${host}")
    with pytest.raises(CircularReferenceError):
        get_value(ns, "f", ("host",))


def test_text_rows_chain_through_the_same_interpolator(ns):
    """A text row is a template like any other, so references compose."""
    register_item(ns, make_item("n", default="7"))
    register_item(ns, make_item("host", default=""))
    register_item(ns, make_item("url", annotation=int, default=""))

    set_text(ns, "f", ("host",), "h${n}")
    set_text(ns, "f", ("url",), "http://${host}/")

    assert get_value(ns, "f", ("url",)) == "http://h7/"


def test_set_text_treats_the_empty_text_as_content(ns):
    """An empty text is content, not "no value": no default comes back."""
    register_item(ns, make_item("host", default="localhost"))

    set_text(ns, "f", ("host",), "")

    assert get_value(ns, "f", ("host",)) == ""
    assert get_raw(ns, "f", ("host",)) == ""
    assert is_raw(ns, "f", ("host",)) is True


def test_set_text_keeps_a_container_leaf_as_text(ns):
    """A container annotation is a *target*, not a promise: text stays text."""
    register_item(ns, make_item("small", default="128"))
    register_item(ns, make_item("specs", annotation=dict, default={}))

    set_text(ns, "f", ("specs",), '{"small": ${small}}')

    assert get_value(ns, "f", ("specs",)) == '{"small": 128}'


def test_set_text_requires_a_str_and_creates_no_state(ns):
    register_item(ns, make_item("host", default="localhost"))

    with pytest.raises(TypeError):
        set_text(ns, "f", ("host",), 5)            # type: ignore[arg-type]
    with pytest.raises(TypeError):
        set_text(ns, "f", ("host",), None)         # type: ignore[arg-type]

    assert ns.item_states == {}
    assert is_raw(ns, "f", ("host",)) is False
    assert get_raw(ns, "f", ("host",)) == "localhost"


def test_set_text_needs_a_registered_file_and_item(ns):
    with pytest.raises(FileNotRegisteredError):
        set_text(ns, "nofile", ("host",), "x")
    with pytest.raises(ItemNotRegisteredError) as ei:
        set_text(ns, "f", ("host",), "x")
    assert ei.value.path == ("host",)


def test_set_value_closes_text_mode(ns):
    """One content channel at a time: a value write takes the row back."""
    register_item(ns, make_item("n", annotation=int, default="8080"))
    register_item(ns, make_item("port", annotation=int, default="5432"))
    set_text(ns, "f", ("port",), "${n}")

    set_value(ns, "f", ("port",), "9090")

    assert is_raw(ns, "f", ("port",)) is False
    assert get_raw(ns, "f", ("port",)) == "9090"
    assert get_value(ns, "f", ("port",)) == 9090        # conversion is back


def test_set_text_closes_the_value_channel(ns):
    """A text write stores no value, so nothing stale can resurface later."""
    register_item(ns, make_item("host", default="localhost"))
    register_item(ns, make_item("other", default="text"))
    set_value(ns, "f", ("host",), "typed")

    set_text(ns, "f", ("host",), "${other}")

    state = ns.item_states[(ns.files["f"].id, ("host",))]
    assert state.value is MISSING
    assert state.text == "${other}"
    assert get_value(ns, "f", ("host",)) == "text"


def test_is_raw_is_lenient(ns):
    """Unwritten, undeclared, unregistered: all False, the is_loaded rule."""
    register_item(ns, make_item("host", default="localhost"))

    assert is_raw(ns, "f", ("host",)) is False
    assert is_raw(ns, "f", ("nope",)) is False
    assert is_raw(ns, "nope", ("host",)) is False


def test_iter_dirty_yields_the_text_of_a_text_row(ns):
    """The write-back payload is the text itself, not a rendering of a value."""
    register_item(ns, make_item("url", default=""))

    set_text(ns, "f", ("url",), "http://${host}/")

    assert [(item.path, raw) for item, raw in iter_dirty(ns)] == [
        (("url",), "http://${host}/"),
    ]


def test_clear_dirty_keeps_text_mode(ns):
    """Dirtiness goes, content stays: the text is the row, not a change."""
    register_item(ns, make_item("host", default="h"))
    register_item(ns, make_item("url", default=""))
    set_text(ns, "f", ("url",), "${host}/x")

    assert clear_dirty(ns) == 1

    assert is_dirty(ns, "f", ("url",)) is False
    assert is_raw(ns, "f", ("url",)) is True
    assert get_raw(ns, "f", ("url",)) == "${host}/x"
    assert get_value(ns, "f", ("url",)) == "h/x"


def test_reading_a_text_row_never_writes_a_derived_value_back(ns):
    """Resolution is still a read: the template is never baked into the state."""
    register_item(ns, make_item("host", default="localhost"))
    register_item(ns, make_item("url", default=""))
    set_text(ns, "f", ("url",), "http://${host}/")

    assert get_value(ns, "f", ("url",)) == "http://localhost/"

    assert get_raw(ns, "f", ("url",)) == "http://${host}/"
    assert is_raw(ns, "f", ("url",)) is True


def test_unregister_item_drops_text_mode(ns):
    register_item(ns, make_item("url", default=""))
    set_text(ns, "f", ("url",), "${host}/x")

    unregister_item(ns, "f", ("url",))

    assert is_raw(ns, "f", ("url",)) is False
    assert get_raw(ns, "f", ("url",)) is MISSING
    assert list(iter_dirty(ns)) == []


def test_register_item_force_resets_text_mode(ns):
    """Re-declaring rebuilds the runtime state, the text channel included."""
    register_item(ns, make_item("url", default="declared"))
    set_text(ns, "f", ("url",), "${host}/x")

    register_item(ns, make_item("url", default="declared"), force=True)

    assert is_raw(ns, "f", ("url",)) is False
    assert get_value(ns, "f", ("url",)) == "declared"


def test_a_text_row_answers_references_from_the_default_layer(ns):
    """The main file's rows are the ``${name}`` fallback layer — text included.

    This is the conf.ini shape: ``path.theme`` is text a user (or a CLI) typed, and
    every other file references it by name.
    """
    register_item(ns, make_item("path.preference", file=MAIN_FILE, default="/pref"))
    register_item(ns, make_item("path.theme", file=MAIN_FILE, default="/themes"))
    register_item(ns, make_item("sheet", default=""))

    set_text(ns, MAIN_FILE, ("path", "theme"), "${path:preference}/theme2")

    assert get_value(ns, MAIN_FILE, ("path", "theme")) == "/pref/theme2"
    set_value(ns, "f", ("sheet",), "${path:theme}/main.qss")
    assert get_value(ns, "f", ("sheet",)) == "/pref/theme2/main.qss"


# ===========================================================================
# deletion: delete_value asks for the entry to leave the file
# ===========================================================================

def test_delete_value_marks_the_row_and_reports_a_deletion(ns):
    """The change set says *deleted*, not "a value that happens to be MISSING"."""
    register_item(ns, make_item("p.x", default=1))

    delete_value(ns, "f", ("p", "x"))

    assert is_deleted(ns, "f", ("p", "x")) is True
    assert is_dirty(ns, "f", ("p", "x")) is True
    assert list(iter_dirty(ns, "f")) == [(get_item(ns, "f", ("p", "x")), DELETED)]


def test_a_deleted_row_reads_as_its_default_again(ns):
    """The declaration survives, so the row falls back to the default, text-free."""
    register_item(ns, make_item("p.x", annotation=int, default=7))
    set_value(ns, "f", ("p", "x"), 8)

    delete_value(ns, "f", ("p", "x"))

    assert get_value(ns, "f", ("p", "x")) == 7
    assert get_raw(ns, "f", ("p", "x")) == 7


def test_a_deleted_row_with_no_default_has_no_value(ns):
    register_item(ns, make_item("p.x"))
    set_value(ns, "f", ("p", "x"), "x")

    delete_value(ns, "f", ("p", "x"))

    assert get_value(ns, "f", ("p", "x")) is MISSING
    assert get_raw(ns, "f", ("p", "x")) is MISSING


def test_delete_value_closes_the_text_channel(ns):
    """One content answer at a time: deleting a text-mode row drops its text."""
    register_item(ns, make_item("url", default=""))
    set_text(ns, "f", ("url",), "${host}/x")

    delete_value(ns, "f", ("url",))

    assert is_raw(ns, "f", ("url",)) is False
    assert get_raw(ns, "f", ("url",)) == ""           # the declared default again
    assert [raw for _, raw in iter_dirty(ns, "f")] == [DELETED]   # the text is gone


def test_set_value_undoes_a_deletion(ns):
    """The row is a row again: the next flush writes the entry back."""
    register_item(ns, make_item("p.x", annotation=int, default=1))
    delete_value(ns, "f", ("p", "x"))

    set_value(ns, "f", ("p", "x"), 2)

    assert is_deleted(ns, "f", ("p", "x")) is False
    assert [(item.path, raw) for item, raw in iter_dirty(ns, "f")] == [(("p", "x"), 2)]


def test_a_loader_write_undoes_a_deletion(ns):
    """The entry is back in the file, so the pending removal is no longer true."""
    register_item(ns, make_item("p.x", default=1))
    delete_value(ns, "f", ("p", "x"))

    _write_loaded(ns, "f", ("p", "x"), 5)

    assert is_deleted(ns, "f", ("p", "x")) is False
    assert is_dirty(ns, "f", ("p", "x")) is False


def test_clear_dirty_keeps_the_deletion(ns):
    """Dirtiness is the *pending* flag; "no entry in the file" is content."""
    register_item(ns, make_item("p.x", default=1))
    delete_value(ns, "f", ("p", "x"))

    assert clear_dirty(ns, "f") == 1

    assert is_dirty(ns, "f", ("p", "x")) is False
    assert is_deleted(ns, "f", ("p", "x")) is True
    assert get_value(ns, "f", ("p", "x")) == 1


def test_delete_value_requires_file_and_item(ns):
    with pytest.raises(FileNotRegisteredError):
        delete_value(ns, "nofile", ("p", "x"))
    with pytest.raises(ItemNotRegisteredError):
        delete_value(ns, "f", ("p", "x"))


def test_is_deleted_is_lenient_about_unknown_rows(ns):
    assert is_deleted(ns, "nofile", ("p", "x")) is False
    assert is_deleted(ns, "f", ("p", "x")) is False


def test_delete_value_on_an_ini_root_alias_hits_the_same_row(ns):
    """``("DEFAULT", "x")`` and ``("x",)`` are one row; deleting either marks it."""
    register_file(ns, "f", force=True, format="ini")
    register_item(ns, make_item("x", default="v"))

    delete_value(ns, "f", ("DEFAULT", "x"))

    assert is_deleted(ns, "f", ("x",)) is True
