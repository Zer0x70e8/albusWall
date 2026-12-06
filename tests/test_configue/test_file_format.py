# test_file_format: "which format is this file" has one answer, and it is remembered.

"""The bug this file pins down is a disagreement, not a crash:

- the read side picked a format from the suffix unless the caller passed
  ``format=``; the write side *always* picked it from the suffix. So a ``store.dat``
  read as ``"kv"`` was written back as JSON (``DEFAULT_FORMAT``), and a ``.json``
  file a caller deliberately read as another format was **silently re-encoded as
  JSON** by the next ``flush`` — the file's shape was replaced instead of the write
  being refused.
- the fix is that the file row remembers what the read established
  (``FileRecord.format``), and :func:`albuswall.configue.loader.file_format` is the
  one place that answers the question: recorded format first, suffix second, then
  ``DEFAULT_FORMAT``.

The same answer feeds three consumers, which is the point of putting it on the row:
``load`` / ``reload`` (so a ``reload`` without ``format=`` does not silently switch
formats mid-session), ``flush`` (so it spells the file the way it was read) and the
item-path normalizer (so a declared node is folded by the format that owns the file).
"""

from __future__ import annotations

import pytest

from albuswall.configue import (
    ROOT,
    ConfigItem,
    Configue,
    Format,
    FormatNotWritableError,
    Origin,
    Raw,
    file_format,
    flush,
    get_file,
    get_value,
    iter_lines,
    known_paths,
    load,
    new_namespace,
    register_file,
    register_format,
    register_item,
    reload,
    set_value,
)

# Full suite: only ``-m full`` selects these (see the root conftest.py).
pytestmark = pytest.mark.full


# ===========================================================================
# A suffix-less format: nothing can be detected, so only ``format=`` works
# ===========================================================================

def read_flat(source, *, root=ROOT):
    """``k = v`` per line, text values — no suffix of its own."""
    for line in iter_lines(source):
        stripped = line.strip()
        if stripped and not stripped.startswith("#"):
            key, _, value = stripped.partition("=")
            yield Raw((*root, key.strip()), value.strip(), Origin("<flat>"))


def write_flat(entries, *, base=""):
    """Rewrite the file as ``k = v`` lines — visibly *not* the INI/JSON writer."""
    rows: dict[str, str] = {}
    for line in base.splitlines():
        if line.strip() and not line.strip().startswith("#"):
            key, _, value = line.partition("=")
            rows[key.strip()] = value.strip()
    for entry in entries:
        rows[".".join(entry.path)] = str(entry.value)
    return "\n".join(f"{key} = {value}" for key, value in rows.items()) + "\n"


@pytest.fixture
def flat_format(restore_formats) -> Format:
    """The format this file installs: readable *and* writable, no suffix."""
    return register_format(
        Format(name="flat", reader=read_flat, annotation=str, writer=write_flat)
    )


def declared(ns, path, *keys) -> str:
    """Register the file and declare its keys as text; returns the file key."""
    key = str(path)
    register_file(ns, key)
    for node in keys:
        register_item(ns, ConfigItem(path=(node,), file=key, annotation=str))
    return key


# ===========================================================================
# file_format: the one answer, in precedence order
# ===========================================================================

def test_the_suffix_answers_when_nothing_was_recorded(tmp_path):
    namespace = new_namespace(base_dir=tmp_path)
    register_file(namespace, "app.ini")

    assert file_format(namespace, "app.ini") == "ini"


def test_the_default_answers_when_the_suffix_says_nothing(tmp_path):
    namespace = new_namespace(base_dir=tmp_path)
    register_file(namespace, "store.dat")

    assert file_format(namespace, "store.dat") == "json"     # DEFAULT_FORMAT


def test_a_declared_format_wins_over_the_suffix(tmp_path):
    namespace = new_namespace(base_dir=tmp_path)
    register_file(namespace, "store.dat", format="flat")

    assert file_format(namespace, "store.dat") == "flat"


def test_a_read_establishes_the_answer(tmp_path, flat_format):
    """No declaration, no suffix: the ``format=`` of the read is remembered."""
    namespace = new_namespace(base_dir=tmp_path)
    (tmp_path / "store.dat").write_text("a = 1\n", encoding="utf-8")
    key = declared(namespace, tmp_path / "store.dat", "a")

    load(namespace, tmp_path / "store.dat", format="flat")

    assert get_file(namespace, key).format == "flat"
    assert file_format(namespace, key) == "flat"


def test_re_registering_a_file_does_not_forget_its_format(tmp_path, flat_format):
    namespace = new_namespace(base_dir=tmp_path)
    (tmp_path / "store.dat").write_text("a = 1\n", encoding="utf-8")
    key = declared(namespace, tmp_path / "store.dat", "a")
    load(namespace, tmp_path / "store.dat", format="flat")

    register_file(namespace, key, force=True)        # a row re-used for other reasons

    assert file_format(namespace, key) == "flat"


# ===========================================================================
# the write side obeys the recorded format
# ===========================================================================

def test_flush_uses_the_recorded_format_not_the_suffix(tmp_path, flat_format):
    """A ``.json`` file read as ``flat`` is written back as ``flat``."""
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "notes.json"
    path.write_text("x = 1\n", encoding="utf-8")
    key = declared(namespace, path, "x")
    load(namespace, path, format="flat")

    set_value(namespace, key, ("x",), "5")
    assert flush(namespace, key) == 1

    assert path.read_text(encoding="utf-8") == "x = 5\n"     # not '{"x": 5}'


def test_a_recorded_format_without_a_writer_is_refused(tmp_path, restore_formats):
    """The old behaviour would have re-encoded the file as JSON: refuse instead."""
    register_format(Format(name="ro", reader=read_flat))      # readable only
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "app.json"
    path.write_text("a = 1\n", encoding="utf-8")
    key = declared(namespace, path, "a")
    load(namespace, path, format="ro")

    set_value(namespace, key, ("a",), "2")

    with pytest.raises(FormatNotWritableError, match="'ro'"):
        flush(namespace, key)


def test_a_suffix_only_file_still_writes_back_by_suffix(tmp_path):
    """Nothing was recorded, so the suffix keeps deciding — unchanged behaviour."""
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "app.json"
    path.write_text('{"a": 1}', encoding="utf-8")
    key = declared(namespace, path, "a")
    load(namespace, path)

    set_value(namespace, key, ("a",), 2)
    flush(namespace, key)

    assert path.read_text(encoding="utf-8") == '{"a": 2}'


# ===========================================================================
# the read side obeys the recorded format (reload / item spelling)
# ===========================================================================

def test_reload_keeps_the_format_of_the_first_read(tmp_path, flat_format):
    """``reload`` without ``format=`` must not silently switch to the suffix."""
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "store.dat"
    path.write_text("a = 1\n", encoding="utf-8")
    key = declared(namespace, path, "a")
    load(namespace, path, format="flat")

    path.write_text("a = 2\n", encoding="utf-8")
    assert reload(namespace, path) == 1                       # no format= given

    assert get_value(namespace, key, ("a",)) == "2"


def test_the_item_spelling_follows_the_recorded_format(tmp_path):
    """A format that folds its root names the node the way its reader does."""
    from albuswall.configue.types import fold_root

    register_format(
        Format(name="sections", reader=lambda source, *, root=ROOT: iter(()),
               normalize_path=fold_root)
    )
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "store.dat"
    path.write_text("", encoding="utf-8")
    register_file(namespace, str(path), format="sections")

    # declared with the folded spelling: it must land on the row the reader writes
    register_item(
        namespace,
        ConfigItem(path=("DEFAULT", "k"), file=str(path), annotation=str),
    )

    assert file_format(namespace, str(path)) == "sections"
    assert known_paths(namespace, str(path)) == {("k",)}       # one spelling, folded


# ===========================================================================
# the precedence is a precedence: the record outranks a later suffix change
# ===========================================================================

def test_the_first_read_pins_the_format(tmp_path, restore_formats):
    """A suffix that changes hands later must not re-interpret a file already read.

    Otherwise a plugin installed mid-session could silently change how an existing
    file is *written back* — the exact class of bug this row exists to prevent.
    """
    from albuswall.configue import register_reader

    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "a.kv"
    path.write_text('{"x": 1}', encoding="utf-8")
    key = declared(namespace, path, "x")
    load(namespace, path)          # ".kv" is unclaimed, so the default (JSON) reads it
    assert file_format(namespace, key) == "json"

    register_reader("kv", read_flat, suffixes=(".kv",))   # a plugin claims the suffix

    assert file_format(namespace, key) == "json"              # the record still wins


def test_an_explicit_format_overrides_the_record(tmp_path, flat_format):
    """The record is a default, not a lock: an explicit ``format=`` replaces it."""
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "store.dat"
    path.write_text('{"a": 1}', encoding="utf-8")
    key = declared(namespace, path, "a")
    load(namespace, path, format="flat")
    assert file_format(namespace, key) == "flat"

    reload(namespace, path, format="json")            # explicit wins, and records

    assert file_format(namespace, key) == "json"
    assert get_value(namespace, key, ("a",)) == 1


def test_a_read_that_raises_records_nothing(tmp_path, restore_formats):
    """A half-done read must not pin a format the next reload cannot get rid of.

    The rule is ``mark_file_loaded``'s: a read that failed leaves the row no more
    marked than it was, so the retry after the caller fixes the file starts from
    the same question it started from the first time.
    """
    def read_boom(source, *, root=ROOT):
        raise ValueError("cannot parse this")

    register_format(Format(name="boom", reader=read_boom))
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "store.dat"
    path.write_text("x = 1\n", encoding="utf-8")
    key = declared(namespace, path, "x")

    with pytest.raises(ValueError, match="cannot parse"):
        load(namespace, path, format="boom")

    assert file_format(namespace, key) == "json"       # nothing was recorded
    assert get_file(namespace, key).format is None


# ===========================================================================
# the facade path: Configue.load passes no format, so the row must carry it
# ===========================================================================

def test_the_facade_reads_and_writes_a_declared_format(tmp_path, flat_format):
    namespace = new_namespace(base_dir=tmp_path)
    path = tmp_path / "store.dat"
    path.write_text("a = 1\n", encoding="utf-8")
    key = declared(namespace, path, "a")
    register_file(namespace, key, force=True, format="flat")   # pinned, suffix ignored

    configue = Configue({"default": namespace})
    assert configue.load() == {"default": 1}

    set_value(namespace, key, ("a",), "7")
    assert configue.flush() == {"default": 1}
    assert path.read_text(encoding="utf-8") == "a = 7\n"
