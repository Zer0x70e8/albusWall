#
"""日志装配：两份配置来源 + 一个固定顺序。

有两份文件都能影响日志，边界必须分清，否则「改了没反应」：

===================  ======================================================
``log_config.ini``   **结构**：有哪些 logger / handler / formatter，以及各自
                     的 ``level``。由 :func:`logging.config.fileConfig`
                     装配。
``config.ini``       **应用意图**：``[log] config``（日志配置文件路径）与
``[log]`` 段          ``[log] level``（对 ``albuswall`` 这棵 logger 树的
                     **显式级别覆盖**）。
===================  ======================================================

装配顺序（:func:`setup_log`）::

    摘掉启动期缓冲 handler           （只影响「要不要重放」，不影响「要不要读配置」）
    → fileConfig                    （结构：handler / formatter / 各 logger 自己的 level）
    → 应用 [log] level              （只做「覆盖」这一件事，空值 = 不干预）
    → 重放缓冲
    → container.set("logger", ...)

**为什么 ``[log] level`` 只能当覆盖、不能当默认值**

``fileConfig`` 已经把每个 logger 的 level 配好了（包括 ``[logger_root]``）。
如果这里无条件 ``setLevel(...)``，用户把 ``log_config.ini`` 里的
``[logger_root] level`` 调到 TRACE 也毫无效果——``albuswall`` 父 logger 被
钉死在 ``[log] level``（随包模板里曾是 ``WARNING``）上，``albuswall.*``
全体继承它。所以语义钉成：

* ``[log] level`` **写了非空值** → 覆盖 ``albuswall`` logger（显式优先）；
* ``[log] level`` **空 / 缺省** → 一个字节都不改，级别完全由
  ``log_config.ini`` 决定。这是随包默认，也是推荐配置。

运行期改 ``[log] level``（设置页 / 树视图写入）不重建 handler，只重放级别：
:func:`setup_log` 订阅 ``("log", "level")`` 并调用 :func:`apply_log_level`。
值被清空或被 ``reset`` 回默认时，覆盖被撤销（回到 ``NOTSET``，即「继承
root」），与「不干预」是同一个语义。

**路径基准**

``[log] config`` 与兜底路径都以 ``[path] config`` 为基准（不是进程 cwd，也
不是重新调 ``get_user_config_dir()``）：``portable`` / 自定义 ``base_dir``
时两者并不相同，日志配置必须跟着本次装配的配置目录走。
"""

from __future__ import annotations

import logging
import logging.config
import sys
from pathlib import Path
from typing import Any, Callable, Final

import albuswall
from albuswall.configue import configclass
from albuswall.configue.bootstrap import Files, Paths
from albuswall.core import Container

from .common import to_levelno
from .handlers import MemoryCacheHandler

#: 应用根 logger 名（插件通过 ``ctx.require("logger")`` 拿到的就是它）。
LOGGER_NAME: Final[str] = albuswall.__name__

#: ``[log]`` 段名与两个 key。
LOG_SECTION: Final[str] = "log"
LOG_CONFIG_KEY: Final[str] = "config"
LOG_LEVEL_KEY: Final[str] = "level"

#: 级别覆盖订阅的节点。
_LEVEL_NODE: Final[tuple[str, str]] = (LOG_SECTION, LOG_LEVEL_KEY)

_DEFAULT_LOG_FORMAT = (
    "%(asctime)s [%(levelname)s] %(name)s:%(lineno)d - %(message)s"
)
_DEFAULT_DATEFMT = "%Y-%m-%d %H:%M:%S"

_logger = logging.getLogger(__package__)

# ---------------------------------------------------------------------------
# 跨调用状态：只服务于「重复 setup_log / 运行期改级别」，都可被
# :func:`_reset_module_state` 清掉（测试用）。
# ---------------------------------------------------------------------------

#: 上一次由 ``[log] level`` 亲手写下的级别；``None`` = 当前没有覆盖在生效。
_explicit_level: int | None = None

#: 覆盖生效**之前**的级别（通常是 ``log_config.ini`` 里写的那个）。
#: 撤销覆盖时回到它，而不是一律打到 ``NOTSET``。
_level_before_override: int | None = None

#: 已挂上的「级别热更新」取消函数；再次 setup 时先撤旧的，避免重复订阅。
_unsubscribe: Callable[[], None] | None = None

#: 缺 ``log_config.ini`` 时挂上的兜底 handler；只挂一次、文件出现后摘掉。
_fallback_handler: logging.Handler | None = None


# noinspection bad-assignment
@configclass("log", "main")
class LogConf:
    """``[log]`` 段（与 ``resources/config/conf.ini`` 一致）。

    - ``config``：日志配置文件（``log_config.ini``）路径。相对路径按
      ``[path] config`` 解析；留空则退回 ``<[path] config>/<files.log>``。
    - ``level``：``albuswall`` logger 的**显式**级别覆盖（``TRACE`` /
      ``DEBUG`` / ``INFO`` / ``WARNING`` / ``ERROR`` / ``CRITICAL`` 或数字，
      大小写不敏感）。**留空表示不干预**——级别交给 ``log_config.ini``，
      这是随包默认。

    语义与顺序见模块 docstring。这里只强调一处历史坑：旧包读的是
    ``[logger] level`` / ``[files] logger`` / ``[logger] _config`` 三个键，
    而随包 ``conf.ini`` 里根本没有它们，所以旧实现里 ``[log]`` 段是死键；
    迁移到本类之后 ``[log] level`` 才真的生效——于是它必须「留空 = 不干预」，
    否则会把 ``log_config.ini`` 里调好的级别压掉。
    """

    config: str | None = None
    level: int | str | None = None


# ---------------------------------------------------------------------------
# 路径解析
# ---------------------------------------------------------------------------

def _app_logger() -> logging.Logger:
    return logging.getLogger(LOGGER_NAME)


def _is_blank(value: Any) -> bool:
    """``None`` / 空串 / 纯空白都算「用户没写」。"""
    return value is None or (isinstance(value, str) and not value.strip())


def log_config_file() -> Path:
    """``[log] config`` → 绝对路径。

    基准是 ``[path] config``：``portable`` / 自定义 ``base_dir`` 时它就是
    本次装配的配置目录，而不是用户目录。相对路径按它解析，因为配置文件里
    的路径约定一律是「相对配置目录」。
    """
    base = Path(Paths().config)
    raw = LogConf().config
    if _is_blank(raw):
        return base / Files().log
    path = Path(str(raw).strip())
    return path if path.is_absolute() else base / path


# ---------------------------------------------------------------------------
# 结构：fileConfig
# ---------------------------------------------------------------------------

def _take_buffer_handler(logger: logging.Logger) -> MemoryCacheHandler | None:
    """摘掉启动期缓冲 handler（``fileConfig`` 只清它自己声明的 logger）。"""
    handler = next(
        (h for h in logger.handlers if isinstance(h, MemoryCacheHandler)),
        None,
    )
    if handler is not None:
        logger.removeHandler(handler)
    return handler


def _drop_fallback_handler(logger: logging.Logger) -> None:
    global _fallback_handler
    if _fallback_handler is not None and _fallback_handler in logger.handlers:
        logger.removeHandler(_fallback_handler)
    _fallback_handler = None


def _install_fallback_handler(logger: logging.Logger) -> None:
    """配置文件不可用时的落点：stderr ``StreamHandler``。幂等。"""
    global _fallback_handler
    if _fallback_handler is not None and _fallback_handler in logger.handlers:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setLevel(logging.NOTSET)
    handler.setFormatter(
        logging.Formatter(_DEFAULT_LOG_FORMAT, datefmt=_DEFAULT_DATEFMT)
    )
    logger.addHandler(handler)
    _fallback_handler = handler


def _apply_log_file(path: Path) -> bool:
    """按 ``log_config.ini`` 装配结构；失败/缺失时退回 stderr。

    这一步**与缓冲 handler 无关**：缓冲只影响「要不要重放」，任何启动路径
    （不经 ``main()``、二次装配、测试）都必须真的读到用户的日志配置。
    """
    logger = _app_logger()
    if path.is_file():
        try:
            logging.config.fileConfig(
                path, disable_existing_loggers=False,
            )
        except Exception as exc:  # noqa: BLE001  文件坏了不能掀掉启动
            _logger.warning(
                "invalid logger config %s: %s; "
                "falling back to stderr StreamHandler",
                path, exc,
            )
            _install_fallback_handler(logger)
            return False
        _drop_fallback_handler(logger)
        return True

    _logger.warning(
        "Not found logger config: %s; falling back to stderr StreamHandler",
        path,
    )
    _install_fallback_handler(logger)
    return False


# ---------------------------------------------------------------------------
# 覆盖：应用意图
# ---------------------------------------------------------------------------

def _normalize_level(raw: int | str) -> int:
    """级别名（大小写不敏感）/ 数字串 / 数字 → 级别值。

    比 :func:`to_levelno` 宽松的部分（大小写、纯数字）只在这一层做，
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


_UNSET: Final = object()


def _drop_override(logger: logging.Logger) -> bool:
    """撤销 ``[log] level`` 的覆盖，回到覆盖前的级别。

    「覆盖前」正常就是 ``log_config.ini`` 里 ``[logger_albuswall]`` 写的那个；
    没有声明过该 logger 时它是 ``NOTSET``（继承 root），与「不干预」同义。
    """
    global _explicit_level, _level_before_override
    if _explicit_level is None:
        return False
    logger.setLevel(
        logging.NOTSET if _level_before_override is None else _level_before_override
    )
    _explicit_level = None
    _level_before_override = None
    return True


def apply_log_level(level: Any = _UNSET) -> bool:
    """把 ``[log] level`` 应用到 ``albuswall`` logger，返回是否真的改动了。

    Args:
        level: 省略时从配置读；显式传入便于测试与运行期复用。

    语义：

    * 非空值 → ``setLevel(value)``：**覆盖** ``log_config.ini`` 的决定；
    * 空 / ``None`` → 撤销之前的覆盖（回到覆盖前的级别，通常 ``NOTSET`` =
      继承 root）；当前本来就没有覆盖时**完全不动**，让 ``log_config.ini``
      说的话算数；
    * 非法值只警告、不改级别——一个笔误不该把日志变哑。
    """
    global _explicit_level, _level_before_override
    logger = _app_logger()
    raw = LogConf().level if level is _UNSET else level

    if _is_blank(raw):
        return _drop_override(logger)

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
    _explicit_level = levelno
    return True


def watch_log_level(config: Any) -> Callable[[], None]:
    """订阅 ``("log", "level")``：运行期改级别立即生效，不重建 handler。

    返回取消函数。``config`` 是 ``Configue``（只用到它的 ``subscribe``）。
    """
    def _on_change(node: Any, value: Any, source: str) -> None:
        # 重新从配置读，而不是用事件里的 value：``remove`` / ``reset``
        # 传进来的可能是默认值或 ``None``，重新读语义最稳。
        apply_log_level()

    return config.subscribe(_on_change, nodes=_LEVEL_NODE)


# ---------------------------------------------------------------------------
# 装配
# ---------------------------------------------------------------------------

def setup_log(container: Container) -> None:
    """装配日志：结构（fileConfig）→ 覆盖（``[log] level``）→ 重放缓冲。

    顺序契约：日志配置来自 ``config`` 单例，所以本函数必须在
    ``setup_config`` 之后调用。这里 ``require`` 一次，缺配置时立刻
    ``MissingDependencyError``，而不是等到读 ``[log]`` 段才炸。

    可重复调用：每次都会重新读取 ``log_config.ini``、重新应用级别、并重挂
    「级别热更新」订阅（旧订阅先撤销）。
    """
    global _unsubscribe

    container.require("config")
    config = container.get("config")

    app_logger = _app_logger()
    buffer_handler = _take_buffer_handler(app_logger)

    # 先把上一次的覆盖撤掉，再让 fileConfig 决定结构——否则「上次的覆盖」
    # 会盖在这一次读到的 log_config.ini 之上，重复装配就会漂移。
    _drop_override(app_logger)
    _apply_log_file(log_config_file())
    apply_log_level()

    if _unsubscribe is not None:
        try:
            _unsubscribe()
        except Exception:  # noqa: BLE001  撤销失败不影响本次装配
            _logger.debug("failed to unsubscribe previous log level watcher",
                          exc_info=True)
        _unsubscribe = None
    if config is not None:
        _unsubscribe = watch_log_level(config)

    # 重放缓冲区：只放行最终级别允许的记录，避免「调到 WARNING 后仍刷 DEBUG」。
    if buffer_handler is not None:
        for record in list(buffer_handler.buffer):
            source_logger = logging.getLogger(record.name)
            if source_logger.isEnabledFor(record.levelno):
                source_logger.handle(record)
        buffer_handler.buffer.clear()

    # 把配置好的根 logger 放进容器：插件通过 ``ctx.require("logger")``
    # 拿到的就是它，能加 handler / 改 formatter / 改 level。
    container.set("logger", app_logger)


def _reset_module_state() -> None:
    """清掉跨调用状态（测试用；生产只在 ``setup_log`` 内部推进）。

    订阅、覆盖记录、兜底 handler 都是模块级的——测试反复装配时不清会让
    上一个用例的结果泄漏到下一个。
    """
    global _explicit_level, _level_before_override, _unsubscribe, _fallback_handler
    if _unsubscribe is not None:
        try:
            _unsubscribe()
        except Exception:  # noqa: BLE001
            pass
    _unsubscribe = None
    _explicit_level = None
    _level_before_override = None
    _fallback_handler = None
