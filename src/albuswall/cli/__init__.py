#
"""命令面（CLI）子包：IPC 端点的装配 + 请求处理 + 客户端入口（骨架）。

服务端这块已经够让 IPC **真的可用**——``python -m albuswall`` 启动后端点
bind，``python -m albuswall.infrastructure.ipc`` 能探到实例、``call`` 能拿到
应答：

* :func:`bootstrap.registry_cli` —— 一次登记：端点管理器（``IpcManager``）
  与请求处理服务（``_service.CliService``）进容器，时机交给 ``Application``
  钩子（``on_init`` bind、``on_loop`` 挂 handler、``on_exit`` 收尾）；两个
  配置开关决定登记什么（``[cli] enabled`` 关命令面、``[ipc] enabled`` 关端点，
  后者会让 CLI 拒绝启动）；
* ``_service``                   —— 请求处理本体（``method`` → handler），
  当前回 ``help`` / ``version``，其它方法回 ``unknown_command``；
* ``cli``                        —— 客户端入口（``main(argv) -> ExitCode``），
  ``entrypoint`` 的客户端分支与 ``python -m albuswall <cmd>`` 都走它，六个阶段：
  解析 → 日志 → 内部命令 → 探活 → 远端执行 → 输出（本地命令不需要实例）；
* ``argv``                       —— 参数解析：一行命令 / argv →
  ``{"cmd", "args", "kwargs"}``，切词用 ``shlex``、取值用
  ``ast.literal_eval``（Python 自己的标准），结果是 JSON 原生类型；
* ``local``                      —— **本地命令**：在本进程执行、不需要实例
  （``help`` / ``version``），注册表 + ``@register`` 登记；
* ``remote``                     —— **远端命令**：交给运行中的实例执行，
  负责名字表 + 动词解析（``config list`` → ``config.list``）+ IPC 转发与错误翻译。

远端命令现在真能跑：``python -m albuswall config list`` 会连上运行中的实例，
由 ``cli._service`` 分派到 ``config.*``，最终落到
``service.config_settings.ConfigSettingsService``（读写 ``config.ini`` 的软件设置，
``set`` / ``reset`` 只改内存，``flush`` 或主进程退出时才落盘）。

**还不提供**：配置文件里那些用户命令之外的业务命令（任务 / 插件 / GUI）。新增
远端命令只需两处：``cli._config`` 的 ``_COMMANDS`` + ``cli.remote.registry``。

bootstrap 的名字按需导入（``from albuswall.cli import registry_cli`` 一样
可用），import 本包不会拉起 IPC 管理器。
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:                       # static view only; never executed
    from albuswall.core import Container

    from ._service import CliService


    def registry_cli(
            container: Container,
            *,
            endpoint: str | None = None,
            authkey: bytes | None = None,
            meta: dict | None = None,
            slow_call_seconds: float = 0.2,
            enabled: bool | None = None,
            ipc: bool | None = None,
    ) -> CliService | None: ...

__all__ = [
    "CLI_MANAGER_KEY",
    "CLI_SERVICE_KEY",
    "CliService",
    "registry_cli",
]


def __getattr__(name: str):
    if name in ("registry_cli", "CLI_MANAGER_KEY", "CLI_SERVICE_KEY"):
        from . import bootstrap

        return getattr(bootstrap, name)
    if name == "CliService":
        from ._service import CliService

        return CliService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
