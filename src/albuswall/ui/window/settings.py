#
"""界面层的**配置使用接口**：``[window]`` 状态声明 + 读写 + 最终更新入口。

这一层是「视图 / presenter」与「配置器（``albuswall.configue``）」之间的唯一
接触面。它只做三件事，**不 import 任何 Qt 类型**（视图层自己要碰 Qt，
但配置语义不依赖控件）：

1. **声明**：:class:`WindowState` 用 ``@configclass(CONFIG_FILE_NAME, ("window",))`` 把
   「每次启动要恢复的界面状态」声明进配置器，因此它会自动出现在
   ``albusctl setting schema`` 里，也有声明默认值兜底；
2. **读**：:func:`window_state` 返回一份冻结快照（:class:`StateSnapshot`），
   单个字段读失败只影响该字段（退回默认值），不会因为一个坏值让整窗起不来；
3. **写**：:func:`update_settings` 是 UI 侧**唯一**的配置更新入口（先全量
   校验、后统一落盘，语义与 ``setting.set`` 完全一致），
   :func:`store_window_state` 是它在「界面状态」上的便捷包装。

为什么界面状态也放在这里
========================

「窗口几何 / 上次的相册 / 网格列数」严格说不是**用户设置**，而是**每会话
状态**（用户不会去读它，只会被程序改写）。但两者的基础设施完全一样：一个
声明、一个归属文件、一次原子写回。先把它们放进同一个 ``[window]`` 段，
设置页将来要把「记住窗口位置」做成开关时，只需要在这里加一个 ``bool``
字段即可 —— 不必再造一套状态文件。

于是它天然继承配置器的三条特性：

* 写在 ``config.ini`` 的 ``[window]`` 段（与其它配置同一份文件、同一套
  ``autosave`` 策略，本项目是 ``atexit``）；
* 用户没写过的键 = 声明默认值（``ignore_missing`` 时连文件都没有也能跑）；
* 写入走 ``resolver.set(persist=True)``，类型由声明保证（``int`` / ``bool``），
  「``tile_columns = "abc"``」这种脏值在写入口就被拒绝。

快捷键信息（:func:`shortcut_config_info`）
==========================================

快捷键**不在** ``config.ini`` 里：它是一份独立的 ``shortcuts.ini``（随包默认
表 + 用户覆盖表，见 :mod:`albuswall.ui.keymap.config`）。但「设置系统」需要
把它和配置项放在同一处展示，所以本模块再提供一个只读视图，把「默认表 /
用户覆盖 / 生效键位 / 冲突」摊平成命令层与设置页都能直接吃的字典。

它**不修改**任何东西，也不 ``persist``：写快捷键是
:meth:`albuswall.ui.keymap.ShortcutRegistry.persist` 的事。

用法
====

presenter 侧（``albuswall.ui.presenter``）::

    from albuswall.ui.window.settings import StateSnapshot, window_state

    snapshot = window_state()                 # 读：任何字段坏了都用默认值
    rect = snapshot.rect()                    # ("x, y, w, h") → (x, y, w, h)

    # 写：一条或多条一起提交；返回值与 ``setting.set`` 同形
    report = update_settings({"ui.theme": "dark"}, strict=True)

命令层（``cli/commands/ui.py``）::

    info = shortcut_config_info(registry=container.get("shortcuts"))
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from albuswall.configue import configclass, field
from albuswall.configue.bootstrap import (
    CONFIG_FILE_NAME,
    CONFIGUE_KEY,
    DEFAULT_NAMESPACE_NAME,
    is_ui_mirror,
)
from albuswall.configue.exceptions import ConfigueError as ConfigError
from albuswall.configue.registry import (
    delete_value,
    is_dirty,
    iter_all,
    set_value,
)
from albuswall.configue.resolver import convert
from albuswall.configue.types import MISSING, NodeKey

__all__ = [
    "DEFAULT_TILE_COLUMNS",
    "OVERLAY_PAGES",
    "SHORTCUT_SECTION",
    "StateSnapshot",
    "WindowState",
    "format_geometry",
    "geometry_text",
    "parse_geometry",
    "shortcut_config_info",
    "store_window_state",
    "update_settings",
    "window_state",
]

logger = logging.getLogger(__package__)

#: 界面状态所在的段名。单独一段，不和 ``[ui]``（界面偏好）混。
SECTION = "window"

#: 状态所在的配置文件名（与其它内建段一样是主文件）。
FILE = "main"

#: ``tile_columns = 0`` 的含义：由视图按宽度自己换算列数（默认行为）。
DEFAULT_TILE_COLUMNS = 0

#: 可以恢复的浮层页（``overlay`` 字段的合法取值；空串 = 不开浮层）。
OVERLAY_PAGES: tuple[str, ...] = ("album", "source")

#: 快捷键表所在的段名（``shortcuts.ini`` 的 ``[shortcuts]``）。
SHORTCUT_SECTION = "shortcuts"


# ======================================================================
# 声明
# ======================================================================

# noinspection bad-assignment
@configclass(CONFIG_FILE_NAME, (SECTION,))
class WindowState:
    """``[window]`` 段：跨会话保留的界面状态。

    字段全部带默认值，因此「配置文件里没有这一段」也是合法状态（首次启动 /
    ``ignore_missing=True``）：:func:`window_state` 会读出一份全默认的快照。

    类型选择的两个约定：

    * ``geometry`` 用 ``"x,y,w,h"`` 字符串而不是四个 ``int``：Qt 的
      ``QRect`` 一行就 ``str`` 化得回来，而四个字段会让设置树里多出四条
      相互依赖的叶子；
    * ``tile_columns`` 用 ``0`` 表示「不指定」，避免把 0 列当成一个合法值。
    """

    geometry: str = field(
        default="",
    )
    maximized: bool = field(
        default=False,
    )
    fullscreen: bool = field(
        default=False,
    )
    album_uuid: str = field(
        default="",
    )
    overlay: str = field(
        default="",
    )
    tile_columns: int = field(
        default=DEFAULT_TILE_COLUMNS,
    )


#: ``WindowState`` 的声明默认值（字段名 → 默认值），读取失败的兜底。
#:
#: 与 :class:`WindowState` 的字段声明**必须逐条一致**（类型变了这里也改）：
#: ``@configclass`` 的默认值住在 Resolver 里，配置不可用时读不到，本模块需要
#: 一份不依赖配置器的兜底。写成写死的字典也更方便与 ``conf.ini`` 的注释对照。
_DEFAULTS: dict[str, Any] = {
    "geometry": "",
    "maximized": False,
    "fullscreen": False,
    "album_uuid": "",
    "overlay": "",
    "tile_columns": DEFAULT_TILE_COLUMNS,
}


# ======================================================================
# 配置单例
# ======================================================================

def _configue() -> Any | None:
    """取配置器门面（容器里的 ``configue`` 键）；未装配时返回 ``None``。

    重构后的 ``configue`` 没有进程级单例：门面由
    ``configue.bootstrap.setup_config(container)`` 造出来、挂在容器的
    ``configue`` 键上，所以这里走应用容器取它。
    """
    try:
        from albuswall.core import Application

        container = Application.instance().container
    except Exception:  # noqa: BLE001 - 没有应用实例 = 没有配置器
        return None
    return container.get(CONFIGUE_KEY)


def _require_configue() -> Any:
    """写配置必须要有单例：没有就是「这个进程根本没装配配置」。"""
    config = _configue()
    if config is None:
        raise ConfigError(
            "configuration is not set up in this process: "
            "nothing called setup_config(container) yet"
        )
    return config


# ======================================================================
# 读
# ======================================================================

@dataclass(frozen=True)
class StateSnapshot:
    """一次读出的界面状态（全部字段都有值，坏值退回声明默认值）。"""

    geometry: str = ""
    maximized: bool = False
    fullscreen: bool = False
    album_uuid: str = ""
    overlay: str = ""
    tile_columns: int = DEFAULT_TILE_COLUMNS

    # -- 派生视图 ---------------------------------------------------
    def rect(self) -> tuple[int, int, int, int] | None:
        """``geometry`` 解析成 ``(x, y, w, h)``；没存 / 坏值 → ``None``。"""
        return parse_geometry(self.geometry)

    @property
    def has_geometry(self) -> bool:
        """是否存过一个可用的窗口几何。"""
        return self.rect() is not None

    def to_dict(self) -> dict[str, Any]:
        """JSON 友好的形态（``ui.state --format=json`` 直接返回它）。"""
        rect = self.rect()
        return {
            "geometry": self.geometry,
            "rect": list(rect) if rect is not None else None,
            "maximized": self.maximized,
            "fullscreen": self.fullscreen,
            "album_uuid": self.album_uuid,
            "overlay": self.overlay,
            "tile_columns": self.tile_columns,
        }

    @property
    def empty(self) -> bool:
        """是否与声明默认值完全一致（= 还没存过任何状态）。"""
        return self.to_dict() == StateSnapshot().to_dict()


def _read_field(name: str) -> Any:
    """读一个声明字段；读失败（缺值 / 类型转不过去）返回默认值。"""
    default = _DEFAULTS[name]
    try:
        value = getattr(WindowState(), name)
    except (ConfigError, AttributeError, KeyError, TypeError, ValueError) as exc:
        logger.debug(
            "window settings: cannot read [%s]%s (%s: %s); using default %r",
            SECTION, name, type(exc).__name__, exc, default,
        )
        return default
    if value is None:
        return default
    if isinstance(default, bool) and not isinstance(value, bool):
        return bool(value)
    if isinstance(default, int) and not isinstance(default, bool):
        try:
            return int(value)
        except (TypeError, ValueError):
            return default
    return value if isinstance(value, type(default)) else str(value or "")


def window_state() -> StateSnapshot:
    """读出当前的界面状态快照。

    没有配置单例 / 文件里没有 ``[window]`` / 某个值非法 —— 一律退回声明
    默认值，调用方不必自己判断（界面启动路径不允许因为状态文件坏了而失败）。
    """
    values = {name: _read_field(name) for name in _DEFAULTS}
    overlay = str(values["overlay"] or "").strip().lower()
    values["overlay"] = overlay if overlay in OVERLAY_PAGES else ""
    return StateSnapshot(**values)


# ======================================================================
# 几何文本
# ======================================================================

def parse_geometry(value: Any) -> tuple[int, int, int, int] | None:
    """``"x,y,w,h"`` / ``[x, y, w, h]`` / ``QRect`` → ``(x, y, w, h)``。

    宽高必须为正，否则视为「没存过几何」（返回 ``None``）—— 一个 0×0 的
    窗口比不恢复更糟。

    Args:
        value: 配置值（``str``）、四元序列，或任何带 ``x()`` / ``y()`` /
            ``width()`` / ``height()`` 的对象（``QRect`` / ``QRectF``；本模块
            不 import Qt，按鸭子类型读）。
    """
    if value is None:
        return None
    if isinstance(value, (str, bytes)):
        text = (value.decode() if isinstance(value, bytes) else value).strip()
        if not text:
            return None
        parts = [part for part in text.replace(";", ",").split(",") if part.strip()]
        if len(parts) != 4:
            return None
        try:
            numbers = [int(float(part)) for part in parts]
        except (TypeError, ValueError):
            return None
    else:
        getters = ("x", "y", "width", "height")
        if all(callable(getattr(value, name, None)) for name in getters):
            numbers = [int(getattr(value, name)()) for name in getters]
        elif isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
            if len(value) != 4:
                return None
            try:
                numbers = [int(item) for item in value]
            except (TypeError, ValueError):
                return None
        else:
            return None

    x, y, width, height = numbers
    if width <= 0 or height <= 0:
        return None
    return x, y, width, height


def format_geometry(rect: Any) -> str:
    """把 ``(x, y, w, h)`` / ``QRect`` 写成配置文件里的文本形态。

    非法 / 空值 → 空串（= 不恢复几何）。
    """
    parsed = parse_geometry(rect)
    if parsed is None:
        return ""
    return ",".join(str(item) for item in parsed)


def geometry_text(rect: Any) -> str:
    """:func:`format_geometry` 的别名（presenter 侧读起来更顺）。"""
    return format_geometry(rect)


# ======================================================================
# 写
# ======================================================================

def update_settings(
        values: Mapping[Any, Any],
        *,
        defaults: Iterable[Any] = (),
        resets: Iterable[Any] = (),
        dry_run: bool = False,
        strict: bool = False,
        collect_errors: bool = False,
        flush: bool = True,
        config: Any = None,
) -> dict[str, Any]:
    """**最终配置更新接口**：校验 → 写内存 → 统一落盘，返回报告。

    旧实现调用 ``albuswall.configue.schema.save_values``（两遍算法：先全量
    校验，后统一写）。重构后的配置器没有 schema 层，这里用它的**行级**动词
    重写了同一套语义，因此 UI 侧的写配置行为不变：

    * 拼错的键会报错（``ValueError``），不会静默写进一个没人声明的行；
    * 一次提交的多条值要么全生效、要么全不生效（先全量 ``convert`` 校验，
      全部通过才开始写）；
    * 落盘目标由配置器按「行归属的文件」推导，UI 不拼路径。

    三种写法，同一套校验 / 落盘 / 报告：

    * ``values={键: 值}`` —— 把这一行**写成一个值**（普通设置）；
    * ``defaults=[键, …]`` —— **设置为默认**：文件里那一行删掉，行回落成声明的
      默认值（"没有配置就是取默认"，见
      :meth:`albuswall.service.config_settings.ConfigSettingsService.reset`）；
    * ``resets=[键, …]`` —— **重设**：把声明默认值的原文当成当前值写一遍，行仍是
      一行普通配置（见
      :meth:`albuswall.service.config_settings.ConfigSettingsService.reset_value`）。

    ``defaults`` / ``resets`` 里的键也要求"已声明且有默认值"，否则列进
    ``validation_errors`` —— 和写值一样是**全有或全无**：一条不对，整批都不写。

    Args:
        values: ``{键: 值}``。键支持 ``"window.geometry"`` /
            ``("window", "geometry")`` / ``"[window]geometry"`` 三种写法，以及
            无段的裸键 ``"debug"``（文件顶层那一行）；值可以是已类型化的值或
            字符串。
        defaults: 要"设置为默认"的键（删除文件里那一行）。
        resets: 要"重设成声明默认值"的键（把默认值写成当前值）。
        dry_run: 只校验 + 预览，不写内存也不写盘。
        strict: 写盘失败立即抛 ``ConfigError``；默认保留脏行等下次落盘。
        collect_errors: 一次性收集**全部**字段校验错误（不抛第一个），
            有错误时整体不写。
        flush: ``False`` 时只写内存、不落盘；主进程退出时
            ``app.on_exit(facade.flush)`` 会补上。
        config: 显式门面（默认取容器里的那个；测试可注入）。

    Returns:
        ``written`` / ``by_file`` / ``flushed`` / ``applied`` / ``changes`` /
        ``dry_run`` / ``validation_errors`` / ``deferred``，另加 ``pending``
        （本次提交的节点里没落盘的，``[section]key``；无段的行就是 ``key``）、
        ``ok``、``error``。

    Raises:
        ConfigError: 进程没有配置门面 / ``strict=True`` 且写盘失败。
        ValueError: 键未声明 / 值转不过去（或类型与声明不符）。
    """
    facade = config if config is not None else _require_configue()

    namespace = facade.get_namespace(DEFAULT_NAMESPACE_NAME)
    requested: list[tuple[NodeKey, Any]] = []
    errors: list[dict[str, Any]] = []
    for raw_key, value in values.items():
        path = _split_setting_key(raw_key)
        if path is None:
            errors.append({
                "node": str(raw_key),
                "error": f"unknown key spelling: {raw_key!r}",
            })
            continue
        requested.append((path, value))

    marked: list[tuple[NodeKey, str]] = []
    for mode, keys in (("default", defaults), ("reset", resets)):
        for raw_key in keys:
            path = _split_setting_key(raw_key)
            if path is None:
                errors.append({
                    "node": str(raw_key),
                    "error": f"unknown key spelling: {raw_key!r}",
                })
                continue
            marked.append((path, mode))

    # 第一遍：全量校验（含类型转换），一条不对就整体不写。
    # 每一项是 (路径, 内容, 所属文件, 写法)：写法是 "value" / "default" / "reset"。
    prepared: list[tuple[NodeKey, Any, Any, str]] = []
    for path, value in requested:
        try:
            item = _find_item(namespace, path)
            if item is None:
                raise ValueError(
                    f"setting {'.'.join(path)!r} is not declared")
            converted = convert(namespace, value, item.annotation)
        except Exception as exc:  # noqa: BLE001 - 一次收集全部错误
            errors.append({
                "node": _node_text(path),
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        prepared.append((path, converted, item.file, "value"))

    for path, mode in marked:
        try:
            item = _find_item(namespace, path)
            if item is None:
                raise ValueError(
                    f"setting {'.'.join(path)!r} is not declared")
            if item.default is MISSING:
                raise ValueError(
                    f"setting {'.'.join(path)!r} declares no default")
        except Exception as exc:  # noqa: BLE001 - 一次收集全部错误
            errors.append({
                "node": _node_text(path),
                "error": f"{type(exc).__name__}: {exc}",
            })
            continue
        # 默认值按原文写入（不经过 convert）：它本来就是声明的那个值，转换一遍
        # 只会把模板 / 容器这些形态改掉。
        prepared.append((path, item.default, item.file, mode))

    if errors:
        report = _empty_report(dry_run)
        report["validation_errors"] = errors
        report["ok"] = False
        report["error"] = "validation failed"
        return report

    changes = [
        {
            "node": _node_text(path),
            "file": file,
            "mode": mode,
            "value": content,
        }
        for path, content, file, mode in prepared
    ]
    if dry_run:
        report = _empty_report(True)
        report["changes"] = changes
        report["ok"] = True
        return report

    # 第二遍：写内存（标脏），然后按文件统一落盘。
    by_file: dict[str, list[str]] = {}
    touched: list[NodeKey] = []
    for path, content, file, mode in prepared:
        if mode == "default":               # 设置为默认：文件里那一行删掉
            delete_value(namespace, file, path)
        else:                               # 写值 / 重设：都存一个值
            set_value(namespace, file, path, content)
        by_file.setdefault(str(file), []).append(_node_text(path))
        touched.append(path)

    report = _empty_report(False)
    report["changes"] = changes
    report["written"] = [_node_text(path) for path in touched]
    report["by_file"] = by_file
    if not flush:
        report["deferred"] = True
        report["pending"] = report["written"]
        report["ok"] = False
        return report

    failure: dict[str, BaseException] = {}

    def _on_error(label: str, file: str, exc: BaseException) -> None:
        failure.setdefault("exc", exc)
        logger.error("window settings: cannot write back %s/%s: %s",
                     label, file, exc)

    written = facade.flush([namespace], on_error=_on_error)
    report["flushed"] = sorted(written)
    report["applied"] = list(report["written"]) if not failure else []
    report["pending"] = _pending_nodes(namespace, touched)
    report["ok"] = not report["pending"]
    report["error"] = (
        str(failure["exc"]) if report["pending"] and failure else None
    )
    if failure and strict:
        raise ConfigError(str(failure["exc"])) from failure["exc"]
    return report


def _empty_report(dry_run: bool) -> dict[str, Any]:
    """``update_settings`` 报告的骨架（各分支只填自己关心的字段）。"""
    return {
        "written": [], "by_file": {}, "flushed": [], "applied": [],
        "changes": [], "dry_run": dry_run, "validation_errors": [],
        "deferred": False, "pending": [], "ok": True, "error": None,
    }


def _split_setting_key(raw: Any) -> NodeKey | None:
    """键 → 路径；不认识的拼写返回 ``None``。

    与 ``service.config_settings`` 的点号名同规则：``"window.geometry"``、
    ``("window", "geometry")``、``"[window]geometry"`` 三种写法都接受，另外
    接受**无段**的裸键 —— ``"debug"`` 是文件顶层的一行（路径只有一段），它既
    不是「段名叫 debug 的空键」也不是 ``[]debug``。

    空段名在这里被丢掉：段没有名字，所以 ``"[]debug"`` / ``("", "debug")``
    与裸键 ``"debug"`` 是同一条（同一个理由见
    :func:`albuswall.configue.types.fold_root`）。空拼法仍然不是一条设置
    （一个值要有键），它算「不认识的拼写」。
    """
    if isinstance(raw, (tuple, list)):
        parts = tuple(str(part) for part in raw)
    else:
        text = str(raw).strip()
        if text.startswith("[") and "]" in text:
            section, _, key = text[1:].partition("]")
            parts = (section, key)
        elif "." in text:
            parts = tuple(text.split(".", 1))
        else:
            parts = (text,) if text else ()
    path = tuple(part for part in parts if part)
    if not path:
        return None
    return path


def _node_text(path: NodeKey) -> str:
    """一行配置在报告 / 日志里的拼法：``[section]key``，无段时就是 ``key``。

    ``[]`` 不是一个段头（空段名就是文件顶层），所以无段的行不能拼成
    ``[]debug`` —— 那样看起来像「写了一个空段」，正是这里要避免的误会。
    """
    if len(path) <= 1:
        return path[0] if path else ""
    return f"[{'.'.join(path[:-1])}]{path[-1]}"


def _find_item(namespace: Any, path: NodeKey) -> Any | None:
    """在命名空间里按路径找已声明的行（格式的拼写规则已由配置器折过）。

    镜像行跳过：``[ui] theme`` 在主配置里还有一条只为插值存在的同名行
    （:func:`albuswall.configue.bootstrap.is_ui_mirror`），而"按点号名找行"不带
    文件名 —— 不跳过就会命中先声明的那条镜像，把用户改的偏好写进主配置。
    """
    wanted = tuple(path)
    for item, _value, _loaded in iter_all(namespace):
        if tuple(item.path) != wanted:
            continue
        if is_ui_mirror(item.file, item.path, namespace):
            continue
        return item
    return None


def _pending_nodes(namespace: Any, nodes: Any) -> list[str]:
    """``nodes`` 里仍未落盘的行（``[section]key`` 文本，已排序）。

    行级脏标记由配置器持有（``registry.is_dirty``）：落盘成功的行会被清掉，
    所以这里查的就是「这次没写成功的那些」。
    """
    touched = {tuple(path) for path in (nodes or ())}
    pending: list[str] = []
    for path in sorted(touched):
        item = _find_item(namespace, path)
        if item is None:
            continue
        if is_dirty(namespace, item.file, item.path):
            pending.append(_node_text(path))
    return pending


def store_window_state(**changes: Any) -> dict[str, Any]:
    """把若干界面状态字段写回 ``[window]``（``None`` 的字段表示「不改」）。

    用法::

        store_window_state(geometry="10,20,900,700", maximized=True,
                           album_uuid="...", overlay="album", tile_columns=4)

    只提交**传了值**的字段：presenter 各自负责自己那几条，不会互相覆盖。

    Raises:
        ValueError: 传了未声明的字段名。
        ConfigError: 进程没有配置单例。
    """
    values: dict[str, Any] = {}
    for name, value in changes.items():
        if name not in _DEFAULTS:
            raise ValueError(
                f"unknown window state field {name!r}; expected one of "
                f"{', '.join(sorted(_DEFAULTS))}"
            )
        if value is None:
            continue
        values[f"{SECTION}.{name}"] = _normalize_field(name, value)
    if not values:
        return {
            "written": [], "by_file": {}, "flushed": [], "applied": [],
            "changes": [], "dry_run": False,
            "pending": [], "ok": True, "error": None,
        }
    return update_settings(values)


def _normalize_field(name: str, value: Any) -> Any:
    """把界面状态的一个字段收口成配置值（几何接受 ``QRect`` / 四元序列）。"""
    if name == "geometry":
        return format_geometry(value)
    if name in ("maximized", "fullscreen"):
        return bool(value)
    if name == "tile_columns":
        try:
            return max(0, int(value))
        except (TypeError, ValueError):
            return DEFAULT_TILE_COLUMNS
    if name == "overlay":
        text = str(value or "").strip().lower()
        return text if text in OVERLAY_PAGES else ""
    return str(value or "")


# ======================================================================
# 快捷键配置信息（只读）
# ======================================================================

def _binding_keys(binding: Any) -> list[str]:
    """``ShortcutBinding`` → 键位文本列表（也接受任意可迭代对象）。"""
    if binding is None:
        return []
    keys = getattr(binding, "keys", binding)
    if keys is None:
        return []
    try:
        return [str(key) for key in keys]
    except TypeError:
        return []


def _binding_args(binding: Any) -> list[Any]:
    args = getattr(binding, "args", ()) if binding is not None else ()
    try:
        return list(args or ())
    except TypeError:
        return []


def _binding_kwargs(binding: Any) -> dict[str, Any]:
    kwargs = getattr(binding, "kwargs", {}) if binding is not None else {}
    try:
        return dict(kwargs or {})
    except (TypeError, ValueError):
        return {}


def _registry_slot_map(registry: Any) -> dict[str, Any]:
    """``registry.slots()`` → ``{id: slot}``；取不到就空表。"""
    getter = getattr(registry, "slots", None)
    if not callable(getter):
        return {}
    try:
        return {str(getattr(slot, "id", "")): slot for slot in getter()}
    except Exception:  # noqa: BLE001 - 内省失败不该让命令失败
        logger.exception("window settings: cannot read shortcut slots")
        return {}


def _registry_keys(registry: Any, command: str) -> list[str] | None:
    """注册表里某命令的生效键位；没有注册表 / 读不出来 → ``None``。"""
    getter = getattr(registry, "keys_for", None)
    if not callable(getter):
        return None
    try:
        return [str(key) for key in getter(command)]
    except Exception:  # noqa: BLE001
        return None


def _invert(table: Mapping[str, Any]) -> dict[str, list[str]]:
    """``{command: binding}`` → ``{keys: [commands]}``（一键多命令的诊断用）。"""
    inverted: dict[str, list[str]] = {}
    for command, binding in table.items():
        for keys in _binding_keys(binding):
            bucket = inverted.setdefault(keys, [])
            if command not in bucket:
                bucket.append(command)
    return inverted


def _path_is_file(path: Any) -> bool:
    """``path`` 是否存在且是文件（接受 ``Path`` / ``str`` / ``None``）。"""
    if path is None:
        return False
    checker = getattr(path, "is_file", None)
    if not callable(checker):
        try:
            from pathlib import Path

            checker = Path(str(path)).is_file
        except (OSError, TypeError, ValueError):
            return False
    try:
        return bool(checker())
    except OSError:
        return False


def shortcut_config_info(
        registry: Any = None,
        *,
        config: Any = None,
) -> dict[str, Any]:
    """快捷键配置的只读快照（默认表 / 用户覆盖 / 生效键位 / 冲突）。

    数据来源两处，互相补位：

    * **配置文件**（``albuswall.ui.keymap.config.ShortcutConfig``）：随包
      默认表 + 用户覆盖表，任何人都能读 —— 不需要 GUI、不需要注册表；
    * **运行期注册表**（``container.get("shortcuts")``，可选）：提供 ``help``
      与「最终生效」的键位（配置表里没有的命令用槽的兜底键位）。

    Args:
        registry: ``ShortcutRegistry`` 或任意鸭子类型对象（可有可无）。
        config: 显式 ``ShortcutConfig``（测试注入用；默认按标准路径新建）。

    Returns:
        JSON 友好的字典::

            {
              "section": "shortcuts",
              "files": {"defaults": "...", "user": "...",
                        "defaults_exists": true, "user_exists": false},
              "commands": [{"command": "app.quit", "help": "Quit albusWall",
                            "default_keys": ["Ctrl+Q"], "effective_keys": [...],
                            "args": [], "kwargs": {}, "overridden": false,
                            "bound": true, "source": "default"}, ...],
              "conflicts": [{"keys": "Ctrl+W", "commands": [...]}, ...],
              "unbound": ["window.album", ...],
              "errors": [...]
            }

        任何一步读失败都只是把 ``errors`` 里加一条，不抛异常 —— 这个视图是
        「诊断 / 设置页」用的，坏文件不该让调用方连别的字段都拿不到。
    """
    errors: list[str] = []
    defaults_path: Any = None
    user_path: Any = None
    defaults: dict[str, Any] = {}
    user: dict[str, Any] = {}

    try:
        from albuswall.ui.keymap.config import ShortcutConfig

        shortcut_config = config if config is not None else ShortcutConfig()
        defaults_path = getattr(shortcut_config, "defaults_path", None)
        user_path = getattr(shortcut_config, "user_path", None)
        section = str(
            getattr(shortcut_config, "section", SHORTCUT_SECTION)
            or SHORTCUT_SECTION
        )
        try:
            defaults = dict(shortcut_config.load_defaults(strict=False) or {})
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"default table: {type(exc).__name__}: {exc}"
            )
        # ``strict=False`` 把「文件不存在」降级成 WARNING，这里再补一条显式的
        # 诊断：随包默认表缺失是打包事故，值得出现在设置页的诊断区里。
        if defaults_path is not None and not _path_is_file(defaults_path):
            errors.append(f"default table not found: {defaults_path}")
        try:
            user = dict(shortcut_config.load_user(strict=False) or {})
        except Exception as exc:  # noqa: BLE001
            errors.append(f"user table: {type(exc).__name__}: {exc}")
    except Exception as exc:  # noqa: BLE001 - 资源 / Qt 缺失
        section = SHORTCUT_SECTION
        errors.append(f"shortcut config: {type(exc).__name__}: {exc}")

    merged: dict[str, Any] = dict(defaults)
    merged.update(user)

    slots = _registry_slot_map(registry)
    runtime_commands: tuple[str, ...] = ()
    getter = getattr(registry, "commands", None)
    if callable(getter):
        try:
            runtime_commands = tuple(str(name) for name in getter())
        except Exception:  # noqa: BLE001
            runtime_commands = ()

    commands: list[dict[str, Any]] = []
    for command in sorted(set(merged) | set(slots) | set(runtime_commands)):
        binding = merged.get(command)
        slot = slots.get(command)
        configured = _binding_keys(binding)
        slot_defaults = [
            str(key) for key in (getattr(slot, "default_keys", ()) or ())
        ]
        default_keys = (
            _binding_keys(defaults.get(command)) if command in defaults
            else slot_defaults
        )
        effective = _registry_keys(registry, command)
        if effective is None:
            effective = configured or slot_defaults
        if command in user:
            source = "user"
        elif command in defaults:
            source = "default"
        elif slot is not None:
            source = "slot"
        else:
            source = "none"
        commands.append({
            "command": command,
            "help": str(getattr(slot, "help", "") or ""),
            "default_keys": default_keys,
            "configured_keys": configured,
            "effective_keys": effective,
            "args": _binding_args(binding),
            "kwargs": _binding_kwargs(binding),
            "overridden": command in user,
            "bound": bool(effective),
            "source": source,
        })

    conflicts: list[dict[str, Any]] = []
    conflict_getter = getattr(registry, "conflicts", None)
    shadow: Mapping[str, list[str]] | None = None
    if callable(conflict_getter):
        try:
            raw = conflict_getter() or {}
            shadow = {
                str(keys): [str(name) for name in names]
                for keys, names in raw.items()
                if len(names) > 1
            }
        except Exception:  # noqa: BLE001
            shadow = None
    if shadow is None:
        shadow = {
            keys: names for keys, names in _invert(merged).items()
            if len(names) > 1
        }
    for keys in sorted(shadow):
        conflicts.append({"keys": keys, "commands": shadow[keys]})

    unbound = [entry["command"] for entry in commands if not entry["bound"]]

    return {
        "section": section,
        "files": {
            "defaults": None if defaults_path is None else str(defaults_path),
            "user": None if user_path is None else str(user_path),
            "defaults_exists": _path_is_file(defaults_path),
            "user_exists": _path_is_file(user_path),
        },
        "commands": commands,
        "conflicts": conflicts,
        "unbound": unbound,
        "errors": errors,
    }
