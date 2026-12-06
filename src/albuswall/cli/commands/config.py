#
"""软件设置域命令：``config.*``（读写 ``config.ini`` 的软件设置）。

能改的只有「软件设置」，不是整个配置器：``configue`` 的装配期动词
（``register_item`` / ``unregister_file`` / 原始条目表）不映射成命令。命令面
（与 ``git`` 的 ``config`` 同名同形）::

    albuswall config list    [--namespace=all]          有哪些设置项、现在什么值
    albuswall config get     <name> [--namespace=...]   读一项
    albuswall config set     <name> <value> [--namespace=...]   改一项（只改内存）
    albuswall config reset   <name> [--namespace=...]   恢复默认 = 把这一行从文件里删掉
    albuswall config unset   <name> [--namespace=...]   同上，但允许删没有默认值的项
    albuswall config status  [--namespace=all]          哪些改动还没写回文件
    albuswall config flush   [--namespace=all]          立即写回文件
    albuswall config files   [--namespace=all]          配置文件在哪、读没读到

两条承诺（与 :mod:`albuswall.service.config_settings` 一致）：``set`` / ``reset`` /
``unset`` 只改内存并标脏，``flush`` 才落盘；**不 ``flush`` 也不会丢**——主进程退出时
``app.on_exit(facade.flush)`` 会补上。

``set`` / ``reset`` / ``unset`` 是同一件事的三种写法，区别只在落盘后文件里的样子：
``set`` 把这一行换成新值，``reset`` / ``unset`` 把这一行**删掉**——因为"没有配置
就是取默认"，恢复默认不需要在文件里留一行冗余的默认值（留了还会把当时的默认冻结
成一份快照，声明改了它也盖着）。两者的唯一区别是前提：``reset`` 要求这一项声明了
默认值，``unset`` 不问，没有默认值的一项也能删（删完就是"没有值"）。设置项本身
始终声明着，删完照样可以 ``set`` 回来。

装配宽容度
----------
``configue`` 门面由 ``configue.bootstrap.setup_config`` 写进容器；测试 / 最小
装配里可能没有。没有门面时本模块**什么都不登记**（``config`` 域因此不存在，
请求得到 ``unknown_command``），而不是让整批业务命令起不来。

输出：命令只返回结构（``setting_view`` 的形状），排版交给 ``cli.render``——
``albuswall config list`` 默认给人看，``--json`` 给脚本。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from albuswall.configue.bootstrap import CONFIGUE_KEY
from albuswall.core import Container
from albuswall.log import getLogger
from albuswall.service.config_settings import (
    ALL_NAMESPACES,
    DEFAULT_NAMESPACE,
    ConfigSettingsService,
    Setting,
)

from ..command import CommandRegistry
from ..command.exceptions import BadRequest
from ._namespace import register_namespace
from ._params import opt, pos

__all__: list[str] = ["setting_view"]

logger = getLogger(__name__)

#: 写类命令结果里的固定说明：改的是内存，落盘另有命令 / 时机。
_PENDING_NOTE = (
    "已改内存，尚未写回文件；`config.flush` 立即落盘，"
    "或关闭主进程时自动落盘。"
)


# ==================== 视图 ====================

def _jsonable(value: Any) -> Any:
    """值 → JSON 原生类型：``Path`` 转字符串，其它未知对象退回 ``str``。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    return str(value)


def setting_view(setting: Setting) -> dict[str, Any]:
    """一条设置 → JSON 结构（类型名、默认值、候选、待落盘、是否已删除都带上）。

    ``choices`` 是声明的**候选值**（``field(choices=...)`` 的当下答案，见
    :mod:`albuswall.configue.choices`）：``null`` = 没人声明候选，``[]`` = 声明了
    但此刻一个也没有（动态来源还没注册东西）。两者都不拦写入 —— 候选是给选择器看
    的提示，不是合法性判据。
    """
    return {
        "name": setting.name,
        "namespace": setting.namespace,
        "file": setting.file,
        "type": setting.type_name,
        "value": _jsonable(setting.value),
        "default": _jsonable(setting.default),
        "has_default": setting.has_default,
        "choices": (
            None if setting.choices is None
            else [_jsonable(choice) for choice in setting.choices]
        ),
        "loaded": setting.loaded,
        "dirty": setting.dirty,
        # 该行是否被要求从文件里删掉（``config.unset``）：行还声明着，文件里没有它。
        "deleted": setting.deleted,
    }


def _namespace(value: Any, fallback: str) -> str:
    """命名空间入参：非空字符串，否则报用法错误。

    取值合法性（存不存在这个命名空间）交给服务层报 ``UnknownNamespace``——
    那是它的真值来源，这里不预判。
    """
    if value is None:
        return fallback
    if not isinstance(value, str) or not value.strip():
        raise BadRequest(
            f"'namespace' must be a non-empty string, got {value!r}"
        )
    return value.strip()


def _write_result(
        settings: ConfigSettingsService,
        setting: Setting,
        namespace: str,
) -> dict[str, Any]:
    """写类命令的公共结果：改后的快照 + 待落盘行数 + 落盘说明。"""
    return {
        "setting": setting_view(setting),
        "pending": settings.status(namespace=namespace)["pending"],
        "note": _PENDING_NOTE,
    }


# ==================== 装配 ====================

def setup(registry: CommandRegistry, container: Container) -> None:
    facade = container.get(CONFIGUE_KEY)
    if facade is None:
        logger.debug(
            "config.* not mounted: no configue facade in the container "
            "(tests / minimal assembly)",
        )
        return
    settings = ConfigSettingsService(facade)

    @registry.command(
        "config.list",
        help_="列出设置项与当前值（--namespace=all 覆盖全部命名空间）",
        params=(
            opt("namespace", default=ALL_NAMESPACES,
                help="命名空间；all = 全部"),
        ),
    )
    def config_list(namespace: str = ALL_NAMESPACES) -> dict[str, Any]:
        scope = _namespace(namespace, ALL_NAMESPACES)
        items = settings.list(namespace=scope)
        return {
            "namespace": scope,
            "count": len(items),
            "items": [setting_view(item) for item in items],
        }

    @registry.command(
        "config.get",
        help_="读取一项设置",
        params=(
            pos("name", help="设置名（点号路径，如 ui.theme）"),
            opt("namespace", default=DEFAULT_NAMESPACE, help="命名空间"),
        ),
    )
    def config_get(name: str, namespace: str = DEFAULT_NAMESPACE) -> dict[str, Any]:
        scope = _namespace(namespace, DEFAULT_NAMESPACE)
        return setting_view(settings.get(str(name), namespace=scope))

    @registry.command(
        "config.set",
        help_="修改一项设置（只改内存，标记待落盘）",
        params=(
            pos("name", help="设置名"),
            pos("value", help="新值（字面量：3 / 1.5 / true / 字符串）"),
            opt("namespace", default=DEFAULT_NAMESPACE, help="命名空间"),
        ),
    )
    def config_set(
            name: str, value: Any, namespace: str = DEFAULT_NAMESPACE,
    ) -> dict[str, Any]:
        scope = _namespace(namespace, DEFAULT_NAMESPACE)
        updated = settings.set(str(name), value, namespace=scope)
        return _write_result(settings, updated, scope)

    @registry.command(
        "config.reset",
        help_="把一项设置恢复成默认值：文件里那一行会被删掉（同样只改内存）",
        params=(
            pos("name", help="设置名"),
            opt("namespace", default=DEFAULT_NAMESPACE, help="命名空间"),
        ),
    )
    def config_reset(name: str, namespace: str = DEFAULT_NAMESPACE) -> dict[str, Any]:
        scope = _namespace(namespace, DEFAULT_NAMESPACE)
        updated = settings.reset(str(name), namespace=scope)
        return _write_result(settings, updated, scope)

    @registry.command(
        "config.unset",
        help_="从配置文件里删掉一项设置（reset 的宽松版：不要求有默认值）",
        params=(
            pos("name", help="设置名"),
            opt("namespace", default=DEFAULT_NAMESPACE, help="命名空间"),
        ),
    )
    def config_unset(name: str, namespace: str = DEFAULT_NAMESPACE) -> dict[str, Any]:
        scope = _namespace(namespace, DEFAULT_NAMESPACE)
        updated = settings.delete(str(name), namespace=scope)
        return _write_result(settings, updated, scope)

    @registry.command(
        "config.status",
        help_="落盘情况：哪些改动还没写回文件",
        params=(
            opt("namespace", default=ALL_NAMESPACES, help="命名空间；all = 全部"),
        ),
    )
    def config_status(namespace: str = ALL_NAMESPACES) -> dict[str, Any]:
        status = settings.status(namespace=_namespace(namespace, ALL_NAMESPACES))
        status["dirty"] = [
            {**row, "value": _jsonable(row["value"])} for row in status["dirty"]
        ]
        return status

    @registry.command(
        "config.flush",
        help_="立即把待落盘的行写回文件",
        params=(
            opt("namespace", default=ALL_NAMESPACES, help="命名空间；all = 全部"),
        ),
    )
    def config_flush(namespace: str = ALL_NAMESPACES) -> dict[str, Any]:
        return settings.flush(namespace=_namespace(namespace, ALL_NAMESPACES))

    @registry.command(
        "config.files",
        help_="配置文件在哪、读没读到",
        params=(
            opt("namespace", default=ALL_NAMESPACES, help="命名空间；all = 全部"),
        ),
    )
    def config_files(namespace: str = ALL_NAMESPACES) -> dict[str, Any]:
        scope = _namespace(namespace, ALL_NAMESPACES)
        files = settings.files(namespace=scope)
        return {"namespace": scope, "count": len(files), "files": files}

    register_namespace(
        registry,
        "config",
        help_=(
            "软件设置（读写 config.ini："
            "list / get / set / reset / unset / status / flush / files）"
        ),
        hint="`set` / `reset` / `unset` 只改内存，`flush` 才落盘；退出主进程时也会自动落盘。",
    )
