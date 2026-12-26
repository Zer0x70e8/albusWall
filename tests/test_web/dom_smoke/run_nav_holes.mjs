/*
 * run_nav_holes.mjs —— 详情页导航栏的**稀疏数组空位**冒烟。
 *
 * 那一句浏览器报错：
 *     TypeError: Cannot read properties of null (reading 'uuid')
 *       at renderNavigation (views/detail.js)
 *
 * 根因：`state.assets` 是**定长稀疏数组**（下标 = 集合顺序，还没取回来的格子是
 * `null`）。详情页导航栏按 `slice(下标 - RADIUS, 下标 + RADIUS + 1)` 取窗口，窗口
 * 一旦跨出已加载的那一页，里面就是 `null` —— 再 `asset.uuid` 就炸了。大库里
 * 必然发生：一页 60 张、缩略图是尾页那 60 张，点开尾页**最前面**那几张时左边
 * 12 格全没加载。
 *
 * 这里钉三件事：
 *
 *   1. 打开一个"左边 12 格都还没加载"的资产，**不抛**（详情页照常画出来）；
 *   2. 导航栏只摆**到手的**资产（不再把 null 塞进 items）；
 *   3. 窗口有洞时向服务要周围那一段（`navigation.scope`），要回来之后导航栏真的有
 *      25 格 —— 而不是卡在三格兜底上（`ensureNavWindow` 原来拿数组**长度**跟
 *      total 比，稀疏数组长度恒等于 total，于是它永远不出发）。
 *
 * 跑法：`node tests/test_web/dom_smoke/run_nav_holes.mjs`（`tests/test_web/test_web.py`
 * 里有一条 pytest 用例代为调用，找不到 node 就跳过）。
 */

import {cpSync, mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';

import {parseHTML, installGlobals} from './dom.mjs';

const work = mkdtempSync(join(tmpdir(), 'albuswall-web-navholes-'));
cpSync(new URL('../../../src/albuswall/web/static', import.meta.url), join(work, 'static'), {recursive: true});
writeFileSync(join(work, 'package.json'), '{"type": "module"}');
const APP_URL = pathToFileURL(join(work, 'static', 'js', 'app.js')).href;

const doc = parseHTML(readFileSync(join(work, 'static', 'index.html'), 'utf8'));
installGlobals(doc);

/* ------------------------------ fixtures ------------------------------ */
const PAGE_SIZE = 60;
const TOTAL = 500;
const ALBUM_ALL = {uuid: '00000000-0000-0000-0000-000000000001', title: 'All',
    description: 'every visible asset', cover: null, type: 2, scope: 'active', virtual: true};

const makeAsset = (index) => ({
    uuid: `00000000-0000-4000-8000-${String(index).padStart(12, '0')}`,
    original_name: `p${index}.png`, file_path: `x/p${index}.png`, mime_type: 'image/png',
    file_size: 1024, width: 800, height: 600, is_favorite: false, is_deleted: false,
});
const LIBRARY = Array.from({length: TOTAL}, (_, index) => makeAsset(index));

const queries = [];
globalThis.fetch = async (path, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const clean = path.split('?')[0];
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
        // 相邻那一页（420..479）故意**慢**：真库上一条查询好几秒，于是「挪光标 →
        // 马上回车」时那一页还没回来，窗口里的洞是真实存在的（不是构造出来的）。
        const slowOffset = Number(payload.offset) || 0;
        if (!payload.tail && slowOffset === 420 && Number(payload.limit) === 60) {
            await sleep(4000);
        }
        const limit = Number(payload.limit) || 200;
        let offset = Number(payload.offset) || 0;
        if (payload.tail) offset = Math.max(LIBRARY.length - limit, 0);
        queries.push({offset, limit, expr: payload.expr || ''});
        status = 200;
        body = {expr: payload.expr || '', order: 'taken_at_asc', offset, limit,
            total: LIBRARY.length, items: LIBRARY.slice(offset, offset + limit)};
    } else if (method === 'GET' && /^\/api\/assets\/[^/]+$/.test(clean)) {
        const uuid = clean.split('/').pop();
        const asset = LIBRARY.find((item) => item.uuid === uuid) || LIBRARY[0];
        const index = LIBRARY.indexOf(asset);
        body = {asset, tags: [], albums: [], navigation: {
            scope: `in:${ALBUM_ALL.uuid} order:taken_at_asc`, album: ALBUM_ALL.uuid,
            previous: index > 0 ? LIBRARY[index - 1].uuid : null,
            next: index < LIBRARY.length - 1 ? LIBRARY[index + 1].uuid : null,
            index: index + 1, total: LIBRARY.length}};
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
process.on('unhandledRejection', (error) => {
    problems.push('unhandledRejection');
    console.log('  FAIL unhandledRejection:', (error && error.message) || error);
});

const key = (name) => doc.documentElement.dispatchEvent({type: 'keydown', key: name, target: doc.body});

await import(APP_URL);
await sleep(200);

check('the tail page is the only thing loaded at boot',
    queries.length > 0 && queries[0].offset === TOTAL - PAGE_SIZE,
    JSON.stringify(queries.slice(0, 2)));

/* 光标默认在最后一格（499）。往回挪到 445 —— 尾页是 440..499，于是 445 左边那
 * 12 格（433..439）全都还没加载：这正是浏览器炸那一句的位置。 */
for (let step = 0; step < 54; step += 1) key('ArrowLeft');
await sleep(60);
key('Enter');
await sleep(400);

check('opening an asset whose left neighbours are not loaded does not throw',
    !problems.length, problems.join(' | '));
check('the detail page shows that asset',
    (doc.getElementById('detail-file').textContent || '') === 'p445.png',
    doc.getElementById('detail-file').textContent);
check('the position comes from the service navigation',
    /^446 \/ 500$/.test(doc.getElementById('detail-index').textContent || ''),
    doc.getElementById('detail-index').textContent);

/* 窗口有洞 → 必须向服务要（445 号资产 = 0 基下标 445，起点 445-12 = 433，25 格）。 */
const navQuery = queries.find((q) => q.offset === 433 && q.limit === 25);
check('a window query goes out for the neighbours that were never loaded',
    Boolean(navQuery), JSON.stringify(queries.slice(-3)));
await sleep(200);
const navItems = doc.querySelectorAll('#detail-nav .nav-item').length;
check('the navigation bar fills up once the window arrives (not stuck on 3)',
    navItems === 25, String(navItems));
check('nothing threw along the way', !problems.length, problems.join(' | '));

console.log(problems.length ? 'FAILED' : 'ALL OK');
process.exit(problems.length ? 1 : 0);
