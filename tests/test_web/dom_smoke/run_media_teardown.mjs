/*
 * run_media_teardown.mjs —— 详情页切走之后，**上一个视频不许继续下**。
 *
 * 现场（2026-12-25 20:22–20:26 的 access log）：用户一次只看得到一个视频，
 * 但服务端同时开着 5 条 `/media` 流，最长一条 **181 s**（140 MB 的 .MOV）。
 * 根因在详情页：它只 `clear(mediaFit)`（`replaceChildren()`）就把 `<video>`
 * 从 DOM 上摘了 —— 摘下来的 `<video>` 在浏览器里还活着，要等 GC 才拆 media
 * pipeline，在那之前照样按 Range 把原文件往本地拉。原文件走的是唯一那条 tunnel，
 * 于是「翻到下一张也卡」。
 *
 * 这里钉四件事：
 *
 *   1. 切到下一张（导航栏 / 翻页）之后，上一张那个 `<video>` 被 pause 过、
 *      `src` 被抽掉、`load()` 被调过 —— 三者齐了浏览器才会当场停下载；
 *   2. 切走之后画面区里只剩新资产的那个元素（旧元素真的摘掉了，不是叠在上面）；
 *   3. 关掉详情页同样掐断（视频不会因为浏览器收起页面就停）；
 *   4. 切走之后上一张迟到的 `error` 事件不会把现在这张的画面区铲成占位图。
 *
 * 跑法：`node tests/test_web/dom_smoke/run_media_teardown.mjs`
 * （`tests/test_web/test_web.py` 里那条 pytest 用例代为调用，找不到 node 就跳过）。
 */

import {cpSync, mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';

import {parseHTML, installGlobals} from './dom.mjs';

const work = mkdtempSync(join(tmpdir(), 'albuswall-web-media-'));
cpSync(new URL('../../../src/albuswall/web/static', import.meta.url), join(work, 'static'), {recursive: true});
writeFileSync(join(work, 'package.json'), '{"type": "module"}');
const APP_URL = pathToFileURL(join(work, 'static', 'js', 'app.js')).href;

const doc = parseHTML(readFileSync(join(work, 'static', 'index.html'), 'utf8'));
installGlobals(doc);

/* ------------------------------ fixtures ------------------------------ */
const ALBUM_ALL = {uuid: '00000000-0000-0000-0000-000000000001', title: 'All',
    description: 'every visible asset', cover: null, type: 2, scope: 'active', virtual: true};

const VIDEO_A = {
    uuid: '33333333-0000-4000-8000-000000000003',
    original_name: 'clip.mov', file_path: 'x/clip.mov', mime_type: 'video/quicktime',
    file_size: 140 * 1024 * 1024, width: 1920, height: 1080,
    is_favorite: false, is_deleted: false,
};
const IMAGE_B = {
    uuid: '44444444-0000-4000-8000-000000000004',
    original_name: 'next.png', file_path: 'x/next.png', mime_type: 'image/png',
    file_size: 2048, width: 800, height: 600,
    is_favorite: false, is_deleted: false,
};
const LIBRARY = [VIDEO_A, IMAGE_B];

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
        const limit = Number(payload.limit) || 200;
        const offset = Number(payload.offset) || 0;
        queries.push({offset, limit});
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
    } else if (/\/media$/.test(clean) || /\/thumbnail$/.test(clean) || /\/preview$/.test(clean)) {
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

await import(APP_URL);
await sleep(200);

const stage = () => doc.getElementById('media-stage');
const videoIn = () => stage().querySelector('video');
const imgIn = () => stage().querySelector('img');

/* ---- 打开那个视频 ---------------------------------------------------- */
doc.querySelectorAll('#grid .tile')[0].click();
await sleep(200);

const firstVideo = videoIn();
check('打开视频：画面区挂的是 <video>', Boolean(firstVideo),
    stage().children?.map?.((n) => n.tagName).join(',') || '(none)');
check('视频的 src 指向 /media',
    (firstVideo?.src || '') === `/api/assets/${VIDEO_A.uuid}/media`, firstVideo?.src);
// 浏览器里 autoplay 会让它开始拉原文件：假 DOM 里手动补一下这一拍
firstVideo.play();
check('视频正在播（在拉原文件）', firstVideo.paused === false);

/* ---- 切到下一张图 ---------------------------------------------------- */
doc.querySelectorAll('#detail-nav .nav-item')[1].click();
await sleep(200);

check('切走之后：上一张的视频被 pause 了', firstVideo.paused === true);
check('切走之后：上一张的视频 src 被抽掉了', (firstVideo.src || '') === '', firstVideo.src);
check('切走之后：上一张的视频 load() 被调过（当场停下载的那一步）',
    firstVideo.loadCount >= 1, String(firstVideo.loadCount));
check('切走之后：画面区里只剩新资产的那个 <img>',
    videoIn() === null && Boolean(imgIn()), String(Boolean(videoIn())));
check('切走之后：旧视频真的从画面上摘掉了', firstVideo.parentNode === null);

/* ---- 上一张迟到的 error 不许铲掉现在这张 ----------------------------- */
firstVideo.dispatchEvent({type: 'error'});
await sleep(60);
check('上一张迟到的 error 不会把画面区替换成占位图',
    Boolean(imgIn()) && stage().querySelector('.placeholder') === null,
    stage().querySelector('.placeholder') ? 'placeholder rendered' : 'ok');

/* ---- 切回视频，再关掉详情页 ------------------------------------------ */
doc.querySelectorAll('#detail-nav .nav-item')[0].click();
await sleep(200);
const secondVideo = videoIn();
check('切回视频：又挂上一个 <video>', Boolean(secondVideo));
secondVideo.play();

doc.querySelector('#page-detail .detail-back')?.click();
await sleep(200);
if (secondVideo.paused !== true || (secondVideo.src || '') !== '' || secondVideo.loadCount < 1) {
    // 返回按钮的 id / class 变了就退回键盘（Esc 也能关）
    doc.documentElement.dispatchEvent({type: 'keydown', key: 'Escape', target: doc.body});
    await sleep(200);
}

check('关掉详情页：视频被 pause 了', secondVideo.paused === true);
check('关掉详情页：视频 src 被抽掉 + load() 调过',
    (secondVideo.src || '') === '' && secondVideo.loadCount >= 1,
    `${secondVideo.src} / ${secondVideo.loadCount}`);
check('关掉详情页：画面区清空了', stage().querySelector('video') === null);

check('nothing threw along the way', !problems.length, problems.join(' | '));

console.log(problems.length ? 'FAILED' : 'ALL OK');
process.exit(problems.length ? 1 : 0);
