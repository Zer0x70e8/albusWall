/*
 * views/tags.js —— 标签页：整棵标签树 + 整理动作（新建 / 改名 / 删除）。
 *
 * 对应 Qt 的 albuswall/ui/window/tagbar.py（树弹窗）+ dialog/tag_edit_dialog.py
 * + presenter/tag_editor_presenter.py。Qt 那边把「标签结构编辑」拆成一个独立
 * presenter（新建 / 重命名 / 删除 + 有子标签时二次确认级联），Web 这边就是这一页：
 *
 *   点标签名 …… 收起本页、按这个标签过滤当前相册（与搜索栏选中建议同一条路）
 *   +        …… 在那一行下面新建子标签（页顶的 + 是新建根标签）
 *   ✎        …… 改名（预填当前显示名，与 Qt 的 TagEditDialog 同一形态）
 *   ✕        …… 软删；有子标签时先问一句「连子标签一起删吗」
 *
 * 纯视图：只画数据 + 发意图，真正读写都在 app.js（与 views/album.js 同一个约定）。
 *
 * 触屏那一侧（手机）：三个整理动作**一直显示**（它们原先只在 hover 时浮出来，
 * 手机上根本没有 hover，等于没有按钮），行首多一颗展开 / 收起的小箭头。
 */

import {el, clear} from '../dom.js';

/**
 * @param {object} handlers
 * @param {(tag: object) => void} handlers.onSelect       点标签名（过滤）
 * @param {(parent: object|null) => void} handlers.onCreate  新建（null = 根标签）
 * @param {(tag: object) => void} handlers.onRename        改名
 * @param {(tag: object) => void} handlers.onDelete        删除
 * @param {() => void} handlers.onReload                   重读标签树
 */
export function initTags({onSelect, onCreate, onRename, onDelete, onReload}) {
    const treeEl = document.getElementById('tag-tree');
    const addButton = document.getElementById('tags-add');
    const reloadButton = document.getElementById('tags-reload');

    addButton.addEventListener('click', () => onCreate(null));
    reloadButton.addEventListener('click', () => onReload());

    /** 最近一次渲染的树（标题栏里的条数用它）。 */
    let payload = {roots: [], orphans: [], total: 0};
    /** 收起来的那几支（uuid）：默认全展开，手机上点一下收起一长串。 */
    const collapsed = new Set();

    function render(next) {
        payload = next || {roots: [], orphans: [], total: 0};
        clear(treeEl);

        if (!payload.roots.length) {
            treeEl.append(el('p', {class: 'tag-tree-empty',
                text: 'No tag in this library yet — press + to create one.'}));
        } else {
            treeEl.append(branch(payload.roots));
        }

        // 父链挂在软删标签下的那些：不是根，也不是不存在，单独说一句
        if (payload.orphans && payload.orphans.length) {
            treeEl.append(el('div', {class: 'tag-orphans'},
                el('p', {class: 'tag-orphans-title',
                    text: `${payload.orphans.length} tag(s) sit under a deleted parent:`}),
                el('p', {class: 'tag-orphans-list',
                    text: payload.orphans.map((tag) => `#${tag.label}`).join('  ')}),
            ));
        }
    }

    /** 一层标签（含子层）。 */
    function branch(nodes) {
        const list = el('ul', {class: 'tag-level'});
        for (const node of nodes) list.append(row(node));
        return list;
    }

    function row(node) {
        const label = node.label || node.name || '';
        const children = node.children || [];
        const item = el('li', {class: 'tag-node', dataset: {uuid: node.uuid}});

        const line = el('div', {class: 'tag-line'},
            // 展开 / 收起：树一大就得能收起来（手机上尤其），但默认是展开的
            children.length
                ? el('button', {
                    class: 'tag-caret', type: 'button',
                    text: collapsed.has(node.uuid) ? '\u25B8' : '\u25BE',
                    title: collapsed.has(node.uuid)
                        ? `Expand “${label}” (${children.length} child tag(s))`
                        : `Collapse “${label}”`,
                    onclick: () => {
                        if (collapsed.has(node.uuid)) collapsed.delete(node.uuid);
                        else collapsed.add(node.uuid);
                        render(payload);
                    },
                })
                : el('span', {class: 'tag-caret-pad'}),
            el('button', {
                class: 'tag-name', type: 'button',
                title: `Filter “${label}” (${node.asset_count} asset(s))`,
                onclick: () => onSelect(node),
            },
            el('span', {text: `#${label}`}),
            el('span', {class: 'tag-count', text: String(node.asset_count ?? 0)}),
            ),
            el('span', {class: 'spacer'}),
            el('button', {
                class: 'tag-action', type: 'button', text: '+',
                title: `New tag under “${label}”`,
                onclick: () => onCreate(node),
            }),
            el('button', {
                class: 'tag-action', type: 'button', text: '\u270E',
                title: `Rename “${label}”`,
                onclick: () => onRename(node),
            }),
            el('button', {
                class: 'tag-action danger', type: 'button', text: '\u2715',
                title: `Delete “${label}”`,
                onclick: () => onDelete(node),
            }),
        );
        item.append(line);

        if (children.length && !collapsed.has(node.uuid)) item.append(branch(children));
        return item;
    }

    return {
        render,
        /** 标签总数（标题栏副标题用）。 */
        get count() {
            return payload.total ?? 0;
        },
    };
}
