# test_public_api: lazy loading and declaration consistency of the public API surface.

"""Three things: ``import albuswall.configue`` imports no submodule (the first access
imports on demand and caches); ``__all__`` / ``_TABLE`` / ``_stub.pyi`` must not drift
apart; and ``from albuswall.configue import *`` yields every public name.
"""

import ast
import inspect
import subprocess
import sys
from pathlib import Path

import pytest

import albuswall.configue as configue


# whole suite: only ``-m full`` selects it (see the root conftest.py)
pytestmark = pytest.mark.full

REPO_ROOT = Path(configue.__file__).resolve().parents[2]
STUB = Path(configue.__file__).resolve().parent / "_stub.pyi"

_ENV = {"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"}


def run_in_subprocess(code: str) -> str:
    """Run a snippet in a clean interpreter, so no other import pollutes ``sys.modules``."""
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT,
        env=_ENV,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _declared_names(path: Path) -> set[str]:
    """Top-level names declared in a pyi/py file."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    names.add(target.id)
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    return names


# ===========================================================================
# lazy loading
# ===========================================================================

def test_import_does_not_eagerly_import_submodules():
    """A record of the current shape, **not a contract**: laziness is an optimization.

    It pins today's behaviour only; a failure means the import strategy changed, not
    that anything broke for callers.
    """
    out = run_in_subprocess(
        "import sys, albuswall.configue as configue;"
        "print(sorted(m for m in sys.modules if m.startswith('albuswall.configue.')))"
    )
    assert out == "[]", f"import configue should only build the name table, got {out}"


def test_first_access_imports_on_demand_and_caches():
    out = run_in_subprocess(
        "import sys, albuswall.configue as configue\n"
        "before = sorted(m for m in sys.modules if m.startswith('albuswall.configue.'))\n"
        "value = configue.DefaultNamespace\n"
        "after = sorted(m for m in sys.modules if m.startswith('albuswall.configue.'))\n"
        "print(before, after, configue.__dict__.get('DefaultNamespace') is value, sep='|')\n"
    )
    before, after, cached = out.split("|")

    assert before == "[]"
    assert "albuswall.configue.registry" in after                  # imported on demand
    assert "albuswall.configue.loader" not in after                # not pulled in
    assert cached == "True"                              # cached in globals


def test_registry_is_the_tables_module():
    """``registry`` is the table module itself: no forwarding shim, no second name."""
    assert configue.registry.DefaultNamespace is configue.DefaultNamespace
    assert configue.registry.register_file is configue.register_file
    assert configue.registry.register_item is configue.register_item
    assert not hasattr(configue, "repo")
    assert "repo" not in configue._TABLE


def test_unknown_attribute_raises():
    with pytest.raises(AttributeError, match="has no attribute"):
        configue.definitely_not_exported


def test_dir_exposes_table():
    listed = set(dir(configue))
    assert set(configue.__all__) <= listed
    assert {"registry", "models", "types", "exceptions"} <= listed


def test_every_public_name_resolves():
    """Every entry of ``__all__`` and ``_TABLE`` resolves to a real object."""
    missing = [name for name in configue.__all__ if getattr(configue, name, None) is None]
    assert missing == []

    for name, (module, attr) in configue._TABLE.items():
        imported = __import__(f"albuswall.configue.{module}", fromlist=["_"])
        target = imported if attr is None else getattr(imported, attr)
        assert target is not None, f"{name} -> {module}.{attr} does not resolve"


def test_star_import_works():
    namespace: dict = {}
    exec("from albuswall.configue import *", namespace)
    assert set(configue.__all__) <= set(namespace)


def test_internal_packages_are_private():
    """The reader package stays at ``albuswall.configue._reader``; the facade hides it."""
    assert not hasattr(configue, "reader")
    assert "reader" not in configue._TABLE


# ===========================================================================
# declaration consistency (__all__ / _TABLE / the stub must not drift)
# ===========================================================================

def test_all_is_subset_of_table():
    assert set(configue.__all__) <= set(configue._TABLE)


def test_stub_declares_every_public_name():
    missing = sorted(set(configue.__all__) - _declared_names(STUB))
    assert missing == [], f"the stub is missing: {missing}"


def test_type_checking_branch_covers_public_api():
    tree = ast.parse(Path(configue.__file__).read_text(encoding="utf-8"))
    type_names: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for sub in node.body:
                if isinstance(sub, ast.ImportFrom):
                    type_names |= {alias.name for alias in sub.names}
            break
    assert set(configue.__all__) <= type_names, (
        f"the TYPE_CHECKING branch is missing: {sorted(set(configue.__all__) - type_names)}"
    )


def test_stub_declares_nothing_the_package_does_not_export():
    """The other direction of ``test_stub_declares_every_public_name``.

    A name only the stub knows is worse than a missing one: a type checker accepts
    it while ``albuswall.configue.<name>`` raises ``AttributeError`` at runtime. The
    two lists must be the same set, so a name that stops being public leaves the
    stub in the same commit.
    """
    extra = sorted(_declared_names(STUB) - set(configue.__all__))
    assert extra == [], f"the stub declares names that are not exported: {extra}"


def test_stub_signatures_match_the_implementation():
    """Every stub callable agrees with the real one on its parameter names.

    Types stay the stub's own business; the *names* are the contract, because a
    keyword argument a caller passes has to exist. A drifted stub is a false
    promise to every type checker reading it.
    """
    def stub_params(fn: ast.FunctionDef) -> list[str]:
        args = fn.args
        names = [p.arg for p in (*args.posonlyargs, *args.args)]
        if args.vararg:
            names.append(f"*{args.vararg.arg}")
        names.extend(p.arg for p in args.kwonlyargs)
        if args.kwarg:
            names.append(f"**{args.kwarg.arg}")
        return [n for n in names if n not in ("self", "cls")]

    def real_params(obj) -> list[str]:
        names = []
        for p in inspect.signature(obj).parameters.values():
            if p.name in ("self", "cls"):
                continue
            if p.kind is p.VAR_POSITIONAL:
                names.append(f"*{p.name}")
            elif p.kind is p.VAR_KEYWORD:
                names.append(f"**{p.name}")
            else:
                names.append(p.name)
        return names

    stub_tree = ast.parse(STUB.read_text(encoding="utf-8"))
    drifted: list[str] = []
    for node in stub_tree.body:
        if isinstance(node, ast.FunctionDef):
            targets = [(node.name, node)]
        elif isinstance(node, ast.ClassDef):
            targets = [(f"{node.name}.{sub.name}", sub) for sub in node.body
                       if isinstance(sub, ast.FunctionDef)]
        else:
            continue
        for dotted, fn in targets:
            obj = configue
            for part in dotted.split("."):
                obj = getattr(obj, part, None)
                if obj is None:
                    break
            if obj is None or not callable(obj):
                continue
            expected, actual = stub_params(fn), real_params(obj)
            if expected != actual:
                drifted.append(f"{dotted}: stub={expected} real={actual}")
    assert drifted == [], "stub signatures drifted from the code:\n" + "\n".join(drifted)

