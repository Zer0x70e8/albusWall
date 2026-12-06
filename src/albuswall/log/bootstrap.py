#
"""日志装配（bootstrap）：两个阶段 + 两份配置来源。

===================  ======================================================
``log_config.ini``   **结构**：有哪些 logger / handler / formatter，以及各自
                     的 ``level``。由 :func:`logging.config.fileConfig`
                     装配。
``config.ini``       **应用意图**：``[log] config``（日志配置文件路径）与
``[log]`` 段          ``[log] level``（对 ``albuswall1`` 这棵 logger 树的
                     **显式级别覆盖**）。
===================  ======================================================

阶段划分（与 ``configue.bootstrap`` 同构）::

    registry_log(container)   # 阶段 1：登记**不依赖配置**的原料
                              #   （logger 名 / 格式 / 时间格式 / 输出流 / 缓冲）
    setup_log(container)      # 阶段 3：读 ``[log]`` → 装结构 → 应用级别覆盖
                              #   → 重放缓冲 → container.set("logger", ...)

**为什么级别不在阶段 1 读**：阶段 1 与 ``registry_config`` 同阶段，那时
``Configue`` 还没组装，``[log]`` 段根本不可见。任何「提前把级别算好放进
容器」的做法都会绕开配置文件，成为第二套真值来源。

**``[log] level`` 只能当覆盖，不能当默认值**：``fileConfig`` 已经把每个
logger 的级别配好了（包括 ``[logger_root]``）。无条件 ``setLevel`` 会把父
logger 钉死，用户改 ``log_config.ini`` 就再也看不到效果。所以：

* 非空值 → 覆盖 ``albuswall1`` logger；
* 空 / 缺省 → 一个字节都不改，交给 ``log_config.ini``；
* **两份来源都没有**（配置文件不存在、``[log] level`` 也没写）→ 落到
  ``INFO``。这是本包与 ``albuswall`` 唯一的行为差异：``albuswall`` 随包带
  一份 ``log_config.ini`` 模板，播种后总有来源；本包不带资源模板，缺文件时
  必须给一个不刷屏的默认值。

**没有任何环境变量开关**：级别只认配置文件（旧版的
``ALBUSWALL1_LOG_LEVEL`` 已移除），这样「配置在哪、为什么是这个级别」
只有一处答案。

**路径基准**：``[log] config`` 的相对路径、以及缺省路径
``<base_dir>/log_config.ini``，都以声明所在命名空间的 base dir
（``configue.loader.base_dir_of``，也就是配置目录）为准——不用进程 cwd，也不另算
一份用户目录。

**配置从哪来**：``[log]`` 是声明式配置项（``LogConf``），值经
``configue.registry.get_value`` 读——插值、按声明类型转换都由配置器做，本模块不
知道 INI 语法，也不知道值存在哪个文件里。
"""

from __future__ import annotations

import logging
import logging.config
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any, Final

import albuswall
from albuswall.__about__ import __config_file_name__, __log_config_file_name__
from albuswall.configue import (
    DEFAULT_NAMESPACE_NAME,
    MISSING,
    DefaultNamespace,
    Namespace,
    configclass,
    get_value,
)
from albuswall.configue.loader import base_dir_of

from .common import to_levelno
from .handlers import MemoryCacheHandler

if TYPE_CHECKING:
    from albuswall.core import Container

__all__ = [
    "LOGGER_NAME",
    "LOG_CONFIG_FILE_NAME",
    "LOG_SECTION",
    "LOG_CONFIG_KEY",
    "LOG_LEVEL_KEY",
    "LOGGER_NAME_KEY",
    "LOG_FORMAT_KEY",
    "LOG_DATEFMT_KEY",
    "LOG_STREAM_KEY",
    "LOG_BUFFER_KEY",
    "LogConf",
    "log_config_file",
    "apply_log_level",
    "registry_log",
    "setup_log",
]

#: 根 logger 名（``python -m albuswall1`` 下就是包名）。
LOGGER_NAME: Final[str] = albuswall.__name__

#: ``log_config.ini`` 的默认文件名（``[log] config`` 留空时用它）。
#: 名字只在 ``albuswall.__about__`` 定义一次：随包模板的落点（
#: ``infrastructure.seed``）用的也是它。
LOG_CONFIG_FILE_NAME: Final[str] = __log_config_file_name__

#: ``[log]`` 段名与两个 key。
LOG_SECTION: Final[str] = "log"
LOG_CONFIG_KEY: Final[str] = "config"
LOG_LEVEL_KEY: Final[str] = "level"

#: 主配置在 ``configue`` 里的文件键：``__about__`` 定死的那一个，与
#: ``configue.bootstrap`` 注册的文件是同一个名字。
_CONFIG_FILE_NAME: Final[str] = __config_file_name__

#: 声明绑定的命名空间：``[log]`` 段登记在默认命名空间的主配置文件上。
_NAMESPACE = DefaultNamespace

#: 两份来源都没有时的级别（见模块 docstring 的「唯一行为差异」）。
_DEFAULT_LOG_LEVEL: Final[str] = "INFO"

_DEFAULT_LOG_FORMAT: Final[str] = (
    "%(asctime)s [%(levelname)s] %(name)s:%(lineno)d - %(message)s"
)
_DEFAULT_DATEFMT: Final[str] = "%Y-%m-%d %H:%M:%S"

_logger = logging.getLogger(__package__)

# ---------------------------------------------------------------------------
# 容器 key —— 两个阶段之间**唯一**的交接面（阶段 1 写、阶段 2 读）
# ---------------------------------------------------------------------------

#: 根 logger 名。
LOGGER_NAME_KEY = "logger_name"
#: 格式串。
LOG_FORMAT_KEY = "log_format"
#: 时间格式串。
LOG_DATEFMT_KEY = "log_datefmt"
#: 输出流（缺省 ``sys.stderr``）。
LOG_STREAM_KEY = "log_stream"
#: 启动期缓冲 handler（可能为 ``None``）。
LOG_BUFFER_KEY = "log_buffer"

# ---------------------------------------------------------------------------
# 跨调用状态：只服务于「重复 setup_log / 运行期改级别」
# ---------------------------------------------------------------------------

#: 上一次由 ``[log] level`` 亲手写下的级别；``None`` = 当前没有覆盖在生效。
_explicit_level: int | None = None

#: 覆盖生效**之前**的级别（通常是 ``log_config.ini`` 里写的那个）。
_level_before_override: int | None = None

#: 缺 ``log_config.ini`` 时挂上的兜底 handler；只挂一次、文件出现后摘掉。
_fallback_handler: logging.Handler | None = None


# noinspection bad-assignment
@configclass(_CONFIG_FILE_NAME, (LOG_SECTION,), namespace=_NAMESPACE)
class LogConf:
    """``[log]`` 段的声明视图（类型 / 默认值与 ``albuswall`` 一致）。

    - ``config``：日志配置文件路径。相对路径按配置目录解析；留空则退回
      ``<配置目录>/log_config.ini``。
    - ``level``：``albuswall`` logger 的**显式**级别覆盖（``TRACE`` /
      ``DEBUG`` / ``INFO`` / ``WARNING`` / ``ERROR`` / ``CRITICAL`` 或数字，
      大小写不敏感）。**留空 = 不干预**，级别交给 ``log_config.ini``。

    声明在这里而不是业务模块里：「``[log]`` 段是哪些字段、默认值是什么」是这份
    声明的职责，读值一律走 ``configue.registry.get_value``。
    """

    config: str | None = None
    #: 名字或数字都按 str 声明：INI 里的值本来就是文本，归一化在
    #: :func:`_normalize_level` 里做，声明层不做第二套解析。
    level: str | None = None


# ---------------------------------------------------------------------------
# 配置来源
# ---------------------------------------------------------------------------

def _app_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def _path(key: str) -> tuple[str, str]:
    return (LOG_SECTION, key)


def _namespace_of(namespace: Any = None) -> Any:
    """读 ``[log]`` 用的命名空间。

    三条入口，边界写清楚（改前先读）：

    * **装配路径**：``setup_log(container)`` 用 ``container.require("config")``
      拿到 ``Configue`` 门面，再取它的 ``"default"`` 命名空间 —— 挂在哪里由装配
      层决定，本模块不假设某个模块级单例。
    * **便捷重载**：``log_config_file()`` / ``_read(key)`` /
      ``apply_log_level()`` 省略参数时用 :data:`_NAMESPACE`（``LogConf`` 声明时
      绑定的那个命名空间）。
    * 后台线程 / 协程要读配置，**传 ``namespace=``**（production 代码一律如此），
      或者显式取一次带来带去；配置器不用 ContextVar，「当前配置器」不是上下文
      的事实。
    """
    if namespace is None:
        return _NAMESPACE
    if isinstance(namespace, Namespace):
        return namespace
    return namespace.get_namespace(DEFAULT_NAMESPACE_NAME)


def _read(key: str, namespace: Any = None) -> Any:
    """读 ``[log] <key>``；没有这个键就是 ``None``（不算错误）。

    走 ``get_value``：插值与按声明类型转换都由配置器完成，本模块拿到的是
    ``LogConf`` 声明过的类型。
    """
    value = get_value(
        _namespace_of(namespace), _CONFIG_FILE_NAME, _path(key),
    )
    return None if value is MISSING else value


def _is_blank(value: Any) -> bool:
    """``None`` / 空串 / 纯空白都算「用户没写」。"""
    return value is None or (isinstance(value, str) and not value.strip())


def log_config_file(namespace: Any = None) -> Path:
    """``[log] config`` → 绝对路径。

    基准是配置目录（``loader.base_dir_of(命名空间)``）：相对路径按它解析，缺省值
    也在它下面。这样 ``portable`` / 自定义目录时日志配置跟着走，而不是读到一个
    进程 cwd 里的文件。
    """
    resolved = _namespace_of(namespace)
    base = base_dir_of(resolved) or Path.cwd()

    raw = _read(LOG_CONFIG_KEY, resolved)
    if _is_blank(raw):
        return base / LOG_CONFIG_FILE_NAME
    path = Path(str(raw).strip()).expanduser()
    return path if path.is_absolute() else base / path


# ---------------------------------------------------------------------------
# 结构：fileConfig
# ---------------------------------------------------------------------------

def _drop_fallback_handler(logger: logging.Logger) -> None:
    global _fallback_handler
    if _fallback_handler is not None and _fallback_handler in logger.handlers:
        logger.removeHandler(_fallback_handler)
    _fallback_handler = None


def _install_fallback_handler(
        logger: logging.Logger,
        *,
        fmt: str = _DEFAULT_LOG_FORMAT,
        datefmt: str = _DEFAULT_DATEFMT,
        stream: Any = None,
) -> None:
    """配置文件不可用时的落点：``StreamHandler``。幂等。"""
    global _fallback_handler
    if _fallback_handler is not None and _fallback_handler in logger.handlers:
        return
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setLevel(logging.NOTSET)
    handler.setFormatter(logging.Formatter(fmt, datefmt=datefmt))
    logger.addHandler(handler)
    _fallback_handler = handler


def _apply_log_file(
        path: Path,
        logger: logging.Logger,
        *,
        fmt: str,
        datefmt: str,
        stream: Any,
) -> bool:
    """按 ``log_config.ini`` 装配结构；失败/缺失时退回 ``stream``。

    返回 ``True`` 表示结构来自文件（此时级别归 ``log_config.ini`` 管），
    ``False`` 表示走了兜底（此时需要 :func:`apply_log_level` 给默认级别）。

    这一步**与缓冲 handler 无关**：缓冲只影响「要不要重放」，任何装配路径
    都必须真的读到用户的日志配置。
    """
    if path.is_file():
        try:
            logging.config.fileConfig(path, disable_existing_loggers=False)
        except Exception as exc:  # noqa: BLE001  文件坏了不能掀掉启动
            _logger.warning(
                "invalid logger config %s: %s; "
                "falling back to a StreamHandler",
                path, exc,
            )
            _install_fallback_handler(
                logger, fmt=fmt, datefmt=datefmt, stream=stream,
            )
            return False
        _drop_fallback_handler(logger)
        return True

    _logger.warning(
        "Not found logger config: %s; falling back to a StreamHandler", path,
    )
    _install_fallback_handler(logger, fmt=fmt, datefmt=datefmt, stream=stream)
    return False


# ---------------------------------------------------------------------------
# 覆盖：应用意图
# ---------------------------------------------------------------------------

def _normalize_level(raw: int | str) -> int:
    """级别名（大小写不敏感）/ 数字串 / 数字 → 级别值。

    比 :func:`to_levelno` 宽松的部分（大小写、纯数字）只在这一层做；
    ``to_levelno`` 保持它的严格语义。非法的仍然抛 ``ValueError``。
    """
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if text.isdigit():
        return int(text)
    try:
        return to_levelno(text)
    except ValueError:
        return to_levelno(text.upper())


def _effective_handlers(logger: logging.Logger) -> list[logging.Handler]:
    """``logger`` 实际会用到的 handler（沿祖先链一直到 root）。

    级别为空的 logger 自己没有 handler、把记录交给上层，所以「谁在过滤日志」
    必须沿着这条链找，只看 ``logger.handlers`` 会漏掉 root 上那个。
    """
    handlers: list[logging.Handler] = []
    current: logging.Logger | None = logger
    while current is not None:
        handlers.extend(current.handlers)
        current = current.parent
    return handlers


def _loosen_handlers(logger: logging.Logger, levelno: int) -> None:
    """``[log] level`` 要求更细的级别时，把挡在前面的 handler 放开。

    handler 自己的 level 是一道**下限**：``log_config.ini`` 里常见
    ``level=WARNING``，那样即使 logger 设成 TRACE，记录也会被 handler 拦掉，
    文档里承诺的「覆盖 ``log_config.ini`` 的决定」就落空了。

    只**放宽**不收窄：handler 级别不比目标更严时一动不动；重新
    :func:`setup_log` 会按文件重建 handler，所以这里的改动是临时的。
    """
    if levelno <= logging.NOTSET:
        return
    for handler in _effective_handlers(logger):
        if handler.level and handler.level > levelno:
            handler.setLevel(logging.NOTSET)


def _drop_override(logger: logging.Logger) -> bool:
    """撤销 ``[log] level`` 的覆盖，回到覆盖前的级别。"""
    global _explicit_level, _level_before_override
    if _explicit_level is None:
        return False
    logger.setLevel(
        logging.NOTSET if _level_before_override is None else _level_before_override
    )
    _explicit_level = None
    _level_before_override = None
    return True


_UNSET: Final = object()


def apply_log_level(
        level: Any = _UNSET,
        *,
        namespace: Any = None,
        default: int | str | None = None,
) -> bool:
    """把 ``[log] level`` 应用到根 logger，返回是否真的改动了。

    Args:
        level: 省略时从配置读；显式传入便于测试与运行期复用。
        namespace: 读配置用的命名空间或 ``Configue`` 门面（省略时取声明所在的
            那个，见 :func:`_namespace_of`）。
        default: 两份来源都为空时的落点（只在兜底路径上传，
            见模块 docstring 的「唯一行为差异」）。

    语义：

    * 非空值 → ``setLevel(value)``：**覆盖** ``log_config.ini`` 的决定；
    * 空 / ``None`` → 撤掉之前的覆盖（回到覆盖前的级别）；当前本来就没有
      覆盖时**完全不动**；
    * 给了 ``default`` 而配置为空 → 用 ``default``（仍然记为一次覆盖，
      这样运行期把值改成别的再清空，能回到这个默认）；
    * 非法值只警告、不改级别——一个笔误不该把日志变哑。
    """
    global _explicit_level, _level_before_override
    logger = _app_logger()
    raw = _read(LOG_LEVEL_KEY, namespace) if level is _UNSET else level

    if _is_blank(raw):
        if default is None:
            return _drop_override(logger)
        raw = default

    try:
        levelno = _normalize_level(raw)  # type: ignore[arg-type]
    except (ValueError, TypeError) as exc:
        _logger.warning(
            "invalid [%s] %s = %r: %s; leaving logger level untouched",
            LOG_SECTION, LOG_LEVEL_KEY, raw, exc,
        )
        return False

    if _explicit_level is None:  # 第一次覆盖：记住原本的级别
        _level_before_override = logger.level
    logger.setLevel(levelno)
    _loosen_handlers(logger, levelno)
    _explicit_level = levelno
    return True


# ===========================================================================
# 阶段 1：登记（registry）——只注册不依赖配置的原料
# ===========================================================================

def registry_log(container: Container) -> None:
    """登记引导期默认依赖（**不做任何 handler 变更**）。

    1. 找启动期缓冲：根 logger 上已挂的 ``MemoryCacheHandler``（没挂就是
       ``None``，启动早期日志因此不会丢也不会重复）；
    2. 把 logger 名 / 格式 / 时间格式 / 输出流 / 缓冲放进容器。

    **不登记级别**：级别属于配置（``[log] level`` / ``log_config.ini``），
    而阶段 1 跑在 ``configue.bootstrap.setup_config`` 之前，读不到它。
    """
    root_logger = logging.getLogger(LOGGER_NAME)

    buffer_handler: MemoryCacheHandler | None = next(
        (h for h in root_logger.handlers if isinstance(h, MemoryCacheHandler)),
        None,
    )

    container.set(LOGGER_NAME_KEY, LOGGER_NAME)
    container.set(LOG_FORMAT_KEY, _DEFAULT_LOG_FORMAT)
    container.set(LOG_DATEFMT_KEY, _DEFAULT_DATEFMT)
    container.set(LOG_STREAM_KEY, sys.stderr)
    container.set(LOG_BUFFER_KEY, buffer_handler)

    _logger.debug(
        "log dependencies registered: name=%s buffer=%s",
        LOGGER_NAME,
        type(buffer_handler).__name__ if buffer_handler is not None else None,
    )


# ===========================================================================
# 阶段 2：组装（setup）——从这里才开始装 handler、定级别
# ===========================================================================

def setup_log(container: Container) -> None:
    """装配日志：结构（fileConfig）→ 覆盖（``[log] level``）→ 重放缓冲。

    顺序契约：日志级别/路径来自配置器，所以本函数必须在
    ``configue.bootstrap.setup_config`` 之后调用（它把 ``Configue`` 门面写进容器
    的 ``config``）；容器原料缺失（没先调 ``registry_log``）时抛
    ``MissingDependencyError``——顺序错就报错，不猜默认值。

    可重复调用：每次都会重新读取 ``log_config.ini`` 并重新应用级别（先撤掉
    上一次的覆盖，再让文件说话）。
    """
    logger_name = container.require(LOGGER_NAME_KEY)
    fmt = container.require(LOG_FORMAT_KEY)
    datefmt = container.require(LOG_DATEFMT_KEY)
    stream = container.require(LOG_STREAM_KEY)
    buffer_handler: MemoryCacheHandler | None = container.get(LOG_BUFFER_KEY)
    # 门面只用来取命名空间：`[log]` 段读哪个文件在声明时就定了。
    namespace = _namespace_of(container.require("config"))

    root_logger = logging.getLogger(logger_name)

    # 启动期的缓冲 handler：先摘下来，装好真 handler 后再重放。
    if buffer_handler is not None:
        root_logger.removeHandler(buffer_handler)

    # 先撤上一次的覆盖，再让 fileConfig 决定结构——否则「上次的覆盖」会盖在
    # 这一次读到的 log_config.ini 之上，重复装配就会漂移。
    _drop_override(root_logger)
    from_file = _apply_log_file(
        log_config_file(namespace), root_logger,
        fmt=fmt, datefmt=datefmt, stream=stream,
    )
    apply_log_level(
        namespace=namespace,
        default=None if from_file else _DEFAULT_LOG_LEVEL,
    )

    # 重放缓冲区（按记录自身 logger 的级别过滤，等价于「一直在正常出日志」）
    if buffer_handler is not None and hasattr(buffer_handler, "buffer"):
        for record in list(buffer_handler.buffer):
            source_logger = logging.getLogger(record.name)
            if source_logger.isEnabledFor(record.levelno):
                source_logger.handle(record)
        buffer_handler.buffer.clear()

    container.set("logger", root_logger)

    _logger.debug(
        "logger ready: name=%s source=%s level=%s handler=%s",
        logger_name,
        "log_config.ini" if from_file else "fallback",
        logging.getLevelName(root_logger.level),
        type(root_logger.handlers[-1]).__name__ if root_logger.handlers else None,
    )


def _reset_module_state() -> None:
    """清掉跨调用状态（测试用；生产只在 ``setup_log`` 内部推进）。"""
    global _explicit_level, _level_before_override, _fallback_handler
    _explicit_level = None
    _level_before_override = None
    _fallback_handler = None

