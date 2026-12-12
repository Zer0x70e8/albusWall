#
"""设备挂载基础设施：探测 / 提权执行 / 挂载服务 / 设备接入触发器。

为什么需要这一层
----------------
导入源（``ingest_source``）可以指向一个**还没插上**的外部设备。操作系统层面
只有两件可靠的事实：

1. **设备插没插上** —— ``/dev`` 里有没有节点、盘符存不存在，随时可查；
2. **某个挂载点上有没有东西** —— ``/proc/self/mounts`` / ``psutil.disk_partitions``。

"设备被挂载了"本身**不是**可直接观测的事件：挂载是用户 / udisks / fstab 的
副作用，没有任何跨平台的通知通道。所以整套设计以**设备接入**为触发信号：

::

    设备插入 ──→ DeviceTriggerService（轮询 /dev，见 device_trigger.py）
                    │ callback(source_id)
                    ▼
             trigger_refresh_signal
                    ▼
             SourceStateService.refresh_source
                    ▼
             设备在场？ ── 否 ──→ 源暂不可用（不跟踪、不扫描）
                    │ 是
                    ▼
             已挂在 mount_point？ ── 是 ──→ 直接扫描
                    │ 否
                    ▼
             MountService.mount()（按需提权，见 elevate.py）
                    ▼
             扫描 → 候选 → 导入

模块划分
--------
* :mod:`.detect`        —— 读操作系统事实（设备在场 / 挂载表 / 设备清单）；
* :mod:`.elevate`       —— 组命令 + 各平台"向用户要权限"的执行方式；
* :mod:`.service`       —— :class:`MountService`：挂载 / 卸载的唯一入口；
* :mod:`.device_trigger`—— :class:`DeviceTriggerService`：``DeviceTriggerHandler``
  的默认实现，把"设备插入 / 拔出"翻译成 ``update_callback``。

依赖方向：本包只依赖 ``albuswall.dto.trigger`` 与标准库 / ``psutil``，不认识
仓储、服务与 UI；接线在 ``infrastructure/trigger`` 与 ``service/source``。
"""

from .detect import (
    DeviceInfo,
    MountedVolume,
    device_node,
    device_present,
    find_mount,
    list_attached_devices,
    list_mounted_volumes,
)
from .device_trigger import DeviceTriggerService
from .elevate import (
    MountPermissionError,
    privilege_candidates,
    run_privileged,
)
from .service import MOUNT_TIMEOUT, DeviceMounter, MountError, MountService

__all__ = [
    "MOUNT_TIMEOUT",
    "DeviceInfo",
    "DeviceMounter",
    "DeviceTriggerService",
    "MountError",
    "MountPermissionError",
    "MountedVolume",
    "MountService",
    "device_node",
    "device_present",
    "find_mount",
    "list_attached_devices",
    "list_mounted_volumes",
    "privilege_candidates",
    "run_privileged",
]
