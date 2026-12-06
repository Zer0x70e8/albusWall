#
"""命令面（CLI）子包：IPC 端点的装配 + 请求处理 + 客户端入口（骨架）。

服务端这块已经够让 IPC **真的可用**——``python -m albuswall`` 启动后端点
bind，``python -m albuswall.infrastructure.ipc`` 能探到实例、``call`` 能拿到
应答：

* **装载点是插件**：``albuswall.plugins.cli`` 在 ``setup`` 期调
  :func:`bootstrap.registry_cli`（端点管理器 ``IpcManager`` 与请求处理服务
  ``_service.CliService`` 进容器），在 ``start`` 期登记 ``on_loop`` 钩子
  （:func:`bootstrap.mount_cli`：装配命令注册表 + 挂 handler）。
  ``main._boot`` 不碰命令面，只 import ``cli.conf`` 的 ``[cli]`` 段声明；
* ``cli.conf``                   —— ``[cli] enabled`` 的声明（必须早于
  ``setup_config`` 的 load）；``[ipc] enabled`` 由 ``infrastructure.ipc`` 声明，
  为假时本包拒绝启动；
* ``_service``                   —— 请求处理本体（``method`` → handler），
  当前回 ``help`` / ``version``，其它方法回 ``unknown_command``；
* ``cli``                        —— 客户端入口（``main(argv) -> ExitCode``），
  ``entrypoint`` 的客户端分支与 ``python -m albuswall <cmd>`` 都走它，六个阶段：
  解析 → 日志 → 内部命令 → 探活 → 远端执行 → 输出（本地命令不需要实例）；
* ``argv``                       —— 参数解析：一行命令 / argv →
  ``{"cmd", "args", "kwargs"}``，切词用 ``shlex``、取值用
  ``ast.literal_eval``（Python 自己的标准），结果是 JSON 原生类型；
* ``render``                     —— **输出友好化**（唯一的排版层）：结果 →
  人读文本（对齐的 ``key: value`` / 表格 / 嵌套缩进，CJK 宽度算对）或
  ``--json``；顺带把 ``--json`` / ``--format`` 这些客户端显示选项从请求里摘掉；
* ``command``                    —— 命令**机制**：``Command`` / ``Param``、
  注册表、分派器、执行期异常；
* ``commands``                   —— **命令**：一个业务域一个模块（``album`` /
  ``asset`` / ``config`` / ``source`` …），只返回结构，不打印；
* ``local``                      —— 本地命令**机制**：注册表 + ``@register``，
  在本进程执行、不需要实例；
* ``remote``                     —— 远端命令**机制**：名字表 + 动词解析
  （``config list`` → ``config.list``）+ IPC 转发与错误翻译。

远端命令现在真能跑：``python -m albuswall config list`` 会连上运行中的实例，
由 ``cli._service`` 分派到 ``config.*``，最终落到
``service.config_settings.ConfigSettingsService``（读写 ``config.ini`` 的软件设置，
``set`` / ``reset`` / ``unset`` 只改内存，``flush`` 或主进程退出时才落盘）。默认给人看
（对齐的表格），加 ``--json`` 才输出机器可读的 JSON。

业务命令（``album.*`` / ``asset.*`` / ``config.*`` / ``source.*`` / ``tag.*`` /
``trash.*`` / ``thumbnail.*`` / ``task.*`` / ``keymap.*`` / ``ui.*``）**形状完全
一致**：``Param`` schema + ``<域>`` 命名空间入口 + 只返回结构。新增一个域：
``cli/commands/<domain>.py`` 写 ``setup(registry, container)``，然后在
``commands/__init__.py`` 的 ``MODULES`` 里加一行——服务层不用改。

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
    "mount_cli",
    "registry_cli",
]


def __getattr__(name: str):
    if name in ("registry_cli", "mount_cli", "CLI_MANAGER_KEY", "CLI_SERVICE_KEY"):
        from . import bootstrap

        return getattr(bootstrap, name)
    if name == "CliService":
        from ._service import CliService

        return CliService
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

