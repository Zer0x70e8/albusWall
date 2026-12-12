#
"""导入源表单 ⇄ DTO 的桥。

``IngestSourceDetailWidget`` 是「哑」视图：只负责控件的读写，既不认识
DTO，也不发请求。控件与字段的对应关系、``trigger_config`` 的嵌套结构、
以及「表单快照 → Create / Update」的装配全部收敛在这里 —— 与
``dto/source/command.py`` 的 ``IngestSourceForm`` / ``form_from_source``
（DTO → 表单）严格对称。

导入规则（``import_rules``）在视图里是**一张列表 + 一个下拉 / 输入表单**：
列表一行一条（左条件 / 右处理，由 ``ImportRuleListModel`` 渲染），右侧表单
编辑选中那条（条件三个输入 / 后缀下拉、``set`` 的字段下拉 + 值、相簿与标签
下拉）。本层负责三件事：

* ``read_form``  —— 直接从列表模型取数组（数组的结构由控件保证）；
* ``apply_form`` —— 把 DTO 里的数组灌回列表；
* ``import_rule_row`` / ``install_rule_candidates`` —— 行文字的唯一实现，
  以及相簿 / 标签 / 字段名候选（都来自领域对象：视图层不认识它们）。

为什么放在 presenter 层而不是 DTO 层：反方向（表单 → 写模型）耦合的是
**控件**（QLineEdit / QComboBox / QListView），DTO 层不该 import Qt。
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from albuswall.common.enums import FileTypeCheckMode, UpdateMode
from albuswall.dto.import_ import AssetCreate
from albuswall.dto.source.command import (
    IngestSourceCreate,
    IngestSourceForm,
    IngestSourceUpdate,
)
from albuswall.service.importer.rules import ImportRule
from albuswall.ui.model.import_rules import ImportRuleRow

if TYPE_CHECKING:
    from albuswall.ui.window.source.detail_widget import (
        IngestSourceDetailWidget,
    )

__all__ = [
    "apply_form",
    "close_form",
    "read_form",
    "form_to_create",
    "form_to_update",
    "import_rule_row",
    "install_device_candidates",
    "install_import_rules_editor",
    "install_rule_candidates",
]

logger = logging.getLogger(__package__)

#: 「更新模式」下拉框的索引 → 枚举（与 ``_retranslate_update_mode_combo`` 同序）。
_UPDATE_MODES: tuple[UpdateMode, ...] = (
    UpdateMode.SCHEDULED_TIME,
    UpdateMode.INTERVAL_TIME,
)


# ===========================================================================
# 读取：控件 → 表单快照
# ===========================================================================

def read_form(widget: IngestSourceDetailWidget) -> IngestSourceForm:
    """把详情表单读成一份 ``IngestSourceForm``。"""
    return IngestSourceForm(
        title=widget.title_line_edit.text().strip(),
        description=widget.description_line_edit.text().strip(),
        tags=list(widget._tags_model.stringList()),
        source_path=widget.source_path_line_edit.text().strip(),
        file_types=list(widget._file_types_model.stringList()),
        # 列表里只会有"解析通过"的规则（单条编辑器在提交前就校验过），
        # 所以这里不再解析；非法文本停在上一次的有效版本上。
        import_rules=widget.import_rules(),
        file_type_check=(
            FileTypeCheckMode.MAGIC
            if widget.file_type_check_mg_radio_button.isChecked()
            else FileTypeCheckMode.SUFFIX
        ),
        subfolder_recursion=widget.subfolder_recursion_check_box.isChecked(),
        subfolder_recursion_depth=(
            None
            if widget.subfolder_recursion_depth_check_box.isChecked()
            else int(widget.subfolder_recursion_depth_spin_box.value())
        ),
        scheduled_enabled=widget.grp_scheduled.isChecked(),
        update_mode=_UPDATE_MODES[_combo_index(widget.update_mode_combo)],
        scheduled_time=widget.scheduled_time_edit.text().strip() or None,
        scheduled_interval=widget.interval_time_edit.text().strip() or None,
        device_trigger_enabled=(
            widget.grp_device_insertion_trigger.isChecked()),
        device=_combo_data(widget.device_combo),
        auto_mount=widget.auto_mount_checkbox.isChecked(),
        mount_point=widget.mount_point_edit.text().strip() or None,
        fs_type=_combo_data(widget.fs_type_combo),
        mount_options=widget.mount_options_edit.text().strip() or None,
    )


# ===========================================================================
# 回填：表单快照 → 控件
# ===========================================================================

def apply_form(
        widget: IngestSourceDetailWidget,
        form: IngestSourceForm,
) -> None:
    """把一份表单快照写回控件（不改用户的选择语义，只做展示同步）。"""
    widget.title_line_edit.setText(form.title or "")
    widget.description_line_edit.setText(form.description or "")
    widget._tags_model.setStringList([str(tag) for tag in form.tags])

    widget.source_path_line_edit.setText(form.source_path or "")
    widget._file_types_model.setStringList(
        [str(suffix) for suffix in form.file_types])
    widget.set_import_rules(form.import_rules)

    is_magic = form.file_type_check is FileTypeCheckMode.MAGIC
    widget.file_type_check_mg_radio_button.setChecked(is_magic)
    widget.file_type_check_s_radio_button.setChecked(not is_magic)

    widget.subfolder_recursion_check_box.setChecked(
        bool(form.subfolder_recursion))
    unlimited = form.subfolder_recursion_depth is None
    widget.subfolder_recursion_depth_check_box.setChecked(unlimited)
    widget.subfolder_recursion_depth_spin_box.setEnabled(not unlimited)
    if form.subfolder_recursion_depth is not None:
        widget.subfolder_recursion_depth_spin_box.setValue(
            int(form.subfolder_recursion_depth))

    widget.grp_scheduled.setChecked(bool(form.scheduled_enabled))
    index = _UPDATE_MODES.index(
        UpdateMode.INTERVAL_TIME
        if form.update_mode is UpdateMode.INTERVAL_TIME
        else UpdateMode.SCHEDULED_TIME
    )
    widget.update_mode_combo.setCurrentIndex(index)
    widget.scheduled_time_edit.setText(form.scheduled_time or "")
    widget.interval_time_edit.setText(form.scheduled_interval or "")

    widget.grp_device_insertion_trigger.setChecked(
        bool(form.device_trigger_enabled))
    widget.auto_mount_checkbox.setChecked(bool(form.auto_mount))
    widget.mount_point_edit.setText(form.mount_point or "")
    widget.mount_options_edit.setText(form.mount_options or "")

    # 设备 / 文件系统两个下拉框都是可编辑的：先尝试命中已有条目（保留用户
    # 从候选里选的语义），没有就用 ``setEditText`` 原样写进去（手写值不丢）。
    _set_combo_value(widget.device_combo, form.device)
    _set_combo_value(widget.fs_type_combo, form.fs_type)


def close_form(widget: IngestSourceDetailWidget) -> None:
    """把表单复位到空白初始状态（关闭详情时用）。"""
    widget.clear()


# ===========================================================================
# 表单快照 → 写模型
# ===========================================================================

def form_to_create(
        form: IngestSourceForm,
        fallback_title: str,
) -> IngestSourceCreate:
    """表单快照 → 新建 DTO。"""
    return IngestSourceCreate(
        title=form.title or fallback_title,
        description=form.description or None,
        source_path=form.source_path or "",
        device=form.device,
        mount_point=form.mount_point,
        fs_type=form.fs_type,
        mount_options=form.mount_options,
        auto_mount=form.auto_mount,
        file_type_check=form.file_type_check,
        file_types=list(form.file_types),
        tags=list(form.tags),
        import_rules=list(form.import_rules),
        subfolder_recursion=form.subfolder_recursion,
        subfolder_recursion_depth=form.subfolder_recursion_depth,
        trigger_config=form.to_trigger_config(),
    )


def form_to_update(form: IngestSourceForm) -> IngestSourceUpdate:
    """表单快照 → PATCH DTO（全字段显式设置）。

    ``disabled`` 不在此列：它是列表级的开关（右键菜单），不是详情页的
    配置字段，走 ``SourceService.enable`` / ``disable``。
    """
    return IngestSourceUpdate(
        title=form.title or "",
        description=form.description or None,
        source_path=form.source_path or "",
        device=form.device,
        mount_point=form.mount_point,
        fs_type=form.fs_type,
        mount_options=form.mount_options,
        auto_mount=form.auto_mount,
        file_type_check=form.file_type_check,
        file_types=list(form.file_types),
        tags=list(form.tags),
        import_rules=list(form.import_rules),
        subfolder_recursion=form.subfolder_recursion,
        subfolder_recursion_depth=form.subfolder_recursion_depth,
        trigger_config=form.to_trigger_config(),
    )


# ===========================================================================
# 设备候选（presenter 层负责探测，视图只负责显示）
# ===========================================================================

def install_device_candidates(widget: IngestSourceDetailWidget) -> None:
    """把「打开设备分组 → 列出本机设备」的回路接上（幂等）。

    视图只发 ``device_candidates_requested`` 这个意图；探测走
    ``infrastructure.mount``，本层负责翻译成 ``(值, 展示文本)`` ——
    设备名会变，所以展示里带上标签 / 文件系统 / 挂载点，值仍是可直接
    写进 ``ingest_source.device`` 的标识（``UUID=…`` / ``/dev/sda1`` / …）。

    探测失败（没有 ``lsblk`` / 权限受限）时什么都不填：下拉框可编辑，
    用户仍能手写。
    """
    def _fill() -> None:
        try:
            from albuswall.infrastructure.mount import list_attached_devices

            devices = list_attached_devices()
        except Exception:  # noqa: BLE001 —— 候选是便利，不是功能
            logger.debug("device enumeration failed", exc_info=True)
            return

        candidates: list[tuple[str, str]] = []
        for device in devices:
            parts = [device.identifier]
            if device.label:
                parts.append(str(device.label))
            if device.fstype:
                parts.append(str(device.fstype))
            text = " — ".join(parts)
            if device.mount_point:
                text += f"  ({device.mount_point})"
            candidates.append((device.identifier, text))
        widget.set_device_candidates(candidates)

    widget.device_candidates_requested.connect(_fill)
    # 打开表单时先填一次：设备可能早就插着，用户不必先开关一次分组。
    _fill()


# ===========================================================================
# 导入规则编辑框：即时校验（解析在 DTO 层，本层只翻译成一句话）
# ===========================================================================

def import_rule_row(rule: Mapping[str, Any]) -> ImportRuleRow:
    """一条规则 → 列表里那一行的两段文字（条件 / 处理）。

    这就是"规则到底什么意思"的**显示侧唯一实现**：语义来自
    ``service/importer/rules.py`` 的 ``ImportRule``（同一份解析，所以尾缀会归一
    成 ``.png``、认不出的 ``set`` 键根本不出现），本函数只负责摊平成一行的
    两个格子。模型层不认识 service，格式化器由本层注入（见分层约定）。
    """
    parsed = ImportRule.from_json(rule, 0)     # 0：这里的下标只进日志
    if parsed is None:
        return ImportRuleRow(rule=rule, valid=False)
    return ImportRuleRow(
        name=parsed.name,
        conditions=parsed.describe_conditions(),
        actions=parsed.describe_actions(),
        rule=rule,
    )


def install_import_rules_editor(widget: IngestSourceDetailWidget) -> None:
    """把规则列表与"下拉 / 输入"式编辑表单接上（幂等：只接线不存状态）。

    两件事，都在本层做，因为**都认识领域对象**：

    1. 行文字：注入 ``import_rule_row``（``dict → 两段人话`` 的唯一实现）；
    2. 下拉候选：相簿标题来自 ``ViewService``，标签路径来自 ``TagService``，
       字段名来自 ``AssetCreate`` 的列 —— 详见 :func:`install_rule_candidates`。

    表单里改一格，控件自己就写回选中行（``_on_rule_controls_changed``）：
    不再有"文本 → 解析 → 提交"的中间态，也就不存在"打到一半的非法 JSON"
    这种状态了。
    """
    widget.set_rule_formatter(import_rule_row)


def install_rule_candidates(
        widget: IngestSourceDetailWidget,
        *,
        view_service: Any = None,
        tag_service: Any = None,
) -> int:
    """把库里的相簿标题 / 标签路径灌进规则表单的下拉框，返回候选条数。

    为什么在这里取：``ui/model`` 与 ``ui/window`` 不许 import service（分层
    约定，见 ``tests/test_ui/test_layering.py``），所以"库里有什么"只能在
    presenter 这一层问出来，再喂给视图。缺服务 / 查询失败一律降级成空候选
    （下拉仍可编辑，用户能手写标题 —— 导入时会按规则建出来），不影响编辑。
    """
    albums: list[str] = []
    if view_service is not None:
        try:
            # 虚拟相册（All / Trash / Offline / Hidden）不是"能被加入的地方"：
            # 规则里写它们的标题没有意义（导入时也写不进 album_assets），
            # 所以候选里只留**物理相簿**。
            virtual = {
                str(uuid) for uuid in view_service.list_virtual_album_uuids()
            }
            for album_uuid in view_service.list_album_uuids():
                if str(album_uuid) in virtual:
                    continue
                album = view_service.get_album(album_uuid)
                title = getattr(album, "title", "") if album else ""
                if title:
                    albums.append(str(title))
        except Exception:  # noqa: BLE001 —— 候选是便利，不是功能
            logger.exception("source form: cannot list albums for the rules")

    tags: list[str] = []
    if tag_service is not None:
        try:
            tags.extend(_iter_tag_paths(tag_service.list_tree()))
        except Exception:  # noqa: BLE001 —— 同上
            logger.exception("source form: cannot list tags for the rules")

    widget.set_rule_candidates(
        albums=albums or None,
        tags=tags or None,
        set_fields=_set_field_candidates(),
    )
    return len(albums) + len(tags)


def _iter_tag_paths(nodes: Any, prefix: tuple[str, ...] = ()):
    """整棵标签树 → ``parent/child`` 路径（与规则里写的形态一致）。

    逐个节点都产出（父标签也能直接绑定资产，见 ``dto/tag`` 的说明），
    深度优先、顺序与 ``TagService.list_tree`` 一致。
    """
    for node in nodes or ():
        labels = (*prefix, _tag_label(node))
        path = "/".join(label for label in labels if label)
        if path:
            yield path
        yield from _iter_tag_paths(getattr(node, "children", ()) or (), labels)


def _tag_label(node: Any) -> str:
    tag = getattr(node, "tag", None)
    label = getattr(tag, "display_name", None) or getattr(tag, "name", "")
    return str(label or "")


def _set_field_candidates() -> list[tuple[str, str]]:
    """``[(列名, 类型说明), ...]``：规则里 ``set`` 能写哪些列。

    与 CLI 的 ``source.rules-help`` 同源（``AssetCreate`` 的列），所以界面上的
    下拉和后端的校验永远不会各说一套。
    """
    fields = {field.name: field for field in dataclasses.fields(AssetCreate)}
    return [
        (name, str(getattr(fields.get(name), "type", "") or "any"))
        for name in AssetCreate.COLUMNS
    ]


# ===========================================================================
# 小工具
# ===========================================================================

def _combo_index(combo: Any) -> int:
    """当前索引钳到合法范围（视图缺条目时按第 0 项处理）。"""
    index = int(combo.currentIndex())
    return index if 0 <= index < len(_UPDATE_MODES) else 0


def _combo_data(combo: Any) -> str | None:
    """当前选择的值；没有时返回 ``None``。

    可编辑下拉框（设备 / 文件系统）有两种状态，必须区分：

    * 选中了某个候选：``currentData()`` 是**值**（设备标识），展示文本可能
      带了标签 / 挂载点等说明 —— 此时以 ``userData`` 为准；
    * 用户手写了内容：``currentData()`` 还停在旧条目上（或为空），这时要用
      ``currentText()``。

    判据：当前文本与条目的展示文本**逐字相同**才认为"选中的是这条"。
    """
    index = int(combo.currentIndex())
    if index >= 0:
        data = combo.itemData(index) if hasattr(combo, "itemData") else None
        if data is not None:
            item_text = str(combo.itemText(index)).strip()
            if combo.currentText().strip() == item_text:
                return str(data).strip() or None
    data = combo.currentText()
    text = str(data).strip() if data is not None else ""
    return text or None


def _set_combo_value(combo: Any, value: str | None) -> None:
    """把 ``value`` 写进（可编辑）下拉框：优先命中条目，否则原样写入。"""
    text = (value or "").strip()
    index = combo.findData(text) if text else -1
    if index < 0 and text:
        index = combo.findText(text)
    if index >= 0:
        combo.setCurrentIndex(index)
    else:
        combo.setEditText(text)
