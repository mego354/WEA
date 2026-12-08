/**
 * Shared Area -> Brick (Governorate -> Subarea) dependency helper for Contact Addresses.
 * Used identically by `contact_edit.html` (inline cards) and `contact_detail.html` (add/edit modal)
 * so both routes share the exact same API contract, race-safe loading, clearing, and error states.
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

    /**
     * Load valid Bricks for a selected Area into `brickSelect`.
     * @param {HTMLSelectElement} brickSelect
     * @param {string|number} areaId
     * @param {object} [opts]
     * @param {string} [opts.apiUrl='/contacts/api/subareas/']
     * @param {string|number|null} [opts.selectedBrickId=null]
     * @param {string|null} [opts.selectedSubAreaText=null]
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
        const allowLegacyFallback = Boolean(options.allowLegacyFallbackOption);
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
            return [];
        }

        brickSelect.disabled = true;
        brickSelect.innerHTML = '<option value="">جاري تحميل المناطق الفرعية...</option>';

        try {
            const sep = apiUrl.includes('?') ? '&' : '?';
            const resp = await fetch(`${apiUrl}${sep}area_id=${encodeURIComponent(cleanAreaId)}`, {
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
                    brickSelect.innerHTML = '<option value="المركز الرئيسي" selected>المركز الرئيسي</option>';
                    brickSelect.disabled = false;
                } else {
                    brickSelect.innerHTML = '<option value="">لا توجد مناطق فرعية مسجلة لهذه المحافظة</option>';
                    brickSelect.value = '';
                    brickSelect.disabled = true;
                }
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
            return items;
        } catch (err) {
            if (brickSelect.dataset.erpBrickSeq !== String(seq)) {
                return [];
            }
            if (allowLegacyFallback) {
                brickSelect.innerHTML = '<option value="المركز الرئيسي" selected>المركز الرئيسي</option>';
                brickSelect.disabled = false;
            } else {
                brickSelect.innerHTML = '<option value="">تعذر تحميل المناطق الفرعية — حاول تغيير المحافظة مجدداً</option>';
                brickSelect.value = '';
                brickSelect.disabled = true;
            }
            return [];
        }
    }

    /**
     * Bind Area -> Brick dependency once on a pair of `<select>` elements (idempotent).
     */
    function bindAreaBrickPair(areaSelect, brickSelect, opts) {
        if (!areaSelect || !brickSelect) return;
        if (areaSelect.dataset.erpAreaBrickBound === '1') return;
        areaSelect.dataset.erpAreaBrickBound = '1';

        areaSelect.addEventListener('change', function () {
            // Changing Area always clears any previously selected Brick before fetching valid children
            brickSelect.value = '';
            loadBricksForArea(brickSelect, this.value, opts);
        });
    }

    global.ERPContactAddressHelper = {
        loadBricksForArea: loadBricksForArea,
        bindAreaBrickPair: bindAreaBrickPair,
    };
})(window);
