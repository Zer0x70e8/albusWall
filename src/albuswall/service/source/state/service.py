#
"""``SourceStateService`` —— 运行时数据层：源的**有效性判定 + 挂载 + 跟踪集**。

职责
----
它是 :class:`~albuswall.service.source.runtime.service.SourceRuntime`
**唯一的数据入口**：只有本层知道"哪些源该被扫描"，并把它翻译成 runtime
的四类对账计划（``added`` / ``rebuild`` / ``snapshot`` / ``removed``）。

具体做四件事：

1. 从 :class:`~albuswall.repositories.source.IngestSourceRepository` 读源
   配置，先用 :meth:`IngestSource.is_config_void` 排除**配置层面**不成立的源
   （虚拟根 / ``disabled`` / 缺路径 / 缺设备 / 挂载点非法）；
2. **设备源先确保可用再判环境**：设备没插上 → 不跟踪（等设备触发回调）；
   插上了 → 需要时自动挂载（``auto_mount``）→ 目录真的存在才跟踪。
   顺序很关键：设备源的 ``source_path`` 在挂载之前根本不存在，
   "先判目录再挂载"会让这类源永远进不了跟踪集（旧实现就是这个死锁）；
3. 维护 :class:`~albuswall.service.source.state.tracking.TrackingState`
   （唯一可变状态）；
4. 把变化分类后调 ``runtime.reconcile(...)``（全量）或 ``runtime.rescan``
   （单源强制重扫）。

可用性（:class:`~albuswall.common.enums.SourceAvailability`）
-----------------------------------------------------------
"该不该跟踪"（本层的内部结论）与"它的资产现在还能不能读"（对外事实）是
同一份判定，但**受众不同**：前者只给 runtime 用，后者要给读路径用。

* 内部：``_usable()`` 仍然只回答布尔（``ONLINE`` 才算可用）；
* 对外：每次判定都会把结果记进 ``_availability``，并由
  :meth:`availability_snapshot` / :meth:`availability_of` 暴露出去，
  变化时广播 ``availability_changed``（``source_ids`` 元组）。

为什么要广播而不是让读路径自己算：拔盘那一刻没有任何一行 DB 变化，
读路径（相册列表 / 缩略图）只能靠**事件**知道"整源资产不能看了"。
消费方是 :class:`~albuswall.service.availability.service.AvailabilityService`
（它把"当前离线源"翻译成 SQL 排除集）。

判定时机与"陈旧"的边界：本层只在**有事件**时重判（启动、源增删改、
回收站、设备触发、``refresh_all``）。非设备源（例如 fstab 挂载的内置盘）
被系统 umount 时没有任何事件，可用性会停在旧值 —— 这类场景请用
``source.availability --refresh`` 显式重判，本层**不**引入后台轮询：
宿主机上死掉的网络挂载会让每次 ``is_dir()`` 变成一个可能挂住的系统调用。

**不做**：不写 ``ingest_source``（那是 command 层）、不建 executor / 不提交
任务（那是 runtime 层）、不管触发器配置（那是 trigger 层）。

数据流
------
::

    source_created ─┐
    source_changed ─┼─→ _reconcile_one ─┐
    source_deleted ─┤                   ├─→ runtime.reconcile(...)
    trash_changed ──┘                   │
    start() ─→ _apply_full_snapshot ────┘
    trigger_refresh_signal ─→ refresh_source ─→ _reconcile_one + runtime.rescan

设备的**事件**从哪来
--------------------
不是本层轮询的：``infrastructure/mount/device_trigger.py`` 盯着设备接入 /
拔出，翻转时发 ``trigger_refresh_signal``，装配层把它接到
:meth:`refresh_source`。本层因此只需要回答"现在该不该跟踪"，不需要知道
"设备什么时候插上"。这条链路同时也是**可用性**变化的来源：拔盘 → 设备
触发 → ``refresh_source`` → 判定降级为 ``DEVICE_OFFLINE`` → 广播。

线程契约
--------
公开入口在**主循环线程**执行 —— 由本服务的 ``_on_main`` 保证，不再"假设
调用方在主线程"：

* ``refresh_source`` —— ``trigger_refresh_signal`` 由触发器调度线程发射；
* ``mount_source``   —— 管理端点 / 命令入口。

信号槽（``_on_created`` / ``_on_changed`` / ``_on_deleted`` /
``_on_trash_changed``）由 ``SourceService`` 的写入口保证在主线程发射
（``Signal`` 同步派发），因此这些槽**不再**加一层排队。
``trash_changed`` 的 ``purged`` 分支跑在 reconciler 工作线程上：源行早已被
物理删除、本层也已把它踢出跟踪集，:meth:`_on_trash_changed` 直接 return，
绝不跨线程写 state。
"""

from __future__ import annotations

from pprint import pformat
from types import MappingProxyType
from typing import (
    TYPE_CHECKING, Dict, Mapping, Optional, Set, Tuple,
)

from albuswall.common.enums import SourceAvailability
from albuswall.dto.source.query import MANUAL_SOURCE_ID, IngestSource
from albuswall.infrastructure.mount import DeviceMounter, MountError
from albuswall.log import getLogger
from albuswall.repositories.source import IngestSourceRepository
from albuswall.service.shared import Described, MainThreadBound, emit_quietly
from albuswall.utils.signals import Signal, SignalDescriptor

from ..errors import SourceMountFailed, SourceNotFound, SourcePathInvalid
from ..runtime.service import SourceRuntime
from .tracking import TrackingState

if TYPE_CHECKING:  # 只为类型标注；运行时用鸭子类型，避免 import 顺序依赖
    from ...main_loop_service import MainLoopService

__all__ = ["SourceStateService"]

_logger = getLogger(__name__)

# ``_apply_full_snapshot`` 的返回形态：四类变更。
ReconcilePlan = Tuple[
    Dict[int, IngestSource],   # added
    Dict[int, IngestSource],   # rebuild
    Dict[int, IngestSource],   # snapshot
    Set[int],                  # removed_ids
]


def _config_void_state(source: IngestSource) -> SourceAvailability:
    """配置层面不成立时该报哪个状态（只用于诊断，不影响资产可见性）。

    ``is_config_void`` 把好几件事混在一个布尔里：用户禁用、缺路径、设备
    标识非法、挂载点非法、文件类型检查开关非法。这里把它们拆成两个能看懂
    的取值 —— ``DISABLED``（用户主动）与 ``INVALID``（配置写错）—— 因为
    排查方向完全不同：前者是"我关了它"，后者是"我填错了"。

    注意两者都**不**隐藏资产（见 :attr:`SourceAvailability.hides_assets`）。
    """
    return (
        SourceAvailability.DISABLED if source.disabled
        else SourceAvailability.INVALID
    )


class SourceStateService(Described, MainThreadBound):
    """源配置 → runtime 计划的翻译层（同时是可用性快照的唯一产地）。"""

    # 类属性 → 必须用 SignalDescriptor（lazy、实例间共享）。
    # 契约：cb(sender: SourceStateService, *, source_ids: tuple[int, ...])
    availability_changed = SignalDescriptor("availability_changed")

    def __init__(
            self,
            source_repo: IngestSourceRepository,
            runtime: SourceRuntime,
            *,
            source_created: Signal,
            source_changed: Signal,
            source_deleted: Signal,
            trash_changed: Signal,
            main_loop: "MainLoopService | None" = None,
            mounter: "DeviceMounter | None" = None,
    ) -> None:
        self._source_repo = source_repo
        self._runtime = runtime
        #: 设备挂载执行器。``None`` = 用默认实现（真实 ``mount(8)`` + 提权）；
        #: 单测注入 fake，避免真去改系统挂载表。
        self._mounter = mounter or DeviceMounter()
        #: 主线程调度器。``None`` = 直接同步执行（单测 / 未装配主循环）。
        self._main_loop = main_loop

        self._source_created = source_created
        self._source_changed_signal = source_changed
        self._source_deleted = source_deleted
        self._trash_changed = trash_changed

        # 唯一可变状态：被跟踪源的快照。任务表在 runtime 里，二者不共享。
        self._tracking = TrackingState()

        #: ``source_id -> SourceAvailability``：**对外**的可用性快照。
        #: 与 ``_tracking`` 同源判定但受众不同（tracking 只服务 runtime；
        #: 这份服务读路径与诊断）。只记真实源（虚拟根 ``id=0`` 恒不在其中）。
        self._availability: Dict[int, SourceAvailability] = {}

        self._started = False

    # ------------------------------------------------------------------ 日志
    def _describe_fields(self, *, verbose: bool):
        yield f"state={self._tracking}"
        yield f"availability={self.summary()}"
        if verbose:
            yield f"runtime={self._runtime:v}"
            yield f"mounter={type(self._mounter).__name__}"

    # ------------------------------------------------------------------ 视图
    @property
    def tracked_sources(self) -> Mapping[int, IngestSource]:
        """被跟踪源的只读视图（改不动底表，写路径必须走本服务内部）。"""
        return MappingProxyType(self._tracking.sources)

    def is_tracked(self, source_id: int) -> bool:
        return source_id in self._tracking

    @property
    def tracking(self) -> TrackingState:
        """底层容器（测试 / 诊断用；不要绕过本服务写它）。"""
        return self._tracking

    # ------------------------------------------------------------------ 可用性
    def availability_snapshot(self) -> Dict[int, SourceAvailability]:
        """``{source_id: 可用性}`` 的**副本**（调用方随便改，不影响本层）。

        只包含被判定过的真实源：虚拟根 / 已物理删除的源不在其中。
        没登记过的 ``source_id`` 请按 ``UNKNOWN`` 处理（见
        :meth:`availability_of`）。
        """
        return dict(self._availability)

    def availability_of(self, source_id: int) -> SourceAvailability:
        """单源可用性；没判定过（含虚拟根 / 已删除）返回 ``UNKNOWN``。"""
        return self._availability.get(int(source_id), SourceAvailability.UNKNOWN)

    def offline_source_ids(self) -> Tuple[int, ...]:
        """**当前离线**的源 id（升序去重）—— 读路径的 SQL 排除集。

        口径是 :attr:`SourceAvailability.hides_assets`：只有环境性离线
        （拔盘 / 挂载失败 / 目录不见了）会进来。``DISABLED`` / ``INVALID``
        **不**在这里 —— 禁用与配置错误的语义不是"资产看不见"，详见该枚举
        的 docstring。
        """
        return tuple(sorted(
            source_id
            for source_id, state in self._availability.items()
            if state.hides_assets
        ))

    def summary(self) -> Dict[str, int]:
        """``{状态值: 源数量}``（诊断 / CLI 用；只统计出现过的状态）。"""
        counts: Dict[str, int] = {}
        for state in self._availability.values():
            counts[state.value] = counts.get(state.value, 0) + 1
        return counts

    def refresh_all(self) -> Dict[int, SourceAvailability]:
        """重新判定**全部**源的可用性（并顺带做一次全量对账）。

        给"没有任何事件但环境变了"的场景用（例如非设备源被系统 umount）：
        CLI ``source.availability --refresh`` 走这里。返回刷新后的快照。
        线程边界：主线程（内部经 ``_on_main``）。
        """
        return self._on_main(self._refresh_all)

    def _refresh_all(self) -> Dict[int, SourceAvailability]:
        changed = self._reconcile_all()
        self._emit_availability(changed)
        _logger.info(
            "Availability refreshed: %d source(s), states=%s",
            len(self._availability), self.summary(),
        )
        return self.availability_snapshot()

    def _reconcile_all(self) -> Set[int]:
        """全量一轮：判定可用性 + 对账 + 返回"可用性变化"的源 id。

        ``start()`` 与 :meth:`_refresh_all` 共用这一段：

        1. 读**全部**未软删源（``get_source_candidates`` 不过滤 ``disabled``），
           分成"配置成立"与"配置不成立"两拨 —— 后者也要登记状态
           （``DISABLED`` / ``INVALID``），否则 ``source.availability`` 里会
          莫名其妙地看不到被禁用的源；
        2. 配置成立的交给 :meth:`_apply_full_snapshot`（含挂载与对账）；
        3. 清理**已经消失**（行被物理删除 / 软删）的可用性记录，避免排除集
           里留着一个不存在的 source_id。
        """
        candidates = self._source_repo.get_source_candidates()
        _logger.debug("Loading sources: candidates=%d", len(candidates))
        _logger.trace("Source candidates: %s", pformat(candidates))

        changed: Set[int] = set()
        latest: Dict[int, IngestSource] = {}
        for source in candidates:
            if source.id == MANUAL_SOURCE_ID:
                continue
            if source.is_config_void():
                state = _config_void_state(source)
                if self._record_availability(source.id, state):
                    changed.add(source.id)
                continue
            latest[source.id] = source

        added, rebuild, snapshot, removed_ids = self._apply_full_snapshot(
            latest, availability_changed=changed,
        )
        self._runtime.reconcile(
            added=added,
            rebuild=rebuild,
            snapshot=snapshot,
            removed_ids=removed_ids,
        )

        live_ids = {source.id for source in candidates}
        for source_id in list(self._availability):
            if source_id in live_ids:
                continue
            self._availability.pop(source_id, None)
            changed.add(source_id)
        return changed

    def _record_availability(
            self, source_id: int, state: SourceAvailability,
    ) -> bool:
        """登记单源可用性；返回"与上次不同"（= 需要广播）。"""
        previous = self._availability.get(source_id)
        if previous is state:
            return False
        self._availability[source_id] = state
        if previous is None:
            _logger.debug(
                "Source %d availability: %s", source_id, state.value,
            )
        elif state.is_online:
            _logger.info(
                "Source %d is back online (was %s)", source_id, previous.value,
            )
        else:
            # 掉线必须是 INFO 级别：它会让整源资产从默认读路径消失，
            # 用户看到"照片不见了"时要能在日志里找到这条。
            _logger.info(
                "Source %d is no longer available: %s -> %s",
                source_id, previous.value, state.value,
            )
        return True

    def _emit_availability(self, changed: Set[int]) -> None:
        if not changed:
            return
        emit_quietly(
            self.availability_changed, self,
            source_ids=tuple(sorted(changed)),
        )

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """全量加载 → 首次对账 → 连接四个信号。

        顺序是刻意的：先 ``reconcile`` 再 ``connect``。启动期间没有任何
        信号可能到达（容器装配尚未完成、UI 还没起来），先算完快照再挂订阅，
        就不会出现"装载到一半被信号打断"的中间态。
        """
        if self._started:
            _logger.warning("SourceStateService already started; ignored")
            return

        first_changes = self._reconcile_all()

        self._source_created.connect(self._on_created)
        self._source_changed_signal.connect(self._on_changed)
        self._source_deleted.connect(self._on_deleted)
        self._trash_changed.connect(self._on_trash_changed)

        self._started = True
        # 订阅已就位才广播首轮：此时如果有消费者在启动中途订阅，也不会漏。
        self._emit_availability(first_changes)
        _logger.info(
            "SourceStateService started (availability=%s)", self.summary(),
        )

    def shutdown(self) -> None:
        """断开信号并清空跟踪集。幂等。

        **不**调 ``runtime.shutdown``：runtime 的拆解顺序由装配层控制
        （state 先拆，runtime 后拆），本服务不越权处置别人的生命周期。
        """
        if not self._started:
            return
        self._source_created.disconnect(self._on_created)
        self._source_changed_signal.disconnect(self._on_changed)
        self._source_deleted.disconnect(self._on_deleted)
        self._trash_changed.disconnect(self._on_trash_changed)
        self._tracking.clear()
        self._availability.clear()
        self._started = False
        _logger.info("SourceStateService stopped")

    @property
    def started(self) -> bool:
        return self._started

    # ------------------------------------------------------------------ 入口
    def refresh_source(self, source_id: int) -> None:
        """单源刷新：重评估跟踪状态，仍在跟踪则强制重扫一次。

        这是"触发器到点"的落点（``trigger_refresh_signal``）：

        * ``_reconcile_one`` —— 让跟踪集与 DB 对齐（源可能刚被禁用 / 删除）；
        * ``runtime.rescan`` —— 仍在跟踪才换 seq 重扫；源已被剔除时无事可做
          （新建任务由 ``_reconcile_one`` 的 ``added`` 分支负责并已提交）。

        跨线程安全：内部在主循环线程执行（信号可能来自触发器调度线程）。
        """
        self._on_main(lambda: self._refresh_source(source_id))

    def _refresh_source(self, source_id: int) -> None:
        self._reconcile_one(source_id)
        if self.is_tracked(source_id):
            self._runtime.rescan(source_id)

    def mount_source(self, source_id: int) -> None:
        """显式执行一次 ``auto_mount``，失败**抛异常**。

        与自动路径（:meth:`_ensure_mounted`）的区别：自动路径跑在信号回调里，
        异常抛出去会打断 UI 的写路径，所以只记日志、返回 ``False``；
        本方法是给管理端点 / 测试用的"报错版"，便于调用方拿到原因。

        跨线程安全：内部在主循环线程执行（挂载最终会跑 ``subprocess``，属于
        主线程写路径的一部分，见 ``infrastructure.mount.MOUNT_TIMEOUT``）。

        Raises:
            SourceNotFound: 源不存在（含虚拟根）。
            SourcePathInvalid: 该源不是设备源（没有 ``device``）。
            SourceMountFailed: 设备不在场 / 挂载命令失败 / 超时 / 挂载点被占用。

        与自动路径的差别：自动路径尊重 ``auto_mount``（关掉就只等系统挂载），
        本方法**不看** ``auto_mount`` —— 用户显式点了"挂载"，就是在要求执行。
        """
        self._on_main(lambda: self._mount_source(source_id))

    def _mount_source(self, source_id: int) -> None:
        source = self._fetch_source_config(source_id)
        if source is None:
            raise SourceNotFound(source_id)

        if not source.is_device_source:
            raise SourcePathInvalid(
                source_id, source.source_path, "not a device source"
            )

        self._mount_or_raise(source_id, source)
        _logger.debug(
            "Mounted source %d: %s -> %s",
            source_id, source.device, source.mount_point,
        )

    def _mount_or_raise(self, source_id: int, source: IngestSource) -> None:
        """执行一次挂载；任何失败都收敛成 :class:`SourceMountFailed`。"""
        try:
            self._mounter.mount(
                source.device or "",
                source.mount_point or "",
                fs_type=source.fs_type,
                options=source.mount_options,
            )
        except MountError as exc:
            raise SourceMountFailed(
                source_id, source.mount_point, exc
            ) from exc

    # ------------------------------------------------------------------ 信号槽
    def _on_created(self, _sender: object, *, source_id: int) -> None:
        """``source_created``：新建源 → 评估 + 建任务。"""
        self._reconcile_one(source_id)

    def _on_changed(self, _sender: object, *, source_id: int) -> None:
        """``source_changed``：启用 / 禁用 / 局部更新都走同一条重评估。"""
        self._reconcile_one(source_id)

    def _on_deleted(self, _sender: object, *, source_id: int) -> None:
        """``source_deleted``：源行已删 → 剔除跟踪记录与任务。"""
        self._reconcile_one(source_id)

    def _on_trash_changed(
            self,
            _sender: object,
            *,
            source_id: int,
            kind: str,
    ) -> None:
        """``SourceTrashService.sources_changed``：回收站改了源的可见性。

        * ``soft_delete`` / ``restore``：调用方是 UI 写路径（主线程）。
          以 **DB 当前状态**为准重评估，不区分事件名 —— 软删后
          ``get_sync_candidate`` 返回 ``None``（行被标删），恢复后重新可见，
          两者的分支差异全在 repo 查询里，这里不需要 if。
        * ``purged``：软删的异步续集，跑在 reconciler 的工作线程上。此时源行
          已被物理删除、本层早已不再跟踪它，且**绝不能在非属主线程写 state**
          —— 直接忽略。
        """
        if kind == "purged":
            _logger.trace(
                "Ignore purged event for source %d (worker thread)", source_id
            )
            return
        self._reconcile_one(source_id)

    # ------------------------------------------------------------------ 单源对账
    def _reconcile_one(self, source_id: int) -> None:
        """把单个源的跟踪状态与 DB 对齐，并把差异交给 runtime。

        判定顺序（设备源的关键）：

        1. 配置不成立（``is_config_void``）→ 剔除，不会自己变好；
        2. 设备不在场 / 挂载失败 / 目录不存在（:meth:`_evaluate`）→ 剔除，
           但**会在设备触发回调后再试**；
        3. 否则跟踪（新增 → ``added``，扫描行为变化 → ``rebuild``）。

        第 2 步对**未变化**的源也要跑：设备拔出后配置一个字都没变，只有
        环境变了 —— 只看"配置有没有变"会把一个已经不可用的源永远留在
        跟踪集里（该源最后一次重扫还会扫一个空目录）。这也顺便让"用户
        在应用外 ``umount`` 后又插回来"这类情况能被下一次刷新救回。

        无论走哪条分支，判定结果都会进 ``_availability``；有变化就在这里
        广播一次 ``availability_changed``（读路径靠它把整源资产藏起来）。
        """
        config = self._fetch_source_config(source_id)

        if config is None or config.is_config_void():
            self._tracking.remove_source(source_id)
            self._runtime.reconcile(removed_ids=(source_id,))
            state = (
                SourceAvailability.UNKNOWN if config is None
                else _config_void_state(config)
            )
            if self._record_availability(source_id, state):
                self._emit_availability({source_id})
            return

        state = self._evaluate(source_id, config)
        availability_changed = self._record_availability(source_id, state)

        if not state.is_online:
            self._tracking.remove_source(source_id)
            # 挂载失败必须显式移除旧任务：否则 runtime 里还留着按**旧**
            # 配置建的执行体，用户会看到"源挂了但还在扫"。
            self._runtime.reconcile(removed_ids=(source_id,))
            if availability_changed:
                self._emit_availability({source_id})
            return

        old = self._tracking.get(source_id)

        if old is None or self._source_changed(old, config):
            # 新增 / 扫描行为变更：任务按新快照（重）建
            self._tracking.upsert_source(source_id, config)
            if old is None:
                self._runtime.reconcile(added={source_id: config})
            else:
                self._runtime.reconcile(rebuild={source_id: config})
        elif old != config:
            # 仅展示字段变化：刷新跟踪快照 + 原地刷新任务快照，保留 seq
            self._tracking.upsert_source(source_id, config)
            self._runtime.reconcile(snapshot={source_id: config})
        else:
            # 完全未变：保留原对象引用，无操作
            _logger.trace("Source %d unchanged", source_id)

        if availability_changed:
            self._emit_availability({source_id})

    def _apply_full_snapshot(
            self,
            latest: Dict[int, IngestSource],
            *,
            availability_changed: Optional[Set[int]] = None,
    ) -> ReconcilePlan:
        """把 ``latest`` 与跟踪集 diff，算出四类变更（不调用 runtime）。

        语义与 :meth:`_reconcile_one` 逐条对齐，只是把结果批量收集起来，
        让 ``start()`` / :meth:`refresh_all` 一次 ``reconcile`` 完成。

        * **不可用**（设备没插 / 挂载失败 / 目录不在）：不跟踪；若此前在
          跟踪集里，显式 ``removed``；
        * **新增**：可用则跟踪 + ``added``；
        * **扫描行为变更**（``_source_changed`` 为真）：``rebuild``；
        * **仅展示字段变更**：刷新快照 + ``snapshot``，不重建任务；
        * **消失**：``removed``。

        "可用性"对**所有**源都检查（不只是新增的）：启动这一轮是设备源
        唯一一次"先挂载再判定"的机会，跳过已跟踪源会让"上次退出时设备
        还插着、这次启动前被拔掉"的源被当成仍然可用。

        ``availability_changed`` 是**出参**（调用方建集合传进来）：本方法
        把"可用性发生变化的 source_id"塞进去，广播由调用方在合适时机做
        —— 批量路径只该广播一次，不该每个源一次。

        未变化的源保留原对象引用，避免下游缓存的 key 被无谓打断。
        """
        current_ids = self._tracking.source_ids
        latest_ids = set(latest)
        touched: Optional[Set[int]] = availability_changed

        added: Dict[int, IngestSource] = {}
        rebuild: Dict[int, IngestSource] = {}
        snapshot: Dict[int, IngestSource] = {}
        removed_ids: Set[int] = set()

        for source_id, new_source in latest.items():
            old = self._tracking.get(source_id)
            state = self._evaluate(source_id, new_source)
            state_changed = self._record_availability(source_id, state)
            if touched is not None and state_changed:
                touched.add(source_id)

            if not state.is_online:
                if old is not None:
                    self._tracking.remove_source(source_id)
                    removed_ids.add(source_id)
                continue

            if old is None:
                self._tracking.upsert_source(source_id, new_source)
                added[source_id] = new_source
                _logger.trace(
                    "Source %d tracked: %s", source_id, pformat(new_source)
                )
                continue

            if self._source_changed(old, new_source):
                self._tracking.upsert_source(source_id, new_source)
                rebuild[source_id] = new_source
                _logger.trace(
                    "Source %d changed, tracked: %s",
                    source_id, pformat(new_source),
                )
                continue

            if old != new_source:
                # 仅展示字段变了：刷新快照，不重建任务、保留原 seq
                self._tracking.upsert_source(source_id, new_source)
                snapshot[source_id] = new_source
            # else: 完全未变，保留原引用

        stale_ids = current_ids - latest_ids
        if stale_ids:
            _logger.debug(
                "Dropping %d stale source(s): %s",
                len(stale_ids), sorted(stale_ids),
            )
        for source_id in stale_ids:
            self._tracking.remove_source(source_id)
            # 源行没了：可用性记录一并清掉，别让读路径继续排除它
            # （资产行的可见性由 ``ingest_source`` 的存在性兜住）。
            if self._availability.pop(source_id, None) is not None:
                if touched is not None:
                    touched.add(source_id)
        removed_ids |= stale_ids

        return added, rebuild, snapshot, removed_ids

    # ------------------------------------------------------------------ 读取
    def _fetch_source_config(
            self, source_id: int
    ) -> Optional[IngestSource]:
        """单源配置读取；虚拟根显式返回 ``None``。"""
        if source_id == MANUAL_SOURCE_ID:
            _logger.warning("Source(id=0) is virtual source, can't be tracked")
            return None
        return self._source_repo.get_sync_candidate(source_id)

    @staticmethod
    def _source_changed(old: IngestSource, new: IngestSource) -> bool:
        """判断需要触发重扫 / 重挂载的字段是否变化。

        比较一切**影响"扫哪些文件 / 扫到哪"的字段**：

        * ``source_path`` / ``device`` / ``mount_point``     —— 位置变更；
        * ``fs_type`` / ``mount_options``                    —— 挂载方式变更
          （换 ``ntfs`` 驱动 / 换 ``uid=`` 参数会改变能不能读、读到什么）；
        * ``file_type_check`` / ``file_types``               —— 筛选规则变更；
        * ``subfolder_recursion`` / ``subfolder_recursion_depth`` —— 深度变更；
        * ``auto_mount``                                     —— 挂载策略变更。

        **筛选规则必须算进来**：``SourceExecutor`` 持有的是创建任务那一刻的
        ``IngestSource`` 快照，任务不重建就一直用旧 DTO 扫。漏掉的后果是
        「把 file_types 从 ``[".png"]`` 补成 ``[".png", ".jpg"]`` 再重扫，
        日志里仍是 ``File globs: ['*.png']``，永远匹配 0 个文件」——
        用户侧表现为"改了过滤条件也没用、库一直是空的"。

        不触发重建的字段：

        * ``title`` / ``description`` / ``tags`` —— 纯展示字段；
        * ``trigger_config``                    —— 调度层字段（归 trigger 层）；
        * ``disabled``                          —— 由 ``is_config_void`` 短路在
          上游处理（禁用走 drop、启用走新增，都进不了这条分支）。
        """
        return (
                (old.device or "") != (new.device or "")
                or (old.mount_point or "") != (new.mount_point or "")
                or old.source_path != new.source_path
                or (old.fs_type or "") != (new.fs_type or "")
                or (old.mount_options or "") != (new.mount_options or "")
                or old.file_type_check != new.file_type_check
                or list(old.file_types or ()) != list(new.file_types or ())
                or bool(old.subfolder_recursion)
                != bool(new.subfolder_recursion)
                or old.subfolder_recursion_depth
                != new.subfolder_recursion_depth
                or bool(old.auto_mount) != bool(new.auto_mount)
        )

    # ------------------------------------------------------------------ 挂载
    def _evaluate(
            self, source_id: int, source: IngestSource,
    ) -> SourceAvailability:
        """源**现在**的可用性（判定链的唯一定义处）。

        顺序即语义，逐条都有过踩坑历史：

        1. 配置不成立 → ``DISABLED`` / ``INVALID``，不会自己变好；
        2. 非设备源：目录在就是 ``ONLINE``，否则 ``PATH_MISSING``；
        3. 设备源：设备不在场 → ``DEVICE_OFFLINE``（**等设备触发回调**，
           不是错误）；``auto_mount`` 为真则尝试挂载，失败 → ``MOUNT_FAILED``；
        4. 最后才看目录（挂载要先做：设备源的 ``source_path`` 位于挂载点
           之下，挂载前那个目录根本不存在 —— 先查目录会让所有设备源在第一
           轮就被判死，旧实现正是因为这个顺序永远挂不上）。

        ``_usable`` 只是 ``state.is_online`` 的简写；**读路径**关心的是
        :attr:`SourceAvailability.hides_assets`，两者在有多个离线原因时
        的差别落在 ``DISABLED`` / ``INVALID`` 上（它们不隐藏资产）。

        ``source_path`` 不存在时**只记 debug**：这是"设备插着但没挂上"的
        常态（例如用户把 ``auto_mount`` 关掉、交给 ``/etc/fstab``
        或 udisks 处理），不该在日志里刷 error。
        """
        if source.is_config_void():
            return _config_void_state(source)

        if not source.is_device_source:
            return (
                SourceAvailability.ONLINE if source.is_reachable()
                else SourceAvailability.PATH_MISSING
            )

        if not self._mounter.is_device_present(source.device or ""):
            _logger.debug(
                "Source %d: device %r is not attached; waiting for the "
                "device trigger", source_id, source.device,
            )
            return SourceAvailability.DEVICE_OFFLINE

        if not self._ensure_mounted(source_id, source):
            return SourceAvailability.MOUNT_FAILED

        if not source.is_reachable():
            _logger.debug(
                "Source %d: %r is not a directory yet "
                "(device=%r mount_point=%r); not tracking",
                source_id, source.source_path, source.device, source.mount_point,
            )
            return SourceAvailability.PATH_MISSING
        return SourceAvailability.ONLINE

    def _usable(self, source_id: int, source: IngestSource) -> bool:
        """源**现在**可用吗 —— ``_evaluate(...) is ONLINE`` 的简写。"""
        return self._evaluate(source_id, source).is_online

    def _ensure_mounted(self, source_id: int, source: IngestSource) -> bool:
        """按需为设备源执行自动挂载（**不抛异常**，只返回 bool）。

        * 非设备源：没有可挂的东西，直接 ``True``；
        * 设备不在场：``False``（等设备触发回调，不是错误）；
        * ``auto_mount=False``：不替用户挂载（系统 / 用户自己负责），
          返回 ``True``，由调用方随后的目录检查决定结果；
        * 挂载异常：记日志（含 ``SourceMountFailed`` 的结构化描述）并返回
          ``False``。信号回调里不能抛 —— 抛出去会打断 UI 的写路径，
          而"挂载失败"本就是可预期的常态（权限被拒 / 设备忙 / 网络盘没连上）。

        需要报错语义的调用方请走 :meth:`mount_source`。
        """
        if not source.is_device_source:
            return True

        device = source.device or ""
        if not self._mounter.is_device_present(device):
            _logger.debug(
                "Source %d: device %r is not attached; waiting for the "
                "device trigger", source_id, device,
            )
            return False

        if not source.auto_mount:
            return True

        try:
            self._mounter.mount(
                device,
                source.mount_point or "",
                fs_type=source.fs_type,
                options=source.mount_options,
            )
        except MountError as exc:
            _logger.warning(
                "%s",
                SourceMountFailed(source_id, source.mount_point, exc),
                exc_info=True,
            )
            return False
        except Exception as exc:  # noqa: BLE001 —— 见 docstring
            _logger.error(
                "%s",
                SourceMountFailed(source_id, source.mount_point, exc),
                exc_info=True,
            )
            return False
        _logger.debug(
            "Source %d mounted: %s -> %s",
            source_id, device, source.mount_point,
        )
        return True
