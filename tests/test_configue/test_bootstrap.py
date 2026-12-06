# test_bootstrap: bootstrap facade smoke tests and the end-to-end configclass flow.
"""Facade coverage for ``bootstrap``; edge cases live in the sibling test modules.

``-m bootstrap`` selects this file alone, ``-m full`` adds the siblings. Seeded by
``declare_config``: app name/author defaults, the registered ``file``/``main_file``
pair, and the 8 ``path`` items that double as the interpolation fallback layer,
whose total base is the config directory. ``state_namespace()`` carries its own
base (the platform state directory), so a retargeted global base cannot move it.
"""

import inspect
from pathlib import Path

import pytest

from albuswall.utils import platform_path

from albuswall import __about__

from albuswall.configue.models import DEFAULTS

from albuswall.configue import (
    MAIN_FILE,
    ConfigItem,
    Configue,
    DefaultNamespace,
    ItemNotRegisteredError,
    base_dir_of,
    configclass,
    get_file,
    get_item,
    get_value,
    is_loaded,
    load,
    new_namespace,
    register_file,
    register_item,
    set_base_dir,
    set_value,
    state_namespace,
    declare_config,
)
from albuswall.configue.bootstrap import (
    APP_AUTHOR,
    APP_NAME,
    PATH_BUILDERS,
    STATE_NAMESPACE_NAME,
    UI_FILE,
)


# Facade layer: run by both the default facet selection and the full suite.
pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

PATH_NAMES = tuple(name for name, _ in PATH_BUILDERS)


# ===========================================================================
# App metadata
# ===========================================================================

def test_app_name_and_author_come_from_about():
    assert APP_NAME == __about__.__title__
    assert APP_AUTHOR == __about__.__author__


def test_configue_no_longer_knows_the_app():
    params = inspect.signature(Configue.__init__).parameters
    assert "app" not in params
    assert "author" not in params
    assert not hasattr(Configue, "register_paths")


def test_bootstrap_lists_the_eight_paths():
    assert PATH_NAMES == (
        "cache", "temp", "config", "data",
        "state", "log", "runtime", "preference",
    )


# ===========================================================================
# declare_config
# ===========================================================================

def test_registers_the_config_file():
    declare_config()

    row = get_file(DefaultNamespace, MAIN_FILE)
    assert row is not None
    assert row.manual is True                  # explicit row: the facade loads it


def test_seeds_the_eight_path_items():
    declare_config()

    for name, build in PATH_BUILDERS:
        item = get_item(DefaultNamespace, MAIN_FILE, ("path", name))
        assert item is not None, name
        assert item.file == MAIN_FILE
        assert item.annotation is Path
        assert item.default == build(APP_NAME, APP_AUTHOR)


def test_accepts_another_namespace():
    ns = new_namespace()

    returned = declare_config(ns)

    assert returned is ns
    assert get_file(ns, MAIN_FILE) is not None
    assert get_item(ns, MAIN_FILE, ("path", "data")) is not None
    assert get_item(DefaultNamespace, MAIN_FILE, ("path", "data")) is None


def test_accepts_another_file_name():
    declare_config(file="conf/user.ini")

    assert get_file(DefaultNamespace, "conf/user.ini") is not None
    assert get_item(DefaultNamespace, "conf/user.ini", ("path", "cache")) is not None
    assert get_item(DefaultNamespace, MAIN_FILE, ("path", "cache")) is None


# ===========================================================================
# Injected arguments: config file, app metadata, builders table
# ===========================================================================

def test_the_main_file_is_recorded_on_the_namespace():
    """The interpolation default layer follows ``file``."""
    declare_config(file="conf/user.ini")

    assert DefaultNamespace.main_file == "conf/user.ini"


def test_main_file_may_be_set_separately():
    """``main_file`` and ``file`` may differ; both end up registered."""
    declare_config(file="conf/settings.ini", main_file="conf/defaults.ini")

    assert DefaultNamespace.main_file == "conf/defaults.ini"
    assert get_file(DefaultNamespace, "conf/settings.ini").manual is True
    assert get_file(DefaultNamespace, "conf/defaults.ini").manual is True
    # path items stay on ``file``
    assert get_item(DefaultNamespace, "conf/settings.ini", ("path", "cache")) is not None


def test_another_file_name_also_moves_the_interpolation_default_layer(tmp_path, make_ini):
    """``${path.data}`` resolves from the items of whichever file is registered."""
    make_ini("[s]\nport = 1\n", name="conf/user.ini")
    make_ini("[db]\ndata = ${path.data}\n", name="app.ini")
    declare_config(file="conf/user.ini", base=tmp_path)
    cfg = Configue()
    register_file(DefaultNamespace, "app.ini")
    cfg.load(auto_register=True)

    assert get_value(DefaultNamespace, "app.ini", ("db", "data")) == str(
        platform_path.data_dir(APP_NAME, APP_AUTHOR)
    )


def test_a_separate_main_file_is_the_default_layer(tmp_path, make_ini):
    make_ini("[s]\nport = 1\n", name="conf/settings.ini")
    make_ini("[d]\nhost = from-layer\n", name="conf/defaults.ini")
    make_ini("[db]\nhost = ${d:host}\n", name="app.ini")
    declare_config(file="conf/settings.ini", main_file="conf/defaults.ini", base=tmp_path)
    cfg = Configue()
    register_file(DefaultNamespace, "app.ini")
    cfg.load(auto_register=True)

    assert get_value(DefaultNamespace, "app.ini", ("db", "host")) == "from-layer"


def test_app_name_and_author_can_be_passed():
    ns = new_namespace()

    declare_config(ns, app="OtherApp", author="OtherCorp")

    item = get_item(ns, MAIN_FILE, ("path", "data"))
    assert item.default == platform_path.data_dir("OtherApp", "OtherCorp")


def test_builders_table_can_be_passed():
    ns = new_namespace()

    declare_config(ns, builders=(("scratch", lambda app, author: Path("/scratch")),))

    assert get_item(ns, MAIN_FILE, ("path", "scratch")).default == Path("/scratch")
    assert get_item(ns, MAIN_FILE, ("path", "cache")) is None


def test_defaults_still_come_from_the_module_constants():
    ns = new_namespace()

    declare_config(ns)

    assert ns.main_file == MAIN_FILE
    assert get_item(ns, MAIN_FILE, ("path", "data")).default == (
        platform_path.data_dir(APP_NAME, APP_AUTHOR)
    )


def test_is_idempotent_and_keeps_runtime_values():
    declare_config()
    set_value(DefaultNamespace, MAIN_FILE, ("path", "data"), "/custom")

    declare_config()                             # run again

    assert get_value(DefaultNamespace, MAIN_FILE, ("path", "data")) == Path("/custom")


def test_configue_loads_the_registered_file(tmp_path, make_ini):
    make_ini("[s]\na = 1\n", name=MAIN_FILE)
    declare_config(base=tmp_path)
    cfg = Configue()

    assert cfg.load(auto_register=True) == {"default": 1}
    assert get_value(DefaultNamespace, MAIN_FILE, ("s", "a")) == "1"


# ===========================================================================
# Seeded items are the interpolation fallback layer
# ===========================================================================

def test_paths_answer_interpolation_from_another_file(tmp_path, make_ini):
    make_ini("[s]\nport = 1\n", name=MAIN_FILE)
    make_ini("[db]\ndata = ${path.data}\n", name="app.ini")
    declare_config(base=tmp_path)
    cfg = Configue()
    register_file(DefaultNamespace, "app.ini")
    cfg.load(auto_register=True)

    assert get_value(DefaultNamespace, "app.ini", ("db", "data")) == str(
        platform_path.data_dir(APP_NAME, APP_AUTHOR)
    )


def test_a_files_own_item_shadows_the_path_default(tmp_path, make_ini):
    make_ini("[s]\nport = 1\n", name=MAIN_FILE)
    make_ini("[db]\ndata = ${path.data}\n", name="app.ini")
    declare_config(base=tmp_path)
    cfg = Configue()
    register_file(DefaultNamespace, "app.ini")
    register_item(
        DefaultNamespace,
        ConfigItem(path=("path", "data"), file="app.ini", annotation=str, default="/mine"),
    )
    cfg.load(auto_register=True)

    assert get_value(DefaultNamespace, "app.ini", ("db", "data")) == "/mine"


def test_a_user_value_on_the_main_file_wins_over_the_seeded_default(tmp_path, make_ini):
    make_ini("[path]\ndata = /from-file\n[s]\nport = 1\n", name=MAIN_FILE)
    make_ini("[db]\ndata = ${path.data}\n", name="app.ini")
    declare_config(base=tmp_path)
    cfg = Configue()
    register_file(DefaultNamespace, "app.ini")
    cfg.load(auto_register=True)

    assert get_value(DefaultNamespace, "app.ini", ("db", "data")) == "/from-file"


# ===========================================================================
# Total base: the config directory is the global default base, not a ns base
# ===========================================================================

def test_the_total_base_is_the_global_default_base():
    """The 8 paths keep native values; only the global default base moves."""
    declare_config()

    assert DEFAULTS.base_dir == platform_path.config_dir(APP_NAME, APP_AUTHOR)


def test_the_default_namespace_base_is_the_config_dir():
    """The default namespace also carries the config dir as its own base_dir."""
    ns = new_namespace()

    declare_config(ns)

    assert ns.base_dir == platform_path.config_dir(APP_NAME, APP_AUTHOR)
    declare_config()
    assert DefaultNamespace.base_dir == platform_path.config_dir(APP_NAME, APP_AUTHOR)


def test_the_namespace_base_survives_a_retargeted_global_base():
    """The namespace base is its own; the global default cannot carry it away."""
    declare_config()
    set_base_dir("/elsewhere")

    assert base_dir_of(DefaultNamespace) == platform_path.config_dir(
        APP_NAME, APP_AUTHOR
    )


def test_the_config_item_keeps_its_native_value():
    """The total base never rewrites ``path.*``: they stay platform-native."""
    ns = new_namespace()

    declare_config(ns)

    for name, build in PATH_BUILDERS:
        assert get_item(ns, MAIN_FILE, ("path", name)).default == build(
            APP_NAME, APP_AUTHOR
        )


def test_the_total_base_follows_the_builders_table():
    declare_config(builders=(
        ("config", lambda app, author: Path("/cfg")),
        ("data", lambda app, author: Path("/data")),
    ))

    assert DEFAULTS.base_dir == Path("/cfg")
    assert state_namespace().base_dir == platform_path.state_dir(APP_NAME, APP_AUTHOR)


def test_the_total_base_can_be_passed():
    declare_config(base=Path("/somewhere"))

    assert DEFAULTS.base_dir == Path("/somewhere")


def test_a_blank_base_clears_the_global_default():
    declare_config(base="")

    assert DEFAULTS.base_dir is None


def test_the_total_base_resolves_relative_files(tmp_path, make_ini):
    """Relative files resolve via the total base, with no ns base_dir of its own."""
    make_ini("[s]\na = 7\n", name=MAIN_FILE)
    declare_config(base=tmp_path)

    cfg = Configue()                          # no base_dir of its own
    assert cfg.load(auto_register=True) == {"default": 1}   # {name: leaves written}
    assert get_value(DefaultNamespace, MAIN_FILE, ("s", "a")) == "7"


# ===========================================================================
# state namespace: its own base is the platform state directory
# ===========================================================================

def test_the_process_defaults_are_one_resettable_row(tmp_path):
    """Default base and state namespace share ``models.DEFAULTS``; one clear()."""
    declare_config(base=tmp_path)
    first = state_namespace()

    assert DEFAULTS.base_dir == tmp_path
    assert DEFAULTS.state_namespace is first
    assert DEFAULTS.base_dir == tmp_path

    DEFAULTS.clear()

    assert DEFAULTS.base_dir is None
    assert DEFAULTS.state_namespace is None
    assert state_namespace() is not first          # the next access builds one


def test_state_namespace_is_named_and_reused():
    assert STATE_NAMESPACE_NAME == "state"

    first = state_namespace()
    assert state_namespace() is first
    assert first is not DefaultNamespace


def test_the_state_namespace_base_is_the_state_directory():
    declare_config()

    assert state_namespace().base_dir == platform_path.state_dir(APP_NAME, APP_AUTHOR)
    # not the same registry as the default namespace
    assert state_namespace() is not DefaultNamespace


def test_the_state_base_wins_over_the_total_base():
    """The state directory is its own base, unaffected by a retargeted global one."""
    declare_config()
    declare_config(base=Path("/elsewhere"))

    assert base_dir_of(state_namespace()) == platform_path.state_dir(APP_NAME, APP_AUTHOR)
    assert base_dir_of(DefaultNamespace) == Path("/elsewhere")


def test_the_state_namespace_follows_the_builders_table():
    declare_config(builders=(("state", lambda app, author: Path("/st")),))

    assert state_namespace().base_dir == Path("/st")


def test_the_state_namespace_can_be_passed():
    ns = new_namespace()

    declare_config(state=ns)

    assert state_namespace() is ns
    assert ns.base_dir == platform_path.state_dir(APP_NAME, APP_AUTHOR)


def test_the_state_namespace_can_be_forgotten():
    first = state_namespace()

    state_namespace(None)                      # forget the current one

    assert state_namespace() is not first
    assert state_namespace().base_dir is None  # the new one has no base yet


def test_a_loaded_file_of_the_state_namespace_reads_the_state_dir(tmp_path, make_ini):
    """Relative file names of the state namespace resolve under the state dir."""
    make_ini("[w]\nx = 2\n", name="state.ini")
    declare_config(state=new_namespace())
    state_ns = state_namespace()
    state_ns.base_dir = tmp_path             # the real state dir is not writable
    assert load(state_ns, "state.ini", force_file=True, auto_register=True) == 1
    assert get_value(state_ns, "state.ini", ("w", "x")) == "2"


# ===========================================================================
# Full flow: declare items -> register files -> load -> access via configclass
# (sample config files ship in ``tests/test_configue/data/``)
# ===========================================================================

#: Sample config files shipped with the tests.
DATA = Path(__file__).resolve().parent / "data"
APP_INI = "app.ini"
CACHE_JSON = "cache.json"


def declare_general() -> None:
    """Declare the ``[general]`` rows of the packed ``conf.ini`` sample.

    The sample is a *file*; these two rows are the declaration the app made for
    them (`setup_config` does the same through :data:`SHIPPED_ITEMS`), and a read
    only ever fills what a declaration named.
    """
    @configclass(file=MAIN_FILE, path="general")
    class General:
        name: str = ""
        version: str = ""


def test_the_packed_sample_config_is_read_from_the_base_dir():
    """With base at the sample directory, relative file names read from there."""
    declare_config(base=DATA)
    declare_general()

    assert Configue().load() == {"default": 2}          # two leaves of config.ini
    assert get_value(DefaultNamespace, MAIN_FILE, ("general", "name")) == "AlbusWall"


def test_configclass_declare_then_register_then_load_then_access():
    # 1) declare: no file registered yet, so the file row is only implicit
    @configclass(file=APP_INI, path="db")
    class DB:
        host: str = "localhost"
        port: int = 0

    row = get_file(DefaultNamespace, APP_INI)
    assert row is not None
    assert row.manual is False                  # implicit row, from the declaration

    # the factory snapshot is readable at declaration time
    assert (DB.current("host"), DB.current("port")) == ("localhost", 0)

    # 2) register the file: an explicit row is one the facade will load
    declare_config(base=DATA)
    declare_general()
    register_file(DefaultNamespace, APP_INI)
    assert get_file(DefaultNamespace, APP_INI).manual is True

    # 3) load: two leaves from the main file, two from app.ini
    assert Configue().load() == {"default": 4}

    # 4) access through configclass
    db = DB()
    assert (db.host, db.port) == ("127.0.0.1", 5432)      # converted by the annotation
    assert DB.current("port") == 5432
    assert is_loaded(DefaultNamespace, APP_INI, ("db", "host"))

    # current is dict.get semantics, require is the strict form
    assert DB.current("nope") is None
    with pytest.raises(ItemNotRegisteredError):
        DB.require("nope")


def test_configclass_instance_writes_go_to_the_registry():
    declare_config(base=DATA)

    @configclass(file=APP_INI, path="db")
    class DB:
        host: str = "localhost"

    register_file(DefaultNamespace, APP_INI)
    Configue().load()

    DB().host = "example.test"                  # instance write == registry write

    assert DB.current("host") == "example.test"
    assert DB().host == "example.test"          # another instance sees it too


def test_configclass_reads_a_json_file():
    declare_config(base=DATA)
    declare_general()

    @configclass(file=CACHE_JSON, path="cache")
    class Cache:
        ttl: int = 0

    register_file(DefaultNamespace, CACHE_JSON)
    assert Configue().load() == {"default": 3}  # 2 from config.ini + 1 from json
    assert Cache().ttl == 60


def test_identical_duplicate_declaration_shares_one_slot():
    """A second declaration of the same (file, path) reuses the first slot."""
    declare_config(base=DATA)

    @configclass(file=APP_INI, path="db")
    class DB:
        host: str = "localhost"
        port: int = 0

    @configclass(file=APP_INI, path="db")
    class DBView:
        host: str = "localhost"
        port: int = 0

    # a single host row in the registry
    assert [k for k in DefaultNamespace.config_items if k[1] == ("db", "host")]

    # class, instance and registry all share one value
    assert DB.current("host") == DBView.current("host") == "localhost"
    DBView.set_current("host", "shared")
    assert DB.current("host") == "shared"
    DB().port = 99
    assert DBView.current("port") == 99
    assert DBView().port == 99

    # after load both classes see the same file value
    register_file(DefaultNamespace, APP_INI)
    Configue().load()
    assert (DB.current("host"), DBView.current("host")) == ("127.0.0.1", "127.0.0.1")
    assert (DB().port, DBView().port) == (5432, 5432)


# ===========================================================================
# First-start robustness: neither the file nor the directory exists
# ===========================================================================

def test_first_start_without_a_config_file_reports_and_keeps_the_defaults(tmp_path):
    """A missing config file is deferred, not fatal: one report per file, defaults kept."""
    base = tmp_path / "fresh" / "conf"                # the directory is missing too
    declare_config(base=base)

    @configclass(file=MAIN_FILE, path="db")
    class DB:
        port: int = 5432

    failures = []
    assert Configue().load(on_error=lambda *args: failures.append(args)) == {
        "default": 0
    }

    # one report per registered file: the main config and the preferences file
    assert [(label, key) for label, key, _ in failures] == [
        ("default", MAIN_FILE),
        ("default", UI_FILE),
    ]
    assert all(isinstance(exc, FileNotFoundError)     # reported, never raised
               for _, _, exc in failures)
    assert DB.current("port") == 5432                 # factory default still readable


def test_flush_creates_the_config_directory_and_the_file(tmp_path):
    """The first flush creates the directory and the file from nothing."""
    base = tmp_path / "fresh" / "conf"
    declare_config(base=base)

    @configclass(file=MAIN_FILE, path="db")
    class DB:
        port: int = 5432

    DB.set_current("port", 6000)
    failures = []

    assert Configue().flush(on_error=lambda *args: failures.append(args)) == {
        "default": 1
    }
    assert failures == []
    assert (base / MAIN_FILE).read_text(encoding="utf-8") == "[db]\nport = 6000\n"
    assert DB.current("port") == 6000


def test_a_file_written_on_first_start_reads_back(tmp_path):
    """What flush writes is what the next load reads; the file need not pre-exist."""
    declare_config(base=tmp_path / "fresh")

    @configclass(file=MAIN_FILE, path="db")
    class DB:
        port: int = 5432

    DB.set_current("port", "7000")
    Configue().flush()

    assert Configue().reload() == {"default": 1}
    assert DB().port == 7000                          # converted by the annotation


# ===========================================================================
# base_dir contract: a namespace's own base_dir beats the facade default
# ===========================================================================

def test_a_namespace_base_dir_wins_over_the_facade_default(tmp_path):
    """``declare_config(base=...)`` lands on the namespace; ``Configue(base_dir=...)``
    cannot move it. Contract owned by ``Configue.__init__`` and
    ``bootstrap.declare_config``; the isolation of the state namespace rides on it.
    """
    own = tmp_path / "own"
    other = tmp_path / "other"
    declare_config(base=own)

    @configclass(file=MAIN_FILE, path="db")
    class DB:
        port: int = 1

    assert DefaultNamespace.base_dir == own

    DB.set_current("port", 2)
    Configue(base_dir=other).flush()

    assert (own / MAIN_FILE).read_text(encoding="utf-8") == "[db]\nport = 2\n"
    assert not other.exists()                         # the facade default stole nothing
