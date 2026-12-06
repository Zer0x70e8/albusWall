# test_configue: the ``Configue`` facade over a set of namespaces.
"""Orientation.

- The facade owns namespace registration / naming / de-duplication, and
  batch-reads each namespace's **registered** files; load semantics stay in
  ``loader``.
- It knows no "application": app-owned files and built-ins are registered by
  ``albuswall.configue.bootstrap.declare_config``.
- ``DefaultNamespace`` is the global default table; the
  ``clean_default_namespace`` fixture empties it per test.
"""

import logging
from pathlib import Path

import pytest

from albuswall.configue import (
    DEFAULT_NAMESPACE_NAME,
    NAMESPACE_MODIFIER_PREFIX,
    ConfigItem,
    Configue,
    DefaultNamespace,
    configclass,
    get_file,
    get_value,
    is_loaded,
    new_namespace,
    register_file,
    register_item,
    set_value,
)
from albuswall.configue.models import DEFAULTS


# full suite: only selected under ``-m full`` (see the root conftest.py)
pytestmark = pytest.mark.full


# ===========================================================================
# The escape hatch, spelled once
# ===========================================================================
# The cases below pin the *facade* loop — which files get read, in what order,
# how failures are reported — and feed files that carry no declaration at all.
# That is the plugin hatch, ``auto_register=True``; the declaration-only default
# has its own module (``test_declaration_only.py``). A case that passes
# ``auto_register`` explicitly still wins.
def load(cfg, refs=None, **kwargs):
    """``Configue.load`` with the escape hatch open."""
    return cfg.load(refs, **{"auto_register": True, **kwargs})


def reread(cfg, refs=None, **kwargs):
    """``Configue.reload`` with the escape hatch open."""
    return cfg.reload(refs, **{"auto_register": True, **kwargs})


# ===========================================================================
# construction
# ===========================================================================

def test_defaults_to_global_default_namespace():
    cfg = Configue()

    assert cfg.namespaces == {DEFAULT_NAMESPACE_NAME: DefaultNamespace}
    assert cfg.get_namespace(DEFAULT_NAMESPACE_NAME) is DefaultNamespace
    assert DefaultNamespace in cfg
    assert len(cfg) == 1


def test_accepts_custom_namespace_table():
    ns = new_namespace()
    cfg = Configue({"app": ns})

    assert cfg.get_namespace("app") is ns
    assert DefaultNamespace not in cfg


def test_rejects_non_namespace_values():
    with pytest.raises(TypeError, match="must be a Namespace"):
        Configue({"bad": object()})


def test_namespaces_property_is_a_copy():
    cfg = Configue()
    snapshot = cfg.namespaces
    snapshot["extra"] = new_namespace()

    assert "extra" not in cfg
    assert set(iter(cfg)) == {DEFAULT_NAMESPACE_NAME}
    assert repr(cfg) == f"Configue({{{DEFAULT_NAMESPACE_NAME}={DefaultNamespace.id}}})"


# ===========================================================================
# new_namespace
# ===========================================================================

def test_new_namespace_registers_with_generated_name():
    cfg = Configue()

    ns = cfg.new_namespace()

    assert ns.id > 0
    assert cfg.get_namespace(f"{NAMESPACE_MODIFIER_PREFIX}_{ns.id}") is ns
    assert len(cfg) == 2


def test_new_namespace_dedupes_name():
    cfg = Configue()

    first = cfg.new_namespace(name="app")
    second = cfg.new_namespace(name="app")

    assert cfg.get_namespace("app") is first
    assert cfg.get_namespace("app(0)") is second


def test_new_namespace_accepts_existing_object():
    cfg = Configue()
    ns = new_namespace()

    assert cfg.new_namespace(new_ns=ns, name="mine") is ns
    assert cfg.get_namespace("mine") is ns


def test_new_namespace_is_idempotent_for_registered_object():
    cfg = Configue()
    ns = cfg.new_namespace(name="app")

    again = cfg.new_namespace(new_ns=ns, name="other")

    assert again is ns
    assert len(cfg) == 2                                  # default + "app"
    assert cfg.get_namespace("app") is ns
    with pytest.raises(KeyError):
        cfg.get_namespace("other")


def test_get_namespace_accepts_object_and_unknown_name():
    cfg = Configue()
    ns = new_namespace()

    assert cfg.get_namespace(ns) is ns

    with pytest.raises(KeyError, match="namespace not registered"):
        cfg.get_namespace("missing")


# ===========================================================================
# load
# ===========================================================================

def test_load_applies_registered_files(make_ini):
    cfg = Configue()
    path = make_ini("[db]\nhost = localhost\nport = 5432\n")
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "declared"
        port: str = "0"

    applied = load(cfg)

    assert applied == {DEFAULT_NAMESPACE_NAME: 2}
    assert DB.current("host") == "localhost"
    assert DB.current("port") == "5432"
    assert is_loaded(DefaultNamespace, str(path), ("db", "host"))


def test_load_returns_per_namespace_counts(make_ini):
    cfg = Configue()
    app = cfg.new_namespace(name="app")
    other = cfg.new_namespace(name="other")

    register_file(app, str(make_ini("[s]\na = 1\n", name="app.ini")))
    register_file(other, str(make_ini("[s]\nb = 2\nc = 3\n", name="other.ini")))

    assert load(cfg, [app, other]) == {"app": 1, "other": 2}


def test_load_accepts_namespace_name(make_ini):
    cfg = Configue()
    path = make_ini("[s]\na = 1\n")
    register_file(DefaultNamespace, str(path))

    assert load(cfg, DEFAULT_NAMESPACE_NAME) == {DEFAULT_NAMESPACE_NAME: 1}


def test_load_namespaces_are_independent(make_ini):
    cfg = Configue()
    a = cfg.new_namespace(name="a")
    b = cfg.new_namespace(name="b")
    register_file(a, str(make_ini("[s]\nv = A\n", name="a.ini")))
    register_file(b, str(make_ini("[s]\nv = B\n", name="b.ini")))

    load(cfg, [a, b])

    a_path, b_path = next(iter(a.files)), next(iter(b.files))
    assert get_value(a, a_path, ("s", "v")) == "A"
    assert get_value(b, b_path, ("s", "v")) == "B"


def test_load_unknown_namespace_raises():
    cfg = Configue()

    with pytest.raises(KeyError, match="namespace not registered"):
        load(cfg, "missing")


def test_load_twice_does_not_read_again(make_ini):
    cfg = Configue()
    path = make_ini("[s]\na = 1\n")
    register_file(DefaultNamespace, str(path))

    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 1}
    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 0}


def test_reload_reads_the_files_again(make_ini):
    """``reload`` re-reads past the loaded gate; the count stays leaves."""
    cfg = Configue()
    path = make_ini("[s]\na = 1\n")
    register_file(DefaultNamespace, str(path))

    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 1}
    path.write_text("[s]\na = 2\n", encoding="utf-8")

    assert reread(cfg, ) == {DEFAULT_NAMESPACE_NAME: 1}
    assert get_value(DefaultNamespace, str(path), ("s", "a")) == "2"


def test_load_can_turn_off_force(make_ini, caplog):
    """``force_file=False``: one duplicate registration fails, the load goes on.

    Needs a registered-but-unread file; read files are stopped at the gate.
    """
    cfg = Configue()
    register_file(DefaultNamespace, str(make_ini("[s]\na = 1\n")))

    with caplog.at_level(logging.ERROR, logger="albuswall.configue.configue"):
        assert load(cfg, force_file=False) == {DEFAULT_NAMESPACE_NAME: 0}

    assert [r.levelname for r in caplog.records] == ["ERROR"]
    assert "already registered" in caplog.text


def test_load_forwards_loader_kwargs(make_ini):
    cfg = Configue()
    register_file(DefaultNamespace, str(make_ini("[s]\na = 1\n")))

    assert load(cfg, auto_register=False) == {DEFAULT_NAMESPACE_NAME: 0}
    assert DefaultNamespace.config_items == {}


def test_load_reads_only_manual_files(make_ini, caplog):
    cfg = Configue()
    manual = make_ini("[s]\na = 1\n", name="manual.ini")
    implicit = make_ini("[s]\nb = 2\n", name="implicit.ini")
    register_file(DefaultNamespace, str(manual))

    @configclass(file=str(implicit), path="s")
    class S:
        b: int = 0

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.configue"):
        applied = load(cfg)

    assert applied == {DEFAULT_NAMESPACE_NAME: 1}
    assert get_value(DefaultNamespace, str(manual), ("s", "a")) == "1"
    assert S.current("b") == 0
    assert len(caplog.records) == 1                 # only the implicit row warns


def test_load_warns_per_namespace(make_ini, caplog):
    cfg = Configue()
    app = cfg.new_namespace(name="app")

    @configclass(file=str(make_ini("[s]\na = 1\n")), path="s", namespace=app)
    class S:
        a: int = 0

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.configue"):
        assert load(cfg, [app]) == {"app": 0}

    assert "namespace 'app'" in caplog.text


def test_load_silent_when_everything_is_manual(make_ini, caplog):
    cfg = Configue()
    register_file(DefaultNamespace, str(make_ini("[s]\na = 1\n")))

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.configue"):
        assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 1}

    assert caplog.records == []


def test_load_reports_missing_file_and_keeps_going(tmp_path, make_ini, caplog):
    cfg = Configue()
    other = cfg.new_namespace(name="other")
    ghost = tmp_path / "ghost.ini"
    good = make_ini("[s]\na = 1\n")
    register_file(DefaultNamespace, str(ghost))
    register_file(DefaultNamespace, str(good))
    register_file(other, str(make_ini("[s]\nb = 2\n", name="other.ini")))

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.configue"):
        applied = load(cfg)

    assert applied == {DEFAULT_NAMESPACE_NAME: 1, "other": 1}
    assert get_value(DefaultNamespace, str(good), ("s", "a")) == "1"
    assert get_value(other, next(iter(other.files)), ("s", "b")) == "2"
    # A file that is not on disk is a warning, and only a warning: the declared
    # defaults are the whole config in that case.
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert caplog.records[0].exc_info is None
    assert "does not exist yet" in caplog.text
    assert "ghost.ini" in caplog.text


def test_load_continues_with_the_files_after_the_failure(tmp_path, make_ini, caplog):
    cfg = Configue()
    first = make_ini("[s]\na = 1\n", name="first.ini")
    last = make_ini("[s]\nc = 3\n", name="last.ini")
    register_file(DefaultNamespace, str(first))
    register_file(DefaultNamespace, str(tmp_path / "ghost.ini"))
    register_file(DefaultNamespace, str(last))

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.configue"):
        assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 2}

    assert get_value(DefaultNamespace, str(first), ("s", "a")) == "1"
    assert get_value(DefaultNamespace, str(last), ("s", "c")) == "3"
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_load_reports_a_broken_file_as_an_error_with_its_traceback(
        tmp_path, caplog):
    """读得出的坏文件仍是 ERROR：只有"文件不在"才降级成警告。"""
    cfg = Configue()
    broken = tmp_path / "broken.json"
    broken.write_text('{"a": ', encoding="utf-8")
    register_file(DefaultNamespace, str(broken))

    with caplog.at_level(logging.WARNING, logger="albuswall.configue.configue"):
        assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 0}

    assert [r.levelname for r in caplog.records] == ["ERROR"]
    assert caplog.records[0].exc_info is not None
    assert "could not be loaded" in caplog.text


def test_load_error_callback_receives_label_key_and_exception(tmp_path):
    cfg = Configue()
    app = cfg.new_namespace(name="app")
    register_file(app, str(tmp_path / "ghost.ini"))
    seen = []

    applied = load(cfg, app, on_error=lambda label, key, exc: seen.append((label, key, exc)))

    assert applied == {"app": 0}
    (label, key, exc), = seen
    assert label == "app"
    assert key.endswith("ghost.ini")
    assert isinstance(exc, FileNotFoundError)


def test_load_error_callback_can_restore_strict_behaviour(tmp_path):
    cfg = Configue()
    register_file(DefaultNamespace, str(tmp_path / "ghost.ini"))

    def strict(label, key, exc):
        raise exc

    with pytest.raises(FileNotFoundError):
        load(cfg, on_error=strict)


def test_each_verb_brings_its_own_default_reporter(tmp_path, make_ini, caplog):
    """Each verb carries its own default reporter via ``report=``.

    ``purpose`` only words the implicit-file warning.
    """
    cfg = Configue()
    register_file(DefaultNamespace, str(tmp_path / "ghost.ini"))   # cannot be read

    bad = make_ini("[db]\nhost = localhost\n", name="bad.ini")
    register_file(DefaultNamespace, str(bad), force=True)
    register_item(
        DefaultNamespace,
        ConfigItem(path=("db", "host"), file=str(bad), annotation=str),
    )
    set_value(DefaultNamespace, str(bad), ("db", "host"), "remote")
    bad.unlink()
    bad.mkdir()                                     # a directory now: write-back fails

    with caplog.at_level(logging.ERROR, logger="albuswall.configue.configue"):
        assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 0}
        assert cfg.flush() == {DEFAULT_NAMESPACE_NAME: 0}

    messages = [r.getMessage() for r in caplog.records]
    assert any("could not be loaded" in m for m in messages)
    assert any("could not be written back" in m for m in messages)


def test_a_misspelt_purpose_is_only_warning_text(make_ini):
    """A misspelt ``purpose`` must never become a ``KeyError``."""
    from albuswall.configue.configue import _report_load_failure
    from albuswall.configue.loader import load as load_file

    register_file(DefaultNamespace, str(make_ini("[s]\na = 1\n")))

    applied = Configue()._apply(
        lambda ns, path, **kw: load_file(ns, path, auto_register=True, **kw),
        None,
        purpose="lodaed",
        report=_report_load_failure,
    )

    assert applied == {DEFAULT_NAMESPACE_NAME: 1}
    assert get_value(DefaultNamespace, str(next(iter(DefaultNamespace.files))),
                     ("s", "a")) == "1"


def test_load_without_files_is_a_noop():
    cfg = Configue()

    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 0}
    assert load(cfg, []) == {}                  # empty list: no namespace touched


def test_configue_base_dir_reaches_its_own_namespaces(tmp_path, make_ini):
    """The facade's base_dir lands on its own tables, never on the process default."""
    make_ini("[db]\nhost = localhost\n", name="app.ini")
    cfg = Configue(base_dir=tmp_path)

    assert DefaultNamespace.base_dir == tmp_path
    assert DEFAULTS.base_dir is None                  # process default untouched
    register_file(DefaultNamespace, "app.ini")       # registered as a relative path

    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 1}
    assert get_value(DefaultNamespace, "app.ini", ("db", "host")) == "localhost"


def test_configue_without_base_dir_leaves_namespaces_alone(tmp_path):
    """No base_dir (or ""): touches no table and reverts no other value."""
    Configue(base_dir=tmp_path)
    assert DefaultNamespace.base_dir == tmp_path

    Configue()                                 # says nothing about base_dir
    assert DefaultNamespace.base_dir == tmp_path

    Configue(base_dir="")                      # "" is the same as omitting it
    assert DefaultNamespace.base_dir == tmp_path
    assert DEFAULTS.base_dir is None


def test_a_facade_base_dir_does_not_reach_another_facade(tmp_path):
    """Two facades own their own tables; the second does not rewrite the first."""
    first = new_namespace()
    second = new_namespace()

    Configue({DEFAULT_NAMESPACE_NAME: first}, base_dir=tmp_path / "a")
    Configue({"other": second}, base_dir=tmp_path / "b")

    assert first.base_dir == tmp_path / "a"
    assert second.base_dir == tmp_path / "b"
    assert DEFAULTS.base_dir is None


def test_new_namespace_takes_base_dir(tmp_path, make_ini):
    make_ini("[s]\na = 1\n", name="app.ini")
    cfg = Configue(base_dir=tmp_path / "unused")
    app = cfg.new_namespace(name="app", base_dir=tmp_path)

    assert app.base_dir == tmp_path
    register_file(app, "app.ini")

    assert load(cfg, app) == {"app": 1}
    assert get_value(app, "app.ini", ("s", "a")) == "1"


def test_file_spelling_is_normalized_end_to_end(tmp_path, make_ini):
    """``./app.ini`` and ``app.ini`` are one row: register, declare, load, get."""
    make_ini("[s]\na = 1\n", name="app.ini")
    cfg = Configue(base_dir=tmp_path)

    @configclass(file="./app.ini", path="s")
    class S:
        a: int = 0

    row = register_file(DefaultNamespace, "app.ini")   # same file, other spelling
    assert row.manual is True
    assert set(DefaultNamespace.files) == {"app.ini"}  # one row only

    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 1}
    assert get_value(DefaultNamespace, "./app.ini", ("s", "a")) == 1
    assert S.current("a") == 1                   # int annotation -> int


def test_load_absolute_file_ignores_facade_base_dir(tmp_path, make_ini):
    """An absolute registered file is read as-is; the base_dir is not joined."""
    real = make_ini("[s]\na = real\n", name="app.ini")
    other = tmp_path / "other"
    other.mkdir()
    (other / "app.ini").write_text("[s]\na = other\n", encoding="utf-8")

    cfg = Configue(base_dir=other)
    row = register_file(DefaultNamespace, str(real))

    assert row.absolute is True
    assert load(cfg) == {DEFAULT_NAMESPACE_NAME: 1}
    assert get_value(DefaultNamespace, str(real), ("s", "a")) == "real"


def test_declared_absolute_file_is_marked_absolute():
    """A declared absolute path is still an implicit row: absolute, manual=False."""
    target = Path.cwd() / "conf" / "app.ini"

    @configclass(file=str(target), path="s")
    class S:
        a: int = 0

    row = get_file(DefaultNamespace, str(target))

    assert row.absolute is True
    assert row.manual is False
    assert row.path == target.as_posix()


def test_new_namespace_reapplies_base_dir(tmp_path):
    """Re-passing base_dir for a registered namespace: same row, base_dir applies."""
    cfg = Configue()
    ns = new_namespace()
    cfg.new_namespace(ns, name="app")

    assert ns.base_dir is None

    again = cfg.new_namespace(ns, name="app", base_dir=tmp_path)

    assert again is ns
    assert ns.base_dir == tmp_path
    assert list(cfg.namespaces) == [DEFAULT_NAMESPACE_NAME, "app"]   # no second row


def test_namespace_base_dir_beats_facade_base_dir(tmp_path, make_ini):
    own = tmp_path / "own"
    make_ini("[s]\na = from-facade\n", name="app.ini")
    own.mkdir()
    (own / "app.ini").write_text("[s]\na = from-namespace\n", encoding="utf-8")

    cfg = Configue(base_dir=tmp_path)
    app = cfg.new_namespace(name="app", base_dir=own)
    register_file(app, "app.ini")

    load(cfg, app)

    assert get_value(app, "app.ini", ("s", "a")) == "from-namespace"
