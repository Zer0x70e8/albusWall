/*
 * views/titlebar.js —— 主页顶栏（浮动）：横布局 ——
 * 左侧那个 div 里竖着叠「相册图标 / 相册名（/ 计数）」，div 外紧跟相册按钮，
 * 中间弹簧，右侧是搜索按钮与「更多」按钮。
 *
 * 对应 Qt 的 albuswall/ui/window/titlebar.py。纯视图：这里不取数据、不认识业务，
 * 只做三件事 —— 显示给定的文案、回调给定的意图、把自身高度报给 CSS（内容层要
 * 按它的高度留出滚动通道：顶栏是浮动的，会压在内容上面）。
 *
 * 文件名 / 导出名沿用 titlebar（app.js 与 README 都按这个名字找它）：改的是版式，
 * 不是它负责的那件事。
 */

import {iconUrl, loadThumb, stopThumb} from '../dom.js';
import {toast} from '../ui.js';

/**
 * @param {object} handlers
 * @param {() => void} handlers.onAlbum        点「相册」按钮（Alt+A）
 * @param {() => void} handlers.onSearch       点「搜索」按钮（/）
 * @param {(anchor: HTMLElement) => void} handlers.onMore  点「更多」按钮
 */
export function initTitlebar({onAlbum, onSearch, onMore}) {
    const root = document.getElementById('home-bar');
    const titleEl = document.getElementById('tb-title');
    const subtitleEl = document.getElementById('tb-subtitle');
    const iconEl = document.getElementById('tb-icon');

    document.getElementById('btn-album').addEventListener('click', onAlbum);
    document.getElementById('btn-search').addEventListener('click', onSearch);
    document.getElementById('btn-more').addEventListener('click', (event) => {
        event.stopPropagation();
        onMore(event.currentTarget);
    });

    // 顶栏高度写进 CSS 变量：它是**浮动**的，内容层要按这个高度留出滚动通道
    // （`.content { padding-top: calc(var(--home-bar-h) + …) }`）。
    // 用 ResizeObserver 而不是只在启动时量一次：换字体 / 换语言 / 窄屏标题折行
    // 之后高度都会变。
    const syncHeight = () => {
        document.documentElement.style.setProperty(
            '--home-bar-h', `${root.offsetHeight}px`);
    };
    if (typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(syncHeight).observe(root);
    }
    window.addEventListener('resize', syncHeight);
    syncHeight();

    return {
        /** 主标题（当前相册名 / 「Settings」/ 应用名）。 */
        setTitle(text) {
            titleEl.textContent = text || '';
        },
        /** 副标题（相册描述 / 计数 / 概览）。 */
        setSubtitle(text) {
            subtitleEl.textContent = text || '';
        },
        /** 顶栏左侧那张封面（给了资产 uuid 就取它的缩略图，否则回应用图标）。 */
        setCover(assetUuid) {
            // 顶栏那个封面只有 40px：`spec=small`（22KB）就够了 —— `medium` 是 216KB，
            // 在手机那条不太稳的隧道上，光这一张图就能把首屏拖住。
            if (!assetUuid) {
                // 没有封面：直接回应用图标，并把缩略图那套重试摘掉。
                stopThumb(iconEl);
                iconEl.src = iconUrl('albuswall');
                return;
            }
            // 还没生成（404）时退避重试；用尽才退回应用图标，别给用户看一个破图。
            loadThumb(iconEl, assetUuid, {
                spec: 'small',
                onGiveUp: () => { iconEl.src = iconUrl('albuswall'); },
            });
        },
        /** 让某个工具按钮显示成「按下」态（相册页 / 搜索栏打开时）。 */
        setActiveButton(name) {
            for (const [id, key] of [['btn-album', 'album'], ['btn-search', 'search']]) {
                const button = document.getElementById(id);
                if (button) button.classList.toggle('active', name === key);
            }
        },
    };
}

/** 浏览器全屏（对应 Qt 的 ``window.fullscreen`` / F11 / 「更多」菜单那一条）。 */
export function toggleFullscreen() {
    if (document.fullscreenElement) {
        document.exitFullscreen?.();
    } else {
        document.documentElement.requestFullscreen?.().catch(() => {
            toast('The browser refused full screen', {bad: true});
        });
    }
}
