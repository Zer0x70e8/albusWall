# _convert: an (already interpolated) value -> the target type or factory product.

"""Registry-style public face: every entry point takes the namespace first and
touches nothing else. The vocabulary (target -> converter, name -> factory) is
*namespace* state, read here only through the private accessor ``_served``, so two
libraries never see each other's tables.

Dispatch inside ``_convert`` is two ordered tables, not a cascade of ifs:
``_HANDLERS`` keyed by a typing origin or a bare type, then ``_FALLBACK_HANDLERS``
rows keyed by the target *kind*, whose order is the precedence. Adding a target kind
is one row in the second table. ``BUILTIN_CONVERTERS`` is a read-only template a fresh
namespace copies.

A string target is a name first (a converter, a factory, a builtin spelling) and a
**type expression** last: ``from __future__ import annotations`` hands every
annotation over as text, so ``"int | None"`` has to mean ``int | None``. The
expression is built by :mod:`._annotation` — see there for what it will and will not
spell.
"""

from __future__ import annotations

import inspect
import json
import types
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType
from typing import (
    Any,
    Callable,
    Literal,
    Mapping,
    Union,
    get_args,
    get_origin,
)

from ..exceptions import ConfigueError, ConversionError, FactoryError
from ..types import _MISSING
from ._annotation import target_of

__all__ = [
    "BUILTIN_CONVERTERS",
    "convert",
    "register_converter",
    "register_factory",
    "unregister_converter",
    "unregister_factory",
]

#: A converter: raw value in, converted value out.
Converter = Callable[[Any], Any]

#: A factory: builds the final value, from the raw value or from nothing.
Factory = Callable[..., Any]

#: One row of the handler table: (namespace, value, target, separator, *,
#: text_only) -> value. ``text_only`` says the walk is inside a container.
Handler = Callable[..., Any]

#: Container values: the shapes whose *elements* may still be text (INI writes
#: text into every leaf; JSON writes native values, which convert to themselves).
_CONTAINER_TYPES = (dict, list, tuple, set, frozenset)

#: Union origins: ``dict | None`` is not spelled ``typing.Union``.
_UNION_ORIGINS = (Union,) + (
    (types.UnionType,) if hasattr(types, "UnionType") else ()
)

#: ``True`` spellings for bool targets; anything else must be listed as False's
#: twin, so a typo cannot silently become a boolean.
_TRUTHY = frozenset({"1", "true", "t", "yes", "y", "on"})
_FALSY = frozenset({"0", "false", "f", "no", "n", "off", ""})
_NONE_WORDS = frozenset({"", "none", "null", "~"})


# ── built-in converters ──────────────────────────────────────────────────

def _to_bool(value: Any) -> bool:
    """Config-friendly boolean: true/1/yes/on, false/0/no/off/empty."""
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in _TRUTHY:
        return True
    if text in _FALSY:
        return False
    raise ValueError(f"not a boolean spelling: {value!r}")


def _to_bytes(value: Any) -> bytes:
    """Text is UTF-8 encoded; a byte-holding sequence is wrapped."""
    return value.encode("utf-8") if isinstance(value, str) else bytes(value)


def _to_none(value: Any) -> None:
    """Blank / none / null / ``~`` mean None (Optional's empty case)."""
    if value is None or str(value).strip().lower() in _NONE_WORDS:
        return None
    raise ValueError(f"not an empty value: {value!r}")


def _is_empty_spelling(value: Any) -> bool:
    """Whether ``value`` says "not set": ``None`` or one of :data:`_NONE_WORDS`.

    The readable half of :func:`_to_none`, for the union handler: it has to know
    *before* a member converts whether the value is the empty case.
    """
    return value is None or (
        isinstance(value, str) and value.strip().lower() in _NONE_WORDS
    )


#: target -> converter, the set a new namespace starts from. Read-only: a
#: namespace copies it, and ``register_converter`` writes to that copy, so this
#: module keeps no state of its own.
BUILTIN_CONVERTERS: Mapping[Any, Converter] = MappingProxyType({
    str: str,
    int: int,
    float: float,
    complex: complex,
    bool: _to_bool,
    bytes: _to_bytes,
    Decimal: Decimal,
    Path: Path,
    type(None): _to_none,
})

#: String spellings of built-in targets, resolved only after a namespace
#: converter / factory of the same name has had its chance.
_NAMED_TARGETS: Mapping[str, Any] = MappingProxyType({
    "str": str,
    "int": int,
    "float": float,
    "complex": complex,
    "bool": bool,
    "bytes": bytes,
    "decimal": Decimal,
    "path": Path,
    "none": type(None),
    "list": list,
    "tuple": tuple,
    "set": set,
    "frozenset": frozenset,
    "dict": dict,
})


# ── namespace accessors: the only way this module reads library state ────

def _require_namespace(namespace: Any) -> None:
    """Reject anything that does not carry the two tables."""
    if getattr(namespace, "converters", None) is None or (
        getattr(namespace, "factories", None) is None
    ):
        raise TypeError(
            "expected a configue Namespace, got "
            f"{type(namespace).__name__}"
        )


def _served(namespace: Any, key: Any) -> tuple[Converter | None, Factory | None]:
    """What this namespace registers for ``key``: ``(converter, factory)``.

    The single lookup implementation: no caller has to know that a converter is keyed
    by target while a factory is keyed by name.
    """
    return namespace.converters.get(key), namespace.factories.get(key)


def _serves_name(namespace: Any, key: str) -> bool:
    """Whether ``key`` is a target *name* this namespace (or a builtin) answers."""
    if key in _NAMED_TARGETS:
        return True
    converter, factory = _served(namespace, key)
    return converter is not None or factory is not None


def _expression_target(key: str) -> Any:
    """A deferred annotation's text → the type it spells; ``None`` when it is no such
    expression (a forward reference, an unknown construct — see ``_annotation``)."""
    return target_of(key, _NAMED_TARGETS)


def _resolved_target(target: Any) -> Any:
    """A string target → the type it spells; anything else is already a target."""
    if not isinstance(target, str):
        return target
    expression = _expression_target(target)
    return target if expression is None else expression


def _serves_key(namespace: Any, key: str) -> bool:
    """Whether this namespace can resolve ``key`` as a string target.

    Exactly the string keys :func:`convert` accepts, so a caller holding an annotation
    *string* can tell a real target from an unresolved forward reference: a name this
    namespace (or the builtin spellings) serves — or a **deferred type expression**
    built out of those names, which ``from __future__ import annotations`` makes the
    normal case (``"int | None"`` / ``"Dict[str, int]"`` / ``"Optional[bool]"``).
    """
    return _serves_name(namespace, key) or _expression_target(key) is not None


# ── registration: writes go to the namespace, never to this module ───────

def register_converter(namespace: Any, target: Any, converter: Converter) -> None:
    """Add or replace a converter of ``namespace``; ``target`` is a type or a name.

    The converter receives the raw value (usually the interpolated string) and returns
    the converted one. Its exceptions become
    :class:`~albuswall.configue.exceptions.ConversionError`, unless they already are a
    ``ConfigueError``::

        register_converter(ns, datetime.date, datetime.date.fromisoformat)
        convert(ns, "2024-05-01", datetime.date)     # -> date(2024, 5, 1)
    """
    if not callable(converter):
        raise TypeError(f"converter must be callable, got {type(converter).__name__}")
    _require_namespace(namespace)
    namespace.converters[target] = converter


def register_factory(namespace: Any, name: str, factory: Factory) -> None:
    """Add or replace a factory of ``namespace`` under ``name``.

    A factory builds the final value from the raw one — ``factory(value)`` — or from
    nothing when it takes no arguments::

        register_factory(ns, "session", lambda: uuid.uuid4())
        convert(ns, "ignored", "session")            # -> a fresh UUID

    configue's own vocabulary, not a dataclass concept: reached by *name* at
    resolution time, while ``field(default_factory=...)`` wants a callable.
    """
    if not isinstance(name, str) or not name.strip():
        raise TypeError("factory name must be a non-blank str")
    if not callable(factory):
        raise TypeError(f"factory must be callable, got {type(factory).__name__}")
    _require_namespace(namespace)
    namespace.factories[name] = factory


def unregister_converter(namespace: Any, target: Any) -> bool:
    """Drop this namespace's converter for ``target``; returns whether it changed.

    The twin of :func:`register_converter`, and the undo a plugin needs: this table
    belongs to the namespace, so nothing outside the caller's own ``setup`` can put
    a row back. Removing a row the builtin template serves does **not** leave a
    hole — the builtin converter is restored, because a namespace's table is a
    *copy* of :data:`BUILTIN_CONVERTERS` and "unregister" means "serve what a fresh
    namespace serves", not "forget how to read an ``int``"::

        register_converter(ns, int, lambda value: 42)
        convert(ns, "5", int)                # -> 42
        unregister_converter(ns, int)        # -> True
        convert(ns, "5", int)                # -> 5, the builtin is back

    A target the template does not name is simply removed. ``False`` means the table
    already said what it says after the call (already the builtin, or nothing).
    A namespace's own table is never touched by another namespace's call.
    """
    _require_namespace(namespace)
    original = BUILTIN_CONVERTERS.get(target)
    if original is None:                  # nothing built in: plain removal
        return namespace.converters.pop(target, None) is not None
    if namespace.converters.get(target) is original:
        return False                      # already serving the builtin template
    namespace.converters[target] = original
    return True


def unregister_factory(namespace: Any, name: str) -> bool:
    """Drop this namespace's factory ``name``; returns whether a row was there.

    The twin of :func:`register_factory`. Unlike a converter there is nothing to
    restore: ``factories`` starts empty, so the removed name falls back to whatever
    the target kind says next — a builtin spelling (``"int"``), a type constructor,
    or :class:`~albuswall.configue.exceptions.ConversionError`.
    """
    _require_namespace(namespace)
    if not isinstance(name, str) or not name.strip():
        raise TypeError("factory name must be a non-blank str")
    return namespace.factories.pop(name, None) is not None


# ─── dispatcher ──────────────────────────────────────────────────────────

def convert(
    namespace: Any,
    value: Any,
    target: Any = None,
    *,
    separator: str = ",",
) -> Any:
    """Turn ``value`` into ``target``, using the tables of ``namespace``.

    ``value`` is normally the string
    :func:`~albuswall.configue.resolver.interpolate` produced, but any value is
    accepted and an already-correct one is returned as it is.

    ``target`` accepts, in this order:

    - ``None`` / ``object`` / ``typing.Any`` / ``MISSING`` → no conversion;
    - a type this namespace has a converter for — including one registered with
      :func:`register_converter` — applied as ``converter(value)``;
    - a typing construct or a bare container — ``list[int]``,
      ``dict[str, int]``, ``tuple[int, ...]``, ``Optional[int]``,
      ``int | None``, ``Literal["a"]``, or bare ``list`` / ``dict`` — handled
      by the handler table;
    - a name — ``"int"``, or a key registered with :func:`register_converter`
      or :func:`register_factory` **on this namespace**;
    - a **deferred annotation** — the text of a type expression whose members are
      builtin names, ``"int | None"`` / ``"Optional[bool]"`` / ``"Dict[str, int]"``,
      read as the very type it spells (``from __future__ import annotations`` makes
      this the normal spelling of every declaration);
    - a type without a converter — ``target(value)``, an ordinary constructor;
    - any other callable — a factory, called as ``factory(value)``, or
      ``factory()`` when it takes no argument.

    Sequences are split on ``separator`` (blank text → empty container, items are
    stripped), ``dict`` targets are parsed as JSON, and ``Optional``'s empty case is
    the blank string, ``none``, ``null`` or ``~``. A bare container target only splits
    or parses: its items are *not* converted.

    A container *value* is converted item by item too — calling this directly is an
    explicit "convert this". The read side does not do that:
    :func:`convert_container` interprets **text leaves only**.

    :raises TypeError: ``namespace`` is not a namespace.
    :raises ConversionError: no conversion, or the converter failed.
    :raises FactoryError: a factory raised.
    """
    _require_namespace(namespace)
    return _convert(namespace, value, target, separator)


def _convert(
    namespace: Any,
    value: Any,
    target: Any,
    separator: str,
    *,
    text_only: bool = False,
) -> Any:
    """The one dispatcher; every recursion goes through here.

    ``text_only`` is the container rule (see :func:`_convert_element`): set when the
    walk is inside a value that is not text, where only the text leaves may be
    interpreted.
    """
    if target is None or target is object or target is Any or target is _MISSING:
        return value

    if type(value) is target:                            # already exactly it
        return value

    converter, _ = _served(namespace, target)            # namespace vocabulary first
    if converter is not None:
        return _apply(converter, value, _label(target))

    origin = get_origin(target)
    handler = _HANDLERS.get(target if origin is None else origin)
    if handler is not None:
        return handler(namespace, value, target, separator, text_only=text_only)

    if origin is not None:
        raise ConversionError(
            value, _label(target), f"unsupported construct: {origin!r}"
        )

    return _dispatch_kind(namespace, value, target, separator, text_only)


def _dispatch_kind(
    namespace: Any, value: Any, target: Any, separator: str, text_only: bool
) -> Any:
    """The target-*kind* half of the dispatch: a name, a type, or another callable.

    Rows are ``(matches, handler)`` tried in order, so the precedence — a name before
    a type, a type before a generic callable — is data in
    :data:`_FALLBACK_HANDLERS`, not a cascade in here.
    """
    for matches, fallback in _FALLBACK_HANDLERS:
        if matches(target):
            return fallback(namespace, value, target, separator, text_only=text_only)
    raise ConversionError(value, _label(target), "unsupported target")


def _convert_named(
    namespace: Any, value: Any, name: str, separator: str, *, text_only: bool = False
) -> Any:
    """Convert against a name: converter, factory, built-in spelling, expression.

    The last row is what a deferred annotation needs (``"int | None"`` /
    ``"Dict[str, int]"``): the text is not a name, so it is read as the type
    expression it spells and converted against that (see ``_annotation``). A text
    whose members are not all builtin stays unresolved, exactly as before.
    """
    converter, factory = _served(namespace, name)
    if converter is not None:
        return _apply(converter, value, name)
    if factory is not None:
        return _call_factory(factory, value, name)
    builtin = _NAMED_TARGETS.get(name)
    if builtin is not None:                  # recurse: honours registrations
        return _convert(namespace, value, builtin, separator, text_only=text_only)
    expression = _expression_target(name)    # compound annotation -> its type
    if expression is not None:
        return _convert(namespace, value, expression, separator, text_only=text_only)
    raise ConversionError(value, name, "no converter or factory registered")


def _convert_constructor(
    namespace: Any, value: Any, target: Any, separator: str, *, text_only: bool = False
) -> Any:
    """A type without a converter: an ordinary constructor call."""
    return _apply(target, value, _label(target))


def _convert_callable(
    namespace: Any, value: Any, target: Any, separator: str, *, text_only: bool = False
) -> Any:
    """Any other callable: a bare factory (``factory(value)`` or ``factory()``)."""
    return _call_factory(target, value, _label(target))


# ── handlers: one per typing origin / bare container ─────────────────────

def _convert_union(
    namespace: Any, value: Any, target: Any, separator: str, *, text_only: bool = False
) -> Any:
    """The empty case first, then the first member that converts.

    A union with a ``None`` member answers ``None`` for the empty spellings
    (:data:`_NONE_WORDS`) *before* trying the members, because otherwise a member
    kindly takes them: ``Optional[bool]`` would read a blank as ``False`` and
    ``Optional[str]`` as ``""``, so "left empty" would silently mean a value —
    ``[source_trash] xdg_compat =`` disabling the cleanup instead of meaning
    "decide by platform". This is the rule :func:`convert` states, made true.

    Every other value goes to the members in order; every failure is reported.
    """
    members = get_args(target)
    if any(member is type(None) for member in members) and _is_empty_spelling(value):
        return None
    failures: list[str] = []
    for member in members:
        try:
            return _convert(namespace, value, member, separator, text_only=text_only)
        except ConversionError as exc:
            failures.append(str(exc))
    raise ConversionError(
        value, _label(target), "no member matched: " + "; ".join(failures)
    )


def _convert_literal(
    namespace: Any, value: Any, target: Any, separator: str, *, text_only: bool = False
) -> Any:
    """A Literal target accepts only its own values, converted by their type."""
    for candidate in get_args(target):
        try:
            converted = _convert(
                namespace, value, type(candidate), separator, text_only=text_only
            )
        except ConversionError:
            continue
        if type(converted) is type(candidate) and converted == candidate:
            return candidate
    raise ConversionError(
        value,
        _label(target),
        "not one of " + ", ".join(repr(c) for c in get_args(target)),
    )


def _convert_sequence(
    namespace: Any, value: Any, target: Any, separator: str, *, text_only: bool = False
) -> Any:
    """``list[T]`` / ``set[T]`` / ``tuple[T, ...]`` / fixed-length ``tuple``.

    A bare container only splits, it does not convert items: with no element type
    declared, nothing is guessed.
    """
    origin = get_origin(target) or target
    args = get_args(target)
    items = _split(value, separator)
    if origin is tuple and len(args) > 1 and args[-1] is not Ellipsis:
        if len(items) != len(args):                      # positional tuple
            raise ConversionError(
                value,
                _label(target),
                f"expected {len(args)} items, got {len(items)}",
            )
        return tuple(
            _convert_element(namespace, item, kind, separator, text_only)
            for item, kind in zip(items, args)
        )
    element = args[0] if args else None                  # None = keep as is
    return origin(
        _convert_element(namespace, item, element, separator, text_only)
        for item in items
    )


def _convert_mapping(
    namespace: Any, value: Any, target: Any, separator: str, *, text_only: bool = False
) -> Any:
    """``dict[K, V]``: JSON object text; with args, keys and values are converted.

    A bare ``dict`` only parses, it does not convert keys or values.
    """
    args = get_args(target)
    current = _parse_json_mapping(value) if isinstance(value, str) else value
    if not isinstance(current, dict):
        raise ConversionError(
            value, _label(target), f"not a mapping: {type(current).__name__}"
        )
    if not args:
        return current
    key_type, value_type = args[:2]
    return {
        _convert_element(namespace, k, key_type, separator, text_only): _convert_element(
            namespace, v, value_type, separator, text_only
        )
        for k, v in current.items()
    }


def _is_container_target(target: Any) -> bool:
    """Whether ``target`` declares element types a container value must honour.

    True for a bare container, a construct over one (``dict[str, int]``) and a union
    with a container member (``dict[str, int] | None``). Anything else says nothing
    about elements, so a container value is left as it stands.
    """
    origin = get_origin(target)
    if origin is None:
        return target in _CONTAINER_TYPES
    if origin in _UNION_ORIGINS:
        return any(_is_container_target(member) for member in get_args(target))
    return origin in _CONTAINER_TYPES


def _convert_element(
    namespace: Any,
    value: Any,
    target: Any,
    separator: str,
    text_only: bool,
) -> Any:
    """One element inside a container value: text is converted, a literal is kept.

    Where the formats' honesty is enforced. A reader hands over the format's
    **natural** value — INI writes text, JSON writes natives — and the loader stores
    it verbatim; on read only text is interpreted, because text is the only thing that
    was never typed. A literal is already what it is, so no declaration may reshape
    it: ``{"n": 7}`` stays ``7`` under ``dict[str, str]``.

    A nested container is not a leaf: the walk continues into it.
    """
    if text_only and not isinstance(value, str):
        if isinstance(value, _CONTAINER_TYPES) and _is_container_target(target):
            return _convert(namespace, value, target, separator, text_only=True)
        return value
    return _convert(namespace, value, target, separator, text_only=text_only)


def convert_container(namespace: Any, value: Any, target: Any) -> Any:
    """Convert the **text leaves** of a container value against the declaration.

    The one place a value that is not text is walked by :func:`convert`. The general
    rule (see :func:`albuswall.configue.registry._resolve`) is that a non-text value is
    already typed and comes back untouched; a container is just a value whose
    *elements* mixed origins — an INI section gathered into ``{"port": "5432"}`` holds
    text, a JSON object holds natives. So only the text leaves are converted:
    ``{"port": 5432}`` and ``{"port": "5432"}`` under ``dict[str, int]`` both end up
    ``{"port": 5432}``, while every literal leaf comes back as the reader wrote it.

    Anything that is not a container, or whose target names no element types (bare
    ``dict``, ``object``, a scalar annotation, a converter name), passes through
    unchanged: an annotation is not a licence to reshape a value it does not describe.

    A string target is read as the type expression it spells first
    (``"Dict[str, int]"`` → ``dict[str, int]``): a deferred annotation declares element
    types just as loudly as the object spelling does.
    """
    target = _resolved_target(target)
    if isinstance(value, _CONTAINER_TYPES) and _is_container_target(target):
        return _convert(namespace, value, target, ",", text_only=True)
    return value


#: The type-handler table: dispatch key -> handler. Keys are typing origins
#: (``Union``, ``Literal``, ...) and the bare container types. A namespace converter
#: always wins over a row.
_HANDLERS: Mapping[Any, Handler] = MappingProxyType({
    Union: _convert_union,
    Literal: _convert_literal,
    list: _convert_sequence,
    set: _convert_sequence,
    frozenset: _convert_sequence,
    tuple: _convert_sequence,
    dict: _convert_mapping,
    **(
        {types.UnionType: _convert_union}              # ``int | None`` (3.10+)
        if hasattr(types, "UnionType")
        else {}
    ),
})


#: The target-*kind* table: ``(matches, handler)`` rows, tried in this order once no
#: origin / bare-type row above matched. The order *is* the precedence, and it lives
#: here as data, so the dispatcher needs no edit when a kind is added.
_FALLBACK_HANDLERS: tuple[tuple[Callable[[Any], bool], Handler], ...] = (
    (lambda target: isinstance(target, str), _convert_named),
    (lambda target: isinstance(target, type), _convert_constructor),
    (callable, _convert_callable),
)


# ── calling, splitting, labels ───────────────────────────────────────────

def _split(value: Any, separator: str) -> list[Any]:
    """Items of a sequence-ish value; blank text yields no items."""
    if isinstance(value, str):
        text = value.strip()
        return [] if not text else [part.strip() for part in text.split(separator)]
    if isinstance(value, (list, tuple, set, frozenset)):
        return list(value)
    return [value]


def _parse_json_mapping(value: str) -> dict[str, Any]:
    """Parse JSON object text; blank text is an empty mapping."""
    text = value.strip()
    if not text:
        return {}
    try:
        parsed = json.loads(text)
    except ValueError as exc:
        raise ConversionError(value, "dict", f"invalid JSON: {exc}") from None
    if not isinstance(parsed, dict):
        raise ConversionError(
            value, "dict", f"not a JSON object: {type(parsed).__name__}"
        )
    return parsed


def _apply(converter: Converter, value: Any, label: str) -> Any:
    """Call a converter, turning its failure into ConversionError."""
    try:
        return converter(value)
    except ConfigueError:
        raise                                            # already ours
    except Exception as exc:                             # noqa: BLE001 - reported
        raise ConversionError(
            value, label, f"{type(exc).__name__}: {exc}"
        ) from exc


def _call_factory(factory: Factory, value: Any, label: str) -> Any:
    """Call a factory (with the value, or with nothing), wrapping failures."""
    try:
        return factory() if _takes_no_args(factory) else factory(value)
    except ConfigueError:
        raise
    except Exception as exc:                             # noqa: BLE001 - reported
        raise FactoryError(label, f"{type(exc).__name__}: {exc}") from exc


def _takes_no_args(factory: Factory) -> bool:
    """Whether the factory accepts a call without arguments."""
    try:
        parameters = inspect.signature(factory).parameters.values()
    except (TypeError, ValueError):                      # no introspectable signature
        return False
    return not any(
        p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.VAR_POSITIONAL)
        for p in parameters
    )


def _label(target: Any) -> str:
    """Readable name of a target, for error messages."""
    if isinstance(target, str):
        return target
    if get_origin(target) is not None:       # typing construct: its own spelling
        return str(target).replace("typing.", "")
    return getattr(target, "__name__", None) or str(target)
