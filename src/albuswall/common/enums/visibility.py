#
"""可见性枚举：**资产为什么该被藏起来**（唯一一份定义）。

为什么需要"原因"而不是一个 ``is_void`` 布尔
--------------------------------------------
"看不见"在库里有很多来源，它们的**持久性**和**语义**完全不同：

==============================  ========  ==============================================
原因                             性质       谁维护
==============================  ========  ==============================================
``DELETED``                     持久       ``assets.is_deleted``（回收站，30 天后清）
``SOURCE_DELETED``              持久       ``ingest_source.is_deleted``（整源下线）
``USER_HIDDEN``                 持久       ``assets.is_hidden``（用户主动藏起来）
``SOURCE_OFFLINE``              运行时     ``SourceAvailability``（拔盘 / 挂载失败 / 目录消失）
==============================  ========  ==============================================

把它们摊成枚举之后：

* 读路径只有**一个**开关（:class:`~albuswall.dto.visibility.AssetVisibility`），
  不再每加一种"看不见"就多一个布尔参数（``include_deleted`` /
  ``include_offline`` / ``include_hidden`` …）；
* SQL 条件由 :func:`albuswall.repositories.utils.visibility.visible_where`
  单点生成，持久原因直接进 WHERE，运行时原因按传入快照拼排除集；
* 诊断（CLI / 日志）可以说清"这张为什么看不见"，而不是只能说"不可见"。

前三条是**持久事实**（在库里），第四条是**瞬时事实**（只在内存里），这个区别
决定了谁能拼进默认谓词、谁必须由服务层注入 —— 见 ``visible_where`` 的 docstring。
"""

from __future__ import annotations

from enum import Enum

__all__ = ["DELETED_REASONS", "HiddenReason"]


class HiddenReason(str, Enum):
    """资产被隐藏的原因（可叠加：一张图可以既软删又源离线）。"""

    DELETED = "deleted"
    """资产本身软删（在回收站里）。"""

    SOURCE_DELETED = "source_deleted"
    """资产所属导入源被软删（整源下线）。"""

    USER_HIDDEN = "user_hidden"
    """用户主动隐藏（不想删、不想打标签，就是不想看见）。"""

    SOURCE_OFFLINE = "source_offline"
    """资产所属导入源**此刻**离线（拔盘 / 挂载失败 / 目录消失）。"""

    @property
    def is_runtime(self) -> bool:
        """是否是运行时事实（只在内存里，不落库）。"""
        return self is HiddenReason.SOURCE_OFFLINE

    @property
    def is_persistent(self) -> bool:
        """是否是持久事实（库里有列/行表达）。"""
        return not self.is_runtime


#: 与"删除"同义的那一组：回收站场景要一次放行两条。
#: （源被软删意味着整源资产不可见，所以单放行 ``DELETED`` 不够。）
DELETED_REASONS: frozenset[HiddenReason] = frozenset({
    HiddenReason.DELETED,
    HiddenReason.SOURCE_DELETED,
})
