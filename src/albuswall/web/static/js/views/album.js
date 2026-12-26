/*
 * views/album.js —— 相册页：整页磨砂底 + 浮动的顶栏 + 相册选择视图。
 *
 * 对应 Qt 的 albuswall/ui/window/album.py + presenter/album_presenter.py。
 * 版式（与主页同一套浮动语言）：浮动顶栏（竖布局 = 返回按钮 → 操作行 Edit /
 * Delete / +）压在内容上；内容是相册网格（上）与库视图单行列表（下）。
 *
 * 分流口径与 presenter 完全一致（它按 **scope** 分，不按 uuid 认）：
 *   - `scope === null`（物理相册）或 `scope === 'active'`（虚拟 All）→ 顶部网格；
 *   - 其余 scope（deleted / offline / hidden）→ 底部那三条库视图。
 */

import {el, clear, img, thumbImg, iconUrl} from '../dom.js';

/** 库视图的行首图标：scope → 随包图标名（与 Qt 的 LIBRARY_ICONS 同一张表）。 */
const LIBRARY_ICONS = {
    deleted: 'library_deleted',
    offline: 'library_offline',
    hidden: 'library_hidden',
};

/** 库视图的标题（服务层给的英文名，界面不再翻译一遍）。 */
const LIBRARY_FALLBACK = {
    deleted: 'Trash',
    offline: 'Offline',
    hidden: 'Hidden',
};

/**
 * @param {object} handlers
 * @param {(album: object) => void} handlers.onSelect    选一个相册（切内容层 + 收起浮层）
 * @param {() => void} handlers.onCreate                 点「+」
 * @param {() => void} handlers.onRename                 点「Edit」
 * @param {() => void} handlers.onDelete                 点「Delete」
 */
export function initAlbum({onSelect, onCreate, onRename, onDelete}) {
    const pageEl = document.getElementById('page-album');
    const topEl = document.getElementById('album-top');
    const gridEl = document.getElementById('album-grid');
    const libraryEl = document.getElementById('library-views');
    const editButton = document.getElementById('album-edit');
    const addButton = document.getElementById('album-add');
    const deleteButton = document.getElementById('album-delete');

    addButton.addEventListener('click', onCreate);
    editButton.addEventListener('click', onRename);
    deleteButton.addEventListener('click', onDelete);

    // 顶栏是**浮动**的（压在相册网格上）：它有多高，滚动区就在顶上留多高的通道
    // —— 与主页顶栏（views/titlebar.js 的 `--home-bar-h`）同一个做法，尺寸由布局
    // 说、代码里不写数字（换字体 / 换语言 / 窄屏折行后高度都会变）。
    const syncHeight = () => {
        if (!pageEl) return;
        pageEl.style.setProperty('--album-top-h', `${topEl?.offsetHeight || 0}px`);
    };
    if (typeof ResizeObserver !== 'undefined') {
        new ResizeObserver(syncHeight).observe(topEl);
    }
    window.addEventListener('resize', syncHeight);
    syncHeight();

    /**
     * 重画这一页。
     * @param {object[]} albums    /api/albums 的原样结果
     * @param {string|null} currentUuid  当前相册 uuid（高亮用）
     */
    function render(albums, currentUuid) {
        const grid = [];
        const library = [];
        for (const album of albums) {
            const scope = album.scope ?? null;
            if (scope === null || scope === 'active') grid.push(album);
            else library.push(album);
        }

        clear(gridEl);
        grid.forEach((album) => {
            const card = el('button', {
                class: `album-card${album.uuid === currentUuid ? ' current' : ''}`,
                type: 'button',
                title: album.description || album.title,
                dataset: {uuid: album.uuid},
                onclick: () => onSelect(album),
            }, cover(album), el('span', {
                class: 'album-caption',
                text: album.title || '(untitled)',
            }));
            gridEl.append(card);
        });

        clear(libraryEl);
        library.forEach((album) => {
            const scope = album.scope;
            const row = el('button', {
                class: `library-row${album.uuid === currentUuid ? ' current' : ''}`,
                type: 'button',
                dataset: {uuid: album.uuid},
                onclick: () => onSelect(album),
            },
            img(iconUrl(LIBRARY_ICONS[scope] || 'library_deleted'), {loading: 'eager'}),
            el('span', {class: 'spacer'}),
            el('span', {class: 'name', text: album.title || LIBRARY_FALLBACK[scope] || scope}));
            libraryEl.append(row);
        });

        // 「Edit / Delete」只对物理相册有意义（虚拟相册不可改名 / 不可删）
        const physical = grid.some((album) => album.uuid === currentUuid && album.scope === null);
        editButton.disabled = !physical;
        deleteButton.hidden = !physical;
    }

    /** 相册卡片里的封面：`cover` 是资产 uuid（没有就画占位底）。 */
    function cover(album) {
        if (!album.cover) {
            return el('div', {class: 'placeholder'},
                el('img', {src: iconUrl('album_button'), alt: ''}));
        }
        // 150px 的格子用 small 就够（medium 是 216KB，一屏十几张就上兆了）。
        // 还没生成时（404）会退避重试几次，用尽才退回占位底。
        return thumbImg(album.cover, {
            spec: 'small',
            fallback: () => el('div', {class: 'placeholder'},
                el('img', {src: iconUrl('album_button'), alt: ''})),
        });
    }

    return {render};
}
