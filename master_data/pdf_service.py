import io
import re
from decimal import Decimal

from django.db.models import Q, Sum
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from master_data.pdf_core import (
    EMERALD_700,
    ROSE_700,
    SLATE_50,
    SLATE_200,
    SLATE_500,
    SLATE_700,
    SLATE_900,
    TEAL_BRAND,
    TEAL_DARK,
    NumberedCanvas,
    _build_header,
    _build_section_title,
    _ensure_arabic_fonts,
    _get_styles,
    _load_logo_flowable,
    _rtl_table,
    _xml_escape,
    ar,
    ar_multiline,
    fmt_money,
    fmt_money_rtl,
    fmt_qty,
    rtl_kv_paragraph,
)
from master_data.invoice_context import build_order_invoice_context


def generate_order_pdf(doc_type, order, options=None, user=None):
    """
    Generate an A4 RTL PDF for SalesOrder, PurchaseOrder, SalesReturnOrder, or PurchaseReturnOrder.
    Returns (bytes, filename).
    """
    opts = {
        "include_company_info": True,
        "include_party_info": True,
        "include_items": True,
        "include_totals": True,
        "include_payments": True,
        "include_returns": True,
        "include_notes": True,
        "include_signatures": False,
    }
    if options:
        opts.update(options)

    styles = _get_styles()
    buf = io.BytesIO()
    footer_user = (user.get_full_name() or user.username) if user else ""

    ctx = build_order_invoice_context(order, user=user)
    doc_title = ctx["doc_title"]
    doc_num = ctx["order_number"]
    date_str = ctx["order_date_str"]
    party = ctx["party"]
    party_label = ctx["party_label"]
    wh_name = ctx["warehouse_name"]
    status_label = ctx["status_ar"]
    lines = ctx["lines"]
    payments = ctx["payments"] if opts["include_payments"] else []
    returns = ctx["returns"] if opts["include_returns"] else []
    paid_total = ctx["total_paid"]
    returned_total = ctx["total_returned"]
    balance_due = ctx["remaining_due"]
    items_disc = ctx["items_discount_total"]
    custom_disc = ctx["custom_discount_amount"]
    custom_disc_pct = ctx["custom_discount_percentage"]
    shipping = ctx["shipping_fees"]

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        rightMargin=14 * mm,
        leftMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=18 * mm,
        title=f"{doc_title} - {doc_num}",
    )

    story = []
    extra_meta = []
    if ctx.get("fiscal_number"):
        extra_meta.append((ctx.get("fiscal_label") or "رقم الفاتورة", ctx["fiscal_number"]))
        if ctx.get("fiscal_date_str"):
            extra_meta.append(("تاريخ الإصدار", ctx["fiscal_date_str"]))
    extra_meta.extend([("الحالة", status_label), ("المخزن", wh_name)])
    if ctx["payment_status_ar"]:
        extra_meta.append(("حالة السداد", ctx["payment_status_ar"]))
    if ctx["due_date_str"]:
        extra_meta.append(("تاريخ الاستحقاق", ctx["due_date_str"]))
    if ctx["parent_order_number"]:
        extra_meta.append(("الطلب الأصلي", ctx["parent_order_number"]))
    if ctx["memo_number"]:
        extra_meta.append(("إذن المخزن", ctx["memo_number"]))

    _build_header(
        story,
        styles,
        doc_title=doc_title,
        doc_number=doc_num,
        doc_date_str=date_str,
        include_company_info=opts["include_company_info"],
        extra_meta=extra_meta,
    )

    # Party info card (RTL-safe KV rows, saved delivery address preferred, NO overall account balance)
    if opts["include_party_info"] and party:
        party_rows = [
            [
                rtl_kv_paragraph("المنطقة", ctx["party_area"], styles["body"]),
                rtl_kv_paragraph("الاسم", ctx["party_name"], styles["body_bold"]),
            ],
            [
                rtl_kv_paragraph("الهاتف", ctx["party_phone"], styles["body"], value_is_ltr=True),
                Paragraph(
                    f"{ar_multiline(ctx['party_address'], font_size=8.5, max_width=76 * mm)} <b>{ar('العنوان:')}</b>",
                    styles["body"],
                ),
            ],
        ]
        if ctx.get("party_tax_id") or ctx.get("party_tax_card") or ctx.get("party_commercial_registry"):
            tax_val = ctx.get("party_tax_id") or ctx.get("party_tax_card") or ""
            cr_val = ctx.get("party_commercial_registry") or ""
            party_rows.append([
                rtl_kv_paragraph("السجل التجاري", cr_val, styles["body"], value_is_ltr=True) if cr_val else Paragraph("", styles["body"]),
                rtl_kv_paragraph("التسجيل / البطاقة الضريبية", tax_val, styles["body"], value_is_ltr=True) if tax_val else Paragraph("", styles["body"]),
            ])
        ptbl = Table(party_rows, colWidths=[85 * mm, 97 * mm])
        ptbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]))
        _build_section_title(story, styles, party_label)
        story.append(ptbl)
        story.append(Spacer(1, 5 * mm))

    # Items Table (complete line breakdown including SKU, batch/expiry, condition, discount %/amt, tax %/amt)
    if opts["include_items"]:
        _build_section_title(story, styles, "بنود الأصناف")
        headers = ["#", "الصنف", "الكمية", "السعر", "الخصم", "الضريبة", "الإجمالي"]
        widths = [9 * mm, 67 * mm, 16 * mm, 22 * mm, 22 * mm, 21 * mm, 25 * mm]
        t_rows = []
        for ln in lines:
            prod_parts = []
            if ln["sku_code"]:
                prod_parts.append(f"{ln['product_name']} ({ln['sku_code']})")
            else:
                prod_parts.append(ln["product_name"])
            meta_bits = []
            if ctx["show_batch_expiry"] and ln["batch_number"]:
                meta_bits.append(f"تشغيلة: {ln['batch_number']}")
            if ctx["show_batch_expiry"] and ln["expiry_date"]:
                meta_bits.append(f"صلاحية: {ln['expiry_date']}")
            if ctx["show_condition"] and ln["condition_ar"]:
                meta_bits.append(f"الحالة: {ln['condition_ar']}")
            full_prod_text = "\n".join([prod_parts[0]] + ([" | ".join(meta_bits)] if meta_bits else []))

            disc_display = fmt_money(ln["discount_amount"])
            if ln["discount_percentage"]:
                disc_display = f"{disc_display}<br/>({ln['discount_percentage']:g}%)"
            tax_display = fmt_money(ln["tax_amount"])
            if ln["tax_percentage"]:
                tax_display = f"{tax_display}<br/>({ln['tax_percentage']:g}%)"

            t_rows.append([
                Paragraph(str(ln["index"]), styles["td_c"]),
                Paragraph(ar_multiline(full_prod_text, font_size=7.8, max_width=62 * mm), styles["td_r"]),
                Paragraph(fmt_qty(ln["quantity"]), styles["td_c"]),
                Paragraph(fmt_money(ln["unit_price"]), styles["td_c"]),
                Paragraph(disc_display, styles["td_c"]),
                Paragraph(tax_display, styles["td_c"]),
                Paragraph(fmt_money(ln["net_total"]), styles["td_bold_c"]),
            ])
        if not t_rows:
            t_rows.append([Paragraph(ar("لا توجد بنود"), styles["td_c"])] + [Paragraph("", styles["td_c"])] * 6)
        story.append(_rtl_table(headers, t_rows, widths, styles))
        story.append(Spacer(1, 5 * mm))

    # Totals summary (strictly order-level financials, NO overall customer/vendor account balance)
    if opts["include_totals"]:
        total_lines = [
            ("الإجمالي قبل الخصم", fmt_money_rtl(ctx["subtotal"])),
        ]
        if items_disc:
            total_lines.append(("خصم الأصناف", fmt_money_rtl(items_disc)))
        if custom_disc:
            disc_lbl = f"خصم إضافي ({custom_disc_pct:g}%)" if custom_disc_pct else "خصم إضافي"
            total_lines.append((disc_lbl, fmt_money_rtl(custom_disc)))
        if ctx["tax_amount"]:
            total_lines.append(("إجمالي الضريبة", fmt_money_rtl(ctx["tax_amount"])))
        if shipping:
            total_lines.append(("مصاريف الشحن", fmt_money_rtl(shipping)))
        total_lines.append(("الإجمالي النهائي", fmt_money_rtl(ctx["grand_total"])))
        if ctx["has_payment_tracking"] and paid_total is not None:
            total_lines.append(("إجمالي المسدد / المحصل", fmt_money_rtl(paid_total)))
            if returned_total:
                total_lines.append(("إجمالي المرتجعات", fmt_money_rtl(returned_total)))
            total_lines.append(("المتبقي المستحق على الطلب", fmt_money_rtl(balance_due)))

        sum_rows = []
        for label, val in total_lines:
            is_grand = label in ("الإجمالي النهائي", "المتبقي المستحق على الطلب")
            style_k = styles["body_bold"] if is_grand else styles["body"]
            style_v = styles["td_bold_c"] if is_grand else styles["td_c"]
            sum_rows.append([Paragraph(val, style_v), Paragraph(ar(label), style_k)])

        sum_tbl = Table(sum_rows, colWidths=[48 * mm, 54 * mm], hAlign="LEFT")
        sum_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, SLATE_200),
            ("GRID", (0, 0), (-1, -1), 0.3, SLATE_200),
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(sum_tbl)
        story.append(Spacer(1, 5 * mm))

    # Linked Active Non-Reversed Payments
    if opts["include_payments"] and payments:
        _build_section_title(story, styles, "الدفعات / التحصيلات المرتبطة")
        p_headers = ["#", "التاريخ", "الخزنة", "الطريقة", "المبلغ"]
        p_widths = [18 * mm, 32 * mm, 52 * mm, 40 * mm, 40 * mm]
        p_rows = []
        for p in payments:
            p_rows.append([
                Paragraph(f"#{p['serial_num']}", styles["td_c"]),
                Paragraph(p["date_str"], styles["td_c"]),
                Paragraph(ar(p["vault_name"]), styles["td_r"]),
                Paragraph(ar(p["method_ar"]), styles["td_c"]),
                Paragraph(fmt_money_rtl(p["amount"]), styles["td_bold_c"]),
            ])
        story.append(_rtl_table(p_headers, p_rows, p_widths, styles))
        story.append(Spacer(1, 5 * mm))

    # Linked Active Returns
    if opts["include_returns"] and returns:
        _build_section_title(story, styles, "المرتجعات المرتبطة")
        r_headers = ["رقم المرتجع", "التاريخ", "الحالة", "الإجمالي"]
        r_widths = [45 * mm, 35 * mm, 62 * mm, 40 * mm]
        r_rows = []
        for r in returns:
            r_rows.append([
                Paragraph(r["order_number"], styles["td_c"]),
                Paragraph(r["date_str"], styles["td_c"]),
                Paragraph(ar(r["status_ar"]), styles["td_c"]),
                Paragraph(fmt_money_rtl(r["grand_total"]), styles["td_bold_c"]),
            ])
        story.append(_rtl_table(r_headers, r_rows, r_widths, styles))
        story.append(Spacer(1, 5 * mm))

    # Notes (line-aware Arabic wrapping)
    if opts["include_notes"] and ctx["notes"]:
        _build_section_title(story, styles, "ملاحظات")
        story.append(Paragraph(ar_multiline(ctx["notes"], font_size=8.5, max_width=178 * mm), styles["body"]))
        story.append(Spacer(1, 5 * mm))

    # Signatures (proper <br/><br/> markup)
    if opts["include_signatures"]:
        sig_tbl = Table(
            [[
                Paragraph(f"{ar('توقيع المستلم / العميل')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('اعتماد الحسابات')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('توقيع المسئول')}<br/><br/>........................", styles["td_c"]),
            ]],
            colWidths=[60 * mm, 60 * mm, 62 * mm],
        )
        sig_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(sig_tbl)

    doc.build(story, canvasmaker=lambda *a, **kw: NumberedCanvas(*a, footer_user=footer_user, **kw))
    pdf_bytes = buf.getvalue()
    buf.close()
    safe_num = re.sub(r"[^A-Za-z0-9_-]", "_", str(doc_num))
    return pdf_bytes, f"{doc_type}_{safe_num}.pdf"


def generate_account_statement_pdf(
    party_type,
    contact,
    start_date,
    end_date,
    category="all",
    include_line_details=False,
    user=None,
):
    """
    Generate Customer or Supplier Account Statement PDF with:
    - True Opening Balance before start_date
    - Chronological running balance across all transactions in [start_date, end_date]
    - True Closing Balance (invariant to display category filter)
    - Optional category filter ('all', 'orders', 'returns', 'payments', 'adjustments')
    - Optional line-item breakdown (batched prefetch, zero N+1)
    """
    styles = _get_styles()
    buf = io.BytesIO()
    footer_user = (user.get_full_name() or user.username) if user else ""

    if party_type == "customer":
        from sales.models import CustomerTransaction, SalesOrder, SalesReturnOrder

        doc_title = "كشف حساب عميل"
        # Caller has already verified CustomerAccount/Contact access; never filter
        # ledger lines by created_by=user on 'own' scope or accountant/manager
        # entries would be omitted and corrupt Opening/Running/Closing balances.
        base_qs = CustomerTransaction.objects.filter(account__customer=contact)
        before_agg = base_qs.filter(transaction_date__lt=start_date).aggregate(
            d=Sum("debit"), c=Sum("credit")
        )
        opening_balance = (before_agg["d"] or Decimal("0.00")) - (before_agg["c"] or Decimal("0.00"))

        period_txs = list(
            base_qs.filter(transaction_date__gte=start_date, transaction_date__lte=end_date)
            .select_related("sales_order", "sales_return_order")
            .order_by("transaction_date", "id")
        )

        # Compute true running balance chronologically before applying display filter
        running = opening_balance
        total_debit = Decimal("0.00")
        total_credit = Decimal("0.00")
        enriched = []
        cat_map = {
            "orders": ("sales",),
            "returns": ("sales_return",),
            "payments": ("collection",),
            "adjustments": ("adjustment", "settlement"),
        }
        target_reasons = cat_map.get(category)

        for tx in period_txs:
            running = running + (tx.debit or Decimal("0.00")) - (tx.credit or Decimal("0.00"))
            total_debit += tx.debit or Decimal("0.00")
            total_credit += tx.credit or Decimal("0.00")
            if target_reasons is None or tx.reason in target_reasons:
                enriched.append((tx, running))
        closing_balance = running

        # Batch prefetch linked SalesOrder / SalesReturnOrder line items if requested
        items_by_ref = {}
        items_by_so_id = {}
        items_by_sret_id = {}
        if include_line_details and enriched:
            so_ids = set()
            sret_ids = set()
            order_nums = set()
            ret_nums = set()
            for tx, _ in enriched:
                if getattr(tx, "sales_order_id", None):
                    so_ids.add(tx.sales_order_id)
                if getattr(tx, "sales_return_order_id", None):
                    sret_ids.add(tx.sales_return_order_id)
                for m in re.findall(r"SO-[A-Za-z0-9-]+", tx.description or ""):
                    order_nums.add(m)
                for m in re.findall(r"(?:SRET|SRO)-[A-Za-z0-9-]+", tx.description or ""):
                    ret_nums.add(m)
            if so_ids or order_nums:
                so_q = Q(id__in=so_ids) | Q(order_number__in=order_nums)
                for o in SalesOrder.objects.filter(customer=contact).filter(so_q).prefetch_related("items__product"):
                    it_list = list(o.items.all())
                    items_by_so_id[o.id] = it_list
                    items_by_ref[o.order_number] = it_list
            if sret_ids or ret_nums:
                sret_q = Q(id__in=sret_ids) | Q(order_number__in=ret_nums)
                for r in SalesReturnOrder.objects.filter(customer=contact).filter(sret_q).prefetch_related("items__product"):
                    it_list = list(r.items.all())
                    items_by_sret_id[r.id] = it_list
                    items_by_ref[r.order_number] = it_list

    elif party_type == "vendor":
        from purchases.models import PurchaseOrder
        from treasury.models import VendorTransaction

        doc_title = "كشف حساب مورد"
        base_qs = VendorTransaction.objects.filter(account__supplier=contact)
        before_agg = base_qs.filter(transaction_date__lt=start_date).aggregate(
            d=Sum("debit"), c=Sum("credit")
        )
        # Vendor payable balance = credits (invoices) - debits (payments/returns)
        opening_balance = (before_agg["c"] or Decimal("0.00")) - (before_agg["d"] or Decimal("0.00"))

        period_txs = list(
            base_qs.filter(transaction_date__gte=start_date, transaction_date__lte=end_date)
            .select_related("purchase_order")
            .order_by("transaction_date", "id")
        )

        running = opening_balance
        total_debit = Decimal("0.00")
        total_credit = Decimal("0.00")
        enriched = []
        cat_map = {
            "orders": "purchase",
            "returns": "purchase_returns",
            "payments": "purchase_payments",
            "adjustments": "adjustment",
        }
        target_reason = cat_map.get(category)

        for tx in period_txs:
            running = running + (tx.credit or Decimal("0.00")) - (tx.debit or Decimal("0.00"))
            total_debit += tx.debit or Decimal("0.00")
            total_credit += tx.credit or Decimal("0.00")
            if target_reason is None or tx.reason == target_reason:
                enriched.append((tx, running))
        closing_balance = running

        items_by_ref = {}
        if include_line_details and enriched:
            po_ids = [tx.purchase_order_id for tx, _ in enriched if tx.purchase_order_id]
            if po_ids:
                for po in PurchaseOrder.objects.filter(supplier=contact, id__in=po_ids).prefetch_related("items__product"):
                    items_by_ref[po.id] = list(po.items.all())
    else:
        raise ValueError(f"Unsupported statement party type: {party_type}")

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        rightMargin=14 * mm,
        leftMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=18 * mm,
        title=f"{doc_title} - {contact.name}",
    )

    story = []
    period_str = f"{start_date.strftime('%d/%m/%Y')}  ->  {end_date.strftime('%d/%m/%Y')}"
    cat_labels = {
        "all": "جميع الحركات",
        "orders": "الفواتير فقط",
        "returns": "المرتجعات فقط",
        "payments": "المدفوعات / التحصيلات فقط",
        "adjustments": "التسويات فقط",
    }
    _build_header(
        story,
        styles,
        doc_title=doc_title,
        doc_number=f"STMT-{contact.pk}",
        doc_date_str=period_str,
        include_company_info=True,
        extra_meta=[
            ("الطرف", contact.name),
            ("نطاق العرض", cat_labels.get(category, "جميع الحركات")),
        ],
    )

    from master_data.formatting import get_currency_symbol
    curr_ar = ar(get_currency_symbol())
    # Financial Summary Box
    sum_rows = [
        [
            Paragraph(f"{fmt_money(closing_balance)} {curr_ar}", styles["td_bold_c"]),
            Paragraph(f"{fmt_money(total_credit)} {curr_ar}", styles["td_c"]),
            Paragraph(f"{fmt_money(total_debit)} {curr_ar}", styles["td_c"]),
            Paragraph(f"{fmt_money(opening_balance)} {curr_ar}", styles["td_bold_c"]),
        ],
        [
            Paragraph(ar("الرصيد الختامي"), styles["th"]),
            Paragraph(ar("إجمالي الدائن"), styles["th"]),
            Paragraph(ar("إجمالي المدين"), styles["th"]),
            Paragraph(ar("الرصيد الافتتاحي"), styles["th"]),
        ],
    ]
    # Header row on top, values below
    sum_tbl = Table([sum_rows[1], sum_rows[0]], colWidths=[45 * mm, 45 * mm, 45 * mm, 47 * mm])
    sum_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), SLATE_900),
        ("BACKGROUND", (0, 1), (-1, 1), SLATE_50),
        ("GRID", (0, 0), (-1, -1), 0.5, SLATE_200),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(sum_tbl)
    story.append(Spacer(1, 5 * mm))

    # Ledger Table
    headers = ["#", "التاريخ", "النوع / البيان", "التوصيف", "مدين", "دائن", "الرصيد"]
    widths = [15 * mm, 22 * mm, 26 * mm, 53 * mm, 22 * mm, 22 * mm, 22 * mm]
    t_rows = []
    for tx, run_bal in enriched:
        reason_label = tx.get_reason_display() if hasattr(tx, "get_reason_display") else tx.reason
        desc_text = tx.description or "—"
        if include_line_details:
            matched_items = []
            if party_type == "vendor" and getattr(tx, "purchase_order_id", None):
                matched_items = items_by_ref.get(tx.purchase_order_id, [])
            elif party_type == "customer":
                if getattr(tx, "sales_return_order_id", None) and tx.sales_return_order_id in items_by_sret_id:
                    matched_items = items_by_sret_id[tx.sales_return_order_id]
                elif getattr(tx, "sales_order_id", None) and tx.sales_order_id in items_by_so_id:
                    matched_items = items_by_so_id[tx.sales_order_id]
                else:
                    for ref_key, ref_items in items_by_ref.items():
                        if ref_key in (tx.description or ""):
                            matched_items = ref_items
                            break
            if matched_items:
                sub_lines = [
                    f"• {it.product.name} ({fmt_qty(it.quantity)} × {fmt_money(it.unit_price)})"
                    for it in matched_items[:12]
                ]
                if len(matched_items) > 12:
                    sub_lines.append(f"... +{len(matched_items) - 12}")
                desc_text = desc_text + "\n" + "\n".join(sub_lines)

        t_rows.append([
            Paragraph(f"#{tx.serial}", styles["td_c"]),
            Paragraph(tx.transaction_date.strftime("%d/%m/%Y"), styles["td_c"]),
            Paragraph(ar(reason_label), styles["td_c"]),
            Paragraph(ar(desc_text), styles["td_r"]),
            Paragraph(fmt_money(tx.debit), styles["td_c"]),
            Paragraph(fmt_money(tx.credit), styles["td_c"]),
            Paragraph(fmt_money(run_bal), styles["td_bold_c"]),
        ])

    if not t_rows:
        t_rows.append([Paragraph(ar("لا توجد حركات مطابقة في هذه الفترة"), styles["td_c"])] + [Paragraph("", styles["td_c"])] * 6)

    story.append(_rtl_table(headers, t_rows, widths, styles))

    doc.build(story, canvasmaker=lambda *a, **kw: NumberedCanvas(*a, footer_user=footer_user, **kw))
    pdf_bytes = buf.getvalue()
    buf.close()
    return pdf_bytes, f"statement_{party_type}_{contact.pk}_{start_date:%Y%m%d}_{end_date:%Y%m%d}.pdf"
