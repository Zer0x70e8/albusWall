#
"""``AssetOpsService`` —— 资产写用例（收藏 / 回收站 / 相册归属 / 分类）。

职责边界
--------
**持有**：无运行时状态，不建连接、不读配置、不做 IO、不启动后台线程。

**依赖**（全部构造注入）：

* ``AssetRepository`` —— 写 ``assets``（收藏 / 软删）与 ``album_assets``（成员）；
* ``ViewRepository``  —— 可见性口径（"这条资产现在能不能被写"）。
  **只读**，与 ``ViewService`` 用的是同一个仓储、同一套 where 条件；
* ``TrashService``    —— 恢复 / 清空回收站（uuid 面）；
* ``AssetTagService`` —— 将来批量打标签时组合它，而不是抄一遍仓储调用
  （当前所有公开接口都不使用它，保留注入位是为了避免以后再改构造签名）。

与 ``ViewService`` 的分工：读走 view，写走这里。两者共用同一套可见性判定
（``ViewRepository``），所以"列表里看得到"和"写得动"永远一致。

写操作的记账纪律
----------------
所有批量接口一律以**仓储返回的实际变化**为准记账，不信输入：

* ``soft_delete_by_uuids`` 返回真正被软删的 uuid；
* ``add_to_album`` / ``remove_from_album`` 返回真正新增 / 删除的 uuid；
* ``move_between_albums`` 返回 repo 层的 ``MoveOutcome``。

原因是"先分类后写"两步之间必然有窗口（并发软删 / 恢复 / 用户在另一处操作），
而撤销栈只能记真正发生的事 —— 记多了会撤销出幻觉，记少了会留下脏数据。

线程与信号
----------
不做线程切换：本服务只写 DB，不碰任何"属主线程状态"（对比源域的
``TrackingState``）。

写成功之后发一个 :attr:`assets_changed`（契约 ``cb(sender: AssetOpsService,
*, asset_uuids: tuple[str, ...], kind: str)``）：``kind`` 取
``favorite`` / ``trash`` / ``restore`` / ``album_add`` / ``album_remove`` /
``album_move`` / ``purge``。载荷只含**真正发生变化**的资产 uuid（以仓储返回
为准，不信输入），订阅方（内容网格 / 详情页 / 相册封面）据此重读。
这样"界面自己改自己刷新"与"命令行 / IPC 改了界面没反应"的区别消失了：
两者都只是"服务发了信号 → 界面刷新"。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable
from uuid import UUID

from albuswall.dto.asset.events import (
    ClassifiedAssets,
    FavoriteResult,
    HiddenResult,
    MembershipResult,
    MoveResult,
    PurgeReport,
    RestoreConflict,
    RestoreResult,
    SkippedAsset,
    SkipReason,
    TrashResult,
)
from albuswall.dto.utils import UUIDLike, to_uuid
from albuswall.dto.visibility import ALLOW_ALL
from albuswall.log import Logger, getLogger
from albuswall.service.errors import (
    AlbumNotFound,
    BatchAtomicityError,
    NotAMutableAlbum,
)
from albuswall.service.shared import (
    Described,
    dedupe_uuids,
    emit_quietly,
    ensure_mutable_album,
    restore_conflict_uuid,
    to_restore_conflict_reason,
    uuid_set,
)
from albuswall.utils.signals import SignalDescriptor

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.asset import AssetRepository
    from albuswall.repositories.view import ViewRepository
    from albuswall.service.asset.trash import TrashService

__all__ = ["AssetOpsService"]

_logger: Logger = getLogger(__name__)

#: 仓储 ``classify_by_uuids`` 的状态词表 → 内部两态。
#: 仓储可能用 ``active`` / ``visible`` 两种写法（历史原因），两者都认。
_VISIBLE_STATES = frozenset({"visible", "active"})
_DELETED_STATES = frozenset({"deleted"})

#: repo 层 ``MoveSkipReason`` 字符串 → 领域 ``SkipReason``。
#: 两套词表是刻意的（仓储层不 import dto.asset）；这张表是唯一翻译点。
_MOVE_SKIP_REASON_MAP = {
    "asset_missing": SkipReason.ASSET_MISSING,
    "asset_invisible": SkipReason.ASSET_NOT_VISIBLE,
    "source_invisible": SkipReason.SOURCE_ALBUM_NOT_VISIBLE,
    "dst_album_missing": SkipReason.TARGET_ALBUM_NOT_VISIBLE,
    "dst_album_deleted": SkipReason.TARGET_ALBUM_NOT_VISIBLE,
    "not_in_source": SkipReason.ASSET_NOT_IN_SOURCE,
}

class AssetOpsService(Described):
    """资产写用例编排（被动服务）。"""

    #: 资产变更（类属性 → ``SignalDescriptor``，lazy 且实例间共享）。
    #: 契约：``cb(sender: AssetOpsService, *, asset_uuids: tuple[str, ...],
    #: kind: str)``
    assets_changed = SignalDescriptor("assets_changed")

    def __init__(
            self,
            asset_repo: "AssetRepository",
            view_repo: "ViewRepository",
            trash_service: "TrashService",
            tag_service: Any = None,
    ) -> None:
        self._asset_repo = asset_repo
        self._view_repo = view_repo
        self._trash_service = trash_service
        # 预留：将来批量打标签时组合 AssetTagService，而不是抄它的仓储调用。
        self._tag_service = tag_service

    def _emit(self, asset_uuids: Iterable[UUIDLike], kind: str) -> None:
        """广播 :attr:`assets_changed`；空集合不发（没有变化就没有事件）。

        同时留一条 INFO：**这批 uuid 被做了什么**（收藏 / 隐藏 / 回收 / 恢复 /
        相册搬家 / 彻底删除）。批量操作一次几百个 uuid，日志里只报数量 + 前几个
        样例 —— 要全量就去查库，要定位「哪批操作」看这一行。
        """
        uuids = tuple(str(u) for u in asset_uuids)
        if not uuids:
            return
        _logger.info(
            "assets %s: count=%d first=%s",
            kind, len(uuids), ", ".join(uuids[:3]) or "-",
        )
        emit_quietly(self.assets_changed, self, asset_uuids=uuids, kind=kind)

    def _describe_fields(self, *, verbose: bool):
        if verbose:
            yield f"asset={type(self._asset_repo).__name__}"
            yield f"view={type(self._view_repo).__name__}"
            yield f"trash={type(self._trash_service).__name__}"

    # ------------------------------------------------------------------ #
    # 守卫与分类
    # ------------------------------------------------------------------ #
    def classify_assets(
            self, asset_uuids: Iterable[UUIDLike],
    ) -> ClassifiedAssets:
        """一次批量查出 visible / deleted / missing 三类资产。

        三类**互斥**，并集 = 去重后的输入（不额外扩展）。

        非原子：只是只读快照，不保证与后续写操作之间没有并发变化；写接口
        因此始终以仓储的"实际变化返回值"记账。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return ClassifiedAssets()

        rows = self._view_repo.classify_by_uuids(uuids) or {}
        # 契约键是 canonical str；这里再 to_uuid 归一化，容忍 UUID 键的实现，
        # 避免 dict.get(UUID) 静默 miss 把一切判成 missing。
        state_by_uuid = {to_uuid(k): v for k, v in dict(rows).items()}

        visible: list[UUID] = []
        deleted: list[UUID] = []
        missing: list[UUID] = []
        for u in uuids:
            state = state_by_uuid.get(u)
            if state is None:
                missing.append(u)
                continue
            normalized = str(state)
            if normalized in _VISIBLE_STATES:
                visible.append(u)
            elif normalized in _DELETED_STATES:
                deleted.append(u)
            else:
                # 未定义状态保守归为 missing：宁可跳过，不可误写。
                _logger.warning(
                    "unknown visibility state %r for asset %s; treat as missing",
                    state, u,
                )
                missing.append(u)

        return ClassifiedAssets(
            visible=tuple(visible),
            deleted=tuple(deleted),
            missing=tuple(missing),
        )

    def ensure_mutable_album(self, album_uuid: UUIDLike) -> None:
        """确保相册存在且不是系统 / 回收站相册。

        实现与 ``AlbumService`` **共用** ``service.shared`` 的那一份
        （顺序：先回收站、再系统相册、最后存在性）。

        Raises:
            NotAMutableAlbum: 回收站相册（``reason="trash"``）或其它系统相册
                （``reason="system"``）。
            AlbumNotFound: uuid 不对应任何相册行（含非法 uuid）。

        注意：本方法**不**检查普通相册是否可见（已软删）；那由各写接口转成
        逐项 ``skipped(TARGET_ALBUM_NOT_VISIBLE)``。
        """
        ensure_mutable_album(self._view_repo, album_uuid)

    def is_system_album(self, album_uuid: UUIDLike) -> bool:
        """相册是否为系统相册（All / Trash 等虚拟相册）。"""
        return bool(self._view_repo.is_system_album(to_uuid(album_uuid)))

    def is_trash_album(self, album_uuid: UUIDLike) -> bool:
        """相册是否为回收站相册。"""
        return bool(self._view_repo.is_trash_album(to_uuid(album_uuid)))

    # ------------------------------------------------------------------ #
    # 核心写操作
    # ------------------------------------------------------------------ #
    def set_favorite(
            self, asset_uuid: UUIDLike, favorite: bool,
    ) -> FavoriteResult:
        """设置 / 取消资产收藏。

        读旧值 → 相同则**不写库** → 不同则写。返回的 ``outcome`` 区分
        ``updated``（``previous_value`` 供撤销）/ ``noop`` / ``not_found``。

        前置条件：无 —— 收藏对已软删 / 已隐藏 / 源离线资产同样合法（写路径
        不该被可见性挡住），所以这里用 ``ALLOW_ALL`` 读。
        """
        uuid = to_uuid(asset_uuid)
        asset = self._view_repo.get_asset(uuid, visibility=ALLOW_ALL)
        if asset is None:
            return FavoriteResult(asset_uuid=uuid, outcome="not_found")

        current = bool(asset.is_favorite)
        if current == bool(favorite):
            return FavoriteResult(
                asset_uuid=uuid,
                outcome="noop",
                previous_value=current,
            )

        self._asset_repo.set_favorite(uuid, bool(favorite))
        self._emit((uuid,), "favorite")
        return FavoriteResult(
            asset_uuid=uuid,
            outcome="updated",
            previous_value=current,
        )

    def set_hidden(
            self, asset_uuids: Iterable[UUIDLike], hidden: bool = True,
    ) -> HiddenResult:
        """批量设置 / 取消「用户主动隐藏」。

        隐藏与软删的分工（这两个动作都让资产"看不见"，但语义不同）：

        * **软删**（``trash``）：进回收站，有保留期，最终会被物理清掉；
        * **隐藏**（本方法）：**不删、不进回收站**，只是从默认读路径里消失，
          随时 ``unhide`` 回来，数据与文件一行没动。

        口径：只返回**真的变了**的 uuid（幂等 —— 重复隐藏同一张不算变更），
        与 ``trash`` / ``restore`` 的返回契约一致，撤销栈可以直接用。

        前置条件：无 —— 资产可以处于任何状态（软删 / 离线）而被隐藏；
        不存在的 uuid 归进 ``missing``。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return HiddenResult()

        changed = {to_uuid(u) for u in
                   self._asset_repo.set_hidden_by_uuids(uuids, bool(hidden))}
        missing = tuple(u for u in uuids if u not in changed
                        and self._view_repo.get_asset(
                            u, visibility=ALLOW_ALL) is None)
        self._emit(changed, "hidden" if hidden else "unhidden")
        return HiddenResult(
            hidden=bool(hidden),
            changed=tuple(sorted(changed, key=str)),
            unchanged=tuple(
                u for u in uuids if u not in changed and u not in missing),
            missing=missing,
        )

    def trash(self, asset_uuids: Iterable[UUIDLike]) -> TrashResult:
        """批量软删资产到回收站。

        三列**互斥**：

        * ``changed`` —— 真正被软删的 uuid（**撤销记录只能取这一列**）；
        * ``already_deleted`` —— 此前已在回收站的 uuid；
        * ``missing`` —— 不存在的 uuid。

        不因个别资产不可见而整批失败：trash 是"能删的就删"的语义。
        软删**不**清缩略图（回收站预览要用），文件与 DB 列的清理在
        ``TrashService`` 的保留期到期清理 / 清空回收站里发生。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return TrashResult()

        classified = self.classify_assets(uuids)
        changed: set[UUID] = set()
        if classified.visible:
            changed = uuid_set(
                self._asset_repo.soft_delete_by_uuids(classified.visible)
            )

        self._emit(changed, "trash")
        return TrashResult(
            changed=tuple(u for u in classified.visible if u in changed),
            already_deleted=classified.deleted,
            missing=classified.missing,
        )

    def restore(self, asset_uuids: Iterable[UUIDLike]) -> RestoreResult:
        """从回收站恢复一批资产。

        冲突（唯一索引 ``idx_assets_source_file_path_active``）走结果而不抛
        异常；**逐条处理，不整批回滚** —— 一条冲突不影响其它条恢复成功。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return RestoreResult()

        outcome = self._trash_service.restore_by_uuids(uuids)
        conflicts = tuple(
            RestoreConflict(
                asset_uuid=to_uuid(restore_conflict_uuid(c)),
                reason=to_restore_conflict_reason(getattr(c, "reason", None)),
                detail=getattr(c, "detail", None),
            )
            for c in (getattr(outcome, "conflicts", None) or ())
        )
        restored = dedupe_uuids(getattr(outcome, "restored", None) or ())
        self._emit(restored, "restore")
        return RestoreResult(
            restored=restored,
            not_found=dedupe_uuids(getattr(outcome, "not_found", None) or ()),
            conflicts=conflicts,
        )

    def add_to_album(
            self,
            album_uuid: UUIDLike,
            asset_uuids: Iterable[UUIDLike],
    ) -> MembershipResult:
        """把一批资产加入目标相册（只加不删）。

        返回 ``added`` / ``existing`` / ``skipped``；``skipped`` 覆盖
        ``ASSET_MISSING`` / ``ASSET_NOT_VISIBLE`` / ``TARGET_ALBUM_NOT_VISIBLE``。

        Raises:
            AlbumNotFound: 目标相册不存在。
            NotAMutableAlbum: 目标相册是系统 / 回收站相册。

        目标相册**不可见**（已软删）时不抛，全部
        ``skipped(TARGET_ALBUM_NOT_VISIBLE)``。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return MembershipResult()

        album = to_uuid(album_uuid)
        self.ensure_mutable_album(album)
        classified = self.classify_assets(uuids)

        if not self._album_is_visible(album):
            return MembershipResult(
                skipped=self._skip_all(
                    classified, SkipReason.TARGET_ALBUM_NOT_VISIBLE),
            )

        existing: set[UUID] = set()
        if classified.visible:
            existing = {
                uuid for uuid, is_member in self._asset_repo.memberships(
                    album, classified.visible,
                ).items() if is_member
            }

        to_add = [u for u in classified.visible if u not in existing]
        added: set[UUID] = set()
        if to_add:
            # 批量版：仓储返回"真正新增"的 uuid 集合（``rowcount`` 反推不出是
            # 哪一个）。单条 ``add_to_album`` 只服务"一条资产"的调用点。
            added = uuid_set(self._asset_repo.add_many_to_album(album, to_add))

        self._emit(
            (u for u in to_add if u in added), "album_add")
        return MembershipResult(
            added=tuple(u for u in to_add if u in added),
            existing=tuple(u for u in classified.visible if u in existing),
            skipped=self._asset_skips(classified),
        )

    def remove_from_album(
            self,
            album_uuid: UUIDLike,
            asset_uuids: Iterable[UUIDLike],
    ) -> MembershipResult:
        """把一批资产从目标相册移除（只删不加）。

        返回 ``removed`` / ``not_present`` / ``skipped``。

        **不要求资产当前可见** —— 允许把已软删资产从相册里清掉（回收站里的
        资产不该继续占着相册），所以存在性用 ``classify_assets`` 的
        ``visible + deleted`` 两桶之和，只有"根本不存在"才 skipped。

        Raises:
            AlbumNotFound / NotAMutableAlbum: 同 :meth:`add_to_album`。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return MembershipResult()

        album = to_uuid(album_uuid)
        self.ensure_mutable_album(album)

        classified = self.classify_assets(uuids)
        if not self._album_is_visible(album):
            return MembershipResult(
                skipped=self._skip_all(
                    classified, SkipReason.TARGET_ALBUM_NOT_VISIBLE),
            )

        present = set(classified.visible) | set(classified.deleted)
        candidates = [u for u in uuids if u in present]
        missing = [u for u in uuids if u not in present]

        in_album: set[UUID] = set()
        if candidates:
            in_album = {
                uuid for uuid, is_member in self._asset_repo.memberships(
                    album, candidates,
                ).items() if is_member
            }

        to_remove = [u for u in candidates if u in in_album]
        not_present = [u for u in candidates if u not in in_album]

        removed: set[UUID] = set()
        if to_remove:
            removed = uuid_set(
                self._asset_repo.remove_many_from_album(album, to_remove)
            )

        self._emit(
            (u for u in to_remove if u in removed), "album_remove")
        return MembershipResult(
            removed=tuple(u for u in to_remove if u in removed),
            not_present=tuple(not_present),
            skipped=tuple(
                SkippedAsset(u, SkipReason.ASSET_MISSING) for u in missing
            ),
        )

    def move_between_albums(
            self,
            src_album_uuid: UUIDLike,
            dst_album_uuid: UUIDLike,
            asset_uuids: Iterable[UUIDLike],
    ) -> MoveResult:
        """把一批资产从源相册移动到目标相册（**真原子**）。

        服务层**不**循环调 add/remove，只调一次
        ``AssetRepository.move_between_albums`` —— 单事务，失败整体回滚。

        语义细节（与 repo 的 ``MoveOutcome`` 对齐）：

        * ``src == dst`` 的早退在**仓储内部**（不写任何行）；可见资产若不是
          该相册成员，归 ``skipped(ASSET_NOT_IN_SOURCE)``；
        * ``already_in_target`` 是 ``moved`` 的**子集**（既在源又在目标的资产
          只从源侧摘掉，不重复插入）。

        Raises:
            AlbumNotFound / NotAMutableAlbum: 源或目标相册的守卫失败。
            BatchAtomicityError: 仓储事务失败，**整批已回滚**（``cause`` 保留
                原始异常）。
        """
        uuids = dedupe_uuids(asset_uuids)
        if not uuids:
            return MoveResult()

        src = to_uuid(src_album_uuid)
        dst = to_uuid(dst_album_uuid)

        # 守卫：往系统相册 / 回收站"移动"即使 src == dst 也是非法请求。
        self.ensure_mutable_album(src)
        self.ensure_mutable_album(dst)

        try:
            outcome = self._asset_repo.move_between_albums(src, dst, uuids)
        except Exception as exc:  # 事务已由仓储回滚，无部分生效
            raise BatchAtomicityError(
                "move_between_albums failed atomically: "
                f"src={src} dst={dst} count={len(uuids)}",
                cause=exc,
            ) from exc

        skipped = tuple(
            SkippedAsset(
                to_uuid(item.asset_uuid),
                _MOVE_SKIP_REASON_MAP.get(
                    str(getattr(item, "reason", "")), SkipReason.UNKNOWN,
                ),
            )
            for item in (getattr(outcome, "skipped", None) or ())
        )
        moved = dedupe_uuids(getattr(outcome, "moved", None) or ())
        self._emit(moved, "album_move")
        return MoveResult(
            moved=moved,
            already_in_target=dedupe_uuids(
                getattr(outcome, "already_in_target", None) or (),
            ),
            skipped=skipped,
        )

    def copy_into_album(
            self,
            album_uuid: UUIDLike,
            asset_uuids: Iterable[UUIDLike],
    ) -> MembershipResult:
        """把一批资产复制到目标相册。

        与 :meth:`add_to_album` **语义等价** —— "复制"在数据层就是"给目标相册
        加成员"（一个资产可以同时在多个相册里），因此直接委托，不复制实现。
        """
        return self.add_to_album(album_uuid, asset_uuids)

    # ------------------------------------------------------------------ #
    # 回收站
    # ------------------------------------------------------------------ #
    def empty_trash(self) -> PurgeReport:
        """清空回收站（物理删除），委托 ``TrashService``。

        物理清除报告已经是**七字段 uuid 面**，本层只做透传与字段兜底
        （``getattr``：缺什么就填保守默认值，绝不把缺失当"成功"）。

        批级异常**不向上抛**（体现在 ``completed=False`` + ``error``，且
        ``purged`` 保留已完成部分）；``TrashService`` 的致命异常（连接已
        关闭等 ``sqlite3.ProgrammingError``）按设计穿透。
        """
        report = self._trash_service.empty_trash()
        purged = dedupe_uuids(getattr(report, "purged", None) or ())
        self._emit(purged, "purge")
        return PurgeReport(
            purged=purged,
            thumb_failures=tuple(
                getattr(report, "thumb_failures", None) or (),
            ),
            requested=int(getattr(report, "requested", 0) or 0),
            skipped=dedupe_uuids(getattr(report, "skipped", None) or ()),
            completed=bool(getattr(report, "completed", True)),
            error=getattr(report, "error", None),
            count_after=int(getattr(report, "count_after", 0) or 0),
        )

    def count_deleted(self) -> int:
        """回收站当前资产数（**调用瞬间的快照**）。

        不承诺与随后 ``empty_trash`` 的实际清理数一致（并发新增 / 过期清理
        都会改变它）；上层只用于拼确认文案，不要用于对账。
        """
        return int(self._trash_service.count_deleted())

    # ------------------------------------------------------------------ #
    # 内部辅助
    # ------------------------------------------------------------------ #
    def _album_is_visible(self, album_uuid: UUID) -> bool:
        """普通相册是否可见（已软删 → False）。"""
        return bool(self._view_repo.album_is_visible(album_uuid))

    @staticmethod
    def _asset_skips(
            classified: ClassifiedAssets,
    ) -> tuple[SkippedAsset, ...]:
        """资产级 skipped：missing + 不可见。相册级原因由调用方追加。"""
        return tuple(
            SkippedAsset(u, SkipReason.ASSET_MISSING)
            for u in classified.missing
        ) + tuple(
            SkippedAsset(u, SkipReason.ASSET_NOT_VISIBLE)
            for u in classified.deleted
        )

    def _skip_all(
            self,
            classified: ClassifiedAssets,
            album_reason: SkipReason,
    ) -> tuple[SkippedAsset, ...]:
        """相册级不可用时，按"资产级原因优先 + 相册级原因"分类全部输入。"""
        return self._asset_skips(classified) + tuple(
            SkippedAsset(u, album_reason) for u in classified.visible
        )
