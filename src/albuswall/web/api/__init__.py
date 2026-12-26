#
"""``albuswall.web.api`` —— Web 界面的 API 表面，**一个域一个模块**。

和 ``albuswall.cli.commands`` 是同一个位置上的另一种门面：那条边把服务包成命令行
参数，这条边把服务包成 HTTP 资源（读 ``GET`` / 写 ``POST``）。

============================  ==================================================
模块                           资源
============================  ==================================================
``albums.py``                  相册（列表 / 详情 / 资产分页 / 建改名删）
``assets.py``                  资产（详情 / 缩略图 / 原图 / 收藏 / 隐藏 / 删除 /
                               标签与相册归属）
``tags.py``                    标签搜索（搜索建议）
``sources.py``                 导入源（列表 / 建 / 改 / 删）
``settings.py``                设置（列表 / 写 / 恢复默认 / 落盘）
``app.py``                     进程级动作（退出）
============================  ==================================================

每个模块只导出 ``install(app, container)``：往 FastAPI 应用上挂自己的路由。这样
「加一个域」= 加一个文件 + 在 :func:`albuswall.web.server.create_app` 里登记一行，
不用在路由表里改别的域的代码。

线程边界（唯一的硬约定，和 :mod:`albuswall.web.server` 是同一句话）
================================================================

* **读** —— 请求线程里直接调服务（``read(container, name)``）：仓储查询是纯读，
  和 IPC 的 worker 线程同一条规矩（``Connector`` 每线程一个连接）；
* **写** —— 一律 ``write(container, fn)``：排队回主循环线程（跑 uvicorn 的那个），
  因为服务的写入口带着 ``TrackingState`` 的属主线程契约。

两个函数都在这里，不在各域里重复：域模块只写「写什么」，不写「怎么排队」。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, TypeVar
from uuid import UUID

from fastapi import HTTPException

from albuswall.core import AppError
from albuswall.log import getLogger
from albuswall.service.config_settings import SettingWriteFailed
from albuswall.service.errors import (
    AlbumNotFound,
    AssetNotFound,
    MainLoopUnavailable,
    MainThreadTimeout,
    ServiceError,
)
from albuswall.service.source.errors import SourceNotFound
from albuswall.service.tag.errors import TagNotFound

if TYPE_CHECKING:
    from albuswall.core.container import Container

__all__ = [
    "domain_errors",
    "jsonable",
    "read",
    "require",
    "write",
]

_T = TypeVar("_T")

#: 主循环服务的容器键（写路径的排队目标）。
MAIN_LOOP_SERVICE_KEY = "main_loop_service"


# ===========================================================================
# 出：DTO → JSON
# ===========================================================================

def jsonable(value: Any) -> Any:
    """DTO → JSON 原生类型（UUID → str、Enum → value、dataclass → dict，递归）。

    项目里的 DTO 都是 ``frozen dataclass``（部分带 ``slots``）+ ``UUID`` / ``Enum``
    字段，没有 pydantic 模型，所以这里统一做一次转换，而不是给每个 DTO 写一份
    ``response_model``。

    为什么不用 ``dataclasses.asdict``：它会 ``copy.deepcopy`` 每个字段，而 DTO 里
    带 ``Enum`` / ``Path`` 时深拷贝没有意义、还慢；这里逐字段递归，一步到位。

    最后那两条兜底（类型对象 / 任意其它对象 → ``str()``）不是凑数：设置的
    ``annotation`` 是**声明的类型**，写成 ``int | None`` 时它就是 ``typing.Union``
    而不是 ``type`` —— 直接交给 pydantic 会回
    ``Unable to serialize unknown type: <class 'typing.Union'>``（整个页面 500）。
    界面只把它当注解文本显示，所以 ``str()`` 就是它该有的样子。
    """
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if is_dataclass(value) and not isinstance(value, type):
        return {item.name: jsonable(getattr(value, item.name))
                for item in fields(value)}
    if isinstance(value, Enum):
        return jsonable(value.value)
    if isinstance(value, type):
        return value.__name__
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    # typing 构造（``int | None`` / ``Optional[str]`` / ``List[str]``）与其它
    # JSON 装不下的对象：它们的可读形态就是 ``str()``。
    return str(value)


# ===========================================================================
# 读 / 写 两个入口
# ===========================================================================

def read(container: "Container", name: str) -> Any:
    """取一个**读**服务（请求线程里直接调）。

    服务在装配期就注册好了（``entry.main._boot`` 的 phase 6/7 早于第一个请求），取不到
    说明装配错了 —— 与其默默返回空数据，不如 503 把话说清楚。

    ``container.get`` 而不是 ``container.require``：容器键缺失时 ``get`` 给
    ``None``（dict 语义），而 ``require`` 抛 ``MissingDependencyError`` —— 那是
    500，用户看到的是回溯而不是「这个服务没起来」。
    """
    try:
        service = container.get(name)
    except Exception as exc:  # noqa: BLE001 - 工厂自己炸了（连接 / 装配错误）
        raise HTTPException(
            status_code=503,
            detail=f"the {name!r} service could not be resolved: {exc}",
        ) from exc
    if service is None:
        raise HTTPException(
            status_code=503,
            detail=f"the {name!r} service is not registered in this process",
        )
    return service


def require(container: "Container", name: str) -> Any:
    """:func:`read` 的别名：读侧一律用它，写侧用 :func:`write`。"""
    return read(container, name)


def write(container: "Container", fn: Callable[[], _T]) -> _T:
    """**写**路径：把 ``fn`` 排队回主循环线程（跑 uvicorn 的那个）。

    请求处理器跑在 FastAPI 的线程池里（同步 ``def`` 端点被扔进 worker 线程），
    而服务的写入口必须在主循环线程执行（``TrackingState`` 的属主线程契约 +
    ``Signal`` 的同步派发）。所以写一律走这里，没有例外。

    主循环服务缺席时回 503：那是装配问题，不该假装写成功了（也不该在请求线程
    里偷偷直接调 —— 那正是这条规矩要拦的事）。
    """
    loop = container.get(MAIN_LOOP_SERVICE_KEY)
    if loop is None:
        raise HTTPException(
            status_code=503,
            detail="the main-loop service is not registered; "
                   "writes cannot be scheduled",
        )
    return loop.call(fn)


# ===========================================================================
# 错：领域异常 → HTTP 状态码
# ===========================================================================

_log = getLogger(__name__)


def _request_line() -> str:
    """当前请求的 ``METHOD path``；不在请求上下文里（单测直接调）→ ``"-"``。

    日志里必须说得出「哪条请求」：一行 400 / 500 只说明有人出错，查不出是谁。
    身份由 :class:`albuswall.web.access_log.AccessLogMiddleware` 放进 contextvar
    —— 那条每请求行用的就是同一个 scope，两边因此对得上。
    """
    from ..context import current_request_line

    return current_request_line()


@contextmanager
def domain_errors() -> Iterator[None]:
    """把服务层的类型化异常翻译成 HTTP 错误，不把回溯甩给前端。

    服务层的守卫失败是**预期内的业务分支**（资产没了、相册不可写、源路径不合法），
    所以按类型给状态码：

    =========================  =============================================
    ``AssetNotFound`` 家族      404（uuid 在这个库里不存在）
    ``TagNotFound`` / ``SourceNotFound``  404（同上，按 id 找的实体不存在）
    ``SourceError`` 家族        400（入参 / 状态不允许，消息可直接展示）
    调度通道不可用（主循环）     503（进程还没起来 / 主循环没绑定）
    ``SettingWriteFailed``      500（落盘失败 —— 不是调用方写错了）
    其它 ``ServiceError``       400
    其它 ``AppError``           400（设置域的 ``ConfigSettingError`` 家族等）
    ``ValueError``              400（DTO 的写路径校验，消息可直接展示）
    =========================  =============================================

    最后两行不是可有可无的兜底：``ConfigSettingError`` 家族继承的是
    ``AppError``（带协议码 / 退出码，CLI 那边自己认），**不是** ``ServiceError``。
    只认 ``ServiceError`` 的话，「设置项名不认识」「值转不出来」这类用户写错的
    分支会被 FastAPI 兜成 500 —— 界面的 toast 只能显示 ``Internal Server Error``，
    而服务其实写好了可以直接给用户看的话。
    """
    try:
        yield
    except (AssetNotFound, AlbumNotFound, TagNotFound, SourceNotFound) as exc:
        # 404 一般是用户传错 id：一行 WARNING 足够（别打栈）。
        _log.warning("web api: %s -> 404 (%s: %s)",
                     _request_line(), type(exc).__name__, exc)
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (MainLoopUnavailable, MainThreadTimeout) as exc:
        _log.error("web api: %s -> 503 (%s: %s)",
                   _request_line(), type(exc).__name__, exc)
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except SettingWriteFailed as exc:
        # 写回文件失败是服务侧 / 磁盘的事，不是入参不合法 —— 留在 500，
        # 但照样把服务的人话消息交给前端（回溯不出进程）。
        # 服务端这一侧必须留痕：以前这个分支一个字节都不打，前端只看到
        # "Internal Server Error"，事后完全查不出是谁写不进去。
        _log.error("web api: %s -> 500 write failed: %s",
                   _request_line(), exc, exc_info=True)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    except ServiceError as exc:
        _log.warning("web api: %s -> 400 (%s: %s)",
                     _request_line(), type(exc).__name__, exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except AppError as exc:
        _log.warning("web api: %s -> 400 (%s: %s)",
                     _request_line(), type(exc).__name__, exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ValueError as exc:
        _log.warning("web api: %s -> 400 (ValueError: %s)", _request_line(), exc)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
