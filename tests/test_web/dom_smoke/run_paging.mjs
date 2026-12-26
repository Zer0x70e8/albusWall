/*
 * run_paging.mjs —— 网格**分页取数**的无浏览器冒烟：大库里「首屏取尾页」那一步
 * 之后，滚动到哪儿都必须真的把那一页取回来。
 *
 * 为什么单开一份：`run.mjs` 的库只有 2 张（小于 `PAGE_SIZE`），`tail` 的
 * `offset` 正好是 0 —— 「尾页从一页的**中间**开始」这件事它碰不到。而那正是
 * 2026-12-23 那个 bug：`reloadCurrentAlbum` 把
 * `pageOf(page.offset)` 记成「已加载」，可是一页的前半段根本没拿到，之后
 * `loadPage` 见到页号在 `loadedPages` 里就直接返回 —— 那一片格子永远是
 * skeleton（没有 `data-uuid` → 点不动），`state.assets` 里它们是 `null`，
 * 于是详情页收藏一下还抛 `TypeError: Cannot read properties of null`。
 *
 * 这里放 500 张（`PAGE_SIZE = 60`）：`tail` 的 offset = 440 → 落在第 7 页
 * （420..479）的中间，缺口就是 420..439。断言三件事：
 *
 *   1. 滚到缺口那一段，画出来的每一格都是**真资产**（skeleton 一个都不许有）；
 *   2. 同一页不会被要第二遍（完整盖住的页要记上，不能白白重取）；
 *   3. 那一段的格子点得开详情，收藏一下不抛（`state.assets` 有空位时不炸）。
 *
 * 跑法：`node tests/test_web/dom_smoke/run_paging.mjs`（`tests/test_web/test_web.py`
 * 里有一条 pytest 用例代为调用，找不到 node 就跳过）。
 */

import {cpSync, mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';

import {parseHTML, installGlobals} from './dom.mjs';

const work = mkdtempSync(join(tmpdir(), 'albuswall-web-paging-'));
cpSync(new URL('../../../src/albuswall/web/static', import.meta.url), join(work, 'static'), {recursive: true});
writeFileSync(join(work, 'package.json'), '{"type": "module"}');
const APP_URL = pathToFileURL(join(work, 'static', 'js', 'app.js')).href;

const doc = parseHTML(readFileSync(join(work, 'static', 'index.html'), 'utf8'));
installGlobals(doc);

/* ------------------------------ fixtures ------------------------------ */
/** 页大小与界面同一个数（`app.js::PAGE_SIZE`）；大过它的库才碰得到尾页缺口。 */
const PAGE_SIZE = 60;
/** 库的规模：`tail` 的 offset = TOTAL - PAGE_SIZE → 落在某页的中间。 */
const TOTAL = 500;
const ALBUM_ALL = {uuid: '00000000-0000-0000-0000-000000000001', title: 'All',
    description: 'every visible asset', cover: null, type: 2, scope: 'active', virtual: true};

const makeAsset = (index) => ({
    uuid: `00000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
    original_name: `p${index}.png`, file_path: `x/p${index}.png`, mime_type: 'image/png',
    file_size: 1024, width: 800, height: 600, is_favorite: false, is_deleted: false,
});
const LIBRARY = Array.from({length: TOTAL}, (_, index) => makeAsset(index));

/** 每一次查询的 offset（用来断言「某一页没有被要第二遍」）。 */
const offsets = [];
const calls = [];

globalThis.fetch = async (path, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const clean = path.split('?')[0];
    calls.push(`${method} ${path}`);
    let status = 200;
    let body = {detail: 'stub: no route'};
    if (clean === '/api/health') body = {status: 'ok', ui: 'web', version: '1.3.0'};
    else if (clean === '/api/auth/status') {
        body = {local: true, trust_loopback: true, required: false, authenticated: true};
    } else if (clean === '/api/albums') body = [ALBUM_ALL];
    else if (clean === '/api/tags') body = [];
    else if (clean === '/api/tags/tree') body = {roots: [], orphans: [], total: 0};
    else if (clean === '/api/sources') body = [];
    else if (clean === '/api/settings') body = [];
    else if (method === 'POST' && clean === '/api/query/assets') {
        const payload = JSON.parse(init.body || '{}');
        const limit = Number(payload.limit) || 200;
        let offset = Number(payload.offset) || 0;
        if (payload.tail) offset = Math.max(LIBRARY.length - limit, 0);
        offsets.push(offset);
        status = 200;
        body = {expr: payload.expr || '', order: 'taken_at_asc', offset, limit,
            total: LIBRARY.length, items: LIBRARY.slice(offset, offset + limit)};
    } else if (method === 'GET' && /^\/api\/assets\/[^/]+$/.test(clean)) {
        const uuid = clean.split('/').pop();
        const asset = LIBRARY.find((item) => item.uuid === uuid) || LIBRARY[0];
        const index = LIBRARY.indexOf(asset);
        body = {asset, tags: [], albums: [], navigation: {
            scope: `in:${ALBUM_ALL.uuid} order:taken_at_asc`, album: ALBUM_ALL.uuid,
            previous: null, next: null, index: index + 1, total: LIBRARY.length}};
    } else if (method === 'POST' && clean.includes('/favorite')) {
        body = {asset_uuid: 'x', outcome: 'updated'};
    } else if (/\/media$/.test(clean) || /\/thumbnail$/.test(clean)) {
        status = 404; body = {detail: 'no file'};
    }
    return {ok: status < 400, status, statusText: 'stub',
        text: async () => JSON.stringify(body)};
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* ------------------------------ run ------------------------------ */
const problems = [];
function check(label, condition, extra = '') {
    if (condition) console.log('  ok  ', label);
    else { problems.push(label); console.log('  FAIL', label, extra); }
}

await import(APP_URL);
await sleep(150);

const contentEl = doc.getElementById('content');
/** 每一格的行高：dom.mjs 的 clientWidth = 100 → 自动列数 = 1 列、格子 100（+ GAP 12）。 */
const ROW_HEIGHT = 112;

/** 把视口滚到下标 `index` 那一行，然后等这一轮取数回来。 */
async function scrollTo(index) {
    contentEl.scrollTop = index * ROW_HEIGHT;
    contentEl.dispatchEvent({type: 'scroll', target: contentEl});
    await sleep(250);
}

/** 画出来的格子：`{index, uuid}`；`uuid` 为空 = skeleton（点不动）。 */
function painted() {
    return doc.querySelectorAll('#grid .tile')
        .map((tile) => ({index: Number(tile.dataset.index), uuid: tile.dataset.uuid || null}));
}

check('the first request is the tail page (one round trip to the last screen)',
    offsets[0] === TOTAL - PAGE_SIZE, offsets.join(','));

/* ---- 1. 缺口 = 尾页 offset 所在那一页的**前半段** ----
 * tail 的 offset = 440 → 420..479 这一页；只有 440..479 到了，420..439 是缺口。 */
const gapStart = Math.floor((TOTAL - PAGE_SIZE) / PAGE_SIZE) * PAGE_SIZE;   // 420
const gapEnd = TOTAL - PAGE_SIZE;                                          // 440
check('the harness really straddles a page boundary (gap is not empty)',
    gapStart < gapEnd, `${gapStart}..${gapEnd}`);
await sleep(200);
await scrollTo(gapStart);
let tiles = painted();
const inGap = tiles.filter((tile) => tile.index >= gapStart && tile.index < gapEnd);
check('scrolling into the tail page paints real tiles (no skeletons)',
    inGap.length > 0 && inGap.every((tile) => tile.uuid !== null),
    `skeletons: ${inGap.filter((tile) => !tile.uuid).map((tile) => tile.index).join(',')}`);

/* ---- 2. 缺口那一段：每一页只取一次（完整盖住的页别重取）---- */
await scrollTo(gapStart + 20);
await scrollTo(gapEnd - 5);
const wanted = offsets.filter((offset) => offset === TOTAL - PAGE_SIZE);
check('the page holding the tail offset is requested exactly once',
    wanted.length === 1, JSON.stringify(offsets));
check('no page offset repeats (a fully covered page is never refetched)',
    new Set(offsets).size === offsets.length, JSON.stringify(offsets));

/* ---- 3. 那一段的格子点得开详情，收藏一下不抛 ---- */
tiles = painted();
const target = tiles.find((tile) => tile.uuid !== null && tile.index >= gapStart);
check('a tile from the tail-page gap is clickable', Boolean(target), JSON.stringify(tiles));

const tileEl = doc.querySelector(`#grid .tile[data-index="${target.index}"]`);
tileEl.click();
await sleep(200);
check('clicking it opens the detail page',
    doc.getElementById('page-detail').classList.contains('active'));
check('the detail page shows that asset',
    doc.getElementById('detail-file').textContent === `p${target.index}.png`,
    doc.getElementById('detail-file').textContent);

// 定长模型里还有没取回来的空位（本来就是这样）：收藏那一下不能因为扫描空位炸掉
const st = window.albuswall.state;
const nullSlots = st.assets.filter((item) => item === null).length;
check('the model still has unloaded slots (that is the design)', nullSlots > 0, String(nullSlots));
doc.getElementById('detail-favorite').click();
await sleep(200);
check('favouriting from the detail page survives the null slots',
    doc.getElementById('detail-favorite').classList.contains('on'));

console.log();
console.log('fetch calls:', calls.length);
console.log(problems.length ? `PROBLEMS: ${problems.join(' | ')}` : 'ALL OK');
process.exit(problems.length ? 1 : 0);
