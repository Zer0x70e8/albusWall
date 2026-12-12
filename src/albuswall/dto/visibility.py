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

``only`` 里的原因自动视为放行（否则会得到 ``is_hidden = 1 AND is_hidden = 0``
这种恒假条件），所以 ``only`` 是"切片 + 放行"的合体。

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
        return AssetVisibility(
            allow=allow, only=only, offline_sources=base.offline_sources,
        )

    def with_offline(self, source_ids: Iterable[int]) -> "AssetVisibility":
        """带上"当前离线源"快照，保持 ``allow`` 不变（不可变对象，返回新实例）。"""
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
        )

    # ------------------------------------------------------------------ 兼容
    @property
    def include_deleted(self) -> bool:
        """"删了的东西也要"——回收站的语义缩写（历史参数名，保留为只读）。"""
        return DELETED_REASONS <= self.allow

    def describe(self) -> str:
        """``allow=…; only=…; offline=N``（日志 / 诊断用）。"""
        allowed = ",".join(sorted(r.value for r in self.allow)) or "-"
        sliced = (
            "-" if not self.only
            else ",".join(sorted(r.value for r in self.only))
        )
        return (
            f"allow={allowed}; only={sliced}; "
            f"offline={len(self.offline_sources)}"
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
TRASH = AssetVisibility(allow=DELETED_REASONS)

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

# 以类属性再挂一份，方便 `AssetVisibility.VISIBLE` 这种写法（见模块 docstring）。
AssetVisibility.VISIBLE = VISIBLE                      # type: ignore[attr-defined]
AssetVisibility.TRASH = TRASH                          # type: ignore[attr-defined]
AssetVisibility.ALLOW_ALL = ALLOW_ALL                  # type: ignore[attr-defined]
AssetVisibility.VISIBLE_IF_ONLINE = VISIBLE_IF_ONLINE  # type: ignore[attr-defined]
AssetVisibility.OFFLINE_VIEW = OFFLINE_VIEW            # type: ignore[attr-defined]
AssetVisibility.HIDDEN_VIEW = HIDDEN_VIEW              # type: ignore[attr-defined]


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
    "TRASH",
    "VISIBLE",
    "VISIBLE_IF_ONLINE",
    "visibility_for",
]
