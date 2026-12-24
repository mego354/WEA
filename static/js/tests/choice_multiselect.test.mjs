import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const scriptPath = path.resolve('static/js/choice_multiselect.js');
const scriptCode = fs.readFileSync(scriptPath, 'utf8');

function createFakeDom(prefix, fieldName, optionsList = []) {
    const listeners = new Map();
    const docListeners = new Map();

    function makeEl(tag, id = '', attrs = {}) {
        const el = {
            tagName: tag.toUpperCase(),
            id,
            value: '',
            textContent: '',
            _innerHTML: '',
            get innerHTML() { return this._innerHTML; },
            set innerHTML(v) { this._innerHTML = String(v); if (!v) this.children = []; },
            checked: false,
            dataset: {},
            attributes: new Map(Object.entries(attrs)),
            children: [],
            parentNode: null,
            classList: {
                _set: new Set(),
                add(...c) { c.forEach(x => this._set.add(x)); },
                remove(...c) { c.forEach(x => this._set.delete(x)); },
                toggle(x, force) {
                    if (force === undefined) {
                        if (this._set.has(x)) this._set.delete(x);
                        else this._set.add(x);
                    } else if (force) this._set.add(x);
                    else this._set.delete(x);
                },
                contains(x) { return this._set.has(x); },
            },
            getAttribute(k) { return this.attributes.has(k) ? this.attributes.get(k) : null; },
            setAttribute(k, v) { this.attributes.set(k, String(v)); },
            addEventListener(ev, fn) {
                if (!listeners.has(el)) listeners.set(el, new Map());
                const m = listeners.get(el);
                if (!m.has(ev)) m.set(ev, []);
                m.get(ev).push(fn);
            },
            dispatchEvent(ev) {
                const m = listeners.get(el);
                if (m && m.has(ev.type)) m.get(ev.type).forEach(fn => fn(ev));
            },
            appendChild(child) {
                child.parentNode = el;
                el.children.push(child);
                return child;
            },
            remove() {
                if (el.parentNode) {
                    el.parentNode.children = el.parentNode.children.filter(c => c !== el);
                    el.parentNode = null;
                }
            },
            contains(target) {
                if (target === el) return true;
                return el.children.some(c => c.contains && c.contains(target));
            },
            closest(sel) {
                let curr = el;
                while (curr) {
                    if (sel === '.choice-ms-option' && curr.classList.contains('choice-ms-option')) return curr;
                    curr = curr.parentNode;
                }
                return null;
            },
            querySelector(sel) {
                return el.querySelectorAll(sel)[0] || null;
            },
            querySelectorAll(sel) {
                const out = [];
                const walk = (node) => {
                    for (const ch of node.children) {
                        if (sel === '.choice-ms-option' && ch.classList.contains('choice-ms-option')) out.push(ch);
                        else if (sel === '.choice-ms-option:not(.hidden)' && ch.classList.contains('choice-ms-option') && !ch.classList.contains('hidden')) out.push(ch);
                        else if (sel === '.option-check' && ch.classList.contains('option-check')) out.push(ch);
                        else if (sel === '.choice-ms-cb' && ch.classList.contains('choice-ms-cb')) out.push(ch);
                        else if (sel.startsWith('input[name=')) {
                            const m = sel.match(/name="([^"]+)"/);
                            if (m && ch.tagName === 'INPUT' && ch.getAttribute('name') === m[1]) out.push(ch);
                            // Also parse synthetic innerHTML hidden inputs created by addChip
                            if (m && ch.innerHTML && ch.innerHTML.includes(`name="${m[1]}"`)) {
                                const vm2 = ch.innerHTML.match(/value="([^"]*)"/);
                                if (vm2) out.push({ value: vm2[1] });
                            }
                        } else if (sel.startsWith('[data-choice-val=')) {
                            const m = sel.match(/\[data-choice-val="([^"]+)"\]/);
                            if (m && ch.getAttribute('data-choice-val') === m[1]) out.push(ch);
                        }
                        walk(ch);
                    }
                };
                walk(el);
                return out;
            },
        };
        return el;
    }

    const byId = new Map();
    const reg = (el) => { if (el.id) byId.set(el.id, el); return el; };

    const wrapper = reg(makeEl('div', `${prefix}_choice_wrapper`));
    const input = reg(makeEl('input', `${prefix}_search_choice_input`));
    const dropdown = reg(makeEl('div', `${prefix}_search_choice_dropdown`));
    dropdown.classList.add('hidden');
    const optionsEl = reg(makeEl('div', `${prefix}_choice_options_list`));
    const chips = reg(makeEl('div', `${prefix}_selected_choices_chips`));
    const container = reg(makeEl('div', `${prefix}_choice_container`));
    const clearBtn = reg(makeEl('button', `${prefix}_choice_clear_btn`));
    clearBtn.classList.add('hidden');
    const countBadge = reg(makeEl('span', `${prefix}_choice_count_badge`));
    countBadge.classList.add('hidden');
    const emptyState = reg(makeEl('div', `${prefix}_choice_empty_state`));
    emptyState.classList.add('hidden');
    const selectAllBtn = reg(makeEl('button', `${prefix}_choice_select_all_btn`));

    optionsList.forEach(o => {
        const row = makeEl('div', '', { 'data-value': o.value, 'data-label': o.label });
        row.classList.add('choice-ms-option');
        const cb = makeEl('input');
        cb.classList.add('choice-ms-cb');
        const chk = makeEl('span');
        chk.classList.add('option-check');
        chk.classList.add('hidden');
        row.appendChild(cb);
        row.appendChild(chk);
        optionsEl.appendChild(row);
    });
    dropdown.appendChild(optionsEl);
    container.appendChild(input);
    container.appendChild(dropdown);
    wrapper.appendChild(chips);
    wrapper.appendChild(container);

    const document = {
        getElementById: (id) => byId.get(id) || null,
        createElement: (tag) => makeEl(tag),
        addEventListener: (ev, fn) => {
            if (!docListeners.has(ev)) docListeners.set(ev, []);
            docListeners.get(ev).push(fn);
        },
        querySelectorAll: () => [],
    };
    const windowObj = { document, CustomEvent: function(t, o) { return { type: t, ...o }; } };
    vm.runInNewContext(scriptCode, { window: windowObj, document, setTimeout, clearTimeout, URL, fetch: async () => ({ ok: true, json: async () => ({ results: [] }) }) });

    return { window: windowObj, document, input, dropdown, optionsEl, chips, clearBtn, countBadge, emptyState, selectAllBtn, docListeners };
}

test('ChoiceMultiselect supports Arabic-normalized search, Select All, Clear All, count badge, and idempotent init', () => {
    const env = createFakeDom('cat', 'category', [
        { value: 'HH', label: 'فئة HH' },
        { value: 'HM', label: 'فئة HM' },
        { value: 'MM', label: 'إبراهيم MM' },
    ]);
    let changes = 0;
    const api = env.window.initChoiceMultiselect({
        componentId: 'cat',
        fieldName: 'category',
        onChangeCallback: () => { changes += 1; },
        aliasAccountType: true,
    });
    // Idempotent second init returns same API without re-binding listeners
    const api2 = env.window.initChoiceMultiselect({ componentId: 'cat', fieldName: 'category' });
    assert.strictEqual(api, api2);
    assert.strictEqual(env.window.ERPAccountTypeInstances.cat, api);

    // Arabic normalization: 'ابراهيم' matches 'إبراهيم MM'
    assert.equal(env.window.ERPChoiceMultiselect.matchesQuery('إبراهيم MM', 'ابراهيم'), true);

    // Add 2 chips & verify badge + Clear All visibility
    api.addChip('HH', 'فئة HH');
    api.addChip('HM', 'فئة HM');
    assert.deepEqual(Array.from(api.getSelectedValues()), ['HH', 'HM']);
    assert.equal(env.countBadge.textContent, '2');
    assert.equal(env.countBadge.classList.contains('hidden'), false);
    assert.equal(env.clearBtn.classList.contains('hidden'), false);
    assert.equal(changes, 2);

    // Select All visible adds remaining MM without duplicating HH/HM
    api.selectAllVisible();
    assert.deepEqual(Array.from(api.getSelectedValues()), ['HH', 'HM', 'MM']);
    assert.equal(env.countBadge.textContent, '3');

    // Remove single chip
    api.removeChip('HM');
    assert.deepEqual(Array.from(api.getSelectedValues()), ['HH', 'MM']);
    assert.equal(env.countBadge.textContent, '2');

    // Clear All empties selection & hides badge
    api.clearAll();
    assert.deepEqual(Array.from(api.getSelectedValues()), []);
    assert.equal(env.countBadge.classList.contains('hidden'), true);
    assert.equal(env.clearBtn.classList.contains('hidden'), true);
});
