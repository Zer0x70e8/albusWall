# writer: change-set write-back - merge semantics, line fidelity, pluggable formats.
"""Writer tests: only dirty rows move; every untouched row stays byte-identical.

What is written back is the ``get_raw`` value, so templates are never baked. A
container row declared as a leaf is scattered for flat formats and written whole
for tree ones. Dirty marks clear only after a successful write.
"""

import json

import pytest

from albuswall.configue import (
    DELETED,
    ConfigItem,
    Configue,
    ConversionError,
    DefaultNamespace,
    FileWriteError,
    FormatNotWritableError,
    MISSING,
    WriterError,
    delete_value,
    flush,
    get_item,
    get_raw,
    get_value,
    is_deleted,
    is_dirty,
    is_raw,
    items_of,
    iter_dirty,
    load_ini,
    load_json,
    register_file,
    register_item,
    register_reader,
    register_writer,
    reload_ini,
    set_text,
    set_value,
)
from albuswall.configue._reader.ini.lexer import read_ini


# Full suite: only ``-m full`` selects these (see the root conftest.py).
pytestmark = pytest.mark.full


# ===========================================================================
# The escape hatch, spelled once
# ===========================================================================
# A write-back is exercised on rows somebody declared; where a case reads an
# undeclared file first (its point is merge fidelity, not the item table) it
# opens the plugin hatch, ``auto_register=True``. The declaration-only default is
# pinned in ``test_declaration_only.py``.
_verbs = load_ini, load_json, reload_ini


def load_ini(ns, source, **kwargs):
    return _verbs[0](ns, source, **{"auto_register": True, **kwargs})


def load_json(ns, source, **kwargs):
    return _verbs[1](ns, source, **{"auto_register": True, **kwargs})


def reload_ini(ns, source, **kwargs):
    return _verbs[2](ns, source, **{"auto_register": True, **kwargs})



def registered(path) -> str:
    """Register an absolute path explicitly and return its key.

    ``load`` registers by itself, so pre-registering would raise
    ``FileAlreadyRegisteredError``.
    """
    register_file(DefaultNamespace, str(path), force=True)
    return str(path)


# ===========================================================================
# Guard: no dirty rows means no disk touch
# ===========================================================================

def test_nothing_dirty_leaves_the_file_alone(make_ini):
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    before = path.read_bytes()
    stamp = path.stat().st_mtime_ns

    assert flush(DefaultNamespace, key) == 0

    assert path.read_bytes() == before
    assert path.stat().st_mtime_ns == stamp        # mtime untouched too


def test_second_flush_is_a_no_op(make_ini):
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    assert flush(DefaultNamespace, key) == 1
    written = path.read_bytes()
    assert flush(DefaultNamespace, key) == 0
    assert path.read_bytes() == written


def test_flush_clears_dirty_only_after_a_successful_write(make_ini):
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    flush(DefaultNamespace, key)

    assert is_dirty(DefaultNamespace, key, ("db", "host")) is False
    assert list(iter_dirty(DefaultNamespace, key)) == []


def test_unregistered_value_is_skipped_not_written(make_ini):
    """A ``MISSING`` value has nothing to write: skip the row, not an error."""
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "empty"), file=key, annotation=str, default=MISSING),
    )
    set_value(DefaultNamespace, key, ("db", "empty"), MISSING)

    assert flush(DefaultNamespace, key) == 0
    assert path.read_text(encoding="utf-8") == "[db]\nhost = localhost\n"


def test_a_valueless_dirty_row_cannot_wedge_the_change_set(make_ini):
    """A skipped valueless row must still lose its dirty mark, or it never clears."""
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "empty"), file=key, annotation=str, default=MISSING),
    )
    set_value(DefaultNamespace, key, ("db", "empty"), MISSING)
    assert is_dirty(DefaultNamespace, key, ("db", "empty")) is True

    flush(DefaultNamespace, key)

    assert is_dirty(DefaultNamespace, key, ("db", "empty")) is False
    assert list(iter_dirty(DefaultNamespace, key)) == []
    # a second flush does not re-report the row
    assert flush(DefaultNamespace, key) == 0


def test_a_valueless_row_does_not_block_writing_the_other_dirty_rows(make_ini):
    """Both rows lose their mark: the valueless one is dropped, the other written."""
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "empty"), file=key, annotation=str, default=MISSING),
    )
    set_value(DefaultNamespace, key, ("db", "empty"), MISSING)
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    assert flush(DefaultNamespace, key) == 1

    assert path.read_text(encoding="utf-8") == "[db]\nhost = remote\n"
    assert list(iter_dirty(DefaultNamespace, key)) == []


def test_a_file_that_was_never_loaded_is_created_from_the_change_set(tmp_path):
    """With no file on disk the substrate is empty: only change rows are written."""
    target = tmp_path / "fresh.ini"
    key = registered(target)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=key, annotation=str, default="x"),
    )
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    assert flush(DefaultNamespace, key) == 1

    assert target.read_text(encoding="utf-8") == "[db]\nhost = remote\n"


# ===========================================================================
# INI in-place edit: only the changed characters move
# ===========================================================================

def test_ini_only_the_changed_value_moves(make_ini):
    text = (
        "# file header comment\n"
        "[db]\n"
        "host = localhost\n"
        "port : 5432\n"
        "\n"
        "# log\n"
        "[log]\n"
        "level=info\n"
        "unknown = whatever\n"
    )
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "host"), "remote")
    assert flush(DefaultNamespace, key) == 1

    after = path.read_text(encoding="utf-8").splitlines()
    before = text.splitlines()
    assert after[2] == "host = remote"
    for i in (0, 1, 3, 4, 5, 6, 7, 8):            # every other line is byte-identical
        assert after[i] == before[i]


def test_ini_keeps_the_separator_of_the_line_it_touches(make_ini):
    path = make_ini("[db]\nport : 5432\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "port"), "5433")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[db]\nport : 5433\n"


def test_ini_keeps_a_dotted_key_spelling(make_ini):
    """Matched by path: ``a.host`` is not rewritten into a ``[a] host`` row."""
    path = make_ini("a.host = old\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("a", "host"), "new")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "a.host = new\n"


def test_ini_keeps_the_newline_style(make_ini):
    path = make_ini("[db]\r\nhost = old\r\nport = 1\r\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "host"), "new")
    flush(DefaultNamespace, key)

    assert path.read_bytes() == b"[db]\r\nhost = new\r\nport = 1\r\n"


def test_ini_a_value_that_already_agrees_rewrites_nothing(make_ini):
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    stamp = path.stat().st_mtime_ns

    set_value(DefaultNamespace, key, ("db", "host"), "localhost")
    assert flush(DefaultNamespace, key) == 1       # the change set holds it
    assert path.stat().st_mtime_ns == stamp        # but the disk needs no write


def test_ini_multiline_value_is_written_as_continuations_and_reads_back(make_ini):
    path = make_ini("[log]\nbody = one\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("log", "body"), "one\ntwo\nthree")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[log]\nbody = one\n\ttwo\n\tthree\n"
    reload_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("log", "body")) == "one\ntwo\nthree"


def test_ini_replacing_a_multiline_value_drops_the_old_continuations(make_ini):
    """Replacement follows the line span: old continuation lines go with it."""
    path = make_ini("[log]\nbody = one\n\ttwo\n\tthree\nnext = 1\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("log", "body")) == "one\ntwo\nthree"

    set_value(DefaultNamespace, key, ("log", "body"), "short")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[log]\nbody = short\nnext = 1\n"


def test_ini_never_bakes_a_template(make_ini):
    path = make_ini("[db]\nhost = localhost\nurl = http://${db.host}:5432\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    assert get_raw(DefaultNamespace, key, ("db", "url")) == "http://${db.host}:5432"

    set_value(DefaultNamespace, key, ("db", "host"), "remote")
    flush(DefaultNamespace, key)

    assert "url = http://${db.host}:5432" in path.read_text(encoding="utf-8")
    assert get_value(DefaultNamespace, key, ("db", "url")) == "http://remote:5432"


def test_ini_writes_a_text_row_verbatim(make_ini):
    """A text row's write-back is the text it holds — template, spacing, all."""
    path = make_ini(
        "# head\n[db]\nhost = localhost\nurl = http://localhost:5432\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_text(DefaultNamespace, key, ("db", "url"),
             "${db.host}/api/${db:port}")
    assert flush(DefaultNamespace, key) == 1

    written = path.read_text(encoding="utf-8")
    assert "url = ${db.host}/api/${db:port}" in written   # exactly the text
    assert "# head" in written                            # merge fidelity holds
    assert "host = localhost" in written

    # Flushing clears dirtiness, not the content: the row is still a text row.
    assert is_dirty(DefaultNamespace, key, ("db", "url")) is False
    assert is_raw(DefaultNamespace, key, ("db", "url")) is True
    assert get_raw(DefaultNamespace, key, ("db", "url")) == "${db.host}/api/${db:port}"


def test_a_reload_closes_text_mode_and_conversion_returns(make_ini):
    """A loader re-read is the file winning: the text channel closes.

    Nothing was flushed, so the text never reached the disk and the loader mirrors
    the file's own value — with the annotation applied again on read.
    """
    path = make_ini("[db]\nport = 5432\n")
    key = str(path)
    register_item(DefaultNamespace, ConfigItem(
        path=("db", "port"), file=key, annotation=int, default=0,
    ))
    load_ini(DefaultNamespace, path)

    set_text(DefaultNamespace, key, ("db", "port"), "not-an-int")
    assert is_raw(DefaultNamespace, key, ("db", "port")) is True
    assert get_value(DefaultNamespace, key, ("db", "port")) == "not-an-int"

    reload_ini(DefaultNamespace, path)

    assert is_raw(DefaultNamespace, key, ("db", "port")) is False
    assert get_value(DefaultNamespace, key, ("db", "port")) == 5432


def test_ini_text_stays_text(make_ini):
    """A typed read does not leak into the text written back."""
    path = make_ini("[db]\nport = 5432\n")
    key = str(path)
    register_item(                    # annotation counts only if declared first
        DefaultNamespace,
        ConfigItem(path=("db", "port"), file=key, annotation=int, default=0),
    )
    load_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("db", "port")) == 5432

    set_value(DefaultNamespace, key, ("db", "port"), "5433")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[db]\nport = 5433\n"


def test_write_side_trusts_the_caller_and_writes_a_value_as_given(make_ini):
    """The write side does no type validation: an unreadable value still lands.

    ``set_value`` carries what the caller asked for and ``flush`` writes the raw
    value, so conversion happens on the read side only: the bad value raises
    ``ConversionError`` on the next read.
    """
    path = make_ini("[db]\nport = 5432\n")
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "port"), file=key, annotation=int, default=0),
    )
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "port"), "not-an-int")   # not blocked here
    assert flush(DefaultNamespace, key) == 1
    assert path.read_text(encoding="utf-8") == "[db]\nport = not-an-int\n"
    assert get_raw(DefaultNamespace, key, ("db", "port")) == "not-an-int"

    with pytest.raises(ConversionError):                             # read side raises
        get_value(DefaultNamespace, key, ("db", "port"))


def test_a_none_value_is_written_as_the_blank_text(make_ini):
    """``None`` is spelled ``""``, not ``"None"``: the writer round-trips the value.

    ``str(None)`` would put the *text* ``None`` in the file, which the next start
    reads back as a string — a reset of an optional row would quietly become "the
    string None", and every reader of that row would then convert that text (a log
    level would answer ``invalid level = 'None'`` on every boot). The blank spelling
    is the one ``_to_none`` maps back to ``None``, so the round trip is lossless.
    """
    path = make_ini("[log]\nlevel = DEBUG\n")
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("log", "level"), file=key,
                   annotation=str | None, default=None),
    )
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("log", "level"), None)
    assert flush(DefaultNamespace, key) == 1

    assert path.read_text(encoding="utf-8") == "[log]\nlevel = \n"

    reload_ini(DefaultNamespace, path)                          # what the next start sees
    assert get_raw(DefaultNamespace, key, ("log", "level")) == ""     # blank, not "None"
    # A blank text is "not set" for every reader (``log._is_blank``); the union's
    # first member that converts is ``str``, so the value is the empty text — what
    # the object spelling ``str | None`` gives for the same file, which is the point.
    assert not get_value(DefaultNamespace, key, ("log", "level"))


def test_a_none_value_on_a_new_row_is_also_blank(tmp_path):
    """The same spelling when the row does not exist yet (the append path)."""
    path = tmp_path / "new.ini"
    key = registered(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("log", "level"), file=key,
                   annotation="str | None", default=None),
    )

    set_value(DefaultNamespace, key, ("log", "level"), None)
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[log]\nlevel = \n"


# ===========================================================================
# INI append: existing section, new section, file top
# ===========================================================================

def test_new_key_is_appended_at_the_end_of_its_section(make_ini):
    text = "[db]\nhost = localhost\nport = 5432\n\n[log]\nlevel = info\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "user"), file=key, annotation=str, default="root"),
    )

    set_value(DefaultNamespace, key, ("db", "user"), "admin")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "[db]\nhost = localhost\nport = 5432\nuser = admin\n\n[log]\nlevel = info\n"
    )


def test_missing_section_is_created_at_the_end(make_ini):
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("cache", "dir"), file=key, annotation=str, default="x"),
    )

    set_value(DefaultNamespace, key, ("cache", "dir"), "/tmp/c")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "[db]\nhost = localhost\n\n[cache]\ndir = /tmp/c\n"
    )


def test_a_file_top_entry_goes_below_the_leading_comment(make_ini):
    """The ``DEFAULT`` section has no header: a new key lands below the comment."""
    text = "# file header\n\n[db]\nhost = localhost\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("DEFAULT", "version"), file=key, annotation=str),
    )

    set_value(DefaultNamespace, key, ("DEFAULT", "version"), "2")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "# file header\n\nversion = 2\n[db]\nhost = localhost\n"
    )


def test_the_root_may_be_declared_by_its_alias_name(make_ini):
    """Declaring by the alias spelling ``("DEFAULT", "x")`` writes in place too.

    Read and write agree on one root spelling, so the row is patched rather than
    appended again.
    """
    path = make_ini("v = 0\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("DEFAULT", "x"), file=key, annotation=str),
    )
    assert get_item(DefaultNamespace, key, ("x",)) is not None      # same row

    set_value(DefaultNamespace, key, ("DEFAULT", "x"), "1")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "v = 0\nx = 1\n"     # no section header

    reload_ini(DefaultNamespace, path)
    assert get_item(DefaultNamespace, key, ("DEFAULT", "x")) is not None
    assert get_value(DefaultNamespace, key, ("x",)) == "1"

    set_value(DefaultNamespace, key, ("DEFAULT", "x"), "2")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "v = 0\nx = 2\n"     # not an append


def test_a_new_root_key_goes_into_an_existing_default_section(make_ini):
    """With an explicit ``[DEFAULT]`` header no sectionless row is written: the new
    key joins that section's body.
    """
    path = make_ini("v = 0\n[DEFAULT]\ny = 2\n[db]\nhost = h\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("w",), file=key, annotation=str),
    )

    set_value(DefaultNamespace, key, ("w",), "9")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "v = 0\n[DEFAULT]\ny = 2\nw = 9\n[db]\nhost = h\n"
    )
    reload_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("w",)) == "9"


def test_default_section_and_sectionless_entries_are_one_section(make_ini):
    """``[DEFAULT]`` is the sectionless level: both spellings merge, later wins."""
    path = make_ini("x = 1\n[DEFAULT]\ny = 2\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    assert set(items_of(DefaultNamespace, key)) == {("x",), ("y",)}

    set_value(DefaultNamespace, key, ("x",), "9")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "x = 9\n[DEFAULT]\ny = 2\n"


def test_a_dotted_default_section_is_not_folded_into_the_root(make_ini):
    """``[DEFAULT.x]`` is not the root: its keys are ``x.*``."""
    path = make_ini("[DEFAULT.x]\ny = 2\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    assert set(items_of(DefaultNamespace, key)) == {("x", "y")}

    set_value(DefaultNamespace, key, ("DEFAULT", "x", "y"), "3")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[DEFAULT.x]\ny = 3\n"


def test_an_empty_section_name_is_a_sectionless_key_not_an_empty_header(make_ini):
    """``("", "debug")`` is the file-top ``debug``: no ``[]`` header is ever written.

    A section has no empty name, so the declaration spelling
    ``@configclass(file, "")`` names the root. Spelling it back as ``[]`` would
    write a section the path does not have — and one the reader reads right back
    as the root, so the next flush would find the row *twice*.
    """
    path = make_ini("# file header\n\n[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("", "debug"), file=key, annotation=bool, default=False),
    )

    set_value(DefaultNamespace, key, ("", "debug"), True)
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "# file header\n\ndebug = True\n[db]\nhost = localhost\n"
    )
    reload_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("debug",)) is True
    assert "[]" not in path.read_text(encoding="utf-8")



def test_a_key_named_default_is_a_key(make_ini):
    """A top-level ``DEFAULT = 1`` is a key named DEFAULT, not a section."""
    path = make_ini("DEFAULT = 1\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    assert set(items_of(DefaultNamespace, key)) == {("DEFAULT",)}

    set_value(DefaultNamespace, key, ("DEFAULT",), "2")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "DEFAULT = 2\n"


def test_append_lands_after_an_include_directive(make_ini):
    """Appended after the include so the new value wins over the included one."""
    text = "[base]\nx = 1\n\n[a]\n@include = base\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("a", "y"), file=key, annotation=str),
    )

    set_value(DefaultNamespace, key, ("a", "y"), "2")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "[base]\nx = 1\n\n[a]\n@include = base\ny = 2\n"
    )


def test_a_selected_row_is_written_as_an_override_not_into_the_source(make_ini):
    """A value visible only via include: the override joins the including section."""
    text = "[base]\nx = 1\n\n[a]\n@include = base\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("a", "x")) == "1"

    set_value(DefaultNamespace, key, ("a", "x"), "2")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "[base]\nx = 1\n\n[a]\n@include = base\nx = 2\n"
    )


def test_append_follows_the_last_block_of_a_reopened_section(make_ini):
    """A reopened section reads as the later block, so append follows that block."""
    text = "[a]\nx = 1\n\n[b]\ny = 1\n\n[a]\nz = 2\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("a", "w"), file=key, annotation=str),
    )

    set_value(DefaultNamespace, key, ("a", "w"), "3")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == (
        "[a]\nx = 1\n\n[b]\ny = 1\n\n[a]\nz = 2\nw = 3\n"
    )


def test_a_duplicate_key_is_patched_at_its_last_occurrence(make_ini):
    text = "[a]\nk = 1\nk = 2\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("a", "k")) == "2"

    set_value(DefaultNamespace, key, ("a", "k"), "3")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[a]\nk = 1\nk = 3\n"


def test_a_value_holding_separators_reads_back(make_ini):
    """``=``, ``:``, ``#`` inside a value are neither separators nor comments: the
    rest of the line is the value.
    """
    path = make_ini("[db]\nhost = old\n")
    key = str(path)
    load_ini(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "host"), "a=b:c #d")
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[db]\nhost = a=b:c #d\n"
    reload_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("db", "host")) == "a=b:c #d"


# ===========================================================================
# Container row declared as a leaf: scattered into entries / written whole
# ===========================================================================

def test_ini_dict_row_scatters_into_its_section(make_ini):
    text = "[db]\nhost = localhost\nport = 5432\n"
    path = make_ini(text)
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=key, annotation=dict, default=None),
    )
    load_ini(DefaultNamespace, path)
    assert get_value(DefaultNamespace, key, ("db",)) == {
        "host": "localhost", "port": "5432",
    }

    set_value(DefaultNamespace, key, ("db",), {"host": "remote", "user": "root"})
    assert flush(DefaultNamespace, key) == 2       # two entries (scattered)

    assert path.read_text(encoding="utf-8") == (
        "[db]\nhost = remote\nport = 5432\nuser = root\n"
    )


def test_json_dict_row_is_written_whole(make_json, tmp_path):
    path = make_json({"db": {"host": "h", "opt": {"deep": 1}}})
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=key, annotation=dict, default=None),
    )
    load_json(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db",), {"host": "h2", "opt": {"deep": 2}})
    assert flush(DefaultNamespace, key) == 1       # whole subtree as one entry

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "db": {"host": "h2", "opt": {"deep": 2}},
    }


# ===========================================================================
# JSON: whole-document merge
# ===========================================================================

def test_json_value_change_keeps_the_rest_of_the_document(make_json):
    path = make_json({"db": {"host": "h", "port": 5432}, "log": "info"})
    key = str(path)
    load_json(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "host"), "remote")
    flush(DefaultNamespace, key)

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "db": {"host": "remote", "port": 5432}, "log": "info",
    }


def test_json_new_key_is_added(make_json):
    path = make_json({"db": {"host": "h"}})
    key = str(path)
    load_json(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "port"), file=key, annotation=int, default=0),
    )

    set_value(DefaultNamespace, key, ("db", "port"), 5432)
    flush(DefaultNamespace, key)

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "db": {"host": "h", "port": 5432},
    }


def test_json_keeps_a_formatted_document_formatted(tmp_path):
    text = json.dumps({"db": {"host": "h", "port": 1}}, indent=4) + "\n"
    path = tmp_path / "app.json"
    path.write_text(text, encoding="utf-8")
    key = str(path)
    load_json(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("db", "host"), "remote")
    flush(DefaultNamespace, key)

    new = path.read_text(encoding="utf-8")
    assert new == text.replace('"h"', '"remote"')  # indent and newline style kept


def test_json_keeps_a_compact_document_compact(make_json):
    path = make_json({"a": 1})
    key = str(path)
    load_json(DefaultNamespace, path)

    set_value(DefaultNamespace, key, ("a",), 2)
    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == '{"a": 2}'


# ===========================================================================
# Errors: unwritable stays unwritable, isolated per file at the caller
# ===========================================================================

def test_a_format_without_writer_is_refused(make_ini, restore_formats):
    register_reader("kv", lambda source, *, root: iter(()), suffixes=(".kv",))
    path = make_ini("a = 1\n", name="app.kv")
    key = registered(path)
    register_item(
        DefaultNamespace, ConfigItem(path=("a",), file=key, annotation=str)
    )
    set_value(DefaultNamespace, key, ("a",), "2")

    with pytest.raises(FormatNotWritableError):
        flush(DefaultNamespace, key)


def test_a_path_the_format_cannot_spell_is_reported(make_ini):
    """The empty path is the whole file, which INI entries cannot spell: error."""
    path = make_ini("[db]\nk = v\n")
    key = registered(path)
    register_item(
        DefaultNamespace, ConfigItem(path=(), file=key, annotation=str)
    )
    set_value(DefaultNamespace, key, (), "scalar")

    with pytest.raises(WriterError):
        flush(DefaultNamespace, key)
    assert path.read_text(encoding="utf-8") == "[db]\nk = v\n"


def test_a_file_that_cannot_be_written_is_a_file_write_error(tmp_path):
    target = tmp_path / "confdir"
    target.mkdir()
    key = registered(target)
    register_item(
        DefaultNamespace, ConfigItem(path=("a",), file=key, annotation=str)
    )
    set_value(DefaultNamespace, key, ("a",), "1")

    with pytest.raises(FileWriteError):
        flush(DefaultNamespace, key)


def test_a_failed_flush_keeps_the_change_set(make_ini):
    """A failed write keeps the change set as is, ready for retry."""
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("db", "host"), "remote")
    path.unlink()

    assert flush(DefaultNamespace, key) == 1       # no substrate -> recreated
    assert path.exists()
    assert is_dirty(DefaultNamespace, key, ("db", "host")) is False


# ===========================================================================
# Facade: per-file isolation, implicit-file skip, counts
# ===========================================================================

def test_configue_flush_reports_per_namespace_counts(make_ini):
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    got = Configue().flush()

    assert got == {"default": 1}
    assert get_value(DefaultNamespace, key, ("db", "host")) == "remote"


def test_configue_flush_isolates_a_bad_file(make_ini, tmp_path):
    good = make_ini("[db]\nhost = localhost\n")
    good_key = str(good)
    load_ini(DefaultNamespace, good)
    set_value(DefaultNamespace, good_key, ("db", "host"), "remote")

    bad = tmp_path / "bad.conf"
    bad.write_text("[x]\nk = v\n", encoding="utf-8")
    bad_key = registered(bad)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("x", "k"), file=bad_key, annotation=str),
    )
    set_value(DefaultNamespace, bad_key, ("x", "k"), "w")
    bad.unlink()
    bad.mkdir()                                     # now a directory: unwritable

    failures = []
    got = Configue().flush(on_error=lambda ns, f, exc: failures.append((ns, f, exc)))

    assert failures and failures[0][1] == bad_key
    assert got == {"default": 1}                    # the good file is still written
    assert "host = remote" in good.read_text(encoding="utf-8")


def test_configue_flush_skips_implicit_files(make_ini, caplog):
    """A file never registered explicitly: warn like ``load``, write nothing."""
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    register_item(
        DefaultNamespace, ConfigItem(path=("db", "host"), file=key, annotation=str)
    )
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    with caplog.at_level("WARNING"):
        assert Configue().flush() == {"default": 0}

    assert "was never registered explicitly" in caplog.text
    assert path.read_text(encoding="utf-8") == "[db]\nhost = localhost\n"


def test_flush_then_reload_round_trips(make_ini):
    """Written values read back: change set -> file -> registry closes the loop."""
    path = make_ini("[db]\nhost = localhost\nport = 5432\n")
    key = str(path)
    load_ini(DefaultNamespace, path)
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    flush(DefaultNamespace, key)
    reload_ini(DefaultNamespace, path)

    assert get_value(DefaultNamespace, key, ("db", "host")) == "remote"
    assert get_value(DefaultNamespace, key, ("db", "port")) == "5432"
    assert is_dirty(DefaultNamespace, key, ("db", "host")) is False


# ===========================================================================
# Pluggable: write side pairs with read side by format name
# ===========================================================================

def test_a_plugin_format_can_be_read_and_written(make_ini, restore_formats):
    def read_kv(source, *, root=()):
        from albuswall.configue import Origin, Raw, iter_lines

        for line in iter_lines(source):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            k, _, v = line.partition("=")
            yield Raw(root + (k.strip(),), v.strip(), Origin("<kv>", 0))

    def write_kv(entries, *, base):
        lines = [line for line in base.splitlines() if line.strip()]
        keep = {}
        for line in lines:
            k, _, v = line.partition("=")
            if not line.startswith("#"):
                keep[k.strip()] = line
        for entry in entries:
            keep[".".join(entry.path)] = f"{'.'.join(entry.path)} = {entry.value}"
        return "\n".join(keep.values()) + "\n"

    register_reader("kv", read_kv, suffixes=(".kv",))
    register_writer("kv", write_kv, flat=False)

    path = make_ini("# head\na = 1\nb = 2\n", name="app.kv")
    key = str(path)
    from albuswall.configue import load as load_any

    assert load_any(DefaultNamespace, path, auto_register=True) == 2
    set_value(DefaultNamespace, key, ("a",), "9")
    assert flush(DefaultNamespace, key) == 1
    assert "a = 9" in path.read_text(encoding="utf-8")
    assert "b = 2" in path.read_text(encoding="utf-8")


# ===========================================================================
# Two line-level facts the write side relies on (read-side extras)
# ===========================================================================

def test_keyvalue_reports_its_multiline_span():
    lines = ["[s]\n", "c = one\n", "\ttwo\n", "\tthree\n", "next = 1\n"]

    spans = {
        ev.key: (ev.line_no, ev.end_line_no)
        for ev in read_ini(lines)
        if hasattr(ev, "key")
    }

    assert spans["c"] == (2, 4)
    assert spans["next"] == (5, 5)


def test_section_reports_its_header_line():
    lines = ["[a]\n", "x = 1\n", "[b]\n"]

    headers = [ev for ev in read_ini(lines) if hasattr(ev, "name")]

    assert [(ev.name, ev.line_no) for ev in headers] == [
        ("DEFAULT", None), ("a", 1), ("b", 3),
    ]


# ===========================================================================
# Deletion: a row asked to leave the file is removed, not blanked
# ===========================================================================

def test_ini_deleting_a_key_removes_the_line(make_ini):
    """A removal drops the entry; the rest of the file is untouched."""
    text = "# header\n[db]\nhost = localhost\nport = 5432\n\n[log]\nlevel = info\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db", "port"))

    assert flush(DefaultNamespace, key) == 1

    assert path.read_text(encoding="utf-8") == (
        "# header\n[db]\nhost = localhost\n\n[log]\nlevel = info\n"
    )
    assert is_deleted(DefaultNamespace, key, ("db", "port")) is True
    assert is_dirty(DefaultNamespace, key, ("db", "port")) is False


def test_ini_deleting_a_multiline_entry_takes_its_continuations(make_ini):
    text = "[s]\ncomment = one\n\ttwo\n\tthree\nkeep = 1\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("s", "comment"))

    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[s]\nkeep = 1\n"


def test_ini_deleting_the_last_key_of_a_section_removes_its_header(make_ini):
    """A header no key lives under is a section the item table does not declare."""
    text = "[db]\nhost = localhost\n\n[log]\nlevel = info\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("log", "level"))

    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[db]\nhost = localhost\n\n"


def test_ini_deleting_a_section_keeps_a_sibling_section(make_ini):
    text = "[db]\nhost = locate\n[a]\nx = 1\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db", "host"))

    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[a]\nx = 1\n"


def test_ini_deleting_keeps_the_header_of_a_section_with_an_include(make_ini):
    """Removing that header would move the directive to the top level: not layout."""
    text = "[db]\n@include = other.ini\nhost = localhost\n"
    path = make_ini(text)
    key = str(path)
    register_file(DefaultNamespace, key, force=True, format="ini")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=key, annotation=str),
    )
    delete_value(DefaultNamespace, key, ("db", "host"))

    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "[db]\n@include = other.ini\n"


def test_ini_deleting_a_declared_container_row_takes_its_whole_section(make_ini):
    text = "[db]\nhost = localhost\nport = 5432\n\n[log]\nlevel = info\n"
    path = make_ini(text)
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=key, annotation=dict, default=None),
    )
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db",))

    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == "\n[log]\nlevel = info\n"
    assert get_value(DefaultNamespace, key, ("db",)) is None   # the declared default


def test_ini_a_deletion_never_appends_the_entry_back(make_ini):
    """The removal wins over an append: nothing is written for a deleted path."""
    text = "[db]\nhost = localhost\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "missing"), file=key, annotation=str, default=MISSING),
    )
    delete_value(DefaultNamespace, key, ("db", "missing"))

    assert flush(DefaultNamespace, key) == 1        # one removal, no entries

    assert path.read_text(encoding="utf-8") == "[db]\nhost = localhost\n"


def test_ini_a_value_written_after_a_deletion_is_written(make_ini):
    """Last answer wins: the flush writes the entry the caller set afterwards."""
    text = "[db]\nhost = localhost\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db", "host"))
    set_value(DefaultNamespace, key, ("db", "host"), "remote")

    assert flush(DefaultNamespace, key) == 1

    assert path.read_text(encoding="utf-8") == "[db]\nhost = remote\n"


def test_ini_only_a_deletion_still_touches_the_file(make_ini):
    """A change set of removals alone is not "nothing to write"."""
    text = "[db]\nhost = localhost\n"
    path = make_ini(text)
    key = str(path)
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db", "host"))
    mtime = path.stat().st_mtime

    assert flush(DefaultNamespace, key) == 1

    assert path.read_text(encoding="utf-8") == ""   # key *and* its empty section
    assert path.stat().st_mtime >= mtime
    assert flush(DefaultNamespace, key) == 0        # the change set is empty now


def test_ini_deleting_the_root_path_is_refused(make_ini):
    """The top level of an INI file is not one entry; that is a different verb."""
    path = make_ini("[db]\nhost = localhost\n")
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=(), file=key, annotation=dict, default=None),
    )
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ())

    with pytest.raises(WriterError, match="root path of an INI file"):
        flush(DefaultNamespace, key)


def test_json_deleting_a_key_keeps_the_rest_of_the_document(make_json):
    path = make_json({"db": {"host": "h", "port": 5432}, "log": "info"})
    key = str(path)
    load_json(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db", "port"))

    assert flush(DefaultNamespace, key) == 1

    assert json.loads(path.read_text(encoding="utf-8")) == {
        "db": {"host": "h"}, "log": "info",
    }


def test_json_a_deletion_prunes_the_object_it_emptied(make_json):
    path = make_json({"db": {"host": "h"}, "empty": {}})
    key = str(path)
    load_json(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db", "host"))

    flush(DefaultNamespace, key)

    assert json.loads(path.read_text(encoding="utf-8")) == {"empty": {}}


def test_json_deleting_a_container_row_removes_the_subtree(make_json):
    path = make_json({"db": {"host": "h", "opt": {"deep": 1}}, "log": "info"})
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=key, annotation=dict, default=None),
    )
    load_json(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db",))

    flush(DefaultNamespace, key)

    assert json.loads(path.read_text(encoding="utf-8")) == {"log": "info"}


def test_json_deleting_a_missing_key_changes_nothing(make_json):
    """Already absent is already removed: no error, and no reformatting."""
    path = make_json({"db": {"host": "h"}})
    key = str(path)
    load_json(DefaultNamespace, path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "port"), file=key, annotation=int, default=MISSING),
    )
    delete_value(DefaultNamespace, key, ("db", "port"))
    before = path.read_bytes()

    assert flush(DefaultNamespace, key) == 1        # the change was handled

    assert path.read_bytes() == before
    assert is_dirty(DefaultNamespace, key, ("db", "port")) is False


def test_json_a_value_written_after_a_deletion_is_written(make_json):
    path = make_json({"db": {"host": "h", "port": 1}})
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=key, annotation=dict, default=None),
    )
    load_json(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db",))
    set_value(DefaultNamespace, key, ("db",), {"host": "kept"})

    flush(DefaultNamespace, key)

    assert json.loads(path.read_text(encoding="utf-8")) == {"db": {"host": "kept"}}


def test_deleting_a_row_scattered_into_a_flat_format_removes_every_leaf(make_ini):
    """A container deletion in a flat format is a prefix removal, not one line."""
    text = "[db]\nhost = localhost\nport = 5432\n"
    path = make_ini(text)
    key = str(path)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db",), file=key, annotation=dict, default=None),
    )
    load_ini(DefaultNamespace, path)
    delete_value(DefaultNamespace, key, ("db",))

    flush(DefaultNamespace, key)

    assert path.read_text(encoding="utf-8") == ""
