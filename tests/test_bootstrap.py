# test_bootstrap: the project-level boot, with only the main loop mocked.

"""``main.main()`` assembles four fragments: the startup log buffer + ``Runtime``,
the boot (``entry.main._boot``), ``app.exec()``, and a main loop that blocks until a
signal.

The only fragment a test cannot run as-is is the loop, so this module keeps the
real boot and rebuilds the rest around a bounded one:

* :class:`BoundedHeadlessLoop` **derives from the shipped**
  :class:`~albuswall.core.main_loop.HeadlessMainLoop` and adds a single deadline:
  after :data:`BOOT_SECONDS` it calls ``quit()``, so ``run()`` ends exactly the way
  a signal would end it, with code ``0``;
* :func:`_main` is ``main._main`` re-assembled: it claims ``main_loop`` through
  ``app.set_slot`` *before* ``entry.main._boot(app)``, so the boot's own
  ``resolve_option("main_loop")`` picks the bounded loop up instead of the option
  ``[plugin] main_loop`` would have chosen, then calls the real ``_boot`` and the
  real ``app.exec()``;
* the case wraps that in ``Runtime(MemoryCacheHandler())`` like ``main()`` does, so
  the top-level exception mapping and the exit-hook teardown are covered too.

Every platform directory the boot touches is redirected under ``tmp_path`` (the
``XDG_*`` / ``TMPDIR`` variables ``platform_path`` reads at call time), so the case
never seeds or reads the user's real config, cache, state or runtime directory.
The boot mutates process-wide state (hooks, signal handlers, the thread exception
hook); :func:`clean_process_state` puts all three back afterwards.

The declaration table needs the same treatment
==============================================

``tests/conftest.py`` clears the global ``DefaultNamespace`` before *every* case
(``clean_default_namespace``), and that is the right isolation for unit tests:
they declare their own classes inside the case. A boot case is the exception —
the declarations it needs were made at **collection time**, when this module
imported ``albuswall.entry.main`` (which pulls in ``entry.bootstrap`` and with it the
module-level ``@configclass ... Confs``, plus whatever that import chain declares).
Clearing the table afterwards leaves those rows unregistered, and the boot's
``debug_enabled()`` read raises ``ItemNotRegisteredError``.

So this module snapshots the declaration table at collection (:data:`_DECLARED`)
and puts it back after the clear (:func:`restore_declarations`): rows and id
sequence, never runtime values. The boot then starts from the same declaration
state a real process has — config *values* are still whatever the boot reads from
its sandboxed files.
"""

from __future__ import annotations

import signal
import threading
import time
from collections.abc import Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest

from albuswall.configue import DefaultNamespace
from albuswall.configue.bootstrap import Files, Paths
from albuswall.core import Application, ExitCode, Runtime, hooks_map
from albuswall.core.main_loop import HeadlessMainLoop
from albuswall.entry.main import _boot
from albuswall.log.handlers import MemoryCacheHandler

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


# ---------------------------------------------------------------------------
# 收集期的声明表：清空之前快照，清空之后放回
# ---------------------------------------------------------------------------
def snapshot_declarations(namespace: DefaultNamespace) -> dict[str, Any]:
    """声明表快照：文件行 / 条目 / 候选源 / id 序列 / 转换器与工厂。

    **不含** ``item_states``（运行期的值）：用例只要「行已声明」，值一律由启动
    流程自己从沙箱化的配置文件里读。
    """
    return {
        "files": dict(namespace.files),
        "config_items": dict(namespace.config_items),
        "item_choices": dict(namespace.item_choices),
        "file_id": namespace.file_ids.current,
        "converters": dict(namespace.converters),
        "factories": dict(namespace.factories),
    }


def restore_declarations(
        namespace: DefaultNamespace,
        declared: Mapping[str, Any],
) -> None:
    """把 :func:`snapshot_declarations` 的快照并回（刚被清空的）声明表。

    并而不是覆盖：快照之后、用例之前可能已经有人补登记过行。``file_ids`` 只
    往前推 —— 回退会让新文件拿到被别人占用过的 id。
    """
    namespace.files.update(declared["files"])
    namespace.config_items.update(declared["config_items"])
    namespace.item_choices.update(declared["item_choices"])
    namespace.file_ids.current = max(
        namespace.file_ids.current, declared["file_id"])
    namespace.converters.update(declared["converters"])
    namespace.factories.update(declared["factories"])


#: 收集期（import 本模块）就已经注册好的声明行，见模块 docstring。
#: 必须在任何用例跑之前抓：``tests/conftest.py`` 的 autouse fixture 一开场就
#: ``DefaultNamespace.clear()`` 了。
_DECLARED = snapshot_declarations(DefaultNamespace)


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
    """``main._main`` with the loop mocked: claim the option, boot, then exec.

    The value is claimed *before* ``_boot``: ``_boot`` resolves ``main_loop`` in its
    fourth phase (``app.resolve_option``), and an explicit value beats the option
    the configuration would have picked.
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


@pytest.fixture(autouse=True)
def keep_declared_rows(clean_default_namespace: None) -> Iterator[None]:
    """把收集期的声明行放回 ``clean_default_namespace`` 清空过的表里。

    依赖 ``clean_default_namespace`` 是为了**定序**：那个 autouse fixture 先清，
    清完这里立刻补回声明（值不动）。用例结束不需要还原 —— 收尾时
    ``clean_default_namespace`` 会再清一次，本来要的就是干净。
    """
    restore_declarations(DefaultNamespace, _DECLARED)
    yield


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

    # the boot really ran: the config facade is in the container and the main loop
    # option was resolved, published into the container, started and stopped
    container = Application.container()
    assert container.require("config") is container.require("configue")
    options = Application.instance().options
    loop = options.resolved("main_loop")
    assert isinstance(loop, BoundedHeadlessLoop)
    assert container.require("main_loop") is loop
    assert loop.code == ExitCode.OK
    assert options.started("main_loop") is True

    # the two databases are two files in two directories: user data under
    # ``[path] data``, the deletable cache under ``[path] cache``
    main_db = Path(Paths().data) / Files().db
    cache_db = Path(Paths().cache) / Files().cache_db
    assert main_db.is_file()
    assert cache_db.is_file()
    assert main_db.parent != cache_db.parent

    # the exit hooks ran (``Runtime`` + ``app.finally_``): ours was called once
    assert exits == ["exit"]

    # ...and the loop stopped without leaving its timer behind
    assert loop.timer is not None
    assert not loop.timer.is_alive()
