/*
 * state.js —— 界面这一侧唯一的状态对象。
 *
 * 没有响应式框架：状态就是一份普通对象，改它的人（app.js 里的动作）负责调用对应
 * 视图的 render。这样「数据从哪来、改了什么、谁重画」在代码里是直线可读的。
 */

export const state = {
    /* ---- 进程 ---- */
    health: null,

    /* ---- 浮层（与 Qt Window 的 overlay 栈同一套几何）---- */
    page: 'blank',              // blank | album | tags | source | detail | settings

    /* ---- 相册 / 内容网格 ---- */
    albums: [],                 // /api/albums 的原样结果（含 virtual / scope）
    currentAlbum: null,         // 当前相册（album 对象）
    assets: [],                 // **定长**数组：下标 ↔ 资产（下标 = 集合顺序），没取回来的是 null
    total: null,                // 当前相册的资产总数（网格画布的高度按它算）
    cursor: 0,                  // 网格光标落点（0 基；最后一张 = 最新那张，在底部）
    gridDirty: false,           // 详情页里删过 / 恢复过：收起详情时要重读网格

    /* ---- 视图规则（搜索 = 集合定义的即时求值，见 docs/ALBUM_QUERY.md §7）----
     * 网格里的那一批资产由**一行查询表达式**决定，排序也是它的一部分
     * （不是用户偏好）。三种东西叠出这一行：
     *   - 相册口径     `in:<相册 uuid>`（没有当前相册就没有这一段）
     *   - 简单模式加的词 `searchExtra`（`tag:旅行` / 裸词）
     *   - 排序键       `viewOrder`
     *   - 分组开关     `viewGroups`（`groups:expand` / `groups:flat`；它不改方向，
     *                  只把"在组里的那部分资产"摊成连续块）
     * 命令模式直接改整行：那时 `viewExpr` 非 null，它说了算。 */
    viewOrder: 'taken_at_asc',  // 集合排序键（网格顺序就是它）
    viewGroups: null,           // 组展开开关：null = 用相册自己的口径，'expand' / 'flat' = 显式指定
    searchExtra: '',            // 简单模式的搜索词（接在相册口径后面）
    viewExpr: null,             // 命令模式：完整表达式；null = 用上面几个组合

    /* ---- 详情页 ---- */
    detail: null,               // {asset, tags, albums, navigation} | null
    detailAlbum: null,          // 详情页是从哪个相册点进来的（导航作用域）

    /* ---- 导入源 / 设置 ---- */
    sources: [],
    currentSourceId: null,
    sourceDraft: null,          // 新建草稿（还没有 id）
    settings: [],

    /* ---- 搜索栏 ---- */
    searchOpen: false,
};

/** 当前相册 uuid（没有当前相册时是 null）。 */
export function currentAlbumUuid() {
    return state.currentAlbum ? state.currentAlbum.uuid : null;
}
