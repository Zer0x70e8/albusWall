#
"""``DeviceTriggerService`` —— 设备接入触发器（``DeviceTriggerHandler`` 的默认实现）。

为什么是轮询而不是 udev
-----------------------
仓库自带的依赖只有 ``psutil`` / ``apscheduler`` / ``pillow`` / ``pyside6``，
没有 ``pyudev``；而 pyudev 只有 Linux 才有，macOS / Windows 各是一套完全不同的
API。轮询"设备在不在"（``/dev`` 节点 / 盘符 / SMB 端口）三平台同一套代码、
失败面最小，代价只是几秒的延迟和一个几乎不耗 CPU 的线程 —— 对"插上移动硬盘
自动导入"这种场景完全够用。协议本身（:class:`DeviceTriggerHandler`）没有假设
实现方式，将来要接 udev / WM_DEVICECHANGE，换一个实现即可。

触发语义
--------
* **只在状态翻转时**回调：插入 → 回调一次；拔出 → 回调一次。持续在场不会
  反复唤醒扫描（每次唤醒都可能触发一次提权挂载，反复唤醒是灾难）。
* **拔出不吞掉**：设备离开后 ``source_path`` 会变成空目录 / 不存在的路径，
  状态层据此把源从跟踪集里剔除。反向（插入）时再拉回来。
* 键是触发主体（``ingest_source.id``），目标是设备标识；一个设备可以对应
  多个源，翻转时这些源一起回调。
* 回调**在轮询线程**里执行：出站链路固定发射 ``trigger_refresh_signal``，
  接收方（``SourceStateService``）自己负责搬回主线程。
"""

from __future__ import annotations

import threading
from typing import Callable, Dict, Mapping, Optional

from albuswall.dto.trigger import TriggerConfig
from albuswall.log import Logger, getLogger

from .detect import device_present

__all__ = ["POLL_INTERVAL", "DeviceTriggerService"]

_logger: Logger = getLogger(__name__)

#: 默认轮询间隔（秒）。
#:
#: 5 秒是"插上硬盘到开始导入"的体感延迟上限，而每次轮询只是一次 ``stat``
#: （SMB 共享除外，那里是 1 秒超时的 TCP 探测）。
POLL_INTERVAL = 5.0


class DeviceTriggerService:
    """把"设备接入 / 拔出"翻译成 ``update_callback(key)``。

    ``key`` 的类型由调用方决定（本仓库里是 ``ingest_source.id``，即 ``int``）。
    """

    def __init__(
            self,
            update_callback: Callable[[object], None],
            *,
            interval: float = POLL_INTERVAL,
            probe: Optional[Callable[[str], bool]] = None,
            logger: Optional[Logger] = None,
    ) -> None:
        self._callback = update_callback
        self._interval = max(0.1, float(interval))
        self._probe = probe or device_present
        self._logger = logger or _logger

        self._configs: Dict[object, TriggerConfig] = {}
        self._targets: Dict[object, str] = {}
        #: 上次观测到的在场状态；``None`` 表示"还没有基线"（不触发回调）。
        self._presence: Dict[str, Optional[bool]] = {}

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._started = False

    # ------------------------------------------------------------------ 自省
    @property
    def started(self) -> bool:
        return self._started

    @property
    def targets(self) -> Mapping[object, str]:
        """当前受监视的 ``key -> device`` 映射快照。"""
        with self._lock:
            return dict(self._targets)

    # ------------------------------------------------------------------ 生命周期
    def start(self, configs: Mapping[object, TriggerConfig]) -> None:
        """登记配置并启动轮询线程（幂等：重复调用相当于 reload）。"""
        with self._lock:
            self._configs = dict(configs)
            self._rebuild_targets_locked()
            self._refresh_baseline_locked()

        if self._started:
            self._logger.debug(
                "Device trigger already started; configuration replaced "
                "(targets=%s)", sorted(set(self._targets.values())),
            )
            return

        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="albuswall-device-trigger",
            daemon=True,
        )
        self._thread.start()
        self._started = True
        self._logger.info(
            "Device trigger started (interval=%.1fs, targets=%s)",
            self._interval, sorted(set(self._targets.values())),
        )

    def stop(self, timeout: float = 5.0) -> None:
        """停止轮询线程。幂等。"""
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=timeout)
        self._thread = None
        self._started = False
        with self._lock:
            self._configs.clear()
            self._targets.clear()
            self._presence.clear()
        self._logger.info("Device trigger stopped")

    # ------------------------------------------------------------------ 配置
    def upsert(self, key: object, config: TriggerConfig) -> None:
        """登记 / 替换一个键；新设备立即取一次基线（不触发回调）。"""
        target = _target_of(config)
        with self._lock:
            self._configs[key] = config
            if target:
                self._targets[key] = target
                if target not in self._presence:
                    self._presence[target] = self._safe_probe(target)
            else:
                self._targets.pop(key, None)
        self._logger.debug("Device trigger upsert key=%s target=%s", key, target)

    def remove(self, key: object) -> None:
        """注销一个键（设备不再受监视；不存在时是 no-op）。"""
        with self._lock:
            self._configs.pop(key, None)
            self._targets.pop(key, None)
            live = set(self._targets.values())
            for target in list(self._presence):
                if target not in live:
                    self._presence.pop(target, None)
        self._logger.debug("Device trigger removed key=%s", key)

    # ------------------------------------------------------------------ 轮询
    def poll_once(self) -> list[object]:
        """轮询一次，返回**状态发生翻转**的键列表（不执行回调）。

        公开出来是为了可测：单测直接驱动它，不需要等真实时间。
        """
        with self._lock:
            targets = set(self._targets.values())
            presence = dict(self._presence)
            targets_by_key = dict(self._targets)

        changed: list[object] = []
        for target in sorted(targets):
            present = self._safe_probe(target)
            previous = presence.get(target)
            with self._lock:
                self._presence[target] = present
            if previous is None or previous == present:
                continue
            self._logger.info(
                "Device %s %s", target,
                "attached" if present else "detached",
            )
            changed.extend(
                key for key, bound in targets_by_key.items() if bound == target
            )
        return changed

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                for key in self.poll_once():
                    self._dispatch(key)
            except Exception:  # noqa: BLE001 —— 轮询线程不能死
                self._logger.exception(
                    "Device trigger poll failed; continuing with the next tick"
                )
            if self._stop.wait(self._interval):
                break

    def _dispatch(self, key: object) -> None:
        try:
            self._callback(key)
        except Exception:  # noqa: BLE001 —— 单个键的失败不拖垮轮询
            self._logger.exception(
                "Device trigger callback failed for key=%s", key
            )

    # ------------------------------------------------------------------ 内部
    def _rebuild_targets_locked(self) -> None:
        targets: Dict[object, str] = {}
        for key, config in self._configs.items():
            target = _target_of(config)
            if target:
                targets[key] = target
        self._targets = targets

    def _refresh_baseline_locked(self) -> None:
        """给所有目标取一次"现在"的在场状态，作为后续翻转比较的基线。

        启动瞬间**不**触发回调：服务层启动时本来就会跑一轮全量对账，
        这里再触发只会重复一次扫描。
        """
        live = set(self._targets.values())
        for target in live:
            if self._presence.get(target) is None:
                self._presence[target] = self._safe_probe(target)
        for target in list(self._presence):
            if target not in live:
                self._presence.pop(target, None)

    def _safe_probe(self, target: str) -> bool:
        try:
            return bool(self._probe(target))
        except Exception:  # noqa: BLE001 —— 探测不该抛；抛了视为不在场
            self._logger.debug(
                "Device probe failed for %s; treating as absent",
                target, exc_info=True,
            )
            return False


def _target_of(config: Optional[TriggerConfig]) -> Optional[str]:
    """从 ``TriggerConfig`` 里取设备标识（空串归一成 ``None``）。"""
    if config is None:
        return None
    device = getattr(getattr(config, "device_trigger", None), "target", None)
    if not device:
        return None
    text = str(device).strip()
    return text or None
