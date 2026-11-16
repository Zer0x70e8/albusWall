#
"""配置器的异常词汇（声明层）。

只保留**注册表与注册接口**会用到的那些：

* ``ConfigError``                —— 基类；
* ``ConfigFileNotFound``         —— ``reg(exists_check=True)`` 文件不存在；
* ``ConfigClassNotRegistered``   —— ``@configclass`` 类不在登记表里；
* ``ConfigDeclarationConflict``  —— 同一 ``NodeKey``（``(file,) + field_path``）的两份声明不一致；
* ``ConfigMissingError``         —— 读取期无值可读；
* ``ConfigValidationError``      —— ``field(validators=[...])`` 的语义校验失败。

加载层（``check()`` / ``load()`` 的报告值对象）不在本最小实现里，所以
``LoadError`` / ``LoadReport`` / ``AmbiguousConfigFile`` 随运行期一起删掉了。
"""

from __future__ import annotations

from typing import Callable

__all__ = [
    "ConfigError",
    "ConfigFileNotFound",
    "ConfigClassNotRegistered",
    "ConfigDeclarationConflict",
    "ConfigMissingError",
    "ConfigValidationError",
    "ConfigAmbiguousKey",
]


class ConfigError(Exception):
    """配置错误基类。"""


class ConfigFileNotFound(ConfigError):
    """``reg(exists_check=True)`` 时文件不存在。"""


class ConfigValidationError(ConfigError):
    """字段级校验失败（``field(validators=[...])`` 的校验器抛出的错误）。

    与 ``ValueError`` **刻意分开**：

    * ``ValueError`` = **类型转换**失败（coerce 转不过去，写进文件也读不回来）；
    * ``ConfigValidationError`` = 类型对了，但**语义**不合法
      （``port = 99999``、路径不存在……）。

    消息文案可以是 ``str``，也可以是 ``Callable[[], str]``（翻译延迟到抛出时
    求值），与声明层 ``label`` / ``description`` 的约定一致。
    """

    def __init__(
            self,
            message: str | Callable[[], str],
            *,
            path: str | None = None,
    ) -> None:
        self.path = path
        super().__init__(_message_text(message))


def _message_text(message: str | Callable[[], str]) -> str:
    """把 ``str`` / i18n callable 统一成字符串（callable 失败不炸）。"""
    if callable(message):
        try:
            return str(message())
        except Exception:  # noqa: BLE001  翻译失败不能盖掉真正的校验错误
            return "validation failed"
    return str(message)


class ConfigMissingError(AttributeError, ConfigError):
    """无值可读：未声明默认值、也没有运行期配置对象。

    继承 ``AttributeError`` 是为了兼容 ``getattr(obj, "x", default)`` 语义：
    ``getattr`` 只吞 ``AttributeError``，不吞普通异常。

    ``path`` / ``file`` 是结构化上下文（便于上层做「缺失字段汇总」），
    不参与 ``str()``。
    """

    def __init__(
            self,
            message: str,
            *,
            path: tuple[str, ...] | None = None,
            file: str | None = None,
    ) -> None:
        self.path = path
        self.file = file
        super().__init__(message)


class ConfigDeclarationConflict(ConfigError):
    """同一个 ``NodeKey`` 被多处 ``@configclass`` 声明，且**声明不一致**。

    同名共享是允许的（多个类读同一个配置项），但前提是声明完全等价：类型一致、
    默认值一致、校验器一致。不一致就说明「同一个格子有两种解释」，此时无论采用
    哪一份都会让另一份的作者拿到意料之外的值，所以**装饰期当场报错**，而不是
    让后写者静默覆盖前者。

    继承 ``ConfigError`` 而不是 ``RuntimeError``：这条错误只会出现在导入 /
    装配期（``import`` 时炸），不会发生在运行期读取路径上，上层不需要为它
    准备"降级到默认值"的分支。
    """


class ConfigAmbiguousKey(ConfigError):
    """人写的键匹配到多个节点（省略文件名时同名 ``field_path`` 不唯一）。

    ``candidates`` 是全部候选 ``NodeKey``，错误文案里逐个列出——调用方要
    么补全文件名，要么改名；**不猜**。

    ``path`` 是用户给的键被拆成的 ``tuple``，便于上层重试 / 汇总。
    """

    def __init__(
            self,
            message: str,
            *,
            path: tuple[str, ...] | None = None,
            candidates: tuple[tuple[str, ...], ...] = (),
    ) -> None:
        self.path = path
        self.candidates = candidates
        super().__init__(message)


class ConfigClassNotRegistered(RuntimeError, ConfigError):
    """``@configclass`` 类不在登记表里（从未声明，或 ``_CLASSES`` 被清空）。

    ``RuntimeError`` 是它的历史类型（``registry._ConfigSlot`` 过去直接抛裸
    ``RuntimeError``），同时继承 ``ConfigError`` 让上层「配置系统不可用 →
    退回默认值」只需要 ``except ConfigError`` 一棵树。

    典型触发：某处借用了别的类的描述符（``class Stranger: x = Core.x``）、
    测试里清空了 ``_CLASSES``，随后仍然 ``Config()`` 读字段。
    """
