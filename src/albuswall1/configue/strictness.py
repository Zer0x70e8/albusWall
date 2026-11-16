#
"""类型转换的**容错策略**：一个架构级决策，不是每个分支各管各的。

为什么要有这一层
================

读方向（文本 → typed 值）失败时，有三种合理的处置：

``STRICT``
    任何转换失败都抛 ``ValueError``。与整体 fail-fast 承诺一致：写错的类型当场
    炸出来，而不是让业务代码在 ``if x is None`` 处「合法」通过、最后在别处炸。
``TOLERANT``
    **只**容忍 ``Optional[X]``（声明里带 ``None`` 的类型）：转换失败回落 ``None``
    ——「这个字段可以不填」本来就是声明方说过的。普通 ``Union``（``int | str``）
    失败仍然抛：那种情况下「猜一个分支」就是静默丢信息。
``LEGACY``
    历史行为：``Union`` / ``Optional`` 全部分支失败时返回 ``None``。保留它是为了
    迁移期不改变既有配置文件的解读方式。

写方向（typed 值 → 文本 / JSON）**不受**本策略影响：``_deconvert`` /
``dump`` 的静默降级是被明令禁止的（写坏配置比写失败痛得多，C5）。所以
``STRICT`` 不等于「读写都严格」，它只描述**读**。

两个默认值，不是一件事
======================

**装配层的默认是 ``STRICT``**（:data:`SPEC_STRICTNESS`）：新装配
（``registry_config()`` / ``ConfigSpec``）产出的 ``Configue`` 一律严格读，
写错类型当场炸。这是应用自己的意图，也是本批迁移的目标。

**``Configue.__init__`` 的默认仍是 ``LEGACY``**（:data:`DEFAULT_STRICTNESS`）：
直接构造 ``Configue`` 的外部 / 遗留调用方看到的行为一个字都没变——它们没有
``spec``，不该被装配层的策略静默改掉；想严格就显式传 ``strictness=STRICT``。

下一个 release 把 :data:`DEFAULT_STRICTNESS` 也翻成 ``STRICT`` 并删除
``LEGACY`` 分支（见两个常量的 TODO）。

迁移期辅助
==========

新装配可以通过 ``ConfigSpec.strictness``（或 ``Configue(strictness=...)``）
显式选 ``STRICT``；``LEGACY`` 分支在 ``coercion.unions`` 里带
``# TODO(remove in 0.x+1)`` 标记（``coercion/unions.py``、``coercion/containers.py``）。
"""

from __future__ import annotations

from enum import Enum

__all__ = ["Strictness", "DEFAULT_STRICTNESS", "SPEC_STRICTNESS"]


class Strictness(Enum):
    """读方向的容错级别（语义见模块 docstring）。

    ``value`` 是给日志 / 序列化用的短名，比较请用成员身份（``is`` / ``==``）。
    """

    #: 失败即抛 ``ValueError``（fail-fast；下一次发布的默认值）。
    STRICT = "strict"
    #: 只容忍 ``Optional[X]``：转换失败回落 ``None``，其余仍抛。
    TOLERANT = "tolerant"
    #: 历史行为：``Union`` / ``Optional`` 全失败时返回 ``None``。
    LEGACY = "legacy"

    def __str__(self) -> str:
        return self.value


#: **``Configue.__init__`` 的默认**（外部 / 遗留调用方）。
#:
#: 直接构造 ``Configue`` 的代码没有 ``spec``，所以它的默认值只服务于「行为
#: 不变」；装配层**不**用它（见 :data:`SPEC_STRICTNESS`）。
#:
#: TODO(flip to STRICT)：一个 release 之后改成 ``Strictness.STRICT``，并删除
#: ``LEGACY`` 分支（``coercion/unions.py``、``coercion/containers.py``）。
DEFAULT_STRICTNESS: Strictness = Strictness.LEGACY

#: **装配层的默认**（``ConfigSpec.strictness`` / ``registry_config()``）。
#:
#: 新装配一律走严格读：``albuswall1`` 自己的配置（``main.py`` → ``setup_config``）
#: 就是这个路径，所以应用内部是 ``STRICT``；「兼容默认走 ``LEGACY``」只针对
#: 不经装配、直接构造 ``Configue`` 的遗留调用方。两条路径由**一个 spec 字段**
#: 决定，不会各自漂移。
SPEC_STRICTNESS: Strictness = Strictness.STRICT
