/*
 * views/detail.js —— 详情页：铺满的媒体 + **浮动**顶栏（返回 + 状态行）+
 * **浮动**底栏（标签栏 / 相邻资产导航栏 / 操作栏）+ 信息面板 + 相册选择浮层。
 *
 * 对应 Qt 的 albuswall/ui/window/detail.py（那个 1800 行的家伙）与
 * presenter/viewer_presenter.py。Web 这一版按同样的分层重写，但只保留一条主线：
 *
 *   打开一张 → 读 /api/assets/{uuid} → 画媒体 / 标签 / 归属 / 导航 →
 *   动作（收藏 / 打标签 / 改相册 / 删除恢复）各走一个写端点 → 回来后局部重画
 *
 * 所有写动作都通过 handler 通知 app（同步内容网格），页面自己不改别处的状态。
 */

import {el, clear, img, fmtPx, fmtSize, fmtTime, fmtBool, mediaUrl, previewUrl, thumbImg, iconUrl, storageGet, storageSet} from '../dom.js';
import * as api from '../api.js';
import {toast, askText, confirm} from '../ui.js';

/** 信息面板的字段规格（顺序 / 标签 / 格式化都照 Qt 的 DEFAULT_FIELD_SPECS）。 */
const INFO_FIELDS = [
    ['original_name', 'Title'],
    ['width', 'Width', fmtPx],
    ['height', 'Height', fmtPx],
    ['file_size', 'File size', fmtSize],
    ['mime_type', 'MIME type'],
    ['taken_at', 'Taken at', fmtTime],
    ['created_at', 'Added at', fmtTime],
    ['modified_at', 'Modified at', fmtTime],
    ['deleted_at', 'Deleted at', fmtTime],
    ['is_favorite', 'Favourite', fmtBool],
    ['is_deleted', 'Deleted', fmtBool],
    ['city', 'City'],
    ['uuid', 'UUID'],
    ['file_path', 'File path'],
];

/**
 * @param {object} handlers
 * @param {() => void} handlers.onClose                 收起详情页
 * @param {(uuid: string) => void} handlers.onNavigate  翻到另一张
 * @param {(uuid: string, favorite: boolean) => void} handlers.onFavoriteChanged
 * @param {(uuid: string) => void} handlers.onTrashed   已软删（网格里要去掉）
 * @param {(uuid: string) => void} handlers.onRestored  已恢复
 * @param {() => {albumUuid: string|null, assets: object[]}} handlers.getAlbumContext
 */
export function initDetail({
    onClose, onNavigate, onFavoriteChanged, onTrashed, onRestored, getAlbumContext,
}) {
    const pageEl = document.getElementById('page-detail');
    const topEl = document.getElementById('detail-top');
    const stageEl = document.getElementById('media-stage');
    const hudEl = document.getElementById('detail-hud');
    const tagBarEl = document.getElementById('tag-bar');
    const navEl = document.getElementById('detail-nav');
    const favoriteButton = document.getElementById('detail-favorite');
    const trashButton = document.getElementById('detail-trash');
    const infoButton = document.getElementById('detail-info');
    const albumButton = document.getElementById('detail-album');
    const indexEl = document.getElementById('detail-index');
    const fileEl = document.getElementById('detail-file');
    const zoomEl = document.getElementById('detail-zoom');
    const infoPanel = document.getElementById('info-panel');
    const infoRows = document.getElementById('info-rows');
    const albumPicker = document.getElementById('detail-album-picker');

    /** 当前详情（与 /api/assets/{uuid} 的返回同形）。 */
    let detail = null;
    /* 切换代次 + 目标 uuid：**防回弹**的唯一依据（见 open） */
    let openToken = 0;
    let openUuid = null;
    /* 画面区里那个媒体元素属于哪张资产 —— 数据面回来时别再重建它 */
    let mediaAssetUuid = null;
    let tagInput = null;

    /**
     * 画面区（「适应窗口」那个盒子）。
     *
     * 媒体节点挂在这里而不是直接挂在 ``.media-stage`` 上：舞台带内边距（上下左右
     * 要让开标题栏与 HUD），而缩放要的视口就是**内边距里面**那块 —— CSS 用
     * ``inset`` 声明它，JS 只量它（与 Qt 拿 ``MediaViewer`` 自己的 width()/height()
     * 当视口同一条思路：视口是多少由布局说，代码里不写数字）。
     */
    const mediaFit = el('div', {class: 'media-fit'});
    stageEl.append(mediaFit);

    /* ======================================================================
     *  浮动顶栏 / 底栏的高度 → CSS 变量
     * ======================================================================
     *  两条栏都是**浮动**的（绝对定位压在画面上），画面区 `.media-fit` 的上下
     *  inset 要用它们的高度才让得开：标签一折行、底栏就变高，画面自己跟着缩。
     *  与主页顶栏（views/titlebar.js 的 `--home-bar-h`）同一个做法 —— 尺寸由布局
     *  说，代码里不写数字。
     * ====================================================================== */
    const syncBarHeights = () => {
        if (!pageEl) return;
        pageEl.style.setProperty('--detail-top-h', `${topEl?.offsetHeight || 0}px`);
        pageEl.style.setProperty('--detail-hud-h', `${hudEl?.offsetHeight || 0}px`);
    };
    if (typeof ResizeObserver !== 'undefined') {
        const observer = new ResizeObserver(syncBarHeights);
        if (topEl) observer.observe(topEl);
        observer.observe(hudEl);
        observer.observe(tagBarEl);
    }
    window.addEventListener('resize', syncBarHeights);
    syncBarHeights();

    /* ======================================================================
     *  缩放 / 平移 —— 照搬 Qt 的 MediaViewer（ui/widgets/view/media_viewer.py）
     * ======================================================================
     * 那边的规则有四条，这里逐条搬过来（常量名也对着）：
     *
     *   1. `scale` 是**相对「适应窗口」**的倍率：1.0 = 适应窗口。范围
     *      MIN_SCALE 0.05 – MAX_SCALE 64。适应窗口的尺寸不是 CSS 定的，是
     *      `layoutFit()` 按 `min(vw/iw, vh/ih)` 摆出来的 —— **小图也要放大到
     *      铺满**（Qt 的 `_fit_scale` 就是这么算的；``max-width`` 那种只会缩不会
     *      放的写法会把小图留在原尺寸，比例读数还会骗人）。
     *   2. `offset` 是相对视口中心的平移（屏幕像素）。**可以随便拖出画面，但视口
     *      里至少要留下 MIN_VISIBLE_RATIO（25%）的内容**；内容比 25% 还小的整块
     *      必须留在视口里。理由写在 Qt 那边的模块文档里：一旦整块滑出画面，屏幕
     *      上什么都没有，用户没有任何手段把它拖回来。所以拖动 / 滚轮平移在**任何
     *      缩放比例下都可用**，不是只在放大后可用。
     *   3. 缩放以指针位置为锚点（键盘 / 双击走视口中心，与 `zoom_step` 一致）：
     *      锚点下面那个像素缩放前后不动。
     *   4. 换资产 = 复位（缩放与平移都不跨资产存活，对应 `set_pixmap` → `reset_view`）。
     *
     * 鼠标键位也照搬：Ctrl+滚轮缩放（触控板捏合同一条路）、滚轮平移、按住拖动
     * 平移（左键 / 中键，光标 open-hand → closed-hand）、双击在「适应窗口」与
     * 「1:1」之间来回。键盘是 `+` / `=` / `-` / `0`（detail.zoom_in / zoom_out /
     * zoom_fit），状态行右侧显示有效比例（与 Qt 的 `set_zoom` 同一条口径）。
     * ====================================================================== */
    const ZOOM = {
        MIN: 0.05,              // MediaViewer.MIN_SCALE
        MAX: 64.0,              // MediaViewer.MAX_SCALE
        STEP: 1.2,              // MediaViewer.WHEEL_ZOOM_STEP
        SCROLL: 60.0,           // MediaViewer.SCROLL_STEP
        VISIBLE_RATIO: 0.25,    // MediaViewer.MIN_VISIBLE_RATIO
        TRACKPAD: 0.005,        // MediaViewer.TRACKPAD_ZOOM_SENSITIVITY
        SLOP: 4,                // 与 Qt 的 CLICK_SLOP 同一个意思：区分点击与拖动
    };

    /** 当前能缩放的东西（图片 / 视频）；音频与占位图没有可缩放的画面。 */
    let mediaEl = null;
    /** 视图状态：`scale`（相对适应窗口的倍率）+ 相对视口中心的平移。 */
    const view = {scale: 1, x: 0, y: 0};
    /** 按住拖动时的记账（`null` = 没在拖）。 */
    let drag = null;

    function zoomable() {
        return mediaEl !== null;
    }

    /** 「适应窗口」的倍率（显示像素 / 图片像素）：QT 的 `_fit_scale`。 */
    function fitScale() {
        if (!mediaEl) return 1;
        const iw = mediaEl.naturalWidth || mediaEl.videoWidth || 0;
        const ih = mediaEl.naturalHeight || mediaEl.videoHeight || 0;
        if (!iw || !ih) return 1;
        const vw = mediaFit.clientWidth || 1;
        const vh = mediaFit.clientHeight || 1;
        return Math.min(vw / iw, vh / ih) || 1;
    }

    /**
     * 按「适应窗口」把画面摆成它该有的大小（小图放大、大图缩小）。
     *
     * Qt 在 ``paintEvent`` 里每帧现算这个尺寸；浏览器里我们写死宽高 —— 因为
     * 后面那层 ``transform: scale()`` 是**相对它**的（scale 1 = 适应窗口）。
     * 图还没解码出来（尺寸未知）就什么都不做，CSS 里的 ``max-width/height`` 兜底。
     */
    function layoutFit() {
        if (!mediaEl) return;
        const iw = mediaEl.naturalWidth || mediaEl.videoWidth || 0;
        const ih = mediaEl.naturalHeight || mediaEl.videoHeight || 0;
        if (!iw || !ih) return;
        const fit = fitScale();
        // floor：向下取整保证不越过视口（否则 CSS 的 max-width 会再夹一次、
        // 把宽高比掰歪）
        mediaEl.style.width = `${Math.floor(iw * fit)}px`;
        mediaEl.style.height = `${Math.floor(ih * fit)}px`;
    }

    /** 有效比例（显示像素 / 图片像素）= fit × scale；状态行显示的就是它。 */
    function effectiveScale() {
        return fitScale() * view.scale;
    }

    /**
     * 平移的两条底线：内容可以出画面，但视口里得留下 `VISIBLE_RATIO` 那么多。
     *
     * 推导同 Qt 的 `_max_offset`：可视宽度是内容与视口的交集，要求它 ≥
     * `min(vw·ratio, iw)`，解得 `|offset| ≤ vw/2 + iw/2 − need`。
     */
    function maxOffset() {
        const vw = mediaFit.clientWidth || 1;
        const vh = mediaFit.clientHeight || 1;
        const iw = (mediaEl.offsetWidth || 0) * view.scale;
        const ih = (mediaEl.offsetHeight || 0) * view.scale;
        const needX = Math.min(vw * ZOOM.VISIBLE_RATIO, iw);
        const needY = Math.min(vh * ZOOM.VISIBLE_RATIO, ih);
        return {
            x: Math.max(0, vw / 2 + iw / 2 - needX),
            y: Math.max(0, vh / 2 + ih / 2 - needY),
        };
    }

    function clampOffset() {
        if (!mediaEl) {
            view.x = 0;
            view.y = 0;
            return;
        }
        const limit = maxOffset();
        view.x = Math.max(-limit.x, Math.min(limit.x, view.x));
        view.y = Math.max(-limit.y, Math.min(limit.y, view.y));
    }

    /** 把视图状态写进 DOM（一次只动这一个元素的 transform）。 */
    function applyZoom() {
        if (!mediaEl) {
            if (zoomEl) zoomEl.textContent = '';
            return;
        }
        mediaEl.style.transform = `translate(${view.x}px, ${view.y}px) scale(${view.scale})`;
        if (zoomEl) zoomEl.textContent = `${Math.round(effectiveScale() * 100)}%`;
    }

    /** 复位：适应窗口 + 居中（Qt 的 `reset_view` / `zoom_fit`，`0` 键）。 */
    function resetView() {
        view.scale = 1;
        view.x = 0;
        view.y = 0;
        applyZoom();
    }

    /**
     * 以某个屏幕坐标为锚点缩放（Qt 的 `_zoom_to`）。
     *
     * 锚点不传 = 视口中心（键盘 / 双击用）；传指针坐标（滚轮用）时，指针下面
     * 那个像素缩放前后不动：`offset += (anchor − center − offset) · (1 − ratio)`。
     */
    function zoomTo(next, anchorX, anchorY) {
        if (!zoomable()) return false;
        const scale = Math.max(ZOOM.MIN, Math.min(ZOOM.MAX, Number(next) || 1));
        if (Math.abs(scale - view.scale) < 1e-9) return false;
        const ratio = scale / view.scale;
        const rect = mediaFit.getBoundingClientRect();
        const ax = anchorX === undefined ? rect.left + rect.width / 2 : anchorX;
        const ay = anchorY === undefined ? rect.top + rect.height / 2 : anchorY;
        const cx = rect.left + rect.width / 2;
        const cy = rect.top + rect.height / 2;
        view.scale = scale;
        view.x += (ax - cx - view.x) * (1 - ratio);
        view.y += (ay - cy - view.y) * (1 - ratio);
        clampOffset();
        applyZoom();
        return true;
    }

    /** 放大一档（`+` / `=`，滚轮步长；Qt 的 `zoom_step(WHEEL_ZOOM_STEP)`）。 */
    function zoomIn() {
        return zoomTo(view.scale * ZOOM.STEP);
    }

    /** 缩小一档（`-`）。 */
    function zoomOut() {
        return zoomTo(view.scale / ZOOM.STEP);
    }

    /** 1:1（双击，Qt 的 `zoom_actual`）：显示像素 = 图片像素，锚点是视口中心。 */
    function zoomActual() {
        if (!zoomable()) return false;
        return zoomTo(1 / Math.max(fitScale(), 1e-6));
    }

    /* ---------------------------------------------------------------- 打开 */

    /**
     * 切到某张资产。
     *
     * **画面先切、网络后补**：`seed` 是网格里已经有的那份资产数据（同一个
     * DTO），拿它立刻把图 / 标题 / 信息 / 操作栏画出来 —— 于是"点一下"的
     * 反馈是即时的，图在后台加载，标签 / 相册 / 位置这三点等网络回来再补。
     *
     * 之前是 `await` 完 JSON 才 `render()`：网络慢的时候点下去什么都不动，
     * 那段时间标签、收藏全按在**上一张**身上（或者干脆没反应）。
     *
     * 迟到的响应**必须丢弃**：连点两张时，先发出的那次可能后回来，落地就会
     * 把画面拽回上一张（"回弹"）。`openToken` 是唯一的判据。
     *
     * @returns {Promise<object|null>} 这次切换的数据面；被后来的切换顶掉时 `null`
     */
    async function open(assetUuid, albumUuid, {seed = null} = {}) {
        const token = ++openToken;
        openUuid = assetUuid;

        // ① 立刻切画面（有 seed 才画得出来）：图与资产数据都不必等网络
        if (seed) {
            // tags / albums / navigation 留空 —— 绝不能把上一张的标签显示成这张的
            detail = {asset: seed, tags: [], albums: [], navigation: null};
            navWindow = null;
            allTagsAt = 0;
            infoPanel.hidden = true;
            albumPicker.hidden = true;
            render();
        }

        // ② 网络只负责补数据面
        try {
            const payload = await api.getAsset(assetUuid, {
                album: albumUuid,
                expr: getAlbumContext().expr || null,
            });
            if (token !== openToken) return null;   // 已经切走了：丢掉这次的结果
            detail = payload;
            navWindow = null;
            allTagsAt = 0;            // 换了图就重读一次标签树（别处可能改过）
            infoPanel.hidden = true;
            albumPicker.hidden = true;
            render();
            return payload;
        } catch (error) {
            if (token !== openToken) return null;
            toast(`cannot open this asset: ${error}`, {bad: true});
            onClose();
            return null;
        }
    }

    /* ---------------------------------------------------------------- 重画 */
    function render() {
        if (!detail) return;
        const {asset} = detail;
        renderMedia(asset);
        renderTags();
        renderNavigation();
        renderActions();
        renderStatus();
        renderInfo(asset);
    }

    /* ---- 媒体元素「停手」：切走 / 关页面时当场掐断下载 ------------------- */

    /**
     * 让画面区里还挂着的 ``<video>`` / ``<audio>`` **立刻停止下载**。
     *
     * 为什么不能只 ``clear(mediaFit)``（``replaceChildren()``）：从 DOM 上摘下来的
     * ``<video>`` 在浏览器里并没有死 —— 要等 GC 才拆掉那条 media pipeline，在那
     * 之前它照样按 Range 把**原文件**往本地拉。实测（2026-12-25 20:22–20:26 的
     * access log）用户切走之后还有 5 条 ``/media`` 流在跑，最长一条 **181 s**
     * （140 MB 的 .MOV），把唯一的 tunnel 占满，于是「翻到下一张也卡」。
     *
     * ``pause()`` → ``removeAttribute('src')`` → ``load()`` 才是当场掐断：浏览器
     * 丢掉已缓冲的数据、关掉底层连接；服务端那侧 starlette 的 FileResponse 会收到
     * ``http.disconnect`` 停止读文件（uvicorn 报的 HTTP ``spec_version`` 是 2.3，
     * 走的就是那条能感知断开的流式分支）。
     *
     * 注意**别**写 ``src = ''``：空串会被解析成一个相对 URL，浏览器当成「加载失败」
     * 抛 error，详情页那条 error 监听就把画面画成占位图了。
     */
    function stopMedia(root) {
        if (!root || typeof root.querySelectorAll !== 'function') return;
        for (const node of root.querySelectorAll('video,audio')) {
            if (typeof node.pause === 'function') node.pause();
            if (typeof node.removeAttribute === 'function') node.removeAttribute('src');
            // `load()` 在假 DOM 里可能没有；真浏览器里它才是让「停止」立刻生效的那一步
            if (typeof node.load === 'function') node.load();
        }
    }

    /* ---- 媒体：图 / 视频 / 音频 / 占位 ---------------------------------- */
    function renderMedia(asset) {
        // 数据面回来时（seed 之后再一次 render）媒体元素已经是对的 —— 重建会把
        // 正在下的那张图丢掉，变成下两遍。
        if (mediaEl && mediaAssetUuid === asset.uuid) return;
        stopMedia(mediaFit);      // 切走之前先把上一张的下载掐断（见 stopMedia）
        clear(mediaFit);
        mediaEl = null;
        mediaAssetUuid = asset.uuid;
        stageEl.classList.remove('zooming');
        const mime = String(asset.mime_type || '');
        if (mime.startsWith('image/')) {
            // 详情页看的是**预览图**（服务端按显示尺寸缩过，几百 KB）；原图只在
            // 「下载 / 100% 查看」时才取 —— 原图最大 19.6 MB / 28.7MP。
            const picture = img(previewUrl(asset.uuid), {loading: 'eager'});
            picture.addEventListener('error', () => renderPlaceholder(asset));
            // 图到了才知道 naturalWidth/naturalHeight：摆尺寸 + 比例读数
            picture.addEventListener('load', () => { layoutFit(); applyZoom(); });
            mediaFit.append(picture);
            mediaEl = picture;
            resetView();
            return;
        }
        if (mime.startsWith('video/')) {
            const video = el('video', {
                src: mediaUrl(asset.uuid), controls: true, autoplay: true, preload: 'metadata',
            });
            video.addEventListener('error', () => renderPlaceholder(asset));
            video.addEventListener('loadedmetadata', () => { layoutFit(); applyZoom(); });
            mediaFit.append(video);
            mediaEl = video;
            resetView();
            return;
        }
        if (mime.startsWith('audio/')) {
            mediaFit.append(el('audio', {src: mediaUrl(asset.uuid), controls: true, autoplay: true}));
            applyZoom();          // 音频没有可缩放的画面：清掉比例读数
            return;
        }
        renderPlaceholder(asset);
    }

    function renderPlaceholder(asset) {
        // 已经翻到别的资产了：上一张那张被摘掉 src 的元素迟到的 error 不能把现在
        // 这张的画面区铲掉（切走时 stopMedia 会 load()，事件是下一拍才来的）。
        if (mediaAssetUuid !== asset.uuid) return;
        stopMedia(mediaFit);
        clear(mediaFit);
        mediaEl = null;
        stageEl.classList.remove('zooming');
        mediaFit.append(el('div', {class: 'placeholder'},
            el('img', {src: iconUrl('unsupported_media_icon'), alt: ''}),
            el('span', {text: `${asset.mime_type || 'unknown type'} — no preview`}),
        ));
        applyZoom();
    }
    /* ======================================================================
     *  标签栏：已添加的标签 + 输入框 + 树（选择 / 编辑）+ 撤销
     * ======================================================================
     *  手机上没有键盘，也没有 hover，所以这一栏**摆成常驻的两层**，不再是「藏在
     *  输入框后面、聚焦才冒出来的浮层」：
     *
     *     .tag-chips      已经挂在这张上的标签（每颗带 ✕ = 唯一的取消入口）
     *     .tag-bar-edit   [搜索框] [↶ Undo]
     *     .tag-panel      常驻的标签树（可收起）：
     *        head           [选择] [编辑] 两个模式 + 计数 + 收起
     *        select 模式    每行是一颗**添加**按钮（不是勾选框；已经在这张上的打勾
     *                       并置灰）
     *        edit 模式      每行给 ＋（新建子标签）/ ✎（改名）/ ✕（删除），头上一颗
     *                       「+ 新建根标签」—— 树结构就在这里编辑，不用跳去标签页
     *
     *  搜索框是**本地过滤**（几百个标签时比翻树快）：整名 > 前缀 > 子串，`父/子`
     *  路径也认，命中高亮；库里没有的名字给一行「新建并添加」。
     *  每次添加 / 删除都进撤销栈（按资产分，最近 20 步），`↶ Undo` 一键回退。
     *  写入乐观 + 串行（点一下就变，连点不会让旧回执把新集合刷回去）。
     * ====================================================================== */

    /** 候选面板一次最多画多少行（几百上千个标签时别一口气塞进 DOM；打字筛）。 */
    const PICKER_ROWS = 200;
    /** 标签树的缓存寿命（毫秒）：换了图才重读一次。 */
    const TAG_TREE_TTL = 20000;
    /** 撤销栈深度。 */
    const UNDO_LIMIT = 20;
    /** 面板展开状态记在浏览器里（下次打开详情还是这个样子）。 */
    const PANEL_KEY = 'albuswall.detail.tagPanel';

    let tagRoots = [];          // 服务给的原始树（画树用）
    let allTags = [];           // 摊平后的表（搜索 / 排序用）
    let tagByUuid = new Map();  // uuid → 摊平后的行（含祖先链）
    let knownTags = new Map();  // uuid → {uuid, name, display_name}（造 chip 用）
    let allTagsAt = 0;          // 上次读到树的时间（0 = 没读过）
    let tagsLoading = null;     // 正在飞的那一次（连点别发两遍）
    let expanded = new Set();   // 树里展开着的那些 uuid
    let undoStack = [];         // 每一步之前的 uuid 数组（带资产 uuid）
    let panelMode = 'select';   // select（选择）/ edit（编辑树）
    let panelOpen = false;      // 标签树是浮层：默认收起，点标签栏的按钮才弹出

    let chipsEl = null;         // 已添加的标签那一排
    let panelEl = null;         // 常驻的树面板
    let panelBodyEl = null;     // 面板的滚动体（行画在这里）
    let panelCountEl = null;    // 面板头上的计数
    let panelCloseEl = null;    // 面板头上的 ✕
    let treeButton = null;      // 标签栏上的「Tags」按钮（点它弹出 / 收起）
    let tabButtons = {};        // 模式页签
    let undoButton = null;      // ↶ 撤销
    let tagBarBuilt = false;    // 标签栏（含面板）只造一次：切资产不重建
    let pickerRows = [];        // 当前画出来的行（与 DOM 一一对应）
    let pickerCursor = 0;
    let pickerMoved = false;    // 用户按过 ↑/↓（＝明确选了一行，回车就认它）
    let tagWriteSeq = 0;        // 写标签的序号：连点时只认最后一次的回执

    /** 把服务回来的标签记进已知表（造 chip 要有名字）。 */
    function rememberTags(tags) {
        for (const tag of tags || []) {
            if (!tag || !tag.uuid) continue;
            const label = tag.display_name || tag.name || '';
            knownTags.set(tag.uuid, {
                uuid: tag.uuid,
                name: tag.name || label,
                display_name: label || tag.name || '',
            });
        }
    }

    /** uuid → 能上屏的标签对象（名字优先用已知表，兜底是 uuid 本身）。 */
    function uuidToTag(uuid) {
        return knownTags.get(uuid) || {uuid, name: uuid, display_name: uuid};
    }

    /** 树的节点 → 平表（父在前、子在后的深度序，顺手记下祖先链）。 */
    function flattenTree(nodes, depth = 0, chain = [], out = []) {
        for (const node of nodes || []) {
            const label = node.label || node.display_name || node.name || '';
            out.push({
                uuid: node.uuid,
                label,
                path: node.path || label,
                count: Number(node.asset_count || 0),
                depth,
                chain,
                hasChildren: (node.children || []).length > 0,
            });
            knownTags.set(node.uuid, {
                uuid: node.uuid,
                name: node.name || label,
                display_name: label,
            });
            flattenTree(node.children || [], depth + 1, chain.concat([node.uuid]), out);
        }
        return out;
    }

    /** 读整棵树（带缓存；`force` 用于刚改过树之后）。 */
    async function loadAllTags({force = false} = {}) {
        if (!force && allTags.length && Date.now() - allTagsAt < TAG_TREE_TTL) return allTags;
        if (tagsLoading) return tagsLoading;
        tagsLoading = (async () => {
            try {
                const tree = await api.tagTree();
                tagRoots = (tree && tree.roots) || [];
                allTags = flattenTree(tagRoots);
                tagByUuid = new Map(allTags.map((row) => [row.uuid, row]));
            } catch {
                // 读不到树 → 面板空着，但「输入名字回车新建」那条路照旧能走
                tagRoots = tagRoots || [];
            } finally {
                allTagsAt = Date.now();
                tagsLoading = null;
            }
            return allTags;
        })();
        return tagsLoading;
    }

    /** 展开当前这张挂着的那些标签 —— 连同它们的祖先与子层（打开就看得见周围那一支）。 */
    function expandAncestors() {
        for (const tag of (detail && detail.tags) || []) {
            const row = tagByUuid.get(tag.uuid);
            if (!row) continue;
            for (const uuid of row.chain || []) expanded.add(uuid);
            if (row.hasChildren) expanded.add(tag.uuid);
        }
    }

    /** 命中分级：0 整名 / 1 整路径 / 2 名字前缀 / 3 路径前缀 / 4 名字子串 / 5 路径子串。 */
    function matchRank(label, path, query) {
        if (!query) return 4;
        const name = label.toLowerCase();
        const full = path.toLowerCase();
        if (name === query) return 0;
        if (full === query) return 1;
        if (name.startsWith(query)) return 2;
        if (full.startsWith(query)) return 3;
        if (name.includes(query)) return 4;
        if (full.includes(query)) return 5;
        return -1;
    }

    /** 把命中的那一段裹成 `<mark>`（大小写不敏感，只标名字里命中的那截）。 */
    function marked(text, query) {
        if (!query) return [text];
        const at = text.toLowerCase().indexOf(query);
        if (at < 0) return [text];
        return [text.slice(0, at), el('mark', {text: text.slice(at, at + query.length)}),
            text.slice(at + query.length)];
    }

    /* ---- 已添加的标签（chips）------------------------------------------- */
    /** 重画已添加的那一排；**空的时候什么都不画**（不留一句常驻的说明文字）。 */
    function renderChips() {
        if (!chipsEl) return;
        clear(chipsEl);
        const tags = (detail && detail.tags) || [];
        chipsEl.hidden = tags.length === 0;
        for (const tag of tags) {
            const label = tag.display_name || tag.name || '';
            chipsEl.append(el('span', {class: 'chip', title: label},
                el('span', {class: 'chip-label', text: `#${label}`}),
                el('button', {
                    class: 'chip-x', type: 'button', text: '\u2715',
                    title: `Remove tag ${label}`,
                    onclick: () => removeTag(tag),
                }),
            ));
        }
    }

    /** 当前这张还能撤销几步（撤销栈按资产分：翻到别的图上不该撤到它头上）。 */
    function undoDepth() {
        const uuid = detail && detail.asset ? detail.asset.uuid : null;
        if (!uuid) return 0;
        return undoStack.filter((entry) => entry.asset === uuid).length;
    }

    /** 撤销按钮的可用状态（当前这张没得撤就置灰）。 */
    function renderTagControls() {
        if (!undoButton) return;
        const depth = undoDepth();
        undoButton.disabled = depth === 0;
        undoButton.title = depth
            ? `Undo the last tag change on this asset (${depth} step(s) available)`
            : 'Nothing to undo on this asset';
    }

    /* ---- 面板：模式页签 / 展开收起 --------------------------------------- */
    function renderPanelChrome() {
        for (const [mode, button] of Object.entries(tabButtons)) {
            button.classList.toggle('active', mode === panelMode);
        }
        // 标签树是**浮层**：关掉时整个面板都不占地方（底栏只剩 chips + 搜索 + 两个
        // 按钮），要它的时候点标签栏那颗按钮把它弹出来。
        if (panelEl) panelEl.hidden = !panelOpen;
        if (treeButton) {
            treeButton.classList.toggle('active', panelOpen);
            treeButton.textContent = panelOpen ? 'Tags \u25B4' : 'Tags \u25BE';
            treeButton.title = panelOpen ? 'Hide the tag tree' : 'Show the tag tree';
        }
        if (panelCountEl) {
            panelCountEl.textContent = `${allTags.length} tag(s)`;
        }
    }

    function setPanelMode(mode) {
        if (panelMode === mode) return;
        panelMode = mode;
        pickerCursor = 0;
        renderPanelChrome();
        renderPanel(true);
    }

    /** 弹出 / 收起标签树（标签栏那颗按钮、面板右上角的 ✕ 都走这里）。 */
    function setPanelOpen(open) {
        panelOpen = Boolean(open);
        storageSet(PANEL_KEY, panelOpen ? '1' : '0');
        renderPanelChrome();
        if (panelOpen) {
            renderPanel(true);
            loadAllTags().then(() => {
                expandAncestors();
                renderPanel();
            });
        }
    }

    /** 标签栏那颗按钮：有开有关。 */
    function togglePanel() {
        setPanelOpen(!panelOpen);
    }

    /* ---- 树的行 ---------------------------------------------------------- */
    /** 树面板当前该显示哪些行（按展开状态剪枝）。 */
    function visibleTreeRows(nodes, depth = 0, out = []) {
        for (const node of nodes || []) {
            const hasChildren = (node.children || []).length > 0;
            const label = node.label || node.display_name || node.name || '';
            out.push({
                uuid: node.uuid,
                label,
                display: label,
                count: Number(node.asset_count || 0),
                depth,
                hasChildren,
                open: expanded.has(node.uuid),
            });
            if (hasChildren && expanded.has(node.uuid)) {
                visibleTreeRows(node.children, depth + 1, out);
            }
        }
        return out;
    }

    /** 搜索（平表）：按命中等级 → 已添加的 → 用得多的 → 名字排。 */
    function searchRows(query, added) {
        const scored = [];
        for (const row of allTags) {
            const rank = matchRank(row.label, row.path, query);
            if (rank < 0) continue;
            scored.push({row, rank, on: added.has(row.uuid)});
        }
        scored.sort((a, b) => (a.rank - b.rank)
            || (Number(b.on) - Number(a.on))
            || (b.row.count - a.row.count)
            || a.row.path.localeCompare(b.row.path));
        return scored.slice(0, PICKER_ROWS).map((item) => ({
            uuid: item.row.uuid,
            label: item.row.label,
            display: item.row.path,          // 搜索结果给全路径（看得出在哪一支）
            count: item.row.count,
            depth: 0,
            hasChildren: false,
            open: false,
        }));
    }

    /**
     * 画面板主体（树 / 搜索命中两种内容，选择 / 编辑两种行）。
     *
     * `resetCursor`：查询变了 / 刚打开面板时用 —— 光标落到**第一行能点的添加**
     * （已经打勾的跳过）。回车永远作用在光标那一行上。
     */
    function renderPanel(resetCursor = false) {
        renderPanelChrome();
        if (!panelBodyEl) return;
        const query = ((tagInput && tagInput.value) || '').trim();
        const added = new Set(((detail && detail.tags) || []).map((tag) => tag.uuid));
        const rows = [];
        // 输入的名字库里没有同名标签 → 第一行给「新建并添加」（`父/子` 也认）
        const exact = query
            ? allTags.some((row) => {
                const rank = matchRank(row.label, row.path, query.toLowerCase());
                return rank >= 0 && rank <= 1;      // -1 = 没命中，别当成「命中」
            })
            : true;
        if (query && !exact) {
            rows.push({create: true, label: query, display: `Create “${query}”`, depth: 0});
        }
        if (query) rows.push(...searchRows(query.toLowerCase(), added));
        else rows.push(...visibleTreeRows(tagRoots));

        pickerRows = rows;
        const scrollTop = Number(panelBodyEl.scrollTop) || 0;   // 切资产 / 重画都留住
        clear(panelBodyEl);
        if (resetCursor) {
            const first = rows.findIndex((row) => row.create || !added.has(row.uuid));
            pickerCursor = first < 0 ? 0 : first;
            pickerMoved = false;
        }
        if (pickerCursor >= rows.length) pickerCursor = Math.max(0, rows.length - 1);
        if (pickerCursor < 0) pickerCursor = 0;

        // 编辑模式（或库里一个标签都没有）：树里第一行给一颗「新建根标签」
        if ((panelMode === 'edit' || !allTags.length) && !query) {
            panelBodyEl.append(el('div', {class: 'tag-picker-line'},
                el('button', {
                    class: 'tag-picker-row create', type: 'button',
                    title: 'New root tag',
                    onclick: () => createTagNode(null),
                },
                el('span', {class: 'tag-picker-label', text: '+ New root tag'}),
                )));
        }

        if (!allTags.length && !query) {
            panelBodyEl.append(el('p', {class: 'tag-panel-empty',
                text: tagsLoading ? 'loading tags…' : 'no tag in this library yet'}));
        }

        rows.forEach((row, index) => {
            const cursor = index === pickerCursor;
            if (row.create) {
                panelBodyEl.append(el('div', {class: 'tag-picker-line'},
                    el('button', {
                        class: `tag-picker-row create${cursor ? ' cursor' : ''}`,
                        type: 'button',
                        title: `Create “${row.label}” and tag this asset`,
                        onclick: () => applyTagInput(),
                    },
                    el('span', {class: 'tag-picker-label', text: `+ ${row.display}`}),
                    el('span', {class: 'tag-picker-count', text: 'new'}),
                    )));
                return;
            }
            const on = added.has(row.uuid);
            const line = el('div', {
                class: 'tag-picker-line',
                style: {paddingLeft: `${8 + row.depth * 18}px`},
            });
            if (row.hasChildren) {
                line.append(el('button', {
                    class: 'tag-caret', type: 'button',
                    text: row.open ? '\u25BE' : '\u25B8',
                    title: row.open ? 'Collapse' : 'Expand',
                    onclick: () => {
                        if (expanded.has(row.uuid)) expanded.delete(row.uuid);
                        else expanded.add(row.uuid);
                        renderPanel();          // 选择 / 编辑两种模式都要立刻重画
                    },
                }));
            } else {
                line.append(el('span', {class: 'tag-caret-pad'}));
            }
            if (panelMode === 'edit') {
                // 编辑模式：点名字不算「添加」，免得想改名却把标签打上了
                line.append(el('span', {class: 'tag-picker-label tag-picker-name'},
                    ...marked(row.display, query.toLowerCase())),
                    el('span', {class: 'tag-picker-count', text: String(row.count)}));
                line.append(el('button', {
                    class: 'tag-mini', type: 'button', text: '+',
                    title: `New tag under “${row.label}”`,
                    onclick: () => createTagNode(row),
                }), el('button', {
                    class: 'tag-mini', type: 'button', text: '\u270E',
                    title: `Rename “${row.label}”`,
                    onclick: () => renameTagNode(row),
                }), el('button', {
                    class: 'tag-mini danger', type: 'button', text: '\u2715',
                    title: `Delete “${row.label}”`,
                    onclick: () => deleteTagNode(row),
                }));
            } else {
                line.append(el('button', {
                    class: `tag-picker-row${on ? ' on' : ''}${cursor ? ' cursor' : ''}`,
                    type: 'button',
                    disabled: on,
                    title: on ? `“${row.label}” is already on this asset` : `Add “${row.display}”`,
                    onclick: on ? null : () => addTag(row.uuid),
                },
                el('span', {class: 'tag-picker-label'}, marked(row.display, query.toLowerCase())),
                el('span', {class: 'tag-picker-count',
                    text: on ? `${row.count} · added` : String(row.count)}),
                ));
            }
            panelBodyEl.append(line);
        });

        if (!rows.length && allTags.length) {
            panelBodyEl.append(el('p', {class: 'tag-panel-empty',
                text: `no tag matches “${query}”`}));
        }
        panelBodyEl.scrollTop = scrollTop;
    }

    /** 高亮第 `index` 行（↑/↓ 只动类名，不重画整张表）。 */
    function setPickerCursor(index) {
        if (!pickerRows.length || !panelBodyEl) return;
        const next = Math.max(0, Math.min(index, pickerRows.length - 1));
        pickerCursor = next;
        const rows = panelBodyEl.querySelectorAll('.tag-picker-row');
        rows.forEach((row, i) => row.classList.toggle('cursor', i === next));
        rows[next]?.scrollIntoView({block: 'nearest'});
    }

    /* ---- 标签栏装配 ------------------------------------------------------ */
    /**
     * 换一张图时调：**不重建**标签栏（含面板），只把跟这张有关的东西刷一遍。
     *
     * 面板 DOM 只造一次 —— 重建就等于把展开状态、面板的滚动位置、模式页签全抹了
     * （「每切一个资产状态就被重置」就是它）。这些状态现在跟着面板活下去。
     */
    function renderTags() {
        if (!tagBarBuilt) buildTagBar();
        pickerMoved = false;
        rememberTags(detail && detail.tags);
        renderChips();
        renderTagControls();
        renderPanel();
        if (panelOpen) {
            loadAllTags().then(() => {
                expandAncestors();          // 树读回来之后才认得出祖先
                renderPanel();
            });
        }
    }

    /** 造标签栏 + 面板（只跑一次；状态变量都在外面，不随资产重置）。 */
    function buildTagBar() {
        tagBarBuilt = true;
        clear(tagBarEl);
        panelOpen = storageGet(PANEL_KEY, '0') === '1';
        expanded = new Set();

        chipsEl = el('div', {class: 'tag-chips'});

        tagInput = el('input', {
            class: 'tag-bar-input',
            type: 'text',
            placeholder: 'Search tags…',
            autocomplete: 'off',
            spellcheck: false,
        });
        undoButton = el('button', {
            class: 'tag-undo-btn', type: 'button', text: '\u21B6 Undo',
            title: 'Nothing to undo',
            disabled: true,
            onclick: () => undoTag(),
        });

        tabButtons = {
            select: el('button', {
                class: 'tag-tab', type: 'button', text: 'Select',
                title: 'Pick tags to add to this asset',
                onclick: () => setPanelMode('select'),
            }),
            edit: el('button', {
                class: 'tag-tab', type: 'button', text: 'Edit tree',
                title: 'New / rename / delete tags in the tree',
                onclick: () => setPanelMode('edit'),
            }),
        };
        panelCountEl = el('span', {class: 'tag-panel-count', text: '0 tag(s)'});
        panelCloseEl = el('button', {
            class: 'tag-panel-toggle', type: 'button', text: '\u2715',
            title: 'Hide the tag tree',
            onclick: () => setPanelOpen(false),
        });
        panelBodyEl = el('div', {class: 'tag-panel-body'});
        panelEl = el('div', {class: 'tag-panel', hidden: !panelOpen},
            el('div', {class: 'tag-panel-head'},
                el('div', {class: 'tag-tabs'}, tabButtons.select, tabButtons.edit),
                panelCountEl,
                panelCloseEl,
            ),
            panelBodyEl,
        );
        panelEl.addEventListener('mousedown', (event) => event.preventDefault());

        // 输入框是标签树的筛选器：一打字就把面板弹出来
        tagInput.addEventListener('input', () => {
            if (!panelOpen) setPanelOpen(true);
            renderPanel(true);
        });
        tagInput.addEventListener('keydown', onTagKey);

        treeButton = el('button', {
            class: 'tag-tree-btn', type: 'button', text: 'Tags \u25BE',
            title: 'Show the tag tree',
            onclick: () => togglePanel(),
        });

        tagBarEl.append(
            chipsEl,
            el('div', {class: 'tag-bar-edit'}, tagInput, treeButton, undoButton),
            panelEl,           // 浮层：绝对定位在标签栏上面，不占底栏的地方
        );
        renderChips();
        renderTagControls();
        renderPanelChrome();
    }

    /** 输入框里的键（桌面上顺手，手机上主要靠点）：↑/↓ 选、Enter 添加、空输入退格删 chip。 */
    function onTagKey(event) {
        const key = event.key;
        if (key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();          // 别让 Esc 传到窗口那层去关详情页
            if (tagInput) tagInput.value = '';
            renderPanel(true);
            return;
        }
        if (key === 'ArrowDown' || key === 'ArrowUp') {
            event.preventDefault();
            event.stopPropagation();
            pickerMoved = true;
            setPickerCursor(pickerCursor + (key === 'ArrowDown' ? 1 : -1));
            return;
        }
        if (key === 'Enter') {
            event.preventDefault();
            event.stopPropagation();
            const query = ((tagInput && tagInput.value) || '').trim();
            if (!query && !pickerMoved) return;    // 空输入又没动光标 = 什么都不做
            const row = pickerRows[pickerCursor];
            const already = row && (detail.tags || []).some((tag) => tag.uuid === row.uuid);
            if (row && row.create) applyTagInput();
            else if (row && panelMode === 'select' && !already) addTag(row.uuid);
            else if (query) applyTagInput();       // 库里没有这个名字 → 新建并添加
            return;
        }
        if (key === 'Backspace' && tagInput && tagInput.value === '') {
            const tags = (detail && detail.tags) || [];
            if (tags.length) {
                event.preventDefault();
                event.stopPropagation();
                removeTag(tags[tags.length - 1]);  // 空输入退格 = 删掉最后一颗
            }
        }
    }

    /* ---- 树结构编辑（面板的 edit 模式）----------------------------------- */
    /** 在 `parent` 下新建一个标签（`null` = 根）；成功后重读树并展开父层。 */
    async function createTagNode(parent) {
        const where = parent ? ` under “${parent.label}”` : ' (root)';
        const name = await askText(`New tag${where}`, '', 'Create');
        if (!name) return;
        try {
            await api.createTag(name, parent ? parent.uuid : null);
            if (parent) expanded.add(parent.uuid);
            await loadAllTags({force: true});
            renderPanel();
            toast(`tag “${name}” created`);
        } catch (error) {
            toast(`cannot create the tag: ${error}`, {bad: true});
        }
    }

    /** 给一个标签改名（预填当前显示名；没改就不发请求）。 */
    async function renameTagNode(node) {
        const current = node.label || '';
        const name = await askText('Rename tag', current, 'Rename');
        if (!name || name === current) return;
        try {
            await api.renameTag(node.uuid, name);
            await loadAllTags({force: true});
            renderPanel();
            // 这张图上挂着的就是它 → 标签也重读（chip 上的名字跟着变）
            if ((detail.tags || []).some((tag) => tag.uuid === node.uuid)) {
                detail.tags = detail.tags.map((tag) => (tag.uuid === node.uuid
                    ? {...tag, name, display_name: name}
                    : tag));
                renderChips();
            }
            toast('tag renamed');
        } catch (error) {
            toast(`cannot rename the tag: ${error}`, {bad: true});
        }
    }

    /** 删一个标签（有子标签时先问一句「连子标签一起删吗」，与标签页同一条口径）。 */
    async function deleteTagNode(node) {
        const label = node.label || '';
        const kids = childCount(node);
        const question = kids > 0
            ? `The tag “${label}” has ${kids} child tag(s). Delete them as well?`
            : `Delete the tag “${label}”? Its assets keep their other tags.`;
        if (!await confirm(question, 'Delete')) return;
        try {
            await api.deleteTag(node.uuid, {cascade: kids > 0});
            await afterTagNodeDeleted(node);
        } catch (error) {
            // 409：刚才看着还没有子标签、删的时候有了 —— 再问一次、带级联重发
            if (error.status === 409) {
                const count = (error.detail?.children || []).length;
                if (!await confirm(
                    `The tag “${label}” now has ${count} child tag(s). Delete them as well?`,
                    'Delete')) return;
                try {
                    await api.deleteTag(node.uuid, {cascade: true});
                    await afterTagNodeDeleted(node);
                } catch (nested) {
                    toast(`cannot delete the tag: ${nested}`, {bad: true});
                }
                return;
            }
            toast(`cannot delete the tag: ${error}`, {bad: true});
        }
    }

    /** 删完之后：重读树，这张图若挂着它（或它的子树）就把标签也重读。 */
    async function afterTagNodeDeleted(node) {
        await loadAllTags({force: true});
        renderPanel();
        await reloadTags();
        toast('tag deleted');
    }

    /** 这一行在树里有没有子标签（摊平后的行带 `hasChildren`）。 */
    function hasChildren(node) {
        const row = tagByUuid.get(node.uuid);
        return Boolean(row && row.hasChildren);
    }

    /** 那一支下面直接挂着几个子标签（树的原始节点才数得准）。 */
    function childCount(node) {
        const stack = [...(tagRoots || [])];
        while (stack.length) {
            const item = stack.pop();
            if (item.uuid === node.uuid) return (item.children || []).length;
            stack.push(...(item.children || []));
        }
        return 0;
    }

    /* ---- 写标签 ---------------------------------------------------------- */
    /** 面板里点某一行 = **添加**这个标签（已经在这张上的那一行是置灰的）。 */
    function addTag(uuid) {
        if (!detail || !uuid) return Promise.resolve();
        const current = (detail.tags || []).map((tag) => tag.uuid);
        if (current.includes(uuid)) return Promise.resolve();
        return applyTagIds(current.concat([uuid]));
    }

    /** 摘掉一颗（chips 上的 ✕ / 空输入退格，都是这一条）。 */
    function removeTag(tag) {
        if (!detail || !tag) return Promise.resolve();
        const next = (detail.tags || []).map((item) => item.uuid)
            .filter((uuid) => uuid !== tag.uuid);
        return applyTagIds(next);
    }

    /** 输入的名字库里没有 → 走 `ensure_path` 建（中间层缺就补建）再添加。 */
    async function applyTagInput() {
        const text = ((tagInput && tagInput.value) || '').trim();
        if (!text || !detail) return;
        try {
            const tag = await api.ensureTagPath(text);
            allTagsAt = 0;                     // 树变了：下次读重来
            const label = tag.label || text;
            rememberTags([{uuid: tag.uuid, name: tag.name || label, display_name: label}]);
            await addTag(tag.uuid);
            if (tagInput) tagInput.value = '';
            await loadAllTags({force: true});
            renderPanel(true);
        } catch (error) {
            toast(`cannot tag: ${error}`, {bad: true});
        }
    }

    /** 撤销上一步（添加 / 删除都回退；只认当前这张自己的那几步）。 */
    function undoTag() {
        if (!detail) return Promise.resolve();
        const assetUuid = detail.asset.uuid;
        let previous = null;
        while (undoStack.length) {
            const entry = undoStack.pop();
            if (entry.asset === assetUuid) {
                previous = entry.uuids;
                break;
            }
        }
        renderTagControls();
        if (!previous) return Promise.resolve();
        return applyTagIds(previous, {record: false});
    }

    /** 两个 uuid 表是不是同一个集合（顺序无关）。 */
    function sameSet(a, b) {
        if (a.length !== b.length) return false;
        const set = new Set(a);
        return b.every((item) => set.has(item));
    }

    /** 记一步撤销（写之前调；按资产记，翻到别的图上不会串）。 */
    function pushUndo(assetUuid, uuids) {
        undoStack.push({asset: assetUuid, uuids: uuids.slice()});
        if (undoStack.length > UNDO_LIMIT) undoStack.shift();
        renderTagControls();
    }

    /**
     * 写回这张的标签全集（唯一的写出口：添加 / 删除 / 撤销都走它）。
     *
     * **乐观更新**：点一下就变（不等 HTTP），写失败再回读真值 —— 手机上连点才跟
     * 得上手。连点会排成一串请求，所以只认最后一次的回执（`tagWriteSeq`）：否则
     * 先发的那次回来得晚，会把界面又刷回旧集合。成功不弹 toast，失败才提示。
     */
    function applyTagIds(uuids, {record = true} = {}) {
        if (!detail) return Promise.resolve();
        const before = (detail.tags || []).map((tag) => tag.uuid);
        if (record && sameSet(before, uuids)) return Promise.resolve();
        if (record) pushUndo(detail.asset.uuid, before);
        detail.tags = uuids.map(uuidToTag);
        renderChips();
        renderTagControls();
        renderPanel();
        const seq = ++tagWriteSeq;
        const assetUuid = detail.asset.uuid;
        return api.setAssetTags(assetUuid, uuids)
            .then((result) => {
                if (!detail || detail.asset.uuid !== assetUuid || seq !== tagWriteSeq) return;
                if (result && result.tags) {
                    detail.tags = result.tags;
                    rememberTags(result.tags);
                }
                renderChips();
                renderTagControls();
                renderPanel();
            })
            .catch((error) => {
                if (!detail || detail.asset.uuid !== assetUuid || seq !== tagWriteSeq) return;
                toast(`cannot change the tags: ${error}`, {bad: true});
                reloadTags();
            });
    }

    /** 把这张的标签重读一遍（写失败 / 树被改过之后，界面回到服务那边的真值）。 */
    async function reloadTags() {
        if (!detail) return;
        try {
            const context = getAlbumContext();
            const payload = await api.getAsset(detail.asset.uuid, {
                album: context.albumUuid,
                expr: context.expr || null,
            });
            if (detail && payload) {
                detail.tags = payload.tags || [];
                rememberTags(detail.tags);
                renderChips();
                renderPanel();
                renderTagControls();
            }
        } catch {
            // 读不回来就留着乐观结果：下一次打开详情会以服务为准
        }
    }

    /* ---- 导航栏：当前这张左右一定范围内的资产 --------------------------- */
    /** 当前这张左右各摆多少张（一共最多 2*RADIUS+1 个格子）。 */
    const NAV_RADIUS = 12;

    /** 从服务要来的那一段（内容层那页资产里没有当前这张时用）。 */
    let navWindow = null;

    /**
     * 上一次 :func:`navigationWindow` 的窗口里有没有**洞**（还没取回来的格子）。
     *
     * `state.assets` 是**定长稀疏数组**（下标 = 集合顺序，没取回来的位置是
     * `null`，见 `app.js` 的 `reloadCurrentAlbum`）：一页只有 60 张，两万张的
     * 相册里绝大多数格子都是 `null`。窗口按 `slice(下标 -12, 下标 +13)` 取出来，
     * 只要有一格还没加载它就是个 `null` —— 直接 `asset.uuid` 就是浏览器里那句
     * "Cannot read properties of null (reading 'uuid')"。所以窗口**只交出真正的
     * 资产**，缺的那一段交给 :func:`ensureNavWindow` 向服务要。
     */
    let navHasHoles = false;

    /**
     * 导航就是**集合顺序**本身。
     *
     * 从「网格的显示序 = 服务序的倒序」那一版之后变了：现在 `state.assets` 的下标
     * 就是集合顺序（`order:` 里写着方向，默认 `taken_at_asc` = 旧在上），而
     * `/api/assets/{uuid}` 回的 `previous` / `next` / `index` 也是按同一个集合算的
     * （见 `web/api/assets.py::_navigation`）—— 所以这里**不需要再翻一次**。
     * 只在读导航的地方用；向服务要窗口（:func:`ensureNavWindow`）用同一个
     * `navigation.scope`（那一行查询表达式）。
     */
    function displayNavigation(navigation) {
        return navigation || null;
    }

    /**
     * 导航栏要摆的那一段：**当前这张 + 左右各 `NAV_RADIUS` 张**。
     *
     * 顺序 = 内容层刚加载的那一页资产的顺序（用户点进来时看到的那个顺序）。
     * 那一页里没有它时（翻页翻到了第 200 张之后、或从别处打开），先用服务要来的
     * 那一段；要不到才退回 `navigation.previous / next` 给的三格。条子横向可滚，
     * 点一格就翻过去（键盘 ←/→ 与触摸滑动是同一条出口）。
     */
    function navigationWindow() {
        const assets = getAlbumContext().assets || [];
        const uuid = detail.asset.uuid;
        // 服务要回来的那一整窗优先：它是**齐的**（以当前这张为中心左右各 RADIUS
        // 张），网格那一页不一定 —— 见下面的 `null` 注释。
        if (navWindow && navWindow.some((item) => item.uuid === uuid)) {
            navHasHoles = false;
            return navWindow;
        }
        const index = assets.findIndex((item) => item && item.uuid === uuid);
        if (index >= 0) {
            const window = assets.slice(
                Math.max(0, index - NAV_RADIUS), index + NAV_RADIUS + 1);
            // 窗口里可能有 `null`（那一格还没取回来）：只把到手的交出去，缺口记
            // 下来 —— `ensureNavWindow` 据此向服务要那一段。
            navHasHoles = window.some((item) => !item);
            return window.filter(Boolean);
        }
        navHasHoles = false;
        const navigation = displayNavigation(detail.navigation) || {};
        const items = [];
        if (navigation.previous) items.push({uuid: navigation.previous, original_name: ''});
        items.push(detail.asset);
        if (navigation.next) items.push({uuid: navigation.next, original_name: ''});
        return items;
    }

    /**
     * 网格里没有当前这张时，按 `navigation.index`（1 基）向服务要它周围那一段。
     *
     * 一个相册可能有两万张，内容层一次只加载 200 —— 翻过那道坎之后，导航栏不能
     * 就只剩三格。要回来之后重画一次（`navWindow` 一填上，`navigationWindow` 就
     * 不再走兜底分支，所以不会来回打转）。
     *
     * 这一段的 offset 是**服务序**的（服务按 `taken_at DESC` 分页），拿回来要
     * `reverse()` 一次才和内容层网格同序 —— 窗口以当前这张为中心、左右各
     * `NAV_RADIUS` 张，倒序之后中心不变。
     */
    async function ensureNavWindow() {
        const navigation = detail && detail.navigation;
        const uuid = detail && detail.asset ? detail.asset.uuid : null;
        if (!uuid) return;
        if (navWindow && navWindow.some((item) => item.uuid === uuid)) return;
        if (!navigation || !navigation.scope || !navigation.index || !navigation.total) return;
        // 内容层那一页**真的**已经是整个相册了（小相册）→ 没什么可再要的。
        // 数的是**到手的资产**，不是数组长度：`state.assets` 是定长稀疏数组，
        // 长度恒等于总数，拿它比会让两万张的相册永远拿不到窗口。
        const loaded = (getAlbumContext().assets || []).filter(Boolean).length;
        if (loaded >= Number(navigation.total)) return;
        const index = Math.max(0, Number(navigation.index) - 1);     // 1 基 → 0 基
        const start = Math.max(0, index - NAV_RADIUS);
        const limit = Math.min(
            NAV_RADIUS * 2 + 1, Math.max(1, Number(navigation.total) - start));
        try {
            // 窗口按**当前视图的表达式**取（与网格同序 —— 下标就是集合顺序，
            // 不再有"服务序→显示序"那层倒序换算）。
            const page = await api.queryAssets(navigation.scope, {offset: start, limit});
            if (!detail || !detail.asset || detail.asset.uuid !== uuid) return;
            navWindow = (page && page.items) ? page.items : null;
            if (navWindow && navWindow.some((item) => item.uuid === uuid)) renderNavigation();
        } catch {
            // 要不到就算了：那三格（上一张 / 当前 / 下一张）兜底
        }
    }

    function renderNavigation() {
        clear(navEl);
        const items = navigationWindow();
        // 就这一张 = 没有可翻的邻居：这条栏不画（省下的高度还给画面）
        navEl.hidden = items.length < 2;
        if (navEl.hidden) return;
        for (const asset of items) {
            if (!asset) continue;              // 还没取回来的格子（稀疏数组的洞）
            const current = asset.uuid === detail.asset.uuid;
            const item = el('button', {
                class: `nav-item${current ? ' current' : ''}`,
                type: 'button',
                title: asset.original_name || asset.uuid,
                onclick: current ? null : () => onNavigate(asset.uuid),
            });
            const picture = thumbImg(asset.uuid, {
                spec: 'small',
                fallback: () => el('span', {class: 'nav-item none', text: '—'}),
            });
            item.append(picture);
            navEl.append(item);
        }
        // 内容比栏窄 → 居中（`.fits`）；比栏宽 → 从左边排、把当前这张滚到正中。
        // 直接写 justify-content: center 在溢出时会把左侧裁掉且滚不回去。
        const fits = navEl.scrollWidth <= (navEl.clientWidth || 0) + 1;
        navEl.classList.toggle('fits', fits);
        if (!fits) {
            requestAnimationFrame(() => {
                const current = navEl.querySelector('.nav-item.current');
                if (!current) return;
                const width = navEl.clientWidth || 0;
                navEl.scrollLeft = Math.max(0, (current.offsetLeft || 0)
                    - (width - (current.offsetWidth || 0)) / 2);
            });
        }
        // 两种情况都要向服务要周围那一段：内容层那页里根本没有它（只剩三格兜底），
        // 或者窗口里有**洞**（那一格还没取回来 —— 稀疏数组的 null 已经被滤掉，
        // 所以条子会比该有的短）。
        if (items.length <= 3 || navHasHoles) ensureNavWindow();
    }
    /* ---- 操作栏 / 状态行 ----------------------------------------------- */
    /*  操作栏固定四颗：收藏 / 信息 / 相册 / 回收 —— 翻页在导航栏（左右相邻资产）
     *  与键盘的 ←/→ 那边，不再另摆一排翻页按钮（同屏两套入口是旧版的老毛病）。 */
    function renderActions() {
        const {asset} = detail;
        favoriteButton.classList.toggle('on', Boolean(asset.is_favorite));
        favoriteButton.title = asset.is_favorite ? 'Favourite (F) — click to remove' : 'Favourite (F)';
        trashButton.textContent = asset.is_deleted ? 'Restore' : 'Trash';
        trashButton.title = asset.is_deleted ? 'Restore from the trash' : 'Move to trash (D)';
    }

    function renderStatus() {
        const {asset} = detail;
        // 位次按**显示序**说（与网格里从最旧往下数一致），不是服务的 1 = 最新
        const navigation = displayNavigation(detail.navigation);
        if (navigation && navigation.total) {
            indexEl.textContent = `${navigation.index} / ${navigation.total}`;
        } else {
            const context = getAlbumContext();
            const position = context.assets.findIndex((item) => item && item.uuid === asset.uuid);
            indexEl.textContent = position >= 0
                ? `${position + 1} / ${context.assets.length}`
                : '';
        }
        fileEl.textContent = asset.original_name || asset.file_path || '';
    }

    /* ---- 信息面板 ------------------------------------------------------- */
    function renderInfo(asset) {
        clear(infoRows);
        for (const [key, label, format] of INFO_FIELDS) {
            const raw = asset[key];
            const value = format ? format(raw) : (raw === null || raw === undefined ? '' : String(raw));
            if (value === '' || value === null || value === undefined) continue;
            infoRows.append(el('div', {class: 'info-row'},
                el('span', {class: 'k', text: label}),
                el('span', {class: 'v', text: value, title: String(value)}),
            ));
        }
        // 画面用的是**预览图**（缩过的）；原图在这里给一条入口 —— 要 100% 看
        // 或者存盘的人才需要它（原图最大 19.6 MB / 28.7MP）。
        if (String(asset.mime_type || '').startsWith('image/')) {
            infoRows.append(el('div', {class: 'info-row'},
                el('span', {class: 'k', text: 'Original'}),
                el('span', {class: 'v'},
                    el('a', {
                        href: mediaUrl(asset.uuid),
                        target: '_blank',
                        rel: 'noopener',
                        text: `${asset.width || '?'}x${asset.height || '?'} · full size`,
                        title: 'Open the original file (what the preview was made from)',
                    }),
                ),
            ));
        }
    }

    /* ---- 相册选择浮层 --------------------------------------------------- */
    async function openAlbumPicker() {
        if (!albumPicker.hidden) {
            albumPicker.hidden = true;
            return;
        }
        let albums = [];
        try {
            const all = await api.listAlbums();
            albums = all.filter((album) => album.scope === null);
        } catch (error) {
            toast(`cannot load albums: ${error}`, {bad: true});
            return;
        }
        const mine = new Set((detail.albums || []).map((album) => album.uuid));
        clear(albumPicker);
        albumPicker.append(el('div', {class: 'picker-head'},
            el('span', {text: 'Albums of this asset'}),
            el('button', {
                class: 'btn primary', type: 'button', text: 'Apply',
                onclick: () => applyAlbums(),
            }),
        ));
        if (!albums.length) {
            albumPicker.append(el('div', {class: 'picker-head'},
                el('span', {text: 'No physical album yet'})));
        }
        for (const album of albums) {
            albumPicker.append(el('label', {class: 'picker-row'},
                el('input', {
                    type: 'checkbox', checked: mine.has(album.uuid),
                    dataset: {album: album.uuid},
                }),
                el('span', {class: 'title', text: album.title || '(untitled)'}),
            ));
        }
        albumPicker.hidden = false;
    }

    async function applyAlbums() {
        const checked = [...albumPicker.querySelectorAll('input[type="checkbox"]:checked')]
            .map((node) => node.dataset.album);
        try {
            const result = await api.setAssetAlbums(detail.asset.uuid, checked);
            detail.albums = result.albums || [];
            albumPicker.hidden = true;
            toast('albums updated');
        } catch (error) {
            toast(`cannot change albums: ${error}`, {bad: true});
        }
    }

    /* ---- 动作 ----------------------------------------------------------- */
    async function toggleFavorite() {
        if (!detail) return;
        const {asset} = detail;
        const next = !asset.is_favorite;
        try {
            await api.setFavorite(asset.uuid, next);
            asset.is_favorite = next;
            renderActions();
            onFavoriteChanged(asset.uuid, next);
            toast(next ? 'added to favourites' : 'removed from favourites');
        } catch (error) {
            toast(`cannot change favourite: ${error}`, {bad: true});
        }
    }

    async function toggleTrash() {
        if (!detail) return;
        const {asset} = detail;
        try {
            if (asset.is_deleted) {
                await api.restoreAsset(asset.uuid);
                asset.is_deleted = false;
                asset.deleted_at = null;
                renderActions();
                renderInfo(asset);
                onRestored(asset.uuid);
                toast('restored from the trash');
            } else {
                await api.trashAsset(asset.uuid);
                asset.is_deleted = true;
                renderActions();
                renderInfo(asset);
                onTrashed(asset.uuid);
                toast('moved to the trash');
            }
        } catch (error) {
            toast(`cannot ${asset.is_deleted ? 'restore' : 'trash'} this asset: ${error}`, {bad: true});
        }
    }

    function toggleInfo() {
        infoPanel.hidden = !infoPanel.hidden;
        infoButton.classList.toggle('on', !infoPanel.hidden);
    }

    function navigate(which) {
        // `next` = 界面上的「右边那张」（显示序），不是服务的下一张（服务是最新在前）
        const navigation = displayNavigation(detail?.navigation);
        if (!navigation) return;
        const target = which === 'next' ? navigation.next : navigation.previous;
        if (target) onNavigate(target);
    }

    /* ---- 事件 ----------------------------------------------------------- */
    favoriteButton.addEventListener('click', toggleFavorite);
    trashButton.addEventListener('click', toggleTrash);
    infoButton.addEventListener('click', toggleInfo);
    albumButton.addEventListener('click', openAlbumPicker);
    document.getElementById('info-close').addEventListener('click', toggleInfo);

    /* ---- 缩放 / 平移：指针事件（与 Qt 的 wheelEvent / mouse*Event 同一套映射）---
     * Ctrl+滚轮缩放（触控板的捏合也一样，浏览器发的是 ctrlKey 的 wheel），
     * 普通滚轮平移，按住左键 / 中键拖动平移，双击在「适应窗口」与「1:1」之间来回。
     * 视频有原生控件：这里**不**拦 mousedown 的默认行为，没拖动时按钮照常工作。
     */
    stageEl.addEventListener('wheel', (event) => {
        if (!zoomable()) return;
        event.preventDefault();
        const dx = Number(event.deltaX || 0);
        const dy = Number(event.deltaY || 0);
        if (event.ctrlKey) {
            // 触控板给的是像素级增量（捏合），鼠标滚轮是一格 120：与 Qt 同一个分支
            const factor = event.deltaMode === 1 || Math.abs(dy) >= ZOOM.SCROLL
                ? ZOOM.STEP ** (-dy / 120)
                : Math.exp(-dy * ZOOM.TRACKPAD);
            zoomTo(view.scale * factor, Number(event.clientX || 0), Number(event.clientY || 0));
            return;
        }
        view.x -= dx;
        view.y -= dy;
        clampOffset();
        applyZoom();
    }, {passive: false});

    stageEl.addEventListener('mousedown', (event) => {
        if (!zoomable()) return;
        if (event.button !== 0 && event.button !== 1) return;   // 左键 / 中键
        drag = {x: Number(event.clientX || 0), y: Number(event.clientY || 0), moved: false};
        stageEl.classList.add('zooming');
    });
    stageEl.addEventListener('mousemove', (event) => {
        if (!drag) return;
        const x = Number(event.clientX || 0);
        const y = Number(event.clientY || 0);
        const deltaX = x - drag.x;
        const deltaY = y - drag.y;
        drag.x = x;
        drag.y = y;
        if (Math.abs(deltaX) + Math.abs(deltaY) > ZOOM.SLOP) drag.moved = true;
        view.x += deltaX;
        view.y += deltaY;
        clampOffset();
        applyZoom();
    });
    const endDrag = () => {
        drag = null;
        stageEl.classList.remove('zooming');
    };
    stageEl.addEventListener('mouseup', endDrag);
    stageEl.addEventListener('mouseleave', endDrag);
    // 别让浏览器把图片「拖出去」（那会变成拖拽文件，而不是平移画面）
    stageEl.addEventListener('dragstart', (event) => event.preventDefault());

    // 视口变了（改窗口大小 / 转屏）：重新摆适应尺寸，再把平移夹回允许范围
    // （Qt 的 resizeEvent 做的是同一件事）。
    window.addEventListener('resize', () => {
        if (!zoomable()) return;
        layoutFit();
        clampOffset();
        applyZoom();
    });
    stageEl.addEventListener('dblclick', (event) => {
        if (!zoomable()) return;
        event.preventDefault();
        if (Math.abs(view.scale - 1) > 1e-3) resetView();
        else zoomActual();
    });

    /* ======================================================================
     *  触摸：捏合缩放 / 单指平移 / 双击适应 ↔ 1:1 / 横向掠一下翻页
     * ======================================================================
     *  手机那一侧没有滚轮和键盘，所以缩放与平移要落在手指上：
     *
     *   - **双指捏合** = 缩放（锚点是两指中点，与桌面 Ctrl+滚轮同一个 `zoomTo`）；
     *   - **放大之后单指拖动** = 平移画面（与 Qt MediaViewer 的 drag 同一条：
     *     画面可以拖出视口，但至少留 25% 可见，`clampOffset` 那一条）；
     *   - **停在「适应窗口」时横向掠一下** = 换图（左掠下一张、右掠上一张），
     *     与导航栏 / 键盘 ←→ 同一个出口；
     *   - **连点两下** = 适应窗口 ↔ 1:1（桌面是双击，同一条 `resetView/zoomActual`）。
     *
     *  顺带把**页面级缩放**按死：`touchmove` 在放大状态下 preventDefault，`index.html`
     *  的 viewport 写了 `user-scalable=no`，iOS 的 `gesturestart` 也拦一道 ——
     *  放大要放大的是画面，不是整张页面。
     * ====================================================================== */
    const SWIPE = {MIN: 56, ALPHA: 1.4, MS: 800};
    const TAP = {MS: 320, SLOP: 30};

    let touch = null;        // 单指：{x, y, at, panned}
    let pinch = null;        // 双指：{dist, scale}（起手时的两指距离与当时的倍率）
    let lastTap = {at: 0, x: 0, y: 0};

    const touchPoints = (event) => {
        const points = [];
        for (const item of event.touches || []) {
            points.push({x: Number(item.clientX || 0), y: Number(item.clientY || 0)});
        }
        return points;
    };
    const liftedPoint = (event) => {
        const list = event.changedTouches || event.touches || [];
        const first = list[0];
        if (!first) return null;
        return {x: Number(first.clientX || 0), y: Number(first.clientY || 0)};
    };
    const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y) || 1;
    const middle = (a, b) => ({x: (a.x + b.x) / 2, y: (a.y + b.y) / 2});

    stageEl.addEventListener('touchstart', (event) => {
        if (!detail) return;
        const points = touchPoints(event);
        if (points.length >= 2) {                       // 两指 = 捏合起手
            pinch = {dist: distance(points[0], points[1]), scale: view.scale};
            touch = null;
            return;
        }
        const point = points[0];
        if (!point) return;
        touch = {x: point.x, y: point.y, at: Date.now(), panned: false};
    }, {passive: false});

    stageEl.addEventListener('touchmove', (event) => {
        const points = touchPoints(event);
        if (pinch && points.length >= 2) {
            if (!zoomable()) return;
            event.preventDefault();                     // 别让浏览器缩放整张页面
            const anchor = middle(points[0], points[1]);
            zoomTo(pinch.scale * (distance(points[0], points[1]) / pinch.dist),
                anchor.x, anchor.y);
            return;
        }
        if (!touch || points.length !== 1) return;
        const point = points[0];
        const deltaX = point.x - touch.x;
        const deltaY = point.y - touch.y;
        touch.x = point.x;
        touch.y = point.y;
        if (zoomable() && view.scale > 1.001) {         // 放大后：单指 = 拖画面
            event.preventDefault();
            touch.panned = true;
            view.x += deltaX;
            view.y += deltaY;
            clampOffset();
            applyZoom();
        }
    }, {passive: false});

    stageEl.addEventListener('touchend', (event) => {
        if (pinch) {                                    // 捏合收手（还留一根手指也不算划）
            if ((event.touches || []).length < 2) pinch = null;
            return;
        }
        if (!touch) return;
        const start = touch;
        touch = null;
        if (start.panned) return;
        if (zoomable() && view.scale > 1.001) return;
        const point = liftedPoint(event);
        if (!point) return;
        const deltaX = point.x - start.x;
        const deltaY = point.y - start.y;
        if (Math.abs(deltaX) < SWIPE.MIN) {
            // 几乎没动 = 一次点击；两次挨得近就是双击（适应窗口 ↔ 1:1）
            const now = Date.now();
            if (now - lastTap.at < TAP.MS
                    && Math.abs(point.x - lastTap.x) < TAP.SLOP
                    && Math.abs(point.y - lastTap.y) < TAP.SLOP) {
                lastTap = {at: 0, x: 0, y: 0};
                if (Math.abs(view.scale - 1) > 1e-3) resetView();
                else zoomActual();
            } else {
                lastTap = {at: now, x: point.x, y: point.y};
            }
            return;
        }
        if (Math.abs(deltaX) < Math.abs(deltaY) * SWIPE.ALPHA) return;
        if (Date.now() - start.at > SWIPE.MS) return;
        navigate(deltaX < 0 ? 'next' : 'previous');     // 往左掠 = 下一张
    });

    // iOS Safari 自己那套「捏合放大整页」：拦掉（现代浏览器改用 touch-action / viewport）
    document.addEventListener('gesturestart', (event) => event.preventDefault());
    document.addEventListener('gesturechange', (event) => event.preventDefault());

    // 浮层开着时点空白处收起相册选择器（它在 HUD 之上，别抢别处的点击）
    document.addEventListener('click', (event) => {
        if (albumPicker.hidden) return;
        if (albumPicker.contains(event.target)) return;
        if (event.target.closest('#detail-album')) return;
        albumPicker.hidden = true;
    });

    return {
        open,
        /** 重新读当前这张（翻页 / 外部改过之后）。 */
        async reload() {
            if (!detail) return;
            await open(detail.asset.uuid, getAlbumContext().albumUuid);
        },
        close() {
            detail = null;
            openToken += 1;           // 在途的那次请求作废（别把刚关掉的页面又画回来）
            openUuid = null;
            stopMedia(mediaFit);      // 关页面也得掐断：视频不会因为浏览器收起就停
            mediaEl = null;
            mediaAssetUuid = null;
            drag = null;
            touch = null;
            navWindow = null;
            pickerRows = [];
            clear(mediaFit);          // 只清画面区：测量框本身留着
            clear(navEl);
            renderChips();            // 标签栏不拆：展开状态与滚动位置留着（见 renderTags）
            if (zoomEl) zoomEl.textContent = '';
            infoPanel.hidden = true;
            albumPicker.hidden = true;
            hudEl.hidden = false;
        },
        toggleFavorite,
        toggleTrash,
        toggleInfo,
        zoomIn,
        zoomOut,
        zoomFit: resetView,
        zoomActual,
        get zoom() {
            return {...view, effective: effectiveScale()};
        },
        prev: () => navigate('previous'),
        next: () => navigate('next'),
        /** 现在画的是哪张（在途请求回来时用它判断"还用不用得上"）。 */
        isCurrent(assetUuid) {
            return openUuid === assetUuid;
        },
        get current() {
            return detail;
        },
    };
}
