#
"""设置项的**产出层**：一条配置 → ``(data, layout)`` —— 栅格委托吃的那两条 role。

两种行，形状一样
================

委托只认 ``DataRole``（字段 → 值的 dict）与 ``LayoutRole``（
``tuple[GridSpec, ...]``），它不知道"这是一条设置还是一段标题"。所以本模块产出
的 :class:`FormRow` 对两种行是同一个形状：

::

    设置项   名称 0-4 │ 值 4-12          （值那个部件的种类由 kinds 决定）
    段标题   标题 0-4 ───────────────────  （标题 + 一条到底的分隔线）

**段就是分组**（INI 语义）：``[ui]`` 段的一批键排在一条标题下面，标题文字对
段名做 i18n（视图把 ``tr`` 注入模型，见 :mod:`albuswall.ui.setting.model`）。
一个段被拆到两份文件里时，标题会出现两次、各带自己的文件名 —— 标题文字由模型
拼好，本模块只管"标题行怎么排"。

它为什么在下游
==============

"这类值该用什么组件画"是 :mod:`albuswall.ui.setting.kinds` 的判断；本模块只决定
**版位**（谁占哪几列）并把值整理成组件要的形态（``bool`` 给勾选框、``int`` 给
数值格、其余给文本）。另有一道闸在这里（:meth:`SettingForm.plan_of`）：**下拉的
候选里没有当前值**时降级成只读 —— 那是"值 ⇄ 候选"的对不上，属于本层的信息
（kinds 只拿得到声明）。于是两个方向都不含对方的知识：

单条设置的例外（:mod:`.overrides`）也在这一层落地：:meth:`SettingForm.item`
先问那张表，命中了就走 :meth:`SettingForm.override_row` —— 版位里除了名字槽 /
值槽 / 注解槽，还可以有一段**空地**（``KIND_SLOT``），留给视图摆真控件。

* ``kinds`` 不认识 ``SettingEntry``，可以拿字符串单测；
* ``rows`` 不碰 Qt 控件，可以脱离窗口单测。

版位只有一处定义
================

名字槽 ``NAME_COLS`` 列、值槽补到第 ``GRID_COLS`` 列 —— 两条都比
:data:`~albuswall.ui.widgets.delegate.dual_render_delegate.geometry.CAPTION_COLS`
宽，理由写在 :func:`~albuswall.ui.setting.kinds.label_spec`：**说明文字走字段
而不是静态 ``text``**，于是"说明槽恒为 1 列"那条基准线不适用；能占多宽由版位
说了算。

一格装不下一个值：一组键位
==========================

「一个配置项挂多个键」（``KeyBindings``）在委托那层没有专门的控件，也不需要：
委托本来就认「一个 ``GridSpec`` 一个子部件、值从 ``data[spec.field]`` 取」，所以
**同一行多摆几个** ``KIND_KEYSEQ`` 就够了（见 :meth:`SettingForm.key_row`）。于是
"多键位"是**使用方**的排法，不是新控件：没有改 ``components`` / ``GridSpec`` /
``KeySequenceEdit`` 任何一处。

代价只有一个：委托提交时交回的是**整行 data**（它只改被编辑的那一格），所以
:class:`FormRow` 多了 ``assemble`` / ``same`` 两个可选钩子，让产出层自己把这一行
还原成一个设置值 —— 这个钩子对今后的"一行装多个子值"都适用。
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from ..i18n_keys import translate as translate_key
from ..widgets.delegate import (
    BROWSE_DIR,
    BROWSE_FILE,
    BROWSE_NAME,
    GRID_COLS,
    KIND_CHECK,
    KIND_COMBO,
    KIND_INPUT,
    KIND_KEYSEQ,
    KIND_LABEL,
    KIND_NUMBER,
    KIND_RAW_PATH,
    KIND_SEPARATOR,
    KIND_SLOT,
    ELIDE_MIDDLE,
    VARIANT_FIELD,
    VARIANT_GROUP,
    VARIANT_VALUE,
    GridSpec,
)
from .entries import SettingEntry
from .overrides import RowOverride, RowOverrides
from .kinds import (
    KIND_CHOICE,
    KIND_NULLABLE_NUMBER,
    ValuePlan,
    as_read_only,
    is_key_collection,
    label_spec,
    plan_for,
    value_spec,
)

#: 段 → 浏览方式：那一段的值**全是**某一种路径。
#:
#: ``[path]`` 是目录（``${path:preference}/theme`` 这种模板展开成目录），
#: ``[files]`` 是**文件名**（``log_config.ini`` / ``db.db``：会被
#: ``${path:config}/${files:log}`` 这种模板拼进目录）。两段都只是"往文件里写一段
#: 原文"，所以都用路径格，区别只有点开的是目录还是文件对话框；``[files]`` 选完只写
#: 文件名（写成绝对路径的话，模板一拼就错）。
_BROWSE_BY_SECTION: dict[str, str] = {
    "path": BROWSE_DIR,
    "files": BROWSE_NAME,
}

#: 段里混着别的东西、但自己就是路径的那几项（点号名 → 浏览方式）。
#:
#: 段级规则做不到它们：``[log]`` 里只有 ``config`` 是路径（``level`` 是级别），
#: ``[source_trash]`` 里只有 ``session_marker_path`` 是路径。逐个点出来比"猜哪
#: 个键像路径"可靠 —— 猜错的表现是"这一格点开选了目录，值却是个文件"。
_BROWSE_BY_NAME: dict[str, str] = {
    "log.config": BROWSE_FILE,
    "source_trash.session_marker_path": BROWSE_FILE,
}

#: 脏行的注解用另一个 ``variant``，由 QSS 上色（``QLabel[variant="dirty"]``）。
META_DIRTY_VARIANT = "dirty"

__all__ = [
    "FIELD_COUNT",
    "FIELD_META",
    "FIELD_NAME",
    "FIELD_TITLE",
    "FIELD_VALUE",
    "FormRow",
    "KEY_SLOTS_PER_ROW",
    "META_COLS",
    "NAME_COLS",
    "SettingForm",
    "VALUE_COLS",
    "current_value",
    "key_band_sizes",
    "key_field",
    "key_slot_count",
    "key_slots_data",
    "keys_text_of_data",
    "keys_unchanged",
]

# ---- DataRole 里的键名（组件按它取值）-------------------------------
#: 设置项的**显示名**：有登记就用登记的名字，没有就是段内键名（``theme``）。
#:
#: 名字槽原来显示点号全名（``ui.theme``），可段标题已经说了"这是 Interface"，
#: 前缀是重复信息 —— 换成键名之后一行短了三分之一，长的那些（``source_trash.
#: orphan_min_age_seconds``）也不会被挤到省略号。全名没有丢：它在悬停提示的第一行
#: （见 :attr:`~albuswall.ui.setting.entries.SettingEntry.tooltip`）。
#:
#: ⚠️ 这里只是**显示**：行的身份永远是 ``name`` 字段（详见
#: :meth:`~albuswall.ui.setting.model.SettingListModel.row_key`），显示名改成什么
#: 都不会让写回 / 撤销 / 刷新后的定位错位。
FIELD_NAME = "name"
#: 设置项的值已经整理成组件要的形态；键名固定。
FIELD_VALUE = "value"
#: 段标题的文字（已 i18n）。
FIELD_TITLE = "title"
#: 段标题右侧的命中条数文本（``8`` / ``3/8``）。
FIELD_COUNT = "count"
#: 右侧那列灰注解：类型 · 文件 · 状态（``str · config.ini · default``）。
FIELD_META = "meta"

#: 名字槽宽度（列）。最长的一条是 ``source_trash.orphan_min_age_seconds``（实测
#: 221px），3 列（1146px 里约 286px）够放下；4 列会让每行左边空出 280px —— 名字
#: 平均只有 100px 宽，那个空带就是"表单左三分之一什么都没画"的来源。
NAME_COLS = 3
#: 注解槽宽度（列）：贴在最右边，说明"这是什么类型、落在哪个文件、有没有落盘"。
#: 最长的一条 231px，3 列够。
META_COLS = 3
#: 值槽宽度（列）：夹在中间，补满到注解槽 —— 于是每一行的三段都在同一条竖线上。
#: 6 列（约 568px）装得下最长的值（实测 538px：解析后的主题绝对路径）；5 列
#: 只能装 473px，那 6 条路径就看不见尾巴。
VALUE_COLS = GRID_COLS - NAME_COLS - META_COLS


@dataclass(frozen=True, slots=True)
class FormRow:
    """委托需要的两条 role：``data``（字段 → 值）+ ``layout``（子部件版位）。

    另外两个可选字段只服务**一格装不下一个值**的行（目前是「一组键位」）：
    委托提交时交回来的是**整行 data**（它只改被编辑的那一格，其余原样带回），
    所以"这一行的值"要由产出层还原，而不是取 ``FIELD_VALUE`` 那一个键。

    :assemble: ``data`` → 这一行的设置值；``None`` = 直接取 ``FIELD_VALUE``。
    :same: 判断 ``assemble`` 的产出与当前值是不是同一个（``None`` = ``==``）。
        一组键位要用键位文本比较：``["Left"]``、``Left``、``KeyBindings(Left)``
        在界面上是同一件事，逐字比较只会让"没改"的那次提交被当成改动。
    """

    data: dict[str, object] = field(default_factory=dict)
    layout: tuple[GridSpec, ...] = ()
    assemble: Callable[[Mapping[str, object]], object] | None = None
    same: Callable[[object, object], bool] | None = None


def binding_texts(value: object) -> tuple[str, ...] | None:
    """一组键位 → 每条键的文本；不是合法键位 → ``None``。

    值可能是 :class:`~albuswall.ui.keymap.value_types.KeyBindings`（界面 boot 之后
    读出来的形态），也可能是文件里那串原文（``"Ctrl+Alt+N"`` / ``'["F11", "Ctrl+Shift+F"]'``
    —— 转换器还没登记时）。两种都交给键位值的解析入口，判断只有一份。

    导入放在函数里：本模块（版位 + 值形态）不该因为少数键位行就把整个键位包拖进
    来 —— 它只在"声明是键位"的那些行上被调用一次。
    """
    from ..keymap.errors import InvalidKeySequence
    from ..keymap.value_types import key_bindings_of

    if value is None:                           # 没有值 = 不绑键
        return ()
    try:
        return key_bindings_of(value).texts
    except (InvalidKeySequence, TypeError, ValueError):
        return None


#: 数值格能表示的小数位上限：再多的位数交给文本（spinbox 会把它抹平）。
MAX_DECIMALS = 6


def number_of(value: object) -> int | float | None:
    """值 → 数值；不是数值（空 / 文本 / 容器）→ ``None``。

    ``bool`` 不算数值（它是勾选框的东西）：``True`` 当成 1 只会让界面骗人。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    text = str(value).strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def decimals_of(number: int | float) -> int | None:
    """一个数要几位小数才能**原样**显示；表示不了 → ``None``。

    按 ``repr`` 数小数位（浮点的十进制最短表示），去掉末尾的 0：
    ``0.25`` → 2、``600.0`` → 0、``0.2`` → 1。科学计数法（``1e-07``）、
    小数位超过 :data:`MAX_DECIMALS` 的一律 ``None`` —— 数值格会把它们抹平。
    """
    text = repr(float(number))
    if "e" in text or "E" in text:
        return None
    _, _, fraction = text.partition(".")
    digits = fraction.rstrip("0")
    return len(digits) if len(digits) <= MAX_DECIMALS else None


def numeric_plan(plan: ValuePlan, value: object) -> ValuePlan:
    """数值计划按**值**收口：小数位跟着值走，表示不了就退回文本。

    * 值超出 ``plan.limits``（数值格会截断）→ 文本；
    * 浮点：小数位按值算，步长 = ``10 ** -小数位``；
    * 整数：数值格本来就是整数位，不动。
    """
    number = number_of(value)
    if number is None:                          # 没有值（可禁用数值格照用）
        return plan
    low, high = plan.limits
    if not (low <= number <= high):
        return ValuePlan(
            KIND_INPUT, reason="文本：这个值超出数值格的范围（会被截断）")
    if plan.target != "float":
        # 声明是整数：值不是整数时数值格会四舍五入 —— 那是"编辑一次就改了值"
        if float(number) != int(number):
            return ValuePlan(
                KIND_INPUT, reason="文本：声明是整数，这个值不是整数")
        return plan
    decimals = decimals_of(number)
    if decimals is None:
        return ValuePlan(
            KIND_INPUT, reason="文本：小数位太多，数值格会把值抹平")
    return replace(plan, decimals=decimals, step=10.0 ** -decimals)


def key_text_of(entry: SettingEntry) -> str:
    """键位行里**第一条**键的文本（没有绑定 → 空串）。

    只有一条键时它就是要显示的那一格；一组键的每一格由
    :func:`key_slots_data` 分配（见 :meth:`SettingForm.key_row`）—— 格子里永远是
    一个键的 PortableText（``Ctrl+Alt+N`` / ``G, G``），不是集合的 JSON 形态。
    """
    texts = binding_texts(entry.value) or ()
    return texts[0] if texts else ""        # 没绑键 → 空格子（录一下就绑上）


#: 多键位行：一个纵向单位放几个键位格（放满就往下再排一个单位）。
#:
#: 值槽 6 列 → 三个键位格各 2 列（约 190px），“Ctrl+Shift+F”这种四个部件的写法
#: 也放得下；两格时各 3 列，一格时占满 —— 每行的格子都铺满值槽（见
#: ``geometry.check_layout`` 的“行内不留空洞”那条基准线）。
KEY_SLOTS_PER_ROW = 3


def key_field(index: int) -> str:
    """第 ``index`` 个键位格在 ``DataRole`` 里的键名（第 0 个就是 ``value``）。

    沿用 ``FIELD_VALUE`` 作为第一个键位格的键名：只有一条键的路（以及既有的
    用例 / 委托契约）因此完全不变，多出来的格子才带后缀。
    """
    return FIELD_VALUE if index <= 0 else f"{FIELD_VALUE}#{index}"


def key_slot_count(texts: tuple[str, ...] | list[str] | None = None) -> int:
    """这一行要摆几个键位格：`已绑的键 + 1 个空格子`（至少一个）。

    多出来的那一格是**录新键**用的：一组键位想再加一条，不必去翻 INI。空格子不参与
    写回（:func:`keys_text_of_data` 会把它丢掉），所以"填上 = 加一条"。

    反过来"去掉某个键"要靠右键菜单的「清空全部键位」再重录：键位格本身没有"清空"
    这个动作 —— Qt 的 ``QKeySequenceEdit`` 把 Delete / Backspace 也当成要录的键。
    """
    return max(1, len(texts or ()) + 1)


def key_band_sizes(count: int, per_band: int = KEY_SLOTS_PER_ROW) -> tuple[int, ...]:
    """``count`` 个格子怎么分到几带（尽量均匀：4 → 2+2，7 → 3+2+2）。

    均匀是为了好看：``3+1`` 那种分法会让最后一格独占一整行的值槽，同一组键位里
    出现两种格子宽度。格数只增不减，所以"一组的键数没有上限"照样成立。
    """
    if count <= 0:
        return ()
    bands = -(-count // max(1, per_band))
    base, extra = divmod(count, bands)
    return tuple(base + (1 if index < extra else 0) for index in range(bands))


def key_slots_data(
        texts: tuple[str, ...] | list[str],
        count: int | None = None,
) -> dict[str, object]:
    """``texts`` → 每一格的初值（第 0 格是第一条键，末尾留一个空串）。

    ``count`` 缺省 = :func:`key_slot_count`（"一批键 + 一个空格"的那条规矩）；
    给单键位行传 ``1``（那里只该有一格，见 :meth:`SettingForm.key_row`）。
    """
    total = key_slot_count(texts) if count is None else max(1, int(count))
    return {
        key_field(index): (texts[index] if index < len(texts) else "")
        for index in range(total)
    }


def keys_text_of_data(
        data: Mapping[str, object],
        count: int,
        *,
        collection: bool = True,
) -> str:
    """``count`` 个键位格 → 写回配置的文本。

    空格子被丢掉，所以"清空某一格"就等于"去掉那个键"，不需要额外的删除按钮。

    * ``collection=True``（``KeyBindings``）—— JSON 数组（空集合写 ``[]``，与
      ``KeyBindings.to_text()`` 同一形态，``[]`` 是**显式解绑**的写法）；
    * ``collection=False``（``Shortcut`` / ``SingleKey`` / ``KeyChord`` /
      ``KeyBinding``）—— 那一条键的文本；声明只收一个键位，写成 JSON 数组会被
      转换器拒掉。
    """
    texts = [
        text for text in (
            str(data.get(key_field(index)) or "").strip()
            for index in range(count)
        ) if text
    ]
    if not collection:
        return texts[0] if texts else ""
    return json.dumps(texts, ensure_ascii=False)


def keys_unchanged(new_text: object, current: object) -> bool:
    """``new_text`` 与配置里现在那一组键位是不是同一个（按键位文本比）。"""
    return binding_texts(new_text) == (binding_texts(current) or ())


def current_value(entry: SettingEntry) -> object:
    """这一行**现在**的值，形态与"用户改一次会提交回来的那样"完全一致。

    撤销栈要记的就是这个：撤销 = 把 ``before`` 沿同一条写路径重放一次，所以
    ``before`` 必须是写路径**收得下**的形态，而不是 ``SettingEntry.value`` 的
    内部形态：

    * 一般行 → ``SettingForm.value_of``（勾选框给 ``bool``、数值格给 ``int``、
      路径格给**原文** ``${path:cache}`` 而不是解析后的绝对路径）；
    * 一组键位（``KeyBindings``）→ 整行的 JSON 数组文本（与
      :func:`keys_text_of_data` 提交的形态一样，一条不缺）；
    * 单键位行（``Shortcut`` / ``KeyChord`` …）→ 那一条键的文本。

    ``None`` 表示"这一行现在没有可重放的值"（值不是合法键位之类）—— 调用方
    据此跳过入栈（宁可没有撤销，也不要一条按下去会失败的撤销）。
    """
    form = SettingForm()
    plan = form.plan_of(entry)
    if plan.kind != KIND_KEYSEQ:
        value = form.value_of(entry, plan)
        return value
    texts = binding_texts(entry.value)
    if texts is None:                           # 不是合法键位：写不回去
        return None
    if not is_key_collection(entry.annotation, entry.type_name):
        return texts[0] if texts else ""
    return json.dumps(list(texts), ensure_ascii=False)


def browse_of(entry: SettingEntry) -> str:
    """这一行是哪种路径：``"dir"`` / ``"file"``；不是路径 → 空串。

    判据只有一张表（段）+ 一张表（点号名），见 :data:`_BROWSE_BY_SECTION` /
    :data:`_BROWSE_BY_NAME`。声明是 ``Path`` 的行（``path.cache`` 这些）也算路径 ——
    它们的值本来就是目录，段表已经覆盖，所以这里不再按类型额外判一遍。
    """
    by_name = _BROWSE_BY_NAME.get(entry.name)
    if by_name is not None:
        return by_name
    return _BROWSE_BY_SECTION.get(entry.section, "")


def resolved_text(value: object) -> str:
    """一个值 → 单行原文文本（``None`` → 空串，非 ``str`` 用 ``str()``）。

    与 :func:`~albuswall.ui.setting.entries.format_value` 不同：那条会把容器写成
    JSON、把空串写成两个引号 —— 适合"看一个值是什么"，不适合"这一格解析出来是哪
    个路径"。路径预览要的是后者。
    """
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def resolved_of(entry: SettingEntry, plan: ValuePlan) -> str:
    """路径行的原文**解析之后**是什么（「⇄」预览用）；不是路径 / 没差别 → 空串。"""
    if plan.kind != KIND_RAW_PATH:
        return ""
    resolved = resolved_text(entry.value)
    return "" if resolved == entry.raw_text else resolved


def path_plan(entry: SettingEntry, plan: ValuePlan) -> ValuePlan:
    """路径行的计划：路径格 + 浏览方式；不是路径就原样返回。

    两种情况：

    * 声明是路径（``Path`` / ``Optional[Path]``）—— kinds 已经给了路径格，这里只补
      浏览方式（``[path]`` 段 = 目录）；
    * 声明是**文本**但这一项本身就是一段路径（``[files]`` 的文件名、``log.config``
      这种点名的项）—— 换成路径格：值就是路径文本，给路径格才有浏览按钮，也才在
      格子里显示**原文**而不是解析后的绝对路径。

    只读的计划不升级：写不回去的行给个编辑器只会换来一次报错。
    """
    browse = browse_of(entry)
    if not browse or plan.read_only:
        return plan
    if plan.kind == KIND_RAW_PATH:
        return replace(plan, browse=browse)
    if plan.kind != KIND_INPUT:            # 数值 / 勾选框 / 键位：不是"一段原文"
        return plan
    return ValuePlan(
        KIND_RAW_PATH, browse=browse,
        reason="路径格：编辑原文（模板 / 相对名原样），旁边浏览目录或文件")


class SettingForm:
    """把 :class:`SettingEntry` / 段标题装成一行的产出者。

    无状态（除了可替换的类型映射），所以视图侧只造一个实例、反复调用：
    行数（几十条）× 每次重建 —— 没有需要缓存的东西。
    """

    def __init__(self, overrides: RowOverrides | None = None) -> None:
        self._name_cols = NAME_COLS
        self._value_cols = VALUE_COLS
        self._meta_cols = META_COLS
        #: 单条设置的例外（按点号名查；空表 = 一切照类型判断）。
        self._overrides = overrides if overrides is not None else RowOverrides()

    # -- 设置项 ---------------------------------------------------------
    def item(self, entry: SettingEntry) -> FormRow:
        """一条设置 → 名字 · 值 · 右侧灰注解三个子部件（键位行见 :meth:`key_row`）。

        第一步永远是问例外表：**命中的那一条不走类型判断**，版位由例外说了算
        （见 :meth:`override_row`）。所以"特殊处理"不会散进 ``kinds`` 的类型表里。
        """
        override = self._overrides.for_entry(entry)
        if override is not None:
            return self.override_row(entry, override)
        plan = self.plan_of(entry)
        if plan.kind == KIND_KEYSEQ:
            return self.key_row(entry, plan, binding_texts(entry.value) or ())
        return self.plain_row(entry, plan)

    def plain_row(self, entry: SettingEntry, plan: ValuePlan) -> FormRow:
        """一格一个值的一般行。"""
        return FormRow(
            data={
                FIELD_NAME: entry.label,
                FIELD_VALUE: self.value_of(entry, plan),
                FIELD_META: self.meta_of(entry),
            },
            layout=(
                label_spec(FIELD_NAME, col=0, w=self._name_cols,
                           variant=VARIANT_FIELD),
                value_spec(replace(plan, resolved=resolved_of(entry, plan)),
                           FIELD_VALUE,
                           col=self._name_cols, w=self._value_cols,
                           # 只读值不能滚动，超宽只能省略：头尾都留一点，
                           # 比"只剩前半截"有用（路径 / 容器的尾巴才是信息）。
                           elide=ELIDE_MIDDLE if plan.read_only else ""),
                label_spec(FIELD_META, col=self._name_cols + self._value_cols,
                           w=self._meta_cols,
                           variant=META_DIRTY_VARIANT if entry.dirty
                           else VARIANT_VALUE),
            ),
        )

    def override_row(self, entry: SettingEntry, override: RowOverride) -> FormRow:
        """一条**被特殊处理**的设置：版位由例外给，最右边可以留一块空地。

        三段仍然是"名字 · 值 · 注解"，例外只动两件事：

        * **值槽用什么** —— ``override.plan`` 给了就明着用它（不再问类型判断），
          但过的是同一道闸（:meth:`gate_plan`：候选对不上 / 数值表示不了 → 只读）；
        * **怎么分列** —— ``value_cols`` 定值槽宽，``slot_cols`` 在值槽之后留一块
          空地（``KIND_SLOT``，委托不画），``show_meta`` 关掉就把注解那几列让出来。

        留出来的空地**必须**有人摆控件（视图按 ``slot_factory`` 摆）；没人摆就是
        一片留白 —— 版位仍然合法（那一格到第 12 列），只是空着。
        """
        plan = override.resolved_plan(entry)
        plan = self.plan_of(entry) if plan is None else self.gate_plan(entry, plan)

        meta_cols = self._meta_cols if override.show_meta else 0
        span = self._value_cols + (self._meta_cols - meta_cols)
        slot_cols = override.slot_cols
        value_cols = (
            span - slot_cols if override.value_cols is None else override.value_cols
        )
        if value_cols < 0 or slot_cols < 0 or value_cols + slot_cols > span:
            raise ValueError(
                f"{entry.name}: 版位对不上（值槽 {value_cols} + 空地 {slot_cols} > {span} 列）"
            )

        col = self._name_cols
        layout: list[GridSpec] = [
            label_spec(FIELD_NAME, col=0, w=self._name_cols, variant=VARIANT_FIELD),
        ]
        if value_cols > 0:
            layout.append(value_spec(
                replace(plan, resolved=resolved_of(entry, plan)),
                FIELD_VALUE,
                col=col, w=value_cols,
                elide=ELIDE_MIDDLE if plan.read_only else "",
            ))
            col += value_cols
        if slot_cols > 0:
            layout.append(GridSpec("", col, 0, slot_cols, 1, KIND_SLOT))
            col += slot_cols
        if meta_cols > 0:
            layout.append(label_spec(
                FIELD_META, col=col, w=meta_cols,
                variant=META_DIRTY_VARIANT if entry.dirty else VARIANT_VALUE,
            ))
        return FormRow(
            data={
                FIELD_NAME: entry.label,
                FIELD_VALUE: self.value_of(entry, plan),
                FIELD_META: self.meta_of(entry),
            },
            layout=tuple(layout),
        )

    def key_row(
            self,
            entry: SettingEntry,
            plan: ValuePlan,
            texts: tuple[str, ...],
    ) -> FormRow:
        """键位行：**一条键一个键位格**，末尾再留一格录新键。

        委托那层一个字都不用改 —— 它只认「一个 ``GridSpec`` 一个子部件、值从
        ``data[spec.field]`` 里取」，所以“一组键位”只是**同一行多摆几个**
        ``KIND_KEYSEQ`` 格子。于是：

        * 一条键的行也走这条路（第 0 格是它，第 1 格空着等着录第二条）——
          想给 ``Ctrl+N`` 再加一个 ``Ctrl+Alt+N`` 不必去翻 INI；
        * 格子放满 :data:`KEY_SLOTS_PER_ROW` 个就往下排一个纵向单位，行高跟着
          翻倍（一组的键数没有上限，不会悄悄丢掉看不见的那几条）；
        * 提交时由 :func:`keys_text_of_data` 把整行还原成 JSON 数组文本，写回走
          各段自己的 ``KeyBindings`` 转换器（单键 / 快捷键 / 和弦三种形态照旧）。

        多单位的那几行要补一个**空** label 占住注解槽（见下面的 ``fillers``）：
        :func:`~albuswall.ui.widgets.delegate.check_layout` 按 ``row`` 分带检查
        「每一行都走到最右一列」，而跨单位的说明 / 注解只记在 ``row=0`` 那一条上
        —— 空 label 不画任何东西（字段名是空串，取不到值），只是让那一带也有
        一个右端点，行内因此没有空洞。
        """
        # 一组键位：多出来的那一格留给"再加一条"；单键 / 快捷键 / 和弦：只有一格
        # （多给一格等于让用户录一个写不回去的第二个键）。
        collection = is_key_collection(entry.annotation, entry.type_name)
        count = key_slot_count(texts) if collection else 1
        bands = key_band_sizes(count)
        units = len(bands)
        layout: list[GridSpec] = [
            label_spec(FIELD_NAME, col=0, w=self._name_cols,
                       variant=VARIANT_FIELD, h=units),
        ]
        fillers: list[GridSpec] = []
        first = 0
        for band, peers in enumerate(bands):
            width, extra = divmod(self._value_cols, peers)
            col = self._name_cols
            for offset in range(peers):
                # 余下的列分给前几格：每行的格子首尾相接、一起铺满值槽。
                cell = width + (1 if offset < extra else 0)
                layout.append(GridSpec(
                    key_field(first + offset), col, band, cell, 1, KIND_KEYSEQ))
                col += cell
            first += peers
            if band:
                fillers.append(GridSpec(
                    "", self._name_cols + self._value_cols, band,
                    self._meta_cols, 1, KIND_LABEL, variant=VARIANT_VALUE))
        # 注解只写在第一带（``h=1``）：它跨带的话会和后面几带的空 label 撞矩形，
        # 而跨带那条「每带都到最右列」由空 label 顶上。
        layout.append(label_spec(
            FIELD_META,
            col=self._name_cols + self._value_cols,
            w=self._meta_cols, h=1,
            variant=META_DIRTY_VARIANT if entry.dirty else VARIANT_VALUE,
        ))
        layout.extend(fillers)
        return FormRow(
            data={
                FIELD_NAME: entry.label,
                **key_slots_data(texts, count),
                FIELD_META: self.meta_of(entry),
            },
            layout=tuple(layout),
            assemble=lambda data: keys_text_of_data(
                data, count, collection=collection),
            same=keys_unchanged,
        )

    @staticmethod
    def plan_of(entry: SettingEntry) -> ValuePlan:
        """这条设置的取值组件计划（类型 → 组件，见 :mod:`.kinds`）。

        计划来自声明，然后过一道闸（:meth:`gate_plan`）。例外表里点名了计划的
        行不走这里（见 :meth:`override_row`），但同样过那道闸。
        """
        return SettingForm.gate_plan(
            entry, path_plan(entry, plan_for(
                entry.annotation, entry.type_name, entry.choices)),
        )

    @staticmethod
    def gate_plan(entry: SettingEntry, plan: ValuePlan) -> ValuePlan:
        """把一份计划按**值**收口。三道闸，因为都要看值（``kinds`` 只拿得到声明与候选）：

        0. 候选（``entry.choices``，来自 ``field(choices=...)``）交给 kinds 决定
           组件；候选为空时它自己退回注解的类型；
        1. **候选里没有当前值**（下拉 / 两态勾选框）→ 只读。下拉控件找不到匹配项
           会默默显示第 0 个候选 —— 那等于改显示了值（并且一编辑就会把那个候选
           写回去）；
        2. **数值的精度 / 范围**（:func:`numeric_plan`）→ 小数位跟着值走；数值格
           表示不了的值退回文本，避免"编辑一次就改了值"；
        3. **一组键位（``KeyBindings``）** → 键位格。绑了几条就摆几个格子
           （见 :meth:`key_row`），所以"多条"不再退回文本；值不是合法键位时只读。
        """
        if plan.kind in (KIND_COMBO, KIND_CHOICE) \
                and str(entry.value) not in plan.options:
            return as_read_only(
                plan, "只读：当前值不在声明的候选里（控件会显示成别的候选）")
        if plan.kind in (KIND_NUMBER, KIND_NULLABLE_NUMBER):
            return numeric_plan(plan, entry.value)
        if plan.kind == KIND_KEYSEQ and binding_texts(entry.value) is None:
            return as_read_only(
                plan, "只读：这个值不是合法键位（录进去也写不回）")
        return plan

    @staticmethod
    def meta_of(entry: SettingEntry) -> str:
        """右侧注解的一行文本：``类型 · 文件 · 状态``。

        状态只有两种：``unsaved``（内存里有改动没落盘）与 ``default``（值是声明
        默认值、文件里没有这一行）。两者都只在有意义时出现 —— 正常行只显示
        ``str · config.ini``。

        ``default`` 有两条来路，而它在界面上是**同一件事**：这一行被右键「设置为
        默认」（``entry.deleted``，写回时那一行会被删掉），或者它本来就没有配置过
        （``not entry.loaded``）。「重设」不走这条 —— 它把默认值写成普通的值，所以
        行上没有这个标记。
        """
        parts = [part for part in (entry.type_name, entry.file) if part]
        if entry.dirty:
            parts.append(translate_key("meta.unsaved", "unsaved"))
        elif entry.deleted or not entry.loaded:
            parts.append(translate_key("meta.default", "default"))
        return " · ".join(parts)

    def value_of(
            self,
            entry: SettingEntry,
            plan: ValuePlan | None = None,
    ) -> object:
        """值 → 组件要的原生形态（``bool`` / ``int`` / ``str``）。

        * ``bool`` 给勾选框：必须真是 ``bool``，否则 ``setChecked(bool(value))``
          会把字符串 ``"false"`` 当成真；
        * ``int`` 给数值格：转不过去就落 0（真要坏值，写回时配置器会报错，
          而不是在这里抛异常把整页拖垮）；
        * ``combo`` 给选项文本（候选是文本，值也按文本比）；
        * ``keyseq`` 给**那一条键**的文本（``Ctrl+Alt+N``），见 :func:`key_text_of`；
        * 其余给文本：``str`` 原样（**空串就是空串**，不是 ``""`` 两个引号 ——
          这个值现在会被写进编辑器、再写回配置），非 ``str`` 用
          :attr:`SettingEntry.value_text` 那套一行写法。只读的值同样走这条
          （它只需要"显示得像人写的"）。
        """
        plan = plan if plan is not None else self.plan_of(entry)
        kind = plan.kind
        if kind == KIND_RAW_PATH:
            return entry.raw_text
        if kind == KIND_KEYSEQ:
            return key_text_of(entry)
        if kind == KIND_LABEL:
            return entry.value_text
        if kind == KIND_COMBO:
            return "" if entry.value is None else str(entry.value)
        if kind == KIND_CHOICE:
            return "" if entry.value is None else str(entry.value)
        if kind == KIND_CHECK:
            return bool(entry.value)
        if kind in (KIND_NUMBER, KIND_NULLABLE_NUMBER):
            number = number_of(entry.value)
            if number is None:
                return None if kind == KIND_NULLABLE_NUMBER else 0
            if plan.decimals == 0:
                return int(round(number))
            return round(number, plan.decimals)
        if isinstance(entry.value, str):
            return entry.value
        return entry.value_text

    # -- 段标题 ---------------------------------------------------------
    def group(self, title: str, count: str = "") -> FormRow:
        """一段的标题行：标题 + 一条分隔线 + 右端的条数。

        条数（``9`` / ``3/8``）以前只塞在 ``data`` 里、没有版位，等于没画；现在它
        占最右一列 —— 折叠起来以后，一行标题得同时说明"这是哪一段、里面几条"。
        """
        tail = 1                       # 右端条数占 1 列
        return FormRow(
            data={FIELD_TITLE: title, FIELD_COUNT: count},
            layout=(
                label_spec(FIELD_TITLE, col=0, w=self._name_cols,
                           variant=VARIANT_GROUP),
                GridSpec("", self._name_cols, 0,
                         self._value_cols + self._meta_cols - tail, 1,
                         KIND_SEPARATOR),
                label_spec(FIELD_COUNT,
                           col=self._name_cols + self._value_cols
                           + self._meta_cols - tail,
                           w=tail, variant=VARIANT_VALUE),
            ),
        )
