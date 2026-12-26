#
"""服务层公共工具 —— **只有被两个以上服务复用的东西才允许进来**。

为什么要有这个模块
------------------
资产域 / 源域十几个服务里，同一段"样板"被抄了 N 份，改一处忘一处：

=========================================  ==============================
样板                                        过去抄在几处
=========================================  ==============================
``describe`` / ``__str__`` / ``__repr__``   18 个服务各写一遍（其中
/ ``__format__`` 四件套                      ``__str__``/``__repr__``/
                                            ``__format__`` 三处逐字相同）
``_on_main``（送到主循环线程执行）           4 个源域服务各写一遍
``uuid 归一化 / 去重``                       每个服务自己 ``dict.fromkeys``
"广播信号、失败不打断写"                     6 个服务各写一遍，另有 6 个
                                            服务裸 ``emit``（同一件事两种
                                            写法）
"相册必须是可写的"守卫                        ``AlbumService`` /
                                            ``AssetOpsService`` 各写一遍
"restore 冲突原因 → 领域枚举"                ``AssetOpsService`` /
                                            ``TrashService`` 各写一遍
=========================================  ==============================

它们都不是业务逻辑，而是**同一份契约的重复实现**：重复就意味着"某天只
改了一处"的风险。因此集中到本模块，各服务只 import，不再就地重写。

边界
----
* 本模块**不 import 任何服务**（只 import ``dto`` / ``service.errors`` 与
  标准库），否则服务层互相 import 会成环；
* 本模块**不持有状态**、不做 IO、不 import Qt；
* 放进来的判据是「≥2 个服务需要」，只有一个服务用的东西留在它自己的模块里。

``UUIDLike``
------------
本模块再导出 :data:`albuswall.dto.utils.UUIDLike`：服务层签名统一写它，
不再各自定义 ``_UUIDLike = UUID | str``。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Iterator, Optional, TypeVar
from uuid import UUID

from albuswall.dto.asset.events import RestoreConflictReason
from albuswall.dto.utils import UUIDLike, to_uuid
from albuswall.log import Logger, getLogger

__all__ = [
    "UUIDLike",
    "Described",
    "MainThreadBound",
    "RESTORE_CONFLICT_REASON_MAP",
    "dedupe_uuids",
    "emit_quietly",
    "ensure_mutable_album",
    "notify_progress",
    "restore_conflict_uuid",
    "to_restore_conflict_reason",
    "uuid_set",
]

_logger: Logger = getLogger(__name__)

T = TypeVar("T")


# ======================================================================
# uuid 归一化
# ======================================================================
def dedupe_uuids(values: Iterable[UUIDLike]) -> tuple[UUID, ...]:
    """归一化为 ``UUID`` 并按**首次出现顺序**去重。

    顺序在归一化之后才去重：同一个资产的 ``UUID`` 对象与字符串形式必须
    合并，否则批量写会把同一行处理两次、结果里出现两条。

    Raises:
        ValueError: 入参里有不是合法 uuid 的字符串（``to_uuid`` 的口径）。
    """
    return tuple(dict.fromkeys(to_uuid(v) for v in values))


def uuid_set(values: Optional[Iterable[Any]]) -> set[UUID]:
    """把仓储返回的 uuid 容器（``UUID`` / ``str`` 混排 / ``None``）归一为 set。

    只用于**结果整理**（"仓储说这几条真的改了"），所以容忍 ``None``：空
    集合与"没有变化"是同一件事，不该让调用方各写一次 ``if not values``。
    """
    if not values:
        return set()
    return {to_uuid(v) for v in values}


# ======================================================================
# 进度（多段回传的**出站**端，见 ``albuswall.cli.progress``）
# ======================================================================
def notify_progress(progress: Any = None, /, **payload: Any) -> None:
    """报一次进度：``progress`` 是调用方给的出口（``None`` = 没人要进度）。

    出口的形状只有一个约定 —— 可调用、吃关键字参数
    （``label`` / ``current`` / ``total`` / ``message``），由 CLI 侧的
    ``albuswall.cli.progress.report`` 实现；服务层因此不需要认识 ``cli`` 包
    （服务层 import cli 会成环，也不该知道有终端这回事）。

    与 :func:`emit_quietly` 同一套态度：**进度坏了不能掀掉业务**。抛异常的出口
    在这里被吞掉并记 debug —— 清理了两千条资产，最后因为"进度条画不出来"而
    报错，比没有进度更糟。
    """
    if progress is None:
        return
    try:
        progress(**payload)
    except Exception as e:              # noqa: BLE001 - 见 docstring
        _logger.debug(
            "progress callback failed (%s): %s", type(e).__name__, e)


# ======================================================================
# 信号
# ======================================================================
def emit_quietly(signal: Any, sender: Any, /, **payload: Any) -> None:
    """广播 ``signal``；任何异常只记日志，不影响**已经写完**的库。

    ``Signal.emit`` 内部已经逐个槽 try/except（见 ``utils/signals``），这里
    再兜一层是因为服务层把信号当普通属性用：``SignalDescriptor`` 的解析、
    订阅方在 emit 期间改写订阅表、或者信号对象被替换成别的实现，都可能抛。
    这些都不该把一次已经提交的写变成异常。

    载荷约定与 ``utils/signals`` 一致：``sender`` 位置参数 + 全部 payload 走
    kwargs（``emit_quietly(self.album_changed, self, album_uuid=…, kind=…)``）。
    """
    try:
        signal.emit(sender, **payload)
    except Exception:  # noqa: BLE001 - 广播失败不回滚写
        _logger.exception(
            "emit %s failed: %s", getattr(signal, "name", signal), payload,
        )


# ======================================================================
# 守卫
# ======================================================================
def ensure_mutable_album(view_repo: Any, album_uuid: UUIDLike) -> UUID:
    """确保相册存在且不是系统 / 回收站相册；返回归一化后的 uuid。

    ``AlbumService`` 与 ``AssetOpsService`` 的守卫**必须逐字同源**，否则
    "相簿能改名但资产不能加进去"这类错位会重新出现。顺序刻意固定：
    **先回收站、再系统相册、最后存在性** —— 虚拟相册（All / Trash）不落
    ``albums`` 表，先查存在性会把 Trash 误判成 ``AlbumNotFound``，丢掉更
    具体的 ``reason="trash"``。

    Raises:
        NotAMutableAlbum: 回收站相册（``reason="trash"``）/ 系统相册
            （``reason="system"``）。
        AlbumNotFound: 不是任何相册行（含非法 uuid）。
    """
    # 延迟 import：``service.errors`` 是叶子模块，但保持本模块 import 期零
    # 服务依赖，装配顺序怎么排都不会成环。
    from .errors import AlbumNotFound, NotAMutableAlbum

    uuid = to_uuid(album_uuid)
    if view_repo.is_trash_album(uuid):
        raise NotAMutableAlbum(uuid, reason="trash")
    if view_repo.is_system_album(uuid):
        raise NotAMutableAlbum(uuid, reason="system")
    if not view_repo.album_exists(uuid):
        raise AlbumNotFound(uuid)
    return uuid


# ======================================================================
# 回收站恢复冲突
# ======================================================================
#: 底层 ``RestoreConflict.reason`` 字符串 → 领域枚举。
#: 两套词表是刻意的（DTO 层不 import 仓储），这里是**唯一**翻译点。
#: 未知取值降级 ``UNKNOWN`` 而不是抛：冲突本来就要按"这一条没恢复"处理，
#: 不该因为原因词汇不认识就让整次恢复崩掉。
RESTORE_CONFLICT_REASON_MAP: dict[str, RestoreConflictReason] = {
    "path_conflict": RestoreConflictReason.PATH_CONFLICT,
    "unique_constraint": RestoreConflictReason.UNIQUE_CONSTRAINT,
    "invalid_state": RestoreConflictReason.INVALID_STATE,
}


def to_restore_conflict_reason(raw: object) -> RestoreConflictReason:
    """把底层冲突原因（字符串 / 枚举 / ``None``）翻译成领域枚举（**永不抛**）。"""
    if isinstance(raw, RestoreConflictReason):
        return raw
    if raw is None:
        return RestoreConflictReason.UNKNOWN
    return RESTORE_CONFLICT_REASON_MAP.get(
        str(raw), RestoreConflictReason.UNKNOWN,
    )


def restore_conflict_uuid(conflict: Any) -> Any:
    """从底层冲突对象取 uuid（兼容 ``asset_uuid`` / ``uuid`` 两种字段名）。

    **不认** ``asset_id``：数字 id 在 uuid 面无法表达，静默转换会把"某条
    资产的冲突"记到另一条资产头上，比直接失败更危险。

    Raises:
        NotImplementedError: 冲突项两个字段都没有（回收站层违约）。
    """
    for attr in ("asset_uuid", "uuid"):
        value = getattr(conflict, attr, None)
        if value is not None:
            return value
    raise NotImplementedError(
        "restore 冲突项既无 asset_uuid 也无 uuid：回收站层应返回 uuid 面结果"
        "（TrashService.restore_by_uuids）"
    )


# ======================================================================
# 统一呈现
# ======================================================================
class Described:
    """``describe`` / ``__str__`` / ``__repr__`` / ``__format__`` 的唯一实现。

    过去每个服务各写四件套，其中三件逐字相同；``__format__`` 还各自维护
    一份 ``"v"`` / ``"verbose"`` 规范 —— 改一处就多一种格式。

    子类只实现 :meth:`_describe_fields`：一串**已格式化**的 ``key=value``
    片段（顺序即输出顺序）。用片段而不是 ``(key, value)`` 二元组，是为了
    保留各自需要的格式（``{x!r}`` / ``{x:v}`` / 自定义 ``__str__``）而不把
    格式化规则塞进基类。

    输出契约::

        describe()        -> "ClassName(k=v, k2=v2)"
        f"{obj}"          -> describe()
        f"{obj:v}"        -> describe(verbose=True)      # "verbose" 同样接受
        f"{obj:x}"        -> ValueError（不认识的规范必须炸，不能静默）
    """

    __slots__ = ()

    def _describe_fields(self, *, verbose: bool) -> Iterator[str]:
        """返回 ``key=value`` 片段；``verbose`` 时追加细节字段。"""
        raise NotImplementedError

    def describe(self, *, verbose: bool = False) -> str:
        return "{}({})".format(
            type(self).__name__,
            ", ".join(self._describe_fields(verbose=verbose)),
        )

    def __str__(self) -> str:
        return self.describe()

    def __repr__(self) -> str:
        return self.describe()

    def __format__(self, spec: str) -> str:
        if spec == "":
            return self.describe()
        if spec in ("v", "verbose"):
            return self.describe(verbose=True)
        raise ValueError(f"Unsupported format spec: {spec!r}")


class MainThreadBound:
    """``_on_main`` 的唯一实现：把回调送到主循环线程执行。

    源域的四个服务（command / runtime / state / trash）都要"可能在别的
    线程被调用"的入口，规则完全一样：没接主循环就直接同步跑（单测 /
    未装配场景），接了就走 ``MainLoopService.call``（已在该线程时它自己
    直呼，不额外排队）。

    子类负责在 ``__init__`` 里把 ``main_loop``（可 ``None``）存到
    ``self._main_loop``。
    """

    __slots__ = ()

    #: 主线程调度器；``None`` = 直接同步执行。
    _main_loop: Any

    def _on_main(self, fn: Callable[[], T]) -> T:
        loop = self._main_loop
        if loop is None:
            return fn()
        return loop.call(fn)
