#
"""多实例装配编排：多个 :class:`ConfigSlot` → 多个 ``Configue``。

``bootstrap`` 的 ``registry_config`` / ``setup_config`` 是**单实例原语**：一次
调用装配一个实例，多实例所需的「各实例自己的容器 key + 声明表」由调用方
逐条传参。真要多实例时，那串调用会重复、还得自己保证各项一致性——本模块
只是把这一步收口成声明式列表：

============================  ================================================
``register_all(container,    阶段 1：逐个 ``registry_config``（先做一致性检查：
  slots)                     名字 / 主配置注册名 / 容器 key 不撞车；多个实例不
                             能同时落到 ``default_registry()``）。
``setup_all(container,       阶段 2：逐个 ``setup_config``，只有 ``bind``
  slots)                     指向的实例（默认 ``"main"``）``bind=True``，其余
                             ``bind=False``；``bind=None`` 则一个都不绑。返回
                             ``{name: Configue}``。
``close_all(configs)``      批量 ``close()``：按传入顺序**逆序**关。T5 的
                             「嵌套 bind 必须反序 close」由此从文档要求变成
                             工具保证。
============================  ================================================

**没有 ConfigGroup 门面**：``setup_all`` 返回普通 ``dict``，调用方显式访问
``configs["main"]`` / ``configs["cache"]``——按 node 路由的聚合视图是下一步的
事，不在这里偷偷埋一层。也**不改** ``_current``：本模块只按参数调
``Configue.bind()`` / ``close()``，绑定栈语义仍是 T4 之前的单 ``ContextVar``。

依赖方向是单向的：``multi`` → ``bootstrap``；``bootstrap`` 不 import 本模块。

容器 key 命名
=============

``ConfigSlot.name`` 决定六个 key；``main`` 保持单实例时代的默认 key
（``config_spec`` / ``config`` / ``configue`` / ``config_dir`` /
``config_file_name`` / ``config_registry``），其它名字加前缀::

    name="main"   → config_spec / config / configue / config_dir /
                    config_file_name / config_registry
    name="cache"  → cache_spec / cache / cache_configue / cache_dir /
                    cache_file_name / cache_registry

显式传 ``*_key`` 时以显式值为准（``None`` 才按上表生成）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Sequence

from .bootstrap import (
    CONFIG_DIR_KEY,
    CONFIG_FILE_NAME_KEY,
    CONFIG_REGISTRY_KEY,
    CONFIG_SPEC_KEY,
    DEFAULT_AUTOSAVE,
    DEFAULT_FILE_NAME,
    DEFAULT_FILE_ORDER,
    DEFAULT_FORMATS,
    registry_config,
    setup_config,
)
from .registry import default_registry
from .strictness import SPEC_STRICTNESS, Strictness

if TYPE_CHECKING:  # 只做注解，运行期不 import（容器 / 运行期实例由调用方注入）
    from albuswall1.core import Container

    from .configue import Configue
    from .registry import AutosavePolicy, DeclarationRegistry

__all__ = [
    "ConfigSlot",
    "register_all",
    "setup_all",
    "close_all",
]

_logger = logging.getLogger(__name__)

#: 「主实例」的名字：保持单实例时代的默认容器 key，不为一致性改叫 ``main_*``。
_MAIN_SLOT_NAME = "main"

#: 单实例时代 ``setup_config`` 写运行期实例用的两个默认 key（bootstrap 里的
#: 局部字面量，没导出成常量；这里逐字复用，**不改 bootstrap**）。
_MAIN_CONFIG_KEY = "config"
_MAIN_CONFIGUE_KEY = "configue"

#: ``registry_config`` 支持的显式覆盖能力名（对应它自己的同名 keyword 参数）。
_OVERRIDE_KEYS: tuple[str, ...] = (
    "backends",
    "codec",
    "serializer",
    "serializers",
    "textstore",
)

#: slot 名字里不允许出现的字符：它们会串进容器 key（``./ \\`` 与空白）。
_ILLEGAL_NAME_CHARS = frozenset("./ \\\t\r\n")


def _keys_for(name: str) -> tuple[str, str, str, str, str, str]:
    """按实例名生成默认的六个容器 key（``main`` 走单实例默认值）。"""
    if name == _MAIN_SLOT_NAME:
        return (
            CONFIG_SPEC_KEY,
            _MAIN_CONFIG_KEY,
            _MAIN_CONFIGUE_KEY,
            CONFIG_DIR_KEY,
            CONFIG_FILE_NAME_KEY,
            CONFIG_REGISTRY_KEY,
        )
    return (
        f"{name}_spec",
        name,
        f"{name}_configue",
        f"{name}_dir",
        f"{name}_file_name",
        f"{name}_registry",
    )


@dataclass(frozen=True)
class ConfigSlot:
    """一个实例的**完整装配声明**：把传给两个阶段的原语参数收成一个对象。

    字段与 ``registry_config`` / ``setup_config`` 的关键字参数一一对应（见
    ``bootstrap`` 的 docstring），外加 ``name``——它同时是「容器 key 的前缀」
    与「``setup_all`` 决定谁 bind 的依据」。

    六个 ``*_key`` 传 ``None`` 时按名字生成（``main`` 用单实例默认值），传值
    则原样使用；生成规则见模块 docstring。

    校验只做「能本地判定的那些」（名字 / 注册名 / 文件名非空、名字里不含
    容器 key 的非法字符）；「slot 之间是否撞车」属于聚合检查，在
    :func:`register_all` 里做——单个 slot 看不出重。
    """

    #: 实例名（``"main"`` / ``"cache"`` / ...）：决定默认容器 key 与 bind 目标。
    name: str
    #: 配置文件所在目录（``str`` / ``Path``；``registry_config`` 侧再 resolve）。
    config_dir: str | Path
    #: 主配置文件名（相对 ``config_dir``）。
    file_name: str = DEFAULT_FILE_NAME
    #: 主配置的声明名（``FileInfo.name`` = ``NodeKey[0]``）；``None`` → 用 ``name``。
    main_file: str | None = None
    #: 声明表；``None`` → 模块级 ``default_registry()``。多实例请传 ``fork()``。
    registry: "DeclarationRegistry | None" = None
    #: 要声明的格式集合。
    formats: tuple[str, ...] = DEFAULT_FORMATS
    #: 读方向的容错级别（默认 ``SPEC_STRICTNESS`` = ``STRICT``）。
    strictness: Strictness = SPEC_STRICTNESS
    #: ``{能力名: 实例}`` 显式覆盖（键限 ``_OVERRIDE_KEYS``）。
    overrides: Mapping[str, Any] = field(default_factory=dict)
    #: ``reg(optional=...)``：缺文件是否算错。
    optional: bool = True
    #: ``reg(autosave=...)`` 落盘策略。
    autosave: "AutosavePolicy" = DEFAULT_AUTOSAVE
    #: ``reg(order=...)``：多文件合并顺序（大者赢）。
    file_order: int = DEFAULT_FILE_ORDER
    #: 阶段 1 写声明的容器键；``None`` → 按 ``name`` 生成。
    spec_key: str | None = None
    #: 阶段 2 写实例的容器键；``None`` → 按 ``name`` 生成。
    config_key: str | None = None
    #: 阶段 2 写实例的第二个容器键（与 ``config_key`` 同值）；``None`` → 生成。
    configue_key: str | None = None
    #: 配置文件目录的容器键（内省用）；``None`` → 按 ``name`` 生成。
    dir_key: str | None = None
    #: 配置文件名的容器键（内省用）；``None`` → 按 ``name`` 生成。
    file_name_key: str | None = None
    #: 声明表的容器键；``None`` → 按 ``name`` 生成。
    registry_key: str | None = None

    def __post_init__(self) -> None:
        name = self.name
        if not name:
            raise ValueError("ConfigSlot: name must be non-empty")
        # 名字会拼进容器 key：``.`` / ``/`` / ``\`` / 空白都会让 key 不可读或
        # 与别的命名空间撞车（``cache.spec`` 与 ``cache_spec`` 之类）。
        bad = sorted(ch for ch in name if ch in _ILLEGAL_NAME_CHARS)
        if bad:
            raise ValueError(
                f"ConfigSlot: name {name!r} must not contain "
                f"{' '.join(repr(ch) for ch in bad)}"
            )
        if not self.file_name:
            raise ValueError(
                f"ConfigSlot({name!r}): file_name must be non-empty"
            )

        # ``main_file`` 省略时取 ``name``（与 ``registry_config`` 的
        # ``main_file=MAIN_FILE_NAME`` 在 main 上等价，非 main 则天然隔离）。
        main_file = self.name if self.main_file is None else self.main_file
        if not main_file:
            raise ValueError(
                f"ConfigSlot({name!r}): main_file must be non-empty"
            )

        spec_key, config_key, configue_key, dir_key, file_name_key, registry_key = (
            _keys_for(name)
        )
        # frozen dataclass：默认值只能在 __post_init__ 里补。
        object.__setattr__(self, "main_file", main_file)
        object.__setattr__(self, "spec_key", self.spec_key or spec_key)
        object.__setattr__(self, "config_key", self.config_key or config_key)
        object.__setattr__(
            self, "configue_key", self.configue_key or configue_key,
        )
        object.__setattr__(self, "dir_key", self.dir_key or dir_key)
        object.__setattr__(
            self, "file_name_key", self.file_name_key or file_name_key,
        )
        object.__setattr__(
            self, "registry_key", self.registry_key or registry_key,
        )


def _check_no_collisions(slots: Sequence[ConfigSlot]) -> None:
    """聚合检查：名字 / 主配置注册名 / 容器 key 在同一个容器里不能撞车。

    ``main_file`` 的查重**按声明表分组**：``FileInfo`` 的覆盖只发生在同一张
    表里登记两个同名条目时，所以两个实例各自 ``fork()`` 出不同的表、都叫
    ``"main"`` 是合法的（``NodeKey`` 空间按实例隔离）；往同一张表里登记两个
    同名条目才是真冲突。
    """
    seen_names: set[str] = set()
    main_file_owner: dict[tuple[int, str], str] = {}
    key_owner: dict[str, tuple[str, str]] = {}
    default_registry_users: list[str] = []

    for slot in slots:
        if slot.name in seen_names:
            raise ValueError(
                f"register_all: duplicate slot name {slot.name!r}"
            )
        seen_names.add(slot.name)

        # ``registry=None`` 解析到模块级默认表；两张不同的 fork 表同名
        # ``main_file`` 互不影响，只有同一张表里的重名会覆盖 ``FileInfo``。
        source = slot.registry if slot.registry is not None else default_registry()
        conflict_key = (id(source), slot.main_file)
        owner = main_file_owner.get(conflict_key)
        if owner is not None:
            raise ValueError(
                f"register_all: slots {owner!r} and {slot.name!r} both "
                f"register main_file={slot.main_file!r} into the same "
                f"declaration table; each instance needs its own declaration "
                f"name (NodeKey[0]) or its own registry (fork())"
            )
        main_file_owner[conflict_key] = slot.name

        for field_name in (
            "spec_key", "config_key", "configue_key",
            "dir_key", "file_name_key", "registry_key",
        ):
            value = getattr(slot, field_name)
            previous = key_owner.get(value)
            if previous is not None and previous[0] != slot.name:
                raise ValueError(
                    f"register_all: container key {value!r} is claimed by "
                    f"both {previous[0]!r}.{previous[1]} and "
                    f"{slot.name!r}.{field_name}"
                )
            key_owner[value] = (slot.name, field_name)

        # ``registry=None`` 解析到模块级默认表；显式传 ``default_registry()``
        # 是同一件事。多实例都往里写 ``reg()`` 会互相覆盖 ``FileInfo``。
        if slot.registry is None or slot.registry is default_registry():
            default_registry_users.append(slot.name)

    if len(default_registry_users) > 1:
        raise ValueError(
            "register_all: slots "
            f"{default_registry_users!r} all fall back to the module-level "
            "default_registry(); multiple instances must each pass "
            "default_registry().fork() as their registry, otherwise their "
            "file declarations collide in the shared default table"
        )


def register_all(
        container: "Container",
        slots: Sequence[ConfigSlot],
) -> None:
    """阶段 1 的多实例版本：一致性检查后逐个调 ``registry_config``。

    检查（都在**任何登记发生之前**做完，失败不留半登记状态）：

    * ``name`` 不重复（重复的名字会生成同一组容器 key）；
    * 同一张声明表里 ``main_file`` 不重复（``NodeKey[0]`` 冲突；不同表之间
      同名 ``main_file`` 合法——``NodeKey`` 空间按实例隔离）；
    * 六个容器 key 不重复；
    * **多个** slot 同时落到 ``default_registry()``（都没传 ``registry``，或
      显式传了默认表）→ 报错：多实例必须各自传
      ``default_registry().fork()``，否则 ``FileInfo`` 在共享默认表里互相覆盖。
      只有一个实例用默认表是合法的（main 走默认表、cache 走 fork 就是标准
      用法）。

    序列为空是合法的 no-op。

    Raises:
        ValueError: 任一检查失败，或 ``overrides`` 里有 ``registry_config``
            不认识的能力名（本模块不偷偷构造 ``ConfigSpec``，所以不支持的
            覆盖在这里报错，而不是被静默丢弃）。
    """
    slots = tuple(slots)
    _check_no_collisions(slots)

    # 覆盖键也在登记之前全校验完：`registry_config` 只认五个具名参数，
    # 本模块不偷偷构造 `ConfigSpec`，不认识的能力名在这里报错而不是被丢弃。
    for slot in slots:
        unexpected = sorted(set(slot.overrides) - set(_OVERRIDE_KEYS))
        if unexpected:
            raise ValueError(
                f"register_all: slot {slot.name!r} has unsupported override "
                f"keys {unexpected!r}; registry_config only accepts "
                f"{list(_OVERRIDE_KEYS)}"
            )

    for slot in slots:
        overrides = dict(slot.overrides)
        registry_config(
            container,
            slot.config_dir,
            slot.file_name,
            registry=slot.registry,
            backends=overrides.get("backends"),
            codec=overrides.get("codec"),
            serializer=overrides.get("serializer"),
            serializers=overrides.get("serializers"),
            textstore=overrides.get("textstore"),
            formats=slot.formats,
            main_file=slot.main_file,
            strictness=slot.strictness,
            optional=slot.optional,
            autosave=slot.autosave,
            file_order=slot.file_order,
            spec_key=slot.spec_key,
            dir_key=slot.dir_key,
            file_name_key=slot.file_name_key,
            registry_key=slot.registry_key,
        )

    _logger.debug(
        "config slots registered: %r", [slot.name for slot in slots],
    )


def setup_all(
        container: "Container",
        slots: Sequence[ConfigSlot],
        *,
        bind: str | None = _MAIN_SLOT_NAME,
) -> dict[str, "Configue"]:
    """阶段 2 的多实例版本：按 ``slots`` 顺序逐个调 ``setup_config``。

    只有 ``slot.name == bind`` 的实例 ``bind=True``（设为当前作用域的
    Resolver）；其余实例 ``bind=False``——只进容器、不抢 ``_current``。

    默认 ``bind="main"`` 要求 ``slots`` 中含有名为 ``main`` 的 slot；不存在时
    抛 ``ValueError``。显式传 ``bind=None`` 表示一个都不绑（由调用方自己
    ``use_config()`` / ``bind()``）。

    每个实例都用 ``close_previous=False``：不同 slot 用不同容器 key，本来就不会
    互相覆盖，显式写 ``False`` 把「谁关谁」留给自己（见 :func:`close_all`）。

    Returns:
        ``{name: Configue}``，保持 ``slots`` 的顺序（也就是 bind 顺序，供
        :func:`close_all` 逆序关）。

    Raises:
        ValueError: ``bind`` 不是 ``None`` 且不在 ``slots`` 的名字里。
        MissingDependencyError: 某个 slot 没先经过 :func:`register_all`。
    """
    slots = tuple(slots)
    names = [slot.name for slot in slots]
    if bind is not None and bind not in names:
        raise ValueError(
            f"setup_all: bind={bind!r} is not one of {names!r}"
        )

    configs: dict[str, "Configue"] = {}
    for slot in slots:
        configs[slot.name] = setup_config(
            container,
            spec_key=slot.spec_key,
            config_key=slot.config_key,
            configue_key=slot.configue_key,
            bind=slot.name == bind,
            close_previous=False,
        )

    _logger.debug(
        "config slots assembled: %r (bound=%r)", list(configs), bind,
    )
    return configs


def close_all(configs: Mapping[str, "Configue"]) -> None:
    """批量 ``close()``：按传入顺序**逆序**关。

    T5 的约束是「同一上下文内多次 ``bind()`` 时 ``close()`` 必须按 bind 反序」
    （非反序不抛，只会让 ``_current`` 指到已关闭的实例）。本函数保证的是
    **按传入顺序逆序关闭**；``setup_all`` 的返回值顺序就是 slots 顺序（也就是
    一次 ``bind=True`` 的 bind 顺序），原样传进来即可。

    调用方自己拼的 dict 由调用方负责「先 bind 的在前面」——若顺序不明，逐个
    ``close()``，不要用本函数。``bind=False`` 的实例没有 token，``close()`` 对
    它们是空操作；逆序真正的价值在「调用方自己又手动 ``bind()`` 了一个实例」
    或将来 ``ChainResolver`` 的多层绑定，这里提前把顺序做对。空映射是合法
    no-op。
    """
    for config in reversed(list(configs.values())):
        config.close()

    _logger.debug("config slots closed: %r", list(configs))
