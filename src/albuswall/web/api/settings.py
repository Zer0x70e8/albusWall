#
"""``api/settings`` —— 设置域：列表 / 写一项 / 恢复默认 / 落盘。

口径与 CLI 的 ``config.*`` 同源（同一个 ``ConfigSettingsService``）：

* 写只改**内存**并标脏（``set`` / ``reset``），**不落盘** —— 与 ``config.set``
  完全同一条契约（主进程退出时自动写回，见 ``app.on_exit → facade.flush``）；
* 要立刻落盘就调 ``POST /api/settings/flush``（等价 ``config.flush``）。

写路径一律排队回主循环线程（:func:`albuswall.web.api.write`）：``config_settings_service``
会广播 ``settings_changed``，而信号是同步派发的 —— 在请求线程里发会把订阅者的
界面更新拉到错误的线程上。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from fastapi import APIRouter
from pydantic import BaseModel

from . import domain_errors, jsonable, read, write

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = ["ValueBody", "install"]


class ValueBody(BaseModel):
    """``POST /api/settings/{name}`` 的请求体。"""

    value: Any
    namespace: str = "default"


def install(app: Any, container: "Container") -> None:
    """把设置域的路由挂到 ``app`` 上。"""
    router = APIRouter(prefix="/api", tags=["settings"])

    @router.get("/settings")
    def list_settings(namespace: str = "") -> list[dict[str, Any]]:
        """所有可读的设置（``namespace`` 留空 = 全部命名空间）。"""
        service = read(container, "config_settings_service")
        with domain_errors():
            settings = service.list(namespace=namespace or None)
        return [_setting_payload(item) for item in settings]

    # ⚠️ 顺序：``/settings/flush`` 必须排在 ``/settings/{name}`` 之前 —— 两条都是
    # POST，FastAPI 按注册顺序匹配。名字里带点（``ui.theme``）不会与 ``flush``
    # 冲突，但 ``flush`` 本身是一个合法的路径段，所以先到先得。
    @router.post("/settings/flush")
    def flush_settings(namespace: str = "") -> dict[str, Any]:
        """把待落盘的设置写回文件（等价 ``config.flush``）。"""
        service = read(container, "config_settings_service")
        with domain_errors():
            result = write(
                container,
                lambda: service.flush(namespace=namespace or None))
        return jsonable(result)

    @router.post("/settings/{name}")
    def set_setting(name: str, body: ValueBody) -> dict[str, Any]:
        """改一项设置（只改内存并标脏；返回改后的快照）。

        ``value`` 的类型由声明的注解决定（服务层负责转换），传字符串也能写 ——
        ``"true"`` / ``"3"`` 会被转成 ``True`` / ``3``；转不出来是 400。
        """
        service = read(container, "config_settings_service")
        with domain_errors():
            setting = write(
                container,
                lambda: service.set(
                    name, body.value, namespace=body.namespace))
        return _setting_payload(setting)

    @router.delete("/settings/{name}")
    def reset_setting(name: str, namespace: str = "default") -> dict[str, Any]:
        """恢复默认：把这一行从文件里删掉（值回落到声明的默认）。

        与 ``config.unset`` 同义；一项没有声明默认值时服务层抛
        ``InvalidSettingValue``（→ 400），消息里会说改用 ``set``。
        """
        service = read(container, "config_settings_service")
        with domain_errors():
            setting = write(
                container, lambda: service.reset(name, namespace=namespace))
        return _setting_payload(setting)

    app.include_router(router)


def _setting_payload(setting: Any) -> dict[str, Any]:
    """一条设置 → JSON。

    ``type_name`` 是 :class:`~albuswall.service.config_settings.Setting` 上的
    **只读属性**（不是 dataclass 字段），``jsonable`` 逐字段转的时候不会带它，而
    设置页那一列「类型 · 文件」要用 —— 所以在这里补上。
    """
    return jsonable(setting) | {"type_name": setting.type_name}
