#
"""``ImportService`` —— ``asset_candidate_cache`` → ``assets`` 的导入闭环。

生命周期
--------
* ``start()``       容器启动时调用，起常驻 worker 并立刻 trigger 一轮
  （避免错过启动前就存在的 pending）；
* ``trigger()``     外部唤醒一轮（当前唯一触发方是装配层接的
  ``SourceRuntime.scan_finished``，以及运维用的 ``import.trigger`` 命令）；
* ``stop_worker()`` 容器关闭时调用。

单轮口径：``process_pending()`` 幂等（``_run_lock`` 防重入），一轮可能连跑
多个 batch，直到 pending 取空。

线程模型
--------
* **worker 线程**（``albuswall-import-worker``）自己按轮询驱动，不占用主循环；
* 每个候选文件投给 ``TaskService`` 的 **process 执行器**
  （:func:`~albuswall.service.importer.processing.process_candidate`），
  主线程只做 ``wait`` + 回收 + 落库；
* 落库（``_finalize``：写主库的 assets，再写缓存库的候选终态）发生在
  worker 线程上，靠两个仓储各自的线程本地连接 + 共用的写锁保证安全
  （与全部后台服务一致）。

落库前的改写链（mutators）
--------------------------
``_finalize`` 在调用 ``ImportRepository.insert_asset`` 之前会跑一遍
**改写链**（:mod:`.mutators`）：钩子能拿到这条候选的全部字段、它所属的源
快照和本轮这一批的全部候选，并能改 ``AssetCreate`` 的任意字段。

链上有两个来源，顺序固定：

1. **源规则钩子**（:class:`~.rules.RuleBasedMutator`，永远在链首）——
   读 ``ingest_source.import_rules`` 的 JSON：按"父目录 / 逻辑名 / 尾缀"
   命中规则，改写字段并排下"加入相簿 / 打标签"的入库后动作；
2. 宿主 / 插件通过 ``register_asset_mutators(...)`` 注册的钩子（可空）。

没有规则、也没有注册钩子时，链条虽然存在但**一个人都不改**：
``apply_asset_mutators`` 会把入参对象原样还回来（identity 不变），
所以 `insert_asset` 看到的仍是 ``process_candidate`` 产出的那个 DTO。

规则**只加载一次**
------------------
``ImportRuleSnapshot`` 在 ``start()``（容器 on_boot）时把全部源的规则读进
内存，之后整轮导入只查内存，不再查 DB；改了源规则要显式调
``reload_import_rules()``（不自动跟随 ``ingest_source`` 的写）。

入库后动作（albums / tags / callbacks）
---------------------------------------
改写链只能改 DTO —— 那一刻 ``assets`` 行还不存在，``album_assets`` /
``asset_tags`` 没有可指的主键。因此"加入相簿 / 打标签"的意图由
:class:`~.mutators.AssetPlan` 带到 ``insert_asset`` **之后**执行（见
``_run_plan``），出口是注入的 :class:`~.actions.AssetActions`（相簿视图
抽象 + 标签路径 ensure）。动作失败只记日志：资产已经入库，这是既有的
"两个库、两次提交、中间窗口无害"的口径。

职责边界（刻意不做的事）
-----------------------
* **不**在导入完成后自动扫缩略图。缩略图改成**按需生成**：谁访问到资产谁
  发起请求（装配层把 ``ViewService.assets_viewed`` 接到
  ``ThumbnailService.request_bulk``）。原因：全量扫描会让"打开应用就狂跑
  缩略图任务"，磁盘和 CPU 长时间被占满，而用户可能只看头几页。
* **不**决定源文件该不该导入（那是 Stage 1 ``SourceExecutor`` 的 glob
  粗筛 + Stage 2 精判），本服务只负责把候选变成资产行。
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import (
    FIRST_COMPLETED,
    wait,
)
from concurrent.futures import (
    TimeoutError as FutureTimeoutError,
)
from typing import TYPE_CHECKING, Any, Callable, Dict, Mapping, Optional, Sequence
from uuid import UUID

from albuswall.common.enums import FileTypeCheckMode
from albuswall.dto.import_ import AssetCandidateCache, AssetCreate
from albuswall.dto.source.query import IngestSourceSnapshot
from albuswall.log import Logger, getLogger
from albuswall.repositories.import_ import AssetInsertStatus
from albuswall.service.shared import Described, emit_quietly
from albuswall.utils.signals import SignalDescriptor

from .actions import AssetActions
from .config import import_config
from .mutators import (
    AssetMutationContext,
    AssetMutator,
    AssetPlan,
    apply_asset_mutators,
)
from .processing import ProcessResult, process_candidate
from .rules import ImportRuleSnapshot, RuleBasedMutator

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.infrastructure.task import TaskService
    from albuswall.repositories.candidate import CandidateRepository
    from albuswall.repositories.import_ import ImportRepository
    from albuswall.repositories.source import IngestSourceRepository

__all__ = ["ImportService"]

_logger: Logger = getLogger(__name__)

#: 进程池任务的优先级：低于"用户按了按钮"的扫描（0），高于对账（负值）。
IMPORT_PRIORITY = 5


class ImportService(Described):
    """候选缓存 → 资产的导入 worker（被动：只由 ``trigger()`` 驱动）。"""

    # 类属性 → 必须用 SignalDescriptor（lazy、实例间共享）。
    # 契约：cb(sender: ImportService, *, ok, failed, skipped, retry, timeout)
    assets_imported = SignalDescriptor("assets_imported")

    def __init__(
            self,
            repo: "ImportRepository",
            candidates: "CandidateRepository",
            task: "TaskService",
            source_repo: "Optional[IngestSourceRepository]" = None,
            asset_mutators: Optional[Sequence[AssetMutator]] = None,
            actions: Optional[AssetActions] = None,
    ) -> None:
        # 两个仓储、两个库：候选（队列）在缓存库，资产（结果）在主库。
        # 本服务不关心它们各自是哪个 SQLite 文件，只按接口调用。
        self._repo = repo
        self._candidates = candidates
        self._task = task
        # 可选注入：每轮构建 {source_id: IngestSource} 内存快照，把
        # file_type_check 带给进程池里的精判。未注入时全部降级为 SUFFIX。
        self._source_repo = source_repo
        # 入库后的动作出口（相簿 / 标签）。未注入时规则里的 albums / tags
        # 只落一条 warning，不影响资产入库。
        self._actions = actions

        # 源规则的进程内快照：**只在 start() 时从 DB 读一次**，之后每条资产
        # 只查内存（见 .rules 模块文档的"加载一次"约定）。
        self._rules = ImportRuleSnapshot(self._load_import_rules)
        # 链首永远是规则钩子；宿主注册的钩子排在它后面（可以覆盖规则结果）。
        self._rule_mutator: AssetMutator = RuleBasedMutator(self._rules)
        # 宿主 / 插件注册的额外钩子：只读快照式使用（worker 线程每次整体取
        # 一次元组），注册走整体替换（CPython 下属性赋值是原子的），不需要锁。
        self._mutators: tuple[AssetMutator, ...] = tuple(asset_mutators or ())

        self._wake = threading.Event()
        self._stop = threading.Event()
        self._run_lock = threading.Lock()
        self._worker: Optional[threading.Thread] = None

    # ================================================================
    # 自省 / 生命周期
    # ================================================================
    def _describe_fields(self, *, verbose: bool):
        worker = self._worker
        yield f"running={bool(worker and worker.is_alive())}"
        if verbose:
            yield f"repo={type(self._repo).__name__}"
            yield f"candidates={type(self._candidates).__name__}"
            yield f"task={type(self._task).__name__}"
            yield f"source_repo={type(self._source_repo).__name__}"
            yield f"asset_mutators={len(self._mutators)}"
            yield f"import_rules=({self._rules.describe()})"
            yield f"actions={type(self._actions).__name__}"

    # ================================================================
    # 落库前的改写链（mutators，见 .mutators）
    # ================================================================
    @property
    def asset_mutators(self) -> tuple[AssetMutator, ...]:
        """宿主注册的改写钩子（不含固定在最前面的源规则钩子）。"""
        return self._mutators

    @property
    def mutator_chain(self) -> tuple[AssetMutator, ...]:
        """真正执行的整条链：``(源规则钩子, *宿主钩子)``。"""
        return (self._rule_mutator, *self._mutators)

    def register_asset_mutator(self, mutator: AssetMutator) -> None:
        """追加一个落库前的资产改写钩子（幂等反面：重复注册就跑两遍）。

        钩子签名 ``(draft, context) -> None | AssetDraft | AssetCreate``，见
        :mod:`.mutators`。可以在任何线程调用：worker 线程每次整体取一次
        元组快照，注册只做"整体替换"，不做原地修改。

        顺序：源规则钩子固定在链首，这里注册的钩子按注册顺序排在后面 ——
        想覆盖源规则给出的字段，就在自己钩子里直接改。
        """
        if not callable(mutator):
            raise TypeError(
                f"asset mutator must be callable, got {type(mutator).__name__}"
            )
        self._mutators = (*self._mutators, mutator)

    def clear_asset_mutators(self) -> None:
        """清空**宿主注册**的钩子（源规则钩子不受影响）。"""
        self._mutators = ()

    # ================================================================
    # 源规则（import_rules）：启动时加载一次
    # ================================================================
    def reload_import_rules(self) -> None:
        """重新从 DB 读一遍全部源的 ``import_rules``（下一次匹配立即生效）。

        规则是**配置**：默认只在 ``start()`` 加载一次，源配置改动**不会**
        自动反映到导入链路 —— 谁改了规则谁调这里（或重启）。
        """
        self._rules.reload()

    @property
    def import_rules(self) -> ImportRuleSnapshot:
        """规则快照（只读；``rules_for(source_id)`` 拿某个源的规则集）。"""
        return self._rules

    def _load_import_rules(self) -> Dict[int, Any]:
        """快照加载器：``{source_id: import_rules 存储形态}``。

        只读 ``get_source_candidates()``（排除 id=0 虚拟根 —— 手动导入没有
        源配置，也就没有规则）。失败由 :class:`ImportRuleSnapshot` 记
        ``error`` 并退化为"没有规则"。
        """
        if self._source_repo is None:
            return {}
        return {
            source.id: source.import_rules
            for source in self._source_repo.get_source_candidates()
        }

    def start(self) -> None:
        """容器启动时调用一次（幂等）。

        这是"源规则只加载一次"的位置：``preload()`` 把全部源的
        ``import_rules`` 读进内存，必须早于第一条候选被处理。
        """
        self._rules.preload()
        self.start_worker()

    def start_worker(self) -> None:
        if self._worker and self._worker.is_alive():
            return
        self._stop.clear()
        self._worker = threading.Thread(
            target=self._worker_loop,
            name="albuswall-import-worker",
            daemon=True,
        )
        self._worker.start()
        # 启动即扫一遍，避免错过启动前已存在的 pending。
        self.trigger()

    def stop_worker(self, timeout: float = 10.0) -> None:
        self._stop.set()
        self._wake.set()
        worker = self._worker
        if worker and worker.is_alive():
            worker.join(timeout=timeout)

    def trigger(self) -> None:
        """外部模块触发一轮导入（幂等，可重复调用）。"""
        self._wake.set()

    # ================================================================
    # worker 主循环
    # ================================================================
    def _worker_loop(self) -> None:
        # 退避参数在进入循环时读一次；运行期要热更新就改成每轮读。
        conf = import_config()
        initial_backoff = conf["initial_backoff"]
        max_backoff = conf["max_backoff"]
        backoff = initial_backoff

        while not self._stop.is_set():
            self._wake.wait()
            self._wake.clear()
            if self._stop.is_set():
                break
            try:
                self.process_pending()
            except Exception:  # noqa: BLE001
                # 持续性故障（DB 锁、磁盘满、source_paths 反序列化异常等）下，
                # 立即自唤会空转刷屏；改为指数退避，退避等待可被 stop 打断。
                _logger.exception(
                    "Import worker raised an exception; retrying in %.1fs",
                    backoff,
                )
                # _stop.wait 返回 True 表示 stop_worker 被调用，直接退出。
                if self._stop.wait(backoff):
                    break
                # 退避结束，自我唤醒排下一轮。
                # 若退避期间外部已 trigger()，_wake 已置位，下轮 wait 立刻返回。
                self._wake.set()
                backoff = min(backoff * 2, max_backoff)
            else:
                # 一轮正常结束即复位退避，保持对正常 trigger 的低延迟响应。
                backoff = initial_backoff

    # ================================================================
    # 单轮处理
    # ================================================================
    def process_pending(self) -> None:
        """执行一轮 pending 处理。带重入保护：已在执行则立即返回。"""
        if not self._run_lock.acquire(blocking=False):
            _logger.debug(
                "An import task is already running; skipping this "
                "process_pending round"
            )
            return
        try:
            self._run_once()
        finally:
            self._run_lock.release()

    def _run_once(self) -> None:
        # 启动前回收崩溃残留（processing 超时后没有主人认领的候选）。
        recovered = self._candidates.recover_stale_candidates()
        if recovered:
            _logger.debug("Recovered %d stale candidate(s)", recovered)

        # 预取 source_id → source_path，供子进程解析绝对路径。
        source_paths: Dict[int, str] = self._repo.get_source_paths()
        # 每轮一份内存快照：把 file_type_check 随候选一起交给进程池，
        # 避免子进程查 DB，也不给候选表加 type_check 冗余列。
        source_map = self._load_source_map()

        batch_size = import_config()["batch_size"]

        totals = {"ok": 0, "failed": 0, "skipped": 0, "retry": 0, "timeout": 0}

        while not self._stop.is_set():
            candidates = self._candidates.get_pending_candidates(
                limit=batch_size)
            if not candidates:
                break

            _logger.info(
                "Processing batch of %d pending candidates", len(candidates))
            self._process_batch(candidates, source_paths, source_map, totals)

            # 不足一批说明已到底。
            if len(candidates) < batch_size:
                break

        _logger.info(
            "Import round finished. ok=%d failed=%d skipped=%d retry=%d timeout=%d",
            totals["ok"], totals["failed"], totals["skipped"],
            totals["retry"], totals["timeout"],
        )
        if totals["ok"] > 0:
            # 契约：cb(sender, *, ok, failed, skipped, retry, timeout)
            emit_quietly(self.assets_imported, self, **totals)

    # ================================================================
    # 批处理
    # ================================================================
    def _process_batch(
            self,
            candidates,
            source_paths: Dict[int, str],
            source_map: Dict[int, IngestSourceSnapshot],
            totals: Dict[str, int],
    ) -> None:
        # 这一批候选的只读快照：原样交给改写链的上下文（"本轮全部候选"）。
        batch: tuple[AssetCandidateCache, ...] = tuple(candidates)
        futures = {}
        for cand in candidates:
            source_path = source_paths.get(cand.source_id, "")
            # manual source（id=0）不在 get_source_candidates 里，快照缺失时
            # 一律降级为 SUFFIX（只信后缀）。
            source = source_map.get(cand.source_id)
            type_check = (
                source.file_type_check
                if source is not None
                else FileTypeCheckMode.SUFFIX
            )
            try:
                fut = self._task.submit(
                    process_candidate,
                    cand,
                    source_path,
                    type_check,
                    executor="process",
                    priority=IMPORT_PRIORITY,
                )
                futures[fut] = cand
            except Exception:  # noqa: BLE001
                _logger.exception("Failed to submit candidate %s", cand.uuid)
                self._safe_mark_failed(cand.id, "submit_failed", cand.uuid)
                totals["failed"] += 1

        if not futures:
            return

        timeout = import_config()["process_timeout"]
        now = time.monotonic()
        # 每个 future 独立的 deadline；从提交完成时刻开始计时。
        deadlines = {fut: now + timeout for fut in futures}
        pending = set(futures.keys())

        while pending:
            now = time.monotonic()
            next_deadline = min(deadlines[fut] for fut in pending)
            wait_timeout = max(0.0, next_deadline - now)

            try:
                done, _ = wait(
                    pending,
                    timeout=wait_timeout,
                    return_when=FIRST_COMPLETED,
                )
            except Exception:  # noqa: BLE001
                _logger.exception(
                    "Exception while waiting for futures to complete; "
                    "cancelling the remaining tasks"
                )
                for fut in pending:
                    fut.cancel()
                break

            for fut in done:
                pending.discard(fut)
                self._handle_result(futures[fut], fut, totals, source_map, batch)

            # 处理到期的任务（可能 wait_timeout=0 时立即进来）
            now = time.monotonic()
            expired = [fut for fut in pending if now >= deadlines[fut]]
            for fut in expired:
                pending.discard(fut)
                cand = futures[fut]
                _logger.error(
                    "Candidate %s timed out (>%.0fs)", cand.uuid, timeout)
                fut.cancel()  # 尽力而为；进程池任务未必能真正中断
                self._safe_mark_failed(cand.id, "timeout", cand.uuid)
                totals["timeout"] += 1

    def _handle_result(
            self,
            cand,
            fut,
            totals: Dict[str, int],
            source_map: Optional[Mapping[int, IngestSourceSnapshot]] = None,
            batch: Sequence[AssetCandidateCache] = (),
    ) -> None:
        """回收单个候选的三态结果。

        分派规则（与 :class:`ProcessResult` 一一对应）：

        * ``skip`` → ``SKIPPED``（不是失败，计数进 skipped，reason 只写日志）；
        * ``fail`` → ``FAILED``（走 ``_safe_mark_failed``，依赖状态机放行
          ``PENDING → FAILED`` —— 当前链路不 claim，候选就是 PENDING）；
        * ``ok``   → ``_finalize``：插入成功置 DONE，唯一约束冲突置 SKIPPED，
          其余失败置 FAILED（分类由 ``ImportRepository.insert_asset`` 给出）。
        """
        try:
            result = fut.result()  # 已经 done 或 cancelled，不会阻塞
        except FutureTimeoutError:
            # 保留兜底：wait 循环之外的路径（未来若有别的调用方）也会走这里。
            _logger.error("Candidate %s timed out", cand.uuid)
            fut.cancel()
            self._safe_mark_failed(cand.id, "timeout", cand.uuid)
            totals["timeout"] += 1
            return
        except Exception:  # noqa: BLE001
            _logger.exception(
                "Candidate %s raised an exception (worker_exception)", cand.uuid
            )
            self._safe_mark_failed(cand.id, "worker_exception", cand.uuid)
            totals["failed"] += 1
            return

        if not isinstance(result, ProcessResult):
            # 旧契约（Optional[AssetCreate]）兜底：不应发生，但语义上
            # None 现在明确属于失败而不是"跳过"。
            _logger.error(
                "Candidate %s returned a non-ProcessResult value: %r",
                cand.uuid,
                result,
            )
            self._safe_mark_failed(cand.id, "bad_result", cand.uuid)
            totals["failed"] += 1
            return

        if result.status == "skip":
            self._safe_mark_skipped(cand.id, result.reason or "unknown")
            totals["skipped"] += 1
            return

        if result.status == "fail":
            self._safe_mark_failed(cand.id, result.reason or "process_error", cand.uuid)
            totals["failed"] += 1
            return

        # status == "ok"
        if result.dto is None:
            # 契约要求 ok 必带 dto；防御性降级为失败，避免 finalize 里抛 TypeError。
            _logger.error("Candidate %s returned ok but without a dto", cand.uuid)
            self._safe_mark_failed(cand.id, "no_payload", cand.uuid)
            totals["failed"] += 1
            return

        self._finalize(cand, result.dto, totals, source_map, batch)

    def _finalize(
            self,
            cand,
            asset_dto: AssetCreate,
            totals: Dict[str, int],
            source_map: Optional[Mapping[int, IngestSourceSnapshot]] = None,
            batch: Sequence[AssetCandidateCache] = (),
    ) -> None:
        """把一条候选变成资产：先写主库的 assets，再把候选置终态。

        两次提交、两个库（``assets`` 在主库，候选在缓存库），所以**没有**
        跨库事务。中间崩掉的窗口是无害的：候选仍是 pending，下一轮重新处理
        会撞唯一约束 → ``duplicate`` → 置 ``skipped``，与"重复导入"同一个
        终态。

        结局 → 候选终态（分类由仓储给出，本服务只做翻译）：
        ``inserted`` → DONE；``duplicate`` → SKIPPED；``failed`` → FAILED。
        DONE 由 ``mark_candidate_done`` 直接落库（``PENDING → DONE`` 不在候选
        状态机的允许集里，见 ``CandidateStatus``），与老实现"导入成功即收口"
        同义。

        改写链的位置：**插库之前**（:meth:`_mutate_asset`）。没有任何规则 /
        钩子改字段时，``insert_asset`` 收到的仍是 ``process_candidate`` 产出的
        那个 DTO，行为与没有这一层时完全一致。

        改写链排下的入库后动作（:class:`AssetPlan`）在 ``INSERTED`` 之后执行
        （:meth:`_run_plan`）；``duplicate`` / ``failed`` 时不执行 —— 那两种
        结局没有"这次新落的资产"可以挂成员 / 标签。
        """
        asset_dto, plan = self._mutate_asset(cand, asset_dto, source_map, batch)
        result = self._repo.insert_asset(asset_dto)

        if result.status is AssetInsertStatus.INSERTED:
            self._candidates.mark_candidate_done(cand.id)
            totals["ok"] += 1
            _logger.debug(
                "Candidate %s -> asset_uuid=%s", cand.uuid, result.uuid)
            self._run_plan(cand, result.uuid or asset_dto.uuid, plan)
            return

        if result.status is AssetInsertStatus.DUPLICATE:
            self._safe_mark_skipped(cand.id, "duplicate")
            totals["skipped"] += 1
            _logger.info("Candidate %s is a duplicate asset; skipped", cand.uuid)
            return

        # FAILED：真失败（NOT NULL / CHECK / 临时 DB 错误）。
        self._safe_mark_failed(cand.id, "insert_failed", cand.uuid)
        totals["failed"] += 1
        # 光有 uuid 不够：路径与源才是「这张图为什么进不来」的入口，
        # 而真正的原因（异常）在仓储层那条 exception 里，这里把两者拼上。
        _logger.error(
            "insert asset failed: candidate=%s source=%s path=%s status=%s",
            cand.uuid, cand.source_id, cand.path, result.status,
        )

    def _mutate_asset(
            self,
            cand: AssetCandidateCache,
            asset_dto: AssetCreate,
            source_map: Optional[Mapping[int, IngestSourceSnapshot]],
            batch: Sequence[AssetCandidateCache],
    ) -> tuple[AssetCreate, Optional[AssetPlan]]:
        """落库前跑一遍改写链，返回 ``(可以写库的 DTO, 入库后动作计划)``。

        链上没有钩子改字段（含"规则一条都没命中"）时返回的是**入参对象本身**
        （见 ``apply_asset_mutators`` 的恒等契约），一次分配都不做；有链时把
        **一条候选的全部信息**（``cand`` 全字段）、它所属的源快照
        （``source_map[cand.source_id]``，手动导入 / 快照缺失为 ``None``）和
        本轮这一批的全部候选（``batch``）装进只读上下文交给钩子，钩子可以改
        资产的任意字段。

        判定 / 失败语义的边界：改写链只影响**能不能写进去的那份 DTO**，
        duplicate / failed 的分类仍旧由 ``insert_asset`` 决定 —— 钩子把
        ``file_path`` 改成了别的路径，就是"换一条记录去写"，重复判定跟着
        新路径走。
        """
        mutators = self.mutator_chain
        if not mutators:
            return asset_dto, None

        source = source_map.get(cand.source_id) if source_map else None
        context = AssetMutationContext(
            candidate=cand, source=source, batch=batch,
        )
        asset_dto = apply_asset_mutators(mutators, asset_dto, context)
        return asset_dto, context.plan

    def _run_plan(
            self,
            cand: AssetCandidateCache,
            asset_uuid: UUID,
            plan: Optional[AssetPlan],
    ) -> None:
        """执行改写链排下的入库后动作（相簿 / 标签 / 回调）。

        顺序：先相簿、再标签、最后任意回调；每一步单独 ``try/except`` ——
        动作失败**不影响**资产已经入库的事实，也不改候选终态（它已经是
        DONE）。为什么不在插库前做：那一刻 ``assets`` 行还不存在。
        """
        if plan is None or plan.is_empty():
            return

        actions = self._actions
        if actions is None:
            if plan.albums or plan.tags:
                _logger.warning(
                    "No AssetActions wired; %d album(s) / %d tag(s) from the "
                    "import rules were dropped (candidate=%s)",
                    len(plan.albums), len(plan.tags), cand.uuid,
                )
        else:
            for title in dict.fromkeys(plan.albums):
                self._guarded_action(
                    cand, "album", title, self._add_to_album,
                    actions, title, asset_uuid,
                )
            if plan.tags:
                unique_tags = list(dict.fromkeys(plan.tags))
                self._guarded_action(
                    cand, "tags", unique_tags, actions.add_tags,
                    asset_uuid, unique_tags,
                )

        for callback in plan.callbacks:
            self._guarded_action(
                cand, "callback", type(callback).__name__, callback, asset_uuid,
            )

    def _add_to_album(
            self, actions: AssetActions, title: str, asset_uuid: UUID,
    ) -> None:
        """``ensure_album`` + ``add_to_album`` 的一步封装（两个都可能失败）。"""
        album = actions.ensure_album(title)
        if album is None:
            _logger.warning(
                "Album %r could not be resolved/created; membership skipped",
                title,
            )
            return
        if not actions.add_to_album(album, asset_uuid):
            _logger.debug(
                "Asset %s was already a member of album %r", asset_uuid, title,
            )

    def _guarded_action(
            self,
            cand: AssetCandidateCache,
            kind: str,
            detail: object,
            fn: Callable[..., object],
            *args: object,
    ) -> None:
        """跑一个入库后动作；异常只记日志（资产已经落库，不再回滚）。"""
        try:
            fn(*args)
        except Exception:  # noqa: BLE001 —— 动作失败不改变资产已入库
            _logger.exception(
                "Post-insert %s action failed (candidate=%s, detail=%r)",
                kind, cand.uuid, detail,
            )

    def _safe_mark_failed(
            self, candidate_id, reason: str, cand_uuid: str | None = None,
    ) -> None:
        """把候选置为 FAILED；失败只记日志，不再向上抛。

        走 repo 的 ``mark_candidate_failed``（状态机已放行 ``PENDING → FAILED``
        与 ``PROCESSING → FAILED``；当前链路不 claim，候选是 PENDING，缺这条
        转移会让失败候选永远停在 pending、被下一轮反复捞出重试）。

        ``reason`` 只落日志——本任务不新增 DB 列。``cand_uuid`` 是给日志用的：
        同一行里既有 DB 主键也有 uuid，不然「哪个候选」还得回库查一次。
        """
        try:
            self._candidates.mark_candidate_failed(candidate_id)
            # 全链路其它行用 ``candidate.uuid``，这里以前只有整型 id —— 两套键
            # 拼不起来，于是「哪个候选失败了」得回数据库查一次。
            _logger.warning(
                "candidate failed: id=%s uuid=%s reason=%s",
                candidate_id, cand_uuid or "-", reason,
            )
        except Exception:  # noqa: BLE001
            _logger.exception(
                "mark failed failed as well; candidate left in its current "
                "state (recover_stale_candidates reclaims it after the "
                "timeout) cand=%s reason=%s",
                candidate_id, reason,
            )

    def _safe_mark_skipped(self, candidate_id, reason: str) -> None:
        """把候选置为 SKIPPED；失败时降级到 FAILED 并记日志。

        走 ``CandidateRepository.mark_candidate_skipped``（状态机已放行
        ``PENDING → SKIPPED`` 与 ``PROCESSING → SKIPPED``）。

        ``reason`` **只落日志**——候选表没有 skip_reason 列，本任务也不加。
        UI 侧统一用 ``status=SKIPPED`` 识别"跳过"，与"重复导入"
        （finalize 内部置 SKIPPED）在日志层面用 reason 区分。
        """
        try:
            self._candidates.mark_candidate_skipped(candidate_id)
            _logger.info(
                "candidate %s skipped (status=skipped, reason=%s)",
                candidate_id, reason,
            )
        except Exception:  # noqa: BLE001
            _logger.exception(
                "Failed to mark candidate %s as skipped; falling back to failed",
                candidate_id,
            )
            try:
                self._candidates.mark_candidate_failed(candidate_id)
            except Exception:  # noqa: BLE001
                _logger.exception(
                    "Fallback mark failed failed too cand=%s", candidate_id
                )

    def _load_source_map(self) -> Dict[int, IngestSourceSnapshot]:
        """构建 ``{source_id: IngestSourceSnapshot}`` 只读配置快照（每轮一次）。

        为什么不在候选表里冗余 type_check 列：``candidate.source_id`` 已能
        反查到源配置，内存快照足够；进程池里不查 DB，所以 type_check 只能在
        **提交任务时**从快照取出，作为参数传给 ``process_candidate``。

        取不到（未注入 source_repo / DB 抖动）时返回空 dict，调用侧 fallback
        到 ``SUFFIX``，不影响导入主流程。
        """
        if self._source_repo is None:
            return {}
        try:
            return {s.id: s for s in self._source_repo.get_source_candidates()}
        except Exception:  # noqa: BLE001
            _logger.exception(
                "Failed to load the source snapshot; all type_check "
                "results fall back to suffix for this round",
            )
            return {}
