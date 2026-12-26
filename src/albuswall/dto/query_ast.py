#
"""查询表达式的**布尔 AST**（语法树 + 编译输入两种形态）。

两层节点，刻意分开
------------------
=================  ==========================================================
``Atom``           **语法层**：用户写的``key:value``（值还是原文，路径 / 名字
                   / uuid 都没查库）。只有解析器产出它。
``Leaf``           **语义层**：消歧之后的谓词（"这批 uuid"、"这个 MIME 前缀"），
                   编译器只认它。服务层把 ``Atom`` 翻成 ``Leaf``（查库消歧）。
=================  ==========================================================

结构层（``And`` / ``Or`` / ``Not``）两层共用 —— 消歧只发生在叶子上，不改形状。
所以 ``-tag:X`` 永远是 ``Not(Leaf(…))``：编译成 ``NOT EXISTS(子树)`` 是对整个
子树取反，绝不会退化成 ``tag_uuid != X``（那是"挂了别的标签也算"的另一个谓词）。

为什么要一层语义叶子：SQL 编译器因此不需要知道"标签路径怎么解析、相册名怎么
匹配"（那是标签域 / 相册域的事），服务层也不需要知道"LIKE 怎么转义"。
两边各自只见 :class:`Leaf` 的 ``kind`` + 参数 —— 加一种谓词只加一行注册。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final, Union

__all__ = [
    "ALBUM",
    "GROUP",
    "GROUP_MODES",
    "MIME_TOP_LEVELS",
    "DELETED",
    "HIDDEN",
    "KIND_TEXT_COLUMNS",
    "LEAF_KINDS",
    "MIME",
    "NUMBER",
    "TAG",
    "TEXT",
    "UNTAGGED",
    "UUID_EXACT",
    "UUID_PREFIX",
    "WORD",
    "And",
    "Atom",
    "Leaf",
    "Node",
    "Not",
    "Or",
    "RNode",
    "is_empty",
    "walk",
]

# --------------------------------------------------------------------------- #
# 语义叶子的 kind（编译器注册表的键；服务层与仓储层共用这一份常量）
# --------------------------------------------------------------------------- #

#: 资产绑定了这批标签 uuid 之一（子树 / 节点自身由服务层决定，这里只认集合）。
TAG: Final[str] = "tag"
#: 资产是这批相册 uuid 之一的成员。
ALBUM: Final[str] = "album"
#: 资产属于某个**组**：``(kind=GROUP, args=(mode, 值))``。
#: mode ∈ ``GROUP_MODES`` —— ``prefix`` / ``exact`` 按组 uuid 找，
#: ``any`` / ``none`` 是"在任意可见组里 / 不在任何组里"。组自身软删不算。
GROUP: Final[str] = "group"
#: 资产被用户隐藏（隐藏标签闭包）。
HIDDEN: Final[str] = "hidden"
#: 资产 uuid 前缀 / 精确。
UUID_PREFIX: Final[str] = "uuid_prefix"
UUID_EXACT: Final[str] = "uuid_exact"
#: 文本列匹配：``(kind=TEXT, args=(列, mode, 值))``；列名过白名单。
TEXT: Final[str] = "text"
#: MIME：``(kind=MIME, args=(mode, 值))``，mode ∈ prefix / name / exact。
MIME: Final[str] = "mime"
#: 数值列比较：``(kind=NUMBER, args=(列, cmp, 值…))``，列名过白名单。
NUMBER: Final[str] = "number"
#: 软删标志。
DELETED: Final[str] = "deleted"
#: 无任何人手打的标签（软删标签与系统标签都不算，
#: 见 ``repositories/utils/visibility.py::system_tag_uuids_sql``）。
UNTAGGED: Final[str] = "untagged"
#: 裸词全文（文件名 / 路径 / 城市 / 标签名四处子串）。
WORD: Final[str] = "word"

#: MIME 的**顶层类型**（IANA 注册表）：``mime:video`` 是"整个前缀"，不是"末段叫
#: video"。不在这个表里、又不含 ``/`` 的值按**末段名称模式**理解（``mime:mp4``）。
MIME_TOP_LEVELS: Final[frozenset[str]] = frozenset({
    "application", "audio", "chemical", "example", "font", "image",
    "message", "model", "multipart", "text", "video", "x-conference",
})

#: ``GROUP`` 的四种取法（白名单：编译器只认这四个）。
GROUP_MODES: Final[frozenset[str]] = frozenset({
    "prefix", "exact", "any", "none",
})

#: 全部叶子 kind（编译器必须各有实现）。
LEAF_KINDS: Final[frozenset[str]] = frozenset({
    TAG, ALBUM, GROUP, HIDDEN, UUID_PREFIX, UUID_EXACT, TEXT, MIME, NUMBER,
    DELETED, UNTAGGED, WORD,
})

#: ``TEXT`` / ``NUMBER`` 允许作用的列（**白名单**：列名只从这里来）。
KIND_TEXT_COLUMNS: Final[frozenset[str]] = frozenset({
    "original_name",   # file:
    "stem",            # stem:
    "ext",             # ext:（语法糖落到 file 上，实际走的是 original_name）
    "city",
    "taken_at",
    "mime_type",
})
KIND_NUMBER_COLUMNS: Final[frozenset[str]] = frozenset({
    "is_favorite",
    "file_size",     # size:（带单位：10mb / 500kb）
    "duration",
    "width",         # width: / dim:1920x1080
    "height",        # height: / dim:1920x1080
    "taken_at",      # ISO-8601 文本，字典序即时间序（after:/before: 用）
})


# --------------------------------------------------------------------------- #
# 节点
# --------------------------------------------------------------------------- #

@dataclass(frozen=True, slots=True)
class Atom:
    """语法层的 ``key op value``（值还是原文，未消歧）。"""

    key: str
    op: str          # ":" 或 "="
    value: str


@dataclass(frozen=True, slots=True)
class Leaf:
    """语义层的谓词：``kind`` + 参数元组（由服务层消歧后产出）。"""

    kind: str
    args: tuple = ()


@dataclass(frozen=True, slots=True)
class Not:
    child: "Node"


@dataclass(frozen=True, slots=True)
class And:
    children: tuple["Node", ...]


@dataclass(frozen=True, slots=True)
class Or:
    children: tuple["Node", ...]


Node = Union[Atom, Leaf, Not, And, Or]
#: 消歧之后的树（叶子里只剩 :class:`Leaf`）。
RNode = Union[Leaf, Not, And, Or]


# --------------------------------------------------------------------------- #
# 遍历
# --------------------------------------------------------------------------- #

def walk(node: Node):
    """深度优先产出树里的每个节点（先序）。"""
    yield node
    if isinstance(node, Not):
        yield from walk(node.child)
    elif isinstance(node, (And, Or)):
        for child in node.children:
            yield from walk(child)


def is_empty(node: "Node | None") -> bool:
    """``None`` 或空合取 = 什么条件都没有（= 命中全部）。"""
    if node is None:
        return True
    return isinstance(node, And) and not node.children
