# 设置页改版方案

> **状态：A / B / C 三步已实现**（见文末「实现记录」）。本文保留改动前的现状描述，
> 用来对照；下面的数字是**改版前**的实测值。

前提：这一轮只动**布局与交互**，配色 / 对比度 / 字体观感另说。目标不是把设置页做成
"通用设置面板"，而是让它**看起来是这个应用的一页** —— 现有四页的骨架、标题栏的语言、
详情页的状态行，就是它可以照抄的东西。

## 0. 先说清楚现状（实测，1180×800）

```
SettingsPage 1180x770
├ SettingCloseButton   1180x40  @(0,0)     ← 四页里唯一贴边的全宽关闭条
└ SettingSetting       1180x730 @(0,40)    ← 面板（圆角 16 / 磨砂渐变）
   外框 margins 18,10,18,12  spacing 8
   ├ 页头      title@(18,10) 50x30  "Settings" + summary@(78,10) 134x30 + ⟳@(1132,10) 30x30
   ├ 搜索框     search@(18,48) 1144x32
   ├ 表格       grid@(18,88)  1144x605   ← 102 行 / 11 段，40px 行高，可见 15 行
   └ 页脚       status@(18,701) 62x17 + hint@(913,701) 249x17
```

栅格 4/5/3（viewport 1136 → 名字 379 / 值 473 / 注解 284）：字段名**右对齐**、平均宽
100px，所以每行左侧空出约 280px；值槽放不下 6 条长路径（最长 538px）。

## 1. 现有设计里"该照抄"的四条约定

| 约定 | 出处 | 设置页现状 |
| --- | --- | --- |
| **全宽关闭条**（页面第一行、贴边、40px 圆角胶囊） | Album / Source / Detail / Settings 都有 | 已经有，但只有设置页是真贴边（其余 9~10px 内缩，见 `UI_TODO.md` #2） |
| **页面标题由标题栏承载**，页面内不重复写一遍 | `album_presenter._apply_chrome`：主标题 / 副标题 / 封面进 `TitleBar` | 设置页自己写了一行页头 |
| **底部一行状态行**（vim statusline：左边模式、中间状态、右边可用键） | `DetailStatusBar` | 页脚是"计数 + 一句提示"两段，没有模式感 |
| **12 列栅格 + 委托渲染** | `GRID_COLS` / `DualRenderDelegate` | 一样的栅格，但 4/5/3 的分法和真实数据不匹配 |

## 2. 改版后的版面

```
┌──────────────────────────────────────────────────────────────┐
│ ✕                                                            │ 全宽关闭条 40px
├──────────────────────────────────────────────────────────────┤
│ [🔍 Search settings…                                    ] ⟳  │ 搜索行 32px（聚焦落点）
├──────────────────────────────────────────────────────────────┤
│ Interface                                        9           │ 段标题（可折叠）
│   ui.theme          default              str · ui.ini        │
│   ui.language       en_US                str · ui.ini        │
│ ...                                                          │
│ Interfaces keys ◂ 12/91 matched                               │
├──────────────────────────────────────────────────────────────┤
│ SETTINGS │ 91 settings │ type to filter · Enter jump · Esc ⏎ │ 状态行 24px
└──────────────────────────────────────────────────────────────┘
```

* **标题栏**（窗口顶部那条，已经有 36px 主标题 + 12px 副标题）在设置页打开时显示
  `Settings` / `91 settings · 11 sections`，页面内不再重复页头 —— 省 38px，且切页时
  标题栏是连续变化的（相册名 → Settings），不会"半页标题突然消失"。
* **搜索行**把 `⟳ 重读` 收到同一行右端，省掉一行独立按钮位。
* **状态行**合并现在的 `status_label` + `hint_label`：未过滤时右边只放提示，过滤时左边
  变成 `12/91 matched`（现在是页头 summary 和页脚同时报数，同一件事说两遍）。

省下的高度：38（页头）+ 8（间距）= 46px，全给表格 → 可见行从 15 涨到 16。

## 3. 栅格：4/5/3 → 3/6/3，字段名改左对齐

| 槽 | 现在 | 改后 | 依据 |
| --- | --- | --- | --- |
| 名字 | 4 列 ≈ 379px，**右对齐** | **3 列 ≈ 286px，左对齐** | 最长名字 `source_trash.orphan_min_age_seconds` = 221px，286 够；左对齐后与段标题共用一条左边缘（现在段标题在 x=0、名字贴 x=379，两条对齐轴） |
| 值 | 5 列 ≈ 473px | **6 列 ≈ 568px** | 最长值 538px（解析后的主题绝对路径），现在被 `ElideRight` 截掉尾巴 |
| 注解 | 3 列 ≈ 284px | 3 列 ≈ 284px（不变） | 最长注解 231px |

改动点：`ui/setting/rows.py` 的 `NAME_COLS = 3`（`VALUE_COLS` 由 `GRID_COLS - NAME_COLS
- META_COLS` 自动变成 6）；`LabelComponent._alignment` 里 `VARIANT_CAPTION` 的右对齐对
"表单字段名"这种宽槽不适用 —— 要么给设置页一个新的 variant（`VARIANT_FIELD`），要么让
`label_spec` 显式传对齐。

> 右对齐原本的理由（`components.py:345-352` 的注释）是"短标签 + 冒号连成一列"，那是
> 详情页信息面板的形态；设置页的槽宽是它的 4 倍，理由不成立。

## 4. 六个长路径：`ElideMiddle`

`LabelComponent.write_widget`（`components.py:365-373`）一律 `ElideRight`。路径行
（`KIND_RAW_PATH`）应该中间省略 —— 尾巴才是"哪个文件"。落点：给 `GridSpec` 加一个
`elide` 字段（默认 `ElideRight`），`rows.value_spec` 在 `browse` 非空时传 `ElideMiddle`。

同时**修内联编辑器的几何**：`tests/test_ui/widgets/delegate` 里被注释的三条用例记录的
就是这件事 —— 编辑器拿到 `(106,4,1112,32)`，而 spec 矩形是 `(70,4,720,32)`。设置页的
"点一下值就能改"用的正是这条路径，几何对不上意味着编辑器会盖过值槽 + 注解槽。

## 5. 段标题：可折叠

102 行 / 11 段，滚动很长。`ui/widgets/widget/collapsible_group_box.py` 已有实现，可复用
它的"折叠状态 + 动画"语言；`SettingHeader` 行加一个 `collapsed` 标记，模型在
`_rebuild` 时跳过折叠段的行，委托在段标题行右边画计数（`HeaderCountRole` 已经有 `12/91`
的文本）。

折叠状态是否持久化（写进 `[window]` 段）先不做，算 P2。

## 6. 交互（这一页的键盘与反馈）

现在：进页面焦点落搜索框；输入即过滤 + 第一个命中行高亮；Enter 把焦点交给表格
（`view.py:288-298`）；Esc 在输入框里先清词、再退表格，表格里退回输入框。

改后（配合 `UI_TODO.md` #6 的 Esc 收敛）：

| 键 | 行为 |
| --- | --- |
| 输入任意字符 | 过滤 + 高亮首个命中（不变） |
| `Enter` | 焦点进表格（不变）；表格里 `Enter` 打开编辑器（不变） |
| `Esc` | 表格里 → 回搜索框；搜索框里 → 直接关页（不再"先清词再关"，清词用 `Ctrl+U` 或清空按钮） |
| `/` | 任意位置聚焦搜索框（与 `content.search` 的 `Ctrl+F` 同一个槽，设置页打开时优先级更高） |
| `↓` / `↑` | 表格内移动（不变） |

写回反馈现在是"静默成功"（`SettingsPresenter.write_back` 成功 → `reload()`，无提示）。
改后状态行右侧闪一条 `saved · ui.theme`（1.5s 后回到提示文案），失败仍然走
`error → toast` 的老链路。

## 7. 落点清单（按文件）

| 文件 | 改什么 |
| --- | --- |
| `ui/window/overlay_page.py`（新） | `OverlayPage` 基类：全宽关闭条 + 9px 根边距 + `content_layout` + `close_requested` + `focus_initial()` 钩子；四页继承（先只改设置页，其余页后续迁） |
| `ui/window/settings_page.py` | 去掉自己的边距与关闭条，改用基类；`focus_initial` 交给视图 |
| `ui/setting/view.py` | 删页头行、搜索行合并 `⟳`、页脚换状态行；`_update_labels` 拆成"状态 + 模式" |
| `ui/setting/rows.py` | `NAME_COLS 4 → 3`；段标题行加折叠标记；`value_spec` 传 elide 模式 |
| `ui/setting/grid_style.py` | 字段名 variant（左对齐）对应的 QSS 选择器 |
| `ui/widgets/delegate/dual_render_delegate/{components,spec}.py` | `GridSpec.elide`；`LabelComponent` 支持中间省略；修编辑器几何对齐 |
| `ui/presenter/settings_presenter.py` | `reload()` 后写 `TitleBar.set_title/set_description`；`write_back` 成功 → 状态行提示 |

数据链路（`_collect_entries` / `write_back` → `MainPresenter.update_settings` /
`_capture_viewport` 的滚动保持）**一律不动**。

## 8. 建议分三步做

| 步 | 内容 | 风险 | 效果 |
| --- | --- | --- | --- |
| **A** | 栅格 3/6/3 + 字段名左对齐 + 长路径 `ElideMiddle` + 修编辑器几何 | 低（纯版位 + 一条 `elide`） | 左侧 280px 空带消失、6 条路径不再被截断；顺带把 3 条被注释的用例恢复 |
| **B** | 标题进标题栏、搜索行合并、底部状态行合并 | 中（动 `_update_labels` 与 `SettingView` 的版面） | 版面从"三段堆叠"变成"一页 + 状态行"，与详情页同语言；可见行 +1 |
| **C** | 段折叠 + `OverlayPage` 基类推广到四页 | 中高（跨页） | 长表格可控；四页边距/关闭条统一 |

先做 A，做完我可以在离屏下把新版页面重新 dump 一次布局，用数字对照"空带消失 / 路径
不再截断"。

---

## 实现记录（A + B + C 全部落地）

### 改后的实测版面（1180×800）

```
OverlayPage 1180x770
├ close_button   1180x40  @(0,0)      ← 四页统一：全宽、贴边
└ body           1180x730 @(0,40)     边距 9 / 间距 6（基类给）
   └ SettingSetting 1162x712 @(9,9)   面板（卡片内边距 9 → 内容左缘 18）
      ├ 搜索行      search@(9,9) 1106x32 + ⟳@(1123,10) 30x30
      ├ 表格        grid@(9,49)  1144x629   栅格 3/6/3 → 名字 284 / 值 568 / 注解 284
      └ 状态行      status@(9,686) + hint@(904,686)
```

* 标题栏在设置页打开时显示 `Settings` / `11 sections · 91 settings`；
* 值槽 568px ≥ 最长值 538px → **0 条值超出槽**（改版前 6 条）；
* 名字槽 284px，最长名字 221px（占 78%），且与段标题共用一条左边缘（不再右对齐）。

### A · 栅格与对齐

| 改动 | 落点 |
| --- | --- |
| 栅格 4/5/3 → **3/6/3** | `ui/setting/rows.py`（`NAME_COLS = 3`，`VALUE_COLS` 自动 6） |
| 字段名**左对齐**：新增 `VARIANT_FIELD`，`caption` 的右对齐留给窄槽场合 | `dual_render_delegate/spec.py`、`components.py`（`_alignment`）、`grid_style.py`（`QLabel[variant="field"]`） |
| 只读值超宽时**中间省略**：`GridSpec.elide` + `ELIDE_MIDDLE/…` | `spec.py`、`components.py`（`_elide_mode`）、`kinds.value_spec(elide=…)` |

> 6 条长路径是 `kind=input`（`QLineEdit`），它们的修法是**值槽变宽**而不是省略号 ——
> 输入框没有"省略"，超宽只能靠光标滚动。`elide` 用在只读值（`label`）那一类上。

### A · 内联编辑器几何

`tests/test_ui/widgets/delegate` 里那三条被注释的用例，怀疑"编辑器盖过整行"。在**真实
设置页**上复测（`prototypes/diagnostics/measure_settings_page.py` 的同一段逻辑）：

```
spec 矩形 (288, 44, 560, 32)   编辑器几何 (288, 44, 560, 32)   → 相等
```

所以 `updateEditorGeometry` 在正式页面上是对的；那三条用例对不上，是**演示视图
（`GridTable` + `DEFAULT_LAYOUTS`）在离屏环境里尺寸不对**，不是产品缺陷。三条断言
继续留在注释里，恢复时需要先让演示视图的尺寸稳定（见 `UI_TODO.md`「已注释的用例」）。

### B · 信息架构

| 改动 | 落点 |
| --- | --- |
| 页名 / 概览进标题栏；页面里删掉页头行 | `SettingView.summary_changed` → `SettingsPresenter.apply_chrome()`；收起设置页时 `MainPresenter._on_overlay_changed` 把相册那一套写回去（`AlbumPresenter.apply_chrome()`） |
| `⟳ 重读` 并进搜索行右端 | `ui/setting/view.py:_build_ui` |
| 页脚保持一行（计数 + 可用键），删掉与页头重复的计数 | `_update_labels`（概览只走 `summary_changed`） |

### C · 折叠与公共框

| 改动 | 落点 |
| --- | --- |
| 段标题可折叠：点标题收 / 展，标题前带 `▾` / `▸`，右端显示条数 | `ui/setting/model.py`（`_collapsed` / `set_collapsed` / `toggle_collapsed` / `header_at`）、`ui/setting/rows.py:group`（条数占最右一列）、`ui/setting/view.py:_on_row_clicked` |
| 搜索时自动展开（折叠不改状态，清空搜索后恢复收起） | `model._rebuild`（`collapsing = not self._query.strip()`） |
| 新增 `OverlayPage` 基类：磨砂底 + 全宽关闭条 + 9px 内容区 + `close_requested` + `focus_initial()` | `ui/window/overlay_page.py`；Album / IngestSource / Detail / SettingsPage 四页改为继承 |

改后四页的框（实测）：

```
album     close=(0, 0, 1180, 40)  body=(0, 40, 1180, 730)
detail    close=(0, 0, 1180, 40)  body=(0, 40, 1180, 730)
settings  close=(0, 0, 1180, 40)  body=(0, 40, 1180, 730)
source    close=(1, 1, 1178, 40)  body=(1, 41, 1178, 728)   ← 主题给 #IngestSource 留了 1px 边框
```

### 还没做的

* `#IngestSource` 那 1px 边框让导入源页比另外三页内缩 1px（主题层，不是布局代码）；
* 折叠状态不持久化（要不要写进 `[window]` 段还没定）；
* 搜索行的 `/` 键、`Esc` 一步关页（依赖 `UI_TODO.md` #6 的 Esc 收敛）；
* 键位提示（`UI_TODO.md` #7）。
