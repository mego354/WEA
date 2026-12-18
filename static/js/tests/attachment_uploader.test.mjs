import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const SCRIPT_PATH = path.resolve(__dirname, '..', 'attachment_uploader.js');
const SCRIPT_SOURCE = fs.readFileSync(SCRIPT_PATH, 'utf8');

/** Minimal DOM & WebRTC mock harness (zero external dependencies) */
function createBrowserEnv({ isSecureContext = true, getUserMediaImpl = null, hasMediaDevices = true } = {}) {
    class MockClassList {
        constructor(initial = []) {
            this._set = new Set(initial);
        }
        add(...cls) { cls.forEach(c => this._set.add(c)); }
        remove(...cls) { cls.forEach(c => this._set.delete(c)); }
        contains(c) { return this._set.has(c); }
    }

    class MockElement {
        constructor(tag, id = '', classes = []) {
            this.tagName = tag.toUpperCase();
            this.id = id;
            this.classList = new MockClassList(classes);
            this.dataset = {};
            this.attributes = {};
            this.listeners = {};
            this.children = [];
            this.textContent = '';
            this.innerHTML = '';
            this.value = '';
            this.files = [];
            this.multiple = false;
            this.clicked = 0;
        }
        addEventListener(ev, fn) {
            this.listeners[ev] = this.listeners[ev] || [];
            this.listeners[ev].push(fn);
        }
        dispatchEvent(ev) {
            const list = this.listeners[ev.type] || [];
            list.forEach(fn => fn(ev));
        }
        click() {
            this.clicked += 1;
            this.dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} });
        }
        setAttribute(k, v) { this.attributes[k] = String(v); }
        getAttribute(k) { return this.attributes[k] ?? null; }
        removeAttribute(k) { delete this.attributes[k]; }
        appendChild(child) { this.children.push(child); return child; }
        querySelectorAll() { return []; }
    }

    class MockDataTransfer {
        constructor() {
            this._files = [];
            this.items = {
                add: (f) => { this._files.push(f); },
            };
        }
        get files() { return this._files; }
    }

    const elementsById = {};
    const register = (id, tag = 'div', classes = []) => {
        const el = new MockElement(tag, id, classes);
        elementsById[id] = el;
        return el;
    };

    const modal = register('erp-camera-modal', 'div', ['hidden']);
    register('erp-cam-loading', 'div', []);
    register('erp-cam-error', 'div', ['hidden']);
    register('erp-cam-error-msg', 'p', []);
    register('erp-cam-error-hint', 'p', ['hidden']);
    register('erp-cam-retry-btn', 'button', []);
    register('erp-cam-fallback-btn', 'button', ['hidden']);
    const video = register('erp-cam-video', 'video', ['hidden']);
    video.videoWidth = 1280;
    video.videoHeight = 720;
    video.play = async () => {};
    video.pause = () => {};
    register('erp-cam-preview-img', 'img', ['hidden']);
    const canvas = register('erp-cam-canvas', 'canvas', ['hidden']);
    canvas.getContext = () => ({ drawImage() {} });
    canvas.toBlob = (cb, type) => cb(new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0, 1, 2, 3])], { type: type || 'image/jpeg' }));
    register('erp-cam-live-actions', 'div', ['hidden']);
    register('erp-cam-preview-actions', 'div', ['hidden']);
    register('erp-cam-capture-btn', 'button', []);
    register('erp-cam-retake-btn', 'button', []);
    register('erp-cam-confirm-btn', 'button', []);
    register('erp-cam-cancel-btn', 'button', []);
    register('erp-cam-close-btn', 'button', []);
    register('erp-cam-switch-btn', 'button', ['hidden']);
    register('erp-cam-flash-btn', 'button', ['hidden']);
    register('erp-cam-flash-icon', 'span', []);

    const docListeners = {};
    const document = {
        readyState: 'complete',
        hidden: false,
        getElementById: (id) => elementsById[id] || null,
        querySelectorAll: () => [],
        createElement: (tag) => new MockElement(tag),
        addEventListener: (ev, fn) => {
            docListeners[ev] = docListeners[ev] || [];
            docListeners[ev].push(fn);
        },
        dispatchEvent: (ev) => {
            (docListeners[ev.type] || []).forEach(fn => fn(ev));
        },
    };

    const winListeners = {};
    const sandbox = {
        console,
        Date,
        Set,
        Array,
        Uint8Array,
        Blob,
        File,
        Event: class Event { constructor(type) { this.type = type; } },
        DataTransfer: MockDataTransfer,
        URL: {
            createObjectURL: () => 'blob:mock-preview',
            revokeObjectURL: () => {},
        },
        isSecureContext,
        location: { protocol: isSecureContext ? 'https:' : 'http:', hostname: 'projecting.pythonanywhere.com' },
        navigator: hasMediaDevices
            ? { mediaDevices: { getUserMedia: getUserMediaImpl } }
            : {},
        document,
        addEventListener: (ev, fn) => {
            winListeners[ev] = winListeners[ev] || [];
            winListeners[ev].push(fn);
        },
        dispatchWinEvent: (ev) => {
            (winListeners[ev.type] || []).forEach(fn => fn(ev));
        },
        ERPToast: {
            errors: [],
            error(msg) { this.errors.push(msg); },
        },
    };
    sandbox.window = sandbox;
    sandbox.globalThis = sandbox;

    vm.runInNewContext(SCRIPT_SOURCE, sandbox, { filename: 'attachment_uploader.js' });
    return { api: sandbox.ERPAttachmentUploader, elementsById, sandbox, document, MockElement };
}

function makeMockStream() {
    let stopped = 0;
    const track = { stop() { stopped += 1; } };
    return {
        stream: { getTracks: () => [track] },
        getStoppedCount: () => stopped,
    };
}

test('permission granted opens live camera preview, captures File, retakes, confirms, and stops tracks', async () => {
    const mock = makeMockStream();
    const calls = [];
    const env = createBrowserEnv({
        getUserMediaImpl: async (constraints) => {
            calls.push(constraints);
            return mock.stream;
        },
    });

    const captured = [];
    const ok = await env.api.openCameraModal({
        onCapture: (file) => captured.push(file),
    });
    assert.equal(ok, true);
    assert.equal(calls.length, 1);
    assert.equal(calls[0].video.facingMode.ideal, 'environment');
    assert.equal(env.elementsById['erp-camera-modal'].classList.contains('hidden'), false);
    assert.equal(env.elementsById['erp-cam-video'].classList.contains('hidden'), false);
    assert.equal(env.elementsById['erp-cam-loading'].classList.contains('hidden'), true);

    // Capture still frame -> enters preview state with File
    await env.api._handleCaptureClick();
    assert.equal(env.elementsById['erp-cam-preview-img'].classList.contains('hidden'), false);
    assert.equal(env.elementsById['erp-cam-preview-actions'].classList.contains('hidden'), false);
    assert.ok(env.api._state.capturedFile instanceof File);
    assert.equal(env.api._state.capturedFile.type, 'image/jpeg');
    assert.match(env.api._state.capturedFile.name, /^camera_\d{8}_\d{6}\.jpg$/);

    // Retake -> returns to live state without stopping stream
    env.api._handleRetakeClick();
    assert.equal(env.elementsById['erp-cam-video'].classList.contains('hidden'), false);
    assert.equal(mock.getStoppedCount(), 0);

    // Capture again and confirm -> stops stream, closes modal, invokes onCapture
    await env.api._handleCaptureClick();
    env.api._handleConfirmClick();
    assert.equal(captured.length, 1);
    assert.ok(captured[0] instanceof File);
    assert.equal(mock.getStoppedCount(), 1);
    assert.equal(env.elementsById['erp-camera-modal'].classList.contains('hidden'), true);
});

test('permission denied shows clear Arabic error and fallback button without stuck loading', async () => {
    const env = createBrowserEnv({
        getUserMediaImpl: async () => {
            const err = new Error('Denied');
            err.name = 'NotAllowedError';
            throw err;
        },
    });
    const fallback = new env.MockElement('input');
    const ok = await env.api.openCameraModal({ fallbackInput: fallback });
    assert.equal(ok, false);
    assert.equal(env.elementsById['erp-cam-loading'].classList.contains('hidden'), true);
    assert.equal(env.elementsById['erp-cam-error'].classList.contains('hidden'), false);
    assert.match(env.elementsById['erp-cam-error-msg'].textContent, /رفض إذن الوصول/);
    assert.equal(env.elementsById['erp-cam-fallback-btn'].classList.contains('hidden'), false);

    // Clicking fallback closes modal and clicks hidden fallback input
    env.elementsById['erp-cam-fallback-btn'].click();
    assert.equal(fallback.clicked, 1);
    assert.equal(env.elementsById['erp-camera-modal'].classList.contains('hidden'), true);
});

test('no camera available shows clear Arabic error message', async () => {
    const env = createBrowserEnv({
        getUserMediaImpl: async () => {
            const err = new Error('No device');
            err.name = 'NotFoundError';
            throw err;
        },
    });
    const ok = await env.api.openCameraModal({});
    assert.equal(ok, false);
    assert.match(env.elementsById['erp-cam-error-msg'].textContent, /لم يتم العثور على كاميرا/);
});

test('OverconstrainedError retries with generic { video: true } for desktop webcams', async () => {
    const mock = makeMockStream();
    let attempt = 0;
    const env = createBrowserEnv({
        getUserMediaImpl: async () => {
            attempt += 1;
            if (attempt === 1) {
                const err = new Error('Overconstrained');
                err.name = 'OverconstrainedError';
                throw err;
            }
            return mock.stream;
        },
    });
    const ok = await env.api.openCameraModal({});
    assert.equal(ok, true);
    assert.equal(attempt, 2);
    assert.equal(env.elementsById['erp-cam-video'].classList.contains('hidden'), false);
    env.api.closeCameraModal();
    assert.equal(mock.getStoppedCount(), 1);
});

test('unsupported browser API and insecure HTTP context show clear Arabic errors', async () => {
    const envUnsupported = createBrowserEnv({ hasMediaDevices: false });
    const ok1 = await envUnsupported.api.openCameraModal({});
    assert.equal(ok1, false);
    assert.match(envUnsupported.elementsById['erp-cam-error-msg'].textContent, /لا يدعم تشغيل الكاميرا/);

    const envHttp = createBrowserEnv({ isSecureContext: false, hasMediaDevices: true });
    const ok2 = await envHttp.api.openCameraModal({});
    assert.equal(ok2, false);
    assert.match(envHttp.elementsById['erp-cam-error-msg'].textContent, /HTTPS/);
});

test('cancel, Escape key, and pagehide all stop active MediaStream tracks', async () => {
    const mock1 = makeMockStream();
    const env = createBrowserEnv({ getUserMediaImpl: async () => mock1.stream });
    await env.api.openCameraModal({});
    env.elementsById['erp-cam-cancel-btn'].click();
    assert.equal(mock1.getStoppedCount(), 1);

    const mock2 = makeMockStream();
    const env2 = createBrowserEnv({ getUserMediaImpl: async () => mock2.stream });
    await env2.api.openCameraModal({});
    env2.document.dispatchEvent({ type: 'keydown', key: 'Escape', preventDefault() {} });
    assert.equal(mock2.getStoppedCount(), 1);

    const mock3 = makeMockStream();
    const env3 = createBrowserEnv({ getUserMediaImpl: async () => mock3.stream });
    await env3.api.openCameraModal({});
    env3.sandbox.dispatchWinEvent({ type: 'pagehide' });
    assert.equal(mock3.getStoppedCount(), 1);
});

test('multi-file accumulation preserves existing PDF + sequential camera captures and removal updates submitted files', () => {
    const env = createBrowserEnv();
    const primaryInput = new env.MockElement('input');
    primaryInput.multiple = true;
    const listEl = new env.MockElement('div');

    const pdf = new File([new Uint8Array([37, 80, 68, 70])], 'invoice.pdf', { type: 'application/pdf', lastModified: 1 });
    const shot1 = new File([new Uint8Array([1, 2, 3])], 'camera_1.jpg', { type: 'image/jpeg', lastModified: 2 });
    const shot2 = new File([new Uint8Array([4, 5, 6])], 'camera_2.jpg', { type: 'image/jpeg', lastModified: 3 });

    assert.equal(env.api.mergeFilesIntoInput(primaryInput, [pdf], { replace: false }), true);
    assert.equal(env.api.mergeFilesIntoInput(primaryInput, [shot1], { replace: false, imageOnly: true }), true);
    assert.equal(env.api.mergeFilesIntoInput(primaryInput, [shot2], { replace: false, imageOnly: true }), true);
    assert.deepEqual(primaryInput.files.map(f => f.name), ['invoice.pdf', 'camera_1.jpg', 'camera_2.jpg']);

    // Removing shot1 (index 1) actually removes it from primaryInput.files
    env.api.removeFileAtIndex(primaryInput, 1, listEl);
    assert.deepEqual(primaryInput.files.map(f => f.name), ['invoice.pdf', 'camera_2.jpg']);

    // Single-file input replaces previous file
    const singleInput = new env.MockElement('input');
    singleInput.multiple = false;
    env.api.mergeFilesIntoInput(singleInput, [shot1], { replace: true, imageOnly: true });
    env.api.mergeFilesIntoInput(singleInput, [shot2], { replace: true, imageOnly: true });
    assert.deepEqual(singleInput.files.map(f => f.name), ['camera_2.jpg']);
});

test('flash/torch control shows only when supported, toggles torch constraint, and resets on close', async () => {
    const applied = [];
    let stopped = 0;
    const torchTrack = {
        getCapabilities: () => ({ torch: true }),
        applyConstraints: async (c) => { applied.push(c); },
        stop: () => { stopped += 1; },
    };
    const env = createBrowserEnv({
        getUserMediaImpl: async () => ({
            getTracks: () => [torchTrack],
            getVideoTracks: () => [torchTrack],
        }),
    });

    await env.api.openCameraModal({});
    assert.equal(env.elementsById['erp-cam-flash-btn'].classList.contains('hidden'), false);
    assert.equal(env.elementsById['erp-cam-flash-icon'].textContent, 'flash_off');

    // Toggle flash ON
    const onOk = await env.api._toggleCameraFlash();
    assert.equal(onOk, true);
    assert.equal(env.api._state.torchOn, true);
    assert.equal(env.elementsById['erp-cam-flash-icon'].textContent, 'flash_on');
    assert.equal(applied[0].advanced[0].torch, true);

    // Toggle flash OFF
    const offOk = await env.api._toggleCameraFlash();
    assert.equal(offOk, true);
    assert.equal(env.api._state.torchOn, false);
    assert.equal(env.elementsById['erp-cam-flash-icon'].textContent, 'flash_off');
    assert.equal(applied[1].advanced[0].torch, false);

    // Turn ON then close -> turns off and stops track
    await env.api._toggleCameraFlash();
    env.api.closeCameraModal();
    assert.equal(env.api._state.torchOn, false);
    assert.equal(env.elementsById['erp-cam-flash-btn'].classList.contains('hidden'), true);
    assert.equal(stopped, 1);

    // Unsupported camera -> flash button stays hidden
    const noTorchTrack = { getCapabilities: () => ({}), stop: () => {} };
    const envNoTorch = createBrowserEnv({
        getUserMediaImpl: async () => ({
            getTracks: () => [noTorchTrack],
            getVideoTracks: () => [noTorchTrack],
        }),
    });
    await envNoTorch.api.openCameraModal({});
    assert.equal(envNoTorch.elementsById['erp-cam-flash-btn'].classList.contains('hidden'), true);
});

test('single-file employee document uploader replaces file on camera capture and clears cleanly on modal close', async () => {
    const mock = makeMockStream();
    const env = createBrowserEnv({ getUserMediaImpl: async () => mock.stream });

    const root = new env.MockElement('form');
    const primary = new env.MockElement('input');
    primary.multiple = false;
    primary.setAttribute('name', 'file');
    const camTrigger = new env.MockElement('button');
    const camFallback = new env.MockElement('input');
    const previewList = new env.MockElement('div');
    root.querySelector = (sel) => {
        if (sel === '[data-erp-file-input]') return primary;
        if (sel === '[data-erp-camera-trigger]') return camTrigger;
        if (sel === '[data-erp-camera-input]') return camFallback;
        if (sel === '.attachment-preview-list') return previewList;
        return null;
    };
    env.api.bindUploaderWidget(root);

    // 1. User selects a PDF first
    const pdf = new File([new Uint8Array([37, 80, 68, 70])], 'contract.pdf', { type: 'application/pdf', lastModified: 10 });
    env.api.mergeFilesIntoInput(primary, [pdf], { replace: true });
    assert.deepEqual(primary.files.map(f => f.name), ['contract.pdf']);

    // 2. User clicks camera button, captures photo, confirms -> replaces PDF with single JPEG file
    camTrigger.click();
    await new Promise(r => setTimeout(r, 5));
    await env.api._handleCaptureClick();
    env.api._handleConfirmClick();
    assert.equal(primary.files.length, 1);
    assert.match(primary.files[0].name, /^camera_\d{8}_\d{6}\.jpg$/);
    assert.equal(mock.getStoppedCount(), 1);

    // 3. Clearing uploader resets accumulated files and preview list
    env.api.clearUploader(root);
    assert.equal(primary._erpAccumulatedFiles.length, 0);
    assert.equal(primary.value, '');
});
