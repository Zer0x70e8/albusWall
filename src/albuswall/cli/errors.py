#
"""cli 的错误家族：两侧各一棵，都是 ``core.AppError`` 的派生。

``AppError`` 的 code 注册表是**全局**的（``core/exit_codes.py`` 的
``__init_subclass__``），所以两侧的基类不能同名：

============================  ==========================  ====================
本进程（客户端）                ``CliClientError``          ``cli_client_error``
服务端（请求处理）              ``CliCommandError``         ``cli_command_error``
============================  ==========================  ====================

客户端只需要三种失败：没有实例、远端拒绝、参数不合法；服务端只需要两种：请求
形状不对、方法不存在（配置类命令自己的异常在 ``service.config_settings``，
同样是 ``AppError`` 派生，``_service`` 原样转发它的 code / exit_code）。

放在单独模块而不是 ``cli.cli`` / ``_service``：两个入口都要用，跟着谁都不合适。
``exit_code`` 决定进程退出码，``code`` 走协议 / 日志。
"""

from __future__ import annotations

from albuswall.core import AppError, ExitCode

__all__ = [
    "BadRequest",
    "CliClientError",
    "CliCommandError",
    "NoInstance",
    "RemoteFailed",
    "UnknownCommand",
]


# ==================== 客户端（本进程） ====================

class CliClientError(AppError):
    """客户端失败基类：本进程内用，不走 IPC。"""

    code = "cli_client_error"
    exit_code = ExitCode.ERROR


class NoInstance(CliClientError):
    """没有可连接的实例：探活失败，或请求前后端点消失。"""

    code = "no_instance"
    exit_code = ExitCode.ERROR

    def __init__(self, endpoint: str) -> None:
        super().__init__(f"no running instance at {endpoint}")
        self.endpoint = endpoint


class RemoteFailed(CliClientError):
    """远端返回 ``ok=False``：``code`` / ``exit_code`` **来自服务端**。

    服务端在响应里带了建议退出码（``AppError.exit_code``），客户端原样用它——
    这条链路上不该出现第二份「code → exit_code」映射表。服务端没给时退回
    :data:`~albuswall.core.ExitCode.ERROR`。
    """

    code = "remote_error"
    exit_code = ExitCode.ERROR

    def __init__(
            self,
            message: str,
            code: str = "remote_error",
            exit_code: int | ExitCode | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.exit_code = (
            ExitCode.ERROR if exit_code is None else ExitCode(exit_code)
        )


# ==================== 服务端（请求处理） ====================

class CliCommandError(AppError):
    """服务端失败基类：``code`` / ``exit_code`` 随响应回给客户端。"""

    code = "cli_command_error"
    exit_code = ExitCode.ERROR


class BadRequest(CliCommandError):
    """请求形状不对：没有 method、params 不是对象、缺参数……"""

    code = "bad_request"
    exit_code = ExitCode.USAGE_ERROR


class UnknownCommand(CliCommandError):
    """方法不在表里。"""

    code = "unknown_command"
    exit_code = ExitCode.USAGE_ERROR

    def __init__(self, method: str) -> None:
        super().__init__(f"unknown method: {method!r}")
        self.method = method
