# test_integration: cross-module flow: declare, register, load, read, unregister.

"""Orientation.

- only cross-module behaviour is asserted here; per-module rules live in their
  own test files
"""

import pytest

from albuswall.configue import (
    Configue,
    DefaultNamespace,
    FileHasDependentItemsError,
    configclass,
    get_file,
    get_item,
    get_value,
    is_loaded,
    items_of,
    iter_all,
    iter_unloaded,
    known_paths,
    load_ini,
    load_json,
    new_namespace,
    register_file,
    unregister_file,
)


# full suite only: selected by ``-m full`` (see root conftest.py)
pytestmark = pytest.mark.full


# ===========================================================================
# basic round trip
# ===========================================================================

def test_declare_then_load_then_read(make_ini):
    path = make_ini("[db]\nhost = localhost\nport = 5432\n")
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "unset"
        port: str = "unset"

    load_ini(DefaultNamespace, path, force_file=True)

    assert (DB.current("host"), DB.current("port")) == ("localhost", "5432")
    assert all(loaded for _, _, loaded in iter_all(DefaultNamespace))
    assert list(iter_unloaded(DefaultNamespace)) == []


def test_dict_field_collects_its_subsection(make_ini):
    """A ``dict``-annotated field is a leaf: its sub-section becomes one dict."""
    path = make_ini("[db]\nhost = localhost\nport = 5432\n[db.opt]\npool = 5\n")
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "unset"
        opt: dict = {}

    load_ini(DefaultNamespace, path, force_file=True)

    assert DB.current("host") == "localhost"
    assert DB.current("opt") == {"pool": "5"}
    assert get_item(DefaultNamespace, str(path), ("db", "opt", "pool")) is None
    assert ("db", "opt") in known_paths(DefaultNamespace, str(path))


def test_missing_keys_keep_defaults_and_stay_unloaded(make_ini):
    path = make_ini("[db]\nhost = loaded\n")
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "declared"
        port: str = "declared"

    load_ini(DefaultNamespace, path, force_file=True)

    assert DB.current("port") == "declared"
    assert is_loaded(DefaultNamespace, str(path), ("db", "port")) is False
    assert [item.path for item in iter_unloaded(DefaultNamespace)] == [("db", "port")]


def test_two_files_in_one_namespace(make_ini, make_json):
    ini = make_ini("[db]\nhost = h\n")
    js = make_json({"cache": {"ttl": 60}})
    register_file(DefaultNamespace, str(ini))
    register_file(DefaultNamespace, str(js))

    @configclass(file=str(ini), path="db")
    class DB:
        host: str = "x"

    @configclass(file=str(js), path="cache")
    class Cache:
        ttl: int = 0

    load_ini(DefaultNamespace, ini, force_file=True)
    load_json(DefaultNamespace, js, force_file=True)

    assert (DB.current("host"), Cache.current("ttl")) == ("h", 60)
    assert len(DefaultNamespace.files) == 2


def test_ini_include_is_inlined_before_registration(make_ini):
    """``@include`` expands mid-layer: callers only see the inlined leaves."""
    path = make_ini(
        "[app]\n@include = defaults\nname = demo\n\n[defaults]\nlevel = 3\n"
    )
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="app")
    class App:
        name: str = "unset"
        level: int = 0

    load_ini(DefaultNamespace, path, force_file=True)

    assert (App.current("name"), App.current("level")) == ("demo", 3)
    assert is_loaded(DefaultNamespace, str(path), ("app", "level"))


def test_facade_load_survives_a_broken_file(make_ini, tmp_path):
    """One broken file does not sink the round: the good one still applies."""
    cfg = Configue()
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    good = make_ini("[db]\nhost = ok\n")
    register_file(DefaultNamespace, str(broken))
    register_file(DefaultNamespace, str(good))

    @configclass(file=str(good), path="db")
    class DB:
        host: str = "unset"

    assert cfg.load() == {"default": 1}
    assert DB.current("host") == "ok"


# ===========================================================================
# facade and multiple namespaces
# ===========================================================================

def test_facade_loads_each_namespace_independently(make_ini):
    cfg = Configue()
    dev = cfg.new_namespace(name="dev")
    prod = cfg.new_namespace(name="prod")

    dev_path = make_ini("[db]\nhost = dev-host\n", name="dev.ini")
    prod_path = make_ini("[db]\nhost = prod-host\n", name="prod.ini")

    register_file(dev, str(dev_path))
    register_file(prod, str(prod_path))

    @configclass(file=str(dev_path), path="db", namespace=dev)
    class DevDB:
        host: str = "unset"

    @configclass(file=str(prod_path), path="db", namespace=prod)
    class ProdDB:
        host: str = "unset"

    assert cfg.load() == {"default": 0, "dev": 1, "prod": 1}
    assert DevDB.current("host") == "dev-host"
    assert ProdDB.current("host") == "prod-host"


def test_namespace_switching_keeps_declarations_apart(make_ini):
    """Same file path and class name in two namespaces stay independent."""
    other = new_namespace()
    path = make_ini("[s]\nv = from-file\n")

    register_file(DefaultNamespace, str(path))
    register_file(other, str(path))

    @configclass(file=str(path), path="s")
    class Cfg:
        v: str = "default-ns"

    @configclass(file=str(path), path="s", namespace=other)
    class CfgOther:
        v: str = "other-ns"

    load_ini(DefaultNamespace, path, force_file=True)

    assert Cfg.current("v") == "from-file"
    assert CfgOther.current("v") == "other-ns"       # other namespace not loaded


# ===========================================================================
# filtering / unregister
# ===========================================================================

def test_unknown_keys_can_be_ignored_via_allow_list(make_ini):
    """With ``auto_register=False`` only the known paths are written."""
    path = make_ini("[db]\nhost = h\nmystery = 1\n")
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "x"

    allowed = known_paths(DefaultNamespace, str(path))
    load_ini(DefaultNamespace, path, force_file=True, auto_register=False)

    assert allowed == {("db", "host")}
    assert DB.current("host") == "h"
    assert get_item(DefaultNamespace, str(path), ("db", "mystery")) is None


def test_unregister_then_redeclare_rebuilds_implicit_row(make_ini):
    """Re-declaring rebuilds the row as implicit; loading needs a manual register."""
    path = make_ini("[db]\nhost = h\n")
    register_file(DefaultNamespace, str(path))

    @configclass(file=str(path), path="db")
    class DB:
        host: str = "x"

    assert items_of(DefaultNamespace, str(path))
    unregister_file(DefaultNamespace, str(path), cascade=True)

    assert DefaultNamespace.config_items == {}
    assert DefaultNamespace.item_states == {}

    @configclass(file=str(path), path="db")
    class Again:
        host: str = "x"

    assert get_file(DefaultNamespace, str(path)).manual is False   # implicit rebuild
    assert not is_loaded(DefaultNamespace, str(path), ("db", "host"))

    register_file(DefaultNamespace, str(path))      # manual register -> upgrade
    load_ini(DefaultNamespace, path, force_file=True)
    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "h"


def test_unregister_restrict_blocks_when_items_exist(make_ini):

    path = make_ini("[db]\nhost = h\n")
    register_file(DefaultNamespace, str(path))
    load_ini(DefaultNamespace, path, force_file=True, auto_register=True)

    with pytest.raises(FileHasDependentItemsError):
        unregister_file(DefaultNamespace, str(path), cascade=False)

    assert get_value(DefaultNamespace, str(path), ("db", "host")) == "h"
