#
"""查询表达式（**文本 DSL**）—— 搜索栏里那一行字，以及它解析出来的形状。

为什么有一层文本 DSL
--------------------
``docs/ALBUM_QUERY.md`` §7 说"搜索 = 同一个集合定义的即时求值，保存搜索 = 把它存成
虚拟相册"；``docs/SEARCH_SYNTAX.md`` 是完整语法。两种形态：

* **存储 / 规范形态** —— 相册的 ``query_spec``（期 2 落库）；
* **编辑形态** —— 用户在搜索框里敲的那一行字（本模块）。

本模块只做「文本 → 语法树」的**纯计算**：值还是原文（``tag:旅行`` 的那个路径没查
库、``album:旅行`` 的那个名字没查库），消歧在 ``service/query``，SQL 编译在
``repositories/utils/query_expr.py``。

语法（完整设计见 ``docs/SEARCH_SYNTAX.md``）
-------------------------------------------
::

    OrExpr     := AndExpr ( "OR" AndExpr )*
    AndExpr    := NotExpr ( "AND"? NotExpr )*          # 空格 = 隐式 AND
    NotExpr    := ( "NOT" | "-" )? Primary
    Primary    := "(" OrExpr ")" | Atom
    Atom       := Key ( ":" | "=" ) Value
    SortClause := "sort" ":" ["-"] Field [ ":" Dir ]   # 修饰符，不进布尔树

* 优先级 ``() > NOT/- > AND > OR``；关键字不分大小写；
* ``:`` = **集合语义**（标签：子树展开；MIME：前缀/末段），``=`` = **精确**（节点
  自身 / 精确值）；分隔符是**第一个** ``:``/``=``，值里可以再含 ``:``（``tag:a:b``）；
* 值含空格 / 以 ``-`` 开头 / 含括号 → 加双引号；
* 正则 ``/pattern/flags`` 只对"值本身是文本"的键有意义（``file:`` ``stem:``
  ``name:`` ``city:``），见 :data:`REGEX_KEYS`；``tag:`` 的 ``/`` 是**路径**锚点；
* ``sort:`` 是修饰符（不进布尔树，按出现顺序组成排序链），``in:`` / ``order:``
  是旧语法里的**集合口径 / 排序**写法（相册视图与 Web 搜索栏还在写），照旧解析；
* 不认识的 ``key:`` 前缀按**裸词**处理（别对用户的输入发火）；
* 语法糖与作用域（``hidden:true`` / ``include-hidden:true``）在服务层展开，见
  ``service/query/service.py``。

键表
----
===============  ==========================================================
``tag``          标签（``:`` 子树 / ``=`` 节点自身）；值含 ``/`` 是路径模式
``tag.uuid``     标签节点 uuid 前缀（天然唯一，消歧第三层）
``mime``         MIME（前缀 / 末段 / 精确）
``file``         完整文件名（``original_name``）
``stem``         裁切 stem（以最后一个 ``.`` 切分，``os.path.splitext`` 同口径）
``ext``          扩展名语法糖（``ext:png`` ≡ ``file:*.png``）
``album``        相册名（默认精确）；``album.uuid`` = 相册 uuid 前缀
``uuid``         资产 uuid 前缀 / 精确（``=``）
``group``        组 uuid 前缀 / 精确（``=``）；``group.uuid:`` 是同一个键
``grouped``      在（不）在任意组里：``true`` / ``false``
``size``         文件大小（字节；可带单位 ``500kb`` / ``10mb`` / ``1.5gb``）；
                 ``filesize:`` / ``file_size:`` 是同一个键
``width`` ``height``   像素宽 / 高（同为数值比较，``w:`` / ``h:`` 是别名）
``dim``          分辨率 ``1920x1080``（两侧各自可比：``dim:>=1000x>=1000``，
                 ``dim:1920x`` 只管宽）；``dimension:`` / ``dimensions:`` 别名
``favorite``     收藏（数值 / 范围 ``2..4`` / 比较 ``>=4``）；``fav:true`` 照旧
``deleted``      软删（``true`` / ``false``）
``untagged``     无任何人手打的标签（软删标签 / 系统标签都不算）
``hidden``       隐藏（唯一语法糖：``hidden:true``；``false`` / 否定都是语法错误）
``city`` ``after`` ``before`` ``name``   旧字段（保留，语义不变）
``sort`` ``in`` ``order`` ``include-hidden``   修饰符 / 旧口径（不进布尔树）
``groups``       修饰符：组展开开关（``expand`` / ``flat``）。**只管折叠、
                 不管方向** —— 块的排位由代表资产的排序键决定，所以它与
                 ``order:`` / ``sort:`` 正交，可以和四档排序随便搭
===============  ==========================================================
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Iterator, Optional

from albuswall.dto.asset_set import (
    GROUPS_EXPAND,
    GROUPS_FLAT,
    GROUPS_MODES,
    ORDER_KEYS,
    SORT_FIELDS,
    SortSpec,
    SortTerm,
)
from albuswall.dto.query_ast import And, Atom, Node, Not, Or

__all__ = [
    "KEY_ALIASES",
    "MODIFIER_KEYS",
    "REGEX_KEYS",
    "ParsedQuery",
    "describe_query",
    "format_query",
    "iter_atoms",
    "parse_query",
]

#: 值允许写成正则 ``/pattern/flags`` 的键（``tag:`` 的 ``/`` 是路径锚点，不是）。
REGEX_KEYS: Final[frozenset[str]] = frozenset({"file", "stem", "name", "city"})

#: 键名 → **规范键名**。别名只是写法（``fav`` = ``favorite``、``name`` = 旧
#: 的 glob 名）。不在表里的前缀按裸词处理。
KEY_ALIASES: Final[dict[str, str]] = {
    "tag": "tag",
    "tag.uuid": "tag.uuid",
    "mime": "mime",
    "file": "file",
    "stem": "stem",
    "ext": "ext",
    "name": "name",                 # 旧键：original_name 的 glob
    "album": "album",
    "album.uuid": "album.uuid",
    "uuid": "uuid",
    # --- 组（schema v2）：组没有名字，所以 group: 的值是**组 uuid 前缀** ---
    "group": "group",
    "group.uuid": "group",          # 与 album.uuid / tag.uuid 同形
    "grouped": "grouped",           # 在（不）在任意组里
    # --- 尺寸：文件大小 + 像素尺寸 ---
    "size": "size",
    "filesize": "size",
    "file_size": "size",
    "width": "width",
    "w": "width",
    "height": "height",
    "h": "height",
    "dim": "dim",
    "dimension": "dim",
    "dimensions": "dim",
    "favorite": "favorite",
    "fav": "favorite",              # 旧键
    "deleted": "deleted",
    "untagged": "untagged",
    "city": "city",
    "after": "after",
    "before": "before",
    "hidden": "hidden",
}

#: 修饰符 / 作用域键：**不进布尔树**（解析进 :class:`ParsedQuery` 的字段）。
MODIFIER_KEYS: Final[frozenset[str]] = frozenset({
    "sort", "in", "order", "include-hidden", "groups",
})

#: ``groups:`` 的取值 → :data:`~albuswall.dto.asset_set.GROUPS_MODES` 里的值。
#: 两种写法都在（``expand`` / ``flat`` 是术语，``true`` / ``false`` 是直觉），
#: 回写只写术语那一份（:func:`format_query`）。
_GROUPS_WORDS: Final[dict[str, str]] = {
    "expand": GROUPS_EXPAND,
    "flat": GROUPS_FLAT,
    "true": GROUPS_EXPAND,
    "on": GROUPS_EXPAND,
    "1": GROUPS_EXPAND,
    "yes": GROUPS_EXPAND,
    "false": GROUPS_FLAT,
    "off": GROUPS_FLAT,
    "0": GROUPS_FLAT,
    "no": GROUPS_FLAT,
}

#: 布尔词（大小写无关）。
_TRUE_WORDS: Final[frozenset[str]] = frozenset({"true", "1", "yes", "on"})
_FALSE_WORDS: Final[frozenset[str]] = frozenset({"false", "0", "no", "off"})


# =========================================================================== #
# 词法：扫描成 ``_Token``
# =========================================================================== #
@dataclass(frozen=True, slots=True)
class _Token:
    """一个词法单元。

    ``kind`` ∈ ``"("`` / ``")"`` / ``"atom"``（``key op value``）/ ``"word"``
    （裸词、关键字或带引号的词）。``neg`` = 词首有 ``-``。
    """

    kind: str
    text: str = ""          # word 的文本
    key: str = ""           # atom 的键（已小写）
    op: str = ""            # atom 的分隔符：":" 或 "="
    value: str = ""         # atom 的值（原文；引号已剥、正则保留 /…/）
    neg: bool = False
    quoted: bool = False    # word 是否来自引号（引号里的 OR / AND 不是关键字）

    def __str__(self) -> str:       # pragma: no cover - 诊断用
        return f"{self.key}{self.op}{self.value}" if self.kind == "atom" else self.text


def _scan(text: str) -> list[_Token]:
    """把一行文本切成词法单元（空白分隔 + 括号 + 引号 + 正则）。"""
    tokens: list[_Token] = []
    i, size = 0, len(text)
    while i < size:
        char = text[i]
        if char.isspace():
            i += 1
            continue
        if char in "()":
            tokens.append(_Token(kind=char, text=char))
            i += 1
            continue

        negate = False
        if char == "-":
            negate = True
            i += 1
            # ``-`` 后面直接跟空白 / 括号 / 结束 = 对「那个括号组」取反。
            if i >= size or text[i].isspace() or text[i] in "()":
                tokens.append(_Token(kind="word", text="", neg=True))
                continue

        # --- 读键：直到 ``:`` / ``=`` / 空白 / 括号 ---
        start = i
        key_chars: list[str] = []
        separator = ""
        quoted = False
        while i < size:
            char = text[i]
            if char.isspace() or char in "()":
                break
            if char == '"':
                end = text.find('"', i + 1)
                if end < 0:
                    raise ValueError("unterminated quote")
                key_chars.append(text[i + 1:end])
                quoted = True
                i = end + 1
                continue
            if char in ":=" and separator == "":
                separator = char
                i += 1
                break
            key_chars.append(char)
            i += 1

        if separator == "":
            # 裸词（或带引号的词）；引号里的内容不当关键字。
            tokens.append(_Token(
                kind="word", text="".join(key_chars), neg=negate, quoted=quoted))
            continue

        key = "".join(key_chars).strip().lower()
        # --- 读值 ---
        value, i = _scan_value(text, i, key)
        if value == "":
            raise ValueError(f"`{key}{separator}` needs a value")
        tokens.append(_Token(
            kind="atom", key=key, op=separator, value=value, neg=negate))
        if i <= start:                          # pragma: no cover - 死循环保险
            raise ValueError(f"cannot scan query at {start}")
    return tokens


def _scan_value(text: str, i: int, key: str) -> tuple[str, int]:
    """读一个值；返回 (原文, 新游标)。

    * 正则 ``/pattern/flags`` —— 只对 :data:`REGEX_KEYS`；
    * 引号：原样收进内容（可以含空白），引号本身剥掉；
    * 其余：读到空白 / 括号为止（值里可以再含 ``:``，如 ``tag:a:b``）。
    """
    size = len(text)
    if key in REGEX_KEYS and i < size and text[i] == "/":
        start = i
        i += 1
        while i < size:
            if text[i] == "\\":
                i += 2
                continue
            if text[i] == "/":
                i += 1
                break
            i += 1
        else:
            raise ValueError("unterminated regex (missing closing `/`)")
        while i < size and text[i].isalpha():        # flags
            i += 1
        return text[start:i], i

    out: list[str] = []
    while i < size:
        char = text[i]
        if char.isspace() or char in "()":
            break
        if char == '"':
            end = text.find('"', i + 1)
            if end < 0:
                raise ValueError("unterminated quote")
            out.append(text[i + 1:end])
            i = end + 1
            continue
        out.append(char)
        i += 1
    return "".join(out), i


# =========================================================================== #
# 语法：递归下降
# =========================================================================== #
@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """一行查询文本解析出来的东西（**语法形态**，还没查库）。

    Attributes:
        root: 布尔语法树的根；``None`` = 没有任何条件（命中全部）。
        sort: ``sort:`` 给出的排序链；``None`` = 用集合自己的默认排序。
        include_hidden: ``include-hidden:true``（旧写法）—— 只放行隐藏资产，**不**
            要求"被隐藏"。``hidden:true`` 由语法树上的 ``hidden`` 原子承载。
        album_scope: ``in:<uuid>``（旧写法）= 这个视图是哪个相册的集合口径。
        order_key: ``order:<key>``（旧写法）= 用哪一档默认排序键。
        groups: ``groups:expand`` / ``groups:flat`` = **组展开开关**（不进布尔树，
            也不改方向）。``None`` = 没写这一条 → 用相册自己的口径（scope 型
            虚拟相册是 expand，物理相册 / 回收站是 flat）。
    """

    root: Optional[Node] = None
    sort: Optional[SortSpec] = None
    include_hidden: bool = False
    album_scope: Optional[str] = None
    order_key: Optional[str] = None
    groups: Optional[str] = None


class _Parser:
    """递归下降解析器（``:``/``=`` 值、OR/AND/NOT、括号、修饰符）。"""

    def __init__(self, tokens: list[_Token]) -> None:
        self.tokens = tokens
        self.pos = 0
        self.terms: list[SortTerm] = []
        self.include_hidden = False
        self.album_scope: Optional[str] = None
        self.order_key: Optional[str] = None
        self.groups: Optional[str] = None

    # ---------------- 词法游标 ----------------
    def _peek(self) -> Optional[_Token]:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _take(self) -> _Token:
        token = self.tokens[self.pos]
        self.pos += 1
        return token

    def _at_word(self, *words: str) -> bool:
        token = self._peek()
        return (
            token is not None and token.kind == "word" and not token.quoted
            and token.text.lower() in words
        )

    # ---------------- 入口 ----------------
    def parse(self) -> ParsedQuery:
        root = self._parse_or()
        if self._peek() is not None:
            raise ValueError(f"unexpected `{self._peek()}` in query")
        if isinstance(root, And) and not root.children:
            root = None
        return ParsedQuery(
            root=root,
            sort=SortSpec(tuple(self.terms)) if self.terms else None,
            include_hidden=self.include_hidden,
            album_scope=self.album_scope,
            order_key=self.order_key,
            groups=self.groups,
        )

    # ---------------- 布尔层 ----------------
    def _parse_or(self) -> Node:
        items = [self._parse_and()]
        while self._at_word("or"):
            self._take()
            nxt = self._peek()
            if nxt is None or nxt.kind == ")":
                raise ValueError("`OR` must be followed by a term")
            items.append(self._parse_and())
        return items[0] if len(items) == 1 else Or(tuple(items))

    def _parse_and(self) -> Node:
        items: list[Node] = []
        while True:
            token = self._peek()
            if token is None or token.kind == ")":
                break
            if self._at_word("or"):
                break
            if self._at_word("and"):
                self._take()
                nxt = self._peek()
                if nxt is None or nxt.kind == ")" or (
                        nxt.kind == "word" and not nxt.quoted
                        and nxt.text.lower() == "or"):
                    raise ValueError("`AND` must be followed by a term")
                continue
            node = self._parse_not()
            if node is not None:
                items.append(node)
        return items[0] if len(items) == 1 else And(tuple(items))

    def _parse_not(self) -> Optional[Node]:
        token = self._peek()
        if token is not None and token.neg:
            self._take()
            if token.kind == "atom":
                return self._atom(token, negated=True)
            if token.kind == "word" and token.text == "":
                return Not(self._parse_primary())       # ``-( … )``
            return Not(Atom(key="word", op="", value=token.text))
        if self._at_word("not"):
            self._take()
            node = self._parse_not()
            if node is None:
                raise ValueError("`NOT` must precede a term")
            return Not(node)
        return self._parse_primary()

    def _parse_primary(self) -> Node:
        token = self._peek()
        if token is None:
            raise ValueError("query ends where a term was expected")
        if token.kind == "(":
            self._take()
            node = self._parse_or()
            closing = self._peek()
            if closing is None or closing.kind != ")":
                raise ValueError("unbalanced `(` in query")
            self._take()
            return node
        if token.kind == ")":
            raise ValueError("unexpected `)` in query")
        self._take()
        if token.kind == "word":
            if not token.quoted and token.text.lower() in ("or", "and", "not"):
                raise ValueError(f"`{token.text}` cannot start a term")
            return Atom(key="word", op="", value=token.text)
        return self._atom(token, negated=token.neg)

    # ---------------- 原子 ----------------
    def _atom(self, token: _Token, *, negated: bool = False) -> Optional[Node]:
        """一个 ``key op value`` 原子 → 节点（修饰符返回 ``None``：不进布尔树）。"""
        key = token.key

        # 修饰符 / 作用域：不进布尔树。
        if key == "sort":
            if negated:
                raise ValueError("cannot negate `sort:`")
            self.terms.extend(_parse_sort_term(token.value))
            return None
        if key == "in":
            if negated:
                raise ValueError("cannot negate `in:`")
            self.album_scope = _parse_album_scope(token.value, self.album_scope)
            return None
        if key == "order":
            if negated:
                raise ValueError("cannot negate `order:`")
            if token.value not in ORDER_KEYS:
                raise ValueError(
                    f"unsupported order {token.value!r}; known: {sorted(ORDER_KEYS)}")
            self.order_key = token.value
            return None
        if key == "groups":
            # 组展开开关：与 `order:` 一样是**视图口径**，不进布尔树；后写的赢。
            if negated:
                raise ValueError("cannot negate `groups:`")
            self.groups = _parse_groups_mode(token.value)
            return None
        if key == "include-hidden":
            wanted = _bool_word("include-hidden", token.value)
            self.include_hidden = (not wanted) if negated else wanted
            return None

        if key not in KEY_ALIASES:
            # 不认识的 ``key:`` 前缀：当裸词，原样交上去（不报错）。
            node: Optional[Node] = Atom(
                key="word", op="", value=f"{key}{token.op}{token.value}")
        elif KEY_ALIASES[key] == "hidden":
            # 隐藏是系统作用域：只接受 ``hidden:true``（否定 / false 都是语法错误）。
            if token.op != ":" or negated:
                raise ValueError(
                    "`hidden:` accepts only `hidden:true` (cannot be negated)")
            if token.value.strip().lower() not in _TRUE_WORDS:
                raise ValueError("`hidden:` accepts only `hidden:true`")
            node = Atom(key="hidden", op=":", value="true")
        else:
            node = Atom(key=KEY_ALIASES[key], op=token.op, value=token.value)
        return Not(node) if negated else node


def _bool_word(key: str, value: str) -> bool:
    """``true`` / ``false`` 一类的写法；别的值报 ValueError。"""
    text = str(value).strip().lower()
    if text in _TRUE_WORDS:
        return True
    if text in _FALSE_WORDS:
        return False
    raise ValueError(f"`{key}:` wants true/false, got {value!r}")


def _parse_groups_mode(value: str) -> str:
    """``groups:`` 的值 → ``"expand"`` / ``"flat"``（:data:`_GROUPS_WORDS`）。

    只接受那两种术语 + 直觉写法（``true`` / ``false``）；别的值报错，**不**默认
    成任何一边 —— 拼错的开关静默失效比报错更难查。
    """
    text = str(value).strip().lower()
    mode = _GROUPS_WORDS.get(text)
    if mode is None:
        raise ValueError(
            f"`groups:` wants one of {sorted(GROUPS_MODES)} "
            f"(or true/false), got {value!r}")
    return mode


def _parse_sort_term(value: str) -> tuple[SortTerm, ...]:
    """``sort:`` 的值 → 一个 :class:`SortTerm`（``-field`` / ``field`` / ``field:desc``）。"""
    text = value.strip()
    descending = text.startswith("-")
    if descending:
        text = text[1:]
    field_part, _, direction = text.partition(":")
    if direction:
        wanted = direction.strip().lower()
        if wanted not in ("asc", "desc"):
            raise ValueError(f"sort direction must be asc/desc, got {direction!r}")
        if descending and wanted == "asc":
            raise ValueError("sort direction conflict: `-field:asc`")
        descending = descending or wanted == "desc"
    canonical = SORT_FIELDS.get(field_part.strip().lower())
    if canonical is None:
        raise ValueError(
            f"unsupported sort field {field_part!r}; known: {sorted(SORT_FIELDS)}")
    return (SortTerm(field=canonical, descending=descending),)


def _parse_album_scope(value: str, current: Optional[str]) -> str:
    """``in:<uuid>``：规范化 uuid（大写化）；一个查询只能有一个相册口径。"""
    from uuid import UUID

    if current is not None:
        raise ValueError("`in:` appears twice: one query is one set")
    try:
        return str(UUID(value.strip()))
    except (ValueError, AttributeError, TypeError):
        raise ValueError(f"`in:` wants an album uuid, got {value!r}") from None


def parse_query(text: str) -> ParsedQuery:
    """把一行查询文本解析成 :class:`ParsedQuery`。

    Raises:
        ValueError: 语法错误（引号 / 正则未闭合、括号不配对、``hidden:false``、
            ``-hidden:true``、``sort:`` 方向冲突 / 字段不认识、``in:`` 重复或不
            是 uuid、``order:`` 不认识、已知键值为空）。
    """
    return _Parser(_scan(str(text or ""))).parse()


# =========================================================================== #
# 回写（与 parse_query 互逆）
# =========================================================================== #
def format_query(parsed: ParsedQuery) -> str:
    """把 :class:`ParsedQuery` 回写成一行文本（与 :func:`parse_query` 互逆）。

    用途：命令模式编辑框回显、把"相册视图的规则"显示给用户看。
    """
    parts: list[str] = []
    if parsed.album_scope:
        parts.append(f"in:{parsed.album_scope}")
    if parsed.root is not None:
        parts.append(_format_node(parsed.root))
    if parsed.order_key:
        parts.append(f"order:{parsed.order_key}")
    if parsed.groups:
        # 折叠开关与排序并列写：它不改方向，只决定"要不要摊成块"。
        parts.append(f"groups:{parsed.groups}")
    if parsed.sort is not None and parsed.sort.terms:
        parts.append(parsed.sort.to_text())
    if parsed.include_hidden:
        parts.append("include-hidden:true")
    return " ".join(part for part in parts if part)


def _format_node(node: Node) -> str:
    """一个 AST 节点 → 文本（只在优先级需要时加括号）。"""
    if isinstance(node, Atom):
        if node.key == "word":
            return _quote_word(node.value)
        return f"{node.key}{node.op}{_quote_value(node.value)}"
    if isinstance(node, Not):
        inner = _format_node(node.child)
        if isinstance(node.child, (And, Or)):
            return f"-({inner})"
        return f"-{inner}"
    if isinstance(node, And):
        pieces = []
        for child in node.children:
            text = _format_node(child)
            if isinstance(child, Or):
                text = f"({text})"
            pieces.append(text)
        return " ".join(pieces)
    return " OR ".join(_format_node(child) for child in node.children)


def _quote_value(value: str) -> str:
    """值含空白 / 以 ``-`` 开头 / 含括号 → 加双引号（回写后再解析能原样回来）。"""
    if value == "" or any(char.isspace() or char in '()"' for char in value) \
            or value.startswith("-"):
        return '"' + value.replace('"', '\\"') + '"'
    return value


def _quote_word(word: str) -> str:
    """裸词的引号规则（``OR`` / ``AND`` / ``NOT`` 之类关键字必须引号）。"""
    if word.lower() in ("or", "and", "not") or word in ("", "-"):
        return f'"{word}"'
    return _quote_value(word)


def describe_query(parsed: ParsedQuery) -> str:
    """诊断用一行：``terms=3; sort=-created file; hidden=yes``。"""
    def _count(node) -> int:
        if node is None:
            return 0
        if isinstance(node, (And, Or)):
            return sum(_count(child) for child in node.children)
        if isinstance(node, Not):
            return _count(node.child)
        return 1

    sort = (
        " ".join(term.to_text() for term in parsed.sort.terms)
        if parsed.sort is not None else "-"
    )
    return (f"terms={_count(parsed.root)}; sort={sort}; "
            f"groups={parsed.groups or '-'}; "
            f"include_hidden={parsed.include_hidden}")


def iter_atoms(node: Optional[Node]) -> Iterator[Atom]:
    """深度优先产出树里的每个 :class:`Atom`（服务层扫描隐藏/软删用）。"""
    if node is None:
        return
    if isinstance(node, Atom):
        yield node
    elif isinstance(node, Not):
        yield from iter_atoms(node.child)
    elif isinstance(node, (And, Or)):
        for child in node.children:
            yield from iter_atoms(child)
