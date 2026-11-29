# _interpolate: ``${name}`` placeholders -> text, with cycle detection.

"""One scanner, one recursive expander. The scanner only decides *where* a
placeholder starts and ends; the expander owns lookup, recursion and the name chain,
so "circular reference" is a property of that one call path.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Mapping

from ..exceptions import (
    CircularReferenceError,
    InterpolationError,
    ReferenceNotFoundError,
)

__all__ = ["CLOSE", "DEFAULT_SEPS", "ESCAPE", "OPEN", "interpolate"]

#: Placeholder delimiters and the escape for a literal dollar sign.
OPEN = "${"
CLOSE = "}"
ESCAPE = "$$"

#: Name separators tried by default: both ``${db.host}`` (dotted) and
#: ``${db:host}`` (colon) name the same node, so a template may mix them.
DEFAULT_SEPS: tuple[str, ...] = (":", ".")


def interpolate(
    template: str,
    context: "Mapping[Any, Any] | Iterable[Mapping[Any, Any]] | None" = None,
    *,
    sep: str | Iterable[str] = DEFAULT_SEPS,
) -> str:
    """Replace every ``${name}`` in ``template`` with the value from ``context``.

    ``context`` is one mapping, or **layers** of them (first layer wins). A name is
    resolved inside one layer before the next is consulted, so an earlier layer wins
    *as a whole* — a file's item beats a namespace-wide default even when the two
    spellings differ (``("db", "host")`` vs ``"db.host"``).

    Names are looked up in three ways, in this order, inside each layer:

    1. the exact string key — ``{"db.host": "x"}`` matches ``${db.host}``;
    2. the key split on a separator of ``sep`` — the tuple key ``("db", "host")``,
       i.e. the NodeKey shape :func:`albuswall.configue.registry.items_of` returns;
    3. a walk into nested mappings — ``{"db": {"host": "x"}}``, and into sequences
       by digit index (``{"servers": ["a", "b"]}`` answers ``${servers.1}``).

    A value is substituted as text, and a value that is itself a template is expanded
    recursively, so ``{"a": "${b}", "b": "1"}`` yields ``"1"``. A name that expands
    into itself — directly or through other names — raises
    :class:`~albuswall.configue.exceptions.CircularReferenceError` carrying the chain.

    ``$$`` is an escaped literal ``$``; a ``$`` not followed by ``{`` is literal too,
    so ``"a$b"`` and ``"$${a}"`` survive untouched (the latter as the text
    ``"${a}"``).

    :param template: text to expand; a non-str template is a ``TypeError``.
    :param context: mapping(s) of names to values; ``None`` means "no values", so any
        placeholder then raises ReferenceNotFoundError.
    :param sep: separator(s) of a compound name, used for keys 2 and 3. The default
        is :data:`DEFAULT_SEPS`, so ``${db.host}`` and ``${db:host}`` are the same
        reference — the colon spelling is handy where a dot reads as a literal in a
        URL or a filename.
    :raises TypeError: ``template`` is not a str, or a layer is not a mapping.
    :raises ValueError: ``sep`` names no usable separator.
    :raises InterpolationError: unclosed ``${``, empty name, or a nested placeholder
        inside a name.
    :raises ReferenceNotFoundError: a name has no value in any layer.
    """
    if not isinstance(template, str):
        raise TypeError(
            f"template must be str, got {type(template).__name__}"
        )
    if "$" not in template:                     # nothing to scan for
        return template
    lookup = _Lookup(_layers(context), _separators(sep))
    return _expand(template, lookup, ())


def _separators(sep: str | Iterable[str]) -> tuple[str, ...]:
    """Normalise ``sep`` into a non-empty tuple of non-empty strings."""
    if isinstance(sep, str):
        seps = (sep,)
    else:
        seps = tuple(sep)
    if not seps:
        raise ValueError("sep must name at least one separator")
    for s in seps:
        if not isinstance(s, str) or not s:
            raise ValueError(
                f"separators must be non-empty str, got {s!r}"
            )
    return seps


def _layers(context) -> tuple[Mapping[Any, Any], ...]:
    """Normalise ``context`` into an ordered tuple of one-or-more mappings."""
    if context is None:
        return ()
    if isinstance(context, Mapping):
        return (context,)
    layers = tuple(context)
    for layer in layers:
        if not isinstance(layer, Mapping):
            raise TypeError(
                "context layers must be mappings, got "
                f"{type(layer).__name__}"
            )
    return layers


# ── scanner + expander ───────────────────────────────────────────────────

def _expand(text: str, lookup: "_Lookup", chain: tuple[str, ...]) -> str:
    """Expand one string; ``chain`` is the stack of names being expanded."""
    parts: list[str] = []
    i, n = 0, len(text)
    while i < n:
        start = text.find("$", i)
        if start < 0:                           # tail without any '$'
            parts.append(text[i:])
            break
        parts.append(text[i:start])
        if text.startswith(ESCAPE, start):
            parts.append("$")                   # '$$' -> literal '$'
            i = start + len(ESCAPE)
            continue
        if not text.startswith(OPEN, start):    # a lone '$' is literal
            parts.append("$")
            i = start + 1
            continue

        body = start + len(OPEN)
        end = text.find(CLOSE, body)
        if end < 0:
            raise InterpolationError(text, "unclosed placeholder", start)
        name = text[body:end].strip()
        if not name:
            raise InterpolationError(text, "empty placeholder name", start)
        if OPEN in name or ESCAPE in name:
            raise InterpolationError(text, "nested placeholder in name", start)

        parts.append(_value_of(name, lookup, chain))
        i = end + len(CLOSE)
    return "".join(parts)


def _value_of(name: str, lookup: "_Lookup", chain: tuple[str, ...]) -> str:
    """Text of one placeholder; recurses when the value is a template."""
    if name in chain:                           # the stack already expands it
        first = chain.index(name)
        raise CircularReferenceError(chain[first:] + (name,))
    try:
        value = lookup(name)
    except KeyError:
        raise ReferenceNotFoundError(name) from None
    if not isinstance(value, str):
        return _as_text(value)
    if "$" not in value:                        # a plain value, nothing to expand
        return value
    return _expand(value, lookup, chain + (name,))


def _as_text(value: Any) -> str:
    """Substitution text of a non-str value; booleans stay config-friendly."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# ── name lookup ──────────────────────────────────────────────────────────

class _Lookup:
    """Resolve one placeholder name against ordered context layers."""

    __slots__ = ("layers", "seps", "_pattern")

    def __init__(self, layers: tuple[Mapping[Any, Any], ...], seps: tuple[str, ...]) -> None:
        self.layers = layers
        self.seps = seps
        #: one alternation, so a name splits on *every* configured separator
        self._pattern = re.compile(
            "|".join(re.escape(s) for s in seps)
        )

    def __call__(self, name: str) -> Any:
        """The first layer that resolves ``name`` wins; KeyError when none does."""
        parts = tuple(p for p in self._pattern.split(name) if p)
        for context in self.layers:
            try:
                return self._in(context, name, parts)
            except KeyError:
                continue
        raise KeyError(name)

    def _in(
        self,
        context: Mapping[Any, Any],
        name: str,
        parts: tuple[str, ...],
    ) -> Any:
        """Resolve ``name`` inside one layer: exact key, tuple key, nested walk."""
        if name in context:                     # exact spelling wins
            return context[name]
        if parts and parts in context:           # NodeKey-shaped key
            return context[parts]
        return self._walk(context, parts)

    def _walk(self, context: Mapping[Any, Any], parts: tuple[str, ...]) -> Any:
        """Follow ``parts`` through nested mappings and sequences."""
        current: Any = context
        for part in parts:
            if isinstance(current, Mapping):
                try:
                    current = current[part]
                except KeyError:
                    raise KeyError(part) from None
                continue
            if isinstance(current, (list, tuple)) and part.isdigit():
                index = int(part)
                if index >= len(current):
                    raise KeyError(part)
                current = current[index]
                continue
            raise KeyError(part)
        return current
