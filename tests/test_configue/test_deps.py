# test_deps: the dependency contract of the two albuswall utils configue relies on.

"""Not a configue public interface: ``normalize_path`` folds equivalent spellings
(purely lexically, no filesystem), ``is_normalized`` is its predicate, and
``IdCounter`` issues ids from 0. These are the ground the registry keys stand on.
"""

import os
from pathlib import Path

import pytest

from albuswall.utils.count import IdCounter
from albuswall.utils.normalize import is_normalized, normalize_path, same_path


# whole suite: only ``-m full`` selects it (see the root conftest.py)
pytestmark = pytest.mark.full


# ===========================================================================
# normalize_path: spelling -> canonical form (lexical: no base, no cwd, no disk)
# ===========================================================================

def test_normalize_path_is_idempotent():
    key = normalize_path("sub/a.ini")
    assert normalize_path(key) == key


def test_normalize_path_collapses_equivalent_spellings():
    for spelling in ("text.txt", "./text.txt", "././text.txt",
                     "sub/../text.txt", "sub/deep/../../text.txt"):
        assert normalize_path(spelling) == "text.txt"

    assert same_path("sub/a.ini", "./sub/../sub/a.ini")
    assert normalize_path("sub/a.ini") != normalize_path("sub/b.ini")


def test_normalize_path_drops_repeats_and_trailing_separators():
    assert normalize_path("a//b///c.txt") == "a/b/c.txt"
    assert normalize_path("text.txt/") == "text.txt"


def test_normalize_path_keeps_absolute_spellings_absolute(tmp_path):
    outside = tmp_path / "x.ini"
    assert normalize_path(outside) == outside.as_posix()


def test_normalize_path_keeps_relative_spellings_relative():
    """A relative spelling yields a relative key: no base and no import-time cwd."""
    assert normalize_path("a.ini") == "a.ini"
    assert normalize_path("../a/./b.ini") == "../a/b.ini"
    assert normalize_path("./../a/../a/b.ini") == "../a/b.ini"


def test_normalize_path_never_resolves_against_the_cwd(tmp_path):
    """The form is lexical: the same spelling is the key in any cwd."""
    key = normalize_path("conf/app.ini")
    cwd = os.getcwd()
    try:
        os.chdir(tmp_path)
        assert normalize_path("conf/app.ini") == key == "conf/app.ini"
    finally:
        os.chdir(cwd)


def test_normalize_path_never_rebases_on_an_escaping_spelling():
    """An escaping ``..`` spelling is relative too: it is never folded via the cwd."""
    assert normalize_path("../outside.ini") == "../outside.ini"
    assert same_path("../outside.ini", "sub/../../outside.ini")


def test_normalize_path_never_climbs_past_the_root():
    assert normalize_path("/../a.ini") == "/a.ini"
    assert normalize_path("../../a.ini") == "../../a.ini"


def test_normalize_path_treats_an_empty_spelling_as_the_cwd():
    """POSIX reads ``""`` as ``.``; the form says so and never resolves it."""
    assert normalize_path("") == "."


def test_normalize_path_folds_case_only_where_the_platform_does():
    assert (normalize_path("App.INI") == "app.ini") is (os.name == "nt")


# ===========================================================================
# is_normalized: the predicate, defined by the same standard
# ===========================================================================

def test_is_normalized_accepts_the_standard_form():
    assert is_normalized("text.txt") is True
    assert is_normalized("sub/a.ini") is True
    assert is_normalized("../a.ini") is True
    assert is_normalized(Path("sub/a.ini")) is True


def test_is_normalized_rejects_a_spelling_the_standard_would_change():
    for spelling in ("./text.txt", "a/./text.txt", "sub/../text.txt", "a//b", "a/"):
        assert is_normalized(spelling) is False
        assert is_normalized(normalize_path(spelling)) is True


def test_id_counter_sequence():
    counter = IdCounter()
    assert [counter.issue() for _ in range(3)] == [0, 1, 2]
    assert counter.current == 2
