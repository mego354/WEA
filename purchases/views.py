import csv
from master_data.formatting import get_currency_symbol as _curr
from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.contrib import messages
from django.db.models import Q, Sum, Count
from django.core.paginator import Paginator
from django.core.exceptions import ValidationError
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from master_data.excel_utils import export_to_excel_response
from master_data.pagination_utils import paginate_queryset
from master_data.validation_utils import parse_decimal_input, parse_positive_integer_quantity

from .models import (
    PurchaseOrder, PurchaseOrderItem, PurchaseOrderAttachment, PurchaseOrderComment,
    PurchaseReturnOrder, PurchaseReturnOrderItem
)
from .services import PurchaseOrderService, PurchaseReturnOrderService

from contacts.models import Contact, ContactAddress
from catalog.models import Product
from inventory.models import Warehouse
from treasury.models import VendorTransaction
from accounts.permissions import require_permission, has_perm_or_admin, render_forbidden_response, can_user_access_object, get_scoped_queryset
from accounts.scope_service import ScopeResolutionService
from master_data.search_utils import (
    filter_by_arabic_search,
    parse_search_limit,
    get_bounded_select_options,
    serialize_contact_option,
    serialize_warehouse_option,
    serialize_vault_option,
)


@require_permission('purchases:orders/list')
def purchase_orders_list(request):
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from master_data.date_filter_utils import resolve_date_range

    status_choices_dict = dict(PurchaseOrder.STATUS_CHOICES)
    payment_choices_dict = dict(PurchaseOrder.PAYMENT_STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_choices_dict]
    selected_payment_statuses = [p for p in parse_multi_str(request.GET, 'payment_status') if p in payment_choices_dict]
    payment_status_filter = selected_payment_statuses[0] if len(selected_payment_statuses) == 1 else 'all'

    selected_supplier_ids = parse_multi_int(request.GET, 'supplier')
    supplier_filter = str(selected_supplier_ids[0]) if len(selected_supplier_ids) == 1 else ''
    search = request.GET.get('search', '').strip()
    parsed_from, parsed_to, active_preset, date_from, date_to = resolve_date_range(request, default_preset='all_time')
    total_min = request.GET.get('total_min', '').strip()
    total_max = request.GET.get('total_max', '').strip()
    remaining_min = request.GET.get('remaining_min', '').strip()
    remaining_max = request.GET.get('remaining_max', '').strip()
    selected_financial_statuses = [f for f in parse_multi_str(request.GET, 'financial_status') if f in ('unpaid', 'partial', 'settled')]
    financial_status = selected_financial_statuses[0] if len(selected_financial_statuses) == 1 else ''
    has_returns = request.GET.get('has_returns', '').strip()

    qs = PurchaseOrder.objects.select_related(
        'supplier', 'supplier__area', 'target_warehouse', 'created_by'
    ).all().order_by('-order_date', '-id')
    qs = get_scoped_queryset(qs, request.user, 'purchaseorder')

    active_filters = []

    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
        for s in selected_statuses:
            active_filters.append({'label': 'حالة الطلب', 'value': status_choices_dict.get(s, s), 'param': 'status', 'remove_value': s})

    if selected_payment_statuses:
        qs = qs.filter(payment_status__in=selected_payment_statuses)
        for ps in selected_payment_statuses:
            active_filters.append({'label': 'حالة السداد', 'value': payment_choices_dict.get(ps, ps), 'param': 'payment_status', 'remove_value': ps})

    selected_supplier_items = []
    if selected_supplier_ids:
        qs = qs.filter(supplier_id__in=selected_supplier_ids)
        sup_map = {
            s.id: s
            for s in ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases').filter(id__in=selected_supplier_ids)
        }
        for sid in selected_supplier_ids:
            s_obj = sup_map.get(sid)
            lbl = s_obj.name if s_obj else str(sid)
            selected_supplier_items.append({'value': str(sid), 'label': lbl})
            active_filters.append({'label': 'المورد', 'value': lbl, 'param': 'supplier', 'remove_value': str(sid)})

    if parsed_from:
        qs = qs.filter(order_date__gte=parsed_from)
        active_filters.append({'label': 'من تاريخ', 'value': date_from, 'param': 'date_from'})

    if parsed_to:
        qs = qs.filter(order_date__lte=parsed_to)
        active_filters.append({'label': 'إلى تاريخ', 'value': date_to, 'param': 'date_to'})

    # Financial Total Amount Range Filters (Requirement B1)
    if total_min:
        try:
            val_min = Decimal(total_min)
            qs = qs.filter(grand_total__gte=val_min)
            active_filters.append({'label': f'الحد الأدنى للقيمة: {val_min:,.2f} {_curr()}', 'param': 'total_min'})
        except Exception:
            total_min = ''

    if total_max:
        try:
            val_max = Decimal(total_max)
            qs = qs.filter(grand_total__lte=val_max)
            active_filters.append({'label': f'الحد الأقصى للقيمة: {val_max:,.2f} {_curr()}', 'param': 'total_max'})
        except Exception:
            total_max = ''

    # Remaining Outstanding Balance & Derived Financial Status Filters
    needs_payment_annotations = bool(
        remaining_min
        or remaining_max
        or selected_financial_statuses
        or has_returns in ('yes', 'no')
    )
    if needs_payment_annotations:
        qs = PurchaseOrder.with_payment_totals(qs)

    if remaining_min:
        try:
            rem_min = Decimal(remaining_min)
            qs = qs.filter(_annotated_remaining__gte=rem_min)
            active_filters.append({'label': f'الحد الأدنى للمتبقي: {rem_min:,.2f} {_curr()}', 'param': 'remaining_min'})
        except Exception:
            remaining_min = ''

    if remaining_max:
        try:
            rem_max = Decimal(remaining_max)
            qs = qs.filter(_annotated_remaining__lte=rem_max)
            active_filters.append({'label': f'الحد الأقصى للمتبقي: {rem_max:,.2f} {_curr()}', 'param': 'remaining_max'})
        except Exception:
            remaining_max = ''

    fin_status_labels = {
        'unpaid': 'غير مسدد',
        'partial': 'مسدد جزئياً',
        'settled': 'مسدد بالكامل (محسوب)',
    }
    if selected_financial_statuses:
        fin_q = Q()
        if 'unpaid' in selected_financial_statuses:
            fin_q |= Q(_annotated_total_paid__lte=Decimal('0.00'), _annotated_remaining__gt=Decimal('0.00'))
        if 'partial' in selected_financial_statuses:
            fin_q |= Q(_annotated_total_paid__gt=Decimal('0.00'), _annotated_remaining__gt=Decimal('0.00'))
        if 'settled' in selected_financial_statuses:
            fin_q |= Q(_annotated_remaining__lte=Decimal('0.00'))
        qs = qs.exclude(status__in=['cancelled', 'rejected']).filter(fin_q)
        for fs_v in selected_financial_statuses:
            active_filters.append({'label': 'حالة السداد المحسوبة', 'value': fin_status_labels[fs_v], 'param': 'financial_status', 'remove_value': fs_v})

    if has_returns == 'yes':
        qs = qs.filter(_annotated_total_returned__gt=Decimal('0.00'))
        active_filters.append({'label': 'المرتجعات', 'value': 'أوامر بها مرتجعات', 'param': 'has_returns'})
    elif has_returns == 'no':
        qs = qs.filter(_annotated_total_returned__lte=Decimal('0.00'))
        active_filters.append({'label': 'المرتجعات', 'value': 'بدون مرتجعات', 'param': 'has_returns'})
    else:
        has_returns = ''

    if search:
        qs = filter_by_arabic_search(qs, search, ['order_number', 'serial_num', 'supplier__name', 'supplier__area__name'])
        active_filters.append({'label': f'بحث: {search}', 'param': 'search'})

    if needs_payment_annotations:
        po_agg = qs.aggregate(
            total_orders=Count('id'),
            total_value=Sum('grand_total'),
            total_paid=Sum('_annotated_total_paid'),
            total_returned=Sum('_annotated_total_returned'),
            total_remaining=Sum('_annotated_remaining'),
        )
        tot_val = po_agg['total_value'] or Decimal('0.00')
        tot_paid = po_agg['total_paid'] or Decimal('0.00')
        tot_ret = po_agg['total_returned'] or Decimal('0.00')
        tot_rem = po_agg['total_remaining'] or Decimal('0.00')
        stats = {
            'total_orders': po_agg['total_orders'] or 0,
            'total_value': tot_val,
            'total_paid': tot_paid,
            'total_returned': tot_ret,
            'total_remaining': tot_rem,
        }
    else:
        stats = PurchaseOrder.compute_list_stats(qs)

    suppliers = get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases'),
        selected_id=supplier_filter,
        limit=100,
    )

    # Bounded server-side pagination (default 25)
    paginator, page_obj = paginate_queryset(
        request, qs, default_per_page=25, max_per_page=100, total_count=stats['total_orders']
    )
    page_orders = list(page_obj.object_list)
    if not needs_payment_annotations:
        PurchaseOrder.hydrate_payment_totals(page_orders)

    po_status_options = [{'value': k, 'label': v} for k, v in PurchaseOrder.STATUS_CHOICES]
    selected_po_status_items = [o for o in po_status_options if o['value'] in selected_statuses]
    po_payment_options = [{'value': k, 'label': v} for k, v in PurchaseOrder.PAYMENT_STATUS_CHOICES]
    selected_po_payment_items = [o for o in po_payment_options if o['value'] in selected_payment_statuses]
    fin_status_options = [{'value': k, 'label': v} for k, v in fin_status_labels.items()]
    selected_fin_status_items = [o for o in fin_status_options if o['value'] in selected_financial_statuses]

    context = {
        'orders': page_orders,
        'page_obj': page_obj,
        'paginator': paginator,
        'current_payment_status': payment_status_filter,
        'payment_statuses': PurchaseOrder.PAYMENT_STATUS_CHOICES,
        'po_status_options': po_status_options,
        'selected_po_status_items': selected_po_status_items,
        'selected_statuses': selected_statuses,
        'po_payment_options': po_payment_options,
        'selected_po_payment_items': selected_po_payment_items,
        'selected_payment_statuses': selected_payment_statuses,
        'selected_supplier_items': selected_supplier_items,
        'selected_supplier_ids': [str(x) for x in selected_supplier_ids],
        'fin_status_options': fin_status_options,
        'selected_fin_status_items': selected_fin_status_items,
        'selected_financial_statuses': selected_financial_statuses,
        'active_preset': active_preset,
        'selected_supplier': supplier_filter,
        'selected_supplier_ids': [str(x) for x in selected_supplier_ids],
        'selected_supplier_items': selected_supplier_items,
        'search_query': search,
        'selected_date_from': date_from,
        'selected_date_to': date_to,
        'selected_total_min': total_min,
        'selected_total_max': total_max,
        'selected_remaining_min': remaining_min,
        'selected_remaining_max': remaining_max,
        'selected_financial_status': financial_status,
        'selected_has_returns': has_returns,
        'date_from': date_from,
        'date_to': date_to,
        'suppliers': suppliers,
        'active_filters': active_filters,
        'active_filters_count': len(active_filters),
        'total_count': paginator.count,
        'stats': stats,
    }
    return render(request, 'purchases/purchase_orders_list.html', context)


@require_permission('purchases:orders/create')
def purchase_order_create(request):
    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        warehouse_id = request.POST.get('warehouse')
        order_date = request.POST.get('order_date') or timezone.now().date()
        expected_delivery_date = request.POST.get('expected_delivery_date') or None
        due_date = request.POST.get('due_date') or None
        custom_discount_percentage = request.POST.get('custom_discount_percentage') or '0.00'
        custom_discount_amount = request.POST.get('custom_discount_amount') or '0.00'
        custom_discount_mode = (request.POST.get('custom_discount_mode') or 'percentage').strip().lower()
        if custom_discount_mode not in ('percentage', 'amount'):
            custom_discount_mode = 'percentage'
        shipping_fees = request.POST.get('shipping_fees') or '0.00'
        delivery_agent = request.POST.get('delivery_agent', '').strip()
        delivery_time = request.POST.get('delivery_time', '').strip()
        notes = request.POST.get('notes', '').strip()

        # Parse dynamic item rows
        product_ids = request.POST.getlist('product_id[]')
        quantities = request.POST.getlist('quantity[]')
        unit_prices = request.POST.getlist('unit_price[]')
        batch_numbers = request.POST.getlist('batch_number[]')
        expiry_dates = request.POST.getlist('expiry_date[]')
        discounts = request.POST.getlist('discount_percentage[]')
        tax_percentages = request.POST.getlist('tax_percentage[]')

        def render_po_create_error(err_text):
            messages.error(request, err_text)
            sub_items = []
            for idx, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                sub_items.append({
                    'product_id': str(p_id),
                    'quantity': quantities[idx] if idx < len(quantities) else '1',
                    'unit_price': unit_prices[idx] if idx < len(unit_prices) else '',
                    'batch_number': batch_numbers[idx] if idx < len(batch_numbers) else '',
                    'expiry_date': expiry_dates[idx] if idx < len(expiry_dates) else '',
                    'discount_percentage': discounts[idx] if idx < len(discounts) else '0.00',
                    'tax_percentage': tax_percentages[idx] if idx < len(tax_percentages) else '0.00',
                })
            suppliers_ctx = get_bounded_select_options(
                ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases'),
                selected_id=supplier_id,
                limit=100,
            )
            warehouses_ctx = ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases')
            products_ctx = Product.objects.filter(is_active=True).order_by('name')
            return render(request, 'purchases/purchase_order_create.html', {
                'suppliers': suppliers_ctx,
                'warehouses': warehouses_ctx,
                'products': products_ctx,
                'selected_supplier_id': int(supplier_id) if supplier_id and str(supplier_id).isdigit() else None,
                'form_data': {
                    'supplier': supplier_id,
                    'warehouse': warehouse_id,
                    'order_date': order_date,
                    'expected_delivery_date': expected_delivery_date or '',
                    'due_date': due_date or '',
                    'custom_discount_percentage': custom_discount_percentage,
                    'custom_discount_amount': custom_discount_amount,
                    'custom_discount_mode': custom_discount_mode,
                    'shipping_fees': shipping_fees,
                    'delivery_agent': delivery_agent,
                    'delivery_time': delivery_time,
                    'notes': notes,
                },
                'submitted_items': sub_items,
            }, status=400)

        items_data = []
        try:
            parsed_custom_disc = parse_decimal_input(
                custom_discount_percentage,
                field_label="نسبة الخصم الإضافي",
                required=False,
                default=Decimal('0.00'),
                max_value=Decimal('100.00'),
                quantize_to=Decimal('0.01'),
            )
            parsed_custom_disc_amt = parse_decimal_input(
                custom_discount_amount,
                field_label="قيمة الخصم الإضافي",
                required=False,
                default=Decimal('0.00'),
                quantize_to=Decimal('0.01'),
            )
            parsed_shipping = parse_decimal_input(
                shipping_fees,
                field_label="مصاريف الشحن",
                required=False,
                default=Decimal('0.00'),
                quantize_to=Decimal('0.01'),
            )
            for i in range(len(product_ids)):
                p_id = product_ids[i]
                if not p_id:
                    continue
                prod = Product.objects.filter(id=p_id).first()
                if not prod:
                    continue
                qty = parse_positive_integer_quantity(
                    quantities[i] if i < len(quantities) else '',
                    item_label=prod.name,
                )
                price = parse_decimal_input(
                    unit_prices[i] if i < len(unit_prices) else '',
                    field_label=f"سعر الشراء للصنف '{prod.name}'",
                    required=True,
                    quantize_to=Decimal('0.01'),
                )
                batch = batch_numbers[i] if i < len(batch_numbers) else ''
                exp = expiry_dates[i] if (i < len(expiry_dates) and expiry_dates[i]) else None
                disc = parse_decimal_input(
                    discounts[i] if i < len(discounts) else '',
                    field_label=f"نسبة الخصم للصنف '{prod.name}'",
                    required=False,
                    default=Decimal('0.00'),
                    max_value=Decimal('100.00'),
                    quantize_to=Decimal('0.01'),
                )
                tax_pct = parse_decimal_input(
                    tax_percentages[i] if i < len(tax_percentages) else '',
                    field_label=f"نسبة الضريبة للصنف '{prod.name}'",
                    required=False,
                    default=Decimal('0.00'),
                    max_value=Decimal('100.00'),
                    quantize_to=Decimal('0.01'),
                )
                items_data.append({
                    'product': prod,
                    'quantity': qty,
                    'unit_price': price,
                    'batch_number': batch,
                    'expiry_date': exp,
                    'discount_percentage': disc,
                    'tax_percentage': tax_pct,
                })
        except ValidationError as e:
            return render_po_create_error(str(e.message if hasattr(e, 'message') else '; '.join(e.messages)))

        if not supplier_id or not warehouse_id:
            return render_po_create_error("يرجى تحديد المورد والمخزن المستلم.")

        supplier = get_object_or_404(Contact, id=supplier_id)
        if not ScopeResolutionService.can_user_access_supplier(request.user, supplier):
            return render_forbidden_response(request, "غير مصرح لك بإنشاء أمر شراء لمورد خارج نطاق منطقتك الجغرافية.")
        if not supplier.is_supplier or supplier.status == 'inactive':
            return render_po_create_error("جهة الاتصال المحددة غير مصنفة كمورد نشط.")
        warehouse = get_object_or_404(Warehouse, id=warehouse_id)
        if not can_user_access_object(request.user, warehouse, 'operate'):
            return render_forbidden_response(request, "غير مصرح لك باستخدام هذا المخزن المستلم.")

        try:
            order = PurchaseOrderService.create_order(
                supplier=supplier,
                target_warehouse=warehouse,
                order_date=order_date,
                expected_delivery_date=expected_delivery_date,
                due_date=due_date,
                items_data=items_data,
                user=request.user,
                custom_discount_percentage=parsed_custom_disc,
                custom_discount_amount=parsed_custom_disc_amt,
                custom_discount_mode=custom_discount_mode,
                shipping_fees=parsed_shipping,
                notes=notes
            )
            if delivery_agent or delivery_time:
                order.delivery_agent = delivery_agent
                order.delivery_time = delivery_time
                order.save(update_fields=['delivery_agent', 'delivery_time'])
            if request.FILES.getlist('attachments'):
                from master_data.media_service import store_attachments_from_request_safe
                store_attachments_from_request_safe(order, request)

            messages.success(request, f"تم إنشاء أمر الشراء بنجاح ({order.order_number}) بإجمالي {order.grand_total:,.2f} {_curr()}.")
            return redirect('purchase_order_detail', pk=order.pk)
        except ValidationError as e:
            return render_po_create_error(str(e.message if hasattr(e, 'message') else e))

    raw_selected_supplier = request.GET.get('supplier') or request.GET.get('supplier_id')
    suppliers = get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases'),
        selected_id=raw_selected_supplier,
        limit=100,
    )
    warehouses = ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases')
    products = Product.objects.filter(is_active=True).order_by('name')

    context = {
        'suppliers': suppliers,
        'warehouses': warehouses,
        'products': products,
        'selected_supplier_id': int(raw_selected_supplier) if raw_selected_supplier and str(raw_selected_supplier).isdigit() else None,
    }
    return render(request, 'purchases/purchase_order_create.html', context)


@require_permission('purchases:orders/edit')
def purchase_order_edit(request, pk):
    order = get_object_or_404(
        PurchaseOrder.objects.select_related('supplier', 'target_warehouse').prefetch_related('items__product'),
        pk=pk
    )
    if not can_user_access_object(request.user, order, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تعديل هذا الطلب خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    if order.status == 'cancelled':
        messages.error(request, "لا يمكن تعديل أمر شراء ملغى.")
        return redirect('purchase_order_detail', pk=order.pk)

    existing_prod_ids = list(order.items.values_list('product_id', flat=True))
    existing_tax_by_prod = {oi.product_id: oi.tax_percentage for oi in order.items.all()}

    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        warehouse_id = request.POST.get('warehouse')
        order_date = request.POST.get('order_date') or order.order_date
        expected_delivery_date = request.POST.get('expected_delivery_date') or None
        due_date = request.POST.get('due_date') or None
        delivery_address_id = request.POST.get('delivery_address')
        delivery_address_obj = None
        if delivery_address_id and str(delivery_address_id).isdigit():
            from contacts.models import ContactAddress
            delivery_address_obj = ContactAddress.objects.filter(pk=int(delivery_address_id)).first()
        custom_discount_percentage = request.POST.get('custom_discount_percentage') or '0.00'
        custom_discount_amount = request.POST.get('custom_discount_amount') or '0.00'
        custom_discount_mode = (request.POST.get('custom_discount_mode') or 'percentage').strip().lower()
        if custom_discount_mode not in ('percentage', 'amount'):
            custom_discount_mode = 'percentage'
        shipping_fees = request.POST.get('shipping_fees') or '0.00'
        delivery_agent = request.POST.get('delivery_agent')
        delivery_time = request.POST.get('delivery_time')
        notes = request.POST.get('notes', '').strip()

        product_ids = request.POST.getlist('product_id[]')
        quantities = request.POST.getlist('quantity[]')
        unit_prices = request.POST.getlist('unit_price[]')
        batch_numbers = request.POST.getlist('batch_number[]')
        expiry_dates = request.POST.getlist('expiry_date[]')
        discounts = request.POST.getlist('discount_percentage[]')
        taxes = request.POST.getlist('tax_percentage[]')

        def render_po_edit_error(err_text):
            messages.error(request, err_text)
            sub_items = []
            for idx, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                sub_items.append({
                    'product_id': str(p_id),
                    'quantity': quantities[idx] if idx < len(quantities) else '1',
                    'unit_price': unit_prices[idx] if idx < len(unit_prices) else '',
                    'batch_number': batch_numbers[idx] if idx < len(batch_numbers) else '',
                    'expiry_date': expiry_dates[idx] if idx < len(expiry_dates) else '',
                    'discount_percentage': discounts[idx] if idx < len(discounts) else '0.00',
                    'tax_percentage': taxes[idx] if idx < len(taxes) else '0.00',
                })
            suppliers_ctx = list(get_bounded_select_options(
                ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases'),
                selected_id=supplier_id or order.supplier_id,
                limit=100,
            ))
            if order.supplier and not any(s.id == order.supplier_id for s in suppliers_ctx):
                suppliers_ctx = [order.supplier] + suppliers_ctx
            warehouses_ctx = get_bounded_select_options(
                ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases'),
                selected_id=warehouse_id or order.target_warehouse_id,
                limit=100,
            )
            products_ctx = Product.objects.filter(Q(is_active=True) | Q(id__in=existing_prod_ids)).distinct().order_by('name')
            return render(request, 'purchases/purchase_order_edit.html', {
                'order': order,
                'suppliers': suppliers_ctx,
                'warehouses': warehouses_ctx,
                'products': products_ctx,
                'form_data': {
                    'supplier': supplier_id or str(order.supplier_id),
                    'warehouse': warehouse_id or str(order.target_warehouse_id),
                    'order_date': str(order_date or ''),
                    'expected_delivery_date': str(expected_delivery_date or ''),
                    'due_date': str(due_date or ''),
                    'custom_discount_percentage': custom_discount_percentage,
                    'custom_discount_amount': custom_discount_amount,
                    'custom_discount_mode': custom_discount_mode,
                    'shipping_fees': shipping_fees,
                    'delivery_agent': delivery_agent if delivery_agent is not None else (order.delivery_agent or ''),
                    'delivery_time': delivery_time if delivery_time is not None else (order.delivery_time or ''),
                    'notes': notes,
                },
                'submitted_items': sub_items,
            }, status=400)

        items_data = []
        try:
            parsed_custom_disc = parse_decimal_input(
                custom_discount_percentage,
                field_label="نسبة الخصم الإضافي",
                required=False,
                default=Decimal('0.00'),
                max_value=Decimal('100.00'),
                quantize_to=Decimal('0.01'),
            )
            parsed_custom_disc_amt = parse_decimal_input(
                custom_discount_amount,
                field_label="قيمة الخصم الإضافي",
                required=False,
                default=Decimal('0.00'),
                quantize_to=Decimal('0.01'),
            )
            parsed_shipping = parse_decimal_input(
                shipping_fees,
                field_label="مصاريف الشحن",
                required=False,
                default=Decimal('0.00'),
                quantize_to=Decimal('0.01'),
            )
            for i in range(len(product_ids)):
                p_id = product_ids[i]
                if not p_id:
                    continue
                prod = Product.objects.filter(id=p_id).first()
                if not prod:
                    continue
                qty = parse_positive_integer_quantity(
                    quantities[i] if i < len(quantities) else '',
                    item_label=prod.name,
                )
                price = parse_decimal_input(
                    unit_prices[i] if i < len(unit_prices) else '',
                    field_label=f"سعر الشراء للصنف '{prod.name}'",
                    required=True,
                    quantize_to=Decimal('0.01'),
                )
                batch = batch_numbers[i] if i < len(batch_numbers) else ''
                exp = expiry_dates[i] if (i < len(expiry_dates) and expiry_dates[i]) else None
                disc = parse_decimal_input(
                    discounts[i] if i < len(discounts) else '',
                    field_label=f"نسبة الخصم للصنف '{prod.name}'",
                    required=False,
                    default=Decimal('0.00'),
                    max_value=Decimal('100.00'),
                    quantize_to=Decimal('0.01'),
                )
                if i < len(taxes):
                    tax_pct = parse_decimal_input(
                        taxes[i],
                        field_label=f"نسبة الضريبة للصنف '{prod.name}'",
                        required=False,
                        default=Decimal('0.00'),
                        max_value=Decimal('100.00'),
                        quantize_to=Decimal('0.01'),
                    )
                else:
                    tax_pct = existing_tax_by_prod.get(prod.id, Decimal('0.00'))

                items_data.append({
                    'product': prod,
                    'quantity': qty,
                    'unit_price': price,
                    'batch_number': batch,
                    'expiry_date': exp,
                    'discount_percentage': disc,
                    'tax_percentage': tax_pct,
                })
        except ValidationError as e:
            return render_po_edit_error(str(e.message if hasattr(e, 'message') else '; '.join(e.messages)))

        if not supplier_id or not warehouse_id:
            return render_po_edit_error("يرجى تحديد المورد والمخزن المستلم.")

        supplier = get_object_or_404(Contact, id=supplier_id)
        if not ScopeResolutionService.can_user_access_supplier(request.user, supplier):
            return render_forbidden_response(request, "غير مصرح لك بإنشاء أمر شراء لمورد خارج نطاق منطقتك الجغرافية.")
        if not supplier.is_supplier or (supplier.pk != order.supplier_id and supplier.status == 'inactive'):
            return render_po_edit_error("جهة الاتصال المحددة غير مصنفة كمورد نشط.")
        warehouse = get_object_or_404(Warehouse, id=warehouse_id)
        if not can_user_access_object(request.user, warehouse, 'operate'):
            return render_forbidden_response(request, "غير مصرح لك باستخدام هذا المخزن المستلم.")

        try:
            order = PurchaseOrderService.update_order(
                order=order,
                supplier=supplier,
                target_warehouse=warehouse,
                order_date=order_date,
                delivery_address=delivery_address_obj,
                expected_delivery_date=expected_delivery_date,
                due_date=due_date,
                items_data=items_data,
                user=request.user,
                custom_discount_percentage=parsed_custom_disc,
                custom_discount_amount=parsed_custom_disc_amt,
                custom_discount_mode=custom_discount_mode,
                shipping_fees=parsed_shipping,
                delivery_agent=delivery_agent.strip() if delivery_agent is not None else None,
                delivery_time=delivery_time.strip() if delivery_time is not None else None,
                notes=notes
            )
            if request.FILES.getlist('attachments'):
                from master_data.media_service import store_attachments_from_request_safe
                store_attachments_from_request_safe(order, request)

            messages.success(request, f"تم تعديل أمر الشراء بنجاح ({order.order_number}) بإجمالي {order.grand_total:,.2f} {_curr()}.")
            return redirect('purchase_order_detail', pk=order.pk)
        except ValidationError as e:
            return render_po_edit_error(str(e.message if hasattr(e, 'message') else e))

    suppliers = list(get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases'),
        selected_id=order.supplier_id,
        limit=100,
    ))
    if order.supplier and not any(s.id == order.supplier_id for s in suppliers):
        suppliers = [order.supplier] + suppliers
    warehouses = get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases'),
        selected_id=order.target_warehouse_id,
        limit=100,
    )
    products = Product.objects.filter(Q(is_active=True) | Q(id__in=existing_prod_ids)).distinct().order_by('name')

    context = {
        'order': order,
        'suppliers': suppliers,
        'warehouses': warehouses,
        'products': products,
    }
    return render(request, 'purchases/purchase_order_edit.html', context)


@require_permission('purchases:orders/view')
def purchase_order_detail(request, pk):
    order = get_object_or_404(
        PurchaseOrder.objects.select_related(
            'supplier', 'supplier__area', 'target_warehouse', 'created_by', 'memo', 'memo__warehouse'
        ).prefetch_related('items__product', 'attachments', 'comments__author', 'vendor_payments__vault'),
        pk=pk
    )

    if not can_user_access_object(request.user, order, 'view'):
        return render_forbidden_response(request, "لا يمكنك عرض هذا الطلب خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    # Linked accounting transactions & settlements (authoritative active purchase invoice ledger row)
    linked_tx = VendorTransaction.objects.filter(
        purchase_order=order,
        reason='purchase',
        transaction_type='credit',
        is_reversed=False,
    ).prefetch_related('installments__settlements').order_by('id').first()
    if not linked_tx:
        linked_tx = VendorTransaction.objects.filter(purchase_order=order).prefetch_related('installments__settlements').first()

    # Vendor financial summary
    if order.supplier:
        vendor_txs = VendorTransaction.objects.filter(account__supplier=order.supplier)
        total_debit = sum((t.debit for t in vendor_txs), Decimal('0.00'))
        total_credit = sum((t.credit for t in vendor_txs), Decimal('0.00'))
        current_vendor_balance = total_credit - total_debit
    else:
        total_debit = Decimal('0.00')
        total_credit = Decimal('0.00')
        current_vendor_balance = Decimal('0.00')

    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    can_approve = has_perm_or_admin(request.user, 'purchases:orders/approve') and can_user_access_object(request.user, order, 'approve')
    can_edit = (
        has_perm_or_admin(request.user, 'purchases:orders/edit') and
        can_user_access_object(request.user, order, 'edit') and
        order.status != 'cancelled'
    )
    can_delete = has_perm_or_admin(request.user, 'purchases:orders/delete') and can_user_access_object(request.user, order, 'delete')
    can_manage_payment = has_perm_or_admin(request.user, 'purchases:orders/manage_payment_status')
    can_resubmit = (order.status == 'rejected') and (order.created_by_id == request.user.id or is_super)
    approval_history = order.approval_history.select_related('actor').order_by('-created_at')
    from .services import build_purchase_order_timeline
    timeline = build_purchase_order_timeline(order)

    context = {
        'order': order,
        'linked_tx': linked_tx,
        'total_debit': total_debit,
        'total_credit': total_credit,
        'current_vendor_balance': current_vendor_balance,
        'status_choices': PurchaseOrder.STATUS_CHOICES,
        'payment_status_choices': PurchaseOrder.PAYMENT_STATUS_CHOICES,
        'can_approve': can_approve,
        'can_edit': can_edit,
        'can_delete': can_delete,
        'can_manage_payment': can_manage_payment,
        'can_resubmit': can_resubmit,
        'approval_history': approval_history,
        'timeline': timeline,
    }
    return render(request, 'purchases/purchase_order_detail.html', context)


@require_permission('purchases:orders/delete')
def purchase_order_delete(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    if not can_user_access_object(request.user, order, 'delete'):
        return render_forbidden_response(request, "لا يمكنك حذف هذا الطلب خارج نطاق اختصاصك أو منطقتك الجغرافية.")

    if request.method != 'POST':
        messages.error(request, "طريقة طلب غير صالحة للحذف. يلزم استخدام POST.")
        return redirect('purchase_order_detail', pk=pk)

    try:
        PurchaseOrderService.delete_order(order, request.user)
        messages.success(request, f"تم حذف أمر المشتريات {order.order_number} بنجاح وعكس الحركات المخزنية والمالية.")
        return redirect('purchase_orders_list')
    except ValidationError as e:
        messages.error(request, str(e.message if hasattr(e, 'message') else e))
        return redirect('purchase_order_detail', pk=pk)


@require_permission('purchases:orders/manage_payment_status')
def purchase_order_update_payment_status(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    if not can_user_access_object(request.user, order, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تحديث حالة السداد لأمر شراء خارج نطاق اختصاصك.")

    if request.method != 'POST':
        messages.error(request, "طريقة طلب غير صالحة. يلزم استخدام POST.")
        return redirect('purchase_order_detail', pk=pk)

    new_status = (request.POST.get('payment_status') or '').strip()
    notes = (request.POST.get('notes') or '').strip()

    try:
        PurchaseOrderService.update_payment_status(order, new_status, request.user, notes=notes)
        messages.success(request, f"تم تحديث حالة السداد لأمر الشراء {order.order_number} بنجاح إلى '{order.payment_status_display_ar}'.")
    except ValidationError as e:
        messages.error(request, str(e.message if hasattr(e, 'message') else e))

    return redirect('purchase_order_detail', pk=pk)


@login_required
def purchase_order_update_status_ajax(request, pk):
    scoped_orders = get_scoped_queryset(PurchaseOrder.objects.all(), request.user, 'purchaseorder')
    order = scoped_orders.filter(pk=pk).first()
    if order is None:
        if request.user.is_superuser or getattr(request.user, 'is_super_admin', False):
            get_object_or_404(PurchaseOrder, pk=pk)
        return render_forbidden_response(
            request,
            message="لا يمكنك تغيير حالة هذا الطلب خارج نطاق منطقتك الجغرافية المصرح بها.",
            perm_codename='purchases:orders/approve',
        )

    if request.method == 'POST':
        new_status = request.POST.get('status', '').strip().lower()
        valid_statuses = dict(PurchaseOrder.STATUS_CHOICES).keys()
        if new_status in valid_statuses:
            status_perm_map = {
                'approved': ('purchases:orders/approve', 'approve'),
                'picked': ('purchases:orders/stock', 'operate'),
                'settled': ('purchases:orders/invoice', 'manage'),
                'cancelled': ('purchases:orders/cancel', 'manage'),
            }
            needed_perm, scope_action = status_perm_map.get(new_status, ('purchases:orders/edit', 'edit'))
            if not has_perm_or_admin(request.user, needed_perm):
                return render_forbidden_response(request, f"ليس لديك صلاحية لتنفيذ هذا الإجراء ({needed_perm})", perm_codename=needed_perm)
            if not can_user_access_object(request.user, order, scope_action):
                return render_forbidden_response(request, "لا يمكنك تغيير حالة هذا الطلب خارج نطاق منطقتك الجغرافية المصرح بها.", perm_codename=needed_perm)

            try:
                from django.db import transaction as _db_tx
                with _db_tx.atomic():
                    order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
                    # Idempotent no-op if already at target status (prevents duplicate AJAX retries from failing or double-posting)
                    if order.status == new_status:
                        pass
                    elif new_status == 'approved' and order.status == 'pending':
                        order = PurchaseOrderService.approve_order(order, request.user)
                    elif new_status == 'picked' and order.status in ['pending', 'approved']:
                        if order.status == 'pending':
                            if not has_perm_or_admin(request.user, 'purchases:orders/approve'):
                                return render_forbidden_response(
                                    request,
                                    "ليس لديك صلاحية اعتماد أمر الشراء.",
                                    perm_codename='purchases:orders/approve',
                                )
                            if not has_perm_or_admin(request.user, 'purchases:orders/invoice') or not can_user_access_object(request.user, order, 'manage'):
                                return render_forbidden_response(
                                    request,
                                    "ليس لديك صلاحية الترحيل المالي / الفوترة لأمر الشراء (المطلوبة عند الاعتماد المباشر).",
                                    perm_codename='purchases:orders/invoice',
                                )
                            # approve_order atomically posts stock & financials and transitions to 'settled'
                            order = PurchaseOrderService.approve_order(order, request.user)
                        else:
                            if not order.stock_posted:
                                order = PurchaseOrderService.stock_order(order, request.user)
                            else:
                                order.status = 'picked'
                                order.updated_by = request.user
                                order.save(update_fields=['status', 'updated_by', 'updated_at'])
                    elif new_status == 'settled' and order.status in ['pending', 'approved', 'picked']:
                        if order.status == 'pending':
                            if not has_perm_or_admin(request.user, 'purchases:orders/approve'):
                                return render_forbidden_response(
                                    request,
                                    "ليس لديك صلاحية اعتماد أمر الشراء.",
                                    perm_codename='purchases:orders/approve',
                                )
                            if not has_perm_or_admin(request.user, 'purchases:orders/invoice') or not can_user_access_object(request.user, order, 'manage'):
                                return render_forbidden_response(
                                    request,
                                    "ليس لديك صلاحية الترحيل المالي / الفوترة لأمر الشراء.",
                                    perm_codename='purchases:orders/invoice',
                                )
                            # approve_order posts any unposted stock + financials and moves directly to 'settled'
                            order = PurchaseOrderService.approve_order(order, request.user)
                        else:
                            if order.status == 'approved' and not order.stock_posted:
                                if not has_perm_or_admin(request.user, 'purchases:orders/stock'):
                                    return render_forbidden_response(
                                        request,
                                        "ليس لديك صلاحية استلام المخزون.",
                                        perm_codename='purchases:orders/stock',
                                    )
                                order = PurchaseOrderService.stock_order(order, request.user)
                            if order.status != 'settled':
                                order = PurchaseOrderService.invoice_order(order, request.user)
                    elif new_status == 'cancelled':
                        order = PurchaseOrderService.cancel_order(order, request.user)
                    else:
                        raise ValidationError(
                            f"لا يمكن الانتقال من الحالة الحالية ({order.status_label_ar}) إلى ({new_status}) بشكل مباشر."
                        )

                messages.success(request, f"تم تغيير حالة أمر الشراء إلى {order.status_label_ar}.")
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'ok', 'new_status': order.status, 'label': order.status_label_en})
            except ValidationError as e:
                if request.headers.get('x-requested-with') == 'XMLHttpRequest':
                    return JsonResponse({'status': 'error', 'message': str(e.message if hasattr(e, 'message') else e)}, status=400)
                messages.error(request, str(e.message if hasattr(e, 'message') else e))

    return redirect('purchase_order_detail', pk=pk)


@require_permission('purchases:orders/edit')
def purchase_order_add_comment(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    if not can_user_access_object(request.user, order, 'edit'):
        return render_forbidden_response(request, "لا يمكنك التعليق على هذا الطلب خارج نطاق منطقتك الجغرافية.")

    if request.method == 'POST':
        text = request.POST.get('comment', '').strip()
        if text:
            PurchaseOrderComment.objects.create(
                order=order,
                author=request.user,
                text=text
            )
            messages.success(request, "تمت إضافة التعليق بنجاح.")
        else:
            messages.warning(request, "لا يمكن إضافة تعليق فارغ.")
    return redirect('purchase_order_detail', pk=pk)


@require_permission('purchases:orders/edit')
def purchase_order_upload_attachment(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    if not can_user_access_object(request.user, order, 'edit'):
        return render_forbidden_response(request, "لا يمكنك رفع مرفقات لهذا الطلب خارج نطاق منطقتك الجغرافية.")

    if request.method == 'POST' and request.FILES.get('file'):
        from django.core.exceptions import ValidationError
        from accounts.services import AuditLogService
        from master_data.media_service import prepare_validated_content_file, record_r2_operation
        from master_data.storage import R2StorageError

        f = request.FILES['file']
        try:
            content_file, safe_name, mime_type, byte_size = prepare_validated_content_file(f)
            title = (request.POST.get('title') or safe_name)[:200]
            att = PurchaseOrderAttachment.objects.create(
                order=order,
                title=title,
                file=content_file,
                file_type=mime_type,
                created_by=request.user,
            )
            record_r2_operation(bytes_delta=byte_size, objects_delta=1, class_a_ops=1)
            AuditLogService.log(
                actor=request.user,
                action_type='ATTACHMENT_UPLOADED',
                module='purchases',
                record_id=str(att.id),
                record_name=safe_name,
                description=f"رفع مرفق '{safe_name}' على أمر الشراء #{order.id}",
                request=request,
            )
            messages.success(request, f"تم رفع الملف '{safe_name}' بنجاح.")
        except ValidationError as e:
            msg = e.messages[0] if getattr(e, 'messages', None) else str(e)
            messages.error(request, msg)
        except R2StorageError:
            messages.error(request, "خدمة التخزين السحابي (Cloudflare R2) غير متاحة مؤقتاً. لم يتم حفظ الملف؛ يرجى إعادة المحاولة.")
    return redirect('purchase_order_detail', pk=pk)


def _serve_purchase_order_attachment(request, attachment_id, *, as_download=False):
    from urllib.parse import quote
    from django.conf import settings as django_settings
    from django.core.files.storage import default_storage
    from django.http import FileResponse, Http404, HttpResponse, HttpResponseRedirect
    from master_data.media_service import record_r2_operation
    from master_data.storage import R2StorageError

    att = get_object_or_404(PurchaseOrderAttachment.objects.select_related('order'), pk=attachment_id)
    if not has_perm_or_admin(request.user, ['purchases:orders/view', 'purchases:orders/list']):
        return render_forbidden_response(request, "ليس لديك صلاحية عرض مرفقات أوامر الشراء.", perm_codename='purchases:orders/view')
    if not can_user_access_object(request.user, att.order, 'view'):
        return render_forbidden_response(request, "لا يمكنك الوصول إلى مرفقات هذا الطلب خارج نطاق منطقتك الجغرافية.")

    key = att.file.name if att.file else ''
    try:
        if not key or not default_storage.exists(key):
            raise Http404("الملف غير موجود في التخزين.")
    except R2StorageError:
        return HttpResponse("خدمة التخزين السحابي غير متاحة مؤقتاً، يرجى المحاولة لاحقاً.", status=503, content_type='text/plain; charset=utf-8')

    record_r2_operation(class_b_ops=1)
    if getattr(django_settings, 'R2_ENABLED', False):
        try:
            signed_url = default_storage.url(
                key,
                force_presigned=True,
                download_filename=att.title if as_download else None,
            )
            return HttpResponseRedirect(signed_url)
        except R2StorageError:
            return HttpResponse("تعذر توليد رابط التحميل المؤقت حالياً.", status=503, content_type='text/plain; charset=utf-8')

    f = default_storage.open(key, 'rb')
    resp = FileResponse(f, content_type=att.file_type or 'application/octet-stream')
    disp = 'attachment' if as_download else 'inline'
    safe_name = (att.title or 'attachment').replace('"', '').replace('\r', '').replace('\n', '')
    resp['Content-Disposition'] = f'{disp}; filename="{safe_name}"; filename*=UTF-8\'\'{quote(safe_name)}'
    resp['X-Content-Type-Options'] = 'nosniff'
    return resp


@login_required
def purchase_order_attachment_view(request, attachment_id):
    return _serve_purchase_order_attachment(request, attachment_id, as_download=False)


@login_required
def purchase_order_attachment_download(request, attachment_id):
    return _serve_purchase_order_attachment(request, attachment_id, as_download=True)


@login_required
@require_POST
def purchase_order_action(request, pk, action):
    action_perm_map = {
        'approve': 'purchases:orders/approve',
        'reject': 'purchases:orders/approve',
        'disapprove': 'purchases:orders/approve',
        'resubmit': 'purchases:orders/create',
        'stock': 'purchases:orders/stock',
        'invoice': 'purchases:orders/invoice',
        'undo_invoice': 'purchases:orders/undoInvoice',
        'cancel': 'purchases:orders/cancel',
    }
    needed_perm = action_perm_map.get(action, 'purchases:orders/edit')
    if not has_perm_or_admin(request.user, needed_perm):
        return render_forbidden_response(request, f"ليس لديك صلاحية لتنفيذ هذا الإجراء ({needed_perm})", perm_codename=needed_perm)

    order = get_object_or_404(PurchaseOrder, pk=pk)

    # Scoping checks
    if not can_user_access_object(request.user, order, action):
        return render_forbidden_response(request, "لا يمكنك تنفيذ هذا الإجراء خارج نطاق منطقتك الجغرافية المصرح بها.")

    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', '')

    try:
        if action == 'approve':
            notes = request.POST.get('approval_notes', '') or request.POST.get('notes', '')
            PurchaseOrderService.approve_order(order, request.user, notes=notes)
            msg = f"تم اعتماد أمر الشراء {order.order_number} بنجاح."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': order.status})
            messages.success(request, msg)

        elif action in ['reject', 'disapprove']:
            reason = request.POST.get('rejection_reason', '') or request.POST.get('reason', '') or request.POST.get('approval_notes', '')
            if not (reason or '').strip():
                msg = "يرجى توضيح سبب رفض أمر الشراء لتوجيه مسؤول المشتريات."
                if is_ajax:
                    return JsonResponse({'success': False, 'message': msg}, status=400)
                messages.error(request, msg)
                return redirect('purchase_order_detail', pk=order.pk)

            PurchaseOrderService.reject_order(order, request.user, reason=reason)
            msg = f"تم رفض أمر الشراء {order.order_number}."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': order.status})
            messages.error(request, msg)

        elif action == 'resubmit':
            PurchaseOrderService.resubmit_order(order, request.user)
            msg = f"تمت إعادة تقديم أمر الشراء {order.order_number} للاعتماد بنجاح."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': order.status})
            messages.success(request, msg)

        elif action == 'stock':
            PurchaseOrderService.stock_order(order, request.user)
            messages.success(request, f"تم استلام بضاعة أمر الشراء في المخزن بنجاح ({order.order_number}) وتم توليد إذن إضافة مخزن.")
        elif action == 'invoice':
            PurchaseOrderService.invoice_order(order, request.user)
            messages.success(request, f"تم ترحيل الفاتورة للحسابات بنجاح ({order.order_number}) وإثبات مديونية المورد.")
        elif action == 'undo_invoice':
            PurchaseOrderService.undo_invoice(order, request.user)
            messages.warning(request, f"تم إلغاء فاتورة الحسابات لأمر الشراء {order.order_number} وإعادة الحالة إلى (Picked).")
        elif action == 'cancel':
            PurchaseOrderService.cancel_order(order, request.user)
            messages.error(request, f"تم إلغاء أمر الشراء {order.order_number}.")
        else:
            messages.error(request, "إجراء غير معروف.")
    except ValidationError as e:
        err_msg = str(e.message if hasattr(e, 'message') else e)
        if is_ajax:
            return JsonResponse({'success': False, 'message': err_msg}, status=400)
        messages.error(request, err_msg)

    return redirect('purchase_order_detail', pk=order.pk)


@require_permission('purchases:orders/view')
def purchase_order_print(request, pk):
    from master_data.invoice_context import build_order_invoice_context
    order = get_object_or_404(
        PurchaseOrder.objects.select_related('supplier', 'supplier__area', 'target_warehouse', 'created_by', 'memo').prefetch_related('items__product'),
        pk=pk
    )
    if not can_user_access_object(request.user, order, 'view'):
        return render_forbidden_response(request, "غير مصرح لك باستعراض أو طباعة أمر الشراء هذا.")
    invoice = build_order_invoice_context(order, user=request.user)
    return render(request, 'sales/sales_order_print.html', {'order': order, 'invoice': invoice})


@require_permission('purchases:orders/export')
def purchase_orders_export(request):
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from master_data.date_filter_utils import resolve_date_range

    status_choices_dict = dict(PurchaseOrder.STATUS_CHOICES)
    payment_choices_dict = dict(PurchaseOrder.PAYMENT_STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_choices_dict]
    selected_payment_statuses = [p for p in parse_multi_str(request.GET, 'payment_status') if p in payment_choices_dict]
    selected_supplier_ids = parse_multi_int(request.GET, 'supplier')
    search = request.GET.get('search', '').strip()
    parsed_from, parsed_to, _, _, _ = resolve_date_range(request, default_preset='all_time')
    total_min = request.GET.get('total_min', '').strip()
    total_max = request.GET.get('total_max', '').strip()
    remaining_min = request.GET.get('remaining_min', '').strip()
    remaining_max = request.GET.get('remaining_max', '').strip()
    selected_financial_statuses = [f for f in parse_multi_str(request.GET, 'financial_status') if f in ('unpaid', 'partial', 'settled')]
    has_returns = request.GET.get('has_returns', '').strip()

    qs = PurchaseOrder.objects.select_related(
        'supplier', 'supplier__area', 'target_warehouse', 'created_by'
    ).all().order_by('-serial_num')
    qs = get_scoped_queryset(qs, request.user, 'purchaseorder')

    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
    if selected_payment_statuses:
        qs = qs.filter(payment_status__in=selected_payment_statuses)
    if selected_supplier_ids:
        qs = qs.filter(supplier_id__in=selected_supplier_ids)
    if parsed_from:
        qs = qs.filter(order_date__gte=parsed_from)
    if parsed_to:
        qs = qs.filter(order_date__lte=parsed_to)
    if total_min:
        try:
            qs = qs.filter(grand_total__gte=Decimal(total_min))
        except Exception:
            pass
    if total_max:
        try:
            qs = qs.filter(grand_total__lte=Decimal(total_max))
        except Exception:
            pass
    needs_payment_annotations = bool(
        remaining_min or remaining_max or selected_financial_statuses or has_returns in ('yes', 'no')
    )
    if needs_payment_annotations:
        qs = PurchaseOrder.with_payment_totals(qs)
    if remaining_min:
        try:
            qs = qs.filter(_annotated_remaining__gte=Decimal(remaining_min))
        except Exception:
            pass
    if remaining_max:
        try:
            qs = qs.filter(_annotated_remaining__lte=Decimal(remaining_max))
        except Exception:
            pass
    if selected_financial_statuses:
        fin_q = Q()
        if 'unpaid' in selected_financial_statuses:
            fin_q |= Q(_annotated_total_paid__lte=Decimal('0.00'), _annotated_remaining__gt=Decimal('0.00'))
        if 'partial' in selected_financial_statuses:
            fin_q |= Q(_annotated_total_paid__gt=Decimal('0.00'), _annotated_remaining__gt=Decimal('0.00'))
        if 'settled' in selected_financial_statuses:
            fin_q |= Q(_annotated_remaining__lte=Decimal('0.00'))
        qs = qs.exclude(status__in=['cancelled', 'rejected']).filter(fin_q)
    if has_returns == 'yes':
        qs = qs.filter(_annotated_total_returned__gt=Decimal('0.00'))
    elif has_returns == 'no':
        qs = qs.filter(_annotated_total_returned__lte=Decimal('0.00'))
    if search:
        qs = filter_by_arabic_search(qs, search, ['order_number', 'serial_num', 'supplier__name', 'supplier__area__name'])

    columns = [
        {'header': 'رقم الطلب', 'key': 'order_number', 'width': 16, 'align': 'center'},
        {'header': 'المورد', 'key': lambda o: o.supplier.name, 'width': 35, 'align': 'right'},
        {'header': 'المنطقة', 'key': lambda o: o.supplier.area.name if o.supplier.area else '', 'width': 22, 'align': 'right'},
        {'header': 'المخزن', 'key': lambda o: o.target_warehouse.name if o.target_warehouse else '', 'width': 22, 'align': 'right'},
        {'header': 'تاريخ الإنشاء', 'key': lambda o: o.created_at.strftime('%Y-%m-%d %H:%M') if o.created_at else '', 'width': 20, 'align': 'center'},
        {'header': 'المنشئ', 'key': lambda o: o.created_by.get_full_name() or o.created_by.username if o.created_by else '', 'width': 22, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda o: o.status_label_en, 'width': 18, 'align': 'center'},
        {'header': 'إجمالي القيمة', 'key': lambda o: float(o.grand_total) if o.grand_total is not None else 0.0, 'format': '#,##0.00', 'width': 18, 'align': 'right'},
        {'header': 'مسئول التوصيل', 'key': lambda o: o.delivery_agent or '', 'width': 20, 'align': 'center'},
        {'header': 'وقت التوصيل', 'key': lambda o: o.delivery_time or '', 'width': 20, 'align': 'center'},
    ]

    return export_to_excel_response(
        qs,
        columns,
        filename="purchase_orders_export",
        sheet_title="طلبات الشراء",
        report_title="سجل طلبات وأوامر الشراء",
        user=request.user,
    )


@require_permission('purchases:orders/edit')
def purchase_order_split(request, pk):
    order = get_object_or_404(PurchaseOrder, pk=pk)
    if not can_user_access_object(request.user, order, 'edit'):
        return render_forbidden_response(request, "غير مصرح لك بتعديل أو فصل أمر الشراء هذا.")
    if request.method == 'POST':
        item_ids = request.POST.getlist('split_item_id[]')
        quantities = request.POST.getlist('split_qty[]')

        split_dict = {}
        for i_id, q_str in zip(item_ids, quantities):
            if i_id and q_str:
                try:
                    qty = Decimal(q_str)
                    if qty > Decimal('0.00'):
                        split_dict[int(i_id)] = qty
                except Exception:
                    pass

        try:
            child = PurchaseOrderService.split_order(order, split_dict, request.user)
            messages.success(request, f"تم فصل الطلب بنجاح وإنشاء أمر المشتريات الجديد {child.order_number}.")
            return redirect('purchase_order_detail', pk=child.pk)
        except ValidationError as e:
            messages.error(request, str(e.message if hasattr(e, 'message') else e))

    return redirect('purchase_order_detail', pk=pk)


@require_permission('purchases:returns/list')
def purchase_return_orders_list(request):
    """View matching /purchase-return-orders in reference ERP."""
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from master_data.date_filter_utils import resolve_date_range

    raw_supplier_ids = parse_multi_int(request.GET, 'supplier')
    supplier_filter = str(raw_supplier_ids[0]) if len(raw_supplier_ids) == 1 else ''
    status_choices_dict = dict(PurchaseReturnOrder.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_choices_dict]
    search = request.GET.get('search', '').strip()
    parsed_from, parsed_to, active_preset, date_from, date_to = resolve_date_range(request, default_preset='all_time')
    total_min = request.GET.get('total_min', '').strip()
    total_max = request.GET.get('total_max', '').strip()

    qs = PurchaseReturnOrder.objects.select_related(
        'supplier', 'supplier__area', 'warehouse', 'created_by'
    ).all().order_by('-serial_num')
    qs = get_scoped_queryset(qs, request.user, 'purchasereturnorder')

    active_filters = []

    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
        for s in selected_statuses:
            active_filters.append({'label': 'الحالة', 'value': status_choices_dict.get(s, s), 'param': 'status', 'remove_value': s})

    selected_supplier_ids = []
    selected_supplier_items = []
    if raw_supplier_ids:
        auth_sups = list(ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases').filter(id__in=raw_supplier_ids))
        if auth_sups:
            selected_supplier_ids = [s.id for s in auth_sups]
            qs = qs.filter(supplier_id__in=selected_supplier_ids)
            for s_obj in auth_sups:
                selected_supplier_items.append({'value': str(s_obj.id), 'label': s_obj.name})
                active_filters.append({'label': 'المورد', 'value': s_obj.name, 'param': 'supplier', 'remove_value': str(s_obj.id)})
        else:
            qs = qs.none()

    if parsed_from:
        qs = qs.filter(order_date__gte=parsed_from)
        active_filters.append({'label': 'من تاريخ', 'value': date_from, 'param': 'date_from'})

    if parsed_to:
        qs = qs.filter(order_date__lte=parsed_to)
        active_filters.append({'label': 'إلى تاريخ', 'value': date_to, 'param': 'date_to'})

    if total_min:
        try:
            val_min = Decimal(total_min)
            qs = qs.filter(grand_total__gte=val_min)
            active_filters.append({'label': f'الحد الأدنى للقيمة: {val_min:,.2f} {_curr()}', 'param': 'total_min'})
        except Exception:
            total_min = ''

    if total_max:
        try:
            val_max = Decimal(total_max)
            qs = qs.filter(grand_total__lte=val_max)
            active_filters.append({'label': f'الحد الأقصى للقيمة: {val_max:,.2f} {_curr()}', 'param': 'total_max'})
        except Exception:
            total_max = ''

    if search:
        qs = filter_by_arabic_search(qs, search, ['order_number', 'serial_num', 'supplier__name'])
        active_filters.append({'label': f'بحث: {search}', 'param': 'search'})

    suppliers = get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases'),
        selected_id=supplier_filter,
        limit=100,
    )

    # Scoped real statistics matching active filters
    ret_agg = qs.aggregate(
        total_orders=Count('id'),
        total_value=Sum('grand_total'),
        draft_count=Count('id', filter=Q(status='pending')),
        settled_count=Count('id', filter=Q(status='settled')),
    )
    return_stats = {
        'total_orders': ret_agg['total_orders'] or 0,
        'total_value': ret_agg['total_value'] or Decimal('0.00'),
        'draft_count': ret_agg['draft_count'] or 0,
        'settled_count': ret_agg['settled_count'] or 0,
    }

    # Bounded server-side pagination (default 25)
    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25, max_per_page=100)

    ret_status_options = [{'value': k, 'label': v} for k, v in PurchaseReturnOrder.STATUS_CHOICES]
    selected_ret_status_items = [o for o in ret_status_options if o['value'] in selected_statuses]

    context = {
        'returns': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'ret_status_options': ret_status_options,
        'selected_ret_status_items': selected_ret_status_items,
        'selected_statuses': selected_statuses,
        'active_preset': active_preset,
        'selected_supplier': supplier_filter,
        'selected_supplier_ids': [str(x) for x in selected_supplier_ids],
        'selected_supplier_items': selected_supplier_items,
        'search_query': search,
        'selected_date_from': date_from,
        'selected_date_to': date_to,
        'selected_total_min': total_min,
        'selected_total_max': total_max,
        'date_from': date_from,
        'date_to': date_to,
        'suppliers': suppliers,
        'active_filters': active_filters,
        'active_filters_count': len(active_filters),
        'total_count': paginator.count,
        'stats': return_stats,
    }
    return render(request, 'purchases/purchase_return_orders.html', context)


@require_permission('purchases:returns/create')
def purchase_return_order_create(request):
    """Form to create a new purchase return order (mirrors Sales Return PO-item-locked workflow)."""
    from .models import PurchaseReturnOrderItem

    def _build_po_items_payload(po_obj, submitted_qty_map=None):
        if not po_obj:
            return []
        submitted_qty_map = submitted_qty_map or {}
        payload = []
        for itm in po_obj.items.select_related('product').all():
            ret_sum = PurchaseReturnOrderItem.objects.filter(
                return_order__purchase_order=po_obj,
                original_item=itm
            ).exclude(return_order__status__in=['cancelled', 'rejected']).aggregate(s=Sum('quantity'))['s'] or Decimal('0.00')
            rem_qty = max(Decimal('0.00'), itm.quantity - ret_sum)
            payload.append({
                'item': itm,
                'returned_so_far': ret_sum,
                'remaining_returnable': rem_qty,
                'submitted_quantity': submitted_qty_map.get(str(itm.id), '0'),
            })
        return payload

    def _get_eligible_pos(selected_po_obj=None):
        qs_po = get_scoped_queryset(
            PurchaseOrder.objects.filter(status__in=['picked', 'settled']).select_related('supplier', 'target_warehouse').order_by('-order_date', '-id'),
            request.user,
            'purchaseorder',
        )
        pos = list(qs_po[:50])
        if selected_po_obj and not any(o.id == selected_po_obj.id for o in pos):
            pos.insert(0, selected_po_obj)
        return pos

    if request.method == 'POST':
        supplier_id = request.POST.get('supplier')
        warehouse_id = request.POST.get('warehouse')
        po_id = request.POST.get('purchase_order') or None
        order_date = request.POST.get('order_date') or timezone.now().date()
        delivery_agent = request.POST.get('delivery_agent', '').strip()
        delivery_time = request.POST.get('delivery_time', '').strip()
        notes = request.POST.get('notes', '').strip()

        original_item_ids = request.POST.getlist('original_item_id[]')
        product_ids = request.POST.getlist('product_id[]')
        quantities = request.POST.getlist('quantity[]')
        unit_prices = request.POST.getlist('unit_price[]')
        batch_numbers = request.POST.getlist('batch_number[]')
        expiry_dates = request.POST.getlist('expiry_date[]')

        po = PurchaseOrder.objects.select_related('supplier', 'target_warehouse').filter(id=po_id).first() if po_id else None
        if po and not can_user_access_object(request.user, po, 'view'):
            return render_forbidden_response(request, "غير مصرح لك بربط مرتجع بأمر شراء خارج نطاق صلاحياتك.")

        submitted_qty_map = {}
        if original_item_ids:
            for idx, oid in enumerate(original_item_ids):
                submitted_qty_map[str(oid)] = quantities[idx] if idx < len(quantities) else '0'

        def render_purchase_return_form_error(err_text):
            messages.error(request, err_text)
            sub_items = []
            if original_item_ids:
                for idx, oid in enumerate(original_item_ids):
                    sub_items.append({
                        'original_item_id': oid,
                        'quantity': quantities[idx] if idx < len(quantities) else '0',
                    })
            else:
                for idx, p_id in enumerate(product_ids):
                    if not p_id:
                        continue
                    sub_items.append({
                        'product_id': p_id,
                        'quantity': quantities[idx] if idx < len(quantities) else '1',
                        'unit_price': unit_prices[idx] if idx < len(unit_prices) else '0.00',
                        'batch_number': batch_numbers[idx] if idx < len(batch_numbers) else '',
                        'expiry_date': expiry_dates[idx] if idx < len(expiry_dates) else '',
                    })
            warehouses = get_bounded_select_options(
                ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases'),
                selected_id=warehouse_id or (po.target_warehouse_id if po else None),
                limit=100,
            )
            ctx = {
                'eligible_orders': _get_eligible_pos(po),
                'selected_po': po,
                'order_items_payload': _build_po_items_payload(po, submitted_qty_map),
                'submitted_items': sub_items,
                'warehouses': warehouses,
                'form_data': {
                    'supplier': supplier_id or (po.supplier_id if po else ''),
                    'warehouse': warehouse_id,
                    'purchase_order': po_id,
                    'order_date': order_date,
                    'delivery_agent': delivery_agent,
                    'delivery_time': delivery_time,
                    'notes': notes,
                },
            }
            return render(request, 'purchases/purchase_return_order_create.html', ctx)

        # Build items_data: strict PO-item mode when original_item_id[] is submitted
        items_data = []
        if original_item_ids:
            if not po:
                return render_purchase_return_form_error("يرجى اختيار أمر الشراء الأصلي أولاً.")
            po_items_by_id = {str(it.id): it for it in po.items.select_related('product').all()}
            for i, oid in enumerate(original_item_ids):
                raw_qty = (quantities[i] if i < len(quantities) else '0').strip() or '0'
                try:
                    qty = Decimal(raw_qty)
                except Exception:
                    return render_purchase_return_form_error("يرجى إدخال كمية رقمية صحيحة.")
                if qty <= Decimal('0'):
                    continue
                orig_item = po_items_by_id.get(str(oid))
                if not orig_item:
                    return render_purchase_return_form_error("أحد الأصناف المحددة لا ينتمي لأمر الشراء المختار.")
                items_data.append({
                    'original_item': orig_item,
                    'product': orig_item.product,
                    'quantity': qty,
                    'unit_price': orig_item.unit_price,
                    'tax_percentage': orig_item.tax_percentage or Decimal('0.00'),
                    'batch_number': orig_item.product_batch_number or '',
                    'expiry_date': orig_item.product_expiry_date,
                })
            if not items_data:
                return render_purchase_return_form_error("يرجى إدخال كمية مرتجعة أكبر من صفر لصنف واحد على الأقل.")
            supplier = po.supplier
            warehouse_id = warehouse_id or (str(po.target_warehouse_id) if po.target_warehouse_id else '')
        else:
            # Backward-compatible path for direct product_id[] POSTs
            for i in range(len(product_ids)):
                p_id = product_ids[i]
                if not p_id:
                    continue
                prod = Product.objects.filter(id=p_id).first()
                if not prod:
                    continue
                raw_qty = (quantities[i] if i < len(quantities) else '0').strip() or '0'
                try:
                    qty = Decimal(raw_qty)
                except Exception:
                    return render_purchase_return_form_error("يرجى إدخال كمية رقمية صحيحة.")
                if qty <= Decimal('0'):
                    continue
                price = Decimal(unit_prices[i] or '0') if i < len(unit_prices) else Decimal('0')
                batch = batch_numbers[i] if i < len(batch_numbers) else ''
                exp = expiry_dates[i] if (i < len(expiry_dates) and expiry_dates[i]) else None
                items_data.append({
                    'product': prod,
                    'quantity': qty,
                    'unit_price': price,
                    'batch_number': batch,
                    'expiry_date': exp,
                })
            if po and not supplier_id:
                supplier = po.supplier
            elif not supplier_id:
                return render_purchase_return_form_error("يرجى تحديد أمر الشراء أو المورد والمخزن المنصرف منه.")
            else:
                supplier = get_object_or_404(Contact, id=supplier_id)

        if not warehouse_id:
            return render_purchase_return_form_error("يرجى تحديد المخزن المنصرف منه البضاعة.")

        if not ScopeResolutionService.can_user_access_supplier(request.user, supplier):
            return render_forbidden_response(request, "غير مصرح لك بإنشاء أمر إرجاع لمورد خارج نطاق منطقتك الجغرافية.")
        if not supplier.is_supplier or supplier.status == 'inactive':
            return render_purchase_return_form_error("جهة الاتصال المحددة غير مصنفة كمورد نشط.")

        warehouse = get_object_or_404(Warehouse, id=warehouse_id)
        if not can_user_access_object(request.user, warehouse, 'operate'):
            return render_forbidden_response(request, "غير مصرح لك باستخدام هذا المخزن.")

        try:
            return_order = PurchaseReturnOrderService.create_return_order(
                supplier=supplier,
                warehouse=warehouse,
                order_date=order_date,
                items_data=items_data,
                user=request.user,
                purchase_order=po,
                delivery_agent=delivery_agent,
                delivery_time=delivery_time,
                notes=notes
            )
            if request.FILES.getlist('attachments'):
                from master_data.media_service import store_attachments_from_request_safe
                store_attachments_from_request_safe(return_order, request)
            messages.success(request, f"تم إنشاء أمر إرجاع المشتريات {return_order.order_number} بنجاح.")
            return redirect('purchase_return_order_detail', pk=return_order.pk)
        except ValidationError as e:
            return render_purchase_return_form_error(str(e.message if hasattr(e, 'message') else e))

    po_id = request.GET.get('po') or request.GET.get('purchase_order')
    selected_po = PurchaseOrder.objects.select_related('supplier', 'target_warehouse').filter(id=po_id).first() if po_id else None
    if selected_po and not can_user_access_object(request.user, selected_po, 'view'):
        selected_po = None

    warehouses = get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases'),
        selected_id=selected_po.target_warehouse_id if selected_po else None,
        limit=100,
    )

    context = {
        'eligible_orders': _get_eligible_pos(selected_po),
        'selected_po': selected_po,
        'order_items_payload': _build_po_items_payload(selected_po),
        'warehouses': warehouses,
    }
    return render(request, 'purchases/purchase_return_order_create.html', context)


@require_permission('purchases:returns/view')
def purchase_return_order_detail(request, pk):
    return_order = get_object_or_404(
        PurchaseReturnOrder.objects.select_related(
            'supplier', 'supplier__area', 'warehouse', 'created_by', 'memo', 'purchase_order', 'approved_by'
        ).prefetch_related('items__product', 'items__original_item'),
        pk=pk
    )

    if not can_user_access_object(request.user, return_order, 'view'):
        return render_forbidden_response(request, "لا يمكنك عرض هذا المرتجع خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    # Linked debit transaction if settled (FK lookup first, legacy amount fallback)
    linked_tx = VendorTransaction.objects.filter(
        purchase_return_order=return_order,
        reason__in=['purchase_return', 'purchase_returns'],
    ).order_by('id').first()
    if linked_tx is None:
        linked_tx = VendorTransaction.objects.filter(
            account__supplier=return_order.supplier,
            reason__in=['purchase_return', 'purchase_returns'],
            debit=return_order.grand_total,
        ).order_by('-id').first()

    from .services import build_purchase_return_timeline
    timeline_events = build_purchase_return_timeline(return_order)

    can_approve = has_perm_or_admin(request.user, 'purchases:returns/approve') and can_user_access_object(request.user, return_order, 'approve')
    can_deliver = has_perm_or_admin(request.user, 'purchases:returns/manage') and can_user_access_object(request.user, return_order, 'operate') and return_order.status == 'approved'
    can_settle = has_perm_or_admin(request.user, 'purchases:returns/manage') and can_user_access_object(request.user, return_order, 'manage') and return_order.status == 'delivered'
    can_cancel = has_perm_or_admin(request.user, 'purchases:returns/manage') and can_user_access_object(request.user, return_order, 'manage') and return_order.status in ['pending', 'approved']
    can_edit = (
        has_perm_or_admin(request.user, ['purchases:returns/edit', 'purchases:returns/manage']) and
        can_user_access_object(request.user, return_order, 'edit') and
        return_order.status not in ('cancelled', 'rejected')
    )
    can_delete = has_perm_or_admin(request.user, 'purchases:returns/delete') and can_user_access_object(request.user, return_order, 'delete')

    context = {
        'return_order': return_order,
        'linked_tx': linked_tx,
        'status_choices': PurchaseReturnOrder.STATUS_CHOICES,
        'timeline_events': timeline_events,
        'can_approve': can_approve,
        'can_edit': can_edit,
        'can_deliver': can_deliver,
        'can_settle': can_settle,
        'can_cancel': can_cancel,
        'can_delete': can_delete,
    }
    return render(request, 'purchases/purchase_return_order_detail.html', context)


@require_permission(['purchases:returns/edit', 'purchases:returns/manage'])
def purchase_return_order_edit(request, pk):
    """Net-delta editing view for a PurchaseReturnOrder."""
    return_order = get_object_or_404(
        PurchaseReturnOrder.objects.select_related('supplier', 'purchase_order', 'warehouse')
        .prefetch_related('items__product', 'items__original_item'),
        pk=pk
    )
    if not can_user_access_object(request.user, return_order, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تعديل هذا المرتجع خارج نطاق منطقتك الجغرافية أو صلاحيتك.")
    if return_order.status in ('cancelled', 'rejected'):
        messages.error(request, "لا يمكن تعديل مرتجع مشتريات ملغى أو مرفوض.")
        return redirect('purchase_return_order_detail', pk=return_order.pk)

    parent_order = return_order.purchase_order
    is_standalone = parent_order is None
    editable_lines = []
    if parent_order:
        existing_by_orig = {it.original_item_id: it for it in return_order.items.all() if it.original_item_id}
        existing_by_prod = {it.product_id: it for it in return_order.items.all()}
        for oi in parent_order.items.select_related('product').all():
            other_ret = PurchaseReturnOrderItem.objects.filter(
                return_order__purchase_order=parent_order,
                original_item=oi
            ).exclude(return_order=return_order).exclude(
                return_order__status__in=['cancelled', 'rejected']
            ).aggregate(s=Sum('quantity'))['s'] or Decimal('0.00')
            max_ret = max(Decimal('0.00'), oi.quantity - other_ret)
            cur = existing_by_orig.get(oi.id) or existing_by_prod.get(oi.product_id)
            exp_obj = (cur.product_expiry_date if cur else None) or oi.product_expiry_date
            editable_lines.append({
                'product': oi.product,
                'original_item_id': oi.id,
                'current_qty': int(cur.quantity) if cur else 0,
                'unit_price': oi.unit_price,
                'tax_percentage': oi.tax_percentage,
                'current_batch': cur.product_batch_number if cur else (oi.product_batch_number or ''),
                'current_expiry': exp_obj.strftime('%Y-%m-%d') if exp_obj else '',
                'max_returnable': int(max_ret),
            })
    else:
        for it in return_order.items.select_related('product').all():
            editable_lines.append({
                'product': it.product,
                'original_item_id': None,
                'current_qty': int(it.quantity),
                'unit_price': it.unit_price,
                'tax_percentage': it.tax_percentage,
                'current_batch': it.product_batch_number or '',
                'current_expiry': it.product_expiry_date.strftime('%Y-%m-%d') if it.product_expiry_date else '',
                'max_returnable': None,
            })

    warehouses = get_bounded_select_options(
        ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases'),
        selected_id=return_order.warehouse_id,
        limit=100,
    )

    if request.method == 'POST':
        wh_id = request.POST.get('warehouse')
        order_date = request.POST.get('order_date') or return_order.order_date
        delivery_agent = request.POST.get('delivery_agent', '').strip()
        delivery_time = request.POST.get('delivery_time', '').strip()
        notes = request.POST.get('notes', '').strip()

        prod_ids = request.POST.getlist('product_id[]')
        orig_ids = request.POST.getlist('original_item_id[]')
        qtys = request.POST.getlist('quantity[]')
        prices = request.POST.getlist('unit_price[]')
        taxes = request.POST.getlist('tax_percentage[]')
        batches = request.POST.getlist('batch_number[]')
        expiries = request.POST.getlist('expiry_date[]')

        target_wh = get_object_or_404(Warehouse, id=wh_id) if wh_id else return_order.warehouse
        if not can_user_access_object(request.user, target_wh, 'operate'):
            return render_forbidden_response(request, "غير مصرح لك باستخدام هذا المخزن.")

        def render_pr_error(err_text):
            messages.error(request, err_text)
            submitted_lines = []
            for idx, line in enumerate(editable_lines):
                updated_line = dict(line)
                if idx < len(qtys):
                    updated_line['current_qty'] = qtys[idx]
                if is_standalone:
                    if idx < len(prices):
                        updated_line['unit_price'] = prices[idx]
                    if idx < len(taxes):
                        updated_line['tax_percentage'] = taxes[idx]
                if idx < len(batches):
                    updated_line['current_batch'] = batches[idx]
                if idx < len(expiries):
                    updated_line['current_expiry'] = expiries[idx]
                submitted_lines.append(updated_line)
            return render(request, 'purchases/purchase_return_order_edit.html', {
                'return_order': return_order,
                'is_standalone': is_standalone,
                'editable_lines': submitted_lines,
                'warehouses': warehouses,
                'form_data': {
                    'warehouse': wh_id or str(return_order.warehouse_id or ''),
                    'order_date': str(order_date or ''),
                    'delivery_agent': delivery_agent,
                    'delivery_time': delivery_time,
                    'notes': notes,
                },
            }, status=400)

        items_data = []
        try:
            for idx, pid in enumerate(prod_ids):
                if not pid:
                    continue
                raw_q = (qtys[idx] if idx < len(qtys) else '0').strip()
                if not raw_q:
                    continue
                q_dec = parse_positive_integer_quantity(raw_q, allow_zero=True)
                if q_dec <= Decimal('0'):
                    continue
                prod = Product.objects.filter(id=pid).first()
                if not prod:
                    continue
                oid = orig_ids[idx] if idx < len(orig_ids) and orig_ids[idx] else None
                exp_val = expiries[idx].strip() if (idx < len(expiries) and expiries[idx]) else None
                if is_standalone:
                    price_val = parse_decimal_input(
                        prices[idx] if idx < len(prices) else '',
                        field_label=f"سعر الوحدة للصنف '{prod.name}'",
                        required=True,
                        quantize_to=Decimal('0.01'),
                    )
                    tax_val = parse_decimal_input(
                        taxes[idx] if idx < len(taxes) else '',
                        field_label=f"نسبة الضريبة للصنف '{prod.name}'",
                        required=False,
                        default=Decimal('0.00'),
                        max_value=Decimal('100.00'),
                        quantize_to=Decimal('0.01'),
                    )
                else:
                    # Decision 2: Linked Purchase Returns lock price & tax to the original PO item (enforced in service too)
                    orig_line = editable_lines[idx] if idx < len(editable_lines) else None
                    price_val = orig_line['unit_price'] if orig_line else Decimal('0.00')
                    tax_val = orig_line['tax_percentage'] if orig_line else Decimal('0.00')
                items_data.append({
                    'product': prod,
                    'original_item_id': int(oid) if oid else None,
                    'quantity': q_dec,
                    'unit_price': price_val,
                    'tax_percentage': tax_val,
                    'batch_number': batches[idx].strip() if idx < len(batches) else '',
                    'expiry_date': exp_val,
                })

            PurchaseReturnOrderService.update_return_order(
                return_order=return_order,
                items_data=items_data,
                user=request.user,
                warehouse=target_wh,
                order_date=order_date,
                delivery_agent=delivery_agent,
                delivery_time=delivery_time,
                notes=notes,
            )
            messages.success(request, f"تم تعديل مرتجع المشتريات {return_order.order_number} وتسوية المخزن وحساب المورد بنجاح.")
            return redirect('purchase_return_order_detail', pk=return_order.pk)
        except ValidationError as e:
            return render_pr_error(str(e.message if hasattr(e, 'message') else '; '.join(e.messages)))

    return render(request, 'purchases/purchase_return_order_edit.html', {
        'return_order': return_order,
        'is_standalone': is_standalone,
        'editable_lines': editable_lines,
        'warehouses': warehouses,
    })


@require_permission('purchases:returns/delete')
def purchase_return_order_delete(request, pk):
    return_order = get_object_or_404(PurchaseReturnOrder, pk=pk)
    if not can_user_access_object(request.user, return_order, 'delete'):
        return render_forbidden_response(request, "لا يمكنك حذف هذا المرتجع خارج نطاق اختصاصك أو منطقتك الجغرافية.")

    if request.method != 'POST':
        messages.error(request, "طريقة طلب غير صالحة للحذف. يلزم استخدام POST.")
        return redirect('purchase_return_order_detail', pk=pk)

    try:
        PurchaseReturnOrderService.delete_return_order(return_order, request.user)
        messages.success(request, f"تم حذف أمر إرجاع المشتريات {return_order.order_number} بنجاح وعكس الحركات المخزنية والمالية.")
        return redirect('purchase_return_orders_list')
    except ValidationError as e:
        messages.error(request, str(e.message if hasattr(e, 'message') else e))
        return redirect('purchase_return_order_detail', pk=pk)


@login_required
def purchase_return_order_action(request, pk, action):
    if request.method != 'POST':
        messages.error(request, "طريقة طلب غير صالحة. يلزم استخدام POST لتغيير الحالة.")
        return redirect('purchase_return_order_detail', pk=pk)

    return_order = get_object_or_404(PurchaseReturnOrder, pk=pk)

    if action in ['approve', 'reject']:
        if not has_perm_or_admin(request.user, 'purchases:returns/approve'):
            return render_forbidden_response(request, "لا تملك صلاحية اعتماد أو رفض أمر الإرجاع.", perm_codename='purchases:returns/approve')
        if not can_user_access_object(request.user, return_order, 'approve'):
            return render_forbidden_response(request, "لا يمكنك اعتماد أو رفض أمر إرجاع قمت بإنشائه بنفسك أو خارج نطاقك.")
    else:
        if not has_perm_or_admin(request.user, 'purchases:returns/manage'):
            return render_forbidden_response(request, "لا تملك صلاحية إدارة أوامر إرجاع المشتريات.", perm_codename='purchases:returns/manage')
        if not can_user_access_object(request.user, return_order, action):
            return render_forbidden_response(request, "لا يمكنك تنفيذ هذا الإجراء خارج نطاق منطقتك الجغرافية المصرح بها.")

    try:
        if action == 'approve':
            PurchaseReturnOrderService.approve_return_order(return_order, request.user)
            messages.success(request, f"تم اعتماد أمر الإرجاع {return_order.order_number} بنجاح.")
        elif action == 'reject':
            reason = request.POST.get('rejection_reason', '') or request.POST.get('reason', '')
            PurchaseReturnOrderService.reject_return_order(return_order, request.user, rejection_reason=reason)
            messages.error(request, f"تم رفض أمر الإرجاع {return_order.order_number}.")
        elif action == 'deliver':
            PurchaseReturnOrderService.deliver_return_order(return_order, request.user)
            messages.success(request, f"تم صرف بضاعة أمر الإرجاع من المخزن بنجاح ({return_order.order_number}) وتم توليد إذن صرف مخزن.")
        elif action == 'settle':
            PurchaseReturnOrderService.settle_return_order(return_order, request.user)
            messages.success(request, f"تم ترحيل إشعار الخصم للحسابات بنجاح ({return_order.order_number}) وخصم المديونية من حساب المورد.")
        elif action == 'cancel':
            PurchaseReturnOrderService.cancel_return_order(return_order, request.user)
            messages.error(request, f"تم إلغاء أمر الإرجاع {return_order.order_number}.")
        else:
            messages.error(request, "إجراء غير معروف.")
    except ValidationError as e:
        messages.error(request, str(e.message if hasattr(e, 'message') else e))

    return redirect('purchase_return_order_detail', pk=return_order.pk)


@require_permission('purchases:returns/view')
def purchase_return_order_print(request, pk):
    from master_data.invoice_context import build_order_invoice_context
    return_order = get_object_or_404(
        PurchaseReturnOrder.objects.select_related('supplier', 'supplier__area', 'purchase_order', 'warehouse', 'created_by', 'memo').prefetch_related('items__product'),
        pk=pk
    )
    if not can_user_access_object(request.user, return_order, 'view'):
        return render_forbidden_response(request, "لا يمكنك طباعة هذا المرتجع خارج نطاق منطقتك الجغرافية أو صلاحيتك.")
    invoice = build_order_invoice_context(return_order, user=request.user)
    return render(request, 'sales/sales_order_print.html', {'return_order': return_order, 'invoice': invoice})


@require_permission('purchases:returns/export')
def purchase_return_orders_export(request):
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from master_data.date_filter_utils import resolve_date_range
    status_choices_dict = dict(PurchaseReturnOrder.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_choices_dict]
    raw_supplier_ids = parse_multi_int(request.GET, 'supplier')
    search = request.GET.get('search', '').strip()
    parsed_from, parsed_to, _, _, _ = resolve_date_range(request, default_preset='all_time')
    total_min = request.GET.get('total_min', '').strip()
    total_max = request.GET.get('total_max', '').strip()

    qs = PurchaseReturnOrder.objects.select_related(
        'supplier', 'supplier__area', 'warehouse', 'created_by'
    ).all().order_by('-serial_num')
    qs = get_scoped_queryset(qs, request.user, 'purchasereturnorder')

    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
    if raw_supplier_ids:
        auth_sup_ids = list(
            ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases')
            .filter(id__in=raw_supplier_ids)
            .values_list('id', flat=True)
        )
        qs = qs.filter(supplier_id__in=auth_sup_ids) if auth_sup_ids else qs.none()
    if parsed_from:
        qs = qs.filter(order_date__gte=parsed_from)
    if parsed_to:
        qs = qs.filter(order_date__lte=parsed_to)
    if total_min:
        try:
            qs = qs.filter(grand_total__gte=Decimal(total_min))
        except Exception:
            pass
    if total_max:
        try:
            qs = qs.filter(grand_total__lte=Decimal(total_max))
        except Exception:
            pass
    if search:
        qs = filter_by_arabic_search(qs, search, ['order_number', 'serial_num', 'supplier__name'])

    columns = [
        {'header': 'رقم أمر الإرجاع', 'key': 'order_number', 'width': 18, 'align': 'center'},
        {'header': 'المورد', 'key': lambda r: r.supplier.name, 'width': 35, 'align': 'right'},
        {'header': 'المنطقة', 'key': lambda r: r.supplier.area.name if r.supplier.area else '', 'width': 22, 'align': 'right'},
        {'header': 'المخزن', 'key': lambda r: r.warehouse.name if r.warehouse else '', 'width': 22, 'align': 'right'},
        {'header': 'تاريخ الإنشاء', 'key': lambda r: r.created_at.strftime('%Y-%m-%d %H:%M') if r.created_at else '', 'width': 20, 'align': 'center'},
        {'header': 'المنشئ', 'key': lambda r: r.created_by.get_full_name() or r.created_by.username if r.created_by else '', 'width': 22, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda r: r.status_label_en, 'width': 18, 'align': 'center'},
        {'header': 'إجمالي المرتجع', 'key': lambda r: float(r.grand_total) if r.grand_total is not None else 0.0, 'format': '#,##0.00', 'width': 18, 'align': 'right'},
        {'header': 'مسئول الاستلام', 'key': lambda r: r.delivery_agent or '', 'width': 20, 'align': 'center'},
        {'header': 'وقت الاستلام', 'key': lambda r: r.delivery_time or '', 'width': 20, 'align': 'center'},
    ]

    return export_to_excel_response(
        qs,
        columns,
        filename="purchase_returns_export",
        sheet_title="مرتجعات الشراء",
        report_title="سجل مرتجعات المشتريات",
        user=request.user,
    )


@require_permission([
    'purchases:orders/list',
    'purchases:orders/create',
    'purchases:orders/edit',
    'purchases:returns/list',
    'purchases:returns/create',
    'treasury:payments/list',
    'treasury:payments/create',
    'treasury:vendors/transactions',
    'treasury:vendors/accounting',
])
def purchases_suppliers_search_api(request):
    """Scoped Arabic-normalized smart-search API for Supplier selectors."""
    q = (request.GET.get('q') or request.GET.get('search') or '').strip()
    limit = parse_search_limit(request)

    qs = ScopeResolutionService.get_scoped_choices(request.user, 'suppliers', 'purchases')
    if q:
        qs = filter_by_arabic_search(
            qs,
            ['name', 'area__name', 'brick__name'],
            q,
            raw_fields=['code', 'mobile', 'serial_num'],
            numeric_id_field='serial_num',
        )

    results = [serialize_contact_option(s) for s in qs[:limit]]
    return JsonResponse({'results': results, 'count': len(results)})


@require_permission([
    'purchases:orders/list',
    'purchases:orders/create',
    'purchases:orders/edit',
    'purchases:returns/create',
])
def purchases_warehouses_search_api(request):
    """Scoped smart-search API for Purchases warehouse selectors."""
    q = (request.GET.get('q') or request.GET.get('search') or '').strip()
    limit = parse_search_limit(request)

    qs = ScopeResolutionService.get_scoped_choices(request.user, 'warehouses', 'purchases')
    if q:
        qs = filter_by_arabic_search(
            qs,
            ['name', 'area__name', 'assigned_user__name'],
            q,
            raw_fields=['code'],
        )

    results = [serialize_warehouse_option(wh) for wh in qs[:limit]]
    return JsonResponse({'results': results, 'count': len(results)})


@require_permission([
    'treasury:payments/list',
    'treasury:payments/create',
    'treasury:payments/edit',
    'treasury:vaults/view',
    'treasury:vaults/transfer',
    'treasury:transactions/list',
    'treasury:transactions/create',
])
def purchases_vaults_search_api(request):
    """Scoped smart-search API for Purchases-adjacent Treasury vault selectors."""
    q = (request.GET.get('q') or request.GET.get('search') or '').strip()
    limit = parse_search_limit(request)

    qs = ScopeResolutionService.get_scoped_choices(request.user, 'vaults', 'treasury')
    if q:
        qs = filter_by_arabic_search(
            qs,
            ['name', 'assigned_user__name'],
            q,
            raw_fields=['serial_num', 'assigned_user__username'],
            numeric_id_field='serial_num',
        )

    total_count = qs.count()
    results = [serialize_vault_option(v) for v in qs[:limit]]
    return JsonResponse({'results': results, 'count': len(results), 'total_count': total_count})


@require_permission([
    'purchases:orders/list',
    'purchases:returns/create',
    'treasury:payments/create',
    'treasury:payments/edit',
])
def purchases_orders_search_api(request):
    """Scoped supplier-filtered smart-search API for PurchaseOrder dropdowns (create & edit)."""
    from treasury.models import VendorPayment

    q = (request.GET.get('q') or request.GET.get('search') or '').strip()
    limit = parse_search_limit(request)
    supplier_id = request.GET.get('supplier_id') or request.GET.get('supplier')
    for_return = request.GET.get('for_return') == '1'
    unsettled = request.GET.get('unsettled') == '1'
    include_order_id = request.GET.get('include_order_id')
    edit_payment_id = request.GET.get('edit_payment_id')

    # If editing an existing VendorPayment, compute its own amount so the linked PO's effective remaining includes it
    editing_payment = None
    if edit_payment_id and str(edit_payment_id).isdigit():
        cand = VendorPayment.objects.filter(pk=int(edit_payment_id), is_reversed=False).first()
        if cand and can_user_access_object(request.user, cand, 'manage'):
            if not supplier_id or str(cand.supplier_id) == str(supplier_id):
                editing_payment = cand

    base_qs = get_scoped_queryset(
        PurchaseOrder.objects.select_related('supplier', 'target_warehouse').order_by('-order_date', '-id'),
        request.user,
        'purchaseorder',
    )
    if supplier_id and str(supplier_id).isdigit():
        base_qs = base_qs.filter(supplier_id=int(supplier_id))

    if for_return:
        base_qs = base_qs.filter(status__in=['picked', 'settled'])
    elif unsettled:
        base_qs = base_qs.exclude(status__in=['cancelled', 'rejected'])

    annotated_qs = PurchaseOrder.with_payment_totals(base_qs)

    if q:
        annotated_qs = filter_by_arabic_search(
            annotated_qs,
            ['supplier__name', 'target_warehouse__name'],
            q,
            raw_fields=['order_number', 'serial_num'],
            numeric_id_field='serial_num',
        )

    def _effective_metrics(o):
        paid = o.total_paid
        returned = o.total_returned
        eff_paid = paid
        if editing_payment and editing_payment.purchase_order_id == o.id:
            eff_paid = max(Decimal('0.00'), paid - editing_payment.amount)
        eff_rem = (
            Decimal('0.00')
            if o.status in ('cancelled', 'rejected')
            else max(Decimal('0.00'), (o.grand_total or Decimal('0.00')) - eff_paid - returned)
        )
        return eff_paid, returned, eff_rem

    def _serialize_po(o):
        eff_paid, returned, eff_rem = _effective_metrics(o)
        out_bal = getattr(o, 'outstanding_balance', o.grand_total)
        order_date_str = o.order_date.isoformat() if o.order_date else ''
        due_str = o.due_date.isoformat() if o.due_date else ''
        due_part = f" • استحقاق: {due_str}" if due_str else ''
        return {
            'id': o.id,
            'order_number': o.order_number,
            'order_date': order_date_str,
            'supplier_id': o.supplier_id,
            'supplier_name': o.supplier.name if o.supplier_id else '',
            'status': o.status,
            'status_display': o.status_label_ar,
            'grand_total': f"{(o.grand_total or Decimal('0.00')):.2f}",
            'total_paid': f"{eff_paid:.2f}",
            'total_returned': f"{returned:.2f}",
            'outstanding_balance': f"{eff_rem:.2f}",
            'raw_outstanding_balance': f"{out_bal:.2f}",
            'effective_remaining': f"{eff_rem:.2f}",
            'due_date': due_str,
            'warehouse_id': o.target_warehouse_id,
            'text': (
                f"أمر شراء {o.order_number} — الإجمالي: {o.grand_total:,.2f} {_curr()} — المتاح للسداد: {eff_rem:,.2f} {_curr()}{due_part}"
                if unsettled
                else f"{o.order_number} — {o.supplier.name} ({order_date_str})"
            ),
            'subtext': (
                f"{o.status_label_ar} | الإجمالي: {o.grand_total:,.2f} {_curr()} | المخزن: {o.target_warehouse.name if o.target_warehouse else '—'}"
                + (f" | متاح: {eff_rem:,.2f} {_curr()}" if unsettled else "")
            ),
        }

    filtered_qs = annotated_qs
    if unsettled:
        if editing_payment and editing_payment.purchase_order_id:
            filtered_qs = filtered_qs.filter(
                Q(_annotated_remaining__gt=Decimal('0.00')) | Q(pk=editing_payment.purchase_order_id)
            )
        else:
            filtered_qs = filtered_qs.filter(_annotated_remaining__gt=Decimal('0.00'))

    total_count = filtered_qs.count()
    results = []
    seen_ids = set()
    for o in filtered_qs[:limit]:
        results.append(_serialize_po(o))
        seen_ids.add(o.id)

    if include_order_id and str(include_order_id).isdigit():
        inc_id = int(include_order_id)
        if inc_id not in seen_ids:
            inc_obj = PurchaseOrder.with_payment_totals(
                get_scoped_queryset(
                    PurchaseOrder.objects.filter(pk=inc_id).select_related('supplier', 'target_warehouse'),
                    request.user,
                    'purchaseorder',
                )
            ).first()
            if inc_obj and (not supplier_id or str(inc_obj.supplier_id) == str(supplier_id)):
                if not unsettled or inc_obj.status not in ('cancelled', 'rejected'):
                    results.insert(0, _serialize_po(inc_obj))

    return JsonResponse({'results': results, 'count': len(results), 'total_count': total_count})


@require_permission('purchases:returns/create')
def purchases_order_return_details_api(request, order_id):
    """API returning items of a purchase order with remaining returnable quantity for auto-population."""
    from .models import PurchaseOrder, PurchaseReturnOrderItem
    order = get_object_or_404(PurchaseOrder.objects.select_related('supplier', 'target_warehouse'), id=order_id)
    if not can_user_access_object(request.user, order, 'view'):
        return JsonResponse({'error': 'غير مصرح لك بعرض تفاصيل هذا الطلب.'}, status=403)

    items_data = []
    for itm in order.items.select_related('product').all():
        ret_sum = PurchaseReturnOrderItem.objects.filter(
            return_order__purchase_order=order,
            original_item=itm
        ).exclude(return_order__status__in=['cancelled', 'rejected']).aggregate(s=Sum('quantity'))['s'] or Decimal('0.00')
        rem_qty = max(Decimal('0.00'), itm.quantity - ret_sum)
        items_data.append({
            'item_id': itm.id,
            'product_id': itm.product_id,
            'product_name': itm.product.name,
            'product_code': itm.product.sku_code,
            'unit_price': str(itm.unit_price),
            'tax_percentage': str(itm.tax_percentage or '0.00'),
            'original_quantity': str(itm.quantity),
            'returned_so_far': str(ret_sum),
            'remaining_returnable': str(rem_qty),
            'batch_number': itm.product_batch_number or '',
            'expiry_date': str(itm.product_expiry_date) if itm.product_expiry_date else '',
        })

    return JsonResponse({
        'order_id': order.id,
        'order_number': order.order_number,
        'supplier_name': order.supplier.name,
        'supplier_id': order.supplier_id,
        'warehouse_id': order.target_warehouse_id,
        'warehouse_name': order.target_warehouse.name if order.target_warehouse else '',
        'items': items_data
    })


