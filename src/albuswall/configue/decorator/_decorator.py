# decorator: @configclass — collect declarations, route field access to the registry.

from __future__ import annotations

from typing import Any, cast, get_origin

from ..choices import declared_choices, register_choices
from ..exceptions import RedeclarationError
from ..models import ConfigItem, FieldSpec, Namespace
from ..registry import (
    DefaultNamespace,
    get_item,
    get_raw,
    get_value,
    register_item,
    require_value,
    set_value,
)
from ..types import _MISSING, ConfigFile, NodeKey, fold_root, node_key
from ._collect import collect_fields, resolve_default
from ._process import process_class

# ---------------------------------------------------------------------------
# registration: dedup and conflict detection
# ---------------------------------------------------------------------------

def _annotation_key(annotation: Any) -> str:
    """Comparable spelling of one annotation: a type name, or the text of a string.

    A string annotation is a *forward reference* the formatter could not resolve
    (:mod:`annotationlib` hands those back verbatim, and a module using
    ``from __future__ import annotations`` hands back **every** annotation that
    way), so it carries no module, only a name. The name is what can be compared:
    ``"Path"``, ``"pathlib.Path"`` and :class:`pathlib.Path` all answer ``"Path"``.

    A parameterized annotation keeps its arguments (:func:`typing.get_origin` is
    not ``None``), because ``list[int]`` and ``list[str]`` share the ``__name__``
    ``"list"`` and must not compare equal.
    """
    if isinstance(annotation, str):
        return annotation.rsplit(".", 1)[-1].strip()
    if get_origin(annotation) is not None:
        return str(annotation).rsplit(".", 1)[-1].strip()
    name = getattr(annotation, "__name__", None)
    if name is not None:
        return name
    return str(annotation).rsplit(".", 1)[-1].strip()


def _same_annotation(one: Any, other: Any) -> bool:
    """Whether two annotations name the same type — exactly if it is resolvable.

    Identical objects and equal objects compare as usual. Otherwise, when *either*
    side is an unresolved string, the two are compared by :func:`_annotation_key`.
    That is the only comparison a string forward reference allows: one module's
    ``Path`` and another's ``"Path"`` can be told apart, two same-named classes
    from different modules cannot — a limit of the string form itself, not of this
    rule.
    """
    if one is other or one == other:
        return True
    if isinstance(one, str) or isinstance(other, str):
        return _annotation_key(one) == _annotation_key(other)
    return False


def _same_choices(one: Any, other: Any) -> bool:
    """Whether two declarations name the same candidate source.

    A **provider** is compared by identity: two callables answering the same list
    today are still two different owners of that answer, and nothing about a
    function says what it will answer tomorrow. A **static** list is compared by
    value, which is exactly what ``FieldSpec`` froze it into.
    """
    if one is other:
        return True
    if isinstance(one, tuple) and isinstance(other, tuple):
        return one == other
    return False


def _declare_choices(
    *,
    namespace: Namespace,
    file: ConfigFile,
    path: NodeKey,
    spec: FieldSpec,
    declared_file: str,
) -> None:
    """Put this declaration's candidates on the row, or check that they agree.

    Candidates are the one declaration fact a *later* declaration may **add** to a
    row it did not create. The row is usually declared early — a shipped
    ``conf.ini`` row, or a service that needs a value before the module that owns
    it is imported — while the candidate set belongs to that owner, which is
    imported later (``albuswall.ui`` is a plugin). So a row naming no candidates
    adopts what this declaration names; a row already naming some keeps them
    unless the two disagree, and a contradiction is a ``RedeclarationError`` for
    the same reason a second default is: two declarations telling the chooser two
    different things has no correct answer.

    A declaration naming nothing (``choices`` left out) has no opinion: it never
    withdraws candidates, so a field re-declared without them keeps the row's own.
    Withdrawing is :func:`albuswall.configue.unregister_choices`.
    """
    if spec.choices is _MISSING:
        return
    declared = declared_choices(namespace, file, path)
    if declared is _MISSING:
        register_choices(namespace, file, path, spec.choices)
        return
    if not _same_choices(declared, spec.choices):
        raise RedeclarationError(
            declared_file, path,
            f"conflicting choices {declared!r} vs {spec.choices!r}",
        )


def _merge_or_create(
    *,
    file: ConfigFile,
    path: NodeKey,
    annotation: Any,
    spec: FieldSpec,
    namespace: Namespace,
    reset_runtime: bool = False,
) -> ConfigItem:
    """Keep one item per (file, path); the first declaration freezes the default.

    The row is looked up **before** any default is evaluated, so a repeated
    declaration has no side effect at all — a ``default_factory`` is not called a
    second time. First declaration creates the row (``resolve_default`` runs, and
    ``register_item`` snapshots the result); a later one reuses it and shares the
    snapshot. A differing annotation or bare default is
    :class:`RedeclarationError` — both a declaration conflict and the table's "already
    registered". A factory on an existing row is a value *generator*, so it can never
    disagree; offered for a slot with no default yet it is "adding a default".

    The annotation comparison is :func:`_same_annotation`, so the row a *loader*
    auto-registered (annotation :class:`str`, only under ``auto_register=True``) or
    ``setup_config`` registered (annotation :class:`pathlib.Path`) can be shared by
    a field declared in a module that hands its annotations over as strings.

    The returned row is also the *declaration of record*: the caller adopts what it
    already knows onto the class (see :func:`configclass`), so a sharing field is not
    "required" just because this declaration wrote no default.

    ``reset_runtime=True`` re-registers the compatible row through
    :func:`register_item`'s ``force=True`` branch, dropping its runtime state.
    Snapshotting happens in ``register_item``, not here.

    Candidates (``spec.choices``) take the *other* road, :func:`_declare_choices`:
    they are not part of the row, so a later declaration may adopt or confirm them
    without the row changing at all.
    """
    # ``RedeclarationError`` types its ``file`` argument as ``str`` (exceptions.py
    # keeps every error message's spelling untyped); the caller's spelling is what
    # the message must show, so it is passed through untouched, not converted.
    declared_file = cast(str, file)
    existing = get_item(namespace, file, path)

    if existing is None:
        row = register_item(
            namespace,
            ConfigItem(
                path=path,
                file=file,
                annotation=annotation,
                default=resolve_default(spec),
            ),
        )
        _declare_choices(
            namespace=namespace, file=file, path=path, spec=spec,
            declared_file=declared_file,
        )
        return row

    if not _same_annotation(existing.annotation, annotation):
        raise RedeclarationError(
            declared_file, path,
            f"conflicting annotation "
            f"{existing.annotation!r} vs {annotation!r}",
        )

    if spec.default is _MISSING:              # no bare default in this declaration
        if spec.default_factory is not _MISSING and existing.default is _MISSING:
            raise RedeclarationError(
                declared_file, path,
                f"later declaration adds default_factory "
                f"{spec.default_factory!r} but earlier declaration has none",
            )
    elif existing.default is _MISSING:
        raise RedeclarationError(
            declared_file, path,
            f"later declaration adds default {spec.default!r} "
            f"but earlier declaration has none",
        )
    elif existing.default != spec.default:
        raise RedeclarationError(
            declared_file, path,
            f"conflicting default "
            f"{existing.default!r} vs {spec.default!r}",
        )

    _declare_choices(
        namespace=namespace, file=file, path=path, spec=spec,
        declared_file=declared_file,
    )

    if not reset_runtime:
        return existing                       # share; the factory is not re-run

    # The one re-declaration that *does* reset: the items table's own force
    # rule, so "declare again from scratch" is not a second implementation.
    return register_item(namespace, existing, force=True)


# ---------------------------------------------------------------------------
# public decorator
# ---------------------------------------------------------------------------

def configclass(
   file: ConfigFile,
   path: NodeKey,
   namespace: Namespace | None = None,
   *,
   reset_runtime: bool = False,
):
    """Register every annotated field of a class as a config item.

    Field path is ``path + (field_name,)``. Instances read and write the registry, so
    all instances share one slot per field; the declarations are removed from the
    class, and class-level access goes through

    - ``Cls.current(name, default=None)`` — ``dict.get`` semantics: an unknown name
      yields the given default, and so does a declared field with no value yet;
    - ``Cls.require(name)`` — the strict twin: an unknown name raises
      :class:`~albuswall.configue.exceptions.ItemNotRegisteredError`, a declared field
      with no value :class:`~albuswall.configue.exceptions.ItemHasNoValueError`.

    Reading a field off an **instance** (``Cls().field``) follows ``require``, not
    ``current``: a config field reads like an ordinary attribute, so "declared but
    nothing ever set it" fails at the read instead of handing back a ``None`` the
    caller cannot tell from a real value.

    The dunders that make instances work — ``__init__``, ``__repr__``, ``__eq``,
    ``__hash__``, ``__setattr__`` and the ``__getattribute__`` behind that instance
    read — are injected under one rule (see
    :func:`albuswall.configue.decorator._process.process_class`): only when the class
    does not define its own. A hand-written ``__getattribute__`` therefore turns the
    instance field routing off, and ``Cls.current`` / ``Cls.require`` remain the way to
    read those fields.

    Decorating the same ``(file, path)`` twice is not an error when the declarations
    agree; see :func:`_merge_or_create` for the conflict rules and
    ``reset_runtime``. Sharing is *one row*, not a copy: every declaration of a field
    points at the same :class:`~albuswall.configue.models.ConfigItem`, and the
    registry owns the value — so a value written through any of them is what all of
    them read. A field of a sharing declaration also **adopts** the row: a default the
    row already carries makes the field optional here as well, and a slot that already
    holds a value (a declared default, or text a loader wrote) needs no argument at
    ``Cls()``. What is still required is a field whose slot is empty: no default on
    the row, no value read into it.
    """
    # ``path`` is the *section*: an empty spelling therefore names the file's top
    # level (``ROOT``), not a section literally called "". Folding it here keeps
    # the metadata the class carries spelled the way the tables store it.
    class_path = fold_root(node_key(path))
    if namespace is None:
        namespace = DefaultNamespace

    def decorator(cls):
        fields, specs = collect_fields(cls)
        ns = namespace

        # 1) metadata
        cls.__config_meta__ = (file, class_path, ns)
        cls.__fields__ = fields
        cls.__config_specs__ = specs

        # 2) class-level accessors (process_class builds methods on them)
        def _current(cls_, name, default=None):
            """Value of ``name``, or ``default`` when no such item exists."""
            f, p, ns_ = cls_.__config_meta__
            value = get_value(ns_, f, p + (name,))
            # get_value answers _MISSING for an unknown file / item; a resolution
            # failure (bad reference, bad conversion) still raises — that is a
            # broken declaration, not a missing key.
            return default if value is _MISSING else value

        def _require(cls_, name):
            """Value of ``name``; no such item, or no value for it, is an error."""
            f, p, ns_ = cls_.__config_meta__
            return require_value(ns_, f, p + (name,))

        def _set_current(cls_, name, value):
            f, p, ns_ = cls_.__config_meta__
            set_value(ns_, f, p + (name,), value)

        cls.current = classmethod(_current)
        cls.require = classmethod(_require)
        cls.set_current = classmethod(_set_current)

        # 3) the injected dunders (one "only when the class lacks it" rule)
        # ``has_value`` is what keeps "no default" from meaning "required" when the
        # slot already holds something: a loader wrote it, or another declaration
        # froze a default into it. Asked at *construction*, not here, so a field
        # declared before its file is read is not frozen into "required" forever.
        def _has_value(name):
            return get_raw(ns, file, class_path + (name,)) is not _MISSING

        process_class(cls, fields, specs, has_value=_has_value)

        # 4) register one item per field, then adopt what the slot already knows
        for name, ann in fields.items():
            row = _merge_or_create(
                    file=file,
                    path=class_path + (name,),
                    annotation=ann,
                    spec=specs[name],
                    namespace=ns,
                    reset_runtime=reset_runtime,
                    )
            spec = specs[name]
            if not spec.has_default and row.default is not _MISSING:
                # The shared row is the declaration of record: it owns a default this
                # declaration did not restate, so the field is optional here too. The
                # value is never copied in — reads still ask the registry. ``choices``
                # is the one spec field that is *this* declaration's, so it travels
                # with the default instead of being dropped with it.
                specs[name] = FieldSpec(default=row.default, choices=spec.choices)

        return cls
    return decorator
