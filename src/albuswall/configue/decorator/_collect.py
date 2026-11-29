# collect: read field declarations off a class; one spec per field.

from __future__ import annotations

from typing import Any

from ..models import FieldSpec
from ..types import _MISSING

try:                                    # 3.14+: FORWARDREF resolves str annotations safely
    from annotationlib import Format, get_annotations

    def _own_annotations(cls) -> dict[str, Any]:
        return get_annotations(cls, format=Format.FORWARDREF)

except ImportError:
    from inspect import get_annotations

    def _own_annotations(cls) -> dict[str, Any]:
        return get_annotations(cls)


Fields = dict[str, Any]
Specs = dict[str, FieldSpec]


def collect_fields(cls) -> tuple[Fields, Specs]:
    """Collect field annotations and specs along the MRO; dunders are ignored.

    - a field belongs to the class that last re-declares it, so a subclass
      re-declaration (with or without default) wins over the base;
    - a decorated base already carries ``__config_specs__``, so its defaults survive;
    - the class attribute is dropped either way, so ``Cls.x`` and instances agree.
    """
    # field name -> class that declares it last
    declared: dict[str, type] = {}
    for base in reversed(cls.__mro__):
        for name in _own_annotations(base):
            declared[name] = base

    fields: Fields = {}
    specs: Specs = {}
    for name, decl_cls in declared.items():
        if name.startswith("__") and name.endswith("__"):
            continue
        fields[name] = _own_annotations(decl_cls)[name]

        prior = decl_cls.__dict__.get("__config_specs__")
        if prior is not None and name in prior:
            specs[name] = prior[name]
            if name in cls.__dict__:
                delattr(cls, name)          # leftover cleanup (double decoration)
            continue

        raw = decl_cls.__dict__.get(name, _MISSING)
        if isinstance(raw, FieldSpec):
            specs[name] = raw
        elif raw is not _MISSING:
            specs[name] = FieldSpec(default=raw)
        else:
            specs[name] = FieldSpec()
        if name in cls.__dict__:
            delattr(cls, name)              # field(...) and bare defaults leave the class
    return fields, specs


def resolve_default(spec: FieldSpec) -> Any:
    """Spec -> ConfigItem.default, evaluated once per *item*, not per declaration.

    Callers must check for an already-registered row first: a repeated declaration
    shares the frozen snapshot and never reaches this function, so a factory with side
    effects cannot run twice. ``default`` wins as it is; ``default_factory`` is called
    here, once; no default at all yields ``_MISSING`` (required).
    """
    if spec.default is not _MISSING:
        return spec.default
    factory = spec.default_factory
    if factory is _MISSING:
        return _MISSING
    return factory()
