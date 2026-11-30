#
"""设置服务：把 ``Configue`` 门面收窄成一套「软件设置」的语义。

``Configue`` 是完整的**配置器**：命名空间、文件表、条目表、加载/写回都在手上，
连 ``register_item`` / ``unregister_file`` 这类装配期动词也是公开的。命令层要回答
的却只有四个问题——有哪些设置、现在是什么值、改成什么、什么时候落盘——所以本
服务在门面上**收窄**出一层，``handlers/config`` 因此不必 import configue 的任何
内部表，也不会顺手把「注册一项」这种装配能力暴露成用户命令。

三条设计约束：

1. **设置项的名字是「点号路径」**：``<section>.<key>``（INI 的 ``[ui] theme``
   写作 ``ui.theme``），``[DEFAULT]`` 风格的裸键直接是 ``key``。解析先按路径切分
   匹配，再退回「整名当作单段键」，所以两种拼写都能命中同一行，而前者优先。
2. **写只改内存**：:meth:`ConfigSettingsService.set` /
   :meth:`ConfigSettingsService.reset` 走 ``registry.set_value``，把行标脏，
   **不碰磁盘**。落盘只有两个时机——显式的 :meth:`ConfigSettingsService.flush`，
   或主进程退出时的 ``app.on_exit(facade.flush)``（``main._boot`` 里已挂）。
   :meth:`ConfigSettingsService.status` 因此是「还有没有没落盘的改动」的唯一出口，
   也是 CLI 里"落盘情况查询"命令的实现。
3. **读一律解析后**（插值 + 类型转换，与 ``get_value`` 同源），**写先按声明的注解
   转换一遍**：转换失败当场报 :class:`InvalidSettingValue`，而不是把一段读不回的
   文本塞进文件、等下次启动才炸。

**不加锁**（有意）：handler 跑在 IPC 工作线程（线程名 ``ipc-conn``），但这里没有
"主线程属主状态"要回去——一次 ``set`` 只写一两个 dict 行（GIL 下原子），而
``flush`` 与 ``set`` 撞车最多让某一行留在待落盘，下一次 flush / 进程退出时补上，
不会写坏文件（``_writer`` 自身是"读盘 → 合并 → 原子替换"）。真要给落盘加互斥，
那是写入器的事，不是命令层每条命令各自加一把锁。

本模块只依赖容器里的 ``configue`` 门面（``CONFIGUE_KEY``），不 import
``service.command`` 的任何东西：服务层的异常自带 ``code`` / ``exit_code``，
由 ``service/command/dispatch_errors.py`` 在调度层翻译成 ``DispatchError``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from albuswall.configue import (
    MISSING,
    ConfigItem,
    Configue,
    ConfigueError,
    Namespace,
    convert,
    is_dirty,
    is_file_loaded,
    iter_all,
    iter_dirty,
    resolve_path,
    set_value,
)
from albuswall.core import AppError, ExitCode
from albuswall.log import getLogger

__all__ = [
    "ALL_NAMESPACES",
    "DEFAULT_NAMESPACE",
    "ConfigSettingError",
    "ConfigSettingsService",
    "InvalidSettingValue",
    "Setting",
    "SettingWriteFailed",
    "UnknownNamespace",
    "UnknownSetting",
]

logger = getLogger(__name__)

#: 用户设置所在命名空间：``setup_config`` 装的三者之一（主配置文件）。
DEFAULT_NAMESPACE: str = "default"

#: 「所有命名空间」的伪命名空间名：只有查询/落盘类命令接受。
ALL_NAMESPACES: str = "all"

#: 点号路径的分隔符。
SEPARATOR: str = "."


# ==================== 服务层异常 ====================
#
# 都是 ``AppError``：``code`` 是 IPC 上的协议码，``exit_code`` 是进程退出码。
# 调度层（``service/command/dispatch_errors.py``）按这两个类属性翻译，命令 handler
# 因此不需要 try/except。

class ConfigSettingError(AppError):
    """设置服务异常基类：默认是「用法错误」——调用方把项名/值写错了。"""

    code = "config_setting_error"
    exit_code = ExitCode.USAGE_ERROR


class UnknownNamespace(ConfigSettingError):
    """命名空间未注册（``default`` / ``cache`` / ``state`` 之外的名字）。"""

    code = "config_namespace_unknown"

    def __init__(self, namespace: str, known: tuple[str, ...] = ()) -> None:
        hint = f"; known: {', '.join(known)}" if known else ""
        super().__init__(f"unknown config namespace: {namespace!r}{hint}")
        self.namespace = namespace
        self.known = known


class UnknownSetting(ConfigSettingError):
    """设置项不存在：名字既不是已注册路径，也不是任何值的别名。"""

    code = "config_setting_unknown"

    def __init__(self, name: str, namespace: str) -> None:
        super().__init__(
            f"unknown setting: {name!r} (namespace {namespace!r}); "
            f"run `config.list` to see the names"
        )
        self.name = name
        self.namespace = namespace


class InvalidSettingValue(ConfigSettingError):
    """值转换失败 / 该设置没有可恢复的默认值。"""

    code = "config_setting_invalid"

    def __init__(self, name: str, reason: object) -> None:
        super().__init__(f"invalid value for setting {name!r}: {reason}")
        self.name = name
        self.reason = reason


class SettingWriteFailed(ConfigSettingError):
    """写回文件失败。不是调用方的用法问题，所以是配置错误而非用法错误。"""

    code = "config_setting_write_failed"
    exit_code = ExitCode.CONFIG_ERROR

    def __init__(self, file: str, reason: object) -> None:
        super().__init__(f"could not write back {file!r}: {reason}")
        self.file = file
        self.reason = reason


# ==================== 只读快照 ====================

@dataclass(frozen=True, slots=True)
class Setting:
    """一条设置（配置器里的一行 ``ConfigItem`` + 运行时状态）的只读快照。

    :name: 用户可见的点号名（``ui.theme``）；
    :path: 该名切出来的路径元组，写回时用它定位行；
    :namespace: 所在命名空间名；
    :file: 所属文件（注册时的键，相对路径）；
    :annotation: 声明的类型对象；
    :has_default / default: 是否声明了默认值，以及它本身（未声明时 ``None``）；
    :value: **解析后**的当前值（插值 + 转换之后，与 ``get_value`` 同源）；
    :loaded: 该行是否被加载器写过（False = 只活在声明里）；
    :dirty: 是否有调用方写进去、还没落盘的值。
    """

    name: str
    path: tuple[str, ...]
    namespace: str
    file: str
    annotation: Any
    has_default: bool
    default: Any
    value: Any
    loaded: bool
    dirty: bool

    @property
    def type_name(self) -> str:
        """声明的类型名（``str`` / ``int`` / ``Path``），面向展示。"""
        annotation = self.annotation
        if isinstance(annotation, type):
            return annotation.__name__
        return str(annotation)


def render_name(path: tuple[str, ...]) -> str:
    """路径元组 → 用户可见的点号名（``("ui", "theme")`` → ``ui.theme``）。"""
    return SEPARATOR.join(str(part) for part in path)


# ==================== 门面 ====================

class ConfigSettingsService:
    """软件设置的读写门面：项名解析 + 值转换 + 脏标记 + 显式落盘。

    构造参数是容器的 ``configue`` 键（:class:`~albuswall.configue.Configue`），
    一个进程只有一个实例，由 ``service.register_service`` 懒注册。
    """

    def __init__(self, configue: Configue) -> None:
        self._cfg = configue

    # -- 命名空间 --------------------------------------------------

    @property
    def namespaces(self) -> tuple[str, ...]:
        """门面里注册的命名空间名，注册顺序。"""
        return tuple(self._cfg.namespaces)

    def _scope(self, namespace: str) -> tuple[str, Namespace]:
        """命名空间名 + 对象；未注册的名字抛 :class:`UnknownNamespace`。"""
        try:
            return namespace, self._cfg.get_namespace(namespace)
        except KeyError:
            raise UnknownNamespace(namespace, self.namespaces) from None

    def _scopes(self, namespace: str | None) -> list[tuple[str, Namespace]]:
        """``None`` / ``"all"`` → 全部门面命名空间；否则只取那一个。"""
        if namespace in (None, "", ALL_NAMESPACES):
            return list(self._cfg.namespaces.items())
        return [self._scope(namespace)]

    # -- 查询 ------------------------------------------------------

    def list(self, *, namespace: str | None = None) -> list[Setting]:
        """所有设置项的快照，按 ``(命名空间, 名字)`` 排序。

        ``namespace=None`` / ``"all"`` 覆盖门面的每个命名空间；此时每个命名空间的
        文件都会被遍历，因此 ``cache`` / ``state`` 里没有声明项时自然为空列表。
        """
        found: list[Setting] = []
        for scope, ns in self._scopes(namespace):
            for item, value, loaded in iter_all(ns):
                found.append(self._snapshot(scope, ns, item, value, loaded))
        found.sort(key=lambda s: (s.namespace, s.name))
        return found

    def get(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Setting:
        """按点号名取一条设置；不存在抛 :class:`UnknownSetting`。

        解析顺序：先把 ``name`` 按 ``.`` 切成路径（``ui.theme`` →
        ``("ui", "theme")``），整表找一遍；再退回「整名当作单段键」
        （某文件真的写了一个含点的裸键时才命中）。两种拼写因此不会互相遮蔽，
        而路径拼写优先。
        """
        setting = self.find(name, namespace=namespace)
        if setting is None:
            raise UnknownSetting(name, namespace)
        return setting

    def find(
            self, name: str, *, namespace: str = DEFAULT_NAMESPACE,
    ) -> Setting | None:
        """:meth:`get` 的宽松版：找不到返回 ``None``，不抛异常。"""
        _, ns = self._scope(namespace)
        wanted = tuple(name.split(SEPARATOR)) if name else ()

        fallback: tuple[ConfigItem, Any, bool] | None = None
        for item, value, loaded in iter_all(ns):
            if item.path == wanted:
                return self._snapshot(namespace, ns, item, value, loaded)
            if fallback is None and item.path == (name,):
                # 「整名当作单段键」的候选：路径匹配全部走完再决定，所以
                # ``ui.theme`` 这种真路径永远优先于某行名叫 ``ui.theme`` 的裸键。
                fallback = (item, value, loaded)
        if fallback is not None:
            item, value, loaded = fallback
            return self._snapshot(namespace, ns, item, value, loaded)
        return None

    def files(self, *, namespace: str | None = None) -> list[dict[str, Any]]:
        """登记的文件：所属命名空间、解析后的绝对路径、读取状态。

        ``path`` 是 ``resolve_path`` 的结果（注册拼写 + 命名空间 base_dir 合成），
        也就是用户真正可以编辑的那个文件。
        """
        out: list[dict[str, Any]] = []
        for scope, ns in self._scopes(namespace):
            for key in ns.files:
                out.append({
                    "namespace": scope,
                    "file": key,
                    "path": str(resolve_path(key, ns)),
                    "loaded": is_file_loaded(ns, key),
                })
        out.sort(key=lambda row: (row["namespace"], row["file"]))
        return out

    def status(self, *, namespace: str | None = None) -> dict[str, Any]:
        """落盘情况：哪些行改了还没写回文件。

        返回的 ``pending`` 是这些行的数量，``dirty`` 是行清单（含**原始**值，即
        写进文件的那段文本，未做插值）。``note`` 说明默认的落盘时机，供 CLI 原样
        展示——这是「查询落盘情况」命令的唯一数据源。
        """
        rows: list[dict[str, Any]] = []
        for scope, ns in self._scopes(namespace):
            for item, raw in iter_dirty(ns):
                rows.append({
                    "namespace": scope,
                    "name": render_name(item.path),
                    "file": item.file,
                    "value": raw,
                })
        rows.sort(key=lambda row: (row["namespace"], row["name"]))
        return {
            "pending": len(rows),
            "dirty": rows,
            "note": (
                "改动只存在于内存；默认在主进程退出时自动写回"
                "（app.on_exit → facade.flush），也可用 `config.flush` 立即落盘。"
            ),
        }

    # -- 写入 ------------------------------------------------------

    def set(
            self, name: str, value: Any, *,
            namespace: str = DEFAULT_NAMESPACE,
    ) -> Setting:
        """改一项的值：按声明类型转换后写进内存，标脏，**不落盘**。

        返回改后的快照（``dirty`` 为 True）。值转换失败抛
        :class:`InvalidSettingValue`；项名不认识抛 :class:`UnknownSetting`。
        """
        target = self.get(name, namespace=namespace)
        _, ns = self._scope(namespace)
        set_value(ns, target.file, target.path, self._coerce(ns, target, value))
        return self.get(name, namespace=namespace)

    def reset(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Setting:
        """把一项改回**声明的默认值**（同样只标脏，不落盘）。

        只对声明了默认值的项有意义（``path.*`` 八个平台目录就是这样）：一项如果
        是从用户文件里读出来的、本身没有声明默认值，就没有"默认"可恢复，此时抛
        :class:`InvalidSettingValue`，提示改用 :meth:`set` 显式给值。
        """
        target = self.get(name, namespace=namespace)
        if not target.has_default:
            raise InvalidSettingValue(
                name, "no declared default to reset to; use `config.set` instead",
            )
        _, ns = self._scope(namespace)
        set_value(ns, target.file, target.path, target.default)
        return self.get(name, namespace=namespace)

    def flush(self, *, namespace: str | None = None) -> dict[str, Any]:
        """把待落盘的行写回文件；返回写回的条目数与剩余待落盘数。

        只写**脏行**（``iter_dirty``），文件按磁盘现状逐值合并，注释与本次没改的
        行原样保留。任何一个文件写失败都抛 :class:`SettingWriteFailed`——落盘是
        这四个动词里唯一有外部副作用的，静默失败会让用户以为已经生效。
        """

        def _fatal(label: str, file: str, exc: BaseException) -> None:
            raise SettingWriteFailed(f"{label}/{file}", exc) from exc

        scopes = [scope for scope, _ in self._scopes(namespace)]
        written = self._cfg.flush(scopes, on_error=_fatal)
        total = sum(written.values())
        logger.debug("config flush: %r (total %d)", written, total)
        return {
            "written": written,
            "total": total,
            "pending": self.status(namespace=namespace)["pending"],
        }

    # -- 内部 ------------------------------------------------------

    def _coerce(self, ns: Namespace, target: Setting, value: Any) -> Any:
        """按声明的注解转换写值；转不了当场报错。"""
        try:
            return convert(ns, value, target.annotation)
        except (ConfigueError, ValueError, TypeError) as exc:
            raise InvalidSettingValue(target.name, exc) from exc

    def _snapshot(
            self,
            scope: str,
            ns: Namespace,
            item: ConfigItem,
            value: Any,
            loaded: bool,
    ) -> Setting:
        """一行配置 → :class:`Setting`（值已解析，脏标记现查）。"""
        default = item.default
        return Setting(
            name=render_name(item.path),
            path=item.path,
            namespace=scope,
            file=item.file,
            annotation=item.annotation,
            has_default=default is not MISSING,
            default=None if default is MISSING else default,
            value=value,
            loaded=loaded,
            dirty=is_dirty(ns, item.file, item.path),
        )
