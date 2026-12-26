#
"""相册哨兵 uuid 常量（系统相册 / 回收站相册的**唯一真源**）。

虚拟相册（All / Trash）不对应 ``albums`` 表的任何一行，它们由固定 uuid
表示，语义（scope = ``active`` / ``deleted``）定义在 ``services/view.py``。
本模块只放**标识**，不放行为：

* 判定函数：``ViewRepository.is_system_album`` / ``is_trash_album``
  （A1 下沉，服务层可直接调用）；
* 同名再导出：``services/view.py`` 继续 import 本模块，旧路径
  ``albuswall.services.view.VIRTUAL_ALBUM_ALL_UUID`` 不破坏。

历史：这两个常量原先定义在 ``services/view.py``，导致写服务（不能 import
UI，也不想 import 整个 ViewService）拿不到"这 uuid 是不是系统相册"的
领域判定。本次下沉到 ``common/constants``，仓储 / 服务 / UI 共用同一份。

依赖方向：``common ← (repositories / services / ui)``；本模块**不得**反向
import ``dto`` / ``repositories`` / ``services``。
"""

from uuid import UUID

__all__ = [
    "ALBUM_TYPE_NORMAL",
    "ALBUM_TYPE_QUERY",
    "BUILTIN_ALBUM_TYPES",
    "LIBRARY_ALBUM_UUIDS",
    "USER_ALBUM_TYPES",
    "TRASH_ALBUM_UUIDS",
    "VIRTUAL_ALBUM_ALL_UUID",
    "VIRTUAL_ALBUM_DUPLICATE_UUID",
    "VIRTUAL_ALBUM_HIDDEN_UUID",
    "VIRTUAL_ALBUM_OFFLINE_UUID",
    "VIRTUAL_ALBUM_TRASH_UUID",
    "VIRTUAL_ALBUM_UUIDS",
]

VIRTUAL_ALBUM_ALL_UUID: UUID = UUID("00000000-0000-0000-0000-000000000001")
"""「全部」虚拟相册 uuid（scope = ``active``）。

资产写操作**不得**以它为成员写入目标：它不是 ``albums`` 表的一行，
成员关系由 ``assets`` 的可见性派生。
"""

VIRTUAL_ALBUM_TRASH_UUID: UUID = UUID("00000000-0000-0000-0000-000000000002")
"""回收站虚拟相册 uuid（scope = ``deleted``）。同样是派生视图，不落库。"""

VIRTUAL_ALBUM_OFFLINE_UUID: UUID = UUID("00000000-0000-0000-0000-000000000003")
"""「未挂载」虚拟相册 uuid（scope = ``offline``）。

内容 = **源此刻离线**（拔盘 / 挂载失败 / 目录消失）的那些资产。它不是一个
生命周期状态，而是"现在读不出来"的集合 —— 见
:class:`~albuswall.common.enums.visibility.HiddenReason`。
"""

VIRTUAL_ALBUM_HIDDEN_UUID: UUID = UUID("00000000-0000-0000-0000-000000000004")
"""「被隐藏」虚拟相册 uuid（scope = ``hidden``）。

内容 = 用户**主动隐藏**的那些资产 —— 即挂着总根下 ``hidden`` 系统标签的
（schema v2 起隐藏是标签绑定，不再是 ``assets.is_hidden`` 那一列）。隐藏不删数据、
不进回收站，只让它们从默认读路径里消失。
"""

VIRTUAL_ALBUM_DUPLICATE_UUID: UUID = UUID("00000000-0000-0000-0000-000000000005")
"""「可能重复」虚拟相册 uuid（scope = ``duplicate``）。

与其它库视图不同，它的成员**不是**某个隐藏原因，而是「系统自动打上的重复
标签」（见 :mod:`albuswall.common.constants.dedupe`）的绑定集合 —— 判定它的
口径是一段 tag 绑定切片（``AssetVisibility.member_tag_uuids``）。
"""

VIRTUAL_ALBUM_UUIDS: frozenset[UUID] = frozenset({
    VIRTUAL_ALBUM_ALL_UUID,
    VIRTUAL_ALBUM_TRASH_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
})
"""全部系统相册（虚拟相册）uuid。

契约：不在本集合里的 uuid 一律按**物理相册**处理——判定函数对未知 uuid
返回 ``False``，不抛异常（与 UI 现有 ``is_system_album`` 语义一致）。
"""

TRASH_ALBUM_UUIDS: frozenset[UUID] = frozenset({VIRTUAL_ALBUM_TRASH_UUID})
"""回收站相册 uuid 集合（当前只有 Trash 一个，为将来多 trash 视图留位）。"""

LIBRARY_ALBUM_UUIDS: frozenset[UUID] = frozenset({
    VIRTUAL_ALBUM_TRASH_UUID,
    VIRTUAL_ALBUM_OFFLINE_UUID,
    VIRTUAL_ALBUM_HIDDEN_UUID,
    VIRTUAL_ALBUM_DUPLICATE_UUID,
})
"""「库视图」虚拟相册：界面上**不占相册网格**、单独列在相册页底部的那一栏。

判定口径是 **scope 而不是 uuid 列表**（见 ``ViewService.get_scope``）：
物理相册的 scope 是 ``None``，只有虚拟相册才有 scope。这里留一份集合是为了
给需要"这几个是库视图"的调用方（命令层 / 诊断）一个稳定参照。
"""


# --------------------------------------------------------------------------- #
# ``albums.album_type`` 的语义位（唯一分配表）
# --------------------------------------------------------------------------- #
#: 普通相册：成员由用户在 ``album_assets`` 里手工增删。
ALBUM_TYPE_NORMAL: int = 0
#: 查询型相册：成员由 ``query_spec`` 算出来（用户可建，见 docs/ALBUM_QUERY.md §3）。
ALBUM_TYPE_QUERY: int = 1

#: 内置（焊死）虚拟相册的 album_type —— 与哨兵 uuid 一一对应，按 All/Trash/
#: Offline/Hidden/Duplicates 的顺序排（2..6）。**用户不可设置**，建库 / 迁移时
#: 与种子行一起写进 ``albums``（见 docs/ALBUM_QUERY.md §2.1）。
BUILTIN_ALBUM_TYPES: dict[UUID, int] = {
    VIRTUAL_ALBUM_ALL_UUID: 2,
    VIRTUAL_ALBUM_TRASH_UUID: 3,
    VIRTUAL_ALBUM_OFFLINE_UUID: 4,
    VIRTUAL_ALBUM_HIDDEN_UUID: 5,
    VIRTUAL_ALBUM_DUPLICATE_UUID: 6,
}

#: 用户**可以**选择的 album_type（白名单）。其余值（内置的 2..6）只有建库 /
#: 迁移能写 —— 用户把普通相册改成查询型却没有 query、把内置相册改成普通都会被这里挡掉。
#:
#: ⚠️ ``ALBUM_TYPE_QUERY``（1）暂**未开放**：查询型相册的规则（``query_spec``）
#: 落在 ``docs/ALBUM_QUERY.md`` 的期 2，在那之前建出来的"查询型相册"没有规则可
#: 算、只会是个永远空着的相册。期 2 把 ``query_spec`` 读出来之后，这一集合再
#: 并入 ``ALBUM_TYPE_QUERY``。
USER_ALBUM_TYPES: frozenset[int] = frozenset({ALBUM_TYPE_NORMAL})
