#
"""资产 × 标签绑定（``asset_tags`` 的唯一写入口）。

与 :mod:`albuswall.service.tag` 的分工
--------------------------------------
* ``TagService``      管标签自身的生命周期（create / rename / move / delete / 树）；
* ``AssetTagService`` 管「哪个资产挂了哪些标签」（增删 / 全量设置 / 查询）。

消歧义（为什么要这一层）
------------------------
``AssetRepository.add_tags_to_asset`` 返回的 0 行有两种可能：**已经绑过了**
还是**资产/标签本不可见**？仓储不区分（它只报"写了几行"）。本服务先查资产、
过滤标签，把 0 行翻译成结构化结果（``added`` / ``existing`` / ``skipped_uuids``），
让撤销栈与 UI 都能如实记账。

资产存在性走 ``ViewRepository.get_asset()``；**隐藏不挡写**（与
``AssetOpsService`` 同一纪律：写路径不该被可见性挡住，隐藏只是"别显示"）。
标签存在性走 ``TagRepository.exists``（默认过滤软删）。

信号
----
绑定真的变了才发 :attr:`tags_changed`（契约 ``cb(sender: AssetTagService, *,
asset_uuid: str, kind: str)``，``kind`` 取 ``added`` / ``removed``）：标签栏与
内容网格据此重读。没变（``added == 0`` / ``removed == 0``）不发 —— 幂等调用
不该制造刷新；``set`` 由内部的 ``add`` / ``remove`` 各自广播，不额外补一发。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Sequence

from albuswall.dto.tag.query import Tag
from albuswall.dto.utils import UUIDLike
from albuswall.dto.visibility import visibility_for
from albuswall.repositories.utils.types import UuidKeyed
from albuswall.service.errors import AssetNotFound, AssetOpsError
from albuswall.service.shared import Described, emit_quietly
from albuswall.utils.signals import SignalDescriptor

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.asset import AssetRepository
    from albuswall.repositories.tag import TagRepository
    from albuswall.repositories.view import ViewRepository

__all__ = [
    "AddTagsResult",
    "AssetTagError",
    "AssetTagService",
    "SetTagsResult",
]

#: 服务层异常基类的别名。``AssetNotFound`` 是 ``AssetOpsError`` 的子类，
#: 因此 ``except AssetTagError`` 能同时捕获两者（与 AssetOpsService 共用一份
#: 定义，见 ``service/errors.py``）。
AssetTagError = AssetOpsError

#: 打标签时判断"资产在不在"的口径：放行用户隐藏，其余（软删 / 源删）照旧算
#: 不存在。隐藏资产在搜索里能被列出来、详情页也能打开，打标签不该再被拦下。
_TAG_WRITE_VISIBILITY = visibility_for(hidden=True)


@dataclass(frozen=True, slots=True)
class AddTagsResult:
    """``add`` 的结果：写进去了几条、本来就有几条、被跳过哪些标签。"""

    added: int
    existing: int  # 已存在绑定（幂等跳过）
    skipped_uuids: tuple[UUIDLike, ...]  # 不存在或软删的标签


@dataclass(frozen=True, slots=True)
class SetTagsResult:
    """``set`` 的结果：新增 / 移除 / 本来就有 / 被跳过的标签。"""

    added: int
    removed: int
    existing: int
    skipped_uuids: tuple[UUIDLike, ...]


class AssetTagService(Described):
    """资产 × 标签的绑定编排（被动服务：只写 ``asset_tags``，不启动任何后台行为）。

    线程语义：本服务不做线程切换 —— 它只写 ``asset_tags``，而资产/标签的
    可见性判定是纯读；没有"属主线程状态"需要保护（对比 ``TrackingState``）。
    需要跨线程安全的调用方直接调用即可。
    """

    #: 资产↔标签绑定变更（``SignalDescriptor``：lazy 且实例间共享）。
    #: 契约：``cb(sender: AssetTagService, *, asset_uuid: str, kind: str)``
    tags_changed = SignalDescriptor("tags_changed")

    def __init__(
            self,
            asset_repo: "AssetRepository",
            tag_repo: "TagRepository",
            view_repo: "ViewRepository",
    ) -> None:
        self._asset = asset_repo
        self._tag = tag_repo
        self._view = view_repo

    def _emit(self, asset_uuid: object, kind: str, changed: int) -> None:
        """绑定真的变了才广播 :attr:`tags_changed`。"""
        if changed <= 0:
            return
        emit_quietly(self.tags_changed, self, asset_uuid=str(asset_uuid), kind=kind)

    def _describe_fields(self, *, verbose: bool):
        if verbose:
            yield f"asset={type(self._asset).__name__}"
            yield f"tag={type(self._tag).__name__}"
            yield f"view={type(self._view).__name__}"

    # ---------------------------------------------------------------- #
    # 写
    # ---------------------------------------------------------------- #
    def add(
            self,
            asset_uuid: UUIDLike,
            tag_uuids: Sequence[UUIDLike],
    ) -> AddTagsResult:
        """给资产打标签。

        前置：资产必须存在（隐藏不挡写）；不存在的标签被**静默跳过**并在结果里
        列出（一次请求里混进几个坏标签不该让整批失败）。

        返回：实际新增 / 已存在 / 被跳过的数量与 uuid。
        """
        if self._view.get_asset(
                asset_uuid, visibility=_TAG_WRITE_VISIBILITY) is None:
            raise AssetNotFound(str(asset_uuid))

        unique = list(dict.fromkeys(tag_uuids))
        valid: list[UUIDLike] = []
        skipped: list[UUIDLike] = []
        for u in unique:
            if self._tag.exists(u):
                valid.append(u)
            else:
                skipped.append(u)

        if not valid:
            return AddTagsResult(
                added=0, existing=0, skipped_uuids=tuple(skipped),
            )

        added = self._asset.add_tags_to_asset(asset_uuid, valid)
        self._emit(asset_uuid, "added", added)
        return AddTagsResult(
            added=added,
            existing=len(valid) - added,
            skipped_uuids=tuple(skipped),
        )

    def remove(
            self,
            asset_uuid: UUIDLike,
            tag_uuids: Sequence[UUIDLike],
    ) -> int:
        """移除绑定；软删标签的绑定保留（与 repo 语义一致）。"""
        removed = self._asset.remove_tags_from_asset(asset_uuid, tag_uuids)
        self._emit(asset_uuid, "removed", removed)
        return removed

    def set(
            self,
            asset_uuid: UUIDLike,
            tag_uuids: Sequence[UUIDLike],
    ) -> SetTagsResult:
        """全量设置：按当前绑定 diff 出新增和移除。

        非原子（add / remove 各自带事务），但整体**幂等**：中途失败后重试会
        收敛到目标状态。
        """
        if self._view.get_asset(
                asset_uuid, visibility=_TAG_WRITE_VISIBILITY) is None:
            raise AssetNotFound(str(asset_uuid))

        # repo 返回 UUID；UI 传来的可能是 str。统一成 canonical str 再 diff。
        current = {str(u) for u in self._tag.get_tag_uuids_of_asset(asset_uuid)}
        target = {str(u) for u in tag_uuids}
        to_add = [
            u for u in dict.fromkeys(tag_uuids) if str(u) not in current
        ]
        to_remove = [u for u in current if u not in target]

        add_result = (
            self.add(asset_uuid, to_add) if to_add
            else AddTagsResult(0, 0, ())
        )
        removed = self.remove(asset_uuid, to_remove) if to_remove else 0

        # 不额外发 ``set``：``add`` / ``remove`` 已经各自广播过真正变化的条数，
        # 再发一次只会让订阅方连刷三遍同一件事。
        return SetTagsResult(
            added=add_result.added,
            removed=removed,
            existing=add_result.existing,
            skipped_uuids=add_result.skipped_uuids,
        )

    # ---------------------------------------------------------------- #
    # 读（转发，方便 presenter 只注一个 service）
    # ---------------------------------------------------------------- #
    def list_of_asset(self, asset_uuid: UUIDLike) -> list[Tag]:
        """资产挂了哪些标签（不含软删标签）。"""
        return self._tag.get_tags_of_asset(asset_uuid)

    def count_for_tag(self, tag_uuid: UUIDLike) -> int:
        """某个标签下有多少资产。"""
        return self._tag.count_assets(tag_uuid)

    def count_for_tags(
            self, tag_uuids: Sequence[UUIDLike],
    ) -> UuidKeyed[int]:
        """批量版（一次查询，避免 N+1）。"""
        return self._tag.count_assets_bulk(tag_uuids)
