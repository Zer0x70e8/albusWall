#
"""``ItemRow`` —— 展开流里「一行」的身份 + 它的块元数据。

一行 ≠ 一张资产
---------------
允许一张资产属于多个组之后，展开流里同一张资产可以出现两次（它在两个组块里
各出现一次，见设计 §2.8 —— **这是预期行为，不是重复 bug**）。所以"行"的身份
不能只有 uuid：

    行号（UI 用的定位键） := (uuid, 块内行号)

普通行（不在任何块里）没有块内行号，于是行号就退化成 uuid 本身 —— flat 集合
的行为一字不变。:attr:`ItemRow.row_key` 是这个键的字符串形态（``<uuid>#<n>`` /
``<uuid>``），:meth:`ItemRow.uuid_of_key` 反向解回资产 uuid；导航条这类"标识 →
行"的模型只接受字符串标识，于是靠它保住唯一性。

本 DTO **不**携带资产数据：资产仍然走 :class:`albuswall.dto.album.Asset`，两者
从同一条 item 源、同一个 ``ORDER BY`` 取出来，所以第 N 行的 ``ItemRow`` 与第 N
个 ``Asset`` 说的是同一张图。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional
from uuid import UUID

from albuswall.dto.utils import row_get, to_uuid

__all__ = ["ItemRow"]

#: 行键里 uuid 与块内行号的分隔符（uuid 的字符集里不会出现 ``#``）。
ROW_KEY_SEP: str = "#"


@dataclass(frozen=True, slots=True)
class ItemRow:
    """展开流里一行的身份。

    Attributes:
        uuid: 这一行展示的资产 uuid。
        item_kind: ``0`` = 普通行，``1`` = 块行（组成员）。
        group_uuid: 块行所属组的 uuid；普通行 ``None``。
        group_block_pos: 块内行号（1 起，代表排最前）；普通行 ``None``。
        group_block_size: 这一块总共几行；普通行 ``None``。
    """

    uuid: UUID
    item_kind: int = 0
    group_uuid: Optional[UUID] = None
    group_block_pos: Optional[int] = None
    group_block_size: Optional[int] = None

    @classmethod
    def from_row(cls, row: Any) -> "ItemRow":
        """从 ``sqlite3.Row`` 构造；flat 查询没有块元数据列，一律按普通行填。"""
        group_uuid = row_get(row, "group_uuid")
        block_pos = row_get(row, "group_block_pos")
        block_size = row_get(row, "group_block_size")
        return cls(
            uuid=to_uuid(row["uuid"]),
            item_kind=int(row_get(row, "item_kind") or 0),
            group_uuid=to_uuid(group_uuid) if group_uuid else None,
            group_block_pos=int(block_pos) if block_pos is not None else None,
            group_block_size=int(block_size) if block_size is not None else None,
        )

    @property
    def is_group_block(self) -> bool:
        """这一行是不是某个组的块成员。"""
        return self.item_kind == 1

    @property
    def row_key(self) -> str:
        """这一**行**的唯一标识（UI 的定位键 / 导航条的 id）。

        块行必须带**组**：同一张资产在两个组里可能落在同一个块内行号上（实测
        会撞），``uuid#2`` 于是不再是唯一键；``uuid#组#行号`` 才是。
        """
        if self.group_block_pos is None:
            return str(self.uuid)
        return f"{self.uuid}{ROW_KEY_SEP}{self.group_uuid}{ROW_KEY_SEP}" \
               f"{self.group_block_pos}"

    @staticmethod
    def uuid_of_key(key: str) -> str:
        """``row_key`` → 资产 uuid（导航条这类只回传字符串标识的地方用）。"""
        return str(key).split(ROW_KEY_SEP, 1)[0]
