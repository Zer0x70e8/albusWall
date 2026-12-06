# _annotation: a *deferred* annotation's text -> the type it spells.

"""A string annotation is two different things, and only one of them is a name.

:func:`albuswall.configue.resolver.convert` resolves a string target as a **name**:
``"KeyBindings"`` is looked up in the namespace's converter / factory tables, then in
the builtin spelling table (``_NAMED_TARGETS``). That is what makes a forward
reference work — and it is also why ``"str | None"`` used to be dead weight: it names
no converter, so the row could be read as raw text and never written back (the write
path answers ``no converter or factory registered``).

A module with ``from __future__ import annotations`` hands over **every** annotation
as text (PEP 563, and that is still what 3.14 does with the future import), so
``max_concurrency: int | None = None`` — a real ``types.UnionType`` where the future
import is absent — arrives as the string ``"int | None"`` one module over. Two
declarations meaning the same thing then behave differently for no reason but a
header line, which is the bug this module closes: the text is parsed as a *type
expression* and the object the same declaration would have produced without the
``__future__`` import is built, so

    ``"str | None"``         -> ``str | None``
    ``"Optional[bool]"``     -> ``Optional[bool]``
    ``"int | None"``         -> ``int | None``
    ``"Dict[str, int]"``     -> ``dict[str, int]``
    ``"Optional[Dict[str, str]]"`` -> ``Optional[dict[str, str]]``
    ``"Literal['a', 'b']"``  -> ``Literal['a', 'b']``

are ordinary targets again, resolved by the tables :func:`~._convert.convert` already
consults (unions, literals, containers, ``None``), with no second resolution path.

What this deliberately does *not* build
=======================================

A compound expression whose members are not builtin — ``"KeyBindings | None"`` — is
rejected (``None``): ``KeyBindings`` is a name only the *namespace* can serve, it has
no object form here, and constructing a stand-in would put a second resolution path
next to the namespace's own converter / factory tables. Such a spelling keeps the
behaviour it has today (raw text on read, ``ConversionError`` on write), and the
single-name case is already handled by ``convert`` before this module is consulted.

``names`` is passed in rather than imported: the spelling table is
:data:`~._convert._NAMED_TARGETS` (the caller's vocabulary), and this module stays a
pure text-to-object function so "which spellings exist" has one owner.
"""

from __future__ import annotations

import ast
from functools import lru_cache
from typing import Any, Literal, Mapping, Union

__all__ = ["target_of"]

#: Bare names that head a union: ``Optional[X]`` / ``Union[X, Y]`` (``X | Y`` is a
#: ``BinOp`` and needs no name).
_UNION_HEADS: frozenset[str] = frozenset({"Optional", "Union"})
#: Bare names that head a fixed-candidate declaration.
_LITERAL_HEADS: frozenset[str] = frozenset({"Literal"})

#: Container heads that may take type arguments, spelled as ``typing`` / builtin
#: names: written form -> the canonical name in the caller's ``names`` table
#: (``_NAMED_TARGETS``). Anything else parameterized (``Mapping`` / ``Sequence`` /
#: ``OrderedDict`` …) is *not* listed, because no handler converts those origins —
#: building one would only move the failure from here to the dispatcher.
_GENERIC_HEADS: Mapping[str, str] = {
    "list": "list", "List": "list",
    "tuple": "tuple", "Tuple": "tuple",
    "set": "set", "Set": "set",
    "frozenset": "frozenset", "FrozenSet": "frozenset",
    "dict": "dict", "Dict": "dict",
}


def target_of(text: str, names: Mapping[str, Any]) -> Any | None:
    """The type ``text`` spells, or ``None`` when it spells no such expression.

    ``names`` is the spelling table to build members and generic arguments from
    (``{name: type}``: ``"int" -> int``, ``"path" -> pathlib.Path`` …). A text whose
    members are not all in it — a forward reference, an unknown construct, a syntax
    error — answers ``None``, which is the caller's signal to fall back on its own
    name resolution and, failing that, its usual conversion error.

    Pure and namespace-free: it decides *what the text means*, never whether the
    current configuration can serve it.
    """
    node = _ast_of(text)
    if node is None:
        return None
    return _build(node, names)


@lru_cache(maxsize=512)
def _ast_of(text: str) -> ast.expr | None:
    """Parsed annotation text (cached: the same row is read on every reload).

    The cache holds the parse only — never a resolved target — because the *meaning*
    of a name depends on the namespace that serves it, and that changes.
    """
    source = text.strip()
    if not source:
        return None
    try:
        return ast.parse(source, mode="eval").body
    except SyntaxError:
        return None


def _build(node: ast.AST, names: Mapping[str, Any]) -> Any | None:
    """One annotation expression → the type object it denotes (``None`` = can't)."""
    if isinstance(node, (ast.Name, ast.Attribute)):
        return names.get(_node_name(node))
    if isinstance(node, ast.Constant):
        if node.value is None:
            return type(None)
        if node.value is Ellipsis:                  # ``tuple[int, ...]``
            return Ellipsis
        if isinstance(node.value, str):             # old-style: '"int"'
            return target_of(node.value, names)
        return None
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
        return _union((node.left, node.right), names)
    if isinstance(node, ast.Subscript):
        head = _node_name(node.value)
        args = _subscript_args(node)
        if head in _UNION_HEADS:
            # ``Optional[X]`` carries its ``None`` in the head, not in the arguments
            return _union(args, names, optional=head == "Optional")
        if head in _LITERAL_HEADS:
            return _literal(args)
        return _generic(head, args, names)
    return None


def _union(
    nodes: tuple[ast.AST, ...],
    names: Mapping[str, Any],
    *,
    optional: bool = False,
) -> Any | None:
    """``Optional[X]`` / ``Union[X, Y]`` / ``X | Y`` → ``typing.Union`` of the members.

    ``None`` is a member like any other (``type(None)``), which is what makes the
    blank string resolve to ``None`` on read — the same rule the object spelling
    gets. ``optional`` adds it for ``Optional[X]``, where the ``None`` sits in the
    head instead of in an argument.
    """
    members: list[Any] = []
    for node in nodes:
        built = _build(node, names)
        if built is None:
            return None
        members.append(built)
    if optional:
        members.append(type(None))
    if not members:
        return None
    return Union[tuple(members)]      # noqa: UP007 - 运行时构造，不是注解


def _literal(nodes: tuple[ast.AST, ...]) -> Any | None:
    """``Literal['a', 'b']`` → ``typing.Literal`` of the same candidates.

    Only constants build: an expression inside ``Literal`` (``Literal[1 + 1]``) has no
    candidate to compare a converted value with.
    """
    values: list[Any] = []
    for node in nodes:
        if not isinstance(node, ast.Constant):
            return None
        values.append(node.value)
    if not values:
        return None
    return Literal[tuple(values)]


def _generic(
    head: str, args: tuple[ast.AST, ...], names: Mapping[str, Any],
) -> Any | None:
    """``list[T]`` / ``dict[K, V]`` / ``tuple[T, ...]`` → the parameterized type."""
    canonical = _GENERIC_HEADS.get(head)
    if canonical is None:
        return None
    origin = names.get(canonical)
    if origin is None:
        return None
    members: list[Any] = []
    for arg in args:
        built = _build(arg, names)
        if built is None:
            return None
        members.append(built)
    if not members:
        return None
    try:
        return origin[members[0] if len(members) == 1 else tuple(members)]
    except TypeError:              # a construct this origin cannot be given
        return None


def _node_name(node: ast.AST) -> str:
    """``Name`` / ``Attribute`` → its last name (``typing.Optional`` → ``Optional``)."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _subscript_args(node: ast.Subscript) -> tuple[ast.AST, ...]:
    """The arguments of ``X[...]``: ``Optional[int]`` → ``(Name('int'),)``."""
    inner = node.slice
    if isinstance(inner, ast.Tuple):
        return tuple(inner.elts)
    return (inner,)
