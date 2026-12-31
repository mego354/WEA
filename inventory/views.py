from decimal import Decimal
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db.models import Q, Count, Sum, F, ExpressionWrapper, DecimalField
from django.http import JsonResponse
from django.core.exceptions import ValidationError

from master_data.excel_utils import export_to_excel_response
from master_data.pagination_utils import paginate_queryset
from master_data.search_utils import filter_by_arabic_search
from master_data.validation_utils import parse_positive_integer_quantity
from accounts.permissions import (
    require_permission, has_perm_or_admin, render_forbidden_response,
    get_scoped_queryset, can_user_access_object, is_accountant, is_manager_or_higher,
    can_user_perform_stock_in, can_user_perform_stock_out, can_user_perform_transfer,
    get_visible_assignees_queryset
)
from accounts.services import is_representative, get_representative_warehouse
from catalog.models import Product
from .models import (
    Warehouse, InventoryStock, InventoryLot, InventoryMemo,
    ProductTransferRequest, ProductTransferRequestItem
)
from .services import ProductTransferService, InventoryMemoService, AuditLogService, WarehouseService, build_transfer_timeline


@require_permission('inventory:stocks/view')
def inventory_stock_list(request):
    from datetime import timedelta
    from django.utils import timezone
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from catalog.models import ProductCategory

    active_tab = (request.GET.get('tab') or 'stocks').strip().lower()
    if active_tab not in ('stocks', 'lots'):
        active_tab = 'stocks'
    selected_warehouse_ids = parse_multi_int(request.GET, 'warehouse')
    warehouse_id = str(selected_warehouse_ids[0]) if len(selected_warehouse_ids) == 1 else ''
    selected_category_ids = parse_multi_int(request.GET, 'category')
    selected_stock_statuses = [s for s in parse_multi_str(request.GET, 'stock_status') if s in ('low_stock', 'out_of_stock', 'in_stock')]
    stock_status = selected_stock_statuses[0] if len(selected_stock_statuses) == 1 else ''
    search = request.GET.get('search', '').strip()

    qs = InventoryStock.objects.select_related('warehouse', 'product', 'product__category').prefetch_related('lots').order_by('warehouse__name', 'product__name')
    qs = get_scoped_queryset(qs, request.user, 'inventorystock')

    active_filters = []

    if selected_warehouse_ids:
        qs = qs.filter(warehouse_id__in=selected_warehouse_ids)
        scoped_whs_for_chips = get_scoped_queryset(Warehouse.objects.filter(id__in=selected_warehouse_ids), request.user, 'warehouse')
        for wh in scoped_whs_for_chips:
            active_filters.append({'label': 'المخزن', 'value': wh.name, 'param': 'warehouse', 'remove_value': str(wh.id)})

    if selected_category_ids:
        qs = qs.filter(product__category_id__in=selected_category_ids)
        for cat in ProductCategory.objects.filter(id__in=selected_category_ids):
            active_filters.append({'label': 'التصنيف', 'value': cat.name, 'param': 'category', 'remove_value': str(cat.id)})

    if selected_stock_statuses:
        qs = qs.annotate(
            avail=ExpressionWrapper(F('qty_on_hand') - F('qty_reserved'), output_field=DecimalField(max_digits=12, decimal_places=2))
        )
        stock_q = Q()
        ss_labels = {'low_stock': 'مخزون منخفض (≤ 5)', 'out_of_stock': 'نفد المخزون', 'in_stock': 'متوفر بالمخزن'}
        if 'low_stock' in selected_stock_statuses:
            stock_q |= Q(avail__gt=0, avail__lte=5)
        if 'out_of_stock' in selected_stock_statuses:
            stock_q |= Q(avail__lte=0)
        if 'in_stock' in selected_stock_statuses:
            stock_q |= Q(avail__gt=0)
        qs = qs.filter(stock_q)
        for ss in selected_stock_statuses:
            active_filters.append({'label': 'الحالة', 'value': ss_labels.get(ss, ss), 'param': 'stock_status', 'remove_value': ss})

    if search:
        qs = filter_by_arabic_search(qs, search, ['product__name', 'product__sku_code'])
        active_filters.append({'label': f'بحث: {search}', 'param': 'search'})

    # Scoped warehouses available for filter dropdown
    warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse').order_by('name')

    # Real scoped statistics matching active filters
    stock_aggregates = qs.aggregate(
        total_items=Count('id'),
        total_qty_on_hand=Sum('qty_on_hand'),
        total_qty_reserved=Sum('qty_reserved'),
    )
    tot_on_hand = stock_aggregates['total_qty_on_hand'] or Decimal('0.00')
    tot_reserved = stock_aggregates['total_qty_reserved'] or Decimal('0.00')
    tot_available = max(Decimal('0.00'), tot_on_hand - tot_reserved)

    total_cost_val = qs.annotate(
        val=ExpressionWrapper(F('qty_on_hand') * F('product_cost'), output_field=DecimalField(max_digits=14, decimal_places=2))
    ).aggregate(tot=Sum('val'))['tot'] or Decimal('0.00')

    low_stock_count = qs.annotate(
        avail=ExpressionWrapper(F('qty_on_hand') - F('qty_reserved'), output_field=DecimalField(max_digits=12, decimal_places=2))
    ).filter(avail__lte=5).count()

    stats = {
        'total_items': stock_aggregates['total_items'] or 0,
        'total_qty_on_hand': tot_on_hand,
        'total_qty_available': tot_available,
        'total_cost_value': total_cost_val,
        'low_stock_count': low_stock_count,
    }

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25, max_per_page=100)

    today = timezone.localdate()
    near_expiry_cutoff = today + timedelta(days=90)
    lots_qs = (
        InventoryLot.objects.filter(stock__in=qs, quantity__gt=Decimal('0.00'))
        .select_related('stock', 'stock__warehouse', 'stock__product', 'stock__product__category')
        .order_by(F('expiry_date').asc(nulls_last=True), 'stock__warehouse__name', 'stock__product__name', 'id')
    )
    active_lots_count = lots_qs.count()
    expired_lots_count = lots_qs.filter(expiry_date__lt=today).count()
    near_expiry_lots_count = lots_qs.filter(expiry_date__gte=today, expiry_date__lte=near_expiry_cutoff).count()
    lots_paginator, lots_page_obj = paginate_queryset(request, lots_qs, default_per_page=25, max_per_page=100)
    lots_list = []
    for lt in lots_page_obj.object_list:
        if lt.expiry_date and lt.expiry_date < today:
            exp_status = 'expired'
        elif lt.expiry_date and lt.expiry_date <= near_expiry_cutoff:
            exp_status = 'near_expiry'
        else:
            exp_status = 'valid'
        lt.expiry_status = exp_status
        lots_list.append(lt)

    categories = ProductCategory.objects.all().order_by('name')
    warehouse_options = [{'value': str(w.id), 'label': w.name} for w in warehouses]
    selected_wh_str = [str(x) for x in selected_warehouse_ids]
    selected_warehouse_items = [o for o in warehouse_options if o['value'] in selected_wh_str]

    category_options = [{'value': str(c.id), 'label': c.name} for c in categories]
    selected_cat_str = [str(x) for x in selected_category_ids]
    selected_category_items = [o for o in category_options if o['value'] in selected_cat_str]

    stock_status_options = [
        {'value': 'in_stock', 'label': 'متوفر بالمخزن'},
        {'value': 'low_stock', 'label': 'مخزون منخفض (≤ 5)'},
        {'value': 'out_of_stock', 'label': 'نفد المخزون'},
    ]
    selected_ss_items = [o for o in stock_status_options if o['value'] in selected_stock_statuses]

    context = {
        'active_tab': active_tab,
        'stocks': page_obj.object_list,
        'page_obj': page_obj if active_tab == 'stocks' else lots_page_obj,
        'paginator': paginator if active_tab == 'stocks' else lots_paginator,
        'lots': lots_list,
        'active_lots_count': active_lots_count,
        'expired_lots_count': expired_lots_count,
        'near_expiry_lots_count': near_expiry_lots_count,
        'today_date': today,
        'warehouses': warehouses,
        'warehouse_options': warehouse_options,
        'selected_warehouse_items': selected_warehouse_items,
        'selected_warehouse_ids': selected_wh_str,
        'category_options': category_options,
        'selected_category_items': selected_category_items,
        'selected_category_ids': selected_cat_str,
        'stock_status_options': stock_status_options,
        'selected_ss_items': selected_ss_items,
        'selected_stock_statuses': selected_stock_statuses,
        'selected_warehouse_id': warehouse_id,
        'selected_stock_status': stock_status,
        'search_query': search,
        'active_filters': active_filters,
        'total_count': paginator.count,
        'stats': stats,
    }
    return render(request, 'inventory/stock_list.html', context)


@require_permission('inventory:stocks/export')
def inventory_stock_export(request):
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    selected_warehouse_ids = parse_multi_int(request.GET, 'warehouse')
    selected_category_ids = parse_multi_int(request.GET, 'category')
    selected_stock_statuses = [s for s in parse_multi_str(request.GET, 'stock_status') if s in ('low_stock', 'out_of_stock', 'in_stock')]
    search = request.GET.get('search', '').strip()

    qs = InventoryStock.objects.select_related('warehouse', 'product', 'product__category').order_by('warehouse__name', 'product__name')
    qs = get_scoped_queryset(qs, request.user, 'inventorystock')

    if selected_warehouse_ids:
        qs = qs.filter(warehouse_id__in=selected_warehouse_ids)
    if selected_category_ids:
        qs = qs.filter(product__category_id__in=selected_category_ids)
    if selected_stock_statuses:
        qs = qs.annotate(
            avail=ExpressionWrapper(F('qty_on_hand') - F('qty_reserved'), output_field=DecimalField(max_digits=12, decimal_places=2))
        )
        stock_q = Q()
        if 'low_stock' in selected_stock_statuses:
            stock_q |= Q(avail__gt=0, avail__lte=5)
        if 'out_of_stock' in selected_stock_statuses:
            stock_q |= Q(avail__lte=0)
        if 'in_stock' in selected_stock_statuses:
            stock_q |= Q(avail__gt=0)
        qs = qs.filter(stock_q)
    if search:
        qs = filter_by_arabic_search(qs, search, ['product__name', 'product__sku_code'])

    columns = [
        {'header': 'المخزن', 'key': lambda s: s.warehouse.name, 'width': 22, 'align': 'right'},
        {'header': 'كود المنتج (SKU)', 'key': lambda s: s.product.sku_code, 'width': 18, 'align': 'center'},
        {'header': 'اسم المنتج', 'key': lambda s: s.product.name, 'width': 35, 'align': 'right'},
        {'header': 'التصنيف', 'key': lambda s: s.product.category.name if s.product.category else '', 'width': 20, 'align': 'right'},
        {'header': 'الكمية الفعلية بالمخزن', 'key': lambda s: int(s.qty_on_hand), 'format': '#,##0', 'width': 20, 'align': 'right'},
        {'header': 'الكمية المحجوزة', 'key': lambda s: int(s.qty_reserved), 'format': '#,##0', 'width': 18, 'align': 'right'},
        {'header': 'الكمية المتاحة للبيع', 'key': lambda s: int(s.qty_available), 'format': '#,##0', 'width': 20, 'align': 'right'},
        {'header': 'سعر تكلفة الوحدة', 'key': lambda s: float(s.product_cost), 'format': '#,##0.00', 'width': 18, 'align': 'right'},
        {'header': 'إجمالي قيمة التكلفة', 'key': lambda s: float(s.total_cost), 'format': '#,##0.00', 'width': 20, 'align': 'right'},
        {'header': 'سعر البيع للجمهور', 'key': lambda s: float(s.product.retail_price) if s.product.retail_price else 0.0, 'format': '#,##0.00', 'width': 18, 'align': 'right'},
        {'header': 'تاريخ آخر حركة', 'key': lambda s: s.updated_at.strftime('%Y-%m-%d %H:%M') if s.updated_at else '', 'width': 20, 'align': 'center'},
    ]

    return export_to_excel_response(qs, columns, filename="inventory_stock_export", sheet_title="أرصدة المخزون")


@require_permission(['inventory:warehouses/manage', 'inventory:stocks/view'])
def warehouses_list(request):
    """
    List of warehouses scoped by manager region or rep ownership.
    Provides advanced filter drawer, real-time scoped statistics, and CRUD actions.
    """
    if not has_perm_or_admin(request.user, ['inventory:warehouses/manage', 'inventory:stocks/view']):
        return render_forbidden_response(request, "لا تملك صلاحية عرض قائمة المخازن.")

    from master_data.filter_utils import parse_multi_int, parse_multi_str, resolve_scoped_area_brick_filters
    search = request.GET.get('search', '').strip()
    selected_wh_types = [t for t in parse_multi_str(request.GET, 'type') if t in ('main', 'rep', 'standard')]
    wh_type = selected_wh_types[0] if len(selected_wh_types) == 1 else ''
    status = request.GET.get('status', '').strip()
    main_area_ids, brick_ids, selected_main_areas_chips, selected_bricks_chips = resolve_scoped_area_brick_filters(
        request, 'inventory',
        area_params=('main_area', 'area', 'area_id', 'governorate'),
        brick_params=('brick', 'brick_id'),
    )
    area_id = str(main_area_ids[0]) if len(main_area_ids) == 1 else ''
    selected_assigned_user_ids = parse_multi_int(request.GET, 'assigned_user')
    assigned_user_id = str(selected_assigned_user_ids[0]) if len(selected_assigned_user_ids) == 1 else ''

    qs = Warehouse.objects.select_related('manager', 'assigned_user', 'area', 'area__parent').all().order_by('-is_main', 'name')
    qs = get_scoped_queryset(qs, request.user, 'warehouse')

    active_filters = []
    if search:
        qs = filter_by_arabic_search(qs, search, ['name', 'code'])
        active_filters.append({'label': 'بحث', 'value': search, 'param': 'search'})

    if selected_wh_types:
        wh_q = Q()
        wt_labels = {'main': 'مستودع رئيسي', 'rep': 'عهدة مندوب', 'standard': 'مخزن فرعي عادي'}
        if 'main' in selected_wh_types:
            wh_q |= Q(is_main=True)
        if 'rep' in selected_wh_types:
            wh_q |= Q(is_rep_warehouse=True)
        if 'standard' in selected_wh_types:
            wh_q |= Q(is_main=False, is_rep_warehouse=False)
        qs = qs.filter(wh_q)
        for wt in selected_wh_types:
            active_filters.append({'label': 'النوع', 'value': wt_labels.get(wt, wt), 'param': 'type', 'remove_value': wt})

    if status == 'active':
        qs = qs.filter(is_active=True)
        active_filters.append({'label': 'الحالة', 'value': 'نشط', 'param': 'status'})
    elif status == 'inactive':
        qs = qs.filter(is_active=False)
        active_filters.append({'label': 'الحالة', 'value': 'معطل', 'param': 'status'})

    from master_data.models import Area
    if main_area_ids:
        qs = qs.filter(Q(area_id__in=main_area_ids) | Q(area__parent_id__in=main_area_ids))
        for a_chip in selected_main_areas_chips:
            active_filters.append({'label': 'المنطقة', 'value': a_chip['name'], 'param': 'main_area', 'remove_value': str(a_chip['id'])})
    if brick_ids:
        qs = qs.filter(area_id__in=brick_ids)
        for b_chip in selected_bricks_chips:
            active_filters.append({'label': 'الخط الجغرافي / Brick', 'value': b_chip['name'], 'param': 'brick', 'remove_value': str(b_chip['id'])})

    assignees = get_visible_assignees_queryset(request.user, 'inventory')
    if selected_assigned_user_ids:
        qs = qs.filter(assigned_user_id__in=selected_assigned_user_ids)
        for u_obj in assignees.filter(id__in=selected_assigned_user_ids):
            active_filters.append({'label': 'المسؤول', 'value': u_obj.get_full_name() or u_obj.username, 'param': 'assigned_user', 'remove_value': str(u_obj.id)})

    # If POST to warehouses_list: create warehouse from modal
    if request.method == 'POST':
        if not has_perm_or_admin(request.user, 'inventory:warehouses/manage'):
            return render_forbidden_response(request, "لا تملك صلاحية إنشاء مخزن جديد.")
        try:
            wh = WarehouseService.create_warehouse(request.POST, request.user, request=request)
            messages.success(request, f"تم إنشاء المخزن '{wh.name}' بنجاح.")
        except ValidationError as e:
            messages.error(request, str(e.message if hasattr(e, 'message') else e))
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء حفظ المخزن: {e}")
        return redirect('warehouses_list')

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=24, max_per_page=100)

    # Dedicated real scoped statistics cards matching active filters
    wh_agg = qs.aggregate(
        total_warehouses=Count('id'),
        main_warehouses=Count('id', filter=Q(is_main=True)),
        rep_warehouses=Count('id', filter=Q(is_rep_warehouse=True)),
        active_warehouses=Count('id', filter=Q(is_active=True)),
    )
    stats = {
        'total_warehouses': wh_agg['total_warehouses'] or 0,
        'main_warehouses': wh_agg['main_warehouses'] or 0,
        'rep_warehouses': wh_agg['rep_warehouses'] or 0,
        'active_warehouses': wh_agg['active_warehouses'] or 0,
    }

    from accounts.scope_service import ScopeResolutionService
    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', context_module='inventory')
    assignee_options = [{'value': str(u.id), 'label': u.get_full_name() or u.username} for u in assignees]
    selected_assigned_str = [str(x) for x in selected_assigned_user_ids]
    selected_assigned_items = [o for o in assignee_options if o['value'] in selected_assigned_str]

    wh_type_options = [
        {'value': 'main', 'label': 'مستودع رئيسي مركزي'},
        {'value': 'rep', 'label': 'مخزن عهدة مندوب'},
        {'value': 'standard', 'label': 'مخزن فرعي عادي'},
    ]
    selected_wh_type_items = [o for o in wh_type_options if o['value'] in selected_wh_types]

    context = {
        'warehouses': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'search_query': search,
        'wh_type_options': wh_type_options,
        'selected_wh_type_items': selected_wh_type_items,
        'selected_wh_types': selected_wh_types,
        'selected_main_areas_chips': selected_main_areas_chips,
        'selected_bricks_chips': selected_bricks_chips,
        'selected_type': wh_type,
        'selected_status': status,
        'selected_area': area_id,
        'selected_assigned_user': assigned_user_id,
        'assignee_options': assignee_options,
        'selected_assigned_items': selected_assigned_items,
        'selected_assigned_user_ids': selected_assigned_str,
        'active_filters': active_filters,
        'total_count': paginator.count,
        'stats': stats,
        'areas': areas,
        'assignees': assignees,
        'can_manage_warehouses': has_perm_or_admin(request.user, 'inventory:warehouses/manage'),
    }
    return render(request, 'inventory/warehouses_list.html', context)


@require_permission('inventory:warehouses/export')
def warehouses_export(request):
    """Export filtered and scoped warehouses to Excel with full list-filter parity."""
    from master_data.filter_utils import parse_multi_int, parse_multi_str, resolve_scoped_area_brick_filters
    search = request.GET.get('search', '').strip()
    selected_wh_types = [t for t in parse_multi_str(request.GET, 'type') if t in ('main', 'rep', 'standard')]
    status = request.GET.get('status', '').strip()
    main_area_ids, brick_ids, _, _ = resolve_scoped_area_brick_filters(
        request, 'inventory',
        area_params=('main_area', 'area', 'area_id', 'governorate'),
        brick_params=('brick', 'brick_id'),
    )
    selected_assigned_users = parse_multi_int(request.GET, 'assigned_user')

    qs = Warehouse.objects.select_related('manager', 'assigned_user', 'area', 'area__parent').all().order_by('-is_main', 'name')
    qs = get_scoped_queryset(qs, request.user, 'warehouse')

    if search:
        qs = filter_by_arabic_search(qs, search, ['name', 'code'])
    if selected_wh_types:
        wh_q = Q()
        if 'main' in selected_wh_types:
            wh_q |= Q(is_main=True)
        if 'rep' in selected_wh_types:
            wh_q |= Q(is_rep_warehouse=True)
        if 'standard' in selected_wh_types:
            wh_q |= Q(is_main=False, is_rep_warehouse=False)
        qs = qs.filter(wh_q)
    if status == 'active':
        qs = qs.filter(is_active=True)
    elif status == 'inactive':
        qs = qs.filter(is_active=False)
    if main_area_ids:
        qs = qs.filter(Q(area_id__in=main_area_ids) | Q(area__parent_id__in=main_area_ids))
    if brick_ids:
        qs = qs.filter(area_id__in=brick_ids)
    if selected_assigned_users:
        qs = qs.filter(assigned_user_id__in=selected_assigned_users)

    columns = [
        {'header': 'الكود', 'key': 'code', 'width': 16, 'align': 'center'},
        {'header': 'اسم المخزن', 'key': 'name', 'width': 28, 'align': 'right'},
        {'header': 'النوع', 'key': lambda w: 'رئيسي' if w.is_main else ('عهدة مندوب' if w.is_rep_warehouse else 'فرعي'), 'width': 16, 'align': 'center'},
        {'header': 'المنطقة', 'key': lambda w: w.area.name if w.area else '', 'width': 20, 'align': 'right'},
        {'header': 'المسؤول', 'key': lambda w: (w.assigned_user.name or w.assigned_user.username) if w.assigned_user else '', 'width': 22, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda w: 'نشط' if w.is_active else 'معطل', 'width': 12, 'align': 'center'},
    ]
    return export_to_excel_response(
        qs,
        columns,
        filename="warehouses_export",
        sheet_title="المخازن",
        report_title="دليل المخازن ومراكز التوزيع",
        user=request.user,
    )


@require_permission('inventory:warehouses/manage')
def warehouse_create(request):
    """
    Dedicated view for creating a new warehouse with location picker and scoping.
    """
    from accounts.scope_service import ScopeResolutionService
    if request.method == 'POST':
        try:
            wh = WarehouseService.create_warehouse(request.POST, request.user, request=request)
            messages.success(request, f"تم إنشاء المخزن '{wh.name}' بنجاح.")
            return redirect('warehouses_list')
        except ValidationError as e:
            messages.error(request, str(e.message if hasattr(e, 'message') else e))
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء حفظ المخزن: {e}")

    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', context_module='inventory')
    assignees = get_visible_assignees_queryset(request.user, 'inventory')
    return render(request, 'inventory/warehouse_form.html', {
        'is_create': True,
        'areas': areas,
        'assignees': assignees,
    })


@require_permission('inventory:warehouses/manage')
def warehouse_edit(request, pk):
    """
    Edit warehouse details, linked custodian/user, area, coordinates, and operational flags.
    """
    from accounts.scope_service import ScopeResolutionService
    warehouse = get_object_or_404(Warehouse, pk=pk)
    if not can_user_access_object(request.user, warehouse, 'edit'):
        return render_forbidden_response(request, "لا تملك صلاحية تعديل بيانات هذا المخزن.")

    if request.method == 'POST':
        try:
            wh = WarehouseService.update_warehouse(warehouse, request.POST, request.user, request=request)
            messages.success(request, f"تم تحديث بيانات المخزن '{wh.name}' بنجاح.")
            return redirect('warehouses_list')
        except ValidationError as e:
            messages.error(request, str(e.message if hasattr(e, 'message') else e))
        except Exception as e:
            messages.error(request, f"حدث خطأ أثناء تحديث بيانات المخزن: {e}")

    areas = ScopeResolutionService.get_scoped_choices(request.user, 'governorates', context_module='inventory')
    assignees = get_visible_assignees_queryset(request.user, 'inventory')
    return render(request, 'inventory/warehouse_form.html', {
        'is_create': False,
        'warehouse': warehouse,
        'areas': areas,
        'assignees': assignees,
    })


@require_permission(['inventory:warehouses/manage', 'inventory:warehouses/delete'])
def warehouse_delete(request, pk):
    """
    Safely delete an empty warehouse with strict foreign key & stock protection.
    """
    if request.method != 'POST':
        return render_forbidden_response(request, "طريقة الطلب غير مسموح بها.")

    warehouse = get_object_or_404(Warehouse, pk=pk)
    if not can_user_access_object(request.user, warehouse, 'delete'):
        return render_forbidden_response(request, "لا تملك صلاحية حذف هذا المخزن.")

    try:
        WarehouseService.delete_warehouse(warehouse, request.user, request=request)
        messages.success(request, "تم حذف المخزن بنجاح.")
    except ValidationError as e:
        messages.error(request, str(e.message if hasattr(e, 'message') else e))
    except Exception as e:
        messages.error(request, f"تعذر حذف المخزن: {e}")

    return redirect('warehouses_list')


@require_permission('inventory:memos/manage')
def inventory_memos_list(request):
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import parse_multi_int
    search = request.GET.get('search', '').strip()
    raw_warehouse_ids = parse_multi_int(request.GET, 'warehouse')
    warehouse_id = str(raw_warehouse_ids[0]) if len(raw_warehouse_ids) == 1 else ''
    memo_type = request.GET.get('memo_type')
    parsed_from, parsed_to, active_preset, date_from, date_to = resolve_date_range(request, default_preset='all_time')

    qs = (
        InventoryMemo.objects.select_related(
            'warehouse', 'created_by', 'reversed_by',
            'sales_order', 'sales_return_order', 'purchase_order', 'purchase_return_order',
        )
        .annotate(items_count=Count('items'))
        .prefetch_related('items__product', 'outward_transfer_requests', 'inward_transfer_requests')
        .order_by('-created_at')
    )
    qs = get_scoped_queryset(qs, request.user, 'inventorymemo')

    warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse').order_by('name')
    scoped_all_wh = get_scoped_queryset(Warehouse.objects.all(), request.user, 'warehouse')

    active_filters = []
    selected_warehouse_ids = []
    selected_warehouse_items = []
    if raw_warehouse_ids:
        auth_whs = list(scoped_all_wh.filter(id__in=raw_warehouse_ids))
        if auth_whs:
            selected_warehouse_ids = [w.id for w in auth_whs]
            qs = qs.filter(warehouse_id__in=selected_warehouse_ids)
            for w in auth_whs:
                selected_warehouse_items.append({'value': str(w.id), 'label': w.name})
                active_filters.append({'label': 'المخزن', 'value': w.name, 'param': 'warehouse', 'remove_value': str(w.id)})
        else:
            qs = qs.none()

    if memo_type in ['inward', 'outward']:
        qs = qs.filter(memo_type=memo_type)
        type_label = 'إذن إضافة' if memo_type == 'inward' else 'إذن صرف / خصم'
        active_filters.append({'label': 'النوع', 'value': type_label, 'param': 'memo_type'})

    if parsed_from:
        qs = qs.filter(created_at__date__gte=parsed_from)
        active_filters.append({'label': 'من تاريخ', 'value': date_from, 'param': 'date_from'})
    if parsed_to:
        qs = qs.filter(created_at__date__lte=parsed_to)
        active_filters.append({'label': 'إلى تاريخ', 'value': date_to, 'param': 'date_to'})

    if search:
        qs = filter_by_arabic_search(qs, search, ['memo_number', 'statement'])
        active_filters.append({'label': 'بحث', 'value': search, 'param': 'search'})

    warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse').order_by('name')

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25, max_per_page=100)

    can_stock_in = can_user_perform_stock_in(request.user)
    can_stock_out = can_user_perform_stock_out(request.user)
    can_transfer = can_user_perform_transfer(request.user)
    can_edit_memos = has_perm_or_admin(request.user, 'inventory:memos/edit')
    can_reverse_memos = has_perm_or_admin(request.user, 'inventory:memos/reverse')
    can_delete_memos = has_perm_or_admin(request.user, 'inventory:memos/delete')

    warehouse_options = [{'value': str(w.id), 'label': w.name} for w in warehouses]
    context = {
        'memos': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'warehouses': warehouses,
        'warehouse_options': warehouse_options,
        'selected_warehouse_id': warehouse_id,
        'selected_warehouse_ids': [str(x) for x in selected_warehouse_ids],
        'selected_warehouse_items': selected_warehouse_items,
        'selected_memo_type': memo_type,
        'active_preset': active_preset,
        'selected_date_from': date_from,
        'selected_date_to': date_to,
        'date_from': date_from,
        'date_to': date_to,
        'search_query': search,
        'active_filters': active_filters,
        'active_filters_count': len(active_filters),
        'total_count': paginator.count,
        'can_stock_in': can_stock_in,
        'can_stock_out': can_stock_out,
        'can_transfer': can_transfer,
        'can_edit_memos': can_edit_memos,
        'can_reverse_memos': can_reverse_memos,
        'can_delete_memos': can_delete_memos,
    }
    return render(request, 'inventory/memos_list.html', context)


@require_permission('inventory:memos/export')
def inventory_memos_export(request):
    """Export filtered and scoped inventory memos to Excel."""
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import parse_multi_int
    search = request.GET.get('search', '').strip()
    raw_warehouse_ids = parse_multi_int(request.GET, 'warehouse')
    memo_type = request.GET.get('memo_type')
    parsed_from, parsed_to, _, _, _ = resolve_date_range(request, default_preset='all_time')

    qs = InventoryMemo.objects.select_related('warehouse', 'created_by').annotate(
        items_count=Count('items')
    ).order_by('-created_at')
    qs = get_scoped_queryset(qs, request.user, 'inventorymemo')

    if raw_warehouse_ids:
        auth_wh_ids = list(
            get_scoped_queryset(Warehouse.objects.all(), request.user, 'warehouse')
            .filter(id__in=raw_warehouse_ids)
            .values_list('id', flat=True)
        )
        qs = qs.filter(warehouse_id__in=auth_wh_ids) if auth_wh_ids else qs.none()
    if memo_type in ['inward', 'outward']:
        qs = qs.filter(memo_type=memo_type)
    if parsed_from:
        qs = qs.filter(created_at__date__gte=parsed_from)
    if parsed_to:
        qs = qs.filter(created_at__date__lte=parsed_to)
    if search:
        qs = filter_by_arabic_search(qs, search, ['memo_number', 'statement'])

    columns = [
        {'header': 'رقم الإذن', 'key': 'memo_number', 'width': 18, 'align': 'center'},
        {'header': 'نوع الحركة', 'key': lambda m: 'إذن إضافة' if m.memo_type == 'inward' else 'إذن صرف / خصم', 'width': 18, 'align': 'center'},
        {'header': 'المخزن', 'key': lambda m: m.warehouse.name if m.warehouse else '', 'width': 24, 'align': 'right'},
        {'header': 'البيان والسبب', 'key': lambda m: m.statement or '', 'width': 32, 'align': 'right'},
        {'header': 'عدد الأصناف', 'key': lambda m: int(m.items_count or 0), 'format': '#,##0', 'width': 14, 'align': 'center'},
        {'header': 'تاريخ التنفيذ', 'key': lambda m: m.created_at.strftime('%Y-%m-%d %H:%M') if m.created_at else '', 'width': 20, 'align': 'center'},
        {'header': 'المسئول', 'key': lambda m: (m.created_by.name or m.created_by.username) if m.created_by else '', 'width': 22, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda m: m.get_status_display() if hasattr(m, 'get_status_display') else m.status, 'width': 14, 'align': 'center'},
    ]
    return export_to_excel_response(
        qs,
        columns,
        filename="inventory_memos_export",
        sheet_title="أذونات المخزن",
        report_title="سجل أذونات الحركات المخزنية",
        user=request.user,
    )


@require_permission('inventory:memos/manage')
def inventory_memo_create(request):
    import uuid
    from django.db import transaction as db_transaction
    from master_data.filter_utils import parse_single_int

    memo_type = (
        request.POST.get('memo_type') if request.method == 'POST' else None
    ) or request.GET.get('memo_type', 'inward')
    if memo_type not in ['inward', 'outward']:
        memo_type = 'inward'

    if memo_type == 'inward':
        if not can_user_perform_stock_in(request.user):
            return render_forbidden_response(request, "غير مصرح لك بإنشاء إذن إضافة مخزني.")
    else:
        if not can_user_perform_stock_out(request.user):
            return render_forbidden_response(request, "غير مصرح لك بإنشاء إذن صرف مخزني.")

    scoped_warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse', scope_type='manage').order_by('name')
    products = Product.objects.filter(is_active=True).order_by('name')

    from master_data.models import CompanyProfile
    profile = CompanyProfile.get_settings()

    def _issue_token():
        tok = uuid.uuid4().hex
        tokens = list(request.session.get('inventory_memo_tokens', []))[-10:]
        tokens.append(tok)
        request.session['inventory_memo_tokens'] = tokens
        request.session.modified = True
        return tok

    def render_memo_form_error(err_text, status_code=400):
        messages.error(request, err_text)
        sub_items = []
        for idx, p_id in enumerate(product_ids):
            if not p_id:
                continue
            sub_items.append({
                'product_id': p_id,
                'quantity': quantities[idx] if idx < len(quantities) else '1',
                'unit_cost': unit_costs[idx] if idx < len(unit_costs) else '0',
                'batch_number': batches[idx] if idx < len(batches) else '',
                'expiry_date': expiries[idx] if idx < len(expiries) else '',
            })
        ctx = {
            'memo_type': memo_type,
            'warehouses': scoped_warehouses,
            'products': products,
            'profile': profile,
            'idempotency_token': _issue_token(),
            'form_data': {
                'warehouse': warehouse_id,
                'statement': statement,
                'notes': notes,
            },
            'submitted_items': sub_items,
        }
        return render(request, 'inventory/memo_create.html', ctx, status=status_code)

    if request.method == 'POST':
        warehouse_id = request.POST.get('warehouse')
        statement = request.POST.get('statement', '').strip()
        notes = request.POST.get('notes', '').strip()
        memo_type = request.POST.get('memo_type', memo_type)
        if memo_type not in ['inward', 'outward']:
            memo_type = 'inward'

        product_ids = request.POST.getlist('product_id[]')
        quantities = request.POST.getlist('quantity[]')
        unit_costs = request.POST.getlist('unit_cost[]')
        batches = request.POST.getlist('batch_number[]')
        expiries = request.POST.getlist('expiry_date[]')

        # Duplicate-submission guard: if an idempotency token was provided and already
        # consumed in this session, prevent double stock mutation.
        submitted_token = (request.POST.get('idempotency_token') or '').strip()
        if submitted_token:
            consumed_map = request.session.get('inventory_memo_consumed', {})
            if submitted_token in consumed_map:
                existing_memo_id = consumed_map[submitted_token]
                messages.info(request, "تم تنفيذ هذا الإذن المخزني مسبقاً — تم منع تكرار الحركة لحماية أرصدة المخزون.")
                return redirect('inventory_memo_detail', pk=existing_memo_id)

        parsed_wh_id = parse_single_int(request.POST, 'warehouse')
        if not parsed_wh_id:
            return render_memo_form_error("يرجى اختيار المخزن.")

        warehouse = get_object_or_404(Warehouse, id=parsed_wh_id)

        if not can_user_access_object(request.user, warehouse, 'operate'):
            return render_forbidden_response(request, "غير مصرح لك بإجراء حركة على هذا المخزن.")

        items_data = []
        try:
            for i, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                qty_val = quantities[i] if i < len(quantities) else ''
                cost_val = unit_costs[i] if i < len(unit_costs) else '0'
                batch_val = batches[i] if i < len(batches) else ''
                expiry_val = expiries[i] if i < len(expiries) else None

                qty_dec = parse_positive_integer_quantity(qty_val)

                try:
                    cost_dec = Decimal(str(cost_val)) if cost_val else Decimal('0.00')
                except Exception:
                    cost_dec = Decimal('0.00')

                items_data.append({
                    'product': int(p_id),
                    'quantity': qty_dec,
                    'unit_cost': cost_dec,
                    'batch_number': batch_val,
                    'expiry_date': expiry_val or None,
                })
        except (ValidationError, ValueError, TypeError) as e:
            return render_memo_form_error(str(e.message if hasattr(e, 'message') else e))

        if not items_data:
            return render_memo_form_error("يرجى إضافة صنف واحد على الأقل.")

        try:
            if request.FILES.getlist('attachments'):
                from master_data.media_service import validate_attachments_from_request
                validate_attachments_from_request(request)
            with db_transaction.atomic():
                memo = InventoryMemoService.create_memo(
                    warehouse=warehouse,
                    memo_type=memo_type,
                    statement=statement,
                    items_data=items_data,
                    user=request.user,
                    notes=notes
                )
            if request.FILES.getlist('attachments'):
                from master_data.media_service import store_attachments_from_request_safe
                store_attachments_from_request_safe(memo, request)

            if submitted_token:
                consumed_map = dict(request.session.get('inventory_memo_consumed', {}))
                if len(consumed_map) > 20:
                    for old_k in list(consumed_map.keys())[:-15]:
                        consumed_map.pop(old_k, None)
                consumed_map[submitted_token] = memo.pk
                request.session['inventory_memo_consumed'] = consumed_map
                request.session.modified = True

            type_label = "إذن الإضافة" if memo_type == 'inward' else "إذن الصرف"
            messages.success(request, f"تم إنشاء وتنفيذ {type_label} بنجاح برقم {memo.memo_number}.")
            return redirect('inventory_memo_detail', pk=memo.pk)
        except ValidationError as e:
            return render_memo_form_error(str(e.message if hasattr(e, 'message') else e))

    context = {
        'memo_type': memo_type,
        'warehouses': scoped_warehouses,
        'products': products,
        'profile': profile,
        'idempotency_token': _issue_token(),
    }
    return render(request, 'inventory/memo_create.html', context)


@require_permission('inventory:memos/manage')
def inventory_memo_detail(request, pk):
    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    memo = (
        InventoryMemo.objects.select_related(
            'warehouse', 'created_by', 'updated_by', 'reversed_by',
            'sales_order', 'sales_return_order', 'purchase_order', 'purchase_return_order',
        )
        .prefetch_related('items__product', 'outward_transfer_requests', 'inward_transfer_requests')
        .filter(pk=pk)
        .first()
    )
    if memo is None:
        if is_super:
            from django.http import Http404
            raise Http404("الإذن المخزني غير موجود.")
        return render_forbidden_response(request, "لا يمكنك عرض هذا الإذن المخزني خارج نطاق منطقتك الجغرافية أو صلاحيتك.")
    if not can_user_access_object(request.user, memo, 'view'):
        return render_forbidden_response(request, "لا يمكنك عرض هذا الإذن المخزني خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    can_manage_obj = can_user_access_object(request.user, memo, 'manage')
    is_manual = memo.is_manual
    context = {
        'memo': memo,
        'items': memo.items.all(),
        'is_manual': is_manual,
        'linked_source_label': memo.linked_source_label,
        'can_edit_memo': is_manual and memo.status != 'cancelled' and can_manage_obj and has_perm_or_admin(request.user, 'inventory:memos/edit'),
        'can_reverse_memo': is_manual and memo.status != 'cancelled' and can_manage_obj and has_perm_or_admin(request.user, 'inventory:memos/reverse'),
        'can_delete_memo': is_manual and can_manage_obj and has_perm_or_admin(request.user, 'inventory:memos/delete'),
    }
    return render(request, 'inventory/memo_detail.html', context)


@require_permission('inventory:memos/edit')
def inventory_memo_edit(request, pk):
    """
    Edit a standalone MANUAL InventoryMemo using net-delta stock & lot reconciliation.
    Strictly blocks system-generated memos (all 6 parent document links) and cancelled memos.
    """
    from master_data.filter_utils import parse_single_int
    from master_data.models import CompanyProfile

    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    memo = (
        InventoryMemo.objects.select_related(
            'warehouse', 'created_by',
            'sales_order', 'sales_return_order', 'purchase_order', 'purchase_return_order',
        )
        .prefetch_related('items__product', 'outward_transfer_requests', 'inward_transfer_requests')
        .filter(pk=pk)
        .first()
    )
    if memo is None:
        if is_super:
            from django.http import Http404
            raise Http404("الإذن المخزني غير موجود.")
        return render_forbidden_response(request, "لا يمكنك تعديل هذا الإذن المخزني خارج نطاق صلاحياتك.")
    if not can_user_access_object(request.user, memo, 'manage'):
        return render_forbidden_response(request, "لا يمكنك تعديل هذا الإذن المخزني خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    if memo.is_system_generated:
        messages.error(
            request,
            f"لا يمكن تعديل الإذن المخزني {memo.memo_number} مباشرةً لأنه مرتبط بـ {memo.linked_source_label}. "
            f"يرجى تعديل المستند الأصلي بدلاً من ذلك.",
        )
        return redirect('inventory_memo_detail', pk=memo.pk)

    if memo.status == 'cancelled':
        messages.error(request, f"لا يمكن تعديل الإذن المخزني {memo.memo_number} لأنه ملغي / معكوس بالفعل.")
        return redirect('inventory_memo_detail', pk=memo.pk)

    scoped_warehouses = list(get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse').order_by('name'))
    if memo.warehouse and not any(w.id == memo.warehouse_id for w in scoped_warehouses):
        scoped_warehouses.insert(0, memo.warehouse)

    existing_product_ids = list(memo.items.values_list('product_id', flat=True))
    products = Product.objects.filter(Q(is_active=True) | Q(id__in=existing_product_ids)).order_by('name')
    profile = CompanyProfile.get_settings()

    def _serialize_existing_items():
        return [
            {
                'product_id': str(it.product_id),
                'quantity': str(int(it.quantity) if it.quantity == int(it.quantity) else it.quantity),
                'unit_cost': str(it.unit_cost or '0.00'),
                'batch_number': it.batch_number or '',
                'expiry_date': it.expiry_date.strftime('%Y-%m-%d') if it.expiry_date else '',
            }
            for it in memo.items.all()
        ]

    if request.method == 'POST':
        warehouse_id = request.POST.get('warehouse')
        statement = (request.POST.get('statement') or '').strip()
        notes = (request.POST.get('notes') or '').strip()
        reason = (request.POST.get('edit_reason') or '').strip()

        product_ids = request.POST.getlist('product_id[]')
        quantities = request.POST.getlist('quantity[]')
        unit_costs = request.POST.getlist('unit_cost[]')
        batches = request.POST.getlist('batch_number[]')
        expiries = request.POST.getlist('expiry_date[]')

        def _render_edit_error(err_text, status_code=400):
            messages.error(request, err_text)
            sub_items = []
            for idx, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                sub_items.append({
                    'product_id': p_id,
                    'quantity': quantities[idx] if idx < len(quantities) else '1',
                    'unit_cost': unit_costs[idx] if idx < len(unit_costs) else '0',
                    'batch_number': batches[idx] if idx < len(batches) else '',
                    'expiry_date': expiries[idx] if idx < len(expiries) else '',
                })
            return render(
                request,
                'inventory/memo_create.html',
                {
                    'is_edit': True,
                    'memo': memo,
                    'memo_type': memo.memo_type,
                    'warehouses': scoped_warehouses,
                    'products': products,
                    'profile': profile,
                    'form_data': {
                        'warehouse': warehouse_id,
                        'statement': statement,
                        'notes': notes,
                        'edit_reason': reason,
                    },
                    'submitted_items': sub_items or _serialize_existing_items(),
                },
                status=status_code,
            )

        parsed_wh_id = parse_single_int(request.POST, 'warehouse')
        if not parsed_wh_id:
            return _render_edit_error("يرجى اختيار المخزن.")

        warehouse = Warehouse.objects.filter(id=parsed_wh_id).first()
        if not warehouse:
            return _render_edit_error("المخزن المحدد غير موجود.")
        if not can_user_access_object(request.user, warehouse, 'operate'):
            return render_forbidden_response(request, "غير مصرح لك بإجراء حركة على هذا المخزن.")

        items_data = []
        try:
            for i, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                qty_val = quantities[i] if i < len(quantities) else ''
                cost_val = unit_costs[i] if i < len(unit_costs) else ''
                batch_val = batches[i] if i < len(batches) else ''
                expiry_val = expiries[i] if i < len(expiries) else None

                qty_dec = parse_positive_integer_quantity(qty_val)
                cost_dec = None
                if cost_val not in (None, ''):
                    try:
                        cost_dec = Decimal(str(cost_val))
                    except Exception:
                        cost_dec = Decimal('0.00')

                items_data.append({
                    'product': int(p_id),
                    'quantity': qty_dec,
                    'unit_cost': cost_dec,
                    'batch_number': batch_val,
                    'expiry_date': expiry_val or None,
                })
        except (ValidationError, ValueError, TypeError) as e:
            return _render_edit_error(str(e.message if hasattr(e, 'message') else e))

        if not items_data:
            return _render_edit_error("يرجى إضافة صنف واحد على الأقل.")

        try:
            InventoryMemoService.update_memo(
                memo,
                warehouse=warehouse,
                statement=statement,
                items_data=items_data,
                notes=notes,
                user=request.user,
                reason=reason,
                enforce_profile_batch=True,
                request=request,
            )
            messages.success(request, f"تم تعديل الإذن المخزني {memo.memo_number} وتسوية الأرصدة المخزنية بنجاح.")
            return redirect('inventory_memo_detail', pk=memo.pk)
        except ValidationError as e:
            err_msg = e.messages[0] if getattr(e, 'messages', None) else str(e)
            return _render_edit_error(err_msg)

    context = {
        'is_edit': True,
        'memo': memo,
        'memo_type': memo.memo_type,
        'warehouses': scoped_warehouses,
        'products': products,
        'profile': profile,
        'form_data': {
            'warehouse': str(memo.warehouse_id),
            'statement': memo.statement,
            'notes': memo.notes,
            'edit_reason': '',
        },
        'submitted_items': _serialize_existing_items(),
    }
    return render(request, 'inventory/memo_create.html', context)


@require_permission('inventory:memos/reverse')
def inventory_memo_reverse(request, pk):
    """POST-only endpoint to reverse and cancel a standalone MANUAL InventoryMemo."""
    if request.method != 'POST':
        return JsonResponse({'error': 'يجب استخدام POST لتنفيذ عكس الإذن المخزني.'}, status=405)

    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    memo = (
        InventoryMemo.objects.select_related(
            'warehouse',
            'sales_order', 'sales_return_order', 'purchase_order', 'purchase_return_order',
        )
        .prefetch_related('outward_transfer_requests', 'inward_transfer_requests')
        .filter(pk=pk)
        .first()
    )
    if memo is None:
        if is_super:
            from django.http import Http404
            raise Http404("الإذن المخزني غير موجود.")
        return render_forbidden_response(request, "لا يمكنك عكس هذا الإذن المخزني خارج نطاق صلاحياتك.")
    if not can_user_access_object(request.user, memo, 'manage'):
        return render_forbidden_response(request, "لا يمكنك عكس هذا الإذن المخزني خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    reason = (request.POST.get('reason') or '').strip()
    try:
        InventoryMemoService.reverse_memo(memo, request.user, reason=reason, request=request)
        messages.success(request, f"تم عكس وإلغاء الإذن المخزني {memo.memo_number} وإعادة تسوية أرصدة المخزون بنجاح.")
    except ValidationError as e:
        err_msg = e.messages[0] if getattr(e, 'messages', None) else str(e)
        messages.error(request, err_msg)

    from master_data.url_utils import safe_redirect_url
    next_url = request.POST.get('next') or request.META.get('HTTP_REFERER')
    return redirect(safe_redirect_url(request, next_url, 'inventory_memo_detail', {'pk': memo.pk}))


@require_permission('inventory:memos/delete')
def inventory_memo_delete(request, pk):
    """POST-only endpoint to delete a standalone MANUAL InventoryMemo after reversing its stock impact."""
    if request.method != 'POST':
        return JsonResponse({'error': 'يجب استخدام POST لتنفيذ حذف الإذن المخزني.'}, status=405)

    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    memo = (
        InventoryMemo.objects.select_related(
            'warehouse',
            'sales_order', 'sales_return_order', 'purchase_order', 'purchase_return_order',
        )
        .prefetch_related('outward_transfer_requests', 'inward_transfer_requests')
        .filter(pk=pk)
        .first()
    )
    if memo is None:
        if is_super:
            from django.http import Http404
            raise Http404("الإذن المخزني غير موجود.")
        return render_forbidden_response(request, "لا يمكنك حذف هذا الإذن المخزني خارج نطاق صلاحياتك.")
    if not can_user_access_object(request.user, memo, 'manage'):
        return render_forbidden_response(request, "لا يمكنك حذف هذا الإذن المخزني خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    memo_num = memo.memo_number
    reason = (request.POST.get('reason') or '').strip()
    try:
        InventoryMemoService.delete_memo(memo, request.user, reason=reason, request=request)
        messages.success(request, f"تم حذف الإذن المخزني اليدوي {memo_num} وعكس أثره المخزني بنجاح.")
        return redirect('inventory_memos_list')
    except ValidationError as e:
        err_msg = e.messages[0] if getattr(e, 'messages', None) else str(e)
        messages.error(request, err_msg)
        return redirect('inventory_memo_detail', pk=memo.pk)


# ==============================================================================
# PRODUCT TRANSFERS BETWEEN WAREHOUSES IN THE SAME MAIN AREA
# ==============================================================================

@require_permission('inventory:transfers/list')
def product_transfers_list(request):
    """
    List of product transfer requests scoped by user role and main area.
    Integrated into existing inventory/warehouse navigation.
    """
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import parse_multi_str
    status_labels = dict(ProductTransferRequest.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in status_labels]
    status_filter = selected_statuses[0] if len(selected_statuses) == 1 else ('all' if not selected_statuses else '')
    search = request.GET.get('search', '').strip()
    parsed_from, parsed_to, active_preset, date_from, date_to = resolve_date_range(request, default_preset='all_time')

    qs = ProductTransferRequest.objects.select_related(
        'requesting_user', 'destination_warehouse', 'destination_warehouse__assigned_user',
        'source_warehouse', 'source_warehouse__assigned_user', 'approved_by', 'executed_by'
    ).prefetch_related('items__product').order_by('-created_at')

    qs = get_scoped_queryset(qs, request.user, 'producttransferrequest')

    active_filters = []
    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
        for st in selected_statuses:
            active_filters.append({'label': 'الحالة', 'value': status_labels.get(st, st), 'param': 'status', 'remove_value': st})

    if parsed_from:
        qs = qs.filter(created_at__date__gte=parsed_from)
        active_filters.append({'label': 'من تاريخ', 'value': date_from, 'param': 'date_from'})
    if parsed_to:
        qs = qs.filter(created_at__date__lte=parsed_to)
        active_filters.append({'label': 'إلى تاريخ', 'value': date_to, 'param': 'date_to'})

    if search:
        qs = filter_by_arabic_search(
            qs, search,
            ['reference_number', 'requesting_user__username', 'requesting_user__first_name', 'requesting_user__last_name', 'destination_warehouse__name', 'source_warehouse__name']
        )
        active_filters.append({'label': 'بحث', 'value': search, 'param': 'search'})

    paginator, page_obj = paginate_queryset(request, qs, default_per_page=25, max_per_page=100)

    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    can_approve = is_super or has_perm_or_admin(request.user, 'inventory:transfers/approve')

    status_options = [{'value': k, 'label': v} for k, v in ProductTransferRequest.STATUS_CHOICES]
    selected_status_items = [o for o in status_options if o['value'] in selected_statuses]

    context = {
        'transfers': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'current_status': status_filter,
        'status_options': status_options,
        'selected_statuses': selected_statuses,
        'selected_status_items': selected_status_items,
        'active_preset': active_preset,
        'selected_date_from': date_from,
        'selected_date_to': date_to,
        'date_from': date_from,
        'date_to': date_to,
        'search_query': search,
        'active_filters': active_filters,
        'active_filters_count': len(active_filters),
        'total_count': paginator.count,
        'can_approve': can_approve,
    }
    return render(request, 'inventory/product_transfers_list.html', context)


@require_permission('inventory:transfers/export')
def product_transfers_export(request):
    """Export filtered and scoped product transfer requests to Excel."""
    from master_data.date_filter_utils import resolve_date_range
    from master_data.filter_utils import parse_multi_str
    valid_statuses = dict(ProductTransferRequest.STATUS_CHOICES)
    selected_statuses = [s for s in parse_multi_str(request.GET, 'status') if s in valid_statuses]
    search = request.GET.get('search', '').strip()
    parsed_from, parsed_to, _, _, _ = resolve_date_range(request, default_preset='all_time')

    qs = ProductTransferRequest.objects.select_related(
        'requesting_user', 'destination_warehouse', 'source_warehouse', 'approved_by', 'executed_by'
    ).order_by('-created_at')
    qs = get_scoped_queryset(qs, request.user, 'producttransferrequest')

    if selected_statuses:
        qs = qs.filter(status__in=selected_statuses)
    if parsed_from:
        qs = qs.filter(created_at__date__gte=parsed_from)
    if parsed_to:
        qs = qs.filter(created_at__date__lte=parsed_to)
    if search:
        qs = filter_by_arabic_search(
            qs, search,
            ['reference_number', 'requesting_user__username', 'requesting_user__first_name', 'requesting_user__last_name', 'destination_warehouse__name', 'source_warehouse__name']
        )

    columns = [
        {'header': 'رقم الطلب', 'key': 'reference_number', 'width': 18, 'align': 'center'},
        {'header': 'من مخزن', 'key': lambda t: t.source_warehouse.name if t.source_warehouse else '', 'width': 24, 'align': 'right'},
        {'header': 'إلى مخزن', 'key': lambda t: t.destination_warehouse.name if t.destination_warehouse else '', 'width': 24, 'align': 'right'},
        {'header': 'مقدم الطلب', 'key': lambda t: (t.requesting_user.name or t.requesting_user.username) if t.requesting_user else '', 'width': 22, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda t: t.get_status_display(), 'width': 16, 'align': 'center'},
        {'header': 'تاريخ الإنشاء', 'key': lambda t: t.created_at.strftime('%Y-%m-%d %H:%M') if t.created_at else '', 'width': 20, 'align': 'center'},
    ]
    return export_to_excel_response(
        qs,
        columns,
        filename="product_transfers_export",
        sheet_title="التحويلات المخزنية",
        report_title="سجل طلبات التحويل المخزني",
        user=request.user,
    )


@require_permission('inventory:transfers/create')
def product_transfer_create(request):
    """
    Creates a new product transfer request from a warehouse in the same main area.
    If current user is a representative, their destination warehouse is resolved and locked on server.
    """
    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)

    # Resolve default destination warehouse for representative
    user_rep_wh = get_representative_warehouse(request.user) if is_representative(request.user) else None

    dest_warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse', scope_type='manage')
    dest_main_area = user_rep_wh.main_area if user_rep_wh else None

    # Available source warehouses (reps may request from Main or non-rep regional hubs in their main area, never peer rep custody warehouses)
    if user_rep_wh:
        all_active_whs = Warehouse.objects.filter(is_active=True, is_rep_warehouse=False).select_related('area', 'assigned_user')
        source_warehouses = [
            w for w in all_active_whs
            if w.id != user_rep_wh.id and (
                w.is_main or (w.main_area and dest_main_area and w.main_area.id == dest_main_area.id)
            )
        ]
    else:
        source_warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse', scope_type='manage')

    products = Product.objects.filter(is_active=True).order_by('name')

    def render_transfer_form_error(err_text):
        messages.error(request, err_text)
        sub_items = []
        for idx, p_id in enumerate(product_ids):
            if not p_id:
                continue
            sub_items.append({
                'product_id': p_id,
                'quantity': quantities[idx] if idx < len(quantities) else '1',
                'batch_number': batches[idx] if idx < len(batches) else '',
            })
        ctx = {
            'dest_warehouses': dest_warehouses,
            'user_rep_wh': user_rep_wh,
            'source_warehouses': source_warehouses,
            'products': products,
            'form_data': {
                'source_warehouse': source_wh_id,
                'destination_warehouse': dest_wh_id,
                'notes': notes,
            },
            'submitted_items': sub_items,
        }
        return render(request, 'inventory/product_transfer_create.html', ctx)

    if request.method == 'POST':
        source_wh_id = request.POST.get('source_warehouse')
        dest_wh_id = request.POST.get('destination_warehouse')
        notes = request.POST.get('notes', '').strip()

        # Parse submitted line items early so error recovery never fails with UnboundLocalError
        product_ids = request.POST.getlist('products[]')
        quantities = request.POST.getlist('quantities[]')
        batches = request.POST.getlist('batches[]') if 'batches[]' in request.POST else []

        # Resolve destination warehouse (lock rep's custody warehouse server-side)
        is_super_req = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
        if user_rep_wh and not is_super_req:
            destination_warehouse = user_rep_wh
        elif dest_wh_id:
            destination_warehouse = get_object_or_404(Warehouse, id=dest_wh_id)
        else:
            return render_transfer_form_error("يرجى اختيار مخزن الاستلام.")

        if not source_wh_id:
            return render_transfer_form_error("يرجى اختيار المخزن المحول منه.")

        source_warehouse = get_object_or_404(Warehouse, id=source_wh_id)

        items_data = []
        try:
            for i, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                qty_val = quantities[i] if i < len(quantities) else ''
                qty_dec = parse_positive_integer_quantity(qty_val)

                batch_val = batches[i] if i < len(batches) else ''
                items_data.append({
                    'product': int(p_id),
                    'quantity': qty_dec,
                    'batch_number': batch_val
                })
        except ValidationError as e:
            return render_transfer_form_error(str(e.message if hasattr(e, 'message') else e))

        if not items_data:
            return render_transfer_form_error("يرجى إضافة صنف واحد على الأقل.")

        try:
            transfer_req = ProductTransferService.create_request(
                requesting_user=request.user,
                destination_warehouse=destination_warehouse,
                source_warehouse=source_warehouse,
                items_data=items_data,
                notes=notes,
                request=request,
            )
            if request.FILES.getlist('attachments'):
                from master_data.media_service import store_attachments_from_request_safe
                store_attachments_from_request_safe(transfer_req, request)
            messages.success(request, f"تم تنفيذ التحويل المخزني بنجاح ({transfer_req.reference_number}) وتحديث أرصدة المخازن وأذونات الصرف والإضافة تلقائياً.")
            return redirect('product_transfer_detail', pk=transfer_req.pk)
        except ValidationError as e:
            return render_transfer_form_error(str(e.message if hasattr(e, 'message') else e))

    context = {
        'dest_warehouses': dest_warehouses,
        'user_rep_wh': user_rep_wh,
        'source_warehouses': source_warehouses,
        'products': products,
    }
    return render(request, 'inventory/product_transfer_create.html', context)


@login_required
@require_permission(['inventory:transfers/edit', 'inventory:transfers/create'])
def product_transfer_edit(request, pk):
    """
    Net-delta editing view for an existing inter-warehouse transfer.
    Reuses product_transfer_create.html in edit_mode.
    """
    transfer_req = get_object_or_404(
        ProductTransferRequest.objects.select_related('source_warehouse', 'destination_warehouse').prefetch_related('items__product'),
        pk=pk
    )
    if not can_user_access_object(request.user, transfer_req, 'edit'):
        return render_forbidden_response(request, "لا يمكنك تعديل هذا التحويل خارج نطاق صلاحيتك أو مخازنك المصرح بها.")
    if transfer_req.status in ('cancelled', 'rejected'):
        messages.error(request, "لا يمكن تعديل تحويل مخزني ملغى أو مرفوض.")
        return redirect('product_transfer_detail', pk=transfer_req.pk)

    is_super_req = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    user_rep_wh = None
    if is_representative(request.user) and not is_super_req:
        user_rep_wh = get_representative_warehouse(request.user)

    dest_warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse', scope_type='manage')
    if user_rep_wh:
        dest_main_area = user_rep_wh.main_area
        all_active_whs = Warehouse.objects.filter(is_active=True, is_rep_warehouse=False).select_related('assigned_user', 'area', 'area__parent')
        source_warehouses = [
            w for w in all_active_whs
            if w.id != user_rep_wh.id and (
                w.is_main or (w.main_area and dest_main_area and w.main_area.id == dest_main_area.id)
            )
        ]
    else:
        source_warehouses = get_scoped_queryset(Warehouse.objects.filter(is_active=True), request.user, 'warehouse', scope_type='manage')

    products = Product.objects.filter(is_active=True).order_by('name')

    existing_items = [
        {
            'product_id': str(it.product_id),
            'quantity': str(int(it.transferred_quantity or it.requested_quantity)),
            'batch_number': it.batch_number or '',
        }
        for it in transfer_req.items.all()
    ]

    if request.method == 'POST':
        source_wh_id = request.POST.get('source_warehouse')
        dest_wh_id = request.POST.get('destination_warehouse')
        notes = request.POST.get('notes', '').strip()
        product_ids = request.POST.getlist('products[]')
        quantities = request.POST.getlist('quantities[]')
        batches = request.POST.getlist('batches[]') if 'batches[]' in request.POST else []

        def render_edit_error(err_text):
            messages.error(request, err_text)
            sub_items = [
                {
                    'product_id': p_id,
                    'quantity': quantities[idx] if idx < len(quantities) else '1',
                    'batch_number': batches[idx] if idx < len(batches) else '',
                }
                for idx, p_id in enumerate(product_ids) if p_id
            ]
            return render(request, 'inventory/product_transfer_create.html', {
                'edit_mode': True,
                'transfer': transfer_req,
                'dest_warehouses': dest_warehouses,
                'user_rep_wh': user_rep_wh,
                'source_warehouses': source_warehouses,
                'products': products,
                'form_data': {
                    'source_warehouse': source_wh_id,
                    'destination_warehouse': dest_wh_id,
                    'notes': notes,
                },
                'submitted_items': sub_items,
            })

        if user_rep_wh and not is_super_req:
            destination_warehouse = user_rep_wh
        elif dest_wh_id:
            destination_warehouse = get_object_or_404(Warehouse, id=dest_wh_id)
        else:
            return render_edit_error("يرجى اختيار مخزن الاستلام.")

        if not source_wh_id:
            return render_edit_error("يرجى اختيار المخزن المحول منه.")
        source_warehouse = get_object_or_404(Warehouse, id=source_wh_id)

        items_data = []
        try:
            for i, p_id in enumerate(product_ids):
                if not p_id:
                    continue
                qty_val = quantities[i] if i < len(quantities) else ''
                qty_dec = parse_positive_integer_quantity(qty_val)
                batch_val = batches[i] if i < len(batches) else ''
                items_data.append({
                    'product': int(p_id),
                    'quantity': qty_dec,
                    'batch_number': batch_val,
                })
        except ValidationError as e:
            return render_edit_error(str(e.message if hasattr(e, 'message') else e))

        if not items_data:
            return render_edit_error("يرجى إضافة صنف واحد على الأقل.")

        try:
            ProductTransferService.update_transfer(
                transfer_request=transfer_req,
                user=request.user,
                source_warehouse=source_warehouse,
                destination_warehouse=destination_warehouse,
                items_data=items_data,
                notes=notes,
                request=request,
            )
            messages.success(request, f"تم تعديل التحويل المخزني {transfer_req.reference_number} وتسوية فروق الأرصدة بنجاح.")
            return redirect('product_transfer_detail', pk=transfer_req.pk)
        except ValidationError as e:
            return render_edit_error(str(e.message if hasattr(e, 'message') else e))

    return render(request, 'inventory/product_transfer_create.html', {
        'edit_mode': True,
        'transfer': transfer_req,
        'dest_warehouses': dest_warehouses,
        'user_rep_wh': user_rep_wh,
        'source_warehouses': source_warehouses,
        'products': products,
        'form_data': {
            'source_warehouse': str(transfer_req.source_warehouse_id),
            'destination_warehouse': str(transfer_req.destination_warehouse_id),
            'notes': transfer_req.notes or '',
        },
        'submitted_items': existing_items,
    })


@login_required
@require_permission('inventory:transfers/view')
def product_transfer_detail(request, pk):
    """
    Detail page for a product transfer showing executed status, items,
    linked inventory memos, edit/reversal controls, and unified timeline.
    """
    transfer_req = get_object_or_404(
        ProductTransferRequest.objects.select_related(
            'requesting_user', 'destination_warehouse', 'destination_warehouse__assigned_user',
            'source_warehouse', 'source_warehouse__assigned_user',
            'approved_by', 'executed_by', 'outward_memo', 'inward_memo'
        ).prefetch_related('items__product'),
        pk=pk
    )

    if not can_user_access_object(request.user, transfer_req, 'view'):
        return render_forbidden_response(request, "لا يمكنك عرض هذا الطلب خارج نطاق منطقتك الجغرافية أو صلاحيتك.")

    is_super = request.user.is_superuser or getattr(request.user, 'is_super_admin', False)
    has_approval_perm = is_super or has_perm_or_admin(request.user, 'inventory:transfers/approve')
    has_execute_perm = is_super or has_perm_or_admin(request.user, 'inventory:transfers/execute')
    has_edit_perm = is_super or has_perm_or_admin(request.user, ['inventory:transfers/edit', 'inventory:transfers/create'])
    has_cancel_perm = is_super or has_perm_or_admin(request.user, 'inventory:transfers/cancel')

    # Legacy pending/approved buttons only appear if historical unexecuted records exist
    can_approve = has_approval_perm and transfer_req.status == 'pending' and can_user_access_object(request.user, transfer_req, 'approve')
    can_reject = has_approval_perm and transfer_req.status in ['pending', 'approved'] and can_user_access_object(request.user, transfer_req, 'approve')
    can_execute = has_execute_perm and transfer_req.status == 'approved' and can_user_access_object(request.user, transfer_req, 'execute')

    can_edit = has_edit_perm and transfer_req.status not in ('cancelled', 'rejected') and can_user_access_object(request.user, transfer_req, 'edit')
    can_cancel = (
        (has_cancel_perm and can_user_access_object(request.user, transfer_req, 'cancel') and transfer_req.status in ('pending', 'approved', 'transferred'))
        or (transfer_req.requesting_user_id == request.user.id and transfer_req.status in ('pending', 'approved'))
    )

    timeline = build_transfer_timeline(transfer_req)

    context = {
        'transfer': transfer_req,
        'items': transfer_req.items.all(),
        'can_approve': can_approve,
        'can_reject': can_reject,
        'can_execute': can_execute,
        'can_edit': can_edit,
        'can_cancel': can_cancel,
        'timeline': timeline,
    }
    return render(request, 'inventory/product_transfer_detail.html', context)


@login_required
def product_transfer_action(request, pk, action):
    """
    Action endpoint to cancel/reverse (or handle legacy approve/reject/execute) an inter-warehouse transfer.
    Strictly enforced via permissions and DataScope.
    """
    if request.method != 'POST':
        messages.error(request, "طريقة الطلب غير صالحة. يجب استخدام POST لتنفيذ الإجراء.")
        return redirect('product_transfer_detail', pk=pk)

    transfer_req = get_object_or_404(ProductTransferRequest, pk=pk)
    is_ajax = request.headers.get('x-requested-with') == 'XMLHttpRequest' or 'application/json' in request.headers.get('accept', '')

    action_perm_map = {
        'approve': 'inventory:transfers/approve',
        'reject': 'inventory:transfers/approve',
        'execute': 'inventory:transfers/execute',
        'cancel': 'inventory:transfers/cancel',
        'reverse': 'inventory:transfers/cancel',
    }
    needed_perm = action_perm_map.get(action)
    if action == 'cancel' and transfer_req.requesting_user_id == request.user.id and transfer_req.status in ('pending', 'approved'):
        pass  # Creator allowed to cancel legacy pending/approved transfer
    elif needed_perm and not has_perm_or_admin(request.user, needed_perm):
        return render_forbidden_response(request, f"ليس لديك صلاحية لتنفيذ هذا الإجراء ({needed_perm})", perm_codename=needed_perm)

    scope_action = 'cancel' if action == 'reverse' else action
    if not can_user_access_object(request.user, transfer_req, scope_action):
        return render_forbidden_response(request, "لا يمكنك اتخاذ هذا الإجراء خارج نطاق صلاحيتك أو مخازنك المصرح بها.")

    try:
        if action == 'approve':
            notes = request.POST.get('approval_notes', '').strip()
            ProductTransferService.approve_request(transfer_req, request.user, notes=notes, request=request)
            msg = f"تم اعتماد طلب التحويل المخزني {transfer_req.reference_number} بنجاح."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': transfer_req.status})
            messages.success(request, msg)

        elif action == 'reject':
            reason = request.POST.get('rejection_reason', '').strip() or request.POST.get('reason', '').strip()
            if not reason:
                msg = "يرجى كتابة سبب رفض طلب التحويل."
                if is_ajax:
                    return JsonResponse({'success': False, 'message': msg}, status=400)
                messages.error(request, msg)
                return redirect('product_transfer_detail', pk=transfer_req.pk)
            ProductTransferService.reject_request(transfer_req, request.user, reason=reason, request=request)
            msg = f"تم رفض طلب التحويل المخزني {transfer_req.reference_number}."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': transfer_req.status})
            messages.error(request, msg)

        elif action in ('cancel', 'reverse'):
            reason = request.POST.get('cancellation_reason', '').strip() or request.POST.get('reason', '').strip()
            ProductTransferService.cancel_request(transfer_req, request.user, reason=reason, request=request)
            msg = f"تم إلغاء وعكس التحويل المخزني {transfer_req.reference_number} وإعادة الأرصدة بنجاح."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': transfer_req.status})
            messages.warning(request, msg)

        elif action == 'execute':
            ProductTransferService.execute_transfer(transfer_req, request.user, request=request)
            msg = f"تم تنفيذ التحويل المخزني {transfer_req.reference_number} بنجاح، وتم خصم وإضافة الكميات وتوليد أذونات المخازن المقابلة."
            if is_ajax:
                return JsonResponse({'success': True, 'message': msg, 'status': transfer_req.status})
            messages.success(request, msg)

        else:
            messages.error(request, "إجراء غير معروف.")

    except ValidationError as e:
        err_msg = str(e.message if hasattr(e, 'message') else e)
        if is_ajax:
            return JsonResponse({'success': False, 'message': err_msg}, status=400)
        messages.error(request, err_msg)

    return redirect('product_transfer_detail', pk=transfer_req.pk)


@require_permission([
    'inventory:stocks/view',
    'sales:orders/create',
    'sales:orders/edit',
    'inventory:transfers/create',
    'inventory:transfers/edit',
    'inventory:memos/manage',
    'inventory:memos/edit',
    'purchases:orders/create',
    'purchases:orders/edit',
])
def inventory_warehouse_stock_api(request):
    """
    Returns available product stock for a given warehouse.
    Enforces warehouse data-scope access check.
    Supports order-aware effective availability when editing a SalesOrder (`edit_sales_order_id`)
    or ProductTransferRequest (`edit_transfer_id`), strictly verifying object-level access (no IDOR).
    """
    warehouse_id = request.GET.get('warehouse_id') or request.GET.get('warehouse')
    if not warehouse_id or not str(warehouse_id).isdigit():
        return JsonResponse({'error': 'يرجى تحديد المخزن.'}, status=400)

    warehouse = get_object_or_404(Warehouse, id=int(warehouse_id))
    if not can_user_access_object(request.user, warehouse, 'view'):
        return JsonResponse({'error': 'غير مصرح لك بالوصول لبيانات هذا المخزن.'}, status=403)

    # Order-aware own allocated quantity (only when editing an authorized order in the same warehouse)
    own_qty_by_product = {}
    edit_so_id = request.GET.get('edit_sales_order_id')
    if edit_so_id and str(edit_so_id).isdigit():
        from sales.models import SalesOrder
        order = SalesOrder.objects.filter(pk=int(edit_so_id)).prefetch_related('items').first()
        if not order or not can_user_access_object(request.user, order, 'edit'):
            return JsonResponse({'error': 'غير مصرح لك بالوصول لبيانات أمر البيع المحدد.'}, status=403)
        if order.source_warehouse_id == warehouse.id and (
            order.memo_id is not None or order.status in ('preparing', 'delivered', 'invoiced')
        ):
            for it in order.items.all():
                own_qty_by_product[it.product_id] = own_qty_by_product.get(it.product_id, Decimal('0.00')) + it.quantity

    edit_tr_id = request.GET.get('edit_transfer_id')
    if edit_tr_id and str(edit_tr_id).isdigit():
        tr = ProductTransferRequest.objects.filter(pk=int(edit_tr_id)).prefetch_related('items').first()
        if not tr or not can_user_access_object(request.user, tr, 'edit'):
            return JsonResponse({'error': 'غير مصرح لك بالوصول لبيانات التحويل المخزني المحدد.'}, status=403)
        if tr.source_warehouse_id == warehouse.id and tr.status == 'transferred':
            for it in tr.items.all():
                q = it.transferred_quantity or it.requested_quantity or Decimal('0.00')
                own_qty_by_product[it.product_id] = own_qty_by_product.get(it.product_id, Decimal('0.00')) + q

    edit_memo_id = request.GET.get('edit_memo_id')
    if edit_memo_id and str(edit_memo_id).isdigit():
        memo_obj = InventoryMemo.objects.filter(pk=int(edit_memo_id)).prefetch_related('items').first()
        if not memo_obj or not can_user_access_object(request.user, memo_obj, 'manage'):
            return JsonResponse({'error': 'غير مصرح لك بالوصول لبيانات الإذن المخزني المحدد.'}, status=403)
        if memo_obj.warehouse_id == warehouse.id and memo_obj.status == 'applied' and memo_obj.memo_type == 'outward':
            for it in memo_obj.items.all():
                own_qty_by_product[it.product_id] = own_qty_by_product.get(it.product_id, Decimal('0.00')) + it.quantity

    stocks = InventoryStock.objects.filter(warehouse=warehouse).select_related('product')
    stocks_map = {s.product_id: s for s in stocks}

    products = Product.objects.filter(is_active=True).order_by('name')
    results = []
    for p in products:
        st = stocks_map.get(p.id)
        qty_on_hand = st.qty_on_hand if st else Decimal('0.00')
        qty_reserved = st.qty_reserved if st else Decimal('0.00')
        qty_available = max(Decimal('0.00'), qty_on_hand - qty_reserved)
        own_order_qty = own_qty_by_product.get(p.id, Decimal('0.00'))
        effective_available = qty_available + own_order_qty
        results.append({
            'id': p.id,
            'name': p.name,
            'sku': p.sku_code,
            'price': str(p.retail_price or '0.00'),
            'cost': str(st.product_cost if st and st.product_cost else (p.default_purchase_cost or '0.00')),
            'qty_on_hand': float(qty_on_hand),
            'qty_reserved': float(qty_reserved),
            'qty_available': float(qty_available),
            'own_order_qty': float(own_order_qty),
            'effective_available': float(effective_available),
        })

    return JsonResponse({
        'warehouse_id': warehouse.id,
        'warehouse_name': warehouse.name,
        'count': len(results),
        'products': results
    })
