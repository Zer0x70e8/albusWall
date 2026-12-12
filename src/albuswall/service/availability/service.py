#
"""``AvailabilityService`` —— 导入源可用性的**只读翻译层**。

它回答两类问题，除此之外什么都不做（不判定、不缓存、不写库）：

=============================  ==============================================
问题                            方法
=============================  ==============================================
哪些源现在离线（拼 SQL 用）      :meth:`offline_source_ids`
某个源 / 某张资产现在什么状态    :meth:`source_state_of` / :meth:`asset_state_of`
哪些资产挂在离线源下面           :meth:`offline_asset_uuids`
诊断用的一览                     :meth:`source_states` / :meth:`summary`
强制重判（无事件时）             :meth:`refresh`
=============================  ==============================================

为什么不自己保存一份状态
------------------------
"源在线吗"的判定链（设备在场 → 挂载 → 目录）在源域，且那里本来就要在
设备触发回调时重算一遍。本层再存一份就意味着两份状态、两个更新时机；
少更新一次的表现正是本功能要修的那个 bug（"缩略图还在、文件读不出"）。
因此每次查询都向 ``SourceStateService`` 取快照 —— 那是一份几十项的 dict
拷贝，代价远低于一次 SQL 查询。

信号
----
``availability_changed``：``cb(sender, *, source_ids: tuple[int, ...])``。
只是把源域的同名信号**转发**一次，好让界面只依赖本服务这一个 key
（界面不该知道源域的跟踪集长什么样）。订阅方要重读"当前可见资产"。

线程
----
查询方法只读内存 + 只读仓储，任何线程安全；:meth:`refresh` 会走源域的
主线程边界（内部有挂载 / 扫描提交），因此可以从 IPC 线程直接调。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict, Iterable, List, Tuple
from uuid import UUID

from albuswall.common.enums import SourceAvailability
from albuswall.dto.visibility import VISIBLE_IF_ONLINE, AssetVisibility
from albuswall.log import Logger, getLogger
from albuswall.service.shared import Described, emit_quietly
from albuswall.utils.signals import SignalDescriptor

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.view import ViewRepository
    from albuswall.service.source.state.service import SourceStateService

__all__ = ["AvailabilityService"]

_logger: Logger = getLogger(__name__)

#: :meth:`AvailabilityService.offline_asset_uuids` 的默认上限。
#:
#: 这个接口是给诊断 / CLI 用的（"离线源下面到底有多少东西"），不是给分页
#: 读路径用的：没有上限的话，一个几十万张的外置库拔线后会一次性物化整个
#: uuid 列表。要全部数据请显式传更大的 ``limit``（或者干脆别过滤）。
DEFAULT_OFFLINE_LIST_LIMIT = 200


class AvailabilityService(Described):
    """导入源可用性 → 读路径可用的三个问题。"""

    # 类属性 → 必须用 SignalDescriptor（lazy、实例间共享）。
    # 契约：cb(sender: AvailabilityService, *, source_ids: tuple[int, ...])
    availability_changed = SignalDescriptor("availability_changed")

    def __init__(
            self,
            source_state: "SourceStateService",
            view_repo: "ViewRepository",
    ) -> None:
        self._source_state = source_state
        self._view_repo = view_repo
        self._started = False

    # ------------------------------------------------------------------ 自省
    def _describe_fields(self, *, verbose: bool):
        yield f"offline={len(self.offline_source_ids())}"
        if verbose:
            yield f"states={self.summary()}"
            yield f"view_repo={type(self._view_repo).__name__}"

    # ------------------------------------------------------------------ 生命周期
    def start(self) -> None:
        """订阅源域的可用性信号（幂等）。"""
        if self._started:
            _logger.warning("AvailabilityService already started; ignored")
            return
        self._source_state.availability_changed.connect(self._on_state_changed)
        self._started = True
        _logger.info(
            "AvailabilityService started (states=%s)", self.summary(),
        )

    def shutdown(self) -> None:
        """断开订阅（幂等）。本服务没有自己的线程 / 任务。"""
        if not self._started:
            return
        self._source_state.availability_changed.disconnect(
            self._on_state_changed)
        self._started = False
        _logger.info("AvailabilityService stopped")

    def _on_state_changed(self, _sender: object, *, source_ids) -> None:
        """源域报告可用性变化 → 原样转发给界面 / 命令层。"""
        ids = tuple(sorted(int(sid) for sid in (source_ids or ())))
        if not ids:
            return
        emit_quietly(self.availability_changed, self, source_ids=ids)

    # ------------------------------------------------------------------ 查询
    def source_states(self) -> Dict[int, SourceAvailability]:
        """``{source_id: 状态}`` 快照（副本）。"""
        return self._source_state.availability_snapshot()

    def source_state_of(self, source_id: int) -> SourceAvailability:
        """单源状态；没判定过 / 已删除 / 虚拟根 → ``UNKNOWN``。"""
        return self._source_state.availability_of(int(source_id))

    def is_source_online(self, source_id: int) -> bool:
        """该源现在能不能读（只有 ``ONLINE`` 为真）。"""
        return self.source_state_of(source_id).is_online

    def offline_source_ids(self) -> Tuple[int, ...]:
        """**当前离线**的源 id（升序）—— 读路径直接拿去拼 SQL 排除集。

        口径是 :attr:`SourceAvailability.hides_assets`：只有环境性离线
        （拔盘 / 挂载失败 / 目录不见了）在这里。``DISABLED`` / ``INVALID``
        不隐藏资产（禁用 ≠ 看不见，配置写错更不该让照片凭空消失）。
        """
        return self._source_state.offline_source_ids()

    def summary(self) -> Dict[str, int]:
        """``{状态值: 源数量}``（诊断 / CLI 一览用）。"""
        return self._source_state.summary()

    def refresh(self) -> Dict[int, SourceAvailability]:
        """强制重新判定全部源（没有事件但环境变了时用）。

        典型场景：非设备源（fstab 挂的内置盘）被系统 ``umount`` —— 没有
        任何信号会告诉应用，只能显式重判。CLI 入口是
        ``source.availability --refresh``（走本方法）。
        """
        states = self._source_state.refresh_all()
        _logger.info("Availability refreshed: %s", self.summary())
        return states

    # ------------------------------------------------------------------ 资产视角
    def asset_states(
            self, asset_uuids: Iterable[str | UUID],
    ) -> Dict[str, SourceAvailability]:
        """批量查"这些资产各自所在源的可用性"。

        Returns:
            ``{canonical uuid str: 状态}``；查不到的 uuid（不存在 / 非法）
            **不出现在结果里**（与项目里其它批量查询的约定一致：用"键缺失"
            表达 missing，不要喂 ``None``）。

        代价：一次 ``assets`` 的 ``uuid IN (...)`` 查询 + 一次内存快照拷贝。
        资产不存在时状态无从谈起，因此不会是 ``UNKNOWN`` 键值对。
        """
        wanted = [str(u) for u in asset_uuids]
        if not wanted:
            return {}
        source_of = self._view_repo.source_ids_by_uuids(wanted)
        if not source_of:
            return {}
        states = self._source_state.availability_snapshot()
        return {
            uuid: states.get(source_id, SourceAvailability.UNKNOWN)
            for uuid, source_id in source_of.items()
        }

    def asset_state_of(self, asset_uuid: str | UUID) -> SourceAvailability:
        """单张资产所在源的可用性；资产不存在 → ``UNKNOWN``。"""
        key = str(asset_uuid)
        return self.asset_states([key]).get(key, SourceAvailability.UNKNOWN)

    def offline_asset_uuids(
            self,
            *,
            limit: int = DEFAULT_OFFLINE_LIST_LIMIT,
            visibility: AssetVisibility = VISIBLE_IF_ONLINE,
    ) -> List[UUID]:
        """挂在离线源下面的资产 uuid（诊断 / CLI 用）。

        口径（默认 ``VISIBLE_IF_ONLINE``）是"**源要是在线就看得见的那批**"：
        只放行拔盘这一段，软删 / 用户隐藏的照旧不算 —— 它们本来就不该出现，
        拔不拔盘与它们无关。要连回收站一起看就传
        ``visibility_for(deleted=True, offline=True)``。

        Args:
            limit: 最多返回多少条（``<= 0`` 表示不设上限）。默认 200 条：
                这是"看看拔盘影响了哪些东西"的接口，不是分页读路径。
            visibility: 可见性口径（见上）。

        没有离线源时返回空列表（也是"现在一切正常"的常见答案）。
        """
        offline = self.offline_source_ids()
        if not offline:
            return []
        return self._view_repo.list_asset_uuids_by_sources(
            offline, visibility=visibility, limit=limit,
        )

    def offline_asset_count(
            self,
            *,
            visibility: AssetVisibility = VISIBLE_IF_ONLINE,
    ) -> int:
        """:meth:`offline_asset_uuids` 的计数版（不受 ``limit`` 影响）。"""
        offline = self.offline_source_ids()
        if not offline:
            return 0
        return self._view_repo.count_assets_by_sources(
            offline, visibility=visibility,
        )
