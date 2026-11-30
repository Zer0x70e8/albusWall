#
"""``config`` 的只读命令：列出、读取、看文件、看落盘情况。

四条命令都**不改任何状态**：``list`` / ``get`` / ``files`` 直接读服务快照，
``status`` 读脏标记。写类命令在 :mod:`._mutate`——分开的理由是它们对"落盘"的
承诺不同：读命令怎么说都和磁盘一致，写命令只保证内存。

每条命令都带 ``--json`` / ``--human`` 两个**互斥**开关：默认 ``--json``（结构化，
给脚本 / GUI），``--human``（``-h``）换成排好版的文本。``--json`` 只是把默认显式说
出来，两个一起给按用法错误拒绝。两种视图读同一份数据，见 :mod:`._shared`。
"""

from __future__ import annotations

from typing import Any

from albuswall.command import CommandRegistry, Param
from albuswall.service.config_settings import (
    ALL_NAMESPACES,
    DEFAULT_NAMESPACE,
    ConfigSettingsService,
)

from ...humanize import human_flag, human_output, json_flag, jsonable
from ._shared import (
    files_text,
    namespace_param,
    setting_text,
    setting_view,
    settings_text,
    status_text,
)

__all__ = ["setup"]


def setup(registry: CommandRegistry, settings: ConfigSettingsService) -> None:
    """注册四条只读命令（依赖已在 handle 里闭包捕获）。"""

    @registry.command(
        "config.list",
        help_="列出设置项与当前值"
              "（--namespace 选命名空间，all = 全部；FLAG 列标记待落盘）",
        params=(
            namespace_param(default=ALL_NAMESPACES, all_scopes=True),
            human_flag(),
            json_flag(),
        ),
    )
    def config_list(
            namespace: str = ALL_NAMESPACES, human: bool = False,
            json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        items = settings.list(namespace=namespace)
        if text:
            return settings_text(items, namespace=namespace)
        return {
            "namespace": namespace,
            "count": len(items),
            "items": [setting_view(item) for item in items],
        }

    @registry.command(
        "config.get",
        help_="读取一项设置（值、类型、默认值、所在文件、是否待落盘）",
        params=(
            Param("name", kind="pos", required=True,
                  help="设置项名，点号分隔，如 ui.theme / log.level"),
            namespace_param(),
            human_flag(),
            json_flag(),
        ),
    )
    def config_get(
            name: str, namespace: str = DEFAULT_NAMESPACE, human: bool = False,
            json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        setting = settings.get(name, namespace=namespace)
        return setting_text(setting) if text else setting_view(setting)

    @registry.command(
        "config.files",
        help_="列出配置文件的位置与读取状态（path 是真正可编辑的绝对路径）",
        params=(
            namespace_param(default=ALL_NAMESPACES, all_scopes=True),
            human_flag(),
            json_flag(),
        ),
    )
    def config_files(
            namespace: str = ALL_NAMESPACES, human: bool = False,
            json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        files = settings.files(namespace=namespace)
        if text:
            return files_text(files, namespace=namespace)
        return {"namespace": namespace, "count": len(files), "files": files}

    @registry.command(
        "config.status",
        help_="落盘情况：哪些设置改了还没写回文件、默认什么时候自动落盘",
        params=(
            namespace_param(default=ALL_NAMESPACES, all_scopes=True),
            human_flag(),
            json_flag(),
        ),
    )
    def config_status(
            namespace: str = ALL_NAMESPACES, human: bool = False,
            json: bool = False,
    ) -> Any:
        text = human_output(human=human, json=json)
        status = settings.status(namespace=namespace)
        # ``value`` 是写回文件用的**原始**值（未插值），同样要过一遍协议边界。
        status["dirty"] = [
            {**row, "value": jsonable(row["value"])} for row in status["dirty"]
        ]
        status["namespace"] = namespace
        return status_text(status) if text else status
