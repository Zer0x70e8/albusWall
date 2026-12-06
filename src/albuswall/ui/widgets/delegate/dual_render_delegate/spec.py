# -*- coding: utf-8 -*-
"""栅格排版的数据契约：自定义 Role、组件种类、:class:`GridSpec`。

这一层是**纯数据**，不碰任何 QWidget，所以布局预设与几何换算都能脱离 Qt
控件单测。

数据流（一行 = 一个 model item 的两条 role）::

    item.setData({"name": "配置项 1", "mode": "自动", ...}, DataRole)  # 字段名 -> 值
    item.setData((GridSpec(...), ...),                        LayoutRole)  # 布局

委托拿到这两条 role 后：先按 ``LayoutRole`` 逐个算出矩形，再把 ``DataRole``
里同名字段的值交给对应的渲染组件。两者互不依赖 —— 同一份数据可以换任何布局
重排，同一份布局可以套任何数据。

**值是 Python 原生类型**（``str`` / ``bool`` / ``int`` / ``float``），不是一律
转成字符串：``check`` 收 ``bool``、``number`` 收数字、``combo`` 收选项文本。
组件自己决定怎么把值画出来（见 :mod:`~.components`）。
"""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import Qt

#: 单元格数据（``dict[str, Any]``）挂在 item 上的 role。
DataRole = Qt.UserRole
#: 单元格布局（``tuple[GridSpec, ...]``）挂在 item 上的 role。
LayoutRole = Qt.UserRole + 1

# ---- 组件种类 --------------------------------------------------------
#: 说明性 / 只读文字（QLabel）。
KIND_LABEL = "label"
#: 单行文本输入（QLineEdit）。
KIND_INPUT = "input"
#: 口令输入（QLineEdit，回显掩码）。
KIND_PASSWORD = "password"
#: 多行文本（QPlainTextEdit）。
KIND_MULTILINE = "multiline"
#: 数值（QDoubleSpinBox，``decimals=0`` 时按整数看待）。
KIND_NUMBER = "number"
#: 滑块 + 数值（复合控件，拖动释放才提交）。
KIND_SLIDER = "slider"
#: 下拉选择（QComboBox，值为选项文本）。
KIND_COMBO = "combo"
#: 单选组（复合控件，值为选项文本）。
KIND_RADIO = "radio"
#: **默认候选 + 自定义**（复合控件：勾选框切两态 + 下拉 + 输入框）。
#:
#: 值与 :data:`KIND_COMBO` 同型 —— **一段文本** —— 但多一档自由输入：
#:
#: * 文本正好是 ``options`` 里某一项 → **候选模式**：下拉停在那 一项，输入框禁用；
#: * 其它任何文本（含空串） → **自定义模式**：勾选框勾上，输入框可编辑。
#:
#: 模式不另存一份状态，它就是「值在不在候选里」的推论 —— 所以刷新、换布局、
#: 换数据之后模式不会漂。复选框是**入口**不是存储：勾上 = 允许自己填，取消 =
#: 回到候选（值取下拉当前那一项）。
KIND_CANDIDATE = "candidate"
#: 勾选框（QCheckBox，值为 ``bool``；点一下直接改数据，不开编辑器）。
KIND_CHECK = "check"
#: 颜色（复合控件：色值文本 + 色块预览，值为 ``"#RRGGBB"``）。
KIND_COLOR = "color"
#: 路径（复合控件：路径文本 + 浏览按钮）。
KIND_PATH = "path"
#: **原文**路径（复合控件：原文文本 + 「⇄」解析预览 + 浏览按钮）。
#:
#: 与 :data:`KIND_PATH` 的区别只在**值是什么**：``path`` 编辑的是已经解析好的路径，
#: ``raw_path`` 编辑的是**文件里那一段原文** —— ``${path:config}/theme`` 这种模板、
#: ``log_config.ini`` 这种相对名都原样保留，写回文件的就是这段文本。所以浏览按钮
#: 选中的绝对路径也是原样写进原文（不替用户换算成模板）。
KIND_RAW_PATH = "raw_path"
#: 快捷键（QKeySequenceEdit，值为 ``"Ctrl+Q"`` 这种文本）。
KIND_KEYSEQ = "keyseq"
#: **空地**：这一格不归委托管，留给外面摆真控件。
#:
#: 委托只做它本来就只该做的事 —— 把 :func:`~.geometry.spec_rect` 算出来交给
#: 视图，自己不画、不点、没有值（:class:`~.components.SlotComponent` 画出来的
#: 是一片空）。真正的控件由 :meth:`~.view.GridTable.set_slot_widget` 摆成视图
#: 的**真子控件**：它有自己的事件、自己的样式、自己的生命周期，委托连它是什么
#: 都不问。所以"能不能点"、"长什么样"、"值怎么存"全是那一侧的决定。
KIND_SLOT = "slot"
#: 纯装饰分割线（没有值、不可点）。
KIND_SEPARATOR = "separator"

# ---- 说明文字的样式变体 ----------------------------------------------
#: 字段名（"名称："）。说明槽里最常见的一种，**右对齐**（冒号连成一列）。
VARIANT_CAPTION = "caption"
#: 表单字段名：与 ``caption`` 同色，但**左对齐**。
#:
#: ``caption`` 的右对齐是给"窄说明槽 + 短标签"用的（详情页信息面板）；表单里
#: 字段名占三四列、名字长短不一（``ui.theme`` vs
#: ``source_trash.orphan_min_age_seconds``），右对齐会让每个名字贴到值槽左缘，
#: 于是段标题（左对齐）与字段名形成两条对齐不了的竖线，中间空出一大片。
VARIANT_FIELD = "field"
#: 只读值（不需要编辑的文字）。
VARIANT_VALUE = "value"
#: 分组标题：跨满整行，**不属于说明槽**，因此不受说明槽宽度约束。
VARIANT_GROUP = "group"

# ---- 说明文字的省略位置 ----------------------------------------------
#: 右侧省略（默认）：尾巴先被剪掉。
ELIDE_RIGHT = "right"
#: 中间省略：头尾都留一点。路径类值得用它 —— 尾部才是"哪个文件"。
ELIDE_MIDDLE = "middle"
#: 左侧省略：只留尾巴。
ELIDE_LEFT = "left"
#: 不省略（超宽就被硬裁）。
ELIDE_NONE = "none"

#: 全部种类（顺序 = 文档 / 测试里的展示顺序）。
KINDS: tuple[str, ...] = (
    KIND_LABEL,
    KIND_INPUT,
    KIND_PASSWORD,
    KIND_MULTILINE,
    KIND_NUMBER,
    KIND_SLIDER,
    KIND_COMBO,
    KIND_CANDIDATE,
    KIND_RADIO,
    KIND_CHECK,
    KIND_COLOR,
    KIND_PATH,
    KIND_RAW_PATH,
    KIND_KEYSEQ,
    KIND_SLOT,
    KIND_SEPARATOR,
)

# ---- 浏览方式（``GridSpec.browse`` 的取值）-----------------------------
#: 浏览按钮开**目录**选择（``QFileDialog.getExistingDirectory``）。
BROWSE_DIR = "dir"
#: 浏览按钮开**文件**选择（``QFileDialog.getOpenFileName``）。缺省，即空值。
BROWSE_FILE = "file"
#: 浏览按钮开**文件**选择，但只把**文件名**写进原文。
#:
#: 给"值本身就是一个名字"的设置用（``[files]`` 的 ``log_config.ini`` / ``db.db``：
#: 它们会被 ``${path:config}/${files:log}`` 这样的模板拼进目录）。同一支文件对话框，
#: 只是落进原文的是 ``Path(选中).name`` —— 否则选完就写成绝对路径，模板一拼就错。
BROWSE_NAME = "name"


@dataclass(frozen=True)
class GridSpec:
    """一个子部件在单元格里的位置和画法。

    栅格是「横向 12 列 × 纵向 N 个单位」：``col`` / ``w`` 永远相对 12 列，
    ``row`` / ``h`` 相对这份布局需要的**纵向单位数**
    （见 :func:`~.geometry.row_units`），而不是行高整数。
    """

    field: str = ""
    """从 ``DataRole`` 的 dict 里取哪个键（分割线等无值部件可以留空）。"""

    col: int = 0
    """起始列，0 起。"""

    row: int = 0
    """起始行（纵向栅格单位），0 起。"""

    w: int = 1
    """横向占几列，>= 1。"""

    h: int = 1
    """纵向占几个单位，>= 1。"""

    kind: str = KIND_INPUT
    """渲染种类，见 :data:`KINDS`。"""

    text: str = ""
    """静态文案。

    ``label`` 用它当说明文字（``"名称："``）；``check`` 用它当勾选框右侧的
    文字；``candidate`` 用它当「自定义」那个勾选框的标签（空 =「自定义」）。
    非空时它优先于 ``field`` 的值，其它种类忽略本字段。
    """

    options: tuple[str, ...] = ()
    """``combo`` / ``radio`` 的选项文本（值就是选中的那一项）。"""

    limits: tuple[float, float] = (0.0, 99.0)
    """``number`` / ``slider`` 的取值范围。"""

    step: float = 1.0
    """``number`` / ``slider`` 的单步。"""

    decimals: int = 0
    """``number`` 的小数位数（0 = 按整数显示与回写）。"""

    browse: str = ""
    """``path`` / ``raw_path`` 的浏览按钮开哪种选择器：``"dir"`` 或 ``"file"``。

    空 = :data:`BROWSE_FILE`（沿用"浏览文件"的老行为）。一个种类服务两种路径
    （目录 / 文件），区别只是这一格点开的是哪种对话框 —— 不为它们再拆一个 kind。
    """

    resolved: str = ""
    """``raw_path`` 的**解析后**文本（原文里的 ``${...}`` 展开之后）。

    「⇄」把它显示在**同一个**输入框里（只读），所以"这一段落到哪个绝对路径"不用离开
    这一格就能看见；空串 = 没有可预览的解析结果。
    """

    variant: str = ""
    """样式变体名，写进控件的 ``variant`` 动态属性，供 QSS 用属性选择器定位。

    同一种 ``kind`` 往往要看场合换样式（说明文字 vs 只读值 vs 分组标题；
    普通输入 vs 搜索框）。与其为每种外观再拆一个 ``kind``，不如让
    ``kind`` 只决定「是什么控件」、``variant`` 决定「长什么样」::

        QLabel[variant="caption"] { color: #666666; padding-left: 2px; }
        QLabel[variant="value"]   { color: #222222; }
        QLineEdit[variant="search"] { padding-left: 18px; }

    被绘制的格子与真编辑器会拿到**同一个** ``variant``，所以两边样式一致。
    """

    elide: str = ""
    """说明 / 只读文字的省略位置，见 :data:`ELIDE_RIGHT` 等常量。

    空串 = :data:`ELIDE_RIGHT`（默认，尾巴先被剪）。路径类值该用
    :data:`ELIDE_MIDDLE`：``/home/u/.config/…/theme/dark` 这种值，右边省略
    恰好把"是哪个文件"剪掉，左边省略又把"在哪个目录"剪掉。
    """
