/*
 * views/content.js —— 主页内容层：**虚拟滚动**的等大方格网格。
 *
 * 对应 Qt 的 albuswall/ui/window/content.py + widgets/view/tile_view.py。三件事：
 *
 *   1. **滚动条按整本相册算**：`/api/albums/{uuid}/assets` 会回 `total`，于是画布
 *      的高度 = 行数 × 行高，与「已经加载了多少张」无关 —— 两万张的相册拖滚动条
 *      也能直接拖到中间（老版本按已加载的 200 张算，滚动条是假的）。只有视口里那
 *      几行（+ 上下各 2 行）真画 DOM，缺的页由 `onRange` 去要，回来 `refresh()`；
 *   2. **每行几张可以缩放**：照 Qt `TileView` 的那套 —— 列数 1..12、默认按视口宽度
 *      折算、`Ctrl`+滚轮（触控板捏合走同一条）攒够一格（`ZOOM_WHEEL_STEP` 120）才
 *      缩一档、方向一反转就清掉攒了一半的量、缩放时锚定指针下面那一格（它回到视口
 *      里原来的纵向位置）。手机上换成**双指捏合**。列数记在 localStorage 里；
 *   3. 光标（当前格）：方向键 / 鼠标悬停，跟着滚动条走（算出来的，不问 DOM）。
 *
 * 格子只有「宽高相等」这一个假设，行高 = 格子边长 + GAP（与 CSS 的 gap 同一个数）。
 */

import {el, img, clear, thumbImg, iconUrl, storageGet, storageSet} from '../dom.js';

/** 网格间距（与 app.css 里 `.grid { gap }` 同一个数，行高按它算）。 */
const GAP = 12;
/** 自动列数时，一格大约多宽（与旧版 `minmax(150px, 1fr)` 同一档手感）。 */
const TARGET_TILE = 150;
/** 列数上下限（Qt 的 TileView.MIN_COLUMN_COUNT / MAX_COLUMN_COUNT）。 */
const MIN_COLUMNS = 1;
const MAX_COLUMNS = 12;
/** 视口上下各多画几行（滚动时不露白）。 */
const OVERSCAN_ROWS = 2;
/** 缩一档要攒的滚轮量（Qt 的 ZOOM_WHEEL_STEP；一格标准滚轮 = 120）。 */
const ZOOM_WHEEL_STEP = 120;
/** 双指捏合时，两指距离变化多少算一档。 */
const ZOOM_PINCH_RATIO = 1.35;
/** 列数存在浏览器里的键（0 / 没写 = 自动）。 */
const COLUMNS_KEY = 'albuswall.home.columns';

/**
 * @param {object} handlers
 * @param {(uuid: string) => void} handlers.onOpen        点一格 → 打开详情
 * @param {(from: number, to: number) => void} handlers.onRange  视口里要这几个下标
 * @param {(index: number) => void} handlers.onCursor     光标移动了（app 记状态用）
 */
export function initContent({onOpen, onRange, onCursor}) {
    const contentEl = document.getElementById('content');
    const canvasEl = document.getElementById('grid-canvas');
    const gridEl = document.getElementById('grid');
    const emptyEl = document.getElementById('content-empty');

    /**
     * 模型（app 的 `state.assets`，稀疏但定长：下标 ↔ 资产，没加载到的是 null）。
     *
     * 顺序是 app 给的**显示序**（最旧在上、最新在下）；这一层只管「下标 → 第几行
     * 第几列」，不管资产是谁、从哪来 —— 所以倒序是上游的事，这里的行数计算照旧。
     */
    let model = [];
    /** 已经画出来的下标区间（滚动时只有区间变了才重画）。 */
    let painted = {start: -1, end: -1};
    let cursor = 0;
    /** 用户指定的列数（0 = 自动按宽度折算）。 */
    let columnsChoice = Number.parseInt(storageGet(COLUMNS_KEY, '0') ?? '0', 10) || 0;
    /** 缩放攒着的量（触控板一次只给几个像素，攒够一档才动列数）。 */
    let zoomAccum = 0;
    /** 双指捏合的起点。 */
    let pinch = null;
    /** 滚动的事件合并（一帧最多算一次布局）。 */
    let scheduled = false;

    /* ==================================================================== *
     *  几何
     * ==================================================================== */
    function clampColumns(value) {
        return Math.max(MIN_COLUMNS, Math.min(MAX_COLUMNS, Math.round(Number(value) || 1)));
    }

    /** 自动列数：一格大约 TARGET_TILE 宽（窄屏最少 1 列）。 */
    function autoColumns(width) {
        if (width <= 0) return 1;
        return clampColumns(Math.floor((width + GAP) / (TARGET_TILE + GAP)));
    }

    function geometry() {
        const width = canvasEl.clientWidth || 0;
        const columns = columnsChoice > 0 ? clampColumns(columnsChoice) : autoColumns(width);
        const inner = Math.max(0, width - (columns - 1) * GAP);
        const tile = Math.max(24, Math.floor(inner / columns));
        const rowHeight = tile + GAP;
        return {width, columns, tile, rowHeight};
    }

    /** 画布在滚动容器里的起点（`.content` 顶上那条留白：让开浮动顶栏）。 */
    function padTop() {
        return Number(canvasEl.offsetTop) || 0;
    }

    /** 视口里此刻可见的行区间（0 基，含上下 overscan）。 */
    function visibleRows({rowHeight, columns}) {
        const total = model.length;
        const rows = Math.ceil(total / Math.max(1, columns));
        if (!rows) return {first: 0, last: -1};
        const top = (contentEl.scrollTop || 0) - padTop();
        const height = contentEl.clientHeight || 0;
        const first = Math.max(0, Math.floor(top / rowHeight) - OVERSCAN_ROWS);
        const last = Math.min(rows - 1,
            Math.floor((top + height) / rowHeight) + OVERSCAN_ROWS);
        return {first, last};
    }

    /* ==================================================================== *
     *  画
     * ==================================================================== */
    /** 一格。缩略图 lazily 取；还没生成就退避重试（见 dom.js 的 `thumbImg`），用尽才画占位。 */
    function buildTile(asset, index) {
        if (!asset) return skeletonTile(index);
        const tile = el('div', {
            class: `tile${asset.is_favorite ? ' favorite' : ''}`,
            dataset: {uuid: asset.uuid, index: String(index)},
            title: asset.original_name || asset.file_path || asset.uuid,
        });

        tile.append(thumbImg(asset.uuid, {
            spec: 'small',
            fallback: () => placeholder(asset),
        }));

        // 收藏角标（QSS 里是缩略图右上角那颗心，由 delegate 画）
        tile.append(img(iconUrl('favorite_icon'), {class: 'fav-badge'}));

        const caption = asset.original_name || asset.mime_type || '';
        if (caption) tile.append(el('span', {class: 'tile-meta', text: caption}));
        if (index === cursor) tile.classList.add('cursor');
        return tile;
    }

    /** 这一格的数据还没到（那一页还在路上）：画一块占位，别让网格跳一下。 */
    function skeletonTile(index) {
        const tile = el('div', {class: 'tile loading', dataset: {index: String(index)}});
        if (index === cursor) tile.classList.add('cursor');
        return tile;
    }

    /** 没有缩略图时画的东西（对应 Qt 的 media_placeholder）。 */
    function placeholder(asset) {
        return el('div', {class: 'placeholder'},
            el('img', {src: iconUrl('unsupported_media_icon'), alt: ''}),
            el('span', {text: asset.mime_type || 'no preview'}),
        );
    }

    /**
     * 按当前滚动位置重画（`force` = 数据变了 / 缩放了，强制重来）。
     *
     * 画布高度永远按 `model.length` 算：**滚动条代表整本相册**，与「已经拉回来
     * 多少张」无关；缺的页只在这里报给 app（`onRange`），回来再 `refresh()`。
     */
    function paint(force = false) {
        const geo = geometry();
        const total = model.length;
        const rows = Math.ceil(total / Math.max(1, geo.columns));
        canvasEl.style.height = `${Math.max(0, rows * geo.rowHeight - GAP)}px`;
        gridEl.style.gridTemplateColumns = `repeat(${geo.columns}, ${geo.tile}px)`;

        if (!total) {
            clear(gridEl);
            gridEl.style.top = '0px';
            painted = {start: 0, end: 0};
            emptyEl.hidden = !emptyEl.textContent;
            return;
        }
        emptyEl.hidden = true;

        const {first, last} = visibleRows(geo);
        const start = first * geo.columns;
        const end = Math.min(total, (last + 1) * geo.columns);
        if (start === painted.start && end === painted.end && !force) return;
        painted = {start, end};

        gridEl.style.top = `${first * geo.rowHeight}px`;
        clear(gridEl);
        const fragment = document.createDocumentFragment();
        for (let index = start; index < end; index += 1) {
            fragment.append(buildTile(model[index], index));
        }
        gridEl.append(fragment);
        onRange(start, end);
    }

    /* ==================================================================== *
     *  滚动 / 缩放
     * ==================================================================== */
    function schedule() {
        if (scheduled) return;
        scheduled = true;
        requestAnimationFrame(() => {
            scheduled = false;
            paint();
        });
    }

    contentEl.addEventListener('scroll', schedule);

    /** 缩放时锚定的那一格：下标 + 它在视口里的纵向位置（Qt 的 `_capture_anchor`）。 */
    function captureAnchor(clientY) {
        const geo = geometry();
        const total = model.length;
        if (!total || geo.rowHeight <= 0) return null;
        const height = contentEl.clientHeight || 0;
        const y = Math.max(0, Math.min(
            clientY === undefined || clientY === null
                ? Math.floor(height / 2)
                : clientY - (contentEl.getBoundingClientRect().top || 0),
            Math.max(0, height - 1)));
        const top = (contentEl.scrollTop || 0) - padTop();
        const row = Math.max(0, Math.floor((top + y) / geo.rowHeight));
        const index = Math.min(total - 1, row * geo.columns);
        return {index, offset: row * geo.rowHeight - top};
    }

    function restoreAnchor(anchor) {
        if (!anchor) return;
        const geo = geometry();
        const row = Math.floor(anchor.index / geo.columns);
        contentEl.scrollTop = Math.max(0, padTop() + row * geo.rowHeight - anchor.offset);
    }

    /** 改列数（缩放的单位）；`clientY` 给了就以那一行为锚点。 */
    function setColumns(value, clientY) {
        const next = clampColumns(value);
        const geo = geometry();
        if (next === geo.columns && columnsChoice === next) return false;
        const anchor = columnsChoice === 0 || clientY !== undefined ? captureAnchor(clientY) : null;
        columnsChoice = next;
        storageSet(COLUMNS_KEY, next);
        restoreAnchor(anchor);
        paint(true);
        return true;
    }

    /**
     * `Ctrl` + 滚轮缩放：把滚动量攒够一档（`ZOOM_WHEEL_STEP`）再动列数。
     *
     * 与 Qt `TileView._accumulate_zoom` 同一套防抖：攒不满一档什么都不做（触控板
     * 的小碎步不会把列数打乱）；反向滚先清掉上个方向的余量；到上下限把余量清零
     * （不然反向时会一次跳好几档）。
     */
    function accumulateZoom(delta, clientY) {
        if (zoomAccum && (delta > 0) !== (zoomAccum > 0)) zoomAccum = 0;
        zoomAccum += delta;
        const steps = Math.trunc(zoomAccum / ZOOM_WHEEL_STEP);
        if (steps === 0) return;
        zoomAccum -= steps * ZOOM_WHEEL_STEP;
        const geo = geometry();
        const target = clampColumns(geo.columns - steps);   // 往上是放大 = 列数变少
        if (target === geo.columns) {
            zoomAccum = 0;
            return;
        }
        setColumns(target, clientY);
    }

    contentEl.addEventListener('wheel', (event) => {
        if (!event.ctrlKey) return;              // 普通滚轮照旧滚页面
        event.preventDefault();                  // 别让浏览器缩放整页
        const dy = Number(event.deltaY || 0);
        if (!dy) return;
        // 浏览器的「往上滚」是负的 deltaY，Qt 的 angleDelta 是正的 —— 取个符号，
        // 「往上滚 = 放大 = 列数变少」两边才是同一个手感。
        accumulateZoom(-dy, Number(event.clientY || 0));
    }, {passive: false});

    /* ---- 手机：双指捏合改列数（触控板捏合走上面的 ctrl+wheel）------------ */
    const fingerDistance = (touches) => {
        const [a, b] = touches;
        if (!a || !b) return 0;
        return Math.hypot(Number(a.clientX || 0) - Number(b.clientX || 0),
            Number(a.clientY || 0) - Number(b.clientY || 0)) || 0;
    };

    contentEl.addEventListener('touchstart', (event) => {
        const touches = event.touches || [];
        if (touches.length === 2) {
            pinch = {dist: fingerDistance(touches) || 1,
                y: (Number(touches[0].clientY || 0) + Number(touches[1].clientY || 0)) / 2};
            zoomAccum = 0;
        } else {
            pinch = null;
        }
    }, {passive: true});

    contentEl.addEventListener('touchmove', (event) => {
        const touches = event.touches || [];
        if (!pinch || touches.length !== 2) return;
        const dist = fingerDistance(touches);
        if (!dist) return;
        event.preventDefault();                  // 捏合是缩放，别让页面跟着动
        const steps = Math.trunc(Math.log(dist / pinch.dist) / Math.log(ZOOM_PINCH_RATIO));
        if (!steps) return;
        pinch.dist *= ZOOM_PINCH_RATIO ** steps;
        const geo = geometry();
        setColumns(geo.columns - steps, pinch.y);
    }, {passive: false});

    contentEl.addEventListener('touchend', (event) => {
        if ((event.touches || []).length < 2) pinch = null;
    });

    /* ==================================================================== *
     *  光标
     * ==================================================================== */
    function tileOf(index) {
        return gridEl.querySelector(`.tile[data-index="${index}"]`);
    }

    /** 光标落到第 `index` 格；越界就夹住；不在视口里就把那行滚进来。 */
    function setCursor(index) {
        const total = model.length;
        if (!total) return;
        const next = Math.max(0, Math.min(Number(index) || 0, total - 1));
        if (next !== cursor) {
            tileOf(cursor)?.classList.remove('cursor');
            cursor = next;
            tileOf(cursor)?.classList.add('cursor');
        }
        scrollRowIntoView(cursor);
        onCursor(cursor);
    }

    /** 让第 `index` 格所在的那一行落在视口里（按几何算：光标那一格可能还没画）。 */
    function scrollRowIntoView(index) {
        const geo = geometry();
        if (!model.length || geo.rowHeight <= 0) return;
        const row = Math.floor(index / geo.columns);
        const top = (contentEl.scrollTop || 0) - padTop();
        const height = contentEl.clientHeight || 0;
        const rowTop = row * geo.rowHeight;
        const rowBottom = rowTop + geo.rowHeight - GAP;
        if (rowTop < top) contentEl.scrollTop = Math.max(0, padTop() + rowTop);
        else if (rowBottom > top + height) {
            contentEl.scrollTop = Math.max(0, padTop() + rowBottom - height);
        }
        schedule();
    }

    function moveCursor(dx, dy) {
        setCursor(cursor + dx + dy * geometry().columns);
    }

    function currentIndex() {
        return cursor;
    }

    function focus() {
        contentEl.focus({preventScroll: true});
    }

    /* ==================================================================== *
     *  事件：点格子开详情；鼠标悬停跟着走光标
     * ==================================================================== */
    gridEl.addEventListener('click', (event) => {
        const tile = event.target.closest('.tile');
        if (!tile || !tile.dataset.uuid) return;
        onOpen(tile.dataset.uuid);
    });

    gridEl.addEventListener('mouseover', (event) => {
        const tile = event.target.closest('.tile');
        if (!tile) return;
        const index = Number.parseInt(tile.dataset.index ?? '', 10);
        if (!Number.isFinite(index) || index === cursor) return;
        if (cursor >= 0) tileOf(cursor)?.classList.remove('cursor');
        cursor = index;
        tile.classList.add('cursor');
        onCursor(cursor);
    });

    /** 视口变了（改窗口大小 / 转屏）：列数（自动时）与画布都要重算。 */
    window.addEventListener('resize', () => {
        painted = {start: -1, end: -1};
        paint(true);
    });

    /* ==================================================================== *
     *  对外的口
     * ==================================================================== */
    return {
        /**
         * 换一整个模型（换相册 / 换过滤 / 重新加载）。
         * @param {object[]} assets  定长数组：下标 ↔ 资产（没加载的是 null）
         * @param {{empty?: string}} options
         */
        render(assets, {empty = '', keepScroll = false} = {}) {
            model = assets || [];
            emptyEl.textContent = empty;
            painted = {start: -1, end: -1};
            if (!model.length) {
                clear(gridEl);
                canvasEl.style.height = '0px';
                emptyEl.hidden = !empty;
                return;
            }
            emptyEl.hidden = true;
            cursor = Math.max(0, Math.min(cursor, model.length - 1));
            if (!keepScroll) contentEl.scrollTop = 0;
            paint(true);
            setCursor(cursor);
        },
        /** 数据到了 / 页回来了：重画当前窗口（区间没变就不重画）。 */
        refresh() {
            paint(true);
        },
        /**
         * 收藏状态变了（网格 F 键 / 详情页收藏按钮）：模型和已经画出来的那一格
         * 一起改。不整窗重画 —— 只切一个类名，滚动与光标都不动。
         */
        setFavorite(uuid, favorite) {
            const asset = model.find((item) => item && item.uuid === uuid);
            if (asset) asset.is_favorite = Boolean(favorite);
            for (const tile of gridEl.querySelectorAll('.tile')) {
                if (tile.dataset.uuid === uuid) {
                    tile.classList.toggle('favorite', Boolean(favorite));
                }
            }
        },
        /** 改列数（缩放）。`clientY` 给了就以那一行为锚点。 */
        setColumns,
        get columns() {
            return geometry().columns;
        },
        setCursor,
        moveCursor,
        currentIndex,
        columnCount: () => geometry().columns,
        focus,
        /** 网格里的数据条数（整本相册，不只是画出来的那几格）。 */
        get tileCount() {
            return model.length;
        },
        /** 画出来的格子数（调试 / 冒烟用）。 */
        get paintedCount() {
            return painted.end - painted.start;
        },
    };
}
