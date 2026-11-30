#
"""配置类远端命令：把 :class:`~albuswall.service.config_settings.ConfigSettingsService`
包成 ``config.*`` 方法。

能改的只有「软件设置」，不是整个配置器：``configue`` 的装配期动词
（``register_item`` / ``unregister_file`` / 原始条目表）不映射成命令。命令面
（与 ``git`` 的 ``config`` 同名同形，参数走普通 argv）::

    config.list    [--namespace=all]          有哪些设置项、现在什么值
    config.get     <name> [--namespace=default]   读一项
    config.set     <name> <value> [--namespace=default]   改一项（只改内存）
    config.reset   <name> [--namespace=default]   恢复声明的默认值（同样只改内存）
    config.status  [--namespace=all]          哪些改动还没写回文件
    config.flush   [--namespace=all]          立即写回文件
    config.files   [--namespace=all]          配置文件在哪、读没读到

两条承诺（与 :mod:`albuswall.service.config_settings` 一致）：``set`` / ``reset``
只改内存并标脏，``flush`` 才落盘；**不 ``flush`` 也不会丢**——主进程退出时
``app.on_exit(facade.flush)`` 会补上。

本模块只依赖 ``config_settings`` 服务（不 import ``configue`` 的条目表，也不自己
持有门面）：handler 形状是 ``fn(settings, params) -> Any``，
:func:`config_methods` 用 :func:`functools.partial` 把 ``settings`` 绑进去，于是
对 ``cli._service`` 暴露的仍是统一的 ``fn(params) -> Any``。
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from albuswall.service.config_settings import (
    ALL_NAMESPACES,
    DEFAULT_NAMESPACE,
    ConfigSettingsService,
    Setting,
)

from .errors import BadRequest

__all__ = [
    "SETTING_OUTPUT_COMMANDS",
    "config_files",
    "config_flush",
    "config_get",
    "config_list",
    "config_methods",
    "config_reset",
    "config_set",
    "config_status",
    "setting_view",
]

#: 命令处理：``settings`` 已绑，参数对象（``{"args", "kwargs"}``）进，结果出。
Handler = Callable[[dict[str, Any]], Any]

#: 这些命令会动状态（客户端据此提示「尚未落盘」这类话）。
SETTING_OUTPUT_COMMANDS = frozenset({"config.set", "config.reset"})

#: 写类命令结果里的固定说明：改的是内存，落盘另有命令/时机。
_PENDING_NOTE = (
    "已改内存，尚未写回文件；`config.flush` 立即落盘，"
    "或关闭主进程时自动落盘。"
)


# ==================== 参数读取 ====================

def _args(params: dict[str, Any]) -> list[Any]:
    raw = params.get("args") or []
    return list(raw)


def _kwargs(params: dict[str, Any]) -> dict[str, Any]:
    raw = params.get("kwargs") or {}
    if not isinstance(raw, dict):
        raise BadRequest(f"'kwargs' must be an object, got {type(raw).__name__}")
    return dict(raw)


def _positional(params: dict[str, Any], index: int, what: str) -> Any:
    """取第 ``index`` 个位置参数；缺了就报 ``bad_request``。"""
    args = _args(params)
    if len(args) <= index:
        raise BadRequest(f"missing argument: {what}")
    return args[index]


def _namespace(params: dict[str, Any], default: str) -> str:
    value = _kwargs(params).get("namespace", default)
    if not isinstance(value, str) or not value:
        raise BadRequest(f"'namespace' must be a non-empty string, got {value!r}")
    return value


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
    """一条设置 → JSON 结构（类型名、默认值、待落盘都带上）。"""
    return {
        "name": setting.name,
        "namespace": setting.namespace,
        "file": setting.file,
        "type": setting.type_name,
        "value": _jsonable(setting.value),
        "default": _jsonable(setting.default),
        "has_default": setting.has_default,
        "loaded": setting.loaded,
        "dirty": setting.dirty,
    }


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


# ==================== 命令 ====================

def config_list(settings: ConfigSettingsService, params: dict[str, Any]) -> dict[str, Any]:
    """``config.list``：列出设置项与当前值。"""
    namespace = _namespace(params, ALL_NAMESPACES)
    items = settings.list(namespace=namespace)
    return {
        "namespace": namespace,
        "count": len(items),
        "items": [setting_view(item) for item in items],
    }


def config_get(settings: ConfigSettingsService, params: dict[str, Any]) -> Any:
    """``config.get <name>``：读一项设置。"""
    name = _positional(params, 0, "name")
    namespace = _namespace(params, DEFAULT_NAMESPACE)
    return setting_view(settings.get(str(name), namespace=namespace))


def config_set(settings: ConfigSettingsService, params: dict[str, Any]) -> dict[str, Any]:
    """``config.set <name> <value>``：改一项（只改内存、标脏）。"""
    name = str(_positional(params, 0, "name"))
    value = _positional(params, 1, "value")
    namespace = _namespace(params, DEFAULT_NAMESPACE)
    updated = settings.set(name, value, namespace=namespace)
    return _write_result(settings, updated, namespace)


def config_reset(settings: ConfigSettingsService, params: dict[str, Any]) -> dict[str, Any]:
    """``config.reset <name>``：恢复声明的默认值（同样只改内存）。"""
    name = str(_positional(params, 0, "name"))
    namespace = _namespace(params, DEFAULT_NAMESPACE)
    updated = settings.reset(name, namespace=namespace)
    return _write_result(settings, updated, namespace)


def config_status(settings: ConfigSettingsService, params: dict[str, Any]) -> dict[str, Any]:
    """``config.status``：哪些改动还没写回文件。"""
    namespace = _namespace(params, ALL_NAMESPACES)
    status = settings.status(namespace=namespace)
    status["dirty"] = [
        {**row, "value": _jsonable(row["value"])} for row in status["dirty"]
    ]
    return status


def config_flush(settings: ConfigSettingsService, params: dict[str, Any]) -> dict[str, Any]:
    """``config.flush``：立即把待落盘的行写回文件。"""
    return settings.flush(namespace=_namespace(params, ALL_NAMESPACES))


def config_files(settings: ConfigSettingsService, params: dict[str, Any]) -> dict[str, Any]:
    """``config.files``：配置文件在哪、读没读到。"""
    namespace = _namespace(params, ALL_NAMESPACES)
    files = settings.files(namespace=namespace)
    return {"namespace": namespace, "count": len(files), "files": files}


#: 方法名 → 实现（settings 还没绑）。
_COMMANDS: dict[str, Callable[[ConfigSettingsService, dict[str, Any]], Any]] = {
    "config.list": config_list,
    "config.get": config_get,
    "config.set": config_set,
    "config.reset": config_reset,
    "config.status": config_status,
    "config.flush": config_flush,
    "config.files": config_files,
}


def config_methods(settings: ConfigSettingsService) -> dict[str, Handler]:
    """``config.*`` 的方法表（把 ``settings`` 绑进每个 handler）。"""
    return {name: partial(fn, settings) for name, fn in _COMMANDS.items()}
