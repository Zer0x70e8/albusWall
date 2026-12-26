#
"""源域命令：``source.*``（读观测 + 写命令 + 手动挂载 / 刷新）。

线程语义（本层**不做任何线程处理**）
-----------------------------------
handler 跑在 IPC 工作线程（``ipc-conn``）；需要主线程属主状态的写操作由服务
的写入口自己搬回主线程（``service/main_loop_service.py``）。所以：

* ``create`` / ``update`` / ``delete`` / ``enable`` / ``disable`` 走
  ``SourceService`` —— 已带线程边界；
* ``trash`` / ``restore`` 走 ``SourceTrashService`` —— 同样已带边界
  （软删 / 恢复都会改跟踪集）；``purge`` 例外，它不碰状态层，线程无关；
* ``refresh`` / ``mount`` 走 ``SourceStateService`` —— 同样已带边界；
* ``tasks`` / ``scan`` / ``stop`` 走 ``SourceRuntime`` —— 它自己也带边界
  （任务表只允许主线程改）；
* ``list`` / ``get`` 是纯仓储读，**不平移**（读命令不该陪写命令排队）。

异常同样不在这里包：服务抛的 ``SourceError`` 家族由
``cli/dispatch_errors.py`` 统一翻译成带 ``code`` / ``exit_code``
的 ``DispatchError``。参数级的错用 ``_params.as_*`` 抛 ``BadRequest``。

依赖纪律：只 ``container.require`` 四个 **service**，不碰 repo / DTO 之外的
基础设施（见 ``handlers/_protocol.py``）。
"""

from __future__ import annotations

import dataclasses
from collections.abc import Iterable
from enum import Enum
from pathlib import Path
from typing import Any, Optional

from ..command import CommandRegistry
from ..command.exceptions import BadRequest
from albuswall.common.enums import FileTypeCheckMode
from albuswall.core import Container
from albuswall.dto.import_ import AssetCreate
from albuswall.infrastructure.mount import list_attached_devices
from albuswall.dto.source.command import (
    IngestSourceCreate,
    IngestSourceForm,
    IngestSourceUpdate,
    form_from_source,
    dedupe_rules_from_text,
    import_rules_from_text,
    normalize_dedupe_rules,
    normalize_import_rules,
)
from albuswall.dto.source.query import IngestSource
from albuswall.service.importer.rules import (
    FIELD_SOURCE_TOKENS,
    ImportRuleSet,
)
from albuswall.service.source.errors import SourceNotFound

from ._namespace import register_namespace
from ._params import as_bool, as_int, flag, opt, pos

__all__: list[str] = []

#: 允许通过命令设置的文件类型检查方式（``NONE`` 是 Python 侧哨兵，不开放）。
_FILE_TYPE_CHECK_CHOICES = ("suffix", "magic", "off", "magic_lax")


# ==================== 序列化 / 入参收口 ====================

def _row(source: IngestSource, *, detailed: bool = True) -> dict[str, Any]:
    """``IngestSource`` → JSON-able dict。

    只做三件事：``dataclasses.asdict`` 摊平字段；把 ``FileTypeCheckMode``
    枚举转成它的值（枚举对象过不了 ``json.dumps``）；把 ``import_rules``
    收回成"一眼看得懂"的形态。``trigger_config`` 在 DTO 里已经是存储形态
    （JSON-able dict），不需要再处理。

    ``detailed=False``（列表命令）把 ``import_rules`` / ``dedupe_rules`` 换成
    条数：一条源的规则是几条嵌套 JSON，把整份拍进列表就是几十列宽的一张表，
    谁也读不了。想看规则内容用 ``source.get``（整份）、``source.rules``
    （导入规则的人话摘要）或 ``dedupe.rules <id>``（去重规则的人话摘要）。
    """
    data = dataclasses.asdict(source)
    mode = source.file_type_check
    data["file_type_check"] = mode.value if isinstance(mode, Enum) else None
    if not detailed:
        for key in ("import_rules", "dedupe_rules"):
            value = data.get(key)
            if isinstance(value, list):
                data[key] = len(value)
    return data


def _as_str_list(value: Any, *, field: str) -> list[str]:
    """``["png", "jpg"]`` / ``"png,jpg"`` → ``["png", "jpg"]``。

    CLI 传的是逗号分隔字符串，IPC / GUI 传的是数组；两种都接受，空值给空表
    （"不限制扩展名"是合法意图）。
    """
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        return [part.strip() for part in text.split(",") if part.strip()]
    if isinstance(value, Iterable):
        items: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise BadRequest(f"{field}: expected strings, got {item!r}")
            items.append(item)
        return items
    raise BadRequest(f"{field}: expected a list or comma-separated string")


def _as_optional_bool(value: Any, *, field: str) -> Optional[bool]:
    """PATCH 语义的布尔：``None`` = 不修改，其余按 ``as_bool`` 归一。"""
    if value is None:
        return None
    return as_bool(value, field=field)


def _device_trigger_config(enabled: bool) -> Optional[dict[str, Any]]:
    """``--device-trigger`` → 存储形态的 ``trigger_config``（``None`` = 不设）。"""
    if not enabled:
        return None
    return IngestSourceForm(device_trigger_enabled=True).to_trigger_config()


def _as_rules(
        value: Any,
        *,
        field: str = "import_rules",
        path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """``--import_rules`` / ``--dedupe_rules``（+-``_file``）→ 规则数组。

    三处输入合起来才是完整语义（与 ``file_types`` 的"两种形态都收"一致）：

    * ``value`` 是**文本**  —— 内联 JSON（``'[{"tags": ["x"]}]'``）：IPC / 直接
      调 handler 的人给的是这个形态；
    * ``value`` 是**对象**  —— 命令行给的是这个形态：argv 的取值先过
      ``ast.literal_eval``（见 ``cli/argv.py``），同一个内联 JSON 到 handler
      手里已经是 ``list`` / ``dict``；
    * ``path``   —— 从文件读 JSON（规则是多行 JSON，脚本里更好维护）。

    解析与形状校验都交给 ``dto.source.command`` 的对应入口：写路径不静默降级
    —— 坏 JSON / 不是数组 / 元素不是对象一律 ``BadRequest``（CLI 的错用出口），
    不把用户的规则吞掉。
    """
    if value is not None and path is not None:
        raise BadRequest(f"{field}: give either inline JSON or a file, not both")

    if path is not None:
        try:
            value = Path(str(path)).expanduser().read_text(encoding="utf-8")
        except OSError as exc:
            raise BadRequest(f"{field}: cannot read {path!r}: {exc}") from exc

    if value is None:
        return []
    dedupe = field == "dedupe_rules"
    try:
        if isinstance(value, str):
            return (dedupe_rules_from_text if dedupe
                    else import_rules_from_text)(value)
        # 已经不是文本（argv 解出来的 list / dict / 数字…）：按对象校验，
        # 口径与上面那条文本入口完全一致，只是不必再 json.loads 一次。
        return (normalize_dedupe_rules if dedupe
                else normalize_import_rules)(value)
    except ValueError as exc:
        raise BadRequest(f"{field}: {exc}") from exc


def _as_import_rules(
        value: Any,
        *,
        field: str = "import_rules",
        path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """``import_rules`` 那一列的入口（``_as_rules`` 的具名转发）。"""
    return _as_rules(value, field=field, path=path)


def _as_dedupe_rules(
        value: Any,
        *,
        path: Optional[str] = None,
) -> list[dict[str, Any]]:
    """``dedupe_rules`` 那一列的入口（``_as_rules`` 的具名转发）。"""
    return _as_rules(value, field="dedupe_rules", path=path)


def _as_file_type_check(value: Any) -> Optional[FileTypeCheckMode]:
    """``"suffix"`` / ``"magic"`` … → 枚举；``None`` = 不修改。"""
    if value is None:
        return None
    if isinstance(value, FileTypeCheckMode):
        return value
    text = str(value).strip().lower()
    if text not in _FILE_TYPE_CHECK_CHOICES:
        raise BadRequest(
            f"file_type_check: {value!r} not in {_FILE_TYPE_CHECK_CHOICES!r}"
        )
    return FileTypeCheckMode(text)


# ==================== 导入规则：字段参考（``source.rules-help``） ====================

#: ``match`` 三个键的取值格式（语义见 ``service/importer/rules.py``）。
_MATCH_FIELD_HELP: dict[str, dict[str, str]] = {
    "parent_dirs": {
        "type": "list[str]",
        "format": "glob，相对 source_path 的**父目录**；任一祖先目录命中即算命中"
                  "（写 'walls' 覆盖 walls/ 及其全部子目录）",
        "example": '["walls", "hyprland/*"]',
    },
    "names": {
        "type": "list[str]",
        "format": "glob，文件的**逻辑名**（去掉最后一段尾缀：a.b.png → a.b），"
                  "区分大小写",
        "example": '["catppuccin-*", "screenshot.*"]',
    },
    "suffixes": {
        "type": "list[str]",
        "format": "尾缀，带不带前导点都行，大小写不敏感；多段尾缀可写复合形式",
        "example": '[".png", "jpg", ".tar.gz"]',
    },
}

#: ``set`` 里那几个"值不是普通字符串"的列的补充说明（键是 ``AssetCreate`` 列名）。
_SET_FIELD_NOTES: dict[str, str] = {
    "uuid": "UUID 字符串。改了就等于换一条记录（重复判定跟着走），一般别动",
    "file_path": "相对 source_path 的 POSIX 路径；改了重复判定跟着走",
    "source_id": "整数；0 = 手动导入的虚拟根",
    "thumb_path": "缩略图**主目录**的绝对路径；null = 还没生成",
    "thumb_small_path": "相对 thumb_path 的路径（如 s.png）；null = 还没有",
    "thumb_medium_path": "相对 thumb_path 的路径；null = 还没有",
    "thumb_large_path": "相对 thumb_path 的路径；null = 还没有",
    "original_name": "字符串，展示用的原名（通常就是文件名）",
    "mime_type": "字符串，如 image/png；资产类型的**唯一**口径：能不能出缩略图 / 能不能在界面上预览 / 画什么占位都按它查（见 service.media 的 MediaTypeService）。改错了会直接决定这条资产在界面上的表现",
    "file_hash": "字符串，sha256 十六进制",
    "file_size": "整数，字节",
    "width": "整数，像素",
    "height": "整数，像素",
    "taken_at": "ISO-8601 字符串（如 2024-05-01T10:00:00）；null = 未知",
    "city": "字符串；null = 清空",
    "exif_json": "JSON **字符串**（不是对象）：'{\"Make\": \"FUJIFILM\"}'",
    "is_favorite": "整数 0/1（未来做星级）",
    "is_deleted": "布尔；true = 这条资产落库就是软删态",
    "deleted_at": "ISO-8601 字符串；只有 is_deleted=true 时才有意义",
}


def _set_fields_help() -> dict[str, dict[str, str]]:
    """``set`` 可以写哪些列 —— 直接从 ``AssetCreate`` 派生，永不与 DTO 漂移。"""
    columns = {field.name: field for field in dataclasses.fields(AssetCreate)}
    help_map: dict[str, dict[str, str]] = {}
    for name in AssetCreate.COLUMNS:
        declared = columns.get(name)
        annotation = str(getattr(declared, "type", "")) if declared else ""
        entry = {"type": annotation or "any"}
        note = _SET_FIELD_NOTES.get(name)
        if note:
            entry["format"] = note
        help_map[name] = entry
    return help_map


def _import_rules_help() -> dict[str, Any]:
    """导入规则的完整字段参考（``source.rules-help`` 的返回值）。"""
    return {
        "stored_in": "ingest_source.import_rules（JSON 数组，每个元素是一条规则）",
        "how_to_write": (
            "source.create --import_rules '<json>' / --import_rules_file <path>；"
            "source.update <id> --import_rules '<json>'（整份替换，[] = 清空）"
        ),
        "apply_when": (
            "导入 worker 落库**前**按数组顺序应用（见 service/importer/rules.py）；"
            "规则只在启动时读一次，改完用 import.reload-rules 让快照重读"
            "（装配层也把 source_changed 接到了同一个方法）"
        ),
        "rule": {
            "name": {"type": "str", "optional": True,
                     "format": "只用于日志 / 排错，不参与匹配"},
            "match": {
                "type": "object", "optional": True,
                "format": "触发条件；缺省 = 命中该源全部资产。"
                          "三个键之间是 AND，一个键内的多个模式之间是 OR",
                "keys": _MATCH_FIELD_HELP,
            },
            "set": {
                "type": "object", "optional": True,
                "format": "入库前**改写资产字段**（键必须是下面这些 assets 列名；"
                          "认不出的键在解析期丢弃并记日志）。值是**字面量** ——"
                          "要从文件路径取值请用 set_from",
                "keys": _set_fields_help(),
            },
            "set_from": {
                "type": "object", "optional": True,
                "format": "入库前改写资产字段，但值**从这条资产的路径取**："
                          "键是 assets 列名，值是下面的取值来源。"
                          "取不到的列不写（该列保持原值）；"
                          "同一列同时出现在 set 里时 set（字面量）胜出。"
                          "例：按文件夹日期归档 → "
                          '\'{"set_from": {"taken_at": "parent_date"}}\'；'
                          "这比自动兜底强：自动兜底只在文件自己读不到时间时"
                          "才用目录日期，规则是显式覆盖",
                "keys": {
                    token: {"type": "str", "format": description}
                    for token, description in FIELD_SOURCE_TOKENS.items()
                },
            },
            "albums": {
                "type": "list[str]", "optional": True,
                "format": "入库后加入相簿，按**标题**；相簿不存在就建。"
                          "同名相簿合法，命中取现有第一张",
                "example": '["Wallpapers", "2024"]',
            },
            "tags": {
                "type": "list[str]", "optional": True,
                "format": "入库后打标签，按 parent/child **路径**；每一段不存在就建",
                "example": '["wallpaper", "source/hyprland"]',
            },
        },
        "examples": [
            {
                "name": "hyprland-wallpapers",
                "match": {"parent_dirs": ["walls"], "suffixes": [".png", ".jpg"]},
                "set": {"city": "Shanghai"},
                "albums": ["Wallpapers"],
                "tags": ["wallpaper", "source/hyprland"],
            },
            {
                "match": {"names": ["catppuccin-*"]},
                "albums": ["Catppuccin"],
                "tags": ["palette/catppuccin"],
            },
            {
                "name": "date-from-folder",
                "set_from": {"taken_at": "parent_date"},
            },
            {"set": {"is_favorite": 1}},          # 无 match = 该源全部资产
        ],
        "inspect": "source.rules <id> 查看某个源当前生效的规则（含人话摘要）",
    }


# ==================== 装配 ====================

def setup(registry: CommandRegistry, container: Container) -> None:
    source_service = container.require("source_service")
    state_service = container.require("source_state_service")
    # ``source_runtime`` 同样是 service 层对象（service/source/runtime/service.py）：
    # 它持有扫描任务表，是运行控制命令的唯一入口。
    runtime = container.require("source_runtime")
    # 回收站三件套（trash / restore / purge）只认它：软删与恢复的线程边界、
    # 异步 purge 的调度都在服务内部，handler 只做参数收口。
    source_trash_service = container.require("source_trash_service")
    # 可用性门面只被 ``source.availability`` 用到：本域其余命令（含写路径）
    # 一行都不需要它，所以用 ``get`` 而不是 ``require`` —— 只装配源域的容器
    # （单测里那种）不该因为少了这个 key 就整域注册失败。
    availability = container.get("availability_service")

    # ---------------- 读取 ----------------

    @registry.command(
        "source.list",
        help_="列出所有导入源（含虚拟根 / 手动导入源，按 id 升序）",
        params=(),
    )
    def source_list() -> list[dict]:
        return [
            _row(source, detailed=False)
            for source in source_service.list_sources()
        ]

    @registry.command(
        "source.get",
        help_="查看单个导入源（不存在时返回 null）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_get(source_id: int) -> Optional[dict]:
        source_id = as_int(source_id, field="source_id", minimum=0)
        source = source_service.get_source(source_id)
        return None if source is None else _row(source)

    # ---------------- 写入（服务侧已回主线程） ----------------

    @registry.command(
        "source.create",
        help_="新建导入源，返回新 id",
        params=(
            pos("title", help="显示名"),
            pos("source_path", help="源目录（空串会被拒绝）"),
            opt("description", default=None, help="备注"),
            opt("device", default=None,
                help="设备标识（UUID=… / /dev/sda1 / Z: / //server/share）"),
            opt("mount_point", default=None,
                help="该设备在本机的挂载点（设备源的 source_path 位于其下）"),
            opt("fs_type", default=None,
                help="文件系统类型（ntfs / ext4 / …）；省略 = 由系统探测"),
            opt("mount_options", default=None,
                help="附加挂载参数（如 uid=1000,gid=1000,utf8）"),
            opt("file_types", default=None,
                help="文件后缀白名单，逗号分隔（如 png,jpg）；空 = 不限制"),
            opt("import_rules", default=None,
                help="导入规则：JSON 数组文本（触发条件 + 入库前处理，"
                     "见 media_library_schema.sql 的结构示例）"),
            opt("import_rules_file", default=None,
                help="同上，从文件读 JSON（规则通常是多行 JSON）"),
            opt("dedupe_rules", default=None,
                help="去重规则：JSON 数组文本（触发条件 + 是否参与 / 打什么标签，"
                     "见 media_library_schema.sql 与 dedupe.rules-help）"),
            opt("dedupe_rules_file", default=None,
                help="同上，从文件读 JSON"),
            flag("auto_mount", help="设备插入时自动挂载"),
            flag("device_trigger",
                 help="设备插入即触发（配合 --device / --auto-mount / "
                      "--mount-point 使用）"),
            flag("subfolder_recursion",
                 help="递归扫描子目录（默认关：只看源目录下的文件）"),
            opt("subfolder_recursion_depth", default=None, type=int,
                help="递归深度（源目录 = 0；省略 = 开了递归就不限）"),
            flag("disabled", help="建好后先禁用"),
        ),
    )
    def source_create(
            title: str,
            source_path: str,
            description: Optional[str] = None,
            device: Optional[str] = None,
            mount_point: Optional[str] = None,
            fs_type: Optional[str] = None,
            mount_options: Optional[str] = None,
            file_types: Any = None,
            import_rules: Any = None,
            import_rules_file: Optional[str] = None,
            dedupe_rules: Any = None,
            dedupe_rules_file: Optional[str] = None,
            auto_mount: bool = False,
            device_trigger: bool = False,
            subfolder_recursion: bool = False,
            subfolder_recursion_depth: Optional[int] = None,
            disabled: bool = False,
    ) -> dict:
        new_id = source_service.create(IngestSourceCreate(
            title=title,
            source_path=source_path,
            description=description,
            device=device,
            mount_point=mount_point,
            fs_type=fs_type,
            mount_options=mount_options,
            auto_mount=bool(auto_mount),
            file_types=_as_str_list(file_types, field="file_types"),
            import_rules=_as_import_rules(
                import_rules,
                field="import_rules",
                path=import_rules_file,
            ),
            dedupe_rules=_as_dedupe_rules(
                dedupe_rules, path=dedupe_rules_file,
            ),
            trigger_config=_device_trigger_config(bool(device_trigger)),
            subfolder_recursion=bool(subfolder_recursion),
            subfolder_recursion_depth=(
                None if subfolder_recursion_depth is None
                else as_int(subfolder_recursion_depth,
                            field="subfolder_recursion_depth", minimum=0)
            ),
            disabled=bool(disabled),
        ))
        return {"id": new_id}

    @registry.command(
        "source.update",
        help_="局部更新导入源（只改传入的字段）",
        params=(
            pos("source_id", type=int, help="导入源 id"),
            opt("title", default=None, help="显示名"),
            opt("description", default=None, help="备注"),
            opt("source_path", default=None, help="源目录"),
            opt("device", default=None, help="设备标识（空串 = 清空）"),
            opt("mount_point", default=None, help="挂载点（空串 = 清空）"),
            opt("fs_type", default=None, help="文件系统类型（空串 = 系统探测）"),
            opt("mount_options", default=None, help="附加挂载参数（空串 = 默认）"),
            opt("file_types", default=None,
                help="文件后缀白名单，逗号分隔；空串 = 清空白名单"),
            opt("file_type_check", default=None,
                help="文件类型检查方式：" + " / ".join(_FILE_TYPE_CHECK_CHOICES)),
            opt("import_rules", default=None,
                help="导入规则（JSON 数组文本，整份替换）；空串 / [] = 清空"),
            opt("import_rules_file", default=None,
                help="同上，从文件读 JSON"),
            opt("dedupe_rules", default=None,
                help="去重规则（JSON 数组文本，整份替换）；空串 / [] = 清空"),
            opt("dedupe_rules_file", default=None,
                help="同上，从文件读 JSON"),
            opt("auto_mount", default=None, help="是否自动挂载（true / false）"),
            opt("subfolder_recursion", default=None,
                help="是否递归扫描子目录（true / false）"),
            opt("subfolder_recursion_depth", default=None,
                help="递归深度（源目录 = 0；空串 = 不限）"),
            opt("device_trigger", default=None,
                help="是否在设备插入时触发（true / false）"),
        ),
    )
    def source_update(
            source_id: int,
            title: Optional[str] = None,
            description: Optional[str] = None,
            source_path: Optional[str] = None,
            device: Optional[str] = None,
            mount_point: Optional[str] = None,
            fs_type: Optional[str] = None,
            mount_options: Optional[str] = None,
            file_types: Any = None,
            file_type_check: Any = None,
            import_rules: Any = None,
            import_rules_file: Optional[str] = None,
            dedupe_rules: Any = None,
            dedupe_rules_file: Optional[str] = None,
            auto_mount: Any = None,
            subfolder_recursion: Any = None,
            subfolder_recursion_depth: Any = None,
            device_trigger: Any = None,
    ) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)

        # PATCH 语义：没传的字段保持 ``UNSET``（= 不改）；显式传 None 才是置空。
        # ``opt`` 的默认值就是 None，所以这里"None = 不传"是唯一可行的映射。
        patch: dict[str, Any] = {}
        for name, value in (
            ("title", title),
            ("description", description),
            ("source_path", source_path),
            ("device", device),
            ("mount_point", mount_point),
            ("fs_type", fs_type),
            ("mount_options", mount_options),
        ):
            if value is not None:
                patch[name] = value
        if file_types is not None:
            patch["file_types"] = _as_str_list(file_types, field="file_types")
        mode = _as_file_type_check(file_type_check)
        if mode is not None:
            patch["file_type_check"] = mode
        # 规则是"整份替换"语义：给了就写（空串 / [] 表示清空），没给就不动。
        if import_rules is not None or import_rules_file is not None:
            patch["import_rules"] = _as_import_rules(
                import_rules,
                field="import_rules",
                path=import_rules_file,
            )
        if dedupe_rules is not None or dedupe_rules_file is not None:
            patch["dedupe_rules"] = _as_dedupe_rules(
                dedupe_rules, path=dedupe_rules_file,
            )
        auto = _as_optional_bool(auto_mount, field="auto_mount")
        if auto is not None:
            patch["auto_mount"] = auto
        recursion = _as_optional_bool(
            subfolder_recursion, field="subfolder_recursion")
        if recursion is not None:
            patch["subfolder_recursion"] = recursion
        if subfolder_recursion_depth is not None:
            # 空串 = 不限（置 NULL），数字 = 往下几层。数字之外的字面量由
            # ``as_int`` 报 ``BadRequest``（它就是要显式表态，不做隐式转换）。
            if isinstance(subfolder_recursion_depth, str) and not (
                    subfolder_recursion_depth.strip()):
                patch["subfolder_recursion_depth"] = None
            else:
                patch["subfolder_recursion_depth"] = as_int(
                    subfolder_recursion_depth,
                    field="subfolder_recursion_depth", minimum=0,
                )

        device_trigger_flag = _as_optional_bool(
            device_trigger, field="device_trigger")
        if device_trigger_flag is not None:
            current = source_service.get_source(source_id)
            if current is None:
                raise SourceNotFound(source_id)
            form = form_from_source(current)
            form.device_trigger_enabled = device_trigger_flag
            patch["trigger_config"] = form.to_trigger_config()

        if not patch:
            raise BadRequest("source.update: nothing to update")

        source_service.update(source_id, IngestSourceUpdate(**patch))
        return {"id": source_id, "changed": sorted(patch)}

    @registry.command(
        "source.enable",
        help_="启用导入源（幂等）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_enable(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        source_service.enable(source_id)
        return {"id": source_id, "enabled": True}

    @registry.command(
        "source.disable",
        help_="禁用导入源（幂等；DB 行保留）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_disable(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        source_service.disable(source_id)
        return {"id": source_id, "enabled": False}

    @registry.command(
        "source.delete",
        help_="立即永久删除导入源（仅限不含资产的源；进回收站请用 source.trash）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_delete(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        source_service.delete(source_id)
        return {"id": source_id, "deleted": True}

    # ---------------- 回收站（软删 / 恢复 / 立即 purge） ----------------
    # 与 ``source.delete`` 的分工是本域唯一容易搞混的地方，两者语义不同：
    #
    #   source.delete  → 立刻物理删（要求源里没有资产，否则 SourceDeleteFailed）
    #   source.trash   → 软删；源立刻从列表 / 跟踪集消失，DB 行留到 debounce
    #                    之后由 Reconciler 异步 purge；期间可 source.restore 救回
    #
    # UI 的「删除」按钮走 source.trash（可撤销）；source.delete 留给「确定这个
    # 空源不要了」的场景（脚本 / 初始化）。

    @registry.command(
        "source.trash",
        help_="把导入源移进回收站（软删，可 source.restore 撤销）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_trash(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        # ``False`` = 已经是删除态 / 行不存在 —— 幂等，不报错。
        return {
            "id": source_id,
            "trashed": source_trash_service.delete_source(source_id),
        }

    @registry.command(
        "source.restore",
        help_="从回收站恢复导入源（已被 purge 的源救不回来）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_restore(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        return {
            "id": source_id,
            "restored": source_trash_service.restore_source(source_id),
        }

    @registry.command(
        "source.purge",
        help_="立即物理清除回收站里的源（跳过 debounce，不等待）",
        hidden=True,
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_purge(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        purge = source_trash_service.purge_source_now(source_id)
        return {
            "id": source_id,
            "purged": purge.purged,
            "asset_ids": list(purge.asset_ids),
            "asset_uuids": [str(u) for u in purge.asset_uuids],
        }

    # ---------------- 导入规则：字段参考 + 查看 ----------------

    @registry.command(
        "source.rules-help",
        help_="查看导入规则能写哪些字段、每种值的格式（含示例）",
        params=(
            opt("field", default=None,
                help="只看某个字段（如 match.parent_dirs / set.city / tags）"),
        ),
    )
    def source_rules_help(field: Optional[str] = None) -> dict[str, Any]:
        """导入规则的字段参考。

        规则是 ``ingest_source.import_rules`` 里的 JSON 数组，直接写库 / CLI
        都能改；这里把"能写什么、写成什么样"一次说清 —— ``set`` 的合法列名是
        从 ``AssetCreate.COLUMNS`` 现取的，所以 DTO 加列时这份帮助自动跟上。
        """
        reference = _import_rules_help()
        wanted = (field or "").strip()
        if not wanted:
            return reference
        # ``--field``：``match.parent_dirs`` / ``set.city`` / ``rule.set`` 都行
        # （``rule`` 的子键提到顶层与 ``stored_in`` 那些并列，少打一层前缀），
        # 让人能一路"缩小到某个字段"，不必在一大坨 JSON 里翻。
        node: Any = dict(reference)
        node.update(reference["rule"])
        for part in [item for item in wanted.split(".") if item]:
            if isinstance(node, dict) and part in node:
                node = node[part]
            elif isinstance(node, dict) and "keys" in node and isinstance(
                    node["keys"], dict) and part in node["keys"]:
                node = node["keys"][part]
            else:
                raise BadRequest(f"unknown field: {wanted!r} (try --field match)")
        return {"field": wanted, "detail": node}

    @registry.command(
        "source.rules",
        help_="查看某个源当前生效的导入规则（原文 + 人话摘要）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_rules(source_id: int) -> dict[str, Any]:
        """某个源的规则：原样返回，并附一份"条件 → 处理"摘要。

        摘要与源详情页列表用的是同一套文字（``ImportRule.describe_*``），所以
        命令行看到的和界面上看到的一致。
        """
        source_id = as_int(source_id, field="source_id", minimum=0)
        source = source_service.get_source(source_id)
        if source is None:
            raise SourceNotFound(source_id)
        rule_set = ImportRuleSet.from_json(source.import_rules)
        return {
            "source_id": source_id,
            "count": len(rule_set.rules),
            "rules": list(source.import_rules),
            "description": [
                {
                    "name": rule.name,
                    "conditions": rule.describe_conditions(),
                    "actions": rule.describe_actions(),
                }
                for rule in rule_set.rules
            ],
        }

    # ---------------- 运行时动作 ----------------

    @registry.command(
        "source.refresh",
        help_="重评估并重扫单个导入源（跟踪集与 DB 对齐后换 seq 重扫）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_refresh(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        state_service.refresh_source(source_id)
        return {"id": source_id, "refreshed": True}

    @registry.command(
        "source.devices",
        help_="列出当前可选的存储设备（写 source.device 时参考）",
        params=(),
    )
    def source_devices() -> list[dict]:
        return [device.as_dict() for device in list_attached_devices()]

    @registry.command(
        "source.availability",
        help_="查看每个导入源**此刻**的可用性（在线 / 拔盘 / 挂载失败 / 目录消失）",
        params=(
            opt("source_id", type=int, default=None,
                help="只看某个源（省略 = 全部）"),
            flag("refresh",
                 help="先强制重新判定一遍（盘在应用外被 umount 时用）"),
        ),
    )
    def source_availability(
            source_id: Optional[int] = None,
            refresh: bool = False,
    ) -> dict[str, Any]:
        """源可用性快照。

        与 ``source.list`` 的区别：那个读**配置**（``ingest_source`` 行），
        这个读**运行时事实**（设备在场 / 挂载 / 目录可读）。拔盘不会改任何
        一行配置，所以只有这里看得出来"它现在其实读不了"。

        口径提醒：只有环境性离线（拔盘 / 挂载失败 / 目录消失）会让资产从默认
        读路径消失；``disabled`` / ``invalid`` 会如实报告但**不隐藏**资产。
        """
        if availability is None:
            raise BadRequest(
                "availability service is not wired in this instance; "
                "source.availability needs the runtime availability layer")
        if refresh:
            availability.refresh()
        wanted = None if source_id is None else as_int(
            source_id, field="source_id", minimum=0)
        states = availability.source_states()
        rows = [
            {
                "source_id": sid,
                "availability": state.value,
                "online": bool(state.is_online),
                "hides_assets": bool(state.hides_assets),
            }
            for sid, state in sorted(states.items())
            if wanted is None or sid == wanted
        ]
        return {
            "summary": availability.summary(),
            "offline_sources": list(availability.offline_source_ids()),
            "offline_assets": availability.offline_asset_count(),
            "sources": rows,
        }

    @registry.command(
        "source.mount",
        help_="显式执行一次设备挂载（失败会报错，不是静默返回）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_mount(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        state_service.mount_source(source_id)
        return {"id": source_id, "mounted": True}

    # ---------------- 运行时：观测 + 控制 ----------------

    @registry.command(
        "source.tasks",
        help_="查看扫描任务状态（不给 source_id 则列出全部）",
        params=(
            opt("source_id", type=int, default=None,
                help="只看某个源（省略 = 全部）"),
        ),
    )
    def source_tasks(source_id: Optional[int] = None) -> list[dict]:
        if source_id is not None:
            source_id = as_int(source_id, field="source_id", minimum=0)
        return [
            dataclasses.asdict(snapshot)
            for snapshot in runtime.status(source_id)
        ]

    @registry.command(
        "source.scan",
        help_="强制启动一次扫描（不看跟踪集，立即换 seq 提交）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_scan(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        source = source_service.get_source(source_id)
        if source is None:
            raise SourceNotFound(source_id)
        seq = runtime.force_scan(source)
        # seq=None：runtime 未启动（装配早期 / 已 shutdown），如实回报。
        return {"id": source_id, "accepted": seq is not None, "seq": seq}

    @registry.command(
        "source.stop",
        help_="停止该源的扫描任务（不打断已在跑的扫描）",
        params=(pos("source_id", type=int, help="导入源 id"),),
    )
    def source_stop(source_id: int) -> dict:
        source_id = as_int(source_id, field="source_id", minimum=0)
        return {"id": source_id, "stopped": runtime.stop_scan(source_id)}

    # ---- 命名空间入口（与 ``task`` / 其余域同一形状）----
    # ``albuswall source create ...`` == ``albuswall source.create ...``。
    # 必须在叶子命令之后注册：用法清单与转发都读注册表。
    register_namespace(
        registry, "source",
        help_="导入源命令入口：源的读写与回收站（source <sub> ...）",
        hint="删除整条导入源用 source trash（进回收站）；"
             "删单张照片用 albuswall asset trash。",
    )
