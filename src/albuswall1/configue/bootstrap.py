#
"""配置装配（bootstrap）：本包的**唯一组装点**。

两个阶段，一个模块——边界是「谁选实现、谁组装」：

===============================  ==============================================
1. ``registry_config(container,   **登记**：``reg()`` 声明配置文件，选好默认
   config_dir, config_file_name)`` 实现（格式 codec / 类型 codec / 序列化器 /
                                   文本存储）放进容器。只收两个事实 + 可选的
                                   注入覆盖，不做 IO、不构造 ``Configue``、
                                   **不注册** ``config`` 别名。
2. ``setup_config(container)``    **组装**：从容器取原料 → 显式构造
                                   ``Configue`` → ``load()`` → ``bind()`` →
                                   把实例写进容器（``config`` / ``configue``），
                                   并把「取当前实例」的函数注入声明表。
===============================  ==============================================

顺序契约::

    registry_config(container, config_dir, config_file_name)   # 阶段 1
    setup_config(container)                                    # 阶段 2

依赖注入
========

``configue`` 的每个协作者都在这里**显式选择并连接**，领域层（``configue.py``
/ ``serializer.py`` / ``registry.py``）一律不认识具体实现：

==================  =============================================  ==================
容器 key            协议                                            默认实现（本文件选）
==================  =============================================  ==================
``config_registry`` ``ports.DeclarationSource``                     ``configue.registry``
``config_backends`` ``ports.BackendRegistry``                       ini + json codec
``config_value_codec`` ``ports.ValueCodec``                         ``IniValueCodec``
``config_serializer`` ``ports.Serializer``                          ``DefaultSerializer``
``config_serializers`` ``{格式名: ports.Serializer}``                 ini 文本 / json 原生
``config_textstore`` ``ports.TextStore``                            ``TextFileStore``
==================  =============================================  ==================

想换实现（自定义格式 / 自定义类型转换 / 内存文件系统 / 测试替身）就在
``registry_config(...)`` 里传对应的关键字参数，或者直接在容器里覆盖同名 key。
**不要**在领域层写「没给我就自己造一个」的兜底。

``Configue`` 主类与具体实现都不在模块导入期 import（延迟 import）：实现选择
只发生在 :func:`registry_config` 内部，装配点之外没人需要认识它们。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from .registry import AutosavePolicy, ConfigFile, reg

if TYPE_CHECKING:  # 只做注解，运行期不 import（容器 / 主类由调用方注入）
    from albuswall1.core import Container

    from .configue import Configue
    from .ports import (
        BackendRegistry,
        DeclarationSource,
        Serializer,
        TextStore,
        ValueCodec,
    )

__all__ = [
    "DEFAULT_FILE_NAME",
    "MAIN_FILE_NAME",
    "CONFIG_DIR_KEY",
    "CONFIG_FILE_NAME_KEY",
    "CONFIG_REGISTRY_KEY",
    "CONFIG_BACKENDS_KEY",
    "CONFIG_CODEC_KEY",
    "CONFIG_SERIALIZER_KEY",
    "CONFIG_SERIALIZERS_KEY",
    "CONFIG_TEXTSTORE_KEY",
    "CONFIG_DECLARATION_KEY",
    "registry_config",
    "setup_config",
]

_logger = logging.getLogger(__name__)

#: 默认主配置文件名（落在 ``CONFIG_DIR`` 下）。
DEFAULT_FILE_NAME = "config.ini"

#: 默认注册名（``FileInfo.name``，也是 ``NodeKey[0]``；供 ``classes_in`` /
#: ``@configclass(file=...)`` 使用，与容器 key 无关）。
MAIN_FILE_NAME = "main"

#: 文件级回写策略（本实现不自动落盘：``Configue.flush()`` 由调用方显式触发）。
DEFAULT_AUTOSAVE: AutosavePolicy = "debounce"

#: ``FileInfo.order``：多文件时 ``load()`` 按升序合并（大者赢）。
DEFAULT_FILE_ORDER = 10

# ---------------------------------------------------------------------------
# 容器 key —— 两个阶段之间**唯一**的交接面（阶段 1 写、阶段 2 读）
# ---------------------------------------------------------------------------

#: 配置文件目录（``pathlib.Path``，已 ``expanduser().resolve()``）。
CONFIG_DIR_KEY = "config_dir"
#: 配置文件名（相对 ``CONFIG_DIR``）。
CONFIG_FILE_NAME_KEY = "config_file_name"
#: 声明表（``ports.DeclarationSource``；``Configue`` 构造时注入）。
CONFIG_REGISTRY_KEY = "config_registry"
#: 格式 codec 注册表（协议 ``ports.BackendRegistry``）。
CONFIG_BACKENDS_KEY = "config_backends"
#: 类型转换实现（协议 ``ports.ValueCodec``；注入给序列化器）。
CONFIG_CODEC_KEY = "config_value_codec"
#: 默认序列化器（协议 ``ports.Serializer``）。
CONFIG_SERIALIZER_KEY = "config_serializer"
#: 按格式名覆盖的序列化器（``{format: Serializer}``）：INI 只认文本叶子，
#: JSON 认原生值，所以两种格式各要一个。
CONFIG_SERIALIZERS_KEY = "config_serializers"
#: 文件文本读写（协议 ``ports.TextStore``）。
CONFIG_TEXTSTORE_KEY = "config_textstore"
#: ``reg()`` 的登记参数（``name`` / ``autosave`` / ``order`` / ``optional``）。
CONFIG_DECLARATION_KEY = "config_declaration"


# ===========================================================================
# 阶段 1：登记（registry）——只选实现、只登记声明
# ===========================================================================

def registry_config(
        container: "Container",
        config_dir: str | Path,
        config_file_name: str,
        *,
        registry: "DeclarationSource | None" = None,
        backends: "BackendRegistry | None" = None,
        codec: "ValueCodec | None" = None,
        serializer: "Serializer | None" = None,
        serializers: "Mapping[str, Serializer] | None" = None,
        textstore: "TextStore | None" = None,
) -> None:
    """登记引导期依赖（**只收目录 + 文件名**，外加可选的注入覆盖）。

    只做三件事，都不涉及运行期：

    1. ``reg()``：按 ``config_file_name`` 把 INI 主配置登记进声明表
       （``optional=True``，首次启动即用；``name`` / ``autosave`` / ``order``
       取本模块默认值）；
    2. 选默认实现：``register_config_backends()`` 得到 INI/JSON codec 注册表，
       ``IniValueCodec()`` 得到类型转换器，``DefaultSerializer(codec)`` 得到
       序列化器（并按格式给出 ``{ini: 文本, json: 原生}`` 的映射），
       ``TextFileStore()`` 得到文本存储——**实现选择只发生在这里**；
    3. 把原料放进容器：目录、文件名、声明表、后端、codec、序列化器（含按格式
       的映射）、文本存储、登记参数。

    刻意**不**做：构造 ``Configue``、``load()``、注册 ``config`` / ``configue``。
    那些都是阶段 2（:func:`setup_config`）的事。

    Args:
        container: 依赖容器。
        config_dir: 配置文件所在目录（``str`` / ``Path``）。
        config_file_name: 文件名（相对 ``config_dir``）。
        registry: 声明表（默认 ``configue.registry`` 模块）。测试 / 多实例
            场景可注入自己的登记表。
        backends: 格式 codec 注册表（默认新建一个并注册内置 ini / json）。
        codec: 类型转换实现（默认 ``IniValueCodec``）。
        serializer: 默认序列化器（默认 ``DefaultSerializer(codec)``，文本形态）。
        serializers: 按格式名覆盖的序列化器（默认 ``ini`` 用文本形态、
            ``json`` 用原生形态）。
        textstore: 文本读写实现（默认 ``TextFileStore``）。

    Raises:
        ValueError: ``config_file_name`` 为空。
    """
    # 延迟 import：本模块导入期不依赖基础设施层与序列化实现。
    from albuswall1.infrastructure.config import (  # noqa: PLC0415
        TextFileStore,
        register_config_backends,
    )

    from . import registry as registry_module  # noqa: PLC0415
    from .coercion import IniValueCodec  # noqa: PLC0415
    from .ports import BackendRegistry  # noqa: PLC0415
    from .serializer import DefaultSerializer  # noqa: PLC0415

    if not config_file_name:
        raise ValueError("registry_config: config_file_name must be non-empty")

    target_dir = Path(config_dir).expanduser().resolve()
    declaration: dict[str, Any] = {
        "backend": ConfigFile.INI,
        "file_name": config_file_name,
        "name": MAIN_FILE_NAME,
        "autosave": DEFAULT_AUTOSAVE,
        "order": DEFAULT_FILE_ORDER,
        "optional": True,
    }

    # 1) 声明层：登记配置文件（不需要任何运行期）
    reg(
        declaration["backend"],
        declaration["file_name"],
        name=declaration["name"],
        autosave=declaration["autosave"],
        order=declaration["order"],
        optional=declaration["optional"],
    )
    _logger.debug(
        "config file declared: name=%r file=%r dir=%s autosave=%r order=%r optional=%r",
        declaration["name"], config_file_name, target_dir,
        declaration["autosave"], declaration["order"], declaration["optional"],
    )

    # 2) 默认实现：只在这里挑，容器是唯一的交接面
    declarations: DeclarationSource = (
        registry if registry is not None else registry_module
    )
    # ``BackendRegistry`` 是协议（结构化类型），具体实例在这里建：
    # 想让 infrastructure 复用调用方给的注册表，就必须传同一份实现。
    backend_registry: BackendRegistry = (
        backends if backends is not None else BackendRegistry()
    )
    register_config_backends(registry=backend_registry)
    value_codec: ValueCodec = codec if codec is not None else IniValueCodec()
    type_serializer: Serializer = (
        serializer if serializer is not None else DefaultSerializer(value_codec)
    )
    # 落盘形态按格式区分：INI 只认文本叶子，JSON 认原生 true / 1 / 数组。
    # 同一份 codec、不同 native 开关——映射同样是**注入**给运行期的。
    format_serializers: Mapping[str, Serializer] = (
        dict(serializers) if serializers is not None else {
            "ini": type_serializer,
            "json": DefaultSerializer(value_codec, native=True),
        }
    )
    store: TextStore = textstore if textstore is not None else TextFileStore()

    # 3) 原料进容器（阶段 2 只认这些 key）
    container.set(CONFIG_DIR_KEY, target_dir)
    container.set(CONFIG_FILE_NAME_KEY, config_file_name)
    container.set(CONFIG_REGISTRY_KEY, declarations)
    container.set(CONFIG_BACKENDS_KEY, backend_registry)
    container.set(CONFIG_CODEC_KEY, value_codec)
    container.set(CONFIG_SERIALIZER_KEY, type_serializer)
    container.set(CONFIG_SERIALIZERS_KEY, format_serializers)
    container.set(CONFIG_TEXTSTORE_KEY, store)
    container.set(CONFIG_DECLARATION_KEY, declaration)

    _logger.debug(
        "config dependencies registered: dir=%s file=%r backends=%r codec=%r "
        "serializer=%r textstore=%r",
        target_dir, config_file_name, tuple(backend_registry.names()),
        value_codec, format_serializers, store,
    )


# ===========================================================================
# 阶段 2：组装（setup）——从这里才开始造最终对象
# ===========================================================================

def setup_config(container: "Container") -> "Configue":
    """组装最终对象：取原料 → 构造 ``Configue`` → ``load()`` → 写进容器。

    原料全部来自 :func:`registry_config`（顺序错了就抛
    ``MissingDependencyError``，不猜默认值——四个协作者都是**必填**的构造
    参数）。组装结果以两个键写进容器：``config`` / ``configue``（同一个实例）
    ——**这是这两个键唯一的写入点**。

    组装完做两件「接线」：

    * ``config.bind()``：登记为默认实例（构造函数本身没有全局副作用）；
    * ``registry_module.set_config_provider(lambda: container.get("config"))``：
      把「取当前配置器」注入声明表，于是 ``@configclass`` 描述符不必 import
      运行期实现。

    Returns:
        组装好的 ``Configue`` 实例。

    Raises:
        MissingDependencyError: 没先调 ``registry_config()``。
    """
    from .configue import Configue  # noqa: PLC0415  延迟 import

    target_dir = container.require(CONFIG_DIR_KEY)
    file_name = container.require(CONFIG_FILE_NAME_KEY)
    declarations = container.require(CONFIG_REGISTRY_KEY)
    backends = container.require(CONFIG_BACKENDS_KEY)
    serializer = container.require(CONFIG_SERIALIZER_KEY)
    serializers = container.require(CONFIG_SERIALIZERS_KEY)
    textstore = container.require(CONFIG_TEXTSTORE_KEY)

    previous = container.get("config")

    config = Configue(
        declarations,
        base_dir=target_dir,
        backends=backends,
        serializer=serializer,
        serializers=serializers,
        textstore=textstore,
    )
    config.load()

    # 接线：默认实例 + 声明表的取值函数（两者都是显式注入，不是隐式全局）
    config.bind()
    provide = getattr(declarations, "set_config_provider", None)
    if callable(provide):
        provide(lambda: container.get("config"))

    container.set("config", config)
    container.set("configue", config)

    if isinstance(previous, Configue) and previous is not config:
        previous.close()  # 只清脏标记，不会解绑新实例

    _logger.info(
        "config assembled: %s (dir=%s files=%r keys=%d codec=%r)",
        file_name, target_dir, [f.name for f in config.files()],
        config.key_count(), getattr(serializer, "codec", None),
    )
    return config
