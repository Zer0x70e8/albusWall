# test_container_bootstrap: the two boot phases main.py calls.

"""``registry_config(container)`` decides the environment and registers the
declarations; ``setup_config(container)`` builds the facade, seeds the cache
directory, loads the files and puts the facade in the container.

What these cases pin, in the order the phases guarantee it:

- phase 1 writes :data:`CONFIG_SPEC_KEY` and nothing else is read — no file is
  opened before phase 2;
- the main namespace carries the eight ``path.*`` items as ``Path`` values, the
  configured config file and the configured base dir;
- phase 1 seeds both directories: with no ``resource.version`` marker it copies the
  shipped ``config.ini`` / ``ui.ini`` / ``log_config.ini`` and the cache template in,
  never overwriting a file that is already there, then writes the marker; a marker
  naming an **older** resource version tops the directory up (only the files that
  version did not have), a marker naming the current one copies nothing;
- a file deleted *after* phase 1 is a warning, not a failed boot;
- phase 2 moves the ``[ui]`` rows an old ``config.ini`` still carries into the
  preferences file (``adopt_legacy_ui_rows``);
- the facade's three namespaces are ``default`` / ``cache`` / ``state``, and the two
  container keys ``config`` / ``configue`` are the same object;
- phase 2 refuses to run without phase 1 (a boot-order error, not a guess).
"""

from pathlib import Path

import pytest

from albuswall.__about__ import __config_resource_version__, __ui_config_file_name__
from albuswall.configue import (
    CACHE_NAMESPACE_NAME,
    CONFIG_KEY,
    CONFIG_SPEC_KEY,
    CONFIGUE_KEY,
    DEFAULT_NAMESPACE_NAME,
    STATE_NAMESPACE_NAME,
    ConfigSpec,
    Configue,
    DefaultNamespace,
    configclass,
    get_value,
    registry_config,
    setup_config,
)
from albuswall.configue.bootstrap import CONFIG_FILE_NAME, PATH_BUILDERS
from albuswall.core import Container
from albuswall.core.errors import MissingDependencyError
from albuswall.infrastructure.seed import RESOURCE_MARKER
from albuswall.log.bootstrap import LOG_CONFIG_FILE_NAME, LOG_SECTION

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

CACHE_FILE = "cache_mate.ini"


@pytest.fixture
def container() -> Container:
    return Container()


# ===========================================================================
# phase 1: registry_config
# ===========================================================================

def test_registry_config_stores_the_spec(container, tmp_path):
    spec = registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    assert isinstance(spec, ConfigSpec)
    assert container.require(CONFIG_SPEC_KEY) is spec
    assert spec.config_file == CONFIG_FILE_NAME
    assert spec.cache_file == CACHE_FILE
    assert spec.cache_dir == tmp_path                   # the override, not the platform one
    # The ``path.cache`` item still holds the platform directory: the override moves
    # the cache namespace's base dir, not the declarative value.
    assert get_value(DefaultNamespace, CONFIG_FILE_NAME, ("path", "cache")) != tmp_path


def test_registry_config_registers_the_main_file(container, tmp_path):
    spec = registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    row = DefaultNamespace.files[spec.config_file]
    assert row.manual is True                          # only manual rows are read
    assert DefaultNamespace.base_dir == tmp_path


def test_registry_config_seeds_the_eight_path_items(container, tmp_path):
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    declared = {path for _fid, path in DefaultNamespace.config_items}
    assert {("path", name) for name, _ in PATH_BUILDERS} <= declared

    for name, _build in PATH_BUILDERS:
        value = get_value(DefaultNamespace, CONFIG_FILE_NAME, ("path", name))
        assert isinstance(value, Path), f"{name} should be a Path, got {value!r}"


def test_registry_config_does_not_read_any_file(container, tmp_path):
    (tmp_path / CONFIG_FILE_NAME).write_text("boom =\n", encoding="utf-8")
    spec = registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    # Nothing was loaded: the count is what phase 2 would report, not phase 1.
    assert DefaultNamespace.item_states == {}
    assert spec.cache_namespace.files[spec.cache_file].loaded is False


def test_registry_config_registers_the_cache_namespace(container, tmp_path):
    spec = registry_config(container, config_dir=tmp_path, cache_dir=tmp_path / "cache")

    assert list(spec.cache_namespace.files) == [CACHE_FILE]
    assert spec.cache_namespace.base_dir == tmp_path / "cache"
    assert spec.cache_namespace is not DefaultNamespace


def test_registry_config_accepts_overrides(container, tmp_path):
    spec = registry_config(
        container,
        config_file_name="settings.ini",
        cache_file_name="cache.ini",
        config_dir=tmp_path,
        cache_dir=tmp_path,
    )

    assert spec.config_file == "settings.ini"
    assert spec.cache_file == "cache.ini"
    assert "settings.ini" in DefaultNamespace.files
    assert DefaultNamespace.main_file == "settings.ini"


# ===========================================================================
# phase 2: setup_config
# ===========================================================================

def test_setup_config_needs_phase_one(container):
    with pytest.raises(MissingDependencyError):
        setup_config(container)


def test_setup_config_builds_the_facade(container, tmp_path):
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    facade = setup_config(container)

    assert isinstance(facade, Configue)
    assert set(facade.namespaces) == {
        DEFAULT_NAMESPACE_NAME, CACHE_NAMESPACE_NAME, STATE_NAMESPACE_NAME,
    }
    assert facade.get_namespace(DEFAULT_NAMESPACE_NAME) is DefaultNamespace
    assert container.require(CONFIG_KEY) is facade
    assert container.require(CONFIGUE_KEY) is facade


def test_setup_config_seeds_then_reads_the_cache_file(container, tmp_path):
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    facade = setup_config(container)

    assert (tmp_path / CACHE_FILE).is_file()           # the shipped template
    row = facade.get_namespace(CACHE_NAMESPACE_NAME).files[CACHE_FILE]
    assert row.loaded is True


def test_setup_config_loads_the_user_config(container, tmp_path):
    (tmp_path / CONFIG_FILE_NAME).write_text(
        "[log]\nlevel = DEBUG\n", encoding="utf-8",
    )  # seeding leaves it alone

    # The row is a declaration, as in a real boot: ``albuswall.log.bootstrap``
    # declares ``[log]`` at import time, and the namespace fixture emptied the
    # table since, so the app's own declaration is made again here.
    @configclass(CONFIG_FILE_NAME, (LOG_SECTION,))
    class LogRows:
        level: str | None = None

    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    setup_config(container)

    assert get_value(DefaultNamespace, CONFIG_FILE_NAME, ("log", "level")) == "DEBUG"
    assert DefaultNamespace.files[CONFIG_FILE_NAME].loaded is True


def test_registry_config_seeds_the_shipped_config(container, tmp_path):
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    # A fresh install: the shipped defaults are copied in, so the first read has
    # something to read (behaviour is unchanged from the template, not empty).
    for name in (CONFIG_FILE_NAME, __ui_config_file_name__, LOG_CONFIG_FILE_NAME):
        seeded = tmp_path / name
        assert seeded.is_file(), f"{name} was not seeded"
        assert "albuswall" in seeded.read_text(encoding="utf-8")

    # ...and the marker records which config *resource* version seeded the dir.
    assert (tmp_path / RESOURCE_MARKER).read_text(encoding="utf-8").strip() == (
        __config_resource_version__
    )


def test_registry_config_never_overwrites_an_existing_file(container, tmp_path):
    mine = tmp_path / CONFIG_FILE_NAME
    mine.write_text("[log]\nlevel = DEBUG\n", encoding="utf-8")
    prefs = tmp_path / __ui_config_file_name__
    prefs.write_text("[ui]\ntheme = nord\n", encoding="utf-8")
    (tmp_path / LOG_CONFIG_FILE_NAME).write_text("# mine\n", encoding="utf-8")

    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    assert mine.read_text(encoding="utf-8") == "[log]\nlevel = DEBUG\n"
    assert (tmp_path / LOG_CONFIG_FILE_NAME).read_text(encoding="utf-8") == "# mine\n"
    assert prefs.read_text(encoding="utf-8") == "[ui]\ntheme = nord\n"
    assert (tmp_path / RESOURCE_MARKER).is_file()


def test_registry_config_does_not_seed_a_marked_directory(container, tmp_path):
    (tmp_path / RESOURCE_MARKER).write_text(
        f"{__config_resource_version__}\n", encoding="utf-8",
    )

    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    # The marker names the *current* resource version, so this directory is
    # complete: nothing is copied, not even a file that is missing now (a user who
    # deleted one meant it).
    assert not (tmp_path / CONFIG_FILE_NAME).exists()
    assert not (tmp_path / __ui_config_file_name__).exists()
    assert not (tmp_path / LOG_CONFIG_FILE_NAME).exists()


def test_registry_config_tops_up_a_directory_seeded_by_an_older_version(
        container, tmp_path,
):
    # 旧版本播种的目录：主配置和日志结构都在，``ui.ini`` 那一版还没有。
    old_config = tmp_path / CONFIG_FILE_NAME
    old_config.write_text("[ui]\nlanguage = zh_CN\n", encoding="utf-8")
    (tmp_path / LOG_CONFIG_FILE_NAME).write_text("# mine\n", encoding="utf-8")
    (tmp_path / RESOURCE_MARKER).write_text("1\n", encoding="utf-8")

    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    # 缺失的文件补上了……
    prefs = tmp_path / __ui_config_file_name__
    assert prefs.is_file()
    assert "[ui]" in prefs.read_text(encoding="utf-8")
    # ……已有的文件一个字节都没动……
    assert old_config.read_text(encoding="utf-8") == "[ui]\nlanguage = zh_CN\n"
    assert (tmp_path / LOG_CONFIG_FILE_NAME).read_text(encoding="utf-8") == "# mine\n"
    # ……标识文件刷成当前版本，于是下一次启动不再补。
    assert (tmp_path / RESOURCE_MARKER).read_text(encoding="utf-8").strip() == (
        __config_resource_version__
    )


def test_registry_config_is_idempotent_after_a_top_up(container, tmp_path):
    (tmp_path / RESOURCE_MARKER).write_text("1\n", encoding="utf-8")

    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    before = {p.name: p.read_text(encoding="utf-8") for p in tmp_path.iterdir()
              if p.is_file()}

    registry_config(Container(), config_dir=tmp_path, cache_dir=tmp_path)
    assert {p.name: p.read_text(encoding="utf-8") for p in tmp_path.iterdir()
            if p.is_file()} == before


def test_setup_config_warns_when_the_file_disappeared(container, tmp_path, caplog):
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    # Deleted between the phases: seeding already ran, so this is the reporter's case.
    (tmp_path / CONFIG_FILE_NAME).unlink()

    with caplog.at_level("WARNING", logger="albuswall.configue.configue"):
        facade = setup_config(container)

    assert isinstance(facade, Configue)
    assert DefaultNamespace.files[CONFIG_FILE_NAME].loaded is False
    assert "does not exist yet" in caplog.text
    # 缺文件是警告，不是错误：没有 traceback 要打给人看。
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_setup_config_flush_is_a_no_op_when_nothing_changed(container, tmp_path):
    config = tmp_path / CONFIG_FILE_NAME
    config.write_text("[log]\nlevel = DEBUG\n", encoding="utf-8")
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    facade = setup_config(container)
    before = config.read_text(encoding="utf-8")

    assert facade.flush() == {DEFAULT_NAMESPACE_NAME: 0, CACHE_NAMESPACE_NAME: 0,
                              STATE_NAMESPACE_NAME: 0}
    assert config.read_text(encoding="utf-8") == before
