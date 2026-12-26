/*
 * views/auth.js —— 对外连接的两块界面：**登录页**与**配对面板**。
 *
 * 规则（后端那侧在 albuswall/web/auth.py，这里只是它的门面）：
 *
 *   - 本机回环默认免令牌，所以正常打开 http://127.0.0.1:8730/ 根本看不到登录页；
 *   - **别的设备**（手机 / 另一台电脑）要带令牌：首屏 URL 带 ?token=…（启动日志
 *     里就打印了），或者在这一页手输一次 —— 换到 cookie 之后就一直有效；
 *   - 已登录的一端可以打开配对面板，把带令牌的 URL 给另一台设备（复制 / 念给你听）。
 */

import {el, clear} from '../dom.js';
import * as api from '../api.js';
import {toast} from '../ui.js';

/**
 * @param {object} handlers
 * @param {() => void} handlers.onConnected  换到 cookie 了（app 据此继续启动）
 */
export function initAuth({onConnected}) {
    const backdrop = document.getElementById('login-backdrop');
    const form = document.getElementById('login-form');
    const input = document.getElementById('login-token');
    const errorEl = document.getElementById('login-error');
    const clientEl = document.getElementById('login-client');

    const connectBackdrop = document.getElementById('connect-backdrop');
    const connectHint = document.getElementById('connect-hint');
    const connectUrls = document.getElementById('connect-urls');
    const connectFirewall = document.getElementById('connect-firewall');

    let visible = false;

    /* ---------------------------------------------------------------- 登录 */
    function showError(message) {
        errorEl.textContent = message;
        errorEl.hidden = !message;
    }

    /** 登录页上那句「服务器把这台设备看成谁」—— 排障时最有用的一句：
     *  显示回环 = 隧道通了、本该免令牌；显示别的地址 = 有人直连进来的。 */
    function describeClient(status) {
        if (!status) return '';
        const client = status.client || '?';
        if (status.local && status.required) {
            return `server sees this device as ${client} (loopback) — but `
                + '[web] trust_loopback = false, so it still asks for the token.';
        }
        if (!status.local) {
            return `server sees this device as ${client} — not loopback, so it `
                + 'needs the access token. (Through an ssh tunnel it would be 127.0.0.1.)';
        }
        return '';
    }

    function showClientLine(status) {
        const text = describeClient(status);
        clientEl.textContent = text;
        clientEl.hidden = !text;
    }

    function showLogin(message = '', status = null) {
        visible = true;
        showError(message);
        showClientLine(status);
        backdrop.hidden = false;
        requestAnimationFrame(() => input.focus());
        if (status === null) {
            // 没拿到状态（例如被 401 弹回来的）：自己去问一次，只为把这句补上
            api.authStatus().then(showClientLine).catch(() => {});
        }
    }

    function hideLogin() {
        visible = false;
        showError('');
        backdrop.hidden = true;
    }

    /** 从用户粘进来的东西里取出令牌：可能只是令牌，也可能是一整条带令牌的 URL
     *  （桌面「Connect a device…」给的就是 URL），还可能是 `token: xxx`。 */
    function normaliseToken(raw) {
        const text = String(raw || '').trim();
        if (!text) return '';
        const fromUrl = text.match(/[?&]token=([^&#\s]+)/);
        if (fromUrl) return decodeURIComponent(fromUrl[1]);
        const labelled = text.match(/^token\s*[:=]\s*(\S+)$/i);
        if (labelled) return labelled[1];
        return text;
    }

    /** 拿令牌换 cookie；成功就收起登录页。**不**负责启动界面 —— 那由调用方决定：
     *  「首屏 ?token=」那条路是 ``ensureAuth`` 自己往下走，表单这条路才要回调
     *  ``onConnected``（否则两条路各调一次，界面会被启动两遍）。 */
    async function attempt(token) {
        const value = normaliseToken(token);
        if (!value) {
            showError('Enter the access token first (or paste a link that has ?token= in it).');
            return false;
        }
        try {
            await api.authSession(value);
            input.value = '';
            hideLogin();
            return true;
        } catch (error) {
            showError(error.status === 401
                ? 'That token is not right. Copy it again from the desktop app '
                  + '(“More → Connect a device…”) or from scripts/albuswall-web.sh status.'
                : `Cannot connect: ${error}`);
            return false;
        }
    }

    form.addEventListener('submit', async (event) => {
        event.preventDefault();
        if (await attempt(input.value)) onConnected();
    });

    /** 首屏 URL 带 ?token=… 时先试着用它（手机扫一眼直接进来，不用手输）。 */
    async function tryUrlToken() {
        const url = new URL(window.location.href);
        const token = url.searchParams.get('token');
        if (!token) return false;
        const ok = await attempt(token);
        if (ok) stripTokenFromUrl();
        return ok;
    }

    /** 令牌用过了就从地址栏抹掉（别留在历史记录里）。 */
    function stripTokenFromUrl() {
        const url = new URL(window.location.href);
        url.searchParams.delete('token');
        window.history.replaceState(null, '', url.pathname + url.search + url.hash);
    }

    /* ---------------------------------------------------------------- 配对 */
    function closeConnect() {
        connectBackdrop.hidden = true;
    }

    /** 打开配对面板：列出这台机器上可用的入口（远程的都带令牌）。 */
    async function openConnect() {
        let link;
        try {
            link = await api.authLink();
        } catch (error) {
            toast(`cannot read the connect links: ${error}`, {bad: true});
            return;
        }
        clear(connectUrls);
        connectHint.classList.toggle('warn', Boolean(link.loopback_only));
        connectHint.textContent = link.loopback_only
            ? 'This server listens on loopback only — no other device on the network can '
              + 'reach it directly. To let one in: set [web] host = 0.0.0.0 in config.ini '
              + 'and let the port through this machine\'s firewall, or tunnel it over ssh '
              + '(scripts/albuswall-web.sh tunnel-cmd prints the command for the other '
              + 'device; no token needed through the tunnel). '
              + 'Already ON that other device (phone via ssh tunnel)? Then you are connected '
              + 'already — just close this panel and the library is behind it.'
            : 'Open one of these on the other device (same network). The link carries the '
              + 'access token — anyone holding it can open this library, so share it carefully.';

        connectFirewall.hidden = Boolean(link.loopback_only);

        for (const entry of link.urls) {
            connectUrls.append(row(
                entry.label === 'this device' ? 'this device' : entry.label,
                entry.url,
            ));
        }
        // 令牌单独列一条：手机那一端也可以手输
        connectUrls.append(row('token', link.token));
        connectBackdrop.hidden = false;
    }

    function row(label, value) {
        const node = el('li', {class: 'connect-row'},
            el('span', {class: 'connect-label', text: label}),
            el('code', {class: 'connect-url', text: value, title: value}),
            el('button', {
                class: 'btn', type: 'button', text: 'Copy',
                onclick: async () => {
                    const ok = await copyText(value);
                    toast(ok ? 'copied' : 'select the text and copy it manually', {bad: !ok});
                },
            }));
        return node;
    }

    document.getElementById('connect-close').addEventListener('click', closeConnect);
    connectBackdrop.addEventListener('click', (event) => {
        if (event.target === connectBackdrop) closeConnect();
    });

    return {
        showLogin,
        hideLogin,
        tryUrlToken,
        openConnect,
        closeConnect,
        /** 登录页正开着吗（键盘处理据此让路：模态框在，全局键位不该抢键）。 */
        isGateVisible: () => visible || !connectBackdrop.hidden,
    };
}

/** 复制文本：优先 Clipboard API；非安全上下文（http 局域网）退回 execCommand。 */
async function copyText(text) {
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(text);
            return true;
        }
    } catch {
        // 落到下面的兜底
    }
    try {
        const area = document.createElement('textarea');
        area.value = text;
        area.setAttribute('readonly', '');
        area.style.position = 'fixed';
        area.style.opacity = '0';
        document.body.append(area);
        area.select();
        const ok = document.execCommand?.('copy') ?? false;
        area.remove();
        return ok;
    } catch {
        return false;
    }
}
