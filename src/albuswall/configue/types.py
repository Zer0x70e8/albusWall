# types: single definition site for aliases, sentinels and the root-name rule.

from __future__ import annotations

from pathlib import Path
from typing import Callable, Final, Iterable, TypeAlias


class _MissingType:
    """Sentinel: "no value", distinct from ``None``."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "MISSING"


_MISSING: Final = _MissingType()
MISSING: Final = _MISSING                  # public alias of the same object


class _NoArgumentType:
    """Sentinel: the caller passed **no argument at all**.

    A third answer next to a value and ``None``, because ``None`` is a real
    argument at some call sites (``state_namespace(None)`` clears the state
    namespace, ``resolve_path(..., default_base=None)`` means "no default
    base"). Deliberately not :data:`MISSING`, which is a *public* answer
    meaning "this row has no value".
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "NOT_GIVEN"


#: "no argument given"; every keyword-parameter sentinel is this one object.
_NOT_GIVEN: Final = _NoArgumentType()


NodeKey: TypeAlias = tuple[str, ...]       # one file's path; ``ROOT`` is its top level
ItemKey: TypeAlias = tuple[int, NodeKey]   # (file_id, path), same as registry keys
ConfigFile: TypeAlias = Path | str
Source: TypeAlias = str | Path | Iterable[str]   # anything a reader accepts
LeafPredicate: TypeAlias = Callable[[NodeKey], bool]   # expansion boundary

ROOT: Final[NodeKey] = ()

#: The root section's *other* spelling: a format with sections may write the
#: file's header-less top level as an explicit section too (INI's ``[DEFAULT]``),
#: so ``("DEFAULT", "db")`` is the section ``[DEFAULT.db]``. A lone ``"DEFAULT"``
#: is a key, not a section — a value needs a key, and that is what makes
#: :func:`fold_root` a spelling rule instead of a name grab.
ROOT_NAME: Final = "DEFAULT"


def fold_root(path: NodeKey, root_name: str = ROOT_NAME) -> NodeKey:
    """Fold a leading root name away when a key follows it: one place, one spelling.

    ``("DEFAULT", *rest)`` and ``(*rest)`` name the same node, so the tables hold
    exactly one of them. Formats fold the paths they read;
    :func:`albuswall.configue.loader._item_path_normalizer` folds the ones a
    caller declares, which is what makes a write-back re-read as the same path.
    Only a *leading* component is folded: ``("a", "DEFAULT", "b")`` is untouched.
    """
    if len(path) > 1 and path[0] == root_name:
        return path[1:]
    return path


#: Default main config file: :func:`albuswall.configue.bootstrap.declare_config`
#: registers it and seeds its built-in ``path.*`` items. Its items are the
#: namespace-wide ``${name}`` fallback layer, so the "default table" is just that
#: file's items table. Only a fallback: a namespace may name its own
#: (``Namespace.main_file``), which :func:`albuswall.configue.registry.get_value`
#: reads first.
MAIN_FILE: Final = "config.ini"


def node_key(path: str | Iterable[str], sep: str | None = None) -> NodeKey:
    """Coerce to NodeKey; ``sep=None`` keeps a bare str as one node."""
    if not isinstance(path, str):
        return tuple(path)
    if sep is None:
        return (path,)
    return tuple(part for part in path.split(sep) if part)
