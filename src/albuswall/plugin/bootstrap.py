#
"""插件装配（bootstrap）：``main`` 里**所有**插件相关的东西现在都住这里。

两大块，各占 ``entry.main._boot`` 的一相：

1. **phase 2 装配**：**读禁用列表** + **装插件**。两块都是「实现 + 包装」的一对
   函数，形状完全一样：

======================================  ==========================================
实现（全部参数由调用方给，**不碰容器**）  包装（**只吃容器**，负责把参数凑齐）
======================================  ==========================================
:func:`_read_disables` （只吃 ``path``）  :func:`plugin_disables`
:func:`_setup_plugins` （吃 ``manager``   :func:`setup_plugins`
/ ``disabled`` / ``package``）
======================================  ==========================================

这样分的理由和本包其它 bootstrap 一样：**能只靠参数回答的问题就别去问容器**。
``_read_disables`` 是纯函数（给一个 ``Path``、返回一个名字集合），单测直接喂一个
临时 ini 就够；``plugin_disables`` 才去做「容器 → 门面 → 命名空间 → 配置文件
路径」这一串与容器耦合的事。``_setup_plugins`` 同理：它只知道「拿到的管理器、
这套禁用名单、这个包名」，容器 / ``Application`` 的事都在 ``setup_plugins`` 里。

命名：**急切的用 ``setup_``，登记（把工厂写进容器、不当场构造）才用 ``registry_``**
—— 与 ``log.bootstrap.setup_log(container)`` / ``configue.bootstrap.setup_config
(container)`` / ``ui.bootstrap.setup_ui(container)`` 同一个口径。这里两条都是急切
的：``plugin_disables`` 当场把主配置文件读出来，``setup_plugins`` 当场 import
插件模块并跑完所有插件的 ``setup``（登记选项、挂 ``on_init`` 钩子…），所以两个
包装函数都叫 ``setup_`` / 读值那一对沿用 main 里原有的名字。

2. **phase 4 主循环**：:func:`setup_main_loop` —— 按 ``[plugin] main_loop`` 从
   选项注册表选一个候选写进容器（候选是插件在 ``setup`` 阶段登记上去的，所以
   它必须排在 :func:`setup_plugins` 之后）。

3. **插件侧的 import 也一并收在这里**：``entry.main`` 只 import 本模块，一行
   ``from albuswall.plugin.conf import ...`` 都不留（回到「宿主只在装配点认识
   插件」这一条边）。所以本模块顶上 import :mod:`albuswall.plugin.conf`：

   * :class:`~albuswall.plugin.conf.PluginConf` —— ``[plugin]`` 段的**声明**：
     配置器只填充已声明的行，所以这个 import 必须早于 phase 1 的 ``setup_config``。
     它读在 ``entry.main`` 的模块级 import 链上（``main`` → 本模块 →
     ``plugin.conf``），时机与 ``main`` 里直接 import 它时**完全一致**；
   * :data:`~albuswall.plugin.conf.MAIN_LOOP_KEY` —— 主循环那个选项 key
     （:func:`setup_main_loop` 用它）。

   ``--main-loop`` 那个**容器键**（:data:`~albuswall.plugin.conf.MAIN_LOOP_CHOICE_KEY`
   == ``"main_loop_choice"``）现在由 :mod:`albuswall.entry.bootstrap` 直接按那个
   词写进容器，不再经本模块转手：写它的是入口那一层（命令行说了什么），读它的
   是 :func:`~albuswall.plugin.conf.configured_main_loop`。

``entry.main._boot`` 里因此各剩一行::

    setup_plugins(container)        # phase 2
    setup_main_loop(container)      # phase 4

**装载点的顺序契约没变**：插件在 ``setup`` 阶段登记选项（``builtin_ui`` 登记
``builtin``，core 早就登记了 ``headless``），所以 ``resolve_option("main_loop")``
必须排在 :func:`setup_plugins` 之后；它本身要读配置（``plugin_disables`` 走
``Configue`` 门面），所以又必须排在 ``configue.bootstrap.setup_config`` 之后。

读禁用列表走的路径解析（``configue.loader.resolve_path`` + 容器里的门面）和
``albuswall.plugin.conf.config_namespace`` 是同一个口径 —— 装配路径用门面里的
命名空间；拿不到门面（最小装配 / 单测）就当作「没有禁用项」。
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

from albuswall.configue import Raw, read_ini_events
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    CONFIGUE_KEY,
    DEFAULT_NAMESPACE_NAME,
)
from albuswall.configue.loader import resolve_path
from albuswall.log import getLogger

# ``[plugin]`` 段的**声明**：这一行同时是「让 ``main_loop`` 那一行被声明」的时机
# （配置器只填已声明的行，所以必须早于 phase 1 的 ``setup_config``）。
# ``entry.main`` 不直接 import ``plugin.conf`` —— 插件侧的一切都从本模块进。
from albuswall.plugin.conf import (
    MAIN_LOOP_KEY,
    PluginConf,
)

if TYPE_CHECKING:                       # static view only; never executed
    from albuswall.core import Container
    from albuswall.core.plugins import PluginManager

__all__ = [
    "BUILTIN_PLUGINS_PACKAGE",
    "PLUGIN_DISABLE_SECTION",
    "PluginConf",
    "plugin_disables",
    "setup_main_loop",
    "setup_plugins",
]

_logger = getLogger(__name__)

#: 第一方插件包（``builtin_ui`` 等）：按 ``@plugin`` 声明发现。
BUILTIN_PLUGINS_PACKAGE: Final[str] = "albuswall.plugins"

#: 禁用插件的配置段：``[plugin_disables]``，key 即插件名。
PLUGIN_DISABLE_SECTION: Final[str] = "plugin_disables"


# ---------------------------------------------------------------- 插件装配 --


def setup_plugins(
        container: Container,
        *,
        package: str = BUILTIN_PLUGINS_PACKAGE,
        disabled: Iterable[str] | None = None,
) -> PluginManager:
    """**包装**：只吃容器 —— 解析 ``plugins`` 槽位、读禁用列表，交给实现。

    时机是 ``entry.main._boot`` 的 phase 2（``setup_config`` 之后：
    :func:`plugin_disables` 要读配置；``resolve_option("main_loop")`` 之前：插件
    在这一步登记自己的主循环选项）。两步的含义与 ``main`` 里原来那段注释一致：

    1. ``resolve_slot("plugins")`` 先解析槽位 —— 宿主可以在 ``select_plugins``
       钩子里换掉管理器，所以「谁当管理器」在这之前就定了；
    2. ``load_builtin`` 只 import 模块（注册来自模块顶层 ``@plugin`` 的副作用），
       ``setup_all(disabled=...)`` 才真正跑每个插件的 ``setup``。

    Args:
        container: 装着 ``app`` 的容器（``CoreApplication`` 在构造时写入）。
        package: 第一方插件包名；默认 :data:`BUILTIN_PLUGINS_PACKAGE`。
        disabled: 禁用名单的显式覆盖（测试 / 最小装配用）；``None`` → 读
            ``[plugin_disables]``（见 :func:`plugin_disables`）。

    Returns:
        解析好的插件管理器（已 ``load_builtin`` + ``setup_all``），与
        ``app.plugins`` 是同一个对象。
    """
    app = container.require("app")
    app.resolve_slot("plugins")
    # 容器里的 ``app`` 项是 ``CoreApplication``，它的 ``plugins`` 是**属性**（已解析
    # 的那个管理器）；把 ``Application`` 门面当 ``app`` 塞进容器的宿主那里，它是
    # classmethod。两种都认，于是「谁被放进容器」不成为隐式契约。
    plugins = app.plugins
    manager: PluginManager = plugins() if callable(plugins) else plugins
    return _setup_plugins(
        manager,
        disabled=plugin_disables(container) if disabled is None else disabled,
        package=package,
    )


def _setup_plugins(
        manager: PluginManager,
        *,
        disabled: Iterable[str] = (),
        package: str = BUILTIN_PLUGINS_PACKAGE,
) -> PluginManager:
    """**实现**：清单一律由参数给 —— 不碰容器、不碰 ``Application``。

    就是 ``entry.main._boot`` 里原来那两行的本体：``load_builtin`` 发现第一方插件，
    ``setup_all(disabled=...)`` 按拓扑序跑 ``setup``（名单里的人不 setup，但它们
    仍然被 import —— 禁用是「不 setup」，不是「不发现」）。

    Args:
        manager: 已经解析好的插件管理器。
        disabled: 禁用名单（``[plugin_disables]`` 里那些名字）。
        package: 第一方插件包名。

    Returns:
        同一个 ``manager``（方便链式调用与测试断言）。
    """
    manager.load_builtin(package)
    manager.setup_all(disabled=disabled)
    _logger.debug(
        "plugins setup done: package=%s, disabled=%s",
        package, sorted(disabled) or "-",
    )
    return manager


def setup_main_loop(container: Container) -> Any:
    """phase 4：按 ``[plugin] main_loop`` 从选项注册表选一个主循环，写进容器。

    「按配置选一个」而不是「谁注册谁赢」：core 登记了 ``headless``，界面插件登记
    了 ``builtin`` / ``web``，``[plugin] main_loop`` 决定用哪个（默认 ``builtin``，
    点名的选项没人登记时回落到 ``headless``）。``resolve_option`` 同时把选中的
    那个对象写进容器的 ``main_loop`` 键 —— 服务层照旧
    ``container.require("main_loop")``。

    它排在 :func:`setup_plugins` 之后是**硬顺序**：候选是插件在 ``setup`` 阶段
    登记的（``builtin_ui`` 登记 ``builtin``），早于插件跑 ``setup`` 就只剩
    ``headless`` 一个候选。

    Args:
        container: 装着 ``app`` 的容器（``CoreApplication`` 在构造时写入）。

    Returns:
        选中的主循环对象（同时也是容器 ``main_loop`` 下的值）。
    """
    app = container.require("app")
    return app.resolve_option(MAIN_LOOP_KEY)


# -------------------------------------------------------------- 禁用列表 --


def plugin_disables(container: Container) -> set[str]:
    """**包装**：只吃容器 —— 从 ``[plugin_disables]`` 段读出被禁用的插件名。

    「运行期才知道 key」的合法场景：插件名可能来自第三方分发，声明期写不出
    ``@configclass`` 字段。重构后的配置器只枚举**已声明**的行，所以这里直接读
    主配置文件里那一段（存在即算禁用；值只是开关记法，与旧实现同语义）。

    容器在这里只负责两件事：把 ``Configue`` 门面交出来、把主配置文件名交出来
    （:data:`~albuswall.configue.bootstrap.CONFIG_FILE_NAME`），再由
    ``configue.loader.resolve_path`` 把命名空间换算成磁盘路径 —— 每条路径都与
    ``albuswall.plugin.conf.config_namespace`` 同源。门面不在容器里 / 路径算不
    出来，都按「一个都不禁用」处理（只留一条 debug），不炸启动。
    """
    facade = container.get(CONFIGUE_KEY)
    if facade is None:
        return set()
    try:
        namespace = facade.get_namespace(DEFAULT_NAMESPACE_NAME)
        path = resolve_path(CONFIG_FILE_NAME, namespace)
    except Exception:
        _logger.debug("plugin_disables: config file unavailable", exc_info=True)
        return set()
    if not path.exists():
        return set()
    return _read_disables(path)


def _read_disables(path: Path) -> set[str]:
    """**实现**：读主配置文件里的 ``[plugin_disables]`` 段（key 即插件名）。

    走本项目的 INI 读层，而不是 stdlib 的 ``configparser``：主配置文件允许把
    「无段声明」的 key（``@configclass(file, "")``，例如 ``debug``）写在文件最
    前面，写回层也正是那样写的（见 ``configue._writer.ini`` 的根段规则）。
    ``configparser`` 要求每个 key 都落在某个段里，碰到这种**合法**的根级 key 会
    整份文件解析失败（``MissingSectionHeaderError``），禁用列表就被静默读空了。

    ``@include`` 事件不展开：与旧实现同语义——主文件里写下的行才算数。
    ``[plugin_disables.extra]`` 是**另一个段**（路径 ``("plugin_disables",
    "extra")``），它名下的 key 不算禁用项；所以这里要求路径正好是「段 + 名字」
    两层，和 ``configparser[section]`` 的旧语义一致。

    Args:
        path: 主配置文件路径（不存在 / 读不动 → 空集合 + 一条 warning）。

    Returns:
        被禁用的插件名集合。
    """
    try:
        events = read_ini_events(path, collect_comments=False)
        return {
            event.path[-1]
            for event in events
            if isinstance(event, Raw)
            and len(event.path) == 2
            and event.path[0] == PLUGIN_DISABLE_SECTION
        }
    except Exception:
        _logger.warning("plugin_disables: cannot read %s", path, exc_info=True)
        return set()
