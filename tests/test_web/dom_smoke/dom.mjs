/* A very small DOM implementation, just enough to run the web UI's ES modules
 * under Node for a smoke test (no browser, no jsdom). */

const VOID = new Set(['meta', 'link', 'img', 'input', 'hr', 'br', 'source', 'track']);

export class Node {
    constructor() {
        this.childNodes = [];
        this.parentNode = null;
    }
    get children() {
        return this.childNodes.filter((n) => n instanceof Element);
    }
}

export class Text extends Node {
    constructor(data) {
        super();
        this.data = String(data);
    }
    get textContent() { return this.data; }
    set textContent(v) { this.data = String(v); }
}

class ClassList {
    constructor(el) { this.el = el; }
    _list() {
        return (this.el.getAttribute('class') || '').split(/\s+/).filter(Boolean);
    }
    _write(list) { this.el.setAttribute('class', list.join(' ')); }
    add(...names) {
        const list = this._list();
        for (const n of names) if (!list.includes(n)) list.push(n);
        this._write(list);
    }
    remove(...names) { this._write(this._list().filter((n) => !names.includes(n))); }
    contains(name) { return this._list().includes(name); }
    toggle(name, force) {
        const has = this.contains(name);
        const want = force === undefined ? !has : Boolean(force);
        if (want) this.add(name); else this.remove(name);
        return want;
    }
    get length() { return this._list().length; }
}

export class Element extends Node {
    constructor(tag, doc) {
        super();
        this.tagName = String(tag).toUpperCase();
        this.ownerDocument = doc;
        this.attrs = new Map();
        this._listeners = new Map();
        this.style = {setProperty(name, value) { this[name] = value; }, removeProperty(name) { delete this[name]; }};
        this.classList = new ClassList(this);
        this.dataset = new Proxy({}, {
            get: (_t, key) => this.getAttribute(`data-${camelToKebab(String(key))}`) ?? undefined,
            set: (_t, key, value) => {
                this.setAttribute(`data-${camelToKebab(String(key))}`, value);
                return true;
            },
            has: (_t, key) => this.attrs.has(`data-${camelToKebab(String(key))}`),
        });
        this.hidden = false;
        this.value = '';
        this.checked = false;
        this.disabled = false;
        this.src = '';
        this.title = '';
        this.type = '';
        this.id = '';
        this.offsetHeight = 40;
        this.offsetWidth = 100;
        this.clientHeight = 400;
        this.clientWidth = 100;
        this.scrollHeight = 400;
        this.scrollTop = 0;
        this.isContentEditable = false;
        this.paused = true;
        this.loadCount = 0;         // 媒体元素的 `load()` 被调了几次（见 load()）
    }
    // ---- attributes ----
    setAttribute(name, value) { this.attrs.set(name, String(value)); }
    getAttribute(name) {
        if (this.attrs.has(name)) return this.attrs.get(name);
        // 浏览器里 type / value / checked / hidden … 是**反射**属性；
        // 代码里 `el('input', {type: 'checkbox'})` 写的是 property，所以这里兜一层。
        const reflected = {type: 'type', value: 'value', id: 'id'}[name];
        if (reflected && this[reflected]) return String(this[reflected]);
        if (name === 'checked') return this.checked ? 'true' : null;
        if (name === 'hidden') return this.hidden ? 'true' : null;
        if (name === 'disabled') return this.disabled ? 'true' : null;
        return null;
    }
    hasAttribute(name) { return this.attrs.has(name); }
    removeAttribute(name) {
        this.attrs.delete(name);
        // 浏览器里 `src` 是**反射**属性：content attribute 删掉之后读回来是空串。
        // 详情页「停止下载」就是靠 removeAttribute('src') + load() 判定的。
        if (name === 'src' && typeof this.src === 'string') this.src = '';
    }
    get className() { return this.getAttribute('class') ?? ''; }
    set className(v) { this.setAttribute('class', v); }
    // ---- tree ----
    append(...nodes) {
        for (const node of nodes) {
            if (node === null || node === undefined) continue;
            const child = node instanceof Node ? node : new Text(node);
            if (child.parentNode) child.parentNode.removeChild(child);
            child.parentNode = this;
            this.childNodes.push(child);
        }
    }
    removeChild(node) {
        const index = this.childNodes.indexOf(node);
        if (index >= 0) this.childNodes.splice(index, 1);
        node.parentNode = null;
    }
    replaceChildren(...nodes) {
        for (const child of [...this.childNodes]) this.removeChild(child);
        this.append(...nodes);
    }
    remove() { if (this.parentNode) this.parentNode.removeChild(this); }
    replaceWith(node) {
        const parent = this.parentNode;
        if (!parent) return;
        const index = parent.childNodes.indexOf(this);
        parent.removeChild(this);
        if (node instanceof Node) {
            node.parentNode = parent;
            parent.childNodes.splice(index, 0, node);
        }
    }
    get textContent() {
        return this.childNodes.map((n) => n.textContent).join('');
    }
    set textContent(v) { this.replaceChildren(new Text(v)); }
    contains(node) {
        let current = node;
        while (current) {
            if (current === this) return true;
            current = current.parentNode;
        }
        return false;
    }
    // ---- selectors ----
    matches(selector) {
        return selector.split(',').some((part) => matchChain(this, part.trim()));
    }
    closest(selector) {
        let current = this;
        while (current instanceof Element) {
            if (current.matches(selector)) return current;
            current = current.parentNode;
        }
        return null;
    }
    querySelector(selector) {
        return this.querySelectorAll(selector)[0] ?? null;
    }
    querySelectorAll(selector) {
        const found = [];
        const walk = (node) => {
            for (const child of node.children) {
                if (child.matches(selector)) found.push(child);
                walk(child);
            }
        };
        walk(this);
        return found;
    }
    // ---- events ----
    addEventListener(type, fn) {
        if (!this._listeners.has(type)) this._listeners.set(type, []);
        this._listeners.get(type).push(fn);
    }
    removeEventListener(type, fn) {
        const list = this._listeners.get(type) || [];
        const index = list.indexOf(fn);
        if (index >= 0) list.splice(index, 1);
    }
    dispatchEvent(event) {
        event.target = event.target ?? this;
        event.currentTarget = this;
        event.preventDefault = event.preventDefault ?? (() => { event.defaultPrevented = true; });
        event.stopPropagation = event.stopPropagation ?? (() => { event._stopped = true; });
        let current = this;
        while (current) {
            for (const fn of [...(current._listeners?.get(event.type) || [])]) fn(event);
            if (event._stopped) break;
            current = current.parentNode;
        }
        if (!event._stopped && this.ownerDocument) {
            const doc = this.ownerDocument;
            for (const fn of [...(doc._listeners.get(event.type) || [])]) fn(event);
            if (!event._stopped) {
                for (const fn of [...(globalThis.__windowListeners.get(event.type) || [])]) fn(event);
            }
        }
        return !event.defaultPrevented;
    }
    click() { this.dispatchEvent({type: 'click', target: this}); }
    focus() {}
    select() {}
    scrollIntoView() {}
    getBoundingClientRect() { return {top: 0, left: 0, right: 100, bottom: 40, width: 100, height: 40}; }
    play() { this.paused = false; return Promise.resolve(); }
    pause() { this.paused = true; }
    /** 媒体元素重新走一遍资源选择：真浏览器里这一步才会把在途下载停掉。 */
    load() { this.loadCount += 1; }
}

function camelToKebab(name) {
    return name.replace(/[A-Z]/g, (ch) => `-${ch.toLowerCase()}`);
}

/** Match one compound selector (`tag#id.class[attr="v"][attr]:not(.x)`) against a node. */
function matchCompound(node, compound) {
    if (!(node instanceof Element)) return false;
    let rest = compound;
    const nots = [];
    rest = rest.replace(/:not\(([^)]*)\)/g, (_m, inner) => { nots.push(inner); return ''; });
    for (const not of nots) if (matchCompound(node, not)) return false;

    const tagMatch = rest.match(/^[a-zA-Z][\w-]*/);
    if (tagMatch) {
        if (node.tagName !== tagMatch[0].toUpperCase()) return false;
        rest = rest.slice(tagMatch[0].length);
    }
    for (const m of rest.matchAll(/#([\w-]+)/g)) {
        if (node.id !== m[1]) return false;
    }
    for (const m of rest.matchAll(/\.([\w-]+)/g)) {
        if (!node.classList.contains(m[1])) return false;
    }
    for (const m of rest.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)) {
        const [, name, value] = m;
        if (name === 'checked') { if (value === undefined ? !node.checked : String(node.checked) !== value) return false; }
        else if (value === undefined) { if (!node.hasAttribute(name)) return false; }
        else if (node.getAttribute(name) !== value) return false;
    }
    return true;
}

/** Match a descendant chain (`#a b.c`) against a node. */
function matchChain(node, selector) {
    const parts = selector.split(/\s+/).filter(Boolean);
    if (!matchCompound(node, parts[parts.length - 1])) return false;
    let current = node.parentNode;
    for (let i = parts.length - 2; i >= 0; i -= 1) {
        while (current && !matchCompound(current, parts[i])) current = current.parentNode;
        if (!current) return false;
        current = current.parentNode;
    }
    return true;
}

export class Document {
    constructor() {
        this._listeners = new Map();
        this.documentElement = null;
        this.title = '';
        this.fullscreenElement = null;
    }
    addEventListener(type, fn) {
        if (!this._listeners.has(type)) this._listeners.set(type, []);
        this._listeners.get(type).push(fn);
    }
    createElement(tag) { return new Element(tag, this); }
    createTextNode(text) { return new Text(text); }
    createDocumentFragment() {
        const fragment = new Element('#fragment', this);
        return fragment;
    }
    getElementById(id) { return this.querySelector(`#${id}`); }
    querySelector(selector) { return this.documentElement?.querySelector(selector) ?? null; }
    querySelectorAll(selector) { return this.documentElement?.querySelectorAll(selector) ?? []; }
    exitFullscreen() { this.fullscreenElement = null; }
}

/** Parse the page shell (our own well-formed markup) into a Document. */
export function parseHTML(html) {
    const doc = new Document();
    const root = new Element('#root', doc);
    const stack = [root];
    let rest = html.replace(/<!--[\s\S]*?-->/g, '').replace(/<!DOCTYPE[^>]*>/i, '');

    const titleMatch = rest.match(/<title>([\s\S]*?)<\/title>/i);
    if (titleMatch) doc.title = titleMatch[1].trim();

    const token = /<(\/?)([a-zA-Z][\w-]*)((?:\s+[\w:@-]+(?:\s*=\s*"[^"]*")?)*)\s*(\/?)>|([^<]+)/g;
    let match;
    while ((match = token.exec(rest)) !== null) {
        const [, closing, tag, attrText, selfClose, text] = match;
        if (text !== undefined) {
            if (text.trim()) stack[stack.length - 1].append(new Text(text));
            continue;
        }
        const name = tag.toLowerCase();
        if (closing) {
            for (let i = stack.length - 1; i > 0; i -= 1) {
                if (stack[i].tagName === name.toUpperCase()) {
                    stack.length = i;
                    break;
                }
            }
            continue;
        }
        const element = new Element(name, doc);
        for (const attr of (attrText || '').matchAll(/([\w:@-]+)(?:\s*=\s*"([^"]*)")?/g)) {
            element.setAttribute(attr[1], attr[2] ?? '');
        }
        if (element.getAttribute('id')) element.id = element.getAttribute('id');
        // 把几个常见的反射属性同步成 property（浏览器里那是一条反射关系）
        for (const flag of ['hidden', 'disabled', 'checked']) {
            if (element.hasAttribute(flag)) element[flag] = true;
        }
        if (element.hasAttribute('selected')) element.selected = true;
        stack[stack.length - 1].append(element);
        if (!VOID.has(name) && !selfClose) stack.push(element);
    }
    doc.documentElement = root.children.find((child) => child.tagName === 'HTML') ?? root;
    doc.body = doc.documentElement.querySelector('body') ?? doc.documentElement;
    return doc;
}

export function installGlobals(doc) {
    globalThis.__windowListeners = new Map();
    globalThis.document = doc;
    const location = {href: 'http://127.0.0.1:8730/'};
    globalThis.window = {
        addEventListener: (type, fn) => {
            if (!globalThis.__windowListeners.has(type)) globalThis.__windowListeners.set(type, []);
            globalThis.__windowListeners.get(type).push(fn);
        },
        CSS: {escape: (value) => String(value)},
        innerWidth: 1400,
        innerHeight: 900,
        location,
        history: {
            replaceState: (_state, _title, url) => {
                window.location.href = `http://127.0.0.1:8730${url}`;
            },
        },
    };
    globalThis.location = location;
    globalThis.HTMLElement = Element;
    globalThis.Node = Node;
    globalThis.Element = Element;
    globalThis.IntersectionObserver = class {
        constructor(cb) { this.cb = cb; }
        observe() {}
        disconnect() {}
    };
    globalThis.ResizeObserver = class {
        constructor(cb) { this.cb = cb; }
        observe() {}
        disconnect() {}
    };
    globalThis.requestAnimationFrame = (fn) => setTimeout(() => fn(0), 0);
    globalThis.getComputedStyle = () => ({gridTemplateColumns: 'repeat(4, 1fr)'});
}
