#
"""资产可见性条件（跨仓储**唯一**来源）。

"看得见"的定义
--------------
一张资产算可见，当且仅当它不因为**任何一个**原因被隐藏（原因见
:class:`~albuswall.common.enums.visibility.HiddenReason`）::

    DELETED         assets.is_deleted = 0
    SOURCE_DELETED  EXISTS (ingest_source … is_deleted = 0)
    USER_HIDDEN     assets.id NOT IN (<隐藏标签闭包>)
    SOURCE_OFFLINE  assets.source_id NOT IN (<当前离线源>)

``USER_HIDDEN`` 从 v2 起判的是**总根下的系统标签** ``hidden`` 的闭包（标签
本身 ∪ 子树 ∪ 子树下别名指向的标签及其子树），不再是一列；种子是常量
``HIDDEN_TAG_UUID``，所以这一段照旧不需要注入（见 :func:`_hidden_closure_sql`）。

前三条是**持久事实**（库里就有列 / 行），第四条是**瞬时事实**（拔盘不改任何
一行），SQL 算不出来，只能由服务层把"当前离线源"作为参数传进来。

还有第 0 段 —— **切片**（``AssetVisibility.only``）：库视图（「未挂载」/
「被隐藏」）要的不是"别隐藏"，而是"**只看**这一类隐藏资产"。它是肯定条件，
和后面几段否条件拼在一起；切片里的原因自动不再拼否条件（否则恒假）。

第 0.5 段是**成员切片**（``AssetVisibility.member_tag_uuids``）：「可能重复」
库视图的成员是"挂着某个标签的资产"，既不是隐藏原因也不能算放行，所以单独成
一段正条件（``assets.id IN (SELECT … FROM asset_tags)``）。

第 0.6 段是**相册成员切片**（``AssetVisibility.member_album_uuids``）：物理相册
的成员关系。它与第 0.5 段同构（``assets.id IN (SELECT … FROM album_assets)``），
于是「按相册取资产」和「按 scope 取资产」是**同一个谓词形状** —— 读路径不必
再分两族方法（``docs/ALBUM_QUERY.md`` §2.2）。

**没有"极性翻转"了**：回收站不再是 ``visible_where`` 的反面特例，它就是
``AssetVisibility.TRASH_VIEW``（``allow={SOURCE_DELETED}, only={DELETED}``）——
第 0 段的切片产出 ``is_deleted = 1``，其余三段照旧。原来的 ``deleted_where``
因此被删掉（它唯一的调用点就是这个特例）。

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
:func:`visible_where` 收一个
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
from uuid import UUID

from albuswall.common.constants.tags import HIDDEN_TAG_UUID, SYSTEM_TAG_ROOT_UUID
from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.visibility import VISIBLE, AssetVisibility

from .sql_helpers import chunked, placeholders

__all__ = [
    "ALLOWED_ALIASES",
    "active_asset_where",
    "hidden_closure_sql",
    "hidden_tag_uuids_sql",
    "lifecycle_asset_where",
    "system_tag_closure_sql",
    "system_tag_uuids_sql",
    "visible_where",
]

# 当前只允许这几种表别名；白名单避免把用户输入拼进 SQL 标识符位置。
ALLOWED_ALIASES: Final[frozenset[str]] = frozenset(("", "a", "asset", "cover"))

#: 软删列（资产自身 / 源共用同一列名）。
_DELETED_COL: Final[str] = "is_deleted"


# --------------------------------------------------------------------------- #
# 私有的分段构造（唯一实现；公开入口只负责组合）
# --------------------------------------------------------------------------- #

def _alias_prefix(alias: str) -> str:
    """校验别名并返回列前缀（``"a."`` / ``"assets."``）。"""
    if alias not in ALLOWED_ALIASES:
        raise ValueError(f"unsupported assets alias: {alias!r}")
    return f"{alias}." if alias else "assets."


def _deleted_clause(p: str) -> str:
    """第 1 段：资产自身软删（"还要"，所以是 ``= 0``）。

    回收站要的 ``is_deleted = 1`` 不走这里 —— 它由第 0 段的切片产出
    （``AssetVisibility.TRASH_VIEW`` 的 ``only={DELETED}``）。
    """
    return f"{p}{_DELETED_COL} = 0"


def _tag_closure_uuid_select(*seeds: UUID) -> str:
    """种子标签的**闭包** → 标签 uuid 集合的子查询（唯一实现）。

    成员不是"只挂种子标签本身"，而是::

        种子标签本身
          ∪ 它们的全部子标签（tags.parent_id 递归，深度上限 64）
          ∪ 挂在它们子树下的别名 → 别名指向的标签 + 那些标签的全部子标签

    别名只展开**一跳**：应用层本就要求别名直接指向规范标签、不要指向别名，
    而且别名不承载资产绑定（asset_tags.tag_uuid 必须指向 tags.uuid），所以
    "指向种子的别名"自动由第一项覆盖。

    种子全部是常量（``common/constants/tags.py`` 里的哨兵 uuid），所以这类
    谓词不需要任何服务层注入 —— 读路径的每个调用点都自动带着它。

    标签行不存在（未迁移的老库）→ 子查询空集 →
    ``NOT IN (空)`` 恒真 / ``IN (空)`` 恒假，两边都安全（fail-closed）。

    返回值是**标签 uuid**（不是资产 id），可以直接放进 ``tag_uuid IN (…)``；
    要"挂着这些标签的资产"请用 :func:`hidden_closure_sql` 那一层包装。
    """
    seed_rows = " UNION ALL ".join(f"SELECT '{seed}', 0" for seed in seeds)
    return (
        "WITH RECURSIVE"
        f" s0(uuid, depth) AS ({seed_rows}"
        "  UNION ALL"
        "  SELECT t.uuid, s0.depth + 1 FROM tags AS t"
        "  JOIN tags AS par ON t.parent_id = par.id"
        "  JOIN s0 ON s0.uuid = par.uuid"
        "  WHERE s0.depth < 64)"
        ", s1(uuid, depth) AS ("
        "  SELECT ta.target_tag_uuid, 0 FROM tag_aliases AS ta"
        "  JOIN tags AS par ON par.id = ta.parent_tag_id"
        "  JOIN s0 ON s0.uuid = par.uuid"
        "  UNION ALL"
        "  SELECT c.uuid, s1.depth + 1 FROM tags AS c"
        "  JOIN tags AS par ON c.parent_id = par.id"
        "  JOIN s1 ON s1.uuid = par.uuid"
        "  WHERE s1.depth < 64)"
        ", h(uuid) AS (SELECT uuid FROM s0 UNION SELECT uuid FROM s1)"
        " SELECT uuid FROM h"
    )


def _asset_ids_with_tag_closure(*seeds: UUID) -> str:
    """种子标签闭包 → 「挂着其中任一标签的资产 id」子查询。

    形态固定（闭包 CTE + 一次 ``asset_tags`` 索引反查）：所有调用方拿到的
    是同一条 SQL，不会各自漂移。**下层别名固定用 ``at``** —— 调用方那一层
    若也要用 ``asset_tags``，别名请避开 ``at``（不要在外层再写
    ``asset_tags AS at`` 然后 ``at.tag_uuid NOT IN (<本函数>)``：外层左操作数
    是 uuid，本函数吐的是 asset_id，比不出结果且不报错）。
    """
    return (
        "SELECT at.asset_id FROM asset_tags AS at WHERE at.tag_uuid IN ("
        f"{_tag_closure_uuid_select(*seeds)})"
    )


def hidden_tag_uuids_sql() -> str:
    """「被用户隐藏」的**标签 uuid 集合**（隐藏标签的闭包，见
    :func:`_tag_closure_uuid_select`）。"""
    return _tag_closure_uuid_select(HIDDEN_TAG_UUID)


def hidden_closure_sql() -> str:
    """「被用户隐藏」的资产 id 子查询 —— **隐藏标签的闭包**（不相关子查询）。

    种子是 ``HIDDEN_TAG_UUID``（在总根下，见 ``common/constants/tags.py``），
    闭包形态见 :func:`_tag_closure_uuid_select`。这是第 3 段可见性的判据，
    ``visible_where`` 的每个调用点都自动带着它，默认 fail-closed（隐藏失效
    等于泄露，不是少显示几张）。
    """
    return _asset_ids_with_tag_closure(HIDDEN_TAG_UUID)


def system_tag_uuids_sql() -> str:
    """「**系统标签**」的标签 uuid 集合 —— 服务自己打的那批标签的闭包。

    系统标签 = ::

        hidden（总根下的单独一个哨兵，uuid …a1）
          ∪ ``__system__`` 子树（``__system__`` 自身 + duplicate + keep + …）

    为什么要和 :func:`hidden_tag_uuids_sql` 分开：隐藏标签在**总根**下（不在
    ``__system__`` 里），所以"哪些标签是系统标签"不是一棵树，而是两个种子。
    这里把两个种子并成一个闭包 —— 调用方（``untagged:``）只问一句"这条绑定
    是系统写的还是人手打的"，不该知道它挂在哪个根下。

    **语义**：系统标签是**服务写的**，不是人打的。所以"没手动打过标签"
    （``untagged:``）在判"有没有标签"时要跳过它们 —— 一条只挂着
    ``__system__/duplicate`` 的资产仍然是"未标签"（隐藏同样不算，两者是
    同一条口径）。
    """
    return _tag_closure_uuid_select(HIDDEN_TAG_UUID, SYSTEM_TAG_ROOT_UUID)


def system_tag_closure_sql() -> str:
    """「挂着**系统标签**」的资产 id 子查询（``system_tag_uuids_sql`` 的资产层）。"""
    return _asset_ids_with_tag_closure(HIDDEN_TAG_UUID, SYSTEM_TAG_ROOT_UUID)


def _user_hidden_clause(p: str) -> str:
    """第 3 段：用户主动隐藏 —— 不在隐藏标签闭包里的资产（见过的才显示）。

    隐藏从 ``assets.is_hidden`` 那一列搬到了**总根下的系统标签**；谓词形状
    没变（仍然是"看不见的这批别出现"），只是判据从列检查变成一次绑定查找。
    """
    return f"{p}id NOT IN ({hidden_closure_sql()})"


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
    ``USER_HIDDEN`` ``{p}id IN (<隐藏标签闭包>)``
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
            # 「被隐藏」库视图：正向的同一个闭包（与第 3 段同一个实现）。
            parts.append(f"{p}id IN ({hidden_closure_sql()})")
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


def _member_tag_clause(
        p: str,
        tag_uuids: Optional[Sequence[str]],
) -> Tuple[str, Tuple[str, ...]]:
    """第 0.5 段：成员切片 —— 只保留绑定了这些标签之一的资产。

    ``None`` = 不限制（不产出条件）；空元组 = 恒假（"这类资产一个都不要"，
    对应"标签还没建出来"）。标签 uuid 由服务层解析后传进来（路径 → uuid 要查
    库，SQL 算不出来），所以这里只拼一段 ``IN (SELECT …)``。

    子查询按 ``idx_asset_tags_tag``（tag_uuid → asset_id）反查：一个系统标签下
    的资产通常不多，与后面的可见性条件怎么求交、谁先走，由 SQLite 自己按代价选。
    """
    if tag_uuids is None:
        return "", ()
    if not tag_uuids:
        return "1 = 0", ()
    parts = [
        f"{p}id IN (SELECT at.asset_id FROM asset_tags AS at "
        f"WHERE at.tag_uuid IN ({placeholders(len(chunk))}))"
        for chunk in chunked(tag_uuids)
    ]
    if len(parts) == 1:
        clause = parts[0]
    else:
        # 分片之间是 OR（"命中任一片"），与 ``_only_clause`` 的多条件同一处理。
        clause = "(" + " OR ".join(parts) + ")"
    return clause, tuple(str(u) for u in tag_uuids)


def _member_album_clause(
        p: str,
        album_uuids: Optional[Sequence[str]],
) -> Tuple[str, Tuple[str, ...]]:
    """第 0.6 段：相册成员切片 —— 只保留是这些相册成员的资产。

    与 :func:`_member_tag_clause` 同构：``None`` = 不限制（不产出条件）、
    空元组 = 恒假（这个集合里没有资产）、否则一段 ``IN (SELECT …)``。

    相册自身必须**未被软删**（``al.is_deleted = 0``）：这条与物理相册原来的
    ``_album_scope_where`` 同口径 —— 软删的相册不该再吐资产出来。子查询按
    ``album_assets`` 的主键 ``(album_id, asset_id)`` 反查，命中
    ``sqlite_autoindex_album_assets_1``。
    """
    if album_uuids is None:
        return "", ()
    if not album_uuids:
        return "1 = 0", ()
    parts = [
        f"{p}id IN (SELECT aa.asset_id"
        f" FROM album_assets AS aa"
        f" JOIN albums AS al ON al.id = aa.album_id"
        f" WHERE al.uuid IN ({placeholders(len(chunk))})"
        f" AND al.is_deleted = 0)"
        for chunk in chunked(album_uuids)
    ]
    clause = parts[0] if len(parts) == 1 else "(" + " OR ".join(parts) + ")"
    return clause, tuple(str(u) for u in album_uuids)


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
) -> Tuple[str, tuple]:
    """组合各段（第 0 / 0.5 / 0.6 段在前，第 1~4 段在后）。

    极性只有一种：``DELETED`` 让它变成"可见"，否则变成"不可见"—— 回收站不
    再是特例，它靠第 0 段的切片（``only={DELETED}``）拿到 ``is_deleted = 1``。
    """
    p = _alias_prefix(alias)
    view = visibility or VISIBLE

    clauses: list[str] = []
    params: list = []

    # 第 0 段：切片（"只保留因这些原因而隐藏的"）。必须排在最前，因为它可能
    # 产出参数（``source_id IN (…)``），而参数顺序 = SQL 里 ``?`` 的顺序。
    only_clause, only_params = _only_clause(
        p, view.only or frozenset(), view.offline_sources)
    if only_clause:
        clauses.append(only_clause)
        params.extend(only_params)

    # 第 0.5 段：成员切片（"只保留挂了这些标签的"）。紧随第 0 段 —— 参数顺序
    # 必须与 SQL 里子句出现的顺序一致（这里也产出参数）。
    member_clause, member_params = _member_tag_clause(
        p, view.member_tag_uuids)
    if member_clause:
        clauses.append(member_clause)
        params.extend(member_params)

    # 第 0.6 段：相册成员切片（物理相册）。与第 0.5 段同构，同样产出参数。
    album_clause, album_params = _member_album_clause(
        p, view.member_album_uuids)
    if album_clause:
        clauses.append(album_clause)
        params.extend(album_params)

    # 第 1 段：资产软删。放行时（含切片放行）不拼，否则拼 ``is_deleted = 0``。
    if not view.allows(HiddenReason.DELETED):
        clauses.append(_deleted_clause(p))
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
) -> Tuple[str, tuple]:
    """「可见资产」的 SQL 条件与配套参数。

    Args:
        alias: ``assets`` 表的别名；``""`` 表示用表名 ``assets``
            （只接受 :data:`ALLOWED_ALIASES` 中的值）。
        visibility: 可见性过滤器；``None`` = 默认口径（什么都藏）。
            它同时携带"当前离线源"快照（``offline_sources``）与成员切片。

    Returns:
        ``(clause, params)``：``clause`` 是一个完整的布尔表达式（可直接放进
        ``WHERE``），``params`` 是配套绑定值（第 0.5 / 0.6 / 4 段会产生参数）。
        放行一切时可能是 ``("", ())``，调用方要允许它为空。

    Raises:
        ValueError: alias 不在白名单内。
    """
    return _build(alias, visibility)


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
    return f"{_deleted_clause(p)} AND {_source_alive_clause(p)}"


def active_asset_where(alias: str = "") -> str:
    """:func:`lifecycle_asset_where` 的历史别名（旧调用点继续可用）。

    名字里的 "active" 容易让人以为是"界面上可见"，其实它回答的是
    "资产行是否仍然有效"。新代码请直接写 ``lifecycle_asset_where`` 或
    ``visible_where``，别再用这个名字。
    """
    return lifecycle_asset_where(alias)
