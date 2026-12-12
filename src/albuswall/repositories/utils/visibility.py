#
"""资产可见性条件（跨仓储**唯一**来源）。

"看得见"的定义
--------------
一张资产算可见，当且仅当它不因为**任何一个**原因被隐藏（原因见
:class:`~albuswall.common.enums.visibility.HiddenReason`）::

    DELETED         assets.is_deleted = 0
    SOURCE_DELETED  EXISTS (ingest_source … is_deleted = 0)
    USER_HIDDEN     assets.is_hidden = 0
    SOURCE_OFFLINE  assets.source_id NOT IN (<当前离线源>)

前三条是**持久事实**（库里就有列 / 行），第四条是**瞬时事实**（拔盘不改任何
一行），SQL 算不出来，只能由服务层把"当前离线源"作为参数传进来。

还有第 0 段 —— **切片**（``AssetVisibility.only``）：库视图（「未挂载」/
「被隐藏」）要的不是"别隐藏"，而是"**只看**这一类隐藏资产"。它是肯定条件，
和后面几段否条件拼在一起；切片里的原因自动不再拼否条件（否则恒假）。

两套谓词，**别混用**（这是本模块唯一需要记住的区分）
--------------------------------------------------
``visible_where``     读路径：**四段全上**。谁会被"看见"由这个回答。
``lifecycle_asset_where`` 写路径 / 统计：只问"这一行还在不在"（第 1、2 段）。
                       **不含**用户隐藏 —— 隐藏是"别显示"，不是"别动"：
                       ``album_assets`` 成员写入、``asset_tags`` 打标签、
                       移动相册这些写操作不该因为用户藏起一张图就失败。

``active_asset_where`` 是 :func:`lifecycle_asset_where` 的历史别名（``asset``
/ ``album`` / ``tag`` 三个仓储还在用它做写前置与统计），保留它只是为了不让
一次语义收敛变成跨包的大改。

对外只有一个参数
----------------
:func:`visible_where` / :func:`deleted_where` 收一个
:class:`~albuswall.dto.visibility.AssetVisibility`，返回 ``(clause, params)``。
"要不要放行软删 / 隐藏 / 拔盘"全在这一个对象里，不再是一串布尔；
分段的构造（哪一段怎么拼）全是私有函数，调用方不需要也不应该知道细节 ——
这就是"查询接口按需暴露、对外用参数统一"的落点。

用 EXISTS 子查询而不是 JOIN 的原因：

* 不改动调用方的 FROM / ORDER BY 结构，现有 partial index 继续命中；
* ``ingest_source`` 通常只有几行，EXISTS 的代价可忽略；
* 对已经写死 ``a.is_deleted = 0`` 的查询可以原地替换成同一段条件。
"""

from __future__ import annotations

from typing import Final, Optional, Sequence, Tuple

from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.visibility import VISIBLE, AssetVisibility

from .sql_helpers import chunked, placeholders

__all__ = [
    "ALLOWED_ALIASES",
    "active_asset_where",
    "deleted_where",
    "lifecycle_asset_where",
    "visible_where",
]

# 当前只允许这几种表别名；白名单避免把用户输入拼进 SQL 标识符位置。
ALLOWED_ALIASES: Final[frozenset[str]] = frozenset(("", "a", "asset", "cover"))

#: 软删列（资产自身 / 源共用同一列名）。
_DELETED_COL: Final[str] = "is_deleted"
#: 用户隐藏列（``assets`` 表）。
_HIDDEN_COL: Final[str] = "is_hidden"


# --------------------------------------------------------------------------- #
# 私有的分段构造（唯一实现；公开入口只负责组合）
# --------------------------------------------------------------------------- #

def _alias_prefix(alias: str) -> str:
    """校验别名并返回列前缀（``"a."`` / ``"assets."``）。"""
    if alias not in ALLOWED_ALIASES:
        raise ValueError(f"unsupported assets alias: {alias!r}")
    return f"{alias}." if alias else "assets."


def _deleted_clause(p: str, *, deleted: bool) -> str:
    """第 1 段：资产自身软删。``deleted=True`` 表示要的就是回收站那一批。"""
    return f"{p}{_DELETED_COL} = {1 if deleted else 0}"


def _user_hidden_clause(p: str) -> str:
    """第 3 段：用户主动隐藏（持久列，与软删同一条流水线）。"""
    return f"{p}{_HIDDEN_COL} = 0"


def _source_alive_clause(p: str) -> str:
    """第 2 段：源未软删（整源下线 → 其资产一律不可见）。"""
    return (
        f"EXISTS (SELECT 1 FROM ingest_source AS s "
        f"        WHERE s.id = {p}source_id AND s.{_DELETED_COL} = 0)"
    )


def _only_clause(
        p: str,
        only: frozenset,
        offline_sources: Sequence[int],
) -> Tuple[str, Tuple[int, ...]]:
    """切片：**只保留**因这些原因而隐藏的行（库视图用）。

    每个原因一段**肯定**条件，多个原因之间是 ``OR``（"因为其中任一个"）：

    ==============  ==========================================================
    ``DELETED``     ``{p}is_deleted = 1``
    ``USER_HIDDEN`` ``{p}is_hidden = 1``
    ``SOURCE_DELETED`` ``NOT EXISTS(<源仍然有效>)``
    ``SOURCE_OFFLINE`` ``{p}source_id IN (?, …)``（没有离线源时恒假）
    ==============  ==========================================================

    参数只可能来自 ``SOURCE_OFFLINE``，且一定排在最前（调用方按返回值顺序拼）。
    """
    if not only:
        return "", ()

    parts: list[str] = []
    params: list[int] = []
    for reason in sorted(only, key=lambda r: r.value):
        if reason is HiddenReason.DELETED:
            parts.append(f"{p}is_deleted = 1")
        elif reason is HiddenReason.USER_HIDDEN:
            parts.append(f"{p}is_hidden = 1")
        elif reason is HiddenReason.SOURCE_DELETED:
            parts.append(f"NOT ({_source_alive_clause(p)})")
        elif reason is HiddenReason.SOURCE_OFFLINE:
            if not offline_sources:
                # 「只看离线源里的资产」但一个离线源都没有 → 空集合。
                parts.append("1 = 0")
                continue
            chunks = list(chunked(offline_sources))
            parts.append(" AND ".join(
                f"{p}source_id IN ({placeholders(len(chunk))})"
                for chunk in chunks
            ))
            params.extend(int(i) for i in offline_sources)
    if not parts:
        return "", ()
    joined = parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"
    return joined, tuple(params)


def _source_offline_clause(
        p: str, offline_sources: Sequence[int],
) -> Tuple[str, Tuple[int, ...]]:
    """第 4 段：源此刻离线（运行时快照 → ``NOT IN`` 排除集）。

    ``NOT IN`` 是合取，因此超过 ``IN_CLAUSE_CHUNK`` 时分片仍等价；参数个数
    因此永远撞不上 SQLite 的变量上限。

    ``assets.source_id`` 是 ``NOT NULL DEFAULT 0``（见建表脚本），所以不会被
    NULL 的三值逻辑吞掉；虚拟根（``MANUAL_SOURCE_ID = 0``）从不出现在排除集里
    （状态层显式跳过它），手工导入的资产因此永不因本条件消失。
    """
    if not offline_sources:
        return "", ()
    parts = [
        f"{p}source_id NOT IN ({placeholders(len(chunk))})"
        for chunk in chunked(offline_sources)
    ]
    return " AND ".join(parts), tuple(int(i) for i in offline_sources)


def _build(
        alias: str,
        visibility: Optional[AssetVisibility],
        *,
        deleted: bool,
) -> Tuple[str, Tuple[int, ...]]:
    """组合四段。``deleted`` 决定第 1 段的极性（可见 / 回收站）。"""
    p = _alias_prefix(alias)
    view = visibility or VISIBLE

    clauses: list[str] = []
    params: list[int] = []

    # 第 0 段：切片（"只保留因这些原因而隐藏的"）。必须排在最前，因为它可能
    # 产出参数（``source_id IN (…)``），而参数顺序 = SQL 里 ``?`` 的顺序。
    only_clause, only_params = _only_clause(
        p, view.only or frozenset(), view.offline_sources)
    if only_clause:
        clauses.append(only_clause)
        params.extend(only_params)

    # 第 1 段：资产软删。回收站口径直接取反，与放行开关无关。
    if deleted or not view.allows(HiddenReason.DELETED):
        clauses.append(_deleted_clause(p, deleted=deleted))
    # 第 3 段：用户隐藏（切片里已放行的不再拼否条件）
    if not view.allows(HiddenReason.USER_HIDDEN):
        clauses.append(_user_hidden_clause(p))
    # 第 2 段：源软删
    if not view.allows(HiddenReason.SOURCE_DELETED):
        clauses.append(_source_alive_clause(p))
    # 第 4 段：源离线（只有"不放行"且"确实有离线源"时才拼）
    if not view.allows(HiddenReason.SOURCE_OFFLINE):
        clause, clause_params = _source_offline_clause(p, view.offline_sources)
        if clause:
            clauses.append(clause)
            params.extend(clause_params)

    return " AND ".join(clauses), tuple(params)


# --------------------------------------------------------------------------- #
# 公开入口（两个 + 一个常量串兼容入口）
# --------------------------------------------------------------------------- #

def visible_where(
        alias: str = "",
        visibility: Optional[AssetVisibility] = None,
) -> Tuple[str, Tuple[int, ...]]:
    """「可见资产」的 SQL 条件与配套参数。

    Args:
        alias: ``assets`` 表的别名；``""`` 表示用表名 ``assets``
            （只接受 :data:`ALLOWED_ALIASES` 中的值）。
        visibility: 可见性过滤器；``None`` = 默认口径（什么都藏）。
            它同时携带"当前离线源"快照（``offline_sources``）。

    Returns:
        ``(clause, params)``：``clause`` 是一个完整的布尔表达式（可直接放进
        ``WHERE``），``params`` 是配套绑定值（只有第 4 段会产生参数）。
        放行一切时可能是 ``("", ())``，调用方要允许它为空。

    Raises:
        ValueError: alias 不在白名单内。
    """
    return _build(alias, visibility, deleted=False)


def deleted_where(
        alias: str = "",
        visibility: Optional[AssetVisibility] = None,
) -> Tuple[str, Tuple[int, ...]]:
    """「回收站口径」：**已软删**，且其它隐藏原因照常生效。

    为什么不是 :func:`visible_where` 的简单取反：回收站要的是"删掉了的那批"，
    但仍不该把"用户主动隐藏"或"源已下线 / 拔盘"的东西混进来 —— 那些在回收站
    里同样是噪音。所以只有第 1 段取反，其余三段规则不变。
    """
    return _build(alias, visibility, deleted=True)


def lifecycle_asset_where(alias: str = "") -> str:
    """「这一行还在」的常量串：资产未软删 + 源未软删（**不含**用户隐藏）。

    给两类调用方：

    * **写路径**（相册成员 / 标签绑定 / 移动到相册）：隐藏只是"别显示"，
      不该让写操作失败 —— 用户明明还能通过 ``--hidden`` 或 ``unhide`` 操作它；
    * **统计**（标签计数 / 相册成员数）：它们数的是"这一行存不存在"，
      与界面上显示哪几格是两件事。

    返回值是常量字符串（无参数），因此可以直接拼进任意 SQL。

    Raises:
        ValueError: alias 不在白名单内。
    """
    p = _alias_prefix(alias)
    return f"{_deleted_clause(p, deleted=False)} AND {_source_alive_clause(p)}"


def active_asset_where(alias: str = "") -> str:
    """:func:`lifecycle_asset_where` 的历史别名（旧调用点继续可用）。

    名字里的 "active" 容易让人以为是"界面上可见"，其实它回答的是
    "资产行是否仍然有效"。新代码请直接写 ``lifecycle_asset_where`` 或
    ``visible_where``，别再用这个名字。
    """
    return lifecycle_asset_where(alias)
