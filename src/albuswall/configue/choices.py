# choices: where a declared item's candidate values come from.

"""一条配置项的**候选值**：谁给、怎么读、从哪儿撤。

问题
====

配置器知道一条配置的**类型**（注解）和**默认值**（``ConfigItem.default``），
却不知道它「可以取哪些值」：``ui.language`` 只可能是 ``zh_CN`` / ``en_US``，
``ui.ui`` 只可能是随包的 ``builtin``，``ui.theme`` 则是磁盘上真有的那些主题名。
这些候选有三个共同点，也正是它们不能住在 ``ConfigItem`` 里的原因：

1. **后生成**：候选往往属于**晚 import 的一方**（``albuswall.ui`` 在插件阶段才
   被 import，而 ``[ui]`` 的行在 ``load()`` 之前就声明好了），声明时根本不存在
   能给候选的对象；
2. **动态确定**：候选是"现在注册了哪些实现 / 目录里现在有哪些主题"，声明期算
   一次就是错的 —— 必须**每次问、每次算**；
3. **只是提示**：候选不参与读值 / 写回的任何判断（配置器照样写得进不在候选里
   的值），所以它不该混进「一行配置是什么」的那张表。

契约
====

一条配置项的候选源是下面两种之一（归一化见
:func:`albuswall.configue.models.normalize_choices`）：

- **提供者**（provider）：``provider() -> Iterable[candidate]``，**每次取值都调
  一次**，所以"后注册的实现"「目录里现在有谁」不需要任何缓存失效逻辑；
- **静态序列**：声明当场冻结成 ``tuple`` 的一组值。

``MISSING`` = 没人声明候选（和"声明了但现在是空的"不同：后者读回 ``()``）。

存在哪儿
========

在**命名空间**自己的表里 —— ``Namespace.item_choices``，
``(file_id, path) -> 候选源``。理由与 ``converters`` / ``factories`` 相同：两个
库不能看见彼此的候选；也与 ``item_states`` 相同：表按 item key 分区，删行时跟着
删（:func:`albuswall.configue.registry._delete_item`）。

它不是 ``ConfigItem`` 的一个字段，因为候选**不是这一行配置的事实**：一行的
类型 / 默认值改了才叫"重新声明"，而候选只是「给选择器看的答案」，可以由候选的
主人随时装上、换掉、撤掉（:func:`register_choices` / :func:`unregister_choices`），
既不碰行、也不碰运行期状态（已经读进内存的值不会因为候选变了而失效）。

读的一侧只有 :func:`get_choices` 一个动词：它把"提供者 / 静态序列"解析成一组
具体的候选值。**只读不判**：候选不拦任何读写，调用方（设置页、CLI）拿它决定
"给不给下拉框"，不拿它决定"值合不合法"。这一点与声明期的一致性检查无关 ——
那一条见 :func:`albuswall.configue.decorator._decorator._merge_or_create`。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional

from .models import normalize_choices
from .registry import _item_key, _locate
from .types import _MISSING, ConfigFile, ItemKey, NodeKey

__all__ = [
    "ChoiceProvider",
    "declared_choices",
    "get_choices",
    "register_choices",
    "unregister_choices",
]

#: 候选的**提供者**：零参可调用，返回一组候选值。
#:
#: 每次 :func:`get_choices` 都调一次，所以它读的是"此刻"的状态 —— 一个插件刚
#: 注册的界面实现、一个刚被放进目录的主题，下一次问就看得见。返回 ``None`` 或空
#: 表示"现在一个候选也没有"（读回 ``()``），不是错误。
ChoiceProvider = Callable[[], Iterable[Any]]


def _require_namespace(namespace: Any) -> None:
    """拒绝不认识这张表的对象（与 ``resolver._convert`` 的同名检查同一形状）。"""
    if getattr(namespace, "item_choices", None) is None:
        raise TypeError(
            f"expected a configue Namespace, got {type(namespace).__name__}"
        )


def _choice_key(
        namespace: Any,
        file: ConfigFile,
        path: NodeKey,
) -> Optional[ItemKey]:
    """这条配置在候选表里的 key；行不存在时 ``None``。

    与 items 表共用一条查找（``registry._locate``），所以"这条配置在不在"只有
    一种答案：``("ui", "language")``、``("DEFAULT", "ui", "language")`` 与某个
    格式自己折叠出的拼写都落在同一行上。
    """
    return _locate(namespace, file, path)[1]


def register_choices(
        namespace: Any,
        file: ConfigFile,
        path: NodeKey,
        choices: Any,
) -> Any:
    """给一条**已声明**的配置装上（或换掉）候选源；返回归一化后的那个源。

    两种源都收（见模块文档），归一化交给
    :func:`albuswall.configue.models.normalize_choices`，所以这里与
    ``field(choices=...)`` 是同一条契约、同一份实现::

        register_choices(ns, "config.ini", ("ui", "language"), language_choices)
        get_choices(ns, "config.ini", ("ui", "language"))   # ('zh_CN', 'en_US')

    **后装是常规用法**，不是补丁：候选的主人往往晚于声明存在，这正是本动词存在
    的理由。行还没声明时抛
    :class:`~albuswall.configue.exceptions.ItemNotRegisteredError` —— 候选是给
    某一行配的答案，没有那一行就没有可配的对象（而"先声明后装候选"用
    ``field(choices=...)`` 一步到位）。覆盖是允许的：一个键只有一份候选源，
    与 ``register_converter`` 一样是 last-wins。

    :raises TypeError: ``choices`` 既不可调用也不是一组可迭代的候选（尤其拒绝
        裸 ``str``：``"en_US"`` 会被读成字母序列，见 ``normalize_choices``）。
    """
    _require_namespace(namespace)
    normalized = normalize_choices(choices)
    if normalized is _MISSING:
        raise TypeError(
            "register_choices needs a candidate source; "
            "use unregister_choices to withdraw it"
        )
    key = _item_key(namespace, file, path)
    namespace.item_choices[key] = normalized
    return normalized


def unregister_choices(
        namespace: Any,
        file: ConfigFile,
        path: NodeKey,
) -> bool:
    """:func:`register_choices` 的反向动词：撤掉候选源，返回撤掉的是不是有。

    宽松：文件没注册、行没声明、本来就没有候选源，都只是 ``False``（与
    ``unregister_item`` / ``unregister_factory`` 同一条规矩），从不报错 —— 插件
    ``setup`` 回滚时不必先确认自己装过没有。撤回之后 :func:`get_choices` 回到
    ``None``（"没人声明候选"），行本身与它的值一个字节都不动。
    """
    _require_namespace(namespace)
    key = _choice_key(namespace, file, path)
    if key is None:
        return False
    return namespace.item_choices.pop(key, None) is not None


def declared_choices(
        namespace: Any,
        file: ConfigFile,
        path: NodeKey,
) -> Any:
    """存着的那个候选源本身：提供者 / ``tuple``；没声明时 :data:`MISSING`。

    "声明"与"解析"分开的那一半：要判定两次声明是否一致（装饰器的重新声明检查）、
    或者要展示"候选是个动态来源"，读这个；要一组**具体的**候选值，读
    :func:`get_choices`。
    """
    _require_namespace(namespace)
    key = _choice_key(namespace, file, path)
    if key is None:
        return _MISSING
    return namespace.item_choices.get(key, _MISSING)


def get_choices(
        namespace: Any,
        file: ConfigFile,
        path: NodeKey,
) -> Optional[tuple[Any, ...]]:
    """一条配置**此刻**的候选值；没人声明候选时 ``None``。

    提供者在这一刻被调用（每次调用都是新的答案），静态序列原样返回。返回值的三种
    含义，调用方要分开看：

    ==========================  =========================================
    ``None``                    没有候选项：值怎么填都行（给文本框）
    ``()``                      声明了候选源，但它**现在**一个候选也没有
                                （动态源还没注册任何东西）——同样不拦输入
    ``(a, b, ...)``             一组具体候选（给下拉框 / 两态勾选）
    ==========================  =========================================

    提供者抛的异常会原样抛出去：那是候选主人的 bug，在"谁问谁处理"的那一层
    报出来才找得到人。设置页这类"一次列一整页"的读法自己兜住它（见
    :func:`albuswall.service.config_settings._choices_of`）—— 一个坏候选源不该
    让整页变空。
    """
    declared = declared_choices(namespace, file, path)
    if declared is _MISSING:
        return None
    if isinstance(declared, tuple):
        return declared
    values = declared()
    if values is None:
        return ()
    return tuple(values)
