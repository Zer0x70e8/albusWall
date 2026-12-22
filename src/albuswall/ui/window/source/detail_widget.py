#
"""导入源表单：元信息 / 源路径 / 导入规则 / 触发器四组控件（纯展示，不含业务）。

表单不做任何 DTO ↔ 控件映射，也不发请求；读取 / 回填由外部完成。

「导入规则」那一组是**一张规则列表 + 一个单条编辑器**：

* 列表一行 = 一条规则，**左半是命中条件、右半是命中后做什么**
  （``ImportRuleListModel`` + ``ImportRuleDelegate``，后者派生自设置页那套
  栅格委托 —— 见 ``ui/delegate/import_rule_delegate.py``）；
* 下面的编辑器编辑**选中的那一条**（嵌套 JSON，栅格塞不下这种形状），
  文本由 presenter 即时解析：合法就提交进列表行，非法只显示错误、不动数据。

列表的增删 / 排序都是纯视图操作（按钮在本控件里），规则**内容**的合法性
判断留给 presenter / DTO：本控件不 import ``albuswall.dto``，它只认识
"一串 dict"。

``tag_remove_requested`` / ``file_type_remove_requested`` 是预留信号，外部接线后按
Delete 才会真的移除；未接线时按 Delete 无反应，但已防止双击 / F2 误编辑。
"""

from __future__ import annotations

import json

from PySide6.QtCore import QEvent, QStringListModel, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QRadioButton,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from albuswall.common.media import MediaKind, suffixes_of

from ...delegate.import_rule_delegate import ImportRuleDelegate
from ...i18n import Retranslatable
from ...model.import_rules import ImportRuleListModel
from ...setting.grid_style import GRID_QSS, row_palette
from ...utils import auto_set_object_names
from ...widgets.delegate import DataRole, GridTable

__all__ = ["IngestSourceDetailWidget"]


#: 后缀下拉的默认候选；下拉可编辑，手写的后缀照样能用。
#:
#: 候选**不手写**：取自 ``common/media`` 的格式规格表（图片 / 视频 / 音频 /
#: 文档），与导入魔数表、缩略图能力表、垃圾桶图标集合是同一份数据。过去
#: 这里硬编码一份，结果 ``.heic`` 在下拉里有、在 exif 的图片集合里没有、
#: 在魔数表里又是第三种说法。
_DEFAULT_SUFFIXES: tuple[str, ...] = suffixes_of(
    MediaKind.IMAGE, MediaKind.VIDEO, MediaKind.AUDIO, MediaKind.DOCUMENT,
)


def _split_csv(text: str) -> list[str]:
    """``"a, b,  c"`` → ``["a", "b", "c"]``（空项丢弃，顺序保留）。"""
    return [part.strip() for part in str(text or "").split(",") if part.strip()]


def _coerce_value(text: str):
    """输入框里的一段文字 → JSON 值（``true`` / ``1`` / ``1.5`` / ``null``）。

    解析不了就当**字符串**（``Shanghai`` → ``"Shanghai"``）—— 这正是用户
    在"值"那一格里最常做的事，不该逼他加引号。JSON 语义（布尔 / 数字 / null）
    仍然是可用的：想写布尔就写 ``true``。
    """
    raw = str(text or "")
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return raw


class _ValueListEditor(QWidget):
    """"下拉候选 + 添加按钮 + 只读列表"：后缀 / 相簿 / 标签三处共用。

    值就是**文本**（后缀 ``.png``、相簿标题、标签路径）。候选由 presenter
    从库里取来（相簿 / 标签），用户也可以手写 —— 手写的值在导入时会被 ensure
    成真对象（相簿不存在就建、标签按路径建）。本控件不判断值的合法性。
    """

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values_model = QStringListModel(self)

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)

        self.view = QListView(self)
        self.view.setModel(self._values_model)
        self.view.setFlow(QListView.Flow.LeftToRight)
        self.view.setWrapping(True)
        self.view.setResizeMode(QListView.ResizeMode.Adjust)
        self.view.setViewMode(QListView.ViewMode.IconMode)
        self.view.setSpacing(4)
        self.view.setFixedHeight(40)
        self.view.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.view.installEventFilter(self)

        self.combo = QComboBox(self)
        self.combo.setEditable(True)
        self.add_button = QPushButton(self)

        self._layout.addWidget(self.view, 2)
        self._layout.addWidget(self.combo, 1)
        self._layout.addWidget(self.add_button)

        self.combo.lineEdit().returnPressed.connect(self.add_current)
        self.add_button.clicked.connect(self.add_current)

    # ---------------------------------------------------------------- 值
    def values(self) -> list[str]:
        return [str(value) for value in self._values_model.stringList()]

    def set_values(self, values) -> None:
        self._values_model.setStringList([str(v) for v in (values or [])])
        self.changed.emit()

    def set_candidates(self, values) -> None:
        """换候选（保留用户已经打了一半的文本）。"""
        typed = self.combo.currentText()
        blocked = self.combo.blockSignals(True)
        try:
            self.combo.clear()
            for value in values or ():
                self.combo.addItem(str(value))
            self.combo.setEditText(typed)
        finally:
            self.combo.blockSignals(blocked)

    def add_current(self) -> None:
        text = self.combo.currentText().strip()
        if not text:
            return
        values = self.values()
        if text not in values:
            values.append(text)
            self._values_model.setStringList(values)
            self.changed.emit()
        self.combo.setEditText("")

    def clear(self) -> None:
        self._values_model.setStringList([])
        self.combo.setEditText("")

    # ---------------------------------------------------------------- 键盘
    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        """列表上按 Delete / Backspace 移除选中的值（与标签列表同一手感）。"""
        if (obj is self.view
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)):
            indexes = self.view.selectionModel().selectedIndexes()
            if indexes:
                drop = {index.row() for index in indexes}
                kept = [
                    value for row, value in enumerate(self.values())
                    if row not in drop
                ]
                self._values_model.setStringList(kept)
                self.changed.emit()
            event.accept()
            return True
        return super().eventFilter(obj, event)

    def set_no_values_text(self, text: str) -> None:
        """列表为空时显示一句占位（"not set"）—— 空列表看不出"还没选"。"""
        self.view.setToolTip(text or "")

    def focusables(self) -> list[QWidget]:
        return [self.view, self.combo, self.add_button]


class _FieldValueEditor(QWidget):
    """``set`` 的编辑器：字段下拉（``AssetCreate`` 的列名）+ 值 + 添加。

    已加的那些显示成 ``city=Shanghai`` / ``is_favorite=1``；值按 JSON 语义解析
    （见 :func:`_coerce_value`），所以布尔 / 数字 / null 都写得出来。
    字段候选由 presenter 从 DTO 的列清单喂进来，本控件不认识 DTO。
    """

    changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values_model = QStringListModel(self)
        #: 字段名 → 类型说明（presenter 给，用来做 tooltip / 空值提示）。
        self._field_types: dict[str, str] = {}

        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)

        self.view = QListView(self)
        self.view.setModel(self._values_model)
        self.view.setFlow(QListView.Flow.LeftToRight)
        self.view.setWrapping(True)
        self.view.setResizeMode(QListView.ResizeMode.Adjust)
        self.view.setViewMode(QListView.ViewMode.IconMode)
        self.view.setSpacing(4)
        self.view.setFixedHeight(40)
        self.view.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.view.installEventFilter(self)

        # 字段名是**封闭集合**（DTO 的列），不可编辑；值自由输入。
        self.field_combo = QComboBox(self)
        self.field_combo.setEditable(False)
        self.value_edit = QLineEdit(self)
        self.add_button = QPushButton(self)

        self._layout.addWidget(self.view, 2)
        self._layout.addWidget(self.field_combo, 1)
        self._layout.addWidget(self.value_edit, 1)
        self._layout.addWidget(self.add_button)

        self.value_edit.returnPressed.connect(self.add_current)
        self.add_button.clicked.connect(self.add_current)

    # ---------------------------------------------------------------- 候选
    def set_field_candidates(self, candidates) -> None:
        """``[(列名, 类型说明), ...]``；同时把类型挂到 combo 的 tooltip 上。"""
        self._field_types = {
            str(name): str(kind or "") for name, kind in (candidates or ())
        }
        blocked = self.field_combo.blockSignals(True)
        try:
            self.field_combo.clear()
            for name, kind in (candidates or ()):
                self.field_combo.addItem(str(name))
                index = self.field_combo.count() - 1
                self.field_combo.setItemData(
                    index, str(kind or ""), Qt.ItemDataRole.ToolTipRole)
        finally:
            self.field_combo.blockSignals(blocked)
        self._sync_value_placeholder()

    def _sync_value_placeholder(self) -> None:
        kind = self._field_types.get(self.field_combo.currentText(), "")
        self.value_edit.setPlaceholderText(kind)

    # ---------------------------------------------------------------- 值
    def entries(self) -> dict[str, object]:
        """已加的字段 → 值（重复添加同一个字段时后者覆盖前者）。"""
        result: dict[str, object] = {}
        for text in self._values_model.stringList():
            name, _, value = str(text).partition("=")
            if name.strip():
                result[name.strip()] = _coerce_value(value)
        return result

    def set_entries(self, mapping) -> None:
        values = []
        for name, value in (mapping or {}).items():
            if isinstance(value, str):
                shown = value
            else:
                shown = json.dumps(value, ensure_ascii=False)
            values.append(f"{name}={shown}")
        self._values_model.setStringList(values)
        self.changed.emit()

    def set_values(self, values) -> None:
        """逐条写入（``_FieldValueEditor`` 的列表格式，未解析）。"""
        self._values_model.setStringList([str(v) for v in (values or [])])
        self.changed.emit()

    def add_current(self) -> None:
        name = self.field_combo.currentText().strip()
        if not name:
            return
        shown = self.value_edit.text()
        entry = f"{name}={shown}"
        values = [
            text for text in (str(v) for v in self._values_model.stringList())
            if str(text).partition("=")[0].strip() != name
        ]
        values.append(entry)
        self._values_model.setStringList(values)
        self.value_edit.clear()
        self.changed.emit()

    def clear(self) -> None:
        self._values_model.setStringList([])
        self.value_edit.clear()

    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        if (obj is self.view
                and event.type() == QEvent.Type.KeyPress
                and event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace)):
            indexes = self.view.selectionModel().selectedIndexes()
            if indexes:
                drop = {index.row() for index in indexes}
                kept = [
                    value
                    for row, value
                    in enumerate(self._values_model.stringList())
                    if row not in drop
                ]
                self._values_model.setStringList(kept)
                self.changed.emit()
            event.accept()
            return True
        return super().eventFilter(obj, event)

    def set_no_values_text(self, text: str) -> None:
        self.view.setToolTip(text or "")

    def focusables(self) -> list[QWidget]:
        return [self.view, self.field_combo, self.value_edit, self.add_button]


class IngestSourceDetailWidget(Retranslatable, QFrame):
    """导入源表单。"""

    # ---- 对外信号（预留）：只声明「想移除这一项」，移除由外部接线完成 ----
    tag_remove_requested = Signal(str)
    file_type_remove_requested = Signal(str)
    #: 用户打开「设备接入」分组 → 请求设备候选列表（由 presenter 提供并回填）。
    #: 视图自己不探测系统：``lsblk`` / ``diskutil`` 是基础设施的事。
    device_candidates_requested = Signal()

    # ---- 子控件声明（类型注解） ----
    main_layout: QVBoxLayout

    # ---- 元信息 ----
    grp_meta: QGroupBox
    grp_meta_layout: QFormLayout

    title_layout: QHBoxLayout
    title_label: QLabel
    title_line_edit: QLineEdit

    description_layout: QHBoxLayout
    description_label: QLabel
    description_line_edit: QLineEdit

    tags_layout: QHBoxLayout
    tags_label: QLabel
    tags_view: QListView
    tags_line_edit: QLineEdit
    tags_button: QPushButton

    # ---- 摄入源 ----
    grp_source: QGroupBox
    grp_source_layout: QFormLayout

    source_path_line_edit: QLineEdit
    source_path_line_edit_layout: QHBoxLayout
    source_path_browser_button: QPushButton
    source_path_label: QLabel

    file_type_layout: QHBoxLayout
    file_type_label: QLabel
    file_type_list_view: QListView
    file_type_line_edit: QLineEdit
    file_type_add_button: QPushButton

    file_type_check_widget: QWidget
    file_type_check_layout: QHBoxLayout
    file_type_check_label: QLabel
    file_type_check_s_radio_button: QRadioButton
    file_type_check_mg_radio_button: QRadioButton

    subfolder_recursion_layout: QHBoxLayout
    subfolder_recursion_label: QLabel
    subfolder_recursion_check_box: QCheckBox

    subfolder_recursion_depth_layout: QHBoxLayout
    subfolder_recursion_depth_label: QLabel
    subfolder_recursion_depth_check_box: QCheckBox
    subfolder_recursion_depth_spin_box: QSpinBox

    # ---- 触发器 ----
    grp_triggers: QGroupBox
    grp_triggers_layout: QVBoxLayout

    grp_scheduled: QGroupBox
    grp_scheduled_layout: QVBoxLayout

    update_mode_layout: QHBoxLayout
    update_mode_label: QLabel
    update_mode_combo: QComboBox

    scheduled_time_layout: QHBoxLayout
    scheduled_time_label: QLabel
    scheduled_time_edit: QLineEdit

    interval_time_layout: QHBoxLayout
    interval_time_label: QLabel
    interval_time_edit: QLineEdit

    disable_timer_layout: QHBoxLayout
    disable_timer_label: QLabel
    disable_timer_checkbox: QCheckBox

    grp_device_insertion_trigger: QGroupBox
    grp_device_insertion_layout: QVBoxLayout

    enable_device_trigger_layout: QHBoxLayout
    enable_device_trigger_label: QLabel
    enable_device_trigger_checkbox: QCheckBox

    device_layout: QHBoxLayout
    device_label: QLabel
    device_combo: QComboBox

    auto_mount_layout: QHBoxLayout
    auto_mount_label: QLabel
    auto_mount_checkbox: QCheckBox

    mount_point_layout: QHBoxLayout
    mount_point_label: QLabel
    mount_point_edit: QLineEdit

    fs_type_layout: QHBoxLayout
    fs_type_label: QLabel
    fs_type_combo: QComboBox

    mount_options_layout: QHBoxLayout
    mount_options_label: QLabel
    mount_options_edit: QLineEdit

    # ---- 导入规则（列表 + 单条编辑器）----
    grp_rules: QGroupBox
    grp_rules_layout: QVBoxLayout
    rules_hint_label: QLabel
    rules_toolbar_layout: QHBoxLayout
    rules_add_button: QPushButton
    rules_remove_button: QPushButton
    rules_move_up_button: QPushButton
    rules_move_down_button: QPushButton
    rules_count_label: QLabel
    import_rules_view: GridTable
    import_rules_status_label: QLabel

    # ---- 选中规则的编辑器（每一格都是下拉 / 输入，不再手写 JSON）----
    import_rules_form: QFormLayout
    rule_name_edit: QLineEdit
    rule_dirs_edit: QLineEdit
    rule_names_edit: QLineEdit
    rule_suffixes_layout: QHBoxLayout
    rule_set_layout: QHBoxLayout
    rule_albums_layout: QHBoxLayout
    rule_tags_layout: QHBoxLayout
    rule_name_label: QLabel
    rule_dirs_label: QLabel
    rule_names_label: QLabel
    rule_suffixes_label: QLabel
    rule_set_label: QLabel
    rule_albums_label: QLabel
    rule_tags_label: QLabel

    # ---- 内部 model ----
    _tags_model: QStringListModel
    _file_types_model: QStringListModel

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)

        self._tags_model = QStringListModel(self)
        self._file_types_model = QStringListModel(self)
        # 一行一条规则（左条件 / 右处理）。规则语义不认识：行文字的格式化器
        # 由 presenter 注入（见 ``set_rule_formatter``）。
        self._rules_model = ImportRuleListModel(parent=self)
        #: 回填表单时抑制"控件变了 → 写回规则"（见 ``_load_rule_into_controls``）。
        self._loading = False

        self._setup_ui()
        self.retranslate_ui()
        self._wire_internal_signals()
        auto_set_object_names(self)
        self._apply_default_state()

    # ------------------------------------------------------------------ #
    # 键盘遍历顺序
    # ------------------------------------------------------------------ #
    def focus_first(self) -> bool:
        """把焦点交给表单第一个可编辑字段（打开草稿后可以直接打字）。"""
        self.title_line_edit.setFocus(Qt.FocusReason.OtherFocusReason)
        return True

    def tab_order(self) -> list[QWidget]:
        """表单内的键盘遍历顺序（Tab / 方向键），按视觉阅读顺序。

        控件创建顺序不等于阅读顺序（可勾选的触发分组在代码里建得早，
        视觉上却在最下面），所以这里把顺序显式写出来，由外层页面用它
        串起整条 Tab 链（见 ``IngestSource._setup_tab_order``）。

        顺序：元信息 → 导入源 → 导入规则 → 触发器（定时 → 设备插入）。
        """
        return [
            # ---- 元信息 ----
            self.title_line_edit,
            self.description_line_edit,
            self.tags_view,
            self.tags_line_edit,
            self.tags_button,
            # ---- 导入源 ----
            self.source_path_line_edit,
            self.source_path_browser_button,
            self.file_type_list_view,
            self.file_type_line_edit,
            self.file_type_add_button,
            self.file_type_check_s_radio_button,
            self.file_type_check_mg_radio_button,
            self.subfolder_recursion_check_box,
            self.subfolder_recursion_depth_check_box,
            self.subfolder_recursion_depth_spin_box,
            # ---- 导入规则：列表 → 工具条 → 单条编辑器 ----
            self.import_rules_view,
            self.rules_add_button,
            self.rules_remove_button,
            self.rules_move_up_button,
            self.rules_move_down_button,
            self.rule_name_edit,
            self.rule_dirs_edit,
            self.rule_names_edit,
            *self.rule_suffixes_widget.focusables(),
            *self.rule_set_widget.focusables(),
            *self.rule_albums_widget.focusables(),
            *self.rule_tags_widget.focusables(),
            # ---- 触发器：定时更新 ----
            self.grp_scheduled,
            self.update_mode_combo,
            self.scheduled_time_edit,
            self.interval_time_edit,
            # ---- 触发器：设备插入 ----
            self.grp_device_insertion_trigger,
            self.device_combo,
            self.auto_mount_checkbox,
            self.mount_point_edit,
            self.fs_type_combo,
            self.mount_options_edit,
        ]

    # ------------------------------------------------------------------ #
    # 布局
    # ------------------------------------------------------------------ #
    def _setup_ui(self) -> None:
        """创建所有控件并设置布局。"""
        self.main_layout = QVBoxLayout(self)

        # ---- 元信息 ----
        self.grp_meta = QGroupBox()
        self.grp_meta_layout = QFormLayout(self.grp_meta)

        self.title_layout = QHBoxLayout()
        self.title_label = QLabel(self.grp_meta)
        self.title_line_edit = QLineEdit(self.grp_meta)

        self.title_layout.addWidget(self.title_line_edit)

        self.description_layout = QHBoxLayout()
        self.description_label = QLabel(self.grp_meta)
        self.description_line_edit = QLineEdit(self.grp_meta)

        self.description_layout.addWidget(self.description_line_edit)

        self.tags_layout = QHBoxLayout()
        self.tags_label = QLabel(self.grp_meta)
        self.tags_view = QListView(self.grp_meta)
        self.tags_line_edit = QLineEdit(self.grp_meta)
        self.tags_button = QPushButton(self.grp_meta)

        self.tags_view.setFlow(QListView.Flow.LeftToRight)
        self.tags_view.setWrapping(True)
        self.tags_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.tags_view.setViewMode(QListView.ViewMode.IconMode)
        self.tags_view.setSpacing(4)
        self.tags_view.setFixedHeight(40)
        # 只读展示：禁掉双击 / F2 误编辑；Tab 可聚焦与选中高亮保持不变
        self.tags_view.setEditTriggers(QListView.EditTrigger.NoEditTriggers)
        self.tags_view.installEventFilter(self)

        self.tags_layout.addWidget(self.tags_view)
        self.tags_layout.addWidget(self.tags_line_edit)
        self.tags_layout.addWidget(self.tags_button)

        self.grp_meta_layout.addRow(self.title_label, self.title_layout)
        self.grp_meta_layout.addRow(
            self.description_label, self.description_layout)
        self.grp_meta_layout.addRow(self.tags_label, self.tags_layout)

        # ---- 摄入源 ----
        self.grp_source = QGroupBox()
        self.grp_source_layout = QFormLayout(self.grp_source)

        # 源路径
        self.source_path_line_edit = QLineEdit(self.grp_source)
        self.source_path_browser_button = QPushButton(self.grp_source)
        self.source_path_label = QLabel(self.grp_source)

        self.source_path_line_edit_layout = QHBoxLayout()
        self.source_path_line_edit_layout.addWidget(
            self.source_path_line_edit, 1)
        self.source_path_line_edit_layout.addWidget(
            self.source_path_browser_button)

        # 文件类型
        self.file_type_label = QLabel(self.grp_source)
        self.file_type_list_view = QListView(self.grp_source)
        self.file_type_line_edit = QLineEdit(self.grp_source)
        self.file_type_add_button = QPushButton(self.grp_source)

        self.file_type_list_view.setFlow(QListView.Flow.LeftToRight)
        self.file_type_list_view.setWrapping(True)
        self.file_type_list_view.setResizeMode(QListView.ResizeMode.Adjust)
        self.file_type_list_view.setViewMode(QListView.ViewMode.IconMode)
        self.file_type_list_view.setSpacing(4)
        self.file_type_list_view.setFixedHeight(40)
        # 只读展示：禁掉双击 / F2 误编辑；Tab 可聚焦与选中高亮保持不变
        self.file_type_list_view.setEditTriggers(
            QListView.EditTrigger.NoEditTriggers)
        self.file_type_list_view.installEventFilter(self)

        self.file_type_layout = QHBoxLayout()
        self.file_type_layout.addWidget(self.file_type_list_view, 2)
        self.file_type_layout.addWidget(self.file_type_line_edit, 1)
        self.file_type_layout.addWidget(self.file_type_add_button)

        # 文件类型校验方式
        self.file_type_check_widget = QWidget(self.grp_source)
        self.file_type_check_layout = QHBoxLayout(self.file_type_check_widget)
        self.file_type_check_label = QLabel(self.grp_source)
        self.file_type_check_s_radio_button = QRadioButton(self.grp_source)
        self.file_type_check_mg_radio_button = QRadioButton(self.grp_source)

        self.file_type_check_layout.setContentsMargins(0, 0, 0, 0)
        self.file_type_check_layout.addWidget(
            self.file_type_check_s_radio_button)
        self.file_type_check_layout.addWidget(
            self.file_type_check_mg_radio_button)

        # 子文件夹递归
        self.subfolder_recursion_label = QLabel(self.grp_source)
        self.subfolder_recursion_check_box = QCheckBox(self.grp_source)

        self.subfolder_recursion_layout = QHBoxLayout()
        self.subfolder_recursion_layout.addWidget(
            self.subfolder_recursion_check_box)
        self.subfolder_recursion_layout.addStretch(1)

        # 递归深度
        self.subfolder_recursion_depth_label = QLabel(self.grp_source)
        self.subfolder_recursion_depth_check_box = QCheckBox(self.grp_source)
        self.subfolder_recursion_depth_spin_box = QSpinBox(self.grp_source)

        self.subfolder_recursion_depth_spin_box.setRange(0, 16777215)

        self.subfolder_recursion_depth_layout = QHBoxLayout()
        self.subfolder_recursion_depth_layout.addWidget(
            self.subfolder_recursion_depth_check_box)
        self.subfolder_recursion_depth_layout.addWidget(
            self.subfolder_recursion_depth_spin_box)
        self.subfolder_recursion_depth_layout.addStretch(1)

        self.grp_source_layout.addRow(
            self.source_path_label, self.source_path_line_edit_layout)
        self.grp_source_layout.addRow(
            self.file_type_label, self.file_type_layout)
        self.grp_source_layout.addRow(
            self.file_type_check_label, self.file_type_check_widget)
        self.grp_source_layout.addRow(
            self.subfolder_recursion_label, self.subfolder_recursion_layout)
        self.grp_source_layout.addRow(
            self.subfolder_recursion_depth_label,
            self.subfolder_recursion_depth_layout)

        spacer = QWidget()
        spacer.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Expanding)
        self.grp_source_layout.addRow(spacer)

        # ---- 导入规则（JSON 文本：形状由用户定义，见模块 docstring）----
        self.grp_rules = QGroupBox(self)
        self.grp_rules_layout = QVBoxLayout(self.grp_rules)

        self.rules_hint_label = QLabel(self.grp_rules)
        self.rules_hint_label.setWordWrap(True)

        # 列表：一行一条规则，行内左右两格由派生委托画（左条件 / 右处理）。
        self._rules_delegate = ImportRuleDelegate()
        self.import_rules_view = GridTable(
            self.grp_rules, delegate=self._rules_delegate)
        self.import_rules_view.setObjectName("ImportRulesGrid")
        self.import_rules_view.setModel(self._rules_model)
        # 行底色 / 文字色 / 选中色：**与设置页那张栅格表同一份调色板 + QSS**。
        # 委托铺底用的是 ``option.palette``（不读 QSS），主题又是一套深色 QSS，
        # 不显式给调色板就会画出一块"白底黑字"的行，跟整个面板对不上。
        self.import_rules_view.setPalette(
            row_palette(self.import_rules_view.palette()))
        self.import_rules_view.setStyleSheet(GRID_QSS)
        # 列宽必须恒等于视口宽：栅格按 ``option.rect.width()/12`` 算，
        # 列比视口宽一点右边的格子就会被裁掉（与设置页同一条约定）。
        self.import_rules_view.horizontalHeader().setStretchLastSection(True)
        self.import_rules_view.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 行只读：编辑走下面的单条编辑器，不在行里开编辑器。
        self.import_rules_view.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers)
        self.import_rules_view.setMinimumHeight(96)

        # 工具条：增删 / 排序（纯视图操作）
        self.rules_toolbar_layout = QHBoxLayout()
        self.rules_add_button = QPushButton(self.grp_rules)
        self.rules_remove_button = QPushButton(self.grp_rules)
        self.rules_move_up_button = QPushButton(self.grp_rules)
        self.rules_move_down_button = QPushButton(self.grp_rules)
        self.rules_count_label = QLabel(self.grp_rules)
        self._install_rules_render_fallback()
        self.rules_toolbar_layout.addWidget(self.rules_add_button)
        self.rules_toolbar_layout.addWidget(self.rules_remove_button)
        self.rules_toolbar_layout.addWidget(self.rules_move_up_button)
        self.rules_toolbar_layout.addWidget(self.rules_move_down_button)
        self.rules_toolbar_layout.addStretch(1)
        self.rules_toolbar_layout.addWidget(self.rules_count_label)

        # 选中规则的编辑器：**每一格都是下拉 / 输入**（选项就那几个，不该让人
        # 手写 JSON）。相簿 / 标签的候选由 presenter 从库里取来喂进来
        # （``set_rule_candidates``）；字段名来自 ``AssetCreate`` 的列。
        self.import_rules_form = QFormLayout()

        self.rule_name_edit = QLineEdit(self.grp_rules)
        self.rule_dirs_edit = QLineEdit(self.grp_rules)
        self.rule_names_edit = QLineEdit(self.grp_rules)

        self.rule_suffixes_label = QLabel(self.grp_rules)
        self.rule_suffixes_widget = _ValueListEditor(self.grp_rules)
        self.rule_suffixes_layout = self.rule_suffixes_widget.layout()

        self.rule_set_label = QLabel(self.grp_rules)
        self.rule_set_widget = _FieldValueEditor(self.grp_rules)
        self.rule_set_layout = self.rule_set_widget.layout()

        self.rule_albums_label = QLabel(self.grp_rules)
        self.rule_albums_widget = _ValueListEditor(self.grp_rules)
        self.rule_albums_layout = self.rule_albums_widget.layout()

        self.rule_tags_label = QLabel(self.grp_rules)
        self.rule_tags_widget = _ValueListEditor(self.grp_rules)
        self.rule_tags_layout = self.rule_tags_widget.layout()

        # 后缀候选是"常见图片 / 视频后缀"，与 DB 无关；相簿 / 标签的候选来自
        # presenter（库里有什么就选什么，也可以手写 —— 写新的会按规则建出来）。
        self.rule_suffixes_widget.set_candidates(_DEFAULT_SUFFIXES)

        self.rule_name_label = QLabel(self.grp_rules)
        self.rule_dirs_label = QLabel(self.grp_rules)
        self.rule_names_label = QLabel(self.grp_rules)
        self.import_rules_form.addRow(self.rule_name_label, self.rule_name_edit)
        self.import_rules_form.addRow(self.rule_dirs_label, self.rule_dirs_edit)
        self.import_rules_form.addRow(
            self.rule_names_label, self.rule_names_edit)
        self.import_rules_form.addRow(
            self.rule_suffixes_label, self.rule_suffixes_widget)
        self.import_rules_form.addRow(self.rule_set_label, self.rule_set_widget)
        self.import_rules_form.addRow(
            self.rule_albums_label, self.rule_albums_widget)
        self.import_rules_form.addRow(self.rule_tags_label, self.rule_tags_widget)

        # 校验反馈：文字由 presenter 通过 ``set_import_rules_status`` 写入
        # （解析属于 DTO 层，视图不重复实现一份规则形状）。
        self.import_rules_status_label = QLabel(self.grp_rules)
        self.import_rules_status_label.setWordWrap(True)

        # 竖排：详情面板只有 ~360px 宽，列表与表单并排会挤成两条缝；
        # 面板本身可滚动，上下叠放反而更好读。
        self.grp_rules_layout.addWidget(self.rules_hint_label)
        self.grp_rules_layout.addWidget(self.import_rules_view, 1)
        self.grp_rules_layout.addLayout(self.import_rules_form)
        self.grp_rules_layout.addLayout(self.rules_toolbar_layout)
        self.grp_rules_layout.addWidget(self.import_rules_status_label)

        # ---- 触发器 ----
        self.grp_triggers = QGroupBox(self)
        self.grp_triggers_layout = QVBoxLayout(self.grp_triggers)

        self.grp_scheduled = QGroupBox(self.grp_triggers)
        self.grp_scheduled.setCheckable(True)
        self.grp_scheduled_layout = QVBoxLayout(self.grp_scheduled)

        self.update_mode_layout = QHBoxLayout()
        self.update_mode_label = QLabel(self.grp_scheduled)
        self.update_mode_combo = QComboBox(self.grp_scheduled)
        self.update_mode_layout.addWidget(self.update_mode_label, 2)
        self.update_mode_layout.addWidget(self.update_mode_combo)

        self.scheduled_time_layout = QHBoxLayout()
        self.scheduled_time_label = QLabel(self.grp_scheduled)
        self.scheduled_time_edit = QLineEdit(self.grp_scheduled)

        self.scheduled_time_layout.addWidget(self.scheduled_time_label, 2)
        self.scheduled_time_layout.addWidget(self.scheduled_time_edit)

        self.interval_time_layout = QHBoxLayout()
        self.interval_time_label = QLabel(self.grp_scheduled)
        self.interval_time_edit = QLineEdit(self.grp_scheduled)

        self.interval_time_layout.addWidget(self.interval_time_label, 2)
        self.interval_time_layout.addWidget(self.interval_time_edit)

        self.grp_scheduled_layout.addLayout(self.update_mode_layout)
        self.grp_scheduled_layout.addLayout(self.scheduled_time_layout)
        self.grp_scheduled_layout.addLayout(self.interval_time_layout)

        # ---- 设备插入触发器 ----
        self.grp_device_insertion_trigger = QGroupBox(self.grp_triggers)
        self.grp_device_insertion_trigger.setCheckable(True)
        self.grp_device_insertion_layout = QVBoxLayout(
            self.grp_device_insertion_trigger)

        self.device_layout = QHBoxLayout()
        self.device_label = QLabel(self.grp_device_insertion_trigger)
        # 可编辑：设备标识允许手写（UUID=… / /dev/sda1 / //server/share），
        # 下拉项只是"当前机器上看得见的设备"的便利入口。
        self.device_combo = QComboBox(self.grp_device_insertion_trigger)
        self.device_combo.setEditable(True)
        self.device_layout.addWidget(self.device_label, 2)
        self.device_layout.addWidget(self.device_combo)

        self.auto_mount_layout = QHBoxLayout()
        self.auto_mount_label = QLabel(self.grp_device_insertion_trigger)
        self.auto_mount_checkbox = QCheckBox(self.grp_device_insertion_trigger)
        self.auto_mount_layout.addWidget(self.auto_mount_label, 2)
        self.auto_mount_layout.addWidget(self.auto_mount_checkbox)

        self.mount_point_layout = QHBoxLayout()
        self.mount_point_label = QLabel(self.grp_device_insertion_trigger)
        self.mount_point_edit = QLineEdit(self.grp_device_insertion_trigger)

        self.mount_point_layout.addWidget(self.mount_point_label, 2)
        self.mount_point_layout.addWidget(self.mount_point_edit)

        self.fs_type_layout = QHBoxLayout()
        self.fs_type_label = QLabel(self.grp_device_insertion_trigger)
        self.fs_type_combo = QComboBox(self.grp_device_insertion_trigger)
        # 可编辑：留空 = 让系统探测（大多数情况的最优解）
        self.fs_type_combo.setEditable(True)
        self.fs_type_layout.addWidget(self.fs_type_label, 2)
        self.fs_type_layout.addWidget(self.fs_type_combo)

        self.mount_options_layout = QHBoxLayout()
        self.mount_options_label = QLabel(self.grp_device_insertion_trigger)
        self.mount_options_edit = QLineEdit(self.grp_device_insertion_trigger)
        self.mount_options_layout.addWidget(self.mount_options_label, 2)
        self.mount_options_layout.addWidget(self.mount_options_edit)

        self.grp_device_insertion_layout.addLayout(self.device_layout)
        self.grp_device_insertion_layout.addLayout(self.auto_mount_layout)
        self.grp_device_insertion_layout.addLayout(self.mount_point_layout)
        self.grp_device_insertion_layout.addLayout(self.fs_type_layout)
        self.grp_device_insertion_layout.addLayout(self.mount_options_layout)

        self.grp_triggers_layout.addWidget(self.grp_scheduled)
        self.grp_triggers_layout.addWidget(self.grp_device_insertion_trigger)

        # ---- 组装 ----
        self.main_layout.addWidget(self.grp_meta)
        self.main_layout.addWidget(self.grp_source)
        self.main_layout.addWidget(self.grp_rules)
        self.main_layout.addWidget(self.grp_triggers)
        self.main_layout.addStretch()

        # 可勾选分组：方向键要能进出它们的子控件（见 _group_key_press）
        for group in self._checkable_groups():
            group.installEventFilter(self)

    # ------------------------------------------------------------------ #
    # 文案
    # ------------------------------------------------------------------ #
    def retranslate_ui(self) -> None:
        """重新应用全部文案 / 占位提示（语言切换时由 TranslationManager 调用）。

        注意：下拉框的条目要按索引改文案，否则会把用户的当前选择重置回第一项。
        """
        # ---- meta ----
        self.grp_meta.setTitle(self.tr("Meta info"))
        self.title_label.setText(self.tr("Title"))
        self.title_line_edit.setPlaceholderText(self.tr("New ingest source"))
        self.description_label.setText(self.tr("Description"))
        self.description_line_edit.setPlaceholderText(self.tr("Example"))
        self.tags_label.setText(self.tr("Tags:"))
        self.tags_line_edit.setPlaceholderText(self.tr("Tag 1"))
        self.tags_button.setText(self.tr("Add"))

        # ---- source ----
        self.grp_source.setTitle(self.tr("Ingest Source"))
        self.source_path_browser_button.setText(self.tr("Browse"))
        self.source_path_label.setText(self.tr("Source path (library path)"))
        self.file_type_label.setText(self.tr("File type(s)"))
        self.file_type_add_button.setText(self.tr("Add"))
        self.file_type_check_label.setText(
            self.tr("File type verification method"))
        self.file_type_check_s_radio_button.setText(self.tr("Suffix check"))
        self.file_type_check_mg_radio_button.setText(
            self.tr("Magic number check"))
        self.subfolder_recursion_label.setText(
            self.tr("Subfolder recursion"))
        self.subfolder_recursion_depth_label.setText(
            self.tr("Subfolder recursion depth"))
        self.subfolder_recursion_depth_check_box.setText(self.tr("No limit"))

        # ---- 导入规则 ----
        self.grp_rules.setTitle(self.tr("Import rules"))
        self.rules_hint_label.setText(self.tr(
            "Applied before an asset is written. Each row is one rule: the "
            "left half is when it matches (parent dirs relative to the "
            "source path / logical name without suffix / suffixes), the "
            "right half is what it does (rewrite fields, add to albums, "
            "attach tags). Edit the selected rule as JSON below."))
        self.rules_add_button.setText(self.tr("Add"))
        self.rules_remove_button.setText(self.tr("Remove"))
        self.rules_move_up_button.setText(self.tr("Up"))
        self.rules_move_down_button.setText(self.tr("Down"))

        # ---- 选中规则的编辑表单 ----
        self.rule_name_edit.setPlaceholderText(self.tr("optional label"))
        self.rule_dirs_edit.setPlaceholderText(
            self.tr("walls, hyprland/*"))
        self.rule_names_edit.setPlaceholderText(
            self.tr("catppuccin-*, screenshot.*"))
        self.rule_suffixes_label.setText(self.tr("Suffixes"))
        self.rule_albums_label.setText(self.tr("Add to albums"))
        self.rule_tags_label.setText(self.tr("Attach tags"))
        self.rule_set_label.setText(self.tr("Rewrite fields"))
        for label, text in (
            (self.rule_name_label, self.tr("Name")),
            (self.rule_dirs_label, self.tr("Parent dirs")),
            (self.rule_names_label, self.tr("Logical names")),
        ):
            label.setText(text)
        for editor, placeholder in (
            (self.rule_suffixes_widget, self.tr("any suffix")),
            (self.rule_albums_widget, self.tr("album title")),
            (self.rule_tags_widget, self.tr("tag path")),
        ):
            editor.combo.lineEdit().setPlaceholderText(placeholder)
            editor.add_button.setText(self.tr("Add"))
            editor.set_no_values_text(self.tr("not set"))
        self.rule_set_widget.add_button.setText(self.tr("Add"))
        self.rule_set_widget.set_no_values_text(self.tr("not set"))
        self.set_rules_count(self._rules_model.rowCount())

        # ---- triggers ----
        self.grp_triggers.setTitle(self.tr("Triggers"))
        self.grp_scheduled.setTitle(self.tr("Scheduled update"))
        self.update_mode_label.setText(self.tr("Mode"))
        self._retranslate_update_mode_combo()
        self.scheduled_time_label.setText(self.tr("Scheduled time"))
        self.scheduled_time_edit.setPlaceholderText("HH:MM")
        self.interval_time_label.setText(self.tr("Interval time"))
        self.interval_time_edit.setPlaceholderText(self.tr("e.g., 30m or 1h"))

        self.grp_device_insertion_trigger.setTitle(
            self.tr("Device insertion trigger"))
        self.device_label.setText(self.tr("Device"))
        self.device_combo.lineEdit().setPlaceholderText(
            self.tr("UUID=… or /dev/sda1"))
        self.auto_mount_label.setText(
            self.tr("Auto-mount when the device is attached "
                    "(asks for permission)"))
        self.mount_point_label.setText(self.tr("Mount point"))
        self.mount_point_edit.setPlaceholderText(
            "/media/example/auto_import")
        self.fs_type_label.setText(self.tr("File system"))
        self.fs_type_combo.lineEdit().setPlaceholderText(
            self.tr("auto"))
        self.mount_options_label.setText(self.tr("Mount options"))
        self.mount_options_edit.setPlaceholderText(
            "uid=1000,gid=1000,utf8")
        self._retranslate_fs_type_combo()

    # ------------------------------------------------------------------ #
    # 导入规则（JSON 文本）：读写 + 校验反馈
    # ------------------------------------------------------------------ #
    def set_rule_formatter(self, formatter) -> None:
        """注入"一条规则 → 一行两段文字"的格式化器（presenter 装配时调）。

        视图 / 模型都不认识规则语义（见 ``ui/model/import_rules.py`` 的分层
        说明）：谁认识 service 谁提供这个函数，列表只管摆格子。
        """
        self._rules_model.set_format_rule(formatter)
        self._select_rule(self.selected_import_rule_index())
        self._sync_rules_toolbar()

    def set_import_rules(
            self, rules, *, selected: int | None = None,
    ) -> None:
        """整表替换规则（打开详情 / 回填表单时用）。

        ``selected`` 指定回填后选中哪一条；缺省保持"选第一条（有的话）"。
        """
        self._rules_model.set_rules(rules)
        self._select_rule(
            selected if selected is not None else (
                0 if self._rules_model.rowCount() else -1)
        )
        self._sync_rules_toolbar()

    def import_rules(self) -> list[dict]:
        """当前规则数组（一份副本；写回 DTO 由 presenter 负责）。"""
        return self._rules_model.rules()

    def import_rules_count(self) -> int:
        return self._rules_model.rowCount()

    def selected_import_rule_index(self) -> int:
        """当前选中的规则行号；没有选中返回 ``-1``。"""
        indexes = self.import_rules_view.selectionModel().selectedRows()
        if indexes:
            return int(indexes[0].row())
        index = self.import_rules_view.currentIndex()
        return int(index.row()) if index.isValid() else -1

    def selected_import_rule(self) -> dict | None:
        """当前选中那条的原始规则（没有选中返回 ``None``）。"""
        rule = self._rules_model.rule_at(self.selected_import_rule_index())
        return None if rule is None else dict(rule)

    def set_rule_candidates(
            self, *, albums=None, tags=None, set_fields=None,
    ) -> None:
        """喂下拉候选（presenter 从库里取；不传的一律保持不变）。

        * ``albums``     —— 相簿标题（``ViewService`` 读出来的那些）；
        * ``tags``       —— 标签**路径**（``旅行/日本``，与规则里写的一致）；
        * ``set_fields`` —— ``[(列名, 类型说明), ...]``，来自 ``AssetCreate``。

        候选只是便利：下拉可编辑，库里没有的标题 / 路径照样能手写
        （导入时会 ensure 成真对象）。
        """
        if albums is not None:
            self.rule_albums_widget.set_candidates(albums)
        if tags is not None:
            self.rule_tags_widget.set_candidates(tags)
        if set_fields is not None:
            self.rule_set_widget.set_field_candidates(set_fields)

    def current_import_rule(self) -> dict:
        """编辑器里拼出来的那条规则（选中行的"未提交版本"）。"""
        return self._compose_rule()

    def import_rule_row_text(self, row: int) -> tuple[str, str]:
        """第 ``row`` 行**实际画出来的** ``(条件, 处理)``（用例 / 排错用）。

        走模型的 ``DataRole``：占位文案（"没配处理" / "读不懂"）与翻译都在
        那一层落定，这里看到的就是委托看到的。
        """
        index = self._rules_model.index(row, 0)
        if not index.isValid():
            return "", ""
        cells = self._rules_model.data(index, DataRole) or {}
        return str(cells.get("conditions", "")), str(cells.get("actions", ""))

    def set_import_rules_status(self, message: str, *, ok: bool = True) -> None:
        """显示一行校验反馈（``ok=False`` 时加一个"无效"前缀提示）。

        不在这里做解析：规则形状的唯一实现在 ``dto/source/command.py``
        （``import_rules_from_text``），视图只负责把结果写给人看。
        """
        text = (message or "").strip()
        if not text:
            self.import_rules_status_label.setText("")
            self.import_rules_status_label.setToolTip("")
            return
        if not ok:
            # ``tr`` 单独取一次（不要塞进 f-string：``lupdate`` 扫不到）。
            prefix = self.tr("Invalid rule:")
            text = f"{prefix} {text}"
        self.import_rules_status_label.setText(text)
        self.import_rules_status_label.setToolTip(text)

    def import_rules_status(self) -> str:
        """当前状态行文字（用例 / 排错用）。"""
        return self.import_rules_status_label.text()

    def set_rules_count(self, count: int) -> None:
        """工具条右侧的"N 条规则"（文案在视图层，presenter 只报数字）。"""
        self.rules_count_label.setText(
            "" if count <= 0 else self.tr("Rules: {count}").format(count=count)
        )

    # ---- 列表的纯视图操作（增删 / 排序）----
    def add_import_rule(self, rule=None) -> int:
        """在选中行之后插入一条新规则并选中它，返回行号。"""
        row = self.selected_import_rule_index()
        position = self._rules_model.insert_rule(
            None if row < 0 else row + 1, rule)
        self._select_rule(position)
        self._sync_rules_toolbar()
        return position

    def remove_current_import_rule(self) -> int:
        """删掉选中那条，返回删完之后选中的行号（空表时 ``-1``）。"""
        row = self.selected_import_rule_index()
        if row < 0:
            return -1
        self._rules_model.remove_rule(row)
        target = min(row, self._rules_model.rowCount() - 1)
        self._select_rule(target)
        self._sync_rules_toolbar()
        return target

    def move_current_import_rule(self, delta: int) -> int:
        """把选中那条上移 / 下移，返回移动后的行号。"""
        row = self.selected_import_rule_index()
        if row < 0:
            return -1
        target = self._rules_model.move_rule(row, delta)
        self._select_rule(target)
        self._sync_rules_toolbar()
        return target

    def _select_rule(self, row: int) -> None:
        """选中第 ``row`` 条，并把它的内容填进下面的编辑表单。"""
        if row < 0 or row >= self._rules_model.rowCount():
            self.import_rules_view.clearSelection()
            self._load_rule_into_controls(None)
            return
        index = self._rules_model.index(row, 0)
        self.import_rules_view.setCurrentIndex(index)
        self.import_rules_view.selectRow(row)
        self._load_rule_into_controls(self._rules_model.rule_at(row))

    def _compose_rule(self) -> dict:
        """把编辑表单拼成一条规则 dict（空的部分不写键）。"""
        rule: dict = {}
        name = self.rule_name_edit.text().strip()
        if name:
            rule["name"] = name

        match: dict = {}
        dirs = _split_csv(self.rule_dirs_edit.text())
        if dirs:
            match["parent_dirs"] = dirs
        names = _split_csv(self.rule_names_edit.text())
        if names:
            match["names"] = names
        suffixes = self.rule_suffixes_widget.values()
        if suffixes:
            match["suffixes"] = suffixes
        if match:
            rule["match"] = match

        fields = self.rule_set_widget.entries()
        if fields:
            rule["set"] = fields
        albums = self.rule_albums_widget.values()
        if albums:
            rule["albums"] = albums
        tags = self.rule_tags_widget.values()
        if tags:
            rule["tags"] = tags
        return rule

    def _load_rule_into_controls(self, rule) -> None:
        """把一条规则填进编辑表单（屏蔽提交：这是回填，不是用户改动）。"""
        self._loading = True
        try:
            current = dict(rule) if rule is not None else {}
            match = current.get("match")
            match = match if isinstance(match, dict) else {}

            self.rule_name_edit.setText(str(current.get("name") or ""))
            self.rule_dirs_edit.setText(
                ", ".join(str(v) for v in match.get("parent_dirs") or ()))
            self.rule_names_edit.setText(
                ", ".join(str(v) for v in match.get("names") or ()))
            self.rule_suffixes_widget.set_values(match.get("suffixes") or ())
            self.rule_set_widget.set_entries(current.get("set") or {})
            self.rule_albums_widget.set_values(current.get("albums") or ())
            self.rule_tags_widget.set_values(current.get("tags") or ())
        finally:
            self._loading = False

    def _on_rule_controls_changed(self, *_args) -> None:
        """表单里任何一格变了 → 立刻写回选中行（列表的行跟着重画）。"""
        if self._loading:
            return
        row = self.selected_import_rule_index()
        if row < 0:
            return
        self._rules_model.set_rule(row, self._compose_rule())
        self.clear_import_rules_status()
        self._sync_rules_toolbar()

    def _sync_rules_toolbar(self) -> None:
        """按"选没选中 / 能不能再挪"刷新按钮状态与条数。"""
        row = self.selected_import_rule_index()
        count = self._rules_model.rowCount()
        self.rules_remove_button.setEnabled(row >= 0)
        self.rules_move_up_button.setEnabled(row > 0)
        self.rules_move_down_button.setEnabled(0 <= row < count - 1)
        self.set_rules_count(count)

    def clear_import_rules_status(self) -> None:
        """清掉状态行（关闭详情 / 复位表单时用）。"""
        self.set_import_rules_status("")

    def set_device_candidates(self, candidates) -> None:
        """回填设备候选（``[(值, 展示文本), ...]``），保留用户已输入的内容。

        视图只存**数据**，不探测系统：设备清单由 presenter 通过
        ``albuswall.infrastructure.mount`` 取来再喂进来（见
        ``ui/presenter/source_form.py``）。下拉框始终可编辑 —— 设备可能没插、
        也可能要用 ``UUID=`` 手写，候选只是便利。
        """
        typed = self.device_combo.currentText()
        blocked = self.device_combo.blockSignals(True)
        try:
            self.device_combo.clear()
            for value, text in candidates:
                self.device_combo.addItem(str(text), str(value))
            self.device_combo.setEditText(typed)
        finally:
            self.device_combo.blockSignals(blocked)

    def _retranslate_fs_type_combo(self) -> None:
        """补几个常见文件系统类型作为下拉候选（可编辑，空白 = 自动探测）。

        只填**数据**（``itemData``），不动用户已经手写的内容：这是提示，
        不是白名单 —— 任何 ``mount -t`` 认得的类型都允许手输。
        """
        common = ("auto", "ntfs", "ntfs3", "vfat", "exfat", "ext4",
                  "nfs", "cifs")
        blocked = self.fs_type_combo.blockSignals(True)
        try:
            typed = self.fs_type_combo.currentText()
            self.fs_type_combo.clear()
            self.fs_type_combo.addItems(list(common))
            self.fs_type_combo.setCurrentIndex(0 if not typed else -1)
            self.fs_type_combo.setEditText(typed)
        finally:
            self.fs_type_combo.blockSignals(blocked)

    def _retranslate_update_mode_combo(self) -> None:
        """重写「更新模式」两个条目，保留当前选择。"""
        labels = (self.tr("Scheduled time"), self.tr("Interval time"))
        blocked = self.update_mode_combo.blockSignals(True)
        try:
            current = self.update_mode_combo.currentIndex()
            if self.update_mode_combo.count() == 0:
                for label in labels:
                    self.update_mode_combo.addItem(label)
                self.update_mode_combo.setCurrentIndex(0)
            else:
                for index, label in enumerate(labels):
                    if index < self.update_mode_combo.count():
                        self.update_mode_combo.setItemText(index, label)
                self.update_mode_combo.setCurrentIndex(current)
        finally:
            self.update_mode_combo.blockSignals(blocked)

    # ------------------------------------------------------------------ #
    # 内部连线
    # ------------------------------------------------------------------ #
    def _wire_internal_signals(self) -> None:
        self.tags_view.setModel(self._tags_model)
        self.file_type_list_view.setModel(self._file_types_model)

        self.tags_button.clicked.connect(self._on_add_tag)
        self.tags_line_edit.returnPressed.connect(self._on_add_tag)
        self.file_type_add_button.clicked.connect(self._on_add_file_type)
        self.file_type_line_edit.returnPressed.connect(self._on_add_file_type)

        self.source_path_browser_button.clicked.connect(
            self._on_browse_source_path)
        self.update_mode_combo.currentIndexChanged.connect(
            self._on_update_mode_changed)
        self.grp_device_insertion_trigger.toggled.connect(
            lambda checked: (
                self.device_candidates_requested.emit() if checked else None
            ))
        self.subfolder_recursion_depth_check_box.toggled.connect(
            lambda checked: self.subfolder_recursion_depth_spin_box.setEnabled(
                not checked))

        # 导入规则：按钮 = 增删 / 排序；选中行变化 → 换编辑表单里的那条。
        for editor in (self.rule_suffixes_widget, self.rule_set_widget,
                       self.rule_albums_widget, self.rule_tags_widget):
            editor.changed.connect(self._on_rule_controls_changed)
        self.rule_name_edit.textChanged.connect(self._on_rule_controls_changed)
        self.rule_dirs_edit.textChanged.connect(self._on_rule_controls_changed)
        self.rule_names_edit.textChanged.connect(self._on_rule_controls_changed)
        self.rules_add_button.clicked.connect(
            lambda: self.add_import_rule())
        self.rules_remove_button.clicked.connect(
            lambda: self.remove_current_import_rule())
        self.rules_move_up_button.clicked.connect(
            lambda: self.move_current_import_rule(-1))
        self.rules_move_down_button.clicked.connect(
            lambda: self.move_current_import_rule(1))
        self.import_rules_view.doubleClicked.connect(self._on_rule_activated)
        selection = self.import_rules_view.selectionModel()
        if selection is not None:
            selection.selectionChanged.connect(self._on_rule_selection_changed)

    def _install_rules_render_fallback(self) -> None:
        """栅格委托"离屏 ``render()`` 不落笔"的兜底（与设置页同一份实现）。

        那个坑与平台相关：委托照常被调用、几何全对、屏幕空白，而真子控件正常。
        设置页把它封装成了 ``install_grab_painter``（先抓 pixmap 再贴）。这里按
        **委托实例**安装，只影响这张表；取不到 / 装不上就退回默认绘制，
        绝不让"画得出来但列表空白"变成启动错误。
        """
        try:
            from ...setting.render_mode import install_grab_painter
        except Exception:  # noqa: BLE001 —— 兜底能力缺失不影响功能
            return
        try:
            install_grab_painter(self._rules_delegate)
        except Exception:  # noqa: BLE001 —— 同上：退回默认绘制
            return

    def _on_rule_selection_changed(self, *_args) -> None:
        """选中行变了：把那条规则填进编辑表单，并刷新按钮状态。"""
        row = self.selected_import_rule_index()
        if row >= 0:
            self._load_rule_into_controls(self._rules_model.rule_at(row))
        # 换了一条规则，上一条的校验错误就不再适用。
        self.clear_import_rules_status()
        self._sync_rules_toolbar()

    def _on_rule_activated(self, index) -> None:
        """双击一行（或回车）：焦点交给编辑表单的第一格。"""
        if index is not None and index.isValid():
            self._select_rule(int(index.row()))
        self.rule_name_edit.setFocus(Qt.FocusReason.OtherFocusReason)

    def _apply_default_state(self) -> None:
        self._sync_rules_toolbar()
        self.file_type_check_s_radio_button.setChecked(True)
        self.subfolder_recursion_check_box.setChecked(False)
        self.subfolder_recursion_depth_check_box.setChecked(True)
        self.subfolder_recursion_depth_spin_box.setEnabled(False)
        self.update_mode_combo.setCurrentIndex(0)
        self._on_update_mode_changed(0)

    # ------------------------------------------------------------------ #
    # 小交互
    # ------------------------------------------------------------------ #
    def _on_add_tag(self) -> None:
        text = self.tags_line_edit.text().strip()
        if not text:
            return
        tags = self._tags_model.stringList()
        if text not in tags:
            tags.append(text)
            self._tags_model.setStringList(tags)
        self.tags_line_edit.clear()

    def _on_add_file_type(self) -> None:
        text = self.file_type_line_edit.text().strip()
        if not text:
            return
        if not text.startswith("."):
            text = "." + text
        types = self._file_types_model.stringList()
        if text not in types:
            types.append(text)
            self._file_types_model.setStringList(types)
        self.file_type_line_edit.clear()

    def _on_browse_source_path(self) -> None:
        path = QFileDialog.getExistingDirectory(
            self, self.tr("Select source directory"),
            self.source_path_line_edit.text() or "",
        )
        if path:
            self.source_path_line_edit.setText(path)

    def _on_update_mode_changed(self, index: int) -> None:
        is_interval = index == 1
        self.scheduled_time_edit.setVisible(not is_interval)
        self.scheduled_time_label.setVisible(not is_interval)
        self.interval_time_edit.setVisible(is_interval)
        self.interval_time_label.setVisible(is_interval)

    # ------------------------------------------------------------------ #
    # 键盘：两个只读列表的「移除」意图 + 可勾选分组的方向键进出口
    # ------------------------------------------------------------------ #
    def eventFilter(self, obj, event):  # noqa: N802 - Qt 命名
        """Delete / Backspace 在只读列表上抛移除意图（展示副本本身不动）。

        可勾选的触发分组额外接管方向键（见 :meth:`_group_key_press`）。
        """
        if event.type() == QEvent.Type.KeyPress:
            if obj in self._checkable_groups() and self._group_key_press(
                    obj, event):
                return True
            if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                if obj is self.tags_view:
                    self._emit_remove(self.tags_view, self.tag_remove_requested)
                    event.accept()
                    return True
                if obj is self.file_type_list_view:
                    self._emit_remove(self.file_type_list_view,
                                      self.file_type_remove_requested)
                    event.accept()
                    return True
        return super().eventFilter(obj, event)

    def _checkable_groups(self) -> tuple[QGroupBox, ...]:
        """可勾选的触发分组（键盘方向键要能进出它们的子控件）。"""
        return (self.grp_scheduled, self.grp_device_insertion_trigger)

    def _group_key_press(self, group: QGroupBox, event) -> bool:
        """分组上的方向键：下 / 右进第一格，上 / 左退回分组之前。

        Qt 的方向键焦点导航不处理 `QGroupBox` —— 焦点停在分组上就不再动，
        而分组里全是真控件（下拉框 / 输入框）。不接管的话键盘用户走到分组
        就再也进不去，只能靠 Tab 绕过去。分组没勾选时子控件是禁用的，
        此时什么都不做（保持「空格勾选」的原语义）。
        """
        mods = event.modifiers()
        if mods & (Qt.KeyboardModifier.ControlModifier
                   | Qt.KeyboardModifier.AltModifier
                   | Qt.KeyboardModifier.MetaModifier):
            return False
        key = event.key()
        if key in (Qt.Key.Key_Down, Qt.Key.Key_Right):
            target = (self._first_focusable_inside(group)
                      or self._focusable_after(group))
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Left):
            target = self._focusable_before(group)
        else:
            return False
        if target is None:
            return False
        target.setFocus(Qt.FocusReason.OtherFocusReason)
        event.accept()
        return True

    @staticmethod
    def _first_focusable_inside(root: QWidget) -> QWidget | None:
        """``root`` 子树里按焦点链顺序的第一个可落焦控件。"""
        widget = root
        for _ in range(512):
            following = widget.nextInFocusChain()
            if following is None:      # Qt 里不会发生；stub 把它声明成可空
                return None
            widget = following
            if widget is root:
                return None
            if root.isAncestorOf(widget) and IngestSourceDetailWidget._can_focus(
                    widget):
                return widget
        return None

    @staticmethod
    def _focusable_after(widget: QWidget) -> QWidget | None:
        """焦点链里 ``widget`` 子树之后最近的、不在它子树里的可落焦控件。"""
        current = widget
        for _ in range(512):
            following = current.nextInFocusChain()
            if following is None:      # Qt 里不会发生；stub 把它声明成可空
                return None
            current = following
            if current is widget:
                return None
            if (not widget.isAncestorOf(current)
                    and IngestSourceDetailWidget._can_focus(current)):
                return current
        return None

    @staticmethod
    def _focusable_before(widget: QWidget) -> QWidget | None:
        """焦点链里 ``widget`` 之前最近的、不在它子树里的可落焦控件。"""
        previous = widget
        for _ in range(512):
            preceding = previous.previousInFocusChain()
            if preceding is None:      # Qt 里不会发生；stub 把它声明成可空
                return None
            previous = preceding
            if previous is widget:
                return None
            if (not widget.isAncestorOf(previous)
                    and IngestSourceDetailWidget._can_focus(previous)):
                return previous
        return None

    @staticmethod
    def _can_focus(widget: QWidget) -> bool:
        """这个控件此刻能不能接住键盘焦点（与 Qt 的跳过规则同口径）。"""
        return (widget.isVisible()
                and widget.isEnabled()
                and widget.focusPolicy() != Qt.FocusPolicy.NoFocus)


    @staticmethod
    def _emit_remove(view: QListView, signal) -> None:
        """把「想移除这一项」按 DisplayRole 文本抛给外部；无选中项时什么也不做。"""
        index = view.currentIndex()
        if not index.isValid():
            return
        signal.emit(index.data(Qt.ItemDataRole.DisplayRole))

    # ------------------------------------------------------------------ #
    # 纯视图侧的复位接口
    # ------------------------------------------------------------------ #
    def clear(self) -> None:
        """把表单复位到空白初始状态。"""
        self.title_line_edit.clear()
        self.description_line_edit.clear()
        self._tags_model.setStringList([])
        self.source_path_line_edit.clear()
        self._file_types_model.setStringList([])
        self.file_type_check_s_radio_button.setChecked(True)
        self.subfolder_recursion_check_box.setChecked(False)
        self.subfolder_recursion_depth_check_box.setChecked(True)
        self.subfolder_recursion_depth_spin_box.setEnabled(False)
        self.grp_scheduled.setChecked(False)
        self.update_mode_combo.setCurrentIndex(0)
        self.scheduled_time_edit.clear()
        self.interval_time_edit.clear()
        self.grp_device_insertion_trigger.setChecked(False)
        self.device_combo.clear()
        self.device_combo.setEditText("")
        self.auto_mount_checkbox.setChecked(False)
        self.mount_point_edit.clear()
        self.fs_type_combo.clear()
        self.fs_type_combo.setEditText("")
        self.mount_options_edit.clear()
        self.set_import_rules([])
        self._load_rule_into_controls(None)
        self.rule_set_widget.clear()
        self.rule_suffixes_widget.clear()
        self.rule_albums_widget.clear()
        self.rule_tags_widget.clear()
        self.clear_import_rules_status()
        self._on_update_mode_changed(self.update_mode_combo.currentIndex())


if __name__ == "__main__":
    def _main() -> int:  # pragma: no cover - 手动预览入口
        import sys

        from PySide6.QtWidgets import QApplication

        app = QApplication(sys.argv)

        window = QWidget()
        widget = IngestSourceDetailWidget(window)
        layout = QVBoxLayout(window)
        layout.addWidget(widget)
        layout.addStretch()
        window.resize(600, 800)
        window.setStyleSheet("""
        QGroupBox {
            font-weight: bold;
            margin-top: 12px;
            padding-top: 10px;
        }
        QGroupBox::title {
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 5px;
        }
        #IngestSourceDetailWidget QPushButton{
            max-width: 4em
        }
        QGroupBox#IngestSourceDetailWidgetGrpScheduled,
        QGroupBox#IngestSourceDetailWidgetGrpDeviceInsertionTrigger {
            margin-top: 12px !important;
            padding-top: 20px !important;
        }
        QGroupBox#IngestSourceDetailWidgetGrpScheduled::title,
        QGroupBox#IngestSourceDetailWidgetGrpDeviceInsertionTrigger::title {
            subcontrol-origin: margin !important;
            subcontrol-position: top left !important;
            left: 10px !important;
            padding: 0 4px !important;
        }
        """)
        window.show()
        return app.exec()


    raise SystemExit(_main())
