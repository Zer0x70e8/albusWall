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
``…04``       ``hidden``   被隐藏：用户主动隐藏（挂着总根下的 ``hidden`` 标签）
``…05``       ``duplicate`` 可能重复：挂着系统「重复」标签（去重服务打的）
============  ===========  ==================================================

判定「哪些资产属于这个视图」不在这里分叉：每个虚拟相册自带一个
:class:`~albuswall.dto.visibility.AssetVisibility`（:attr:`_VirtualAlbumSpec.
visibility`），其中 ``offline`` / ``hidden`` 是**切片**
（``AssetVisibility.only``）—— "只看因这个原因隐藏的"。仓储照单执行即可，
它不需要知道"这是哪个视图"。

``duplicate`` 是唯一一个成员**不由隐藏原因定义**的库视图：它的成员是
"挂着系统「重复」标签（``__system__/duplicate``）的资产"。那个标签 uuid 只能
现查库（标签按路径自建，uuid 每次建库都不同），所以它的口径是本服务**现算**
的：:meth:`ViewService._virtual_visibility` 把 uuid 填进
``AssetVisibility.member_tag_uuids``（成员切片）。标签还没建出来时填空元组 ——
视图存在但什么都没装（不是"什么都给看"）。

:meth:`scope_visibility` 是这份口径的对外出口：界面 / 命令层拿到相册 scope 后
问它要一个 ``AssetVisibility``，再传给缩略图 / 详情页，保证"网格里能看到的"
与"点开能拿到的"是同一批。

可见性参数（``visibility``）
----------------------------
"这张图该不该返回"由 :class:`~albuswall.dto.visibility.AssetVisibility`
一句话说清：软删 / 源删除 / 用户隐藏 / 拔盘，**放行哪些**。

* 默认 ``None`` = :data:`~albuswall.dto.visibility.VISIBLE`：四种原因全藏；
* ``AssetVisibility.TRASH`` = 回收站**调用方**口径（已删除的也给我看）；
* ``AssetVisibility.TRASH_VIEW`` = 回收站**集合**口径（只看已软删的切片）；
* ``AssetVisibility.ALLOW_ALL`` = 排障 / 后台任务。

本服务只补"运行时那一段"：判定不在服务层，它问
:class:`~albuswall.service.availability.service.AvailabilityService` 要
"当前离线源 id"，再 ``with_offline(...)`` 挂到调用方给的过滤器上（
``availability=None`` 时视为没有离线源，便于单测与旧装配）。

集合定义（``AssetSet``）
------------------------
「按 scope 取」与「按相册取」是**同一族**读路径：:meth:`_album_set` 把两种相册
归一到 :class:`~albuswall.dto.asset_set.AssetSet`（可见性 + 排序键），物理相册
的成员关系就是 ``AssetVisibility.member_album_uuids`` 那层切片。仓储只认
``AssetSet``，分派只在本服务里发生（``docs/ALBUM_QUERY.md``）。

线程语义
--------
本服务是纯读：不写任何运行时状态，任何线程调用都安全，因此**不**接
``MainLoopService``。订阅方（缩略图服务）自己负责把任务丢给 TaskService。

读侧异常约定：``repo`` 的返回是``Optional`` / 空列表，本服务如实透传，
**不**把 ``None`` 变成异常 —— UI 对"相册不存在"和"相册是空的"有不同呈现。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple, Optional, Sequence, Union
from uuid import UUID

from albuswall.common.constants.albums import (
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
)
from albuswall.common.constants.tags import (
    DUPLICATE_TAG_UUID,
    HIDDEN_TAG_UUID,
)
from albuswall.dto.album import Album, Asset
from albuswall.dto.asset_set import (
    GROUPS_EXPAND,
    TRASH_SET,
    AssetSet,
)
from albuswall.dto.query_ast import Node as Condition
from albuswall.dto.utils import UUIDLike
from albuswall.dto.visibility import (
    HIDDEN_VIEW,
    OFFLINE_VIEW,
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
    "SCOPE_DUPLICATE",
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
#: 库视图：可能是重复（成员 = 挂着系统「重复」标签的资产）
SCOPE_DUPLICATE: str = "duplicate"


class _VirtualAlbumSpec(NamedTuple):
    """虚拟相册的静态描述（不对应 ``albums`` 表的任何一行）。

    ``asset_set`` 是该视图的**集合定义**：可见性口径（``All`` 是默认可见性、
    ``Trash`` 是"只看已删"的切片、库视图 ``offline`` / ``hidden`` 也是切片）
    **加上**排序键（回收站按删除时间，其余按拍摄时间）。

    调用方给的 ``visibility`` 与它 ``merge``：放行集合取并集，切片以本 spec
    为准；排序键只有 spec 说得算（调用方管不着网格顺序）。

    ``title`` / ``description`` 是**兜底**：从 schema v2 起内置相册在 ``albums``
    里有自己的种子行（展示面在那儿，用户可以改名 / 调排序），只有那一行缺失时
    才回落到这里的默认值。**规则**始终在 spec 里、不进库。
    """

    title: str
    description: str
    scope: str
    asset_set: AssetSet = AssetSet()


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
            asset_set=AssetSet(visibility=VISIBLE, groups=GROUPS_EXPAND),
        ),
        str(VIRTUAL_ALBUM_TRASH_UUID): _VirtualAlbumSpec(
            title="Trash",
            description="Deleted albums",
            scope=SCOPE_DELETED,
            asset_set=TRASH_SET,
        ),
        str(VIRTUAL_ALBUM_OFFLINE_UUID): _VirtualAlbumSpec(
            title="Offline",
            description="Assets whose source is not mounted right now",
            scope=SCOPE_OFFLINE,
            asset_set=AssetSet(visibility=OFFLINE_VIEW, groups=GROUPS_EXPAND),
        ),
        str(VIRTUAL_ALBUM_HIDDEN_UUID): _VirtualAlbumSpec(
            title="Hidden",
            description="Assets you hid yourself",
            scope=SCOPE_HIDDEN,
            asset_set=AssetSet(visibility=HIDDEN_VIEW, groups=GROUPS_EXPAND),
        ),
        str(VIRTUAL_ALBUM_DUPLICATE_UUID): _VirtualAlbumSpec(
            title="Duplicates",
            description="Assets the dedupe service marked as possibly duplicated",
            scope=SCOPE_DUPLICATE,
            asset_set=AssetSet(visibility=VISIBLE, groups=GROUPS_EXPAND),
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
        # 注：库视图的成员标签从 v2 起是**哨兵 uuid**（``common/constants/tags.py``），
        # 不再按路径查库 —— 所以这里**不需要**标签仓储（旧装配少一个依赖也能起）。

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
        * ``Trash`` → ``AssetVisibility.TRASH_VIEW``（只看已删的切片）；
        * ``Offline`` / ``Hidden`` → 对应切片（``only``）。

        为什么要有这个出口：网格里的资产、缩略图路径、详情页大图必须是
        **同一批**。"未挂载"页里的图源离线，如果详情页还按默认口径去取，
        用户就会看到"格子里有、点开空白"。调用方拿到本方法的返回值一路传下去，
        口径就不会分叉。
        """
        spec = self._spec(album_uuid)
        if spec is None:
            return VISIBLE
        return self._visibility(self._virtual_visibility(spec))

    def _virtual_visibility(self, spec: "_VirtualAlbumSpec") -> AssetVisibility:
        """虚拟相册的**实际**口径（spec 的基础口径 + 现查的成员切片）。

        只有 ``duplicate`` 视图要补一层**成员切片**（"系统「重复」标签的
        绑定"）。标签的身份是哨兵 uuid，所以这一步**不查库**。

        其余视图直接返回 spec 的基础口径，一步多余的查询都不做。
        """
        base = spec.asset_set.visibility
        if spec.scope != SCOPE_DUPLICATE:
            return base
        return AssetVisibility(
            allow=base.allow,
            only=base.only,
            member_tag_uuids=self._duplicate_tag_uuids(),
        )

    def _duplicate_tag_uuids(self) -> tuple[str, ...]:
        """系统「重复」标签的成员切片 —— **哨兵 uuid**，不查库。

        从 schema v2 起，系统标签的身份是固定 uuid（``common/constants/tags.py``），
        不再按路径现查：用户改名 / 移动都不会让"哪些算重复"断掉，视图服务也
        不再需要标签仓储。

        标签行不存在（未迁移的库）时**没有绑定**，视图自然空着 ——
        它不会退化成"整个库都给看"。
        """
        return (str(DUPLICATE_TAG_UUID),)

    def _album_visibility(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility],
    ) -> AssetVisibility:
        """调用方口径 + 相册视图口径的合成（虚拟相册用 spec 的切片）。

        只给**封面 / 单点读**用（:meth:`get_album`、:meth:`get_cover_full_path`）：
        它们不需要"只看这个相册的成员"那层约束。集合读走 :meth:`_album_set`。
        """
        base = self._visibility(visibility)
        spec = self._spec(album_uuid)
        if spec is None:
            return base
        return self._virtual_visibility(spec).merge(base)

    def album_set(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
    ) -> AssetSet:
        """相册 → **集合定义**（对外的公开版）。

        搜索 / 查询视图要"把这个相册的口径"当基线（``in:<uuid>`` 那一条），
        所以这一步必须能被服务层外的人调用 —— 它是"相册是什么集合"的唯一答案。
        """
        return self._album_set(album_uuid, visibility)

    def query_assets(
            self,
            condition: Optional["Condition"] = None,
            *,
            asset_set: Optional[AssetSet] = None,
            offset: int = 0,
            limit: int = 100,
            after: Optional[Sequence] = None,
    ) -> tuple[list[Asset], int, Optional[tuple]]:
        """按查询条件取一页资产 + 总数 + 末行排序键值（cursor 分页用）。

        集合口径**完全由调用方给的 :class:`AssetSet` 决定**（可见性 + 排序链）；
        查询条件叠在它上面。搜索那一层（``QueryService``）负责把「表达式」翻成
        「AssetSet + 条件树」，这里不再猜相册 / 排序键 —— 一份集合定义只有一处
        组装（``docs/SEARCH_SYNTAX.md``）。

        Returns:
            ``(items, total, keys)``；``keys`` 是这一页**最后一行**的排序键值
            （含 tie-break），没有下一页 / 随机排序时为 ``None``。
        """
        view = asset_set if asset_set is not None else AssetSet()
        items, keys = self._repo.list_query(
            view, condition, offset=offset, limit=limit,
            after=after, with_keys=True)
        total = self._repo.count_query(view, condition)
        self._announce_viewed(items)
        return items, total, keys

    def query_neighbours(
            self,
            condition: Optional["Condition"],
            current_asset_uuid: UUIDLike,
            *,
            asset_set: Optional[AssetSet] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """查询集合内的上/下一张 + 位置（与 :meth:`query_assets` 同一口径）。

        搜索栏把网格换成"带条件的集合"之后，详情页翻页必须落在这个集里 ——
        否则第 3 张点开会显示"第 8 张 / 共 200"，或者翻到被条件筛掉的那张上。
        排序口径读 ``asset_set`` 的排序链（与 :meth:`query_assets` 同一份）。
        """
        view = asset_set if asset_set is not None else AssetSet()
        return self._repo.get_neighbours(
            view, self._as_uuid_str(current_asset_uuid), condition)

    def _album_set(
            self,
            album_uuid: UUIDLike,
            visibility: Optional[AssetVisibility],
            groups: Optional[str] = None,
    ) -> AssetSet:
        """相册 → **集合定义**（虚拟 / 物理的唯一分派点）。

        * 虚拟相册：spec 的可见性（+ duplicate 的成员切片），排序键取 spec 的；
        * 物理相册：调用方口径 **+ 成员切片**（``member_album_uuids``），
          排序键是默认的 ``taken_at``（与「全部」同源，翻页不会跳）——
          **不展开组**：组与相册正交，块是"流里的摆放方式"，不是成员关系；
        * 组展开开关取相册自己的口径（scope 型虚拟相册 = expand，回收站 /
          物理相册 = flat），``groups`` 可以按调用方覆盖。

        两族的差别在这里被**归一成一个值** —— 仓储下游只认 ``AssetSet``，
        不再分 ``*_by_scope`` / ``*_by_album``（``docs/ALBUM_QUERY.md`` §2.2）。

        Args:
            groups: 覆盖组展开开关（``None`` = 用相册自己的口径）。CLI 那种
                "只列清单、不做块渲染"的调用方传 ``"flat"`` —— 同一个相册在
                界面里是展开流、在命令行里是平铺清单。
        """
        base = self._visibility(visibility)
        spec = self._spec(album_uuid)
        if spec is None:
            return AssetSet(
                visibility=base.with_member_albums({self._as_uuid_str(album_uuid)}),
            ).with_groups(groups)
        merged = self._virtual_visibility(spec).merge(base)
        return spec.asset_set.with_visibility(merged).with_groups(groups)

    def resolve_visibility(
            self, visibility: Optional[AssetVisibility] = None,
    ) -> AssetVisibility:
        """调用方口径 + 当前离线源快照（``_visibility`` 的公开入口）。

        给"没有相册、只给了可见性"的调用方用（查询表达式的单张读 / 全局查询）。
        相册读走 ``_album_set``，它自己会补同一份运行时快照。
        """
        return self._visibility(visibility)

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

    def list_albums(self) -> list[Album]:
        """所有未被软删除的相簿 DTO（``album:`` 按名字匹配用）。"""
        return self._repo.list_albums()

    def list_album_uuids(self) -> list[UUID]:
        """返回所有可见相册 uuid（内置在前，用户相册在后）。

        从 schema v2 起内置虚拟相册**也是 ``albums`` 的行**（焊死的种子行，
        ``album_type`` = 2..6、``sort_order`` 取负值），所以这里不再拼"常量 +
        表行"两段 —— 只有 ``albums`` 一个来源，顺序就是 ``sort_order, id``。

        相册行本身不受源可用性影响：外置盘拔掉后相册仍在（可能没有封面），
        这是刻意的 —— 相册是用户组织行为，不是磁盘事实。
        """
        return self._repo.list_album_uuids()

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
        # 内置虚拟相册：**展示面读库里的种子行**（用户能改名 / 调排序），
        # 规则仍然来自 spec —— 封面取该集合的排序首项（与网格第一张同源）。
        row = self._repo.get_album(self._as_uuid_str(album_uuid))
        cover = self._repo.get_cover_asset(
            self._album_set(album_uuid, visibility))
        return Album(
            uuid=UUID(self._as_uuid_str(album_uuid)),
            title=row.title if row is not None else spec.title,
            description=row.description if row is not None else spec.description,
            cover=cover.uuid if cover else None,
            type=row.type if row is not None else 0,
            created_at=row.created_at if row is not None else _MODULE_STARTED_AT,
            modified_at=(
                row.modified_at if row is not None else _MODULE_STARTED_AT),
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
        """取相册封面资产 DTO（虚拟相册取 scope 首项）。

        物理相册只认 ``albums.cover_asset_id``（显式封面）；没设封面时返回
        ``None``，由 :meth:`get_cover_asset` 落到 :meth:`_fallback_cover`。
        """
        view = self._album_visibility(album_uuid, visibility)
        if self._spec(album_uuid) is None:
            cover = self._repo.get_album_cover(
                self._as_uuid_str(album_uuid), visibility=view)
        else:
            # 虚拟相册的封面 = 集合排序首项（与网格第一张同源）。
            cover = self._repo.get_cover_asset(
                self._album_set(album_uuid, visibility))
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
            groups: Optional[str] = None,
    ) -> list[Asset]:
        """列出相册内资产 DTO。

        虚拟相册与物理相册走**同一条**路径（:meth:`_album_set` 把两族归一到
        一个 ``AssetSet``）：分页由 SQL 的 ``LIMIT/OFFSET`` 做，两边同口径；
        ``visibility`` 决定"看不见的那几类"要不要一起给。

        为什么必须分页：全量返回过两万行的库（每行带 ``exif_json``），
        序列成 JSON 超过 ipc 的 4 MiB 帧上限，CLI / IPC 那条链路直接断掉
        （根因记录在 ``infrastructure/ipc/_service.py::_send_result``）。
        要"全部"就显式给一个大 ``limit``，别让默认值默默变成全量。

        Args:
            groups: 覆盖组展开开关（``None`` = 用相册自己的口径）。
        """
        assets = self._repo.list_assets(
            self._album_set(album_uuid, visibility, groups),
            offset=offset, limit=limit,
        ) or []
        self._announce_viewed(assets)
        return assets

    def count_assets(
            self,
            album_uuid: UUIDLike,
            *,
            visibility: Optional[AssetVisibility] = None,
            groups: Optional[str] = None,
    ) -> int:
        """相册的**展示行数**（网格有多少格 / 分页的总数）。

        flat 时它就是可见资产数；组展开时它是**展开行数** —— 一张资产属于两个
        组就会多出一行（设计 §2.8：跨组重复是预期行为）。所以这里不能拿
        ``len(get_asset_uuids(...))`` 之外的另一套口径去算总数：两个数必须是同一
        把尺子，否则分页的"共 N 张"与实际上能翻到的格数对不上。
        """
        return self._repo.count_items(
            self._album_set(album_uuid, visibility, groups),
        )

    def get_asset_uuids(
            self,
            album: Union[Album, UUIDLike],
            *,
            visibility: Optional[AssetVisibility] = None,
            groups: Optional[str] = None,
    ) -> list[UUID]:
        """按相册列出可见 asset uuid。

        排序契约由 ``repositories/utils/asset_order.py`` 单点决定，本方法与
        ``list_assets`` / ``list_items`` / ``count_assets`` /
        ``get_asset_neighbours`` 完全同源；**可见性口径也必须同源**，否则
        "网格里少了几格、上下一张却还能翻到它们"。加新读方法时请挂到同一条
        来源上（``ViewRepository._read_source``），不要另起一份排序 / 过滤。

        组展开时**同一个 uuid 可能出现两次**（一张资产属于两个组）—— 调用方按行
        定位时不要假设 uuid 唯一，用 :meth:`list_items` 的 ``row_key``。

        Args:
            groups: 覆盖组展开开关（``None`` = 用相册自己的口径）。
        """
        uuid = album.uuid if isinstance(album, Album) else album
        return self._repo.list_asset_uuids(
            self._album_set(uuid, visibility, groups))

    def list_items(
            self,
            album: Union[Album, UUIDLike],
            *,
            visibility: Optional[AssetVisibility] = None,
            groups: Optional[str] = None,
    ) -> list:
        """按相册列出**每一行**的身份 + 块元数据（:class:`ItemRow` 列表）。

        顺序 / 数量与 :meth:`get_asset_uuids` **完全同源**（同一条 item 源、同一个
        ORDER BY）—— UI 拿它当行的定位键：跨组重复时 uuid 不唯一，``row_key`` 才
        是（见 :mod:`albuswall.dto.item`）。

        Args:
            groups: 覆盖组展开开关（``None`` = 用相册自己的口径）。
        """
        uuid = album.uuid if isinstance(album, Album) else album
        return self._repo.list_item_rows(
            self._album_set(uuid, visibility, groups))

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
        2. 物理相册里**最新加入**的可见资产（见 :meth:`_fallback_cover`）；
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
        2. 相册里**最新加入**的可见资产（物理相册，见 :meth:`_fallback_cover`）；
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
        """没有显式封面时的兜底：物理相册里**最新加入**的可见资产。

        排序是 ``album_assets.added_at DESC, asset_id DESC``（见
        ``ViewRepository.get_newest_member_asset``）——「刚移入的那张」排首位，
        与相簿 DTO 的 ``cover`` 字段（``ViewRepository._cover_uuid_expr`` 的
        COALESCE）同源，所以 Web 的页头封面和桌面的相簿卡片给出同一张图。

        虚拟相册（All / Trash）不走这里 —— 它们的封面由 scope 自己给出。
        """
        if self._spec(album_uuid) is not None:
            return None
        try:
            cover = self._repo.get_newest_member_asset(
                self._as_uuid_str(album_uuid),
                visibility=self._album_visibility(album_uuid, visibility),
            )
        except Exception:  # noqa: BLE001 - 取不到封面不该打断读路径
            _logger.exception(
                "cover fallback failed for album=%s", album_uuid)
            return None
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
            groups: Optional[str] = None,
            group_uuid: Optional[str] = None,
            block_pos: Optional[int] = None,
    ) -> tuple[Optional[UUID], Optional[UUID], int, int]:
        """定位资产在相册中的上/下一张。

        分派规则与 ``get_asset_uuids`` / ``list_assets`` 完全一致；排序契约由
        ``repositories/utils/asset_order.py`` 单点决定。

        Args:
            group_uuid: 当前行所属组的 uuid —— 展开流里同 uuid 可能是两行，
                靠它 + ``block_pos`` 消歧（普通传 ``None``）。
            block_pos: 块内行号（1 起）。

        Returns:
            ``(prev_uuid, next_uuid, index, total)``：``index`` 从 1 开始；
            当前资产不在相册中、相册为空或不存在时返回
            ``(None, None, 0, 0)``。``index`` / ``total`` 与网格同一个量纲
            （展开流下都是行数）。
        """
        return self._repo.get_neighbours(
            self._album_set(album_uuid, visibility, groups),
            self._as_uuid_str(current_asset_uuid),
            group_uuid=group_uuid,
            block_pos=block_pos,
        )

    def __str__(self) -> str:
        return "\n".join((
            f"{type(self).__name__} (",
            "\t_VIRTUAL: [",
            *[f"\t\t{i}," for i in self._VIRTUAL],
            "\t]",
            ")",
        ))
