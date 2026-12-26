/*
 * views/search.js —— 浮动搜索栏：**两种模式** + 排序选择。
 *
 * 模型（docs/ALBUM_QUERY.md §7）：网格里的资产由一个**集合定义**决定，它写成
 * 一行查询文本（语法见 dto/query_expr.py）。相册视图就是这一行的一个特例
 * （`in:<相册 uuid>`）—— 所以「相册」与「搜索」不是两条路，是同一个求值。
 *
 * 两种模式（点栏首那颗按钮切）：
 *
 *   simple  —— **在当前视图里搜**。输入框里的词（`tag:旅行` / 裸词）接在当前
 *              相册口径**后面**（AND），是一次 update。建议列表仍然是标签建议。
 *   command —— **直接编辑当前视图的规则**。输入框里就是那一整行
 *              （`in:<相册> 京都 order:taken_at_asc`）；改了它就不再对应任何相册
 *              （app 会把当前相册清成 null）—— 规则已经不是那本相册的规则了。
 *
 * 排序（`<select>`，在栏里）：时间 ↑ / 时间 ↓ / ID ↑ / ID ↓。排序是**集合定义的
 * 一部分**（进入那一行 `order:`），不是用户偏好 —— 也不存 localStorage。
 *
 * 「只看无标签」开关（`∅`）：往当前条件里加 / 去掉 `untagged:true` —— 与手敲
 * `untagged:true` 同一条表达式，只是省得记语法。
 *
 * 「按分组」开关（`⧉`）：往视图里写 / 摘掉 `groups:expand`（`groups:flat` 反之）。
 * 它是**修饰符**，与四档排序正交 —— 折叠不改方向，只作用于"在组里的那部分资产"。
 * 有搜索词时按不下去：条件只能在外层 WHERE 上求值（搜索永远 flat）。
 *
 * 键盘：Enter 应用、Esc 先收建议再收栏（收栏一并清掉搜索词，与旧行为一致）。
 */

import {el, clear, debounce} from '../dom.js';
import * as api from '../api.js';
import {toast} from '../ui.js';
import {state, currentAlbumUuid} from '../state.js';

/** 两种模式的界面文案（模式按钮上那一个字母 / 输入框的占位）。 */
const MODE_TEXT = {
    simple: {badge: 'A', placeholder: 'Search this view…  tag:风景 -tag:湖泊'},
    command: {badge: 'R', placeholder: 'in:<album> (tag:风景 OR tag:夜景) sort:-created'},
};

/** `untagged:true`（含 `untagged:1` 等写法）是否是当前生效的那一条。 */
const UNTAGGED_ON = /^untagged:(true|1|yes|on)$/i;

/**
 * 按空白切词，双引号里的内容原样保留、括号独立成词（与 `dto/query_expr.py`
 * 的扫描口径同源：`(tag:A OR tag:B)` 里的 `OR` 不该被当成一个可摘掉的词）。
 *
 * 返回**顶层**词（括号组整体作为一个词，`(…)` 里的内容不会被拆开）——
 * 「只看无标签」开关只动顶层词，绝不破坏括号里的布尔结构。
 */
function splitTokens(text) {
    const tokens = [];
    let buf = '';
    let quoted = false;
    let depth = 0;
    for (const char of String(text || '')) {
        if (char === '"') {
            quoted = !quoted;
            buf += char;
            continue;
        }
        if (!quoted && char === '(') depth += 1;
        if (!quoted && char === ')') depth = Math.max(0, depth - 1);
        if (/\s/.test(char) && !quoted && depth === 0) {
            if (buf) {
                tokens.push(buf);
                buf = '';
            }
            continue;
        }
        buf += char;
    }
    if (buf) tokens.push(buf);
    return tokens;
}

/** 一条表达式里是否已经开着「只看无标签」。 */
function hasUntagged(text) {
    return splitTokens(text).some((token) => UNTAGGED_ON.test(token.replace(/"/g, '')));
}

/** 在一条表达式里开关 `untagged:true`：先摘掉已有的 `untagged:` 词，再按需补回。 */
function withUntagged(text, on) {
    const kept = splitTokens(text).filter(
        (token) => !/^-?untagged:/i.test(token.replace(/"/g, '')));
    if (on) kept.push('untagged:true');
    return kept.join(' ');
}

/**
 * @param {object} handlers
 * @param {(extra: string) => void} handlers.onSearch  简单模式：把这段词接在视图上
 * @param {(expr: string) => void} handlers.onRule    命令模式：整行规则换掉
 * @param {(order: string) => void} handlers.onOrder  排序选择变了
 * @param {(expand: boolean) => void} handlers.onGroups  分组开关变了
 * @param {() => string} handlers.getExpr             当前视图的完整表达式（命令模式回显）
 * @param {() => string} handlers.getExtra            简单模式当前生效的搜索词（开关接着它改）
 * @param {() => string} handlers.getGroups           当前**生效**的组展开开关
 */
export function initSearch({onSearch, onRule, onOrder, onGroups, getExpr, getExtra, getGroups}) {
    const barEl = document.getElementById('search');
    const inputEl = document.getElementById('search-input');
    const modeButton = document.getElementById('search-mode');
    const untaggedButton = document.getElementById('search-untagged');
    const groupsButton = document.getElementById('search-groups');
    const orderSelect = document.getElementById('search-order');
    const goButton = document.getElementById('search-go');
    const clearButton = document.getElementById('search-clear');
    const suggestionsEl = document.getElementById('search-suggestions');

    let matches = [];
    let mode = 'simple';

    /** 展开搜索栏并把焦点交给输入框（与 Qt 的 focus_search 同一个动作）。 */
    function open() {
        barEl.hidden = false;
        state.searchOpen = true;
        syncMode();
        syncUntagged(getExpr ? getExpr() : '');
        syncGroups(getGroups ? getGroups() : 'flat');
        if (mode === 'command') {
            inputEl.value = getExpr ? getExpr() : '';
        }
        inputEl.focus();
        inputEl.select();
    }

    /**
     * 收起搜索栏。
     *
     * 简单模式：一并清掉搜索词（与旧的"清空输入 = 取消过滤"同一条）。
     * 命令模式：**只收栏、不动规则** —— 那时候那行字就是当前视图本身，
     * 收起来把视图改掉会让人莫名其妙（要清就清输入框再 Enter）。
     */
    function close() {
        barEl.hidden = true;
        state.searchOpen = false;
        inputEl.value = '';
        hideSuggestions();
        if (mode === 'simple') {
            onSearch('');
            syncUntagged('');
        }
    }

    /** 同步「只看无标签」开关的亮灭（表达式里有没有 `untagged:true`）。 */
    function syncUntagged(expr) {
        if (!untaggedButton) return;
        const on = hasUntagged(expr);
        untaggedButton.classList.toggle('on', on);
        untaggedButton.setAttribute('aria-pressed', on ? 'true' : 'false');
    }

    /**
     * 开关「只看无标签资产」：往当前条件里加 / 去掉 `untagged:true`。
     *
     * 简单模式改的是接在视图后面的那一段搜索词（已生效的那份，`getExtra`），
     * 命令模式改的是输入框里那一整行规则 —— 两边都只动 `untagged:` 这一个词，
     * 别的条件原样留着。
     */
    function toggleUntagged() {
        if (mode === 'command') {
            const current = inputEl.value;
            const next = withUntagged(current, !hasUntagged(current));
            inputEl.value = next;
            hideSuggestions();
            syncUntagged(next);
            onRule(next);
            return;
        }
        const current = getExtra ? getExtra() : inputEl.value;
        const next = withUntagged(current, !hasUntagged(current));
        inputEl.value = next;
        hideSuggestions();
        syncUntagged(next);
        onSearch(next);
    }

    /**
     * 同步「按分组」开关的亮灭。
     *
     * 它回显的是**生效**的那一档（`getGroups()`）：scope 型虚拟相册（All /
     * Duplicates / Offline / Hidden）本来就是展开的，物理相册是平铺的；有搜索词
     * 时恒为平铺（条件只能在最外层 WHERE 上求值）。所以这个按钮是三态的显示、
     * 两态的动作 —— 点一下就把当前视图切成相反的那一档，显式写进表达式。
     */
    function syncGroups(mode) {
        if (!groupsButton) return;
        const on = mode === 'expand';
        groupsButton.classList.toggle('on', on);
        groupsButton.setAttribute('aria-pressed', on ? 'true' : 'false');
        groupsButton.title = on
            ? 'Grouped: assets in a group sit together as one block (groups:expand)'
            : 'Ungrouped: plain asset order (groups:flat)';
    }

    function toggleGroups() {
        const on = getGroups ? getGroups() === 'expand' : false;
        onGroups(!on);
    }

    function syncMode() {
        const text = MODE_TEXT[mode];
        if (modeButton) {
            modeButton.textContent = text.badge;
            modeButton.classList.toggle('command', mode === 'command');
            modeButton.title = mode === 'command'
                ? 'Rule mode — edit the view rule (Esc to close)'
                : 'Simple mode — search inside this view';
        }
        inputEl.placeholder = text.placeholder;
    }

    function toggleMode() {
        mode = mode === 'simple' ? 'command' : 'simple';
        hideSuggestions();
        if (mode === 'command') {
            inputEl.value = getExpr ? getExpr() : '';
        } else {
            inputEl.value = '';
        }
        syncMode();
        inputEl.focus();
        inputEl.select();
    }

    function hideSuggestions() {
        suggestionsEl.hidden = true;
        clear(suggestionsEl);
    }

    function showSuggestions() {
        clear(suggestionsEl);
        matches.forEach((match) => {
            suggestionsEl.append(el('li', {}, el('button', {
                class: 'search-suggestion', type: 'button',
                onclick: () => apply(match),
            },
            el('span', {text: match.label}),
            el('span', {class: 'count', text: `${match.asset_count}`}),
            )));
        });
        suggestionsEl.hidden = matches.length === 0;
    }

    /** 查询建议（只看当前相册内的标签）。命令模式不弹建议：那儿在写规则。 */
    async function lookup(query) {
        if (mode === 'command' || !query.trim()) {
            hideSuggestions();
            return;
        }
        try {
            matches = await api.searchTags(query, currentAlbumUuid());
        } catch (error) {
            matches = [];
            toast(`tag search failed: ${error}`, {bad: true});
        }
        showSuggestions();
    }

    const debounced = debounce((value) => lookup(value), 220);

    /** 应用一个标签建议：回显成一条 `tag:路径` 条件，立刻生效。 */
    function apply(match) {
        const term = `tag:${match.label}`;
        inputEl.value = term;
        hideSuggestions();
        onSearch(term);
    }

    /** Enter：按当前模式提交。 */
    function submit() {
        const text = inputEl.value.trim();
        debounced.cancel();
        if (mode === 'command') {
            hideSuggestions();
            onRule(text);
            return;
        }
        if (!text) {
            onSearch('');
            return;
        }
        // 简单模式：带语法的写法（`tag:` `tag=` `sort:` 括号 OR NOT……）直接当条件
        // 交上去；其余情况仍走标签建议那条路（点/精确命中就应用那一个标签）。
        if (/[:=()/]/.test(text)) {
            hideSuggestions();
            onSearch(text);
            return;
        }
        void submitAsTag(text);
    }

    /** 简单模式的老行为：先查建议，精确命中 / 唯一候选就应用。 */
    async function submitAsTag(text) {
        if (!matches.length) await lookup(text);
        if (!matches.length) {
            // 没有这个标签也没关系 —— 当裸词交给后端（文件名 / 路径 / 城市 / 标签名）。
            onSearch(text);
            return;
        }
        const target = text.toLowerCase().replace(/\s+/g, ' ');
        const exact = matches.find((match) => match.norm_name === target
            || match.norm_label === target);
        if (exact) {
            apply(exact);
            return;
        }
        if (mode === 'simple' && matches.length === 1) {
            apply(matches[0]);
            return;
        }
        showSuggestions();
    }

    inputEl.addEventListener('input', () => debounced(inputEl.value));
    goButton.addEventListener('click', () => submit());
    clearButton.addEventListener('click', () => close());
    if (modeButton) modeButton.addEventListener('click', () => toggleMode());
    if (untaggedButton) {
        untaggedButton.addEventListener('click', () => toggleUntagged());
    }
    if (groupsButton) {
        groupsButton.addEventListener('click', () => toggleGroups());
    }
    if (orderSelect) {
        orderSelect.addEventListener('change', () => onOrder(orderSelect.value));
    }
    inputEl.addEventListener('keydown', (event) => {
        if (event.key === 'Enter') {
            event.preventDefault();
            submit();
        } else if (event.key === 'Escape') {
            event.preventDefault();
            event.stopPropagation();
            if (!suggestionsEl.hidden) hideSuggestions();
            else close();
        }
    });

    syncMode();
    syncUntagged('');

    return {
        open,
        close,
        /** 换相册时清掉回显（不广播 —— 内容层由 app 自己重载）。 */
        reset() {
            debounced.cancel();
            inputEl.value = '';
            hideSuggestions();
            syncUntagged('');
            syncGroups(getGroups ? getGroups() : 'flat');
        },
        /** 排序选择器跟随状态（换相册 / 命令模式改 `order:` 之后）。 */
        syncOrder(orderKey, {silent = true} = {}) {
            if (!orderSelect || !orderKey) return;
            orderSelect.value = orderKey;
            // 不认识的键（比如 `deleted_at_desc` 这种没在选项里的）写不进去 ——
            // 赋值后读回来对不上就当没发生，别把选择器弄成一个空值。
            if (orderSelect.value !== orderKey) return;
            if (!silent) orderSelect.dispatchEvent(new Event('change'));
        },
        /** 命令模式回显当前视图的规则（相册 / 搜索词 / 排序变了都刷新一次）。 */
        syncExpr(expr) {
            syncUntagged(expr);
            // 分组开关跟着**生效**值回显（相册 / 搜索词 / 命令模式那一行都会改它）
            syncGroups(getGroups ? getGroups() : 'flat');
            if (mode !== 'command' || !state.searchOpen) return;
            inputEl.value = expr;
        },
        /** 分组开关回显（不发事件 —— 状态变了之后由 syncExpr 统一刷）。 */
        syncGroups,
        get mode() {
            return mode;
        },
        get isOpen() {
            return state.searchOpen;
        },
        get hasSuggestions() {
            return !suggestionsEl.hidden;
        },
    };
}
