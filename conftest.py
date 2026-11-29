# conftest: the two test dimensions (orthogonal) and the default selection.

"""Dimension one, *scope*, is decided by whether the command line names a subpackage
directory; dimension two, *layer*, by ``-m``:

============================  ====================================  =========================
                              project level (``tests/`` top)        subpackage level (``tests/<pkg>/``)
============================  ====================================  =========================
no ``-m`` (default)           only the project's own bootstrap       that subpackage's bootstrap
``-m bootstrap``              project + subpackages' bootstrap       that subpackage's bootstrap
``-m full``                   project + subpackages, everything      that subpackage, everything
named file / node             exactly what was named                 exactly what was named
============================  ====================================  =========================

So:

- ``pytest``                             → project smoke (collects ``tests/`` top level only)
- ``pytest -m bootstrap``                → whole-project smoke: subpackage bootstraps included
- ``pytest tests/test_configue``         → one subpackage: its bootstrap layer
- ``pytest tests/test_configue -m full`` → that subpackage, everything

A "subpackage test directory" is a directory under ``tests/`` that has an
``__init__.py`` (``tests/test_configue``); any other directory is project level.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent
TESTS_ROOT = REPO_ROOT / "tests"
#: src 布局：包本体在 ``src/albuswall``，所以测试的 import 根是 ``src`` 而不是仓库根。
SRC_ROOT = REPO_ROOT / "src"


def _ensure_repo_root_on_path() -> None:
    """Make ``import albuswall.configue`` work from any cwd."""
    root = str(SRC_ROOT)
    if root not in sys.path:
        sys.path.insert(0, root)


_ensure_repo_root_on_path()


def _args(config) -> list[str]:
    """Non-option command-line arguments (paths / node ids)."""
    return [arg for arg in config.invocation_params.args if arg and not arg.startswith("-")]


def _named_items(config) -> bool:
    """Whether the command line names a specific test file / node."""
    return any("::" in arg or arg.endswith(".py") for arg in _args(config))


def _project_scope(config) -> bool:
    """Whether the command line points at the project only (no subpackage dir)."""
    for arg in _args(config):
        if "::" in arg or arg.endswith(".py"):
            continue
        path = Path(arg).resolve()
        if path != TESTS_ROOT and TESTS_ROOT in path.parents:
            return False                     # a subdirectory of tests/ was named
    return True


def _subpackage_dir(item) -> Path | None:
    """The test's subpackage directory (``tests/<pkg>``); None for project level."""
    path = Path(getattr(item, "path", None) or item.fspath)
    try:
        rel = path.relative_to(TESTS_ROOT)
    except ValueError:
        return None
    if len(rel.parts) < 2:                   # tests/xxx.py: project level
        return None
    candidate = TESTS_ROOT / rel.parts[0]
    return candidate if (candidate / "__init__.py").exists() else None


def pytest_collection_modifyitems(config, items):
    """Trim by scope x layer: keep only the ``bootstrap`` layer of the given scope."""
    if config.getoption("markexpr", "") or config.getoption("keyword", ""):
        return                               # -m / -k is the user's own choice
    if _named_items(config):
        return                               # named: run exactly that

    with_subpackages = not _project_scope(config)
    kept = [
        item
        for item in items
        if "bootstrap" in item.keywords
        and (with_subpackages or _subpackage_dir(item) is None)
    ]
    deselected = [item for item in items if item not in kept]
    if deselected:
        config.hook.pytest_deselected(items=deselected)
    items[:] = kept
