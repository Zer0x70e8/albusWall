#
""""""

import logging

TRACE = 5
logging.addLevelName(TRACE, "TRACE")


# noinspection calling-non-callable,bad-return
def to_levelno(level: int | str) -> int:
    """把 ``int`` 或级别名字规范化为级别数值。

    ``logging.getLevelName(str)`` **不**适合做这件事：

    - Python 3.10 及更早**没有反向查找**，传 ``"WARNING"`` 会得到
      ``"Level WARNING"``（字符串）；
    - Python 3.11+ 才加了 str→int 反向分支。

    这里显式分两路：

    - 3.11+：``logging.getLevelNamesMapping()``
    - 3.10 及更早：``logging._nameToLevel``（与 ``getLevelNamesMapping``
      同源，含 ``addLevelName`` 注册的自定义级别）
    """
    if isinstance(level, int):
        return level
    if not isinstance(level, str):
        raise TypeError(f"level must be int or str, got {type(level).__name__}")

    mapping = getattr(logging, "getLevelNamesMapping", None)
    if mapping is not None:  # Python 3.11+
        levelno = mapping().get(level)
    else:  # Python 3.10 及更早
        levelno = getattr(logging, "_nameToLevel", {}).get(level)

    if levelno is None:
        raise ValueError(f"Unknown log level: {level!r}")
    return levelno


def install_trace(level: int = TRACE) -> None:
    """给 **stdlib 的 ``logging.Logger`` 类**装上 ``trace()``（幂等）。

    为什么打在类上、而不是像 :func:`albuswall.log.getLogger` 那样打在实例上：
    ``.trace`` 是按**logger 名**补的，而标准库 ``logging.getLogger(name)`` 与
    本包的 ``getLogger(name)`` 拿的是同**一个**对象 —— 只要有人（哪怕另一个模块）
    用本包拿过一次，别人那边也就有了。于是它**能不能用取决于 import 顺序**：
    单独 import 一个只写 ``logging.getLogger(__name__)`` 的模块再调
    ``logger.trace(...)``，会得到 ``AttributeError: 'Logger' object has no
    attribute 'trace'``。

    打在类上之后这条前提消失：任何 logger 都有 ``trace``，与本包
    :func:`~albuswall.log.getLogger` 拿到的行为一致（级别值用同一个
    :data:`TRACE`）。:func:`~albuswall.log.getLogger` 因此不再需要逐实例打补丁。
    """
    if getattr(logging.Logger, "trace", None) is not None:
        return

    def trace(self: logging.Logger, msg: object, *args: object, **kwargs: object) -> None:
        self.log(level, msg, *args, **kwargs)

    logging.Logger.trace = trace        # type: ignore[attr-defined]


# 本模块被 ``albuswall.log``（getLogger / bootstrap）import，所以这条补丁在任何
# 取 logger 的路径上都会先落地。
install_trace()
