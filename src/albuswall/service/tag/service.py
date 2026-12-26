#
"""``TagService`` —— 标签树的生命周期（树结构 / 路径 / 搜索 / 软删恢复）。

职责
----
把 ``TagRepository`` 的**歧义返回值**翻译成显式异常与结构化结果，让 presenter
只做 ``try/except``，不需要了解仓储层"0 行代表什么"的内部约定。

孤儿策略（``list_tree``）
------------------------
父链指向软删标签的子树：

* ``"hide"``（默认）—— 整棵子树不返回；
* ``"promote"``     —— 上提到根；
* 需要单独修的时候用 :meth:`list_orphans`。

restore 语义
------------
不要求父链可见，但用 ``RestoreResult.parent_visible=False`` 告诉调用方
"已恢复但仍是孤儿"；唯一冲突 → :class:`TagRestoreConflict`；已可见（幂等）
→ 返回 tag 且 ``parent_visible=True``；不存在 → :class:`TagNotFound`。

delete 语义
-----------
``cascade=False``（默认）有子标签就抛 :class:`TagHasChildren`；
``cascade=True`` 递归软删整棵子树（仓储层不级联，必须由本层展开，否则孙节点
会挂在软删父下变成孤儿）。已软删的标签 ``get_tag`` 返回 ``None`` → 幂等
表现为 :class:`TagNotFound`。

信号
----
写成功之后发 :attr:`tags_changed`（契约 ``cb(sender: TagService, *,
tag_uuid: str, kind: str)``，``kind`` 取 ``created`` / ``renamed`` /
``updated`` / ``moved`` / ``deleted`` / ``restored``），只带 uuid 与事实，
不带快照 —— 订阅方（标签栏 presenter）自己重读列表，界面与命令行改出来的
标签树因此总能对齐。

别名（``tag_aliases``）不在本模块
---------------------------------
别名是"路径解析的跳转"，不是标签本身：见 :mod:`albuswall.service.tag.aliases`。
本服务的 ``ensure_path`` 只按**规范标签**建链，不创建别名。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Optional
from uuid import UUID

from albuswall.common.constants.tags import PROTECTED_TAG_UUIDS
from albuswall.dto.sentinel import UNSET, PatchField
from albuswall.dto.tag.command import TagCreate, TagUpdate
from albuswall.dto.tag.query import Tag, TagMatch, TagTreeNode, TagWithStats
from albuswall.dto.utils import UUIDLike, normalize_tag_name, to_uuid
from albuswall.log import getLogger
from albuswall.repositories.utils.types import UuidKeyed
from albuswall.service.shared import Described, emit_quietly
from albuswall.utils.signals import SignalDescriptor

from .errors import (
    TagCycle,
    TagError,
    TagHasChildren,
    TagMoveConflict,
    TagNameConflict,
    TagNotFound,
    TagParentNotFound,
    TagProtected,
    TagRestoreConflict,
)
from .resolve import TagResolver

_logger = getLogger(__name__)

if TYPE_CHECKING:  # 只为类型标注；运行时鸭子类型，避免装配顺序依赖
    from albuswall.repositories.tag import TagRepository

__all__ = ["RestoreResult", "TagService"]


@dataclass(frozen=True, slots=True)
class RestoreResult:
    """``restore`` 的结构化结果（仅本服务生产与消费，不外流）。

    ``parent_visible=False`` 表示"已恢复但父链仍软删，当前是孤儿"。
    """

    tag: Optional[Tag]
    parent_visible: bool


class TagService(Described):
    """标签业务服务。

    孤儿策略（list_tree）：
        · "hide"（默认）：父链软删的子标签及其子树不进入返回结果；
        · "promote"：父链软删的子标签上提到根；
        · 用 list_orphans() 单独查询孤儿，供 UI 修复。

    restore 语义：
        · 不要求父链可见，但返回 RestoreResult.parent_visible=False
          告知调用方"已恢复但仍是孤儿"；
        · 唯一冲突 → TagRestoreConflict；
        · 已可见（幂等）→ 返回 tag，parent_visible=True；
        · 不存在 → TagNotFound。

    delete 语义：
        · cascade=False（默认）：有子标签时抛 TagHasChildren；
        · cascade=True：先软删所有子标签（仅直接子，不递归——
          list_tags 是扁平的，递归需要 service 自己展开，见下）；
        · 幂等：已软删的标签 get_tag 返回 None → TagNotFound。
    """

    #: 标签树变更（类属性 → ``SignalDescriptor``，lazy 且实例间共享）。
    #: 契约：``cb(sender: TagService, *, tag_uuid: str, kind: str)``
    tags_changed = SignalDescriptor("tags_changed")

    def __init__(self, repo: "TagRepository"):
        self._repo = repo

    # ---------------------------------------------------------------- #
    # 信号
    # ---------------------------------------------------------------- #
    def _emit(self, tag_uuid: object, kind: str) -> None:
        """广播 :attr:`tags_changed`；订阅方异常不影响已完成的写。

        顺带留一条 INFO：这个服务以前**一条日志都没有**，于是「谁把哪个标签
        改名 / 删掉 / 挪走了」在任何级别都查不到 —— 只有成功路径走到这里，
        所以它就是写动词的共同日志点（uuid + 事件名，与信号同一套词）。
        """
        _logger.info("tag %s: uuid=%s", kind, tag_uuid)
        emit_quietly(
            self.tags_changed, self,
            tag_uuid=str(tag_uuid or ""), kind=kind,
        )

    def _describe_fields(self, *, verbose: bool):
        # 标签服务没有可变状态；verbose 时列出被注入的仓储（排障用）。
        if verbose:
            yield f"repo={type(self._repo).__name__}"

    # ---------------------------------------------------------------- #
    # 读
    # ---------------------------------------------------------------- #

    def get(self, uuid: UUIDLike) -> Tag:
        tag = self._repo.get_tag(uuid)
        if tag is None:
            raise TagNotFound(str(uuid))
        return tag

    def list_all(self) -> list[Tag]:
        return self._repo.list_tags()

    def resolver(self) -> "TagResolver":
        """一次查询用的标签索引（标签树 + 别名，查一次库建好）。

        查询表达式（``tag:`` / ``tag.uuid:``）的消歧全部走它：名称 / 路径 /
        后缀路径 / uuid 前缀 → uuid 集合。一条查询多次解析共用一份索引，
        不再每次 ``resolve_path`` 都拉一遍全量标签。
        """
        return TagResolver(self._repo.list_tags(), self._repo.list_aliases())

    def list_with_stats(
            self, *, include_subtree: bool = False
    ) -> list[TagWithStats]:
        """全量可见标签 + 统计。一次 count_assets_bulk + 内存分组，无 N+1。"""
        tags = self._repo.list_tags()
        if not tags:
            return []

        # repo 返回 {canonical uuid str: count}（UuidKeyed），用 str(t.uuid) 取值
        counts = self._repo.count_assets_bulk([t.uuid for t in tags])

        children_map: dict[UUID, list[Tag]] = defaultdict(list)
        for t in tags:
            if t.parent_uuid is not None:
                children_map[t.parent_uuid].append(t)

        result: list[TagWithStats] = []
        for t in tags:
            own = counts.get(str(t.uuid), 0)
            child_count = len(children_map.get(t.uuid, ()))
            subtree = (
                self._subtree_asset_count(t.uuid, children_map, counts)
                if include_subtree else 0
            )
            result.append(TagWithStats(
                tag=t,
                asset_count=own,
                child_count=child_count,
                subtree_asset_count=subtree,
            ))
        return result

    def list_tree(
            self,
            *,
            orphan_policy: Literal["hide", "promote"] = "hide",
    ) -> list[TagTreeNode]:
        """构建可见树。

        父链在 repo 层如实返回（含软删父的 uuid），本方法根据
        orphan_policy 决定这些子树是否展示，把决策收口在 service。
        """
        if orphan_policy not in ("hide", "promote"):
            raise ValueError(f"unsupported orphan_policy: {orphan_policy!r}")

        tags = self._repo.list_tags()
        if not tags:
            return []

        by_uuid = {t.uuid: t for t in tags}
        children_map: dict[Optional[UUID], list[Tag]] = defaultdict(list)

        for t in tags:
            parent = t.parent_uuid
            if parent is not None and parent not in by_uuid:
                if orphan_policy == "hide":
                    continue
                parent = None  # promote
            children_map[parent].append(t)

        def _make(tag: Tag, depth: int, path: tuple[str, ...]) -> TagTreeNode:
            label = tag.display_name or tag.name
            kids = tuple(
                _make(k, depth + 1, path + (label,))
                for k in children_map.get(tag.uuid, ())
            )
            return TagTreeNode(tag=tag, children=kids, depth=depth, path=path)

        # children_map[None] 已按 repo 的 (sort_order, id) 顺序排好
        return [_make(r, 0, ()) for r in children_map.get(None, ())]

    def list_orphans(self) -> list[Tag]:
        """可见标签中「父链指向软删标签」的那些，供 UI 修复 / 提示。"""
        tags = self._repo.list_tags()
        visible = {t.uuid for t in tags}
        return [
            t for t in tags
            if t.parent_uuid is not None and t.parent_uuid not in visible
        ]

    def ancestors(self, tag_uuid: UUIDLike) -> list[Tag]:
        """从根到父的祖先链（不含自身）。父链上有软删 / 脏环就截断。"""
        tag = self._repo.get_tag(tag_uuid)
        if tag is None:
            raise TagNotFound(str(tag_uuid))

        by_uuid = {t.uuid: t for t in self._repo.list_tags()}
        chain: list[Tag] = []
        seen: set[UUID] = set()
        cur = tag.parent_uuid
        while cur is not None and cur in by_uuid and cur not in seen:
            seen.add(cur)
            ancestor = by_uuid[cur]
            chain.append(ancestor)
            cur = ancestor.parent_uuid
        return list(reversed(chain))

    def path_label(self, tag_uuid: UUIDLike) -> str:
        """标签的完整展示路径（``旅行/日本/京都``）；脏环安全。"""
        by_uuid = {t.uuid: t for t in self._repo.list_tags()}
        return self._path_string(to_uuid(tag_uuid), by_uuid)

    def search(
            self,
            keyword: str,
            *,
            album_uuid: Optional[UUIDLike] = None,
            scope: str = "active",
            limit: int = 20,
    ) -> list[TagMatch]:
        """按名称模糊搜索标签，并带上作用域内的资产数与完整路径。

        ``album_uuid`` 非空时只统计该物理相册内的资产；为空时按虚拟相册
        ``scope``（``active`` / ``deleted``）统计。搜索结果只含作用域内
        至少有一张资产的标签 —— 这样 UI 直接拿来做「当前相册标签过滤」
        不会出现「点了却筛出空相册」的选项。
        """
        keyword = keyword.strip()
        if not keyword:
            return []

        rows = self._repo.search_tags(
            keyword,
            album_uuid=album_uuid,
            scope=scope,
            limit=limit,
        )
        if not rows:
            return []

        by_uuid = {t.uuid: t for t in self._repo.list_tags()}
        return [
            TagMatch(
                tag=tag,
                asset_count=count,
                path=self._path_string(tag.uuid, by_uuid),
            )
            for tag, count in rows
        ]

    def subtree_uuids(self, tag_uuid: UUIDLike) -> list[UUID]:
        """标签自己 + 它的**全部子孙**的 uuid（深度不限，环有 seen 兜住）。

        这是「筛标签 = 筛子树」那段语义的实现（``docs/TAG_STRUCTURE.md`` §2.2），
        标签内资产列表与查询表达式（``tag:`` / ``-tag:``）共用它。
        """
        root = to_uuid(tag_uuid)
        children_map: dict[UUID, list[UUID]] = defaultdict(list)
        for tag in self._repo.list_tags():
            if tag.parent_uuid is not None:
                children_map[tag.parent_uuid].append(tag.uuid)

        subtree: list[UUID] = [root]
        seen: set[UUID] = {root}
        stack: list[UUID] = [root]
        while stack:
            cur = stack.pop()
            for child in children_map.get(cur, ()):
                if child in seen:
                    continue
                seen.add(child)
                subtree.append(child)
                stack.append(child)
        return subtree

    def resolve_path(self, path: str) -> Optional[UUID]:
        """把 ``父/子`` 路径**只读地**解析成标签 uuid；不存在返回 ``None``。

        与 :meth:`ensure_path` 的区别：**不建标签**。查询表达式里的 ``tag:`` 用它 ——
        用户敲错一个路径应该是"这个条件一个都不命中"，而不是偷偷建出一棵新子树。

        每一段按 ``name`` **或** ``display_name`` 匹配（都过 ``normalize_tag_name``）：
        界面上的标签路径是**展示名**拼的（``docs/TAG_STRUCTURE.md`` §2.1），
        而系统标签的 name 是 ASCII（``__system__/duplicate`` 展示成「系统/重复」）——
        两种写法都该能解析。
        """
        parts = [
            part.strip()
            for part in str(path or "").replace("\\", "/").split("/")
            if part.strip()
        ]
        if not parts:
            return None

        children: dict[Optional[UUID], list[Tag]] = defaultdict(list)
        for tag in self._repo.list_tags():
            children[tag.parent_uuid].append(tag)

        parent: Optional[UUID] = None
        for part in parts:
            wanted = normalize_tag_name(part)
            match = next(
                (t for t in children.get(parent, ()) if wanted in (
                    normalize_tag_name(t.name),
                    normalize_tag_name(t.display_name or ""),
                )),
                None,
            )
            if match is None:
                return None
            parent = match.uuid
        return parent

    def asset_uuids(
            self,
            tag_uuid: UUIDLike,
            *,
            scope: str = "active",
            include_descendants: bool = True,
    ) -> list[UUID]:
        """标签内资产 uuid（按相册同源排序规则）。

        ``include_descendants=True``（默认）时把整棵子树并进来：
        父标签可能没有直接绑定资产，但点父标签过滤时用户期望看到
        整条分支的图，而不是空相册。
        """
        root = to_uuid(tag_uuid)
        if not include_descendants:
            return self._repo.list_asset_uuids_by_tag(root, scope=scope)
        return self._repo.list_asset_uuids_by_tags(
            self.subtree_uuids(root), scope=scope)

    @staticmethod
    def _path_string(
            tag_uuid: UUID,
            by_uuid: dict[UUID, Tag],
    ) -> str:
        parts: list[str] = []
        seen: set[UUID] = set()
        cur: Optional[Tag] = by_uuid.get(tag_uuid)
        while cur is not None and cur.uuid not in seen:
            seen.add(cur.uuid)
            parts.append(cur.display_name or cur.name)
            parent = cur.parent_uuid
            cur = by_uuid.get(parent) if parent is not None else None
        return "/".join(reversed(parts))

    # ---------------------------------------------------------------- #
    # 写
    # ---------------------------------------------------------------- #

    def ensure_path(self, path: str) -> UUID:
        """按 ``parent/child`` 路径创建（或复用）标签链，返回最深标签 uuid。

        每一段先按「同层同名」查已有标签：命中就复用，未命中才创建。
        这样用户在打标框里输入 ``旅行/日本`` 时，重复输入不会报重名，
        也不会产生重复子树。空路径抛 :class:`TagError`。
        """
        parts = [
            part.strip()
            for part in path.replace("\\", "/").split("/")
            if part.strip()
        ]
        if not parts:
            raise TagError("tag name is empty")

        parent: Optional[UUID] = None
        for part in parts:
            existing = self._repo.find_by_name(parent, part)
            parent = (
                existing if existing is not None
                else self.create(part, parent)
            )
        if parent is None:  # pragma: no cover - parts 非空保证不可达
            raise TagError("tag name is empty")
        return parent

    def create(
            self,
            name: str,
            parent_uuid: Optional[UUIDLike] = None,
            *,
            display_name: Optional[str] = None,
            description: Optional[str] = None,
            sort_order: int = 0,
    ) -> UUID:
        name = name.strip()
        if not name:
            raise TagError("tag name is empty")

        parent = None if parent_uuid is None else to_uuid(parent_uuid)
        if parent is not None and not self._repo.exists(parent):
            raise TagParentNotFound(str(parent))

        existing = self._repo.find_by_name(parent, name)
        if existing is not None:
            raise TagNameConflict(name, existing)

        new_uuid = self._repo.create(TagCreate(
            name=name,
            display_name=display_name if display_name is not None else name,
            description=description,
            sort_order=sort_order,
            parent_uuid=parent,
        ))
        if new_uuid is None:
            # 并发兜底：查完到写之间有别人抢先建了同名标签
            raise TagNameConflict(name)
        self._emit(new_uuid, "created")
        return new_uuid

    def rename(self, tag_uuid: UUIDLike, new_name: str) -> None:
        """改标签名。

        ``display_name`` 是界面上显示的标签（树 / chip / 搜索建议都取它，取不到才
        退回 ``name``），而 :meth:`create` 把它设成了建标签时的名字。只改 ``name``
        的话，**界面上的名字一动不动** —— 于是 ``rename`` 看上去什么都没发生
        （自己起的自定义显示名除外：那种情况保留，不许被改名冲掉）。
        """
        new_name = new_name.strip()
        if not new_name:
            raise TagError("tag name is empty")

        tag = self._repo.get_tag(tag_uuid)
        if tag is None:
            raise TagNotFound(str(tag_uuid))

        existing = self._repo.find_by_name(tag.parent_uuid, new_name)
        if existing is not None and existing != tag.uuid:
            raise TagNameConflict(new_name, existing)

        # 显示名还是「跟着原名」的时候（建标签时的默认值 / 压根没设），跟着一起改；
        # 用户自己设过显示名的（与原名不同）就留着不动。
        display = (tag.display_name or "").strip()
        follows_name = display in ("", (tag.name or "").strip())
        patch = TagUpdate(
            name=new_name,
            display_name=new_name if follows_name else UNSET,
        )
        if not self._repo.update(tag_uuid, patch):
            raise TagNotFound(str(tag_uuid))
        self._emit(tag.uuid, "renamed")

    def update(
            self,
            tag_uuid: UUIDLike,
            *,
            display_name: PatchField[str] = UNSET,
            description: PatchField[str] = UNSET,
            sort_order: PatchField[int] = UNSET,
    ) -> None:
        """非名字字段的 PATCH。改名走 rename（要检查重名）。

        字段的三态（``UNSET`` / ``None`` / 具体值）原样透传给 :class:`TagUpdate`。
        """
        patch = TagUpdate(
            display_name=display_name,
            description=description,
            sort_order=sort_order,
        )
        if patch.is_empty():
            return
        if not self._repo.update(tag_uuid, patch):
            raise TagNotFound(str(tag_uuid))
        self._emit(tag_uuid, "updated")

    @staticmethod
    def _ensure_not_protected(tag_uuid: UUID, operation: str) -> None:
        """系统标签（``PROTECTED_TAG_UUIDS``）不许删、不许移动 —— 改名允许。

        四个焊死的标签：总根下的 ``hidden``、系统根 ``__system__`` 与它的
        ``duplicate`` / ``keep``（``common/constants/tags.py``）。身份按 uuid，
        所以拦截只看 uuid，不看名字 —— 用户改了展示名也拦得住。
        """
        if tag_uuid in PROTECTED_TAG_UUIDS:
            raise TagProtected(str(tag_uuid), operation)

    def move(
            self,
            tag_uuid: UUIDLike,
            new_parent_uuid: Optional[UUIDLike],
    ) -> None:
        tag = to_uuid(tag_uuid)
        self._ensure_not_protected(tag, "move")
        new_parent = (
            None if new_parent_uuid is None else to_uuid(new_parent_uuid)
        )
        if new_parent == tag:
            raise TagCycle(str(tag), str(new_parent))

        if new_parent is not None and not self._repo.exists(new_parent):
            raise TagParentNotFound(str(new_parent))

        # 跨层环：沿新父向上追溯。list_tags 只给可见标签，
        # 所以父链软删就会截断——这已经是孤儿，不是环，无需报错。
        if new_parent is not None:
            parent_of = {t.uuid: t.parent_uuid for t in self._repo.list_tags()}
            cur: Optional[UUID] = new_parent
            seen: set[UUID] = set()
            while cur is not None:
                if cur == tag:
                    raise TagCycle(str(tag), str(new_parent))
                if cur in seen:
                    # 已有脏环，拒绝操作
                    raise TagCycle(str(tag), str(new_parent))
                seen.add(cur)
                cur = parent_of.get(cur)

        if not self._repo.move(tag, new_parent):
            # 已校验过 tag 存在 / 父存在 / 无环，False 只剩「目标层重名」
            raise TagMoveConflict(str(tag), str(new_parent))
        self._emit(tag, "moved")

    def delete(self, tag_uuid: UUIDLike, *, cascade: bool = False) -> None:
        """软删单个标签。

        cascade=False（默认）：有子标签时抛 TagHasChildren；
        cascade=True：先递归软删所有子孙标签，再软删自身。
        递归是必要的：仓储层的 ``soft_delete`` 不做级联，
        只删直接子节点会把孙节点留成「挂在软删父下」的孤儿。
        """
        tag = self._repo.get_tag(tag_uuid)
        if tag is None:
            raise TagNotFound(str(tag_uuid))
        self._ensure_not_protected(tag.uuid, "delete")

        tags = self._repo.list_tags()
        children_map: dict[UUID, list[Tag]] = defaultdict(list)
        for t in tags:
            if t.parent_uuid is not None:
                children_map[t.parent_uuid].append(t)

        direct_children = children_map.get(tag.uuid, [])
        if direct_children and not cascade:
            raise TagHasChildren(
                str(tag.uuid), [str(c.uuid) for c in direct_children]
            )

        descendants: list[Tag] = []
        seen: set[UUID] = {tag.uuid}
        stack: list[UUID] = [tag.uuid]
        while stack:
            cur = stack.pop()
            for child in children_map.get(cur, ()):
                if child.uuid in seen:
                    continue
                seen.add(child.uuid)
                descendants.append(child)
                stack.append(child.uuid)

        for child in reversed(descendants):
            self._repo.soft_delete(child.uuid)
        self._repo.soft_delete(tag.uuid)
        self._emit(tag.uuid, "deleted")

    def restore(self, tag_uuid: UUIDLike) -> RestoreResult:
        if not self._repo.exists(tag_uuid, include_deleted=True):
            raise TagNotFound(str(tag_uuid))

        restored = self._repo.restore(tag_uuid)
        if not restored:
            # 三种可能：已可见（幂等）/ 唯一冲突
            if self._repo.exists(tag_uuid, include_deleted=False):
                # 幂等：状态没变，不发信号（界面本来就没变）
                return RestoreResult(
                    tag=self._repo.get_tag(tag_uuid),
                    parent_visible=True,
                )
            raise TagRestoreConflict(str(tag_uuid))

        self._emit(tag_uuid, "restored")
        tag = self._repo.get_tag(tag_uuid)
        parent_visible = (
                tag is not None
                and (tag.parent_uuid is None
                     or self._repo.exists(tag.parent_uuid))
        )
        return RestoreResult(tag=tag, parent_visible=parent_visible)

    # ---------------------------------------------------------------- #
    # 内部
    # ---------------------------------------------------------------- #

    @staticmethod
    def _subtree_asset_count(
            root_uuid: UUID,
            children_map: dict[UUID, list[Tag]],
            counts: UuidKeyed[int],
    ) -> int:
        total = counts.get(str(root_uuid), 0)
        seen: set[UUID] = {root_uuid}
        stack: list[UUID] = [c.uuid for c in children_map.get(root_uuid, ())]
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            total += counts.get(str(cur), 0)
            stack.extend(c.uuid for c in children_map.get(cur, ()))
        return total
