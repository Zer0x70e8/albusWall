# conftest: fixtures shared by every package's tests.

"""- ``DefaultNamespace`` is a global singleton: cleared before and after each case
  (``clean_default_namespace``);
- the process-wide defaults are one object, ``models.DEFAULTS`` (default base dir plus
  the state namespace), reset by one ``clear()`` (``clean_process_defaults``);
- a library's own base dir (``DefaultNamespace.base_dir``) is library state and is
  reset separately;
- use the ``ns`` fixture for "another library" (a one-off Namespace with ``"f"``
  already registered);
- the format tables (``READERS`` / ``SUFFIXES`` / ``WRITERS``) are process state too:
  a case that installs a parse type puts them back with ``restore_formats``;
- use ``make_ini`` / ``make_json`` for temp config files (under each tmp_path); the
  sample configs shipped with the tests live in each test folder's ``data/``.
"""

import json

import pytest

from albuswall.configue import DefaultNamespace, Namespace, new_namespace, register_file


@pytest.fixture(autouse=True)
def clean_default_namespace():
    """The global default library must be clean between cases, id sequence included."""
    DefaultNamespace.clear()
    yield
    DefaultNamespace.clear()


@pytest.fixture(autouse=True)
def clean_process_defaults():
    """The process-wide defaults are a declared object: one ``clear()`` resets them."""
    from albuswall.configue.models import DEFAULTS

    DEFAULTS.clear()
    yield
    DEFAULTS.clear()


@pytest.fixture(autouse=True)
def clean_bases():
    """The default library's own ``base_dir`` is library state; reset between cases."""
    DefaultNamespace.base_dir = None
    yield
    DefaultNamespace.base_dir = None


@pytest.fixture
def ns() -> Namespace:
    """An independent library with file ``"f"`` already registered."""
    namespace = new_namespace()
    register_file(namespace, "f")
    return namespace


@pytest.fixture
def default_f() -> Namespace:
    """The default library with file ``"f"`` registered."""
    register_file(DefaultNamespace, "f")
    return DefaultNamespace


@pytest.fixture
def restore_formats():
    """``READERS`` / ``SUFFIXES`` / ``WRITERS`` are module-level: reset per case.

    A parse type is registered by name in tables the process shares, so one case's
    plugin row would otherwise be an earlier format for the next one — and the
    suffix index would point at a reader that case never installed.
    """
    from albuswall.configue import loader as loader_module
    from albuswall.configue import writer as writer_module

    readers = dict(loader_module.READERS)
    suffixes = dict(loader_module.SUFFIXES)
    writers = dict(writer_module.WRITERS)
    yield
    loader_module.READERS.clear()
    loader_module.READERS.update(readers)
    loader_module.SUFFIXES.clear()
    loader_module.SUFFIXES.update(suffixes)
    writer_module.WRITERS.clear()
    writer_module.WRITERS.update(writers)


@pytest.fixture
def make_ini(tmp_path):
    """Write an INI file and return its path; ``name`` drives format detection."""

    def _make(text: str, name: str = "app.ini"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    return _make


@pytest.fixture
def make_json(tmp_path):
    """Write a JSON file and return its path; ``name`` drives format detection."""

    def _make(data, name: str = "app.json"):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    return _make
