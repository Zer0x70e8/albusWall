# resolver: raw config values -> usable values, in two steps.

"""1. :func:`interpolate` replaces ``${name}`` placeholders with context values,
   recursively and refusing to follow a reference cycle;
2. :func:`convert` turns the resulting text into the declared type, a typing
   construct, or the product of a registered factory.

Both raise the resolution errors of :mod:`albuswall.configue.exceptions`, so a caller
can catch ``ResolutionError`` and treat every failure the same way.

State ownership: this package holds none. ``interpolate`` is a pure text function,
and the converter / factory vocabulary lives on the namespace being resolved
(``Namespace.converters`` / ``Namespace.factories``), read only through ``_served``.
"""

from __future__ import annotations

from ._convert import (
    BUILTIN_CONVERTERS,
    convert,
    register_converter,
    register_factory,
    unregister_converter,
    unregister_factory,
)
from ._convert import _serves_key as _serves_key
from ._convert import convert_container as convert_container
from ._interpolate import interpolate

__all__ = [
    "BUILTIN_CONVERTERS",
    "convert",
    "interpolate",
    "register_converter",
    "register_factory",
    "unregister_converter",
    "unregister_factory",
]
#: ``_serves_key`` and ``convert_container`` stay out of ``__all__``: registry reads
#: through them, they are not API.
