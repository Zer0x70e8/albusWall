#
"""系统标签的**哨兵 uuid**（唯一真源）：焊死在库里、按身份而不是名字识别。

四个系统标签
============

=================  =========================  ==================================
标签               uuid 尾号                   位置 / 作用
=================  =========================  ==================================
``hidden``         ``…00a1``                   **总根**下；成员 = "被用户隐藏的"
``__system__``     ``…00a2``                   总根下；系统标签的根
``duplicate``      ``…00a3``                   ``__system__`` 下；去重打的重复标签
``keep``           ``…00a4``                   ``__system__`` 下；去重选出的保留者
=================  =========================  ==================================

为什么是**固定 uuid** 而不是「按路径查」
----------------------------------------
标签的**身份**是 uuid（``docs/TAG_STRUCTURE.md`` §1.1）：改名 / 换父都不掉绑定。
可系统标签原先只能按**路径**识别（``ViewService._duplicate_tag_uuids`` 走
``find_by_name(None, "__system__")`` → ``find_by_name(parent, "duplicate")``），
于是用户改一下展示名、挪一下父节点，"哪些算重复"就断了。

把 uuid 焊死之后：

* **改名安全**：身份按 uuid 判，展示名随用户改；
* **免查库**：默认可见性的谓词（``utils/visibility.py`` 第 3 段）直接用这里的
  常量当种子，**不需要服务层注入** —— 14 个 ``visible_where`` 调用点零改动，
  默认继续 fail-closed（隐藏失效 = 泄露，不是少显示几张）；
* **可焊接**：建库脚本与迁移脚本都按这里的 uuid 插种子行（照
  ``MANUAL_SOURCE_ID = 0`` 那个"焊死在 db 的虚拟根"的样子）。

「被隐藏」的内容口径
--------------------
不是"挂了 ``hidden`` 这一个标签"，而是**闭包**：

    hidden 标签本身
      ∪ 它的全部子标签（``tags.parent_id`` 递归，深度上限 64）
      ∪ 挂在它子树下的别名（``tag_aliases.parent_tag_id ∈ 子树``）
          → 这些别名指向的标签，以及那些标签的全部子标签

别名只展开**一跳**：应用层本就要求「别名直接指向规范标签、不要指向别名」，
且别名不承载资产绑定（``asset_tags.tag_uuid`` 必须指向 ``tags.uuid``），所以
"指向隐藏标签的别名"自动被第一项覆盖。实现见
``repositories/utils/visibility.py::hidden_closure_sql``。

依赖方向：``common ← (repositories / services / ui)``；本模块**不得**反向 import
``dto`` / ``repositories`` / ``services``。
"""

from uuid import UUID

__all__ = [
    "DUPLICATE_TAG_UUID",
    "HIDDEN_TAG_DISPLAY",
    "HIDDEN_TAG_NAME",
    "HIDDEN_TAG_UUID",
    "KEEP_TAG_UUID",
    "PROTECTED_TAG_UUIDS",
    "SYSTEM_TAG_ROOT_UUID",
]

#: 「被用户隐藏」标签的段名（ASCII，路径稳定；界面看 :data:`HIDDEN_TAG_DISPLAY`）。
HIDDEN_TAG_NAME: str = "hidden"
#: 「被隐藏」标签的展示名（界面看到的字）。
HIDDEN_TAG_DISPLAY: str = "隐藏"

#: 「被用户隐藏」标签的哨兵 uuid。**在总根下**（``parent_id IS NULL``）。
HIDDEN_TAG_UUID: UUID = UUID("00000000-0000-0000-0000-0000000000a1")

#: 系统标签的根（路径段名 ``__system__``，名字常量见
#: ``common/constants/dedupe.py::SYSTEM_TAG_ROOT``）。
SYSTEM_TAG_ROOT_UUID: UUID = UUID("00000000-0000-0000-0000-0000000000a2")

#: 「可能是重复」标签（``__system__/duplicate``）。
DUPLICATE_TAG_UUID: UUID = UUID("00000000-0000-0000-0000-0000000000a3")

#: 「优先保留」标签（``__system__/keep``）。
KEEP_TAG_UUID: UUID = UUID("00000000-0000-0000-0000-0000000000a4")

PROTECTED_TAG_UUIDS: frozenset[UUID] = frozenset({
    HIDDEN_TAG_UUID,
    SYSTEM_TAG_ROOT_UUID,
    DUPLICATE_TAG_UUID,
    KEEP_TAG_UUID,
})
"""焊死的系统标签：**不许硬删、不许软删、不许移动**（改名允许，身份按 uuid）。

* 硬删会 ``ON DELETE CASCADE`` 清掉 ``asset_tags`` 绑定 —— 被隐藏的资产会全部
  重现、重复标记会全部消失；
* 软删会让「隐藏标签在总根下」这个约定失去意义（而绑定还留着），语义变模糊；
* 移动会让「总根下的 hidden / 系统根」不再成立。

守卫在 ``service/tag/service.py``（拒绝时抛 :class:`TagProtected`）。
"""
