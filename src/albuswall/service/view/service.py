#
"""``ViewService`` —— 相簿 / 资产的**只读**组合门面。

接口契约
--------
* 全部入参 / 出参只走 **uuid**；``assets.id`` / ``albums.id`` 不暴露；
* 虚拟相册（All / Trash）与物理相册走同一批接口，分派对调用方透明；
* 写操作（收藏 / 软删 / 恢复 / 硬删 / 相簿成员增删）在
  :mod:`albuswall.service.asset.command`，本服务不提供。

组合规则（唯一分派点 :meth:`get_scope`）::

    is_virtual(album) := get_scope(album) is not None
    is_trash(album)   := get_scope(album) == SCOPE_DELETED

因此不再单独提供 ``is_virtual_album`` / ``should_include_deleted``。

为什么需要 ``assets_viewed`` 信号
---------------------------------
缩略图是**按需生成**的（见 ``service/thumbnail/service.py``）：没有任何地方会
在导入后批量回填。判断"哪些资产真的被看到了"的唯一位置就是本服务 ——
它就是 UI 取数据的那道门。因此本服务在**返回资产 DTO** 的三处广播
``assets_viewed``：

* :meth:`list_assets`     —— 一页列表；
* :meth:`get_asset`       —— 单张详情；
* :meth:`get_album_cover` —— 封面。

契约：``cb(sender: ViewService, *, asset_uuids: tuple[UUID, ...])``。装配层把它
接到 ``ThumbnailService.request_bulk``（有上限、去重、冷却，见那边的 docstring）。

为什么**不**在 :meth:`get_asset_uuids` / :meth:`get_asset_neighbours` 里发：它们
只给"上一张 / 下一张"提供 uuid，真正的加载会走 ``get_asset``；在那里再发一次
会让同一批资产被排两遍队（去重能兜住，但没必要）。

库视图（相册页底部那一栏）
==========================
虚拟相册不止 ``All`` / ``Trash`` 两个。界面上**不占相册网格**、单独列在
相册页底部的有三个（见 ``common/constants/albums.py`` 的
``LIBRARY_ALBUM_UUIDS``）：

============  ===========  ==================================================
uuid 尾号      scope        内容
============  ===========  ==================================================
``…02``       ``deleted``  回收站（``assets.is_deleted = 1``）
``…03``       ``offline``  未挂载：源此刻离线（拔盘 / 挂载失败 / 目录消失）
``…04``       ``hidden``   被隐藏：用户主动隐藏（``assets.is_hidden = 1``）
============  ===========  ==================================================

判定「哪些资产属于这个视图」不在这里分叉：每个虚拟相册自带一个
:class:`~albuswall.dto.visibility.AssetVisibility`（:attr:`_VirtualAlbumSpec.
visibility`），其中 ``offline`` / ``hidden`` 是**切片**
（``AssetVisibility.only``）—— "只看因这个原因隐藏的"。仓储照单执行即可，
它不需要知道"这是哪个视图"。

:meth:`scope_visibility` 是这份口径的对外出口：界面 / 命令层拿到相册 scope 后
问它要一个 ``AssetVisibility``，再传给缩略图 / 详情页，保证"网格里能看到的"
与"点开能拿到的"是同一批。

可见性参数（``visibility``）
----------------------------
"这张图该不该返回"由 :class:`~albuswall.dto.visibility.AssetVisibility`
一句话说清：软删 / 源删除 / 用户隐藏 / 拔盘，**放行哪些**。

* 默认 ``None`` = :data:`~albuswall.dto.visibility.VISIBLE`：四种原因全藏；
* ``AssetVisibility.TRASH`` = 回收站口径；
* ``AssetVisibility.ALLOW_ALL`` = 排障 / 后台任务。

本服务只补"运行时那一段"：判定不在服务层，它问
:class:`~albuswall.service.availability.service.AvailabilityService` 要
"当前离线源 id"，再 ``with_offline(...)`` 挂到调用方给的过滤器上（
``availability=None`` 时视为没有离线源，便于单测与旧装配）。

线程语义
--------
本服务是纯读：不写任何运行时状态，任何线程调用都安全，因此**不**接
``MainLoopService``。订阅方（缩略图服务）自己负责把任务丢给 TaskService。

读侧异常约定：``repo`` 的返回是``Optional`` / 空列表，本服务如实透传，
**不**把 ``None`` 变成异常 —— UI 对"相册不存在"和"相册是空的"有不同呈现。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple, Optional, Union
from uuid import UUID

from albuswall.common.constants.albums import (
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
)
from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.album import Album, Asset
from albuswall.dto.utils import UUIDLike
from albuswall.dto.visibility import (
    HIDDEN_VIEW,
    OFFLINE_VIEW,
    TRASH,
    VISIBLE,
    AssetVisibility,
)
from albuswall.log import Logger, getLogger
from albuswall.service.shared import emit_quietly
from albuswall.utils.signals import SignalDescriptor
from albuswall.utils.time import now_str

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.view import ViewRepository
    from albuswall.service.availability.service import AvailabilityService

__all__ = [
    "SCOPE_ACTIVE",
    "SCOPE_DELETED",
    "SCOPE_HIDDEN",
    "SCOPE_OFFLINE",
    "ViewService",
]

_logger: Logger = getLogger(__name__)

# 模块加载时间，用作虚拟相册的创建/修改时间（import 时定格一次）。
# 与落库时间同格式（utils.time），避免 UI 上出现两种时间形态。
_MODULE_STARTED_AT: str = now_str()

SCOPE_ACTIVE: str = "active"
SCOPE_DELETED: str = "deleted"
#: 库视图：源此刻离线（拔盘 / 挂载失败 / 目录消失）
SCOPE_OFFLINE: str = "offline"
#: 库视图：用户主动隐藏
SCOPE_HIDDEN: str = "hidden"


class _VirtualAlbumSpec(NamedTuple):
    """虚拟相册的静态描述（不对应 ``albums`` 表的任何一行）。

    ``visibility`` 是该视图的**基础口径**：``All`` 是默认可见性，``Trash``
    放行"删除"，库视图（``offline`` / ``hidden``）是**切片**。调用方给的
    ``visibility`` 与它 ``merge``：放行集合取并集，切片以本 spec 为准。
    """

    title: str
    description: str
    scope: str
    sentinel_id: int
    visibility: AssetVisibility = VISIBLE


class ViewService:
    """相簿 / 资产只读组合。"""

    # 类属性 → 必须用 SignalDescriptor（lazy、实例间共享）。
    # 契约：cb(sender: ViewService, *, asset_uuids: tuple[UUID, ...])
    assets_viewed = SignalDescriptor("assets_viewed")

    # 系统相册哨兵 uuid 的唯一真源在 common/constants/albums.py；
    # 判定函数见 ViewRepository.is_system_album / is_trash_album。
    _VIRTUAL: dict[str, _VirtualAlbumSpec] = {
        str(VIRTUAL_ALBUM_ALL_UUID): _VirtualAlbumSpec(
            title="All",
            description="All active albums",
            scope=SCOPE_ACTIVE,
            sentinel_id=-1,
            visibility=VISIBLE,
        ),
        str(VIRTUAL_ALBUM_TRASH_UUID): _VirtualAlbumSpec(
            title="Trash",
            description="Deleted albums",
            scope=SCOPE_DELETED,
            sentinel_id=-2,
            visibility=TRASH,
        ),
        str(VIRTUAL_ALBUM_OFFLINE_UUID): _VirtualAlbumSpec(
            title="Offline",
            description="Assets whose source is not mounted right now",
            scope=SCOPE_OFFLINE,
            sentinel_id=-3,
            visibility=OFFLINE_VIEW,
        ),
        str(VIRTUAL_ALBUM_HIDDEN_UUID): _VirtualAlbumSpec(
            title="Hidden",
            description="Assets you hid yourself",
            scope=SCOPE_HIDDEN,
            sentinel_id=-4,
            visibility=HIDDEN_VIEW,
        ),
    }

    def __init__(
            self,
            repo: "ViewRepository",
            *,
            availability: "AvailabilityService | None" = None,
    ) -> None:
        self._repo = repo
        #: 可用性门面。``None`` = 视为"所有源都在线"（单测 / 未装配场景）。
        self._availability = availability

    def describe(self, *, verbose: bool = False) -> str:
        base = f"ViewService(virtual={len(self._VIRTUAL)})"
        if verbose:
            base = base[:-1] + (
                f", repo={type(self._repo).__name__},"
                f" availability={type(self._availability).__name__})"
            )
        return base

    def scope_visibility(self, album_uuid: UUIDLike) -> AssetVisibility:
        """相册 scope → 该视图的**对外**口径（界面 / 命令层用这个）。

        * 物理相册 / ``All`` → 默认可见性；
        * ``Trash`` → ``AssetVisibility.TRASH``；
        * ``Offline`` / ``Hidden`` → 对应切片（``only``）。

        为什么要有这个出口：网格里的资产、缩略图路径、详情页大图必须是
        **同一批**。"未挂载"页里的图源离线，如果详情页还按默认口径去取，
        用户就会看到"格子里有、点开空白"。调用方拿到本方法的返回值一路传下去，
        口径就不会分叉。
        """
        spec = self._spec(album_uuid)
        if spec is None:
            return VISIBLE
        return self._visibility(spec.visibility)

    def _album_visibility(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility],
    ) -> AssetVisibility:
        """调用方口径 + 相册视图口径的合成（虚拟相册用 spec 的切片）。"""
        base = self._visibility(visibility)
        spec = self._spec(album_uuid)
        if spec is None:
            return base
        return spec.visibility.merge(base)

    def _visibility(
            self, visibility: Optional[AssetVisibility],
    ) -> AssetVisibility:
        """把调用方的口径补上"当前离线源"快照（唯一注入点）。

        为什么在这里补而不是让调用方自己塞：运行时事实只有本服务拿得到
        （``AvailabilityService``），而且必须与"要不要放行拔盘"成对出现 ——
        拆成两个参数就会出现"放行了但还按旧快照排除"的半截状态。
        没有可用性服务时按"没有离线源"处理（单测 / 旧装配）。
        """
        base = visibility or VISIBLE
        if self._availability is None:
            return base
        return base.with_offline(self._availability.offline_source_ids())

    # ==================================================================
    # 内部工具
    # ==================================================================
    def _spec(self, uuid: UUIDLike) -> Optional[_VirtualAlbumSpec]:
        return self._VIRTUAL.get(self._as_uuid_str(uuid))

    @staticmethod
    def _as_uuid_str(value: UUIDLike) -> str:
        """UUID / 字符串统一规范化为标准字符串；非法输入原样透传。"""
        if isinstance(value, UUID):
            return str(value)
        try:
            return str(UUID(str(value)))
        except (ValueError, AttributeError, TypeError):
            return str(value)

    def _announce_viewed(self, assets) -> None:
        """广播"这些资产被看到了"（按需缩略图的唯一触发点）。"""
        if not assets:
            return
        uuids = tuple(
            a.uuid for a in assets
            if isinstance(getattr(a, "uuid", None), UUID)
        )
        if not uuids:
            return
        emit_quietly(self.assets_viewed, self, asset_uuids=uuids)

    # ==================================================================
    # 相册
    # ==================================================================
    def get_scope(self, album_uuid: UUIDLike) -> Optional[str]:
        """返回相册的 scope；物理相册返回 ``None``。

        同时充当虚拟 / Trash 判定的唯一出口::

            is_virtual(album) := get_scope(album) is not None
            is_trash(album)   := get_scope(album) == SCOPE_DELETED
        """
        spec = self._spec(album_uuid)
        return spec.scope if spec else None

    @classmethod
    def list_virtual_album_uuids(cls) -> list[UUID]:
        """按定义顺序返回全部虚拟相册 uuid。"""
        return [UUID(u) for u in cls._VIRTUAL]

    def list_album_uuids(self) -> list[UUID]:
        """返回所有可见相册 uuid（虚拟在前，物理在后）。

        相册行本身不受源可用性影响：外置盘拔掉后相册仍在（可能没有封面），
        这是刻意的 —— 相册是用户组织行为，不是磁盘事实。
        """
        virtual = self.list_virtual_album_uuids()
        return virtual + self._repo.list_album_uuids()

    def get_album(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Album]:
        """取相册 DTO；虚拟相册即时构造，物理相册走 repo。

        ``visibility`` 只影响**封面**：封面不可见会让 ``cover`` 变 ``None``
        （相册行本身还在 —— 相册是用户组织行为，不是磁盘事实）。
        """
        view = self._album_visibility(album_uuid, visibility)
        spec = self._spec(album_uuid)
        if spec is None:
            return self._repo.get_album(
                self._as_uuid_str(album_uuid), visibility=view,
            )
        cover = self._repo.get_cover_asset_by_scope(
            spec.scope, visibility=view,
        )
        return Album(
            uuid=UUID(self._as_uuid_str(album_uuid)),
            title=spec.title,
            description=spec.description,
            cover=cover.uuid if cover else None,
            type=0,
            created_at=_MODULE_STARTED_AT,
            modified_at=_MODULE_STARTED_AT,
        )

    def list_asset_album_uuids(self, asset_uuid: UUIDLike) -> list[UUID]:
        """某资产所属的**物理**相册 uuid（反向查询，按相册排序）。

        这是 ``get_asset_uuids`` 的反方向：那里问"这个相册里有哪些图"，
        这里问"这张图在哪些相册里"。成员关系是多对多（见
        ``resources/sql/media_library_schema.sql`` 的 ``album_assets``），
        所以返回可能是 0 个、1 个或多个。

        虚拟相册不参与：它们没有成员表，``album_assets`` 里也不会有它们
        的行，因此这里天然只返回可写的物理相册 —— 详情页拿到的列表可以
        直接当"这张图归属"显示、也可以直接当回显勾选集。

        语义：只排除已软删的相册；资产自身是否可见（回收站 / 隐藏 / 离线）
        不影响结果（组织事实 ≠ 可见性）。
        """
        return self._repo.list_album_uuids_for_asset(
            self._as_uuid_str(asset_uuid))

    def get_album_cover(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """取相册封面资产 DTO（虚拟相册取 scope 首项）。"""
        view = self._album_visibility(album_uuid, visibility)
        spec = self._spec(album_uuid)
        if spec is None:
            cover = self._repo.get_album_cover(
                self._as_uuid_str(album_uuid), visibility=view)
        else:
            cover = self._repo.get_cover_asset_by_scope(
                spec.scope, visibility=view)
        self._announce_viewed([cover] if cover else [])
        return cover

    # ==================================================================
    # 资产（DTO / 列表 / uuid 列表）
    # ==================================================================
    def get_asset(
            self,
            asset_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """按 uuid 取 Asset。

        Args:
            asset_uuid: ``assets.uuid``。
            visibility: 可见性口径。回收站 ``AssetVisibility.TRASH``，
                诊断 ``AssetVisibility.ALLOW_ALL``。
        """
        asset = self._repo.get_asset(
            self._as_uuid_str(asset_uuid),
            visibility=self._visibility(visibility),
        )
        self._announce_viewed([asset] if asset else [])
        return asset

    def list_assets(
            self,
            album_uuid: UUIDLike,
            *,
            offset: int = 0,
            limit: int = 100,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[Asset]:
        """列出相册内资产 DTO。

        * 物理相册：分页，走 repo；
        * 虚拟相册：忽略 offset/limit，全量返回（分页由上层自行处理）；
        * ``visibility`` 决定"看不见的那几类"要不要一起给。
        """
        view = self._album_visibility(album_uuid, visibility)
        spec = self._spec(album_uuid)
        if spec is not None:
            assets = self._repo.list_assets_by_scope(
                spec.scope, visibility=view) or []
        else:
            assets = self._repo.list_assets(
                self._as_uuid_str(album_uuid),
                offset=offset, limit=limit,
                visibility=view,
            ) or []
        self._announce_viewed(assets)
        return assets

    def get_asset_uuids(
            self,
            album: Union[Album, UUIDLike],
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> list[UUID]:
        """按相册列出可见 asset uuid。

        排序契约由 ``repositories/utils/asset_order.py`` 单点决定，本方法与
        ``list_assets`` / ``get_asset_neighbours`` 完全同源；**可见性口径也
        必须同源**，否则"网格里少了几格、上下一张却还能翻到它们"。
        """
        uuid = album.uuid if isinstance(album, Album) else album
        view = self._album_visibility(uuid, visibility)
        spec = self._spec(uuid)
        if spec is None:
            return self._repo.list_asset_uuids_by_album(
                self._as_uuid_str(uuid), visibility=view,
            )
        return self._repo.list_asset_uuids_by_scope(
            spec.scope, visibility=view)

    # ==================================================================
    # 磁盘完整路径
    # ==================================================================
    def get_asset_full_path(
            self,
            asset_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[str]:
        """按资产 uuid 取磁盘完整路径。

        路径与 DTO 走同一个可见性口径（同一个生成器），不会出现"DTO 能取到、
        路径却是 None"的分叉。离线源默认不给路径 —— 它指向一个读不出内容的
        挂载点，交给界面只会变成"打开失败"。

        Args:
            asset_uuid: 资产 uuid。
            visibility: 可见性口径（回收站 / 诊断 / 默认）。
        """
        return self._repo.get_asset_path(
            self._as_uuid_str(asset_uuid),
            visibility=self._visibility(visibility),
        )

    def get_cover_asset(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """取相册**封面资产**（不是它的路径）。

        优先级与 :meth:`get_cover_full_path` 完全一致：

        1. ``albums.cover_asset_id`` 指向的显式封面；
        2. 物理相册内排序意义上的最新资产（见 :meth:`_fallback_cover`）；
        3. ``None``。

        单独暴露它的理由：封面**该解哪个文件**要看资产类型 —— 视频不能按图解码
        （``QImageReader`` 读不了容器格式），得换成它那张缩略图。调用方只有拿到
        资产 uuid 才问得到缩略图路径，光有原图路径是问不到的。
        """
        cover = self.get_album_cover(album_uuid, visibility=visibility)
        if cover is None:
            cover = self._fallback_cover(album_uuid, visibility=visibility)
        return cover

    def get_cover_full_path(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[str]:
        """按相册 uuid 取封面磁盘完整路径（原图）。

        优先级：

        1. ``albums.cover_asset_id`` 指向的显式封面；
        2. 相册内排序意义上的最新资产（物理相册，见 :meth:`_fallback_cover`）；
        3. ``None``。

        第 2 条是「移入资产后封面不刷新」的修复点：新建 / 空相册的
        ``cover_asset_id`` 是 NULL，成员关系一变就必须按当前成员重新取首项，
        否则封面会一直停在空白上。
        """
        cover = self.get_cover_asset(album_uuid, visibility=visibility)
        if cover is None:
            return None

        # 虚拟相册（回收站 / 未挂载 / 被隐藏）的封面**天生**落在那一类的
        # 隐藏原因里（回收站的封面是软删资产、未挂载的封面在离线源下），
        # 取路径时若还按默认口径二次过滤，就会得到"这一行有封面、路径却是
        # None"的空白格。所以虚拟相册一律用**该视图自己的口径**；物理相册
        # 用调用方的口径。
        path_visibility = visibility
        if self._spec(album_uuid) is not None:
            path_visibility = self._album_visibility(album_uuid, visibility)

        return self.get_asset_full_path(
            cover.uuid, visibility=path_visibility,
        )

    def _fallback_cover(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> Optional[Asset]:
        """没有显式封面时的兜底：物理相册内排序意义上的**最新资产**。

        排序契约与列表 / 邻居同源（``repositories/utils/asset_order.py``：
        ``taken_at DESC, id DESC``），所以「刚移入的那张」会排在首位。
        虚拟相册（All / Trash）不走这里 —— 它们的封面由 scope 自己给出。
        """
        if self._spec(album_uuid) is not None:
            return None
        try:
            assets = self._repo.list_assets(
                self._as_uuid_str(album_uuid), offset=0, limit=1,
                visibility=self._album_visibility(album_uuid, visibility),
            )
        except Exception:  # noqa: BLE001 - 取不到封面不该打断读路径
            _logger.exception(
                "cover fallback failed for album=%s", album_uuid)
            return None
        cover = assets[0] if assets else None
        self._announce_viewed([cover] if cover else [])
        return cover

    # ==================================================================
    # 上/下一张定位
    # ==================================================================
    def get_asset_neighbours(
            self,
            album_uuid: UUIDLike,
            current_asset_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """定位资产在相册中的上/下一张。

        分派规则与 ``get_asset_uuids`` / ``list_assets`` 完全一致；排序契约由
        ``repositories/utils/asset_order.py`` 单点决定。

        Returns:
            ``(prev_uuid, next_uuid, index, total)``：``index`` 从 1 开始；
            当前资产不在相册中、相册为空或不存在时返回
            ``(None, None, 0, 0)``。
        """
        view = self._album_visibility(album_uuid, visibility)
        spec = self._spec(album_uuid)
        if spec is not None:
            return self._repo.get_neighbours_by_scope(
                spec.scope, self._as_uuid_str(current_asset_uuid),
                visibility=view,
            )
        return self._repo.get_neighbours_by_album(
            self._as_uuid_str(album_uuid),
            self._as_uuid_str(current_asset_uuid),
            visibility=view,
        )

    def __str__(self) -> str:
        return "\n".join((
            f"{type(self).__name__} (",
            "\t_VIRTUAL: [",
            *[f"\t\t{i}," for i in self._VIRTUAL],
            "\t]",
            ")",
        ))
