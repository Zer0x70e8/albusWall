#
"""可用性域：把「源现在还在线吗」翻译成读路径能用的问题。

为什么单独一个包
----------------
"源现在在线吗"这个事实的**产地**只有一个（``SourceStateService``：它本来
就要判定"该不该跟踪"），但**消费者**在两个方向：

* 读路径（相册列表 / 缩略图）需要一份"当前离线源 id"清单，把它拼进 SQL；
* 诊断（CLI / 日志）需要"某个源 / 某张资产现在什么状态"。

把这层塞进任何一方都会造成不该有的 import 边（读路径不该认识挂载与设备
探测；源域不该认识 assets）。因此本包只做一件事：**翻译**，两侧都只认它。

在统一可见性里的位置
--------------------
"看不见"共有四种原因（``HiddenReason``）：资产软删、源软删、用户主动隐藏、
源此刻离线。前三种是**持久事实**（库里有列/行），SQL 自己就能算；只有
"源离线"是**瞬时事实**，必须由本服务注入。

因此读路径的统一过滤器 :class:`~albuswall.dto.visibility.AssetVisibility`
里，本服务提供的是那一段**事实**（``offline_sources``），而不是策略 ——
策略（要不要放行拔盘）由调用方给，服务层用
``ViewService._visibility`` 把两者合成一个对象。

边界
----
* 本包**不**持有一份自己的可用性副本（避免"两份状态谁先更新"的竞态）：
  每次都问 :class:`~albuswall.service.source.state.service.SourceStateService`；
* 本包**不**做判定（设备在场 / 挂载 / 目录检查都在源域），只做查询与
  事件转发；
* 本包**不** import 其它服务包（``source`` / ``view`` / ``thumbnail``），
  依赖以鸭子类型的构造参数注入，装配在 ``service/__init__.py``。

用法
----
::

    exclude = availability.offline_source_ids()      # 拼进 SQL
    availability.asset_state_of(uuid)               # 单张资产的状态
    availability.offline_asset_uuids(limit=50)      # 离线源下的资产清单
"""

from .service import AvailabilityService

__all__ = ["AvailabilityService"]
