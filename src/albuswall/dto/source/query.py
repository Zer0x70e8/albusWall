#
"""Ingest source 域 —— 查询侧 DTO（Query）。

归属见 ``dto/CONVENTIONS.md`` · DTO 归属与命名：

* 本模块只有读模型 ``IngestSource`` 与域内公开常量 ``MANUAL_SOURCE_ID``；
* 写模型在 ``dto/source/command.py``，事件与结果在 ``dto/source/events.py``；
* 本模块**不** import 上述两者（查询路径禁止引用 Command DTO）；
* 本模块只承载数据与纯函数式语义：不做 IO、不调用仓库、不做表单桥接
  （表单桥接在命令侧 ``dto/source/command.py``，见 ``form_from_source``）。

命令侧用法
----------
命令侧（导入 worker、``SourceService`` 跟踪集）会把同一个读模型当作**只读配置
快照**使用。为避免"看起来像读模型被写路径拥有"的误解，命令侧请用别名
:data:`IngestSourceSnapshot` 标注语义；二者是同一个类（别名，不是子类），
不产生第二套字段与 ``from_row``。
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any, Dict, Final, List, Optional, Self

from albuswall.common.enums import FileTypeCheckMode
from albuswall.utils.path import is_valid_device, is_valid_mount_point
from albuswall.utils.decode_json import (
    json_loads_dict,
    json_loads_dicts,
    json_loads_list,
)

from albuswall.dto.trigger import TriggerConfig
from albuswall.dto.utils import row_get, coerce_enum

MANUAL_SOURCE_ID: Final[int] = 0
"""虚拟根 / 手动导入源的固定主键。禁止删除、禁止自动同步。"""

__all__ = [
    "IngestSource",
    "IngestSourceSnapshot",
    "MANUAL_SOURCE_ID",
]


@dataclass
class IngestSource:
    """导入源的统一读模型（Query）。

    设计取舍
    --------
    原实现拆分为 ``IngestSourceSyncCandidate``（worker 用）与
    ``IngestSourceViewDTO``（UI 用）两个类，字段 80% 重叠，代价是：

    * 两份 ``from_row`` 必须手动保持同步；
    * 一条 ``ViewDTO.to_sync_candidate()`` 的降级转换路径；
    * 调用方必须清楚"我拿到的这一份带不带 title"。

    Python 的 dataclass 多带几个不读的字段零成本；合并为单一类型后
    ``worker._sources``、``repo.get_source_candidates()``、
    UI 的 ``list_sources()`` 看到的是同一种形状。

    归属说明
    --------
    * 查询路径：UI 列表 / 详情（``list_sources`` / ``get_source``）；
    * 命令路径："写前读"的只读配置快照（``get_sync_candidate`` 及其在
      ``SourceService`` 跟踪集里的副本），命令侧用 :data:`IngestSourceSnapshot`
      标注该用途。

    字段来源对应
    ------------
    * ``device`` / ``mount_point`` / ``fs_type`` / ``mount_options``
      = 设备源的四个配置字段（DB 列同名）。历史列 ``target_path`` 已彻底删除
      （它同时被当成"设备"和"挂载目标目录"，是 device/mount_point 分家的起因）；
      库里没有这一列，读路径也不做任何旧列兜底 —— 旧库由 ``Connector`` 按
      ``infrastructure/database/migrations`` 的更新脚本升到当前形态（升级会打印
      WARNING），库里的结构永远只有当前这一种；库比代码新则拒绝启动，见
      ``SchemaVersionError``。
    * ``title / description / tags / created_at / modified_at``
      = 原 ViewDTO 的展示字段；
    * 语义方法（``is_config_void`` / ``is_reachable`` / ``is_void`` /
      ``get_allowed_extensions``）来自 SyncCandidate；
    * 展示方法（``display_name`` / ``is_manual``）来自 ViewDTO。
    """

    # ---- identity ----
    id: int

    # ---- source 配置（同步逻辑需要）----
    source_path: str = ""
    #: 设备源的设备标识（``UUID=…`` / ``/dev/sda1`` / ``Z:`` / ``//server/share``）。
    #: 非设备源为 ``None``。**这是设备身份的唯一事实来源**：``trigger_config``
    #: 里的 ``device_trigger.target`` 只是读路径从本字段回填出来的运行时视图。
    device: Optional[str] = None
    #: 设备源在本机的挂载点（Linux/macOS 绝对目录，Windows 盘符）。
    mount_point: Optional[str] = None
    #: 可选文件系统类型（``ntfs`` / ``ext4`` / …）；``None`` = 让系统探测。
    fs_type: Optional[str] = None
    #: 可选挂载参数（``uid=1000,gid=1000,utf8``）；``None`` = 平台默认。
    mount_options: Optional[str] = None
    #: 设备接入时是否自动挂载（设备触发的主要用途）。
    auto_mount: bool = False
    file_type_check: FileTypeCheckMode = FileTypeCheckMode.SUFFIX
    file_types: List[str] = field(default_factory=list)
    #: 导入规则（存储形态：JSON 数组 → ``list[dict]``）。语义 / 匹配 / 动作
    #: 的实现只有一个地方：``service/importer/rules.py``；本 DTO 只承载原始行，
    #: 读路径解析失败降级为 ``[]``（脏数据不阻塞源读取）。
    #: 空列表 = 该源在导入期不做任何处理（默认值，与 schema DEFAULT 一致）。
    import_rules: List[Dict[str, Any]] = field(default_factory=list)
    #: 去重规则（存储形态：JSON 数组 → ``list[dict]``）。与 ``import_rules``
    #: 同一套条件组，动作为「是否参与去重 + 重复 / 保留各打哪些标签」。
    #: 语义实现只有一个地方：``service/dedupe/rules.py``。空列表 = 该源用默认
    #: 口径去重（不排除任何资产，标签用 ``__system__/duplicate`` / ``keep``）。
    dedupe_rules: List[Dict[str, Any]] = field(default_factory=list)
    subfolder_recursion: bool = False
    subfolder_recursion_depth: Optional[int] = None
    trigger_config: Optional[Dict[str, Any]] = None

    # ---- 用户显式禁用 ----
    # 与"环境不成立"正交：
    #   * disabled=True        → 用户主动禁用，语义上不可用；
    #   * is_config_void()     → 配置本身不成立（缺路径 / 缺设备 / 挂载点非法）；
    #   * is_reachable()       → 环境原因（目录暂时不存在：设备没插 / 没挂载）。
    # 三者任一为真，SourceService 都会把该源从跟踪集里剔除；区别在于
    # **配置错误永远不会自己好**（需要用户改配置），环境问题会在设备插上
    # / 挂载完成后自己变好 —— 状态层的挂载时机就建立在这个区分上。
    disabled: bool = False

    # 删除标记，会在之后后台清理而不是立即完成
    is_deleted: bool = False

    # ---- 展示字段（UI 需要；轻查询时为空）----
    title: str = ""
    description: Optional[str] = None
    tags: List[str] = field(default_factory=list)
    deleted_at: Optional[str] = None
    created_at: Optional[str] = None
    modified_at: Optional[str] = None

    # ------------------------------------------------------------------ 构造
    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Self:
        """从 ``sqlite3.Row`` 构造。

        契约：``from_row`` 固定接受 ``sqlite3.Row``，不兼容 ``Mapping``。
        缺失的列按空值处理（支持轻查询只 select 部分列）。
        """
        return cls(
            id=int(row["id"]),
            title=row_get(row, "title") or "",
            description=row_get(row, "description"),
            source_path=row_get(row, "source_path") or "",
            device=row_get(row, "device"),
            mount_point=row_get(row, "mount_point"),
            fs_type=row_get(row, "fs_type"),
            mount_options=row_get(row, "mount_options"),
            auto_mount=bool(row_get(row, "auto_mount", 0)),
            file_type_check=coerce_enum(
                row_get(row, "file_type_check"),
                FileTypeCheckMode,
                FileTypeCheckMode.SUFFIX,
            ),
            file_types=json_loads_list(row_get(row, "file_types")),
            import_rules=json_loads_dicts(row_get(row, "import_rules")),
            dedupe_rules=json_loads_dicts(row_get(row, "dedupe_rules")),
            tags=json_loads_list(row_get(row, "tags")),
            subfolder_recursion=bool(row_get(row, "subfolder_recursion", 0)),
            subfolder_recursion_depth=row_get(row, "subfolder_recursion_depth"),
            trigger_config=json_loads_dict(row_get(row, "trigger_config")),
            disabled=bool(row_get(row, "disabled", 0)),
            is_deleted=bool(row_get(row, "is_deleted", 0)),

            deleted_at=row_get(row, "deleted_at"),
            created_at=row_get(row, "created_at"),
            modified_at=row_get(row, "modified_at"),
        )

    # ------------------------------------------------------------------ 语义
    @property
    def is_device_source(self) -> bool:
        """这个源是否来自一个（可能还没插上的）外部设备。"""
        return bool((self.device or "").strip())

    def is_config_void(self) -> bool:
        """**配置层面**是否不成立（用户禁用 / 缺字段 / 挂载点非法）。

        与 :meth:`is_reachable` 分开的动机：配置错误需要用户改配置，而
        "目录还不存在"往往只是设备还没插上 —— 后者应该等设备触发回调后
        再挂载重试，不能被判死。

        ``disabled`` 排在最前：用户主动禁用的源，无论环境如何都不可用。
        """
        if self.disabled:
            return True
        if not (self.source_path or "").strip():
            return True
        if self.file_type_check is FileTypeCheckMode.NONE:
            # 排除哨兵：NONE 是 Python 侧哨兵（schema CHECK 只允许
            # suffix / magic / off / magic_lax，且读路径经 coerce_enum
            # 后拿不到 NONE）。用"排除哨兵"而非白名单，保证新增成员
            # （off / magic_lax 以及未来的成员）默认放行。
            # 见 common/CONVENTIONS.md · 5.1 · FileTypeCheckMode.NONE。
            return True
        if self.is_device_source:
            # 设备源的三条硬性要求：设备标识形态合法、挂载点是合法挂载点。
            # （auto_mount 为假时也会用到 mount_point：它是"设备挂在哪"的
            # 唯一声明，UI 与状态层都靠它判断"要不要等挂载"。）
            if not is_valid_device(self.device or ""):
                return True
            if not is_valid_mount_point(self.mount_point or ""):
                return True
        elif self.mount_point and not is_valid_mount_point(self.mount_point):
            return True
        return False

    def is_reachable(self) -> bool:
        """``source_path`` 现在是不是一个存在的目录（环境事实）。"""
        text = (self.source_path or "").strip()
        if not text:
            return False
        try:
            return Path(text).is_dir()
        except OSError:
            return False

    def is_void(self) -> bool:
        """该源**现在**是否不可用（配置不成立或环境不成立）。

        等价于 :meth:`is_config_void` ``or not`` :meth:`is_reachable`。
        需要区分"该不该等设备"的调用方（状态层）请分别用这两个方法：
        只有配置成立、仅缺环境时，挂载才可能把它救回来。
        """
        return self.is_config_void() or not self.is_reachable()

    def is_valid(self) -> bool:
        """``is_void()`` 的语义取反，便于调用侧阅读。"""
        return not self.is_void()

    def get_allowed_extensions(self) -> set[str]:
        """从源配置获取允许的扩展名集合（统一为小写、带点）。"""
        if not self.file_types:
            return set()
        allowed: set[str] = set()
        for ext in self.file_types:
            s = str(ext).strip().lower()
            if not s:
                continue
            if not s.startswith("."):
                s = "." + s.lstrip()
            allowed.add(s)
        return allowed

    # ------------------------------------------------------------------ 展示
    @property
    def display_name(self) -> str:
        """卡片标题兜底：``title`` 为空时退化到目录名。

        ``title`` 与 ``source_path`` 都为空时返回空串 —— DTO 只承载数据，
        本地化的「未命名」兜底由 UI 层提供（见
        ``IngestSourcePresenter._dto_to_card_item``），这样切换语言时
        卡片标题才能跟着变。
        """
        if self.title:
            return self.title
        if not self.source_path:
            return ""
        return (
            self.source_path.rstrip("/\\")
            .rsplit("/", 1)[-1]
            .rsplit("\\", 1)[-1]
        )

    @property
    def is_manual(self) -> bool:
        """是否为虚拟根 / 手动导入源。"""
        return self.id == MANUAL_SOURCE_ID

    # ------------------------------------------------------------------ 触发配置
    # noinspection broad-exception
    @cached_property
    def trigger(self) -> Optional[TriggerConfig]:
        """强类型 ``TriggerConfig`` 视图；解析失败返回 ``None``。

        与 ``trigger_config`` 的关系：
        * ``trigger_config`` —— 存储表示（原始 JSON dict，零成本序列化）；
        * ``trigger``        —— 语义表示（强类型，供调度 / 门面使用）。

        解析失败**不抛异常**：单条脏数据不应阻塞源读取。严格语义请在
        repo 侧走 ``get_trigger_config``。

        设备目标回填：``trigger_config`` 的存储形态**不**记录设备标识
        （唯一事实来源是 ``device`` 列），因此这里在 ``device_trigger.target``
        为空时用本行的 ``device`` 补上 —— 门面与设备触发器只认这个字段。
        """
        if self.trigger_config is None:
            return None
        try:
            cfg = TriggerConfig.from_json(
                json.dumps(self.trigger_config, ensure_ascii=False)
            )
        except Exception:
            return None
        if cfg is None:
            return None
        try:
            cfg.id = self.id
        except Exception:
            # TriggerConfig 可能是 frozen；忽略注入失败。
            pass
        device_trigger = getattr(cfg, "device_trigger", None)
        if device_trigger is not None and not device_trigger.target:
            device_trigger.target = (self.device or "").strip() or None
        return cfg


# 命令侧只读配置快照的语义别名：与 ``IngestSource`` 是**同一个类**，
# 不新增字段、不新增 from_row。用途只有"在命令路径的签名上标注这份读模型
# 是写前读的快照"（见 ``dto/CONVENTIONS.md`` · 交叉引用与写前读白名单）。
IngestSourceSnapshot = IngestSource
