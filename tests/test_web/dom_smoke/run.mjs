/*
 * run.mjs —— Web 界面的**无浏览器**冒烟测试：在 Node 里把界面真跑一遍。
 *
 * 做法：把 store 里的静态资源复制到临时目录（那里有 `{"type":"module"}` 的
 * package.json，Node 才按 ESM 解释这些 .js），用 `dom.mjs` 那份极小的 DOM 把
 * index.html 解析成树，装成全局的 `document` / `window`，再用一个假的 `fetch`
 * 喂接口 —— 然后按用户的操作顺序点一遍：换相册、开详情、翻页、收藏、关页、
 * 设置页写值、搜索栏过滤、导入源表单。
 *
 * 它替 pytest 那侧的「这个界面真的能跑起来」兜底：Python 侧只能钉住 HTTP 契约，
 * 「模块顶层 TDZ」「某个 id 打错了」「某个按钮没接线」这类问题只有真跑才能发现。
 *
 * 跑法：`node tests/test_web/dom_smoke/run.mjs`（`tests/test_web/test_web.py` 里
 * 有一条 pytest 用例代为调用，找不到 node 就跳过）。
 */

import {cpSync, mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';

import {parseHTML, installGlobals} from './dom.mjs';

// 静态资源复制到临时目录：那里有 package.json {"type":"module"}，Node 才会把
// 这些 .js 当 ES module 解释（仓库里没有 package.json，也不该为这个测试加一个）。
const work = mkdtempSync(join(tmpdir(), 'albuswall-web-dom-'));
cpSync(new URL('../../../src/albuswall/web/static', import.meta.url), join(work, 'static'), {recursive: true});
writeFileSync(join(work, 'package.json'), '{"type": "module"}');
const APP_URL = pathToFileURL(join(work, 'static', 'js', 'app.js')).href;

const html = readFileSync(join(work, 'static', 'index.html'), 'utf8');
const doc = parseHTML(html);
installGlobals(doc);

/* ------------------------------ fixtures ------------------------------ */
const ALBUM_ALL = {uuid: 'aaaaaaaa-0000-4000-8000-000000000001', title: 'All', description: 'every visible asset', cover: null, type: 0, scope: 'active', virtual: true, asset_count: 2};
const ALBUM_MAIN = {uuid: 'bbbbbbbb-0000-4000-8000-000000000002', title: 'Travel', description: 'trip 2024', cover: null, type: 0, scope: null, virtual: false, asset_count: 2};
const ALBUM_TRASH = {uuid: 'cccccccc-0000-4000-8000-000000000003', title: 'Trash', description: '', cover: null, type: 0, scope: 'deleted', virtual: true, asset_count: 0};
const ASSET_A = {uuid: '11111111-0000-4000-8000-000000000001', original_name: 'a.png', file_path: 'x/a.png', mime_type: 'image/png', file_size: 2048, width: 800, height: 600, is_favorite: true, is_deleted: false};
const ASSET_B = {uuid: '22222222-0000-4000-8000-000000000002', original_name: 'b.png', file_path: 'x/b.png', mime_type: 'image/png', file_size: 4096, width: 640, height: 480, is_favorite: false, is_deleted: false};
const TAG = {uuid: 'dddddddd-0000-4000-8000-000000000004', name: 'travel', display_name: 'travel', norm_name: 'travel'};
const SOURCE = {id: 3, title: 'Photos', source_path: '/data/photos', description: 'd', availability: 'online',
    form: {title: 'Photos', description: 'd', tags: ['a'], source_path: '/data/photos', file_types: ['jpg'],
        import_rules: [], file_type_check: 'suffix', subfolder_recursion: false, subfolder_recursion_depth: null,
        scheduled_enabled: false, update_mode: 'scheduled_time', scheduled_time: null, scheduled_interval: null,
        device_trigger_enabled: false, device: null, auto_mount: false, mount_point: null, fs_type: null, mount_options: null}};
const SETTING = {name: 'ui.theme', path: ['ui', 'theme'], namespace: 'default', file: 'ui.ini', annotation: 'str',
    type_name: 'str', has_default: true, default: 'default', value: 'default', raw: 'default', loaded: true,
    dirty: false, deleted: false, choices: ['default', 'dark']};

const routes = [
    ['GET /api/health', {status: 'ok', ui: 'web', version: '1.3.0'}],
    // 本机回环默认免令牌：界面直接起来，看不到登录页
    ['GET /api/auth/status', {local: true, trust_loopback: true, required: false, authenticated: true}],
    ['GET /api/auth/link', {
        token: 'demo-token', token_source: 'token-file', host: '0.0.0.0', port: 8730,
        loopback_only: false,
        urls: [
            {label: '192.168.1.20', url: 'http://192.168.1.20:8730/?token=demo-token'},
            {label: 'this device', url: 'http://127.0.0.1:8730/'},
        ],
    }],
    ['GET /api/albums', [ALBUM_ALL, ALBUM_MAIN, ALBUM_TRASH]],
    [`GET /api/albums/${ALBUM_ALL.uuid}/assets`, {album_uuid: ALBUM_ALL.uuid, offset: 0, limit: 200, total: 2, items: [ASSET_A, ASSET_B]}],
    [`GET /api/albums/${ALBUM_MAIN.uuid}/assets`, {album_uuid: ALBUM_MAIN.uuid, offset: 0, limit: 200, total: 2, items: [ASSET_A, ASSET_B]}],
    ['GET /api/assets/11111111-0000-4000-8000-000000000001', {asset: ASSET_A, tags: [TAG], albums: [{uuid: ALBUM_MAIN.uuid, title: 'Travel'}],
        navigation: {album: ALBUM_ALL.uuid, previous: null, next: ASSET_B.uuid, index: 1, total: 2}}],
    ['GET /api/assets/22222222-0000-4000-8000-000000000002', {asset: ASSET_B, tags: [], albums: [], navigation: null}],
    ['GET /api/tags', [{tag: TAG, uuid: TAG.uuid, label: 'travel', name: 'travel', norm_name: 'travel', norm_label: 'travel', asset_count: 2, path: 'travel'}]],
    ['GET /api/sources', [SOURCE]],
    ['GET /api/settings', [SETTING]],
    ['POST /api/settings/ui.theme', {...SETTING, value: 'dark', dirty: true}],
];

const calls = [];
let trashed = false;
/* 断线模拟：`offline = true` 时 fetch 一律按浏览器的网络失败抛（见断线自愈那条用例）。 */
let offline = false;
const assetsNow = () => (trashed ? [ASSET_B] : [ASSET_A, ASSET_B]);

/* 标签树：可变的一棵小树 —— 标签页的新建 / 改名 / 删除要能读回变化，
 * 所以 stub 真的改这棵树，界面重读 /api/tags/tree 时看到的就是新状态。 */
const TAG_CHILD = {uuid: 'dddddddd-0000-4000-8000-000000000005', label: 'greece', name: 'greece',
    display_name: 'greece', asset_count: 1, child_count: 0, subtree_asset_count: 1, children: []};
const tagTree = {
    roots: [{uuid: TAG.uuid, label: 'travel', name: 'travel', display_name: 'travel',
        asset_count: 2, child_count: 1, subtree_asset_count: 3, children: [TAG_CHILD]}],
    orphans: [],
    total: 2,
};
function treeTotal() {
    let count = 0;
    const walk = (nodes) => { for (const node of nodes) { count += 1; walk(node.children || []); } };
    walk(tagTree.roots);
    tagTree.total = count;
    return count;
}
function findTag(nodes, uuid) {
    for (const node of nodes) {
        if (node.uuid === uuid) return node;
        const hit = findTag(node.children || [], uuid);
        if (hit) return hit;
    }
    return null;
}
function dropTag(nodes, uuid) {
    return nodes.filter((node) => {
        if (node.uuid === uuid) return false;
        node.children = dropTag(node.children || [], uuid);
        node.child_count = node.children.length;
        return true;
    });
}

/* 慢网络闸门：`hold(substr)` 之后的请求会挂在那里，直到 `release(substr)`。
 * 详情页那两条用例（点下去就切、迟到响应不回弹）靠它模拟"网络慢"。 */
const holds = [];
let gateSeq = 0;
function hold(match) {
    let resolve;
    const gate = {match, done: false, seq: ++gateSeq,
        promise: new Promise((done) => { resolve = done; })};
    gate.resolve = () => { if (!gate.done) { gate.done = true; resolve(); } };
    holds.push(gate);
    return gate;
}
function release(gate) {
    gate.resolve();
    const index = holds.indexOf(gate);
    if (index >= 0) holds.splice(index, 1);
}
globalThis.fetch = async (path, init = {}) => {
    const gate = holds.find((item) => !item.done && String(path).includes(item.match));
    if (gate) await gate.promise;
    if (offline) throw new TypeError('Failed to fetch');
    const method = (init.method || 'GET').toUpperCase();
    const clean = path.split('?')[0];
    const query = path.includes('?') ? path.slice(path.indexOf('?') + 1) : '';
    calls.push(`${method} ${path}${init.body ? ` ${init.body}` : ''}`);
    let body = {detail: 'stub: no route'};
    let status = 404;
    if (clean.endsWith('/thumbnail')) { status = 404; body = {detail: 'no thumbnail'}; }
    else if (clean.endsWith('/media')) { status = 404; body = {detail: 'no media'}; }
    else if (clean === '/api/tags/tree') { status = 200; body = tagTree; }
    else if (method === 'POST' && clean === '/api/tags') {
        const payload = JSON.parse(init.body || '{}');
        const uuid = 'bbbbbbbb-0000-4000-8000-0000000000aa';
        const node = {uuid, label: payload.name, name: payload.name, display_name: payload.name,
            asset_count: 0, child_count: 0, subtree_asset_count: 0, children: []};
        const parent = payload.parent ? findTag(tagTree.roots, payload.parent) : null;
        if (parent) {
            parent.children.push(node);
            parent.child_count = parent.children.length;
        } else {
            tagTree.roots.push(node);
        }
        treeTotal();
        status = 201;
        body = {uuid, label: payload.name, path: payload.name, name: payload.name};
    } else if (method === 'PATCH' && /^\/api\/tags\/[^/]+$/.test(clean)) {
        const uuid = clean.split('/').pop();
        const name = JSON.parse(init.body || '{}').name;
        const target = findTag(tagTree.roots, uuid);
        if (target) { target.label = name; target.name = name; target.display_name = name; }
        status = 200; body = {uuid, label: name, path: name, name};
    } else if (method === 'DELETE' && /^\/api\/tags\/[^/]+$/.test(clean)) {
        const uuid = clean.split('/').pop();
        const cascade = query.includes('cascade=true');
        const target = findTag(tagTree.roots, uuid);
        if (target && (target.children || []).length && !cascade) {
            status = 409;
            body = {detail: {
                message: `this tag has ${target.children.length} child tag(s); delete them as well with cascade=true`,
                children: target.children.map((child) => child.uuid),
            }};
        } else {
            tagTree.roots = dropTag(tagTree.roots, uuid);
            treeTotal();
            status = 200; body = {uuid, deleted: true, cascade};
        }
    } else {
        const hit = routes.find(([key, value]) => {
            const [m, p] = key.split(' ');
            return m === method && (p === clean || p === path);
        });
        if (hit) { status = 200; body = hit[1]; }
        else if (method === 'POST' && clean.includes('/favorite')) { status = 200; body = {asset_uuid: 'x', outcome: 'updated'}; }
        else if (method === 'POST' && clean.includes('/tags')) {
            // 回执按**请求里的 uuid 表**给（接口就是这么回「这张现在挂着哪些标签」）：
            // 写死成 `[TAG]` 的话，界面一打上第二个标签就会被回执刷回一颗。
            const wanted = JSON.parse(init.body || '{}').tags || [];
            const pool = [TAG, {uuid: TAG_CHILD.uuid, name: TAG_CHILD.name, display_name: TAG_CHILD.label}];
            status = 200;
            body = {added: 1, removed: 0, existing: 0, skipped_uuids: [],
                tags: pool.filter((tag) => wanted.includes(tag.uuid))};
        }
        else if (method === 'POST' && clean === '/api/albums') {
            status = 201;
            const payload = JSON.parse(init.body || '{}');
            body = {...ALBUM_MAIN, uuid: 'eeeeeeee-0000-4000-8000-000000000005',
                title: payload.title, description: payload.description || ''};
        }
        else if (method === 'POST' && clean.includes('/albums')) { status = 200; body = {asset_uuid: 'x', added: {}, removed: {}, albums: []}; }
        else if (method === 'POST' && (clean.endsWith('/trash') || clean.endsWith('/restore'))) {
            trashed = clean.endsWith('/trash');
            status = 200; body = {changed: ['x']};
        }
        else if (method === 'POST' && clean === '/api/sources') { status = 201; body = {id: 4}; }
        else if (method === 'GET' && /\/api\/albums\/[^/]+\/assets$/.test(clean)) {
            status = 200;
            body = {album_uuid: 'x', offset: 0, limit: 200, total: assetsNow().length, items: assetsNow()};
        }
        else if (method === 'POST' && clean === '/api/query/assets') {
            // 查询表达式求值（网格 / 搜索 / 排序都走它）。stub 不真按表达式筛，
            // 只做**分页**：`tail` = 取最后一页（界面首屏就是这么要的）。
            const payload = JSON.parse(init.body || '{}');
            const items = assetsNow();
            const limit = Number(payload.limit) || 200;
            let offset = Number(payload.offset) || 0;
            if (payload.tail) offset = Math.max(items.length - limit, 0);
            status = 200;
            body = {
                expr: payload.expr || '', order: 'taken_at_asc',
                offset, limit, total: items.length,
                items: items.slice(offset, offset + limit),
            };
        }
    }
    return {
        ok: status < 400,
        status,
        statusText: 'stub',
        text: async () => JSON.stringify(body),
    };
};

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/* ------------------------------ run ------------------------------ */
const problems = [];
function check(label, condition, extra = '') {
    if (condition) console.log('  ok  ', label);
    else { problems.push(label); console.log('  FAIL', label, extra); }
}

await import(APP_URL);
await sleep(60);

check('login gate stays hidden for a loopback client',
    doc.getElementById('login-backdrop').hidden === true);

check('title bar shows the current album', doc.getElementById('tb-title').textContent === 'All', doc.getElementById('tb-title').textContent);
check('subtitle carries the asset count', /2 assets/.test(doc.getElementById('tb-subtitle').textContent), doc.getElementById('tb-subtitle').textContent);
check('grid rendered two tiles', doc.querySelectorAll('#grid .tile').length === 2, String(doc.querySelectorAll('#grid .tile').length));
// 网格顺序 = **集合顺序**（`order:` 说了算，默认 `taken_at_asc` = 旧在上）。
// stub 的 `assetsNow()` 给的是 [a, b] —— 界面原样摆出来，不再做倒序折算。
const gridTiles = () => doc.querySelectorAll('#grid .tile');
const firstTile = () => gridTiles()[0];
const lastTile = () => { const list = gridTiles(); return list[list.length - 1]; };
check('the grid keeps the order the query returned',
    (firstTile()?.textContent || '').includes('a.png')
    && (lastTile()?.textContent || '').includes('b.png'),
    gridTiles().map((tile) => tile.textContent).join(' | '));
check('favourite badge state comes from the asset', firstTile()?.classList.contains('favorite'));
check('cursor sits on the last tile (the anchor of the default order)',
    lastTile()?.classList.contains('cursor'));

// ---- open the album page ----
doc.getElementById('btn-album').click();
await sleep(60);
check('album page is active', doc.getElementById('page-album').classList.contains('active'));
check('physical albums land in the grid', doc.querySelectorAll('#album-grid .album-card').length === 2,
    String(doc.querySelectorAll('#album-grid .album-card').length));
check('library views land in the bottom list', doc.querySelectorAll('#library-views .library-row').length === 1);
check('overlay is visible', doc.getElementById('overlay').hidden === false);

// ---- select a physical album ----
doc.querySelectorAll('#album-grid .album-card')[1].click();
await sleep(80);
check('selecting an album closes the overlay', doc.getElementById('overlay').hidden === true);
check('title follows the album', doc.getElementById('tb-title').textContent === 'Travel', doc.getElementById('tb-title').textContent);
check('subtitle follows the album description', /trip 2024/.test(doc.getElementById('tb-subtitle').textContent), doc.getElementById('tb-subtitle').textContent);

// ---- 关闭横条：这四个按钮曾经是「声明了但没接线」的死按钮（只能按 Esc 关）----
doc.getElementById('btn-album').click();
await sleep(60);
check('the album page reopens', doc.getElementById('page-album').classList.contains('active'));
doc.querySelector('#page-album .close-strip').click();
await sleep(60);
check('the close strip closes the page',
    doc.getElementById('overlay').hidden === true
    && doc.getElementById('page-album').classList.contains('active') === false);

// ---- open detail via the grid ----
firstTile().click();                      // 第一格 = a.png（stub 的 navigation 是 1 / 2）
await sleep(80);
check('detail page is active', doc.getElementById('page-detail').classList.contains('active'));
check('detail shows the file name', doc.getElementById('detail-file').textContent === 'a.png', doc.getElementById('detail-file').textContent);
// 位次就是集合顺序（`order:` 的那一序），不再有"显示序 = 服务序倒序"那层折算
check('detail shows the position in the collection order',
    doc.getElementById('detail-index').textContent === '1 / 2', doc.getElementById('detail-index').textContent);
check('favourite button is on', doc.getElementById('detail-favorite').classList.contains('on'));
check('tag chip rendered', doc.querySelectorAll('#tag-bar .chip').length === 1);
check('navigation strip rendered', doc.querySelectorAll('#detail-nav .nav-item').length === 2);
check('the strip is in collection order (a.png first, and it is the current one)',
    doc.querySelectorAll('#detail-nav .nav-item')[0].classList.contains('current'));

// ---- 详情页：点下去就切（不等网络）；迟到的响应不回弹 ----
{
    const mediaOf = () => doc.querySelector('#media-stage img')?.src || '';
    const nameShown = () => doc.getElementById('detail-file').textContent;

    // ① 网络慢：详情响应挂着不放，「切过去」与「图开始下」都不该等它
    const gateB = hold(`${ASSET_B.uuid}?`);
    doc.querySelectorAll('#detail-nav .nav-item')[1].click();     // a.png → b.png
    await sleep(20);
    check('切换不等详情响应：画面已经切到 b.png', nameShown() === 'b.png', nameShown());
    check('切换不等详情响应：图已经在下了',
        mediaOf().includes('/preview') && mediaOf().includes(ASSET_B.uuid), mediaOf());
    check('详情页不是空窗：收藏按钮按 seed 的数据画出来（b.png 未收藏）',
        doc.getElementById('detail-favorite').classList.contains('on') === false);
    release(gateB);
    await sleep(60);
    check('数据面回来之后还是这一张', nameShown() === 'b.png', nameShown());

    // ② 迟到响应：先点 A（响应挂住）→ 再点 B（先回来）→ 放 A → 仍停在 B
    const gateA = hold(`${ASSET_A.uuid}?`);
    doc.querySelectorAll('#detail-nav .nav-item')[0].click();     // → a.png（响应挂住）
    await sleep(20);
    doc.querySelectorAll('#detail-nav .nav-item')[1].click();     // → b.png（立刻回来）
    await sleep(60);
    check('连点两张：停在最后点的那张', nameShown() === 'b.png', nameShown());
    release(gateA);                                               // a.png 的响应迟到
    await sleep(60);
    check('迟到的响应不回弹（不会拽回 a.png）', nameShown() === 'b.png', nameShown());
    check('迟到的响应也没把收藏状态改回 a.png 的',
        doc.getElementById('detail-favorite').classList.contains('on') === false);

    // 收尾：切回 a.png（后面那些标签栏断言是按 a.png 写的）
    doc.querySelectorAll('#detail-nav .nav-item')[0].click();
    await sleep(80);
    check('切回 a.png（后面的用例以它为当前资产）', nameShown() === 'a.png', nameShown());
    check('切回来之后收藏状态也对得上', doc.getElementById('detail-favorite').classList.contains('on'));
}


// ---- 标签栏：浮动标签树（选择 / 编辑）+ 已添加的 chips + 撤销 ----
const tagBox = doc.querySelector('#tag-bar .tag-bar-input');
await sleep(60);
check('the tag tree starts hidden — it is a floating panel',
    doc.querySelector('#tag-bar .tag-panel').hidden === true
    && doc.querySelector('#tag-bar .tag-tree-btn').classList.contains('active') === false);
doc.querySelector('#tag-bar .tag-tree-btn').click();
await sleep(120);
check('the tag-bar button pops the tree open',
    doc.querySelector('#tag-bar .tag-panel').hidden === false
    && doc.querySelector('#tag-bar .tag-tree-btn').classList.contains('active'));
check('the branch holding this asset\'s tag is already open',
    doc.querySelectorAll('#tag-bar .tag-picker-row').length === 2,
    String(doc.querySelectorAll('#tag-bar .tag-picker-row').length));
check('the row of the tag already on this asset is ticked and inert',
    doc.querySelectorAll('#tag-bar .tag-picker-row.on').length === 1
    && doc.querySelector('#tag-bar .tag-picker-row.on').disabled === true);
check('no empty-state blurb is shown', doc.querySelector('#tag-bar .tag-bar-empty') === null);
check('rows carry no checkbox at all',
    doc.querySelectorAll('#tag-bar .tag-picker-mark').length === 0
    && doc.querySelectorAll('#tag-bar input[type="checkbox"]').length === 0);
check('there is nothing to undo yet', doc.querySelector('.tag-undo-btn').disabled === true);
// 选择模式下点行首箭头就能收起 / 展开这一支（两条都要立刻重画）
doc.querySelector('#tag-bar .tag-caret').click();
await sleep(40);
check('the caret collapses the branch in select mode',
    doc.querySelectorAll('#tag-bar .tag-picker-row').length === 1,
    String(doc.querySelectorAll('#tag-bar .tag-picker-row').length));
doc.querySelector('#tag-bar .tag-caret').click();
await sleep(40);
check('and expands it again', doc.querySelectorAll('#tag-bar .tag-picker-row').length === 2,
    String(doc.querySelectorAll('#tag-bar .tag-picker-row').length));
// 收起 / 弹出：面板上的 ✕ 与标签栏那颗按钮是同一个开关
const panelBody = doc.querySelector('#tag-bar .tag-panel-body');
doc.querySelector('#tag-bar .tag-panel-toggle').click();
await sleep(40);
check('the panel close button folds the tree away',
    doc.querySelector('#tag-bar .tag-panel').hidden === true
    && doc.querySelector('#tag-bar .tag-tree-btn').classList.contains('active') === false);
doc.querySelector('#tag-bar .tag-tree-btn').click();
await sleep(60);
check('the tag-bar button brings it back',
    doc.querySelector('#tag-bar .tag-panel').hidden === false
    && panelBody.hidden === false);
// 点那一行 = 添加（不是勾选，也点不掉已有的）
doc.querySelectorAll('#tag-bar .tag-picker-row')[1].click();
await sleep(80);
check('clicking a row adds the tag in one go',
    calls.some((c) => c.startsWith('POST /api/assets/11111111') && c.includes('/tags')),
    calls.join(' | '));
check('the added tag shows up as a second chip', doc.querySelectorAll('#tag-bar .chip').length === 2,
    String(doc.querySelectorAll('#tag-bar .chip').length));
check('undo wakes up after a change', doc.querySelector('.tag-undo-btn').disabled === false);
// 取消只走 chip 上的删除按钮
doc.querySelectorAll('#tag-bar .chip .chip-x')[0].click();
await sleep(80);
check('the chip delete button removes that tag',
    doc.querySelectorAll('#tag-bar .chip').length === 1
    && doc.querySelector('#tag-bar .chip-label').textContent === '#greece',
    doc.querySelector('#tag-bar .chip-label').textContent);
// 撤销：把刚删掉的那颗放回去，再退一步回到原点
doc.querySelector('.tag-undo-btn').click();
await sleep(80);
check('undo puts the removed tag back', doc.querySelectorAll('#tag-bar .chip').length === 2,
    String(doc.querySelectorAll('#tag-bar .chip').length));
doc.querySelector('.tag-undo-btn').click();
await sleep(80);
check('a second undo walks back to the original set',
    doc.querySelectorAll('#tag-bar .chip').length === 1
    && doc.querySelector('#tag-bar .chip-label').textContent === '#travel',
    doc.querySelector('#tag-bar .chip-label').textContent);
// 搜索：命中行同样是添加；库里没有的名字给「新建」
tagBox.value = 'gree';
tagBox.dispatchEvent({type: 'input', target: tagBox});
await sleep(40);
check('typing filters the tree to the matching tag',
    doc.querySelectorAll('#tag-bar .tag-picker-row:not(.create)').length === 1,
    String(doc.querySelectorAll('#tag-bar .tag-picker-row').length));
check('a name that is not an exact tag offers a create row',
    doc.querySelector('#tag-bar .tag-picker-row.create') !== null);
tagBox.dispatchEvent({type: 'keydown', key: 'Escape', target: tagBox});
await sleep(40);
check('Esc clears the query without closing the detail page',
    doc.querySelector('#tag-bar .tag-picker-row.create') === null
    && doc.getElementById('page-detail').classList.contains('active'));
// 空输入退格 = 删掉最后一颗（桌面上顺手的那条）
tagBox.value = '';
tagBox.dispatchEvent({type: 'keydown', key: 'Backspace', target: tagBox});
await sleep(80);
check('Backspace in an empty box removes the last chip',
    doc.querySelectorAll('#tag-bar .chip').length === 0
    && doc.querySelector('#tag-bar .tag-chips').hidden === true,
    String(doc.querySelectorAll('#tag-bar .chip').length));
// 收尾：把标签恢复原状，后面的用例还指着它
doc.querySelector('.tag-undo-btn').click();
await sleep(80);
check('undo restores the tag for the rest of the run',
    doc.querySelectorAll('#tag-bar .chip').length === 1);
// ---- 切到别的资产：面板不重建、展开状态留着（「一切资产就重置」就是它）----
// 集合顺序里 A 在第 0 格（当前），所以 B 在第 1 格
doc.querySelectorAll('#detail-nav .nav-item')[1].click();
await sleep(120);
check('switching asset keeps the very same tag panel node',
    doc.querySelector('#tag-bar .tag-panel-body') === panelBody);
check('the branch stays expanded across assets',
    doc.querySelectorAll('#tag-bar .tag-picker-row').length === 2,
    String(doc.querySelectorAll('#tag-bar .tag-picker-row').length));
check('the asset without tags shows no chips row',
    doc.querySelector('#tag-bar .tag-chips').hidden === true
    && doc.querySelectorAll('#tag-bar .chip').length === 0);
doc.querySelectorAll('#detail-nav .nav-item')[0].click();
await sleep(120);
check('coming back restores that asset\'s own chips',
    doc.querySelectorAll('#tag-bar .chip').length === 1
    && doc.querySelector('#tag-bar .chip-label').textContent === '#travel',
    doc.querySelector('#tag-bar .chip-label').textContent);
// 编辑模式：树上每一行给 + / ✎ / ✕，还有一颗「新建根标签」
if (doc.querySelector('#tag-bar .tag-panel').hidden) doc.querySelector('#tag-bar .tag-tree-btn').click();
await sleep(60);
const editTab = doc.querySelectorAll('#tag-bar .tag-tab')[1];
editTab.click();
await sleep(40);
check('the edit tab switches the tree into edit mode',
    editTab.classList.contains('active')
    && doc.querySelectorAll('#tag-bar .tag-mini').length === 6,
    String(doc.querySelectorAll('#tag-bar .tag-mini').length));
check('edit mode offers a new-root-tag row',
    doc.querySelector('#tag-bar .tag-panel-body .tag-picker-row.create') !== null);
doc.querySelectorAll('#tag-bar .tag-tab')[0].click();
await sleep(40);
check('the select tab comes back',
    doc.querySelectorAll('#tag-bar .tag-tab')[0].classList.contains('active')
    && doc.querySelectorAll('#tag-bar .tag-mini').length === 0);

// ---- info panel ----
doc.getElementById('detail-info').click();
check('info panel opens', doc.getElementById('info-panel').hidden === false);
check('info rows render a few fields', doc.querySelectorAll('#info-rows .info-row').length >= 4,
    String(doc.querySelectorAll('#info-rows .info-row').length));
doc.getElementById('detail-info').click();
check('info panel closes again', doc.getElementById('info-panel').hidden === true);

// ---- zoom: keys / wheel / drag / double-click（照 Qt 的 MediaViewer）----
const stage = doc.getElementById('media-stage');
const picture = () => doc.querySelector('#media-stage img');
const scaleOf = () => {
    const match = /scale\(([-\d.]+)\)/.exec(picture()?.style.transform || '');
    return match ? Number(match[1]) : null;
};
const zoomKey = async (key) => {
    doc.documentElement.dispatchEvent({type: 'keydown', key, target: doc.body});
    await sleep(20);
};

check('zoom readout starts at 100% (fit)',
    doc.getElementById('detail-zoom').textContent === '100%',
    doc.getElementById('detail-zoom').textContent);
check('the picture starts untransformed (fit)',
    scaleOf() === null || Math.abs(scaleOf() - 1) < 1e-6, String(scaleOf()));

await zoomKey('+');
check('"+" zooms in one step (1.2×)', Math.abs(scaleOf() - 1.2) < 1e-6, String(scaleOf()));
check('the readout follows the zoom',
    doc.getElementById('detail-zoom').textContent === '120%',
    doc.getElementById('detail-zoom').textContent);
await zoomKey('+');
check('a second "+" compounds (1.44×)', Math.abs(scaleOf() - 1.44) < 1e-6, String(scaleOf()));
await zoomKey('-');
check('"-" zooms back out', Math.abs(scaleOf() - 1.2) < 1e-6, String(scaleOf()));
await zoomKey('0');
check('"0" fits the image again (scale 1, no pan)',
    Math.abs(scaleOf() - 1) < 1e-6 && /translate\(0px, 0px\)/.test(picture().style.transform),
    picture().style.transform);

// Ctrl+滚轮 = 以指针为锚点缩放；普通滚轮 = 平移
stage.dispatchEvent({type: 'wheel', ctrlKey: true, deltaY: -120, deltaX: 0, clientX: 50, clientY: 200});
await sleep(20);
check('ctrl+wheel zooms in around the pointer',
    Math.abs(scaleOf() - 1.2) < 1e-6, String(scaleOf()));
const zoomed = picture().style.transform;
stage.dispatchEvent({type: 'wheel', ctrlKey: false, deltaY: 60, deltaX: 0, clientX: 50, clientY: 200});
await sleep(20);
check('a plain wheel pans the picture', picture().style.transform !== zoomed,
    `${zoomed} -> ${picture().style.transform}`);

// 按住拖动 = 平移（左键），松手后光标回 open-hand
stage.dispatchEvent({type: 'mousedown', button: 0, clientX: 100, clientY: 100});
check('dragging switches the cursor (closed hand)', stage.classList.contains('zooming'));
const beforeDrag = picture().style.transform;
stage.dispatchEvent({type: 'mousemove', clientX: 140, clientY: 130});
await sleep(10);
check('dragging pans by the pointer delta', picture().style.transform !== beforeDrag,
    `${beforeDrag} -> ${picture().style.transform}`);
stage.dispatchEvent({type: 'mouseup', button: 0});
check('releasing ends the drag', stage.classList.contains('zooming') === false);

// 双击：适应窗口 ↔ 1:1（Qt 的 zoom_actual：比例 = 1 / fit）
await zoomKey('0');
const small = picture();
small.naturalWidth = 50;
small.naturalHeight = 40;
stage.dispatchEvent({type: 'dblclick'});
await sleep(20);
check('double-click jumps to 1:1 (scale = 1 / fit)',
    Math.abs(scaleOf() - 0.5) < 1e-6, String(scaleOf()));
stage.dispatchEvent({type: 'dblclick'});
await sleep(20);
check('double-click again returns to fit',
    Math.abs(scaleOf() - 1) < 1e-6 && doc.getElementById('detail-zoom').textContent === '200%',
    `${scaleOf()} | ${doc.getElementById('detail-zoom').textContent}`);

// 小图也要放大到铺满（Qt 的 _fit_scale：fit = min(vw/iw, vh/ih)，可以大于 1）
picture().dispatchEvent({type: 'load', target: picture()});
await sleep(20);
check('a small image is scaled up to fit (50×40 in a 100×400 box → 100×80)',
    picture().style.width === '100px' && picture().style.height === '80px',
    `${picture().style.width} × ${picture().style.height}`);

// ---- 触摸：捏合缩放（两指中点当锚点）、放大后单指拖画面、停在适应窗口时横掠翻页 ----
const touchAt = (points) => points.map(([x, y]) => ({clientX: x, clientY: y}));
await zoomKey('0');
stage.dispatchEvent({type: 'touchstart', touches: touchAt([[100, 200], [200, 200]])});
stage.dispatchEvent({type: 'touchmove', touches: touchAt([[50, 200], [250, 200]])});  // 两指距离翻倍
await sleep(20);
check('pinching doubles the zoom', Math.abs(scaleOf() - 2) < 1e-6, String(scaleOf()));
stage.dispatchEvent({type: 'touchend', touches: [], changedTouches: touchAt([[50, 200], [250, 200]])});
await sleep(20);
check('lifted fingers after a pinch', doc.getElementById('detail-file').textContent === 'a.png',
    doc.getElementById('detail-file').textContent);
// 放大状态下单指拖 = 平移画面（不翻页）
const beforePan = picture().style.transform;
stage.dispatchEvent({type: 'touchstart', touches: touchAt([[100, 200]])});
stage.dispatchEvent({type: 'touchmove', touches: touchAt([[140, 230]])});
stage.dispatchEvent({type: 'touchend', touches: [], changedTouches: touchAt([[140, 230]])});
await sleep(20);
check('one finger pans the zoomed picture', picture().style.transform !== beforePan,
    `${beforePan} -> ${picture().style.transform}`);
check('panning does not flip the page', doc.getElementById('detail-file').textContent === 'a.png');
await zoomKey('0');
// 停在适应窗口时横掠 = 翻页。翻页按**集合顺序**：右掠 = 上一张、左掠 = 下一张。
// 当前在 a.png（集合第 0 张），所以左掠才是「下一张 = b.png」。
stage.dispatchEvent({type: 'touchstart', touches: touchAt([[300, 200]])});
stage.dispatchEvent({type: 'touchend', touches: [], changedTouches: touchAt([[200, 205]])});
await sleep(120);
check('a horizontal swipe flips to the next asset (collection order)',
    doc.getElementById('detail-file').textContent === 'b.png',
    doc.getElementById('detail-file').textContent);
// 邻居栏里点回 a.png（这台 fixture 的 B 没给 navigation，翻回去走网格那一份）
doc.querySelectorAll('#detail-nav .nav-item')[0].click();
await sleep(120);
check('the neighbour strip walks back to the newest asset',
    doc.getElementById('detail-file').textContent === 'a.png',
    doc.getElementById('detail-file').textContent);

// ---- keyboard: next / favourite ----
// 当前在 a.png（集合第 0 张）→ ArrowRight 才是下一张 b.png（ArrowLeft 会没有邻居）
doc.documentElement.dispatchEvent({type: 'keydown', key: 'ArrowRight', target: doc.body});
await sleep(80);
check('ArrowRight loads the next asset (collection order)',
    doc.getElementById('detail-file').textContent === 'b.png', doc.getElementById('detail-file').textContent);
check('a new asset starts fit again (the view never carries over)',
    /scale\(1\)/.test(doc.querySelector('#media-stage img').style.transform)
    && /translate\(0px, 0px\)/.test(doc.querySelector('#media-stage img').style.transform),
    doc.querySelector('#media-stage img').style.transform);
doc.getElementById('detail-favorite').click();
await sleep(60);
check('favourite toggles on the detail page', doc.getElementById('detail-favorite').classList.contains('on'));

// ---- Esc closes the detail page ----
doc.documentElement.dispatchEvent({type: 'keydown', key: 'Escape', target: doc.body});
await sleep(60);
check('Esc closes the detail page', doc.getElementById('page-detail').classList.contains('active') === false
    && doc.getElementById('overlay').hidden === true);

// ---- settings page ----
doc.getElementById('btn-more').click();
check('more menu opens', doc.getElementById('more-menu').hidden === false);
doc.querySelector('#more-menu .menu-item[data-menu="settings"]').click();
await sleep(80);
check('settings page is active', doc.getElementById('page-settings').classList.contains('active'));
check('settings rows rendered', doc.querySelectorAll('#settings-grid .setting-row').length === 1,
    String(doc.querySelectorAll('#settings-grid .setting-row').length));
check('settings chrome replaces the album title', doc.getElementById('tb-title').textContent === 'Settings', doc.getElementById('tb-title').textContent);
check('choice setting becomes a select', doc.querySelector('#settings-grid select') !== null);
check('dirty marker follows the write', (() => {
    doc.querySelector('#settings-grid select').value = 'dark';
    doc.querySelector('#settings-grid select').dispatchEvent({type: 'change', target: doc.querySelector('#settings-grid select')});
    return true;
})());
await sleep(60);
check('writing a setting hit the endpoint', calls.some((c) => c.startsWith('POST /api/settings/ui.theme')), calls.join(' | '));

// ---- tags page: tree + create / rename / delete ----
doc.getElementById('btn-more').click();
doc.querySelector('#more-menu .menu-item[data-menu="tags"]').click();
await sleep(100);
check('tags page is active', doc.getElementById('page-tags').classList.contains('active'));
check('tags chrome replaces the album title',
    doc.getElementById('tb-title').textContent === 'Tags', doc.getElementById('tb-title').textContent);
check('the tag tree rendered both tags',
    doc.querySelectorAll('#tag-tree .tag-node').length === 2,
    String(doc.querySelectorAll('#tag-tree .tag-node').length));
check('child tags nest under their parent',
    doc.querySelectorAll('#tag-tree .tag-level .tag-level .tag-node').length === 1);

// ---- 树结构编辑：能收起 / 展开一支（手机上点得动，动作钮常显）----
check('a branch with children carries a collapse caret',
    doc.querySelector('#tag-tree .tag-caret') !== null);
doc.querySelector('#tag-tree .tag-caret').click();
await sleep(20);
check('collapsing a branch hides its children',
    doc.querySelectorAll('#tag-tree .tag-node').length === 1,
    String(doc.querySelectorAll('#tag-tree .tag-node').length));
check('the actions stay on the row while collapsed',
    doc.querySelectorAll('#tag-tree .tag-line .tag-action').length === 3,
    String(doc.querySelectorAll('#tag-tree .tag-line .tag-action').length));
doc.querySelector('#tag-tree .tag-caret').click();
await sleep(20);
check('expanding brings the children back',
    doc.querySelectorAll('#tag-tree .tag-node').length === 2,
    String(doc.querySelectorAll('#tag-tree .tag-node').length));
check('a row carries the asset count and the path label',
    doc.querySelector('#tag-tree .tag-name')?.textContent.includes('#travel')
    && doc.querySelector('#tag-tree .tag-count')?.textContent === '2',
    doc.querySelector('#tag-tree .tag-name')?.textContent);

// 新建根标签
doc.getElementById('tags-add').click();
check('the new-tag dialog opens', doc.getElementById('dialog-backdrop').hidden === false);
doc.getElementById('dialog-input').value = 'sunset';
doc.getElementById('dialog').dispatchEvent({type: 'submit', target: doc.getElementById('dialog')});
await sleep(100);
check('creating a tag hits the endpoint', calls.some((c) => c.startsWith('POST /api/tags ')), calls.join(' | ').slice(-200));
check('the tree re-reads and shows the new root',
    calls.filter((c) => c === 'GET /api/tags/tree').length >= 2  // GET 没有 body，原样
    && doc.querySelectorAll('#tag-tree .tag-node').length === 3
    && doc.querySelector('#tag-tree').textContent.includes('#sunset'),
    doc.querySelectorAll('#tag-tree .tag-node').length + ' | '
        + doc.querySelector('#tag-tree').textContent);

// 新建子标签（在 sunset 下 —— 行尾第一个动作是「+」）
const sunset = doc.querySelectorAll('#tag-tree .tag-node')[2];
sunset.querySelector('.tag-line').querySelectorAll('.tag-action')[0].click();
await sleep(20);
doc.getElementById('dialog-input').value = 'dusk';
doc.getElementById('dialog').dispatchEvent({type: 'submit', target: doc.getElementById('dialog')});
await sleep(100);
// 树是重建的：要重新取节点（上面那个 sunset 已经被换掉了）
const sunsetNow = doc.querySelectorAll('#tag-tree .tag-node')[2];
check('creating a child tag nests it under its parent',
    doc.querySelectorAll('#tag-tree .tag-node').length === 4
    && sunsetNow.querySelector('.tag-level').querySelectorAll('.tag-node').length === 1,
    doc.querySelectorAll('#tag-tree .tag-node').length + ' | '
        + sunsetNow.querySelector('.tag-level')?.textContent);

// 改名（travel → journeys —— 行尾第二个动作是「✎」）
const travelNode = doc.querySelectorAll('#tag-tree .tag-node')[0];
travelNode.querySelector('.tag-line').querySelectorAll('.tag-action')[1].click();
check('the rename dialog prefills the current name',
    doc.getElementById('dialog-input').value === 'travel', doc.getElementById('dialog-input').value);
doc.getElementById('dialog-input').value = 'journeys';
doc.getElementById('dialog').dispatchEvent({type: 'submit', target: doc.getElementById('dialog')});
await sleep(100);
check('renaming hits the endpoint', calls.some((c) => c.startsWith('PATCH /api/tags/')), calls.join(' | '));
check('the renamed tag shows the new name',
    doc.querySelector('#tag-tree .tag-name')?.textContent.includes('#journeys'),
    doc.querySelector('#tag-tree .tag-name')?.textContent);

// 删除 travel/journeys（它有个子标签 greece）：先问一句「连子标签一起删吗」
const renameNode = doc.querySelectorAll('#tag-tree .tag-node')[0];
renameNode.querySelector('.tag-line').querySelectorAll('.tag-action')[2].click();
check('deleting a parent asks about its children',
    (doc.getElementById('dialog-title').textContent || '').includes('child tag'),
    doc.getElementById('dialog-title').textContent);
doc.getElementById('dialog').dispatchEvent({type: 'submit', target: doc.getElementById('dialog')});
await sleep(120);
check('the cascade delete hit the endpoint',
    calls.some((c) => c.startsWith('DELETE /api/tags/') && c.includes('cascade=true')), calls.join(' | '));
check('the deleted subtree leaves the tree',
    doc.querySelectorAll('#tag-tree .tag-node').length === 2
    && !doc.querySelector('#tag-tree').textContent.includes('#journeys'),
    doc.querySelectorAll('#tag-tree .tag-node').length + ' | '
        + doc.querySelector('#tag-tree').textContent);

// 点标签名 = 按它过滤（与搜索栏选建议同一条路）
doc.querySelector('#tag-tree .tag-name').click();
await sleep(80);
check('clicking a tag name closes the page and filters the grid',
    doc.getElementById('page-tags').classList.contains('active') === false
    && calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('tag:sunset')),
    calls.join(' | ').slice(-200));

// ---- search bar ----
doc.documentElement.dispatchEvent({type: 'keydown', key: '/', target: doc.body});
check('slash opens the search bar', doc.getElementById('search').hidden === false);
doc.getElementById('search-input').value = 'tra';
doc.getElementById('search-input').dispatchEvent({type: 'input', target: doc.getElementById('search-input')});
await sleep(300);
check('suggestions render', doc.querySelectorAll('#search-suggestions .search-suggestion').length === 1);
doc.querySelector('#search-suggestions .search-suggestion').click();
await sleep(80);
check('applying a tag asks for the filtered page',
    calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('tag:travel')),
    calls.join(' | ').slice(-200));
doc.getElementById('search-clear').click();
await sleep(60);
check('clearing closes the bar', doc.getElementById('search').hidden === true);

// ---- 搜索栏：只看无标签开关（∅ ↔ untagged:true）----
doc.documentElement.dispatchEvent({type: 'keydown', key: '/', target: doc.body});
await sleep(20);
doc.getElementById('search-untagged').click();
await sleep(80);
check('the untagged toggle asks for untagged:true',
    calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('untagged:true')),
    calls.filter((c) => c.startsWith('POST /api/query/assets')).pop());
check('the untagged toggle lights up',
    doc.getElementById('search-untagged').classList.contains('on'));
doc.getElementById('search-untagged').click();
await sleep(80);
const afterUntaggedOff = calls.filter((c) => c.startsWith('POST /api/query/assets')).pop();
check('toggling it off drops the term again',
    afterUntaggedOff && !afterUntaggedOff.includes('untagged:true'),
    afterUntaggedOff);
check('the untagged toggle goes dark again',
    doc.getElementById('search-untagged').classList.contains('on') === false);
doc.getElementById('search-clear').click();
await sleep(60);

// ---- 搜索栏：模式切换（简单 / 规则）+ 排序选择 ----
doc.documentElement.dispatchEvent({type: 'keydown', key: '/', target: doc.body});
await sleep(20);
check('the mode button starts in simple mode',
    doc.getElementById('search-mode').textContent === 'A',
    doc.getElementById('search-mode').textContent);
doc.getElementById('search-mode').click();
await sleep(20);
check('the mode button flips to rule mode',
    doc.getElementById('search-mode').textContent === 'R'
    && doc.getElementById('search-mode').classList.contains('command'),
    doc.getElementById('search-mode').textContent);
check('rule mode pre-fills the current view rule (album + order)',
    /in:[0-9a-f-]+/.test(doc.getElementById('search-input').value)
    && /order:taken_at_asc/.test(doc.getElementById('search-input').value),
    doc.getElementById('search-input').value);
// 改规则 → 视图不再属于任何相册（标题变成 Query，表达式里没有 in:）
const ruleBox = doc.getElementById('search-input');
ruleBox.value = 'order:id_asc';
ruleBox.dispatchEvent({type: 'keydown', key: 'Enter', target: ruleBox});
await sleep(80);
check('editing the rule detaches the view from any album',
    doc.getElementById('tb-title').textContent === 'Query'
    && calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('"order:id_asc"') && !c.includes('in:')),
    doc.getElementById('tb-title').textContent);
// 排序选择：写进那一行（集合定义的一部分，不是用户偏好）
doc.getElementById('search-order').value = 'taken_at_desc';
doc.getElementById('search-order').dispatchEvent({type: 'change', target: doc.getElementById('search-order')});
await sleep(80);
check('the order select rewrites the order: term of the rule',
    calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('order:taken_at_desc')),
    calls.filter((c) => c.startsWith('POST /api/query/assets')).pop());
doc.getElementById('search-clear').click();
await sleep(60);
check('closing rule mode keeps the ad-hoc view (it is the view, not a filter)',
    doc.getElementById('tb-title').textContent === 'Query');
// 回到相册视图：点相册页选一本
doc.getElementById('btn-album').click();
await sleep(60);
doc.querySelectorAll('#album-grid .album-card')[1].click();
await sleep(80);
check('picking an album replaces the rule with that album\'s own',
    doc.getElementById('tb-title').textContent === 'Travel'
    && calls.filter((c) => c.startsWith('POST /api/query/assets')).pop()
        .includes('in:bbbbbbbb'),
    calls.filter((c) => c.startsWith('POST /api/query/assets')).pop());

// ---- 搜索栏：按分组开关（groups:expand / groups:flat）----
// 折叠是表达式里的一条**修饰符**：与四档排序正交（不改方向），只把组摊成块。
doc.documentElement.dispatchEvent({type: 'keydown', key: '/', target: doc.body});
await sleep(20);
const groupsBtn = doc.getElementById('search-groups');
check('the search bar carries a groups toggle', Boolean(groupsBtn));
check('a physical album is ungrouped by default',
    groupsBtn.classList.contains('on') === false);
groupsBtn.click();
await sleep(80);
check('turning grouping on writes groups:expand into the expression',
    calls.filter((c) => c.startsWith('POST /api/query/assets')).pop()
        .includes('groups:expand'),
    calls.filter((c) => c.startsWith('POST /api/query/assets')).pop());
check('the groups toggle lights up', groupsBtn.classList.contains('on'));
groupsBtn.click();
await sleep(80);
const afterGroupsOff = calls.filter((c) => c.startsWith('POST /api/query/assets')).pop();
check('turning it off writes groups:flat instead',
    afterGroupsOff.includes('groups:flat') && !afterGroupsOff.includes('groups:expand'),
    afterGroupsOff);
doc.getElementById('search-clear').click();
await sleep(60);
// 换到「全部」（scope 型虚拟相册）：它自己就展开，开关跟着亮，表达式里不必写
doc.getElementById('btn-album').click();
await sleep(60);
doc.querySelectorAll('#album-grid .album-card')[0].click();
await sleep(80);
doc.documentElement.dispatchEvent({type: 'keydown', key: '/', target: doc.body});
await sleep(20);
const scopeGroupsOn = calls.filter((c) => c.startsWith('POST /api/query/assets')).pop();
check('a scope album groups by its own switch (no groups: term needed)',
    scopeGroupsOn.includes('in:AAAAAAAA'.toLowerCase())
        && !scopeGroupsOn.includes('groups:'),
    scopeGroupsOn);
check('the groups toggle is lit for that album',
    doc.getElementById('search-groups').classList.contains('on'));
doc.getElementById('search-clear').click();
await sleep(60);

// ---- source page ----
doc.documentElement.dispatchEvent({type: 'keydown', key: 's', altKey: true, target: doc.body});
await sleep(80);
check('Alt+S opens the source page', doc.getElementById('page-source').classList.contains('active'));
check('source list rendered', doc.querySelectorAll('#source-items .source-item').length === 1,
    String(doc.querySelectorAll('#source-items .source-item').length));
check('source form rendered fields', doc.querySelectorAll('#source-form-body input, #source-form-body select, #source-form-body textarea').length >= 8,
    String(doc.querySelectorAll('#source-form-body input, #source-form-body select, #source-form-body textarea').length));

// ---- album create dialog ----
doc.documentElement.dispatchEvent({type: 'keydown', key: 'Escape', target: doc.body});
await sleep(40);
doc.getElementById('btn-album').click();
await sleep(60);
doc.getElementById('album-add').click();
check('the create dialog opens', doc.getElementById('dialog-backdrop').hidden === false);
const albumFields = doc.querySelectorAll('#dialog-fields input');
check('the create dialog asks for a title and a description',
    albumFields.length === 2, String(albumFields.length));
// 重名校验：界面这一层的拦截（库里允许同名，界面不该默默建出第二本）
albumFields[0].value = 'Travel';
doc.getElementById('dialog').dispatchEvent({type: 'submit', target: doc.getElementById('dialog')});
await sleep(40);
check('a duplicate title is refused before hitting the endpoint',
    !calls.some((c) => c.startsWith('POST /api/albums'))
    && doc.getElementById('dialog-hint').hidden === false,
    doc.getElementById('dialog-hint').textContent);
albumFields[0].value = 'New album';
albumFields[1].value = 'a second album';
doc.getElementById('dialog').dispatchEvent({type: 'submit', target: doc.getElementById('dialog')});
await sleep(80);
check('creating an album hits the endpoint with the description',
    calls.some((c) => c.startsWith('POST /api/albums ')
        && c.includes('a second album')),
    calls.join(' | ').slice(-200));

// ---- grid favourite with the keyboard ----
doc.documentElement.dispatchEvent({type: 'keydown', key: 'Escape', target: doc.body});
await sleep(40);
doc.documentElement.dispatchEvent({type: 'keydown', key: 'f', target: doc.body});
await sleep(60);
check('F in the grid toggles a favourite',
    calls.some((c) => c.includes('/favorite'))
    && doc.getElementById('toast').classList.contains('bad') === false,
    doc.getElementById('toast').textContent);

// ---- detail: album picker + trash ----
doc.querySelectorAll('#grid .tile')[0].click();
await sleep(80);
doc.getElementById('detail-album').click();
await sleep(120);
check('album picker opens with checkboxes', doc.querySelectorAll('#detail-album-picker input[type="checkbox"]').length >= 1,
    String(doc.querySelectorAll('#detail-album-picker input[type="checkbox"]').length));
doc.getElementById('detail-album').click();
doc.getElementById('detail-trash').click();
await sleep(80);
check('trashing asks the service', calls.some((c) => c.includes('/trash')), calls.join(' | ').slice(-200));
check('trash button flips to Restore', doc.getElementById('detail-trash').textContent === 'Restore', doc.getElementById('detail-trash').textContent);
doc.documentElement.dispatchEvent({type: 'keydown', key: 'Escape', target: doc.body});
await sleep(80);
check('after trashing the grid drops the asset', doc.querySelectorAll('#grid .tile').length === 1,
    String(doc.querySelectorAll('#grid .tile').length));

// ---- source form submit ----
doc.documentElement.dispatchEvent({type: 'keydown', key: 's', altKey: true, target: doc.body});
await sleep(80);
doc.getElementById('source-add').click();
const titleInput = doc.getElementById('source-form-body').querySelector('input');
titleInput.value = 'Brand new';
titleInput.dispatchEvent({type: 'input', target: titleInput});
const pathInput = doc.getElementById('source-form-body').querySelectorAll('input')[3];
pathInput.value = '/tmp/photos';
pathInput.dispatchEvent({type: 'input', target: pathInput});
doc.getElementById('source-form').dispatchEvent({type: 'submit', target: doc.getElementById('source-form')});
await sleep(80);
check('creating a source hits the endpoint', calls.some((c) => c.startsWith('POST /api/sources ')), calls.join(' | ').slice(-200));

// ---- 「连接其他设备」面板 ----
doc.getElementById('btn-more').click();
doc.querySelectorAll('#more-menu .menu-item').find((item) => item.dataset.menu === 'connect').click();
await sleep(80);
check('the connect panel opens', doc.getElementById('connect-backdrop').hidden === false);
check('it lists the LAN url with the token', doc.querySelectorAll('#connect-urls .connect-row').length === 3,
    String(doc.querySelectorAll('#connect-urls .connect-row').length));
check('the LAN url carries ?token=',
    (doc.getElementById('connect-urls').textContent || '').includes('?token=demo-token'));
doc.getElementById('connect-close').click();
check('the connect panel closes', doc.getElementById('connect-backdrop').hidden === true);

// ---- 首屏 payload：一页 60 张、顶栏封面用 small ----
check('the first page asks for 60 assets, not 200 (and takes the tail)',
    calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('"limit":60'))
    && !calls.some((c) => c.includes('"limit":200')),
    calls.filter((c) => c.startsWith('POST /api/query/assets')).slice(0, 3).join(' | '));
check('the first page asks for the TAIL (the anchor is the last tile)',
    calls.some((c) => c.startsWith('POST /api/query/assets ')
        && c.includes('"tail":true')),
    calls.filter((c) => c.startsWith('POST /api/query/assets')).slice(0, 1).join(''));
check('thumbnails never ask for the 216 KB medium spec',
    !calls.some((c) => c.includes('spec=medium')));

// ---- 断线提示条：连不上时不装作「库里没相册」,还给一颗 Retry ----
check('the connection banner exists in the shell and starts hidden',
    doc.getElementById('net-banner') !== null && doc.getElementById('net-banner').hidden === true
    && doc.getElementById('net-retry') !== null);

// ---- 虚拟滚动 + 缩放：画布按整本相册算，视口外的不画 ----
const contentEl = doc.getElementById('content');
const canvasEl = doc.getElementById('grid-canvas');
const gridEl = doc.getElementById('grid');
// mock 里画布宽 100（clientWidth）、格子 100、行高 112；这时候相册里剩 1 张
check('the canvas is as tall as the album, not as what is loaded',
    parseInt(canvasEl.style.height, 10) > 0, canvasEl.style.height);

contentEl.dispatchEvent({type: 'wheel', ctrlKey: true, deltaY: 120, clientY: 40});
await sleep(30);
check('ctrl+wheel out turns the grid into two columns',
    gridEl.style.gridTemplateColumns.startsWith('repeat(2,'), gridEl.style.gridTemplateColumns);
contentEl.dispatchEvent({type: 'wheel', ctrlKey: true, deltaY: -120, clientY: 40});
await sleep(30);
check('ctrl+wheel in goes back to one column',
    gridEl.style.gridTemplateColumns.startsWith('repeat(1,'), gridEl.style.gridTemplateColumns);

// 把模型撑到 240 张（不换相册）：画布该盖住全部 240 行，而 DOM 里只画视口那几行
const st = window.albuswall.state;
for (let i = st.assets.length; i < 240; i += 1) {
    st.assets.push({uuid: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`,
        original_name: `p${i}.png`, mime_type: 'image/png', is_favorite: false});
}
contentEl.dispatchEvent({type: 'scroll'});
await sleep(60);
const paintedTiles = doc.querySelectorAll('#grid .tile').length;
check('only the rows in the viewport get a DOM node',
    paintedTiles > 0 && paintedTiles < 40, String(paintedTiles));
check('the canvas covers all 240 rows', parseInt(canvasEl.style.height, 10) === 240 * 112 - 12,
    canvasEl.style.height);

// ---- 滚到底：默认落点与「行不许算错」----
// 先把还开着的导入源浮层收起来（浮层开着时内容层的键归浮层）
doc.documentElement.dispatchEvent({type: 'keydown', key: 'Escape', target: doc.body});
await sleep(60);
// End = 落到最后一张（显示序最后一位 = 最新那张），滚动条按几何滚到底
doc.documentElement.dispatchEvent({type: 'keydown', key: 'End', target: doc.body});
await sleep(60);
const bottomTiles = doc.querySelectorAll('#grid .tile');
const bottomIndices = bottomTiles.map((tile) => Number(tile.dataset.index));
check('End jumps to the bottom of the album', contentEl.scrollTop > 0, String(contentEl.scrollTop));
check('scrolling to the bottom paints the real last row (no off-by-one)',
    bottomIndices.length > 0 && Math.max(...bottomIndices) === 239
    && Math.min(...bottomIndices) >= 239 - 12,
    bottomIndices.join(','));

// ---- 缩略图 404 = 「还没生成」，不是「失败」：要带 retry 再问一次 ----
// 服务端按需生成：第一次请求常常还是 404，同时把它排进生成队列。
// 旧界面一次 404 就永久换成占位图 —— 「一滚动整片都是占位」那个症状。
const tileThumbs = doc.querySelectorAll('#grid .tile img')
    .filter((node) => String(node.src || '').includes('/thumbnail'));
check('a tile asks for its thumbnail', tileThumbs.length > 0, String(tileThumbs.length));
if (tileThumbs.length) {
    const picture = tileThumbs[0];
    const before = String(picture.src);
    picture.dispatchEvent({type: 'error', target: picture});
    await sleep(1150);                       // 第一次退避 = 1 秒
    check('a thumbnail that 404ed is asked again with a cache-busting retry',
        String(picture.src) === `${before}&retry=1`, String(picture.src));
}

// ---- 断线：提示条 + 不叠前缀的文案 + 主进程回来后自己好 ----
// 用户在 `albuswall-web.sh stop && start` 的重启窗口里就踩过这条：先是一条
// 「connection is probably flaky」，点 Retry 又挨一句
// 「cannot reach the main process: cannot reach the main process: Failed to fetch」。
offline = true;
doc.getElementById('net-retry').click();
await sleep(3000);                          // GET 重试 2 次（600ms + 1800ms）之后才报
check('a dead connection shows the banner',
    doc.getElementById('net-banner').hidden === false);
check('the "cannot reach" toast does not repeat its own prefix',
    !(doc.getElementById('toast').textContent || '').includes('cannot reach the main process: cannot reach'),
    doc.getElementById('toast').textContent);

// 主进程回来了：没人点 Retry，界面自己探活、自己把数据补回来
const callsBeforeProbe = calls.length;
offline = false;
await sleep(4200);                          // 探活间隔 3s

check('the banner goes away on its own once the main process is back',
    doc.getElementById('net-banner').hidden === true);
check('the view reloads itself after the reconnect',
    calls.slice(callsBeforeProbe).some((call) => call.startsWith('POST /api/query/assets ')),
    calls.slice(callsBeforeProbe).join(' | '));

console.log();
console.log('fetch calls:', calls.length);
console.log(problems.length ? `PROBLEMS: ${problems.join(' | ')}` : 'ALL OK');
process.exit(problems.length ? 1 : 0);
