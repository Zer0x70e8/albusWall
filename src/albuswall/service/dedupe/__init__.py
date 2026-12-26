#
"""去重域服务：同源内找重复、打系统标签、同步「可能重复」相册（本模块只做再导出）。

三层，职责严格向下依赖：

::

    rules.py    源规则（ingest_source.dedupe_rules）：触发条件 + 是否参与 / 标签
    service.py  DedupeService：分组 → 过规则 → 选保留者 → 打标签 → 广播
    __init__.py 再导出

依赖方向：``service → repositories``（仓储只在 ``TYPE_CHECKING`` 里出现，
运行时鸭子类型）。本包**不** import 其它服务包 —— 与导入链路只在装配层通过
信号相遇::

    ImportService.assets_imported ─→ DedupeService.run()
    SourceService.source_changed  ─→ DedupeService.reload_rules()

条件匹配（``match`` 的三个条件组）与导入规则共用
:mod:`albuswall.service.rule_match`：同一个 JSON 在两处必须给出同一种判定。

判定结果的两处落点：

* **标签**：``__system__/duplicate``（每个重复项）与 ``__system__/keep``
  （优先保留者），常量在 :mod:`albuswall.common.constants.dedupe`；
* **虚拟相册**：``duplicate`` 库视图（成员 = 挂着重复标签的资产），见
  ``service/view/service.py``。
"""

from .rules import (
    DEFAULT_KEEP_TAGS,
    DEFAULT_TAGS,
    DedupeRule,
    DedupeRuleSet,
    DedupeRuleSnapshot,
    DedupeTarget,
)
from .service import DedupeService, keep_rank, pick_keep

__all__ = [
    "DEFAULT_KEEP_TAGS",
    "DEFAULT_TAGS",
    "DedupeRule",
    "DedupeRuleSet",
    "DedupeRuleSnapshot",
    "DedupeService",
    "DedupeTarget",
    "keep_rank",
    "pick_keep",
]
