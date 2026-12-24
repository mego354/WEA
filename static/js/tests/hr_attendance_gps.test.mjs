import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';

const scriptPath = path.resolve('static/js/hr_attendance_gps.js');
const scriptCode = fs.readFileSync(scriptPath, 'utf8');

function makeElement(initial = {}) {
    return {
        textContent: '',
        className: '',
        disabled: false,
        dataset: { ...(initial.dataset || {}) },
        value: initial.value || '',
    };
}

function createHarness({ previewUrl = '/hr/attendance/gps-preview/', csrfToken = 'tok123', captureImpl, fetchImpl }) {
    const btn = makeElement();
    const targetEl = makeElement();
    const radiusEl = makeElement();
    const distEl = makeElement();
    const excessEl = makeElement();
    const statusEl = makeElement();

    const selectors = {
        '[data-gps-refresh-btn]': btn,
        '[data-gps-target]': targetEl,
        '[data-gps-radius]': radiusEl,
        '[data-gps-distance]': distEl,
        '[data-gps-excess]': excessEl,
        '[data-gps-status]': statusEl,
    };

    const root = {
        dataset: { previewUrl },
        querySelector: (sel) => selectors[sel] || null,
    };

    class FakeFormData {
        constructor() {
            this.entries = [];
        }
        append(k, v) {
            this.entries.push([k, v]);
        }
        get(k) {
            const found = this.entries.find(([ek]) => ek === k);
            return found ? found[1] : null;
        }
    }

    const sandbox = {
        window: null,
        FormData: FakeFormData,
        document: {
            cookie: '',
            getElementById: (id) => (id === 'testGpsWidget' ? root : null),
            querySelector: (sel) => (sel === 'input[name="csrfmiddlewaretoken"]' ? { value: csrfToken } : null),
        },
        WEAGpsCapture: captureImpl ? { capture: captureImpl } : null,
        fetch: fetchImpl || (async () => { throw new Error('unexpected fetch'); }),
        Math,
        decodeURIComponent,
    };
    sandbox.window = sandbox;
    vm.runInNewContext(scriptCode, sandbox, { filename: 'hr_attendance_gps.js' });

    return {
        api: sandbox.ERPHrAttendanceGps,
        els: { root, btn, targetEl, radiusEl, distEl, excessEl, statusEl },
    };
}

test('successful inside-radius preview updates metrics and re-enables button', async () => {
    let capturedBody = null;
    const { api, els } = createHarness({
        captureImpl: async () => ({ latitude: 30.05, longitude: 31.23, accuracy: 14.4 }),
        fetchImpl: async (url, opts) => {
            assert.equal(url, '/hr/attendance/gps-preview/');
            assert.equal(opts.method, 'POST');
            assert.equal(opts.headers['X-Skip-Global-Loader'], '1');
            capturedBody = opts.body;
            return {
                ok: true,
                status: 200,
                json: async () => ({
                    ok: true,
                    target_location_name: 'الفرع الرئيسي',
                    allowed_radius_m: 150,
                    current_distance_m: 25,
                    excess_distance_m: 0,
                    accuracy_m: 14.4,
                    accuracy_status: 'ok',
                    eligible: true,
                    status_message_ar: 'داخل النطاق المسموح — جاهز للتسجيل.',
                }),
            };
        },
    });

    const data = await api.refresh('testGpsWidget');
    assert.equal(data.eligible, true);
    assert.equal(capturedBody.get('csrfmiddlewaretoken'), 'tok123');
    assert.equal(capturedBody.get('lat'), 30.05);
    assert.equal(capturedBody.get('lng'), 31.23);
    assert.equal(els.targetEl.textContent, 'الفرع الرئيسي');
    assert.equal(els.radiusEl.textContent, '150 متر');
    assert.equal(els.distEl.textContent, '25 متر');
    assert.match(els.excessEl.textContent, /داخل النطاق/);
    assert.equal(els.btn.disabled, false);
    assert.equal(els.root.dataset.gpsRefreshing, undefined);
});

test('outside-radius preview shows excess distance and error status', async () => {
    const { api, els } = createHarness({
        captureImpl: async () => ({ latitude: 30.06, longitude: 31.23, accuracy: 20 }),
        fetchImpl: async () => ({
            ok: true,
            status: 200,
            json: async () => ({
                ok: true,
                target_location_name: 'فرع القاهرة',
                allowed_radius_m: 150,
                current_distance_m: 410,
                excess_distance_m: 260,
                accuracy_m: 20,
                accuracy_status: 'ok',
                eligible: false,
                status_message_ar: 'خارج النطاق المسموح — تحتاج للاقتراب 260 متر.',
            }),
        }),
    });

    const data = await api.refresh('testGpsWidget');
    assert.equal(data.eligible, false);
    assert.match(els.excessEl.textContent, /متبقي 260م/);
    assert.match(els.statusEl.className, /rose/);
    assert.equal(els.btn.disabled, false);
});

test('location permission failure shows Arabic recovery guidance and allows retry', async () => {
    let attempts = 0;
    const { api, els } = createHarness({
        captureImpl: async () => {
            attempts += 1;
            if (attempts === 1) {
                throw { code: 1, message: 'تم رفض إذن الوصول للموقع الجغرافي.' };
            }
            return { latitude: 30.05, longitude: 31.23, accuracy: 12 };
        },
        fetchImpl: async () => ({
            ok: true,
            status: 200,
            json: async () => ({
                ok: true,
                target_location_name: 'الفرع الرئيسي',
                allowed_radius_m: 150,
                current_distance_m: 10,
                excess_distance_m: 0,
                accuracy_m: 12,
                accuracy_status: 'ok',
                eligible: true,
                status_message_ar: 'داخل النطاق',
            }),
        }),
    });

    const first = await api.refresh('testGpsWidget');
    assert.equal(first, null);
    assert.equal(els.distEl.textContent, 'غير متاح');
    assert.match(els.statusEl.textContent, /تم رفض إذن الوصول للموقع الجغرافي/);
    assert.equal(els.btn.disabled, false);

    // Retry succeeds cleanly after user grants permission
    const second = await api.refresh('testGpsWidget');
    assert.equal(second.eligible, true);
    assert.equal(els.distEl.textContent, '10 متر');
});

test('double-click / concurrent refresh calls are locked until in-flight request completes', async () => {
    let fetchCalls = 0;
    let resolveCapture;
    const { api, els } = createHarness({
        captureImpl: () => new Promise((resolve) => { resolveCapture = resolve; }),
        fetchImpl: async () => {
            fetchCalls += 1;
            return {
                ok: true,
                status: 200,
                json: async () => ({ ok: true, eligible: true, current_distance_m: 5, excess_distance_m: 0 }),
            };
        },
    });

    const p1 = api.refresh('testGpsWidget');
    const p2 = api.refresh('testGpsWidget');
    assert.equal(els.btn.disabled, true);
    assert.equal(await p2, null);

    resolveCapture({ latitude: 30.05, longitude: 31.23, accuracy: 10 });
    const r1 = await p1;
    assert.equal(r1.ok, true);
    assert.equal(fetchCalls, 1);
    assert.equal(els.btn.disabled, false);
});

test('handles HTTP 429 rate limit, malformed non-JSON response, network error, and missing URL safely', async () => {
    // 1. HTTP 429
    const h429 = createHarness({
        captureImpl: async () => ({ latitude: 30.05, longitude: 31.23, accuracy: 10 }),
        fetchImpl: async () => ({
            ok: false,
            status: 429,
            json: async () => ({ ok: false, message: 'تم تجاوز الحد المسموح لطلبات معاينة الموقع مؤقتاً.' }),
        }),
    });
    const d429 = await h429.api.refresh('testGpsWidget');
    assert.equal(d429.ok, false);
    assert.match(h429.els.statusEl.className, /amber/);
    assert.equal(h429.els.btn.disabled, false);

    // 2. Non-JSON HTML error page (e.g. 500)
    const hHtml = createHarness({
        captureImpl: async () => ({ latitude: 30.05, longitude: 31.23, accuracy: 10 }),
        fetchImpl: async () => ({
            ok: false,
            status: 500,
            json: async () => { throw new SyntaxError('Unexpected token <'); },
        }),
    });
    assert.equal(await hHtml.api.refresh('testGpsWidget'), null);
    assert.match(hHtml.els.statusEl.textContent, /استجابة غير متوقعة/);
    assert.equal(hHtml.els.btn.disabled, false);

    // 3. Network offline error
    const hNet = createHarness({
        captureImpl: async () => ({ latitude: 30.05, longitude: 31.23, accuracy: 10 }),
        fetchImpl: async () => { throw new TypeError('Failed to fetch'); },
    });
    assert.equal(await hNet.api.refresh('testGpsWidget'), null);
    assert.match(hNet.els.statusEl.textContent, /تعذر الاتصال بالخادم/);
    assert.equal(hNet.els.btn.disabled, false);

    // 4. Missing previewUrl guard
    const hNoUrl = createHarness({ previewUrl: '', captureImpl: async () => ({}) });
    assert.equal(await hNoUrl.api.refresh('testGpsWidget'), null);
    assert.match(hNoUrl.els.statusEl.textContent, /غير مهيأ/);
});
