/*
 * ui.js —— 全局的两个反馈通道：toast（提示条）与 dialog（确认 / 输入框）。
 *
 * 对应 Qt 那边的 WindowToast 与 QInputDialog / QMessageBox：
 *   - toast 是全应用唯一的操作反馈通道（成功 / 失败都走它，错误用红边）；
 *   - dialog 是模态的，Esc 取消、Enter 确认。
 */

/* ============================================================================
 *  Toast
 * ============================================================================ */
let toastTimer = null;

/** 弹一条提示。`bad: true` = 错误（红色描边），其余是普通提示。 */
export function toast(message, {bad = false, ms = 3200} = {}) {
    const node = document.getElementById('toast');
    if (!node) return;
    node.textContent = String(message ?? '');
    node.classList.toggle('bad', Boolean(bad));
    node.hidden = false;
    // 重启入场动画：先把动画掐掉再加一遍
    node.style.animation = 'none';
    void node.offsetWidth;
    node.style.animation = '';
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => {
        node.hidden = true;
    }, ms);
}

/* ============================================================================
 *  Dialog（模态：确认 / 输入）
 * ============================================================================
 *  监听器只在**第一次**打开时装一遍（用 `addEventListener` 而不是 `onsubmit =`：
 *  后者每次调用都会覆盖，前者不会，但重复装会叠加），每次打开只换「提交时做什么」。
 * ============================================================================ */
let settle = null;
let submitAction = null;
let wired = false;

function elements() {
    return {
        backdrop: document.getElementById('dialog-backdrop'),
        form: document.getElementById('dialog'),
        title: document.getElementById('dialog-title'),
        input: document.getElementById('dialog-input'),
        fields: document.getElementById('dialog-fields'),
        hint: document.getElementById('dialog-hint'),
        ok: document.getElementById('dialog-ok'),
        cancel: document.getElementById('dialog-cancel'),
    };
}

function wire() {
    if (wired) return;
    wired = true;
    const {backdrop, form, cancel} = elements();
    form.addEventListener('submit', (event) => {
        event.preventDefault();
        if (submitAction) submitAction();
    });
    cancel.addEventListener('click', () => closeDialog(null));
    backdrop.addEventListener('click', (event) => {
        if (event.target === backdrop) closeDialog(null);
    });
}

function closeDialog(result) {
    elements().backdrop.hidden = true;
    const resolve = settle;
    settle = null;
    submitAction = null;
    if (resolve) resolve(result);
}

/** 打开模态框，返回 Promise：输入文本 → 该文本（取消 → `null`）。 */
export function askText(title, initial = '', okText = 'OK') {
    wire();
    const {backdrop, input, fields, hint, ok, title: titleEl} = elements();
    titleEl.textContent = title;
    if (hint) {
        hint.hidden = true;
        hint.textContent = '';
    }
    if (fields) {
        fields.hidden = true;
        fields.replaceChildren();
    }
    input.hidden = false;
    input.value = initial ?? '';
    ok.textContent = okText;
    backdrop.hidden = false;
    submitAction = () => {
        const value = input.value.trim();
        if (!value) return;             // 空标题不算提交：与 Qt 的 QInputDialog 一致
        closeDialog(value);
    };
    // 让输入框拿到焦点并选中全文
    requestAnimationFrame(() => {
        input.focus();
        input.select();
    });
    return new Promise((resolve) => {
        settle = resolve;
    });
}

/**
 * 多字段表单（如「新建相册」：标题 + 描述）。
 *
 * `fields` 是 `[{name, placeholder, value, type}]`；返回 `{name: 值}`，
 * 取消 → `null`。**第一项为空不提交**（与 `askText` 那条"空标题不算提交"同源）；
 * `validate(values)` 给了就由它决定能不能提交（返回错误文案 = 拦下并提示）。
 */
export function askForm(title, fields, okText = 'OK', validate = null) {
    wire();
    const {backdrop, input, fields: box, hint, ok, title: titleEl} = elements();
    titleEl.textContent = title;
    if (hint) {
        hint.hidden = true;
        hint.textContent = '';
    }
    input.hidden = true;
    if (box) {
        box.replaceChildren();
        box.hidden = false;
    }
    const nodes = new Map();
    for (const field of fields) {
        const node = document.createElement('input');
        node.className = 'input';
        node.type = field.type || 'text';
        node.autocomplete = 'off';
        node.placeholder = field.placeholder || field.name || '';
        node.value = field.value ?? '';
        if (box) box.append(node);
        nodes.set(field.name, node);
    }
    ok.textContent = okText;
    backdrop.hidden = false;
    submitAction = () => {
        const values = {};
        for (const [name, node] of nodes) values[name] = node.value.trim();
        const first = fields.length ? values[fields[0].name] : '';
        if (!first) return;                     // 空标题不算提交
        if (validate) {
            const error = validate(values);
            if (error) {
                if (hint) {
                    hint.textContent = String(error);
                    hint.hidden = false;
                }
                return;
            }
        }
        closeDialog(values);
    };
    requestAnimationFrame(() => {
        const firstNode = nodes.values().next().value;
        if (firstNode) {
            firstNode.focus();
            firstNode.select?.();
        }
    });
    return new Promise((resolve) => {
        settle = resolve;
    });
}

/** 打开模态框，返回 Promise：`true` = 确认，`false` = 取消。 */
export function confirm(title, okText = 'OK') {
    wire();
    const {backdrop, input, hint, ok, title: titleEl} = elements();
    titleEl.textContent = title;
    if (hint) {
        hint.hidden = true;
        hint.textContent = '';
    }
    input.hidden = true;
    const {fields: box} = elements();
    if (box) {
        box.hidden = true;
        box.replaceChildren();
    }
    ok.textContent = okText;
    backdrop.hidden = false;
    submitAction = () => closeDialog(true);
    requestAnimationFrame(() => ok.focus());
    return new Promise((resolve) => {
        settle = resolve;
    });
}

/** 对话框开着吗（键盘处理据此让路：模态框在，全局键位不该抢键）。 */
export function dialogOpen() {
    return settle !== null;
}

/** Esc：关掉当前对话框（取消）。 */
export function cancelDialog() {
    if (settle !== null) closeDialog(null);
}
