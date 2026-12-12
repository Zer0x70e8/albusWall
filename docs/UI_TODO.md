# UI 布局与交互 TODO

这份清单来自一次**整窗布局 / 交互逻辑**审查（离屏把窗口跑起来 dump 布局树 + 读代码 +
跑用例），只记「布局」和「交互」，不记配色 / 对比度 / 字体美观。

复现工具（都在 `prototypes/diagnostics/`）：

```bash
QT_QPA_PLATFORM=offscreen .venv/bin/python prototypes/diagnostics/dump_layout.py album
QT_QPA_PLATFORM=offscreen .venv/bin/python prototypes/diagnostics/dump_layout.py detail
QT_QPA_PLATFORM=offscreen .venv/bin/python prototypes/diagnostics/dump_layout.py source
QT_QPA_PLATFORM=offscreen .venv/bin/python prototypes/diagnostics/shot_settings_page.py ./.shots
```

## 基线（1180×800 窗口实测）

```
TitleBar 1180x168   action_bar 24 + tool_bar 144     ← 占窗口 21%
WindowOverlay 1180x770   (top = action_bar 下沿 + 1)
  Album     边距 9   关闭条 1162x40 @(9,9)     内容左缘 9
  IngestSource 边距 10 关闭条 1160x40 @(10,10)  内容左缘 10
  Detail    边距 9   关闭条 1162x40 @(9,9)     内容左缘 9
  Settings  边距 0   关闭条 1180x40 @(0,0)     内容左缘 18
```

---

## 状态总览

| # | 问题 | 状态 |
| --- | --- | --- |
| 1 | 浮层几何只在 `resizeEvent` 同步 + `height_size_changed` 死信号 | **未做** |
| 2 | 四个浮层页各自手搓"框" | **已做**（`OverlayPage` 基类，四页统一） |
| 3 | 标题栏吃掉 21% 高度、封面在标题下面 | **未做** |
| 4 | 相册页主操作会被滚走 | **未做** |
| 5 | 详情页同屏重复动作 / 三套翻页入口 | **未做** |
| 6 | Esc 三层语义 | **未做** |
| 7 | 三套键盘系统、键位不可发现 | **未做** |
| 8 | 焦点五处在管 | 部分（`focus_initial` 收进 `OverlayPage`） |
| 9 | 导入源页无未保存拦截 | **未做** |
| 10 | toast 无最大宽度 | **未做** |
| 11 | 浮层页状态一律保留、无重置入口 | 部分（设置页折叠状态 + 概览已收口） |

设置页那一轮（`docs/SETTINGS_PAGE_PLAN.md`）顺带把 #2 做完了；其余照旧。

## P0 · 结构性问题（一次改动，四页受益）

### 1. 浮层几何只在 `resizeEvent` 里同步，而且会算错一次

`window.py:466` `_update_overlay_geometry()` 是浮层（以及 content / back_ground）唯一
的几何来源，调用点只有 `resizeEvent`（`window.py:471-477`）。

两个症状：

* **首次显示偏 6px**：resizeEvent 跑在标题栏布局之前，读到的是上一轮高度。实测同一个
  窗口连续 resize：第一次 `overlay.y=30`，之后 `y=24`（action_bar 真实高度 24）。
* **标题栏高度变化不会跟随**：`titlebar.py:367-371` 在高度变化时发
  `height_size_changed`，但**全仓没有一处 connect** —— 是个死信号。换语言 / 换主题导致
  字号变、或窗口动作条变高时，浮层顶边停在旧位置。

修法（二选一）：

* **A（小）**：`window.py:__init__` 里 `title_bar.height_size_changed.connect(...)`，
  并在 `resizeEvent` 里把计算推迟到布局落地之后（`QTimer.singleShot(0, ...)` 或
  `event` 处理完再算一次）。
* **B（彻底）**：把 overlay / content / back_ground 交给 `QVBoxLayout`，标题栏提供"下沿
  高度"，手算那一套全部删掉。手算目前还顺带管着 title_bar 盖住 overlay 的 1px 重叠
  （`_update_overlay_geometry` 的 `+1`），走布局要一并处理。

### 2. 四个浮层页各自手搓"框" —— ✅ 已做

改成共用 `ui/window/overlay_page.py` 的 `OverlayPage`（磨砂底 + 全宽贴边关闭条 +
9px 内容区 + `close_requested` + `focus_initial()`），四页的 `_setup_ui` 只搭自己的
内容。改后实测：album / detail / settings 的关闭条都是 `(0,0,1180,40)`、`body` 都在
`(0,40,1180,730)`；source 因为主题给 `#IngestSource` 留了 1px 边框而是 `(1,1,1178,40)`。

下面是**改版前**的记录，留作对照：

四页都各自 `install_close_button` + 各自的 `setContentsMargins`，于是：

| 页 | 根边距 | 关闭条宽 | 关闭条 y |
| --- | --- | --- | --- |
| Album (`window/album.py:90-147`) | 9 | 1162 | 9 |
| IngestSource (`window/source/core.py:90+`) | **10** | **1160** | 10 |
| Detail (`window/detail.py:352-360`) | 9 | 1162 | 9 |
| Settings (`window/settings_page.py:47-57`) | **0**（视图内 18,10,18,12） | **1180** | 0 |

切页时内容左缘在 9 ↔ 10 ↔ 18 之间跳，关闭条的宽度 / 位置也在跳。

修法：抽一个 `OverlayPage` 基类（`ui/window/overlay_page.py`）：

* 全宽关闭条（40px，"用户喜欢的那个"，统一成 1180 宽的贴边版）；
* 统一 9px 根边距 + 内容区 `content_layout`，四页只往里塞自己的内容；
* `close_requested` 信号由基类统一发（现在每页自己接一层）。

---

## P1 · 明显不合适的地方

### 3. 标题栏吃掉 21% 的高度，且封面在标题下面

`titlebar.py:147-161`：`title_and_icon_layout` 是 `QVBoxLayout(title_label,
sub_title, icon_label)` —— 60×60 的专辑封面排在**标题和副标题下方**（实测
`title@[9,9] h49`、`sub_title@[9,58]`、`icon@[9,89] h60`），整条工具栏 144px。

附带两处：

* `action_bar` 高 24px，里面的 `TitleBarWindowTitle` 是 30px 高 → 纵向溢出 6px；
* 窗口最小尺寸 = 228×168（≈ 标题栏自身高度），拖到最小内容区归零。

修法：图标回到标题左侧（`QHBoxLayout`），`icon_label` 的 `setFixedSize(32,32)` 会被
主题的 `min-width: 3.5em` 撑成 60×60 —— 两处要给同一个数；窗口最小高度改成"标题栏 +
内容最小高"。

### 4. 相册页的主操作会被滚走

`album.py:121-143`：`Edit` / `+` 两个按钮在 `self.hover` 里，`hover` 在
`self.content` 里，而 `content` 比 `QScrollArea` 视口高 449px（实测 1148×1155 vs
706）。往下滚，两个主操作直接滚出屏幕。

修法：操作行移出 `QScrollArea`（放进 `AlbumRoot` 的固定行，或做成 viewport 上的叠层）。

### 5. 详情页同屏有两份同样的动作，翻页有三套入口

* `bottom_bar` 里有 `album / favourite / information / edit`（`detail.py:432-447`）；
  `status_bar` 的**整理态**那页又有 `DetailStatusFavoriteButton` /
  `DetailStatusInformationButton`。`_apply_state_visibility`（`detail.py:1121-1133`）
  只收放 bottom_bar，状态栏永远可见 → 整理态下收藏 / 信息各有两个入口。
* 翻页：状态栏 `‹ ›`（浏览态）+ 缩略图条（整理态）+ vim 键 `h/j/k/l`（两态都行）。

修法：动作只留一处（状态栏那套是 vim 语言的一部分，建议留状态栏、按钮排只放
album/edit/trash），翻页入口保留状态栏 + 键位。

### 6. Esc 有三层语义

实测（`Window.keyPressEvent`，`window.py:305-336`）：

```
相册开着，焦点在关闭按钮 → Esc #1 只清焦点、页面还在 → Esc #2 才收浮层
Shift+Esc → 一步收起
```

再叠加各页自己的 Esc（设置页：输入框清词 → 退回表格；详情页：编辑态退出 → 浏览态 →
关页），详情页最多要按 **4 下**才回网格。

修法：Esc 一步收浮层，焦点清理并进切页逻辑（`PassthroughStack` 换页时已经会
`_release_focus`）。Shift+Esc 保留作为"跳过任何确认"的直通。

---

## P2 · 一致性与可发现性

### 7. 键盘有三套并行系统，键位对外不可发现

| 系统 | 配置来源 | 机制 | 作用域 |
| --- | --- | --- | --- |
| 全局命令 | `shortcuts.ini`（槽内还有兜底键位） | `ShortcutBinder` 事件过滤器 | 窗口 |
| 详情页翻页 / 缩放 | `config.ini [viewer]`（7 行） | `QShortcut(WindowShortcut)` | 窗口 |
| 详情页命令键 | `config.ini [detail]`（20 行） | Detail 自建 `(键码,Shift)→动作` 表 | 页面内 |

同一概念三种写法：`app.quit = ["Ctrl+Q"]` / `next_asset = "Ctrl+Alt+N"` /
`next = ["Right","L"]`。

* 全局那套开箱可用（实测 9 个命令有键：`Ctrl+Q Ctrl+, Ctrl+W F11 Ctrl+F Ctrl+N F2
  Ctrl+D Del`；`window.album / window.source / content.preview / asset.restore`
  默认没绑），但 `setShortcut(` 全仓调用数 = **0** → 菜单项、标题栏按钮、详情页按钮
  都不显示键位。重度键盘驱动 + 零提示。
* 将来那个"快捷键设置页"要么只覆盖三分之一，要么得给三套写 UI。

修法：短期内给 `Menu` 的动作加 `setShortcut` + 按钮 tooltip 显示键位；中期把三套收成
一套"键位表 + 生效作用域"的模型（`[viewer]` / `[detail]` 迁移到 `shortcuts.ini`）。

**已落地的部分（三套都能在设置页里改）**：设置页多出的 `shortcuts` 段把全局命令
逐条列成行（`SettingsPresenter._shortcut_entries`），写回走注册表
（`bind_command` + `persist`，只把与默认表不同的条目落进用户表）；`[viewer]` /
`[detail]` 本来就是配置行，写完再叫一次 `ViewerPresenter.reload_shortcuts()`
热生效。三种写法（单键 / 修饰键组合 / 和弦）共用同一个键位格，"一个动作挂多个键"
是一行里摆多个格子（`ui.setting.rows.SettingForm.key_row`），不再退回 JSON 文本框。
仍未做：菜单 / 按钮上的 `setShortcut` 提示，以及把三套收成一套模型。

### 8. 焦点有五处在管

`PassthroughStack._release_focus`、`FocusIsolator`（实测 focusPolicy 11→0 生效）、
`WindowPresenter._on_overlay_changed`、各页 `focus_initial` / `focus_first`，以及
`Detail.showEvent`（`detail.py:1517-1535`）为"presenter 的 setFocus 静默失败"打的兜底。

现在能跑，但这是"焦点凭空消失"这类问题的高发结构。修法：把"切页 → 落焦"收进
`OverlayPage`（基类提供 `focus_initial()`，`PassthroughStack` 换页后统一调）。

### 9. 导入源页没有未保存拦截

`source/core.py:264 _on_close_detail()` 只是隐藏面板 + `clearSelection()`；
`source_presenter.py:226-234` 的草稿 `_draft_dto` 关闭时也不清理。于是：改了字段 →
关面板 / 切卡片 / Esc 关整页，改动静默丢弃，草稿还会在下次"添加"时复用旧 DTO。
`_on_apply_requested`（`source_presenter.py:236-252`）成功后直接 `reload()`，没有任何
回调提示。

修法：关闭前比较"表单当前值 vs 来源 DTO"，有差异就拦一次（toast + 二次确认 或
"放弃 / 保存"）；Apply 成功给一条 toast。

### 10. toast 没有最大宽度

`window.py:524-532 _place_toast()` 用 `label.sizeHint()` 定宽，只有 `x = max(0, ...)`
兜底；一条长错误消息会画出窗口外（右侧溢出）。修法：`setMaximumWidth(self.width() *
0.8)` + `setWordWrap(True)`。

### 11. 浮层页状态一律保留，但没有"重置"入口

四页都是常驻控件（构造期全建、切页 `setCurrentWidget`）。好处是切回来还是上次的样子
（滚动位置、搜索词、选中行都在）；代价是没有"回到相册顶层"的入口，且设置页的搜索词
会一直留着 —— 例如从搜索结果里点进详情再回来，仍然是被筛过的表。

修法：切换浮层页时给页面一个 `on_shown()` 钩子，需要重置的页自己决定（设置页清搜索词
与否是个产品选择，目前倾向"保留"，但要有显式清空入口）。

---

## 已注释的用例（保留备查）

`tests/test_ui` 里有 6 个用例已**整块注释**，恢复时去掉行首的 `# `：

| 文件 | 用例 | 失效原因 |
| --- | --- | --- |
| `widgets/delegate/test_dual_render_delegate.py` | `test_cells_do_not_blink` | 抓图尺寸在两次 `grab()` 之间变了（798×558 vs 1226×1556），diff 断言恒失败 |
| 同上 | `test_edit_roundtrip_writes_back_to_the_model` | 编辑器几何 `(106,4,1112,32)` ≠ spec 矩形 `(70,4,720,32)` |
| 同上 | `test_editing_cell_yields_to_the_editor` | 同上（编辑器盖过整行） |
| `widgets/delegate/test_dual_render_components.py` | `test_combo_editor_commits_choice` | 下拉编辑器几何 `(310,4,908,32)` ≠ spec 矩形 `(204,4,586,32)` |
| `setting/test_setting_paint_trace.py` | `test_the_watchdog_does_not_repaint_forever` | 走的是最简版 `MinimalSettingView`，看门狗已不在正式版路径上 |
| `widgets/delegate/test_dual_render_window.py` | `test_entry_opens_a_real_window` | 演示窗口高度没跟着 `DEFAULT_LAYOUTS` / 行高变，末尾几行落在窗口外（抓图 784×558，第 12 行 y=564）；单独跑必失败、整套跑时好时坏 |

**已复核**：这三条怀疑是"内联编辑器盖过整行"，但在**真实设置页**上量到的编辑器几何与
`spec_rect` 完全一致（`(288,44,560,32)` 两者相同）。所以问题出在演示视图
（`GridTable` + `DEFAULT_LAYOUTS`）在离屏环境里的尺寸上，不是产品缺陷；恢复这几条之前
先让演示视图的尺寸稳定。

---

## 未验证 / 待确认

* 空状态：0 个相册 / 0 个导入源 / 空的搜索命中，没实测过表现（设置页有
  `No settings to show` / `No match`，别的页没确认）。
* 高 DPI / 多显示器：所有几何都是手算 + 固定 px，`devicePixelRatio != 1` 时没验证。
* 窗口拉伸到极小 / 极大时的表格列宽（`(w-1)//columns` 的取整在当前 12 列栅格上是否
  仍然对齐到设备像素）。

---

## 离线源（拔盘）的呈现

服务层已经做完（**不要再改服务层来做界面效果**）：

* 源可用性有唯一产地：`SourceStateService` 判定 → `AvailabilityService` 查询；
* 资产可见性统一成一份定义（`HiddenReason`：软删 / 源删除 / 用户隐藏 / 源离线）
  与一个参数（`AssetVisibility`），默认过滤，CLI 用
  `--deleted` / `--hidden` / `--offline` 逐项放行；
* 拔盘 / 插回会广播 `AvailabilityService.availability_changed`，
  `MainPresenter._bind_backend` 已经把它接到"资产视图扇出"（网格会重拉）；
* 相册页底栏是**库视图**：回收站 / 未挂载 / 被隐藏，各自的切片口径由
  `ViewService.scope_visibility` 给出，界面不再自己判 scope。

界面待做（按用户约定推迟）：

| # | 待办 | 说明 |
| --- | --- | --- |
| 1 | 离线资产的**可见呈现** | 现在它们直接从网格里消失；需要一格"离线"占位（灰底 / 角标 + 源名），让用户知道"图还在，盘没插"，而不是怀疑照片丢了 |
| 2 | ~~离线源的状态入口~~ | **已做（相册页）**：底栏三个库视图「回收站 / 未挂载 / 被隐藏」，见 `LibraryViewsSection`；还剩"导入源页显示 N 个源离线、影响 M 张"（文案与 `source.availability` 的 `summary` 同源） |
| 3 | 打开离线资产时的解释 | 双击 / 空格应给"源已离线（UUID=… / 目录 …）"的提示，而不是静默无反应；文案可复用 `SourceAvailability` 的取值 |
| 4 | 缩略图角标 | 缓存里的旧 PNG 仍然存在（`get_thumbnail_path(..., visibility=AssetVisibility.ALLOW_ALL)` 能拿到），画角标就用它 —— 别为了"看起来正常"把它当在线图用 |
| 5 | 用户隐藏的入口 | 服务 / 命令 / 底栏视图都好了（`asset.hide`、`asset.unhide`、「被隐藏」视图），还缺**写入口**：网格右键菜单加"隐藏 / 取消隐藏"，以及详情页的同一动作 |

数据侧兜底：这些都只是呈现问题。库里一行没删、CLI 全都能查到
（`source.availability` / `asset.offline` / `asset.list --deleted --hidden --offline`）。
