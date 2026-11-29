# test_container_bootstrap: the two boot phases main.py calls.

"""``registry_config(container)`` decides the environment and registers the
declarations; ``setup_config(container)`` builds the facade, seeds the cache
directory, loads the files and puts the facade in the container.

What these cases pin, in the order the phases guarantee it:

- phase 1 writes :data:`CONFIG_SPEC_KEY` and nothing else is read — no file is
  opened before phase 2;
- the main namespace carries the eight ``path.*`` items as ``Path`` values, the
  configured config file and the configured base dir;
- the cache directory is seeded (template copied, existing file never overwritten)
  *before* the ``cache`` namespace is read;
- a missing ``config.ini`` is a warning, not a failed boot: declared defaults are the
  whole config then;
- the facade's three namespaces are ``default`` / ``cache`` / ``state``, and the two
  container keys ``config`` / ``configue`` are the same object;
- phase 2 refuses to run without phase 1 (a boot-order error, not a guess).
"""

from pathlib import Path

import pytest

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
    get_value,
    registry_config,
    setup_config,
)
from albuswall.configue.bootstrap import CONFIG_FILE_NAME, PATH_BUILDERS
from albuswall.core import Container
from albuswall.core.errors import MissingDependencyError

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

CACHE_FILE = "cache_mate.ini"


@pytest.fixture
def container() -> Container:
    return Container()


# ===========================================================================
# phase 1: registry_config
# ===========================================================================

def test_registry_config_stores_the_spec(container, tmp_path):
    spec = registry_config(container, config_dir=tmp_path)

    assert isinstance(spec, ConfigSpec)
    assert container.require(CONFIG_SPEC_KEY) is spec
    assert spec.config_file == CONFIG_FILE_NAME
    assert spec.cache_file == CACHE_FILE
    # No cache_dir override: the platform directory the ``path.cache`` item holds.
    assert spec.cache_dir == get_value(
        DefaultNamespace, CONFIG_FILE_NAME, ("path", "cache"),
    )


def test_registry_config_registers_the_main_file(container, tmp_path):
    spec = registry_config(container, config_dir=tmp_path)

    row = DefaultNamespace.files[spec.config_file]
    assert row.manual is True                          # only manual rows are read
    assert DefaultNamespace.base_dir == tmp_path


def test_registry_config_seeds_the_eight_path_items(container, tmp_path):
    registry_config(container, config_dir=tmp_path)

    declared = {path for _fid, path in DefaultNamespace.config_items}
    assert {("path", name) for name, _ in PATH_BUILDERS} <= declared

    for name, _build in PATH_BUILDERS:
        value = get_value(DefaultNamespace, CONFIG_FILE_NAME, ("path", name))
        assert isinstance(value, Path), f"{name} should be a Path, got {value!r}"


def test_registry_config_does_not_read_any_file(container, tmp_path):
    (tmp_path / CONFIG_FILE_NAME).write_text("boom =\n", encoding="utf-8")
    spec = registry_config(container, config_dir=tmp_path)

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
    )
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    setup_config(container)

    assert get_value(DefaultNamespace, CONFIG_FILE_NAME, ("log", "level")) == "DEBUG"
    assert DefaultNamespace.files[CONFIG_FILE_NAME].loaded is True


def test_setup_config_survives_a_missing_config(container, tmp_path, caplog):
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)
    with caplog.at_level("WARNING", logger="albuswall.configue.bootstrap"):
        facade = setup_config(container)

    # A fresh install has no config.ini: declared defaults are the whole config.
    assert isinstance(facade, Configue)
    assert DefaultNamespace.files[CONFIG_FILE_NAME].loaded is False
    assert "does not exist yet" in caplog.text


def test_setup_config_flush_is_a_no_op_when_nothing_changed(container, tmp_path):
    config = tmp_path / CONFIG_FILE_NAME
    config.write_text("[log]\nlevel = DEBUG\n", encoding="utf-8")
    registry_config(container, config_dir=tmp_path, cache_dir=tmp_path)

    facade = setup_config(container)
    before = config.read_text(encoding="utf-8")

    assert facade.flush() == {DEFAULT_NAMESPACE_NAME: 0, CACHE_NAMESPACE_NAME: 0,
                              STATE_NAMESPACE_NAME: 0}
    assert config.read_text(encoding="utf-8") == before
