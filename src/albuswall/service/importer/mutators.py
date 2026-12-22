#
"""落库前的资产改写链（mutator）：拿到完整候选信息，改 ``AssetCreate`` 的任意字段。

位置
----
::

    asset_candidate_cache（缓存库）
        → process_candidate（进程池精判，产出 AssetCreate）
        → 【本模块】改写链
        → ImportRepository.insert_asset（主库 assets）

给谁用
------
想在**最后一步落库之前**看一眼完整候选信息、顺手改资产字段的宿主代码 /
插件：按 EXIF 补 ``city``、按来源规则改 ``file_path`` / ``mime_type``、
给某个源的资产预置 ``is_favorite`` / ``thumb_path`` 等等。导入链路本身
**不**认识任何具体 mutator —— 注册表为空时这一层是恒等变换
（:func:`apply_asset_mutators` 原样返回入参对象，导入行为一个字节都不变）。

为什么在 worker 线程而不是进程池
--------------------------------
``processing.process_candidate`` 跑在**子进程**里：无 DB、无状态、参数必须
可 pickle。mutator 是运行期注册的普通可调用对象（闭包 / 绑定方法 / 插件
实例），pickle 不过去，因此只能在 worker 线程上、``insert_asset`` 之前执行。
这也正好是"入库前"的定义：改完立刻落库，中间不再有异步窗口。

两个对象
--------
* :class:`AssetDraft` —— ``AssetCreate`` 的**可变**草稿。字段清单的唯一来源
  是 ``AssetCreate.COLUMNS``（DTO 增删字段本类自动跟随），mutator 直接
  ``draft.city = ...`` 改任意字段，改完由 :func:`apply_asset_mutators`
  折回不可变 DTO；
* :class:`AssetMutationContext` —— 上下文：这条候选的**全部字段**
  （``AssetCandidateCache`` 全列）、它所属的源配置快照、以及本轮这一批的
  **全部候选**（同批其它候选，供跨条决策，例如"同一目录里只留一张"）；
  其中的 :class:`AssetPlan` 是它**唯一**的可变部分：改写链排下的"入库后
  动作"（相簿 / 标签 / 任意回调）写在这里，由服务层在 ``insert_asset``
  成功之后执行 —— 入库前资产行还不存在，相簿成员与标签绑定写不进去。

契约（用例钉住）
----------------
1. **空链恒等**：没有注册任何 mutator 时原样返回入参，``insert_asset``
   收到的仍是同一个 ``AssetCreate``；
2. **按注册顺序串行**：后一个 mutator 看到前一个改完的结果；
3. **fail-open + 回滚**：mutator 抛异常 → 记日志 + 跳过这一条，并把它自己
   已经写进草稿的**半截修改回滚掉**（保留上一步的结果）。两件事都要：既不
   让钩子的 bug 把这批导入搞成 failed，也不让一个半途炸掉的钩子把写出
   "改了一半"的资产行。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Optional, Protocol, Sequence
from uuid import UUID

from albuswall.dto.import_ import AssetCandidateCache, AssetCreate
from albuswall.dto.source.query import IngestSourceSnapshot
from albuswall.log import Logger, getLogger

__all__ = [
    "AssetDraft",
    "AssetMutationContext",
    "AssetMutator",
    "AssetPlan",
    "apply_asset_mutators",
]

_logger: Logger = getLogger(__name__)


class AssetDraft:
    """``AssetCreate`` 的可变草稿（字段与 ``AssetCreate.COLUMNS`` 一一对应）。

    为什么不做成另一份 dataclass：字段清单只该有一份。这里用"取值字典 +
    白名单 ``__setattr__``"实现，``AssetCreate.COLUMNS`` 增删字段时本类自动
    跟随，不会出现"DTO 加了字段、草稿忘了同步、mutator 改不到"的死角。

    用法::

        def add_city(draft, context):
            # 判类型问服务，不要自己拼字符串前缀 / 后缀集合
            if plan_for_mime(context.candidate.mime_type).can_thumbnail:
                draft.city = "Shanghai"

    读 / 写都只认资产字段名；写不存在的字段名会抛 ``AttributeError``
    （而不是静默吞掉一个拼错的字段名）。
    """

    __slots__ = ("_values",)

    #: 字段清单的唯一来源。
    FIELDS = AssetCreate.COLUMNS

    def __init__(self, asset: AssetCreate) -> None:
        object.__setattr__(
            self, "_values", {col: getattr(asset, col) for col in self.FIELDS}
        )

    # ---------------------------------------------------------------- 构造 --
    @classmethod
    def from_asset(cls, asset: AssetCreate) -> "AssetDraft":
        """从不可变 DTO 复制一份草稿。"""
        return cls(asset)

    # ------------------------------------------------------------ 读写字段 --
    def __getattr__(self, name: str) -> Any:
        # 只在普通属性查找失败时被调用（``_values`` / 方法都不走这里）。
        values = object.__getattribute__(self, "_values")
        if name in values:
            return values[name]
        raise AttributeError(
            f"{type(self).__name__!r} has no asset field {name!r} "
            f"(known: {', '.join(self.FIELDS)})"
        )

    def __setattr__(self, name: str, value: Any) -> None:
        values = object.__getattribute__(self, "_values")
        if name not in values:
            raise AttributeError(
                f"{type(self).__name__!r} has no asset field {name!r} "
                f"(known: {', '.join(self.FIELDS)})"
            )
        values[name] = value

    # --------------------------------------------------------------- 复制 --
    def copy(self) -> "AssetDraft":
        """独立副本（改写链的回滚点）：改副本不影响原草稿。"""
        clone = AssetDraft.__new__(AssetDraft)
        object.__setattr__(clone, "_values", dict(self._values))
        return clone

    # ------------------------------------------------------------- 折回 DTO --
    def to_asset(self) -> AssetCreate:
        """折回不可变 DTO（缺字段 / 非法构造照常抛错，由调用方 fail-open）。"""
        return AssetCreate(**self._values)

    def changed_fields(self, original: AssetCreate) -> tuple[str, ...]:
        """与 ``original`` 不同的字段名，按 ``COLUMNS`` 顺序。"""
        return tuple(
            col for col in self.FIELDS
            if self._values[col] != getattr(original, col)
        )

    def __repr__(self) -> str:
        return f"AssetDraft({self._values!r})"


@dataclass(slots=True)
class AssetPlan:
    """改写链排下的**入库后**动作（相簿 / 标签 / 任意回调）。

    为什么不在改写链里直接写相簿 / 标签：改写链跑在 ``insert_asset`` **之前**，
    那一刻 ``assets`` 行还不存在，``album_assets.asset_id`` /
    ``asset_tags.asset_id`` 都没有可指的主键。所以这里只登记"想做什么"，
    由 ``ImportService._finalize`` 在插入成功后执行（失败只记日志，不影响
    已落库的资产，与"两次提交、两个库"的既有口径一致）。

    三个口子都是**可编程的**，不是硬编码的三种动作：

    * :attr:`albums` —— 相簿**标题**列表，执行时按标题 ensure（不存在就建）；
    * :attr:`tags`   —— 标签**路径**列表（``parent/child``），执行时 ensure；
    * :attr:`callbacks` —— 任意 ``cb(asset_uuid: UUID) -> None``，给宿主 /
      插件留的逃生口（想写别的表、发通知、记外部日志都在这里做）。
    """

    #: 相簿标题（按标题 ensure，重复的标题只执行一次）。
    albums: list[str] = field(default_factory=list)
    #: 标签路径（``parent/child``，按路径 ensure）。
    tags: list[str] = field(default_factory=list)
    #: 入库后回调（``cb(asset_uuid)``），按登记顺序执行。
    callbacks: list[Callable[[UUID], None]] = field(default_factory=list)

    def is_empty(self) -> bool:
        return not (self.albums or self.tags or self.callbacks)

    # ---------------------------------------------------------------- 登记 --
    def add_album(self, *titles: str) -> None:
        """登记"加入这些相簿"（按标题，空标题忽略）。"""
        self.albums.extend(t for t in titles if t and t.strip())

    def add_tags(self, *paths: str) -> None:
        """登记"打上这些标签"（按 ``parent/child`` 路径，空路径忽略）。"""
        self.tags.extend(p for p in paths if p and p.strip())

    def after_insert(self, callback: Callable[[UUID], None]) -> None:
        """登记一个入库后回调 ``cb(asset_uuid)``。"""
        if not callable(callback):
            raise TypeError("after_insert() expects a callable")
        self.callbacks.append(callback)

    def __repr__(self) -> str:
        return (
            f"AssetPlan(albums={self.albums!r}, tags={self.tags!r}, "
            f"callbacks={len(self.callbacks)})"
        )


@dataclass(frozen=True, slots=True)
class AssetMutationContext:
    """一次改写调用的**只读**上下文（候选全字段 + 源快照 + 本轮这批候选）。

    :candidate: 这条候选在缓存库里的完整一行（``AssetCandidateCache`` 全列，
        含 ``id`` / ``created_at`` / ``status`` / ``claimed_*``）；
    :source: 该候选所属源的配置快照；手动导入（``source_id=0``）或快照缺失
        时为 ``None``；
    :batch: 本轮这一批**全部**候选（含 ``candidate`` 自己），按
        ``get_pending_candidates`` 的 ``id`` 升序；供跨条决策，改不改资产由
        mutator 自己决定；
    :plan: 唯一的可变出口：排下入库后动作（相簿 / 标签 / 回调），见
        :class:`AssetPlan`。上下文本身 frozen，plan 对象是可变的。
    """

    candidate: AssetCandidateCache
    source: Optional[IngestSourceSnapshot] = None
    batch: Sequence[AssetCandidateCache] = ()
    plan: AssetPlan = field(default_factory=AssetPlan)

    @property
    def source_path(self) -> str:
        """``source.source_path``；没有源快照时为空串（与导入链路的降级一致）。"""
        return self.source.source_path if self.source is not None else ""


class AssetMutator(Protocol):
    """落库前的资产改写钩子。

    通常**原地改** ``draft`` 并返回 ``None``；也可以返回 ``AssetDraft`` /
    ``AssetCreate`` 表示"整条替换"（后续 mutator 看到替换后的结果）。
    """

    def __call__(
            self, draft: AssetDraft, context: AssetMutationContext,
    ) -> "Optional[AssetDraft | AssetCreate]": ...


def apply_asset_mutators(
        mutators: Sequence[AssetMutator],
        asset: AssetCreate,
        context: AssetMutationContext,
) -> AssetCreate:
    """按注册顺序跑改写链，返回可以写库的 ``AssetCreate``。

    空链 → 原样返回 ``asset``（同一个对象，零分配）；否则最后折回一份新的
    不可变 DTO，``asset`` 本身不会被修改（``AssetCreate`` 是 frozen 的）。
    """
    if not mutators:
        return asset

    draft = AssetDraft(asset)
    for mutator in mutators:
        # 回滚点：钩子炸掉时它自己写过的字段一起丢掉（见模块文档的第 3 条）。
        before = draft.copy()
        try:
            outcome = mutator(draft, context)
        except Exception:  # noqa: BLE001 —— 钩子是宿主代码，不拖垮整批导入
            _logger.exception(
                "Asset mutator %s raised; its partial edits were rolled back "
                "(candidate=%s, path=%s)",
                _mutator_name(mutator), context.candidate.uuid,
                context.candidate.path,
            )
            draft = before
            continue

        if outcome is None:
            continue
        if isinstance(outcome, AssetDraft):
            draft = outcome
        elif isinstance(outcome, AssetCreate):
            draft = AssetDraft(outcome)
        else:
            _logger.warning(
                "Asset mutator %s returned an unsupported value %r; ignored "
                "(candidate=%s)",
                _mutator_name(mutator), type(outcome).__name__,
                context.candidate.uuid,
            )

    try:
        result = draft.to_asset()
    except Exception:  # noqa: BLE001 —— 草稿被改坏时退回原始 DTO
        _logger.exception(
            "Asset draft could not be rebuilt into AssetCreate; falling back "
            "to the unmodified asset (candidate=%s)", context.candidate.uuid,
        )
        return asset

    changed = draft.changed_fields(asset)
    if not changed:
        # 链条存在但没人真的改字段（例如规则一条都没命中）：还回**入参对象**，
        # 让"空链恒等"这条契约在"有链但无改动"时也成立（identity 不动）。
        return asset

    _logger.debug(
        "Asset mutators changed %d field(s) for candidate %s: %s",
        len(changed), context.candidate.uuid, ", ".join(changed),
    )
    return result


def _mutator_name(mutator: object) -> str:
    """日志用的钩子名：函数取 ``__qualname__``，对象取类名。"""
    name = getattr(mutator, "__qualname__", None)
    if isinstance(name, str) and name:
        return name
    return type(mutator).__name__
