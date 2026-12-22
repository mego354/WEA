/**
 * Shared Visit-Start Contact Add-Address Modal Controller.
 * Reuses Contact Details endpoint (POST /contacts/<pk>/addresses/add/),
 * ERPContactAddressHelper (Area -> Brick), WEAGpsCapture, and ERPLocationPickers.
 */
(function () {
    'use strict';

    const PICKER_ID = 'visit_start_add_addr_gps';
    let _activeContactId = null;
    let _onSuccessCallback = null;
    let _pairBound = false;
    let _submitting = false;

    function _el(id) {
        return document.getElementById(id);
    }

    function _showError(msg) {
        const box = _el('visitAddAddressErrorBox');
        if (!box) return;
        if (msg) {
            box.textContent = msg;
            box.classList.remove('hidden');
        } else {
            box.textContent = '';
            box.classList.add('hidden');
        }
    }

    function _setGpsStatus(msg, isError) {
        const el = _el('visitAddAddressGpsStatus');
        if (!el) return;
        el.textContent = msg;
        el.className = isError
            ? 'text-[11px] text-rose-700 font-bold mt-0.5'
            : 'text-[11px] text-teal-700 mt-0.5';
    }

    function _applyCoordsToPicker(lat, lng) {
        const latNum = Number(lat);
        const lngNum = Number(lng);
        if (!Number.isFinite(latNum) || !Number.isFinite(lngNum)) return;
        if (latNum === 0 && lngNum === 0) return;
        const picker = window.ERPLocationPickers && window.ERPLocationPickers[PICKER_ID];
        if (picker && typeof picker.setCoordinates === 'function') {
            picker.setCoordinates(latNum, lngNum, { pan: true, zoom: 16 });
        } else {
            const latInp = _el(PICKER_ID + '_lat');
            const lngInp = _el(PICKER_ID + '_lng');
            if (latInp) latInp.value = latNum.toFixed(7);
            if (lngInp) lngInp.value = lngNum.toFixed(7);
        }
        _setGpsStatus(`تم التقاط الموقع: ${latNum.toFixed(5)}, ${lngNum.toFixed(5)}`, false);
    }

    function _captureCurrentLocation() {
        const btn = _el('visitAddAddressCaptureGpsBtn');
        if (btn) {
            btn.disabled = true;
            btn.classList.add('opacity-70');
        }
        _setGpsStatus('جاري التقاط موقعك الحالي عبر GPS...', false);

        const done = () => {
            if (btn) {
                btn.disabled = false;
                btn.classList.remove('opacity-70');
            }
        };

        if (window.WEAGpsCapture && typeof window.WEAGpsCapture.capture === 'function') {
            window.WEAGpsCapture.capture({ enableHighAccuracy: true, timeout: 15000, maximumAge: 0 })
                .then((res) => {
                    _applyCoordsToPicker(res.lat, res.lng);
                    done();
                })
                .catch((err) => {
                    const msg = (err && err.message) || 'تعذر التقاط الموقع الحالي. يمكنك تحديد الموقع يدوياً على الخريطة.';
                    _setGpsStatus(msg, true);
                    done();
                });
            return;
        }

        if (!navigator.geolocation) {
            _setGpsStatus('المتصفح لا يدعم تحديد الموقع الجغرافي. يمكنك التحديد يدوياً على الخريطة.', true);
            done();
            return;
        }

        navigator.geolocation.getCurrentPosition(
            (pos) => {
                _applyCoordsToPicker(pos.coords.latitude, pos.coords.longitude);
                done();
            },
            (err) => {
                const msg = (window.WEAGpsCapture && window.WEAGpsCapture.describeError)
                    ? window.WEAGpsCapture.describeError(err)
                    : 'تعذر الوصول للموقع الجغرافي. يمكنك تحديده يدوياً على الخريطة.';
                _setGpsStatus(msg, true);
                done();
            },
            { enableHighAccuracy: true, timeout: 15000, maximumAge: 0 }
        );
    }

    function _ensureBound() {
        if (_pairBound) return;
        const areaSel = _el('visitAddAddrAreaSelect');
        const brickSel = _el('visitAddAddrBrickSelect');
        if (areaSel && brickSel && window.ERPContactAddressHelper && typeof window.ERPContactAddressHelper.bindAreaBrickPair === 'function') {
            window.ERPContactAddressHelper.bindAreaBrickPair(areaSel, brickSel, {
                mode: 'manage',
                getContactId: () => _activeContactId,
            });
            _pairBound = true;
        }
        const captureBtn = _el('visitAddAddressCaptureGpsBtn');
        if (captureBtn && !captureBtn.dataset.bound) {
            captureBtn.dataset.bound = '1';
            captureBtn.addEventListener('click', _captureCurrentLocation);
        }
        const form = _el('visitAddAddressForm');
        if (form && !form.dataset.bound) {
            form.dataset.bound = '1';
            form.addEventListener('submit', _handleSubmit);
        }
        const modal = _el('visitAddAddressModal');
        if (modal && !modal.dataset.backdropBound) {
            modal.dataset.backdropBound = '1';
            modal.addEventListener('click', (e) => {
                if (e.target === modal) close();
            });
        }
        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape') {
                const m = _el('visitAddAddressModal');
                if (m && !m.classList.contains('hidden')) {
                    e.stopPropagation();
                    close();
                }
            }
        }, true);
    }

    function open(options) {
        const opts = options || {};
        if (!opts.contactId) return;
        _ensureBound();

        _activeContactId = String(opts.contactId);
        _onSuccessCallback = typeof opts.onSuccess === 'function' ? opts.onSuccess : null;
        _showError('');

        const form = _el('visitAddAddressForm');
        if (form) {
            form.reset();
            form.action = `/contacts/${_activeContactId}/addresses/add/`;
        }
        const nameEl = _el('visitAddAddressContactName');
        if (nameEl) nameEl.textContent = opts.contactName || `عميل #${_activeContactId}`;

        const titleInp = _el('visitAddAddrTitleInput');
        if (titleInp) titleInp.value = opts.defaultTitle || 'العنوان الرئيسي';

        const isMainChk = _el('visitAddAddrIsMainCheckbox');
        if (isMainChk) isMainChk.checked = true;

        const areaSel = _el('visitAddAddrAreaSelect');
        const brickSel = _el('visitAddAddrBrickSelect');
        if (areaSel) {
            areaSel.value = opts.areaId ? String(opts.areaId) : '';
            if (window.ERPSmartSelect && typeof window.ERPSmartSelect.refresh === 'function') {
                window.ERPSmartSelect.refresh(areaSel);
            }
            if (opts.areaId && window.ERPContactAddressHelper && typeof window.ERPContactAddressHelper.loadBricksForArea === 'function') {
                window.ERPContactAddressHelper.loadBricksForArea(areaSel, brickSel, {
                    mode: 'manage',
                    contactId: _activeContactId,
                    selectedBrickId: opts.brickId ? String(opts.brickId) : '',
                });
            } else if (brickSel) {
                brickSel.innerHTML = '<option value="">اختر المحافظة أولاً...</option>';
                brickSel.disabled = true;
                if (window.ERPSmartSelect && typeof window.ERPSmartSelect.refresh === 'function') {
                    window.ERPSmartSelect.refresh(brickSel);
                }
            }
        }

        const picker = window.ERPLocationPickers && window.ERPLocationPickers[PICKER_ID];
        if (picker && typeof picker.clear === 'function') {
            picker.clear();
        }

        const modal = _el('visitAddAddressModal');
        if (modal) {
            modal.classList.remove('hidden');
            modal.classList.add('flex');
        }

        setTimeout(() => {
            const p = window.ERPLocationPickers && window.ERPLocationPickers[PICKER_ID];
            if (p && typeof p.invalidateSize === 'function') p.invalidateSize();
            if (opts.initialLat != null && opts.initialLng != null && Number.isFinite(Number(opts.initialLat)) && Number.isFinite(Number(opts.initialLng))) {
                _applyCoordsToPicker(opts.initialLat, opts.initialLng);
            } else if (opts.autoCaptureGps !== false) {
                _captureCurrentLocation();
            } else {
                _setGpsStatus('اضغط لالتقاط إحداثيات موقعك الحالي وتعيينها على الخريطة.', false);
            }
        }, 120);
    }

    function close() {
        const modal = _el('visitAddAddressModal');
        if (modal) {
            modal.classList.add('hidden');
            modal.classList.remove('flex');
        }
        _showError('');
        _submitting = false;
    }

    function _handleSubmit(e) {
        e.preventDefault();
        if (_submitting || !_activeContactId) return;
        const form = _el('visitAddAddressForm');
        const btn = _el('visitAddAddressSubmitBtn');
        const lbl = _el('visitAddAddressSubmitLabel');
        if (!form) return;

        _showError('');
        _submitting = true;
        if (btn) {
            btn.disabled = true;
            btn.classList.add('opacity-70');
        }
        if (lbl) lbl.textContent = 'جاري الحفظ...';

        const fd = new FormData(form);
        fetch(form.action, {
            method: 'POST',
            body: fd,
            headers: {
                'X-Requested-With': 'XMLHttpRequest',
                'Accept': 'application/json',
            },
            credentials: 'same-origin',
        })
            .then(async (resp) => {
                let data = {};
                try {
                    data = await resp.json();
                } catch (_) {
                    data = { success: false, message: 'حدث خطأ غير متوقع أثناء حفظ العنوان.' };
                }
                if (!resp.ok || !data.success) {
                    throw new Error(data.message || data.error || 'تعذر حفظ العنوان. يرجى مراجعة البيانات.');
                }
                const cb = _onSuccessCallback;
                close();
                if (typeof cb === 'function') {
                    cb(data);
                }
            })
            .catch((err) => {
                _showError((err && err.message) || 'تعذر حفظ العنوان. يرجى المحاولة مرة أخرى.');
            })
            .finally(() => {
                _submitting = false;
                if (btn) {
                    btn.disabled = false;
                    btn.classList.remove('opacity-70');
                }
                if (lbl) lbl.textContent = 'حفظ العنوان ومتابعة الزيارة';
            });
    }

    window.ERPVisitAddAddressModal = {
        open,
        close,
    };
})();
