/**
 * Commercial ERP/CRM — Reusable Apache ECharts Lifecycle & Mobile-Safe Helper
 *
 * Guarantees:
 * - Safe mount/remount without duplicate instances or duplicate window listeners
 * - ResizeObserver + window.load + document.fonts.ready + rAF resize passes
 * - Mobile-safe `touch-action: pan-y` on chart containers & canvases so vertical
 *   page scrolling is never hijacked on Android/iOS Chrome
 * - Responsive option re-evaluation across mobile (<640px) and desktop breakpoints
 * - Default RTL Cairo typography and `tooltip.confine = true` to prevent viewport shift
 */
(function (window, document) {
    'use strict';

    if (window.ERPCharts) return;

    var registry = new Map(); // el -> entry
    var globalBound = false;
    var globalResizeRaf = null;

    function escapeHtml(str) {
        if (window.erpEscapeHtml) return window.erpEscapeHtml(str);
        return String(str == null ? '' : str).replace(/[&<>"']/g, function (ch) {
            return {
                '&': '&amp;',
                '<': '&lt;',
                '>': '&gt;',
                '"': '&quot;',
                "'": '&#39;'
            }[ch];
        });
    }

    function formatEGP(val, decimals) {
        var num = Number(val || 0);
        var d = typeof decimals === 'number' ? decimals : 2;
        return num.toLocaleString('en-US', {
            minimumFractionDigits: d,
            maximumFractionDigits: d
        });
    }

    function applyMobileTouchSafety(el, allowCanvasPan) {
        if (!el || allowCanvasPan) return;
        el.style.touchAction = 'pan-y';
        var inner = el.firstElementChild;
        if (inner && inner.style) {
            inner.style.touchAction = 'pan-y';
        }
        var canvases = el.querySelectorAll('canvas');
        for (var i = 0; i < canvases.length; i++) {
            canvases[i].style.touchAction = 'pan-y';
        }
    }

    function normalizeOption(opt) {
        if (!opt || typeof opt !== 'object') return opt;
        var merged = Object.assign({}, opt);
        merged.textStyle = Object.assign(
            { fontFamily: 'Cairo, sans-serif' },
            merged.textStyle || {}
        );
        if (merged.tooltip && typeof merged.tooltip === 'object' && !Array.isArray(merged.tooltip)) {
            merged.tooltip = Object.assign(
                {
                    confine: true,
                    appendToBody: false,
                    textStyle: { fontFamily: 'Cairo, sans-serif', fontSize: 12 },
                    extraCssText: 'direction:rtl;text-align:right;max-width:min(280px,90vw);white-space:normal;'
                },
                merged.tooltip
            );
            if (opt.tooltip && opt.tooltip.confine === undefined) {
                merged.tooltip.confine = true;
            }
        }
        return merged;
    }

    function safeResizeEntry(entry, forceRecompute) {
        if (!entry || !entry.el || !entry.chart || entry.chart.isDisposed()) return;
        if (!document.body.contains(entry.el)) {
            dispose(entry.el);
            return;
        }
        var rect = entry.el.getBoundingClientRect();
        if (rect.width <= 0 || rect.height <= 0) return;

        var isMobile = rect.width < 520 || window.innerWidth < 640;
        if (
            typeof entry.getOption === 'function' &&
            (forceRecompute || entry.lastIsMobile !== isMobile)
        ) {
            entry.lastIsMobile = isMobile;
            var nextOpt = normalizeOption(entry.getOption(rect.width, isMobile));
            if (nextOpt) {
                entry.chart.setOption(nextOpt, { notMerge: true, lazyUpdate: false });
            }
        }
        entry.chart.resize({ width: Math.floor(rect.width), height: Math.floor(rect.height) });
        applyMobileTouchSafety(entry.el, entry.allowCanvasPan);
    }

    function resizeAll(forceRecompute) {
        if (globalResizeRaf) cancelAnimationFrame(globalResizeRaf);
        globalResizeRaf = requestAnimationFrame(function () {
            globalResizeRaf = null;
            registry.forEach(function (entry) {
                safeResizeEntry(entry, !!forceRecompute);
            });
        });
    }

    function bindGlobalListeners() {
        if (globalBound) return;
        globalBound = true;

        window.addEventListener('resize', function () {
            resizeAll(false);
        }, { passive: true });

        window.addEventListener('orientationchange', function () {
            setTimeout(function () { resizeAll(true); }, 120);
        }, { passive: true });

        window.addEventListener('load', function () {
            resizeAll(false);
        });

        if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === 'function') {
            document.fonts.ready.then(function () {
                resizeAll(false);
            });
        }
    }

    function dispose(el) {
        if (!el) return;
        var entry = registry.get(el);
        if (!entry) return;
        if (entry.rafId) cancelAnimationFrame(entry.rafId);
        if (entry.observer) {
            try { entry.observer.disconnect(); } catch (e) {}
        }
        if (entry.chart && !entry.chart.isDisposed()) {
            try { entry.chart.dispose(); } catch (e) {}
        }
        registry.delete(el);
    }

    function disposeAll() {
        Array.from(registry.keys()).forEach(dispose);
    }

    function mount(elOrId, optionOrFactory, hooks) {
        if (!window.echarts) return null;
        var el = typeof elOrId === 'string' ? document.getElementById(elOrId) : elOrId;
        if (!el) return null;

        bindGlobalListeners();
        dispose(el);

        var opts = hooks || {};
        var allowCanvasPan = !!opts.allowCanvasPan;
        applyMobileTouchSafety(el, allowCanvasPan);

        var existing = window.echarts.getInstanceByDom(el);
        if (existing && !existing.isDisposed()) {
            existing.dispose();
        }

        var chart = window.echarts.init(el, null, { renderer: opts.renderer || 'canvas' });
        var rect = el.getBoundingClientRect();
        var isMobile = (rect.width > 0 ? rect.width : window.innerWidth) < 520 || window.innerWidth < 640;

        var getOption = typeof optionOrFactory === 'function'
            ? optionOrFactory
            : function () { return optionOrFactory; };

        var initialOpt = normalizeOption(getOption(rect.width || el.clientWidth || 320, isMobile));
        if (initialOpt) {
            chart.setOption(initialOpt, true);
        }
        applyMobileTouchSafety(el, allowCanvasPan);

        if (typeof opts.onClick === 'function') {
            chart.on('click', function (params) {
                opts.onClick(params, chart);
            });
        }

        var entry = {
            el: el,
            chart: chart,
            getOption: getOption,
            lastIsMobile: isMobile,
            allowCanvasPan: allowCanvasPan,
            observer: null,
            rafId: null
        };

        if (typeof window.ResizeObserver === 'function') {
            var ro = new window.ResizeObserver(function () {
                if (entry.rafId) cancelAnimationFrame(entry.rafId);
                entry.rafId = requestAnimationFrame(function () {
                    entry.rafId = null;
                    safeResizeEntry(entry, false);
                });
            });
            ro.observe(el);
            entry.observer = ro;
        }

        registry.set(el, entry);

        // Deferred post-layout resize to catch Tailwind Play CDN style injection
        requestAnimationFrame(function () {
            safeResizeEntry(entry, false);
            setTimeout(function () {
                safeResizeEntry(entry, false);
            }, 150);
        });

        if (typeof opts.onReady === 'function') {
            opts.onReady(chart);
        }
        return chart;
    }

    window.ERPCharts = {
        mount: mount,
        resize: function (elOrId, forceRecompute) {
            var el = typeof elOrId === 'string' ? document.getElementById(elOrId) : elOrId;
            if (el && registry.has(el)) {
                safeResizeEntry(registry.get(el), !!forceRecompute);
            }
        },
        resizeAll: resizeAll,
        dispose: dispose,
        disposeAll: disposeAll,
        formatEGP: formatEGP,
        escapeHtml: escapeHtml
    };
})(window, document);
