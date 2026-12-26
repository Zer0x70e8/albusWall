#
"""``QueryService`` —— 把**一行查询文本**变成一次集合求值。

它是 ``docs/ALBUM_QUERY.md`` §7 与 ``docs/SEARCH_SYNTAX.md`` 的落地：

    QueryService.run("tag:风景 -tag:湖泊 hidden:true sort:-favorite")
        → parse_query            文本 → 语法树（dto/query_expr.py，纯计算）
        → 消歧                    标签引用 → uuid 集合；相册名 → uuid 集合
                                   （TagService.resolver / ViewService.list_albums）
        → CompileContext          hidden:true / deleted:true / include-hidden:true
                                   → 可见性口径（哪些"看不见的"要放行）
        → AssetSet                集合口径 + 排序链（in: 相册 / sort: 链）
        → ViewService.query_assets  仓储拼 SQL → 分页 + 总数 + cursor

为什么它单独成一个服务（而不是塞进 ``ViewService``）
---------------------------------------------------
文本解析 + **查库消歧**这两件事不属于"相册/资产怎么读"，而属于"用户怎么表达
他要什么"。``ViewService`` 是纯读门面；``QueryService`` 只说「这行字是什么意思」。
分页 / 排序 / 可见性口径全部沿用 ``ViewService`` 那一套 —— 所以搜索出来的顺序、
网格顺序、上一张/下一张永远是同一套契约。

它是这三层的**唯一组装点**：语法（dto）→ 语义（本模块 + 标签/相册服务）→
SQL（repositories/utils）。别处不重复这层逻辑。

消歧表（一个键一个函数，注册在 :data:`_RESOLVERS`）
---------------------------------------------------
===============  ==========================================================
``tag``          :ref:`TagResolver.resolve`（名称 / 路径 / 后缀 / ``*/name``）
``tag.uuid``     ``TagResolver.resolve_uuid``（uuid 前缀）
``album``        相册名匹配（精确 / glob / 正则）→ 一批 uuid
``album.uuid``   相册 uuid 前缀
``mime``         ``=`` 精确；值含 ``/`` 前缀；不含 ``/`` 末段
``file``         ``original_name``：``=`` 精确 / 正则 / glob / 前缀
``stem``         ``stem``（生成列，``os.path.splitext`` 同口径）
``ext``          语法糖 → ``file:*.ext``（落到 ``ext`` 生成列，大小写无关）
``uuid``         ``=`` 精确 / 否则前缀
``favorite``     布尔词 / 数值 / ``a..b`` 范围 / ``>=n`` 比较
``deleted``      ``true`` → 正向条件 + 放行软删；``false`` → 正向条件
``untagged``     「没有人手打的标签」（系统标签不算）
``hidden``       唯一语法糖：放行隐藏 + 正向隐藏条件（否定 / false 都报错）
``after`` ``before`` ``city`` ``name``   旧字段（保持原语义）
``sort`` ``in`` ``order`` ``include-hidden``   修饰符（不进条件树）
===============  ==========================================================

隐藏与软删的**上下文标志**（``CompileContext``）与**正向条件**解耦：
``hidden:true`` 同时做两件事 —— ① 在条件树里要命中隐藏集（正则条件，参与
AND/OR）；② 在 ``CompileContext`` 里撤销"默认排除隐藏"（作用域，不参与取反）。
否定（``-…``）不触发撤销，所以 ``-tag:X`` 永远不等于"把隐藏也放出来"。

cursor 分页
-----------
``sort:`` 链稳定 → ``pagination="cursor"``（键值由仓储从**同一份**排序链取，
连同 tie-break 一起编成不透明串，回传时用 ``seek_predicate`` 续读）；
随机排序（``sort:random``）强制 ``pagination="offset"``（没有稳定顺序可续）。
"""

from __future__ import annotations

import base64
import fnmatch
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, NamedTuple, Optional

from albuswall.common.enums.visibility import HiddenReason
from albuswall.dto.album import Asset
from albuswall.dto.asset_set import GROUPS_EXPAND, GROUPS_FLAT, AssetSet
from albuswall.dto.query_ast import (
    ALBUM,
    DELETED,
    GROUP,
    HIDDEN,
    MIME,
    MIME_TOP_LEVELS,
    NUMBER,
    TAG,
    TEXT,
    UNTAGGED,
    UUID_EXACT,
    UUID_PREFIX,
    WORD,
    And,
    Atom,
    Leaf,
    Node,
    Not,
    Or,
)
from albuswall.dto.query_expr import ParsedQuery, format_query, parse_query
from albuswall.dto.visibility import AssetVisibility
from albuswall.utils.regexp import compile_regex, is_regex_literal

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.service.tag.service import TagService
    from albuswall.service.tag.resolve import TagResolver
    from albuswall.service.view.service import ViewService

__all__ = ["CompileContext", "QueryPage", "QueryService"]

_TRUE_WORDS = frozenset({"true", "1", "yes", "on"})
_FALSE_WORDS = frozenset({"false", "0", "no", "off"})
_NUMBER = r"-?\d+(?:\.\d+)?"
_RANGE = re.compile(rf"^\s*(?P<low>{_NUMBER})\s*\.\.\s*(?P<high>{_NUMBER})\s*$")
_COMPARE = re.compile(rf"^\s*(?P<op>>=|<=|!=|==|>|<|=)?\s*(?P<value>{_NUMBER})\s*$")
_COMPARE_OPS = {
    "=": "eq", "==": "eq", "!=": "ne",
    ">": "gt", ">=": "ge", "<": "lt", "<=": "le",
}


# =========================================================================== #
# 上下文与结果
# =========================================================================== #
@dataclass
class CompileContext:
    """**作用域标志**（不进条件树）：哪些默认被隐藏的原因要放行。

    ``hidden:true`` → ▲ ``allow_hidden``（撤销"默认排除隐藏"——隐藏是标签，
    默认被 ``visible_where`` 第 3 段排除）；``deleted:true`` → ▲ ``allow_deleted``。
    正向条件（命中隐藏集 / 命中软删行）由条件树里的叶子负责，两者解耦：
    上下文只回答"看得见哪些"，条件树回答"留下哪些"。
    """

    allow_hidden: bool = False
    allow_deleted: bool = False

    def visibility(self) -> Optional[AssetVisibility]:
        """上下文 → 可见性口径；什么都没放行时返回 ``None``（默认口径）。"""
        reasons: list[HiddenReason] = []
        if self.allow_hidden:
            reasons.append(HiddenReason.USER_HIDDEN)
        if self.allow_deleted:
            reasons.append(HiddenReason.DELETED)
        return AssetVisibility.of(*reasons) if reasons else None


class QueryPage(NamedTuple):
    """一次求值的结果。

    ``total`` 是**整个集合**的命中数（不是这一页的条数）；``expr`` 是**规范化
    后**的查询文本；``order_key`` 是集合的默认排序键（``order:`` 给了就是它）；
    ``sort`` 是**有效排序链**（``["-created", "file"]``，回写/展示用）；
    ``pagination`` 是 ``"cursor"`` / ``"offset"``；``next_cursor`` 给下一页用
    （最后一页 / 随机排序时为 ``None``）。
    """

    items: list[Asset]
    total: int
    order_key: str
    expr: str
    sort: tuple[str, ...]
    pagination: str
    next_cursor: Optional[str] = None


@dataclass(frozen=True, slots=True)
class _Prepared:
    """一行表达式 → 一次求值要的全部东西（消歧 + 集合定义）。"""

    parsed: ParsedQuery
    condition: Optional[Node]
    asset_set: AssetSet


# =========================================================================== #
# 消歧：原子 → 语义叶子（一个键一个函数）
# =========================================================================== #
class _Resolution:
    """一次解析的现场：标签索引 / 相册表 / 上下文（都懒加载）。"""

    def __init__(self, tags: "TagService", view: "ViewService") -> None:
        self._tag_service = tags
        self._view = view
        self._resolver: Optional["TagResolver"] = None
        self._albums: Optional[list] = None
        self.context = CompileContext()

    @property
    def tags(self) -> "TagResolver":
        """标签索引（一条查询共用一份，解析多个 ``tag:`` 不重复查库）。"""
        if self._resolver is None:
            self._resolver = self._tag_service.resolver()
        return self._resolver

    @property
    def albums(self) -> list:
        """全部未软删相册（``album:`` 按名字匹配用，一条查询取一次）。"""
        if self._albums is None:
            self._albums = list(self._view.list_albums())
        return self._albums

    # ---------------- 递归：语法树 → 语义树 ----------------
    def tree(self, node: Optional[Node], *, negated: bool = False) -> Optional[Node]:
        """把语法树的 ``Atom`` 逐个换成 :class:`Leaf`（结构层原样保留）。"""
        if node is None:
            return None
        if isinstance(node, Atom):
            builder = _RESOLVERS.get(node.key)
            if builder is None:
                raise ValueError(f"unsupported query key: {node.key!r}")
            return builder(node, self, negated)
        if isinstance(node, Not):
            child = self.tree(node.child, negated=not negated)
            return None if child is None else Not(child)
        if isinstance(node, And):
            children = tuple(
                child for child in (
                    self.tree(item, negated=negated) for item in node.children)
                if child is not None
            )
            if not children:
                return None
            return children[0] if len(children) == 1 else And(children)
        if isinstance(node, Or):
            children = tuple(
                child for child in (
                    self.tree(item, negated=negated) for item in node.children)
                if child is not None
            )
            if not children:
                return None
            return children[0] if len(children) == 1 else Or(children)
        raise ValueError(f"unsupported query node: {type(node).__name__}")


#: 键 → 消歧函数（**唯一注册表**）。函数签名 (原子, 现场, 是否被否定) → 叶子。
_RESOLVERS: dict[str, Callable[[Atom, _Resolution, bool], Optional[Node]]] = {}


def _resolver(key: str):
    def register(function):
        _RESOLVERS[key] = function
        return function
    return register


def _text_mode(value: str, op: str, default: str) -> str:
    """文本匹配模式：``=`` 精确 / 正则字面量 / 含通配符 / 默认（前缀或包含）。"""
    if op == "=":
        return "exact"
    if is_regex_literal(value):
        return "regex"
    if "*" in value or "?" in value:
        return "glob"
    return default


def _bool_value(key: str, value: str) -> bool:
    """``true`` / ``false`` 一类的写法；别的值报 ValueError。"""
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    raise ValueError(f"`{key}:` wants true/false, got {value!r}")


def _number(text: str) -> int | float:
    """数字字面量 → int / float（整数保持整数，比较列是整数时更好命中索引）。"""
    value = float(text)
    return int(value) if value.is_integer() else value


#: 文件大小的单位（``size:10mb``）。键 → 乘数字节数；``b`` 也算（等价于不带单位）。
_SIZE_UNITS: dict[str, int] = {
    "b": 1,
    "kb": 1024, "k": 1024, "kib": 1024,
    "mb": 1024 ** 2, "m": 1024 ** 2, "mib": 1024 ** 2,
    "gb": 1024 ** 3, "g": 1024 ** 3, "gib": 1024 ** 3,
    "tb": 1024 ** 4, "t": 1024 ** 4, "tib": 1024 ** 4,
}
_SIZE_TOKEN = re.compile(rf"^(?P<value>{_NUMBER})\s*(?P<unit>[a-zA-Z]*)$")
#: ``size:`` 的比较 / 区间写法：数值后面可以跟单位（``>1mb`` / ``1kb..2kb``）。
_SIZE_VALUE = rf"{_NUMBER}\s*[a-zA-Z]*"
_SIZE_RANGE = re.compile(
    rf"^\s*(?P<low>{_SIZE_VALUE})\s*\.\.\s*(?P<high>{_SIZE_VALUE})\s*$")
_SIZE_COMPARE = re.compile(
    rf"^\s*(?P<op>>=|<=|!=|==|>|<|=)?\s*(?P<value>{_SIZE_VALUE})\s*$")


def _size_bytes(text: str) -> int | float:
    """``size:`` 的一个值 → 字节数（``500`` / ``500b`` / ``512kb`` / ``1.5gb``）。

    不带单位就是**字节**（列本身就是字节）；单位按 1024 进位（``kb`` 就是 KiB
    —— 与用户心里的"文件大小"一致，也与资源管理器显示的口径一致）。
    """
    match = _SIZE_TOKEN.match(str(text).strip())
    if match is None:
        raise ValueError(
            f"`size:` wants a number with an optional unit (b/kb/mb/gb/tb),"
            f" got {text!r}")
    unit = (match.group("unit") or "b").lower()
    factor = _SIZE_UNITS.get(unit)
    if factor is None:
        raise ValueError(
            f"`size:` unknown unit {unit!r} (try b/kb/mb/gb/tb)")
    value = float(match.group("value")) * factor
    return int(value) if value.is_integer() else value


def _numeric_node(
        key: str, column: str, text: str,
        convert: Callable[[str], int | float] = _number,
        *,
        range_re: "re.Pattern[str]" = _RANGE,
        compare_re: "re.Pattern[str]" = _COMPARE,
) -> Node:
    """``key:`` 的数值写法 → 一个 ``NUMBER`` 叶子。

    两档写法（与 ``favorite:`` 完全同一套）：单值（``=``/``==``/``!=``/``>``/``>=``
    /``<``/``<=``、省略运算符 = ``=``）、闭区间 ``a..b``。``convert`` 决定一个
    字面量怎么变成数（文件大小要过单位换算）；``range_re`` / ``compare_re`` 让
    带单位的键（``size:>1mb``）用自己那套词法，其余键共用默认的纯数字正则。
    """
    match = range_re.match(text)
    if match is not None:
        low, high = convert(match.group("low")), convert(match.group("high"))
        if low > high:
            raise ValueError(f"`{key}:` empty range: {text!r}")
        return Leaf(NUMBER, (column, "range", low, high))
    match = compare_re.match(text)
    if match is not None:
        operation = _COMPARE_OPS[match.group("op") or "="]
        return Leaf(
            NUMBER, (column, operation, convert(match.group("value"))))
    raise ValueError(
        f"`{key}:` wants a number, a range `a..b` or a comparison `>=n`,"
        f" got {text!r}")


@_resolver("word")
def _word(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """裸词：全文（文件名 / 路径 / 城市 / 标签名）。"""
    return Leaf(WORD, (atom.value,))


@_resolver("tag")
def _tag(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """标签：``:`` 子树展开 / ``=`` 节点自身；名称 / 路径 / 后缀 / ``*/name``。"""
    return Leaf(TAG, (res.tags.resolve(atom.value, exact=atom.op == "="),))


@_resolver("tag.uuid")
def _tag_uuid(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """标签节点 uuid 前缀（天然唯一，消歧第三层）。"""
    return Leaf(TAG, (res.tags.resolve_uuid(
        atom.value, exact=atom.op == "="),))


@_resolver("mime")
def _mime(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """MIME：``=`` 精确；前缀（顶层类型 / 含 ``/``）；否则**末段名称模式**。

    ``mime:video`` → 所有 ``video/*``（顶层类型 = 前缀）；
    ``mime:video/mp4`` → ``video/mp4`` 及更细子类型；
    ``mime:mp4`` → 末段等于 ``mp4``（``video/mp4`` / ``audio/mp4``）。
    """
    if atom.op == "=":
        return Leaf(MIME, ("exact", atom.value))
    value = atom.value.strip()
    if "/" in value or value.lower() in MIME_TOP_LEVELS:
        return Leaf(MIME, ("prefix", value))
    return Leaf(MIME, ("name", value))


@_resolver("file")
def _file(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """完整文件名（含扩展名）：精确 / 正则 / glob / 前缀（默认）。"""
    return Leaf(TEXT, ("original_name",
                       _text_mode(atom.value, atom.op, "prefix"), atom.value))


@_resolver("name")
def _name(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """旧键 ``name:<glob>``：``original_name`` 的 glob（保持原语义）。"""
    return Leaf(TEXT, ("original_name", "glob", atom.value))


@_resolver("stem")
def _stem(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """裁切 stem（生成列）：模式规则与 ``file:`` 相同。"""
    return Leaf(TEXT, ("stem",
                       _text_mode(atom.value, atom.op, "prefix"), atom.value))


@_resolver("ext")
def _ext(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """``ext:png`` ≡ ``file:*.png``（落到 ``ext`` 生成列，大小写无关）。"""
    if is_regex_literal(atom.value) or any(ch in atom.value for ch in "*?/"):
        raise ValueError(
            "`ext:` takes a plain extension only; use `file:` / `stem:` "
            "for glob or regex")
    suffix = "." + atom.value.strip().lstrip(".")
    return Leaf(TEXT, ("ext", "exact", suffix))


@_resolver("album")
def _album(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """相册（默认精确；``*``/``?`` = glob；``/…/`` = 正则）。"""
    value = atom.value.strip()
    titles = res.albums
    if is_regex_literal(value):
        pattern = compile_regex(value)
        hits = [str(album.uuid) for album in titles
                if pattern.search(str(album.title))]
    elif "*" in value or "?" in value:
        wanted = value.casefold()
        hits = [str(album.uuid) for album in titles
                if fnmatch.fnmatchcase(str(album.title).casefold(), wanted)]
    else:
        wanted = value.casefold()
        hits = [str(album.uuid) for album in titles
                if str(album.title).casefold() == wanted]
    return Leaf(ALBUM, (tuple(hits),))


@_resolver("album.uuid")
def _album_uuid(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """相册 uuid 前缀。"""
    wanted = atom.value.strip().lower()
    hits = [str(album.uuid) for album in res.albums
            if str(album.uuid).startswith(wanted)]
    return Leaf(ALBUM, (tuple(hits),))


@_resolver("uuid")
def _asset_uuid(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """资产 uuid：``=`` 精确 / 否则前缀。"""
    value = atom.value.strip().lower()
    if atom.op == "=":
        return Leaf(UUID_EXACT, (value,))
    return Leaf(UUID_PREFIX, (value,))


@_resolver("favorite")
def _favorite(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """收藏：布尔词 / 数值 / ``a..b`` 闭区间 / ``>=n`` 比较。"""
    text = atom.value.strip()
    lowered = text.lower()
    if lowered in _TRUE_WORDS:
        return Leaf(NUMBER, ("is_favorite", "eq", 1))
    if lowered in _FALSE_WORDS:
        return Leaf(NUMBER, ("is_favorite", "eq", 0))
    match = _RANGE.match(text)
    if match is not None:
        low, high = _number(match.group("low")), _number(match.group("high"))
        if low > high:
            raise ValueError(f"`favorite:` empty range: {atom.value!r}")
        return Leaf(NUMBER, ("is_favorite", "range", low, high))
    match = _COMPARE.match(text)
    if match is not None:
        operation = _COMPARE_OPS[match.group("op") or "="]
        return Leaf(NUMBER, ("is_favorite", operation, _number(match.group("value"))))
    raise ValueError(
        "`favorite:` wants true/false, a number, a range `a..b` or a "
        f"comparison `>=n`, got {atom.value!r}")


@_resolver("deleted")
def _deleted(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """软删：``true`` → 正向条件 + 放行软删（上下文）；``false`` → 正向条件。"""
    wanted = _bool_value("deleted", atom.value)
    if wanted and not negated:
        res.context.allow_deleted = True
    return Leaf(DELETED, (wanted,))


@_resolver("untagged")
def _untagged(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """无任何人手打的标签（软删标签与系统标签都不算）。"""
    return Leaf(UNTAGGED, (_bool_value("untagged", atom.value),))


@_resolver("hidden")
def _hidden(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """隐藏（唯一语法糖）：放行隐藏（上下文）+ 命中隐藏集（正向条件）。

    隐藏是**系统作用域**：``hidden:false`` / ``-hidden:true`` 在解析期就报错
    （见 ``dto/query_expr.py``）；这里再兜一层"被否定"的情况（例如
    ``-(tag:x OR hidden:true)``）。
    """
    if negated:
        raise ValueError("`hidden:true` cannot be negated (it is a scope, not a term)")
    res.context.allow_hidden = True
    return Leaf(HIDDEN, ())


@_resolver("group")
def _group(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """组：值是**组 uuid 前缀**（``=`` 精确）。

    组没有名字（不展示组、不落 title），所以这里不像 ``album:`` 那样按名字查 ——
    值直接就是 uuid 前缀，和 ``album.uuid:`` / ``uuid:`` 同一档。
    组的 uuid 可以从 ``dedupe.groups`` 的 ``group_uuid`` 拿到。
    """
    value = atom.value.strip().lower()
    if not value:
        raise ValueError("`group:` wants a group uuid (or its prefix)")
    mode = "exact" if atom.op == "=" else "prefix"
    return Leaf(GROUP, (mode, value))


@_resolver("grouped")
def _grouped(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """在（不）在任意组里：``grouped:true`` / ``grouped:false``。"""
    if _bool_value("grouped", atom.value):
        return Leaf(GROUP, ("any", None))
    return Leaf(GROUP, ("none", None))


@_resolver("size")
def _size(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """文件大小（字节；可带单位）。``size:>10mb`` / ``size:1kb..2kb``。"""
    return _numeric_node(
        "size", "file_size", atom.value.strip(), _size_bytes,
        range_re=_SIZE_RANGE, compare_re=_SIZE_COMPARE)


@_resolver("width")
def _width(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """像素宽：``width:>=1920`` / ``w:1920`` / ``width:1000..2000``。"""
    return _numeric_node("width", "width", atom.value.strip())


@_resolver("height")
def _height(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """像素高：``height:>=1080`` / ``h:1080``。"""
    return _numeric_node("height", "height", atom.value.strip())


@_resolver("dim")
def _dim(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """分辨率 ``宽x高``：两侧各自可比（``dim:1920x1080`` / ``dim:>=1000x>=1000``）。

    分隔符接受 ``x`` / ``X`` / ``×`` / ``*``；某一侧留空 = 那一侧不设限
    （``dim:1920x`` 只管宽）。两侧都留空 / 完全没有分隔符 → 报错（要 ``WxH``）。
    结果是两个 ``NUMBER`` 叶子的 ``And`` —— 与 ``width:`` + ``height:`` 同一条
    编译路径，不另立谓词。
    """
    text = atom.value.strip()
    parts = re.split(r"[xX×*]", text)
    if len(parts) != 2:
        raise ValueError(
            f"`dim:` wants `WxH` (a separator: x / × / *), got {text!r}")
    width_text, height_text = (part.strip() for part in parts)
    if not width_text and not height_text:
        raise ValueError(f"`dim:` needs at least one of W / H, got {text!r}")
    children: list[Node] = []
    if width_text:
        children.append(_numeric_node("dim", "width", width_text))
    if height_text:
        children.append(_numeric_node("dim", "height", height_text))
    return children[0] if len(children) == 1 else And(tuple(children))


@_resolver("city")
def _city(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """城市（旧键）：包含 / glob / 正则；``=`` 精确。"""
    return Leaf(TEXT, ("city",
                       _text_mode(atom.value, atom.op, "contains"), atom.value))


@_resolver("after")
def _after(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """拍摄时间下界（旧键）：``taken_at >= 值``。"""
    return Leaf(NUMBER, ("taken_at", "ge", atom.value))


@_resolver("before")
def _before(atom: Atom, res: _Resolution, negated: bool) -> Node:
    """拍摄时间上界（旧键）：``taken_at <= 值``。"""
    return Leaf(NUMBER, ("taken_at", "le", atom.value))


# =========================================================================== #
# cursor 编码（不透明串：键值列表的 base64 JSON）
# =========================================================================== #
def _encode_cursor(keys: tuple) -> str:
    """排序键值 → 不透明的 cursor 串。"""
    payload = json.dumps(list(keys), ensure_ascii=False, default=str)
    return base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")


def _decode_cursor(cursor: str) -> tuple:
    """不透明 cursor 串 → 排序键值；坏串报 ValueError（当 400 处理）。"""
    try:
        raw = base64.urlsafe_b64decode(str(cursor).encode("ascii"))
        values = json.loads(raw.decode("utf-8"))
    except Exception:
        raise ValueError(f"invalid cursor: {cursor!r}") from None
    if not isinstance(values, list):
        raise ValueError(f"invalid cursor: {cursor!r}")
    return tuple(values)


# =========================================================================== #
# 服务
# =========================================================================== #
class QueryService:
    """查询表达式 → 集合求值（只读）。"""

    def __init__(
            self,
            view_service: "ViewService",
            tag_service: "TagService",
    ) -> None:
        self._view = view_service
        self._tags = tag_service

    def describe(self, *, verbose: bool = False) -> str:
        base = "QueryService"
        if verbose:
            return (f"{base}(view={type(self._view).__name__},"
                    f" tags={type(self._tags).__name__})")
        return base

    # ------------------------------------------------------------------ #
    # 读
    # ------------------------------------------------------------------ #
    def run(
            self,
            text: str,
            *,
            offset: int = 0,
            limit: int = 100,
            cursor: Optional[str] = None,
    ) -> QueryPage:
        """对一行查询文本求值。

        ``cursor`` 给了就走 cursor 分页（忽略 ``offset``）；随机排序没有稳定
        顺序，cursor 被忽略、响应标记 ``pagination="offset"``。

        Raises:
            ValueError: 表达式非法（语法 / 未闭合引号与正则 / ``hidden:false`` /
                ``-hidden:true`` / 标签值非法 / ``favorite:`` 不是数值 / cursor 坏了 /
                ``groups:expand`` 与搜索条件同时出现）。调用方（Web / CLI）把它当 400。
        """
        prepared = self._prepare(text)
        asset_set = prepared.asset_set
        random_order = asset_set.is_random

        after = None
        if cursor and not random_order:
            after = _decode_cursor(cursor)

        items, total, keys = self._view.query_assets(
            prepared.condition,
            asset_set=asset_set,
            offset=offset,
            limit=limit,
            after=after,
        )
        next_cursor = (
            _encode_cursor(keys)
            if keys is not None and items and not random_order else None
        )
        return QueryPage(
            items=items,
            total=total,
            order_key=prepared.asset_set.order_key,
            expr=format_query(prepared.parsed),
            sort=tuple(term.to_text() for term in asset_set.terms),
            pagination="offset" if random_order else "cursor",
            next_cursor=next_cursor,
        )

    def neighbours(
            self,
            text: str,
            current_asset_uuid: object,
    ) -> tuple[Optional[object], Optional[object], int, int]:
        """查询集合内的上/下一张 + 位置（详情页翻页用，与 :meth:`run` 同口径）。"""
        prepared = self._prepare(text)
        if prepared.asset_set.is_random:
            return None, None, 0, 0
        return self._view.query_neighbours(
            prepared.condition,
            current_asset_uuid,
            asset_set=prepared.asset_set,
        )

    def visibility_for(self, text: str) -> Optional[AssetVisibility]:
        """一行查询文本对应的**集合可见性口径**（单张读与列表同源）。

        与 :meth:`run` 用同一套算法：``in:<相册>`` 的相册 scope +
        ``hidden:true`` / ``deleted:true`` / ``include-hidden:true`` 的放行。
        详情页按当前视图表达式读单张资产用它，否则会出现"列表里有、点开 404"。

        Raises:
            ValueError: 表达式本身非法（调用方决定是 400 还是退回默认）。
        """
        return self._prepare(text).asset_set.visibility

    # ------------------------------------------------------------------ #
    # 内部：语法树 + 消歧 + 集合定义（**唯一组装点**）
    # ------------------------------------------------------------------ #
    def _prepare(self, text: str) -> _Prepared:
        """一行文本 → 条件树 + AssetSet（可见性口径 + 排序链）。"""
        parsed = parse_query(text)
        resolution = _Resolution(self._tags, self._view)
        condition = resolution.tree(parsed.root)
        if parsed.include_hidden:
            # 旧写法 ``include-hidden:true``：只放行隐藏（不要求"被隐藏"），
            # 与 ``hidden:true`` 的"只看隐藏"不同 —— 见 dto/query_expr.py。
            resolution.context.allow_hidden = True
        extra = resolution.context.visibility()

        if parsed.album_scope:
            asset_set = self._view.album_set(parsed.album_scope, visibility=extra)
        else:
            asset_set = AssetSet().with_visibility(
                self._view.resolve_visibility(extra))

        if parsed.sort is not None:
            asset_set = asset_set.with_sort(parsed.sort)
        elif parsed.order_key is not None:
            asset_set = asset_set.with_order(parsed.order_key)

        # 组展开开关：**与排序正交** —— 它不改方向、不参与排序链，只是把"在组里
        # 的那部分资产"摊成连续块（块内顺序由 ``sort_order, asset_id`` 决定，块
        # 的排位由代表资产的排序键决定，所以与 ``order:`` / ``sort:`` 不冲突）。
        # 没写这一条 = 用相册自己的口径（scope 型虚拟相册 expand，物理相册 flat）。
        asset_set = asset_set.with_groups(parsed.groups)
        if condition is not None and asset_set.expands_groups:
            if parsed.groups == GROUPS_EXPAND:
                # 条件只能落在外层 WHERE 上，item 源没有它的位置（见
                # repositories/view.py::_read_source 的 expand 参数）——
                # **写出来**的 expand 与条件冲突时显式报错，不静默降级。
                raise ValueError(
                    "`groups:expand` cannot be combined with a search "
                    "condition: filters are always evaluated flat "
                    "(see docs/ALBUM_QUERY.md §12.1)")
            # 相册口径带来的 expand（scope 型虚拟相册）+ 条件：照旧平铺，
            # 与这一版之前的行为一致（"搜索永远 flat"，docs/SEARCH_SYNTAX.md）。
            asset_set = asset_set.with_groups(GROUPS_FLAT)
        return _Prepared(parsed=parsed, condition=condition, asset_set=asset_set)
