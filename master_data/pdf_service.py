import io
import re
from decimal import Decimal

from django.db.models import Sum
from reportlab.lib import colors
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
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
    TEAL_SOFT,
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
    build_erp_header,
    build_kpi_strip,
    build_rtl_table,
    build_section_banner,
    create_erp_pdf_doc,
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

    doc, content_width, canvasmaker = create_erp_pdf_doc(
        buf,
        title=f"{doc_title} - {doc_num}",
        orientation="portrait",
        user=user,
    )

    story = []
    extra_meta = [("الحالة", status_label), ("المخزن", wh_name)]
    if ctx["payment_status_ar"]:
        extra_meta.append(("حالة السداد", ctx["payment_status_ar"]))
    if ctx["due_date_str"]:
        extra_meta.append(("تاريخ الاستحقاق", ctx["due_date_str"]))
    if ctx["parent_order_number"]:
        extra_meta.append(("الطلب الأصلي", ctx["parent_order_number"]))
    if ctx["memo_number"]:
        extra_meta.append(("إذن المخزن", ctx["memo_number"]))

    build_erp_header(
        story,
        styles,
        doc_title=doc_title,
        doc_number=doc_num,
        doc_date_str=date_str,
        include_company_info=opts["include_company_info"],
        extra_meta=extra_meta,
        content_width=content_width,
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
                    f"{ar_multiline(ctx['party_address'], font_size=8.2, max_width=78 * mm)} <b>{ar('العنوان:')}</b>",
                    styles["body"],
                ),
            ],
        ]
        if ctx["party_tax_card"]:
            party_rows.append([
                Paragraph("", styles["body"]),
                rtl_kv_paragraph("البطاقة الضريبية", ctx["party_tax_card"], styles["body"], value_is_ltr=True),
            ])
        ptbl = Table(party_rows, colWidths=[88 * mm, content_width - 88 * mm])
        ptbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]))
        _build_section_title(story, styles, party_label, content_width=content_width)
        story.append(ptbl)
        story.append(Spacer(1, 5 * mm))

    # Items Table (complete line breakdown including SKU, batch/expiry, condition, discount %/amt, tax %/amt)
    if opts["include_items"]:
        _build_section_title(story, styles, "بنود الأصناف", content_width=content_width, badge_text=f"{len(lines)} صنف" if lines else "")
        headers = ["#", "الصنف", "الكمية", "السعر", "الخصم", "الضريبة", "الإجمالي"]
        widths = [9 * mm, 71 * mm, 16 * mm, 22 * mm, 22 * mm, 21 * mm, 25 * mm]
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
                Paragraph(ar_multiline(full_prod_text, font_size=7.8, max_width=66 * mm), styles["td_r"]),
                Paragraph(fmt_qty(ln["quantity"]), styles["td_c"]),
                Paragraph(fmt_money(ln["unit_price"]), styles["td_c"]),
                Paragraph(disc_display, styles["td_c"]),
                Paragraph(tax_display, styles["td_c"]),
                Paragraph(fmt_money(ln["net_total"]), styles["td_bold_c"]),
            ])
        if not t_rows:
            t_rows.append([Paragraph(ar("لا توجد بنود"), styles["td_c"])] + [Paragraph("", styles["td_c"])] * 6)
        story.append(build_rtl_table(headers, t_rows, widths, styles))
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
        _build_section_title(story, styles, "الدفعات / التحصيلات المرتبطة", content_width=content_width, badge_text=f"{len(payments)} دفعة")
        p_headers = ["#", "التاريخ", "الخزنة", "الطريقة", "المبلغ"]
        p_widths = [18 * mm, 32 * mm, 56 * mm, 40 * mm, 40 * mm]
        p_rows = []
        for p in payments:
            p_rows.append([
                Paragraph(f"#{p['serial_num']}", styles["td_c"]),
                Paragraph(p["date_str"], styles["td_c"]),
                Paragraph(ar(p["vault_name"]), styles["td_r"]),
                Paragraph(ar(p["method_ar"]), styles["td_c"]),
                Paragraph(fmt_money_rtl(p["amount"]), styles["td_bold_c"]),
            ])
        story.append(build_rtl_table(p_headers, p_rows, p_widths, styles))
        story.append(Spacer(1, 5 * mm))

    # Linked Active Returns
    if opts["include_returns"] and returns:
        _build_section_title(story, styles, "المرتجعات المرتبطة", content_width=content_width, badge_text=f"{len(returns)} مرتجع")
        r_headers = ["رقم المرتجع", "التاريخ", "الحالة", "الإجمالي"]
        r_widths = [45 * mm, 35 * mm, 66 * mm, 40 * mm]
        r_rows = []
        for r in returns:
            r_rows.append([
                Paragraph(r["order_number"], styles["td_c"]),
                Paragraph(r["date_str"], styles["td_c"]),
                Paragraph(ar(r["status_ar"]), styles["td_c"]),
                Paragraph(fmt_money_rtl(r["grand_total"]), styles["td_bold_c"]),
            ])
        story.append(build_rtl_table(r_headers, r_rows, r_widths, styles))
        story.append(Spacer(1, 5 * mm))

    # Notes (line-aware Arabic wrapping)
    if opts["include_notes"] and ctx["notes"]:
        _build_section_title(story, styles, "ملاحظات", content_width=content_width)
        story.append(Paragraph(ar_multiline(ctx["notes"], font_size=8.2, max_width=content_width - 4 * mm), styles["body"]))
        story.append(Spacer(1, 5 * mm))

    # Signatures (proper <br/><br/> markup)
    if opts["include_signatures"]:
        sig_col_w = content_width / 3.0
        sig_tbl = Table(
            [[
                Paragraph(f"{ar('توقيع المستلم / العميل')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('اعتماد الحسابات')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('توقيع المسئول')}<br/><br/>........................", styles["td_c"]),
            ]],
            colWidths=[sig_col_w, sig_col_w, sig_col_w],
        )
        sig_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(sig_tbl)

    doc.build(story, canvasmaker=canvasmaker)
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
            .order_by("transaction_date", "id")
        )

        # Compute true running balance chronologically before applying display filter
        running = opening_balance
        total_debit = Decimal("0.00")
        total_credit = Decimal("0.00")
        enriched = []
        cat_map = {
            "orders": "sales",
            "returns": "sales_return",
            "payments": "collection",
        }
        target_reason = cat_map.get(category)

        for tx in period_txs:
            running = running + (tx.debit or Decimal("0.00")) - (tx.credit or Decimal("0.00"))
            total_debit += tx.debit or Decimal("0.00")
            total_credit += tx.credit or Decimal("0.00")
            if target_reason is None or tx.reason == target_reason:
                enriched.append((tx, running))
        closing_balance = running

        # Batch prefetch linked SalesOrder / SalesReturnOrder line items if requested
        items_by_ref = {}
        if include_line_details and enriched:
            order_nums = set()
            ret_nums = set()
            for tx, _ in enriched:
                for m in re.findall(r"SO-[A-Za-z0-9-]+", tx.description or ""):
                    order_nums.add(m)
                for m in re.findall(r"SRO-[A-Za-z0-9-]+", tx.description or ""):
                    ret_nums.add(m)
            if order_nums:
                for o in SalesOrder.objects.filter(customer=contact, order_number__in=order_nums).prefetch_related("items__product"):
                    items_by_ref[o.order_number] = list(o.items.all())
            if ret_nums:
                for r in SalesReturnOrder.objects.filter(customer=contact, order_number__in=ret_nums).prefetch_related("items__product"):
                    items_by_ref[r.order_number] = list(r.items.all())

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

    doc, content_width, canvasmaker = create_erp_pdf_doc(
        buf,
        title=f"{doc_title} - {contact.name}",
        orientation="portrait",
        user=user,
    )

    story = []
    period_str = f"{start_date.strftime('%Y-%m-%d')}  ->  {end_date.strftime('%Y-%m-%d')}"
    cat_labels = {
        "all": "جميع الحركات",
        "orders": "الفواتير فقط",
        "returns": "المرتجعات فقط",
        "payments": "المدفوعات / التحصيلات فقط",
        "adjustments": "التسويات فقط",
    }
    build_erp_header(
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
        content_width=content_width,
    )

    # Financial Summary Strip (unified KPI cards with canonical fmt_money_rtl)
    kpi_tbl = build_kpi_strip(
        [
            {"label": "الرصيد الافتتاحي", "value": opening_balance, "format": "money_rtl", "tone": "slate"},
            {"label": "إجمالي المدين", "value": total_debit, "format": "money_rtl", "tone": "amber"},
            {"label": "إجمالي الدائن", "value": total_credit, "format": "money_rtl", "tone": "emerald"},
            {"label": "الرصيد الختامي", "value": closing_balance, "format": "money_rtl", "tone": "teal"},
        ],
        content_width,
        styles,
        cols=4,
    )
    if kpi_tbl is not None:
        story.append(kpi_tbl)
        story.append(Spacer(1, 5 * mm))

    # Ledger Table (186mm content width, line-aware Arabic wrapping for multiline line-item details)
    _build_section_title(story, styles, "حركات الحساب خلال الفترة", content_width=content_width, badge_text=f"{len(enriched)} حركة" if enriched else "")
    headers = ["#", "التاريخ", "النوع / البيان", "التوصيف", "مدين", "دائن", "الرصيد"]
    widths = [15 * mm, 22 * mm, 26 * mm, 57 * mm, 22 * mm, 22 * mm, 22 * mm]
    t_rows = []
    for tx, run_bal in enriched:
        reason_label = tx.get_reason_display() if hasattr(tx, "get_reason_display") else tx.reason
        desc_text = tx.description or "—"
        if include_line_details:
            matched_items = []
            if party_type == "vendor" and getattr(tx, "purchase_order_id", None):
                matched_items = items_by_ref.get(tx.purchase_order_id, [])
            elif party_type == "customer":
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
            Paragraph(tx.transaction_date.strftime("%Y-%m-%d"), styles["td_c"]),
            Paragraph(ar(reason_label), styles["td_c"]),
            Paragraph(ar_multiline(desc_text, font_size=7.8, max_width=52 * mm), styles["td_r"]),
            Paragraph(fmt_money(tx.debit), styles["td_c"]),
            Paragraph(fmt_money(tx.credit), styles["td_c"]),
            Paragraph(fmt_money(run_bal), styles["td_bold_c"]),
        ])

    if not t_rows:
        t_rows.append([Paragraph(ar("لا توجد حركات مطابقة في هذه الفترة"), styles["td_c"])] + [Paragraph("", styles["td_c"])] * 6)

    story.append(build_rtl_table(headers, t_rows, widths, styles))

    doc.build(story, canvasmaker=canvasmaker)
    pdf_bytes = buf.getvalue()
    buf.close()
    return pdf_bytes, f"statement_{party_type}_{contact.pk}_{start_date:%Y%m%d}_{end_date:%Y%m%d}.pdf"


def generate_collection_pdf(collection, fmt="simple", options=None, user=None):
    """
    Generate an A4 RTL PDF for a single `sales.Collection` using the unified
    `master_data/pdf_core.py` design system.

    Formats:
    - `simple`   (مختصر — بدون تفاصيل): voucher receipt header, core customer/vault/order
                 fields, collected amount, payment method, collector, status, optional signatures.
    - `detailed` (مفصل — بالتفاصيل الكاملة): everything in `simple`, plus full notes, due date,
                 creation/update timestamps, reversal audit details (if reversed), authorized
                 linked SalesOrder commercial breakdown & line items (reusing `build_order_invoice_context`),
                 sibling active collections, safely matched Vault/Customer ledger references,
                 attachment filenames (never private URLs), and optional overall customer account
                 balance ONLY when explicitly requested AND authorized (`sales:customers/accounting`).
    """
    from django.contrib.contenttypes.models import ContentType
    from django.utils import timezone
    from accounts.permissions import can_user_access_object, has_perm_or_admin
    from master_data.models import ERPAttachment
    from master_data.pdf_core import (
        ROSE_SOFT,
        resolve_footer_user,
    )
    from sales.models import CustomerAccount, CustomerTransaction
    from treasury.models import VaultTransaction

    mode = "detailed" if str(fmt or "").strip().lower() == "detailed" else "simple"
    opts = {
        "include_company_info": True,
        "include_signatures": False,
        "include_customer_balance": False,
    }
    if options:
        opts.update(options)

    styles = _get_styles()
    buf = io.BytesIO()
    doc_title = "بيان تحصيل مفصل" if mode == "detailed" else "سند / بيان تحصيل عميل"
    doc_num = f"COL-{collection.serial_num}"
    col_date_str = collection.collection_date.strftime("%Y-%m-%d") if collection.collection_date else "—"
    status_ar = "معكوس / ملغى" if collection.is_reversed else "نشط"
    method_ar = collection.get_payment_method_display()
    vault_name = collection.vault.name if collection.vault_id and collection.vault else "—"
    collector_name = resolve_footer_user(collection.created_by) or "—"

    doc, content_width, canvasmaker = create_erp_pdf_doc(
        buf,
        title=f"{doc_title} - #{collection.serial_num}",
        orientation="portrait",
        user=user,
    )

    extra_meta = [
        ("الحالة", status_ar),
        ("طريقة الدفع", method_ar),
        ("الخزنة", vault_name),
        ("الصيغة", "مفصل بالتفاصيل" if mode == "detailed" else "مختصر بدون تفاصيل"),
    ]
    story = []
    build_erp_header(
        story,
        styles,
        doc_title=doc_title,
        doc_number=doc_num,
        doc_date_str=col_date_str,
        include_company_info=opts["include_company_info"],
        extra_meta=extra_meta,
        content_width=content_width,
    )

    # Reversal warning banner if reversed
    if collection.is_reversed:
        rev_dt = (
            timezone.localtime(collection.reversed_at).strftime("%Y-%m-%d %H:%M")
            if collection.reversed_at else "—"
        )
        rev_by = resolve_footer_user(collection.reversed_by) or "—"
        rev_txt = f"تنبيه: هذا السند معكوس / ملغى بتاريخ {rev_dt} بواسطة {rev_by}."
        if mode == "detailed" and (collection.reversal_reason or "").strip():
            rev_txt += f"\nسبب العكس: {collection.reversal_reason.strip()}"
        rev_tbl = Table(
            [[Paragraph(ar_multiline(rev_txt, font_size=8.2, max_width=content_width - 14), styles["body_bold"])]],
            colWidths=[content_width],
        )
        rev_tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), ROSE_SOFT),
            ("BOX", (0, 0), (-1, -1), 0.6, ROSE_700),
            ("LINEAFTER", (0, 0), (0, 0), 3, ROSE_700),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ]))
        story.append(rev_tbl)
        story.append(Spacer(1, 4 * mm))

    # Core KPI strip
    kpi_tbl = build_kpi_strip(
        [
            {
                "label": "المبلغ المحصل",
                "value": collection.amount,
                "format": "money_rtl",
                "tone": "rose" if collection.is_reversed else "emerald",
            },
            {
                "label": "طريقة التحصيل",
                "value": method_ar,
                "tone": "teal",
            },
            {
                "label": "حالة السند",
                "value": status_ar,
                "tone": "rose" if collection.is_reversed else "slate",
            },
        ],
        content_width,
        styles,
        cols=3,
    )
    if kpi_tbl is not None:
        story.append(kpi_tbl)
        story.append(Spacer(1, 4.5 * mm))

    # Core Customer & Collection Details Card
    cust = collection.customer
    area_parts = []
    if cust and getattr(cust, "area", None):
        area_parts.append(cust.area.name)
    if cust and getattr(cust, "brick", None):
        area_parts.append(cust.brick.name)
    area_display = " / ".join(area_parts) if area_parts else "—"
    cust_phone = (getattr(cust, "mobile", "") or getattr(cust, "phone", "") or "—") if cust else "—"
    linked_order = collection.sales_order if collection.sales_order_id else None
    order_ref_str = linked_order.order_number if linked_order else "سند عام (غير مرتبط بطلب)"

    info_rows = [
        [
            rtl_kv_paragraph("المنطقة / الخط", area_display, styles["body"]),
            rtl_kv_paragraph("العميل", cust.name if cust else "—", styles["body_bold"]),
        ],
        [
            rtl_kv_paragraph("الهاتف", cust_phone, styles["body"], value_is_ltr=True),
            rtl_kv_paragraph("الخزنة المودع بها", vault_name, styles["body"]),
        ],
        [
            rtl_kv_paragraph("المحصل", collector_name, styles["body"]),
            rtl_kv_paragraph(
                "أمر البيع المرتبط",
                order_ref_str,
                styles["body_bold"] if linked_order else styles["body"],
                value_is_ltr=bool(linked_order),
            ),
        ],
    ]
    if mode == "detailed":
        due_str = collection.due_date.strftime("%Y-%m-%d") if collection.due_date else "—"
        created_str = (
            timezone.localtime(collection.created_at).strftime("%Y-%m-%d %H:%M")
            if collection.created_at else "—"
        )
        updated_str = (
            timezone.localtime(collection.updated_at).strftime("%Y-%m-%d %H:%M")
            if collection.updated_at else "—"
        )
        updated_by_str = resolve_footer_user(collection.updated_by) or "—"
        info_rows.append([
            rtl_kv_paragraph("تاريخ الاستحقاق", due_str, styles["body"], value_is_ltr=True),
            rtl_kv_paragraph("تاريخ التسجيل", created_str, styles["body"], value_is_ltr=True),
        ])
        if collection.updated_by_id:
            info_rows.append([
                rtl_kv_paragraph("آخر تعديل بواسطة", updated_by_str, styles["body"]),
                rtl_kv_paragraph("تاريخ التحديث", updated_str, styles["body"], value_is_ltr=True),
            ])

    info_tbl = Table(info_rows, colWidths=[content_width * 0.48, content_width * 0.52])
    info_tbl.setStyle(TableStyle([
        ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
        ("GRID", (0, 0), (-1, -1), 0.3, SLATE_200),
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    _build_section_title(story, styles, "بيانات سند التحصيل والعميل", content_width=content_width)
    story.append(info_tbl)
    story.append(Spacer(1, 4.5 * mm))

    # Detailed Mode Sections
    if mode == "detailed":
        # 1. Notes
        if (collection.notes or "").strip():
            _build_section_title(story, styles, "ملاحظات التحصيل", content_width=content_width)
            story.append(
                Paragraph(
                    ar_multiline(collection.notes.strip(), font_size=8.2, max_width=content_width - 4 * mm),
                    styles["body"],
                )
            )
            story.append(Spacer(1, 4 * mm))

        # 2. Linked Sales Order Breakdown (strict object-level DataScope check + reuse build_order_invoice_context)
        if linked_order is not None and (user is None or can_user_access_object(user, linked_order, "view")):
            order_ctx = build_order_invoice_context(linked_order, user=user)
            _build_section_title(
                story,
                styles,
                f"تفاصيل أمر البيع المرتبط ({order_ctx['order_number']})",
                content_width=content_width,
                badge_text=order_ctx["status_ar"],
            )
            order_kpis = build_kpi_strip(
                [
                    {"label": "إجمالي الطلب", "value": order_ctx["grand_total"], "format": "money_rtl", "tone": "slate"},
                    {"label": "إجمالي المحصل على الطلب", "value": order_ctx["total_paid"], "format": "money_rtl", "tone": "emerald"},
                    {"label": "إجمالي المرتجعات", "value": order_ctx["total_returned"], "format": "money_rtl", "tone": "amber"},
                    {"label": "المتبقي على الطلب", "value": order_ctx["remaining_due"], "format": "money_rtl", "tone": "teal"},
                ],
                content_width,
                styles,
                cols=4,
            )
            if order_kpis is not None:
                story.append(order_kpis)
                story.append(Spacer(1, 3.5 * mm))

            # Order line items
            if order_ctx["lines"]:
                headers = ["#", "الصنف", "الكمية", "السعر", "الخصم", "الضريبة", "الإجمالي"]
                widths = [9 * mm, 71 * mm, 16 * mm, 22 * mm, 22 * mm, 21 * mm, 25 * mm]
                item_rows = []
                for ln in order_ctx["lines"]:
                    p_txt = f"{ln['product_name']} ({ln['sku_code']})" if ln["sku_code"] else ln["product_name"]
                    disc_disp = fmt_money(ln["discount_amount"])
                    if ln["discount_percentage"]:
                        disc_disp = f"{disc_disp}<br/>({ln['discount_percentage']:g}%)"
                    tax_disp = fmt_money(ln["tax_amount"])
                    if ln["tax_percentage"]:
                        tax_disp = f"{tax_disp}<br/>({ln['tax_percentage']:g}%)"
                    item_rows.append([
                        Paragraph(str(ln["index"]), styles["td_c"]),
                        Paragraph(ar_multiline(p_txt, font_size=7.8, max_width=66 * mm), styles["td_r"]),
                        Paragraph(fmt_qty(ln["quantity"]), styles["td_c"]),
                        Paragraph(fmt_money(ln["unit_price"]), styles["td_c"]),
                        Paragraph(disc_disp, styles["td_c"]),
                        Paragraph(tax_disp, styles["td_c"]),
                        Paragraph(fmt_money(ln["net_total"]), styles["td_bold_c"]),
                    ])
                story.append(build_rtl_table(headers, item_rows, widths, styles))
                story.append(Spacer(1, 4 * mm))

            # Sibling active collections on the same order
            if order_ctx["payments"]:
                _build_section_title(
                    story,
                    styles,
                    "التحصيلات النشطة المرتبطة بهذا الطلب",
                    content_width=content_width,
                    badge_text=f"{len(order_ctx['payments'])} سند",
                )
                p_headers = ["#", "التاريخ", "الخزنة", "الطريقة", "المبلغ"]
                p_widths = [20 * mm, 30 * mm, 56 * mm, 40 * mm, 40 * mm]
                p_rows = [
                    [
                        Paragraph(f"#{p['serial_num']}", styles["td_bold_c"] if p["serial_num"] == collection.serial_num else styles["td_c"]),
                        Paragraph(p["date_str"], styles["td_c"]),
                        Paragraph(ar(p["vault_name"]), styles["td_r"]),
                        Paragraph(ar(p["method_ar"]), styles["td_c"]),
                        Paragraph(fmt_money_rtl(p["amount"]), styles["td_bold_c"]),
                    ]
                    for p in order_ctx["payments"]
                ]
                story.append(build_rtl_table(p_headers, p_rows, p_widths, styles))
                story.append(Spacer(1, 4 * mm))

        # 3. Financial Audit References (VaultTransaction via indexed ref + CustomerTransaction)
        audit_rows = []
        vtxs = list(
            VaultTransaction.objects.filter(
                reference_id=collection.serial_num,
                reference_type__in=(
                    "customer_collection",
                    "collection_reversal",
                    "collection_adjustment",
                    "customer_collection_reversal",
                    "customer_collection_adjustment",
                ),
            ).select_related("vault").order_by("created_at", "id")
        )
        for vtx in vtxs:
            vtx_dt = timezone.localtime(vtx.created_at).strftime("%Y-%m-%d %H:%M") if vtx.created_at else "—"
            audit_rows.append([
                Paragraph(f"VTX-{vtx.pk}", styles["td_c"]),
                Paragraph(ar(f"حركة خزنة ({vtx.vault.name})"), styles["td_r"]),
                Paragraph(vtx_dt, styles["td_c"]),
                Paragraph(fmt_money_rtl(vtx.amount), styles["td_bold_c"]),
            ])

        ctxs = list(
            CustomerTransaction.objects.filter(
                account__customer=cust,
                reason="collection",
                description__contains=f"#{collection.serial_num}",
            ).order_by("transaction_date", "id")[:5]
        ) if cust else []
        for ctx_tx in ctxs:
            tx_amt = ctx_tx.credit if (ctx_tx.credit and ctx_tx.credit > 0) else ctx_tx.debit
            audit_rows.append([
                Paragraph(f"CTX-{ctx_tx.serial}", styles["td_c"]),
                Paragraph(ar("قيد حساب العميل (تحصيل)"), styles["td_r"]),
                Paragraph(ctx_tx.transaction_date.strftime("%Y-%m-%d") if ctx_tx.transaction_date else "—", styles["td_c"]),
                Paragraph(fmt_money_rtl(tx_amt), styles["td_bold_c"]),
            ])

        if audit_rows:
            _build_section_title(story, styles, "المراجع المالية والقيود المرتبطة", content_width=content_width)
            story.append(
                build_rtl_table(
                    ["المرجع", "نوع الحركة", "التاريخ", "المبلغ"],
                    audit_rows,
                    [30 * mm, 76 * mm, 38 * mm, 42 * mm],
                    styles,
                )
            )
            story.append(Spacer(1, 4 * mm))

        # 4. Attachment Names Only (zero private URL exposure)
        col_ct = ContentType.objects.get_for_model(collection)
        attachments = list(
            ERPAttachment.objects.filter(content_type=col_ct, object_id=collection.pk)
            .only("original_filename", "file_size_bytes", "created_at")
            .order_by("created_at", "id")
        )
        if attachments:
            _build_section_title(
                story,
                styles,
                "المرفقات المسجلة على السند",
                content_width=content_width,
                badge_text=f"{len(attachments)} مرفق",
            )
            att_rows = [
                [
                    Paragraph(str(idx), styles["td_c"]),
                    Paragraph(ar_multiline(att.original_filename or "مرفق", font_size=7.8, max_width=110 * mm), styles["td_r"]),
                    Paragraph(f"{(att.file_size_bytes or 0) / 1024:.1f} KB", styles["td_c"]),
                ]
                for idx, att in enumerate(attachments, 1)
            ]
            story.append(build_rtl_table(["#", "اسم الملف", "الحجم"], att_rows, [16 * mm, 130 * mm, 40 * mm], styles))
            story.append(Spacer(1, 4 * mm))

        # 5. Optional Overall Customer Account Balance (strict opt-in + permission + DataScope check)
        if opts.get("include_customer_balance") and cust and user is not None:
            if has_perm_or_admin(user, "sales:customers/accounting"):
                acct = CustomerAccount.objects.filter(customer=cust).first()
                if acct is not None and can_user_access_object(user, acct, "view"):
                    from sales.services import CustomerAccountService
                    cm = CustomerAccountService.compute_accounts_due_metrics([acct]).get(acct.id, {})
                    eff_bal = cm.get("effective_balance", acct.current_balance) or Decimal("0.00")
                    ovd_bal = cm.get("overdue_balance", acct.overdue_balance) or Decimal("0.00")
                    _build_section_title(story, styles, "ملخص رصيد حساب العميل (اختياري)", content_width=content_width)
                    bal_kpis = build_kpi_strip(
                        [
                            {"label": "الرصيد الحالي للحساب", "value": eff_bal, "format": "money_rtl", "tone": "indigo"},
                            {"label": "المديونية المتأخرة", "value": ovd_bal, "format": "money_rtl", "tone": "amber"},
                        ],
                        content_width,
                        styles,
                        cols=2,
                    )
                    if bal_kpis is not None:
                        story.append(bal_kpis)
                        story.append(Spacer(1, 4 * mm))

    # Optional Signatures
    if opts["include_signatures"]:
        sig_col_w = content_width / 3.0
        sig_tbl = Table(
            [[
                Paragraph(f"{ar('توقيع العميل / المسلم')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('اعتماد الحسابات')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('توقيع المحصل')}<br/><br/>........................", styles["td_c"]),
            ]],
            colWidths=[sig_col_w, sig_col_w, sig_col_w],
        )
        sig_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(sig_tbl)

    doc.build(story, canvasmaker=canvasmaker)
    pdf_bytes = buf.getvalue()
    buf.close()
    return pdf_bytes, f"collection_{collection.serial_num}_{mode}.pdf"


def build_collections_list_pdf_payload(qs, f_state, fmt="simple", user=None):
    """
    Build a canonical `ERPReportPDFBuilder` payload from the already DataScope-filtered
    and `_apply_collections_list_filters`-filtered `Collection` queryset.
    Excludes reversed collections from active totals, matching `collections_list` KPIs.
    """
    from django.db.models import Count, Q, Sum
    from master_data.pdf_builder import DEFAULT_MAX_PDF_ROWS
    from master_data.pdf_core import resolve_footer_user

    mode = "detailed" if str(fmt or "").strip().lower() == "detailed" else "simple"

    # Authoritative aggregate KPIs across ALL matched rows (not truncated)
    agg = qs.aggregate(
        active_count=Count("id", filter=Q(is_reversed=False)),
        reversed_count=Count("id", filter=Q(is_reversed=True)),
        active_amount=Sum("amount", filter=Q(is_reversed=False)),
        vaults_count=Count("vault", filter=Q(is_reversed=False), distinct=True),
    )
    active_count = agg["active_count"] or 0
    reversed_count = agg["reversed_count"] or 0
    active_amount = agg["active_amount"] or Decimal("0.00")
    vaults_count = agg["vaults_count"] or 0

    # Date range & active filter summary
    d_from = f_state.get("date_from") or ""
    d_to = f_state.get("date_to") or ""
    if d_from and d_to:
        period_label = f"{d_from}  ->  {d_to}"
    elif d_from:
        period_label = f"من {d_from}"
    elif d_to:
        period_label = f"حتى {d_to}"
    else:
        period_label = "كل الفترات"

    chips = f_state.get("active_filters") or []
    filter_summary = " | ".join(f"{c['label']}: {c['value']}" for c in chips) if chips else "بدون فلاتر إضافية"

    # Single optimized query up to guardrail + 1 so builder detects truncation cleanly
    rows_qs = (
        qs.select_related(
            "customer",
            "customer__area",
            "customer__brick",
            "vault",
            "sales_order",
            "created_by",
            "reversed_by",
        )
        .order_by("-serial_num")[: DEFAULT_MAX_PDF_ROWS + 1]
    )
    col_objs = list(rows_qs)

    rows_data = []
    for c in col_objs:
        area_bits = []
        if c.customer_id and c.customer:
            if c.customer.area_id and c.customer.area:
                area_bits.append(c.customer.area.name)
            if c.customer.brick_id and c.customer.brick:
                area_bits.append(c.customer.brick.name)
        notes_text = (c.notes or "").strip()
        if c.is_reversed and (c.reversal_reason or "").strip():
            notes_text = (f"{notes_text} | سبب العكس: {c.reversal_reason.strip()}" if notes_text else f"سبب العكس: {c.reversal_reason.strip()}")
        rows_data.append({
            "serial": f"#{c.serial_num}",
            "collection_date": c.collection_date.strftime("%Y-%m-%d") if c.collection_date else "—",
            "customer": c.customer.name if c.customer_id and c.customer else "—",
            "area_brick": " / ".join(area_bits) if area_bits else "—",
            "sales_order": c.sales_order.order_number if c.sales_order_id and c.sales_order else "سند عام",
            "vault": c.vault.name if c.vault_id and c.vault else "—",
            "payment_method": c.get_payment_method_display(),
            "collector": resolve_footer_user(c.created_by) or "—",
            "status": "معكوس" if c.is_reversed else "نشط",
            "due_date": c.due_date.strftime("%Y-%m-%d") if c.due_date else "—",
            "notes": notes_text or "—",
            "amount": c.amount or Decimal("0.00"),
        })

    kpi_cards = [
        {"label": "السندات النشطة", "value": active_count, "format": "int", "tone": "slate"},
        {"label": "إجمالي المحصل (النشط)", "value": active_amount, "format": "money_rtl", "tone": "emerald"},
        {"label": "الخزن المستلمة", "value": vaults_count, "format": "int", "tone": "teal"},
        {"label": "السندات المعكوسة", "value": reversed_count, "format": "int", "tone": "rose" if reversed_count else "slate"},
    ]

    if mode == "detailed":
        columns = [
            {"header": "السند", "key": "serial", "width": 10, "align": "center"},
            {"header": "التاريخ", "key": "collection_date", "width": 12, "align": "center"},
            {"header": "العميل", "key": "customer", "width": 22, "align": "right"},
            {"header": "المنطقة / الخط", "key": "area_brick", "width": 16, "align": "right"},
            {"header": "أمر البيع", "key": "sales_order", "width": 13, "align": "center"},
            {"header": "الخزنة", "key": "vault", "width": 15, "align": "right"},
            {"header": "الطريقة", "key": "payment_method", "width": 11, "align": "center"},
            {"header": "المحصل", "key": "collector", "width": 14, "align": "right"},
            {"header": "الحالة", "key": "status", "width": 9, "align": "center"},
            {"header": "الاستحقاق", "key": "due_date", "width": 11, "align": "center"},
            {"header": "الملاحظات / العكس", "key": "notes", "width": 22, "align": "right"},
            {"header": "المبلغ (ج.م)", "key": "amount", "width": 13, "align": "center", "pdf_format": "money"},
        ]
        summary_row = {
            "serial": "الإجمالي النشط",
            "amount": active_amount,
        }
    else:
        columns = [
            {"header": "رقم السند", "key": "serial", "width": 12, "align": "center"},
            {"header": "التاريخ", "key": "collection_date", "width": 14, "align": "center"},
            {"header": "العميل", "key": "customer", "width": 28, "align": "right"},
            {"header": "الخزنة", "key": "vault", "width": 20, "align": "right"},
            {"header": "طريقة الدفع", "key": "payment_method", "width": 14, "align": "center"},
            {"header": "الحالة", "key": "status", "width": 10, "align": "center"},
            {"header": "المبلغ (ج.م)", "key": "amount", "width": 16, "align": "center", "pdf_format": "money"},
        ]
        summary_row = {
            "serial": "الإجمالي النشط",
            "amount": active_amount,
        }

    sections = [
        {
            "kind": "kpi_grid",
            "title": "ملخص التحصيلات",
            "cards": kpi_cards,
            "cols": 4,
        },
        {
            "kind": "table",
            "title": "سجل سندات التحصيل",
            "columns": columns,
            "rows": rows_data,
            "summary_row": summary_row if rows_data else None,
            "empty_message": "لا توجد سندات تحصيل مطابقة للفلاتر المحددة.",
            "badge_text": f"{active_count + reversed_count} سند",
            "footnote": "ملاحظة: الإجمالي النشط يستبعد السندات المعكوسة تلقائياً بما يتطابق مع إحصائيات النظام." if reversed_count else "",
        },
    ]

    # Detailed mode adds authoritative Vault & Payment Method breakdown across full filtered queryset
    if mode == "detailed":
        pm_labels = dict(qs.model._meta.get_field("payment_method").choices)
        bd_qs = (
            qs.filter(is_reversed=False)
            .values("vault__name", "payment_method")
            .annotate(cnt=Count("id"), total=Sum("amount"))
            .order_by("vault__name", "payment_method")
        )
        bd_rows = [
            {
                "vault": row["vault__name"] or "—",
                "payment_method": pm_labels.get(row["payment_method"], row["payment_method"] or "—"),
                "cnt": row["cnt"] or 0,
                "total": row["total"] or Decimal("0.00"),
            }
            for row in bd_qs
        ]
        sections.append({
            "kind": "table",
            "title": "تحليل التحصيلات النشطة حسب الخزنة وطريقة الدفع",
            "columns": [
                {"header": "الخزنة", "key": "vault", "width": 34, "align": "right"},
                {"header": "طريقة الدفع", "key": "payment_method", "width": 24, "align": "center"},
                {"header": "عدد السندات النشطة", "key": "cnt", "width": 18, "align": "center", "pdf_format": "int"},
                {"header": "إجمالي المحصل (ج.م)", "key": "total", "width": 24, "align": "center", "pdf_format": "money"},
            ],
            "rows": bd_rows,
            "summary_row": {"vault": "الإجمالي العام", "cnt": active_count, "total": active_amount} if bd_rows else None,
            "empty_message": "لا توجد تحصيلات نشطة للتحليل.",
            "badge_text": f"{len(bd_rows)} بند" if bd_rows else "",
        })

    return {
        "title": "كشف سندات التحصيل المفصل" if mode == "detailed" else "كشف سندات التحصيل",
        "subtitle": "مفصل بالتفاصيل الكاملة" if mode == "detailed" else "مختصر بدون تفاصيل",
        "period_label": period_label,
        "filter_summary": filter_summary,
        "filename_prefix": f"collections_statement_{mode}",
        "sections": sections,
    }


def _build_styled_rtl_table(headers, raw_rows, col_widths, styles, aligns=None, has_summary_row=False):
    """
    Convert plain-string rows into styled `Paragraph` cells and delegate to `build_rtl_table`.
    Summary row (when `has_summary_row=True`) renders in bold styles (`td_bold_*`).
    """
    col_count = len(headers)
    eff_aligns = list(aligns) if aligns else ["C"] * col_count
    last_idx = len(raw_rows) - 1
    para_rows = []
    for r_idx, row in enumerate(raw_rows):
        is_sum = has_summary_row and r_idx == last_idx
        p_row = []
        for c_idx, val in enumerate(row):
            al = eff_aligns[c_idx] if c_idx < len(eff_aligns) else "C"
            if is_sum:
                st = styles["td_bold_r"] if al == "R" else (styles["td_bold_l"] if al == "L" else styles["td_bold_c"])
            else:
                st = styles["td_r"] if al == "R" else (styles["td_l"] if al == "L" else styles["td_c"])
            txt = "—" if val is None or str(val) == "" else str(val)
            formatted = ar_multiline(txt) if "\n" in txt else ar(txt)
            p_row.append(Paragraph(formatted, st))
        para_rows.append(p_row)
    return build_rtl_table(
        headers,
        para_rows,
        col_widths,
        styles,
        repeat_rows=1,
        has_summary_row=has_summary_row,
    )


def generate_payroll_run_pdf(run, entries, fmt="detailed", options=None, user=None):
    """
    Generate a branded A4 Arabic RTL PDF for a `PayrollRun` strictly scoped to the
    supplied `entries` iterable. Reuses `master_data.pdf_core` primitives and computes
    every KPI & summary total exclusively from `entries` so area-scoped managers never
    see totals from employees outside their permitted DataScope.
    Returns `(pdf_bytes, filename)`.
    """
    opts = {
        "include_company_info": True,
        "include_signatures": True,
        "include_notes": True,
    }
    if options:
        opts.update(options)

    mode = "simple" if str(fmt or "").strip().lower() == "simple" else "detailed"
    entries_list = list(entries)
    styles = _get_styles()
    buf = io.BytesIO()

    orientation = "landscape" if mode == "detailed" else "portrait"
    period_label = f"{run.year}-{run.month:02d}"
    doc_title = "كشف المرتبات الشهري المفصل" if mode == "detailed" else "كشف المرتبات الشهري"

    doc, content_width, canvasmaker = create_erp_pdf_doc(
        buf,
        title=f"{doc_title} - {run.run_code}",
        orientation=orientation,
        user=user,
    )

    story = []
    extra_meta = [
        ("الحالة", run.get_status_display()),
        ("عدد الموظفين", str(len(entries_list))),
    ]
    if getattr(run, "period_start", None) and getattr(run, "period_end", None):
        extra_meta.append(("فترة الاحتساب", f"{run.period_start:%Y-%m-%d} -> {run.period_end:%Y-%m-%d}"))
    if getattr(run, "accrual_journal_entry_id", None) and run.accrual_journal_entry:
        extra_meta.append(("قيد الاستحقاق", run.accrual_journal_entry.entry_number))

    if opts["include_company_info"]:
        build_erp_header(
            story,
            styles,
            doc_title=doc_title,
            doc_number=run.run_code,
            doc_date_str=period_label,
            extra_meta=extra_meta,
            content_width=content_width,
        )
    else:
        _build_section_title(story, styles, f"{doc_title} — {run.run_code} ({period_label})", content_width=content_width)

    # Compute KPI totals strictly from the scoped entries list
    tot_basic = Decimal("0.00")
    tot_allow = Decimal("0.00")
    tot_ot = Decimal("0.00")
    tot_inc = Decimal("0.00")
    tot_gross = Decimal("0.00")
    tot_mob = Decimal("0.00")
    tot_ins = Decimal("0.00")
    tot_oth = Decimal("0.00")
    tot_cust = Decimal("0.00")
    tot_adv = Decimal("0.00")
    tot_ded = Decimal("0.00")
    tot_net = Decimal("0.00")
    tot_paid = Decimal("0.00")
    tot_rem = Decimal("0.00")

    for e in entries_list:
        tot_basic += e.basic_salary or Decimal("0.00")
        tot_allow += e.allowances or Decimal("0.00")
        tot_ot += e.overtime or Decimal("0.00")
        tot_inc += e.incentives_bonuses or Decimal("0.00")
        tot_gross += e.gross_earnings or Decimal("0.00")
        tot_mob += e.mobile_deduction or Decimal("0.00")
        tot_ins += e.insurance_deduction or Decimal("0.00")
        tot_oth += e.other_deductions or Decimal("0.00")
        tot_cust += e.collection_custody_deduction or Decimal("0.00")
        tot_adv += e.advance_deduction or Decimal("0.00")
        tot_ded += e.total_deductions or Decimal("0.00")
        tot_net += e.net_salary or Decimal("0.00")
        tot_paid += e.paid_amount or Decimal("0.00")
        tot_rem += e.remaining_to_pay

    kpi_strip = build_kpi_strip(
        [
            {"label": "إجمالي المستحقات", "value": tot_gross, "format": "money_rtl", "tone": "slate"},
            {"label": "إجمالي الخصومات", "value": tot_ded, "format": "money_rtl", "tone": "rose"},
            {"label": "صافي المستحق", "value": tot_net, "format": "money_rtl", "tone": "teal"},
            {"label": "إجمالي المنصرف", "value": tot_paid, "format": "money_rtl", "tone": "emerald"},
            {"label": "إجمالي المتبقي للصرف", "value": tot_rem, "format": "money_rtl", "tone": "amber" if tot_rem > 0 else "emerald"},
        ],
        content_width,
        styles,
        cols=5,
    )
    if kpi_strip is not None:
        story.append(kpi_strip)
        story.append(Spacer(1, 3.5 * mm))

    _build_section_title(story, styles, "بيان رواتب الموظفين", content_width=content_width)

    if entries_list:
        if mode == "detailed":
            headers = [
                "#", "الموظف", "أساسي", "بدلات", "إضافي", "حوافز", "المستحقات",
                "موبايل", "تأمين", "خصومات", "عهدة", "سلف", "الصافي", "المنصرف", "المتبقي",
            ]
            ratios = [0.025, 0.130, 0.068, 0.064, 0.056, 0.060, 0.070, 0.054, 0.056, 0.062, 0.060, 0.060, 0.081, 0.077, 0.077]
            col_widths = [content_width * r for r in ratios]
            rows = []
            for idx, e in enumerate(entries_list, start=1):
                emp_label = e.employee.full_name
                if getattr(e.employee, "employee_code", ""):
                    emp_label = f"{emp_label}\n({e.employee.employee_code})"
                rows.append([
                    str(idx),
                    emp_label,
                    fmt_money(e.basic_salary),
                    fmt_money(e.allowances),
                    fmt_money(e.overtime),
                    fmt_money(e.incentives_bonuses),
                    fmt_money(e.gross_earnings),
                    fmt_money(e.mobile_deduction),
                    fmt_money(e.insurance_deduction),
                    fmt_money(e.other_deductions),
                    fmt_money(e.collection_custody_deduction),
                    fmt_money(e.advance_deduction),
                    fmt_money(e.net_salary),
                    fmt_money(e.paid_amount),
                    fmt_money(e.remaining_to_pay),
                ])
            rows.append([
                "",
                "الإجمالي",
                fmt_money(tot_basic),
                fmt_money(tot_allow),
                fmt_money(tot_ot),
                fmt_money(tot_inc),
                fmt_money(tot_gross),
                fmt_money(tot_mob),
                fmt_money(tot_ins),
                fmt_money(tot_oth),
                fmt_money(tot_cust),
                fmt_money(tot_adv),
                fmt_money(tot_net),
                fmt_money(tot_paid),
                fmt_money(tot_rem),
            ])
            aligns = ["C", "R"] + ["C"] * 13
            compact_styles = dict(styles)
            for k in ("td_r", "td_c", "td_l", "td_bold_r", "td_bold_c", "td_bold_l", "th"):
                compact_styles[k] = ParagraphStyle(
                    f"PayrollDet_{k}",
                    parent=styles[k],
                    fontSize=6.8 if k != "th" else 7.0,
                    leading=9.2,
                )
            tbl = _build_styled_rtl_table(headers, rows, col_widths, compact_styles, aligns=aligns, has_summary_row=True)
        else:
            headers = ["#", "الموظف", "المستحقات", "الخصومات", "الصافي", "المنصرف", "المتبقي", "طريقة الصرف"]
            ratios = [0.05, 0.24, 0.12, 0.11, 0.12, 0.12, 0.12, 0.12]
            col_widths = [content_width * r for r in ratios]
            rows = []
            for idx, e in enumerate(entries_list, start=1):
                emp_label = e.employee.full_name
                if getattr(e.employee, "employee_code", ""):
                    emp_label = f"{emp_label} ({e.employee.employee_code})"
                rows.append([
                    str(idx),
                    emp_label,
                    fmt_money(e.gross_earnings),
                    fmt_money(e.total_deductions),
                    fmt_money(e.net_salary),
                    fmt_money(e.paid_amount),
                    fmt_money(e.remaining_to_pay),
                    e.get_payout_method_display(),
                ])
            rows.append([
                "",
                "الإجمالي",
                fmt_money(tot_gross),
                fmt_money(tot_ded),
                fmt_money(tot_net),
                fmt_money(tot_paid),
                fmt_money(tot_rem),
                "—",
            ])
            aligns = ["C", "R", "C", "C", "C", "C", "C", "C"]
            tbl = _build_styled_rtl_table(headers, rows, col_widths, styles, aligns=aligns, has_summary_row=True)
        story.append(tbl)
        story.append(Spacer(1, 3.5 * mm))
    else:
        story.append(Paragraph(ar("لا توجد قسائم رواتب ضمن نطاق صلاحياتك لهذا الكشف."), styles["small_muted"]))
        story.append(Spacer(1, 3 * mm))

    if run.status == "reversed":
        story.append(Paragraph(
            ar("ملاحظة: هذا الكشف في حالة «معكوس» — المتبقي للصرف يساوي 0.00 ج.م تلقائياً."),
            styles["small_muted"],
        ))
        story.append(Spacer(1, 2.5 * mm))

    if opts["include_notes"] and (run.notes or "").strip():
        _build_section_title(story, styles, "ملاحظات الكشف", content_width=content_width)
        story.append(Paragraph(ar_multiline(run.notes.strip()), styles["body"]))
        story.append(Spacer(1, 3.5 * mm))

    if opts["include_signatures"]:
        sig_col_w = content_width / 3.0
        sig_tbl = Table(
            [[
                Paragraph(f"{ar('اعتماد الإدارة')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('مراجعة الحسابات')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('إعداد الموارد البشرية')}<br/><br/>........................", styles["td_c"]),
            ]],
            colWidths=[sig_col_w, sig_col_w, sig_col_w],
        )
        sig_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 9),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 9),
        ]))
        story.append(KeepTogether([Spacer(1, 2 * mm), sig_tbl]))

    doc.build(story, canvasmaker=canvasmaker)
    pdf_bytes = buf.getvalue()
    buf.close()
    safe_code = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(run.run_code or run.pk))
    return pdf_bytes, f"WEA_Payroll_{safe_code}_{mode}.pdf"


def generate_payslip_pdf(entry, options=None, user=None):
    """
    Generate a branded Portrait A4 Arabic RTL PDF for an individual `PayrollEntry` payslip.
    Uses existing persisted payroll calculations (`gross_earnings`, `total_deductions`,
    `net_salary`, `paid_amount`, `remaining_to_pay`) without recalculating payroll rules.
    Returns `(pdf_bytes, filename)`.
    """
    opts = {
        "include_company_info": True,
        "include_adjustments": True,
        "include_disbursements": True,
        "include_signatures": True,
    }
    if options:
        opts.update(options)

    run = entry.payroll_run
    emp = entry.employee
    styles = _get_styles()
    buf = io.BytesIO()

    period_label = f"{run.year}-{run.month:02d}"
    doc, content_width, canvasmaker = create_erp_pdf_doc(
        buf,
        title=f"قسيمة راتب - {emp.full_name} ({period_label})",
        orientation="portrait",
        user=user,
    )

    story = []
    extra_meta = [
        ("حالة الكشف", run.get_status_display()),
        ("طريقة الصرف", entry.get_payout_method_display()),
    ]
    if entry.payout_reference:
        extra_meta.append(("حساب / مرجع الصرف", entry.payout_reference))

    if opts["include_company_info"]:
        build_erp_header(
            story,
            styles,
            doc_title="قسيمة راتب شهرية",
            doc_number=run.run_code,
            doc_date_str=period_label,
            extra_meta=extra_meta,
            content_width=content_width,
        )
    else:
        _build_section_title(story, styles, f"قسيمة راتب شهرية — {run.run_code} ({period_label})", content_width=content_width)

    # Employee info 2-column box (RTL visual: right column is primary)
    dept_name = emp.department.name if getattr(emp, "department_id", None) and emp.department else "—"
    job_title = emp.job_title.title if getattr(emp, "job_title_id", None) and emp.job_title else "—"
    branch_name = entry.branch_snapshot.name if getattr(entry, "branch_snapshot_id", None) and entry.branch_snapshot else (
        emp.assigned_branch.name if getattr(emp, "assigned_branch_id", None) and emp.assigned_branch else "—"
    )
    half_w = content_width / 2.0
    emp_info_tbl = Table(
        [
            [
                rtl_kv_paragraph("القسم", dept_name, styles["body"]),
                rtl_kv_paragraph("اسم الموظف", emp.full_name, styles["body_bold"]),
            ],
            [
                rtl_kv_paragraph("المسمى الوظيفي", job_title, styles["body"]),
                rtl_kv_paragraph("كود الموظف", emp.employee_code or str(emp.pk), styles["body"], value_is_ltr=True),
            ],
            [
                rtl_kv_paragraph("فترة الراتب", period_label, styles["body"], value_is_ltr=True),
                rtl_kv_paragraph("الفرع", branch_name, styles["body"]),
            ],
        ],
        colWidths=[half_w, half_w],
    )
    emp_info_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
        ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, SLATE_200),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(emp_info_tbl)
    story.append(Spacer(1, 3.5 * mm))

    # Financial Summary KPI Strip
    rem_val = entry.remaining_to_pay
    kpi_strip = build_kpi_strip(
        [
            {"label": "صافي الراتب المستحق (O)", "value": entry.net_salary, "format": "money_rtl", "tone": "teal"},
            {"label": "المصروف فعلياً", "value": entry.paid_amount, "format": "money_rtl", "tone": "emerald"},
            {"label": "المتبقي للصرف", "value": rem_val, "format": "money_rtl", "tone": "amber" if rem_val > 0 else "emerald"},
        ],
        content_width,
        styles,
        cols=3,
    )
    if kpi_strip is not None:
        story.append(kpi_strip)
        story.append(Spacer(1, 3.5 * mm))

    # Earnings Breakdown Table
    _build_section_title(story, styles, "أولاً: المستحقات (D - H)", content_width=content_width)
    allow_label = "البدلات (E)"
    if (entry.allowance_adjustments_amount or Decimal("0.00")) > 0:
        allow_label = (
            f"البدلات (E) — ثابت: {fmt_money(entry.fixed_allowances_amount)} | "
            f"إضافي معتمد: {fmt_money(entry.allowance_adjustments_amount)}"
        )
    inc_label = "حوافز ومكافآت (G)"
    if (entry.rewards_amount or Decimal("0.00")) > 0 or (entry.target_incentives_amount or Decimal("0.00")) > 0:
        inc_label = (
            f"حوافز ومكافآت (G) — مكافآت: {fmt_money(entry.rewards_amount)} | "
            f"حوافز أهداف: {fmt_money(entry.target_incentives_amount)}"
        )
    earnings_rows = [
        ["الراتب الأساسي (D)", f"{fmt_money(entry.basic_salary)} ج.م"],
        [allow_label, f"{fmt_money(entry.allowances)} ج.م"],
        ["إضافي / ساعات عمل (F)", f"{fmt_money(entry.overtime)} ج.م"],
        [inc_label, f"{fmt_money(entry.incentives_bonuses)} ج.م"],
        ["إجمالي المستحقات (H)", f"{fmt_money(entry.gross_earnings)} ج.م"],
    ]
    story.append(_build_styled_rtl_table(
        ["البند", "القيمة"],
        earnings_rows,
        [content_width * 0.72, content_width * 0.28],
        styles,
        aligns=["R", "C"],
        has_summary_row=True,
    ))
    story.append(Spacer(1, 3.5 * mm))

    # Deductions Breakdown Table
    _build_section_title(story, styles, "ثانياً: الاستقطاعات والخصومات (I - N)", content_width=content_width)
    other_ded_label = "خصومات وجزاءات / غياب (K)"
    if (entry.penalties_amount or Decimal("0.00")) > 0 or (entry.absence_unpaid_deduction_amount or Decimal("0.00")) > 0:
        other_ded_label = (
            f"خصومات وجزاءات (K) — جزاءات: {fmt_money(entry.penalties_amount)} | "
            f"غياب: {fmt_money(entry.absence_unpaid_deduction_amount)}"
        )
    deductions_rows = [
        ["خصم خط الموبايل (I)", f"{fmt_money(entry.mobile_deduction)} ج.م"],
        ["التأمين الطبي / الاجتماعي (J)", f"{fmt_money(entry.insurance_deduction)} ج.م"],
        [other_ded_label, f"{fmt_money(entry.other_deductions)} ج.م"],
        ["مقاصة عهدة تحصيلات (L)", f"{fmt_money(entry.collection_custody_deduction)} ج.م"],
        ["أقساط السلف المستحقة (M)", f"{fmt_money(entry.advance_deduction)} ج.م"],
        ["إجمالي الخصومات (N)", f"{fmt_money(entry.total_deductions)} ج.م"],
    ]
    story.append(_build_styled_rtl_table(
        ["البند", "القيمة"],
        deductions_rows,
        [content_width * 0.72, content_width * 0.28],
        styles,
        aligns=["R", "C"],
        has_summary_row=True,
    ))
    story.append(Spacer(1, 3.5 * mm))

    # Approved Adjustments Table (if any)
    if opts["include_adjustments"]:
        adjs = list(entry.adjustments.exclude(status__in=("rejected", "cancelled")).order_by("effective_date", "id"))
        if adjs:
            _build_section_title(story, styles, "تفاصيل البدلات والمكافآت والجزاءات المدرجة", content_width=content_width)
            type_labels = {"reward": "مكافأة", "allowance": "بدل", "penalty": "جزاء / خصم"}
            adj_rows = [
                [
                    adj.adjustment_number or str(adj.pk),
                    adj.effective_date.strftime("%Y-%m-%d") if adj.effective_date else "—",
                    type_labels.get(adj.adjustment_type, adj.adjustment_type),
                    f"{'+' if adj.is_positive else '-'}{fmt_money(adj.amount)} ج.م",
                    adj.reason or "—",
                ]
                for adj in adjs
            ]
            story.append(_build_styled_rtl_table(
                ["الرقم", "التاريخ", "التصنيف", "المبلغ", "السبب"],
                adj_rows,
                [content_width * 0.16, content_width * 0.15, content_width * 0.14, content_width * 0.17, content_width * 0.38],
                styles,
                aligns=["C", "C", "C", "C", "R"],
            ))
            story.append(Spacer(1, 3.5 * mm))

    # Active Disbursements History (if any)
    if opts["include_disbursements"]:
        disbs = list(entry.disbursements.select_related("vault").order_by("payment_date", "id"))
        if disbs:
            _build_section_title(story, styles, "سجل سندات صرف الراتب", content_width=content_width)
            disb_rows = [
                [
                    d.payment_date.strftime("%Y-%m-%d") if d.payment_date else "—",
                    d.vault.name if d.vault_id and d.vault else "—",
                    d.get_payment_method_display(),
                    d.reference_number or "—",
                    f"{fmt_money(d.amount)} ج.م",
                    "معكوس" if d.is_reversed else "مصروف",
                ]
                for d in disbs
            ]
            story.append(_build_styled_rtl_table(
                ["التاريخ", "الخزنة / البنك", "طريقة الصرف", "المرجع", "المبلغ", "الحالة"],
                disb_rows,
                [content_width * 0.15, content_width * 0.24, content_width * 0.15, content_width * 0.16, content_width * 0.18, content_width * 0.12],
                styles,
                aligns=["C", "R", "C", "C", "C", "C"],
            ))
            story.append(Spacer(1, 3.5 * mm))

    if (entry.notes or "").strip():
        notes_block = []
        _build_section_title(notes_block, styles, "ملاحظات", content_width=content_width)
        notes_block.append(Paragraph(ar_multiline(entry.notes.strip()), styles["body"]))
        notes_block.append(Spacer(1, 3.5 * mm))
        story.append(KeepTogether(notes_block))

    if opts["include_signatures"]:
        sig_col_w = content_width / 2.0
        sig_tbl = Table(
            [[
                Paragraph(f"{ar('اعتماد الموارد البشرية')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('توقيع الموظف بالاستلام')}<br/><br/>........................", styles["td_c"]),
            ]],
            colWidths=[sig_col_w, sig_col_w],
        )
        sig_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(KeepTogether([Spacer(1, 2 * mm), sig_tbl]))

    doc.build(story, canvasmaker=canvasmaker)
    pdf_bytes = buf.getvalue()
    buf.close()
    safe_code = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(run.run_code or run.pk))
    safe_emp = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(emp.employee_code or entry.pk))
    return pdf_bytes, f"WEA_Payslip_{safe_code}_{safe_emp}.pdf"


def generate_agreement_pdf(agreement, options=None, user=None):
    """
    Generate a branded Portrait A4 Arabic RTL PDF for an `activities.Agreement`.
    Reuses `master_data.pdf_core` primitives, respects configurable `AgreementFieldSetting`
    labels (showing any disabled field if it still holds historical data), enforces
    Decision Q6 co-client privacy via `AgreementService.build_privacy_safe_contacts()`,
    and renders long multiline Arabic `description` (`المدة والتفاصيل`) as split-safe
    `Paragraph` flowables so multi-page contracts break cleanly across pages.
    Returns `(pdf_bytes, filename)`.
    """
    from activities.services import AgreementService
    from master_data.services import SettingsService
    from master_data.pdf_core import resolve_footer_user

    opts = {
        "include_company_info": True,
        "include_signatures": True,
    }
    if options:
        opts.update(options)

    field_cfg = SettingsService.get_agreement_field_config_map()

    def _lbl(key, fallback):
        fs = field_cfg.get(key)
        return fs.label_ar if fs and fs.label_ar else fallback

    def _enabled(key, default=True):
        fs = field_cfg.get(key)
        return bool(fs.is_enabled) if fs is not None else default

    styles = _get_styles()
    buf = io.BytesIO()
    serial_str = f"#{agreement.serial_num}"
    date_str = agreement.date.strftime("%Y-%m-%d") if agreement.date else "—"

    doc, content_width, canvasmaker = create_erp_pdf_doc(
        buf,
        title=f"اتفاقية تجارية {serial_str}",
        orientation="portrait",
        user=user,
    )

    story = []
    extra_meta = [
        ("الحالة", agreement.status_display_ar),
        (_lbl("type", "نوع الاتفاقية"), agreement.type.name if agreement.type_id and agreement.type else "—"),
    ]
    pos_label = agreement.position_display_label
    if pos_label or _enabled("position", True):
        extra_meta.append((_lbl("position", "موقف الاتفاقية"), pos_label or "—"))

    if opts["include_company_info"]:
        build_erp_header(
            story,
            styles,
            doc_title="اتفاقية تجارية",
            doc_number=serial_str,
            doc_date_str=date_str,
            extra_meta=extra_meta,
            content_width=content_width,
        )
    else:
        _build_section_title(story, styles, f"اتفاقية تجارية {serial_str} — {date_str}", content_width=content_width)

    # Resolve clients & products early for concise single-line KPI metrics
    contact_rows = AgreementService.build_privacy_safe_contacts(agreement, user)
    product_items_list = list(agreement.product_items.select_related("product").order_by("order", "id"))

    # Key KPI Strip (concise single-line values so Arabic never wraps inside KPI tiles)
    kpi_items = [
        {"label": "رقم الاتفاقية", "value": serial_str, "format": "text", "tone": "slate"},
        {"label": "العملاء / الأصناف", "value": f"{len(contact_rows)} / {len(product_items_list)}", "format": "text", "tone": "indigo"},
    ]
    if pos_label or _enabled("position", True):
        kpi_items.append({"label": _lbl("position", "موقف الاتفاقية"), "value": pos_label or "—", "format": "text", "tone": "teal"})
    if _enabled("amount", True) or (agreement.amount and agreement.amount > 0):
        kpi_items.append({"label": _lbl("amount", "المبلغ"), "value": agreement.amount or Decimal("0.00"), "format": "money_rtl", "tone": "emerald"})

    kpi_strip = build_kpi_strip(kpi_items, content_width, styles, cols=len(kpi_items))
    if kpi_strip is not None:
        story.append(kpi_strip)
        story.append(Spacer(1, 3.5 * mm))

    # Agreement Identification & Tracking Summary Box
    half_w = content_width / 2.0
    creator_name = resolve_footer_user(agreement.created_by) if agreement.created_by_id else "النظام"
    approver_name = resolve_footer_user(agreement.approved_by) if agreement.approved_by_id else "—"
    approved_str = agreement.approved_at.strftime("%Y-%m-%d %H:%M") if agreement.approved_at else "—"
    meta_tbl = Table(
        [
            [
                rtl_kv_paragraph("المنشئ", creator_name, styles["body"]),
                rtl_kv_paragraph(_lbl("title", "العنوان"), agreement.title, styles["body_bold"]),
            ],
            [
                rtl_kv_paragraph("تاريخ الاعتماد", approved_str, styles["body"], value_is_ltr=True),
                rtl_kv_paragraph("المعتمد بواسطة", approver_name, styles["body"]),
            ],
        ],
        colWidths=[half_w, half_w],
    )
    meta_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
        ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, SLATE_200),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 7),
        ("RIGHTPADDING", (0, 0), (-1, -1), 7),
    ]))
    story.append(meta_tbl)
    story.append(Spacer(1, 4 * mm))

    # Section 1: Related Clients (with Decision Q6 privacy safeguard for out-of-scope co-clients)
    if contact_rows or _enabled("related_contacts", True):
        _build_section_title(
            story, styles,
            f"{_lbl('related_contacts', 'العملاء المرتبطون')} ({len(contact_rows)})",
            content_width=content_width,
        )
        if contact_rows:
            c_headers = ["#", "اسم العميل", "الكود", "التصنيف", "المنطقة / البريك", "الهاتف"]
            c_widths = [
                content_width * 0.06,
                content_width * 0.28,
                content_width * 0.13,
                content_width * 0.16,
                content_width * 0.21,
                content_width * 0.16,
            ]
            c_data = [
                [
                    str(idx),
                    row["name"],
                    row["code"],
                    row["account_type"] or "—",
                    row["area_brick"] or "—",
                    row["mobile"] or "—",
                ]
                for idx, row in enumerate(contact_rows, start=1)
            ]
            story.append(_build_styled_rtl_table(
                c_headers, c_data, c_widths, styles,
                aligns=["C", "R", "C", "C", "R", "C"],
            ))
        else:
            story.append(Paragraph(ar("لا يوجد عملاء مرتبطون بهذه الاتفاقية."), styles["small_muted"]))
        story.append(Spacer(1, 4 * mm))

    # Section 2: Products & Individual Quantities (using historical snapshots)
    product_items = product_items_list
    if product_items or _enabled("products", True):
        _build_section_title(
            story, styles,
            f"{_lbl('products', 'المنتجات والكميات')} ({len(product_items)})",
            content_width=content_width,
        )
        if product_items:
            p_headers = ["#", "كود المنتج (SKU)", "اسم المنتج", "الوحدة", "الكمية"]
            p_widths = [
                content_width * 0.07,
                content_width * 0.20,
                content_width * 0.43,
                content_width * 0.15,
                content_width * 0.15,
            ]
            total_qty = Decimal("0.00")
            p_data = []
            for idx, it in enumerate(product_items, start=1):
                q = it.quantity or Decimal("0.00")
                total_qty += q
                p_data.append([
                    str(idx),
                    it.display_product_sku or "—",
                    it.display_product_name,
                    it.display_product_unit or "—",
                    fmt_qty(q),
                ])
            p_data.append([
                "",
                "",
                f"الإجمالي ({len(product_items)} صنف)",
                "—",
                fmt_qty(total_qty),
            ])
            story.append(_build_styled_rtl_table(
                p_headers, p_data, p_widths, styles,
                aligns=["C", "C", "R", "C", "C"],
                has_summary_row=True,
            ))
        else:
            story.append(Paragraph(ar("لا توجد منتجات مسجلة ضمن هذه الاتفاقية."), styles["small_muted"]))
        story.append(Spacer(1, 4 * mm))

    # Section 3: Duration & Details (Agreement.description) — split-safe multi-paragraph flowables
    desc_text = (agreement.description or "").strip()
    if desc_text or _enabled("description", True):
        _build_section_title(
            story, styles,
            _lbl("description", "المدة والتفاصيل"),
            content_width=content_width,
        )
        if desc_text:
            for block in desc_text.splitlines():
                line_clean = block.strip()
                if not line_clean:
                    story.append(Spacer(1, 2 * mm))
                else:
                    story.append(Paragraph(ar_multiline(line_clean), styles["body"]))
                    story.append(Spacer(1, 1.2 * mm))
        else:
            story.append(Paragraph(ar("لا توجد تفاصيل إضافية مسجلة."), styles["small_muted"]))
        story.append(Spacer(1, 4 * mm))

    if (agreement.approval_notes or "").strip():
        _build_section_title(story, styles, "ملاحظات الاعتماد / الإدارة", content_width=content_width)
        story.append(Paragraph(ar_multiline(agreement.approval_notes.strip()), styles["body"]))
        story.append(Spacer(1, 3.5 * mm))

    # Optional Signatures Block (never orphaned across page breaks)
    if opts["include_signatures"]:
        sig_col_w = content_width / 3.0
        sig_tbl = Table(
            [[
                Paragraph(f"{ar('الطرف الثاني (العميل)')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('المسؤول الميداني')}<br/><br/>........................", styles["td_c"]),
                Paragraph(f"{ar('الطرف الأول (الشركة)')}<br/><br/>........................", styles["td_c"]),
            ]],
            colWidths=[sig_col_w, sig_col_w, sig_col_w],
        )
        sig_tbl.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        story.append(KeepTogether([Spacer(1, 3 * mm), sig_tbl]))

    doc.build(story, canvasmaker=canvasmaker)
    pdf_bytes = buf.getvalue()
    buf.close()
    return pdf_bytes, f"WEA_Agreement_{agreement.serial_num}.pdf"



