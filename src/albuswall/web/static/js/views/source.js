/*
 * views/source.js —— 导入源页：左侧卡片列表 + 右侧表单。
 *
 * 对应 Qt 的 albuswall/ui/window/source/（列表 + 详情表单）与
 * presenter/source_presenter.py、source_form.py。
 *
 * 字段与后端 ``IngestSourceForm`` **一一对应**（后端用 ``form_from_source`` 把读模型
 * 解成扁平字段，用 ``to_trigger_config`` 把扁平字段装回存储形态），所以这一层不
 * 认识 ``trigger_config`` 的嵌套结构 —— 它只收发扁平字段。
 */

import {el, clear} from '../dom.js';
import * as api from '../api.js';
import {toast, confirm} from '../ui.js';

/** 文件类型检查方式的候选（``FileTypeCheckMode`` 的值）。 */
const FILE_TYPE_CHECK = [
    ['suffix', 'Suffix only'],
    ['magic', 'Magic bytes (strict)'],
    ['magic_lax', 'Magic bytes (lenient)'],
    ['off', 'No check'],
];

/** 定时触发方式（``UpdateMode`` 里界面可选的两种）。 */
const UPDATE_MODES = [
    ['scheduled_time', 'At a fixed time'],
    ['interval_time', 'Every interval'],
];

/** 可用性状态的显示名（``SourceAvailability`` 的 value）。 */
const AVAILABILITY_LABELS = {
    online: 'online',
    device_offline: 'device offline',
    mount_failed: 'mount failed',
    path_missing: 'path missing',
    disabled: 'disabled',
    invalid: 'invalid config',
    unknown: 'unknown',
};

/** 新建一条源时的初始表单（与 ``IngestSourceForm`` 的默认值一致）。 */
function emptyForm() {
    return {
        title: '',
        description: '',
        tags: [],
        source_path: '',
        file_types: [],
        import_rules: [],
        file_type_check: 'suffix',
        subfolder_recursion: false,
        subfolder_recursion_depth: null,
        scheduled_enabled: false,
        update_mode: 'scheduled_time',
        scheduled_time: null,
        scheduled_interval: null,
        device_trigger_enabled: false,
        device: null,
        auto_mount: false,
        mount_point: null,
        fs_type: null,
        mount_options: null,
    };
}

/**
 * @param {object} handlers
 * @param {(source: object) => void} handlers.onSelected  选中了一条源（app 记状态）
 */
export function initSource({onSelected}) {
    const itemsEl = document.getElementById('source-items');
    const formEl = document.getElementById('source-form');
    const groupsEl = document.getElementById('source-form-body');
    const addButton = document.getElementById('source-add');
    const applyButton = document.getElementById('source-apply');
    const resetButton = document.getElementById('source-reset');
    const deleteButton = document.getElementById('source-delete');

    let sources = [];
    let currentId = null;       // 数字 id；-1 = 新建草稿
    let currentForm = emptyForm();

    /* ---------------------------------------------------------------- 列表 */
    function renderList() {
        clear(itemsEl);
        if (!sources.length) {
            itemsEl.append(el('li', {}, el('p', {class: 'hint', text: 'No import source yet.'})));
            return;
        }
        for (const source of sources) {
            const availability = source.availability || 'unknown';
            const stateClass = availability === 'online'
                ? 'online'
                : (availability === 'disabled' || availability === 'invalid' ? 'disabled' : 'offline');
            const item = el('li', {}, el('button', {
                class: `source-item${source.id === currentId ? ' current' : ''}`,
                type: 'button',
                onclick: () => select(source.id),
            },
            el('span', {class: 'title-row'},
                el('span', {class: 'name', text: source.title || '(untitled)'}),
                el('span', {
                    class: `state ${stateClass}`,
                    text: AVAILABILITY_LABELS[availability] || availability,
                }),
            ),
            el('span', {class: 'path', text: source.source_path || source.device || ''}),
            ));
            itemsEl.append(item);
        }
    }

    /* ---------------------------------------------------------------- 表单 */
    function field(label, control, hint = '') {
        return el('div', {class: 'form-row'},
            el('label', {text: label}),
            el('div', {class: 'control'}, control, hint ? el('span', {class: 'hint', text: hint}) : null),
        );
    }

    function group(title, rows) {
        return el('section', {class: 'form-group'},
            el('h3', {class: 'group-title', text: title}),
            ...rows);
    }

    function textInput(key, placeholder = '', type = 'text') {
        return el('input', {
            type,
            placeholder,
            value: currentForm[key] ?? '',
            dataset: {field: key},
            oninput: (event) => { currentForm[key] = event.target.value; },
        });
    }

    function checkbox(key, label) {
        return el('label', {class: 'control', style: {gap: '8px'}},
            el('input', {
                type: 'checkbox',
                checked: Boolean(currentForm[key]),
                dataset: {field: key},
                onchange: (event) => { currentForm[key] = event.target.checked; },
            }),
            el('span', {text: label, style: {color: 'var(--text-2)', fontSize: '0.88em'}}),
        );
    }

    function select(key, options) {
        const node = el('select', {
            dataset: {field: key},
            onchange: (event) => { currentForm[key] = event.target.value; },
        });
        for (const [value, label] of options) {
            node.append(el('option', {value, selected: currentForm[key] === value, text: label}));
        }
        return node;
    }

    function renderForm() {
        clear(groupsEl);
        const form = currentForm;

        groupsEl.append(group('Meta', [
            field('Title', textInput('title', 'My photos')),
            field('Description', textInput('description', 'optional note')),
            field('Tags', textInput('tags', 'comma separated'), 'source tags, comma separated')
        ]));

        groupsEl.append(group('Source', [
            field('Path', textInput('source_path', '/path/to/photos')),
            field('File types', textInput('file_types', 'jpg, png, heic'), 'empty = every type'),
            field('Type check', select('file_type_check', FILE_TYPE_CHECK)),
            field('Recursion', checkbox('subfolder_recursion', 'scan sub-folders')),
            field('Depth', el('input', {
                type: 'number', min: '0', placeholder: 'no limit',
                value: form.subfolder_recursion_depth ?? '',
                dataset: {field: 'subfolder_recursion_depth'},
                oninput: (event) => {
                    const value = event.target.value.trim();
                    currentForm.subfolder_recursion_depth = value === '' ? null : Number.parseInt(value, 10);
                },
            }), 'empty = no limit'),
        ]));

        groupsEl.append(group('Scheduled trigger', [
            field('Enabled', checkbox('scheduled_enabled', 'scan on a schedule')),
            field('Mode', select('update_mode', UPDATE_MODES)),
            field('Time', textInput('scheduled_time', 'HH:MM'), 'used when mode = fixed time'),
            field('Interval', textInput('scheduled_interval', '30m / 1h'), 'used when mode = interval'),
        ]));

        groupsEl.append(group('Device', [
            field('Device trigger', checkbox('device_trigger_enabled', 'scan when the device is plugged in')),
            field('Device', textInput('device', 'UUID=… / /dev/sda1'), 'device identity'),
            field('Mount point', textInput('mount_point', '/media/photos')),
            field('File system', textInput('fs_type', 'ntfs / ext4'), 'empty = probe'),
            field('Mount options', textInput('mount_options', 'uid=1000,gid=1000,utf8')),
            field('Auto mount', checkbox('auto_mount', 'mount the device on insertion')),
        ]));

        const rules = el('textarea', {
            placeholder: '[]',
            value: JSON.stringify(form.import_rules ?? [], null, 2),
            dataset: {field: 'import_rules'},
            oninput: (event) => { currentForm.import_rules_text = event.target.value; },
        });
        currentForm.import_rules_text = JSON.stringify(form.import_rules ?? [], null, 2);
        groupsEl.append(group('Import rules', [
            el('div', {class: 'form-row', style: {gridTemplateColumns: '1fr'}},
                el('div', {class: 'control'}, rules)),
        ]));

        const isDraft = currentId === -1;
        deleteButton.hidden = isDraft || currentId === null;
        applyButton.textContent = isDraft ? 'Create' : 'Apply';
    }

    /* ---------------------------------------------------------------- 交互 */
    function select(id) {
        const source = sources.find((item) => item.id === id);
        if (!source) return;
        currentId = id;
        currentForm = formFromSource(source);
        renderList();
        renderForm();
        onSelected(source);
    }

    function startDraft() {
        currentId = -1;
        currentForm = emptyForm();
        renderList();
        renderForm();
        groupsEl.querySelector('input')?.focus();
        onSelected(null);
    }

    /** 从一条源（/api/sources 的元素）读出表单字段（后端已经给了 `form`）。 */
    function formFromSource(source) {
        const form = {...emptyForm(), ...(source.form || {})};
        // 后端给的是拆分好的列表；保持在内存里，UI 上按逗号文本编辑
        form.import_rules = form.import_rules ?? [];
        return form;
    }

    /** 表单 → 请求体（后端 `SourceFormBody`）。 */
    function formBody() {
        const form = currentForm;
        const list = (value) => (Array.isArray(value)
            ? value
            : String(value ?? '').split(',').map((part) => part.trim()).filter(Boolean));
        const rulesText = (form.import_rules_text ?? '').trim();
        return {
            title: (form.title || '').trim(),
            description: (form.description || '').trim(),
            tags: list(form.tags),
            source_path: (form.source_path || '').trim(),
            file_types: list(form.file_types),
            import_rules: rulesText === '' ? [] : rulesText,
            file_type_check: form.file_type_check || 'suffix',
            subfolder_recursion: Boolean(form.subfolder_recursion),
            subfolder_recursion_depth: form.subfolder_recursion_depth,
            scheduled_enabled: Boolean(form.scheduled_enabled),
            update_mode: form.update_mode || 'scheduled_time',
            scheduled_time: (form.scheduled_time || '').trim() || null,
            scheduled_interval: (form.scheduled_interval || '').trim() || null,
            device_trigger_enabled: Boolean(form.device_trigger_enabled),
            device: (form.device || '').trim() || null,
            auto_mount: Boolean(form.auto_mount),
            mount_point: (form.mount_point || '').trim() || null,
            fs_type: (form.fs_type || '').trim() || null,
            mount_options: (form.mount_options || '').trim() || null,
        };
    }

    async function reload(keepSelection = null) {
        try {
            sources = await api.listSources();
        } catch (error) {
            toast(`cannot load import sources: ${error}`, {bad: true});
            sources = [];
        }
        if (keepSelection !== null) currentId = keepSelection;
        if (currentId !== -1 && !sources.some((item) => item.id === currentId)) {
            // 库是空的（或选中的那条没了）→ 直接把表单开成新建草稿，
            // 否则 Apply 会按在一个「没有 id」的表单上，什么也不会发生。
            currentId = sources.length ? sources[0].id : -1;
        }
        renderList();
        if (currentId !== null && currentId !== -1) {
            const source = sources.find((item) => item.id === currentId);
            currentForm = formFromSource(source);
            onSelected(source);
        } else if (currentId === -1 && currentForm.title === '') {
            currentForm = emptyForm();
        }
        renderForm();
        return sources;
    }

    addButton.addEventListener('click', startDraft);

    formEl.addEventListener('submit', async (event) => {
        event.preventDefault();
        const body = formBody();
        if (!body.title || !body.source_path) {
            toast('title and source path are required', {bad: true});
            return;
        }
        try {
            if (currentId === -1) {
                const created = await api.createSource(body);
                toast(`import source created (id=${created.id})`);
                await reload(created.id);
            } else if (currentId !== null) {
                await api.patchSource(currentId, body);
                toast('import source saved');
                await reload(currentId);
            }
        } catch (error) {
            toast(`cannot save the import source: ${error}`, {bad: true});
        }
    });

    resetButton.addEventListener('click', () => {
        if (currentId === -1) {
            currentForm = emptyForm();
        } else if (currentId !== null) {
            const source = sources.find((item) => item.id === currentId);
            currentForm = formFromSource(source);
        }
        renderForm();
    });

    deleteButton.addEventListener('click', async () => {
        if (currentId === null || currentId === -1) return;
        if (!await confirm(`Delete the import source "${currentForm.title || currentId}"?`, 'Delete')) return;
        try {
            await api.deleteSource(currentId);
            toast('import source deleted');
            currentId = null;
            await reload();
        } catch (error) {
            toast(`cannot delete the import source: ${error}`, {bad: true});
        }
    });

    /* ---------------------------------------------------------------- 对外 */
    return {
        async open() {
            await reload(currentId);
            renderForm();
        },
        /** 后端（CLI / 别的界面）改了源之后重读。 */
        reload,
    };
}
