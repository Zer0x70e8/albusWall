#
"""``SourceExecutor`` —— 扫描单个源的执行体（可调用对象，交给 TaskService）。

为什么它是"任务"而不是"服务"
-----------------------------
``SourceExecutor`` 被 :class:`~albuswall.service.source.runtime.service.SourceRuntime`
构造，然后**整个对象**作为 ``fn`` 提交给 ``TaskService``：它实现
``__call__``，自带 ``seq``（同时用作 ``correlation_id``）与源快照，
不需要再包一层 DTO。

线程归属
--------
``__call__`` 可能跑在 ``TaskService`` 的工作线程 / 进程池里，因此：

* 它**只读**源快照与两个仓储（``ImportRepository`` 查主库的 assets，
  ``CandidateRepository`` 读写缓存库的候选），从不碰运行时的任务表 /
  跟踪集（那两处归 runtime 的主线程所有）；
* 唯一的向外通信是 ``finished_signal``（``scan_finished``）：payload 是
  不可变的 :class:`SourceScanFinished`；
* 订阅者抛出的异常就地接住 —— 扫描本身已经成功，让 UI 回调的异常冒出去
  会被 TaskService 记成"任务失败"，属于错误归因。

``finished_signal`` 由 runtime 构造时注入（本模块**不** import
``runtime.service``，避免环）。
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from traceback import format_exc
from typing import Callable, List, Optional
from uuid import uuid4

from albuswall.dto.import_ import AssetCandidateCache
from albuswall.dto.source.events import SourceScanFinished
from albuswall.dto.source.query import IngestSource
from albuswall.log import getLogger
from albuswall.repositories.candidate import CandidateRepository
from albuswall.repositories.import_ import ImportRepository
from albuswall.service.shared import Described, emit_quietly
from albuswall.utils.path import iter_files_depth_first
from albuswall.utils.signals import Signal

from .scanning import (
    SCAN_BATCH_SIZE,
    GlobMatcher,
    chunked,
    normalize_file_globs,
)

__all__ = ["SourceExecutor"]

_logger = getLogger(__name__)


class SourceExecutor(Described):
    """扫描单个 source，把新发现的文件写入候选缓存。"""

    def __init__(
            self,
            source: IngestSource,
            repo: ImportRepository,
            candidates: CandidateRepository,
            seq: int,
            finished_signal: Optional[Signal] = None,
            is_source_active: Optional[Callable[[int], bool]] = None,
    ):
        self.source = source
        self.repo = repo
        # 候选缓存住在缓存库里（另一个连接器）：扫描要同时问"是不是资产"
        # （主库）与"有没有入过队"（缓存库），两个仓储各答一半。
        self.candidates = candidates
        self.seq = seq
        self._finished_signal = finished_signal
        # 源存活探针（``IngestSourceRepository.exists``）。任务从提交到真正
        # 执行之间，源可能已被回收站删除：扫下去只会往已消失的 source_id
        # 塞候选。缓存库没有外键（跨库约束表达不出来），所以这里**就是**
        # 唯一的守卫：开扫前先问一句。``None`` 表示调用方不提供该能力
        # （老测试替身 / 无 DB 场景）。
        self._is_source_active = is_source_active

    # ------------------------------------------------------------------ 快照
    @property
    def source_id(self) -> int:
        return self.source.id

    def update_source(self, source: IngestSource) -> None:
        """原地替换本任务持有的源快照（runtime 的 ``snapshot`` 分支专用）。

        纯展示字段（``title`` / ``description`` / ``tags`` / ``trigger_config``）
        变化时**不重建任务**：``seq`` 不变、不重提，只让在途 / 已排队的任务
        看到新快照。扫描行为字段（``source_path`` / ``file_types`` …）变化
        必须走 ``rebuild``，否则新配置要等下一轮才生效。

        只应由 runtime 在主线程调用；执行体本人在扫描时只读该字段。
        """
        self.source = source
        _logger.trace(
            "Updated snapshot of scan task source=%d seq=%d",
            self.source.id, self.seq,
        )

    # ------------------------------------------------------------------ 日志
    def _describe_fields(self, *, verbose: bool):
        yield f"source_id={self.source.id}"
        yield f"seq={self.seq}"
        yield f"path={self.source.source_path!r}"
        if verbose:
            yield f"device={self.source.device!r}"
            yield f"mount_point={self.source.mount_point!r}"

    # ------------------------------------------------------------------ 执行
    def __call__(self) -> None:
        result: Optional[SourceScanFinished] = None
        try:
            result = self.run()
        except Exception as exc:
            err = format_exc()
            # 以前是「一条 ERROR + 一条 TRACE 堆栈」：默认 WARNING 和 DEBUG 都只看
            # 到一行没有 traceback 的 error，而 ``[log] level = DEBUG`` 也拿不到栈。
            # 合成一条 exception：级别 ERROR，栈跟着走。
            _logger.exception(
                "Scan failed: source=%d seq=%s path=%s: %s",
                self.source.id, getattr(self, "seq", None),
                getattr(self.source, "source_path", None), exc,
            )
            result = self._failed(err)
        finally:
            # 无论成功 / 失败 / 无新内容，均发出一次完成信号，
            # 保证上层能可靠收到 "该 source 已处理完毕" 的通知。
            # 订阅者异常必须就地接住：扫描本身已经成功（缓存已写入），
            # 让 UI 回调的异常从这里冒出去会被 TaskService 的 done 回调
            # 记成任务失败，属于错误归因。
            if self._finished_signal is not None and result is not None:
                # payload 必须具名：cb(sender, *, event)
                emit_quietly(self._finished_signal, self, event=result)

    def run(self) -> SourceScanFinished:
        _logger.debug("Scanning %s", self)

        # 源可能在任务排队期间被删除（回收站软删 → 异步 purge）。这时扫描
        # 毫无意义：候选会指向一个已经不存在 / 已标记删除的 source_id。
        # 直接跳过，而不是让外键约束去报错。
        if not self._source_is_active():
            _logger.debug(
                "Source %d is no longer active (deleted / purged); "
                "skip scan (seq=%d)",
                self.source.id, self.seq,
            )
            return self._skipped()

        source_path = Path(self.source.source_path).resolve()
        if not source_path.exists():
            _logger.error(
                "Source path does not exist: source_id=%d path=%s",
                self.source.id, source_path,
            )
            return self._failed(f"Source path does not exist: {source_path}")

        # Stage 1 粗筛：file_types 语义是 glob 列表（历史 "jpg" / ".jpg" /
        # "*.jpg" 三种写法经 normalize_file_globs 归一）。
        # 显式空规则 = 该源不导入任何文件（与改造前 get_allowed_extensions()
        # 返回空集合时"一个都不匹配"的行为一致）。
        globs = normalize_file_globs(self.source.file_types)
        if not globs:
            _logger.debug(
                "Source %d has no file_types rule; nothing will be imported",
                self.source.id,
            )
        else:
            _logger.trace(
                "File globs for source %d: %s", self.source.id, globs,
            )

        rel_paths = self._collect_candidate_paths(
            source_path, globs, self.scan_max_depth())
        total_files = len(rel_paths)
        _logger.debug(
            "Source %d: matched %d file(s) under %s",
            self.source.id, total_files, source_path,
        )

        missing_paths = self._find_missing_paths(rel_paths)
        missing_count = len(missing_paths)
        _logger.debug(
            "Source %d: %d/%d file(s) are new",
            self.source.id, missing_count, total_files,
        )

        inserted_count = self._insert_candidate_cache(missing_paths)

        return SourceScanFinished(
            source_id=self.source.id,
            task_seq=self.seq,
            scanned_file_count=total_files,
            new_file_count=missing_count,
            has_new_content=missing_count > 0,
            inserted_count=inserted_count,
            error=None,
        )

    # ------------------------------------------------------------------ 内部
    def _skipped(self) -> SourceScanFinished:
        """任务被主动跳过（源已失效）：既非成功也非失败。"""
        return SourceScanFinished(
            source_id=self.source.id,
            task_seq=self.seq,
            scanned_file_count=0,
            new_file_count=0,
            has_new_content=False,
            inserted_count=0,
            error=None,
            skipped=True,
        )

    def _source_is_active(self) -> bool:
        """源是否仍可写候选；未注入探针时视为有效（兼容测试替身）。"""
        if self._is_source_active is None:
            return True
        try:
            return bool(self._is_source_active(self.source.id))
        except Exception as exc:  # noqa: BLE001
            # 探针只是"提前止损"，查不到/查炸了不应让扫描失败：
            # 真出问题也只是往缓存库多塞几条孤儿候选（缓存库没有外键，
            # 孤儿候选会在导入时按"源已不存在"失败），不会伤到主库。
            _logger.warning(
                "source liveness probe failed for source %d: %s",
                self.source.id, exc,
            )
            return True

    def _failed(self, reason: str) -> SourceScanFinished:
        return SourceScanFinished(
            source_id=self.source.id,
            task_seq=self.seq,
            scanned_file_count=0,
            new_file_count=0,
            has_new_content=False,
            error=reason,
        )

    def scan_max_depth(self) -> Optional[int]:
        """``subfolder_recursion`` / ``subfolder_recursion_depth`` → 遍历深度上限。

        三个取值，语义与 ``media_library_schema.sql`` 里那两列的注释一致：

        * ``subfolder_recursion`` 关（默认）→ ``0``：只看源目录下的文件，不进子目录；
        * 开 + 深度 ``None``（不限）→ ``None``：一直往里走；
        * 开 + 深度 ``N`` → ``N``：往回 N 层（N=0 与"关"等价）。

        为什么要有这个函数：这两列一直在库里、GUI 和 DTO 里，但扫描链路
        从来没有读过它们 —— 无论写什么都全量递归，"关掉递归"的源照样把
        整棵子树扫进来。深度是"往下几层"，而
        :func:`~albuswall.utils.path.iter_files_depth_first` 的 ``max_depth``
        以根目录为 0，所以两者正好对齐，不用加减。
        """
        if not self.source.subfolder_recursion:
            return 0
        depth = self.source.subfolder_recursion_depth
        if depth is None:
            return None
        try:
            return max(0, int(depth))
        except (TypeError, ValueError):
            # 读路径容错：脏数据（"3" / "abc"）不该让扫描失败。
            _logger.warning(
                "Source %d has an invalid subfolder_recursion_depth=%r; "
                "falling back to unlimited",
                self.source.id, depth,
            )
            return None

    @staticmethod
    def _collect_candidate_paths(
            source_path: Path, globs: List[str],
            max_depth: Optional[int] = None,
    ) -> List[str]:
        """Stage 1 粗筛：收集匹配任一 glob 的文件路径（相对 source_path）。

        为什么是"零 IO 字符串匹配"：候选数量可能是几万，逐个开文件读内容
        不现实；这里只遍历目录 + 纯字符串比较，把"要不要精判"的决定留给
        Stage 2 的 ``process_candidate``。

        返回值契约
        ----------
        每一项都是**相对 ``source_path`` 的 POSIX 路径**（如 ``sub/a.jpg``），
        与 ``asset_candidate_cache.path`` / ``assets.file_path`` 的存储契约
        一致（见 ``media_library_schema.sql`` 文件头「路径语义」）。

        :param globs: 已经过 ``normalize_file_globs`` 的 glob 列表；
            空列表 → 返回空（显式空规则 = 不导入）。
        :param max_depth: 子目录递归深度上限（根目录 = 0，``None`` = 不限）。
            来自源自己的 ``subfolder_recursion`` / ``subfolder_recursion_depth``
            （见 :meth:`scan_max_depth`）。
        """
        if not globs:
            return []

        matcher = GlobMatcher(globs)
        if not matcher:
            return []

        root = source_path.resolve()
        result: List[str] = []
        for file_path in iter_files_depth_first(
                source_path, max_depth=max_depth, include_dirs=False,
        ):
            abs_fp = file_path if file_path.is_absolute() else root / file_path
            try:
                abs_fp = abs_fp.resolve()
                rel = abs_fp.relative_to(root).as_posix()
            except (OSError, RuntimeError, ValueError):
                # 防御：遍历根之外的符号链接 / 解析失败 —— 不导入也不崩。
                _logger.trace("Skipping unresolvable path: %s", file_path)
                continue
            if not matcher.matches(rel):
                _logger.trace("Skipping non-matched file: %s", rel)
                continue
            result.append(rel)
        return result

    def _find_missing_paths(self, rel_paths: List[str]) -> List[str]:
        """分批查询「两个库里都没有」的相对路径。

        入参与 ``asset_candidate_cache.path`` / ``assets.file_path`` 的存储形式
        一致（相对 ``source_path``），否则等值匹配会全部落空。

        为什么要问两次：资产在主库、候选在缓存库，两个库是两条连接，做不了
        一条 SQL 的 ``UNION``。这里把两边的"见过的路径"合成一个集合，语义
        与老的单库实现完全一致（既不在 assets 也不在 candidate 里才算新）。
        """
        missing: List[str] = []
        for batch in chunked(rel_paths, SCAN_BATCH_SIZE):
            known = self.repo.existing_asset_paths(self.source.id, *batch)
            known |= self.candidates.existing_paths(self.source.id, *batch)
            found = [p for p in batch if p not in known]
            _logger.trace(
                "Missing lookup batch: source=%d queried=%d missing=%d",
                self.source.id, len(batch), len(found),
            )
            missing.extend(found)
        return missing

    def _insert_candidate_cache(self, missing_rel_paths: List[str]) -> int:
        """把缺失的相对路径转换为候选 DTO，分批写入候选缓存。

        入参 ``missing_rel_paths`` 是相对 ``source_path`` 的 POSIX 路径，
        原样写入 ``asset_candidate_cache.path``（不做 ``str(Path(p))``
        这种形态转换，避免把契约偷偷改回平台原生形态）。

        候选写的是**缓存库**（可随时删掉重建的那个库），返回的是仓储实际
        提交的行数：与 ``(source_id, path)`` 唯一索引撞上的重复行会被
        ``INSERT OR IGNORE`` 静默丢弃。

        Returns:
            实际提交插入的候选记录数。
        """
        if not missing_rel_paths:
            return 0

        candidates = [
            AssetCandidateCache(
                uuid=uuid4(),
                path=p,
                source_id=self.source.id,
                mime_type=(
                        mimetypes.guess_type(p)[0]
                        or "application/octet-stream"
                ),
            )
            for p in missing_rel_paths
        ]

        inserted = 0
        for batch in chunked(candidates, SCAN_BATCH_SIZE):
            inserted += self.candidates.create_candidate_cache_batch(batch)
            _logger.trace(
                "Inserted candidate batch: source=%d size=%d",
                self.source.id, len(batch),
            )

        _logger.debug(
            "Source %d: cached %d/%d candidate(s)",
            self.source.id, inserted, len(candidates),
        )
        return inserted
