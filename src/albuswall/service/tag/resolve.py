#
"""标签引用消歧：``tag:`` / ``tag.uuid:`` 的值 → 一批标签 uuid（**唯一实现**）。

查询表达式里的标签有两种写法，判定只看**值里有没有 ``/``**（``docs/SEARCH_SYNTAX.md``
§3.3）：

=================  =============================================================
**名称模式**       不含 ``/``：在 ``actual_name``（``tags.name``）∪
                   ``display_name``（库里那一列）∪ **别名入口** 里找，命中后
                   统一规范化到 target。
**路径模式**       含 ``/``：按层级走。段名先比 ``actual_name``，再回退
                   ``display_name``（界面上的路径是展示名拼的）；命中**别名
                   节点**就先跳到它的 target 再往下走。
                   ``/`` 开头 = 根锚定（绝对路径）；否则 = **后缀路径**
                   （以这几段结尾的节点）。``*/aaa`` = 只比 ``actual_name``。
=================  =============================================================

两种模式最后都收到同一句话：**一组规范标签 uuid**，然后按 ``:`` / ``=`` 展开：

* ``:`` = **集合语义**：每个命中节点 → 它的子树；
* ``=`` = **精确**：只要节点自身（别名仍规范化到 target）。

子树包括「挂在该子树下的别名 → 它指向的标签及其子树」（一跳），与
``utils/visibility.py::hidden_closure_sql`` 对隐藏集的展开**同一口径** ——
别名是路径软链接，所以它的 target 在语义上就长在那个位置。

``TagService.resolver()`` 是唯一入口（从仓储取一次全量标签 + 别名建索引，
一条查询共用一份索引：解析多次不重复查库）。
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence

from albuswall.dto.tag.query import Tag, TagAlias
from albuswall.dto.utils import normalize_tag_name

__all__ = ["TagResolver"]


def _norm(text: Optional[str]) -> str:
    """``norm_name`` 同口径（NFKC + strip + lower）；空值 → ``""``。"""
    return normalize_tag_name(text or "")


class TagResolver:
    """一次查询用的标签索引（标签树 + 别名），把标签引用解析成 uuid 集合。"""

    def __init__(
            self,
            tags: Sequence[Tag],
            aliases: Sequence[TagAlias] = (),
    ) -> None:
        self._tags: dict[str, Tag] = {str(tag.uuid): tag for tag in tags}
        self._aliases: dict[str, TagAlias] = {
            str(alias.uuid): alias for alias in aliases
        }
        # 父子索引：父 uuid → 子标签 / 别名（根层用 None 当键）。
        self._children: dict[Optional[str], list[Tag]] = {}
        for tag in tags:
            parent = str(tag.parent_uuid) if tag.parent_uuid else None
            self._children.setdefault(parent, []).append(tag)
        self._alias_children: dict[Optional[str], list[TagAlias]] = {}
        for alias in aliases:
            parent = str(alias.parent_uuid) if alias.parent_uuid else None
            self._alias_children.setdefault(parent, []).append(alias)

    # ------------------------------------------------------------------ #
    # 公开入口
    # ------------------------------------------------------------------ #
    def resolve(self, value: str, *, exact: bool = False) -> tuple[str, ...]:
        """``tag:`` / ``tag=`` 的值 → 资产要匹配的标签 uuid 集合。

        Args:
            value: 标签引用（名称 / 路径 / 后缀路径 / ``*/name``）。
            exact: ``True`` = ``=``（节点自身）；``False`` = ``:``（子树展开）。
        """
        nodes = self._nodes_for(value)
        return self._expand(nodes, exact=exact)

    def resolve_uuid(self, prefix: str, *, exact: bool = False) -> tuple[str, ...]:
        """``tag.uuid:`` / ``tag.uuid=`` 的 uuid 前缀 → 标签 uuid 集合。"""
        wanted = str(prefix or "").strip().lower()
        if not wanted:
            return ()
        nodes: list[str] = [
            uuid for uuid in self._tags if uuid.startswith(wanted)
        ]
        nodes.extend(
            str(alias.target_uuid)
            for uuid, alias in self._aliases.items()
            if uuid.startswith(wanted)
        )
        return self._expand(nodes, exact=exact)

    # ------------------------------------------------------------------ #
    # 展开（: 子树 / = 节点自身）
    # ------------------------------------------------------------------ #
    def _expand(self, nodes: Iterable[str], *, exact: bool) -> tuple[str, ...]:
        """命中节点 → uuid 集合（去重、排序，保证可比较）。"""
        out: set[str] = set()
        for node in nodes:
            target = self._normalize(node)
            if target is None:
                continue
            if exact:
                out.add(target)
            else:
                out |= self.subtree(target)
        return tuple(sorted(out))

    def _normalize(self, node: str) -> Optional[str]:
        """节点 uuid → 规范标签 uuid（别名指向 target；不存在的节点 → None）。"""
        if node in self._tags:
            return node
        alias = self._aliases.get(node)
        if alias is not None:
            target = str(alias.target_uuid)
            return target if target in self._tags else None
        return None

    def subtree(self, root: str) -> set[str]:
        """``root`` 的子树（自己 + 全部子孙 + 子树下别名指向的标签及其子树）。"""
        out: set[str] = set()
        seen: set[str] = set()
        stack: list[str] = [root]
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            out.add(current)
            for child in self._children.get(current, ()):
                stack.append(str(child.uuid))
            # 别名是路径软链接：命中它就等于命中 target（一跳，与隐藏闭包同口径）。
            for alias in self._alias_children.get(current, ()):
                target = str(alias.target_uuid)
                if target in self._tags:
                    stack.append(target)
        return out

    # ------------------------------------------------------------------ #
    # 值 → 命中节点（名称模式 / 路径模式）
    # ------------------------------------------------------------------ #
    def _nodes_for(self, value: str) -> list[str]:
        text = str(value or "").strip()
        if not text:
            return []
        if text.startswith("*/"):
            # ``*/aaa``：只比 actual_name（排除显示名 / 别名的"模糊命中"）。
            rest = text[2:]
            if "/" in rest:
                return self._suffix_nodes(rest, actual_only=True)
            return self._name_nodes(rest, actual_only=True)
        if "/" in text:
            if text.startswith("/"):
                return self._absolute_nodes(text)
            return self._suffix_nodes(text, actual_only=False)
        return self._name_nodes(text, actual_only=False)

    def _name_nodes(self, name: str, *, actual_only: bool) -> list[str]:
        """名称模式：``actual_name`` ∪ ``display_name`` ∪ 别名入口。"""
        wanted = _norm(name)
        if not wanted:
            return []
        out: list[str] = []
        for uuid, tag in self._tags.items():
            if _norm(tag.name) == wanted or (
                    not actual_only and _norm(tag.display_name) == wanted):
                out.append(uuid)
        if not actual_only:
            for alias in self._aliases.values():
                if _norm(alias.name) == wanted or (
                        _norm(getattr(alias, "display_name", None)) == wanted):
                    out.append(str(alias.target_uuid))
        return out

    def _absolute_nodes(self, path: str) -> list[str]:
        """绝对路径（``/`` 开头）：从根逐段走，命中别名就跳到 target。"""
        segments = [part for part in path.split("/") if part.strip()]
        if not segments:
            return []
        return self._walk(segments, actual_only=False)

    def _suffix_nodes(self, path: str, *, actual_only: bool) -> list[str]:
        """后缀路径：以这几段结尾的节点（逐段向上核对祖先名）。

        段名**先比 actual_name**；只有这一趟一个都没配上时才回退 ``display_name``
        （界面上的路径是展示名拼的，旧路径仍要能解析 —— 但 actual 命中优先，
        所以同名展示名不会把路径变歧义）。
        """
        segments = [part for part in path.split("/") if part.strip()]
        if not segments:
            return []
        hits = self._suffix_nodes_pass(segments, use_display=False)
        if not hits and not actual_only:
            hits = self._suffix_nodes_pass(segments, use_display=True)
        return hits

    def _suffix_nodes_pass(
            self, segments: Sequence[str], *, use_display: bool) -> list[str]:
        """后缀路径的一趟匹配（``use_display`` = 这一段允许比展示名）。"""
        hits: list[str] = []
        for uuid, tag in self._tags.items():
            if not self._name_matches(tag.name, tag.display_name, segments[-1],
                                      use_display=use_display):
                continue
            if self._ancestors_match(tag, segments[:-1],
                                     use_display=use_display):
                hits.append(uuid)
        for uuid, alias in self._aliases.items():
            if not self._name_matches(alias.name,
                                      getattr(alias, "display_name", None),
                                      segments[-1], use_display=use_display):
                continue
            parent = self._tags.get(str(alias.parent_uuid)) \
                if alias.parent_uuid else None
            if parent is None:
                if not segments[:-1]:
                    hits.append(str(alias.target_uuid))
                continue
            if self._ancestors_match(parent, segments[:-1],
                                     use_display=use_display):
                hits.append(str(alias.target_uuid))
        return hits

    def _walk(self, segments: Sequence[str], *, actual_only: bool) -> list[str]:
        """从根逐段下行；返回最后一段命中的规范节点 uuid。

        每一段都**先比 actual_name**（标签自己的段名 + 别名的段名），
        一个都没配上时才回退 ``display_name``（``actual_only`` 时不回退）。
        """
        frontier: list[Optional[str]] = [None]
        for segment in segments:
            actual: list[Optional[str]] = []
            display: list[Optional[str]] = []
            for parent in frontier:
                for tag in self._children.get(parent, ()):
                    if self._name_matches(tag.name, tag.display_name, segment,
                                          use_display=False):
                        actual.append(str(tag.uuid))
                    elif self._name_matches(tag.name, tag.display_name, segment,
                                            use_display=True):
                        display.append(str(tag.uuid))
                for alias in self._alias_children.get(parent, ()):
                    alias_display = getattr(alias, "display_name", None)
                    if self._name_matches(alias.name, alias_display, segment,
                                          use_display=False):
                        actual.append(str(alias.target_uuid))
                    elif self._name_matches(alias.name, alias_display, segment,
                                            use_display=True):
                        display.append(str(alias.target_uuid))
            chosen = actual or ([] if actual_only else display)
            seen: set[Optional[str]] = set()
            frontier = [item for item in chosen if not (item in seen or seen.add(item))]
            if not frontier:
                return []
        return [str(item) for item in frontier if item is not None]

    def _ancestors_match(
            self, node: Tag, segments: Sequence[str], *, use_display: bool,
    ) -> bool:
        """``node`` 的祖先链是否以 ``segments`` 结尾（从最近到更远）。"""
        parent_uuid = node.parent_uuid
        for segment in reversed(segments):
            if parent_uuid is None:
                return False
            parent = self._tags.get(str(parent_uuid))
            if parent is None:
                return False
            if not self._name_matches(parent.name, parent.display_name, segment,
                                      use_display=use_display):
                return False
            parent_uuid = parent.parent_uuid
        return True

    @staticmethod
    def _name_matches(
            name: Optional[str],
            display_name: Optional[str],
            segment: str,
            *,
            use_display: bool = False,
    ) -> bool:
        wanted = _norm(segment)
        if not wanted:
            return False
        if _norm(name) == wanted:
            return True
        return use_display and _norm(display_name) == wanted
