#
"""把查询语法树（**语义叶子**）编译成 SQL 条件片段。

它是 ``utils/visibility.py`` 的**续段**：可见性回答"哪些资产看得见"，这里回答
"这些看得见的里面，哪些属于这个搜索"。两段最终拼在同一个 ``WHERE`` 里，参数顺序
= ``?`` 在 SQL 里出现的顺序（与 ``visible_where`` 同一条纪律）。

一层注册表，参数化一切
----------------------
输入是 :mod:`albuswall.dto.query_ast` 的语义树（``Leaf`` / ``And`` / ``Or`` / ``Not``）。
**每种谓词只在这里实现一次**（:data:`_LEAF_BUILDERS` 注册表），方向 / 模式 / 值都
是叶子参数 —— 加一种谓词 = 加一个 builder + 一个 kind，不在调用点散落特判：

============================  ================================================
``tag``                        ``assets.id IN (SELECT … asset_tags …)``（子树
                               uuid 由服务层算好；空集 = 恒假）
``album``                      相册成员（``album_assets`` + 相册未软删）
``group``                      组成员（``group_assets`` + 组未软删）：
                               ``any`` / ``none`` = 在（不）在任意组里，
                               ``prefix`` / ``exact`` = 按组 uuid 找
``hidden``                     隐藏标签闭包（``hidden_closure_sql``，唯一实现）
``uuid_prefix`` / ``uuid_exact`` 资产 uuid ``LIKE '前缀%'`` / ``=``
``text``                       ``original_name`` / ``stem`` / ``city`` …（列名
                               过白名单）；mode = prefix / contains / glob /
                               exact / regex
``mime``                       prefix（``video`` → ``video/%``）/ name（末段
                               ``mp4`` → ``%/mp4``）/ exact
``number``                     ``is_favorite`` / ``file_size`` / ``duration`` 的
                               eq / ne / gt / ge / lt / le / range
``deleted``                    ``is_deleted = ?``
``untagged``                   「没有人手打的标签绑定」（系统标签闭包不算；
                               与可见性共用同一条闭包 SQL）
``word``                       裸词全文：文件名 / 路径 / 城市 / 标签名（子串）
============================  ================================================

**参数只从值来**：字段名（列名）与比较方式都过白名单（:data:`KIND_TEXT_COLUMNS`
/ :data:`KIND_NUMBER_COLUMNS` / :data:`_MIME_MODES`），拼进 SQL 的永远是这个
白名单里的常量 —— 用户输入只会作为 ``?`` 的绑定值出现。

大小写与正则
------------
* 前缀 / 通配 / 精确走 ``LIKE``（SQLite 对 ASCII 大小写不敏感）—— 与设计一致
  「前缀/通配默认不区分」；非 ASCII 的大小写不敏感需要 UDF，这里不做（写进文档）；
* 正则走 ``REGEXP`` 运算符 → 连接上注册的 ``regexp(pattern, value)`` 函数（见
  ``infrastructure/database/connector.py``）；默认**区分**大小写，``/…/i`` 才忽略。
"""

from __future__ import annotations

from typing import Callable, Final, Optional, Tuple

from albuswall.dto.query_ast import (
    ALBUM,
    GROUP,
    GROUP_MODES,
    DELETED,
    HIDDEN,
    KIND_NUMBER_COLUMNS,
    KIND_TEXT_COLUMNS,
    LEAF_KINDS,
    MIME,
    NUMBER,
    TAG,
    TEXT,
    UNTAGGED,
    UUID_EXACT,
    UUID_PREFIX,
    WORD,
    And,
    Leaf,
    Node,
    Not,
    Or,
)

from albuswall.utils.regexp import regexp  # noqa: F401  (re-exported for the connector)

from .sql_helpers import chunked, placeholders
from .visibility import _alias_prefix, hidden_closure_sql, system_tag_uuids_sql

__all__ = ["compile_condition"]

#: ``text`` 的匹配模式白名单。
_TEXT_MODES: Final[frozenset[str]] = frozenset({
    "prefix", "contains", "glob", "exact", "regex",
})
#: ``mime`` 的匹配模式白名单。
_MIME_MODES: Final[frozenset[str]] = frozenset({"prefix", "name", "exact"})
#: ``number`` 的比较方式白名单。
_NUMBER_OPS: Final[frozenset[str]] = frozenset({
    "eq", "ne", "gt", "ge", "lt", "le", "range",
})

# =========================================================================== #
# 私有工具
# =========================================================================== #

def _escape_like(text: str) -> str:
    """转义 LIKE 通配符（``%`` ``_`` ``\\``）—— 配 ``ESCAPE '\\'`` 使用。"""
    return (
        str(text).replace("\\", "\\\\")
        .replace("%", "\\%").replace("_", "\\_")
    )


def _glob_to_like(pattern: str) -> str:
    """glob（``*`` / ``?``）→ LIKE 模式（用户输入里的 ``%`` ``_`` 先转义）。"""
    escaped = _escape_like(pattern)
    return escaped.replace("*", "%").replace("?", "_")


# =========================================================================== #
# 叶子 builder（注册表：一个 kind 一个实现）
# =========================================================================== #

def _tag_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """资产绑定了这批标签 uuid 之一（子树 / 节点自身由服务层消歧后传入）。"""
    uuids = tuple(str(uuid) for uuid in leaf.args[0])
    if not uuids:
        return "1 = 0", ()                 # 标签不存在 / 解析不到 = 一个都不命中
    parts = [
        f"SELECT at.asset_id FROM asset_tags AS at "
        f"WHERE at.tag_uuid IN ({placeholders(len(chunk))})"
        for chunk in chunked(uuids)
    ]
    sub = parts[0] if len(parts) == 1 else (
        "SELECT DISTINCT asset_id FROM (" + " UNION ".join(parts) + ")")
    return f"{p}id IN ({sub})", uuids


def _album_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """资产是这批相册（uuid）之一的成员（相册自身未软删）。"""
    uuids = tuple(str(uuid) for uuid in leaf.args[0])
    if not uuids:
        return "1 = 0", ()
    parts = [
        f"SELECT aa.asset_id FROM album_assets AS aa"
        f" JOIN albums AS al ON al.id = aa.album_id"
        f" WHERE al.uuid IN ({placeholders(len(chunk))})"
        f" AND al.is_deleted = 0"
        for chunk in chunked(uuids)
    ]
    sub = parts[0] if len(parts) == 1 else (
        "SELECT DISTINCT asset_id FROM (" + " UNION ".join(parts) + ")")
    return f"{p}id IN ({sub})", uuids


def _group_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """资产属于某个**组**（组成员，组自身未软删）。

    四种取法（:data:`~albuswall.dto.query_ast.GROUP_MODES`）：

    * ``any``    —— 在**任意**可见组里（``grouped:true``）；
    * ``none``   —— 不在任何组里（``grouped:false``）；
    * ``prefix`` —— 组 uuid 前缀（``group:a1b2``）；
    * ``exact``  —— 组 uuid 精确（``group=…``）。

    「可见组」的判据只有 ``groups.is_deleted = 0``（组软删不删成员行，不过滤
    会把已解散的组一起带出来 —— 与展开流 ``visible_groups`` 同一口径）。
    资产自身的可见性不在这里筛：那是 ``visible_where`` 的事，两段拼在同一个
    ``WHERE`` 里。
    """
    mode, value = leaf.args[0], leaf.args[1]
    if mode not in GROUP_MODES:
        raise ValueError(f"unsupported group mode: {mode!r}")
    select = (
        "SELECT ga.asset_id FROM group_assets AS ga"
        " JOIN groups AS g ON g.id = ga.group_id"
    )
    if mode == "any":
        return f"{p}id IN ({select} WHERE g.is_deleted = 0)", ()
    if mode == "none":
        return f"{p}id NOT IN ({select} WHERE g.is_deleted = 0)", ()
    if mode == "exact":
        return (
            f"{p}id IN ({select}"
            " WHERE g.is_deleted = 0 AND g.uuid = ?)", (str(value),),
        )
    return (
        f"{p}id IN ({select}"
        " WHERE g.is_deleted = 0 AND g.uuid LIKE ? ESCAPE '\\')",
        (f"{_escape_like(value)}%",),
    )


def _hidden_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """被用户隐藏（隐藏标签闭包，与可见性第 3 段**同一个**子查询）。"""
    return f"{p}id IN ({hidden_closure_sql()})", ()


def _uuid_prefix_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """资产 uuid 前缀（``uuid:a1b2``）。"""
    prefix = str(leaf.args[0])
    return f"{p}uuid LIKE ? ESCAPE '\\'", (f"{_escape_like(prefix)}%",)


def _uuid_exact_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """资产 uuid 精确（``uuid=…``）。"""
    return f"{p}uuid = ?", (str(leaf.args[0]),)


def _text_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """文本列（``original_name`` / ``stem`` / ``city`` …）按模式匹配。"""
    column, mode, value = leaf.args[0], leaf.args[1], leaf.args[2]
    if column not in KIND_TEXT_COLUMNS:
        raise ValueError(f"unsupported text column: {column!r}")
    if mode not in _TEXT_MODES:
        raise ValueError(f"unsupported text mode: {mode!r}")
    expr = f"{p}{column}"
    if mode == "regex":
        return f"{expr} REGEXP ?", (str(value),)
    if mode == "prefix":
        pattern = f"{_escape_like(value)}%"
    elif mode == "contains":
        pattern = f"%{_escape_like(value)}%"
    elif mode == "glob":
        pattern = _glob_to_like(value)
    else:                                   # exact：无通配的 LIKE = 大小写不敏感相等
        pattern = _escape_like(value)
    return f"{expr} LIKE ? ESCAPE '\\'", (pattern,)


def _mime_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """MIME：前缀（``video`` → ``video`` 或 ``video/%``）/ 末段 / 精确。"""
    mode, value = leaf.args[0], leaf.args[1]
    if mode not in _MIME_MODES:
        raise ValueError(f"unsupported mime mode: {mode!r}")
    expr = f"{p}mime_type"
    if mode == "exact":
        return f"{expr} = ?", (str(value),)
    if mode == "name":
        # 名称模式：末段相等（``mime:mp4`` → ``video/mp4``、``audio/mp4``）
        return (
            f"({expr} LIKE ? ESCAPE '\\' OR {expr} = ?)",
            (f"%/{_escape_like(value)}", str(value)),
        )
    prefix = str(value).rstrip("/")
    return (
        f"({expr} = ? OR {expr} LIKE ? ESCAPE '\\')",
        (prefix, f"{_escape_like(prefix)}/%"),
    )


def _number_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """数值列比较（``favorite:>=4`` / ``favorite:2..4``）。"""
    column, operation = leaf.args[0], leaf.args[1]
    values = tuple(leaf.args[2:])
    if column not in KIND_NUMBER_COLUMNS:
        raise ValueError(f"unsupported numeric column: {column!r}")
    if operation not in _NUMBER_OPS:
        raise ValueError(f"unsupported comparison: {operation!r}")
    expr = f"{p}{column}"
    # 可空列（taken_at）上的比较：NULL 行不算命中（与旧 after:/before: 同口径）
    guard = f"{expr} IS NOT NULL AND " if column == "taken_at" else ""
    if operation == "range":
        low, high = values
        return f"({guard}{expr} >= ? AND {expr} <= ?)", (low, high)
    symbol = {"eq": "=", "ne": "!=", "gt": ">", "ge": ">=", "lt": "<", "le": "<="}[operation]
    return f"({guard}{expr} {symbol} ?)", (values[0],)


def _deleted_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """软删标志（``deleted:true`` / ``deleted:false``）。"""
    return f"{p}is_deleted = ?", (1 if leaf.args[0] else 0,)


def _untagged_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """「没有人手打过标签」（``untagged:true``）。

    算"有标签"的只有**用户自己打的**标签，两类不算：

    * 软删的标签（与详情页同口径，界面上已经看不见）；
    * **系统标签** —— ``hidden`` 与 ``__system__`` 子树（``duplicate`` /
      ``keep`` / 以后服务自己打的任何标签）。它们是服务写的，不是人打的：
      一条只挂着 ``__system__/duplicate`` 的资产仍然是"未标签"，否则开一次
      去重就会有几千条从未被人标过的资产从「只看无标签」里消失
      （``docs/SEARCH_SYNTAX.md`` · untagged）。

    判据是 :func:`~.visibility.system_tag_uuids_sql`（与可见性同一份闭包
    CTE），所以"哪些标签算系统标签"只有一处定义。

    这一层要的是**标签 uuid** 集合：早先版本误用了 ``hidden_closure_sql()``
    （它吐的是 **asset id**），于是 ``tag_uuid NOT IN (<asset id>)`` 拿文本
    比整数、恒成立 → 排除段整体静默失效（隐藏标签也被当成了用户标签）。
    ``NOT IN`` 左右两边必须都是 tag_uuid，所以这里用
    ``system_tag_uuids_sql()``，别名也避开闭包里固定的 ``at``。
    """
    tagged = (
        "SELECT ut.asset_id FROM asset_tags AS ut"
        " JOIN tags AS t ON t.uuid = ut.tag_uuid"
        " WHERE t.is_deleted = 0"
        f" AND ut.tag_uuid NOT IN ({system_tag_uuids_sql()})"
    )
    operator = "NOT IN" if leaf.args[0] else "IN"
    return f"{p}id {operator} ({tagged})", ()


def _word_leaf(leaf: Leaf, p: str) -> Tuple[str, tuple]:
    """裸词全文：文件名 / 路径 / 城市 / 标签名（与旧实现同口径）。"""
    pattern = f"%{_escape_like(leaf.args[0])}%"
    return (
        f"({p}original_name LIKE ? ESCAPE '\\'"
        f" OR {p}file_path LIKE ? ESCAPE '\\'"
        f" OR COALESCE({p}city, '') LIKE ? ESCAPE '\\'"
        f" OR {p}id IN (SELECT at.asset_id FROM asset_tags AS at"
        f"   JOIN tags AS t ON t.uuid = at.tag_uuid"
        f"   WHERE t.name LIKE ? ESCAPE '\\'"
        f"      OR COALESCE(t.display_name, '') LIKE ? ESCAPE '\\'))",
        (pattern, pattern, pattern, pattern, pattern),
    )


#: kind → builder。**唯一注册表**：编译器不认识任何 kind 的特殊分支。
_LEAF_BUILDERS: Final[dict[str, Callable[[Leaf, str], Tuple[str, tuple]]]] = {
    TAG: _tag_leaf,
    ALBUM: _album_leaf,
    GROUP: _group_leaf,
    HIDDEN: _hidden_leaf,
    UUID_PREFIX: _uuid_prefix_leaf,
    UUID_EXACT: _uuid_exact_leaf,
    TEXT: _text_leaf,
    MIME: _mime_leaf,
    NUMBER: _number_leaf,
    DELETED: _deleted_leaf,
    UNTAGGED: _untagged_leaf,
    WORD: _word_leaf,
}

assert set(_LEAF_BUILDERS) == set(LEAF_KINDS), "every leaf kind needs a builder"


# =========================================================================== #
# 结构层：And / Or / Not
# =========================================================================== #

def _compile(node: Node, p: str) -> Tuple[str, tuple]:
    """递归编译（布尔结构 + 叶子注册表）。"""
    if isinstance(node, Leaf):
        builder = _LEAF_BUILDERS.get(node.kind)
        if builder is None:
            raise ValueError(f"unsupported query leaf: {node.kind!r}")
        return builder(node, p)

    if isinstance(node, Not):
        clause, params = _compile(node.child, p)
        return f"NOT ({clause})", params

    if isinstance(node, And):
        pieces: list[str] = []
        params: list = []
        for child in node.children:
            clause, child_params = _compile(child, p)
            if clause == "1 = 1":
                continue
            pieces.append(clause)
            params.extend(child_params)
        if not pieces:
            return "1 = 1", ()
        return (pieces[0] if len(pieces) == 1 else "(" + " AND ".join(pieces) + ")",
                tuple(params))

    if isinstance(node, Or):
        pieces = []
        params = []
        for child in node.children:
            clause, child_params = _compile(child, p)
            if clause == "1 = 0":
                continue
            pieces.append(clause)
            params.extend(child_params)
        if not pieces:
            return "1 = 0", ()
        return (pieces[0] if len(pieces) == 1 else "(" + " OR ".join(pieces) + ")",
                tuple(params))

    raise ValueError(f"unsupported query node: {type(node).__name__}")


# =========================================================================== #
# 公开入口
# =========================================================================== #

def compile_condition(
        alias: str = "",
        condition: Optional[Node] = None,
) -> Tuple[str, tuple]:
    """条件树 → ``(clause, params)``。

    Args:
        alias: ``assets`` 表的别名（``""`` = 用表名 ``assets``，只接受
            ``utils/visibility.py::ALLOWED_ALIASES`` 里的值）。
        condition: **已消歧**的条件树（:mod:`albuswall.dto.query_ast` 的语义叶子）；
            ``None`` = 没有额外条件（返回空串）。

    Returns:
        ``(clause, params)`` —— ``clause`` 可直接放进 ``WHERE``；没有条件时是
        ``""``（调用方要容忍空串，与 ``visible_where`` 同一约定）。

    Raises:
        ValueError: alias 不在白名单里、叶子 kind 不认识、列名/模式不在白名单里。
    """
    p = _alias_prefix(alias)
    if condition is None:
        return "", ()
    clause, params = _compile(condition, p)
    if clause == "1 = 1":
        return "", ()
    return clause, params
