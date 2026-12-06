# configue: facade over a set of named namespaces.

"""``Configue`` is the public object: it owns named namespaces and reloads them.

- the default namespace ``"default"`` is ``DefaultNamespace``;
- :meth:`Configue.new_namespace` creates and registers a namespace, de-duplicating
  names;
- :meth:`Configue.load` reads every manually registered file of a namespace that
  has not been read yet — a second call is a no-op — while :meth:`Configue.reload`
  reads them all again, past that guard;
- :meth:`Configue.flush` writes back the rows a caller changed;
- all of them warn about (and skip) files that only exist as declaration targets,
  and report (without stopping) files that cannot be read or written.

Only the name table lives here; dedup, default snapshots and loaded flags stay in
:mod:`albuswall.configue.registry` / :mod:`albuswall.configue.loader`.
"""

from __future__ import annotations

import itertools
import logging
from pathlib import Path
from typing import Callable, Iterable, Mapping, Optional, Union

from ._path import as_base_dir
from .loader import load as load_file, reload as reload_file
from .writer import flush as flush_file
from .models import Namespace
from .registry import DefaultNamespace, new_namespace as _new_namespace
from .types import ConfigFile

__all__ = [
    "Configue",
    "DEFAULT_NAMESPACE_NAME",
    "LoadErrorReporter",
    "NAMESPACE_MODIFIER_PREFIX",
]

#: Name of the default namespace inside the facade.
DEFAULT_NAMESPACE_NAME: str = "default"

#: Prefix of auto-generated names (``Namespace_<id>``).
NAMESPACE_MODIFIER_PREFIX: str = "Namespace"

#: A namespace reference: the object itself, or its registered name.
#: Stays here because it needs Namespace, which types.py cannot import.
NamespaceRef = Union[Namespace, str]

#: Reports one file that could not be read: ``report(namespace, file, exc)``.
#: ``namespace`` is the label used in messages, ``file`` the registered key.
LoadErrorReporter = Callable[[str, str, BaseException], None]

#: Facade logger: skipped files are reported, never raised.
_log = logging.getLogger(__name__)


def _report_load_failure(label: str, path: str, exc: BaseException) -> None:
    """Report one file that could not be read — the one policy every read shares.

    A file that is **not on disk** is a *warning*: the declared defaults are the
    whole config in that case, and a preferences file (``ui.ini``) or a state file
    legitimately has none yet on a fresh install. Everything else is a real read
    failure — bad syntax, a permission problem, a directory in the file's place —
    and keeps its traceback.
    """
    if isinstance(exc, FileNotFoundError):
        _log.warning(
            "namespace %r: file %r does not exist yet: %s", label, path, exc,
        )
        return
    _log.error(
        "namespace %r: file %r could not be loaded: %s",
        label, path, exc, exc_info=exc,
    )


def _report_write_failure(label: str, path: str, exc: BaseException) -> None:
    """Report one file that could not be written back."""
    _log.error(
        "namespace %r: file %r could not be written back: %s",
        label, path, exc, exc_info=exc,
    )


class Configue:
    """Facade over a group of named :class:`~albuswall.configue.models.Namespace`.

    It knows nothing about *which* application it serves: the config file and the
    application's own declarations are registered by
    :func:`albuswall.configue.bootstrap.declare_config`.
    """

    def __init__(
        self,
        namespaces: Optional[Mapping[str, Namespace] | Iterable[tuple[str, Namespace]]] = None,
        *,
        base_dir: Optional[ConfigFile] = None,
    ):
        """Build the facade.

        :param base_dir: default base dir for the relative sources of **this
            facade's namespaces**. It is written into every namespace it owns whose
            ``Namespace.base_dir`` is still unset, and remembered for the ones
            :meth:`new_namespace` adds later; a namespace that names its own is
            never touched, and neither is anything outside this facade. ``None``
            (the default) declares no facade default, and so does a blank string:
            the process-wide default belongs to
            :func:`albuswall.configue.loader.set_base_dir`.
        """
        self._base_dir: Optional[Path] = as_base_dir(base_dir)
        if namespaces is None:
            namespaces = {DEFAULT_NAMESPACE_NAME: DefaultNamespace}
        table = dict(namespaces)
        for name, ns in table.items():
            if not isinstance(ns, Namespace):
                raise TypeError(
                    f"namespace {name!r} must be a Namespace, "
                    f"got {type(ns).__name__}"
                )
        self._namespaces: dict[str, Namespace] = table
        for ns in table.values():
            self._inherit(ns)

    # ── name table ──────────────────────────────────────────
    @property
    def namespaces(self) -> dict[str, Namespace]:
        """Copy of the name table; mutating it does not touch the facade."""
        return dict(self._namespaces)

    def get_namespace(self, ref: NamespaceRef) -> Namespace:
        """Namespace by name or by object; unknown names raise KeyError."""
        if isinstance(ref, Namespace):
            return ref
        try:
            return self._namespaces[ref]
        except KeyError:
            raise KeyError(f"namespace not registered: {ref!r}") from None

    def new_namespace(
        self,
        new_ns: Optional[Namespace] = None,
        name: Optional[str] = None,
        *,
        base_dir: Optional[ConfigFile] = None,
    ) -> Namespace:
        """Register a namespace (creating one when ``new_ns`` is None) and return it.

        ``name=None`` → ``Namespace_<id>``; a taken name becomes ``<name>(0)``,
        ``(1)`` … ``base_dir``, when given, becomes the namespace base dir whether
        it was created here or passed in; without one the namespace inherits the
        facade's (:meth:`__init__`). Re-registering a known namespace is idempotent,
        but it still applies a ``base_dir`` given now.
        """
        if new_ns is None:
            new_ns = _new_namespace(base_dir=base_dir)

        if base_dir is not None and new_ns.base_dir != base_dir:
            new_ns.base_dir = base_dir

        self._inherit(new_ns)                 # the facade default, if any

        if self._name_of(new_ns) is not None:
            return new_ns                     # same namespace twice → idempotent

        if name is None:
            name = f"{NAMESPACE_MODIFIER_PREFIX}_{new_ns.id}"

        self._namespaces[self._unique_name(name)] = new_ns
        return new_ns

    # ── loading ─────────────────────────────────────────────
    def load(
        self,
        namespaces: Optional[Union[NamespaceRef, Iterable[NamespaceRef]]] = None,
        *,
        force_file: bool = True,
        on_error: Optional[LoadErrorReporter] = None,
        **loader_kwargs,
    ) -> dict[str, int]:
        """Read the files of the given namespaces; returns ``{name: leaves}``.

        The guarded verb: only the manually registered files that have not been read
        yet are read, so calling it twice costs nothing the second time.
        ``force_file`` therefore stays about the files-table row, not about
        re-reading; :meth:`reload` is the verb for that.

        :param namespaces: namespace / name / iterable of them; ``None`` means all.
        :param on_error: called as ``on_error(namespace_label, file_key, exc)`` for
            every file that could not be read; ``None`` is this verb's reporter — one
            ERROR log line per file, then carry on.
        :return: ``{namespace name: leaves applied}``

        An unknown *namespace* name is an error of the caller, not of a file, so it
        raises ``KeyError`` before anything is read. One rule to rely on and one
        limit to respect, both :func:`albuswall.configue.loader.load`'s: a node has
        one path however the file spells it, and a file that writes one entry twice
        yields one value whose winner is the reader's behaviour, not this contract.

        ``**loader_kwargs`` reaches the loader unchanged, and that includes the two
        flags: ``force_file`` (a files-table row may be re-registered) and
        ``auto_register`` (the loader may create the rows its read finds — **off**
        by default, so a key nobody declared is skipped and reported instead of
        becoming a setting).
        """
        return self._apply(
            load_file,
            namespaces,
            purpose="loaded",
            report=_report_load_failure if on_error is None else on_error,
            force_file=force_file,
            **loader_kwargs,
        )

    def reload(
        self,
        namespaces: Optional[Union[NamespaceRef, Iterable[NamespaceRef]]] = None,
        *,
        force_file: bool = True,
        on_error: Optional[LoadErrorReporter] = None,
        **loader_kwargs,
    ) -> dict[str, int]:
        """Read the files of the given namespaces *again*, overwriting their values.

        The bypassing verb: it goes straight to
        :func:`albuswall.configue.loader.reload`, so files that :meth:`load` would
        leave alone are parsed and applied a second time. Rows written that way end
        loaded and clean exactly like a first read.

        Everything else — which files count as registered, the warning for implicit
        rows, the per-file error reporting, the return shape — is :meth:`load`'s,
        because both go through :meth:`_apply`.
        """
        return self._apply(
            reload_file,
            namespaces,
            purpose="loaded",
            report=_report_load_failure if on_error is None else on_error,
            force_file=force_file,
            **loader_kwargs,
        )

    def flush(
        self,
        namespaces: Optional[Union[NamespaceRef, Iterable[NamespaceRef]]] = None,
        *,
        on_error: Optional[LoadErrorReporter] = None,
    ) -> dict[str, int]:
        """Write back the changed rows of the given namespaces' files.

        The writing verb, and the mirror of :meth:`load`: it goes to
        :func:`albuswall.configue.writer.flush` for every *manual* file, and a file
        with nothing dirty is left alone (0 entries) instead of being rewritten.

        Only what a caller changed is written, into the file as it is on disk, so a
        flush is a merge: comments, layout and the values this run was not asked
        about survive. A file that cannot be written back is handed to ``on_error``
        and skipped, and the remaining files and namespaces are still flushed. The
        merge never invents structure: a row is written where its path says it is,
        and a file that repeats an entry is not preserved as a repeat.

        A row a caller asked to *delete* (:func:`albuswall.configue.registry.delete_value`)
        is not written: its entry is removed from the file, and a container row
        takes its whole subtree with it — the section header included when nothing
        else was left under it.

        :param namespaces: namespace / name / iterable of them; ``None`` means all.
        :param on_error: called as ``on_error(namespace_label, file_key, exc)`` for
            every file that could not be written back; defaults to one ERROR log
            line, pass a callback that re-raises to make a failure fatal.
        :return: ``{namespace name: entries written}``
        """
        return self._apply(
            flush_file,
            namespaces,
            purpose="written back",
            report=_report_write_failure if on_error is None else on_error,
        )

    def _apply(
        self,
        read: Callable[..., int],
        namespaces: Optional[Union[NamespaceRef, Iterable[NamespaceRef]]],
        *,
        purpose: str,
        report: LoadErrorReporter,
        **verb_kwargs,
    ) -> dict[str, int]:
        """The one loop every verb runs; ``read`` is ``load`` / ``reload`` / ``flush``.

        Only files some caller registered on purpose are read; a file row created
        implicitly by a declaration is announced with a warning and skipped, since
        nobody ever said where it should be read from.

        One bad file never decides the others: a file that cannot be read is handed
        to ``report`` and skipped, and both the remaining files of that namespace and
        the remaining namespaces are still read. What was applied before the failure
        is kept — loading is not a transaction — so the returned count is the number
        of leaves actually written.

        :param read: the per-file verb: a loader entry point or ``flush``.
        :param purpose: how the *warning* for an implicitly registered file reads —
            ``"loaded"`` or ``"written back"``. Message text only; each verb passes
            ``report=``, so a typo here can only change a warning.
        :param report: called as ``report(namespace_label, file_key, exc)`` for every
            file that could not be read. A reporter that re-raises makes a single
            failure fatal again.
        :param verb_kwargs: passed through to ``read``.

        Registered keys keep the spelling they were registered with, so the loader
        re-applies the same base-dir rule on every read.
        """
        applied: dict[str, int] = {}
        for ns in self._iter_namespaces(namespaces):
            label = self._label_of(ns)
            manual: list[str] = []
            implicit: list[str] = []
            for path, row in ns.files.items():      # snapshot order = registration order
                (manual if row.manual else implicit).append(path)
            for path in implicit:
                _log.warning(
                    "namespace %r: file %r was never registered explicitly, "
                    "skipping it; call register_file() to have it %s",
                    label,
                    path,
                    purpose,
                )
            total = 0
            for path in manual:
                try:
                    total += read(ns, path, **verb_kwargs)
                except Exception as exc:        # one file failing says nothing of the rest
                    report(label, path, exc)
            applied[label] = total
        return applied

    # ── internals ───────────────────────────────────────────
    def _inherit(self, ns: Namespace) -> None:
        """Hand the facade default base dir to ``ns`` — and only to ``ns``.

        A namespace that names its own base dir is untouched (it already says more),
        and a facade that declares none says nothing about the base dir at all: it
        never takes one away.
        """
        if self._base_dir is not None and ns.base_dir is None:
            ns.base_dir = self._base_dir

    def _name_of(self, ns: Namespace) -> Optional[str]:
        """Registered name of a namespace object, or None."""
        for name, candidate in self._namespaces.items():
            if candidate is ns:
                return name
        return None

    def _label_of(self, ns: Namespace) -> str:
        """Name to report for a namespace; falls back to the generated one."""
        return self._name_of(ns) or f"{NAMESPACE_MODIFIER_PREFIX}_{ns.id}"

    def _unique_name(self, name: str) -> str:
        """``name``, or ``name(0)`` / ``name(1)`` … when taken."""
        if name not in self._namespaces:
            return name
        for i in itertools.count():
            candidate = f"{name}({i})"
            if candidate not in self._namespaces:
                return candidate
        raise AssertionError("unreachable")  # pragma: no cover

    def _iter_namespaces(
        self,
        refs: Optional[Union[NamespaceRef, Iterable[NamespaceRef]]],
    ) -> list[Namespace]:
        if refs is None:
            return list(self._namespaces.values())
        if isinstance(refs, (Namespace, str)):
            return [self.get_namespace(refs)]
        return [self.get_namespace(r) for r in refs]

    # ── sugar ───────────────────────────────────────────────
    def __contains__(self, ref: object) -> bool:
        if isinstance(ref, Namespace):
            return any(ns is ref for ns in self._namespaces.values())
        return ref in self._namespaces

    def __len__(self) -> int:
        return len(self._namespaces)

    def __iter__(self):
        return iter(self._namespaces)

    def __repr__(self) -> str:
        body = ", ".join(f"{n}={ns.id}" for n, ns in self._namespaces.items())
        return f"{type(self).__name__}({{{body}}})"
