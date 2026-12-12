#
"""``MountService`` —— 挂载的唯一执行入口（设备 → 挂载点）。

它把三件事编排在一条路径上：

1. **已经挂着吗**（:func:`detect.find_mount`）—— 挂载状态永远是现查的事实，
   从来不缓存：用户随时可能在应用之外 ``umount``；
2. **设备在场吗**（:func:`detect.device_present`）—— 不在场就不是错误，
   而是"还没插上"，由调用方决定是否等待（见 ``SourceStateService``）；
3. **挂上去**（:func:`elevate.run_privileged`）—— 组 ``mount(8)`` 命令，
   按平台依次尝试提权通道，成功后**再验一次**挂载表。

为什么需要这一层而不是散在服务里：挂载是少数几个"要权限、要超时、要按平台
分支"的操作。把它收在一个类里，``SourceStateService`` 就只剩"什么时候该
挂载"的业务判断，两者的测试也互不牵连。

超时的取舍
----------
``MOUNT_TIMEOUT`` 同时覆盖"用户在弹出的认证对话框里输密码"的时间：挂载跑在
主线程的写路径上（信号回调 → 对账 → 挂载），超时太久会把窗口冻住。因此
交互式提权只在**免密 sudo 不可用**时才出现（见 ``elevate.py``），把"需要
人操作"的窗口压到最小。
"""

from __future__ import annotations

import platform
from pathlib import Path
from typing import Callable, Optional

from albuswall.log import getLogger

from . import detect as _detect
from .elevate import MountPermissionError, run_privileged
from .detect import MountedVolume

__all__ = ["MOUNT_TIMEOUT", "DeviceMounter", "MountError", "MountService"]

_logger = getLogger(__name__)

#: 一次挂载命令的超时（秒）。
#:
#: 挂载跑在源状态的写路径上（信号回调 → 对账 → 挂载），**没有超时就会把
#: GUI 挂死**：失联的网络盘 / ``mount`` 本身可以无限期不返回。超时按挂载
#: 失败处理，用户看到的是"挂载失败"，而不是"应用卡住"。
MOUNT_TIMEOUT = 30.0


class MountError(RuntimeError):
    """挂载失败（设备不在场 / 挂载点被占用 / 提权失败 / 命令超时 / 验证不过）。

    ``reason`` 是**机器可读**的短原因，供调用方分支与日志使用；
    面向用户的文案由 presenter / CLI 层拼装。
    """

    #: ``device_absent``   —— 设备没插上（不是错误配置，只是时机没到）
    #: ``occupied``        —— 挂载点已被别的设备占用
    #: ``invalid``         —— 参数非法（空挂载点 / 平台不支持的组合）
    #: ``mount_point_denied`` —— 挂载点目录建不出来 / 不可写
    #: ``permission``      —— 所有提权通道都失败
    #: ``timeout``         —— 命令超时
    #: ``verify_failed``   —— 命令返回 0 但挂载表里没有
    def __init__(
            self,
            message: str,
            *,
            device: Optional[str] = None,
            mount_point: Optional[str] = None,
            reason: str = "unknown",
            cause: Optional[BaseException] = None,
    ) -> None:
        self.device = device
        self.mount_point = mount_point
        self.reason = reason
        self.cause = cause
        super().__init__(
            message
            + (f" (device={device!r} mount_point={mount_point!r})" if device or mount_point else "")
        )


class MountService:
    """设备挂载执行器（无状态；可注入探测 / 执行函数以便测试）。"""

    def __init__(
            self,
            *,
            timeout: float = MOUNT_TIMEOUT,
            os_name: Optional[str] = None,
            present: Optional[Callable[[str], bool]] = None,
            find: Optional[Callable[[str], Optional[MountedVolume]]] = None,
            runner: Callable[..., object] = run_privileged,
    ) -> None:
        self._timeout = float(timeout)
        self._os_name = os_name
        self._present = present or _detect.device_present
        self._find = find or _detect.find_mount
        self._runner = runner

    # ------------------------------------------------------------------ 观测
    @property
    def os_name(self) -> str:
        return (self._os_name or platform.system()).lower()

    def is_device_present(self, device: Optional[str]) -> bool:
        """设备现在插着吗（委派给 :mod:`detect`，注入点可替换）。"""
        if not device:
            return False
        return self._present(device)

    def mounted_at(self, mount_point: Optional[str]) -> Optional[MountedVolume]:
        """该挂载点上当前挂着的东西（``None`` = 没挂载）。"""
        if not mount_point:
            return None
        return self._find(mount_point)

    def is_mounted(self, mount_point: Optional[str]) -> bool:
        return self.mounted_at(mount_point) is not None

    # ------------------------------------------------------------------ 挂载
    def mount(
            self,
            device: str,
            mount_point: str,
            *,
            fs_type: Optional[str] = None,
            options: Optional[str] = None,
    ) -> MountedVolume:
        """把 ``device`` 挂到 ``mount_point``，返回挂载后的挂载表条目。

        幂等：已经由同一设备挂着时直接返回，不执行任何命令。
        设备不在场抛 ``MountError(reason="device_absent")`` —— 这不是配置
        错误，"等设备插上再来"。

        Raises:
            MountError: 见 :class:`MountError.reason` 的取值表。
        """
        device = (device or "").strip()
        mount_point = (mount_point or "").strip()
        if not device or not mount_point:
            raise MountError(
                "device and mount_point are both required",
                device=device, mount_point=mount_point, reason="invalid",
            )

        existing = self.mounted_at(mount_point)
        if existing is not None:
            if self._same_device(existing.device, device):
                _logger.debug(
                    "Mount point %s already has device %s; nothing to do",
                    mount_point, device,
                )
                return existing
            raise MountError(
                f"mount point {mount_point} is already in use by "
                f"{existing.device!r}",
                device=device, mount_point=mount_point, reason="occupied",
            )

        if not self.is_device_present(device):
            raise MountError(
                f"device {device!r} is not attached",
                device=device, mount_point=mount_point, reason="device_absent",
            )

        if self.os_name == "windows":
            return self._mount_windows(device, mount_point)

        self._ensure_mount_point_dir(mount_point, device)

        command = self.build_command(device, mount_point, fs_type, options)
        _logger.info("Mounting %s at %s: %s",
                     device, mount_point, " ".join(command))
        try:
            self._runner(command, timeout=self._timeout)
        except MountPermissionError as exc:
            reason = "timeout" if exc.timed_out else "permission"
            raise MountError(
                f"failed to mount {device!r} at {mount_point!r}: {exc}",
                device=device, mount_point=mount_point,
                reason=reason, cause=exc,
            ) from exc

        verified = self.mounted_at(mount_point)
        if verified is None:
            raise MountError(
                f"mount command succeeded but {mount_point!r} is not in the "
                f"mount table",
                device=device, mount_point=mount_point, reason="verify_failed",
            )
        _logger.info("Mounted %s at %s", device, mount_point)
        return verified

    # ------------------------------------------------------------------ 内部
    def build_command(
            self,
            device: str,
            mount_point: str,
            fs_type: Optional[str] = None,
            options: Optional[str] = None,
    ) -> list[str]:
        """组平台挂载命令（**纯函数**，便于单测钉住参数顺序）。

        * Linux / macOS：``mount [-t FSTYPE] [-o OPTS] DEVICE MOUNTPOINT``；
          ``fs_type`` 为 ``auto`` / 空表示让系统自己判断（Linux 的 ``mount``
          默认就会探测）。
        * Windows 不走这里（见 :meth:`_mount_windows`）。
        """
        command = ["mount"]
        fstype = (fs_type or "").strip()
        if fstype and fstype.lower() != "auto":
            command += ["-t", fstype]
        opts = (options or "").strip()
        if opts:
            command += ["-o", opts]
        command += [device, mount_point]
        return command

    def _same_device(self, mounted_device: str, wanted: str) -> bool:
        """挂载表里的 device（通常是 ``/dev/sda1``）与配置里的标识是同一个吗。"""
        mounted_device = (mounted_device or "").strip()
        wanted = (wanted or "").strip()
        if not mounted_device or not wanted:
            return False
        if mounted_device == wanted:
            return True
        if self.os_name == "windows":
            return _detect.normalize_mount_point(mounted_device) == \
                _detect.normalize_mount_point(wanted)
        left = _detect.device_node(mounted_device) or mounted_device
        right = _detect.device_node(wanted) or wanted
        return left == right

    def _ensure_mount_point_dir(self, mount_point: str, device: str) -> None:
        """挂载点目录不存在就建出来；建不出来按"挂载点不可用"报错。"""
        path = Path(mount_point)
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise MountError(
                f"cannot create mount point {mount_point!r}: {exc}",
                device=device, mount_point=mount_point,
                reason="mount_point_denied", cause=exc,
            ) from exc
        if not path.is_dir():
            raise MountError(
                f"mount point {mount_point!r} is not a directory",
                device=device, mount_point=mount_point,
                reason="mount_point_denied",
            )

    def _mount_windows(self, device: str, mount_point: str) -> MountedVolume:
        """Windows：盘符 ↔ 网络共享（``net use``），设备型盘符不在这里动。

        * ``device=\\\\server\\share`` + ``mount_point=Z:`` → ``net use Z: ...``
          （SMB 客户端不需要提权）；
        * 设备本身已经是盘符（``Z:``）→ 盘符由系统分配，视为已挂载；
        * 其它组合报"不支持"，避免悄悄做错事。
        """
        is_unc = device.startswith("\\\\") or device.startswith("//")
        target = mount_point
        if len(target) == 2 and target[1] == ":":
            target = target + "\\"

        if not is_unc:
            if _detect.normalize_mount_point(device) == \
                    _detect.normalize_mount_point(target):
                return MountedVolume(
                    device=device, mount_point=target,
                )
            raise MountError(
                "on Windows only SMB shares can be mounted by the importer",
                device=device, mount_point=mount_point, reason="invalid",
            )

        command = ["net", "use", target.rstrip("\\"), device]
        _logger.info("Mounting %s at %s: %s",
                     device, target, " ".join(command))
        try:
            self._runner(command, timeout=self._timeout)
        except MountPermissionError as exc:
            reason = "timeout" if exc.timed_out else "permission"
            raise MountError(
                f"failed to map {device!r} to {target!r}: {exc}",
                device=device, mount_point=mount_point,
                reason=reason, cause=exc,
            ) from exc

        verified = self.mounted_at(target)
        if verified is None:
            raise MountError(
                f"net use succeeded but {target!r} is not in the mount table",
                device=device, mount_point=mount_point, reason="verify_failed",
            )
        return verified


#: 语义别名：服务层注入点用"执行器"这个名字更直白。
DeviceMounter = MountService
