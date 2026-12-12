#
"""操作系统事实层：设备在不在、挂在哪儿、有哪些可选的设备。

本模块**只读**：不挂载、不提权、不写库。所有判断都以操作系统为准 ——
配置里写的是"我希望这个源来自哪个设备"，这里回答的是"现在是什么情况"。

为什么设备在场和挂载状态要分开
------------------------------
* **设备在场**（:func:`device_present`）是可靠、廉价的观测：``/dev`` 里有
  没有节点、Windows 盘符存不存在。
* **挂载状态**（:func:`find_mount`）只是"某设备 *现在* 出现在挂载表里"，
  它不是事件 —— 用户可能在应用启动后又手动 ``umount`` 了。因此应用把
  "扫描时机"绑在**设备接入**上（见 :mod:`.device_trigger`），挂载与否每次
  都现查。

设备标识（``ingest_source.device``）的可写法见
:func:`albuswall.utils.path.is_valid_device`；本模块负责把它**解析成设备
节点**，以便和挂载表里的 ``part.device`` 比较。
"""

from __future__ import annotations

import os
import platform
import socket
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional

from albuswall.log import getLogger

__all__ = [
    "DeviceInfo",
    "MountedVolume",
    "device_node",
    "device_present",
    "find_mount",
    "list_attached_devices",
    "list_mounted_volumes",
    "normalize_mount_point",
]

_logger = getLogger(__name__)

#: ``mount(8)`` 原生支持的标签前缀（Linux）。这些写法会解析到
#: ``/dev/disk/by-<tag>/`` 下的符号链接。
_TAG_PREFIXES: tuple[str, ...] = (
    "UUID=", "LABEL=", "PARTUUID=", "PARTLABEL=",
)

#: 不当作"用户可用的存储设备"的块设备前缀（回环 / 内存盘 / 设备映射 / 光驱）。
_IGNORED_BLOCK_PREFIXES: tuple[str, ...] = (
    "loop", "ram", "zram", "dm-", "sr", "md", "nbd",
)


@dataclass(frozen=True)
class MountedVolume:
    """挂载表里的一行（只保留判断需要的字段）。"""

    device: str
    mount_point: str
    fstype: str = ""
    options: str = ""

    @property
    def norm_mount_point(self) -> str:
        return normalize_mount_point(self.mount_point)


@dataclass(frozen=True)
class DeviceInfo:
    """可以写进 ``ingest_source.device`` 的一条设备描述。"""

    identifier: str
    node: Optional[str] = None
    label: Optional[str] = None
    uuid: Optional[str] = None
    fstype: Optional[str] = None
    size: int = 0
    mount_point: Optional[str] = None

    def as_dict(self) -> dict[str, object]:
        return {
            "identifier": self.identifier,
            "node": self.node,
            "label": self.label,
            "uuid": self.uuid,
            "fstype": self.fstype,
            "size": self.size,
            "mount_point": self.mount_point,
        }


# --------------------------------------------------------------------------- #
# 平台判定
# --------------------------------------------------------------------------- #

def _os_name() -> str:
    """``"linux"`` / ``"darwin"`` / ``"windows"``（测试可 monkeypatch）。"""
    return platform.system().lower()


def _is_windows() -> bool:
    return os.name == "nt"


# --------------------------------------------------------------------------- #
# 挂载表
# --------------------------------------------------------------------------- #

def normalize_mount_point(mount_point: str) -> str:
    """挂载点的比较口径：去掉尾部分隔符、Windows 下统一大小写与分隔符。

    ``/media/data`` 与 ``/media/data/`` 是同一个挂载点，配置里写成哪种都行。
    """
    if not mount_point:
        return ""
    text = str(mount_point).strip()
    if _is_windows():
        # ``Z:`` / ``Z:\`` / ``z:\`` 统一成 ``Z:\``
        if len(text) == 2 and text[1] == ":":
            text += "\\"
        return os.path.normcase(os.path.normpath(text))
    while len(text) > 1 and text.endswith("/"):
        text = text[:-1]
    return os.path.normpath(text)


def list_mounted_volumes() -> list[MountedVolume]:
    """当前挂载表（读操作系统，不读缓存）。

    * POSIX：``psutil.disk_partitions(all=True)`` —— **必须**是 ``all=True``，
      否则 NFS / CIFS / FUSE 这些网络与用户态文件系统会被过滤掉，而它们正是
      ``ingest_source`` 最可能用的；
    * Windows：``all=False``（``all=True`` 会把一堆无盘符的伪设备算进来）。

    ``psutil`` 不可用（极端裁剪环境）时退回解析 ``/proc/self/mounts``。
    """
    volumes: list[MountedVolume] = []
    try:
        import psutil  # 局部 import：探测失败不应该让整个模块炸掉

        for part in psutil.disk_partitions(all=not _is_windows()):
            volumes.append(
                MountedVolume(
                    device=part.device or "",
                    mount_point=part.mountpoint or "",
                    fstype=part.fstype or "",
                    options=part.opts or "",
                )
            )
        return volumes
    except Exception:  # noqa: BLE001 —— psutil 缺席 / 平台不支持
        _logger.debug("psutil.disk_partitions unavailable; using /proc", exc_info=True)

    return _read_proc_mounts()


def _read_proc_mounts() -> list[MountedVolume]:
    """Linux 兜底：解析 ``/proc/self/mounts``（字段用空格分隔，空格转义成 ``\\040``）。"""
    path = Path("/proc/self/mounts")
    if not path.is_file():
        return []
    volumes: list[MountedVolume] = []
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) < 3:
                continue
            device = parts[0].replace("\\040", " ")
            mount_point = parts[1].replace("\\040", " ")
            volumes.append(
                MountedVolume(
                    device=device,
                    mount_point=mount_point,
                    fstype=parts[2],
                    options=parts[3] if len(parts) > 3 else "",
                )
            )
    except OSError:
        _logger.warning("Failed to read /proc/self/mounts", exc_info=True)
    return volumes


def find_mount(mount_point: Optional[str]) -> Optional[MountedVolume]:
    """该挂载点上**当前**挂着的东西；没挂载（或参数为空）返回 ``None``。"""
    if not mount_point:
        return None
    wanted = normalize_mount_point(mount_point)
    for volume in list_mounted_volumes():
        if volume.norm_mount_point == wanted:
            return volume
    return None


# --------------------------------------------------------------------------- #
# 设备标识 → 设备节点
# --------------------------------------------------------------------------- #

def _linux_tag_path(spec: str) -> Optional[Path]:
    """``UUID=xxx`` → ``/dev/disk/by-uuid/xxx``（``LABEL=`` 同理）。"""
    for prefix in _TAG_PREFIXES:
        if spec.startswith(prefix):
            tag, value = prefix[:-1].lower(), spec[len(prefix):]
            return Path("/dev/disk") / f"by-{tag}" / value
    return None


def device_node(spec: Optional[str]) -> Optional[str]:
    """把配置里的设备标识解析成**设备节点路径**（解析不出来返回 ``None``）。

    * ``UUID=...`` / ``LABEL=...`` 等 → ``/dev/disk/by-*/...`` 的真实目标；
    * ``/dev/...``                   → 自身（``realpath`` 归一）；
    * ``disk2s1``（macOS）           → ``/dev/disk2s1``；
    * ``Z:`` / ``Z:\\``（Windows）   → ``Z:\\``；
    * SMB / UNC 共享（``//server/share``）**没有**设备节点 → ``None``
      （挂载表里它的 device 就是共享路径本身，比较时按原样匹配）。
    """
    if not spec:
        return None
    text = spec.strip()
    if not text:
        return None

    if text.startswith("//") or text.startswith("\\\\"):
        return None

    if _is_windows():
        return text

    linux_tag = _linux_tag_path(text)
    if linux_tag is not None:
        try:
            resolved = linux_tag.resolve(strict=True)
        except OSError:
            return None
        return str(resolved)

    if text.startswith("/dev/"):
        try:
            return str(Path(text).resolve(strict=True))
        except OSError:
            return text

    if text.startswith("disk") and text[4:5].isdigit():
        return f"/dev/{text}"

    return None


# --------------------------------------------------------------------------- #
# 设备在场判定
# --------------------------------------------------------------------------- #

def _socket_reachable(host: str, port: int = 445, timeout: float = 1.0) -> bool:
    """SMB 服务端口探测（网络共享"插没插上"的可观测代理）。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _unc_host(spec: str) -> Optional[str]:
    """``//server/share`` / ``\\\\server\\share`` → ``server``。"""
    text = spec.strip()
    if text.startswith("//"):
        parts = text[2:].split("/")
    elif text.startswith("\\\\"):
        parts = text[2:].split("\\")
    else:
        return None
    host = parts[0].strip() if parts else ""
    return host or None


def device_present(device: Optional[str]) -> bool:
    """设备**现在**插着吗？（不判断是否已挂载）

    这是整套设备触发的地基：操作系统上"设备插没插上"随时可查，而"设备被
    挂载了"不是可观测事件，因此扫描时机绑在这个判断上。

    平台口径：

    * **Linux**：``UUID=`` / ``LABEL=`` 等先解析到 ``/dev/disk/by-*``，再判断
      节点存在；网络共享探测 445 端口；
    * **macOS**：``/dev/diskXsY`` 存在，或 ``diskutil info`` 返回 0；
    * **Windows**：盘符可访问（``os.path.exists``），网络共享探测 445 端口。

    任何探测异常都按"不在场"处理，并记一次 debug —— 探测本身不该抛，
    调用方是常驻轮询线程。
    """
    if not device or not device.strip():
        return False
    spec = device.strip()

    host = _unc_host(spec)
    if host is not None:
        present = _socket_reachable(host)
        _logger.trace("UNC %s reachable=%s", spec, present)
        return present

    if _os_name() == "windows":
        target = spec if spec.endswith("\\") or spec.endswith("/") else spec
        try:
            return os.path.exists(target)
        except OSError:
            return False

    node = device_node(spec)
    if node is not None and Path(node).exists():
        return True

    if _os_name() == "darwin":
        return _diskutil_ok(spec)

    # node 解析不出来时，退回"字面路径存在"这一条兜底
    try:
        return Path(spec).exists()
    except OSError:
        return False


def _diskutil_ok(spec: str) -> bool:
    """macOS：``diskutil info <spec>`` 退出码 0 即视为在场。"""
    import subprocess

    try:
        result = subprocess.run(
            ["diskutil", "info", spec],
            capture_output=True, text=True, timeout=5.0, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


# --------------------------------------------------------------------------- #
# 设备清单（UI 下拉框 / 诊断用）
# --------------------------------------------------------------------------- #

def list_attached_devices() -> list[DeviceInfo]:
    """列出当前可以选择的存储设备（分区级，带 UUID / LABEL / 挂载点）。

    * **Linux**：``lsblk -J``（拿得到 UUID / LABEL / FSTYPE，是给用户挑
      ``UUID=`` 写法的最快路径）；``lsblk`` 缺席时退回 ``/sys/class/block``；
    * **macOS**：``diskutil list`` 的纯文本解析过于脆弱，这里返回空表 ——
      用户可以手写 ``disk2s1``，与命令行的体验一致；
    * **Windows**：``os.listdrives()``。

    本函数**不抛异常**：它服务于 UI 与诊断，失败就是"暂时没有可选项"。
    """
    try:
        if _os_name() == "linux":
            devices = _list_linux_devices()
            if devices:
                return devices
            return _list_linux_sysfs_devices()
        if _os_name() == "windows":
            return _list_windows_devices()
        return []
    except Exception:  # noqa: BLE001 —— 见 docstring
        _logger.debug("Failed to enumerate attached devices", exc_info=True)
        return []


def _list_linux_devices() -> list[DeviceInfo]:
    import json
    import shutil
    import subprocess

    lsblk = shutil.which("lsblk")
    if lsblk is None:
        return []
    result = subprocess.run(
        [
            lsblk, "-J", "-b", "-p", "-o",
            "NAME,KNAME,TYPE,SIZE,FSTYPE,LABEL,UUID,MOUNTPOINT",
        ],
        capture_output=True, text=True, timeout=10.0, check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        return []
    payload = json.loads(result.stdout)
    volumes = list_mounted_volumes()
    by_node = {
        normalize_mount_point(volume.device): volume
        for volume in volumes
    }

    devices: list[DeviceInfo] = []

    def _visit(items: Iterable[dict]) -> None:
        for item in items:
            if item.get("type") in ("part", "disk", "crypt"):
                node = item.get("name") or ""
                # 整盘（下面还有分区）与交换分区都不是"素材来源"，跳过
                whole_disk = (
                        item.get("type") == "disk"
                        and _is_whole_disk_with_parts(item)
                )
                if not whole_disk and not _is_not_storage(item):
                    devices.append(
                        DeviceInfo(
                            identifier=_device_identifier(item),
                            node=node or None,
                            label=item.get("label") or None,
                            uuid=item.get("uuid") or None,
                            fstype=item.get("fstype") or None,
                            size=int(item.get("size") or 0),
                            mount_point=item.get("mountpoint") or None,
                        )
                    )
            nested = item.get("children")
            if isinstance(nested, list):
                _visit(nested)

    _visit(payload.get("blockdevices") or [])
    # 用挂载表兜底补 MOUNTPOINT（lsblk 老版本可能不给）
    enriched: list[DeviceInfo] = []
    for info in devices:
        mount_point = info.mount_point
        if mount_point is None and info.node:
            volume = by_node.get(normalize_mount_point(info.node))
            mount_point = volume.mount_point if volume else None
        enriched.append(
            DeviceInfo(
                identifier=info.identifier,
                node=info.node,
                label=info.label,
                uuid=info.uuid,
                fstype=info.fstype,
                size=info.size,
                mount_point=mount_point,
            )
        )
    enriched.sort(key=lambda d: d.identifier)
    return enriched


def _is_whole_disk_with_parts(item: dict) -> bool:
    children = item.get("children")
    return isinstance(children, list) and bool(children)


def _is_not_storage(item: dict) -> bool:
    """交换分区 / 光驱之类不可当"素材来源"的条目。"""
    if (item.get("fstype") or "").lower() == "swap":
        return True
    return (item.get("mountpoint") or "") == "[SWAP]"


def _device_identifier(item: dict) -> str:
    """优先给 ``UUID=`` 写法：设备名会变，UUID 不会。"""
    uuid = item.get("uuid")
    if uuid:
        return f"UUID={uuid}"
    label = item.get("label")
    if label:
        return f"LABEL={label}"
    return str(item.get("name") or "")


def _list_linux_sysfs_devices() -> list[DeviceInfo]:
    """``/sys/class/block`` 兜底：只有设备节点与大小，没有 UUID / LABEL。"""
    root = Path("/sys/class/block")
    if not root.is_dir():
        return []
    volumes = list_mounted_volumes()
    by_node = {
        normalize_mount_point(volume.device): volume.mount_point for volume in volumes
    }
    devices: list[DeviceInfo] = []
    for entry in sorted(root.iterdir()):
        name = entry.name
        if name.startswith(_IGNORED_BLOCK_PREFIXES):
            continue
        node = f"/dev/{name}"
        try:
            size = int((entry / "size").read_text(encoding="utf-8").strip()) * 512
        except (OSError, ValueError):
            size = 0
        devices.append(
            DeviceInfo(
                identifier=node,
                node=node,
                size=size,
                mount_point=by_node.get(normalize_mount_point(node)),
            )
        )
    return devices


def _list_windows_devices() -> list[DeviceInfo]:
    devices: list[DeviceInfo] = []
    listdrives = getattr(os, "listdrives", None)
    if listdrives is None:  # pragma: no cover - Python < 3.12
        return devices
    volumes = list_mounted_volumes()
    by_point = {volume.norm_mount_point: volume for volume in volumes}
    for drive in listdrives():
        try:
            usage = __import__("shutil").disk_usage(drive)
        except OSError:
            usage = None
        volume = by_point.get(normalize_mount_point(drive))
        devices.append(
            DeviceInfo(
                identifier=drive.rstrip("\\"),
                node=drive,
                label=volume.device if volume else None,
                fstype=volume.fstype if volume else None,
                size=int(usage.total) if usage is not None else 0,
                mount_point=drive,
            )
        )
    return devices
