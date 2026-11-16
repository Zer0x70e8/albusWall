#
"""配置自省命令：``config.registry`` / ``config.info`` / ``config.keys`` /
``config.get``。

四条命令只看配置（写不在这里：``Configue.set`` + ``flush()`` 属于调用方），
走**同一个**容器（``config_registry`` / ``config``）：

* ``config.registry`` —— 配置**注册表**里登记了什么：``reg()`` 过的文件
  （``FileInfo``）与 ``@configclass`` 声明（``ClassInfo`` / ``FieldInfo``）。
  数据源是 ``registry_config()`` 放进容器的 registry 模块（缺了就回落到
  导入本包的 ``configue.registry``）；**不需要**配置器实例，装配失败时也能看。
  声明里的展示元数据（``group`` / ``visibility`` / ``order``）原样进 payload；
  文本输出按 ``order`` **降序**排、**不渲染** ``visibility="hidden"`` 的字段
  （``--json`` 里一个不少），presenter 不维护任何「字段 → 组」映射表。
* ``config.info``     —— 配置**器实例**（``Configue``）的运行时状态：
  ``base_dir``、文件加载情况（``loaded`` / ``resolved_path``）、脏标记、
  已定型节点数与 ``values()`` 快照。
* ``config.keys``     —— **有哪些配置项**：逐个列出配置项的键（
  ``main.core.port`` 形态）、声明类型与当前值。``--all`` 连「已声明但文件里
  没有值」的键一起列。
* ``config.get``      —— **单个配置项**取值：``config get main.core.port``。
  键可以省略文件名（``core.port``）/ 用斜杠（``main/core/port``）；省略文件名
  而多个文件同名时**报歧义**，不猜。

四条都支持 ``--json``（机器可读，走同一份 payload 构造），``config.info``
另有 ``--values``（展开 typed 值快照）。``config.get`` 的键还可以写成
``config.core.port``（命名空间转发会把第一个位置参数当键）。

键空间是 ``NodeKey = (file,) + field_path``：``values()`` 因此是
``{file: field_path 嵌套树}``，``field_path`` 深度任意。人写的键由
``Configue.find_node()`` 解析（精确节点 → 文件前缀 → ``field_path`` →
后缀），解析规则只在那一处。

为什么**不在** ``setup()`` 里取 ``config`` / ``config_registry``
---------------------------------------------------------------
装配层（``service.command.handlers.setup``）可能在还没有配置器的容器上跑
（例如测试里的假容器）。在 ``setup`` 里 ``require`` 会让整批命令装配失败，
所以四条命令都在**函数体内**懒取；缺了就抛 ``BadRequest``（调用方的错，
退出码 64）。

CLI（``--`` 后面按位置参数处理；点分命令名是一个 token）::

    albuswall1 config.registry                 # 文本
    albuswall1 config.registry --json          # 机器可读
    albuswall1 config.info
    albuswall1 config.info --values --json
    albuswall1 config.keys                     # 有哪些配置项
    albuswall1 config.keys --all --json
    albuswall1 config.get main.core.port       # 单个配置项
    albuswall1 config.get core.port --json
    albuswall1 config                          # 裸调用：列出子命令
    albuswall1 config registry                 # 等价 config.registry（裸入口转发）

开关（``--json`` / ``--values`` / ``--all`` / ``--no-json`` …）一律由入口解析
进 ``kwargs``，handler 只读 ``kwargs``；``args`` 只放位置参数。除
``config.get`` 恰好需要一个位置参数（键）外，其余命令不接受位置参数——所以
``config registry x`` 与 ``config.registry x`` 会报同一个 ``unknown_command``
（转发复用同一份 handler 校验）。``--`` 之后的 token 是字面位置参数，不会被
当成开关。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from albuswall1.command import Command, CommandRegistry
from albuswall1.command.exceptions import BadRequest, UnknownCommand
from albuswall1.core import Container

__all__: list[str] = []

#: 本模块自省命名空间。
_DOMAIN = "config"

#: 子命令帮助（顺序即 ``config`` 裸调用的展示顺序）。
_HELP: dict[str, str] = {
    "registry": "查看配置注册表：reg() 过的文件与 @configclass 声明"
                "（按 order 排序、不渲染 hidden；--json 含全部字段）",
    "info": "查看配置器实例状态：目录 / 文件加载 / 脏标记 / 节点数"
            "（--values 展开取值）",
    "keys": "列出全部配置项的键（--all 含已声明未设值，--json 机器可读）",
    "get": "读取单个配置项：config get <键>（如 main.core.port）"
           "（--json 机器可读）",
}

_NAMESPACE_HELP = (
    "配置自省入口：registry（注册表）/ info（配置器实例）/ "
    "keys（配置项键）/ get（单个配置项）"
)

# 注意：**不要**给这三条命令标 ``groups``。``CommandRegistry.check_executable``
# 在 ``acl`` 为空时把 ``groups`` 当执行门禁用（``need = acl or groups``），
# 因此 ``groups={"config"}`` 会让匿名 subject 既看不到也执行不了；命名空间
# 信息在路径里已经够了。

#: 子命令表：``名称 → 函数``（``setup`` 据此生成 ``config.<名>`` 的 handler，
#: 裸 ``config <名>`` 入口再转发到同一个 handler）。
_SUBCOMMANDS: dict[str, Any] = {}


# ==================== 容器 / 入参辅助 ====================

def _need(container: Container, name: str) -> Any:
    """取容器里的依赖；缺了是调用方的错（``BadRequest`` → 退出码 64）。"""
    value = container.get(name)
    if value is None:
        raise BadRequest(
            f"{name!r} is unavailable in this context "
            f"(container has no {name!r}); call registry_config() first"
        )
    return value


def _config(container: Container) -> Any:
    """懒取配置器单例（``setup_config`` 组装后写进容器的 ``config``）。"""
    return _need(container, "config")


def _registry_module(container: Container) -> Any:
    """注册表模块：优先用 ``registry_config`` 放进容器的那个，其次导入默认表。"""
    registry = container.get("config_registry")
    if registry is not None:
        return registry

    from albuswall1.configue import registry as registry_module  # noqa: PLC0415

    return registry_module


def _flag(kwargs: dict, name: str) -> bool:
    """开关只认 ``kwargs``：``--json`` / ``--no-json`` 都已由入口解析成 kwargs。

    服务端**不再**从 ``args`` 里找 ``--json`` 字面量：``args`` 只放位置参数，
    因此 ``--`` 之后写的 token（本应是位置参数）不会被误当成开关。CLI 侧
    ``albuswall1.command.argv`` 把 ``--no-json`` 记成 ``kwargs["json"] = False``，
    ``--json=false`` 同理；GUI / IPC 直接构造请求的调用方给 ``kwargs`` 即可。
    """
    return bool(kwargs.get(name, False))


# ==================== 序列化辅助 ====================

def _type_name(obj: Any) -> str | None:
    """类型对象 → 名字（``"int"`` / ``"bool"``）；没有名字时给 repr。"""
    if obj is None:
        return None
    name = getattr(obj, "__name__", None)
    return name if isinstance(name, str) else repr(obj)


def _label(obj: Any) -> str:
    """``label`` / ``description`` 可能是 ``Callable[[], str]``：求值失败就给空串。"""
    if obj is None:
        return ""
    if callable(obj):
        try:
            obj = obj()
        except Exception:  # noqa: BLE001  展示信息求值失败不该让命令失败
            return ""
    return str(obj)


def _jsonable(value: Any) -> Any:
    """把任意值收口成 JSON 可编码的形态（IPC 帧是 JSON）。"""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if hasattr(value, "value") and not callable(value):  # Enum 之类
        try:
            return _jsonable(value.value)
        except Exception:  # noqa: BLE001  pragma: no cover
            pass
    return repr(value)


def _leaves(tree: Any, prefix: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], Any]]:
    """嵌套值树 → ``[(path, value), ...]``（只收叶子）。"""
    if not isinstance(tree, dict):
        return [(prefix, tree)]
    out: list[tuple[tuple[str, ...], Any]] = []
    for key, value in tree.items():
        out.extend(_leaves(value, prefix + (str(key),)))
    return out


# ==================== payload：注册表 ====================

def _file_payload(info: Any) -> dict:
    return {
        "name": info.name,
        # ConfigFile 是 str 枚举：取 .value 才是 "ini" / "json" 这种短名。
        "backend": _jsonable(getattr(info.backend, "value", info.backend)),
        "file_path": info.file_path,
        "autosave": info.autosave,
        "debounce": info.debounce,
        "order": info.order,
        "optional": info.optional,
        "loaded": info.loaded,
        "resolved_path": (
            None if info.resolved_path is None else str(info.resolved_path)
        ),
    }


def _field_payload(field_info: Any, *, owner: str | None) -> dict:
    """一个 ``FieldInfo``；``path`` 是完整 ``field_path``（长度任意）。

    展示元数据原样搬运（**不做「字段 → 组」映射**：映射表就是漂移源）：

    - ``group``：``list[str] | None``；``None`` = 没写，渲染侧按
      ``path[:-1]`` 回落（空列表 = 显式「根组」，**不回退**）；
    - ``visibility``：``auto`` / ``common`` / ``advanced`` / ``hidden``；
    - ``order``：纯排序轴（降序），负数合法。

    ``getattr`` 是为了兼容**替代注册表实现**（``container["config_registry"]``
    可以换成不含这些字段的 ``DeclarationSource``）：缺了就当「没写」。
    """
    default = field_info.default
    group = getattr(field_info, "group", None)
    return {
        "path": list(field_info.path),
        "type": _type_name(field_info.type),
        "has_default": field_info.has_default,
        "default": _jsonable(default) if field_info.has_default else None,
        "label": _label(field_info.label),
        "description": _label(field_info.description),
        "validators": [
            getattr(v, "__name__", repr(v)) for v in field_info.validators
        ],
        "group": None if group is None else list(group),
        "visibility": getattr(field_info, "visibility", "auto"),
        "order": getattr(field_info, "order", 0),
        "owner": owner,
    }


def _display_fields(fields: list[dict]) -> tuple[list[dict], list[dict]]:
    """把字段分成「渲染的」与「``hidden`` 的」，并按 ``order`` **降序**排好。

    ``order`` 是纯排序轴（大者在前、负数合法），`sorted` 是稳定排序，因此
    同 ``order`` 的字段保持声明顺序。``visibility="hidden"`` 只是**不渲染**：
    它的值、校验、``get`` / ``set`` 全部照常，所以这里只影响文本输出，不影响
    ``_field_payload`` 给出的数据（``--json`` 里 hidden 字段一个不少）。
    """
    shown: list[dict] = []
    hidden: list[dict] = []
    for item in fields:
        (hidden if item.get("visibility") == "hidden" else shown).append(item)
    shown.sort(key=lambda item: item.get("order", 0), reverse=True)
    return shown, hidden


def _registry_payload(registry_module: Any) -> dict:
    files = [_file_payload(f) for f in registry_module.registered_files()]
    declarations = []
    for info in registry_module.declarations():
        fields = [
            _field_payload(field_info, owner=info.file)
            for field_info in info.fields
        ]
        declarations.append({
            # ``ClassInfo.path`` 是**字段前缀**（长度任意），不是 section。
            "path_prefix": list(info.path),
            "class": f"{info.cls.__module__}.{info.cls.__qualname__}",
            "file": info.file,
            "order": info.order,
            "fields": fields,
        })
    return {
        "module": getattr(registry_module, "__name__", repr(registry_module)),
        "files": files,
        "declarations": declarations,
    }


def _render_registry(registry_module: Any) -> str:
    payload = _registry_payload(registry_module)
    out = [f"配置注册表: {payload['module']}"]

    files = payload["files"]
    out.append("")
    out.append(f"文件 ({len(files)}):")
    if not files:
        out.append("  (无；registry_config() 还没跑)")
    for f in files:
        flags = []
        if f["optional"]:
            flags.append("optional")
        if f["loaded"]:
            flags.append("loaded")
        tail = f"  [{', '.join(flags)}]" if flags else ""
        out.append(
            f"  {f['name']:<8}{str(f['backend']):<5}{f['file_path']:<16} "
            f"autosave={f['autosave']} order={f['order']}{tail}"
        )
        if f["resolved_path"]:
            out.append(f"  {'':<8}resolved: {f['resolved_path']}")

    declarations = payload["declarations"]
    out.append("")
    out.append(f"声明 ({len(declarations)}):")
    if not declarations:
        out.append("  (无；@configclass 还没登记任何字段前缀)")
    for d in declarations:
        prefix = "/".join(d["path_prefix"]) or "(无前缀)"
        out.append(
            f"  [{d['file']}] {prefix}  ({d['class']}, order={d['order']})"
        )
        if not d["fields"]:
            out.append("    字段: (无)")
            continue
        shown, hidden = _display_fields(d["fields"])
        out.append(f"    字段 ({len(shown)}"
                   + (f" + {len(hidden)} hidden" if hidden else "")
                   + "):")
        for fld in shown:
            name = "/".join(fld["path"]) or "(空)"
            bits = [fld["type"] or "Any"]
            if fld["has_default"]:
                bits.append(f"默认={fld['default']!r}")
            if fld["validators"]:
                bits.append(f"校验={', '.join(fld['validators'])}")
            if fld["group"] is not None:
                # ``None`` = 没写（渲染侧按 path 前缀回落），显式空列表才是根组。
                bits.append(f"组={'/'.join(fld['group']) or '(根)'}")
            if fld["visibility"] not in (None, "auto"):
                bits.append(f"可见={fld['visibility']}")
            if fld["order"]:
                bits.append(f"排序={fld['order']}")
            if fld["label"]:
                bits.append(fld["label"])
            if fld["description"]:
                bits.append(fld["description"])
            default_owner = "" if fld["owner"] in (None, d["file"]) else (
                f" (归属 {fld['owner']})"
            )
            out.append(f"      {name:<24}{'  '.join(bits)}{default_owner}".rstrip())
        if hidden:
            # hidden 只是不渲染：值 / 校验 / get / set 全都还在。
            out.append(
                f"      （另有 {len(hidden)} 个 visibility=\"hidden\" 的字段不渲染；"
                f"--json 里完整可见）"
            )
    return "\n".join(out)


# ==================== payload：配置器实例 ====================

def _info_payload(config: Any, *, include_values: bool) -> dict:
    files = []
    for info in config.files():
        files.append({
            "name": info.name,
            "file_path": info.file_path,
            "order": info.order,
            "optional": info.optional,
            "loaded": info.loaded,
            "resolved_path": (
                None if info.resolved_path is None else str(info.resolved_path)
            ),
        })
    payload = {
        "class": f"{type(config).__module__}.{type(config).__qualname__}",
        "repr": repr(config),
        "base_dir": None if config.base_dir is None else str(config.base_dir),
        "files": files,
        "classes": [
            "/".join(info.path) for info in config.classes()
        ],
        "dirty": list(config.dirty),
        # 键空间是 NodeKey：条目数由运行期直接给（没有 2 层假设可数）。
        "keys": config.key_count(),
    }
    if include_values:
        payload["values"] = _jsonable(config.values())
    return payload


def _render_info(config: Any, *, include_values: bool) -> str:
    payload = _info_payload(config, include_values=include_values)
    out = [
        f"配置器: {payload['class']}",
        f"  base_dir : {payload['base_dir']}",
        f"  files    : {len(payload['files'])}",
    ]
    for f in payload["files"]:
        state = "loaded" if f["loaded"] else "not-loaded"
        if f["optional"]:
            state += ", optional"
        out.append(
            f"    {f['name']:<8}{f['file_path']:<18}order={f['order']:<4}{state}"
        )
        if f["resolved_path"]:
            out.append(f"    {'':<8}resolved: {f['resolved_path']}")
    out.append(f"  classes  : {len(payload['classes'])}"
               + (f" ({', '.join(payload['classes'])})"
                  if payload["classes"] else ""))
    out.append(f"  keys     : {payload['keys']}")
    out.append(f"  dirty    : {', '.join(payload['dirty']) or '(无)'}")

    if include_values:
        values = payload.get("values") or {}
        out.append("  values   :")
        if not values:
            out.append("    (空)")
        for file, tree in sorted(values.items()):
            out.append(f"    [{file}]")
            leaves = _leaves(tree)
            if not leaves:
                out.append("      (空)")
            for path, value in sorted(leaves):
                out.append(f"      {'/'.join(path)} = {value!r}")
    else:
        out.append("  values   : (加 --values 展开 typed 值快照)")
    return "\n".join(out)


# ==================== payload：单个配置项 ====================

def _node_payload(
        config: Any,
        node: tuple[str, ...],
        value: Any = None,
        *,
        has_value: bool = True,
) -> dict:
    """一个配置项的完整描述（``config.get`` / ``config.keys`` 共用）。

    ``node`` 是 ``NodeKey = (file,) + field_path``；``key`` 是展示形态
    ``"main.core.port"``，能原样喂回 ``Configue.find_node()``。
    """
    declared = None
    try:
        declared = config.converter_of(node)
    except Exception:  # noqa: BLE001  类型内省失败不该让命令失败
        declared = None
    return {
        "key": ".".join(node),
        "file": node[0] if node else None,
        "path": list(node[1:]),
        "type": _type_name(declared),
        "has_value": has_value,
        "value": _jsonable(value) if has_value else None,
    }


def _render_node(item: dict) -> str:
    """单行：``main.core.port  [int] = 8000``。"""
    value = repr(item["value"]) if item["has_value"] else "(未设值)"
    return f"{item['key']}  [{item['type'] or 'Any'}] = {value}"


# ==================== payload：配置项键 ====================

def _keys_payload(config: Any, *, include_unset: bool) -> dict:
    items: list[dict] = []
    for key in config.keys(include_unset=include_unset):
        node = config.find_node(key)
        has_value = node in config
        items.append(_node_payload(
            config,
            node,
            config.get(node) if has_value else None,
            has_value=has_value,
        ))
    return {"count": len(items), "keys": items}


def _render_keys(config: Any, *, include_unset: bool) -> str:
    payload = _keys_payload(config, include_unset=include_unset)
    items = payload["keys"]
    out = [f"配置项键 ({payload['count']}"
           + (", 含未设值" if include_unset else "")
           + "):"]
    if not items:
        out.append("  (无；配置文件里没有可读的键)")
    width = max((len(item["key"]) for item in items), default=0)
    for item in items:
        type_name = item["type"] or "Any"
        value = repr(item["value"]) if item["has_value"] else "(未设值)"
        out.append(f"  {item['key']:<{width}}  {type_name:<14}= {value}")
    if items:
        out += ["", "提示: 用 ``config get <键>`` 取单个配置项的值。"]
    return "\n".join(out)


# ==================== 命令实现 ====================

def _no_args(name: str, args: list) -> None:
    """除 ``config.get`` 外，位置参数一律是误用。"""
    if args:
        raise UnknownCommand(f"{_DOMAIN}.{name} {' '.join(map(str, args))}")


def _single_arg(name: str, args: list) -> str:
    """``config.get`` 的入参：恰好一个键。"""
    if not args:
        raise BadRequest(
            f"{_DOMAIN}.{name} needs a config key, e.g. "
            f"`{_DOMAIN}.{name} main.core.port`; run `{_DOMAIN}.keys` to list them"
        )
    if len(args) > 1:
        raise UnknownCommand(
            f"{_DOMAIN}.{name} {' '.join(map(str, args))}"
        )
    return str(args[0])


def _cmd_registry(container: Container, args: list, kwargs: dict) -> Any:
    _no_args("registry", args)
    registry_module = _registry_module(container)
    if _flag(kwargs, "json"):
        return _registry_payload(registry_module)
    return _render_registry(registry_module)


def _cmd_info(container: Container, args: list, kwargs: dict) -> Any:
    _no_args("info", args)
    config = _config(container)
    include_values = _flag(kwargs, "values")
    if _flag(kwargs, "json"):
        return _info_payload(config, include_values=include_values)
    return _render_info(config, include_values=include_values)


def _cmd_keys(container: Container, args: list, kwargs: dict) -> Any:
    _no_args("keys", args)
    config = _config(container)
    include_unset = _flag(kwargs, "all")
    if _flag(kwargs, "json"):
        return _keys_payload(config, include_unset=include_unset)
    return _render_keys(config, include_unset=include_unset)


def _cmd_get(container: Container, args: list, kwargs: dict) -> Any:
    config = _config(container)
    spec = _single_arg("get", args)

    # 配置层的「没有这个键 / 键有歧义」都是调用方的用法问题（退出码 64），
    # 不是软件故障：翻成 ``BadRequest``，别落到 ``CommandFailed``。
    from albuswall1.configue import ConfigError  # noqa: PLC0415  命令期才需要

    try:
        node = config.find_node(spec)
        has_value = node in config
        value = config.get(node) if has_value else None
    except ConfigError as exc:
        raise BadRequest(str(exc)) from exc

    item = _node_payload(config, node, value, has_value=has_value)
    if _flag(kwargs, "json"):
        return item
    return _render_node(item)


def _render_usage() -> str:
    lines = [
        f"用法: albuswall1 {_DOMAIN} <子命令> [位置参数] [--json]",
        "",
        "子命令:",
    ]
    for name, help_ in _HELP.items():
        lines.append(f"  {name:<10}{help_}")
    lines += [
        "",
        f"提示: 也可以直接写成 ``albuswall1 {_DOMAIN}.<子命令>``；"
        f"``config get <键>`` 的键见 ``config keys``。",
    ]
    return "\n".join(lines)


# ==================== setup ====================

def setup(registry: CommandRegistry, container: Container) -> None:
    """注册 ``config.*`` 自省命令（``freeze()`` 之前调用恰好一次）。

    容器只被保存，不在装配期解析任何依赖（见模块 docstring）。
    """
    _SUBCOMMANDS.clear()
    _SUBCOMMANDS.update({
        "registry": _cmd_registry,
        "info": _cmd_info,
        "keys": _cmd_keys,
        "get": _cmd_get,
    })

    def make_handler(name: str, func) -> Any:
        """``config.<sub>`` 的 handler：唯一一份入参校验。

        位置参数与开关原样转交实现（``args`` 只放位置参数，``kwargs`` 只放
        开关）；各命令自己的「要几个位置参数」判定在 ``_no_args`` /
        ``_single_arg`` 里，只有一份。``config <sub>`` 的转发也走这里，所以
        两种写法对多余参数的判定完全一致。
        """

        def handler(args: list, kwargs: dict) -> Any:
            return func(container, list(args), dict(kwargs))

        return handler

    handlers = {
        name: make_handler(name, func) for name, func in _SUBCOMMANDS.items()
    }

    for name, handler in handlers.items():
        registry.register(Command(
            path=f"{_DOMAIN}.{name}",
            func=handler,
            help=_HELP[name],
            pass_raw=True,
        ))

    # 裸 ``config``：列出子命令；带一个已知子命令名时转发（CLI 客户端只把
    # ``argv[0]`` 当 method，``albuswall1 config registry`` 因此需要一个入口）。
    def namespace(args: list, kwargs: dict) -> Any:
        if not args:
            return _render_usage()
        sub = str(args[0])
        handler = handlers.get(sub)
        if handler is None:
            raise UnknownCommand(f"{_DOMAIN} {sub}")
        # 只摘掉子命令 token，其余（含开关）原样交给**同一个** handler：
        # 校验因此只有一份，``config registry x`` 与 ``config.registry x``
        # 的行为不会再分叉。
        return handler(list(args[1:]), kwargs)

    registry.register(Command(
        path=_DOMAIN,
        func=namespace,
        help=_NAMESPACE_HELP,
        pass_raw=True,
    ))
