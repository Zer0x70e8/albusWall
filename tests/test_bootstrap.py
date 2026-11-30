# test_bootstrap: the project-level boot, with only the main loop mocked.

"""``main.main()`` assembles four fragments: the startup log buffer + ``Runtime``,
the boot (``main._boot``), ``app.exec()``, and a main loop that blocks until a
signal.

The only fragment a test cannot run as-is is the loop, so this module keeps the
real boot and rebuilds the rest around a bounded one:

* :class:`BoundedHeadlessLoop` **derives from the shipped**
  :class:`~albuswall.core.main_loop.HeadlessMainLoop` and adds a single deadline:
  after :data:`BOOT_SECONDS` it calls ``quit()``, so ``run()`` ends exactly the way
  a signal would end it, with code ``0``;
* :func:`_main` is ``main._main`` re-assembled: it claims the ``main_loop`` slot
  *before* ``main._boot(app)``, so the boot's own ``resolve_slot("main_loop")``
  picks the bounded loop up, then calls the real ``_boot`` and the real
  ``app.exec()``;
* the case wraps that in ``Runtime(MemoryCacheHandler())`` like ``main()`` does, so
  the top-level exception mapping and the exit-hook teardown are covered too.

Every platform directory the boot touches is redirected under ``tmp_path`` (the
``XDG_*`` / ``TMPDIR`` variables ``platform_path`` reads at call time), so the case
never seeds or reads the user's real config, cache, state or runtime directory.
The boot mutates process-wide state (hooks, signal handlers, the thread exception
hook); :func:`clean_process_state` puts all three back afterwards.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from albuswall.core import Application, ExitCode, Runtime, hooks_map
from albuswall.core.main_loop import HeadlessMainLoop
from albuswall.log.handlers import MemoryCacheHandler
from albuswall.main import _boot

pytestmark = [pytest.mark.bootstrap, pytest.mark.full]

#: How long the boot is allowed to run before the loop quits itself.
BOOT_SECONDS = 5.0

#: Timing slack: boot, seeding, log setup and the exit hooks all sit around the
#: fixed 5 s of looping, so the elapsed time is asserted as an interval.
TOLERANCE_SECONDS = 1.0

#: Hooks are process-global (``Application.on_*``); the case restores these lists.
_HOOK_NAMES = ("boot", "init", "loop", "exit")

#: Platform directory variables read by ``albuswall.utils.platform_path``.
_DIR_VARS = (
    "XDG_CONFIG_HOME",
    "XDG_CACHE_HOME",
    "XDG_DATA_HOME",
    "XDG_STATE_HOME",
    "XDG_RUNTIME_DIR",
    "TMPDIR",
)


class BoundedHeadlessLoop(HeadlessMainLoop):
    """The shipped headless loop plus a deadline: ``quit()`` after ``seconds``.

    Nothing else changes: callbacks queued with ``call_soon()`` are still drained,
    ``quit()`` still only sets the stop event, and ``run()`` still returns
    ``self.code`` — so this is the same loop a SIGINT would stop.
    """

    def __init__(self, seconds: float = BOOT_SECONDS) -> None:
        super().__init__()
        self.seconds = seconds
        self.timer: threading.Timer | None = None

    def run(self) -> int:
        self.timer = threading.Timer(self.seconds, self.quit)
        self.timer.daemon = True
        self.timer.start()
        try:
            return super().run()
        finally:
            if self.timer is not None:
                self.timer.cancel()


def _main(app: Application) -> ExitCode:
    """``main._main`` with the loop mocked: claim the slot, boot, then exec.

    The slot is claimed *before* ``_boot``: ``_boot`` resolves ``main_loop`` in its
    fourth phase, and an explicit value wins without arbitration.
    """
    app.set_slot("main_loop", BoundedHeadlessLoop(BOOT_SECONDS))
    _boot(app)
    return app.exec()


@pytest.fixture(autouse=True)
def sandbox_platform_dirs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point every platform directory at ``tmp_path`` before the boot reads it."""
    for var in _DIR_VARS:
        target = tmp_path / var.lower()
        target.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(var, str(target))
    return tmp_path


@pytest.fixture(autouse=True)
def clean_process_state() -> Iterator[None]:
    """Restore what the boot mutates process-wide: hooks, signals, thread hook."""
    saved_hooks = {name: list(hooks_map[name]) for name in _HOOK_NAMES}
    saved_signals = {
        sig: signal.getsignal(sig) for sig in (signal.SIGINT, signal.SIGTERM)
    }
    saved_thread_hook = threading.excepthook
    yield
    for name, hooks in saved_hooks.items():
        hooks_map[name][:] = hooks
    for sig, handler in saved_signals.items():
        try:
            signal.signal(sig, handler)
        except (ValueError, OSError):        # not the main thread: nothing to restore
            pass
    threading.excepthook = saved_thread_hook


def test_project_bootstrap() -> None:
    """The whole boot, looped for exactly 5 s, then stopped by the loop itself."""
    exits: list[str] = []
    Application.on_exit(lambda: exits.append("exit"))

    started = time.monotonic()
    code = Runtime(MemoryCacheHandler()).run_app(_main)
    elapsed = time.monotonic() - started

    # the bounded loop returned 0, and it did so on its own deadline
    assert code == ExitCode.OK
    assert BOOT_SECONDS <= elapsed < BOOT_SECONDS + TOLERANCE_SECONDS

    # the boot really ran: the config facade is in the container and the slot was
    # resolved, started and stopped
    container = Application.container()
    assert container.require("config") is container.require("configue")
    slot = Application.instance().slots.get("main_loop")
    assert isinstance(slot.resolved, BoundedHeadlessLoop)
    assert slot.resolved.code == ExitCode.OK
    assert slot.started is True

    # the exit hooks ran (``Runtime`` + ``app.finally_``): ours was called once
    assert exits == ["exit"]

    # ...and the loop stopped without leaving its timer behind
    assert slot.resolved.timer is not None
    assert not slot.resolved.timer.is_alive()
