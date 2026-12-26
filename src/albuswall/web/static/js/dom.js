/*
 * dom.js —— DOM 与格式化的小工具（没有框架，也没有构建步骤）。
 *
 * 界面里的每个节点都由这里造：`el(tag, props, ...children)` 走 properties 而不是
 * 字符串拼接，所以文件名 / 标签名这类用户数据不会被当成 HTML 解析（XSS 免疫）。
 */

/* ============================================================================
 *  造节点
 * ============================================================================ */

/** 造一个元素。
 *
 * props 里的每一项按类型落位：
 *   - `class`   → className
 *   - `text`    → textContent
 *   - `style` / `dataset` → Object.assign
 *   - `onXxx`   → addEventListener('xxx', fn)
 *   - 其余：property 存在就写 property（value / checked / src …），
 *           否则写 attribute（aria-* / title / role …）。
 *   null / undefined / false 一律跳过 —— 便于写 `hidden: false` 这种条件属性。
 */
export function el(tag, props = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props ?? {})) {
        if (value === null || value === undefined || value === false) continue;
        if (key === 'class') node.className = value;
        else if (key === 'text') node.textContent = value;
        else if (key === 'style' && typeof value === 'object') Object.assign(node.style, value);
        else if (key === 'dataset' && typeof value === 'object') Object.assign(node.dataset, value);
        else if (key.startsWith('on') && typeof value === 'function') {
            node.addEventListener(key.slice(2).toLowerCase(), value);
        } else if (key in node) {
            node[key] = value;
        } else {
            node.setAttribute(key, value === true ? '' : String(value));
        }
    }
    appendChildren(node, children);
    return node;
}

/** 把 children 挂上去：数组会展开，字符串会变成文本节点，空值跳过。 */
export function appendChildren(node, children) {
    for (const child of children.flat(Infinity)) {
        if (child === null || child === undefined || child === false) continue;
        node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
}

/** 清空一个节点（保留节点本身：事件监听挂在它上面的场合不能换节点）。 */
export function clear(node) {
    node.replaceChildren();
    return node;
}

/** 造一个 `<img>`，`alt` 默认为空（界面上的图都是「内容」，不是「图像文字」）。 */
export function img(src, props = {}) {
    return el('img', {src, alt: '', loading: 'lazy', decoding: 'async', ...props});
}

/* ============================================================================
 *  格式化（与 Qt 元信息面板的字段规格一致）
 * ============================================================================ */

/** 像素尺寸：`1920` → `"1920 px"`（对应 `metadata_model.format_px`）。 */
export function fmtPx(value) {
    const number = Number.parseInt(value, 10);
    return Number.isFinite(number) && number > 0 ? `${number} px` : '';
}

/** 字节数 → 人类可读（`1536` → `"1.5 KB"`，对应 `format_size`）。 */
export function fmtSize(value) {
    let number = Number(value);
    if (!Number.isFinite(number) || number <= 0) return '';
    if (number < 1024) return `${Math.round(number)} B`;
    for (const unit of ['KB', 'MB', 'GB', 'TB']) {
        number /= 1024;
        if (number < 1024) return `${number.toFixed(1)} ${unit}`;
    }
    return `${number.toFixed(1)} PB`;
}

/** 时间串（服务层落库的 `YYYY-MM-DD HH:MM:SS`）→ 原样显示；空值给空串。 */
export function fmtTime(value) {
    if (!value) return '';
    return String(value).replace('T', ' ');
}

/** 布尔 → `"Yes"` / `"No"`（信息面板里比 `true` / `false` 好读）。 */
export function fmtBool(value) {
    return value ? 'Yes' : 'No';
}

/* ============================================================================
 *  URL
 * ============================================================================ */

/** 缩略图 URL（`spec` = small / medium / large）。 */
export function thumbUrl(uuid, spec = 'small') {
    return `/api/assets/${encodeURIComponent(uuid)}/thumbnail?spec=${spec}`;
}

/* ----------------------------------------------------------------------------
 *  缩略图：按需生成 → 退避重试（整片缩略图出不来的那个坑就修在这里）
 * ============================================================================
 *
 *  缩略图是**按需生成**的：第一次请求某张图，服务端常常还没有它（404），
 *  同时把这张排进生成队列（见 `web/api/assets.py::get_thumbnail`）。所以
 *  「404」不是失败，而是「还没好」—— 前端必须**再问几次**才看得到图。
 *
 *  旧实现每格只重试 2 次、间隔 1.5s（合计 ~4.5s），而且顶栏封面 / 相册封面 /
 *  详情页导航条**一次都不重试** —— 一次 404 就永久换成占位图。一整屏新图要
 *  排队渲染，4.5s 根本不够，表现就是「一打开/一滚动，整片格子都是占位图」。
 *
 *  这里给一份统一的退避：1 → 2 → 4 → 8 → 16 秒（合计 ~31s，够覆盖一屏的排队
 *  渲染），每次重试带上 `&retry=n` 绕开浏览器缓存里的那条 404。
 * -------------------------------------------------------------------------- */

/** 缩略图加载失败后的重试次数（1 + 2 + 4 + 8 + 16 秒，合计 ~31s）。 */
const THUMB_RETRY_LIMIT = 5;
/** 第一次重试前的等待（毫秒）；之后每次翻倍。 */
const THUMB_RETRY_DELAY = 1000;

/** 每个元素上那一份缩略图重试状态（同一个元素换了资产要先摘掉旧的）。 */
const _thumbState = new WeakMap();

/** 摘掉某个元素上挂着的缩略图重试（换封面 / 退回图标时用）。 */
export function stopThumb(node) {
    const state = _thumbState.get(node);
    if (!state) return node;
    state.cancelled = true;
    node.removeEventListener('error', state.onError);
    _thumbState.delete(node);
    return node;
}

/**
 * 让一个已有的 `<img>` 去取缩略图：**取不到就退避重试**，用尽才放弃。
 *
 * @param {HTMLImageElement} node  已经挂进（或马上挂进）DOM 的那个元素
 * @param {string} uuid            资产 uuid
 * @param {object} [options]
 * @param {string} [options.spec]        `small` / `medium` / `large`
 * @param {(() => void) | null} [options.onGiveUp]  重试用尽后做什么
 * @returns {HTMLImageElement} 传进来的那个元素
 */
export function loadThumb(node, uuid, {spec = 'small', onGiveUp = null} = {}) {
    stopThumb(node);
    const state = {cancelled: false, onError: null};
    let attempts = 0;
    state.onError = () => {
        if (attempts >= THUMB_RETRY_LIMIT) {
            stopThumb(node);
            if (onGiveUp) onGiveUp();
            return;
        }
        attempts += 1;
        setTimeout(() => {
            if (state.cancelled) return;
            // 这一格已经被重画 / 换掉了：别再为它打一次请求。
            // （`isConnected` 在冒烟测试那个假 DOM 里没有，用 `parentNode` 兜底。）
            if (node.isConnected === false || node.parentNode === null) return;
            node.src = `${thumbUrl(uuid, spec)}&retry=${attempts}`;
        }, THUMB_RETRY_DELAY * 2 ** (attempts - 1));
    };
    _thumbState.set(node, state);
    node.addEventListener('error', state.onError);
    node.src = thumbUrl(uuid, spec);
    return node;
}

/**
 * 造一张「会自己重试的缩略图」。
 *
 * @param {string} uuid  资产 uuid
 * @param {object} [options]
 * @param {string} [options.spec]      `small` / `medium` / `large`
 * @param {(() => Node) | null} [options.fallback]  重试用尽后画什么（默认：什么都不换，
 *                                          留着那张破图 —— 只有传了才换）
 * @param {object} [options.props]     额外给 `<img>` 的属性
 * @returns {HTMLImageElement}
 */
export function thumbImg(uuid, {spec = 'small', fallback = null, props = {}} = {}) {
    // 先不写 `src`（空串会让浏览器去请求当前页面）：URL 由 `loadThumb` 落。
    const node = img(undefined, props);
    return loadThumb(node, uuid, {
        spec,
        onGiveUp: fallback ? () => node.replaceWith(fallback()) : null,
    });
}

/** 原图 / 原文件 URL（下载、100% 查看、视频、音频）。 */
export function mediaUrl(uuid) {
    return `/api/assets/${encodeURIComponent(uuid)}/media`;
}

/**
 * 详情页**看**的那张图：服务端按显示尺寸缩下来的 JPEG（长边 ≤ `max`）。
 *
 * 为什么不直接用 `mediaUrl`：那是原图 —— 这个库里最大 19.6 MB / 28.7MP，
 * 浏览器要整份下载 + 解码，走手机隧道就是好几秒。缩到 2560 之后是 ~0.4 MB。
 * 想"要原样"（下载 / 100% 看）才走 `mediaUrl`。
 */
export function previewUrl(uuid, {max = 2560} = {}) {
    return `/api/assets/${encodeURIComponent(uuid)}/preview?max=${max}`;
}

/** 图标路径（`/static/icons/<name>.svg`）。
 *
 * 图标是**随包分发**的静态资源（从 Qt 主题目录复制过来，语义一致）：
 * album / search / more / favorite / library_deleted / library_offline /
 * library_hidden / unsupported_media / albuswall。
 */
export function iconUrl(name) {
    return `/static/icons/${name}.svg`;
}

/* ============================================================================
 *  本地存储（记「视图偏好」这类纯前端的选择：网格列数、面板开合）
 * ============================================================================

 *  浏览器里是 localStorage；无痕模式 / 被策略禁掉 / Node 冒烟测试里读会抛 ——
 *  一律吞掉给默认值：这些偏好丢了只是「回到默认」，不该把界面搞崩。
 * ============================================================================ */

/** 读一个本地偏好；读不到 / 不可用时给 `fallback`。 */
export function storageGet(key, fallback = null) {
    try {
        const value = globalThis.localStorage?.getItem(key);
        return value === null || value === undefined ? fallback : value;
    } catch {
        return fallback;
    }
}

/** 写一个本地偏好（写不进去也不吭声）。 */
export function storageSet(key, value) {
    try {
        globalThis.localStorage?.setItem(key, String(value));
    } catch {
        // 无痕模式 / 存储被禁：忽略
    }
}

/* ============================================================================
 *  节流 / 防抖
 * ============================================================================ */

/** 防抖：`ms` 内不再触发才真的跑（搜索框边打字边查用的是它，220ms 与 Qt 一致）。 */
export function debounce(fn, ms = 220) {
    let timer = null;
    const wrapped = (...args) => {
        clearTimeout(timer);
        timer = setTimeout(() => fn(...args), ms);
    };
    wrapped.cancel = () => clearTimeout(timer);
    wrapped.flush = (...args) => {
        clearTimeout(timer);
        fn(...args);
    };
    return wrapped;
}
