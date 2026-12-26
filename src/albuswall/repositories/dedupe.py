#
"""去重仓储（只读为主）：同源内按 (hash, 尺寸) 找重复组 + 现有系统标签绑定。

为什么单独一个仓储而不是塞进 ``AssetRepository``
------------------------------------------------
``AssetRepository`` 管的是**资产自身的写**（收藏 / 隐藏 / 软删 / 相册成员 /
标签绑定）。去重的读有一副特殊形状 —— 它是"分组扫描"，SQL 里带 ``GROUP BY``
+ ``HAVING COUNT(*) > 1``，与资产域其它查询的"按 uuid 取一条 / 按条件列表"
不是同一种活。单独一个类让两处都保持"一件事只说一次"。

写（打标签 / 撤标签 / 建标签）仍走现有的
:class:`~albuswall.repositories.asset.AssetRepository` 与
:class:`~albuswall.repositories.tag.TagRepository`：本类只读。

判定口径
--------
* **同源内**比较（按 ``source_id`` 分组）—— 跨源比较是以后的事，规则也按源写
  （见 ``service/dedupe/rules.py``）；
* 重复的键是 ``(source_id, file_hash, file_size)``：只比哈希不够稳，尺寸做兜底
  （哈希碰撞 / 旧数据里哈希被规则改过的情况都会被这一列拦住）；
* 参与比较的只有**活着的**资产（``lifecycle_asset_where``：未软删 + 源未下线）。
  用户隐藏（``hidden`` 标签）**不影响**：藏起来不等于不是重复的；
* 一个组至少 2 条资产才算重复（``HAVING COUNT(*) > 1``）。

参数顺序
--------
本类的语句都把 ``source_id IN (…)`` 的参数拼在可见性条件**之后**（可见性那
一份是常量字符串、没有参数），所以这里的 ``params`` 只有一组，不会错位。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Sequence, Tuple
from uuid import UUID

from albuswall.dto.album import Asset
from albuswall.dto.utils import to_uuid

from .base import BaseRepository
from .utils.sql_helpers import chunked, placeholders
from .utils.visibility import lifecycle_asset_where

__all__ = ["DedupeRepository"]

#: 「活着的资产」条件（未软删 + 源未下线），别名 a。
_ALIVE_A = lifecycle_asset_where("a")


class DedupeRepository(BaseRepository):
    """去重用的读（分组扫描 + 系统标签绑定现状）。"""

    # ==================================================================
    # 重复组
    # ==================================================================

    def list_duplicate_groups(
            self,
            source_ids: Optional[Sequence[int]] = None,
    ) -> List[List[Asset]]:
        """按 (源, 哈希, 尺寸) 分组的重复资产，只返回**至少两条**的组。

        Args:
            source_ids: 只看这些源（``None`` = 全部源；空列表 = 什么都不看）。

        Returns:
            组列表，组内按 ``assets.id`` 升序（建得早的在前 —— 同一份内容先入库
            的那条通常在"优先保留"里也更像原件，但**选择规则不依赖它**，见
            ``service/dedupe/service.py`` 的 :func:`keep_rank`）。组间按
            ``(source_id, file_hash, file_size)`` 排序，保证同一份库每次给出同样
            的顺序（日志 / 命令行输出可复现）。
        """
        wanted = None if source_ids is None else [int(i) for i in source_ids]
        if wanted is not None and not wanted:
            return []

        source_clause = ""
        params: Tuple[int, ...] = ()
        if wanted is not None:
            source_clause = " AND a.source_id IN (" + ", ".join(
                "?" for _ in wanted) + ")"
            params = tuple(wanted)

        rows = self._fetchall(
            f"""
            WITH dup AS (
                SELECT a.source_id AS source_id,
                       a.file_hash AS file_hash,
                       a.file_size AS file_size
                  FROM assets AS a
                 WHERE {_ALIVE_A}{source_clause}
                 GROUP BY a.source_id, a.file_hash, a.file_size
                HAVING COUNT(*) > 1
            )
            SELECT a.*
              FROM assets AS a
              JOIN dup AS d
                ON d.source_id = a.source_id
               AND d.file_hash = a.file_hash
               AND d.file_size = a.file_size
             WHERE {_ALIVE_A}
             ORDER BY a.source_id ASC, a.file_hash ASC, a.file_size ASC,
                      a.id ASC
            """,
            params,
        )
        # 以 (source_id, hash, size) 归组；顺序由 ORDER BY 保证，dict 保留插入序。
        groups: Dict[Tuple[int, str, int], List[Asset]] = {}
        for row in rows:
            key = (int(row["source_id"]), str(row["file_hash"]),
                   int(row["file_size"]))
            groups.setdefault(key, []).append(Asset.from_row(row))
        return list(groups.values())

    # ==================================================================
    # 现有绑定（同步用）
    # ==================================================================

    def list_tag_bindings(
            self,
            tag_uuids: Sequence[UUID],
            source_ids: Optional[Sequence[int]] = None,
    ) -> List[Tuple[UUID, UUID]]:
        """现有绑定：``[(asset_uuid, tag_uuid), …]``（只含未软删的资产 / 标签）。

        服务层拿它和"这一轮算出来的期望状态"做差集：多出来的撤销、缺的补上。
        没有这一步，重复项被删掉 / 被踢出重复组之后旧标签会永远挂在资产上。

        Args:
            tag_uuids: 关心哪些标签（服务的"归我管"集合）。
            source_ids: 只看这些源（``None`` = 全部）。
        """
        wanted_tags = [str(t) for t in tag_uuids]
        if not wanted_tags:
            return []

        wanted_sources = (
            None if source_ids is None else [int(i) for i in source_ids]
        )
        if wanted_sources is not None and not wanted_sources:
            return []

        source_clause = ""
        source_params: Tuple[int, ...] = ()
        if wanted_sources is not None:
            source_clause = " AND a.source_id IN (" + ", ".join(
                "?" for _ in wanted_sources) + ")"
            source_params = tuple(wanted_sources)

        rows: list = []
        for chunk in chunked(wanted_tags):
            rows.extend(self._fetchall(
                f"""
                SELECT a.uuid AS asset_uuid, t.uuid AS tag_uuid
                  FROM asset_tags AS at
                  JOIN assets AS a ON a.id = at.asset_id
                  JOIN tags   AS t ON t.uuid = at.tag_uuid
                                 AND t.is_deleted = 0
                 WHERE at.tag_uuid IN ({placeholders(len(chunk))})
                   AND a.is_deleted = 0{source_clause}
                """,
                (*chunk, *source_params),
            ))
        return [
            (to_uuid(row["asset_uuid"]), to_uuid(row["tag_uuid"]))
            for row in rows
        ]

    def __repr__(self) -> str:
        return f"DedupeRepository(db={type(self._db).__name__})"
