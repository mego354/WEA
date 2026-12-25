/**
 * Centralized Attachment & In-Browser WebRTC Camera Uploader for the ERP system.
 * - Preserves normal file/gallery/PDF selection (no `capture` on primary inputs).
 * - Opens a real in-page live camera modal using `navigator.mediaDevices.getUserMedia()`
 *   on HTTPS and localhost browsers (desktop & mobile, no Capacitor app update required).
 * - Supports rear camera default (`facingMode: 'environment'`), camera switching,
 *   live preview, capture, preview/retake/confirm, File conversion, and guaranteed
 *   MediaStream track cleanup on confirm/cancel/close/error/navigation.
 * - Retains hidden `capture="environment"` input strictly as a fallback when
 *   `getUserMedia` is unavailable or blocked.
 * - Accumulates multiple sequential camera captures + PDFs via DataTransfer with
 *   thumbnail chips, individual file removal, and 10 MB / format validation.
 */
(function (global) {
    'use strict';

    const DEFAULT_MAX_MB = 10;
    const ALLOWED_ATTACHMENT_EXTS = ['.jpg', '.jpeg', '.png', '.webp', '.pdf'];
    const ALLOWED_IMAGE_EXTS = ['.jpg', '.jpeg', '.png', '.webp'];

    function escapeHtml(str) {
        if (global.erpEscapeHtml) return global.erpEscapeHtml(str);
        return String(str == null ? '' : str).replace(/[&<>"']/g, function (ch) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
        });
    }

    function notifyError(msg) {
        if (global.ERPToast && typeof global.ERPToast.error === 'function') {
            global.ERPToast.error(msg);
        } else if (typeof console !== 'undefined' && console.warn) {
            console.warn('[ERPAttachmentUploader]', msg);
        }
    }

    function supportsDataTransfer() {
        try {
            return typeof DataTransfer === 'function' && Boolean(new DataTransfer().items);
        } catch (_) {
            return false;
        }
    }

    function getFileExt(filename) {
        const name = String(filename || '').toLowerCase();
        const dot = name.lastIndexOf('.');
        return dot >= 0 ? name.slice(dot) : '';
    }

    function isValidFile(file, opts) {
        const maxMb = Number(opts && opts.maxMb) || DEFAULT_MAX_MB;
        const maxBytes = maxMb * 1024 * 1024;
        const imageOnly = Boolean(opts && opts.imageOnly);
        const allowedExts = imageOnly ? ALLOWED_IMAGE_EXTS : ALLOWED_ATTACHMENT_EXTS;

        if (!file || file.size === 0) {
            notifyError('الملف المختار فارغ (0 بايت).');
            return false;
        }
        if (file.size > maxBytes) {
            notifyError(`حجم الملف "${file.name}" يتجاوز الحد الأقصى المسموح (${maxMb} ميجابايت).`);
            return false;
        }
        const ext = getFileExt(file.name);
        const mime = (file.type || '').toLowerCase();
        const validImageMime = mime === 'image/jpeg' || mime === 'image/png' || mime === 'image/webp';
        const validPdfMime = !imageOnly && mime === 'application/pdf';
        if (ext && allowedExts.indexOf(ext) === -1) {
            notifyError(
                imageOnly
                    ? 'نوع الصورة غير مدعوم. يُسمح فقط بصور JPG و PNG و WEBP.'
                    : 'نوع الملف غير مدعوم. يُسمح فقط بالصور (JPG, PNG, WEBP) وملفات PDF.'
            );
            return false;
        }
        if (!ext && !validImageMime && !validPdfMime) {
            notifyError('تعذر التعرف على نوع الملف المرفق.');
            return false;
        }
        return true;
    }

    function fileSignature(f) {
        return `${f.name}|${f.size}|${f.lastModified}`;
    }

    function mergeFilesIntoInput(targetInput, incomingFiles, opts) {
        const options = opts || {};
        const replace = Boolean(options.replace) || !targetInput.multiple;
        const incoming = Array.from(incomingFiles || []).filter(function (f) {
            return isValidFile(f, options);
        });
        if (!incoming.length) return false;

        if (!supportsDataTransfer()) {
            return false;
        }

        const dt = new DataTransfer();
        const seen = new Set();

        if (!replace) {
            const existing = Array.from(targetInput._erpAccumulatedFiles || targetInput.files || []);
            existing.forEach(function (f) {
                const sig = fileSignature(f);
                if (!seen.has(sig)) {
                    seen.add(sig);
                    dt.items.add(f);
                }
            });
        }

        incoming.forEach(function (f) {
            const sig = fileSignature(f);
            if (!seen.has(sig)) {
                seen.add(sig);
                dt.items.add(f);
            }
        });

        targetInput.files = dt.files;
        targetInput._erpAccumulatedFiles = Array.from(dt.files);
        return true;
    }

    function removeFileAtIndex(targetInput, index, listContainer) {
        if (!supportsDataTransfer()) return;
        const current = Array.from(targetInput._erpAccumulatedFiles || targetInput.files || []);
        const dt = new DataTransfer();
        current.forEach(function (f, i) {
            if (i !== index) dt.items.add(f);
        });
        targetInput.files = dt.files;
        targetInput._erpAccumulatedFiles = Array.from(dt.files);
        renderChips(targetInput, listContainer);
    }

    function renderChips(targetInput, listContainer) {
        const container =
            listContainer ||
            (targetInput.closest && (targetInput.closest('[data-erp-uploader]') || targetInput.closest('div'))?.querySelector('.attachment-preview-list'));
        if (!container) return;

        if (container.querySelectorAll) {
            container.querySelectorAll('img[data-blob-url]').forEach(function (img) {
                try { URL.revokeObjectURL(img.getAttribute('data-blob-url')); } catch (_) {}
            });
        }

        container.innerHTML = '';
        const files = Array.from(targetInput.files || []);
        files.forEach(function (file, idx) {
            const chip = document.createElement('div');
            chip.className = 'inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg bg-teal-50 border border-teal-200 text-teal-900 text-xs font-semibold max-w-full';
            const isPdf = getFileExt(file.name) === '.pdf' || file.type === 'application/pdf';
            const mb = (file.size / (1024 * 1024)).toFixed(2);
            const safeName = escapeHtml(file.name);

            let thumbHtml = `<span class="material-symbols-outlined text-sm text-brand-500 shrink-0">${isPdf ? 'picture_as_pdf' : 'image'}</span>`;
            if (!isPdf && file.type && file.type.startsWith('image/') && typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
                try {
                    const blobUrl = URL.createObjectURL(file);
                    thumbHtml = `<img src="${blobUrl}" data-blob-url="${blobUrl}" alt="" class="w-6 h-6 rounded object-cover border border-teal-200 shrink-0 bg-white">`;
                } catch (_) {}
            }

            chip.innerHTML =
                thumbHtml +
                `<span class="truncate max-w-[160px]" title="${safeName}">${safeName}</span>` +
                `<span class="text-[10px] text-slate-500 font-mono shrink-0">(${mb} MB)</span>`;

            if (supportsDataTransfer()) {
                const rmBtn = document.createElement('button');
                rmBtn.type = 'button';
                rmBtn.className = 'p-0.5 rounded hover:bg-rose-100 text-slate-400 hover:text-rose-600 transition-colors shrink-0';
                rmBtn.title = 'إزالة الملف';
                rmBtn.setAttribute('aria-label', 'إزالة الملف');
                rmBtn.innerHTML = '<span class="material-symbols-outlined text-sm leading-none">close</span>';
                rmBtn.addEventListener('click', function (ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    removeFileAtIndex(targetInput, idx, container);
                });
                chip.appendChild(rmBtn);
            }

            container.appendChild(chip);
        });
    }

    function clearUploader(rootEl) {
        if (!rootEl) return;
        const primary = rootEl.querySelector('[data-erp-file-input]');
        const camera = rootEl.querySelector('[data-erp-camera-input]');
        const listEl = rootEl.querySelector('.attachment-preview-list');
        if (primary) {
            primary.value = '';
            primary._erpAccumulatedFiles = [];
        }
        if (camera) {
            camera.value = '';
        }
        if (listEl && primary) {
            renderChips(primary, listEl);
        }
    }

    // =========================================================================
    // In-Browser WebRTC Camera Modal Controller (`navigator.mediaDevices.getUserMedia`)
    // =========================================================================

    const cameraState = {
        activeStream: null,
        capturedFile: null,
        capturedPreviewUrl: null,
        facingMode: 'environment',
        torchSupported: false,
        torchOn: false,
        onCapture: null,
        fallbackInput: null,
        maxMb: DEFAULT_MAX_MB,
        isOpen: false,
        modalBound: false,
    };

    function getCameraEls() {
        const doc = global.document;
        if (!doc) return null;
        const modal = doc.getElementById('erp-camera-modal');
        if (!modal) return null;
        return {
            modal: modal,
            loading: doc.getElementById('erp-cam-loading'),
            errorBox: doc.getElementById('erp-cam-error'),
            errorMsg: doc.getElementById('erp-cam-error-msg'),
            errorHint: doc.getElementById('erp-cam-error-hint'),
            retryBtn: doc.getElementById('erp-cam-retry-btn'),
            fallbackBtn: doc.getElementById('erp-cam-fallback-btn'),
            video: doc.getElementById('erp-cam-video'),
            previewImg: doc.getElementById('erp-cam-preview-img'),
            canvas: doc.getElementById('erp-cam-canvas'),
            liveActions: doc.getElementById('erp-cam-live-actions'),
            previewActions: doc.getElementById('erp-cam-preview-actions'),
            captureBtn: doc.getElementById('erp-cam-capture-btn'),
            retakeBtn: doc.getElementById('erp-cam-retake-btn'),
            confirmBtn: doc.getElementById('erp-cam-confirm-btn'),
            cancelBtn: doc.getElementById('erp-cam-cancel-btn'),
            closeBtn: doc.getElementById('erp-cam-close-btn'),
            switchBtn: doc.getElementById('erp-cam-switch-btn'),
            flashBtn: doc.getElementById('erp-cam-flash-btn'),
            flashIcon: doc.getElementById('erp-cam-flash-icon'),
        };
    }

    function getActiveVideoTrack() {
        if (!cameraState.activeStream) return null;
        if (typeof cameraState.activeStream.getVideoTracks === 'function') {
            const vt = cameraState.activeStream.getVideoTracks();
            if (vt && vt.length) return vt[0];
        }
        if (typeof cameraState.activeStream.getTracks === 'function') {
            const tracks = cameraState.activeStream.getTracks();
            if (tracks && tracks.length) return tracks[0];
        }
        return null;
    }

    function detectTorchCapability() {
        const track = getActiveVideoTrack();
        if (!track || typeof track.getCapabilities !== 'function') return false;
        try {
            const caps = track.getCapabilities();
            return Boolean(caps && caps.torch);
        } catch (_) {
            return false;
        }
    }

    function updateFlashButtonUI(isLive) {
        const els = getCameraEls();
        if (!els || !els.flashBtn) return;
        const show = Boolean(isLive && cameraState.torchSupported);
        if (show) {
            els.flashBtn.classList.remove('hidden');
        } else {
            els.flashBtn.classList.add('hidden');
        }
        els.flashBtn.setAttribute('aria-pressed', cameraState.torchOn ? 'true' : 'false');
        if (cameraState.torchOn) {
            els.flashBtn.classList.add('text-amber-500', 'bg-amber-50');
            els.flashBtn.classList.remove('text-slate-600');
        } else {
            els.flashBtn.classList.remove('text-amber-500', 'bg-amber-50');
            els.flashBtn.classList.add('text-slate-600');
        }
        if (els.flashIcon) {
            els.flashIcon.textContent = cameraState.torchOn ? 'flash_on' : 'flash_off';
        }
    }

    async function toggleCameraFlash() {
        const track = getActiveVideoTrack();
        if (!track || !cameraState.torchSupported || typeof track.applyConstraints !== 'function') {
            return false;
        }
        const nextState = !cameraState.torchOn;
        try {
            await track.applyConstraints({ advanced: [{ torch: nextState }] });
            cameraState.torchOn = nextState;
            updateFlashButtonUI(true);
            return true;
        } catch (_) {
            notifyError('تعذر التحكم في الفلاش على هذا الجهاز.');
            return false;
        }
    }

    function stopActiveStream() {
        if (cameraState.activeStream) {
            try {
                const track = getActiveVideoTrack();
                if (track && cameraState.torchOn && typeof track.applyConstraints === 'function') {
                    try { track.applyConstraints({ advanced: [{ torch: false }] }); } catch (_) {}
                }
                const tracks = typeof cameraState.activeStream.getTracks === 'function'
                    ? cameraState.activeStream.getTracks()
                    : [];
                tracks.forEach(function (t) {
                    try { t.stop(); } catch (_) {}
                });
            } catch (_) {}
            cameraState.activeStream = null;
        }
        cameraState.torchOn = false;
        cameraState.torchSupported = false;
        updateFlashButtonUI(false);
        const els = getCameraEls();
        if (els && els.video) {
            try {
                if (typeof els.video.pause === 'function') els.video.pause();
                els.video.srcObject = null;
            } catch (_) {}
        }
    }

    function revokeCapturedPreview() {
        if (cameraState.capturedPreviewUrl) {
            try { URL.revokeObjectURL(cameraState.capturedPreviewUrl); } catch (_) {}
            cameraState.capturedPreviewUrl = null;
        }
        cameraState.capturedFile = null;
        const els = getCameraEls();
        if (els && els.previewImg) {
            els.previewImg.removeAttribute('src');
        }
    }

    function setCameraView(mode, errorText, hintText) {
        const els = getCameraEls();
        if (!els) return;
        const toggle = function (el, show) {
            if (!el) return;
            if (show) el.classList.remove('hidden');
            else el.classList.add('hidden');
        };

        toggle(els.loading, mode === 'loading');
        toggle(els.errorBox, mode === 'error');
        toggle(els.video, mode === 'live');
        toggle(els.previewImg, mode === 'preview');
        toggle(els.liveActions, mode === 'live');
        toggle(els.previewActions, mode === 'preview');
        toggle(els.switchBtn, mode === 'live');
        updateFlashButtonUI(mode === 'live');

        if (mode === 'error') {
            if (els.errorMsg) els.errorMsg.textContent = errorText || 'تعذر تشغيل الكاميرا.';
            if (els.errorHint) {
                if (hintText) {
                    els.errorHint.textContent = hintText;
                    els.errorHint.classList.remove('hidden');
                } else {
                    els.errorHint.textContent = '';
                    els.errorHint.classList.add('hidden');
                }
            }
            toggle(els.fallbackBtn, Boolean(cameraState.fallbackInput));
        }
    }

    function describeCameraError(err) {
        const name = (err && err.name) ? String(err.name) : '';
        if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
            return {
                msg: 'تم رفض إذن الوصول إلى الكاميرا.',
                hint: 'يرجى السماح بالوصول إلى الكاميرا من إعدادات المتصفح (أيقونة القفل بجانب رابط الموقع) ثم الضغط على إعادة المحاولة.',
            };
        }
        if (name === 'NotFoundError' || name === 'DevicesNotFoundError' || name === 'OverconstrainedError') {
            return {
                msg: 'لم يتم العثور على كاميرا متاحة على هذا الجهاز.',
                hint: 'تأكد من توصيل الكاميرا أو استخدم منتقي الملفات لاختيار صورة من جهازك.',
            };
        }
        if (name === 'NotReadableError' || name === 'TrackStartError') {
            return {
                msg: 'الكاميرا قيد الاستخدام حالياً من قِبل تطبيق أو تبويب آخر.',
                hint: 'أغلق التطبيق الآخر الذي يستخدم الكاميرا ثم اضغط إعادة المحاولة.',
            };
        }
        return {
            msg: 'تعذر تشغيل الكاميرا في المتصفح حالياً.',
            hint: 'يمكنك إعادة المحاولة أو استخدام منتقي الجهاز لرفع الصورة.',
        };
    }

    function isSecureCameraContext() {
        if (typeof global.isSecureContext === 'boolean') {
            return global.isSecureContext;
        }
        const loc = global.location;
        if (!loc) return true;
        const host = String(loc.hostname || '').toLowerCase();
        return loc.protocol === 'https:' || host === 'localhost' || host === '127.0.0.1' || host === '[::1]';
    }

    async function startCameraStream(preferredFacing) {
        stopActiveStream();
        revokeCapturedPreview();
        setCameraView('loading');

        if (!isSecureCameraContext()) {
            setCameraView(
                'error',
                'يتطلب تشغيل الكاميرا داخل المتصفح اتصالاً آمناً عبر HTTPS.',
                'افتح الموقع باستخدام https:// (أو localhost أثناء التطوير) أو استخدم منتقي الجهاز كبديل.'
            );
            return false;
        }

        const mediaDevices = global.navigator && global.navigator.mediaDevices;
        if (!mediaDevices || typeof mediaDevices.getUserMedia !== 'function') {
            setCameraView(
                'error',
                'هذا المتصفح لا يدعم تشغيل الكاميرا مباشرة داخل الصفحة.',
                'يمكنك استخدام منتقي الجهاز لاختيار صورة أو فتح كاميرا الهاتف.'
            );
            return false;
        }

        const facing = preferredFacing || cameraState.facingMode || 'environment';
        let stream = null;
        try {
            stream = await mediaDevices.getUserMedia({
                video: {
                    facingMode: { ideal: facing },
                    width: { ideal: 1920 },
                    height: { ideal: 1080 },
                },
                audio: false,
            });
        } catch (firstErr) {
            const firstName = firstErr && firstErr.name ? String(firstErr.name) : '';
            // Fallback to generic { video: true } when facingMode constraint is rejected (e.g. desktop webcams)
            if (firstName === 'OverconstrainedError' || firstName === 'ConstraintNotSatisfiedError') {
                try {
                    stream = await mediaDevices.getUserMedia({ video: true, audio: false });
                } catch (secondErr) {
                    const info = describeCameraError(secondErr);
                    setCameraView('error', info.msg, info.hint);
                    return false;
                }
            } else {
                const info = describeCameraError(firstErr);
                setCameraView('error', info.msg, info.hint);
                return false;
            }
        }

        // If modal was closed while awaiting permission, immediately release camera tracks
        if (!cameraState.isOpen) {
            try {
                (stream.getTracks ? stream.getTracks() : []).forEach(function (t) { t.stop(); });
            } catch (_) {}
            return false;
        }

        cameraState.activeStream = stream;
        cameraState.torchOn = false;
        cameraState.torchSupported = detectTorchCapability();
        const els = getCameraEls();
        if (!els || !els.video) {
            stopActiveStream();
            return false;
        }

        try {
            els.video.srcObject = stream;
            if (typeof els.video.play === 'function') {
                await els.video.play();
            }
            setCameraView('live');
            return true;
        } catch (playErr) {
            stopActiveStream();
            const info = describeCameraError(playErr);
            setCameraView('error', info.msg, info.hint);
            return false;
        }
    }

    function buildCaptureFilename() {
        const d = new Date();
        const pad = function (n) { return String(n).padStart(2, '0'); };
        return `camera_${d.getFullYear()}${pad(d.getMonth() + 1)}${pad(d.getDate())}_${pad(d.getHours())}${pad(d.getMinutes())}${pad(d.getSeconds())}.jpg`;
    }

    function dataUrlToBlob(dataUrl) {
        const parts = dataUrl.split(',');
        const mimeMatch = parts[0].match(/:(.*?);/);
        const mime = mimeMatch ? mimeMatch[1] : 'image/jpeg';
        const bstr = atob(parts[1]);
        const arr = new Uint8Array(bstr.length);
        for (let i = 0; i < bstr.length; i++) {
            arr[i] = bstr.charCodeAt(i);
        }
        return new Blob([arr], { type: mime });
    }

    function captureFrameToFile() {
        return new Promise(function (resolve, reject) {
            const els = getCameraEls();
            if (!els || !els.video || !els.canvas) {
                reject(new Error('Camera elements unavailable'));
                return;
            }
            const width = els.video.videoWidth || 1280;
            const height = els.video.videoHeight || 720;
            if (!width || !height) {
                reject(new Error('Camera stream is not ready yet'));
                return;
            }
            els.canvas.width = width;
            els.canvas.height = height;
            const ctx = els.canvas.getContext('2d');
            if (!ctx) {
                reject(new Error('Canvas 2D context unavailable'));
                return;
            }
            ctx.drawImage(els.video, 0, 0, width, height);

            const filename = buildCaptureFilename();
            const finishBlob = function (blob) {
                if (!blob || blob.size === 0) {
                    reject(new Error('Captured image blob is empty'));
                    return;
                }
                const file = new File([blob], filename, { type: 'image/jpeg', lastModified: Date.now() });
                resolve(file);
            };

            if (typeof els.canvas.toBlob === 'function') {
                els.canvas.toBlob(function (blob) {
                    if (blob) {
                        finishBlob(blob);
                    } else if (typeof els.canvas.toDataURL === 'function') {
                        try {
                            finishBlob(dataUrlToBlob(els.canvas.toDataURL('image/jpeg', 0.90)));
                        } catch (e) {
                            reject(e);
                        }
                    } else {
                        reject(new Error('Failed to encode captured frame'));
                    }
                }, 'image/jpeg', 0.90);
            } else if (typeof els.canvas.toDataURL === 'function') {
                try {
                    finishBlob(dataUrlToBlob(els.canvas.toDataURL('image/jpeg', 0.90)));
                } catch (e) {
                    reject(e);
                }
            } else {
                reject(new Error('Canvas export unavailable'));
            }
        });
    }

    async function handleCaptureClick() {
        try {
            const file = await captureFrameToFile();
            if (!isValidFile(file, { maxMb: cameraState.maxMb, imageOnly: true })) {
                return;
            }
            revokeCapturedPreview();
            cameraState.capturedFile = file;
            const els = getCameraEls();
            if (els && els.previewImg) {
                if (typeof URL !== 'undefined' && typeof URL.createObjectURL === 'function') {
                    cameraState.capturedPreviewUrl = URL.createObjectURL(file);
                    els.previewImg.src = cameraState.capturedPreviewUrl;
                }
            }
            setCameraView('preview');
        } catch (_) {
            notifyError('تعذر التقاط الصورة. يرجى المحاولة مرة أخرى.');
        }
    }

    function handleRetakeClick() {
        revokeCapturedPreview();
        if (cameraState.activeStream) {
            setCameraView('live');
        } else {
            startCameraStream(cameraState.facingMode);
        }
    }

    function handleConfirmClick() {
        const file = cameraState.capturedFile;
        const cb = cameraState.onCapture;
        closeCameraModal();
        if (file && typeof cb === 'function') {
            cb(file);
        }
    }

    function closeCameraModal() {
        cameraState.isOpen = false;
        stopActiveStream();
        revokeCapturedPreview();
        cameraState.onCapture = null;
        cameraState.fallbackInput = null;
        const els = getCameraEls();
        if (els && els.modal) {
            els.modal.classList.add('hidden');
        }
    }

    function bindCameraModalEvents() {
        if (cameraState.modalBound) return;
        const els = getCameraEls();
        if (!els) return;
        cameraState.modalBound = true;

        els.modal.addEventListener('click', closeCameraModal);
        if (els.closeBtn) els.closeBtn.addEventListener('click', closeCameraModal);
        if (els.cancelBtn) els.cancelBtn.addEventListener('click', closeCameraModal);
        if (els.captureBtn) els.captureBtn.addEventListener('click', handleCaptureClick);
        if (els.retakeBtn) els.retakeBtn.addEventListener('click', handleRetakeClick);
        if (els.confirmBtn) els.confirmBtn.addEventListener('click', handleConfirmClick);
        if (els.retryBtn) {
            els.retryBtn.addEventListener('click', function () {
                startCameraStream(cameraState.facingMode);
            });
        }
        if (els.fallbackBtn) {
            els.fallbackBtn.addEventListener('click', function () {
                const fb = cameraState.fallbackInput;
                closeCameraModal();
                if (fb && typeof fb.click === 'function') {
                    fb.click();
                }
            });
        }
        if (els.switchBtn) {
            els.switchBtn.addEventListener('click', function () {
                cameraState.facingMode = cameraState.facingMode === 'environment' ? 'user' : 'environment';
                startCameraStream(cameraState.facingMode);
            });
        }
        if (els.flashBtn) {
            els.flashBtn.addEventListener('click', function () {
                toggleCameraFlash();
            });
        }

        if (global.document && global.document.addEventListener) {
            global.document.addEventListener('keydown', function (ev) {
                if (ev.key === 'Escape' && cameraState.isOpen) {
                    ev.preventDefault();
                    closeCameraModal();
                }
            });
            global.document.addEventListener('visibilitychange', function () {
                if (global.document.hidden && cameraState.isOpen) {
                    closeCameraModal();
                }
            });
        }
        if (global.addEventListener) {
            global.addEventListener('pagehide', closeCameraModal);
            global.addEventListener('beforeunload', closeCameraModal);
        }
    }

    function openCameraModal(options) {
        const opts = options || {};
        const els = getCameraEls();
        if (!els) {
            // If modal markup is missing on a custom page, fall back to native input
            if (opts.fallbackInput && typeof opts.fallbackInput.click === 'function') {
                opts.fallbackInput.click();
            }
            return Promise.resolve(false);
        }

        bindCameraModalEvents();
        stopActiveStream();
        revokeCapturedPreview();

        cameraState.onCapture = typeof opts.onCapture === 'function' ? opts.onCapture : null;
        cameraState.fallbackInput = opts.fallbackInput || null;
        cameraState.maxMb = Number(opts.maxMb) || DEFAULT_MAX_MB;
        cameraState.facingMode = opts.facingMode || 'environment';
        cameraState.isOpen = true;

        els.modal.classList.remove('hidden');
        return startCameraStream(cameraState.facingMode);
    }

    // =========================================================================
    // Uploader Widget Binding (Multi-File, Auto-Submit, & Single-Image)
    // =========================================================================

    function bindUploaderWidget(rootEl) {
        if (!rootEl || rootEl.dataset.erpUploaderBound === '1') return;
        const primaryInput = rootEl.querySelector('[data-erp-file-input]');
        if (!primaryInput) return;

        rootEl.dataset.erpUploaderBound = '1';
        const cameraInput = rootEl.querySelector('[data-erp-camera-input]');
        const cameraTrigger = rootEl.querySelector('[data-erp-camera-trigger]');
        const dropZone = rootEl.querySelector('[data-erp-dropzone]');
        const listEl = rootEl.querySelector('.attachment-preview-list');
        const maxMb = Number(rootEl.dataset.maxMb) || DEFAULT_MAX_MB;
        const imageOnly = rootEl.dataset.imageOnly === '1';

        primaryInput._erpAccumulatedFiles = Array.from(primaryInput.files || []);

        primaryInput.addEventListener('change', function () {
            if (!primaryInput.files || !primaryInput.files.length) return;
            if (supportsDataTransfer() && primaryInput.multiple) {
                const newlyPicked = Array.from(primaryInput.files);
                mergeFilesIntoInput(primaryInput, newlyPicked, { replace: false, maxMb: maxMb, imageOnly: imageOnly });
            }
            renderChips(primaryInput, listEl);
        });

        function acceptCapturedFile(file) {
            const merged = mergeFilesIntoInput(primaryInput, [file], {
                replace: !primaryInput.multiple,
                maxMb: maxMb,
                imageOnly: true,
            });
            if (merged) {
                renderChips(primaryInput, listEl);
            }
        }

        if (cameraTrigger) {
            cameraTrigger.addEventListener('click', function (ev) {
                ev.preventDefault();
                openCameraModal({
                    fallbackInput: cameraInput,
                    maxMb: maxMb,
                    onCapture: acceptCapturedFile,
                });
            });
        }

        if (cameraInput) {
            cameraInput.addEventListener('change', function () {
                if (!cameraInput.files || !cameraInput.files.length) return;
                const merged = mergeFilesIntoInput(primaryInput, cameraInput.files, {
                    replace: !primaryInput.multiple,
                    maxMb: maxMb,
                    imageOnly: true,
                });
                if (merged) {
                    cameraInput.value = '';
                    renderChips(primaryInput, listEl);
                } else if (!supportsDataTransfer()) {
                    cameraInput.setAttribute('name', primaryInput.getAttribute('name') || 'attachments');
                    renderChips(cameraInput, listEl);
                }
            });
        }

        if (dropZone) {
            ['dragenter', 'dragover'].forEach(function (evName) {
                dropZone.addEventListener(evName, function (ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    dropZone.classList.add('border-brand-500', 'bg-brand-50/50');
                });
            });
            ['dragleave', 'drop'].forEach(function (evName) {
                dropZone.addEventListener(evName, function (ev) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    dropZone.classList.remove('border-brand-500', 'bg-brand-50/50');
                });
            });
            dropZone.addEventListener('drop', function (ev) {
                const dropped = ev.dataTransfer && ev.dataTransfer.files;
                if (dropped && dropped.length) {
                    if (mergeFilesIntoInput(primaryInput, dropped, { replace: !primaryInput.multiple, maxMb: maxMb, imageOnly: imageOnly })) {
                        renderChips(primaryInput, listEl);
                    }
                }
            });
        }
    }

    function bindAutoSubmitCameraButton(btn) {
        if (!btn || btn.dataset.erpAutoCamBound === '1') return;
        const form = btn.closest('form');
        const fileInput = form && form.querySelector('input[type="file"]');
        if (!form || !fileInput) return;

        btn.dataset.erpAutoCamBound = '1';
        const maxMb = Number(btn.dataset.maxMb) || DEFAULT_MAX_MB;

        btn.addEventListener('click', function (ev) {
            ev.preventDefault();
            openCameraModal({
                fallbackInput: fileInput,
                maxMb: maxMb,
                onCapture: function (file) {
                    const merged = mergeFilesIntoInput(fileInput, [file], {
                        replace: true,
                        maxMb: maxMb,
                        imageOnly: true,
                    });
                    if (merged) {
                        form.submit();
                    }
                },
            });
        });
    }

    function bindSingleImageCamera(cameraInputId, targetInputId, opts) {
        const doc = global.document;
        if (!doc) return;
        const cameraInput = doc.getElementById(cameraInputId);
        const targetInput = doc.getElementById(targetInputId);
        if (!cameraInput || !targetInput || cameraInput.dataset.erpSingleCamBound === '1') return;

        cameraInput.dataset.erpSingleCamBound = '1';
        const maxMb = Number((opts && opts.maxMb) || DEFAULT_MAX_MB);

        cameraInput.addEventListener('change', function () {
            if (!cameraInput.files || !cameraInput.files.length) return;
            const merged = mergeFilesIntoInput(targetInput, cameraInput.files, {
                replace: true,
                maxMb: maxMb,
                imageOnly: true,
            });
            if (merged) {
                cameraInput.value = '';
                targetInput.dispatchEvent(new Event('change', { bubbles: true }));
            } else if (!supportsDataTransfer()) {
                cameraInput.setAttribute('name', targetInput.getAttribute('name') || 'file');
                cameraInput.dispatchEvent(new Event('change', { bubbles: true }));
            }
        });
    }

    function openSingleImageCamera(cameraInputId, targetInputId, opts) {
        const doc = global.document;
        if (!doc) return Promise.resolve(false);
        const cameraInput = doc.getElementById(cameraInputId);
        const targetInput = doc.getElementById(targetInputId);
        if (!targetInput) return Promise.resolve(false);

        const maxMb = Number((opts && opts.maxMb) || DEFAULT_MAX_MB);
        bindSingleImageCamera(cameraInputId, targetInputId, { maxMb: maxMb });

        return openCameraModal({
            fallbackInput: cameraInput,
            maxMb: maxMb,
            onCapture: function (file) {
                const merged = mergeFilesIntoInput(targetInput, [file], {
                    replace: true,
                    maxMb: maxMb,
                    imageOnly: true,
                });
                if (merged) {
                    targetInput.dispatchEvent(new Event('change', { bubbles: true }));
                }
            },
        });
    }

    function initAll(scope) {
        const root = scope || global.document;
        if (!root || !root.querySelectorAll) return;
        root.querySelectorAll('[data-erp-uploader]').forEach(bindUploaderWidget);
        root.querySelectorAll('[data-erp-camera-autosubmit]').forEach(bindAutoSubmitCameraButton);
    }

    const api = {
        initAll: initAll,
        bindUploaderWidget: bindUploaderWidget,
        bindAutoSubmitCameraButton: bindAutoSubmitCameraButton,
        bindSingleImageCamera: bindSingleImageCamera,
        openSingleImageCamera: openSingleImageCamera,
        openCameraModal: openCameraModal,
        closeCameraModal: closeCameraModal,
        stopActiveStream: stopActiveStream,
        mergeFilesIntoInput: mergeFilesIntoInput,
        removeFileAtIndex: removeFileAtIndex,
        renderChips: renderChips,
        clearUploader: clearUploader,
        supportsDataTransfer: supportsDataTransfer,
        _state: cameraState,
        _describeCameraError: describeCameraError,
        _handleCaptureClick: handleCaptureClick,
        _handleRetakeClick: handleRetakeClick,
        _handleConfirmClick: handleConfirmClick,
        _toggleCameraFlash: toggleCameraFlash,
    };

    global.ERPAttachmentUploader = api;
    global.renderAttachmentPreviewChips = function (input) {
        renderChips(input);
    };

    if (global.document) {
        if (global.document.readyState === 'loading') {
            global.document.addEventListener('DOMContentLoaded', function () { initAll(global.document); });
        } else {
            initAll(global.document);
        }
    }

    if (typeof module !== 'undefined' && module.exports) {
        module.exports = api;
    }
})(typeof window !== 'undefined' ? window : globalThis);
