"""
Canonical Invoice Context Builder for all 4 Commercial ERP/CRM document types:
1. SalesOrder
2. SalesReturnOrder
3. PurchaseOrder
4. PurchaseReturnOrder

Used as the single authoritative financial & metadata source across:
- HTML detail views
- HTML print views
- ReportLab PDF invoices

Business rule: Never includes overall customer/vendor account balance (previous debt
or total account balance); reflects strictly the saved document's own commercial
and payment details.
"""

from decimal import Decimal
from typing import Any, Dict, List


_SALES_STATUS_AR = {
    'pending': 'قيد المراجعة',
    'manager_approval': 'معتمد من الإدارة',
    'rejected': 'مرفوض',
    'preparing': 'قيد التجهيز',
    'delivered': 'تم التسليم',
    'invoiced': 'تمت الفوترة',
    'cancelled': 'ملغى',
}

_RETURN_STATUS_AR = {
    'pending': 'قيد الانتظار',
    'approved': 'معتمد',
    'delivered': 'تم التسليم للمخزن',
    'settled': 'تمت التسوية',
    'rejected': 'مرفوض',
    'cancelled': 'ملغى',
}

_PURCHASE_STATUS_AR = {
    'pending': 'قيد الانتظار',
    'approved': 'معتمد',
    'picked': 'تم الاستلام بالمخزن',
    'settled': 'تم الترحيل للحسابات',
    'rejected': 'مرفوض',
    'split': 'مقسّم',
    'cancelled': 'ملغى',
}

_SALES_PAYMENT_STATUS_AR = {
    'credit': 'آجل',
    'partial': 'مسدد جزئياً',
    'paid': 'مدفوع بالكامل',
    'returned': 'مرتجع',
}

_PURCHASE_PAYMENT_STATUS_AR = {
    'credit': 'آجل',
    'cash': 'نقدي',
    'partial': 'مسدد جزئياً',
    'paid': 'مدفوع بالكامل',
    'overdue': 'متأخر السداد',
}

_CONDITION_AR = {
    'resalable': 'سليم (صالح للبيع)',
    'damaged': 'تالف',
}


def get_order_status_ar(order) -> str:
    """Return clean Arabic-only status label (never mixed 'Pending / قيد المراجعة')."""
    for attr in ('status_display_ar', 'status_label_ar'):
        val = getattr(order, attr, None)
        if val:
            return str(val).strip()
    model_name = order._meta.model_name
    st = getattr(order, 'status', '') or ''
    if model_name == 'salesorder':
        return _SALES_STATUS_AR.get(st, st)
    if model_name == 'purchaseorder':
        return _PURCHASE_STATUS_AR.get(st, st)
    return _RETURN_STATUS_AR.get(st, st)


def _format_contact_address(addr) -> str:
    if not addr:
        return ''
    if isinstance(addr, str):
        return addr.strip()
    parts = []
    for attr in ('title', 'street_address', 'sub_area'):
        val = (getattr(addr, attr, '') or '').strip()
        if val and val not in parts:
            parts.append(val)
    if getattr(addr, 'brick', None) and getattr(addr.brick, 'name', None):
        parts.append(addr.brick.name)
    if getattr(addr, 'area', None) and getattr(addr.area, 'name', None):
        parts.append(addr.area.name)
    return ' - '.join(parts) if parts else str(addr)


def _d(val) -> Decimal:
    try:
        return Decimal(str(val or '0.00'))
    except Exception:
        return Decimal('0.00')


def build_order_invoice_context(order, user=None) -> Dict[str, Any]:
    """
    Build one canonical, backend-authoritative invoice dictionary for any of the 4
    order/return document types. Shared by HTML detail, HTML print, and ReportLab PDF.
    """
    from master_data.models import CompanyProfile

    model_name = order._meta.model_name
    company = CompanyProfile.get_settings()

    if model_name == 'salesorder':
        from sales.models import SalesOrder
        SalesOrder.hydrate_payment_totals([order])
        doc_title = "فاتورة مبيعات / أمر بيع"
        party = order.customer
        party_label = "بيانات العميل"
        warehouse = order.source_warehouse
        items_qs = order.items.select_related('product').all()
        payments_qs = order.collections.filter(is_reversed=False).select_related('vault').order_by('collection_date', 'id')
        returns_qs = order.return_orders.exclude(status__in=['cancelled', 'rejected']).order_by('order_date', 'id')
        total_paid = _d(getattr(order, 'total_paid', 0))
        total_returned = _d(getattr(order, 'total_returned', 0))
        remaining_due = _d(getattr(order, 'outstanding_balance', 0))
        has_payment_tracking = True
        items_discount_total = _d(getattr(order, 'items_discount_total', 0))
        custom_discount_pct = _d(getattr(order, 'custom_discount_percentage', 0))
        custom_discount_amount = _d(getattr(order, 'custom_discount_amount', 0))
        shipping_fees = _d(getattr(order, 'shipping_fees', 0))
        payment_status_ar = _SALES_PAYMENT_STATUS_AR.get(getattr(order, 'payment_status', ''), '')
        due_date = getattr(order, 'due_date', None)
        delivery_address = _format_contact_address(getattr(order, 'delivery_address', None))
        parent_order_number = ''
        is_return = False
        show_batch_expiry = False
        show_condition = False
        show_item_discount = True
    elif model_name == 'purchaseorder':
        from purchases.models import PurchaseOrder
        PurchaseOrder.hydrate_payment_totals([order])
        doc_title = "فاتورة مشتريات / أمر شراء"
        party = order.supplier
        party_label = "بيانات المورد"
        warehouse = order.target_warehouse
        items_qs = order.items.select_related('product').all()
        payments_qs = order.vendor_payments.filter(status='cleared', is_reversed=False).select_related('vault').order_by('payment_date', 'id')
        returns_qs = order.return_orders.exclude(status__in=['cancelled', 'rejected']).order_by('order_date', 'id')
        total_paid = _d(getattr(order, 'total_paid', 0))
        total_returned = _d(getattr(order, 'total_returned', 0))
        remaining_due = _d(getattr(order, 'outstanding_balance', 0))
        has_payment_tracking = True
        items_discount_total = _d(getattr(order, 'items_discount_total', 0))
        custom_discount_pct = _d(getattr(order, 'custom_discount_percentage', 0))
        custom_discount_amount = _d(getattr(order, 'custom_discount_amount', 0))
        shipping_fees = _d(getattr(order, 'shipping_fees', 0))
        payment_status_ar = _PURCHASE_PAYMENT_STATUS_AR.get(getattr(order, 'payment_status', ''), '')
        due_date = getattr(order, 'due_date', None)
        delivery_address = ''
        parent_order_number = ''
        is_return = False
        show_batch_expiry = True
        show_condition = False
        show_item_discount = True
    elif model_name == 'salesreturnorder':
        doc_title = "إشعار دائن / مرتجع مبيعات"
        party = order.customer
        party_label = "بيانات العميل"
        warehouse = order.target_warehouse
        items_qs = order.items.select_related('product').all()
        payments_qs = []
        returns_qs = []
        total_paid = None
        total_returned = None
        remaining_due = None
        has_payment_tracking = False
        items_discount_total = _d(getattr(order, 'discount_total', 0))
        custom_discount_pct = Decimal('0.00')
        custom_discount_amount = Decimal('0.00')
        shipping_fees = Decimal('0.00')
        payment_status_ar = ''
        due_date = None
        delivery_address = ''
        parent_order_number = order.sales_order.order_number if getattr(order, 'sales_order', None) else ''
        is_return = True
        show_batch_expiry = True
        show_condition = True
        show_item_discount = True
    elif model_name == 'purchasereturnorder':
        doc_title = "إشعار مدين / مرتجع مشتريات"
        party = order.supplier
        party_label = "بيانات المورد"
        warehouse = order.warehouse
        items_qs = order.items.select_related('product').all()
        payments_qs = []
        returns_qs = []
        total_paid = None
        total_returned = None
        remaining_due = None
        has_payment_tracking = False
        items_discount_total = Decimal('0.00')
        custom_discount_pct = Decimal('0.00')
        custom_discount_amount = Decimal('0.00')
        shipping_fees = Decimal('0.00')
        payment_status_ar = ''
        due_date = None
        delivery_address = ''
        parent_order_number = order.purchase_order.order_number if getattr(order, 'purchase_order', None) else ''
        is_return = True
        show_batch_expiry = True
        show_condition = False
        show_item_discount = False
    else:
        raise ValueError(f"Unsupported invoice document type: {model_name}")

    # Prefer saved order delivery_address over party general/main address
    party_general_addr = (getattr(party, 'address', '') or '').strip() if party else ''
    if not party_general_addr and party and hasattr(party, 'addresses'):
        main_addr = party.addresses.filter(is_main=True).select_related('area', 'brick').first() or party.addresses.select_related('area', 'brick').first()
        party_general_addr = _format_contact_address(main_addr)
    effective_address = delivery_address or party_general_addr or "—"
    party_phone = (getattr(party, 'mobile', '') or getattr(party, 'phone', '') or "—") if party else "—"
    party_area = party.area.name if (party and getattr(party, 'area', None)) else "—"
    party_tax_id = (getattr(party, 'tax_id', '') or '').strip() if party else ''
    party_tax_card = (getattr(party, 'tax_card', '') or '').strip() if party else ''
    party_commercial_registry = (getattr(party, 'commercial_registry', '') or '').strip() if party else ''

    fiscal_number = ''
    fiscal_label = ''
    fiscal_date_str = ''
    if model_name == 'salesorder':
        fiscal_number = (getattr(order, 'invoice_number', '') or '').strip()
        fiscal_label = 'رقم الفاتورة'
        inv_dt = getattr(order, 'invoice_date', None)
        fiscal_date_str = inv_dt.strftime('%d/%m/%Y') if inv_dt else ''
    elif model_name == 'salesreturnorder':
        fiscal_number = (getattr(order, 'credit_note_number', '') or '').strip()
        fiscal_label = 'رقم الإشعار الدائن'
        cn_dt = getattr(order, 'credit_note_date', None)
        fiscal_date_str = cn_dt.strftime('%d/%m/%Y') if cn_dt else ''

    memo = getattr(order, 'memo', None)
    memo_number = getattr(memo, 'memo_number', '') if memo else ''

    lines: List[Dict[str, Any]] = []
    for idx, item in enumerate(items_qs, 1):
        qty = _d(getattr(item, 'quantity', 0))
        unit_price = _d(getattr(item, 'unit_price', 0))
        line_subtotal = _d(getattr(item, 'subtotal', qty * unit_price))
        disc_pct = _d(getattr(item, 'discount_percentage', 0))
        disc_amt = _d(getattr(item, 'discount_amount', 0))
        tax_pct = _d(getattr(item, 'tax_percentage', 0))
        tax_amt = _d(getattr(item, 'tax_amount', 0))
        net_total = getattr(item, 'total_price', None)
        if net_total is None:
            net_total = getattr(item, 'total', None)
        if net_total is None:
            net_total = getattr(item, 'net_total', None)
        if net_total is None:
            net_total = max(Decimal('0.00'), line_subtotal - disc_amt) + tax_amt
        net_total = _d(net_total)

        batch_num = (
            getattr(item, 'batch_number', None)
            or getattr(item, 'product_batch_number', None)
            or ''
        )
        expiry_dt = (
            getattr(item, 'expiry_date', None)
            or getattr(item, 'product_expiry_date', None)
        )
        cond = getattr(item, 'condition', '') or ''
        lines.append({
            'index': idx,
            'sku_code': getattr(item.product, 'sku_code', '') or '',
            'product_name': getattr(item.product, 'name', '') or '',
            'quantity': qty,
            'unit_price': unit_price,
            'subtotal': line_subtotal,
            'discount_percentage': disc_pct,
            'discount_amount': disc_amt,
            'tax_percentage': tax_pct,
            'tax_amount': tax_amt,
            'net_total': net_total,
            'batch_number': str(batch_num).strip(),
            'expiry_date': expiry_dt.strftime('%Y-%m-%d') if expiry_dt else '',
            'condition': cond,
            'condition_ar': _CONDITION_AR.get(cond, cond) if cond else '',
        })

    payments_list = []
    for p in payments_qs:
        p_date = getattr(p, 'collection_date', None) or getattr(p, 'payment_date', None) or p.created_at
        payments_list.append({
            'serial_num': getattr(p, 'serial_num', p.pk),
            'date_str': p_date.strftime('%Y-%m-%d') if p_date else '—',
            'vault_name': p.vault.name if getattr(p, 'vault', None) else '—',
            'method_ar': p.get_payment_method_display() if hasattr(p, 'get_payment_method_display') else '—',
            'amount': _d(p.amount),
        })

    returns_list = []
    for r in returns_qs:
        returns_list.append({
            'order_number': r.order_number,
            'date_str': r.order_date.strftime('%Y-%m-%d') if r.order_date else '—',
            'status_ar': get_order_status_ar(r),
            'grand_total': _d(r.grand_total),
        })

    return {
        'doc_type': model_name,
        'doc_title': doc_title,
        'order': order,
        'order_number': order.order_number,
        'fiscal_number': fiscal_number,
        'fiscal_label': fiscal_label,
        'fiscal_date_str': fiscal_date_str,
        'display_number': fiscal_number or order.order_number,
        'order_date_str': order.order_date.strftime('%Y-%m-%d') if order.order_date else '—',
        'due_date_str': due_date.strftime('%Y-%m-%d') if due_date else '',
        'status_ar': get_order_status_ar(order),
        'payment_status_ar': payment_status_ar,
        'warehouse_name': warehouse.name if warehouse else '—',
        'memo_number': memo_number,
        'parent_order_number': parent_order_number,
        'is_return': is_return,
        'company': company,
        'party': party,
        'party_label': party_label,
        'party_name': party.name if party else '—',
        'party_phone': party_phone,
        'party_area': party_area,
        'party_address': effective_address,
        'party_tax_id': party_tax_id,
        'party_tax_card': party_tax_card,
        'party_commercial_registry': party_commercial_registry,
        'notes': (getattr(order, 'notes', '') or '').strip(),
        'lines': lines,
        'show_batch_expiry': show_batch_expiry,
        'show_condition': show_condition,
        'show_item_discount': show_item_discount,
        'subtotal': _d(getattr(order, 'subtotal', 0)),
        'items_discount_total': items_discount_total,
        'custom_discount_percentage': custom_discount_pct,
        'custom_discount_amount': custom_discount_amount,
        'tax_amount': _d(getattr(order, 'tax_amount', 0)),
        'shipping_fees': shipping_fees,
        'grand_total': _d(getattr(order, 'grand_total', 0)),
        'has_payment_tracking': has_payment_tracking,
        'total_paid': total_paid,
        'total_returned': total_returned,
        'remaining_due': remaining_due,
        'payments': payments_list,
        'returns': returns_list,
    }
