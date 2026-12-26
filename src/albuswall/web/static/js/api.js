/*
 * api.js —— Web 界面这一侧对 /api/* 的唯一入口。
 *
 * 与后端的分工：`/api/*` 由 albuswall.web.api 的各个域模块提供（一个域一个模块，
 * 口径与 CLI 的 <domain>.* 命令同源）。这里只把每个端点包成一个函数，不在界面
 * 代码里拼 URL —— 端点改名只改这一份。
 */

export class ApiError extends Error {
    constructor(status, detail) {
        // detail 平时是字符串（FastAPI 的 `detail`）；有的端点给的是对象
        // （例如删标签的 409：`{message, children}`），那种情况用 message 当文案，
        // 整个对象留在 `this.detail` 上给调用方取结构化信息。
        const text = detail && typeof detail === 'object'
            ? (detail.message ?? JSON.stringify(detail))
            : typeof detail === 'string' ? detail : JSON.stringify(detail);
        super(text);
        this.name = 'ApiError';
        this.status = status;
        this.detail = detail;
    }

    /** 面向用户的短文案（toast 用）。 */
    toString() {
        return this.message || `HTTP ${this.status}`;
    }
}

/** 401 时通知界面（令牌失效 / 没带）——由 app 挂一个「弹登录框」的处理。 */
let unauthorizedHandler = null;

export function onUnauthorized(handler) {
    unauthorizedHandler = handler;
}

/**
 * 连接状态（好 / 坏）——由 app 挂一个「断线提示条」的处理。
 *
 * 手机走 SSH 隧道过来，Wi-Fi 一抖动，连接会挂住很久（实测：丢包重传、cwnd 掉到
 * 1，一个 180KB 的响应能拖到几十秒）。所以每个请求都要有超时，超时后重试；
 * 重试完还是不通就报一次「断了」，界面据此把原因写在屏幕上，而不是一直空着。
 */
let connectionHandler = null;

export function onConnection(handler) {
    connectionHandler = handler;
}

function reportConnection(ok, detail) {
    if (connectionHandler) connectionHandler(ok, detail);
}

/** 一个请求最多等多久（毫秒）：隧道一挂，fetch 本身不会超时。 */
const REQUEST_TIMEOUT = 15000;
/** GET 的重试次数（写操作不重试：重发可能把事做两遍）。 */
const REQUEST_RETRIES = 2;
/** 重试前等多久（毫秒）。 */
const RETRY_BACKOFF = [600, 1800];
/** 这些状态码值得再试一次（网关 / 上游暂时性错误）。 */
const RETRIABLE_STATUS = new Set([502, 503, 504]);

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/**
 * 发一次请求，带超时；`GET` 失败（网络错误 / 超时 / 502·503·504）会重试。
 *
 * 不重试的情况一律立刻抛：4xx 是「你说的不对」，重试也是同一个答案。
 */
export async function request(method, path, body) {
    const attempts = method.toUpperCase() === 'GET' ? REQUEST_RETRIES + 1 : 1;
    let lastError = null;
    for (let attempt = 0; attempt < attempts; attempt += 1) {
        try {
            const result = await once(method, path, body);
            reportConnection(true);
            return result;
        } catch (error) {
            lastError = error;
            const retriable = error instanceof ApiError
                && (error.status === 0 || RETRIABLE_STATUS.has(error.status));
            if (!retriable) throw error;
            if (attempt + 1 >= attempts) {
                reportConnection(false, String(error));
                throw error;
            }
            await sleep(RETRY_BACKOFF[Math.min(attempt, RETRY_BACKOFF.length - 1)]);
        }
    }
    throw lastError;
}

async function once(method, path, body) {
    const init = {method, headers: {}};
    if (body !== undefined) {
        init.headers['Content-Type'] = 'application/json';
        init.body = JSON.stringify(body);
    }
    // 超时用 AbortController：fetch 自己没有超时，隧道挂住时它会一直等下去。
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT);
    init.signal = controller.signal;
    let response;
    try {
        response = await fetch(path, init);
    } catch (cause) {
        const aborted = cause && cause.name === 'AbortError';
        throw new ApiError(0, aborted
            ? `no answer in ${REQUEST_TIMEOUT / 1000}s`
            : `cannot reach the main process: ${cause.message}`);
    } finally {
        clearTimeout(timer);
    }
    const text = await response.text();
    let data = null;
    if (text) {
        try {
            data = JSON.parse(text);
        } catch {
            data = text;
        }
    }
    if (!response.ok) {
        const detail = (data && data.detail !== undefined) ? data.detail : response.statusText;
        // 401 = 令牌没带或不对。认证端点自己会答 401（登录框据此报错），不往上抛事件。
        if (response.status === 401 && unauthorizedHandler
                && !path.startsWith('/api/auth/')) {
            unauthorizedHandler();
        }
        throw new ApiError(response.status, detail);
    }
    return data;
}

export const get = (path) => request('GET', path);
export const post = (path, body) => request('POST', path, body ?? {});
export const patch = (path, body) => request('PATCH', path, body);
export const del = (path) => request('DELETE', path);

/* ============================================================================
 *  探活
 * ============================================================================ */
export const health = () => get('/api/health');

/* ============================================================================
 *  认证域（api/auth.py）—— 对外连接：令牌换 cookie、配对链接
 * ============================================================================ */
export const authStatus = () => get('/api/auth/status');
export const authSession = (token) => post('/api/auth/session', {token});
export const authLogout = () => post('/api/auth/logout');
export const authLink = () => get('/api/auth/link');

/* ============================================================================
 *  相册域（api/albums.py）
 * ============================================================================ */
export const listAlbums = () => get('/api/albums');
export const getAlbum = (uuid) => get(`/api/albums/${encodeURIComponent(uuid)}`);

/** 一页资产（相册路径；带 `tag` 时只留挂了这个标签（含子标签）的资产）。
 *  新的搜索 / 排序走下面的 `queryAssets` —— 相册视图也是它的一个表达式
 *  （`in:<相册 uuid>`），两条路最终是同一个求值。 */
export function albumAssets(uuid, {offset = 0, limit = 200, tag = null} = {}) {
    const query = new URLSearchParams({offset: String(offset), limit: String(limit)});
    if (tag) query.set('tag', tag);
    return get(`/api/albums/${encodeURIComponent(uuid)}/assets?${query}`);
}

/**
 * 查询表达式 → 一页资产（搜索 / 排序 / 相册视图都走它）。
 *
 * `expr` 是那一行字（语法见 docs/SEARCH_SYNTAX.md：`tag:` `tag.uuid:` `mime:`
 * `file:` `stem:` `ext:` `album:` `uuid:` `favorite:` `deleted:` `untagged:`
 * `hidden:true` `sort:` 与裸词，支持 `(` `)` `OR` `NOT` `-`）。
 * `tail: true` = 取**最后一页**（网格的默认落点在列表末尾，首屏一次请求就到）。
 * `cursor` = 上一页响应里的 `next_cursor`（给了就按它续读，`offset` 忽略；
 * 随机排序响应 `pagination: "offset"`，此时 cursor 为 null）。
 */
export function queryAssets(expr, {offset = 0, limit = 200, tail = false, cursor = ''} = {}) {
    return post('/api/query/assets', {expr, offset, limit, tail, cursor});
}

export const createAlbum = (title, description = '') => post('/api/albums', {title, description});
export const patchAlbum = (uuid, body) => patch(`/api/albums/${encodeURIComponent(uuid)}`, body);
export const deleteAlbum = (uuid) => del(`/api/albums/${encodeURIComponent(uuid)}`);

/* ============================================================================
 *  资产域（api/assets.py）
 * ============================================================================ */

/**
 * 详情页的一整份数据。
 *
 * `album` 是从哪个相册点进来的、`expr` 是当前的查询表达式（搜索栏那一行）——
 * 给了谁就按谁的集合定位"上一张 / 下一张"（`expr` 优先，它里面已经写了 `in:`）。
 */
export function getAsset(uuid, {album = null, expr = null} = {}) {
    const query = new URLSearchParams();
    if (expr) query.set('expr', expr);
    else if (album) query.set('album', album);
    const suffix = [...query].length ? `?${query}` : '';
    return get(`/api/assets/${encodeURIComponent(uuid)}${suffix}`);
}

export const setFavorite = (uuid, favorite) =>
    post(`/api/assets/${encodeURIComponent(uuid)}/favorite`, {favorite});
export const setHidden = (uuid, hidden) =>
    post(`/api/assets/${encodeURIComponent(uuid)}/hidden`, {hidden});
export const trashAsset = (uuid) =>
    post(`/api/assets/${encodeURIComponent(uuid)}/trash`);
export const restoreAsset = (uuid) =>
    post(`/api/assets/${encodeURIComponent(uuid)}/restore`);
export const setAssetTags = (uuid, tags) =>
    post(`/api/assets/${encodeURIComponent(uuid)}/tags`, {tags});
export const setAssetAlbums = (uuid, albums) =>
    post(`/api/assets/${encodeURIComponent(uuid)}/albums`, {albums});

/* ============================================================================
 *  标签域（api/tags.py）
 * ============================================================================ */
/** 按 `父/子` 路径建（或复用）一个标签，返回标签本体。 */
export const ensureTagPath = (path) => post('/api/tags', {path});

/** 在 `parent`（uuid 或 null = 根）下新建一个标签；同层重名是 400。 */
export const createTag = (name, parent = null) =>
    post('/api/tags', {name, parent});

/** 整棵标签树（根 + 子层 + 每层资产数 + 孤儿清单）。 */
export const tagTree = () => get('/api/tags/tree');

/** 改标签名。 */
export const renameTag = (uuid, name) =>
    patch(`/api/tags/${encodeURIComponent(uuid)}`, {name});

/**
 * 软删标签；有子标签时**不带** cascade 会拿到 409（detail 里有 children），
 * 界面据此问一句「连子标签一起删吗」再带 cascade 重发一次。
 */
export const deleteTag = (uuid, {cascade = false} = {}) =>
    del(`/api/tags/${encodeURIComponent(uuid)}${cascade ? '?cascade=true' : ''}`);

export function searchTags(query, album = null, limit = 20) {
    const params = new URLSearchParams({q: query, limit: String(limit)});
    if (album) params.set('album', album);
    return get(`/api/tags?${params}`);
}

/* ============================================================================
 *  导入源域（api/sources.py）
 * ============================================================================ */
export const listSources = () => get('/api/sources');
export const createSource = (form) => post('/api/sources', form);
export const patchSource = (id, form) => patch(`/api/sources/${id}`, form);
export const deleteSource = (id) => del(`/api/sources/${id}`);

/* ============================================================================
 *  设置域（api/settings.py）
 * ============================================================================ */
export const listSettings = () => get('/api/settings');
export const setSetting = (name, value) =>
    post(`/api/settings/${encodeURIComponent(name)}`, {value});
export const resetSetting = (name) =>
    del(`/api/settings/${encodeURIComponent(name)}`);
export const flushSettings = () => post('/api/settings/flush');

/* ============================================================================
 *  进程动作（api/app.py）
 * ============================================================================ */
export const quitApp = () => post('/api/app/quit');
