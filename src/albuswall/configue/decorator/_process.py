# _process: inject dataclass-like dunders that route fields to the registry.

from __future__ import annotations

from dataclasses import FrozenInstanceError
from typing import Any

from ..models import FieldSpec


def _make_init(field_names, specs, has_value=None):
    """Build __init__ with dataclass semantics.

    Provided fields go straight to the registry through ``set_current``, bypassing
    ``__setattr__``, so a frozen class still initializes; missing required fields
    raise TypeError.

    "Required" is a fact about the *slot*, not only about this declaration: a field
    with no default of its own is still optional when the row already holds a value
    — a default another declaration froze into it, or text a loader read from the
    file. ``has_value`` is that question, asked at construction so a class declared
    before its file is loaded is not defeated by the order. ``None`` means "ask
    nothing": the local spec is then the only truth.
    """
    def __init__(self, *args, **kwargs):
        cls = type(self)
        cls_name = cls.__qualname__
        n = len(field_names)
        if len(args) > n:
            raise TypeError(
                f"{cls_name}.__init__() takes {n} positional "
                f"argument(s) but {len(args)} were given"
            )

        provided: dict[str, Any] = {}
        for name, value in zip(field_names, args):
            provided[name] = value
        for name in field_names:
            if name in kwargs:
                if name in provided:
                    raise TypeError(
                        f"{cls_name}.__init__() got multiple values "
                        f"for argument '{name}'"
                    )
                provided[name] = kwargs.pop(name)
        if kwargs:
            raise TypeError(
                f"{cls_name}.__init__() got unexpected keyword "
                f"argument(s): {', '.join(map(repr, kwargs))}"
            )

        for name in field_names:
            if name in provided:
                continue
            spec = specs.get(name)
            if spec is not None and spec.has_default:
                continue
            if has_value is not None and has_value(name):
                continue
            raise TypeError(
                f"{cls_name}.__init__() missing required "
                f"argument: '{name}'"
            )

        for name in field_names:
            if name in provided:
                cls.set_current(name, provided[name])

        post_init = getattr(self, "__post_init__", None)
        if post_init is not None:
            post_init()

    return __init__


def _make_repr(field_names):
    """__repr__ over the current registry values.

    Field reads go through ``__getattribute__``, i.e. the strict ``require`` path, so
    a declared field with no value makes ``repr`` raise ``ItemHasNoValueError`` like
    any other read — a repr that quietly printed ``None`` would hide the state the
    strict read exists to surface.
    """
    def __repr__(self):
        body = ", ".join(f"{n}={getattr(self, n)!r}" for n in field_names)
        return f"{type(self).__qualname__}({body})"
    return __repr__


def _make_eq(field_names):
    """__eq__ on exact type only, never across subclasses (strict field reads)."""
    def __eq__(self, other):
        if other.__class__ is not self.__class__:
            return NotImplemented
        return all(getattr(self, n) == getattr(other, n) for n in field_names)
    return __eq__


def _make_hash(field_names):
    """__hash__ over the field tuple; pairs with frozen + eq (strict field reads)."""
    def __hash__(self):
        return hash(tuple(getattr(self, n) for n in field_names))
    return __hash__


def _make_setattr(field_names, *, frozen=False):
    """__setattr__: non-fields go to the instance dict, fields go to the registry."""
    names = frozenset(field_names)

    def __setattr__(self, name, value):
        if name in names:
            if frozen:
                raise FrozenInstanceError(
                    f"cannot assign to field '{name}'"
                )
            type(self).set_current(name, value)
            return
        object.__setattr__(self, name, value)
    return __setattr__


def _make_getattribute(field_names):
    """__getattribute__: a field name reads the registry; anything else falls through.

    A field read goes through the strict ``require``, so a declared field with no value
    raises instead of reading as ``None`` (``Cls.current(name)`` is the lenient twin).
    Non-field names go to ``object.__getattribute__``, so the instance dict,
    descriptors and properties behave as without the decorator.
    """
    names = frozenset(field_names)

    def __getattribute__(self, name):
        if name in names:
            return type(self).require(name)
        return object.__getattribute__(self, name)
    return __getattribute__


def process_class(
    cls,
    fields: dict[str, Any],
    specs: dict[str, FieldSpec],
    *,
    eq: bool = True,
    frozen: bool = False,
    unsafe_hash: bool = False,
    has_value=None,
):
    """Inject the dunders, following dataclass rules.

    One rule for every injection point: **only when the class has none of its own**,
    so a hand-written one always wins and its behaviour is the class's own business
    (with a hand-written ``__getattribute__`` the field routing is off too).

    - ``__hash__``: unsafe_hash -> field hash; eq+frozen -> field hash; eq alone ->
      None (unhashable); ``eq=False`` -> untouched
    - ``frozen=True`` forbids overriding ``__setattr__`` (same as dataclass)
    - ``has_value``: ``name -> bool``, the injected ``__init__``'s second opinion on
      "does this field need an argument?" (see :func:`_make_init`); left out by
      callers that have no registry to ask.
    """
    field_names = list(fields)

    if "__init__" not in cls.__dict__:
        cls.__init__ = _make_init(field_names, specs, has_value)

    if "__repr__" not in cls.__dict__:
        cls.__repr__ = _make_repr(field_names)

    if "__eq__" not in cls.__dict__:
        cls.__eq__ = _make_eq(field_names)

    if "__hash__" not in cls.__dict__:
        if unsafe_hash or (eq and frozen):
            cls.__hash__ = _make_hash(field_names)
        elif eq:
            cls.__hash__ = None

    if "__setattr__" not in cls.__dict__:
        cls.__setattr__ = _make_setattr(field_names, frozen=frozen)
    elif frozen:
        raise TypeError(
            f"Cannot overwrite attribute __setattr__ in class {cls.__name__}"
        )

    if "__getattribute__" not in cls.__dict__:
        cls.__getattribute__ = _make_getattribute(field_names)

    return cls
