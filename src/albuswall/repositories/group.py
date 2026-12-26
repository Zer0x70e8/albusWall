#
"""组仓储：组的写 + 「派生组」的一轮同步（去重用）。

组是什么
--------
比相册更轻的有序容器（``groups`` + ``group_assets``，schema v2）：有组内顺序、
有代表（``is_primary``：排序锚点 + 封面 + 默认元数据源）、可软删（残留标记）。
读路径见 ``repositories/view.py`` 的 item 源（``utils/item_source.py``）；**本模块
只负责写**。

派生组 vs 用户组
----------------
"这个组归谁管"不落库（没有 kind 列）—— 它由**使用方自己的 uuid 约定**表达
（见建表脚本 §5）：

* **派生组**：``uuid5(NAMESPACE, "dedupe:{source_id}:{file_hash}:{file_size}")``
  —— 去重每一轮都能算出同一个 uuid，所以"重建"就是"再同步一次"；
* **用户组**：``uuid4``（随机，没有人能算出来）。

本模块的 :meth:`GroupRepository.sync` 只动 **uuid version 5** 的那些组：用户建的
组一个字节都不碰。判别用 ``UUID(uuid).version == 5`` —— 一个 uuid 自己是版本 5
就说明它由 uuid5 算出，这正是"派生"的判据。

同步是**差集**语义（与去重打标签同一套）
----------------------------------------
期望状态 = 这一轮算出来的全部派生组 + 成员 + 代表；现状 = 库里此刻的。所以：

* 新出现的重复组 → 建组 + 建成员；
* 重复组不再重复（资产被删 / 被规则踢出）→ 组**软删**（``is_deleted = 1``，
  残留标记；成员行保留，与"组软删不删成员"的约定一致）；
* 之前软删掉的组又变回重复 → **复活**（``is_deleted = 0``、``deleted_at = NULL``）；
* 成员进出 / 顺序变化 / 换代表 → 就地改。

``uq_group_assets_primary_asset``（一资产至多当一组的代表）与
``uq_group_assets_primary``（一组至多一个代表）是两条部分唯一索引，所以代表
要**先全清、再设**（两趟）：否则"A 组的代表换到 B 组"会在中途撞上唯一约束。
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple
from uuid import UUID

from .base import BaseRepository
from .utils.sql_helpers import chunked, placeholders

__all__ = ["GroupRepository", "is_derived_group_uuid"]

#: 派生组 uuid 的版本号（uuid5）。用户建的组用 uuid4，两者一眼可分。
_DERIVED_UUID_VERSION = 5

#: ``IN (...)`` 的分片大小（与 ``sql_helpers.chunked`` 的默认一致，显式写出来
#: 是因为这里的列表长度可能上万：一轮去重里每个重复组都要清一次代表位）。
_CHUNK = 400


def is_derived_group_uuid(value: Any) -> bool:
    """这个组 uuid 是不是**派生**的（uuid5）——用户建的组是 uuid4。

    非 uuid 形态 / 解析不出来的返回 ``False``（"不认识就当用户组"，一律不动）。
    """
    try:
        return UUID(str(value)).version == _DERIVED_UUID_VERSION
    except (ValueError, AttributeError, TypeError):
        return False


class GroupRepository(BaseRepository):
    """组的写：同步派生组（去重每一轮调用）、建 / 删 / 软删组。"""

    # ==================================================================
    # 一轮同步（去重的落点）
    # ==================================================================

    def sync(
            self,
            desired: Mapping[str, Sequence[Tuple[str, bool, int]]],
            *,
            retire_stale: bool = True,
    ) -> Dict[str, int]:
        """把派生组同步到库里（**一个事务**）。

        Args:
            desired: ``{组 uuid: [(资产 uuid, is_primary, sort_order), …]}`` ——
                这一轮算出来的**期望状态**。
            retire_stale: ``True`` = 不在 ``desired`` 里的派生组软删（整源同步时
                用）；``False`` = 不碰别的组（只同步某个源时用 —— 那些组不属于
                这一轮，不能当"不再重复"处理）。

        Returns:
            ``{"groups_created", "groups_revived", "groups_retired",
            "members_added", "members_removed", "members_updated"}``。
            幂等：同一份期望状态下重跑一次，全部计数为 0。
        """
        counts = {
            "groups_created": 0, "groups_revived": 0, "groups_retired": 0,
            "members_added": 0, "members_removed": 0, "members_updated": 0,
        }
        with self._transaction() as conn:
            existing = {
                str(row["uuid"]): (int(row["id"]), int(row["is_deleted"]))
                for row in conn.execute(
                    "SELECT id, uuid, is_deleted FROM groups")
            }

            # ---- ① 建组 / 复活（拿到每组的 id）----
            group_ids: Dict[str, int] = {}
            for group_uuid in sorted(desired):
                found = existing.get(group_uuid)
                if found is None:
                    cursor = conn.execute(
                        "INSERT INTO groups (uuid, is_deleted) VALUES (?, 0)",
                        (group_uuid,),
                    )
                    group_ids[group_uuid] = int(cursor.lastrowid)
                    counts["groups_created"] += 1
                    continue
                group_id, is_deleted = found
                group_ids[group_uuid] = group_id
                if is_deleted:
                    conn.execute(
                        "UPDATE groups SET is_deleted = 0, deleted_at = NULL"
                        " WHERE id = ?",
                        (group_id,),
                    )
                    counts["groups_revived"] += 1

            # ---- ② 代表**先全清**（两条部分唯一索引都是 WHERE is_primary = 1，
            #         "A 组的代表搬家到 B 组"会在中途撞上 uq_primary_asset）----
            touched = sorted(set(group_ids.values()))
            for chunk in chunked(touched, size=_CHUNK):
                conn.execute(
                    "UPDATE group_assets SET is_primary = 0"
                    f" WHERE group_id IN ({placeholders(len(chunk))})",
                    tuple(chunk),
                )

            # ---- ③ 成员差集：删多出来的、补缺的、改顺序；最后把代表设上 ----
            asset_ids = self._asset_ids(conn, (
                asset_uuid
                for members in desired.values()
                for asset_uuid, _primary, _order in members
            ))
            for group_uuid, members in sorted(desired.items()):
                group_id = group_ids[group_uuid]
                counts = self._sync_members(
                    conn, group_id, members, asset_ids, counts)

            # ---- ④ 不再重复的派生组 → 软删（残留；成员行保留）----
            if retire_stale:
                for group_uuid, (group_id, is_deleted) in sorted(
                        existing.items()):
                    if is_deleted or group_uuid in desired:
                        continue
                    if not is_derived_group_uuid(group_uuid):
                        continue                    # 用户建的组，不碰
                    conn.execute(
                        "UPDATE groups SET is_deleted = 1,"
                        " deleted_at = strftime('%Y-%m-%dT%H:%M:%f','now')"
                        " WHERE id = ?",
                        (group_id,),
                    )
                    counts["groups_retired"] += 1
        return counts

    def _sync_members(
            self,
            conn: Any,
            group_id: int,
            members: Sequence[Tuple[str, bool, int]],
            asset_ids: Mapping[str, int],
            counts: Dict[str, int],
    ) -> Dict[str, int]:
        """一个组的成员同步（在调用方的事务里跑）。"""
        want: Dict[int, Tuple[bool, int]] = {}
        for asset_uuid, primary, order in members:
            asset_id = asset_ids.get(str(asset_uuid))
            if asset_id is None:      # 资产在这一轮中途被删了：跳过这一条
                continue
            want[asset_id] = (bool(primary), int(order))

        have: Dict[int, Tuple[bool, int]] = {
            int(row["asset_id"]): (bool(row["is_primary"]), int(row["sort_order"]))
            for row in conn.execute(
                "SELECT asset_id, is_primary, sort_order FROM group_assets"
                " WHERE group_id = ?", (group_id,))
        }

        # 删：多出来的成员（移出组 = 物理删行，成员关系不软删）
        for asset_id in sorted(set(have) - set(want)):
            conn.execute(
                "DELETE FROM group_assets WHERE group_id = ? AND asset_id = ?",
                (group_id, asset_id),
            )
            counts["members_removed"] += 1

        # 补：新成员
        for asset_id in sorted(set(want) - set(have)):
            _primary, order = want[asset_id]
            conn.execute(
                "INSERT INTO group_assets"
                " (group_id, asset_id, is_primary, sort_order)"
                " VALUES (?, ?, 0, ?)",
                (group_id, asset_id, order),
            )
            counts["members_added"] += 1

        # 改：顺序变了就写（is_primary 已在上一步全清，这里只补顺序）
        for asset_id in sorted(set(want) & set(have)):
            _primary, order = want[asset_id]
            if have[asset_id][1] != order:
                conn.execute(
                    "UPDATE group_assets SET sort_order = ?"
                    " WHERE group_id = ? AND asset_id = ?",
                    (order, group_id, asset_id),
                )
                counts["members_updated"] += 1

        # 设代表（一组至多一个；调用方已保证期望状态里至多一个）
        for asset_id, (primary, _order) in sorted(want.items()):
            if not primary:
                continue
            conn.execute(
                "UPDATE group_assets SET is_primary = 1"
                " WHERE group_id = ? AND asset_id = ?",
                (group_id, asset_id),
            )
            break
        return counts

    @staticmethod
    def _asset_ids(conn: Any, asset_uuids: Iterable[str]) -> Dict[str, int]:
        """``资产 uuid → assets.id``（组表按 id 关联）。"""
        wanted = sorted({str(uuid) for uuid in asset_uuids})
        resolved: Dict[str, int] = {}
        for chunk in chunked(wanted, size=_CHUNK):
            for row in conn.execute(
                "SELECT id, uuid FROM assets"
                f" WHERE uuid IN ({placeholders(len(chunk))})",
                tuple(chunk),
            ):
                resolved[str(row["uuid"])] = int(row["id"])
        return resolved

    # ==================================================================
    # 单点写（建组 / 解散组 / 硬删）
    # ==================================================================

    def create(self, group_uuid: UUID) -> int:
        """建一个（空的）组，返回 id；uuid 已存在则返回它的 id。"""
        with self._transaction() as conn:
            row = conn.execute("SELECT id FROM groups WHERE uuid = ?",
                               (str(group_uuid),)).fetchone()
            if row is not None:
                return int(row["id"])
            cursor = conn.execute(
                "INSERT INTO groups (uuid, is_deleted) VALUES (?, 0)",
                (str(group_uuid),))
            return int(cursor.lastrowid)

    def retire(self, group_uuid: UUID) -> int:
        """解散组：写残留标记（``is_deleted = 1`` + ``deleted_at``）。幂等。"""
        cursor = self._execute(
            "UPDATE groups SET is_deleted = 1,"
            " deleted_at = strftime('%Y-%m-%dT%H:%M:%f','now')"
            " WHERE uuid = ? AND is_deleted = 0",
            (str(group_uuid),),
        )
        return int(cursor.rowcount or 0)

    def purge(self, group_uuid: UUID) -> int:
        """硬删组（成员行由外键 CASCADE 带走）。"""
        cursor = self._execute(
            "DELETE FROM groups WHERE uuid = ?", (str(group_uuid),))
        return int(cursor.rowcount or 0)

    def list_derived_groups(self) -> List[Tuple[int, str, int]]:
        """全部**派生**组：``[(id, uuid, is_deleted), …]``（诊断 / 强制重建用）。"""
        rows = self._fetchall(
            "SELECT id, uuid, is_deleted FROM groups ORDER BY id")
        return [
            (int(row["id"]), str(row["uuid"]), int(row["is_deleted"]))
            for row in rows
            if is_derived_group_uuid(row["uuid"])
        ]

    def purge_derived(self) -> int:
        """硬删全部派生组（``dedupe.rebuild`` 的第一步：把结果清空重来）。

        只删 uuid5 的组 —— 用户建的组一个都不动。成员行由 CASCADE 一起走。
        """
        with self._transaction() as conn:
            rows = conn.execute(
                "SELECT id, uuid FROM groups").fetchall()
            doomed = [
                int(row["id"]) for row in rows
                if is_derived_group_uuid(row["uuid"])
            ]
            for chunk in chunked(doomed, size=_CHUNK):
                conn.execute(
                    f"DELETE FROM groups WHERE id IN ({placeholders(len(chunk))})",
                    tuple(chunk),
                )
        return len(doomed)

    def __repr__(self) -> str:
        return f"GroupRepository(db={type(self._db).__name__})"
