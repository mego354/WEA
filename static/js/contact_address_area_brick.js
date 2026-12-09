/**
 * Shared Area -> Brick (Governorate -> Subarea) dependency helper for Contact Addresses.
 * Integrates with `window.ERPSmartSelect` for single-select searchable dropdowns across
 * `contact_create.html`, `contact_edit.html`, and `contact_detail.html` (Add/Edit Address modal),
 * with race-safe loading, clearing, error states, and disabled-select hidden-input syncing.
 */
(function (global) {
    'use strict';

    if (global.ERPContactAddressHelper) {
        return;
    }

    function escapeHtml(val) {
        if (global.erpEscapeHtml) {
            return global.erpEscapeHtml(val);
        }
        return String(val == null ? '' : val)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function syncSmartSelect(selectEl) {
        if (!selectEl || !global.ERPSmartSelect) return;
        try {
            global.ERPSmartSelect.init(selectEl);
            global.ERPSmartSelect.refresh(selectEl);
        } catch (err) {
            // Non-fatal: keep native select functional
        }
    }

    function syncHiddenBrick(brickSelect) {
        if (!brickSelect) return;
        const card = brickSelect.closest('.address-card, form');
        if (!card) return;
        const hiddenInput = card.querySelector('.erp-address-brick-hidden');
        if (hiddenInput) {
            hiddenInput.value = brickSelect.disabled ? '' : (brickSelect.value || '');
        }
    }

    /**
     * Load valid Bricks for a selected Area into `brickSelect`.
     * @param {HTMLSelectElement} brickSelect
     * @param {string|number} areaId
     * @param {object} [opts]
     * @param {string} [opts.apiUrl='/contacts/api/subareas/']
     * @param {string|number|null} [opts.selectedBrickId=null]
     * @param {string|null} [opts.selectedSubAreaText=null]
     * @param {string|number|null} [opts.contactId=null]
     * @param {string|number|null} [opts.addressId=null]
     * @param {string|null} [opts.mode='manage']
     * @param {boolean} [opts.allowLegacyFallbackOption=false]
     * @param {string} [opts.placeholderNoArea='اختر المنطقة أولاً...']
     * @param {string} [opts.placeholderSelect='اختر المنطقة الفرعية (Brick)...']
     * @returns {Promise<Array>}
     */
    async function loadBricksForArea(brickSelect, areaId, opts) {
        if (!brickSelect) return [];
        const options = opts || {};
        const apiUrl = options.apiUrl || '/contacts/api/subareas/';
        const selectedBrickId = options.selectedBrickId != null && String(options.selectedBrickId).trim() !== ''
            ? String(options.selectedBrickId).trim()
            : '';
        const selectedSubAreaText = (options.selectedSubAreaText || '').trim();
        const allowLegacyFallback = Boolean(options.allowLegacyFallbackOption && selectedSubAreaText);
        const placeholderNoArea = options.placeholderNoArea || 'اختر المنطقة أولاً...';
        const placeholderSelect = options.placeholderSelect || 'اختر المنطقة الفرعية...';

        // Monotonic request sequence prevents stale out-of-order responses from clobbering newer Area changes
        const seq = (parseInt(brickSelect.dataset.erpBrickSeq || '0', 10) || 0) + 1;
        brickSelect.dataset.erpBrickSeq = String(seq);

        const cleanAreaId = areaId != null ? String(areaId).trim() : '';
        if (!cleanAreaId) {
            brickSelect.innerHTML = `<option value="">${escapeHtml(placeholderNoArea)}</option>`;
            brickSelect.value = '';
            brickSelect.disabled = true;
            syncHiddenBrick(brickSelect);
            syncSmartSelect(brickSelect);
            return [];
        }

        brickSelect.disabled = true;
        brickSelect.innerHTML = '<option value="">جاري تحميل المناطق الفرعية...</option>';
        syncHiddenBrick(brickSelect);
        syncSmartSelect(brickSelect);

        try {
            const params = new URLSearchParams();
            params.set('area_id', cleanAreaId);
            if (options.mode) params.set('mode', String(options.mode));
            if (options.contactId) params.set('contact_id', String(options.contactId));
            if (options.addressId) params.set('address_id', String(options.addressId));

            const sep = apiUrl.includes('?') ? '&' : '?';
            const resp = await fetch(`${apiUrl}${sep}${params.toString()}`, {
                headers: {
                    'X-Requested-With': 'XMLHttpRequest',
                    'X-Skip-Global-Loader': '1',
                    'Accept': 'application/json',
                },
            });

            if (brickSelect.dataset.erpBrickSeq !== String(seq)) {
                return [];
            }

            if (!resp.ok) {
                throw new Error(`HTTP ${resp.status}`);
            }
            const data = await resp.json();
            if (brickSelect.dataset.erpBrickSeq !== String(seq)) {
                return [];
            }

            const items = Array.isArray(data.subareas) ? data.subareas : (Array.isArray(data.results) ? data.results : []);
            if (!items.length) {
                if (allowLegacyFallback) {
                    brickSelect.innerHTML = `<option value="${escapeHtml(selectedSubAreaText)}" selected>${escapeHtml(selectedSubAreaText)}</option>`;
                    brickSelect.disabled = false;
                } else {
                    brickSelect.innerHTML = '<option value="">لا توجد مناطق فرعية مسجلة لهذه المحافظة</option>';
                    brickSelect.value = '';
                    brickSelect.disabled = true;
                }
                syncHiddenBrick(brickSelect);
                syncSmartSelect(brickSelect);
                return [];
            }

            let html = `<option value="">${escapeHtml(placeholderSelect)}</option>`;
            let matchedVal = '';
            for (let i = 0; i < items.length; i++) {
                const sub = items[i];
                const idStr = String(sub.id);
                const nameStr = String(sub.name || '');
                if (selectedBrickId && idStr === selectedBrickId) {
                    matchedVal = idStr;
                } else if (!matchedVal && selectedSubAreaText && nameStr.trim().toLowerCase() === selectedSubAreaText.toLowerCase()) {
                    matchedVal = idStr;
                }
                html += `<option value="${escapeHtml(idStr)}">${escapeHtml(nameStr)}</option>`;
            }
            brickSelect.innerHTML = html;
            brickSelect.disabled = false;
            brickSelect.value = matchedVal;
            syncHiddenBrick(brickSelect);
            syncSmartSelect(brickSelect);
            return items;
        } catch (err) {
            if (brickSelect.dataset.erpBrickSeq !== String(seq)) {
                return [];
            }
            if (allowLegacyFallback) {
                brickSelect.innerHTML = `<option value="${escapeHtml(selectedSubAreaText)}" selected>${escapeHtml(selectedSubAreaText)}</option>`;
                brickSelect.disabled = false;
            } else {
                brickSelect.innerHTML = '<option value="">تعذر تحميل المناطق الفرعية — حاول تغيير المحافظة مجدداً</option>';
                brickSelect.value = '';
                brickSelect.disabled = true;
            }
            syncHiddenBrick(brickSelect);
            syncSmartSelect(brickSelect);
            return [];
        }
    }

    /**
     * Bind Area -> Brick dependency once on a pair of `<select>` elements (idempotent),
     * ensuring both selects are enhanced with `window.ERPSmartSelect`.
     */
    function bindAreaBrickPair(areaSelect, brickSelect, opts) {
        if (!areaSelect || !brickSelect) return;

        syncSmartSelect(areaSelect);
        syncSmartSelect(brickSelect);
        syncHiddenBrick(brickSelect);

        if (areaSelect.dataset.erpAreaBrickBound === '1') return;
        areaSelect.dataset.erpAreaBrickBound = '1';

        brickSelect.addEventListener('change', function () {
            syncHiddenBrick(brickSelect);
        });

        areaSelect.addEventListener('change', function () {
            // Changing Area always clears any previously selected Brick before fetching valid children
            brickSelect.value = '';
            syncHiddenBrick(brickSelect);
            const resolvedOpts = typeof opts === 'function' ? opts(areaSelect, brickSelect) : opts;
            loadBricksForArea(brickSelect, this.value, resolvedOpts);
        });
    }

    global.ERPContactAddressHelper = {
        loadBricksForArea: loadBricksForArea,
        bindAreaBrickPair: bindAreaBrickPair,
        syncHiddenBrick: syncHiddenBrick,
    };
})(window);
