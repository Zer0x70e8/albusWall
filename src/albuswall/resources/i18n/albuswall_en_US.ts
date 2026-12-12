<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<TS version="2.1" language="en_US">
<context>
    <name>Album</name>
    <message>
        <location filename="../../ui/window/album.py" line="150"/>
        <source>Edit</source>
        <extracomment>底部回收站列表的上下留白（像素）：与网格之间 / 列表底部各留一点。 外部注入了非 :class:`~albuswall.ui.delegate.TrashAlbumDelegate` 的委托时， 用它猜行高（这种情况下委托自己负责排版，视图只保证「一行放得下」）。 删除当前相册的意图（真正的确认 / 落库由 presenter 做）。 顶部：相册网格 底部：回收站（只放虚拟 Trash 相册，单行列表） 已连接的回收站模型（换模型时要断开它的行数信号）</extracomment>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>AlbumPickerPopup</name>
    <message>
        <location filename="../../ui/window/album_picker.py" line="246"/>
        <source>Albums this photo belongs to (Space toggles)</source>
        <extracomment>列表项承载「相册标识」的 role（与导航缩略图条同一个来源）。 ``CheckStateRole`` 的&quot;勾上&quot;数值（枚举成员本身不能 int()）。 确认了一组勾选（载荷：``list[str]``，按列表顺序给出全部勾中的标识）。</extracomment>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>AlbumPresenter</name>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="594"/>
        <source>The album service is unavailable</source>
        <extracomment>封面缩略图的解码边长（短边），paint 时不再放大。 库视图的行首图标：``scope → 主题图标逻辑名``（``[ui]`` / ``[files]`` 的键， 见 ``common/constants/ui.py`` 的 ``ICON_KEYS``）。逻辑名在这里只出现一次， 路径由 :meth:`AlbumPresenter.apply_theme` 从当前主题解析（用户主题覆盖 同名图时自动跟着换）。 兼容旧名（回收站图标）—— 外部若还引着它不会断。值现在是**图标逻辑名**。 当前相册发生变化（载荷是 ``Album | None``）。 相册列表本身发生变化（新增 / 删除 / 重排）。 面向用户的操作结果 / 错误（窗口 toast）。 成功类提示（窗口 toast）。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="596"/>
        <source>New album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="617"/>
        <source>Rename album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="643"/>
        <source>This album cannot be deleted</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="648"/>
        <source>Delete album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="650"/>
        <source>Delete the album “{album}”? Its members are kept and come back if the album is restored.</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="652"/>
        <source>Delete the current album?</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="672"/>
        <source>Album deleted</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="673"/>
        <source>Deleted “{album}”</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/album_presenter.py" line="679"/>
        <source>Album title:</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>AssetThumbDelegate</name>
    <message>
        <location filename="../../ui/delegate/asset_thumb_delegate.py" line="516"/>
        <source>Deleted today</source>
        <extracomment>收藏爱心的图标文件名（随包主题里 ``themes/default/icons/`` 下那一张）。 渐变占格子高度的比例：底部这一段从透明压到灰色，其余高度完全透明。 软删格子的压暗色（底部渐变的最大不透明度落在这一层灰上）。 够暗才看得清「这格被删了」；倒计时是压在这层灰上的白字。 倒计时字号占格子高度的比例（格子放大 / 缩小都跟着走）。 苹果相册的口径：格子里这类角标文案是很小的辅助信息（在照片网格上按 「格子高度 ≈ 8~9pt 字」的量级），不是标题。所以这里给到 7.5%：128px 的 格子约 10px 字，384px 的格子约 29px —— 跟着格子长，但始终是&quot;小字&quot;。 文案与格子左右 / 下边的留白占格子宽高的比例。 爱心边长占格子短边的比例（格子放大 / 缩小都跟着走）。 同样按苹果风格收敛：128px 的格子约 9px 爱心（图标自身还有留白， 实际画出来的心形约 8px），贴着左下角，不抢照片本身。 爱心与格子左 / 下边的间距占格子宽高的比例。 选中高亮蒙版的 alpha（白，几乎透明）：整格压一层薄白，不再描边。 只有键盘光标、没有选中时的蒙版 alpha（比选中的更淡）。 字号 / 图标 / 留白的下限（像素）：格子再小也还看得见，但别小到糊。 手绘心形的填充色（资源图标读不到时的兜底）。 显式装上的收藏图标（``None`` = 还没装过 / 回退到随包资源）。 随包资源的爱心（懒加载一次，之后一直复用）。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/delegate/asset_thumb_delegate.py" line="517"/>
        <source>%1 days left</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>ContentPresenter</name>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="726"/>
        <source>“Trash” is not an album, so assets cannot be moved or removed</source>
        <extracomment>网格用的缩略图规格（格子边长在 128~512 之间时最合适）。 解码边长（与 ``GRID_SPEC`` 的像素档位一致；``ImageLoader`` 的缩略图缓存键）。 回收站保留天数（与 ``service/asset/trash`` 的 ``TRASH_GRACE`` 同口径）。 加载 token 前缀：区分「网格缩略图」与其它 presenter 的加载请求。 收藏角标的图标逻辑名 —— ``[ui]`` / ``[files]`` 的同名键，文件名与目录都由 配置的 ``${...}`` 组合（见 :mod:`albuswall.ui.presenter.theme`）。 这张「心形」是**缩略图角标**，不是按钮图标 —— 详情页的收藏按钮和其它动作 按钮一样用文字（见 :mod:`albuswall.ui.presenter.window_presenter`）。 用户点击 / 回车激活了某一格（载荷 asset_uuid）。 用户按空格「快速预览」了某一格（载荷 asset_uuid）：与回车（详情）分开。 键盘 / 鼠标光标切换（载荷 asset_uuid；空串 = 没有选中项）。 数据面变化（刷新完成；主 presenter 据此联动其它 presenter）。 面向用户的成功提示（窗口 toast）。 面向用户的错误提示（窗口 toast）；主 presenter 会自动接线。 内容网格的绘制委托：软删 → 渐变压暗 + 居中倒计时；收藏 → 左下角爱心。 ``QListView`` 的默认委托只画图标和文字，角标必须由这里装。 内边距 / 圆角都交给样式表（``radius=0`` 保持格子铺满可见区域）。 主题信号（用于重新装收藏角标图标）；没有主 presenter 时为 ``None``。 本页的可见性口径：回收站页放行&quot;删除&quot;，其余走默认（什么都藏）。 与 ``ViewService`` / ``ThumbnailService`` 同一个对象，不另立布尔。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="731"/>
        <source>Move to album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="732"/>
        <source>Add to album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="742"/>
        <source>Also add to album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="746"/>
        <source>Remove from this album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="762"/>
        <source>(no other album yet)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="778"/>
        <source>New album and add into it…</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="783"/>
        <source>New album and move into it…</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="835"/>
        <location filename="../../ui/presenter/content_presenter.py" line="881"/>
        <location filename="../../ui/presenter/content_presenter.py" line="906"/>
        <source>The file service is unavailable</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="848"/>
        <source>Album actions are unavailable in the trash view</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="863"/>
        <source>The asset is not in the current album; nothing was moved</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="864"/>
        <location filename="../../ui/presenter/content_presenter.py" line="920"/>
        <source>Could not add to the album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="870"/>
        <source>Moved to “{album}”</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="871"/>
        <source>Moved</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="874"/>
        <location filename="../../ui/presenter/content_presenter.py" line="925"/>
        <source>Added to “{album}”</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="875"/>
        <location filename="../../ui/presenter/content_presenter.py" line="926"/>
        <source>Added</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="892"/>
        <source>The asset is not in the current album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="895"/>
        <source>Removed from this album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="928"/>
        <source>It is already in this album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="948"/>
        <source>The album service is unavailable</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="963"/>
        <source>New album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/content_presenter.py" line="964"/>
        <source>Album title:</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>Detail</name>
    <message>
        <location filename="../../ui/window/detail.py" line="1395"/>
        <source>Albums: {name} — press a to change</source>
        <extracomment>界面层的日志。默认**不出声**（``log_config.ini`` 里 ``albuswall.ui`` 跟着 root 的 WARNING 走）；排查「按键为什么没反应」时把 ``[log] level`` 设成 ``TRACE`` 就能看到这一页逐键的决策过程。 底部导航缩略图的边长（与网格间距一起决定导航条高度）。 导航条承载 chip 标识的 role。 单一来源在 ``albuswall.ui.model.roles.NavigationRole``，这里只是别名。 信息面板模型里「显示名 / 显示值」两个 role（整理态速览用）。 单一来源在 ``albuswall.ui.model.roles.MetadataRole``，这里只是别名。 整理态速览最多取几行（一行放不下更多，多了反而看不出重点）。 详情页键层的**默认**键位：动作标识 → 键位文本（PortableText，可多个）。 动作名就是配置项名（``[detail]`` 段，见 :data:`albuswall.configue.bootstrap.DETAIL_KEY_DEFAULTS`），外部可以用 :meth:`Detail.set_key_bindings` 整表替换 —— 视图只认「动作 → 一组键」， 具体键是什么由配置说了算。 三条约定： * 翻页键（``previous`` / ``next`` / ``first`` / ``last``）归控件层（见 :mod:`albuswall.ui.keymap.qt_binder` 第 4 条：方向键 / Home / End / PgUp / PgDn / Esc 永不进全局键位表）； * ``g`` 与 ``G`` 是同一颗键的两种按法（``G`` 键不带 Shift = 小写 g），所以 默认值里分别写成 ``G`` 与 ``Shift+G``； * 带 ``Ctrl`` / ``Alt`` / ``Meta`` 的键**不属于**这一层（它们归快捷键系统）， 配了也会被跳过并记一条 warning。 编辑态的字母键 → :data:`~albuswall.ui.window.detail_status_bar.EDIT_ACTIONS` 里的动作标识（``cancel`` 由 ``Esc`` 承担，这里不重复）。 翻页动作：这几个走「翻一张」而不是「发一个命令」。 内置键层认得的全部动作（``[detail]`` 段的合法键名）。 匹配时只看 Shift：Ctrl / Alt / Meta 的组合在 :meth:`Detail._handle_key` 开头就放行给快捷键系统了。 键位文本 → ``(键码, 是否带 Shift)``；解析不了 / 多步和弦 / 带 Ctrl 等 → ``None``。 导航键生效时忽略的修饰键：带了它们就是「别人的键」（快捷键 / 系统手势）。 注意 ``_key_code`` 里已经拒掉了这类绑定，这条是给**运行时按键**兜底的。 相册选择浮层要弹出了（外部在这时推进相册列表，见 set_album_choices）。 要把当前资产的相册归属改成这一组（载荷：``list[str]``，勾中的全部标识）。 空列表 = 从所有相册里移出；差量由 presenter 算，视图只报&quot;想要的结果&quot;。 状态变了（载荷：``&quot;browse&quot;`` / ``&quot;edit&quot;`` / ``&quot;organize&quot;``）。 编辑态占位按钮被点（载荷：动作标识，见 ``EDIT_ACTIONS``）。 导航位置变了（载荷：``(当前行, 总数)``，行号为 0 基、``-1`` = 未知）。 vim 键层：``(键码, 是否 Shift) → 动作``。先装内置默认，外部 （presenter 读 ``[detail]``）可以在 :meth:`set_key_bindings` 里整表替换。 原样的键位文本（``key_bindings()`` 读它，不做反推，保证写回一致）</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1446"/>
        <source>Album</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1460"/>
        <source>Restore</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1460"/>
        <source>Move to Trash</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1479"/>
        <source>Select</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1481"/>
        <source>Favorite</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1482"/>
        <source>Info</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1483"/>
        <source>Edit</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail.py" line="1592"/>
        <source>Space to exit · Enter for details</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>DetailStatusBar</name>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="469"/>
        <source>Click to switch (or use v / e / Esc): Browse → Edit → Organize</source>
        <extracomment>状态栏的固定高度（一条线的高度；比 HUD 的一排按钮矮得多）。 编辑态的占位按钮：``(动作标识, 源文标签)``。编辑功能还没实现，先占位。 浏览：尽可能少的遮挡，只留状态栏。 编辑：暂未实现，先摆占位按钮。 整理：快速看信息 + 标签 / 收藏等操作。 模式标签被点了：请求切到下一个状态（由 Detail 决定落到哪里）。 直接请求某个状态（载荷：状态值字符串；目前没用，留给快捷键接线）。 收藏按钮：载荷是**期望的新状态**。 信息按钮：载荷是期望的面板显隐。 编辑态占位按钮：载荷是动作标识（见 :data:`EDIT_ACTIONS`）。 浏览页的「‹」：请求上一张（真正翻页的是 ``Detail``）。 浏览页的「›」：请求下一张。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="470"/>
        <source>Previous (Left)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="471"/>
        <source>Next (Right)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="477"/>
        <source>Favorite</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="478"/>
        <source>Info</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="484"/>
        <source>BROWSE</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="485"/>
        <source>EDIT</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="486"/>
        <source>ORGANIZE</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="508"/>
        <source>hjkl move · v organize · i info · f fav · Ctrl+wheel zoom</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="510"/>
        <source>not implemented yet · c r a f s · Esc back</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/detail_status_bar.py" line="512"/>
        <source>f fav · x trash · t tag · a album · i info · click a chip to edit tags</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>FloatingSearchBar</name>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="255"/>
        <source>Command mode (not implemented)</source>
        <extracomment>模式用**稳定标识**，展示文本另取（语言切换不能改变标识）</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="256"/>
        <source>Type a tag name to filter the current album...</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="261"/>
        <source>Command mode</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="262"/>
        <source>Simple mode</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="279"/>
        <source>Search</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="280"/>
        <source>Close search bar</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>ImportRuleListModel</name>
    <message>
        <location filename="../../ui/model/import_rules.py" line="160"/>
        <source>invalid rule</source>
        <extracomment>这一行对应的**原始规则 dict**（可写回、可复制）。 从 ``UserRole + 20`` 起：``UserRole`` / ``+1`` 已被委托占用（见 spec.py）， 设置页另外用到 ``+10``～``+12`` —— 换一个区段避免&quot;两条 role 撞号&quot;这种 只在某一行才炸的事故。 左侧条件占几列（12 栅格的前半）。 规则名（``name``；没写时为空串）。 命中条件的一段话（``dirs: walls · suffix: .png``；不限制时 ``*``）。 命中后做什么的一段话（``set city=Shanghai · album W · tags a/b``）。 原始规则 dict（写回 / 复制用）。 导入链路能不能理解这条规则（``False`` 时那一行按&quot;读不懂&quot;显示）。 ``dict -&gt; 一行文字``；presenter 通过 :meth:`ImportRuleListModel.set_format_rule` 注入（默认见 :func:`plain_rule_row`）。 ``dict -&gt; ImportRuleRow``（默认 :func:`plain_rule_row`）。 与 ``_rules`` 一一对应的渲染快照；一次性算好，``paint`` 不再重复解析。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/model/import_rules.py" line="164"/>
        <source>no action</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>InformationPanel</name>
    <message>
        <location filename="../../ui/window/panel.py" line="135"/>
        <source>Close</source>
        <extracomment>面板日志：显隐迁移与 dump 都走这里。</extracomment>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>IngestSource</name>
    <message>
        <location filename="../../ui/window/source/core.py" line="210"/>
        <source>Apply</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/core.py" line="211"/>
        <source>Add</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>IngestSourceDetailWidget</name>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="887"/>
        <source>Meta info</source>
        <extracomment>后缀下拉的默认候选（常见图片 / 视频）；下拉可编辑，手写的后缀照样能用。 字段名 → 类型说明（presenter 给，用来做 tooltip / 空值提示）。 用户打开「设备接入」分组 → 请求设备候选列表（由 presenter 提供并回填）。 视图自己不探测系统：``lsblk`` / ``diskutil`` 是基础设施的事。 回填表单时抑制&quot;控件变了 → 写回规则&quot;（见 ``_load_rule_into_controls``）。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="888"/>
        <source>Title</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="889"/>
        <source>New ingest source</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="890"/>
        <source>Description</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="891"/>
        <source>Example</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="892"/>
        <source>Tags:</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="893"/>
        <source>Tag 1</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="894"/>
        <location filename="../../ui/window/source/detail_widget.py" line="901"/>
        <location filename="../../ui/window/source/detail_widget.py" line="921"/>
        <location filename="../../ui/window/source/detail_widget.py" line="948"/>
        <location filename="../../ui/window/source/detail_widget.py" line="950"/>
        <source>Add</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="897"/>
        <source>Ingest Source</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="898"/>
        <source>Browse</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="899"/>
        <source>Source path (library path)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="900"/>
        <source>File type(s)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="903"/>
        <source>File type verification method</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="904"/>
        <source>Suffix check</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="906"/>
        <source>Magic number check</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="908"/>
        <source>Subfolder recursion</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="910"/>
        <source>Subfolder recursion depth</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="911"/>
        <source>No limit</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="914"/>
        <source>Import rules</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="916"/>
        <source>Applied before an asset is written. Each row is one rule: the left half is when it matches (parent dirs relative to the source path / logical name without suffix / suffixes), the right half is what it does (rewrite fields, add to albums, attach tags). Edit the selected rule as JSON below.</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="922"/>
        <source>Remove</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="923"/>
        <source>Up</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="924"/>
        <source>Down</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="1078"/>
        <source>Invalid rule:</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="955"/>
        <source>Triggers</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="927"/>
        <source>optional label</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="929"/>
        <source>walls, hyprland/*</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="931"/>
        <source>catppuccin-*, screenshot.*</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="932"/>
        <source>Suffixes</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="933"/>
        <source>Add to albums</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="934"/>
        <source>Attach tags</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="935"/>
        <source>Rewrite fields</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="937"/>
        <source>Name</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="938"/>
        <source>Parent dirs</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="939"/>
        <source>Logical names</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="943"/>
        <source>any suffix</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="944"/>
        <source>album title</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="945"/>
        <source>tag path</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="949"/>
        <location filename="../../ui/window/source/detail_widget.py" line="951"/>
        <source>not set</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="956"/>
        <source>Scheduled update</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="957"/>
        <source>Mode</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="959"/>
        <location filename="../../ui/window/source/detail_widget.py" line="1248"/>
        <source>Scheduled time</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="961"/>
        <location filename="../../ui/window/source/detail_widget.py" line="1248"/>
        <source>Interval time</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="962"/>
        <source>e.g., 30m or 1h</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="965"/>
        <source>Device insertion trigger</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="966"/>
        <source>Device</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="968"/>
        <source>UUID=… or /dev/sda1</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="970"/>
        <source>Auto-mount when the device is attached (asks for permission)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="972"/>
        <source>Mount point</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="975"/>
        <source>File system</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="977"/>
        <source>auto</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="978"/>
        <source>Mount options</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="1090"/>
        <source>Rules: {count}</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/source/detail_widget.py" line="1376"/>
        <source>Select source directory</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>Menu</name>
    <message>
        <location filename="../../ui/window/menu.py" line="45"/>
        <source>Import Source</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/menu.py" line="46"/>
        <source>Settings</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/menu.py" line="47"/>
        <source>Quit</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>MetadataModel</name>
    <message>
        <location filename="../../ui/model/metadata_model.py" line="218"/>
        <source>Yes</source>
        <extracomment>默认字段规格：资产信息面板的常规字段，顺序即展示顺序。 最近一次的数据快照：语言切换时据此重建（标签需要重新翻译） ``(label, display_value, raw_value)`` 三元组</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/model/metadata_model.py" line="218"/>
        <source>No</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>OverlayPage</name>
    <message>
        <location filename="../../ui/window/overlay_page.py" line="87"/>
        <source>Close</source>
        <extracomment>关闭按钮的 ``objectName``（主题里 ``#AlbumCloseButton`` 这类选择器按名字 命中）。子类必须给值：``auto_set_object_names`` 的&quot;属性归属命名&quot;会把按钮 记在**定义它的类**名下，基类定义的话就成了 ``OverlayPageCloseButton``。 内容区外边距（px）。 内容区里各块之间的间距（px）。 用户点关闭条：窗口据此收起浮层。</extracomment>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>SearchPresenter</name>
    <message>
        <location filename="../../ui/presenter/search_presenter.py" line="164"/>
        <source>Command mode is not implemented yet</source>
        <extracomment>搜索建议的条数上限。 输入防抖（毫秒）：边打字边查库，但不要每个字符都查。 过滤意图：标签 uuid 字符串；``None`` 表示清除过滤。 面向用户的提示（例如「没有匹配的标签」）。 搜索作用域：由主 presenter 跟随当前相册更新。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/search_presenter.py" line="175"/>
        <source>No matching tags in the current album: {text}</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>SearchSuggestionPopup</name>
    <message>
        <location filename="../../ui/widgets/widget/floating_search_bar.py" line="76"/>
        <source>No matching tags</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>SettingView</name>
    <message>
        <location filename="../../ui/setting/view.py" line="584"/>
        <source>Search settings…</source>
        <extracomment>用户点页头的 ⟳：请求 presenter 重新读一遍配置。 某个设置项被改成了新值：``(点号名, 新值)``。 视图只发意图；写回（校验 → 落盘 → 运行期生效）在 :class:`~albuswall.ui.presenter.settings_presenter.SettingsPresenter`。 一行被右键：带上那一行的 :class:`~albuswall.ui.setting.entries.SettingEntry`。 点在空白处（没有行）时带 ``None`` —— 菜单由 presenter 决定要不要弹。 页头概览（``11 sections · 91 settings``）变了：标题栏拿它当副标题。 页名与计数**不画在页面里**：四个浮层页的&quot;页名&quot;都在标题栏（相册页由 ``AlbumPresenter._apply_chrome`` 写，详情页干脆没有页名）。设置页照同一条 约定走，视图只把算好的文字说出去，写标题栏是 presenter 的事。 请求撤销 / 重做上一次改动（页面层 ``settings.undo`` / ``settings.redo`` 两个动作转来这里，见 ``SettingsPage.request_undo``）。 视图**不认识历史**：这一步能不能撤、要重放什么，全在 presenter 手里的 ``SettingHistory``（视图只把&quot;用户按了 U&quot;说出去）。 单条设置的例外（默认空表 = 全部照类型判断；由 :meth:`set_row_overrides` 注入）。 例外行里那些**视图自己造的**真控件：``点号名 -&gt; 控件``。 按名字缓存，模型重建（行号全变）时只是换个位置，不重造。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="585"/>
        <source>Read the settings again</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="587"/>
        <source>Type to filter · Enter jumps to the first match</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="602"/>
        <source>{sections} sections · {settings} settings</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="609"/>
        <source>No settings to show</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="612"/>
        <source>{count} settings</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="614"/>
        <source>No match</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/setting/view.py" line="617"/>
        <source>{shown}/{total} matched</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>SettingsPresenter</name>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="320"/>
        <source>Settings</source>
        <extracomment>容器键：快捷键注册表（``registry_shortcut_registry`` 写入）。 ``[shortcuts]`` 在表单里的段名（与 ``entries.SECTION_TITLES`` 的那一条同名）。 全局命令行的点号名前缀：``shortcuts.app.quit``。 命令路径本身带点（``app.quit``），所以名字里只有一个&quot;段 + 命令&quot;的分界： 前缀之外的部分原样就是命令（反过来拆不开，命令里也可能有别的点）。 全局键位所属的文件名（表单右端那句注解读它）。 写完要**立刻重读键位**的段（详情页的两套 ``QShortcut`` / 页面键层）。 面向用户的错误（主 presenter 统一转成窗口 toast）。 撤销 / 重做栈（纯数据；怎么重放是本类的事，见模块文档）。 上一次读盘的行快照（``点号名 -&gt; SettingEntry``）：撤销要&quot;改之前是什么&quot;， 而那个值只在上一次读盘的结果里。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="371"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="692"/>
        <source>Cannot save %s: no main presenter</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="377"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="425"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="435"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="483"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="698"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="808"/>
        <source>Cannot save %s: %s</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="419"/>
        <location filename="../../ui/presenter/settings_presenter.py" line="470"/>
        <source>Cannot save %s: no shortcut registry</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="474"/>
        <source>Cannot save %s: no such shortcut</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="533"/>
        <source>Undo</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="536"/>
        <source>Step back one change</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="539"/>
        <source>Redo</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="542"/>
        <source>Step forward one change again</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="546"/>
        <source>Reload</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="548"/>
        <source>Read the settings again</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="573"/>
        <source>Undo this row</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="577"/>
        <source>Take back the most recent change to this setting</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="585"/>
        <source>This setting declares no default</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="591"/>
        <source>Restore the default keys</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="595"/>
        <source>Drop this command&apos;s user override: the default table or the slot&apos;s own keys take over again</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="603"/>
        <source>Set as default</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="607"/>
        <source>Remove the line from the file: no configuration means the declared default</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="612"/>
        <source>Reset to the default value</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="616"/>
        <source>Write the declared default as this row&apos;s value (the row stays an ordinary setting)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="638"/>
        <source>Clear all keys</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="641"/>
        <source>Unbind this row (write [] ): the key cells can only record a new key over an old one</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="809"/>
        <source>Cannot save %s</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/settings_presenter.py" line="834"/>
        <source>Cannot read the settings: %s</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>SourcePresenter</name>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="253"/>
        <source>Scan failed for “{source}”: {error}</source>
        <extracomment>新建草稿行的哨兵 id（不落库；提交后才变成真实 id）。 源列表发生变化（本地写成功 / 服务广播）。 面向用户的错误（窗口 toast）。 面向用户的提示（窗口 toast）：扫描结果这类&quot;发生了什么&quot;的事实。 当前选中项最后一次所在的**行号**。模型重建（``set_entries`` 会 reset）后 Qt 会丢掉光标，这个行号是&quot;相邻项补选&quot;的唯一依据。 用户刚写过的那条源：只把**它的**扫描结果说给用户听。 定时源的周期扫描、开机对账的首轮扫描都不打扰（见 :meth:`_on_scan_finished`）。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="258"/>
        <source>“{source}” was removed or disabled; scan skipped</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="264"/>
        <source>Scanning “{source}”: {count} new file(s)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="268"/>
        <source>Scan finished: no new files in “{source}” ({count} scanned; check the path and file types)</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="292"/>
        <source>Untitled ingest source</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="427"/>
        <source>The ingest source service is unavailable</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="524"/>
        <source>Enable</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="524"/>
        <source>Disable</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="530"/>
        <source>Restore</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="531"/>
        <source>Confirm delete</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="543"/>
        <source>Delete</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/source_presenter.py" line="562"/>
        <source>A virtual root ingest source cannot be deleted</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>TagBar</name>
    <message>
        <location filename="../../ui/window/tagbar.py" line="209"/>
        <source>Tag name; use / for hierarchy</source>
        <extracomment>标签树模型里承载「标签标识」的 role（与 chip 列表保持一致）。 单一来源在 ``albuswall.ui.model.roles.TagRole``，这里只是别名。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="210"/>
        <source>Apply</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="211"/>
        <source>Add to the current image</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="212"/>
        <source>Tag tree</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="213"/>
        <source>New</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="214"/>
        <source>New tag</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="417"/>
        <source>New child tag</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="417"/>
        <source>New root tag</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="423"/>
        <source>Rename tag</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/tagbar.py" line="426"/>
        <source>Delete tag</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>TagEditDialog</name>
    <message>
        <location filename="../../ui/dialog/tag_edit_dialog.py" line="86"/>
        <source>New tag</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/dialog/tag_edit_dialog.py" line="88"/>
        <source>Rename tag</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/dialog/tag_edit_dialog.py" line="89"/>
        <source>Name</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>TagEditorPresenter</name>
    <message>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="81"/>
        <source>The parent tag does not exist</source>
        <extracomment>任一写操作完成（标签树需要重建）。 面向用户的错误（窗口 toast）。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="95"/>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="136"/>
        <source>The tag does not exist</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="122"/>
        <source>The tag has child tags</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="123"/>
        <source>This tag has {count} child tags. Delete them as well?</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="155"/>
        <source>Parent tag is still in the trash</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/tag_editor_presenter.py" line="156"/>
        <source>The tag was restored, but its parent is still in the trash; it is currently orphaned.</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>TitleBar</name>
    <message>
        <location filename="../../ui/window/titlebar.py" line="318"/>
        <source>Album</source>
        <extracomment>工具栏三个按钮的名字（与 ``set_button`` 的 ``name`` 参数一致）。 操作栏高度变化（内容层据此让出顶部空间）</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/titlebar.py" line="320"/>
        <source>Search</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/window/titlebar.py" line="322"/>
        <source>More</source>
        <translation type="unfinished"></translation>
    </message>
</context>
<context>
    <name>ViewerPresenter</name>
    <message>
        <location filename="../../ui/presenter/viewer_presenter.py" line="815"/>
        <source>The album service is unavailable</source>
        <extracomment>presenter 日志：``albuswall.ui.presenter``（跟着 ``albuswall.ui`` 一起 静音 / 打开）。``getLogger`` 给同一个实例挂上 ``trace()``。 导航条缩略图的解码边长（与 ``Detail`` 的 THUMB_SIZE 一致）。 导航条缩略图规格。 ``[viewer]`` 段的默认值，按 ``{字段: 键位文本}`` 取。 与 :data:`albuswall.configue.bootstrap.VIEWER_KEY_DEFAULTS` 是**同一份**： 那边要在 ``load()`` 之前先把这些行声明出来（否则用户写进文件里的 ``[viewer]`` 行会被当成「未声明」跳过），这边是 owner 的再次声明。 字段名 → presenter 方法名：一份声明驱动一个动作。 键位是**配置值**（:data:`~albuswall.ui.keymap.KeyBinding`），不是 ``shortcuts.ini`` 里的槽：详情页的动作由这个 presenter 自己认领，读出来就是 ``SingleKey`` / ``Shortcut`` / ``KeyChord`` 之一，不用再解析一遍文本。 ``[detail]`` 段的默认值（与 :data:`DEFAULT_KEY_BINDINGS` 同一份内容）。 ``[detail]`` 的动作名（= 视图层认得的那一组）。 资产被写操作改过（载荷：uuid 字符串序列），内容网格据此刷新。 详情页当前展示的资产变了（载荷：asset_uuid）。打开 / 翻页都会发， 「跟随当前资产」的消费者（标签栏）据此刷新。 面向用户的错误 / 提示（窗口 toast）。 成功类提示（窗口 toast；主 presenter 统一把 ``error`` / ``notice`` 两类信号接到同一个吐司上）。 详情页被关闭。 详情页自己的键位（``[viewer]`` → ``QShortcut``），见 :meth:`reload_shortcuts`。</extracomment>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/viewer_presenter.py" line="846"/>
        <source>Nothing was changed</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/viewer_presenter.py" line="858"/>
        <source>Albums updated</source>
        <translation type="unfinished"></translation>
    </message>
    <message>
        <location filename="../../ui/presenter/viewer_presenter.py" line="1182"/>
        <source>This feature is not implemented yet</source>
        <translation type="unfinished"></translation>
    </message>
</context>
</TS>
