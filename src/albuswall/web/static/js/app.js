/*
 * app.js —— Web 界面的总装与全部动作。
 *
 * 这一层的角色与 Qt 的 presenter/main.py 相同：**只有它既认识视图又认识数据**。
 * 视图（views/*）只做「显示给定数据 + 回调意图」，api 只做 HTTP，状态在 state.js；
 * 把它们接起来的逻辑全在这里，所以「点了什么 → 读了什么 → 谁重画」是一条直线。
 *
 * 初始化的顺序与 Qt 的 boot 一致：
 *   探活 → 拉相册 → 选第一个相册当当前 → 载入内容网格 → 装键盘。
 */

import * as api from './api.js';
import {state, currentAlbumUuid} from './state.js';
import {toast, askText, askForm, confirm, dialogOpen, cancelDialog} from './ui.js';
import {iconUrl} from './dom.js';
import {initTitlebar, toggleFullscreen} from './views/titlebar.js';
import {initContent} from './views/content.js';
import {initAlbum} from './views/album.js';
import {initTags} from './views/tags.js';
import {initDetail} from './views/detail.js';
import {initSource} from './views/source.js';
import {initSettings} from './views/settings.js';
import {initSearch} from './views/search.js';
import {initAuth} from './views/auth.js';

/**
 * 一页资产条数。
 *
 * 虚拟滚动按「视口要哪几行」去要对应那一页，所以页大小只影响一屏要传多少 —— 手机
 * 走 SSH 隧道过来、Wi-Fi 一抖就丢包重传，一页 200 张是 183KB（第一屏要等它整个
 * 到齐），压到 60 张只有 66KB，够铺满一屏还多。
 */
const PAGE_SIZE = 60;

/** 已经在飞的页（避免同页发两遍）。 */
const pendingPages = new Set();
/** 已经取回来的页。 */
const loadedPages = new Set();

/** 下标 → 页号。 */
const pageOf = (index) => Math.floor(Math.max(0, index) / PAGE_SIZE);

/**
 * 把「**整页**都被这一批数据盖住」的页号记成已加载。
 *
 * 只记 `start` 所在的那一页是不够的 —— 首屏要的是 tail
 * （`POST /api/query/assets` 的 `tail=true` → `offset = total - limit`），
 * 它几乎总是从**一页的中间**开始：那一页的前半段没拿到，却跟着被记成
 * 「已加载」，之后无论怎么滚 `loadPage` 都会直接返回（页号在 `loadedPages` 里），
 * 于是网格里那一片格子永远是 skeleton —— 点不动（`content.js` 的点击要求
 * `data-uuid`，skeleton 没有），而 `state.assets` 里它们是 `null`，任何按下标的
 * 读法都会抛 `Cannot read properties of null`。
 *
 * 反过来，被这批数据**完整覆盖**的每一页也要一并记上（tail 一次性盖住末尾好几页，
 * 只记第一页会让它们被白白重取一次）。
 *
 * @param {number} start  这批数据第一个元素的下标（`page.offset`）。
 * @param {number} count  这批数据的条数（`page.items.length`）。
 * @param {number} total  集合总数（`state.assets.length`，定长模型的长度）。
 */
function markLoadedPages(start, count, total) {
    const end = Math.min(total, start + count);
    if (count <= 0 || end <= start) return;
    for (let page = pageOf(start); page <= pageOf(end - 1); page += 1) {
        const pageStart = page * PAGE_SIZE;
        const pageEnd = Math.min(total, pageStart + PAGE_SIZE);
        // 只有整页都在这批里才算「到了」；半页老实留在外面，下次进视口再取。
        if (pageStart >= start && pageEnd <= end) loadedPages.add(page);
    }
}

/* ============================================================================
 *  启动（`boot()` 的调用在文件最末尾 —— 模块顶层的 `let` 还没初始化完就调它，
 *  会在 TDZ 上炸掉；同一个原因，视图变量全在下面声明）
 * ============================================================================ */

async function boot() {
    wireViews();
    wireKeyboard();
    // 任何一个 /api/* 答 401（令牌失效 / 被换过）→ 回到登录框
    api.onUnauthorized(() => {
        gate.showLogin('This device needs the access token again.');
    });
    // 连接断了 / 超时了 → 屏幕上说清楚，并给一颗重试（手机走隧道时 Wi-Fi 一抖就这样）
    api.onConnection((ok, detail) => {
        if (ok) hideNetBanner();
        else showNetBanner(detail);
    });
    const retry = document.getElementById('net-retry');
    if (retry) retry.addEventListener('click', () => retryConnection());
    if (!await ensureAuth()) return;
    await startApp();
}

/* ============================================================================
 *  断线提示条
 * ============================================================================
 *  「只显示一个图标」的另一半原因：请求挂住了，界面没有任何反馈。现在超时重试完还
 *  是不通，就把原因写出来，并给一颗 Retry —— 点了重新走一遍启动 / 重读当前相册。
 *
 *  **提示条出来之后还会自己探活**（`scheduleProbe`）：主进程重启（比如
 *  `scripts/albuswall-web.sh stop && start`）或隧道恢复之后，界面不该停在一屏
 *  「Showing what was already loaded」上等人来点 Retry —— 探到主进程回来了就
 *  自动把没读到的那批数据补上。以前（以及用户踩到的那次）在重启窗口里点了
 *  Retry，只会再挨一次「Failed to fetch」，因为那一会儿它确实还没起来。
 * ============================================================================ */

/** 断线之后多久探一次活（毫秒）。 */
const PROBE_INTERVAL = 3000;

/** 探活定时器（`null` = 没在探）。 */
let probeTimer = null;

function showNetBanner(detail) {
    const banner = document.getElementById('net-banner');
    const text = document.getElementById('net-banner-text');
    if (!banner || !text) return;
    text.textContent = `no answer from the main process${detail ? ` (${detail})` : ''} — `
        + 'the connection is probably flaky. Showing what was already loaded.';
    banner.hidden = false;
    scheduleProbe();
}

function hideNetBanner() {
    const banner = document.getElementById('net-banner');
    if (banner) banner.hidden = true;
    if (probeTimer !== null) {
        clearTimeout(probeTimer);
        probeTimer = null;
    }
}

/** 排一次探活（已经在探就不重复排）。 */
function scheduleProbe() {
    if (probeTimer !== null) return;
    probeTimer = setTimeout(() => {
        probeTimer = null;
        void probeOnce();
    }, PROBE_INTERVAL);
}

/** 探一次活：还不通就继续等，通了就把数据补回来（等效于用户点了 Retry）。 */
async function probeOnce() {
    try {
        await api.health();
    } catch {
        scheduleProbe();
        return;
    }
    await retryConnection();
}

/**
 * 「连不上主进程」的统一文案：**网络层**的错误（`ApiError` 的 status 0）自己
 * 就写成 `cannot reach the main process: …`，别再叠一层前缀 —— 叠出来的
 * `cannot reach the main process: cannot reach the main process: Failed to fetch`
 * 就是这条路径上曾经的写法。
 */
function unreachable(error) {
    const text = String(error ?? '').trim();
    if (!text) return 'cannot reach the main process';
    return text.startsWith('cannot reach the main process')
        ? text
        : `cannot reach the main process: ${text}`;
}

/** 断线之后那颗 Retry：重新走一遍该走的路（没起过就起，起过就重读当前相册）。 */
async function retryConnection() {
    hideNetBanner();
    if (!await ensureAuth()) return;
    if (!state.albums.length) {
        await startApp();
        return;
    }
    await reloadCurrentAlbum();
}

/**
 * 对外连接那一关：这个客户端要不要令牌、现在给没给对。
 *
 * 本机回环默认免令牌（`[web] trust_loopback`），所以正常打开 127.0.0.1 根本走不到
 * 这里的分支；**别的设备**会落到登录页，或者首屏 URL 带着 `?token=…` 直接进来。
 */
async function ensureAuth() {
    let status;
    try {
        status = await api.authStatus();
    } catch (error) {
        toast(unreachable(error), {bad: true, ms: 6000});
        return false;
    }
    if (!status.required || status.authenticated) return true;
    if (await gate.tryUrlToken()) return true;
    gate.showLogin('', status);
    markReady();
    return false;
}

/** 真正的界面启动（认证通过之后）。 */
async function startApp() {
    await loadHealth();
    await loadAlbums();
    if (state.albums.length) {
        await selectAlbum(state.albums[0], {silent: true});
    } else if (state.health === null) {
        // 连不上主进程 ≠ 库里没有相册：别把「读不到」说成「空的」
        renderEmpty('Cannot reach the main process — press Retry above.');
    } else {
        renderEmpty('No album in this library yet.');
    }
    markReady();
}

/**
 * 告诉壳「界面起来了」（index.html 里的看门狗据此收掉开机横幅）。
 *
 * 第一次把相册画出来就调一次 —— 之后横幅不该再出现，哪怕后面某次请求慢。
 */
function markReady() {
    window.__albuswallReady = true;
    const banner = document.getElementById('boot-banner');
    if (banner) banner.hidden = true;
}

/* ============================================================================
 *  视图装配（回调就是「动作的出口」）
 * ============================================================================ */

let titlebar = null;
let content = null;
let albumPage = null;
let tagsPage = null;
let detailPage = null;
let sourcePage = null;
let settingsPage = null;
let search = null;
let gate = null;          // 登录 / 配对（views/auth.js）

function wireViews() {
    titlebar = initTitlebar({
        onAlbum: () => togglePage('album'),
        onSearch: () => (search.isOpen ? search.close() : search.open()),
        onMore: (anchor) => toggleMoreMenu(anchor),
    });

    content = initContent({
        onOpen: (uuid) => openDetail(uuid),
        onRange: (from, to) => ensureRange(from, to),
        onCursor: (index) => { state.cursor = index; },
    });

    albumPage = initAlbum({
        onSelect: (album) => selectAlbum(album),
        onCreate: createAlbum,
        onRename: renameCurrentAlbum,
        onDelete: deleteCurrentAlbum,
    });

    tagsPage = initTags({
        onSelect: (tag) => selectTagFilter(tag),
        onCreate: (parent) => createTag(parent),
        onRename: (tag) => renameTag(tag),
        onDelete: (tag) => deleteTag(tag),
        onReload: () => reloadTagTree(),
    });

    detailPage = initDetail({
        onClose: () => closeDetail(),
        onNavigate: (uuid) => openDetail(uuid),
        onFavoriteChanged: (uuid, favorite) => {
            // 定长模型里没取回来的位置是 `null`（见 `reloadCurrentAlbum`）：
            // 扫描一定要先判空，否则收藏一下就是
            // `TypeError: Cannot read properties of null (reading 'uuid')`。
            const asset = state.assets.find((item) => item && item.uuid === uuid);
            if (asset) asset.is_favorite = favorite;
            content.setFavorite(uuid, favorite);
        },
        onTrashed: (uuid) => removeFromGrid(uuid),
        onRestored: () => {
            // 恢复的资产不一定还在当前相册（可能已经不在可见集合里）：整页重读
            state.gridDirty = false;
            reloadCurrentAlbum();
        },
        getAlbumContext: () => ({
            albumUuid: state.detailAlbum,
            assets: state.assets,
            expr: currentExpr(),        // 详情页翻页跟着当前视图（含排序 / 条件）
        }),
    });

    sourcePage = initSource({
        onSelected: (source) => { state.currentSourceId = source ? source.id : null; },
    });

    settingsPage = initSettings();

    search = initSearch({
        onSearch: (extra) => applySearch(extra),
        onRule: (expr) => applyRule(expr),
        onOrder: (order) => applyOrder(order),
        onGroups: (expand) => applyGroups(expand),
        getExpr: () => currentExpr(),
        getExtra: () => state.searchExtra,
        getGroups: () => effectiveGroups(),
    });

    gate = initAuth({
        onConnected: () => { startApp(); },
    });

    // 「更多」菜单：点外面收起
    document.addEventListener('click', (event) => {
        const menu = document.getElementById('more-menu');
        if (menu.hidden) return;
        if (menu.contains(event.target) || event.target.closest('#btn-more')) return;
        menu.hidden = true;
    });
    document.getElementById('more-menu').addEventListener('click', (event) => {
        const item = event.target.closest('[data-menu]');
        if (!item) return;
        document.getElementById('more-menu').hidden = true;
        if (item.dataset.menu === 'tags') togglePage('tags');
        else if (item.dataset.menu === 'source') togglePage('source');
        else if (item.dataset.menu === 'settings') togglePage('settings');
        else if (item.dataset.menu === 'connect') gate.openConnect();
        else if (item.dataset.menu === 'fullscreen') toggleFullscreen();
        else if (item.dataset.menu === 'quit') requestQuit();
    });

    // 子页的关闭按钮（`<button class="close-strip" data-close="…">`）：相册页 / 详情
    // 页的「回到主页」（.back-btn）与另三个页的关闭横条是同一条接线 —— 点了就收
    // 起那一页，回到主页。
    for (const strip of document.querySelectorAll('.close-strip[data-close]')) {
        strip.addEventListener('click', () => {
            const page = strip.dataset.close;
            if (page === 'detail') closeDetail();
            else if (state.page === page) closePage();
        });
    }
}

/* ============================================================================
 *  浮层（相册 / 导入源 / 详情 / 设置）
 * ============================================================================ */

const PAGES = {
    album: 'page-album',
    tags: 'page-tags',
    source: 'page-source',
    detail: 'page-detail',
    settings: 'page-settings',
};

/** 切到某一页（`blank` = 收起浮层，回到内容层）。 */
function showPage(page) {
    state.page = page;
    const stack = document.getElementById('overlay');
    stack.hidden = page === 'blank';
    for (const [key, id] of Object.entries(PAGES)) {
        document.getElementById(id).classList.toggle('active', key === page);
    }
    titlebar.setActiveButton(page === 'album' ? 'album' : '');
    applyChrome();
}

/** 标题栏「相册 / 设置」按钮：点一下打开、再点一下收起。 */
function togglePage(page) {
    if (state.page === page) {
        closePage();
        return;
    }
    void openPage(page);
}

async function openPage(page) {
    // 详情页有自己的「打开哪一张」入口，不接受泛化打开
    if (page === 'detail') return;
    titlebar.setActiveButton(page === 'album' ? 'album' : '');
    if (page === 'album') {
        await reloadAlbums();
        albumPage.render(state.albums, currentAlbumUuid());
    } else if (page === 'tags') {
        await reloadTagTree();
    } else if (page === 'source') {
        await sourcePage.open();
    } else if (page === 'settings') {
        await settingsPage.open();
    }
    showPage(page);
    content.focus();
}

/** 收起当前浮层页（相册 / 设置 / 导入源 / 详情 都是同一条出口）。 */
function closePage() {
    if (state.page === 'detail') {
        closeDetail();
        return;
    }
    if (state.page === 'source' && search.isOpen) search.close();
    showPage('blank');
    content.focus();
}

/* ============================================================================
 *  探活 / 相册
 * ============================================================================ */

async function loadHealth() {
    try {
        state.health = await api.health();
        titlebar.setTitle(document.title);
    } catch (error) {
        state.health = null;
        toast(unreachable(error), {bad: true, ms: 6000});
    }
}

async function loadAlbums() {
    try {
        state.albums = await api.listAlbums();
    } catch (error) {
        state.albums = [];
        toast(`cannot load albums: ${error}`, {bad: true});
    }
    return state.albums;
}

/** 重读相册列表；当前相册若已不在列表里就当没有当前相册。 */
async function reloadAlbums() {
    await loadAlbums();
    if (state.currentAlbum) {
        const found = state.albums.find((album) => album.uuid === state.currentAlbum.uuid);
        state.currentAlbum = found ?? null;
    }
    return state.albums;
}

/* ============================================================================
 *  内容层：视图规则 / 分页
 *
 *  网格里的资产由一行**查询表达式**决定（docs/ALBUM_QUERY.md §7）：
 *
 *      相册口径（in:<相册 uuid>） + 简单模式的搜索词 + 排序键（order:…）
 *
 *  —— 命令模式时整行由 `state.viewExpr` 说了算（那是"不再属于任何相册"的视图）。
 *  两件事因此合成一件：
 *
 *  · **一本书只有一个序**：`state.assets` 的下标就是集合的顺序（服务返回的顺序），
 *    不再有"服务序 / 显示序互为倒序"那层换算。默认排序 `taken_at_asc` = 旧在上。
 *  · **首屏取尾页**：默认落点在最后一格（最新的那张，`taken_at_asc` 下在底部），
 *    而 `POST /api/query/assets` 的 `tail` 一次请求就给到它（否则要先问 total
 *    再要尾页 = 两次往返）。
 * ============================================================================ */

/**
 * 上一次「把光标落到底部」时的内容键（相册 / 规则 / 排序）。
 *
 * 键变了 = 换了一本相册 / 换了规则 / 换了排序 → 光标落到底部（集合的末尾）；
 * 键没变 = 同一批资产的静默重读（删过 / 恢复过 / 断线重试）→ 保住用户原来的位置，
 * 别把人从相册中间弹回底部。
 */
let positionedKey = null;

/** 当前视图的**完整**表达式（网格那一批资产就是这个集合）。 */
function currentExpr() {
    if (state.viewExpr !== null) return state.viewExpr;
    const parts = [];
    if (state.currentAlbum) parts.push(`in:${state.currentAlbum.uuid}`);
    if (state.searchExtra) parts.push(state.searchExtra);
    parts.push(`order:${state.viewOrder}`);
    // 分组开关是**修饰符**，与排序正交：它不改方向，只决定要不要把组摊成连续块。
    // 带搜索词时不写 —— 条件只能在外层 WHERE 上求值（搜索永远 flat），服务层
    // 会把 `groups:expand` + 条件当错误退回。
    if (state.viewGroups && !state.searchExtra) {
        parts.push(`groups:${state.viewGroups}`);
    }
    return parts.join(' ');
}

/** 相册自己的组展开口径（scope 型虚拟相册 = expand，物理相册 = flat）。 */
function albumGroups(album) {
    return album && album.scope ? 'expand' : 'flat';
}

/**
 * 当前**生效**的组展开开关（给开关按钮回显用）。
 *
 * 三档：命令模式看表达式里那一行；简单模式有搜索词时恒为 flat（搜索永远 flat，
 * 见 docs/ALBUM_QUERY.md §12.1）；都没写就用相册自己的口径。
 */
function effectiveGroups() {
    if (state.viewExpr !== null) {
        const match = state.viewExpr.match(/\bgroups:(\S+)/);
        if (match) {
            const value = match[1].toLowerCase();
            if (value === 'expand' || value === 'true' || value === 'on') return 'expand';
            if (value === 'flat' || value === 'false' || value === 'off') return 'flat';
        }
        return albumGroups(state.currentAlbum);
    }
    if (state.searchExtra) return 'flat';
    return state.viewGroups || albumGroups(state.currentAlbum);
}

/** 当前视图的内容键（换相册 / 换规则 / 换排序都会变）。 */
function contentKey() {
    return currentExpr();
}

/** 换相册：把视图切到那本相册自己的规则 → 重画网格 → 更新标题栏 → 收起浮层。 */
async function selectAlbum(album, {silent = false} = {}) {
    if (!album) return;
    state.currentAlbum = album;
    state.searchExtra = '';
    state.viewExpr = null;
    // 分组开关跟着相册走（换相册 = 换集合口径，不继承上一本的显式开关）
    state.viewGroups = null;
    search.reset();
    search.syncExpr(currentExpr());
    if (state.page !== 'blank' && !silent) showPage('blank');
    await reloadCurrentAlbum();
    content.focus();
}

/**
 * 重读当前视图的第一屏（换相册 / 恢复资产 / 改规则 / 改排序后调）。
 *
 * 模型是**定长数组**（下标 ↔ 资产，没取回来的位置是 `null`）：长度取服务给的
 * `total`，于是网格画布能按整个集合的行数撑开 —— 滚动条代表整个集合，而不是
 * 「已经加载了多少张」。其余页按视口要的范围由 :func:`loadPage` 现取。
 *
 * 首屏要的是**末尾那一页**（默认落点 = 最后一格）：`tail: true` 让它一次请求就到，
 * 不用"先问 total 再要尾页"两次往返。
 */
async function reloadCurrentAlbum() {
    const expr = currentExpr();
    if (!state.currentAlbum && !state.viewExpr) return;
    pendingPages.clear();
    loadedPages.clear();
    // 先画出「在加载」这一句：第一次读可能要几秒（两万张的库、或者后端正忙），
    // 空着的话整张页面就只剩顶栏那个图标 —— 看着像卡死了。
    state.assets = [];
    state.total = null;
    const label = state.currentAlbum ? state.currentAlbum.title : 'this view';
    content.render([], {empty: `Loading “${label}”…`});
    applyChrome();
    try {
        const page = await api.queryAssets(expr, {
            limit: PAGE_SIZE,
            tail: true,
        });
        const total = Number.isFinite(page.total) ? page.total : page.items.length;
        state.assets = new Array(total).fill(null);
        const start = Number(page.offset) || 0;
        page.items.forEach((item, index) => {
            const at = start + index;
            if (at >= 0 && at < total) state.assets[at] = item;
        });
        state.total = total;
        markLoadedPages(start, page.items.length, total);
    } catch (error) {
        state.assets = [];
        state.total = 0;
        toast(`cannot load this view: ${error}`, {bad: true});
    }
    const last = Math.max(0, state.assets.length - 1);
    const key = contentKey();
    // 换相册 / 换规则 / 换排序（键变了）：默认**滚到底** —— 光标落在最后一格，
    // 由 `setCursor` 按几何把那行滚进视口（行数一个都没写死，缩放 / 转屏都一样）。
    const jumpToBottom = key !== positionedKey;
    state.cursor = jumpToBottom ? last : Math.min(state.cursor, last);
    content.render(state.assets, {empty: emptyMessage()});
    applyChrome();
    search.syncExpr(expr);
    if (jumpToBottom) {
        positionedKey = key;
        content.setCursor(last);
    }
}

/** 取一页（按**服务页号**；已经到手的 / 正在飞的都不再发）。 */
async function loadPage(pageIndex) {
    const expr = currentExpr();
    if (!state.currentAlbum && !state.viewExpr) return;
    if (pageIndex < 0) return;
    if (loadedPages.has(pageIndex) || pendingPages.has(pageIndex)) return;
    if (state.total !== null && pageIndex * PAGE_SIZE >= state.total) return;
    pendingPages.add(pageIndex);
    try {
        const page = await api.queryAssets(expr, {
            offset: pageIndex * PAGE_SIZE,
            limit: PAGE_SIZE,
        });
        if (expr !== currentExpr()) return;      // 视图已经换掉了
        const items = page.items || [];
        // 服务的 total 与手上这份不一致（别处增删过）：以服务为准重铺长度。
        // 按同一下标搬：已有那些的位置不动，长度对齐之后继续按页取。
        if (Number.isFinite(page.total) && page.total !== state.assets.length) {
            const next = new Array(page.total).fill(null);
            for (let index = 0; index < state.assets.length; index += 1) {
                if (state.assets[index] && index < next.length) next[index] = state.assets[index];
            }
            state.assets = next;
            state.total = page.total;
            content.render(state.assets, {empty: emptyMessage()});
        }
        const start = pageIndex * PAGE_SIZE;
        const total = state.assets.length;
        items.forEach((item, offset) => {
            const index = start + offset;
            if (index >= 0 && index < total) state.assets[index] = item;
        });
        // 按**实际回来的条数**记已加载的页（短页不能被当成整页 —— 见
        // `markLoadedPages`；这一页要的本来就是整页，正常情况下就是它自己）。
        markLoadedPages(start, items.length, total);
        content.refresh();
        applyChrome();
    } catch (error) {
        toast(`cannot load more assets: ${error}`, {bad: true});
    } finally {
        pendingPages.delete(pageIndex);
    }
}

/**
 * 视口里要显示下标 `[from, to)` 这一段 → 把覆盖它们的页都取回来。
 *
 * 下标就是集合的顺序（不再有"显示序 = 服务序的倒序"那层折算），所以这一步只是
 * 把区间换算成页号。
 */
function ensureRange(from, to) {
    const total = state.assets.length;
    if (!total) return;
    if (state.page !== 'blank' && state.page !== 'detail') return;
    const start = Math.max(0, Math.min(from, to));
    const stop = Math.min(total, Math.max(from, to));
    if (stop <= start) return;
    const first = pageOf(start);
    const last = pageOf(stop - 1);
    for (let page = first; page <= last; page += 1) void loadPage(page);
}

/** 网格里的空状态文案。 */
function emptyMessage() {
    const extra = state.searchExtra
        || (state.viewExpr
            && state.viewExpr.replace(/\border:\S+/g, '')
                .replace(/\bsort:[^\s)]+/g, '')
                .replace(/\bgroups:\S+/g, '').trim());
    if (extra) return `Nothing matches “${extra}” in this view.`;
    return 'This album is empty. Import sources are in "More → Import Source".';
}

function renderEmpty(message) {
    content.render([], {empty: message});
    applyChrome();
}

/** 简单模式：把这段词接在当前视图上（空串 = 清掉它）。 */
async function applySearch(extra) {
    state.searchExtra = String(extra || '').trim();
    search.syncExpr(currentExpr());
    await reloadCurrentAlbum();
    content.focus();
}

/** 排序选择：排序是**集合定义**的一部分（进那一行 `order:`），不是用户偏好。 */
async function applyOrder(orderKey) {
    if (!orderKey || orderKey === state.viewOrder) return;
    state.viewOrder = orderKey;
    if (state.viewExpr !== null) {
        // 命令模式下：把那一行里的排序换掉（`order:` 或 `sort:` 链都摘掉，再写回
        // 这一档 —— 否则两个排序都在时 `sort:` 会盖住选择器，点着没反应）。
        const stripped = state.viewExpr
            .replace(/\border:\S+/g, '')
            .replace(/\bsort:[^\s)]+/g, '')
            .trim();
        state.viewExpr = `${stripped}${stripped ? ' ' : ''}order:${orderKey}`;
    }
    search.syncExpr(currentExpr());
    await reloadCurrentAlbum();
    content.focus();
}

/**
 * 分组开关：`groups:expand` / `groups:flat`。
 *
 * 它**不是**第五档排序 —— 折叠不决定正逆方向，只作用于"在组里的那部分资产"
 * （块内顺序由 `sort_order` 决定，块的排位由代表资产的排序键决定）。所以它写在
 * 排序后面当修饰符，四档排序照旧管全局方向，两者互不覆盖。
 *
 * 带的搜索词在时按不下去：查询条件只能在外层 WHERE 上求值，服务层会拒绝
 * `groups:expand` + 条件（搜索永远 flat）。
 */
async function applyGroups(expand) {
    const wanted = expand ? 'expand' : 'flat';
    if (state.viewExpr !== null) {
        // 命令模式：改那一行里的 `groups:` 词（没有就补在末尾）
        const stripped = state.viewExpr.replace(/\bgroups:\S+/g, '').trim();
        state.viewExpr = `${stripped}${stripped ? ' ' : ''}groups:${wanted}`;
    } else {
        if (state.searchExtra) {
            toast('Grouping needs a condition-free view — clear the search first.',
                {bad: true});
            search.syncGroups(effectiveGroups());
            return;
        }
        if (state.viewGroups === wanted) return;
        state.viewGroups = wanted;
    }
    search.syncExpr(currentExpr());
    await reloadCurrentAlbum();
    content.focus();
}

/** `sort:` 链 → 选择器那一档（认不出来返回 ''，选择器就不动）。 */
function orderKeyFromSort(rule) {
    const terms = (rule.match(/\bsort:[^\s)]+/g) || [])
        .map((term) => term.replace('sort:', ''));
    if (terms.length !== 1) return '';          // 多级链不是选择器能表达的一档
    const map = {
        '-taken': 'taken_at_desc', taken: 'taken_at_asc',
        '-deleted': 'deleted_at_desc',
        id: 'id_asc', '-id': 'id_desc',
        '-taken_at': 'taken_at_desc', taken_at: 'taken_at_asc',
    };
    return map[terms[0]] || '';
}

/**
 * 命令模式：整行规则换掉。
 *
 * **改了规则就不再属于任何相册**：当前视图变成"临时查询"（`currentAlbum = null`），
 * 因为那行字已经不是那本相册的规则了。没改（回的正是当前那行）就什么都不做。
 */
async function applyRule(text) {
    const rule = String(text || '').trim();
    const before = currentExpr();
    if (rule === before) return;
    state.viewExpr = rule || null;
    state.currentAlbum = null;
    state.searchExtra = '';
    const order = (rule.match(/\border:(\S+)/) || [])[1]
        || orderKeyFromSort(rule);
    if (order) {
        state.viewOrder = order;
        search.syncOrder(order);
    }
    await reloadCurrentAlbum();
    content.focus();
}

/** 点标签树里的一行 → 当成一条 `tag:<路径>` 条件接在当前视图上。 */
async function applyTagFilter(tag) {
    if (!tag) return;
    await applySearch(`tag:${tag.label || tag.name || ''}`);
}

/* ============================================================================
 *  收藏 / 删除（网格侧）
 * ============================================================================ */

async function toggleFavoriteAtCursor() {
    const asset = state.assets[state.cursor];
    if (!asset) return;                      // 那一页还没取回来（虚拟滚动里可能是空位）
    const next = !asset.is_favorite;
    try {
        await api.setFavorite(asset.uuid, next);
        asset.is_favorite = next;
        content.setFavorite(asset.uuid, next);
        if (state.detail && state.detail.asset
                && state.detail.asset.uuid === asset.uuid) {
            await detailPage.reload();
        }
        toast(next ? 'added to favourites' : 'removed from favourites');
    } catch (error) {
        toast(`cannot change favourite: ${error}`, {bad: true});
    }
}

/** 从网格里去掉一张（详情页把它丢进回收站之后调）。 */
function removeFromGrid(uuid) {
    const index = state.assets.findIndex((asset) => asset && asset.uuid === uuid);
    if (index < 0) return;
    state.gridDirty = true;
    state.assets.splice(index, 1);
    if (state.total !== null) state.total = Math.max(0, state.total - 1);
    // 只把这一格去掉：滚动位置留着（两万张的相册里每次删一张都跳回顶部会疯）
    content.render(state.assets, {empty: emptyMessage(), keepScroll: true});
    state.cursor = Math.min(state.cursor, Math.max(0, state.assets.length - 1));
    content.setCursor(state.cursor);
    applyChrome();
}

/* ============================================================================
 *  详情页
 * ============================================================================ */

async function openDetail(assetUuid, albumUuid = currentAlbumUuid()) {
    if (!assetUuid) return;
    // 标签栏要作用于这张：先切网格光标（翻页时 grid 里可能没有它，就跳过）
    const index = state.assets.findIndex((asset) => asset && asset.uuid === assetUuid);
    if (index >= 0) {
        state.cursor = index;
        content.setCursor(index);
    }
    state.detailAlbum = albumUuid;
    showPage('detail');
    // 网格里已经有这张的资产数据 → 拿它当 seed：画面**立刻**切过去，网络只补
    // 标签 / 相册 / 位置。没有 seed（例如从搜索结果 / 导航条翻过来）就等网络。
    const seed = index >= 0 ? state.assets[index] : null;
    const pending = detailPage.open(assetUuid, albumUuid, {seed});
    // 连点两张时，先发出的请求可能后回来 —— 那时 detailPage 已经是另一张了，
    // 这次的结果既不该更新 state.detail（否则标题栏 / 快捷键会指向上一张），
    // 也不该去 applyChrome。
    state.detail = seed
        ? {asset: seed, tags: [], albums: [], navigation: null}
        : state.detail;
    const payload = await pending;
    if (!payload || !detailPage.isCurrent(assetUuid)) return null;
    state.detail = payload;
    applyChrome();
    return payload;
}

function closeDetail() {
    detailPage.close();
    state.detail = null;
    state.detailAlbum = null;
    showPage('blank');
    content.focus();
    // 详情页里可能删过 / 恢复过：网格得跟服务对齐（只在真的动过时重读）
    if (state.gridDirty) {
        state.gridDirty = false;
        reloadCurrentAlbum();
    }
}

/* ============================================================================
 *  标题栏文案（与 Qt 的 apply_chrome 同一条规矩）
 * ============================================================================ */

function applyChrome() {
    if (state.page === 'settings') {
        titlebar.setTitle('Settings');
        titlebar.setSubtitle(`${settingsPage.count} setting(s)`);
        return;
    }
    if (state.page === 'tags') {
        titlebar.setTitle('Tags');
        titlebar.setSubtitle(`${tagsPage.count} tag(s)`);
        return;
    }
    // 其余任何情况（相册 / 导入源 / 详情 / 空白页）→ 相册那一套
    const album = state.currentAlbum;
    if (!album) {
        // 命令模式把规则改了 → 视图不再属于任何相册：标题直接显示那行规则，
        // 副标题给命中数（用户得知道自己正在看的是什么集合）。
        const rule = state.viewExpr || '';
        titlebar.setTitle(rule ? 'Query' : document.title);
        titlebar.setSubtitle(rule
            ? `${rule}${state.total === null ? '' : ` · ${state.total} asset(s)`}`
            : '');
        titlebar.setCover(null);
        return;
    }
    titlebar.setTitle(album.title || '(untitled)');
    titlebar.setSubtitle(subtitleFor(album));
    titlebar.setCover(album.cover || null);
}

function subtitleFor(album) {
    if (state.searchExtra) {
        return `${album.description || ''} · ${state.searchExtra}`.replace(/^ · /, '');
    }
    // 总数还没回来（第一页在路上）：说「loading」比说「0 assets」诚实
    if (state.total === null) return album.description ? `${album.description} · loading…` : 'loading…';
    const count = state.total ?? state.assets.length;
    const noun = count === 1 ? 'asset' : 'assets';
    return album.description
        ? `${album.description} · ${count} ${noun}`
        : `${count} ${noun}`;
}

/* ============================================================================
 *  相册的增 / 改 / 删
 * ============================================================================ */

/**
 * 新建相册：**标题 + 描述**，重名校验，建完直接进去。
 *
 * 重名只在**可见相册**里比（物理相册按标题归一化比：`normTitle`）。数据库允许
 * 同名（``albums`` 没有唯一约束，导入规则按标题找相册，见
 * ``ViewRepository.find_album_by_title``），所以这里拦的是**界面这一层**：
 * 用户在相册页点「+」时不该莫名其妙建出第二本同名相册 —— 拦下并说清是哪一本。
 */
async function createAlbum() {
    const values = await askForm('New album', [
        {name: 'title', placeholder: 'Album name'},
        {name: 'description', placeholder: 'Description (optional)'},
    ], 'Create', (form) => {
        const clash = state.albums.find((album) => album.scope === null
            && normTitle(album.title) === normTitle(form.title));
        return clash
            ? `An album named “${clash.title}” already exists.`
            : null;
    });
    if (!values) return;
    try {
        const album = await api.createAlbum(values.title, values.description || '');
        await reloadAlbums();
        albumPage.render(state.albums, album.uuid);
        // 建完直接进去：不用用户再点一次那本新相册
        await selectAlbum(album);
        toast(`album “${album.title}” created`);
    } catch (error) {
        toast(`cannot create the album: ${error}`, {bad: true});
    }
}

/** 相册标题的归一化（重名校验用）：NFKC + 压空白 + 小写，与后端的标签归一化同源。 */
function normTitle(text) {
    return String(text || '')
        .normalize('NFKC')
        .replace(/\s+/g, ' ')
        .trim()
        .toLowerCase();
}

async function renameCurrentAlbum() {
    const album = state.currentAlbum;
    if (!album || album.scope !== null) return;
    const title = await askText('Rename album', album.title || '', 'Rename');
    if (!title || title === album.title) return;
    try {
        await api.patchAlbum(album.uuid, {title});
        await reloadAlbums();
        state.currentAlbum = state.albums.find((item) => item.uuid === album.uuid) ?? album;
        albumPage.render(state.albums, state.currentAlbum.uuid);
        applyChrome();
        toast('album renamed');
    } catch (error) {
        toast(`cannot rename the album: ${error}`, {bad: true});
    }
}

async function deleteCurrentAlbum() {
    const album = state.currentAlbum;
    if (!album || album.scope !== null) return;
    if (!await confirm(`Delete the album “${album.title}”? Its assets are kept.`, 'Delete')) return;
    try {
        await api.deleteAlbum(album.uuid);
        await reloadAlbums();
        toast('album deleted');
        if (state.albums.length) {
            await selectAlbum(state.albums[0]);
        } else {
            state.currentAlbum = null;
            renderEmpty('No album in this library yet.');
        }
        albumPage.render(state.albums, currentAlbumUuid());
    } catch (error) {
        toast(`cannot delete the album: ${error}`, {bad: true});
    }
}

/* ============================================================================
 *  标签的整理（树 / 新建 / 改名 / 删除 / 按标签过滤）
 * ============================================================================
 *  与 Qt 的 TagEditorPresenter 同一套动作：新建（根 / 某个标签下）、改名（预填
 *  当前名）、删除（有子标签时先问一句「连子标签一起删吗」）。Web 这边多一层
 *  HTTP：删有子标签的标签时后端回 409，那时才知道子标签数量（与「问一句」同源）。
 * ============================================================================ */

/** 重读整棵标签树并重画标签页。 */
async function reloadTagTree() {
    try {
        tagsPage.render(await api.tagTree());
    } catch (error) {
        tagsPage.render({roots: [], orphans: [], total: 0});
        toast(`cannot load the tag tree: ${error}`, {bad: true});
    }
    if (state.page === 'tags') applyChrome();
}

/** 点标签树里的一行：收起标签页、按这个标签过滤当前相册。 */
async function selectTagFilter(tag) {
    if (!tag) return;
    await applyTagFilter({uuid: tag.uuid, label: tag.label || tag.name || ''});
    if (state.page === 'tags') closePage();
}

/** 新建标签：`parent === null` 是根标签（与 Qt 的 TagEditorPresenter.create 同一形态）。 */
async function createTag(parent = null) {
    const where = parent ? ` under “${parent.label || parent.name}”` : '';
    const name = await askText(`New tag${where}`, '', 'Create');
    if (!name) return;
    try {
        await api.createTag(name, parent ? parent.uuid : null);
        await reloadTagTree();
        toast(`tag “${name}” created`);
    } catch (error) {
        toast(`cannot create the tag: ${error}`, {bad: true});
    }
}

/** 改标签名（预填当前显示名，空名 / 没改就不发请求）。 */
async function renameTag(tag) {
    const current = tag.label || tag.name || '';
    const name = await askText('Rename tag', current, 'Rename');
    if (!name || name === current) return;
    try {
        await api.renameTag(tag.uuid, name);
        await reloadTagTree();
        if (state.searchExtra.includes(`tag:${current}`)) {
            await applySearch(state.searchExtra.replace(
                `tag:${current}`, `tag:${name}`));
        }
        if (state.detail) await detailPage.reload();
        toast('tag renamed');
    } catch (error) {
        toast(`cannot rename the tag: ${error}`, {bad: true});
    }
}

/** 软删标签；有子标签时先问一句，再带 cascade 重发。 */
async function deleteTag(tag) {
    const label = tag.label || tag.name || '';
    const children = Number(tag.child_count || 0);
    const question = children > 0
        ? `The tag “${label}” has ${children} child tag(s). Delete them as well?`
        : `Delete the tag “${label}”? Its assets keep their other tags.`;
    if (!await confirm(question, 'Delete')) return;
    try {
        await api.deleteTag(tag.uuid, {cascade: children > 0});
        await afterTagDeleted(tag);
    } catch (error) {
        // 409：看树时还没有子标签、删的时候有了 —— 再问一次、带级联重发
        if (error.status === 409) {
            const count = (error.detail?.children || []).length;
            if (!await confirm(
                `The tag “${label}” now has ${count} child tag(s). Delete them as well?`,
                'Delete')) return;
            try {
                await api.deleteTag(tag.uuid, {cascade: true});
                await afterTagDeleted(tag);
            } catch (nested) {
                toast(`cannot delete the tag: ${nested}`, {bad: true});
            }
            return;
        }
        toast(`cannot delete the tag: ${error}`, {bad: true});
    }
}

/** 删完之后的收尾：重读树、丢掉指向它的过滤、刷新详情页标签栏。 */
async function afterTagDeleted(tag) {
    await reloadTagTree();
    if (state.searchExtra.includes(`tag:${label}`)) {
        state.searchExtra = '';
        search.reset();
        await reloadCurrentAlbum();
    }
    if (state.detail) await detailPage.reload();
    applyChrome();
    toast('tag deleted');
}

/* ============================================================================
 *  「更多」菜单 / 退出
 * ============================================================================ */

function toggleMoreMenu(anchor) {
    const menu = document.getElementById('more-menu');
    if (!menu.hidden) {
        menu.hidden = true;
        return;
    }
    const rect = anchor.getBoundingClientRect();
    menu.style.top = `${rect.bottom + 8}px`;
    menu.style.left = `${Math.max(8, rect.right - 180)}px`;
    menu.hidden = false;
}

async function requestQuit() {
    const ok = await confirm('Quit albusWall? The web service will stop.', 'Quit');
    if (!ok) return;
    try {
        await api.quitApp();
        toast('the main process is shutting down — you can close this tab', {ms: 6000});
    } catch (error) {
        toast(`cannot quit: ${error}`, {bad: true});
    }
}

/* ============================================================================
 *  键盘（与 Qt 的默认键位表同一套）
 * ============================================================================
 *   全局   Esc 收起浮层 / 取消焦点；Alt+A 相册；Alt+T 标签；Alt+S 导入源；
 *          Alt+P 设置；F11 全屏；Ctrl+W 收起当前层；/ 搜索
 *   网格   ←↑→↓ 移动光标；Enter / 空格 打开详情；F 收藏；T 打标签；
 *   详情   ←/H 上一张；→/L 下一张；F 收藏；I 信息；D 删除 / 恢复；Space 播放；
 *          +/= 放大；- 缩小；0 适应窗口（与 Qt 的 detail.zoom_* 同键位）
 * ============================================================================ */

function wireKeyboard() {
    document.addEventListener('keydown', (event) => {
        if (gate && gate.isGateVisible()) {
            // 登录页 / 配对面板是模态的：Esc 收起，其余键归它们自己
            if (event.key === 'Escape') {
                event.preventDefault();
                if (!document.getElementById('connect-backdrop').hidden) gate.closeConnect();
            }
            return;
        }
        if (dialogOpen()) {
            if (event.key === 'Escape') {
                event.preventDefault();
                cancelDialog();
            }
            return;
        }
        const target = event.target;
        const typing = target instanceof HTMLElement
            && (target.tagName === 'INPUT' || target.tagName === 'TEXTAREA'
                || target.tagName === 'SELECT' || target.isContentEditable);

        // ---- Alt + 字母 / F11 / Ctrl+W：这些在任何地方都生效 ----
        if (event.altKey && !event.ctrlKey && !event.metaKey) {
            const key = event.key.toLowerCase();
            if (key === 'a') { event.preventDefault(); togglePage('album'); return; }
            if (key === 't') { event.preventDefault(); togglePage('tags'); return; }
            if (key === 's') { event.preventDefault(); togglePage('source'); return; }
            if (key === 'p') { event.preventDefault(); togglePage('settings'); return; }
            return;
        }
        if (event.key === 'F11') {
            event.preventDefault();
            toggleFullscreen();
            return;
        }
        if (event.ctrlKey && !event.altKey && event.key.toLowerCase() === 'w') {
            event.preventDefault();
            closePage();
            return;
        }

        // ---- Esc 的层级：先取消焦点 / 收建议，再收浮层 ----
        if (event.key === 'Escape') {
            if (search.hasSuggestions) return;         // 搜索栏自己吃掉
            if (state.page === 'detail') {
                event.preventDefault();
                closeDetail();
                return;
            }
            if (state.page !== 'blank') {
                event.preventDefault();
                closePage();
                return;
            }
            return;
        }

        if (typing) return;      // 输入框里的键归输入框

        // ---- 详情页开头的动作键 ----
        if (state.page === 'detail') {
            if (handleDetailKey(event)) return;
            return;
        }

        if (state.page !== 'blank') {
            // 相册 / 设置 / 导入源开着时，只有 `/` 能唤起搜索栏
            if (event.key === '/') {
                event.preventDefault();
                search.open();
            }
            return;
        }

        // ---- 内容层 ----
        if (handleContentKey(event)) {
            event.preventDefault();
        }
    });
}

/** 内容层的键（返回是否消费掉）。 */
function handleContentKey(event) {
    const key = event.key;
    if (key === 'ArrowLeft') { content.moveCursor(-1, 0); return true; }
    if (key === 'ArrowRight') { content.moveCursor(1, 0); return true; }
    if (key === 'ArrowUp') { content.moveCursor(0, -1); return true; }
    if (key === 'ArrowDown') { content.moveCursor(0, 1); return true; }
    if (key === 'Home') { content.setCursor(0); return true; }
    if (key === 'End') { content.setCursor(content.tileCount - 1); return true; }
    if (key === 'Enter' || key === ' ') {
        const asset = state.assets[content.currentIndex()];
        if (asset) openDetail(asset.uuid);
        return true;
    }
    if (key === 'f' || key === 'F') { toggleFavoriteAtCursor(); return true; }
    if (key === '/') { search.open(); return true; }
    if (key === 't' || key === 'T') {
        const asset = state.assets[content.currentIndex()];
        if (asset) openDetail(asset.uuid).then(() => {
            document.querySelector('.tag-bar-input')?.focus();
        });
        return true;
    }
    if (key === 'a' || key === 'A') {
        // 与 Qt 的 content.album_move 一致：打开详情并弹出相册选择
        const asset = state.assets[content.currentIndex()];
        if (asset) openDetail(asset.uuid).then(() => document.getElementById('detail-album')?.click());
        return true;
    }
    return false;
}

/** 详情页的键（返回是否消费掉）。 */
function handleDetailKey(event) {
    const key = event.key;
    if (key === 'ArrowLeft' || key === 'h' || key === 'H') {
        event.preventDefault();
        detailPage.prev();
        return true;
    }
    if (key === 'ArrowRight' || key === 'l' || key === 'L') {
        event.preventDefault();
        detailPage.next();
        return true;
    }
    if (key === 'f' || key === 'F') {
        event.preventDefault();
        detailPage.toggleFavorite();
        return true;
    }
    if (key === 'i' || key === 'I') {
        event.preventDefault();
        detailPage.toggleInfo();
        return true;
    }
    if (key === 'd' || key === 'D') {
        event.preventDefault();
        detailPage.toggleTrash();
        return true;
    }
    if (key === 'a' || key === 'A') {
        event.preventDefault();
        document.getElementById('detail-album')?.click();
        return true;
    }
    // 缩放：Qt 的 detail.zoom_in ("+", "=") / detail.zoom_out ("-") / detail.zoom_fit ("0")
    if (key === '+' || key === '=') {
        event.preventDefault();
        detailPage.zoomIn();
        return true;
    }
    if (key === '-' || key === '_') {
        event.preventDefault();
        detailPage.zoomOut();
        return true;
    }
    if (key === '0') {
        event.preventDefault();
        detailPage.zoomFit();
        return true;
    }
    if (key === ' ') {
        // 空格：切换视频 / 音频播放（浏览器原生播放器的等价动作）
        const video = document.querySelector('#media-stage video, #media-stage audio');
        if (video) {
            event.preventDefault();
            if (video.paused) video.play().catch(() => {});
            else video.pause();
            return true;
        }
    }
    return false;
}

/* ============================================================================
 *  启动（放在文件末尾：所有声明都初始化完了）
 * ============================================================================ */

boot().catch((error) => {
    console.error(error);
    toast(`the web UI failed to start: ${error}`, {bad: true, ms: 8000});
});

// 供调试 / 将来扩展使用：把状态挂在 window 上（只读入口，不是 API）
window.albuswall = {state, api, iconUrl};
