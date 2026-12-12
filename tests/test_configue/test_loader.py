# loader: unified INI / JSON load entry, plus reader registration.
"""Orientation.

- Readers yield ``Raw``; ``load`` owns flatten and write. Writes do no type
  conversion: ``registry.get_value`` coerces on read.
- Expansion stops at ``declared_leaves``; a caller ``is_leaf`` adds to that.
- A written leaf lands once as ``loaded=True, dirty=False``; only ``set_value``
  makes it dirty.
- ``load`` is gated by ``is_file_loaded``, which ``force_file`` does not bypass;
  ``reload`` does, and re-marks the file loaded.
- ``register_reader`` declares a format's capabilities (``annotation`` /
  ``references`` / ``flat``); the loader picks transform layers from those.
"""

import io
import logging
from pathlib import Path
from typing import Any, Iterator

import pytest

from albuswall.configue import (
    MISSING,
    ROOT,
    ConfigItem,
    DefaultNamespace,
    FileAlreadyRegisteredError,
    Include,
    Origin,
    MAIN_FILE,
    Raw,
    base_dir_of,
    configclass,
    declared_leaves,
    get_file,
    get_item,
    get_value,
    is_dirty,
    is_loaded,
    iter_unloaded,
    known_paths,
    load,
    load_ini,
    load_json,
    register_file,
    register_item,
    is_file_loaded,
    iter_lines,
    new_namespace,
    register_reader,
    reload_ini,
    resolve_path,
    resolve_source,
    set_base_dir,
    set_file_path,
    clear_file_path,
    file_path_of,
)


# Full suite: only selected under ``-m full`` (see root conftest.py)
pytestmark = pytest.mark.full


# ===========================================================================
# The escape hatch, spelled once
# ===========================================================================
# The cases below pin the *pipeline* — reader -> transforms -> rows — with files
# that carry no declaration at all, which is exactly the plugin escape hatch
# (``auto_register=True``). The default read is declaration-only (a key nobody
# declared is skipped and reported; see ``test_declaration_only.py``), so the
# hatch is opened here once instead of at every call site below. A case that
# passes ``auto_register`` explicitly still wins.
_verbs = load, load_ini, load_json, reload_ini


def load(ns, source, **kwargs):
    return _verbs[0](ns, source, **{"auto_register": True, **kwargs})


def load_ini(ns, source, **kwargs):
    return _verbs[1](ns, source, **{"auto_register": True, **kwargs})


def load_json(ns, source, **kwargs):
    return _verbs[2](ns, source, **{"auto_register": True, **kwargs})


def reload_ini(ns, source, **kwargs):
    return _verbs[3](ns, source, **{"auto_register": True, **kwargs})



# ===========================================================================
# INI
# ===========================================================================

def test_load_ini_values_are_strings(make_ini):
    path = make_ini("[db]\nhost = localhost\nport = 5432\n")

    assert load_ini(DefaultNamespace, path) == 2

    assert get_value(DefaultNamespace, str(path), ("db", "port")) == "5432"
    item = get_item(DefaultNamespace, str(path), ("db", "port"))
    assert item.annotation is str                      # no type conversion
    assert is_loaded(DefaultNamespace, str(path), ("db", "port"))


def test_load_ini_default_section_is_root(make_ini):
    path = make_ini("timeout = 5\n[db]\nhost = h\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("timeout",)) == "5"
    assert known_paths(DefaultNamespace, str(path)) == {("timeout",), ("db", "host")}


def test_load_ini_nested_sections(make_ini):
    path = make_ini("[a.b.c]\nk = v\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("a", "b", "c", "k")) == "v"


def test_load_ini_registers_file_and_items(make_ini):
    path = make_ini("[s]\nk = v\n")

    load_ini(DefaultNamespace, path)

    assert len(DefaultNamespace.files) == 1
    assert len(DefaultNamespace.config_items) == 1


def test_load_ini_from_iterable_of_lines():
    assert load_ini(DefaultNamespace, ["[s]", "k = v"], file="inline.ini") == 1
    assert get_value(DefaultNamespace, "inline.ini", ("s", "k")) == "v"


# ===========================================================================
# JSON
# ===========================================================================

def test_load_json_flattens_and_keeps_native_types(make_json):
    path = make_json({"db": {"host": "h", "port": 5432, "debug": True}, "tags": ["a"]})

    assert load_json(DefaultNamespace, path) == 4
    assert get_value(DefaultNamespace, str(path), ("db", "port")) == 5432
    assert get_value(DefaultNamespace, str(path), ("db", "debug")) is True
    assert get_value(DefaultNamespace, str(path), ("tags",)) == ["a"]
    assert get_item(DefaultNamespace, str(path), ("db", "port")).annotation is object


def test_load_json_scalar_root(make_json):
    path = make_json(7)

    assert load_json(DefaultNamespace, path) == 1
    assert get_value(DefaultNamespace, str(path), ()) == 7


def test_load_json_is_leaf_truncates_deep_subtree(make_json):
    path = make_json({"db": {"host": "h", "extra": {"deep": [1, 2]}}})

    load_json(DefaultNamespace, path, is_leaf=lambda p: p == ("db", "extra"))

    assert get_value(DefaultNamespace, str(path), ("db", "extra")) == {"deep": [1, 2]}
    assert get_item(DefaultNamespace, str(path), ("db", "extra", "deep")) is None


def test_load_json_from_stringio():
    stream = io.StringIO('{"a": {"b": true}}')

    assert load_json(DefaultNamespace, stream, file="stream.json") == 1
    assert get_value(DefaultNamespace, "stream.json", ("a", "b")) is True


# ===========================================================================
# Format inference and explicit override
# ===========================================================================

@pytest.mark.parametrize("suffix", [".ini", ".cfg", ".conf", ".INI"])
def test_ini_suffixes_are_detected(tmp_path, suffix):
    path = tmp_path / f"app{suffix}"
    path.write_text("[s]\nk = v\n", encoding="utf-8")

    load(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("s", "k")) == "v"
    assert get_item(DefaultNamespace, str(path), ("s", "k")).annotation is str


def test_other_suffixes_default_to_json(tmp_path):
    path = tmp_path / "app.txt"
    path.write_text('{"s": {"k": 1}}', encoding="utf-8")

    load(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("s", "k")) == 1


def test_explicit_format_overrides_suffix(tmp_path):
    path = tmp_path / "app.txt"
    path.write_text("[s]\nk = 1\n", encoding="utf-8")

    load(DefaultNamespace, path, format="ini")

    assert get_value(DefaultNamespace, str(path), ("s", "k")) == "1"


def test_unsupported_format_raises(tmp_path):
    path = tmp_path / "app.ini"
    path.write_text("", encoding="utf-8")

    with pytest.raises(ValueError, match="unsupported config format"):
        load(DefaultNamespace, path, format="yaml")


# ===========================================================================
# file= / auto_register / repeat loads
# ===========================================================================

def test_file_parameter_sets_registry_key(make_ini):
    path = make_ini("[a]\nk = 1\n")

    load_ini(DefaultNamespace, path, file="alias")

    assert get_value(DefaultNamespace, "alias", ("a", "k")) == "1"
    assert get_value(DefaultNamespace, str(path), ("a", "k")) is MISSING   # key only
    assert list(DefaultNamespace.files) == ["alias"]


def test_load_twice_is_blocked_by_the_loaded_flag(make_ini):
    """A second ``load`` is blocked by the loaded flag: no write, returns 0."""
    path = make_ini("[a]\nk = 1\n")

    assert load_ini(DefaultNamespace, path) == 1
    assert is_file_loaded(DefaultNamespace, str(path)) is True

    assert load_ini(DefaultNamespace, path) == 0            # blocked, no repeat load
    assert get_value(DefaultNamespace, str(path), ("a", "k")) == "1"
    assert known_paths(DefaultNamespace, str(path)) == {("a", "k")}


def test_a_leaf_lands_as_one_state_row(make_ini):
    """One leaf builds one state row: value, loaded and dirty in one write."""
    path = make_ini("[a]\nx = 1\ny = 2\n")

    applied = load_ini(DefaultNamespace, path)

    assert applied == 2
    assert len(DefaultNamespace.item_states) == applied        # no duplicate state rows
    assert all(
        st.loaded and not st.dirty
        for st in DefaultNamespace.item_states.values()
    )


def test_force_file_does_not_bypass_the_loaded_guard(make_ini):
    """``force_file`` only lets the file row re-register, it never re-reads."""
    path = make_ini("[a]\nk = 1\n")
    load_ini(DefaultNamespace, path)

    assert load_ini(DefaultNamespace, path, force_file=True) == 0


def test_load_accepts_a_file_that_was_registered_first(make_ini):
    """Register-then-read works: ``force_file`` defaults to the facade's ``True``."""
    path = make_ini("[a]\nk = 1\n")
    register_file(DefaultNamespace, str(path))

    assert load_ini(DefaultNamespace, path) == 1
    assert is_file_loaded(DefaultNamespace, str(path)) is True


def test_an_explicit_force_file_false_still_refuses_the_row(make_ini):
    """Explicit ``force_file=False`` keeps the file-table refusal, a separate guard."""
    path = make_ini("[a]\nk = 1\n")
    register_file(DefaultNamespace, str(path))

    with pytest.raises(FileAlreadyRegisteredError):
        load_ini(DefaultNamespace, path, force_file=False)

    assert is_file_loaded(DefaultNamespace, str(path)) is False


def test_reload_reads_the_file_again(make_ini):
    """``reload`` re-reads upstream and re-marks the file loaded."""
    path = make_ini("[a]\nk = 1\n")
    load_ini(DefaultNamespace, path)
    path.write_text("[a]\nk = 2\n", encoding="utf-8")

    assert reload_ini(DefaultNamespace, path) == 1

    assert get_value(DefaultNamespace, str(path), ("a", "k")) == "2"
    assert is_file_loaded(DefaultNamespace, str(path)) is True
    assert is_loaded(DefaultNamespace, str(path), ("a", "k")) is True
    assert load_ini(DefaultNamespace, path) == 0            # gate closes again


def test_reload_of_a_never_loaded_file_is_a_plain_load(make_ini):
    path = make_ini("[a]\nk = 1\n")

    assert reload_ini(DefaultNamespace, path) == 1
    assert is_file_loaded(DefaultNamespace, str(path)) is True


def test_the_guard_uses_the_file_key_not_the_source(make_ini):
    """The ``file=`` alias is the registry key; the gate follows it, not the source."""
    path = make_ini("[a]\nk = 1\n")

    assert load_ini(DefaultNamespace, path, file="alias") == 1
    assert is_file_loaded(DefaultNamespace, "alias") is True
    assert load_ini(DefaultNamespace, path, file="alias") == 0


def test_a_failed_read_is_not_marked_loaded():
    """A failed read is not recorded, so the next call can read again."""
    calls: list[int] = []

    def read_flaky(source, *, root=ROOT):
        calls.append(1)
        yield Raw(root + ("k",), len(calls), Origin("<flaky>"))
        if len(calls) == 1:
            raise RuntimeError("boom")

    register_reader("flaky", read_flaky)

    with pytest.raises(RuntimeError):
        load(DefaultNamespace, [], format="flaky", file="b")

    assert is_file_loaded(DefaultNamespace, "b") is False       # retry not blocked

    assert load(DefaultNamespace, [], format="flaky", file="b", force_file=True) == 1
    assert get_value(DefaultNamespace, "b", ("k",)) == 2
    assert is_file_loaded(DefaultNamespace, "b") is True


def test_an_empty_file_counts_as_read_once(tmp_path):
    """An empty read still flags the file, so the second call is blocked."""
    path = tmp_path / "empty.ini"
    path.write_text("", encoding="utf-8")

    assert load_ini(DefaultNamespace, path) == 0
    assert is_file_loaded(DefaultNamespace, str(path)) is True
    assert load_ini(DefaultNamespace, path) == 0


def test_auto_register_false_skips_unknown_keys(make_ini):
    """``auto_register=False`` is the default read: no row, no value, no guess."""
    path = make_ini("[a]\nk = 1\n")

    assert load_ini(DefaultNamespace, path, auto_register=False) == 0
    assert DefaultNamespace.config_items == {}


def test_auto_register_false_still_writes_known_keys(make_ini):
    path = make_ini("[a]\nknown = 1\nunknown = 2\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("a", "known"), file=str(path), annotation=str, default="d"),
    )

    assert load_ini(DefaultNamespace, path, auto_register=False, force_file=True) == 1
    assert get_value(DefaultNamespace, str(path), ("a", "known")) == "1"
    assert get_item(DefaultNamespace, str(path), ("a", "unknown")) is None


def test_loader_registers_item_with_default_and_annotation(make_ini):
    """The hatch's typing: ``annotation`` / ``default`` describe the row it creates."""
    path = make_ini("[a]\nk = 1\n")

    load_ini(DefaultNamespace, path, annotation=int, default=0)

    item = get_item(DefaultNamespace, str(path), ("a", "k"))
    assert item.annotation is int
    assert item.default == 0


# ===========================================================================
# Interaction with registration time
# ===========================================================================

def test_loaded_keys_are_marked_and_missing_ones_are_not(make_ini):
    path = make_ini("[db]\nhost = h\n")

    register_file(DefaultNamespace, str(path))       # register before the decorator

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "default"
        port: int = 1

    load_ini(DefaultNamespace, path, force_file=True)

    assert is_loaded(DefaultNamespace, str(path), ("db", "host"))
    assert not is_loaded(DefaultNamespace, str(path), ("db", "port"))
    assert [item.path for item in iter_unloaded(DefaultNamespace)] == [("db", "port")]


def test_load_overrides_declared_default_but_keeps_registry_default(make_ini):
    path = make_ini("[db]\nhost = loaded\n")

    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "declared"

    load_ini(DefaultNamespace, path, force_file=True)

    assert DB.current("host") == "loaded"
    assert get_item(DefaultNamespace, str(path), ("db", "host")).default == "declared"


def test_is_leaf_uses_known_paths_as_expansion_boundary(make_json):
    """Declared paths as boundary: a dict item lands whole, never expanded."""
    path = make_json({"db": {"name": "n", "extra": {"deep": 1}}})

    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        name: str = "x"
        extra: dict | None = None

    leaves = known_paths(DefaultNamespace, str(path))       # {("db","name"), ("db","extra")}

    load_json(DefaultNamespace, path, force_file=True, is_leaf=lambda p: p in leaves)

    assert get_value(DefaultNamespace, str(path), ("db", "name")) == "n"
    assert get_value(DefaultNamespace, str(path), ("db", "extra")) == {"deep": 1}
    assert get_item(DefaultNamespace, str(path), ("db", "extra", "deep")) is None
    assert DB.current("extra") == {"deep": 1}


def test_without_is_leaf_deep_subtrees_are_expanded(make_json):
    path = make_json({"db": {"extra": {"deep": 1}}})

    load_json(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("db", "extra", "deep")) == 1
    assert get_item(DefaultNamespace, str(path), ("db", "extra")) is None


# ===========================================================================
# Expansion boundary: declared leaf paths (JSON truncated, INI gathered)
# ===========================================================================

def test_json_declared_dict_leaf_keeps_the_subtree_whole(make_json):
    """A JSON subtree stops at a declared leaf: the whole dict lands in that row."""
    path = make_json({"db": {"host": "h", "extra": {"deep": 1}}})
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(path), annotation=dict, default=None),
    )

    assert load_json(DefaultNamespace, path, force_file=True) == 1

    assert get_value(DefaultNamespace, str(path), ("db",)) == {
        "host": "h", "extra": {"deep": 1},
    }
    assert get_item(DefaultNamespace, str(path), ("db", "host")) is None
    assert declared_leaves(DefaultNamespace, str(path)) == {("db",)}


def test_ini_declared_dict_leaf_gathers_the_section(make_ini):
    """The same declaration inverted for INI: the section's entries gather."""
    path = make_ini(
        "[db]\nhost = localhost\nport = 5432\n[db.opt]\nx = 1\n[other]\nk = v\n"
    )
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(path), annotation=dict, default=None),
    )

    assert load_ini(DefaultNamespace, path, force_file=True) == 2

    assert get_value(DefaultNamespace, str(path), ("db",)) == {
        "host": "localhost", "port": "5432", "opt": {"x": "1"},
    }
    assert get_item(DefaultNamespace, str(path), ("db", "host")) is None
    assert known_paths(DefaultNamespace, str(path)) == {("db",), ("other", "k")}


def test_both_formats_land_on_the_same_row_for_a_dict_leaf(make_json, make_ini):
    """One declaration over both formats lands the same value on one row.

    Gathering unifies the structure; the annotation decides the element types.
    """
    json_path = make_json({"db": {"port": 5432, "retries": 3}})
    ini_path = make_ini("[db]\nport = 5432\nretries = 3\n")

    for path in (json_path, ini_path):
        register_file(DefaultNamespace, str(path))
        register_item(
            DefaultNamespace,
            ConfigItem(
                path=("db",), file=str(path),
                annotation=dict[str, int], default=None,
            ),
        )
        assert load(DefaultNamespace, path, force_file=True) == 1
        assert get_value(DefaultNamespace, str(path), ("db",)) == {
            "port": 5432, "retries": 3,
        }


def test_a_bare_container_declaration_leaves_the_elements_as_written(make_json, make_ini):
    """A bare ``dict`` declaration gathers structure only, never guesses elements."""
    ini_path = make_ini("[db]\nport = 5432\n")
    register_file(DefaultNamespace, str(ini_path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(ini_path), annotation=dict, default=None),
    )
    load_ini(DefaultNamespace, ini_path, force_file=True)

    assert get_value(DefaultNamespace, str(ini_path), ("db",)) == {"port": "5432"}


def test_ini_gathering_happens_after_includes_expand(make_ini):
    """Middle-layer order: ``@include`` expands into leaves, then gathering runs."""
    path = make_ini("[db]\n@include = base\nx = 1\n[base]\ny = 2\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(path), annotation=dict, default=None),
    )

    load_ini(DefaultNamespace, path, force_file=True)

    assert get_value(DefaultNamespace, str(path), ("db",)) == {"x": "1", "y": "2"}


def test_leaf_boundary_is_per_file(make_ini):
    """Leaf boundaries are per file: a declaration never gathers another file."""
    collected = make_ini("[db]\nhost = A\n", name="a.ini")
    expanded = make_ini("[db]\nhost = B\nport = 1\n", name="b.ini")
    register_file(DefaultNamespace, str(collected))
    register_file(DefaultNamespace, str(expanded))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(collected), annotation=dict, default=None),
    )

    assert load(DefaultNamespace, collected, force_file=True) == 1
    assert load(DefaultNamespace, expanded, force_file=True) == 2

    assert get_value(DefaultNamespace, str(collected), ("db",)) == {"host": "A"}
    assert get_value(DefaultNamespace, str(expanded), ("db",)) is MISSING
    assert get_value(DefaultNamespace, str(expanded), ("db", "host")) == "B"


def test_leaf_boundary_follows_the_item_table_not_the_annotation(make_ini):
    """A declared child overrides the parent's leaf claim (registry owns that call)."""
    path = make_ini("[db]\nhost = h\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=str(path), annotation=dict, default=None),
    )
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=str(path), annotation=str, default="d"),
    )

    assert declared_leaves(DefaultNamespace, str(path)) == {("db", "host")}
    assert load_ini(DefaultNamespace, path, force_file=True) == 1

    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "h"
    assert get_value(DefaultNamespace, str(path), ("db",)) is None      # default kept


def test_caller_is_leaf_adds_a_boundary_of_its_own(make_ini):
    """``is_leaf`` adds to the declaration: an undeclared section can still gather."""
    path = make_ini("[db]\nhost = h\nport = 1\n")

    assert load(
        DefaultNamespace, path, is_leaf=lambda p: p == ("db",)
    ) == 1

    assert get_value(DefaultNamespace, str(path), ("db",)) == {"host": "h", "port": "1"}


def test_collect_keeps_document_order():
    """A gathered group sits at its first event; other entries keep their place."""
    from albuswall.configue._reader.transform import collect

    # ``Any``: the transform pass is typed against the reader protocol's own
    # ``Raw``, while a test builds the public one — same shape, one type checker.
    events: list[Any] = [
        Raw(("a", "k"), "1", Origin("<x>")),
        Raw(("db", "host"), "h", Origin("<x>", 2, "db")),
        Raw(("b", "k"), "3", Origin("<x>")),
        Raw(("db", "extra", "deep"), "4", Origin("<x>", 4, "db")),
    ]

    out = list(collect(events, lambda p: p == ("db",)))

    assert [(event.path, event.value) for event in out] == [
        (("a", "k"), "1"),
        (("db",), {"host": "h", "extra": {"deep": "4"}}),
        (("b", "k"), "3"),
    ]
    assert out[1].origin.line_no == 2            # starts at its first member


def test_ini_text_is_stored_raw_and_read_as_the_annotated_type(make_ini):
    """The loader stores text; the resolver turns it into ``int`` on read."""
    path = make_ini("[db]\nport = 5432\n")

    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        port: int = 0

    load_ini(DefaultNamespace, path, force_file=True)

    fid = get_file(DefaultNamespace, str(path)).id
    stored = DefaultNamespace.item_states[(fid, ("db", "port"))].value
    assert stored == "5432"                    # stored as text
    assert DB.current("port") == 5432      # read back as int


# ===========================================================================
# INI details (observed only through ``load_ini``)
# ===========================================================================

def test_ini_continuation_lines_join_values(make_ini):
    path = make_ini("[s]\nc = multi\n    line\n    value\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("s", "c")) == "multi\nline\nvalue"


def test_ini_colon_separator(make_ini):
    path = make_ini("u : http://x\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("u",)) == "http://x"


def test_ini_comments_are_not_items(make_ini):
    path = make_ini("# top\n; also\n[s] # trailing\nk = v\n")

    load_ini(DefaultNamespace, path)

    assert known_paths(DefaultNamespace, str(path)) == {("s", "k")}


def test_ini_dotted_key_unfolds(make_ini):
    path = make_ini("a.b = 1\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("a", "b")) == "1"


def test_ini_bad_lines_are_skipped(make_ini):
    path = make_ini("[ok]\na = 1\n[bad\n= 3\ngarbage line\n[s]\nb = 2\n")

    assert load_ini(DefaultNamespace, path) == 2
    assert known_paths(DefaultNamespace, str(path)) == {("ok", "a"), ("s", "b")}


def test_ini_include_directive_yields_no_item(make_ini):
    path = make_ini("[a]\n@include = base, extra\nk = v\n")

    load_ini(DefaultNamespace, path)

    assert known_paths(DefaultNamespace, str(path)) == {("a", "k")}


# ===========================================================================
# @include: the parse layer describes, the expand layer resolves
# ===========================================================================

def test_ini_include_inlines_the_target_section(make_ini):
    """``@include = base`` copies base's content in; base's own section stays."""
    path = make_ini("[a]\n@include = base\nk = v\n\n[base]\nx = 1\n")

    load_ini(DefaultNamespace, path)

    assert known_paths(DefaultNamespace, str(path)) == {
        ("a", "k"), ("a", "x"), ("base", "x"),
    }
    assert get_value(DefaultNamespace, str(path), ("a", "x")) == "1"


def test_ini_include_targets_may_be_defined_later(make_ini):
    """The expand layer buffers the whole event stream: targets may come later."""
    path = make_ini("[a]\n@include = base, extra\n[base]\nx = 1\n[extra]\ny = 2\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("a", "x")) == "1"
    assert get_value(DefaultNamespace, str(path), ("a", "y")) == "2"


def test_ini_include_brings_subsections_along(make_ini):
    """Includes match by path prefix: ``base`` brings ``[base.x]`` to ``a.x``."""
    path = make_ini("[a]\n@include = base\n[base.x]\nk = 1\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("a", "x", "k")) == "1"


def test_ini_include_target_may_be_nested(make_ini):
    path = make_ini("[a]\n@include = base.x\n[base.x]\nk = 1\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("a", "k")) == "1"
    assert known_paths(DefaultNamespace, str(path)) == {("a", "k"), ("base", "x", "k")}


def test_ini_include_chains_expand(make_ini):
    """An included section may include in turn: directives move with the content."""
    path = make_ini(
        "[a]\n@include = base\n[base]\n@include = core\nm = 2\n[core]\nn = 3\n"
    )

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("a", "m")) == "2"
    assert get_value(DefaultNamespace, str(path), ("a", "n")) == "3"
    assert get_value(DefaultNamespace, str(path), ("base", "n")) == "3"


def test_ini_include_into_the_default_section(make_ini):
    """The default section is nameless: its content lands at the root path."""
    path = make_ini("@include = base\nk = 0\n[base]\nx = 1\n")

    load_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("x",)) == "1"
    assert get_value(DefaultNamespace, str(path), ("k",)) == "0"


def test_ini_sectionless_and_default_entries_read_as_one_section(make_ini):
    """Headerless entries and ``[DEFAULT]`` are one layer, both landing at the root."""
    path = make_ini("x = 1\n[db]\nhost = h\n[DEFAULT]\ny = 2\n")

    load_ini(DefaultNamespace, path)

    assert known_paths(DefaultNamespace, str(path)) == {
        ("x",), ("y",), ("db", "host"),
    }


def test_ini_dotted_default_section_folds_to_the_root(make_ini):
    """``y`` in ``[DEFAULT.x]`` is root ``x.y``: one spelling, prefix folded."""
    path = make_ini("[DEFAULT.x]\ny = 2\n")

    load_ini(DefaultNamespace, path)

    assert known_paths(DefaultNamespace, str(path)) == {("x", "y")}
    assert get_value(DefaultNamespace, str(path), ("DEFAULT", "x", "y")) == "2"


def test_read_ini_events_root_defaults_to_the_file_top():
    """``root`` defaults to ``ROOT`` itself, not one of its alias spellings."""
    from albuswall.configue._reader import read_ini_events

    assert [ev.path for ev in read_ini_events(["v = 0\n"])] == [("v",)]
    assert [ev.path for ev in read_ini_events(["[a]\n", "v = 0\n"])] == [("a", "v")]


def test_ini_include_cycle_is_skipped_with_a_warning(make_ini, caplog):
    """``a`` includes ``b`` which includes ``a``: warn, drop the cycle, stop."""
    path = make_ini("[a]\n@include = b\nk = 1\n[b]\n@include = a\nm = 2\n")

    with caplog.at_level(logging.WARNING, logger="albuswall.configue._reader.transform.expand"):
        assert load_ini(DefaultNamespace, path) == 4

    assert known_paths(DefaultNamespace, str(path)) == {
        ("a", "k"), ("a", "m"), ("b", "k"), ("b", "m"),
    }
    assert "circular Include" in caplog.text


def test_ini_include_of_unknown_section_warns_and_adds_nothing(make_ini, caplog):
    path = make_ini("[a]\n@include = ghost\nk = 1\n")

    with caplog.at_level(logging.WARNING, logger="albuswall.configue._reader.transform.expand"):
        assert load_ini(DefaultNamespace, path) == 1

    assert known_paths(DefaultNamespace, str(path)) == {("a", "k")}
    assert "defines no content" in caplog.text


def test_read_ini_events_still_describes_the_reference():
    """The parse layer emits ``Include`` events; expanding belongs to the middle."""
    from albuswall.configue._reader import read_ini_events

    events = list(read_ini_events("[a]\n@include = base\nk = 1\n".splitlines(True)))

    assert any(isinstance(e, Include) for e in events)
    assert sum(isinstance(e, Raw) for e in events) == 1      # @include is not a leaf


# ===========================================================================
# Plugins: ``register_reader``
# ===========================================================================

def read_kv(source, *, root=ROOT):
    """A minimal reader: one ``key = value`` per line, via public ``iter_lines``."""
    for line in iter_lines(source):
        stripped = line.strip()
        if not stripped:
            continue
        key, _, value = stripped.partition("=")
        yield Raw(root + (key.strip(),), value.strip(), Origin("<kv>"))


def test_register_reader_by_format_name():
    register_reader("kv", read_kv)

    assert load(DefaultNamespace, ["a = 1", "b = 2"], format="kv", file="data.kv") == 2
    assert get_value(DefaultNamespace, "data.kv", ("a",)) == "1"
    assert get_item(DefaultNamespace, "data.kv", ("a",)).annotation is object


def test_register_reader_by_suffix(tmp_path):
    register_reader("kv2", read_kv, suffixes=(".kv2",))
    path = tmp_path / "app.kv2"
    path.write_text("x = 7\n", encoding="utf-8")

    assert load(DefaultNamespace, str(path)) == 1       # the suffix infers kv2
    assert get_value(DefaultNamespace, str(path), ("x",)) == "7"


def test_a_format_may_declare_its_own_default_annotation():
    """``annotation=`` is the format's own default: self-registered rows follow it."""
    def read_count(source, *, root=ROOT):
        for line in iter_lines(source):
            k, _, v = line.partition("=")
            yield Raw(root + (k.strip(),), v.strip(), Origin("<count>"))

    register_reader("count", read_count, annotation=int)

    assert load(DefaultNamespace, ["n = 7"], format="count", file="c") == 1
    assert get_item(DefaultNamespace, "c", ("n",)).annotation is int
    assert get_value(DefaultNamespace, "c", ("n",)) == 7


def test_a_flat_format_gathers_a_declared_leaf():
    """``flat=True`` (default): entries under a declared leaf get gathered."""
    def read_kv_flat(source, *, root=ROOT):
        yield Raw(root + ("db", "host"), "h", Origin("<kv>"))

    register_reader("kvflat", read_kv_flat)
    register_file(DefaultNamespace, "f1")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file="f1", annotation=dict, default=None),
    )

    assert load(DefaultNamespace, [], format="kvflat", file="f1", force_file=True) == 1
    assert get_value(DefaultNamespace, "f1", ("db",)) == {"host": "h"}


def test_a_tree_format_declares_flat_false_and_skips_the_gather():
    """``flat=False``: the format promises no entries under a leaf, so no gather."""
    def read_kv_tree(source, *, root=ROOT):
        yield Raw(root + ("db", "host"), "h", Origin("<tree>"))

    register_reader("kvtree", read_kv_tree, flat=False)
    register_file(DefaultNamespace, "f2")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file="f2", annotation=dict, default=None),
    )

    load(DefaultNamespace, [], format="kvtree", file="f2", force_file=True)

    assert get_value(DefaultNamespace, "f2", ("db",)) is None        # not gathered
    assert get_value(DefaultNamespace, "f2", ("db", "host")) == "h"  # row by row


def test_a_format_without_references_drops_include_events():
    """``references=False``: a format with no references, so ``Include`` is dropped."""
    def read_split_noref(source, *, root=ROOT):
        yield Include(("a",), (("t",),), Origin("<split>"))
        yield Raw(("a", "k"), "1", Origin("<split>"))
        yield Raw(("t", "x"), "2", Origin("<split>"))

    register_reader("splitnoref", read_split_noref, references=False)

    assert load(DefaultNamespace, [], format="splitnoref", file="s") == 2
    assert get_value(DefaultNamespace, "s", ("a", "x")) is MISSING   # not expanded
    assert get_value(DefaultNamespace, "s", ("t", "x")) == "2"


def test_re_registering_a_format_replaces_its_suffixes():
    """The suffix index is derived from the spec: re-registering replaces it."""
    from albuswall.configue.loader import SUFFIXES

    def read_noop(source, *, root=ROOT):
        yield Raw(root + ("k",), "v", Origin("<noop>"))

    register_reader("sfx", read_noop, suffixes=(".sfx",))
    assert SUFFIXES[".sfx"] == "sfx"

    register_reader("sfx", read_noop, suffixes=(".sfx2",))

    assert SUFFIXES[".sfx2"] == "sfx"
    assert ".sfx" not in SUFFIXES


def test_plugin_reader_output_is_flattened_and_marked_loaded():
    def read_tree(source, *, root=ROOT):
        yield Raw(root, {"a": {"b": 1}}, Origin("<tree>"))

    register_reader("tree", read_tree)

    assert load(DefaultNamespace, ["ignored"], format="tree", file="t") == 1
    assert get_value(DefaultNamespace, "t", ("a", "b")) == 1
    assert is_loaded(DefaultNamespace, "t", ("a", "b"))


def test_plugin_reader_may_emit_include():
    """The middle layer is format-agnostic: plugin readers may emit ``Include``."""

    def read_split(source, *, root=ROOT):
        yield Include(("a",), (("t",),), Origin("<split>"))
        yield Raw(("a", "k"), "1", Origin("<split>"))
        yield Raw(("t", "x"), "2", Origin("<split>"))

    register_reader("split", read_split)

    assert load(DefaultNamespace, [], format="split", file="s") == 3
    assert get_value(DefaultNamespace, "s", ("a", "k")) == "1"
    assert get_value(DefaultNamespace, "s", ("t", "x")) == "2"   # in place
    assert get_value(DefaultNamespace, "s", ("a", "x")) == "2"   # the expanded copy


def test_non_raw_events_are_ignored():
    def read_mixed(source, *, root=ROOT) -> Iterator[Any]:
        yield Raw(root + ("k",), 1, Origin("<m>"))
        yield object()                                   # non-Raw events are skipped

    register_reader("mixed", read_mixed)

    assert load(DefaultNamespace, [], format="mixed", file="m") == 1
    assert known_paths(DefaultNamespace, "m") == {("k",)}

# ===========================================================================
# base_dir: namespace, then module constant, then open as written
# ===========================================================================

def test_namespace_base_dir_resolves_relative_source(tmp_path, make_ini):
    """The namespace's own base_dir applies; the file key keeps its spelling."""
    make_ini("[db]\nhost = localhost\n", name="app.ini")
    namespace = new_namespace(base_dir=tmp_path)

    assert load_ini(namespace, "app.ini") == 1
    assert get_value(namespace, "app.ini", ("db", "host")) == "localhost"


def test_module_base_dir_is_the_fallback(tmp_path, make_ini):
    make_ini("[db]\nhost = fallback\n", name="app.ini")
    namespace = new_namespace()                      # no base_dir of its own
    set_base_dir(tmp_path)

    assert load_ini(namespace, "app.ini") == 1
    assert get_value(namespace, "app.ini", ("db", "host")) == "fallback"


def test_namespace_base_dir_wins_over_module_one(tmp_path):
    for name, host in (("own", "own"), ("other", "other")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "app.ini").write_text(f"[db]\nhost = {host}\n", encoding="utf-8")

    set_base_dir(tmp_path / "other")
    namespace = new_namespace(base_dir=tmp_path / "own")

    load_ini(namespace, "app.ini")

    assert get_value(namespace, "app.ini", ("db", "host")) == "own"


def test_absolute_source_ignores_base_dir(tmp_path, make_ini):
    path = make_ini("[s]\na = 1\n")
    namespace = new_namespace(base_dir=tmp_path / "never-created")

    assert load_ini(namespace, path) == 1
    assert get_value(namespace, str(path), ("s", "a")) == "1"


def test_no_base_dir_keeps_source_relative():
    """With no base_dir nothing is invented: the relative spelling goes to open."""
    namespace = new_namespace()

    assert resolve_source(namespace, "conf/app.ini") == Path("conf/app.ini")


def test_blank_base_dir_is_not_the_cwd():
    """On POSIX an empty string means ``.``: it must mean no base_dir, not cwd."""
    namespace = new_namespace(base_dir="")

    assert base_dir_of(namespace) is None
    assert resolve_source(namespace, "app.ini") == Path("app.ini")


def test_blank_source_is_not_joined(tmp_path):
    """A blank source is not joined to base_dir; that would open a directory."""
    namespace = new_namespace(base_dir=tmp_path)

    assert resolve_source(namespace, "") == ""


def test_blank_base_dir_falls_through_to_module_default(tmp_path, make_ini):
    make_ini("[s]\na = 1\n", name="app.ini")
    namespace = new_namespace(base_dir="   ")
    set_base_dir(tmp_path)

    assert base_dir_of(namespace) == tmp_path
    assert load_ini(namespace, "app.ini") == 1
    assert get_value(namespace, "app.ini", ("s", "a")) == "1"


def test_absolute_path_is_never_rebased(tmp_path, make_ini):
    """An absolute registration reads itself; only a relative one joins base_dir."""
    real = make_ini("[s]\na = real\n", name="app.ini")     # tmp_path/app.ini
    other = tmp_path / "other"
    other.mkdir()
    (other / "app.ini").write_text("[s]\na = other\n", encoding="utf-8")

    namespace = new_namespace(base_dir=other)

    absolute = register_file(namespace, str(real))
    assert absolute.absolute is True
    assert absolute.path == real.as_posix()                 # stays absolute

    load_ini(namespace, str(real), force_file=True)
    assert get_value(namespace, str(real), ("s", "a")) == "real"

    relative = register_file(namespace, "app.ini")          # a separate row
    assert relative.absolute is False

    load_ini(namespace, "app.ini", force_file=True)
    assert get_value(namespace, "app.ini", ("s", "a")) == "other"


def test_absolute_key_passes_through_resolver(tmp_path):
    namespace = new_namespace(base_dir=tmp_path / "unused")
    absolute = str(Path.cwd() / "conf" / "app.ini")

    assert resolve_source(namespace, absolute) == Path(absolute)


# ---------------------------------------------------------------------------
# resolve_path: three base sources, one resolution
# ---------------------------------------------------------------------------

def test_resolve_path_absolute_spelling_ignores_both_bases(tmp_path):
    """Source one: a hand-written absolute path is complete; no base joins it."""
    absolute = tmp_path / "conf" / "app.ini"

    assert resolve_path(str(absolute), new_namespace(base_dir=tmp_path / "ns"),
                        tmp_path / "default") == absolute


def test_resolve_path_namespace_base_beats_the_default(tmp_path):
    """Source two outranks source three: the namespace base beats the default."""
    namespace = new_namespace(base_dir=tmp_path / "ns")

    assert resolve_path("app.ini", namespace, tmp_path / "default") == (
        tmp_path / "ns" / "app.ini"
    )


def test_resolve_path_default_base_is_the_last_resort(tmp_path):
    """Source three: the global default applies only without a namespace base."""
    assert resolve_path("app.ini", new_namespace(), tmp_path / "default") == (
        tmp_path / "default" / "app.ini"
    )


def test_resolve_path_omitted_default_reads_the_module_constant(tmp_path):
    set_base_dir(tmp_path)
    namespace = new_namespace()

    assert resolve_path("app.ini", namespace) == tmp_path / "app.ini"
    assert resolve_path("app.ini") == tmp_path / "app.ini"


def test_resolve_path_explicit_none_means_no_default_base(tmp_path):
    """An explicit ``None`` means no default base, not the module constant."""
    set_base_dir(tmp_path)

    assert resolve_path("app.ini", new_namespace(), None) == Path("app.ini")


def test_resolve_path_without_any_base_stays_relative():
    assert resolve_path("conf/app.ini", new_namespace()) == Path("conf/app.ini")


def test_resolve_path_resolves_dots(tmp_path):
    """Resolved paths fold ``.`` / ``..``: key, read and write hit one file."""
    namespace = new_namespace(base_dir=tmp_path)

    assert resolve_path("./sub/../app.ini", namespace) == tmp_path / "app.ini"


def test_resolve_path_rejects_a_blank_spelling():
    with pytest.raises(ValueError, match="blank path"):
        resolve_path("   ", new_namespace())


def test_resolve_path_rejects_a_non_path_source():
    """A non-path source has no full path; that is ``resolve_source``'s call."""
    not_a_path: Any = ["a=1"]                    # the wrong shape, on purpose
    with pytest.raises(TypeError):
        resolve_path(not_a_path, new_namespace())


def test_relative_spelling_does_not_freeze_the_cwd_into_its_key(tmp_path, make_ini):
    """A relative key never bakes in import-time cwd; reads hit the base's file."""
    base = tmp_path / "base"
    base.mkdir()
    (base / "app.ini").write_text("[s]\na = from-base\n", encoding="utf-8")

    namespace = new_namespace(base_dir=base)
    row = register_file(namespace, "app.ini")

    assert row.absolute is False
    assert row.path == "app.ini"          # relative spelling, relative key, no cwd
    assert load_ini(namespace, "app.ini", force_file=True) == 1
    assert get_value(namespace, "app.ini", ("s", "a")) == "from-base"


def test_escaping_spelling_reads_what_the_key_names(tmp_path):
    """Key and read path share one base, so a ``..`` escape stays consistent."""
    base = tmp_path / "base"
    base.mkdir()
    (tmp_path / "outside.ini").write_text("[s]\na = outside\n", encoding="utf-8")

    namespace = new_namespace(base_dir=base)
    row = register_file(namespace, "../outside.ini")

    # relative key: an absolute path outside base is never the key
    assert row.path == "../outside.ini"
    assert row.absolute is False
    assert resolve_path(row.path, namespace) == tmp_path / "outside.ini"
    assert load_ini(namespace, row.path, force_file=True) == 1
    assert get_value(namespace, row.path, ("s", "a")) == "outside"


def test_missing_source_under_base_dir_raises_file_not_found(tmp_path):
    namespace = new_namespace(base_dir=tmp_path / "nowhere")

    with pytest.raises(FileNotFoundError):
        load_ini(namespace, "ghost.ini")


def test_set_base_dir_returns_path_and_clears(tmp_path):
    assert set_base_dir(None) is None
    assert set_base_dir("  \t") is None
    assert set_base_dir(tmp_path) == tmp_path


def test_unusable_base_dir_error_comes_from_path():
    """Neither base_dir usable: nothing is defaulted, ``Path()`` raises through."""
    with pytest.raises(TypeError):
        set_base_dir(object())


# ---------------------------------------------------------------------------
# set_file_path: a key pinned to an explicit location
# ---------------------------------------------------------------------------

def test_set_file_path_outranks_both_bases(tmp_path):
    """A pin is a location, not a base: no base is consulted, none is joined."""
    pinned = tmp_path / "elsewhere" / "config.ini"
    base = tmp_path / "base"

    assert set_file_path(MAIN_FILE, pinned) == pinned
    assert resolve_path(MAIN_FILE, new_namespace(base_dir=base)) == pinned
    assert resolve_path(MAIN_FILE, new_namespace(), tmp_path / "default") == pinned


def test_a_pin_is_keyed_by_the_normalized_spelling(tmp_path):
    """``./config.ini`` and ``config.ini`` are one key, so one pin answers both."""
    pinned = tmp_path / "pinned.ini"
    set_file_path(f"./{MAIN_FILE}", pinned)

    assert resolve_path(MAIN_FILE, new_namespace(base_dir=tmp_path)) == pinned
    assert file_path_of(MAIN_FILE) == pinned


def test_a_relative_pin_is_made_absolute_against_the_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "here.ini").write_text("[s]\n", encoding="utf-8")

    assert set_file_path(MAIN_FILE, "here.ini") == (tmp_path / "here.ini").resolve()


def test_a_blank_pin_is_rejected():
    with pytest.raises(ValueError, match="blank path"):
        set_file_path(MAIN_FILE, "   ")


def test_clear_file_path_puts_the_key_back_on_its_base(tmp_path):
    set_file_path(MAIN_FILE, tmp_path / "pinned.ini")

    clear_file_path(MAIN_FILE)

    assert file_path_of(MAIN_FILE) is None
    assert resolve_path(MAIN_FILE, new_namespace(base_dir=tmp_path)) == (
        tmp_path / MAIN_FILE)


def test_clearing_an_unpinned_key_is_a_no_op(tmp_path):
    clear_file_path(MAIN_FILE)

    assert resolve_path(MAIN_FILE, new_namespace(base_dir=tmp_path)) == (
        tmp_path / MAIN_FILE)


def test_the_pinned_file_is_the_one_read_and_written(tmp_path):
    """Read and write-back agree: both go through the resolver, so both hit the pin."""
    pinned = tmp_path / "pinned.ini"
    pinned.write_text("[s]\na = from-pin\n", encoding="utf-8")
    base = tmp_path / "base"
    base.mkdir()
    (base / MAIN_FILE).write_text("[s]\na = from-base\n", encoding="utf-8")

    namespace = new_namespace(base_dir=base)
    register_file(namespace, MAIN_FILE)
    set_file_path(MAIN_FILE, pinned)

    assert load_ini(namespace, MAIN_FILE, force_file=True) == 1
    assert get_value(namespace, MAIN_FILE, ("s", "a")) == "from-pin"


# ===========================================================================
# Write semantics: loader-written values are not dirty
# ===========================================================================

def test_load_leaves_rows_loaded_and_clean(make_ini):
    path = make_ini("[db]\nhost = localhost\n")

    load_ini(DefaultNamespace, path)

    assert is_loaded(DefaultNamespace, str(path), ("db", "host")) is True
    assert is_dirty(DefaultNamespace, str(path), ("db", "host")) is False


def test_reload_overrides_a_caller_write_and_cleans_it(make_ini):
    """The file is the truth: reload overwrites a caller write and clears dirty."""
    from albuswall.configue import set_value

    path = make_ini("[db]\nhost = localhost\n")
    load_ini(DefaultNamespace, path)
    set_value(DefaultNamespace, str(path), ("db", "host"), "edited")
    assert is_dirty(DefaultNamespace, str(path), ("db", "host")) is True

    reload_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "localhost"
    assert is_dirty(DefaultNamespace, str(path), ("db", "host")) is False


def test_loader_write_keeps_a_key_the_file_does_not_mention_out_of_it(make_ini):
    """Only keys the file really has are written; absent keys stay untouched."""
    from albuswall.configue import register_file, register_item, set_value

    path = make_ini("[db]\nhost = localhost\n")
    register_file(DefaultNamespace, str(path))
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "extra"), file=str(path), annotation=str, default="d"),
    )
    set_value(DefaultNamespace, str(path), ("db", "extra"), "memory-only")

    load_ini(DefaultNamespace, path, force_file=True)

    assert is_dirty(DefaultNamespace, str(path), ("db", "extra")) is True
