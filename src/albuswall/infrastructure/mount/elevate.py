#
"""权限：怎么"向用户要权限"才能执行一次挂载。

挂载是特权操作，而应用通常以普通用户身份运行。三个平台各有各的**交互式提权**
通道，本模块把它们收敛成"候选命令列表 + 依次执行"：

========================  =========================================  ====================
平台                      提权通道                                    用户看到什么
========================  =========================================  ====================
Linux                     ``pkexec mount ...``（polkit agent）         polkit 认证对话框
                          ``sudo -n mount ...``（已免密 / 已缓存）     无提示
                          ``mount ...``（``/etc/fstab`` 里的 ``user``） 无提示
macOS                     ``osascript -e 'do shell script ... with   系统密码对话框
                          administrator privileges'``
                          ``mount ...``（已 root / 允许的挂载）        无提示
Windows                   ``net use Z: \\\\server\\share``（SMB 不需要提权）
                          设备型挂载走 ``ShellExecuteW(..., "runas")``  UAC 对话框
========================  =========================================  ====================

**为什么不是"什么都 sudo"**：GUI 进程里不能读终端密码；``sudo`` 只在已免密 /
已缓存凭据时可用，所以要放在 ``pkexec`` 之后、作为无提示的备选。反过来，
``pkexec`` 在没有 polkit agent 的会话里会直接失败，因此两个都要试。

**危险的部分刻意收窄**：本模块只接受**已经组装好的 argv 列表**（不是 shell
字符串），所以不存在拼接注入面；``osascript`` 那条路必须把 argv 变成 shell
命令，用 ``shlex.join`` 逐参数加引号，再做 AppleScript 字符串转义。
"""

from __future__ import annotations

import os
import platform
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Callable, Optional, Sequence

from albuswall.log import getLogger

__all__ = [
    "MountPermissionError",
    "attempted_commands",
    "privilege_candidates",
    "run_privileged",
]

_logger = getLogger(__name__)


class MountPermissionError(RuntimeError):
    """所有提权 / 执行方式都失败了。

    ``attempts`` 保留每条候选命令的失败原因（``argv`` + 短错误），
    **不**用于展示给最终用户（那是 presenter 的事），只用于日志与诊断。
    """

    def __init__(
            self,
            message: str,
            *,
            attempts: Sequence["Attempt"] = (),
            timed_out: bool = False,
    ) -> None:
        self.attempts = list(attempts)
        self.timed_out = timed_out
        detail = "; ".join(
            f"{shlex.join(a.argv)} -> {a.error}" for a in self.attempts
        )
        super().__init__(message + (f" [{detail}]" if detail else ""))


@dataclass(frozen=True)
class Attempt:
    """一次候选命令的执行结果摘要。"""

    argv: tuple[str, ...]
    returncode: int = 0
    error: str = field(default="")


# --------------------------------------------------------------------------- #
# 会话 / 身份探测
# --------------------------------------------------------------------------- #

def _os_name() -> str:
    return platform.system().lower()


def _has_graphical_session(env: Optional[dict[str, str]] = None) -> bool:
    """当前进程能不能弹认证对话框（决定要不要把 ``pkexec`` 排在前面）。"""
    env = os.environ if env is None else env
    return bool(
        env.get("WAYLAND_DISPLAY")
        or env.get("DISPLAY")
        or env.get("XDG_CURRENT_DESKTOP")
    )


def _is_root() -> bool:
    geteuid = getattr(os, "geteuid", None)
    if geteuid is None:  # Windows
        return False
    try:
        return geteuid() == 0
    except OSError:  # pragma: no cover - 极端环境
        return False


# --------------------------------------------------------------------------- #
# 候选命令
# --------------------------------------------------------------------------- #

#: ``sudo -n`` 探测结果缓存（进程级）。None = 还没探过。
_SUDO_PASSWORDLESS: Optional[bool] = None


def _probe_sudo_passwordless(
        which: Callable[[str], Optional[str]],
        *,
        timeout: float = 5.0,
) -> bool:
    """``sudo -n true`` 能过吗（= 不需要用户输密码）。结果进程内缓存一次。

    这是一次**只读探测**：不挂载、不改任何东西。失败（需要密码 / 无 sudo）
    就是 False，不影响后面的 ``pkexec`` 路径。
    """
    global _SUDO_PASSWORDLESS
    if _SUDO_PASSWORDLESS is not None:
        return _SUDO_PASSWORDLESS
    sudo = which("sudo")
    if sudo is None:
        _SUDO_PASSWORDLESS = False
        return False
    try:
        result = subprocess.run(
            [sudo, "-n", "true"],
            check=False, capture_output=True, text=True, timeout=timeout,
        )
        _SUDO_PASSWORDLESS = result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        _SUDO_PASSWORDLESS = False
    return _SUDO_PASSWORDLESS


def privilege_candidates(
        argv: Sequence[str],
        *,
        os_name: Optional[str] = None,
        which: Callable[[str], Optional[str]] = shutil.which,
        has_gui: Optional[bool] = None,
        env: Optional[dict[str, str]] = None,
        sudo_ok: Optional[bool] = None,
) -> list[list[str]]:
    """返回**按优先级排列**的候选命令，逐个尝试直到成功。

    ``argv`` 是完整的命令（例如 ``["mount", "-t", "ntfs", "/dev/sda1", "/mnt/x"]``），
    本函数只在它前面加提权前缀，不改它本身。

    顺序理由见模块 docstring：免密的 ``sudo -n`` 最省事（无交互），其次是
    能弹框的 ``pkexec`` / ``osascript``（用户在场 → 直接授权），最后的裸命令
    用于 ``/etc/fstab`` 已带 ``user`` 选项的老式配置。

    ``sudo_ok`` 只给测试 / 上层缓存用：``None`` = 现场探测（进程内缓存一次）。
    """
    command = list(argv)
    if not command:
        raise ValueError("privilege_candidates() needs a non-empty argv")

    name = (os_name or _os_name()).lower()
    graphical = _has_graphical_session(env) if has_gui is None else has_gui

    if _is_root():
        return [command]

    if name == "windows":
        # 盘符分配 / UAC 不在命令行里做（见 service.py 的 ShellExecute 分支）；
        # 这里保持原样，调用方自己决定要不要走提权。
        return [command]

    if name == "darwin":
        candidates: list[list[str]] = []
        if graphical:
            candidates.append(_osascript_wrapper(command))
        candidates.append(command)
        return candidates

    # Linux（以及其它 POSIX）：能免密 sudo 就先用它；否则走 pkexec 的
    # polkit 对话框；最后是没有提权前缀的裸命令（fstab ``user`` 选项）。
    candidates: list[list[str]] = []
    sudo = which("sudo")
    sudo_passwordless = (
        _probe_sudo_passwordless(which) if sudo_ok is None else bool(sudo_ok)
    ) and bool(sudo)
    if sudo_passwordless:
        candidates.append(["sudo", "-n", *command])
    if graphical and which("pkexec"):
        candidates.append(["pkexec", *command])
    if sudo and not sudo_passwordless:
        candidates.append(["sudo", "-n", *command])
    candidates.append(command)
    return candidates


def _osascript_wrapper(command: Sequence[str]) -> list[str]:
    """macOS：``osascript`` + ``do shell script ... with administrator privileges``。

    ``shlex.join`` 保证每个参数独立加引号；AppleScript 字符串里还要再转义
    反斜杠与双引号 —— 这是唯一一处把 argv 变成 shell 文本的地方，改动前
    请确认转义仍然成立。
    """
    script = shlex.join(list(command))
    escaped = script.replace("\\", "\\\\").replace('"', '\\"')
    return [
        "/usr/bin/osascript",
        "-e",
        f'do shell script "{escaped}" with administrator privileges',
    ]


# --------------------------------------------------------------------------- #
# 执行
# --------------------------------------------------------------------------- #

def run_privileged(
        argv: Sequence[str],
        *,
        timeout: float = 30.0,
        attempts_sink: Optional[list[Attempt]] = None,
        **candidate_kwargs,
) -> subprocess.CompletedProcess[str]:
    """按 :func:`privilege_candidates` 的顺序执行，第一个成功即返回。

    Raises:
        MountPermissionError: 全部候选都失败 / 超时。``attempted_commands``
            可取回每条候选的失败摘要。
    """
    attempts: list[Attempt] = []
    timed_out = False

    for candidate in privilege_candidates(argv, **candidate_kwargs):
        try:
            result = subprocess.run(
                candidate,
                check=False,
                capture_output=True,
                text=True,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            timed_out = True
            attempts.append(
                Attempt(tuple(candidate), error=f"timed out after {timeout:.0f}s")
            )
            _logger.warning("Command timed out: %s", shlex.join(candidate))
            continue
        except OSError as exc:
            attempts.append(Attempt(tuple(candidate), error=str(exc)))
            _logger.debug("Command could not start: %s (%s)",
                          shlex.join(candidate), exc)
            continue

        if result.returncode == 0:
            _logger.debug("Command succeeded: %s", shlex.join(candidate))
            if attempts_sink is not None:
                attempts_sink.extend(attempts)
                attempts_sink.append(Attempt(tuple(candidate), 0, ""))
            return result

        error = (result.stderr or result.stdout or "").strip()
        attempts.append(Attempt(tuple(candidate), result.returncode, error))
        # 「为什么提权失败」的全部答案都在 stderr 里。以前这条是 DEBUG —— 于是
        # 默认级别下用户只看到 MountError("every way of running the command
        # failed")，永远看不到原因。失败就是 WARNING，且截断 stderr。
        _logger.warning(
            "privileged command failed: rc=%d cmd=%s stderr=%s",
            result.returncode, shlex.join(candidate), error[:500] or "-",
        )

    if attempts_sink is not None:
        attempts_sink.extend(attempts)

    raise MountPermissionError(
        "every way of running the command failed"
        + (" (a command timed out)" if timed_out else ""),
        attempts=attempts,
        timed_out=timed_out,
    )


def attempted_commands(exc: BaseException) -> list[str]:
    """诊断辅助：把异常里的候选命令摊成可读字符串（日志用）。"""
    attempts = getattr(exc, "attempts", None) or []
    return [shlex.join(a.argv) for a in attempts]
