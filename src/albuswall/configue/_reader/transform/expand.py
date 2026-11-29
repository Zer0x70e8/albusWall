# _reader.transform.expand: reference (Include) -> the entries it stands for.

"""An ``Include`` event is a *reference*: "the content of these sections belongs here
as well". The loader only knows leaves, so this layer rewrites every Include into
plain Raws before flattening. It is format-neutral — INI's ``@include`` is merely the
one construct that emits the event today — and the loader only enters it for a format
whose ``FormatSpec`` declares ``references``.

Readers stay streaming; expansion is the one step that buffers, because a target may
appear further down the same source. That is also why ``Include`` stays an event: the
reader *describes* the reference, this layer owns the scope rules.
"""

from __future__ import annotations

import logging
from typing import Iterable, Iterator

from ...types import NodeKey
from ..events import Include, Raw

__all__ = ["expand"]

#: Reported, never raised: one unusable directive must not cost the whole file.
_log = logging.getLogger(__name__)


def expand(events: Iterable[Raw | Include | object]) -> Iterator[Raw]:
    """Inline every :class:`Include`, keeping everything else in document order.

    Inlining a target ``T`` into section ``S`` re-emits every event whose path lies
    under ``T`` with that prefix replaced by ``S``. Membership is a path *prefix*, so
    ``@include = base`` also brings ``[base.x]`` along, and an include found inside an
    inlined section moves with it.

    Lenient like the parser: a self-including section, a cycle and a target that
    defines no content are logged and skipped, never raised. The same section may be
    inlined more than once, and the registry keeps the last value written.
    """
    stream = [event for event in events if isinstance(event, (Raw, Include))]
    for event in stream:
        if isinstance(event, Include):
            yield from _inline(stream, event, event.section, ())
        else:
            yield event


def _inline(
    stream: list[Raw | Include],
    include: Include,
    section: NodeKey,
    stack: tuple[NodeKey, ...],
) -> Iterator[Raw]:
    """Events of every target of ``include``, rebased onto ``section``.

    ``stack`` holds the targets already being inlined, which stops a cycle
    (``[a] @include = b`` + ``[b] @include = a``) from expanding forever.
    """
    for target in include.targets:
        if target == section or target in stack:
            chain = (*stack, section, target)
            _log.warning(
                "%s: circular Include %r (chain: %s); skipped",
                include.origin.source,
                _name(target),
                " -> ".join(_name(link) for link in chain),
            )
            continue

        found = False
        for event in stream:
            if isinstance(event, Raw):
                if _under(event.path, target):
                    found = True
                    yield _rebased(event, section, len(target))
            elif _under(event.section, target):
                found = True
                inner = section + event.section[len(target):]
                yield from _inline(stream, event, inner, stack + (target,))

        if not found:
            _log.warning(
                "%s: Include %r defines no content; skipped",
                include.origin.source, _name(target),
            )


def _under(path: NodeKey, target: NodeKey) -> bool:
    """Whether ``path`` lies under ``target``; the empty target covers all."""
    return path[:len(target)] == target


def _rebased(event: Raw, section: NodeKey, depth: int) -> Raw:
    """``event`` with its included prefix replaced by the including section.

    Only the path changes: the origin still points at the line that was written, and
    an attached comment travels with its value.
    """
    return event._replace(path=section + event.path[depth:])


def _name(section: NodeKey) -> str:
    """Readable section name for the warnings; root has no spelling of its own."""
    return ".".join(section) or "<root>"
