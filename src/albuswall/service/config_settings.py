#
"""设置服务：把 ``Configue`` 门面收窄成一套「软件设置」的语义。

``Configue`` 是完整的**配置器**：命名空间、文件表、条目表、加载/写回都在手上，
连 ``register_item`` / ``unregister_file`` 这类装配期动词也是公开的。命令层要回答
的却只有四个问题——有哪些设置、现在是什么值、改成什么（含删掉）、什么时候
落盘——所以本
服务在门面上**收窄**出一层，``handlers/config`` 因此不必 import configue 的任何
内部表，也不会顺手把「注册一项」这种装配能力暴露成用户命令。

三条设计约束：

1. **设置项的名字是「点号路径」**：``<section>.<key>``（INI 的 ``[ui] theme``
   写作 ``ui.theme``），``[DEFAULT]`` 风格的裸键直接是 ``key``。解析先按路径切分
   匹配，再退回「整名当作单段键」，所以两种拼写都能命中同一行，而前者优先。
2. **写只改内存**：:meth:`ConfigSettingsService.set` /
   :meth:`ConfigSettingsService.reset_value` 走 ``registry.set_value``，而
   :meth:`ConfigSettingsService.reset` / :meth:`ConfigSettingsService.delete` 走
   ``registry.delete_value``（"恢复默认"就是"删掉这一行"：没有配置就取声明的
   默认），它们都只把行标脏，**不碰磁盘**。落盘只有两个时机——显式的 :meth:`ConfigSettingsService.flush`，
   或主进程退出时的 ``app.on_exit(facade.flush)``（``entry.main._boot`` 里已挂）。
   :meth:`ConfigSettingsService.status` 因此是「还有没有没落盘的改动」的唯一出口，
   也是 CLI 里"落盘情况查询"命令的实现。**唯一的例外**是那几个「改了就该立刻
   生效」的键（见 :data:`_IMMEDIATE_SETTINGS`，目前只有 ``log.level``）：它们
   写完会通知一次运行期动作，磁盘仍旧等 ``flush``。
3. **读一律解析后**（插值 + 类型转换，与 ``get_value`` 同源），**写先按声明的注解
   转换一遍**：转换失败当场报 :class:`InvalidSettingValue`，而不是把一段读不回的
   文本塞进文件、等下次启动才炸。

**不加锁**（有意）：handler 跑在 IPC 工作线程（线程名 ``ipc-conn``），但这里没有
"主线程属主状态"要回去——一次 ``set`` 只写一两个 dict 行（GIL 下原子），而
``flush`` 与 ``set`` 撞车最多让某一行留在待落盘，下一次 flush / 进程退出时补上，
不会写坏文件（``_writer`` 自身是"读盘 → 合并 → 原子替换"）。真要给落盘加互斥，
那是写入器的事，不是命令层每条命令各自加一把锁。

本模块只依赖容器里的 ``configue`` 门面（``CONFIGUE_KEY``），不 import
``albuswall.cli`` 的任何东西：服务层的异常自带 ``code`` / ``exit_code``，
由 ``cli/dispatch_errors.py`` 在调度层翻译成 ``DispatchError``。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from albuswall.configue import (
    DELETED,
    MISSING,
    ConfigFile,
    ConfigItem,
    Configue,
    ConfigueError,
    Namespace,
    convert,
    delete_value,
    get_choices,
    get_raw,
    is_deleted,
    is_dirty,
    is_file_loaded,
    iter_all,
    iter_dirty,
    resolve_path,
    set_value,
)
from albuswall.configue.bootstrap import is_ui_mirror
from albuswall.core import AppError, ExitCode
from albuswall.log import getLogger
from albuswall.service.shared import emit_quietly
from albuswall.utils.signals import SignalDescriptor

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

#: 写完就要**立刻生效**的设置（点号名）。
#:
#: 只有"改了这一行、进程里的行为当场跟着变"的键才在这里。判据是 ``conf.ini`` 的
#: 承诺：``[log] level`` 写着「运行期改了立即生效」，而 ``setup_log`` 只在启动时
#: 调一次 ``apply_log_level`` —— 不在这里补一下，那句承诺就永远不成立。
#: 其余设置（``[thumbnail]`` / ``[task]`` 之类）由各自的服务重读配置，不属于
#: 本服务的事；``[ui] theme`` / ``[ui] language`` 的运行期切换在界面侧
#: （``MainPresenter._apply_setting_changes``），走的是同一条"改完就生效"约定。
_IMMEDIATE_SETTINGS: frozenset[str] = frozenset({"log.level"})


# ==================== 服务层异常 ====================
#
# 都是 ``AppError``：``code`` 是 IPC 上的协议码，``exit_code`` 是进程退出码。
# 调度层（``cli/dispatch_errors.py``）按这两个类属性翻译，命令 handler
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
    :file: 所属文件（注册时的键，相对路径），与 ``ConfigItem.file`` 同一类型；
    :annotation: 声明的类型对象；
    :has_default / default: 是否声明了默认值，以及它本身（未声明时 ``None``）；
    :value: **解析后**的当前值（插值 + 转换之后，与 ``get_value`` 同源）；
    :raw: **原文**：文件里这一行现在写的那段文本（未插值、未转换），文件里没有这
        一行时就是声明的默认值，都没有则是 ``None``。设置页的路径格编辑的是它 ——
        ``${path:config}/log_config.ini`` 这种模板原样改、原样写回；
    :loaded: 该行是否被加载器写过（False = 只活在声明里）；
    :dirty: 是否有调用方写进去、还没落盘的值；
    :deleted: 该行是否被要求**从文件里删掉**（见
        :meth:`ConfigSettingsService.delete`）。删掉之后这一行仍然存在（声明还在），
        只是文件里不再有它，``value`` 于是回落到声明的默认值。
    :choices: **候选值**（声明在 ``field(choices=...)`` 上的那份的当下答案，见
        :mod:`albuswall.configue.choices`）：``None`` = 没人声明候选；``()`` =
        声明了但此刻一个也没有（动态来源还没注册任何东西）。两种情况都是"不拦输入"，
        与"值必须属于这些候选"无关 —— 候选只是给选择器看的提示，配置器照样读得进、
        写得回不在候选里的值。断言见 :func:`_choices_of`。
    """

    name: str
    path: tuple[str, ...]
    namespace: str
    file: ConfigFile
    annotation: Any
    has_default: bool
    default: Any
    value: Any
    loaded: bool
    dirty: bool
    raw: Any = None
    deleted: bool = False
    choices: tuple[Any, ...] | None = None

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


def _raw_of(ns: Namespace, item: ConfigItem) -> Any:
    """一行配置的**原文**：文件里写的文本，没有就用声明的默认值。

    ``get_raw`` 给的就是"写回时用的那段内容"（文本模式的行给它的文本，其余给加载
    器读进来的值），所以路径格显示的、写回的都与文件一致 —— 不是 ``value`` 那种
    插值 + 转换之后的面貌。
    """
    stored = get_raw(ns, item.file, item.path)
    if stored is not MISSING:
        return stored
    return None if item.default is MISSING else item.default


def _choices_of(ns: Namespace, item: ConfigItem) -> tuple[Any, ...] | None:
    """一行配置的**候选值**：谁声明了候选就问它一句当下有哪些（可能一个也没有）。

    提供者是配置器的**主人**写的代码，问它可以抛异常；而设置页读的是**一整页**，
    所以这里兜住异常并记一条日志 —— 一个坏候选源不该让整页变空，值本身照样读得出。
    要看到那个异常的业务调用方直接用 :func:`albuswall.configue.get_choices`
    （同一条读法，不兜）。
    """
    try:
        return get_choices(ns, item.file, item.path)
    except Exception:  # noqa: BLE001 - 候选只是提示，坏提供者不该拖垮整页读
        logger.exception(
            "config_settings: candidate provider of %s failed",
            render_name(item.path))
        return None


# ==================== 门面 ====================

class ConfigSettingsService:
    """软件设置的读写门面：项名解析 + 值转换 + 脏标记 + 显式落盘。

    构造参数是容器的 ``configue`` 键（:class:`~albuswall.configue.Configue`），
    一个进程只有一个实例，由 ``service.register_service`` 懒注册。

    信号
    ----
    每个写动词成功后广播 :attr:`settings_changed`（契约
    ``cb(sender: ConfigSettingsService, *, names: tuple[str, ...],
    namespace: str)``）：设置页与"改完立刻生效"的分发都据此追平。信号声明在
    **类**上（``SignalDescriptor``），所以 IPC / 命令层临时构造的实例发射的
    信号同样能到达界面侧订阅者 —— 这正是"命令行改了配置，界面不刷新"的修法。
    """

    #: 设置被写（``SignalDescriptor``：lazy 且实例间共享）。
    #: 契约：``cb(sender, *, names: tuple[str, ...], namespace: str)``
    settings_changed = SignalDescriptor("settings_changed")

    def __init__(self, configue: Configue) -> None:
        self._cfg = configue

    def _notify(self, names: object, namespace: str) -> None:
        """广播 :attr:`settings_changed`；订阅方异常不影响已完成的写。"""
        payload = tuple(str(n) for n in (names or ()))
        emit_quietly(
            self.settings_changed, self,
            names=payload, namespace=str(namespace),
        )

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
                # 镜像行不是设置：它只为插值存在（见 configue.bootstrap
                # .UI_MIRROR_ITEMS），列出来就是一条用户改不动的假设置。
                if is_ui_mirror(item.file, item.path, ns):
                    continue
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
            if is_ui_mirror(item.file, item.path, ns):
                # 同名两行时真值在偏好文件里：镜像行不参与按名字查找，
                # 否则 ``config.get ui.theme`` 会报出插值载体那一行。
                continue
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

        待落盘的改动有两种：写了值的行（``value`` 是原文），和**要求删除**的行
        （``deleted`` 为 True、``value`` 为 None），后者落盘时会把该条目从文件里
        删掉。
        """
        rows: list[dict[str, Any]] = []
        for scope, ns in self._scopes(namespace):
            for item, change in iter_dirty(ns):
                removed = change is DELETED
                rows.append({
                    "namespace": scope,
                    "name": render_name(item.path),
                    "file": item.file,
                    # 删除没有"值"：行本身还声明着，文件里不再有它。
                    "value": None if removed else change,
                    "deleted": removed,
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

        转换按**声明的注解**走（见 :meth:`_coerce`）：注解是一段文本的复合表达式
        （``'int | None'`` / ``'Dict[str, int]'``，``from __future__ import
        annotations`` 的模块里全都是）与它的对象写法等价，照样写得进去。
        声明里那几个"改完就该立刻生效"的键顺手生效（见 :data:`_IMMEDIATE_SETTINGS`）。
        """
        target = self.get(name, namespace=namespace)
        _, ns = self._scope(namespace)
        set_value(ns, target.file, target.path, self._coerce(ns, target, value))
        self._apply_immediately(target.name, ns)
        self._notify((target.name,), namespace)
        return self.get(name, namespace=namespace)

    def reset(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Setting:
        """把一项恢复成**没配置过的样子**：文件里不再有这一行（只标脏，不落盘）。

        "恢复默认"和"删掉这一行"是同一件事：配置器读值时会回落到声明的
        ``ConfigItem.default``，所以**没有配置就是取默认**。因此这里走的是
        :meth:`delete`（``registry.delete_value``），而不是把默认值写进文件——
        写回默认值会让文件里多一行冗余配置，还会把**声明里那个默认**冻结成一份
        快照：默认值改了（比如平台目录、随包模板里的 ``${path:preference}``）那份
        旧值还留在用户的 ``config.ini`` 里，继续盖住新默认。

        只对声明了默认值的项有意义（``path.*`` 八个平台目录就是这样）：一项如果
        是从用户文件里读出来的、本身没有声明默认值，就没有"默认"可恢复，此时抛
        :class:`InvalidSettingValue`，提示改用 :meth:`set` 显式给值（或
        :meth:`delete` 删掉它、接受"没有值"）。

        返回删后的快照：``value`` / ``raw`` 是回落后的默认值，``deleted`` 为 True。
        ``log.level`` 这种"改完就该立刻生效"的键，删除后同样立刻生效（生效的正是
        声明的默认值）。
        """
        target = self.get(name, namespace=namespace)
        if not target.has_default:
            raise InvalidSettingValue(
                name,
                "no declared default to reset to; use `config.set` for a value, "
                "or `config.unset` to drop the entry",
            )
        _, ns = self._scope(namespace)
        delete_value(ns, target.file, target.path)
        self._apply_immediately(target.name, ns)
        self._notify((target.name,), namespace)
        return self.get(name, namespace=namespace)

    def reset_value(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Setting:
        """重设：把**声明的默认值**当成当前值重新写一遍（只标脏，不落盘）。

        :meth:`reset` 的孪生动词，区别只有一处：``reset`` 说的是"这一行不该在
        文件里"（``deleted`` 标记 + 写回时删掉那一行），这里说的是"这一行的值就是
        默认值"（``deleted`` 为 False，文件里照样有一行）。两者读出的 ``value``
        相同 —— 默认值本来就是按解析流程（插值 + 类型转换）算出来的，界面把它显示
        成当前值；不同的是这一行从此是一行**普通配置**：声明以后改了默认值，它也
        不会跟着变（``reset`` 删掉的那一行会跟着变）。

        存进去的是 ``ConfigItem.default`` 的**原文**（不是解析后的结果）：模板仍然
        是模板，下次读值时照常展开，写回文件时也不会把 ``${path:preference}`` 这种
        引用烤成绝对路径。

        只对声明了默认值的项有意义，否则抛 :class:`InvalidSettingValue`。
        """
        target = self.get(name, namespace=namespace)
        if not target.has_default:
            raise InvalidSettingValue(
                name, "no declared default to reset to; use `config.set` instead",
            )
        _, ns = self._scope(namespace)
        set_value(ns, target.file, target.path, target.default)
        self._apply_immediately(target.name, ns)
        self._notify((target.name,), namespace)
        return self.get(name, namespace=namespace)

    def delete(self, name: str, *, namespace: str = DEFAULT_NAMESPACE) -> Setting:
        """把一项**从它的文件里删掉**（同样只改内存 + 标脏，``flush`` 才落盘）。

        :meth:`reset` 的底层动作，也是它的宽松版：``reset`` 是"回到默认值"，所以
        要求这一项**声明了**默认值；这里不问这个——没有默认值的一项也能删（删完就
        是"没有值"，``value`` 为 ``None``），用于撤掉用户自己写进去的可选配置。

        删的是**文件里的那一行**（含它的续行），容器型的一项则整个子树一起删；
        **设置项本身还在**——声明没有撤销，所以删完读到的是声明的默认值（没有默认
        值就是 ``MISSING``），之后照样可以 :meth:`set` 写回来。

        项名不认识抛 :class:`UnknownSetting`；删除只改内存，落盘时机与其它写动词
        一致（:meth:`flush`，或主进程退出时）。
        """
        target = self.get(name, namespace=namespace)
        _, ns = self._scope(namespace)
        delete_value(ns, target.file, target.path)
        self._notify((target.name,), namespace)
        return self.get(name, namespace=namespace)

    def flush(self, *, namespace: str | None = None) -> dict[str, Any]:
        """把待落盘的行写回文件；返回写回的条目数与剩余待落盘数。

        只写**脏行**（``iter_dirty``），文件按磁盘现状逐值合并，注释与本次没改的
        行原样保留；要求删除的行（:meth:`reset` / :meth:`delete`）则从文件里删掉。
        任何一个文件写失败都抛 :class:`SettingWriteFailed`——落盘是这些动词里唯一有
        外部副作用的，静默失败会让用户以为已经生效。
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

    def _apply_immediately(self, name: str, namespace: Namespace) -> None:
        """让「改完就该生效」的设置真的生效（见 :data:`_IMMEDIATE_SETTINGS`）。

        写只改内存是这里的承诺，但**有些键的意义就是进程里的当前状态**（日志
        级别），把它留到下次启动等于让用户改了看不见效果。所以这张表里的键写完
        就通知一次；表外的键一概不碰 —— 落盘与本服务的契约不变。

        生效失败（值非法之类）只警告：设置本身已经写进去了，调用方拿到的是"写成功、
        未生效"，与启动期 ``apply_log_level`` 的宽容度一致。
        """
        if name not in _IMMEDIATE_SETTINGS:
            return
        try:
            if name == "log.level":
                from albuswall.log.bootstrap import apply_log_level

                apply_log_level(namespace=namespace)
        except Exception as exc:  # noqa: BLE001 - 生效失败不该掀掉这次写入
            logger.warning(
                "config: %s was written but could not be applied now: %s",
                name, exc,
            )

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
        """一行配置 → :class:`Setting`（值已解析、原文另存，脏标记现查）。"""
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
            raw=_raw_of(ns, item),
            loaded=loaded,
            dirty=is_dirty(ns, item.file, item.path),
            deleted=is_deleted(ns, item.file, item.path),
            choices=_choices_of(ns, item),
        )
