/*
 * run_gate.mjs —— 对外连接那一关的无浏览器冒烟：**外部设备**视角。
 *
 * run.mjs 测的是本机（回环免令牌，界面直接起来）；这一份把 `/api/auth/status`
 * 换成「要求令牌」，于是走的是另一条路：
 *
 *   node run_gate.mjs                 # 手输令牌：错了报错，对了进界面
 *   node run_gate.mjs --url-token     # 首屏带 ?token=…：直接进，地址栏抹掉令牌
 *
 * 两条都要过：一条是手机上手输令牌，一条是点开带令牌的链接。
 */

import {cpSync, mkdtempSync, readFileSync, writeFileSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {pathToFileURL} from 'node:url';

import {parseHTML, installGlobals} from './dom.mjs';

const USE_URL_TOKEN = process.argv.includes('--url-token');
const TOKEN = 'demo-token';
const ALBUM = {uuid: 'aaaaaaaa-0000-4000-8000-000000000001', title: 'All', description: 'every visible asset',
    cover: null, type: 0, scope: 'active', virtual: true, asset_count: 0};

const work = mkdtempSync(join(tmpdir(), 'albuswall-web-gate-'));
cpSync(new URL('../../../src/albuswall/web/static', import.meta.url), join(work, 'static'), {recursive: true});
writeFileSync(join(work, 'package.json'), '{"type": "module"}');
const APP_URL = pathToFileURL(join(work, 'static', 'js', 'app.js')).href;

const html = readFileSync(join(work, 'static', 'index.html'), 'utf8');
const doc = parseHTML(html);
installGlobals(doc);
if (USE_URL_TOKEN) {
    window.location.href = `http://127.0.0.1:8730/?token=${TOKEN}`;
}

const calls = [];
let paired = false;
const routes = {
    'GET /api/health': {status: 'ok', ui: 'web', version: '1.3.0'},
    'GET /api/albums': [ALBUM],
};
globalThis.fetch = async (path, init = {}) => {
    const method = (init.method || 'GET').toUpperCase();
    const clean = path.split('?')[0];
    calls.push(`${method} ${path}`);
    let status = 404;
    let body = {detail: 'stub: no route'};
    if (clean === '/api/auth/status') {
        status = 200;
        body = {local: false, trust_loopback: true, required: true, authenticated: paired};
    } else if (clean === '/api/auth/session' && method === 'POST') {
        const offered = JSON.parse(init.body || '{}').token;
        if (offered === TOKEN) { paired = true; status = 200; body = {ok: true}; }
        else { status = 401; body = {detail: 'wrong access token'}; }
    } else if (paired) {
        const hit = routes[`${method} ${clean}`];
        if (hit !== undefined) { status = 200; body = hit; }
        else if (/\/api\/albums\/[^/]+\/assets$/.test(clean)) {
            status = 200;
            body = {album_uuid: ALBUM.uuid, offset: 0, limit: 200, total: 0, items: []};
        }
    }
    return {ok: status < 400, status, statusText: 'stub', text: async () => JSON.stringify(body)};
};

process.on('unhandledRejection', (error) => {
    console.log('  [unhandled]', error && error.stack ? error.stack.split('\n').slice(0, 4).join(' | ') : error);
});
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
const problems = [];
function check(label, condition, extra = '') {
    if (condition) console.log('  ok  ', label);
    else { problems.push(label); console.log('  FAIL', label, extra); }
}

await import(APP_URL);
await sleep(80);

if (USE_URL_TOKEN) {
    check('the ?token= link pairs straight away', paired);
    check('no login screen is shown', doc.getElementById('login-backdrop').hidden === true);
    check('the interface started (album title in the bar)',
        doc.getElementById('tb-title').textContent === 'All', doc.getElementById('tb-title').textContent);
    check('the token is stripped from the address bar',
        !window.location.href.includes('token'), window.location.href);
} else {
    check('the login screen is shown to a remote device',
        doc.getElementById('login-backdrop').hidden === false);
    check('the interface has not started yet (no album loaded)',
        doc.getElementById('tb-title').textContent === 'Photos', doc.getElementById('tb-title').textContent);

    // 错误令牌 → 报错，停在登录页
    doc.getElementById('login-token').value = 'nope';
    doc.getElementById('login-form').dispatchEvent({type: 'submit', target: doc.getElementById('login-form')});
    await sleep(80);
    check('a wrong token is rejected', paired === false);
    check('an error line is shown', doc.getElementById('login-error').hidden === false
        && (doc.getElementById('login-error').textContent || '').length > 0);
    check('still on the login screen', doc.getElementById('login-backdrop').hidden === false);

    // 正确令牌 → 进界面
    doc.getElementById('login-token').value = TOKEN;
    doc.getElementById('login-form').dispatchEvent({type: 'submit', target: doc.getElementById('login-form')});
    await sleep(120);
    check('the right token pairs', paired === true);
    check('the login screen closes', doc.getElementById('login-backdrop').hidden === true);
    check('the interface starts after pairing',
        doc.getElementById('tb-title').textContent === 'All', doc.getElementById('tb-title').textContent);
}

console.log();
console.log(`fetch calls: ${calls.join(' | ')}`);
console.log(problems.length ? `PROBLEMS: ${problems.join(' | ')}` : 'ALL OK');
process.exit(problems.length ? 1 : 0);
