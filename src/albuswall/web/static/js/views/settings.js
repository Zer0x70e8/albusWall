/*
 * views/settings.js —— 设置页：搜索 + 按段分组的配置项栅格 + 页脚。
 *
 * 对应 Qt 的 albuswall/ui/window/settings_page.py + presenter/settings_presenter.py
 * + setting/view.py。版式与 Qt 一致：
 *
 *     [ 搜索框 ]  (↻)  [Save]
 *     ── 段标题（按点号名第一段分） ──
 *     名字（等宽）       值（按声明类型给控件）        类型 · 文件
 *     ...
 *     status                                        hint
 *
 * 写入口是 ``POST /api/settings/{name}``（只改内存并标脏），落盘是
 * ``POST /api/settings/flush`` —— 与 CLI 的 ``config.set`` / ``config.flush``
 * 同一条契约：主进程退出时也会自动写回，所以「改完忘点 Save」不会丢。
 */

import {el, clear} from '../dom.js';
import * as api from '../api.js';
import {toast} from '../ui.js';

/** 值的控件形态：按声明的类型 / 候选决定（对应 Qt 的 setting/kinds.py）。 */
function kindOf(setting) {
    const choices = setting.choices;
    if (Array.isArray(choices) && choices.length) return 'choices';
    if (typeof setting.value === 'boolean') return 'bool';
    const type = String(setting.annotation || '');
    if (type === 'bool') return 'bool';
    if (type === 'int') return 'number';
    if (type === 'float') return 'number';
    if (type === 'list' || type === 'dict' || type === 'Dict' || type === 'List') return 'json';
    if (/^(list|dict|List|Dict)\[/.test(type)) return 'json';
    return 'text';
}

/** 把界面里的字符串转成服务层能接受的值（服务层还会按注解决定最终转换）。 */
function coerce(setting, raw) {
    switch (kindOf(setting)) {
        case 'bool':
            return Boolean(raw);
        case 'number':
            return Number(raw);
        case 'json': {
            const text = String(raw ?? '').trim();
            if (!text) return null;
            return JSON.parse(text);
        }
        default:
            return raw;
    }
}

/** 组的标题：点号名的第一段（`ui.theme` → `ui`；裸键 → `general`）。 */
function groupOf(setting) {
    const path = setting.path || String(setting.name).split('.');
    return path.length > 1 ? String(path[0]) : 'general';
}

export function initSettings() {
    const searchEl = document.getElementById('settings-search');
    const reloadButton = document.getElementById('settings-reload');
    const flushButton = document.getElementById('settings-flush');
    const gridEl = document.getElementById('settings-grid');
    const statusEl = document.getElementById('settings-status');

    let settings = [];
    let query = '';

    /* ---------------------------------------------------------------- 渲染 */
    function render() {
        clear(gridEl);
        const needle = query.trim().toLowerCase();
        const visible = needle
            ? settings.filter((setting) =>
                String(setting.name).toLowerCase().includes(needle)
                || String(setting.file).toLowerCase().includes(needle))
            : settings;

        const groups = new Map();
        for (const setting of visible) {
            const key = groupOf(setting);
            if (!groups.has(key)) groups.set(key, []);
            groups.get(key).push(setting);
        }

        if (!visible.length) {
            gridEl.append(el('p', {class: 'hint', text: needle
                ? `no setting matches “${query}”`
                : 'no setting in this process'}));
        }

        for (const [title, items] of [...groups.entries()].sort(([a], [b]) => a.localeCompare(b))) {
            gridEl.append(el('div', {class: 'setting-group-title', text: title}));
            for (const setting of items) gridEl.append(row(setting));
        }
        renderStatus();
    }

    function renderStatus() {
        const dirty = settings.filter((setting) => setting.dirty).length;
        statusEl.textContent = `${settings.length} setting(s)`
            + (dirty ? ` · ${dirty} pending` : '');
        statusEl.style.color = dirty ? 'var(--warn)' : '';
    }

    /* ---------------------------------------------------------------- 一行 */
    function row(setting) {
        const container = el('div', {
            class: `setting-row${setting.dirty ? ' dirty' : ''}`,
            dataset: {name: setting.name},
        });
        container.append(el('span', {class: 'name', text: setting.name, title: setting.name}));

        const valueCell = el('div', {class: 'value'});
        valueCell.append(editor(setting));
        valueCell.append(el('button', {
            class: 'icon-btn', type: 'button', text: '\u21ba',
            title: `Reset ${setting.name} to its declared default`,
            onclick: () => reset(setting),
        }));
        container.append(valueCell);

        const meta = [setting.type_name, setting.file];
        if (setting.deleted) meta.push('deleted');
        container.append(el('span', {class: 'meta', text: meta.join(' · '), title: meta.join(' · ')}));
        return container;
    }

    /** 按类型 / 候选给一个控件（值改了立刻写进服务）。 */
    function editor(setting) {
        const kind = kindOf(setting);
        if (kind === 'bool') {
            return el('input', {
                type: 'checkbox',
                class: 'switch',
                checked: Boolean(setting.value),
                onchange: (event) => write(setting, Boolean(event.target.checked)),
            });
        }
        if (kind === 'choices') {
            const node = el('select', {
                onchange: (event) => write(setting, event.target.value),
            });
            const options = [...setting.choices];
            // 当前值不在候选里（配置器允许候选之外的值）：先把它列出来，否则下拉框
            // 会显示成第一个候选 —— 看起来像"值被改了"。
            const current = setting.value === null || setting.value === undefined
                ? ''
                : String(setting.value);
            if (current !== '' && !options.some((choice) => String(choice) === current)) {
                options.unshift(setting.value);
            }
            for (const choice of options) {
                node.append(el('option', {
                    value: String(choice),
                    selected: String(choice) === current,
                    text: choice === null || choice === '' ? '(empty)' : String(choice),
                }));
            }
            return node;
        }
        if (kind === 'number') {
            return el('input', {
                type: 'number',
                value: setting.value ?? '',
                onchange: (event) => write(setting, Number(event.target.value)),
            });
        }
        if (kind === 'json') {
            return el('input', {
                type: 'text',
                value: setting.value === null || setting.value === undefined
                    ? ''
                    : JSON.stringify(setting.value),
                onchange: (event) => {
                    try {
                        write(setting, coerce(setting, event.target.value));
                    } catch (error) {
                        toast(`${setting.name}: ${error.message}`, {bad: true});
                        event.target.value = JSON.stringify(setting.value);
                    }
                },
            });
        }
        return el('input', {
            type: 'text',
            value: setting.value ?? '',
            onchange: (event) => write(setting, event.target.value),
        });
    }

    /* ---------------------------------------------------------------- 写 */
    async function write(setting, value) {
        try {
            const updated = await api.setSetting(setting.name, value);
            replace(updated);
            toast(`${setting.name} = ${format(updated.value)}`);
        } catch (error) {
            toast(`cannot set ${setting.name}: ${error}`, {bad: true});
            render();
        }
    }

    async function reset(setting) {
        try {
            const updated = await api.resetSetting(setting.name);
            replace(updated);
            toast(`${setting.name} reset to its default`);
        } catch (error) {
            toast(`cannot reset ${setting.name}: ${error}`, {bad: true});
        }
    }

    /** 用服务返回的新快照替掉列表里那一条，然后重画。 */
    function replace(updated) {
        const index = settings.findIndex((item) => item.name === updated.name);
        if (index >= 0) settings[index] = updated;
        else settings.push(updated);
        render();
    }

    function format(value) {
        if (value === null || value === undefined) return '(empty)';
        if (typeof value === 'object') return JSON.stringify(value);
        return String(value);
    }

    /* ---------------------------------------------------------------- 事件 */
    searchEl.addEventListener('input', () => {
        query = searchEl.value;
        render();
    });

    reloadButton.addEventListener('click', () => reload());
    flushButton.addEventListener('click', async () => {
        try {
            const result = await api.flushSettings();
            toast(`written to disk: ${result.total ?? 0} row(s)`);
            await reload();
        } catch (error) {
            toast(`cannot save the settings: ${error}`, {bad: true});
        }
    });

    /* ---------------------------------------------------------------- 对外 */
    async function reload() {
        try {
            settings = await api.listSettings();
        } catch (error) {
            settings = [];
            toast(`cannot load settings: ${error}`, {bad: true});
        }
        render();
        return settings;
    }

    return {
        async open() {
            await reload();
            searchEl.focus();
        },
        reload,
        get count() {
            return settings.length;
        },
    };
}
