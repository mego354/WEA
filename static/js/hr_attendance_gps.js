/**
 * Shared Shift & Meeting Live GPS Preview Helper (Arabic RTL, Mobile-Safe).
 * Wraps `window.WEAGpsCapture.capture()` and calls the server-side `gps-preview`
 * endpoint so Haversine distance, radius, excess distance, and accuracy are ALWAYS
 * evaluated on the server without exposing raw branch/meeting coordinates.
 */
(function (global) {
    'use strict';

    function getCsrfToken() {
        const doc = global.document;
        if (!doc) return '';
        const input = doc.querySelector && doc.querySelector('input[name="csrfmiddlewaretoken"]');
        if (input && input.value) return input.value;
        const m = (doc.cookie || '').match(/(?:^|;\s*)csrftoken=([^;]+)/);
        return m ? decodeURIComponent(m[1]) : '';
    }

    function setStatus(el, tone, text) {
        if (!el) return;
        const tones = {
            info: 'p-2.5 rounded-lg border border-sky-200 bg-sky-50 text-[11px] font-bold text-sky-900',
            ok: 'p-2.5 rounded-lg border border-emerald-200 bg-emerald-50 text-[11px] font-bold text-emerald-900',
            warn: 'p-2.5 rounded-lg border border-amber-200 bg-amber-50 text-[11px] font-bold text-amber-900',
            error: 'p-2.5 rounded-lg border border-rose-200 bg-rose-50 text-[11px] font-bold text-rose-900',
        };
        el.className = tones[tone] || tones.info;
        el.textContent = text;
    }

    async function refresh(widgetId) {
        const root = global.document && global.document.getElementById(widgetId);
        if (!root) return null;
        if (root.dataset.gpsRefreshing === '1') return null;
        const previewUrl = (root.dataset.previewUrl || '').trim();
        const btn = root.querySelector('[data-gps-refresh-btn]');
        const targetEl = root.querySelector('[data-gps-target]');
        const radiusEl = root.querySelector('[data-gps-radius]');
        const distEl = root.querySelector('[data-gps-distance]');
        const excessEl = root.querySelector('[data-gps-excess]');
        const statusEl = root.querySelector('[data-gps-status]');

        if (!previewUrl) {
            setStatus(statusEl, 'error', 'عنوان التحقق من الموقع غير مهيأ.');
            return null;
        }

        root.dataset.gpsRefreshing = '1';
        if (btn) btn.disabled = true;
        setStatus(statusEl, 'info', 'جارٍ التقاط موقعك الجغرافي GPS وحساب المسافة...');

        const fd = new global.FormData();
        fd.append('csrfmiddlewaretoken', getCsrfToken());

        let captureError = '';
        if (global.WEAGpsCapture && typeof global.WEAGpsCapture.capture === 'function') {
            try {
                const coords = await global.WEAGpsCapture.capture();
                if (!coords || coords.latitude == null || coords.longitude == null) {
                    captureError = 'تعذر قراءة إحداثيات صالحة من جهازك.';
                } else {
                    fd.append('lat', coords.latitude);
                    fd.append('lng', coords.longitude);
                    if (coords.accuracy != null) fd.append('accuracy', coords.accuracy);
                }
            } catch (err) {
                captureError = (err && err.message) ? err.message : 'تعذر التقاط الموقع الجغرافي GPS.';
            }
        } else {
            captureError = 'خدمة تحديد الموقع غير متوفرة في هذا المتصفح.';
        }

        if (captureError) {
            if (distEl) distEl.textContent = 'غير متاح';
            if (excessEl) excessEl.textContent = 'تحقق من إذن الموقع';
            setStatus(
                statusEl,
                'error',
                captureError + ' — تأكد من تفعيل الموقع (GPS) ومنح إذن الموقع للمتصفح ثم اضغط «تحديث الموقع».'
            );
            delete root.dataset.gpsRefreshing;
            if (btn) btn.disabled = false;
            return null;
        }

        try {
            const resp = await global.fetch(previewUrl, {
                method: 'POST',
                body: fd,
                headers: {
                    'X-Requested-With': 'XMLHttpRequest',
                    'Accept': 'application/json',
                    'X-Skip-Global-Loader': '1',
                },
            });
            let data = null;
            try {
                data = await resp.json();
            } catch (_parseErr) {
                setStatus(statusEl, 'error', 'استجابة غير متوقعة من الخادم أثناء التحقق من الموقع.');
                return null;
            }
            if (!data || typeof data !== 'object') {
                setStatus(statusEl, 'error', 'استجابة غير صالحة من الخادم.');
                return null;
            }
            if (resp.status === 429) {
                setStatus(statusEl, 'warn', data.message || 'تم إرسال عدد كبير من الطلبات. انتظر قليلاً ثم أعد المحاولة.');
                return data;
            }
            if (!resp.ok || !data.ok) {
                setStatus(statusEl, 'error', data.message || 'تعذر التحقق من الموقع الجغرافي.');
                return data;
            }
            if (targetEl && data.target_location_name) targetEl.textContent = data.target_location_name;
            if (radiusEl) {
                radiusEl.textContent = data.allowed_radius_m != null ? (data.allowed_radius_m + ' متر') : 'غير مقيد';
            }
            if (distEl) {
                distEl.textContent = data.current_distance_m != null ? (Math.round(data.current_distance_m) + ' متر') : '—';
            }
            if (excessEl) {
                const accTxt = data.accuracy_m != null ? ('دقة ±' + Math.round(data.accuracy_m) + 'م') : '';
                if (data.excess_distance_m > 0) {
                    excessEl.textContent = 'متبقي ' + data.excess_distance_m + 'م' + (accTxt ? ' (' + accTxt + ')' : '');
                    excessEl.className = 'font-bold text-rose-700 mt-0.5';
                } else if (data.eligible) {
                    excessEl.textContent = 'داخل النطاق' + (accTxt ? ' (' + accTxt + ')' : '');
                    excessEl.className = 'font-bold text-emerald-700 mt-0.5';
                } else {
                    excessEl.textContent = accTxt || '—';
                    excessEl.className = 'font-bold text-amber-700 mt-0.5';
                }
            }
            if (data.eligible) {
                const tone = data.accuracy_status === 'warn' ? 'warn' : 'ok';
                const extra = data.accuracy_status === 'warn' && data.accuracy_message ? (' — ' + data.accuracy_message) : '';
                setStatus(statusEl, tone, (data.status_message_ar || 'داخل النطاق المسموح — جاهز للتسجيل.') + extra);
            } else {
                setStatus(statusEl, 'error', data.status_message_ar || 'خارج النطاق المسموح أو دقة GPS غير كافية.');
            }
            return data;
        } catch (err) {
            setStatus(statusEl, 'error', 'تعذر الاتصال بالخادم للتحقق من الموقع. يرجى إعادة المحاولة.');
            return null;
        } finally {
            delete root.dataset.gpsRefreshing;
            if (btn) btn.disabled = false;
        }
    }

    global.ERPHrAttendanceGps = { refresh: refresh, getCsrfToken: getCsrfToken };
    if (typeof module !== 'undefined' && module.exports) {
        module.exports = global.ERPHrAttendanceGps;
    }
})(typeof window !== 'undefined' ? window : globalThis);
