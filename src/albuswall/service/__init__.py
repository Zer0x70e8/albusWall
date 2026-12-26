#
"""服务装配层。

本模块是**唯一**知道"哪些服务存在、彼此怎么接线"的地方。它做三件事：

1. 声明 ``Services`` 类型表（容器 key → 服务类型），交给
   :func:`~albuswall.utils.registry.build_getters` 懒构造；
2. 把**信号拓扑**接起来（源变更 → 状态层 / 触发器桥接层；扫描完成 →
   导入 worker；**访问到资产 → 按需生成缩略图**）；
3. 按"依赖在前"的顺序登记 ``on_boot``，按拆除顺序登记 ``on_exit``。

**命令面不在这里**：``album.*`` / ``asset.*`` / ``tag.*`` / ``source.*`` 这些
命令的实现与装配都在 :mod:`albuswall.cli`（``cli.commands`` 实现、``cli.command``
机制、``cli._service`` 分派、``cli.bootstrap`` 装配）。本层只提供命令要调的
service；两者之间只有容器 key 这一条边。

退出钩子的真实名字
------------------
``albuswall.core.Application``（``core/application.py``）只提供四个钩子：

``on_boot`` / ``on_init`` / ``on_loop`` / ``on_exit``。
**没有 ``on_final``** —— 规格书里的 ``on_final`` 是旧包的名字，本仓库不存在；
``CoreApplication.finally_()`` 里跑的就是 ``hooks_map["exit"]``，即
``on_exit`` 登记的那批钩子。因此本模块全部用 ``on_exit``，且
``run_hooks`` 按**登记顺序**执行（不反转），拆除顺序 = 登记顺序。

状态变更怎么订阅
----------------
``TrackingState`` **不再**提供 ``observe`` 回调（旧 ``configue.state``
的 ``ObservableNamespace`` 那套随之退休，仓库内没有任何订阅方）。运行时
状态的变化一律由发出变更的**服务**通过 ``SignalDescriptor`` 广播：
``SourceService`` / ``SourceTrashService`` / ``AssetOpsService`` 等各自的
信号就是唯一入口，界面用 ``Presenter.subscribe`` 订阅。

业务域一览（每个包的 owner 表见各自 ``__init__`` 的 docstring）
-------------------------------------------------------------
===========================  ==========================================
包                           职责
===========================  ==========================================
``service/source/``          ``ingest_source``：五层（command / runtime /
                             state / trigger / trash）
``service/importer/``        ``asset_candidate_cache`` → ``assets``
``service/dedupe/``          同源去重：找重复 → 打系统标签 → 同步「可能重复」相册
``service/thumbnail/``       ``assets.thumb_*``：**按需**生成 + 孤儿清理
``service/availability/``   源**运行时**可用性（在线 / 拔盘 / 目录消失）
``service/view/``            只读门面（跨 assets / albums / album_assets）
``service/asset/``           写：收藏 / 软删 / 相册成员 / 资产↔标签；
                             资产级回收站（30 天保留期 + 定时清理）
``service/album/``           ``albums`` 生命周期
``service/tag/``             ``tags`` 树 + ``tag_aliases``（路径跳转）
===========================  ==========================================

包与包之间**没有** import 关系：它们只在装配层通过信号相遇 ——

::

    SourceRuntime.scan_finished  ─→ ImportService.trigger
    SourceService.source_*       ─→ SourceStateService / SourceTriggerService
    SourceTrashService.sources_changed ─→ State + Trigger（按 kind 分发）
    ViewService.assets_viewed    ─→ ThumbnailService.request_bulk（按需生成）
    SourceStateService.availability_changed ─→ AvailabilityService（转发）

界面的订阅**不**在这里接线：presenter 通过
``Presenter.subscribe``（内部是 ``ui/utils`` 的 ``SignalAdapter``）自己订阅
服务信号，缺服务就静默降级 —— 装配层不需要知道界面存在。界面关心的信号：

::

    SourceService.source_created/changed/deleted ─→ 导入源页 reload
    SourceTrashService.sources_changed           ─→ 导入源页 reload
    SourceService.source_deleted /               ─→ 资产视图扇出（网格 / 相册封面 /
      SourceTrashService.sources_changed            标签栏）：源是资产可见性的一段
    AlbumService.album_changed                   ─→ 相册列表 refresh
    TagService.tags_changed                      ─→ 标签树 / chip 重读
    AssetTagService.tags_changed                 ─→ 标签栏 / 网格（按标签过滤）
    AssetOpsService.assets_changed               ─→ 网格 / 详情页 / 相册封面
    ImportService.assets_imported                ─→ 网格 refresh（新资产可见）
    ThumbnailService.thumbnail_ready             ─→ 网格 / 导航条补加载
    TrashService.assets_purged                   ─→ 网格 refresh（回收站清理）
    ConfigSettingsService.settings_changed       ─→ 设置页重读 + 主题/语言/日志生效

缩略图**没有**自动回填：导入完成后不会扫全库补图，"看到哪页生成哪页"。

导入链路唯一给宿主 / 插件的扩展点：``ImportService`` 的**改写链**
（``service/importer/mutators.py``）—— 在候选落库之前拿到这条候选的全部
字段 + 本轮这批候选，改资产任意字段；容器里没有 ``import_asset_mutators``
时链条为空，是恒等变换（见下面的 ``import_service`` 装配注释）。
"""

from collections.abc import Callable
from typing import Any, TypedDict

from albuswall.core import Application, Container
from albuswall.log import getLogger
from albuswall.utils.registry import build_getters, register_all
from albuswall.utils.signals import Signal

from albuswall.dto.visibility import AssetVisibility

from .album import AlbumService
from .availability import AvailabilityService
from .asset import (
    AssetOpsService,
    AssetTagService,
    TrashCleanupScheduler,
    TrashService,
)
from .config_settings import ConfigSettingsService
from .dedupe import DedupeService
from .importer import (
    ImportService,
    RepositoryAlbumDirectory,
    RepositoryAssetActions,
)
from .main_loop_service import MainLoopService
from .media import MediaTypeService
from .source import (
    SourceRuntime,
    SourceService,
    SourceStateService,
    SourceTrashService,
    SourceTriggerService,
)
from .tag import AliasService, TagService
from .thumbnail import (
    ThumbnailCleaner,
    ThumbnailService,
    install_dirty_recovery,
    load_cleaner_config,
)
from .query import QueryService
from .view import ViewService

__all__ = ["Services", "register_service"]

logger = getLogger(__name__)

#: 启动那轮去重任务的优先级（TaskService 按 priority **升序**执行，0 最高）。
#: 去重是后台补算：让位给导入 / 缩略图 / 扫描这些用户在等结果的活。
BOOT_DEDUPE_PRIORITY: int = 10


class Services(TypedDict):
    # ---- 主线程调度（服务层写入口的线程边界，见 main_loop_service）----
    main_loop_service: MainLoopService
    # ---- 导入 worker（``service/importer/``）----
    import_service: ImportService
    # 导入动作出口（相簿 / 标签）。**不是**服务（没有信号、没有生命周期），
    # 只是 worker 线程要用的写库适配器；放在这张表里是为了有一处装配声明。
    import_actions: RepositoryAssetActions
    # ---- 导入源域（五层拆分，见 albuswall.service.source）----
    source_service: SourceService                 # 被动写命令
    source_runtime: SourceRuntime                 # 常驻任务
    source_state_service: SourceStateService      # 运行时数据
    source_trigger_service: SourceTriggerService  # 触发器桥接
    source_trash_service: SourceTrashService      # 回收站（软删 / 恢复 / 异步 purge）
    # ---- 缩略图域（按需生成，见 service/thumbnail/service.py）----
    thumbnail_service: ThumbnailService           # 渲染 worker（只按需排任务）
    thumbnail_cleaner: ThumbnailCleaner           # 孤儿 PNG 清理（脏退出后跑）
    # ---- 可用性（源的运行时事实 → 读路径的排除集）----
    availability_service: AvailabilityService     # 只读翻译层（不自己判定）
    # ---- 资产类型（格式 → 怎么处理：能否缩略 / 能否预览 / 画什么占位）----
    media_type_service: MediaTypeService          # 唯一的"这个格式怎么办"入口
    # ---- 资产域（读写分离见 service/asset/__init__.py）----
    view_service: ViewService                     # 只读门面（相簿 / 资产查询）
    query_service: QueryService                   # 查询表达式求值（搜索）
    asset_ops_service: AssetOpsService            # 写：收藏 / 软删 / 相册成员
    asset_tag_service: AssetTagService            # 写：资产↔标签绑定
    trash_service: TrashService                   # 资产回收站（保留期清理）
    trash_cleanup_scheduler: TrashCleanupScheduler  # 定时投递 cleanup_expired
    # ---- 去重（同源内按 hash/尺寸分组 → 打系统标签）----
    dedupe_service: DedupeService                 # 被动：导入完 / 手动命令驱动
    # ---- 相簿 / 标签 ----
    album_service: AlbumService                   # 相簿生命周期（albums 写）
    tag_service: TagService                       # 标签树生命周期（tags 写）
    alias_service: AliasService                   # 标签别名（tag_aliases 写）
    # ---- 软件设置（配置门面的读 / 写 / 落盘 + ``settings_changed`` 广播）----
    config_settings_service: ConfigSettingsService


_ARG_MAP: dict[str, Callable[[Any, Container], Any]] = {
    # 主线程调度器：``main_loop`` 由 ``entry/main.py`` 的 phase 4 放进容器（与
    # ``loop.run()`` 同一个对象）。这里用 ``get`` 而不是 ``require``：容器里
    # 没有主循环（单测直接调 ``register_service``、装配早期）是**合法状态**，
    # 此时 ``MainLoopService`` 退化为同步执行，不该在启动期抛
    # ``MissingDependencyError``。见 tests/test_source_wiring.py 的用法。
    "main_loop_service": lambda t, c: t(c.get("main_loop")),
    # 导入 worker：``ImportService(repo, candidates, task, source_repo,
    # asset_mutators)``。
    # 前两个是两个库的仓储（``import_repo`` 主库的 assets，``candidate_repo``
    # 缓存库的候选队列），服务本身不区分它们各是哪个文件；``source_repo`` 用于
    # 每轮构建 file_type_check 快照（缺它也不致命，只是全部降级为 SUFFIX）。
    # ``asset_mutators`` 是落库前的改写链（见 ``service/importer/mutators.py``）：
    # 容器里没有 ``import_asset_mutators`` 就只有"源规则"那一个钩子 —— 规则为
    # 空时链条一个人都不改，导入行为与这一层存在之前完全一致；要装钩子的一方
    # 自己往容器里注册这个键（排在规则钩子之后）。
    # ``actions`` 是入库后动作的出口（相簿 / 标签），见
    # ``service/importer/actions.py``；没接线时规则里的 albums / tags 只记一条
    # warning，不影响资产入库。
    "import_service": lambda t, c: t(
        c.get("import_repo"),
        c.get("candidate_repo"),
        c.get("task_service"),
        c.get("ingest_source_repo"),
        asset_mutators=c.get("import_asset_mutators"),
        actions=c.get("import_actions"),
    ),
    # 动作出口：资产仓储写成员 / 绑定，标签仓储 ensure 路径，相簿仓储负责建。
    # 「相簿视图抽象」= ``RepositoryAlbumDirectory``（读走 ``view_repo``，
    # 写走 ``album_repo``），规则里只写得出相簿**标题**。
    "import_actions": lambda t, c: t(
        c.get("asset_repo"),
        c.get("tag_repo"),
        RepositoryAlbumDirectory(c.get("album_repo"), c.get("view_repo")),
    ),
    # ---- 导入源域 ----------------------------------------------------
    # 依赖方向即构造顺序：command 无依赖 → runtime 依赖 repo/task →
    # state 依赖 runtime + 三个命令信号 → trigger 依赖 repo/facade + 同三个信号。
    #
    # ``main_loop`` 注入给两个**写入口**服务（command / state）：它们的 public
    # 方法要保证在主循环线程执行（TRACKING 的属主线程约定 + Signal 同步派发），
    # 详见 ``main_loop_service`` 与两个服务类 docstring 的"线程边界"段落。
    "source_service": lambda t, c: t(
        c.get("ingest_source_repo"),
        main_loop=c.require("main_loop_service"),
    ),
    "source_runtime": lambda t, c: t(
        c.get("import_repo"),
        c.get("candidate_repo"),
        c.get("task_service"),
        c.get("ingest_source_repo"),
        # 运行控制命令（force_scan / stop_scan）与 status() 会从 IPC 线程进来，
        # 而任务表只允许主线程改 —— 边界由 runtime 自己收口。
        main_loop=c.require("main_loop_service"),
    ),
    "source_state_service": lambda t, c: t(
        c.get("ingest_source_repo"), c.get("source_runtime"),
        main_loop=c.require("main_loop_service"),
        source_created=c.get("source_service").source_created,
        source_changed=c.get("source_service").source_changed,
        source_deleted=c.get("source_service").source_deleted,
        trash_changed=c.get("source_trash_service").sources_changed,
    ),
    "source_trigger_service": lambda t, c: t(
        c.get("ingest_source_repo"), c.get("trigger_facade"),
        source_created=c.get("source_service").source_created,
        source_changed=c.get("source_service").source_changed,
        source_deleted=c.get("source_service").source_deleted,
    ),
    # 回收站：唯一持有 Reconciler 的服务。构造即注册对账条目
    # （``on_startup=True`` —— 上次异常退出时软删了但没 purge 的源，靠
    # Reconciler.start() 那一刻补齐），所以它必须在 on_boot 就被构造出来，
    # 也就是**早于** on_loop 里的 ``reconciler.start()``。
    #
    # 依赖里 ``reconciler`` 用 ``get``：infrastructure bootstrap 注册了它，
    # 但只有在有人取用时才实例化（没人取用 = 不会有对账条目 = 不需要启动）。
    # 本服务是它唯一的取用方，「取用即实例化」正好让 on_loop 的
    # ``has_instance`` 判断为真。
    "source_trash_service": lambda t, c: t(
        c.get("ingest_source_repo"),
        c.get("thumbnail_repo"),
        c.get("reconciler"),
        main_loop=c.require("main_loop_service"),
    ),
    # ---- 缩略图域 ----------------------------------------------------
    # 只注入 worker 需要的东西：按需请求由装配层的信号驱动，本服务不认识
    # ViewService，也不认识 UI。
    "thumbnail_service": lambda t, c: t(
        c.get("task_service"),
        c.get("thumbnail_repo"),
        c.get("ingest_source_repo"),
        # 离线源不排渲染任务、不交旧缩略图路径（见服务 docstring）。
        availability=c.get("availability_service"),
    ),
    # 清理器只需要一份算好 root 的配置（root 与 ThumbnailService 严格同源）。
    # 用工厂 lambda 而不是默认工厂：默认工厂会传 ``db`` 进去。
    "thumbnail_cleaner": lambda t, c: t(load_cleaner_config()),
    # ---- 可用性 ------------------------------------------------------
    # 只读翻译层：判定在源域（``source_state_service``），本服务连"当前离线
    # 源"与"某张资产在哪个源"都现问，自己不存状态 —— 两份状态就是两个更新
    # 时机，少更新一次的表现恰好是"缩略图还在、文件读不出"。
    "availability_service": lambda t, c: t(
        c.get("source_state_service"),
        c.get("view_repo"),
    ),
    # ---- 资产类型 ----------------------------------------------------
    # 无依赖、无状态的决策层：构造它就是拿个调用入口。所有方法都委托给
    # ``service/media/service.py`` 的纯函数，所以界面线程 / 服务层 /
    # 导入的进程池拿到的回答完全一致。
    "media_type_service": lambda t, c: t(),
    # ---- 资产域 ------------------------------------------------------
    # ``availability`` 注入"当前离线源"门面：读路径的可见性过滤器要带上运行时
    # 那一段（软删 / 用户隐藏是持久段，仓储自己就能拼），见
    # ``ViewService._visibility``。
    "view_service": lambda t, c: t(
        c.get("view_repo"),
        availability=c.get("availability_service"),
    ),
    "query_service": lambda t, c: t(
        c.get("view_service"),
        c.get("tag_service"),
    ),
    "asset_tag_service": lambda t, c: t(
        c.get("asset_repo"),
        c.get("tag_repo"),
        c.get("view_repo"),
    ),
    # 回收站：clock 走默认 ``utcnow``（测试可构造时自己注入）。
    "trash_service": lambda t, c: t(
        c.get("trash_repo"),
        c.get("trash_state_repo"),
    ),
    "trash_cleanup_scheduler": lambda t, c: t(
        c.get("trash_service"),
        c.get("task_service"),
    ),
    # 构造顺序：asset_ops 依赖 trash_service（恢复 / 清空）与 asset_tag_service
    # （将来批量打标签用）。两者都在上面，容器懒构造保证顺序成立。
    "asset_ops_service": lambda t, c: t(
        c.get("asset_repo"),
        c.get("view_repo"),
        c.get("trash_service"),
        c.get("asset_tag_service"),
    ),
    # ---- 去重 ----
    # 三个仓储 + 源仓储（规则快照的来源，缺它就没有规则 = 全部用默认口径）。
    # 服务自己不开线程、不发周期任务：只在 ``ImportService.assets_imported``
    # 或命令 ``dedupe.run`` 到时干活（见 ``service/dedupe/service.py``）。
    # ``group_repo``：重复组落成 ``groups`` / ``group_assets``（展开流的块）。
    # ``asset_ops_service``：只给清理用（``dedupe.clean`` 把非保留项送进回收站，
    # 走服务层写入口才发得出 ``assets_changed``）。它不依赖 dedupe，无环。
    "dedupe_service": lambda t, c: t(
        c.get("dedupe_repo"),
        c.get("asset_repo"),
        c.get("tag_repo"),
        c.get("ingest_source_repo"),
        c.get("group_repo"),
        c.get("asset_ops_service"),
    ),
    # ---- 相簿 / 标签 ----
    "album_service": lambda t, c: t(
        c.get("album_repo"),
        c.get("view_repo"),
    ),
    "tag_service": lambda t, c: t(c.get("tag_repo")),
    "alias_service": lambda t, c: t(c.get("tag_repo")),
    # 软件设置：只包一层配置门面（``configue`` 由 setup_config 放进容器）。
    # 这里必须 ``require``：拿到 ``None`` 门面的设置服务只会在第一次读设置时
    # 才炸（而且炸在别人栈里），不如在取依赖时就报清楚。
    "config_settings_service": lambda t, c: t(c.require("configue")),
}


def _dispatch_trash_change(container: Container) -> Callable[..., None]:
    """构造 ``SourceTrashService.sources_changed`` 的分发器。

    契约：``cb(sender: SourceTrashService, *, source_id: int, kind: str)``。

    分发规则（见规格书 §5）：

    * ``soft_delete`` / ``restore`` → 状态层重评估 **+** 触发器桥接层
      ``remove`` / ``upsert``。两者都是 UI 写路径（主线程），符合 state 的
      属主约定；
    * ``purged`` → **忽略**。它是软删的异步续集，跑在 reconciler 的工作
      线程上；此时状态层早已把该源踢出跟踪集，且绝不能在非属主线程写 state。

    状态层**不区分** ``soft_delete`` / ``restore``：它以 DB 当前状态为准
    （软删后 ``get_sync_candidate`` 返回 ``None``，恢复后重新可见），
    分支差异全在仓储查询里。
    """
    def _dispatch(
            _sender: object,
            *,
            source_id: int,
            kind: str,
    ) -> None:
        # purged 在 reconciler 工作线程 emit，禁止碰 state。
        if kind == "purged":
            return

        # soft_delete / restore 都跑在 UI 写路径（主线程）：状态层以 DB 当前
        # 状态为准重评估，触发器桥接层按 kind 补一次 upsert / remove。
        # payload 契约与真实信号一致：全部走关键字
        # （``cb(sender, *, source_id: int, kind: str)``），本函数的签名
        # ``(*, source_id, kind)`` 就是这条契约的强制点。
        container.get("source_state_service").refresh_source(source_id)

        trigger = container.get("source_trigger_service")
        if kind == "restore":
            trigger.on_source_upserted(source_id)
        else:
            # soft_delete（以及未来新增的"不可见"类事件）：先撤触发器。
            trigger.on_source_removed(source_id)

    return _dispatch


def _wire_scan_to_import(container: Container) -> None:
    """扫描完成 → 唤醒导入 worker。

    契约：``cb(sender: SourceExecutor, *, event: SourceScanFinished)``。
    ``ImportService.trigger()`` 不接受参数，用 ``lambda`` 把 sender 与
    payload 一起吞掉（``**_kw``），payload 只用于日志 / UI，不是导入的输入 ——
    导入 worker 永远自己从候选缓存表拉 pending，避免"信号里带数据"造成
    重放与漏扫。
    """
    # 契约：``cb(sender, *, event=...)``；trigger() 不收参数。
    container.get("source_runtime").scan_finished.connect(
        lambda _sender, **_kw: container.get("import_service").trigger()
    )


def _wire_source_rules_reload(container: Container) -> None:
    """源配置变了 → 重新加载导入规则。

    规则（``ingest_source.import_rules``）是**配置**：导入链路只在
    ``ImportService.start()`` 时读一次，之后每条候选只查内存快照 ——
    否则一轮几万条资产就是几万次查询。代价是"改了规则不生效"，所以这里
    把 ``SourceService.source_changed``（UI / CLI / IPC 的**所有**写路径都会
    发它）接到 ``reload_import_rules()`` 上：改完即生效，而快照仍然是
    "启动时读一次 + 配置变更时刷新"，不是"每条资产读一次"。

    ``source_created`` 也必须接：新建源**当场**就会建扫描任务
    （``SourceStateService._on_created`` 在同一轮 ``emit`` 里排任务），拿着
    不含新源的快照去导入，规则就等于不存在。实测踩过：新建带规则的源之后，
    最先入库的 90 条资产 ``taken_at`` 全是 Exif 时间（规则对它们完全没生效），
    后面 9,992 条才正常。本函数在启动序列里早于 ``SourceStateService.start()``
    注册，所以「重载」总是排在「扫描任务排队」之前。

    ``source_deleted`` 不必接：源都没了，规则也不会再被匹配。恢复 / 软删走的是
    trash 服务，那里改动的是可见性而不是规则。
    """
    source_service = container.get("source_service")
    reload_rules = lambda _sender, **_kw: (  # noqa: E731 —— 同一段回调接两个信号
        container.get("import_service").reload_import_rules()
    )
    source_service.source_changed.connect(reload_rules)
    source_service.source_created.connect(reload_rules)


def _wire_import_to_dedupe(container: Container) -> None:
    """导入成功 → 跑一轮去重。

    契约：``cb(sender: ImportService, *, ok, failed, skipped, retry, timeout)``
    —— 载荷里只有计数，没有 source id，所以一轮去重扫**全部源**（一次分组扫描
    + 一次绑定扫描，都与资产总数成线性，见 ``service/dedupe/service.py`` 的
    "慢不慢"）。

    跑在**导入 worker 线程**上（信号就是在那里发的）：去重服务只写库、不发
    主线程状态，与 ``RepositoryAssetActions`` 在导入链路上打标签是同一套做法。
    ``ok == 0``（这一轮什么都没入库）时直接返回 —— 没新资产就没有新的重复。

    **这条信号不是唯一的触发点**：它只在"这一轮真的进了新资产"时才发，所以
    一个早就导完的库（或装了去重服务之后还没再导入过的库）永远等不到它 ——
    启动时还有一轮补算，见 :func:`_boot_dedupe_round`。
    """
    def _on_imported(_sender: object, **payload: object) -> None:
        if int(payload.get("ok", 0) or 0) <= 0:
            return
        container.get("dedupe_service").run()

    container.get("import_service").assets_imported.connect(_on_imported)


def _boot_dedupe_round(container: Container) -> None:
    """启动时补跑一轮去重（投给 TaskService，低优先级）。

    为什么必须有这一轮
    ------------------
    去重原本只由 ``ImportService.assets_imported`` 驱动，而那个信号要求
    ``ok > 0``。于是两种情况会**永远**没有系统标签，且全程安静（服务没被调
    就不会打日志）：

    * 库是去重服务上线**之前**导进来的（实测的 20,731 条资产就是这样：
      资产 ``created_at`` 全是 2026-12-22，去重服务 12-23 才落地 → 库里
      3,480 个重复组、12,398 条绑定该写没写）；
    * 用户删了重复项 / 改了规则之后没有新的导入 —— 旧标签也就一直挂在那儿。

    代价可以忽略：一轮 20,731 条资产实测 0.22 s（零写的幂等轮），首次写
    12,398 条绑定 0.34 s（见 ``service/dedupe/service.py`` 的"慢不慢"），所以
    每台机器每次启动都跑，换来"标签永远跟着库里的事实走"。
    """
    def _run() -> None:
        result = container.get("dedupe_service").run()
        if result["added"] or result["removed"]:
            logger.info(
                "Boot dedupe round: groups=%d added=%d removed=%d",
                result["groups"], result["added"], result["removed"],
            )

    try:
        container.get("task_service").submit(
            _run, priority=BOOT_DEDUPE_PRIORITY)
    except Exception:  # noqa: BLE001 —— 排不进队列不该拦住启动
        logger.warning(
            "Cannot schedule the boot dedupe round; duplicate tags will only "
            "be refreshed after the next import", exc_info=True,
        )


def _wire_dedupe_rules_reload(container: Container) -> None:
    """源配置变了 → 重新加载去重规则。

    与 ``_wire_source_rules_reload`` 同一条理由：规则只在启动时读一次（每条
    资产不查一次源配置），所以改规则要靠这次刷新让快照重读。
    """
    container.get("source_service").source_changed.connect(
        lambda _sender, **_kw: (
            container.get("dedupe_service").reload_rules()
        )
    )


def _wire_trigger_refresh(container: Container) -> None:
    """触发器到点 → 单源重扫。

    契约：``cb(sender, *, source_id: int)``。出站链路固定走
    ``trigger_refresh_signal``（由 ``infrastructure/trigger`` 的 facade
    ``update_callback`` 发射），本层只负责把它接到状态层。
    """
    container.get("trigger_refresh_signal").connect(
        lambda _sender, *, source_id: (
            container.get("source_state_service").refresh_source(source_id)
        )
    )


def _wire_view_to_thumbnail(container: Container) -> None:
    """访问到资产 → 按需请求缩略图。

    契约：``cb(sender: ViewService, *, asset_uuids: tuple[UUID, ...])``。

    **这是缩略图唯一的自动入口**：导入完成后没有任何批量回填，因此
    "打开应用不干活，翻到哪页才生成哪页"。``request_bulk`` 自己有上限
    （``batch_size``）、有去重（``_inflight``）、有冷却（永久失败），所以这里
    只做"转发"，不在这里做任何过滤 —— 过滤规则归服务，装配层不做业务判断。

    缩略图侧收 ``visibility=AssetVisibility.THUMBNAIL_ON_DEMAND``：回收站里的
    资产、**用户隐藏的**资产都要能出图（隐藏的在「被隐藏」库视图里看得见），
    而"源离线"照旧不放行 —— 拔盘时不该为了回收站里的一张旧图去碰一个读不出来
    的挂载点。
    """
    container.get("view_service").assets_viewed.connect(
        lambda _sender, *, asset_uuids: container.get(
            "thumbnail_service"
        ).request_bulk(
            asset_uuids, visibility=AssetVisibility.THUMBNAIL_ON_DEMAND)
    )


def _wire_source_trash(container: Container) -> None:
    """回收站（软删 / 恢复 / 硬删）→ 状态层 + 触发器桥接层。

    接的是 ``SourceTrashService.sources_changed``（不再是占位信号）：占位信号
    的用途是「服务还没迁出、通道先留好」，服务已迁入 ``service/source/trash``，
    占位物随之删除 —— 留着两个信号只会让"到底谁在发"变得含糊。
    """
    container.get("source_trash_service").sources_changed.connect(
        _dispatch_trash_change(container)
    )


def register_service(container: Container):
    """注册全部服务并接线。

    容器里必须已有：``ipc_service`` /
    ``ingest_source_repo`` / ``import_repo`` / ``candidate_repo`` /
    ``task_service`` / ``trigger_facade``（由 ``entry/main.py`` 的 phase 6 注册）。
    """
    # 触发器到点信号：出站链路的公共落点。既是基础设施（facade 发射它）
    # 与业务层（状态层订阅它）之间唯一的耦合点，就必须有人先把它注册好。
    container.register(
        "trigger_refresh_signal",
        lambda: Signal(name="TriggerRefreshRequested"),
        returns=Signal,
    )
    # 回收站变更**不再**有占位信号：它已经是真实服务
    # （``service/source/trash``）的 ``sources_changed``，见 ``_wire_source_trash``。

    register_all(
        build_getters(
            container,
            Services.__annotations__,
            arg_map=_ARG_MAP
        ),
        container.reg,
    )

    # ── 接线：信号拓扑 ────────────────────────────────
    Application.on_boot(lambda: _wire_scan_to_import(container))
    Application.on_boot(lambda: _wire_import_to_dedupe(container))
    Application.on_boot(lambda: _wire_dedupe_rules_reload(container))
    Application.on_boot(lambda: _wire_trigger_refresh(container))
    Application.on_boot(lambda: _wire_source_trash(container))
    Application.on_boot(lambda: _wire_source_rules_reload(container))
    Application.on_boot(lambda: _wire_view_to_thumbnail(container))

    # ── on_boot：按"依赖在前"的顺序注册 ────────────────
    # 1. runtime 先起：state.start() 会立刻产出第一份对账计划，宿主必须
    #    已经能接（reconcile 对未 started 的 runtime 是 no-op，会把首轮
    #    扫描静默吞掉）。
    Application.on_boot(lambda: container.get("source_runtime").start())
    # 2. import worker 必须早于 state：state 首轮 reconcile 就会提交扫描
    #    任务，任务产出的候选需要有人消费。
    Application.on_boot(lambda: container.get("import_service").start())
    # 3. state 再全量装载 + 建首轮任务。
    Application.on_boot(lambda: container.get("source_state_service").start())
    # 3.5 可用性门面紧跟着起：它只订阅 state 的信号，但读路径（view /
    #     thumbnail）随时可能被界面调用，晚一步就可能错过一次翻转。
    Application.on_boot(
        lambda: container.get("availability_service").start()
    )
    # 4. trigger 最后起：它全量读一次 trigger_config 交给 facade。
    Application.on_boot(
        lambda: container.get("source_trigger_service").start()
    )
    # 5. 回收站：构造即向 Reconciler 注册对账条目（on_startup=True），
    #    因此必须**早于** on_loop 里的 ``reconciler.start()`` —— 那一步才会
    #    补交「上次异常退出时没删干净」的 pending purge。它自己没有常驻线程，
    #    所以不需要 on_exit（生命周期归 Reconciler 与 TaskService 管）。
    Application.on_boot(
        lambda: container.get("source_trash_service")
    )
    # 6. 缩略图 worker：**不**在启动时回填任何东西（按需生成，见
    #    ``service/thumbnail/service.py``）；这里只是把根目录 / specs 打出来，
    #    并让 ``stop()`` 有东西可等。
    Application.on_boot(lambda: container.get("thumbnail_service").start())
    # 6.5 去重：先把各源的 ``dedupe_rules`` 读进内存（与导入规则同样"加载一次"）
    #     —— 必须**早于**下面那轮补算，否则补算按"无规则"的默认口径跑一遍。
    Application.on_boot(lambda: container.get("dedupe_service").start())
    # 6.6 补一轮去重：``assets_imported`` 只在"这一轮进了新资产"时发，所以
    #     老库 / 删过重复项的库永远等不到它（见 :func:`_boot_dedupe_round`）。
    #     投给 TaskService 异步跑，不占启动时间。
    Application.on_boot(lambda: _boot_dedupe_round(container))
    # 7. 资产回收站的定时清理：首次 tick 有 30s 延迟（让启动期 IO 先完成），
    #    周期 1h，实际"清不清"由 TrashService 的水位判定。
    Application.on_boot(
        lambda: container.get("trash_cleanup_scheduler").start()
    )
    # 8. 会话脏标：上次非正常退出 → 开机跑一次孤儿缩略图清理。
    #    它自己登记 on_boot / on_exit（顺序在 boot 尾部：先读标记再置脏，
    #    且必须在其它服务已就绪之后才去扫缓存）。
    install_dirty_recovery(container)

    # ── on_exit：注册顺序 = 拆除顺序 ──────────────────
    # 先停"周期性投递"与"按需 worker"，再拆业务服务：这样拆除过程中不会
    # 又有新任务被提交进来（尤其是 scheduler 的 tick 线程）。
    #
    # 注意：``infrastructure.task`` 把自己的 ``shutdown()`` 登记得更早
    # （基础设施阶段在服务阶段之前），所以 TaskService 实际上**先于**这里
    # 的钩子拆除。收尾期的提交竞态由各投递方自己兜住：
    # ``TrashCleanupScheduler`` 收到 ``TaskServiceShutdownError`` 即视为终态
    # 并退出 tick 线程（见 ``service/asset/trash/scheduler.py``），
    # ``SourceRuntime`` 同样在首次失败后提前 return。
    Application.on_exit(
        lambda: container.get("trash_cleanup_scheduler").stop(wait=True)
    )
    Application.on_exit(
        lambda: container.get("thumbnail_service").stop(wait=True)
    )
    # 钩子名就是 ``on_exit``（``Application`` 没有 ``on_final``，见模块
    # docstring）；``run_hooks`` 按登记顺序执行（不反转），因此这里直接按
    # "先断上游、后拆下游"的顺序登记。
    Application.on_exit(
        lambda: container.get("source_trigger_service").stop()
    )
    Application.on_exit(
        lambda: container.get("availability_service").shutdown()
    )
    Application.on_exit(
        lambda: container.get("source_state_service").shutdown()
    )
    # import worker 在 state 拆完、runtime 拆之前停：此时不会再有新的扫描
    # 完成信号进来，worker 也还有机会把手上那一轮 pending 处理完。
    Application.on_exit(
        lambda: container.get("import_service").stop_worker()
    )
    Application.on_exit(
        lambda: container.get("source_runtime").shutdown()
    )

    # ``main_loop_service.start()`` 必须**早于** handler 挂上：命令一进来就会
    # 调到服务，服务的写入口要用它回主线程（这里同时记录主循环属主线程）。
    # 命令注册表的装配与 freeze 在 ``cli.bootstrap.registry_cli`` 里做（它先于
    # ``on_loop`` 挂 handler，不存在「handler 已挂上、注册表还空」的窗口）。
    Application.on_loop(lambda app: container.get("main_loop_service").start())
    # 命令面由 ``albuswall.cli`` 的 ``CliService`` 承接：``registry_cli`` 在
    # ``on_loop`` 把它挂成端点 handler，业务命令由 ``cli.commands`` 注册进
    # ``cli.command`` 的注册表，本层只提供它们要调的 service。
    # 最后关闭调度器：先摘 handler（不再受理新请求），再取消在途调用 ——
    # 调用方立刻收到 dispatch_unavailable，而不是干等主线程超时。
    Application.on_exit(lambda: container.get("main_loop_service").close())
