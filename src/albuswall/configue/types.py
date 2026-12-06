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


class _DeletedType:
    """Sentinel: "this entry must not be in the file" — the change set's delete.

    A third answer next to a value and ``MISSING``, because the two say different
    things about the *file*: ``MISSING`` is "there is no value to write", so the
    line on disk is left exactly as it is (a reset row is still a row); this one is
    "the line must go", so the write-back removes the entry — and, for a container
    row, the whole subtree under it. Only a change set
    (:func:`albuswall.configue.registry.iter_dirty`) and the writer protocol
    (:class:`albuswall.configue._writer.events.Patch`) ever carry it; it is never a
    *stored* value, so :func:`albuswall.configue.registry.get_raw` answers
    ``MISSING`` for a deleted row like for any row with no content.
    """

    __slots__ = ()

    def __repr__(self) -> str:
        return "DELETED"


_DELETED: Final = _DeletedType()
DELETED: Final = _DELETED                  # public alias of the same object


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
#:
#: The empty string is the root's *third* spelling, and the one a declaration is
#: most likely to use (``@configclass(file, "")`` means "no section"). A section
#: has no empty name — INI's ``[]`` header, a ``""`` section in another format and
#: the header-less top level are all the same level — so :func:`fold_root` folds
#: it away exactly like ``ROOT_NAME``.
ROOT_NAME: Final = "DEFAULT"


def fold_root(path: NodeKey, root_name: str = ROOT_NAME) -> NodeKey:
    """Fold a leading root spelling away when a key follows it: one node, one spelling.

    ``("DEFAULT", *rest)``, ``("", *rest)`` and ``(*rest)`` name the same node, so
    the tables hold exactly one of them. Formats fold the paths they read;
    :func:`albuswall.configue.loader._item_path_normalizer` folds the ones a
    caller declares, which is what makes a write-back re-read as the same path —
    and what keeps a sectionless declaration from being written back as an
    ``[]`` section instead of joining the file's top level.

    A path that is *only* a root spelling is the root itself (``()``), because an
    empty section name names no section. Only a *leading* component is folded:
    ``("a", "DEFAULT", "b")`` is untouched.
    """
    path = tuple(path)
    if len(path) > 1 and path[0] in (root_name, ""):
        return path[1:]
    if len(path) == 1 and not path[0]:            # a lone "": no section name
        return ROOT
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
