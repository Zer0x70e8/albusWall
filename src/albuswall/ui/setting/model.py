#
"""设置列表的 Qt 模型：把设置项摊成"段标题 + 行"的扁平列表，交给栅格委托。

为什么是一个自定义 ``QAbstractListModel`` 而不是 ``QStandardItemModel``
======================================================================

1. **行的形状是两种**：段标题（不可选、不参与跳转）和设置项。模型自己决定
   哪些行能选，视图 / 委托因此不需要再判一次；
2. **筛选是模型的事**：搜索词一变，模型重算可见行并 ``beginResetModel``，
   视图只是"少了几行"，不用自己维护第二份列表；
3. **段标题的排序 / 文案在纯函数里**（:mod:`albuswall.ui.setting.entries`），
   文案跟着语言换（``title_resolver``），模型只负责"要不要显示段标题"这一步；
4. **行的内容 / 版位在产出层**（:mod:`albuswall.ui.setting.rows`），模型不拼
   ``GridSpec``。

角色分两套，别撞车
==================

绘制委托要的是它自己那两条 role（``DataRole`` = ``UserRole``、``LayoutRole`` =
``UserRole + 1``）；本模型另外要"这一行是不是段标题""这一行是哪条配置"。两套
一起挂在同一个 index 上，所以**内部那三条从 ``UserRole + 10`` 起**：

======================  ============================================
role                    含义
======================  ============================================
``DataRole``            ``dict``：字段 → 值（委托取值）
``LayoutRole``          ``tuple[GridSpec, ...]``（委托排版）
``HeaderRole``          这一行是不是段标题
``EntryRole``           这一行对应的 :class:`SettingEntry`（段标题为 ``None``）
``HeaderCountRole``     段标题的条数文本（``8`` / 筛选时的 ``3/8``）
======================  ============================================

⚠️ 曾经 ``HeaderRole`` 就是 ``UserRole + 1``，正好等于 ``LayoutRole`` —— 段标题行
于是会"在 layout 上返回 ``True``"，委托 ``tuple(True)`` 当场炸。这个偏移量不是
风格问题，是那条冲突的修法。

写回：模型只发意图
==================

编辑器的提交（``DualRenderDelegate.setModelData`` → ``setData(..., DataRole)``）
落在这里。模型**不写配置**（那是 presenter 的下游链路：
``SettingsPresenter`` → ``MainPresenter.update_settings``），只把"哪一项被改成了
什么"用 :attr:`SettingListModel.value_edited` 发出去；写完由 presenter 重读一遍，
模型随之重建 —— 所以行里的 ``SettingEntry`` 始终是"上一次读盘"的快照，本地不做
乐观更新（写失败时界面不会假装成功）。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QAbstractListModel, QModelIndex, Qt, Signal

from ..widgets.delegate import DataRole, LayoutRole
from .entries import (
    SettingEntry,
    filter_entries,
    group_entries,
    section_files,
    section_title,
)
from .rows import FIELD_VALUE, FormRow, SettingForm

__all__ = [
    "DataRole",
    "EntryRole",
    "HeaderCountRole",
    "HeaderRole",
    "LayoutRole",
    "Row",
    "SettingHeader",
    "SettingListModel",
]

#: 行里装的是段标题（``True``）还是设置项（``False``）。
HeaderRole = Qt.ItemDataRole.UserRole + 10
#: 行对应的 :class:`SettingEntry`（段标题行是 ``None``）。
EntryRole = Qt.ItemDataRole.UserRole + 11
#: 段标题行右侧的条数文本（``8`` 或筛选时的 ``3/8``）。
HeaderCountRole = Qt.ItemDataRole.UserRole + 12


@dataclass(frozen=True, slots=True)
class SettingHeader:
    """一个段标题行（不是设置项，不参与跳转）。

    :section: 段名（``ui``）；:file: 这一组行所属的文件（``config.ini``）
    —— 同一个段可以被拆到几份文件里，那时段标题会出现多次，一条对应一份文件；
    :title: 已 i18n 的标题（段被拆开时**带上文件名**，见
    :meth:`SettingListModel._rebuild`）；
    :count: 本组的命中条数；:total: 该段（含其它文件里的行）原本的条数
    （筛选时显示成 ``3/8``）。
    """

    section: str
    title: str
    count: int
    total: int
    file: str = ""


#: 行 = 段标题或设置项。
Row = SettingHeader | SettingEntry

#: 段标题前面的折叠标记：展开 / 收起。用字符而不是图标，因为标题是 `QLabel`
#: 的文字（离屏渲染组件画图标要另开一条路，见 ``components.LabelComponent``）。
MARK_EXPANDED = "\u25be"      # ▾
MARK_COLLAPSED = "\u25b8"     # ▸


class SettingListModel(QAbstractListModel):
    """全部配置项的表单模型（段标题 + 行，可筛选，可接受编辑提交）。"""

    #: 某个设置项被改成了新值：``(点号名, 新值)``。写回由 presenter 负责。
    value_edited = Signal(str, object)

    def __init__(
            self,
            title_resolver: Callable[[str], str] = section_title,
            form: SettingForm | None = None,
            parent=None,
    ) -> None:
        super().__init__(parent)
        #: 段名 → 标题（视图注入 ``self.tr``，语言切换后重建即可换文案）。
        self._title_resolver = title_resolver
        #: 设置项 / 段标题 → 委托的两条 role（产出层，见 ``rows`` 模块）。
        self._form = form if form is not None else SettingForm()
        self._entries: list[SettingEntry] = []
        self._rows: list[Row] = []
        #: 与 ``_rows`` 一一对应的 ``(data, layout)``；重建时一次算好，
        #: 于是 ``paint`` / ``sizeHint`` 的每次取用都不用再拼 GridSpec。
        self._forms: list[FormRow] = []
        self._query = ""
        #: 被收起的段：``(段名, 文件名)`` —— 与 :func:`group_entries` 的分组键同一个。
        #: 搜索时一律展开（见 :meth:`_rebuild`）：折叠是"浏览 100 行太长"的办法，
        #: 一旦开始搜索，用户要的就是命中，不是折叠。
        self._collapsed: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------ #
    # 输入
    # ------------------------------------------------------------------ #
    def set_entries(self, entries: Sequence[SettingEntry]) -> None:
        """整表替换（顺序由 :func:`filter_entries` 负责，模型不再排）。"""
        self._entries = list(entries)
        self._rebuild()

    def set_form(self, form: SettingForm) -> None:
        """换产出层（视图注入"单条设置的例外"时用）并重建可见行。

        代表层的表本身很小（点号名 → 例外），换掉之后再 ``_rebuild`` 一次，
        所有行的 ``(data, layout)`` 都会按新表重算 —— 于是"特殊行"与"普通行"
        排在一起，不靠行号、不靠缓存。
        """
        self._form = form
        self._rebuild()

    def set_query(self, query: str) -> int:
        """换搜索词并重建可见行；返回命中条数。"""
        self._query = str(query or "")
        self._rebuild()
        return self.match_count

    # ------------------------------------------------------------------ #
    # 段折叠
    # ------------------------------------------------------------------ #
    def is_collapsed(self, section: str, file: str = "") -> bool:
        """这一段（这份文件）现在是不是收起的。"""
        return (str(section), str(file)) in self._collapsed

    def set_collapsed(
            self,
            section: str,
            file: str = "",
            collapsed: bool = True,
    ) -> bool:
        """收起 / 展开一段并重建可见行；返回**改完之后**是不是收起的。"""
        key = (str(section), str(file))
        if collapsed:
            self._collapsed.add(key)
        else:
            self._collapsed.discard(key)
        self._rebuild()
        return collapsed

    def toggle_collapsed(self, section: str, file: str = "") -> bool:
        """点一下段标题：收起 ⇄ 展开；返回改完之后的状态。"""
        return self.set_collapsed(
            section, file, not self.is_collapsed(section, file))

    def header_at(self, row: int) -> SettingHeader | None:
        """第 ``row`` 行是段标题就返回它，否则 ``None``。"""
        if 0 <= row < len(self._rows):
            current = self._rows[row]
            if isinstance(current, SettingHeader):
                return current
        return None

    @property
    def collapsed_groups(self) -> tuple[tuple[str, str], ...]:
        """现在收起的段（测试 / 调试用）。"""
        return tuple(sorted(self._collapsed))

    # ------------------------------------------------------------------ #
    # 查询
    # ------------------------------------------------------------------ #
    @property
    def query(self) -> str:
        """当前搜索词。"""
        return self._query

    @property
    def entries(self) -> tuple[SettingEntry, ...]:
        """全部行（不受搜索词影响）。"""
        return tuple(self._entries)

    @property
    def visible_entries(self) -> tuple[SettingEntry, ...]:
        """当前可见的设置项（段标题不算）。"""
        return tuple(row for row in self._rows if isinstance(row, SettingEntry))

    @property
    def match_count(self) -> int:
        """当前命中条数。"""
        return sum(1 for row in self._rows if isinstance(row, SettingEntry))

    @property
    def total_count(self) -> int:
        """全部条数（不受搜索词影响）。"""
        return len(self._entries)

    @property
    def section_count(self) -> int:
        """当前可见的**段数**（过滤后只剩有命中的段）。

        数的是"不同的段名"，不是段标题行数：一个段被拆到几份文件里时会有好几条
        同名标题（各带自己的文件名），但它们仍然是同一个段 —— 页头那句
        ``12 sections`` 说的是配置里有多少段，多算会让计数虚高。
        """
        return len({
            row.section for row in self._rows if isinstance(row, SettingHeader)
        })

    def entry_at(self, row: int) -> SettingEntry | None:
        """第 ``row`` 行的设置项；段标题行 / 越界 → ``None``。"""
        if 0 <= row < len(self._rows):
            current = self._rows[row]
            if isinstance(current, SettingEntry):
                return current
        return None

    def row_of(self, name: str) -> int:
        """点号名 → 可见行号；不可见 → ``-1``。"""
        for row, item in enumerate(self._rows):
            if isinstance(item, SettingEntry) and item.name == name:
                return row
        return -1

    def first_entry_row(self) -> int:
        """第一个可见设置项的行号；没有 → ``-1``。"""
        for row, item in enumerate(self._rows):
            if isinstance(item, SettingEntry):
                return row
        return -1

    def row_key(self, row: int) -> object | None:
        """行号 → **跨重建稳定**的身份标识；越界 → ``None``。

        设置项用点号名，段标题用 ``("section", 段名, 文件名)``。视图拿它做"刷新
        前后是不是同一条设置"的比较（整表重建后行号会变，身份不会）——
        见 :meth:`albuswall.ui.setting.view.SettingView.set_entries`。

        段标题的键里带文件：一个段可以跨几份文件出现好几次，只写段名的话这些
        标题会撞成同一个身份，视图的"刷新后回到原来那一行"就会落到错的那条上。
        """
        if not (0 <= row < len(self._rows)):
            return None
        item = self._rows[row]
        if isinstance(item, SettingEntry):
            return item.name
        return ("section", item.section, item.file)


    def row_of_key(self, key: object) -> int:
        """:meth:`row_key` 的逆运算；不可见 → ``-1``。"""
        if key is None:
            return -1
        for row in range(len(self._rows)):
            if self.row_key(row) == key:
                return row
        return -1

    def form_of(self, row: int) -> FormRow | None:
        """第 ``row`` 行的 ``(data, layout)``；越界 → ``None``。"""
        if 0 <= row < len(self._forms):
            return self._forms[row]
        return None

    # ------------------------------------------------------------------ #
    # QAbstractListModel
    # ------------------------------------------------------------------ #
    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            # 段标题：标题文字（可点折叠）；设置项：**显示名**（键名或登记的名字）。
            return row.title if isinstance(row, SettingHeader) else row.label
        if role == Qt.ItemDataRole.ToolTipRole:
            # 名字槽只显示键名，所以全名 + 说明 + 类型/文件挂在悬停提示上
            # （见 ``SettingEntry.tooltip``）。表格按行取这一条，整行都能悬停。
            return row.title if isinstance(row, SettingHeader) else row.tooltip
        if role == HeaderRole:
            return isinstance(row, SettingHeader)
        if role == HeaderCountRole:
            if isinstance(row, SettingHeader):
                return (f"{row.count}/{row.total}" if row.count != row.total
                        else str(row.total))
            return ""
        if role == EntryRole:
            return None if isinstance(row, SettingHeader) else row
        if role in (DataRole, LayoutRole):
            form = self._forms[index.row()]
            # data 交给委托只读（它要改会先 dict() 复制一份），不额外拷贝。
            return form.data if role == DataRole else form.layout
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        if not index.isValid():
            return Qt.ItemFlag.NoItemFlags
        if isinstance(self._rows[index.row()], SettingHeader):
            # 段标题只是分隔：不能选、不能点，键盘上下自然跨过它。
            return Qt.ItemFlag.NoItemFlags
        return (Qt.ItemFlag.ItemIsEnabled
                | Qt.ItemFlag.ItemIsSelectable
                | Qt.ItemFlag.ItemIsEditable)

    def setData(  # noqa: N802 - Qt 命名
            self,
            index: QModelIndex,
            value: object,
            role: int = DataRole,
    ) -> bool:
        """接受委托的提交：**只发意图**，不改本地快照、不写配置。

        * 值没变 → 返回 ``False``（委托据此知道这次提交是空操作）；
        * 变了一格 → 发 :attr:`value_edited`，由 presenter 走
          ``MainPresenter.update_settings``：校验通过才落盘，成功后重读整表；
        * 未知 role / 段标题行 → ``False``。

        委托交回来的是**整行 data**（它只改被编辑的那一格），所以"这一行现在是
        什么值"由产出层说了算：一行装多个子值的（一组键位，见
        :attr:`~albuswall.ui.setting.rows.FormRow.assemble`）走它自己的还原函数，
        一般行才取 ``FIELD_VALUE``。
        """
        if role != DataRole or not index.isValid():
            return False
        entry = self.entry_at(index.row())
        if entry is None or not isinstance(value, Mapping):
            return False
        form = self.form_of(index.row())
        if form is not None and form.assemble is not None:
            new_value = form.assemble(value)
            same = form.same
            unchanged = (
                bool(same(new_value, entry.value)) if same is not None
                else new_value == entry.value
            )
        else:
            new_value = value.get(FIELD_VALUE)
            unchanged = new_value == entry.value
        if unchanged:
            return False
        self.value_edited.emit(entry.name, new_value)
        return True

    # ------------------------------------------------------------------ #
    # 内部
    # ------------------------------------------------------------------ #
    def _rebuild(self) -> None:
        """按当前搜索词重算 ``_rows``（段标题 + 命中行）与它们的 ``_forms``。

        分组键是 ``(段, 文件)``（见 :func:`~albuswall.ui.setting.entries.group_entries`）：
        一个段被拆到几份文件里时，段标题**按文件重复出现**，并且每一份的标题都补上
        文件名（``Interface · ui.ini``）—— 否则两条同名标题看起来像把同一段画了
        两遍，用户分不清下面那批行来自另一份文件。只有一份文件的段保持标题原样，
        不加噪音。
        """
        visible = filter_entries(self._entries, self._query)
        totals: dict[str, int] = {}
        for entry in self._entries:
            totals[entry.section] = totals.get(entry.section, 0) + 1
        # 段 → 它在这批可见行里出现过的文件；多于一份就说明这个段被拆开了。
        files = section_files(visible)

        rows: list[Row] = []
        forms: list[FormRow] = []
        # 搜索时一律展开：折叠是"100 行太长"的浏览手段，一开搜索要的是命中。
        collapsing = not self._query.strip()
        for section, file, group in group_entries(visible):
            title = self._title_resolver(section)
            if len(files.get(section, ())) > 1:
                # 没有段的裸键：标题本来就是空的，直接写文件名（" · x.ini" 太怪）。
                title = f"{title} · {file}" if title else file
            hidden = collapsing and self.is_collapsed(section, file)
            header = SettingHeader(
                section=section,
                title=f"{MARK_COLLAPSED if hidden else MARK_EXPANDED} {title}",
                count=len(group),
                total=totals.get(section, len(group)),
                file=file,
            )
            rows.append(header)
            forms.append(self._form.group(
                header.title,
                f"{header.count}/{header.total}"
                if header.count != header.total else str(header.total),
            ))
            if hidden:
                continue
            for entry in group:
                rows.append(entry)
                forms.append(self._form.item(entry))

        self.beginResetModel()
        self._rows = rows
        self._forms = forms
        self.endResetModel()

