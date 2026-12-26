#
"""去重（``service/dedupe``）用到的常量：系统标签、尾缀序号模式、保留优先级。

系统标签为什么放在一个**特殊根**下
----------------------------------
「重复」「保留」这两个标签是**程序**打的，不是用户手写的。直接把 ``重复``
挂在标签根上，会和用户自己的根层标签混在一起（看不出谁自动加、想清掉自己
的标签结构时也不敢删）。所以它们统一挂在根 ``__system__`` 下：

    __system__/duplicate   重复项（同组里**每一个**都挂）
    __system__/keep        同组的「优先保留」那一个（额外再挂一个）

* ``name`` 用 ASCII（``duplicate`` / ``keep``）—— 路径稳定，脚本 / 规则的
  ``tags`` 里可以直接写它；**展示名**用中文（``重复`` / ``保留``），界面看到
  的是中文（``tags.display_name``，见 ``docs/TAG_STRUCTURE.md`` §2.1）；
* 路径是「系统标签」的唯一识别口径：目录里的路径写死在
  :data:`DUPLICATE_TAG_PATH` / :data:`KEEP_TAG_PATH`，规则里也能覆盖，但覆盖
  不了"它在哪个根下"。

判定「这个资产是不是可能重复」有两处口径，都从这里的常量派生：标签绑定
（``asset_tags``）与虚拟相册 ``duplicate`` 的成员切片（见
``service/view/service.py``）。**不要**在别处再写一遍这两个字符串。

尾缀序号模式（「优先保留」的第一条判据）
----------------------------------------
下载 / 导出工具给同名文件编号的常见写法有两种括号：

    壁纸.png      壁纸（1）.png     壁纸(2).png     壁纸 （12） .png

判断**只看逻辑名**（去掉尾缀的 stem，``a.b.png`` → ``a.b``），看它末尾有没有
「括号里一串数字」这个结构：有 → 它不是"原件"；没有 → 它是。同组里先选没
这个结构的，再选名字长的（见 ``service/dedupe/service.py`` 的
:func:`~albuswall.service.dedupe.service.keep_rank`）。
"""

from __future__ import annotations

import re
from typing import Final
from uuid import UUID, uuid5

__all__ = [
    "DEDUPE_GROUP_NAMESPACE",
    "DUPLICATE_TAG_DISPLAY",
    "DUPLICATE_TAG_NAME",
    "DUPLICATE_TAG_PATH",
    "KEEP_TAG_DISPLAY",
    "KEEP_TAG_NAME",
    "KEEP_TAG_PATH",
    "SEQUENCE_SUFFIX_PATTERN",
    "SEQUENCE_SUFFIX_RE",
    "SYSTEM_TAG_ROOT",
    "SYSTEM_TAG_ROOT_DISPLAY",
    "dedupe_group_uuid",
    "has_sequence_suffix",
]

#: 系统标签的根（标签名，ASCII）；根层唯一性按 `norm_name` 比。
SYSTEM_TAG_ROOT: Final[str] = "__system__"
#: 系统标签根的展示名（界面看到的字）。
SYSTEM_TAG_ROOT_DISPLAY: Final[str] = "系统"

#: 「可能是重复」标签：同组里**每一个**资产都挂。
DUPLICATE_TAG_NAME: Final[str] = "duplicate"
DUPLICATE_TAG_DISPLAY: Final[str] = "重复"
DUPLICATE_TAG_PATH: Final[str] = f"{SYSTEM_TAG_ROOT}/{DUPLICATE_TAG_NAME}"

#: 「优先保留」标签：同组里被选中的那一个**额外**挂。
KEEP_TAG_NAME: Final[str] = "keep"
KEEP_TAG_DISPLAY: Final[str] = "保留"
KEEP_TAG_PATH: Final[str] = f"{SYSTEM_TAG_ROOT}/{KEEP_TAG_NAME}"

# --------------------------------------------------------------------------- #
# 派生组（去重 → 组，schema v2）
# --------------------------------------------------------------------------- #
# 重复组要落成 ``groups`` 里的一行，让展开流（``AssetSet.groups = "expand"``）
# 把它显示成流里的连续块。组的 uuid 必须**可重复计算** —— 每一轮去重都能算出
# 同一个 uuid，于是「重建」就是「再同步一次」，不需要记任何映射表：
#
#     uuid5(DEDUPE_GROUP_NAMESPACE, "dedupe:{source_id}:{file_hash}:{file_size}")
#
# 这三个字段正好就是重复分组的键（同源内按 (hash, 尺寸) 找重复），所以一个重复
# 组对应唯一一个 uuid，且与"这一轮是第几次跑"无关。
#
# 命名空间是 ``uuid5(NAMESPACE_URL, "https://albuswall/dedupe/group")`` 的**固化
# 结果** —— 写死在这里，任何时候算出来都一样。改它 = 所有派生组换个身份，等于
# 让旧组全部变成"用户建的组"（再也不会被同步/退役），所以**不要改**。

#: 派生去重组 uuid 的命名空间（固化值，见上方说明）。
DEDUPE_GROUP_NAMESPACE: Final[UUID] = UUID("7acad944-40ba-5f8f-8489-538f84f5f060")


def dedupe_group_uuid(source_id: int, file_hash: str, file_size: int) -> UUID:
    """重复组 → 它的稳定 uuid（同一个 (源, 哈希, 尺寸) 永远算出同一个值）。"""
    key = f"dedupe:{int(source_id)}:{file_hash}:{int(file_size)}"
    return uuid5(DEDUPE_GROUP_NAMESPACE, key)


#: 末尾的「（数字）」结构（全角 / 半角括号都算，括号内允许空白）。
SEQUENCE_SUFFIX_PATTERN: Final[str] = r"[（(]\s*\d+\s*[）)]\s*$"
SEQUENCE_SUFFIX_RE: Final[re.Pattern[str]] = re.compile(SEQUENCE_SUFFIX_PATTERN)


def has_sequence_suffix(stem: str) -> bool:
    """逻辑名末尾是否有「（数字）」这种编号结构（**不带尾缀**判断）。

    ``"壁纸（1）"`` / ``"壁纸 (12)"`` → ``True``；``"壁纸"`` / ``"壁纸v2"`` →
    ``False``。传进来的应当是 stem（``AssetAddress.stem``），而不是带后缀的
    完整文件名 —— 否则 ``a（1）.png`` 会因为尾巴是 ``.png`` 而永远判断失败。
    """
    return bool(SEQUENCE_SUFFIX_RE.search(str(stem or "")))
