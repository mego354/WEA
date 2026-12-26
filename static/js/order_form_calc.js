/**
 * Commercial ERP/CRM — Shared Order & Return Form Calculation Utility
 * Locale-safe numeric parsing & live preview totals matching backend Decimal rules.
 * Backend services remain the sole authoritative financial source.
 */
(function (window) {
    'use strict';

    const ARABIC_DIGITS = {
        '٠': '0', '١': '1', '٢': '2', '٣': '3', '٤': '4',
        '٥': '5', '٦': '6', '٧': '7', '٨': '8', '٩': '9',
        '۰': '0', '۱': '1', '۲': '2', '۳': '3', '۴': '4',
        '۵': '5', '۶': '6', '۷': '7', '۸': '8', '۹': '9',
    };

    function round2(value) {
        const num = Number(value);
        if (!Number.isFinite(num)) return 0;
        return Math.round((num + Number.EPSILON) * 100) / 100;
    }

    function parseNum(raw, fallback) {
        const fb = fallback !== undefined ? fallback : 0;
        if (raw === null || raw === undefined) return fb;
        if (typeof raw === 'number') return Number.isFinite(raw) ? raw : fb;
        let s = String(raw).trim();
        if (!s) return fb;
        s = s.replace(/[٠-٩۰-۹]/g, (ch) => ARABIC_DIGITS[ch] || ch);
        s = s.replace(/\u066B/g, '.').replace(/\u066C/g, '').replace(/\u2212/g, '-');
        if (s.includes(',') && s.includes('.')) {
            if (s.lastIndexOf(',') > s.lastIndexOf('.')) {
                s = s.replace(/\./g, '').replace(',', '.');
            } else {
                s = s.replace(/,/g, '');
            }
        } else if (s.includes(',')) {
            s = s.replace(',', '.');
        }
        const parsed = Number(s);
        return Number.isFinite(parsed) ? parsed : fb;
    }

    function calcLine(quantity, unitPrice, discountPct, taxPct) {
        const qty = Math.max(0, parseNum(quantity, 0));
        const price = Math.max(0, parseNum(unitPrice, 0));
        const discPct = Math.min(100, Math.max(0, parseNum(discountPct, 0)));
        const tPct = Math.min(100, Math.max(0, parseNum(taxPct, 0)));

        const subtotal = round2(qty * price);
        const discountAmount = discPct > 0 ? round2(subtotal * (discPct / 100)) : 0;
        const afterDiscount = Math.max(0, round2(subtotal - discountAmount));
        const taxAmount = tPct > 0 ? round2(afterDiscount * (tPct / 100)) : 0;
        const total = round2(afterDiscount + taxAmount);

        return {
            quantity: qty,
            unitPrice: price,
            discountPct: discPct,
            taxPct: tPct,
            subtotal: subtotal,
            discountAmount: discountAmount,
            afterDiscount: afterDiscount,
            taxAmount: taxAmount,
            total: total,
        };
    }

    function calcCustomDiscount(afterItemsDiscount, customDiscountPct, customDiscountAmt, mode) {
        const base = Math.max(0, round2(afterItemsDiscount));
        const activeMode = String(mode || '').toLowerCase() === 'amount' ? 'amount' : 'percentage';

        if (activeMode === 'amount') {
            const rawAmt = Math.max(0, parseNum(customDiscountAmt, 0));
            const amt = Math.min(base, round2(rawAmt));
            const pct = base > 0 ? Math.min(100, round2((amt / base) * 100)) : 0;
            return {
                mode: 'amount',
                pct: pct,
                amt: amt,
                exceeded: rawAmt > base && base > 0,
            };
        }

        const pct = Math.min(100, Math.max(0, round2(parseNum(customDiscountPct, 0))));
        const amt = pct > 0 ? round2(base * (pct / 100)) : 0;
        return {
            mode: 'percentage',
            pct: pct,
            amt: amt,
            exceeded: false,
        };
    }

    function calcOrderTotals(lines, customDiscountPct, shippingFees, customDiscountAmt, customDiscountMode) {
        let rawSubtotal = 0;
        let itemsDiscountTotal = 0;
        let taxTotal = 0;

        (lines || []).forEach((line) => {
            const res = calcLine(line.quantity, line.unitPrice, line.discountPct, line.taxPct);
            rawSubtotal = round2(rawSubtotal + res.subtotal);
            itemsDiscountTotal = round2(itemsDiscountTotal + res.discountAmount);
            taxTotal = round2(taxTotal + res.taxAmount);
        });

        const afterItemsDiscount = Math.max(0, round2(rawSubtotal - itemsDiscountTotal));
        const discRes = calcCustomDiscount(
            afterItemsDiscount,
            customDiscountPct,
            customDiscountAmt,
            customDiscountMode
        );
        const customDiscountAmount = discRes.amt;
        const afterAllDiscount = Math.max(0, round2(afterItemsDiscount - customDiscountAmount));
        const shipping = Math.max(0, parseNum(shippingFees, 0));
        const grandTotal = round2(afterAllDiscount + taxTotal + shipping);

        return {
            rawSubtotal: rawSubtotal,
            itemsDiscountTotal: itemsDiscountTotal,
            afterItemsDiscount: afterItemsDiscount,
            customDiscountMode: discRes.mode,
            customDiscountPct: discRes.pct,
            customDiscountAmount: customDiscountAmount,
            taxTotal: taxTotal,
            shipping: shipping,
            grandTotal: grandTotal,
        };
    }

    function formatMoney(value) {
        return round2(value).toFixed(2);
    }

    window.ERPOrderCalc = {
        round2: round2,
        parseNum: parseNum,
        calcLine: calcLine,
        calcCustomDiscount: calcCustomDiscount,
        calcOrderTotals: calcOrderTotals,
        formatMoney: formatMoney,
    };
})(window);
