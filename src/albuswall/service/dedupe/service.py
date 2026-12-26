#
"""``DedupeService`` —— 同源去重：找出重复组、打系统标签、同步「可能重复」相册。

做什么（一轮 = :meth:`DedupeService.run`）
==========================================
1. **分组**：``DedupeRepository.list_duplicate_groups()`` 在同源内按
   ``(file_hash, file_size)`` 找至少两条的组（口径见那个仓储的 docstring）；
2. **过规则**：每条资产过一遍 ``dedupe_rules``（按 source 配置）算出有效口径
   :class:`~.rules.DedupeTarget`：``enabled=False`` 的资产直接出局；标签用哪几个
   也在这里定。出局之后组里不足两条 → 这一组不算重复；
3. **选「优先保留」**：同组里按 :func:`keep_rank` 挑一个（**所有**重复项都打重复
   标签，被选中的那个额外再打保留标签 —— 不是"只标一个"）；
4. **写标签**：把期望状态与现有绑定（``list_tag_bindings``）做差集，
   缺的补、多的撤。**只动"归服务管"的标签**（默认那两个 + 规则里写到过的），
   用户自己的标签一个都不碰；
5. **落成组**：每个重复组写一行派生组 + 它的成员（**被保留的那个当代表**），
   于是展开流（``AssetSet.groups = "expand"``）把重复项显示成流里的**连续块**。
   组的 uuid 是 uuid5 算出来的（``dedupe_group_uuid``），所以"重建"就是"再同步
   一次"；不再重复的组被**软删**（残留标记），又变回重复的组被**复活**。
   只动 uuid5 的派生组 —— 用户自己建的组一个字节都不碰；
6. **广播** ``duplicates_changed``。

清理（一轮 ``clean``，唯一会改变资产集合的动作）
================================================
``run`` 只打标签、只建组 —— 资产一条都不删。想真的把多余的那份收走，走
:meth:`DedupeService.clean`：

1. 与 ``run`` **同一套分组 + 同一套规则 + 同一个** ``pick_keep``（所以"删谁"
   与"标谁"永远是同一条口径，不会出现"标签说保留 A、清理却删了 A"）；
2. 每组**只留** ``pick_keep`` 选中的那一条，其余（``非保留项``）**先进回收站**
   —— 走 ``AssetOpsService.trash``（不是直接写仓储：那条路会广播
   ``assets_changed``，界面才会跟着变）。文件本身由回收站的保留期清掉
   （``TrashService.cleanup_expired``，默认 30 天），期间 ``trash.restore``
   可恢复；**不**在这里物理删除；
3. 被删的那些资产上的**系统标签先撤掉**：``list_tag_bindings`` 只看
   ``assets.is_deleted = 0``，进了回收站的资产在差集里看不见 —— 不撤就会在
   资产被恢复时"带着一个不再成立的重复标签"回来；
4. 组与保留者的标签由随后那一轮**全源** ``run`` 收尾：组里只剩一条 → 不再算
   重复 → 派生组**退役**、保留者身上的 ``duplicate`` / ``keep`` 一并撤掉
   （它确实不再是重复项了）。**必须是全源那一轮** —— 只同步单个源时
   ``retire_stale=False``，不会再成立的派生组会一直留着已删的成员行；
5. ``dry_run=True`` 一步都不写：只回计划（会删谁、保留谁、能回收多少字节）。

期望状态怎么算（同步而不是累加）
--------------------------------
期望状态是"这一轮算出来的全部绑定"（组内每个资产 → 重复标签；保留者 → 再+
保留标签），现有绑定是库里此刻的。所以：

* 同组资产被删 / 被踢出重复组 → 旧标签会被**撤掉**（不会永远挂着）；
* 一条资产进了新的重复组 → 补上；
* 重复跑 :meth:`run` 是幂等的（差集为空 = 零写）。

线程语义
--------
**被动服务**：不做周期任务、不开线程，只在别人调它时干活。现在的调用方是
装配层接的两条链（都在 ``service/__init__.py``）：

* ``ImportService.assets_imported`` —— 那个信号在导入 worker 线程上发，所以
  ``run()`` 通常跑在**导入 worker 线程**里；
* **启动时补一轮**（``DedupeService`` 的 boot 钩子，走 TaskService 的低优先级
  任务）—— 补的是"上机之前库里就已经存在的重复"：``assets_imported`` 只在
  一轮导入**真的进了新资产**（``ok > 0``）时才发，所以一个早就导完的库、或者
  装了去重服务之后还没再导入过的库，光靠信号一辈子不会被标（真实事故：
  20,731 条资产的库在去重服务上线之后一条系统标签都没有）。

写库走仓储（与 ``RepositoryAssetActions`` 同一套做法：服务信号属于主线程，
这里只写表）。广播用 :func:`~albuswall.service.shared.emit_quietly`，订阅方
（界面）按跨线程处理（``queued``）。**唯一的例外是清理**：删资产走
``AssetOpsService.trash``（服务层写入口），因为它要发 ``assets_changed`` ——
跟界面里点「删除」是同一条路（与 ``trash.restore`` 走 ``asset_ops`` 同一个
理由）。

``run()`` 自己带互斥（:data:`_run_lock`）：启动那轮和导入那轮可能撞上，两轮
并发算同一份差集虽然幂等，但会互相撤掉对方刚写的绑定（A 算完差集，B 中间插
进来把绑定写好了，A 再按旧快照写/删）。串行化比"想清楚幂等就行"便宜得多。

这把锁是**不可重入**的 ``Lock``：``clean()`` 内部要跑一轮 ``run``（见上面
"清理"第 4 步），所以真正干活的 :meth:`DedupeService._run_round` 假定调用方
**已经持锁**，公开的 ``run`` / ``clean`` 各加一次锁。不要在持锁时调公开入口
（自锁）。

慢不慢
------
一轮的开销是「一次分组扫描 + 一次绑定扫描 + 差集写」。分组扫描走
``idx_assets_dedupe_hash``，绑定扫描按"归服务管的标签"分片查 —— 都与资产总数
成线性、不按重复组数翻倍。实测 20,731 条资产 / 3,480 个重复组：首次写 12,398
条绑定约 0.34 s，之后每轮（零写）约 0.22 s —— 启动跑一轮的代价可以忽略。
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from uuid import UUID

from albuswall.common.constants.dedupe import (
    DUPLICATE_TAG_DISPLAY,
    DUPLICATE_TAG_NAME,
    KEEP_TAG_DISPLAY,
    KEEP_TAG_NAME,
    SYSTEM_TAG_ROOT,
    SYSTEM_TAG_ROOT_DISPLAY,
    dedupe_group_uuid,
    has_sequence_suffix,
)
from albuswall.dto.album import Asset
from albuswall.dto.tag.command import TagCreate
from albuswall.log import Logger, getLogger
from albuswall.service.rule_match import AssetAddress
from albuswall.service.shared import Described, emit_quietly, notify_progress
from albuswall.utils.signals import SignalDescriptor

from .rules import DedupeRuleSnapshot, DedupeTarget

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.asset import AssetRepository
    from albuswall.repositories.dedupe import DedupeRepository
    from albuswall.repositories.group import GroupRepository
    from albuswall.repositories.source import IngestSourceRepository
    from albuswall.repositories.tag import TagRepository
    from albuswall.service.asset.command.ops import AssetOpsService

__all__ = ["DedupeService", "keep_rank", "pick_keep"]

_logger: Logger = getLogger(__name__)

#: 一轮去重的互斥（见模块文档的"线程语义"）。模块级而不是实例级：同一个进程里
#: 只有一个 ``DedupeService``，但读写库的是**同一批表** —— 把锁绑在类上，
#: 连"以后不小心构造了第二个实例"也一并串行化。
_run_lock = threading.Lock()

#: 系统标签**段名 → 展示名**。路径里的名字是 ASCII（稳定、可写进规则），
#: 界面上看到的是中文（``tags.display_name``）。
_SYSTEM_TAG_DISPLAY: Dict[str, str] = {
    SYSTEM_TAG_ROOT: SYSTEM_TAG_ROOT_DISPLAY,
    DUPLICATE_TAG_NAME: DUPLICATE_TAG_DISPLAY,
    KEEP_TAG_NAME: KEEP_TAG_DISPLAY,
}


# ===========================================================================
# 「优先保留」的选择
# ===========================================================================
def keep_rank(asset: Asset, address: AssetAddress) -> Tuple[Any, ...]:
    """「优先保留」的排序键（**升序**，第一条就是被选中的那个）。

    判据按用户的约定，逐条排队：

    1. 逻辑名（去尾缀的 stem）末尾**没有**「（数字）」结构 → 排前面
       （``壁纸.png`` 胜过 ``壁纸（1）.png``；模式见
       :func:`~albuswall.common.constants.dedupe.has_sequence_suffix`）；
    2. 名字**长**的排前面（``-len(stem)``）：同名家族里更完整的那条优先；
    3. 兜底（与用户偏好无关，只为确定性）：``file_path`` 字典序、``uuid``。

    第 3 条只在这一组里前两条分不出胜负时才会用到 —— 同一份内容的两条资产
    必须**每次**选出同一个保留者，否则重复跑一轮就会让标签在两台机器上抖。
    """
    stem = address.stem or ""
    return (
        has_sequence_suffix(stem),      # False（没有（n））排前面
        -len(stem),                     # 名字长的排前面
        address.parent_dir,             # 目录浅 / 字典序靠前的优先
        str(asset.uuid),
    )


def pick_keep(
        members: Sequence[Tuple[Asset, AssetAddress]],
) -> Optional[Asset]:
    """从一组成员里选「优先保留」的那一个（空输入 → ``None``）。"""
    if not members:
        return None
    return min(members, key=lambda pair: keep_rank(*pair))[0]


# ===========================================================================
# 服务
# ===========================================================================
class DedupeService(Described):
    """同源去重（被动服务，见模块文档）。"""

    #: 重复标签的绑定变了。
    #: 契约：``cb(sender: DedupeService, *, groups: int, added: int, removed: int)``
    #: —— 只报这一轮的规模，不带 uuid 列表（订阅方要重新读一遍视图）。
    duplicates_changed = SignalDescriptor("duplicates_changed")

    def __init__(
            self,
            dedupe_repo: "DedupeRepository",
            asset_repo: "AssetRepository",
            tag_repo: "TagRepository",
            source_repo: "Optional[IngestSourceRepository]" = None,
            group_repo: "Optional[GroupRepository]" = None,
            asset_ops: "Optional[AssetOpsService]" = None,
    ) -> None:
        self._dedupe = dedupe_repo
        self._assets = asset_repo
        self._tags = tag_repo
        self._source_repo = source_repo
        #: 组仓储（可选）：给重复组落 ``groups`` / ``group_assets`` 行，让展开流
        #: 把重复项显示成连续块。``None`` = 只打标签、不建组（旧装配 / 单测）。
        self._groups = group_repo
        #: 资产写入口（可选）：清理时把多出来的那份**送进回收站**。``None`` =
        #: 只能 ``dry_run``（出计划不删），真实清理会抛 —— 不静默降级成"直接写
        #: 仓储"，那条路发不出 ``assets_changed``，界面不会跟着刷新。
        self._asset_ops = asset_ops

        # 源规则的进程内快照：只在 start() 从 DB 读一次（见 .rules 的"加载一次"）。
        self._rules = DedupeRuleSnapshot(self._load_rules)

    # ------------------------------------------------------------------ #
    # 自省 / 生命周期
    # ------------------------------------------------------------------ #
    def _describe_fields(self, *, verbose: bool):
        if verbose:
            yield f"repo={type(self._dedupe).__name__}"
            yield f"dedupe_rules=({self._rules.describe()})"

    def start(self) -> None:
        """容器启动时调用一次（幂等）：把全部源的 ``dedupe_rules`` 读进内存。"""
        self._rules.preload()

    def reload_rules(self) -> None:
        """重新从 DB 读一遍全部源的 ``dedupe_rules``（下一轮立即生效）。"""
        self._rules.reload()

    @property
    def dedupe_rules(self) -> DedupeRuleSnapshot:
        """规则快照（只读；``rules_for(source_id)`` 拿某个源的规则集）。"""
        return self._rules

    def _load_rules(self) -> Dict[int, Any]:
        """快照加载器：``{source_id: dedupe_rules 存储形态}``（排除 id=0 虚拟根）。"""
        if self._source_repo is None:
            return {}
        return {
            source.id: source.dedupe_rules
            for source in self._source_repo.get_source_candidates()
        }

    # ------------------------------------------------------------------ #
    # 读（诊断 / 命令行）
    # ------------------------------------------------------------------ #
    def duplicate_groups(
            self, source_ids: Optional[Sequence[int]] = None,
    ) -> List[List[Asset]]:
        """当前的重复组（**不打标签、不写库**，只回答"现在有哪些组"）。

        与 :meth:`run` 的分组口径一致（同一份扫描 + 同一套规则过滤），所以
        ``duplicate_groups()`` 里出现的资产就是 ``run()`` 会打上重复标签的那批。
        """
        return [
            [asset for asset, _target in group]
            for group in self._plan(source_ids)
        ]

    def count_duplicate_assets(
            self, source_ids: Optional[Sequence[int]] = None,
    ) -> int:
        """可能重复的资产条数（去重后的 uuid 数量）。"""
        uuids: Set[UUID] = set()
        for group in self._plan(source_ids):
            uuids.update(asset.uuid for asset, _target in group)
        return len(uuids)

    # ------------------------------------------------------------------ #
    # 写：一轮去重
    # ------------------------------------------------------------------ #
    def run(
            self,
            source_ids: Optional[Sequence[int]] = None,
            *,
            force: bool = False,
    ) -> Dict[str, int]:
        """跑一轮去重：算期望状态 → 与现有绑定做差集 → 写 → 广播。

        Args:
            source_ids: 只看这些源（``None`` = 全部源）。给定时，同步也只在这些
                源里做（别的源的旧标签不会被这一轮撤掉，派生组也不会被退役）。
            force: **强制重建** —— 先把上一轮的派生结果清空（派生组硬删、
                归服务管的标签绑定全撤），再按这一轮重算。等价于"把去重结果当
                作不存在"，用于"改完规则 / 换过哈希算法 / 觉得结果不对"之后
                的一次性重来。日常跑不需要它（差集语义本来就自愈）。

        Returns:
            ``{"groups": 组数, "assets": 命中的资产数, "added": 新增绑定数,
            "removed": 撤销绑定数, "purged_groups": 强删的派生组数,
            "groups_created" / "groups_revived" / "groups_retired",
            "members_added" / "members_removed" / "members_updated"}``
            （幂等：同一份期望状态下重跑一次，计数全是 0）。

        并发调用按 :data:`_run_lock` 串行：后到的那一轮会等前一轮写完再读现
        状（而不是拿旧快照算差集，把对方刚写的绑定又撤掉）。
        """
        with _run_lock:
            return self._run_round(source_ids, force=force)

    def _run_round(
            self,
            source_ids: Optional[Sequence[int]],
            *,
            force: bool = False,
    ) -> Dict[str, int]:
        """一轮去重的实现 —— **调用方必须已经持有** :data:`_run_lock`。

        公开入口 :meth:`run` 与 :meth:`clean` 都从持锁状态调它（锁不可重入）。
        """
        purged = 0
        if force:
            purged = self._purge_derived(source_ids)

        plan = self._plan(source_ids)                      # ① 分组 + 过规则
        desired = self._desired_bindings(plan)             # ② 期望：资产 → 标签路径
        paths = self._managed_paths()                      # ③ 归服务管的路径
        tag_uuids = self._resolve_tag_uuids(paths)         # ④ 路径 → uuid（缺的建出来）
        current = self._current_bindings(tag_uuids, source_ids)

        added, removed = self._apply(desired, current, tag_uuids)

        # ⑤ 落成组（被保留的那个当代表）—— 在标签之后，同一把锁里
        group_counts = self._sync_groups(plan, source_ids)

        groups = len(plan)
        assets = len(desired)
        group_changed = any(group_counts.values())
        if added or removed or group_changed:
            _logger.info(
                "Dedupe round finished: groups=%d assets=%d added=%d removed=%d"
                " group_sync=%s",
                groups, assets, added, removed, group_counts,
            )
            # 契约：cb(sender, *, groups, added, removed)
            emit_quietly(
                self.duplicates_changed, self,
                groups=groups, added=added, removed=removed,
            )
        return {
            "groups": groups, "assets": assets,
            "added": added, "removed": removed,
            "purged_groups": purged,
            **group_counts,
        }

    # ------------------------------------------------------------------ #
    # 写：清理（把「非保留项」送进回收站）
    # ------------------------------------------------------------------ #
    def clean(
            self,
            source_ids: Optional[Sequence[int]] = None,
            *,
            dry_run: bool = False,
            limit: Optional[int] = None,
            progress: Any = None,
    ) -> Dict[str, Any]:
        """清理重复项：每组留下「优先保留」的那条，其余送进回收站（口径见模块
        文档的"清理"一节）。

        Args:
            source_ids: 只看这些源（``None`` = 全部源）。**删除**只在这些源里
                发生；收尾那一轮同步跑的是全源（见 Returns 的 ``follow_up``）。
            dry_run: 只出计划，一步都不写（``items`` 里是"会删谁 / 留谁"）。
            limit: 本轮最多删多少条（``None`` = 不限）。截断之后组里可能还剩
                多条 —— 那它照旧是重复组，下一轮清理接着删；不影响正确性。
            progress: 进度出口（``progress(label=…, current=…, total=…, message=…)``）。
                由调用方给（CLI 传 ``albuswall.cli.progress.report``）；``None`` =
                不报进度。四个阶段各报一条：分组 → 撤标签 → 送回收站 → 同步。

        Returns:
            ``{"groups": 命中的重复组数, "candidates": 本轮要删的资产数,
            "bytes": 这些资产的总字节（可回收空间）, "tags_removed": 从它们身上
            撤掉的系统标签绑定数, "trashed": 真的进了回收站的数量,
            "already_deleted" / "missing": 计划内但没删成的（另一处已删 / 不见了）,
            "dry_run": 是否只出计划, "follow_up": 收尾那一轮全源同步的计数 or
            None, "items": 计划明细（**只有** ``dry_run`` 才带上）}``。

        幂等：清理之后再跑一次，重复组已经没了（剩下的都是单条）→
        ``candidates`` 为 0、零写。
        """
        with _run_lock:
            notify_progress(progress, label="分组扫描")
            entries = self._clean_plan(source_ids)
            if limit is not None:
                entries = entries[: max(int(limit), 0)]

            groups = len({group_uuid for group_uuid, _keep, _victim in entries})
            candidates = len(entries)
            total_bytes = sum(
                int(victim.file_size or 0)
                for _group_uuid, _keep, victim in entries
            )

            base: Dict[str, Any] = {
                "groups": groups,
                "candidates": candidates,
                "bytes": total_bytes,
                "tags_removed": 0,
                "trashed": 0,
                "already_deleted": 0,
                "missing": 0,
                "dry_run": bool(dry_run),
                "follow_up": None,
            }
            if dry_run:
                base["items"] = [
                    {
                        "group_uuid": group_uuid,
                        "keep": str(keep.uuid),
                        "asset_uuid": str(victim.uuid),
                        "file_path": victim.file_path,
                        "file_size": int(victim.file_size or 0),
                    }
                    for group_uuid, keep, victim in entries
                ]
                return base
            if not entries:
                return base
            if self._asset_ops is None:          # pragma: no cover - 装配缺失
                raise RuntimeError(
                    "dedupe cleanup needs asset_ops_service (asset_ops=None)"
                )

            victims = [victim for _group_uuid, _keep, victim in entries]
            notify_progress(
                progress, label="撤系统标签", current=0, total=candidates,
                message=f"{candidates} 条",
            )
            # ① 先撤系统标签（资产还活着，绑定才看得见）；见模块文档第 3 步
            base["tags_removed"] = self._strip_managed_tags(victims)
            notify_progress(
                progress, label="撤系统标签", current=candidates,
                total=candidates, message=f"撤掉 {base['tags_removed']} 条绑定",
            )
            # ② 送进回收站（走服务层写入口：会广播 assets_changed）
            notify_progress(
                progress, label="送进回收站", current=0, total=candidates,
                message=f"{total_bytes / 1024 / 1024:.1f} MB",
            )
            outcome = self._asset_ops.trash([asset.uuid for asset in victims])
            base["trashed"] = len(getattr(outcome, "changed", ()) or ())
            base["already_deleted"] = len(
                getattr(outcome, "already_deleted", ()) or ())
            base["missing"] = len(getattr(outcome, "missing", ()) or ())
            notify_progress(
                progress, label="送进回收站", current=base["trashed"],
                total=candidates, message=f"{base['trashed']} 条进回收站",
            )
            # ③ 收尾：全源同步（组退役 + 保留者的系统标签撤掉）
            notify_progress(progress, label="同步组与标签")
            base["follow_up"] = self._run_round(None)
            notify_progress(
                progress, label="完成", current=candidates, total=candidates,
                message=f"{base['trashed']} 条已进回收站",
            )

            _logger.info(
                "Dedupe cleanup finished: groups=%d candidates=%d bytes=%d"
                " trashed=%d already_deleted=%d missing=%d tags_removed=%d",
                groups, candidates, total_bytes, base["trashed"],
                base["already_deleted"], base["missing"],
                base["tags_removed"],
            )
            return base

    def _clean_plan(
            self, source_ids: Optional[Sequence[int]],
    ) -> List[Tuple[str, Asset, Asset]]:
        """清理计划：``[(派生组 uuid, 保留者, 要删的那条), …]``（只读）。

        与 :meth:`run` 同一份 ``_plan`` + 同一个 :func:`pick_keep`，所以"删谁"
        与"标谁"永远一致。**保留者永不出现在"要删的那条"里** —— 派生组的代表
        就是它（``_sync_groups`` 用同一个排序键），删了它组会因为没有可见代表
        而散开（见 ``repositories/utils/item_source.py`` 的 ``visible_groups``）。

        顺序确定（plan 的顺序 + 组内 ``keep_rank``），所以 ``limit`` 截断稳定。
        """
        entries: List[Tuple[str, Asset, Asset]] = []
        seen: Set[UUID] = set()
        for group in self._plan(source_ids):
            members = [
                (asset, AssetAddress.from_asset(asset))
                for asset, _target in group
            ]
            keep = pick_keep(members)
            if keep is None:                # 理论外（_plan 保证每组 ≥ 2 条）
                continue
            group_uuid = str(dedupe_group_uuid(
                int(keep.source_id or 0), str(keep.file_hash),
                int(keep.file_size or 0),
            ))
            for asset, _address in members:
                if asset.uuid == keep.uuid or asset.uuid in seen:
                    continue
                seen.add(asset.uuid)
                entries.append((group_uuid, keep, asset))
        return entries

    def rebuild(
            self, source_ids: Optional[Sequence[int]] = None,
    ) -> Dict[str, int]:
        """**强制重建**：重读规则 → 清空派生结果 → 重算一轮。

        与 ``run(force=True)`` 的差别只有一步：先把 ``dedupe_rules`` 从库里重读
        一遍（规则快照平时只在启动 / ``source_changed`` 时刷新）。命令行
        ``dedupe.rebuild`` 走的就是这里。
        """
        self.reload_rules()
        return self.run(source_ids, force=True)

    # ------------------------------------------------------------------ #
    # 组：派生组的落库 / 清理
    # ------------------------------------------------------------------ #
    def _purge_derived(self, source_ids: Optional[Sequence[int]]) -> int:
        """清空上一轮的派生组（强制重建的第一步）。

        只删 uuid5 的派生组（用户建的组不碰）；整源重建才删 —— 指定了
        ``source_ids`` 时删的是"这些源的重复组会重建"的那些，**不清整表**：
        拿源列表去推组属于谁没有可靠依据（组 uuid 是哈希，不含源标签之外的
        索引信息），所以**指定源时不清理**，交给后续同步自愈。
        """
        if self._groups is None or source_ids is not None:
            return 0
        return int(self._groups.purge_derived())

    def _sync_groups(
            self,
            plan: Sequence[Sequence[Tuple[Asset, DedupeTarget]]],
            source_ids: Optional[Sequence[int]],
    ) -> Dict[str, int]:
        """把这一轮的重复组落成 ``groups`` / ``group_assets``（差集语义）。

        期望状态：每个重复组一个 ``dedupe_group_uuid(源, 哈希, 尺寸)`` 的组，
        成员是组里**过完规则**的那些资产，**被保留的那个当代表**、``sort_order``
        最小（一期"代表排最前"），其余按 :func:`keep_rank` 排下去（确定性）。

        没有组仓储（旧装配 / 单测）时什么都不做 —— 打标签照旧。
        """
        counts = {
            "groups_created": 0, "groups_revived": 0, "groups_retired": 0,
            "members_added": 0, "members_removed": 0, "members_updated": 0,
        }
        if self._groups is None:
            return counts

        desired: Dict[str, List[Tuple[str, bool, int]]] = {}
        for group in plan:
            members = [
                (asset, AssetAddress.from_asset(asset))
                for asset, _target in group
            ]
            if len(members) < 2:
                continue                        # ≤1 条不算重复，不生成组行
            ordered = sorted(members, key=lambda pair: keep_rank(*pair))
            first = ordered[0][0]
            group_uuid = dedupe_group_uuid(
                int(first.source_id or 0), str(first.file_hash),
                int(first.file_size or 0),
            )
            desired[str(group_uuid)] = [
                (str(asset.uuid), index == 0, index)
                for index, (asset, _address) in enumerate(ordered)
            ]
        return self._groups.sync(
            desired, retire_stale=source_ids is None)

    # ================================================================== #
    # 内部：规划（分组 + 规则过滤 + 选保留者）
    # ================================================================== #
    def _plan(
            self, source_ids: Optional[Sequence[int]],
    ) -> List[List[Tuple[Asset, DedupeTarget]]]:
        """一轮的完整计划：``[[(资产, 口径), …], …]``（每个内层列表是一组重复）。

        规则在这里过滤：``enabled=False`` 的资产出局，组里剩下不足两条 → 整组
        不算重复（"两个或多个相同才算重复"）。
        """
        planned: List[List[Tuple[Asset, DedupeTarget]]] = []
        for group in self._dedupe.list_duplicate_groups(source_ids):
            survivors: List[Tuple[Asset, DedupeTarget]] = []
            for asset in group:
                target = self._target_for(asset)
                if not target.enabled:
                    continue
                survivors.append((asset, target))
            if len(survivors) > 1:
                planned.append(survivors)
        return planned

    def _target_for(self, asset: Asset) -> DedupeTarget:
        """一条资产的有效口径（按它所属源的规则集）。"""
        rule_set = self._rules.rules_for(int(asset.source_id or 0))
        if not rule_set:
            return DedupeTarget()
        address = AssetAddress.from_asset(asset)
        return rule_set.resolve(address)

    def _desired_bindings(
            self, plan: Sequence[Sequence[Tuple[Asset, DedupeTarget]]],
    ) -> Dict[UUID, Set[str]]:
        """期望状态：``{asset_uuid: {标签路径, …}}``。

        组里**每一个**资产都拿重复标签；按 :func:`keep_rank` 选中的那一个**再**
        加保留标签。不同组的资产不会重叠（一条资产只属于一个 (源, hash, 尺寸)
        组），所以这里直接赋值即可。
        """
        desired: Dict[UUID, Set[str]] = {}
        for group in plan:
            members = [
                (asset, AssetAddress.from_asset(asset))
                for asset, _target in group
            ]
            keep = pick_keep(members)
            for asset, target in group:
                paths = set(target.tags)
                if keep is not None and asset.uuid == keep.uuid:
                    paths.update(target.keep_tags)
                desired[asset.uuid] = paths
        return desired

    # ================================================================== #
    # 内部：标签解析 / 差集 / 写
    # ================================================================== #
    def _managed_paths(self) -> Tuple[str, ...]:
        """这一轮"归服务管"的标签路径（默认值 + 所有规则里写到过的）。"""
        return self._rules.managed_tags()

    def _resolve_tag_uuids(self, paths: Iterable[str]) -> Dict[str, UUID]:
        """标签路径 → uuid（不存在就按 ``parent/child`` 建出来）。

        建的时候顺带给**系统标签**写中文展示名（``__system__`` → ``系统``、
        ``duplicate`` → ``重复``、``keep`` → ``保留``）：路径里的名字是 ASCII，
        界面看到的是中文。别的路径（用户自己在规则里写的）展示名就用段名。

        建不出来（并发冲突 / 父链缺失）就跳过这条路径并记 warning —— 少一个
        标签不该让整轮去重失败。
        """
        resolved: Dict[str, UUID] = {}
        for path in paths:
            tag_uuid = self._ensure_tag_path(path)
            if tag_uuid is None:
                _logger.warning(
                    "Dedupe: cannot resolve tag path %r; skipped", path,
                )
                continue
            resolved[path] = tag_uuid
        return resolved

    def _existing_tag_uuids(self, paths: Iterable[str]) -> Dict[str, UUID]:
        """``{路径: uuid}`` —— 与 :meth:`_resolve_tag_uuids` 同口径，但**只查不建**。

        清理用：撤标签不该顺手把标签建出来（一个不存在的标签本来就没有绑定要
        撤）。路径里任何一段查不到就整条跳过。
        """
        resolved: Dict[str, UUID] = {}
        for path in paths:
            parts = [
                part.strip()
                for part in str(path or "").replace("\\", "/").split("/")
                if part.strip()
            ]
            if not parts:
                continue
            parent: Optional[UUID] = None
            for part in parts:
                found = self._tags.find_by_name(parent, part)
                if found is None:
                    parent = None
                    break
                parent = found
            if parent is not None:
                resolved[path] = parent
        return resolved

    def _strip_managed_tags(self, assets: Sequence[Asset]) -> int:
        """把这些资产上「归服务管」的标签全撤掉，返回撤掉的绑定数。

        为什么清理要显式做这一步（而不是交给 :meth:`run`）：``run`` 的差集读的
        现状来自 ``list_tag_bindings``，它只查 ``assets.is_deleted = 0`` 的绑定
        —— 资产进了回收站就在差集里消失了。不显式撤，那些 ``duplicate`` /
        ``keep`` 绑定会留在行上，用户在保留期内 ``trash.restore`` 恢复时就会
        "带着一个不再成立的重复标签"回来（启动那轮补算要等下一次启动）。

        只动归服务管的路径（默认两个 + 规则里写到的），用户标签一个都不碰。

        走批量入口（:meth:`AssetRepository.remove_tags_from_assets`）：清理一轮
        可能要撤几千条资产 —— 逐条一次事务是几千次提交，比整轮分组扫描还慢，
        还会把命令拖过客户端 5 s 的 IPC 超时。
        """
        tag_uuids = self._existing_tag_uuids(self._managed_paths())
        if not tag_uuids:
            return 0
        return int(self._assets.remove_tags_from_assets(
            [asset.uuid for asset in assets], list(tag_uuids.values())))

    def _ensure_tag_path(self, path: str) -> Optional[UUID]:
        """``parent/child`` → 最深标签 uuid（每段"同层同名复用，否则新建"）。

        与 ``TagService.ensure_path`` 同语义，但**不**走服务层：``run()`` 跑在
        导入 worker 线程上，服务层的写信号属于主线程的事，这里只写表。
        """
        parts = [
            part.strip()
            for part in str(path or "").replace("\\", "/").split("/")
            if part.strip()
        ]
        if not parts:
            return None

        parent: Optional[UUID] = None
        for part in parts:
            existing = self._tags.find_by_name(parent, part)
            if existing is not None:
                parent = existing
                continue
            created = self._tags.create(TagCreate(
                name=part,
                display_name=_SYSTEM_TAG_DISPLAY.get(part, part),
                parent_uuid=parent,
            ))
            if created is None:
                # 并发下别人抢先建了同名标签：再查一次，仍没有就放弃这条路径。
                created = self._tags.find_by_name(parent, part)
            if created is None:
                return None
            parent = created
        return parent

    def _current_bindings(
            self,
            tag_uuids: Dict[str, UUID],
            source_ids: Optional[Sequence[int]],
    ) -> Dict[UUID, Set[str]]:
        """现状：``{asset_uuid: {标签路径, …}}``（只含"归服务管"的标签）。"""
        by_uuid: Dict[str, str] = {
            str(uuid): path for path, uuid in tag_uuids.items()
        }
        current: Dict[UUID, Set[str]] = {}
        if not by_uuid:
            return current
        for asset_uuid, tag_uuid in self._dedupe.list_tag_bindings(
                list(tag_uuids.values()), source_ids):
            path = by_uuid.get(str(tag_uuid))
            if path is None:      # 理论外（查的就是这几个 uuid），防御一下
                continue
            current.setdefault(asset_uuid, set()).add(path)
        return current

    def _apply(
            self,
            desired: Dict[UUID, Set[str]],
            current: Dict[UUID, Set[str]],
            tag_uuids: Dict[str, UUID],
    ) -> Tuple[int, int]:
        """差集写库：缺的补上、多的撤掉。返回 ``(added, removed)``。"""
        added = 0
        removed = 0
        for asset_uuid in sorted(set(desired) | set(current),
                                 key=lambda u: str(u)):
            want = desired.get(asset_uuid, set())
            have = current.get(asset_uuid, set())
            to_add = [
                tag_uuids[path] for path in sorted(want - have)
                if path in tag_uuids
            ]
            to_remove = [
                tag_uuids[path] for path in sorted(have - want)
                if path in tag_uuids
            ]
            if to_add:
                added += int(self._assets.add_tags_to_asset(asset_uuid, to_add))
            if to_remove:
                removed += int(
                    self._assets.remove_tags_from_asset(asset_uuid, to_remove)
                )
        return added, removed

