/**
 * Shared Reusable Choice Multiselect Component (Local + Remote AJAX)
 * - Visible checkboxes, Arabic-normalized local search, optional remote AJAX search
 * - Select All (local options only; disabled on unbounded remote datasets), Clear All
 * - Selected-count badge, chip list with individual removal, keyboard navigation
 * - Single delegated outside-click / Escape listener (zero listener leaks on re-init)
 * - Touch-friendly min-h-[38px] targets and RTL-safe z-[70] dropdowns for filter drawers
 */
(function (global) {
    'use strict';

    if (!global.ERPChoiceMultiselectInstances) {
        global.ERPChoiceMultiselectInstances = {};
    }
    if (!global.ERPAccountTypeInstances) {
        global.ERPAccountTypeInstances = {};
    }

    const activeDropdownRegistry = new Map();
    let globalDelegatedBound = false;

    function escapeHtml(text) {
        if (text == null) return '';
        return String(text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    function cssEscape(val) {
        if (global.CSS && typeof global.CSS.escape === 'function') {
            return global.CSS.escape(String(val));
        }
        return String(val).replace(/["\\]/g, '\\$&');
    }

    function normalizeText(value) {
        if (!value) return '';
        if (typeof global.normalizeArabicSearch === 'function') {
            return global.normalizeArabicSearch(String(value));
        }
        return String(value)
            .toLowerCase()
            .replace(/[\u064B-\u065F\u0670\u0640]/g, '')
            .replace(/[\u0622\u0623\u0625\u0671]/g, '\u0627')
            .replace(/\u0629/g, '\u0647')
            .replace(/\u0649/g, '\u064A')
            .replace(/\s+/g, ' ')
            .trim();
    }

    function matchesQuery(candidate, query) {
        if (typeof global.matchesNormalizedArabic === 'function') {
            return global.matchesNormalizedArabic(candidate, query);
        }
        const nq = normalizeText(query);
        if (!nq) return true;
        const nc = normalizeText(candidate);
        return nq.split(' ').filter(Boolean).every(t => nc.includes(t));
    }

    function bindGlobalDelegatedListeners() {
        if (globalDelegatedBound || typeof document === 'undefined') return;
        globalDelegatedBound = true;

        document.addEventListener('click', function (e) {
            activeDropdownRegistry.forEach(entry => {
                if (!entry.dropdown || entry.dropdown.classList.contains('hidden')) return;
                if (entry.container && entry.container.contains(e.target)) return;
                if (entry.chipsContainer && entry.chipsContainer.contains(e.target)) return;
                entry.close();
            });
        });

        document.addEventListener('keydown', function (e) {
            if (e.key !== 'Escape') return;
            activeDropdownRegistry.forEach(entry => {
                if (entry.dropdown && !entry.dropdown.classList.contains('hidden')) {
                    entry.close();
                }
            });
        });
    }

    function initChoiceMultiselect(config) {
        if (!config || !config.componentId) return null;
        const prefix = config.componentId;
        const fieldName = config.fieldName || 'choice';
        const onChangeCallback = config.onChangeCallback;
        const searchUrl = (config.searchUrl || '').trim();
        const searchParam = (config.searchParam || 'q').trim() || 'q';
        const minChars = Number.isFinite(config.minChars) ? config.minChars : 0;
        const showSelectAll = !searchUrl && config.showSelectAll !== false;
        const aliasAccountType = Boolean(config.aliasAccountType);

        const wrapper = document.getElementById(`${prefix}_choice_wrapper`);
        const input = document.getElementById(`${prefix}_search_choice_input`);
        const dropdown = document.getElementById(`${prefix}_search_choice_dropdown`);
        const optionsList = document.getElementById(`${prefix}_choice_options_list`) || dropdown;
        const chipsContainer = document.getElementById(`${prefix}_selected_choices_chips`);
        const container = document.getElementById(`${prefix}_choice_container`);
        const clearBtn = document.getElementById(`${prefix}_choice_clear_btn`);
        const countBadge = document.getElementById(`${prefix}_choice_count_badge`);
        const emptyState = document.getElementById(`${prefix}_choice_empty_state`);
        const selectAllBtn = document.getElementById(`${prefix}_choice_select_all_btn`);
        const clearInlineBtn = document.getElementById(`${prefix}_choice_clear_inline_btn`);
        const spinner = document.getElementById(`${prefix}_choice_spinner`);
        const chevron = document.getElementById(`${prefix}_choice_chevron`);

        if (!input || !dropdown || !chipsContainer) return null;

        // Idempotent guard: never attach duplicate event listeners to the same DOM node
        if (wrapper && wrapper.dataset.choiceMsInitialized === '1' && global.ERPChoiceMultiselectInstances[prefix]) {
            return global.ERPChoiceMultiselectInstances[prefix];
        }
        if (wrapper) {
            wrapper.dataset.choiceMsInitialized = '1';
        }

        bindGlobalDelegatedListeners();

        let remoteTimer = null;
        let remoteAbort = null;
        let extraParams = Object.assign({}, config.extraParams || {});
        let activeSearchUrl = searchUrl;

        function setLoading(loading) {
            if (spinner) spinner.classList.toggle('hidden', !loading);
            if (chevron) chevron.classList.toggle('hidden', loading);
        }

        function openDropdown() {
            dropdown.classList.remove('hidden');
            input.setAttribute('aria-expanded', 'true');
        }

        function closeDropdown() {
            dropdown.classList.add('hidden');
            input.setAttribute('aria-expanded', 'false');
        }

        function notifyChange() {
            if (typeof onChangeCallback === 'string' && onChangeCallback && typeof global[onChangeCallback] === 'function') {
                global[onChangeCallback]();
            } else if (typeof onChangeCallback === 'function') {
                onChangeCallback();
            }
            if (wrapper && typeof CustomEvent === 'function') {
                wrapper.dispatchEvent(new CustomEvent('choice-multiselect:change', {
                    bubbles: true,
                    detail: { componentId: prefix, fieldName, values: getSelectedValues() },
                }));
            }
        }

        function getSelectedValues() {
            return Array.from(chipsContainer.querySelectorAll(`input[name="${cssEscape(fieldName)}"]`))
                .map(el => String(el.value));
        }

        function syncState() {
            const selected = new Set(getSelectedValues());
            if (clearBtn) {
                clearBtn.classList.toggle('hidden', selected.size === 0);
            }
            if (countBadge) {
                countBadge.textContent = String(selected.size);
                countBadge.classList.toggle('hidden', selected.size === 0);
            }
            optionsList.querySelectorAll('.choice-ms-option').forEach(opt => {
                const val = String(opt.getAttribute('data-value') || '');
                const check = opt.querySelector('.option-check');
                const cb = opt.querySelector('.choice-ms-cb');
                const isSel = selected.has(val);
                opt.setAttribute('aria-selected', isSel ? 'true' : 'false');
                opt.classList.toggle('bg-teal-50/70', isSel);
                opt.classList.toggle('font-bold', isSel);
                if (check) check.classList.toggle('hidden', !isSel);
                if (cb) cb.checked = isSel;
            });
        }

        function addChip(val, label, silent) {
            val = String(val == null ? '' : val).trim();
            if (!val) return;
            if (chipsContainer.querySelector(`[data-choice-val="${cssEscape(val)}"]`)) return;

            const displayLabel = label || val;
            const chip = document.createElement('span');
            chip.className = 'inline-flex items-center gap-1.5 px-2 py-0.5 rounded-lg bg-teal-50 text-teal-800 border border-teal-200 text-xs font-semibold shadow-2xs max-w-full';
            chip.setAttribute('data-choice-val', val);
            chip.innerHTML = `
                <input type="hidden" name="${escapeHtml(fieldName)}" value="${escapeHtml(val)}">
                <span class="truncate max-w-[170px]">${escapeHtml(displayLabel)}</span>
                <button type="button" data-remove-choice="${escapeHtml(val)}" class="text-teal-500 hover:text-rose-600 focus:outline-hidden inline-flex items-center shrink-0" title="إزالة" aria-label="إزالة ${escapeHtml(displayLabel)}">
                    <span class="material-symbols-outlined text-[13px] leading-none">close</span>
                </button>
            `;
            chipsContainer.appendChild(chip);
            syncState();
            if (!silent) notifyChange();
        }

        function removeChip(val, silent) {
            val = String(val == null ? '' : val).trim();
            const chip = chipsContainer.querySelector(`[data-choice-val="${cssEscape(val)}"]`);
            if (chip) {
                chip.remove();
                syncState();
                if (!silent) notifyChange();
            }
        }

        function clearAll(silent) {
            chipsContainer.innerHTML = '';
            input.value = '';
            if (!activeSearchUrl) {
                filterOptions('');
            }
            syncState();
            if (!silent) notifyChange();
        }

        function selectAllVisible(silent) {
            if (!showSelectAll) return;
            let added = 0;
            optionsList.querySelectorAll('.choice-ms-option:not(.hidden)').forEach(opt => {
                const val = String(opt.getAttribute('data-value') || '').trim();
                const label = opt.getAttribute('data-label') || val;
                if (val && !chipsContainer.querySelector(`[data-choice-val="${cssEscape(val)}"]`)) {
                    addChip(val, label, true);
                    added += 1;
                }
            });
            syncState();
            if (added > 0 && !silent) notifyChange();
        }

        function filterOptions(query) {
            let visibleCount = 0;
            optionsList.querySelectorAll('.choice-ms-option').forEach(opt => {
                const label = opt.getAttribute('data-label') || opt.getAttribute('data-value') || '';
                const val = opt.getAttribute('data-value') || '';
                const match = matchesQuery(`${label} ${val}`, query);
                opt.classList.toggle('hidden', !match);
                if (match) visibleCount += 1;
            });
            if (emptyState) {
                emptyState.classList.toggle('hidden', visibleCount > 0);
            }
        }

        function renderRemoteResults(items) {
            optionsList.innerHTML = '';
            const normalized = (Array.isArray(items) ? items : []).map(it => {
                const value = String(it.value != null ? it.value : (it.id != null ? it.id : ''));
                let label = it.label || it.name || it.text || value;
                if (it.code && !String(label).includes(String(it.code))) {
                    label = `${label} (${it.code})`;
                }
                return { value, label };
            }).filter(it => it.value !== '');

            if (!normalized.length) {
                if (emptyState) {
                    emptyState.textContent = 'لا توجد خيارات مطابقة.';
                    emptyState.classList.remove('hidden');
                }
                syncState();
                return;
            }
            if (emptyState) emptyState.classList.add('hidden');
            normalized.forEach(item => {
                const row = document.createElement('div');
                row.setAttribute('role', 'option');
                row.setAttribute('aria-selected', 'false');
                row.className = 'px-2.5 py-2 min-h-[36px] hover:bg-teal-50/60 cursor-pointer flex items-center justify-between gap-2 transition-colors choice-ms-option';
                row.setAttribute('data-value', item.value);
                row.setAttribute('data-label', item.label);
                row.innerHTML = `
                    <span class="flex items-center gap-2 min-w-0">
                        <input type="checkbox" tabindex="-1" class="pointer-events-none w-3.5 h-3.5 rounded border-slate-300 text-[#27bebe] shrink-0 choice-ms-cb">
                        <span class="font-medium text-slate-800 truncate">${escapeHtml(item.label)}</span>
                    </span>
                    <span class="material-symbols-outlined text-sm text-[#27bebe] hidden option-check shrink-0">check</span>
                `;
                optionsList.appendChild(row);
            });
            syncState();
        }

        async function fetchRemoteOptions(query) {
            if (!activeSearchUrl) return;
            const q = String(query || '').trim();
            if (minChars > 0 && q.length < minChars) {
                optionsList.innerHTML = '';
                if (emptyState) {
                    emptyState.textContent = `اكتب ${minChars} أحرف على الأقل للبحث...`;
                    emptyState.classList.remove('hidden');
                }
                return;
            }
            if (remoteAbort) {
                try { remoteAbort.abort(); } catch (_) {}
            }
            remoteAbort = typeof AbortController !== 'undefined' ? new AbortController() : null;
            setLoading(true);
            try {
                const urlObj = new URL(activeSearchUrl, global.location ? global.location.origin : 'http://localhost');
                if (q) urlObj.searchParams.set(searchParam, q);
                Object.keys(extraParams).forEach(k => {
                    const v = extraParams[k];
                    urlObj.searchParams.delete(k);
                    if (Array.isArray(v)) {
                        v.forEach(item => { if (item != null && String(item) !== '') urlObj.searchParams.append(k, String(item)); });
                    } else if (v != null && String(v) !== '') {
                        urlObj.searchParams.set(k, String(v));
                    }
                });
                const fetchOpts = {
                    headers: { 'X-Requested-With': 'XMLHttpRequest', 'X-Skip-Global-Loader': '1' },
                };
                if (remoteAbort) fetchOpts.signal = remoteAbort.signal;
                const resp = await fetch(urlObj.pathname + urlObj.search, fetchOpts);
                if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
                const data = await resp.json();
                const items = Array.isArray(data) ? data : (data.results || data.items || data.contacts || []);
                renderRemoteResults(items);
            } catch (err) {
                if (err && err.name === 'AbortError') return;
                optionsList.innerHTML = '';
                if (emptyState) {
                    emptyState.textContent = 'تعذر تحميل الخيارات حالياً.';
                    emptyState.classList.remove('hidden');
                }
            } finally {
                setLoading(false);
            }
        }

        function triggerSearchOrFilter() {
            if (activeSearchUrl) {
                clearTimeout(remoteTimer);
                remoteTimer = setTimeout(() => fetchRemoteOptions(input.value), 220);
            } else {
                filterOptions(input.value);
            }
        }

        input.addEventListener('focus', function () {
            openDropdown();
            if (activeSearchUrl) {
                fetchRemoteOptions(input.value);
            } else {
                filterOptions(input.value);
                syncState();
            }
        });

        input.addEventListener('click', function () {
            openDropdown();
            if (activeSearchUrl) {
                if (!optionsList.querySelector('.choice-ms-option')) {
                    fetchRemoteOptions(input.value);
                }
            } else {
                filterOptions(input.value);
                syncState();
            }
        });

        input.addEventListener('input', function () {
            openDropdown();
            triggerSearchOrFilter();
        });

        input.addEventListener('keydown', function (e) {
            if (e.key === 'Escape') {
                closeDropdown();
                return;
            }
            if (dropdown.classList.contains('hidden')) return;
            const items = Array.from(optionsList.querySelectorAll('.choice-ms-option:not(.hidden)'));
            if (!items.length) return;
            let idx = items.findIndex(it => it.classList.contains('bg-teal-100/80'));
            if (e.key === 'ArrowDown') {
                e.preventDefault();
                idx = (idx + 1) % items.length;
            } else if (e.key === 'ArrowUp') {
                e.preventDefault();
                idx = (idx - 1 + items.length) % items.length;
            } else if (e.key === 'Enter' && idx >= 0) {
                e.preventDefault();
                items[idx].click();
                return;
            } else {
                return;
            }
            items.forEach((it, i) => {
                it.classList.toggle('bg-teal-100/80', i === idx);
                if (i === idx && typeof it.scrollIntoView === 'function') {
                    it.scrollIntoView({ block: 'nearest' });
                }
            });
        });

        optionsList.addEventListener('click', function (e) {
            const opt = e.target.closest('.choice-ms-option');
            if (!opt) return;
            e.preventDefault();
            e.stopPropagation();
            const val = String(opt.getAttribute('data-value') || '');
            const label = opt.getAttribute('data-label') || val;
            if (getSelectedValues().includes(val)) {
                removeChip(val);
            } else {
                addChip(val, label);
            }
            if (!activeSearchUrl) {
                input.value = '';
                filterOptions('');
            }
        });

        chipsContainer.addEventListener('click', function (e) {
            const btn = e.target.closest('button[data-remove-choice]');
            if (!btn) return;
            e.preventDefault();
            e.stopPropagation();
            removeChip(btn.getAttribute('data-remove-choice'));
        });

        if (clearBtn) {
            clearBtn.addEventListener('click', function (e) {
                e.preventDefault();
                e.stopPropagation();
                clearAll();
            });
        }
        if (clearInlineBtn) {
            clearInlineBtn.addEventListener('click', function (e) {
                e.preventDefault();
                e.stopPropagation();
                clearAll();
            });
        }
        if (selectAllBtn) {
            selectAllBtn.addEventListener('click', function (e) {
                e.preventDefault();
                e.stopPropagation();
                selectAllVisible();
            });
        }

        activeDropdownRegistry.set(prefix, {
            container,
            chipsContainer,
            dropdown,
            close: closeDropdown,
        });

        syncState();

        const api = {
            addChip,
            removeChip,
            clearAll,
            selectAllVisible,
            getSelectedValues,
            setExtraParams(nextParams) {
                extraParams = Object.assign({}, nextParams || {});
            },
            setSearchUrl(url) {
                activeSearchUrl = (url || '').trim();
            },
            refresh() {
                if (activeSearchUrl) {
                    fetchRemoteOptions(input.value);
                } else {
                    filterOptions(input.value);
                    syncState();
                }
            },
            close: closeDropdown,
        };

        global.ERPChoiceMultiselectInstances[prefix] = api;
        if (aliasAccountType) {
            global.ERPAccountTypeInstances[prefix] = api;
        }
        return api;
    }

    function initAllInRoot(root) {
        const scope = root && typeof root.querySelectorAll === 'function' ? root : document;
        scope.querySelectorAll('[data-erp-choice-ms="1"]').forEach(el => {
            initChoiceMultiselect({
                componentId: el.getAttribute('data-component-id'),
                fieldName: el.getAttribute('data-field-name') || 'choice',
                onChangeCallback: el.getAttribute('data-on-change') || '',
                searchUrl: el.getAttribute('data-search-url') || '',
                searchParam: el.getAttribute('data-search-param') || 'q',
                minChars: parseInt(el.getAttribute('data-min-chars') || '0', 10) || 0,
                showSelectAll: el.getAttribute('data-show-select-all') !== '0',
                aliasAccountType: el.getAttribute('data-alias-account-type') === '1',
            });
        });
    }

    global.initChoiceMultiselect = initChoiceMultiselect;
    global.ERPChoiceMultiselect = {
        init: initAllInRoot,
        mount: initChoiceMultiselect,
        normalizeText,
        matchesQuery,
    };
})(window);
