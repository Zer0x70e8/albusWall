#
"""``AssetVisibility`` —— 资产可见性过滤器的**唯一**对外形态。

为什么是一个对象而不是一堆布尔
------------------------------
同一件事实（"这张图要不要返回"）此前有四五个开关：``include_deleted``、
``include_offline``、以及各种仓储内部的 ``exclude_sources``。每加一种"看不见"
就要动一遍所有签名，调用方还得记住哪几个开关能组合 —— 组合本身就是
"我到底想看见什么"的业务表达，不该由调用方拼。

于是收敛成一个值对象：**``allow`` 里的原因不隐藏，其余照旧隐藏**。

    AssetVisibility.VISIBLE      # 默认：一切都藏（软删 / 源删 / 用户隐藏 / 拔盘）
    AssetVisibility.TRASH        # 回收站：软删与源下线放行
    AssetVisibility.ALLOW_ALL    # 排障 / 后台任务：什么都不藏
    AssetVisibility.of(HiddenReason.USER_HIDDEN)   # 只看被用户隐藏的

``only``（切片）
---------------
``allow`` 回答"哪些看不见的东西可以露出来"，``only`` 回答**只露哪一类**。
后者是"库视图"用的：相册页底部的「未挂载」「被隐藏」不是"过滤器关掉"，
而是**只看**那一种隐藏原因的资产 —— 两者语义相反，别用 ``allow`` 硬凑。

``only`` 里的原因自动视为放行（否则会得到"只保留因它隐藏的" 与 "排除因它
隐藏的" 两句条件同时成立这种恒假组合），所以 ``only`` 是"切片 + 放行"的合体。

``member_tag_uuids``（成员切片）
--------------------------------
「可能重复」库视图的成员**不是**某个隐藏原因，而是「系统自动打上的重复标签」
的绑定集合。它既不能塞进 ``only``（那是 :class:`HiddenReason` 的枚举），也不能
走 ``allow``（那是"放行"而不是"只留这一类"），所以单开一个正条件切片：

    member_tag_uuids=None      # 不限制（默认，绝大多数口径）
    member_tag_uuids=()        # 这一类一个都不要（恒假：标签还不存在）
    member_tag_uuids=("uuid",)  # 只保留绑定了这些标签之一的资产

uuid 由服务层解析标签路径后注入（见 ``ViewService``），与 ``offline_sources``
同属"运行时注入的事实"；SQL 侧是 ``assets.id IN (SELECT … FROM asset_tags)``。

运行时部分（``offline_sources``）
--------------------------------
``SOURCE_OFFLINE`` 是瞬时事实，SQL 算不出来，只能由服务层把"当前离线源"塞进来。
塞在同一个对象里，是为了让"要不要放行拔盘"和"拔的是哪些盘"始终成对出现 ——
分成两个参数时，很容易出现"放行了但还按旧快照排除"这种半截状态。

⚠️ 对象里带着**一个时刻的运行时快照**：可以随手传参，但不要长期持有后复用
（设备插回来它就过期了）。服务层每次查询现建，见 ``ViewService._visibility``。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, Optional

from albuswall.common.enums.visibility import DELETED_REASONS, HiddenReason

@dataclass(frozen=True, slots=True)
class AssetVisibility:
    """可见性过滤器：``allow`` 中的原因放行，其它原因一律隐藏。"""

    #: 放行的隐藏原因（也就是"这些看不见的东西我也要"）。
    allow: frozenset[HiddenReason] = field(default_factory=frozenset)

    #: **只**保留"因为这些原因而隐藏"的资产（``None`` = 不切片）。
    #:
    #: 库视图的唯一手段：「未挂载」= ``only={SOURCE_OFFLINE}``，
    #: 「被隐藏」= ``only={USER_HIDDEN}``。切片内的原因自动放行。
    only: Optional[frozenset[HiddenReason]] = None

    #: ``SOURCE_OFFLINE`` 的数据来源：当前离线的导入源 id（空 = 不知道 / 没有）。
    #:
    #: 与 ``allow`` 的区别：``allow`` 是**策略**（要不要放行拔盘），这里是
    #: **事实**（拔的是哪几个源）。策略说不放行且事实非空时才拼 ``NOT IN``。
    offline_sources: tuple[int, ...] = ()

    #: **成员切片**：只保留绑定了这些 tag uuid 之一的资产（``None`` = 不限制）。
    #:
    #: 「可能重复」库视图（scope = ``duplicate``）用它：它的成员不是某个隐藏
    #: 原因（``only`` 那套），而是「系统自动打上的重复标签」的绑定集合（见
    #: ``common/constants/dedupe.py``）。标签 uuid 是**服务层解析后注入**的
    #: （路径 → uuid 要查库），所以这个字段与 ``offline_sources`` 同属"运行时
    #: 注入的事实"，只是查询条件反过来（正条件 + 子查询，而不是排除集）。
    #:
    #: 空元组 = "这一类资产一个都不要"（恒假）—— 与"标签还不存在"的语义一致。
    member_tag_uuids: Optional[tuple[str, ...]] = None

    #: **成员切片**（相册维度）：只保留是这些相册成员的资产（``None`` = 不限制）。
    #:
    #: 物理相册的成员关系用它表达 —— 于是「按相册取资产」和「按 scope 取资产」
    #: 变成同一个谓词形状（``docs/ALBUM_QUERY.md`` §2.2），读路径只有一族方法。
    #: 与 ``member_tag_uuids`` 同构：``None`` = 不限制、``()`` = 恒假、
    #: ``("uuid",)`` = 只看这些相册的成员（相册自身必须未被软删）。
    #:
    #: 语义是「**属于**哪些相册」，与 :attr:`allow` 那种"放行"无关：成员关系是
    #: 组织事实，不是隐藏原因（写路径不受可见性影响，见 utils/visibility.py）。
    member_album_uuids: Optional[tuple[str, ...]] = None

    # ------------------------------------------------------------------ 判定
    def allows(self, reason: HiddenReason) -> bool:
        """该原因是否放行（``True`` = 因此不隐藏）。

        ``only`` 里列出的原因**总是**放行：切片说的是"就要这一类"，
        再叠一层"这一类必须没有"只会得到恒假条件。
        """
        return reason in self.allow or reason in (self.only or frozenset())

    def in_slice(self, reason: HiddenReason) -> bool:
        """该原因是否在 ``only`` 切片里（``only is None`` 时恒 ``False``）。"""
        return reason in (self.only or frozenset())

    @property
    def hides_everything(self) -> bool:
        """是否一个原因都不放行（= 默认的"只看正常可见的资产"）。"""
        return not self.allow and not self.only

    @property
    def sliced(self) -> bool:
        """是否是"只看某几类隐藏资产"的库视图口径。"""
        return bool(self.only)

    # ------------------------------------------------------------------ 构造
    @classmethod
    def of(cls, *reasons: HiddenReason) -> "AssetVisibility":
        """放行指定原因（其余照旧隐藏）。"""
        return cls(allow=frozenset(reasons))

    @classmethod
    def only_of(cls, *reasons: HiddenReason) -> "AssetVisibility":
        """**只看**因这些原因而隐藏的资产（库视图口径）。

        切片内的原因自动放行 —— 调用方不需要再写一遍 ``allow``。
        """
        wanted = frozenset(reasons)
        return cls(allow=wanted, only=wanted)

    def merge(self, base: "AssetVisibility") -> "AssetVisibility":
        """把"视图自己的切片"叠到"调用方给的口径"上（左为视图，右为调用方）。

        规则与理由：

        * ``allow`` —— 取**并集**：视图要看的（比如"源离线"）和调用方放行的
          （比如"回收站里的"）互不否定；
        * ``only`` —— 取**视图**自己的：视图决定"看哪一类"，调用方管不着，
          否则「未挂载」页会被一个 ``--deleted`` 变成"离线的或已删的"；
        * ``offline_sources`` —— 取**调用方**的：那是运行时事实，视图没有。

        没有切片时（普通相册 / 「全部」）等价于返回 ``base``。
        """
        allow = self.allow | base.allow
        only = self.only if self.only is not None else base.only
        # 成员切片与 ``only`` 同一口径取**视图**自己的：视图决定"看哪一类"。
        member_tag_uuids = (
            self.member_tag_uuids
            if self.member_tag_uuids is not None
            else base.member_tag_uuids
        )
        member_album_uuids = (
            self.member_album_uuids
            if self.member_album_uuids is not None
            else base.member_album_uuids
        )
        return AssetVisibility(
            allow=allow, only=only, offline_sources=base.offline_sources,
            member_tag_uuids=member_tag_uuids,
            member_album_uuids=member_album_uuids,
        )

    def with_member_albums(self, album_uuids: Iterable[object]) -> "AssetVisibility":
        """带上"只看这些相册的成员"的切片（返回新实例）。

        物理相册的集合口径由此而来：``AssetVisibility.with_member_albums([uuid])``。
        空集合 = 恒假（这个集合里没有任何资产）—— 与 ``member_tag_uuids`` 的
        ``()`` 同一语义，**不会**退化成"不限制"。
        """
        values: list[str] = []
        seen: set[str] = set()
        for value in album_uuids:
            text = str(value)
            if text in seen:
                continue
            seen.add(text)
            values.append(text)
        return AssetVisibility(
            allow=self.allow, only=self.only, offline_sources=self.offline_sources,
            member_tag_uuids=self.member_tag_uuids,
            member_album_uuids=tuple(values),
        )

    def with_offline(self, source_ids: Iterable[int]) -> "AssetVisibility":
        """带上"当前离线源"快照，保持 ``allow`` / 成员切片不变（返回新实例）。"""
        ids: list[int] = []
        seen: set[int] = set()
        for value in source_ids:
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number in seen:
                continue
            seen.add(number)
            ids.append(number)
        # 必须带上 ``only``：切片是策略的一部分，丢了它，"未挂载"视图会退化成
        # "什么都给看"（allow 里有 SOURCE_OFFLINE，切片没了就等于不筛）。
        return AssetVisibility(
            allow=self.allow, only=self.only, offline_sources=tuple(ids),
            member_tag_uuids=self.member_tag_uuids,
            member_album_uuids=self.member_album_uuids,
        )

    # ------------------------------------------------------------------ 兼容
    @property
    def include_deleted(self) -> bool:
        """"删了的东西也要"——回收站的语义缩写（历史参数名，保留为只读）。"""
        return DELETED_REASONS <= self.allow

    def describe(self) -> str:
        """``allow=…; only=…; offline=N; members=N; albums=N``（日志 / 诊断用）。"""
        allowed = ",".join(sorted(r.value for r in self.allow)) or "-"
        sliced = (
            "-" if not self.only
            else ",".join(sorted(r.value for r in self.only))
        )
        members = (
            "-" if self.member_tag_uuids is None
            else str(len(self.member_tag_uuids))
        )
        albums = (
            "-" if self.member_album_uuids is None
            else str(len(self.member_album_uuids))
        )
        return (
            f"allow={allowed}; only={sliced}; "
            f"offline={len(self.offline_sources)}; members={members}; "
            f"albums={albums}"
        )

    def __str__(self) -> str:
        return f"AssetVisibility({self.describe()})"


# --------------------------------------------------------------------------- #
# 三个常用口径（放这里而不是散在各调用点：口径一致比少打字重要）
# --------------------------------------------------------------------------- #

#: 默认口径：软删 / 源删除 / 用户隐藏 / 拔盘 一律隐藏。
VISIBLE = AssetVisibility()

#: 回收站口径：软删与源软删放行（隐藏与拔盘仍然隐藏 —— 回收站是"删了的东西"，
#: 不是"什么都给看"）。
#:
#: ⚠️ 这是**调用方口径**：喂给 ``get_asset`` / 缩略图这类"单点读"是说「已删除的
#: 也给我看」。**集合**口径（"这个集合就是回收站那批"）是下面的
#: :data:`TRASH_VIEW` —— 两者别混：拿这个去列表会把没删的资产也拉进来。
TRASH = AssetVisibility(allow=DELETED_REASONS)

#: 回收站**视图**口径：**只**已软删的（切片），但放行"源已删"。
#:
#: 与 :data:`TRASH` 的差别就是那一层切片：``only={DELETED}`` 让谓词变成
#: ``is_deleted = 1``，而"源软删照旧放行"这一条不变 —— 于是它与原来
#: ``deleted_where`` 的产出**逐字等价**（见 ``docs/ALBUM_QUERY.md`` §5），
#: 极性翻转那个特例因此可以整体退役。
TRASH_VIEW = AssetVisibility(
    allow=frozenset({HiddenReason.SOURCE_DELETED}),
    only=frozenset({HiddenReason.DELETED}),
)

#: "源要是在线就能看见的那批"：只放行拔盘，其余照旧隐藏。
#:
#: 用途是**离线影响面**：统计"拔了这块盘，界面上少了多少东西"。
#: 用默认口径去查会恒为空（离线源的资产全被离线这一段藏掉了），用
#: ``ALLOW_ALL`` 又会把软删 / 用户隐藏的也算进来 —— 两种都不是这个问题。
VISIBLE_IF_ONLINE = AssetVisibility(
    allow=frozenset({HiddenReason.SOURCE_OFFLINE}))

#: 「未挂载」库视图：只看**源此刻离线**的资产（切片自动放行"离线"）。
OFFLINE_VIEW = AssetVisibility.only_of(HiddenReason.SOURCE_OFFLINE)

#: 「被隐藏」库视图：只看**用户主动隐藏**的资产。
HIDDEN_VIEW = AssetVisibility.only_of(HiddenReason.USER_HIDDEN)

#: 排障口径：什么都不藏（后台维护 / CLI 诊断用，不要拿它做列表）。
ALLOW_ALL = AssetVisibility(allow=frozenset(HiddenReason))

#: **缩略图按需生成**口径：软删的、源软删的、用户隐藏的都放行，拔盘不放行。
#:
#: 为什么不是 ``TRASH``：``TRASH`` 只放行"删除"那两类，**用户隐藏（hidden）不在
#: 里面** —— 于是「被隐藏」库视图里的资产永远排不上生成任务：
#:
#: * 界面上它明明能看见（库视图就是 ``only={USER_HIDDEN}``），网格照样来取
#:   ``/api/assets/{uuid}/thumbnail``；
#: * 生成侧 ``get_task_input(visibility)`` 按 ``VISIBLE`` / ``TRASH`` 过滤，隐藏的
#:   资产返回 ``None`` → 任务判成"永久失败" → 进失败冷却；
#: * 症状就是"被隐藏的那一页全是占位图"，而且清过缓存之后再也回不来。
#:
#: 为什么又不放行 ``SOURCE_OFFLINE``：拔了盘的时候去 stat 一个不存在的挂载点只
#: 是白跑一趟（那条由 ``_hidden_now`` 挡掉，判据与这一份分开）。
THUMBNAIL_ON_DEMAND = AssetVisibility(
    allow=DELETED_REASONS | frozenset({HiddenReason.USER_HIDDEN}),
)

# 以类属性再挂一份，方便 `AssetVisibility.VISIBLE` 这种写法（见模块 docstring）。
AssetVisibility.VISIBLE = VISIBLE                      # type: ignore[attr-defined]
AssetVisibility.TRASH = TRASH                          # type: ignore[attr-defined]
AssetVisibility.TRASH_VIEW = TRASH_VIEW                # type: ignore[attr-defined]
AssetVisibility.ALLOW_ALL = ALLOW_ALL                  # type: ignore[attr-defined]
AssetVisibility.VISIBLE_IF_ONLINE = VISIBLE_IF_ONLINE  # type: ignore[attr-defined]
AssetVisibility.OFFLINE_VIEW = OFFLINE_VIEW            # type: ignore[attr-defined]
AssetVisibility.HIDDEN_VIEW = HIDDEN_VIEW              # type: ignore[attr-defined]
AssetVisibility.THUMBNAIL_ON_DEMAND = THUMBNAIL_ON_DEMAND  # type: ignore[attr-defined]


def visibility_for(
        *,
        deleted: bool = False,
        offline: bool = False,
        hidden: bool = False,
) -> AssetVisibility:
    """命令层的布尔开关 → 一个 ``AssetVisibility``（唯一翻译点）。

    CLI 有 ``--deleted`` / ``--offline`` / ``--hidden`` 三个旗标，界面则直接用
    对象；两者都要落到同一个口径上，因此翻译只写这一份：

    * ``deleted=True`` → 放行 ``DELETED`` **与** ``SOURCE_DELETED``（源软删 =
      整源下线，与单张软删是同一件事的两层）；
    * ``offline=True`` → 放行 ``SOURCE_OFFLINE``；
    * ``hidden=True``  → 放行 ``USER_HIDDEN``。
    """
    allow: set[HiddenReason] = set()
    if deleted:
        allow |= DELETED_REASONS
    if offline:
        allow.add(HiddenReason.SOURCE_OFFLINE)
    if hidden:
        allow.add(HiddenReason.USER_HIDDEN)
    return AssetVisibility(allow=frozenset(allow))


__all__ = [
    "ALLOW_ALL",
    "AssetVisibility",
    "HIDDEN_VIEW",
    "OFFLINE_VIEW",
    "THUMBNAIL_ON_DEMAND",
    "TRASH",
    "TRASH_VIEW",
    "VISIBLE",
    "VISIBLE_IF_ONLINE",
    "visibility_for",
]
