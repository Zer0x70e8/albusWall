#
"""``configue`` —— 配置器（全部依赖注入的装配方式）。

本包的组成：

* ``registry``    —— 注册表：``ConfigFile`` / ``FileInfo`` / ``FieldInfo`` /
  ``ClassInfo`` 这些数据结构、``NodeKey`` 寻址、全局表，以及 ``_ConfigSlot``
  描述符；「当前配置器」通过 ``set_config_provider`` 注入，不 import 运行期；
* 注册接口        —— ``reg()``（登记配置文件）、``@configclass``（登记配置类）、
  ``field()``（字段元数据），外加只读的 ``classes_in`` / ``declarations`` /
  ``registered_files`` 三个内省函数；字段的展示元数据（``label`` /
  ``description`` / ``group`` / ``visibility`` / ``order``）只在声明层搬运，
  渲染与 widget 推断归 presenter（``Visibility`` 是 ``visibility`` 的取值域）；
* ``ports``       —— 协议层，只描述契约、不含实现：``ParserBackend``（格式
  codec）、``ValueCodec``（文本 ⇄ typed 值）、``Serializer``（typed ⇄ 结构树）、
  ``BackendRegistry``、``TextStore``（文件文本读写）、``DeclarationSource``
  （声明表只读视图），外加 ``DELETE`` 与树类型别名；
* ``coercion``    —— **包**：``IniValueCodec``（``ValueCodec`` 的默认实现）是
  唯一对外名字，内部按层拆成 ``scalars`` / ``containers`` / ``unions`` /
  ``json_io`` / ``text_safety`` / ``primitives`` / ``codec``（见该包 docstring）。
  它取代了已删除的 ``utils/ini_parser.py``，且**只**经协议注入；
* ``serializer``  —— ``DefaultSerializer``：typed 树 ⇄ 结构树的默认实现，
  ``codec`` 由构造参数注入；
* ``configue``    —— 运行期 ``Configue``：四个协作者（声明表 / 后端注册表 /
  序列化器 / 文本存储）全部由构造参数注入，做「多文件按 order 合并 + 按声明
  类型/默认值定型 + 键查询 + 脏标记落盘」，键空间是
  ``NodeKey = (file,) + field_path``；
* ``bootstrap``   —— **唯一装配点**，两阶段：``registry_config()`` 选默认实现
  （INI/JSON codec、``IniValueCodec``、``DefaultSerializer``、``TextFileStore``）
  并登记配置文件，``setup_config()`` 从容器取原料显式构造 ``Configue`` →
  ``load()`` → ``bind()`` → 写 ``config`` / ``configue`` 两个容器键。

**没有的**：``tree`` 三层视图、``schema`` 内省面、``unload()`` / ``reset()``、
文件级 autosave 调度（``flush()`` 由调用方显式触发）。
"""

from __future__ import annotations

from .errors import (
    ConfigAmbiguousKey,
    ConfigClassNotRegistered,
    ConfigDeclarationConflict,
    ConfigError,
    ConfigFileNotFound,
    ConfigMissingError,
    ConfigValidationError,
)
from .ports import (
    DELETE,
    BackendRegistry,
    ConfigTree,
    DeclarationSource,
    DeleteType,
    EditTree,
    ParserBackend,
    Schema,
    Serializer,
    TextStore,
    ValueCodec,
)
from .registry import (
    MISSING,
    ROOT,
    AutosavePolicy,
    ClassInfo,
    ConfigFile,
    DeclarationRegistry,
    Declarations,
    FieldInfo,
    FileInfo,
    NodeKey,
    Validator,
    Visibility,
    classes_in,
    configclass,
    current_config,
    use_config,
    declarations,
    default_registry,
    field,
    fork_registry,
    reg,
    registered_files,
    set_config_provider,
)
from .coercion import IniValueCodec
from .strictness import DEFAULT_STRICTNESS, Strictness
from .configue import Configue
from .serializer import DefaultSerializer
from .bootstrap import (
    CONFIG_SPEC_KEY,
    ConfigAssembler,
    ConfigSpec,
    default_assembler,
    registry_config,
    setup_config,
)

__all__ = [
    # 注册接口
    "reg",
    # 装配两阶段（registry → setup）+ 规格 / 装配器
    "registry_config",
    "setup_config",
    "ConfigSpec",
    "ConfigAssembler",
    "default_assembler",
    "CONFIG_SPEC_KEY",
    "configclass",
    "field",
    # 内省（只读）
    "classes_in",
    "declarations",
    "registered_files",
    # 声明表：默认实例 / 隔离副本 / 冻结快照
    "DeclarationRegistry",
    "Declarations",
    "default_registry",
    "fork_registry",
    # 当前 Resolver 的显式绑定入口（装配层用；测试可嵌套自己的实例）
    "use_config",
    "set_config_provider",
    "current_config",
    # 运行期（四个协作者全部由 registry_config 注入容器后装配）
    "Configue",
    # 数据结构 / 类型
    "NodeKey",
    "ConfigFile",
    "AutosavePolicy",
    "Visibility",
    "Validator",
    "FileInfo",
    "FieldInfo",
    "ClassInfo",
    "ROOT",
    "MISSING",
    # 协议（后端 / 类型转换 / 序列化 / 文本存储 / 声明表）
    "BackendRegistry",
    "ParserBackend",
    "ValueCodec",
    "Serializer",
    "TextStore",
    "DeclarationSource",
    "ConfigTree",
    "EditTree",
    "Schema",
    "DELETE",
    "DeleteType",
    "DefaultSerializer",
    "IniValueCodec",
    # 读方向的容错策略（Step 4）
    "Strictness",
    "DEFAULT_STRICTNESS",
    # 异常
    "ConfigError",
    "ConfigFileNotFound",
    "ConfigClassNotRegistered",
    "ConfigDeclarationConflict",
    "ConfigMissingError",
    "ConfigValidationError",
    "ConfigAmbiguousKey",
]
