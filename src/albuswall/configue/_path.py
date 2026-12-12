# _path: THE one place a config file's full path is computed.

"""Three truths feed one resolver, in this order:

1. the *spelling* — the path a caller registered. Highest priority because it is
   the caller's own statement: an absolute spelling already is the full path, a
   relative one is the part that still needs a base;
2. ``Namespace.base_dir`` — second, and *only* a base;
3. ``DEFAULTS.base_dir`` — last, and only for namespaces that name no base.

Nothing else in the package joins a base to a path. The tables hold *keys*
(identities, canonicalized lexically by :mod:`albuswall.utils.normalize` with no
filesystem at all); every read and write turns a key back into a location here.
A key that froze a base would silently re-point whenever the base moved.

One thing outranks all three truths: a key listed in
:attr:`albuswall.configue.models.DEFAULTS.file_paths` has an explicitly pinned
location, and that location *is* the answer — see :func:`pinned_path`. It is not a
fourth base (nothing is joined to it); it is the caller saying "this file, right
here", which is how ``--config <file>`` keeps one identity for a file that lives
outside the namespace's base dir.

``_full_path`` is private; the public way in is
:func:`albuswall.configue.loader.resolve_path`, which supplies the global default
base and keeps the non-path sources of ``Source`` working.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Optional, TYPE_CHECKING

from albuswall.utils.normalize import normalize_path

from .models import DEFAULTS
from .types import ConfigFile

if TYPE_CHECKING:                        # static view only; never executed
    from .models import Namespace

__all__ = ["as_base_dir", "pinned_path"]


def pinned_path(source: Any) -> Optional[Path]:
    """The location explicitly pinned for ``source``'s key, or ``None``.

    ``source`` is compared as a **key**, i.e. through
    :func:`albuswall.utils.normalize.normalize_path` — the same lexically
    canonical spelling :func:`albuswall.configue.registry._file_key` stores — so
    ``./conf.ini`` and ``conf.ini`` name the same pin. Returns the pinned path
    resolved (``strict=False``), so ``..`` / symlinks never leave two spellings of
    one file, and ready to hand to ``open``.
    """
    if not isinstance(source, (str, Path)):
        return None
    if not DEFAULTS.file_paths:
        return None
    pinned = DEFAULTS.file_paths.get(normalize_path(source))
    if pinned is None:
        return None
    return Path(pinned).resolve(strict=False)


def as_base_dir(value: Any) -> Optional[Path]:
    """Coerce a base-dir candidate to a Path, or None when it cannot serve.

    ``None`` and blank strings are unusable by definition: a blank one carries
    POSIX cwd semantics (``Path("") == Path(".")``), which must not leak into a
    lookup. Anything else goes through ``Path()``, whose error is the answer.
    """
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    return Path(value)


def _base_of(
    namespace: Optional["Namespace"],
    default_base: Any,
) -> Optional[Path]:
    """Base a *relative* spelling joins: the namespace's own, then the default.

    The only place the two bases are ranked — :func:`_full_path` asks it, and so
    does :func:`albuswall.configue.loader.base_dir_of`. Both candidates go
    through :func:`as_base_dir`, so an unusable one loses to the next.
    """
    own = getattr(namespace, "base_dir", None)
    for candidate in (own, default_base):
        base = as_base_dir(candidate)
        if base is not None:
            return base
    return None


def _full_path(
    source: ConfigFile,
    namespace: Optional["Namespace"] = None,
    default_base: Any = None,
) -> Path:
    """Full path of one config file spelling — the package's only resolver.

    The three truths above, in order, unless the key is pinned
    (:func:`pinned_path`): a pinned key has one location and no base is consulted.
    An absolute spelling is returned resolved but never re-based; a relative one
    joins the base :func:`_base_of` ranks, and with no usable base stays relative
    because nothing is invented here — the caller's ``open`` reports its own error.

    The result is resolved (``strict=False``), so ``.`` / ``..`` collapse and the file
    a read opens is the file a write-back replaces; this is the only place a symlink
    is followed or the cwd implied.

    :raises TypeError: ``source`` is not a path; non-path sources have no full path
        and are handled by :func:`albuswall.configue.loader.resolve_path`.
    """
    pinned = pinned_path(source)
    if pinned is not None:
        return pinned
    path = Path(source)
    if path.is_absolute():
        return path.resolve(strict=False)
    base = _base_of(namespace, default_base)
    if base is None:
        return path                      # relative on purpose; open() owns the error
    return (base / path).resolve(strict=False)


def _is_absolute_key(key: str) -> bool:
    """Whether a stored key is absolute (and therefore never base-joined)."""
    return Path(key).is_absolute()
