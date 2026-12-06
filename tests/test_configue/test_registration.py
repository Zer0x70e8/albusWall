# test_registration: one declaration installs a parse type, one verb takes it back.

"""Orientation.

- ``Format`` is the whole of one parse type in one object: the read half (reader,
  suffixes, capabilities) and the write half (writer, ``writer_flat``), because the
  two tables that hold them agree by nothing but the format's *name*.
- ``register_format`` writes both halves in one call; a declaration with no ``writer``
  is a readable-only format, which ``flush`` refuses.
- ``unregister_format`` withdraws both halves and rebuilds the suffix index, so a
  suffix it had taken from an earlier format is given back to that format.
- ``registered_formats`` reads the tables back: the suffix list is the *effective*
  binding, and ``writer=None`` is the format that only reads.
- the value vocabulary keeps its own verbs and its own scope. ``unregister_converter``
  restores the builtin it shadowed and ``unregister_factory`` drops the name; both
  act on one namespace, so a withdrawal cannot leak into another library.
"""

from __future__ import annotations

import pytest

from albuswall.configue import (
    ROOT,
    ConfigItem,
    ConversionError,
    DefaultNamespace,
    Format,
    FormatNotWritableError,
    Origin,
    Raw,
    convert,
    flush,
    get_value,
    iter_lines,
    load,
    new_namespace,
    register_converter,
    register_factory,
    register_file,
    register_format,
    register_item,
    register_reader,
    register_writer,
    registered_formats,
    reload,
    set_value,
    unregister_converter,
    unregister_factory,
    unregister_format,
)

# Full suite: only ``-m full`` selects these (see the root conftest.py).
pytestmark = pytest.mark.full


# ===========================================================================
# The format this file installs: one reader, one writer, no capability flags
# ===========================================================================

def read_kv(source, *, root=ROOT):
    """``key = value`` per line, text values — ``Format``'s permissive defaults."""
    for line in iter_lines(source):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, _, value = stripped.partition("=")
        yield Raw((*root, key.strip()), value.strip(), Origin("<kv>"))


def write_kv(entries, *, base=""):
    """Keep the base's lines, replace the paths this flush asks for."""
    rows: dict[str, str] = {}
    for line in base.splitlines():
        if line.strip() and not line.strip().startswith("#"):
            key, _, value = line.partition("=")
            rows[key.strip()] = value.strip()
    for entry in entries:
        rows[".".join(entry.path)] = str(entry.value)
    return "\n".join(f"{key} = {value}" for key, value in rows.items()) + "\n"


def kv_format(
        *,
        name="regkv",
        suffixes=(".regkv",),
        writer=write_kv,
        annotation=str,
        **kwargs,
) -> Format:
    """A ``Format`` of this file's reader; extra keywords reach the declaration."""
    return Format(
        name=name,
        reader=read_kv,
        suffixes=suffixes,
        annotation=annotation,
        writer=writer,
        **kwargs,
    )


def declare(path, *keys) -> str:
    """Register ``path`` explicitly and declare its keys as text; returns the key."""
    key = str(path)
    register_file(DefaultNamespace, key)
    for node in keys:
        register_item(
            DefaultNamespace, ConfigItem(path=(node,), file=key, annotation=str)
        )
    return key


# ===========================================================================
# Format: the declaration refuses what cannot be registered
# ===========================================================================

def test_a_blank_name_is_rejected():
    with pytest.raises(TypeError, match="non-blank"):
        Format(name="  ", reader=read_kv)


def test_a_non_callable_reader_is_rejected():
    with pytest.raises(TypeError, match="reader"):
        Format(name="kv", reader=5)                       # type: ignore[arg-type]


def test_a_non_callable_writer_is_rejected():
    with pytest.raises(TypeError, match="writer"):
        Format(name="kv", reader=read_kv, writer=5)       # type: ignore[arg-type]


def test_suffixes_must_be_a_tuple_of_str():
    with pytest.raises(TypeError, match="suffixes"):
        Format(name="kv", reader=read_kv, suffixes=(".kv", 1))  # type: ignore[arg-type]


def test_normalize_path_must_be_callable():
    with pytest.raises(TypeError, match="normalize_path"):
        Format(name="kv", reader=read_kv, normalize_path=None)  # type: ignore[arg-type]


# ===========================================================================
# register_format: both halves, one call
# ===========================================================================

def test_one_declaration_is_readable_and_writable(make_ini, restore_formats):
    register_format(kv_format())

    path = make_ini("a = 1\nb = 2\n", name="app.regkv")
    key = declare(path, "a", "b")

    assert load(DefaultNamespace, path) == 2              # selected by suffix alone
    assert get_value(DefaultNamespace, key, ("a",)) == "1"

    set_value(DefaultNamespace, key, ("a",), "9")

    assert flush(DefaultNamespace, key) == 1              # the writer came with it
    text = path.read_text(encoding="utf-8")
    assert "a = 9" in text
    assert "b = 2" in text                                # untouched line kept

    reload(DefaultNamespace, path)                        # and the reader reads it back
    assert get_value(DefaultNamespace, key, ("a",)) == "9"


def test_a_declaration_without_a_writer_stays_readable_only(
        make_ini, restore_formats):
    register_format(kv_format(writer=None))

    path = make_ini("a = 1\n", name="app.regkv")
    key = declare(path, "a")
    load(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("a",), "2")

    with pytest.raises(FormatNotWritableError):
        flush(DefaultNamespace, key)


def test_register_format_requires_a_declaration():
    with pytest.raises(TypeError, match="Format declaration"):
        register_format(("kv", read_kv))                  # type: ignore[arg-type]


def test_the_annotation_a_declaration_names_reaches_auto_registered_rows(
        make_ini, restore_formats):
    register_format(kv_format(annotation=int))
    path = make_ini("port = 8080\n", name="app.regkv")

    assert load(DefaultNamespace, path, auto_register=True) == 1
    assert get_value(DefaultNamespace, str(path), ("port",)) == 8080


def test_re_registering_a_name_replaces_its_suffixes(make_ini, restore_formats):
    """The spec is the declaration: the index is rebuilt from the row that is there."""
    register_format(kv_format(suffixes=(".regkv",)))
    register_format(kv_format(suffixes=(".regkv2",)))
    path = make_ini("a = 1\n", name="app.regkv2")

    assert load(DefaultNamespace, path, auto_register=True) == 1
    assert registered_formats()["regkv"].suffixes == (".regkv2",)


# ===========================================================================
# unregister_format: both halves, one verb
# ===========================================================================

def test_withdrawing_a_format_takes_its_writer_with_it(
        make_ini, restore_formats):
    register_format(kv_format())
    assert unregister_format("regkv") is True

    register_reader("regkv", read_kv, suffixes=(".regkv",))   # the read half only
    path = make_ini("a = 1\n", name="app.regkv")
    key = declare(path, "a")
    load(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("a",), "2")

    with pytest.raises(FormatNotWritableError):            # its writer is gone
        flush(DefaultNamespace, key)


def test_a_withdrawn_suffix_goes_back_to_the_format_that_had_it_first(
        restore_formats):
    register_format(kv_format(name="regraw"))
    register_format(kv_format(name="regkv"))

    assert registered_formats()["regkv"].suffixes == (".regkv",)

    assert unregister_format("regkv") is True

    assert registered_formats()["regraw"].suffixes == (".regkv",)


def test_withdrawing_an_unknown_name_is_a_no_op():
    assert unregister_format("never-installed") is False


def test_a_blank_name_cannot_be_withdrawn():
    with pytest.raises(TypeError, match="non-blank"):
        unregister_format("")


# ===========================================================================
# registered_formats: the tables read back
# ===========================================================================

def test_the_builtin_formats_are_reported_with_their_writers():
    formats = registered_formats()

    assert {"ini", "json"} <= set(formats)
    assert ".ini" in formats["ini"].suffixes
    assert formats["ini"].writer is not None              # both are writable
    assert formats["json"].writer_flat is False           # JSON holds a container whole


def test_a_stolen_suffix_is_reported_where_it_now_points(restore_formats):
    register_format(kv_format(name="regraw"))
    register_format(kv_format(name="regkv"))

    assert registered_formats()["regkv"].suffixes == (".regkv",)
    assert registered_formats()["regraw"].suffixes == ()   # it lost the binding


def test_a_writer_alone_is_not_a_parse_type(restore_formats):
    register_writer("writer-only", write_kv)

    assert "writer-only" not in registered_formats()       # nothing reads it


def test_the_report_is_a_snapshot_that_cannot_widen_the_registry(
        restore_formats):
    formats = registered_formats()
    formats["invented"] = kv_format(name="invented")

    assert "invented" not in registered_formats()


# ===========================================================================
# The value vocabulary: its own verbs, its own (per-namespace) scope
# ===========================================================================

def test_unregistering_a_converter_restores_the_builtin(ns):
    register_converter(ns, int, lambda value: 42)
    assert convert(ns, "5", int) == 42

    assert unregister_converter(ns, int) is True

    assert convert(ns, "5", int) == 5                     # the template is back
    assert convert(ns, "5", "int") == 5                   # and so is its name


def test_unregistering_a_converter_name_removes_the_row(ns):
    register_converter(ns, "uuid-like", str.upper)

    assert unregister_converter(ns, "uuid-like") is True
    with pytest.raises(ConversionError):
        convert(ns, "x", "uuid-like")


def test_unregistering_an_untouched_builtin_changes_nothing(ns):
    assert unregister_converter(ns, float) is False       # already the builtin
    assert convert(ns, "1.5", float) == 1.5
    assert unregister_converter(ns, "never-registered") is False


def test_unregistering_a_converter_requires_a_namespace():
    with pytest.raises(TypeError, match="Namespace"):
        unregister_converter("not-a-namespace", int)      # type: ignore[arg-type]


def test_unregistering_a_factory_lets_the_builtin_spelling_win_again(ns):
    register_factory(ns, "int", lambda value: "factory-wins")
    assert convert(ns, "5", "int") == "factory-wins"

    assert unregister_factory(ns, "int") is True

    assert convert(ns, "5", "int") == 5                   # the builtin spelling
    assert convert(ns, "5", int) == 5


def test_unregistering_a_factory_that_never_existed_reports_false(ns):
    assert unregister_factory(ns, "nope") is False


def test_unregister_factory_validates_its_name(ns):
    with pytest.raises(TypeError, match="non-blank"):
        unregister_factory(ns, "  ")


def test_a_withdrawal_is_namespace_scoped():
    a, b = new_namespace(), new_namespace()
    register_converter(a, "shout", str.upper)
    register_converter(b, "shout", str.lower)

    assert unregister_converter(a, "shout") is True

    with pytest.raises(ConversionError):
        convert(a, "hi", "shout")
    assert convert(b, "HI", "shout") == "hi"              # ``b`` kept its own row


# ===========================================================================
# Facade: one name per verb, no aliases
# ===========================================================================

def test_public_names_resolve_through_the_facade():
    import albuswall.configue as configue

    assert configue.Format is Format
    assert configue.register_format is register_format
    assert configue.unregister_format is unregister_format
    assert configue.registered_formats is registered_formats
    assert configue.unregister_converter is unregister_converter
    assert configue.unregister_factory is unregister_factory
    assert configue.registration.Format is Format
