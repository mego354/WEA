"""
Unified, strictly-scoped Smart Search Suggestions API for all ERP list views.
"""

from django.contrib.auth.decorators import login_required
from django.http import JsonResponse

from accounts.permissions import has_perm_or_admin, get_scoped_queryset
from master_data.search_utils import filter_by_arabic_search, parse_search_limit


@login_required
def list_suggestions_api(request):
    """
    GET /api/list-suggestions/?module=<module>&q=<query>&limit=10
    Returns strictly scoped, permission-checked suggestions for list view search bars.
    """
    module = (request.GET.get('module') or '').strip().lower()
    q = (request.GET.get('q') or '').strip()
    limit = parse_search_limit(request, default=10, maximum=15)

    if not module or not q:
        return JsonResponse({'results': [], 'count': 0})

    results = []

    if module == 'sales_orders':
        if not has_perm_or_admin(request.user, 'sales:orders/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from sales.models import SalesOrder
        qs = get_scoped_queryset(
            SalesOrder.objects.select_related('customer').order_by('-id'),
            request.user,
            'salesorder',
        )
        qs = filter_by_arabic_search(qs, ['order_number', 'customer__name'], q, raw_fields=['order_number'], numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': obj.order_number,
                'label': f"{obj.order_number} — {obj.customer.name}",
                'subtext': f"{obj.order_date} | {obj.grand_total:,.2f} ج.م",
            })

    elif module == 'sales_returns':
        if not has_perm_or_admin(request.user, 'sales:returns/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from sales.models import SalesReturnOrder
        qs = get_scoped_queryset(
            SalesReturnOrder.objects.select_related('customer').order_by('-id'),
            request.user,
            'salesreturnorder',
        )
        qs = filter_by_arabic_search(qs, ['order_number', 'customer__name'], q, raw_fields=['order_number'], numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': obj.order_number,
                'label': f"{obj.order_number} — {obj.customer.name}",
                'subtext': f"{obj.order_date} | {obj.grand_total:,.2f} ج.م",
            })

    elif module == 'collections':
        if not has_perm_or_admin(request.user, 'sales:collections/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from sales.models import Collection
        qs = get_scoped_queryset(
            Collection.objects.select_related('customer', 'vault').order_by('-id'),
            request.user,
            'collection',
        )
        qs = filter_by_arabic_search(qs, ['customer__name', 'notes'], q, numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': str(obj.serial_num),
                'label': f"#{obj.serial_num} — {obj.customer.name}",
                'subtext': f"{obj.amount:,.2f} ج.م | {obj.vault.name}",
            })

    elif module in ('contacts', 'customers'):
        if not has_perm_or_admin(request.user, 'contacts:contacts/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from contacts.models import Contact
        qs = get_scoped_queryset(
            Contact.objects.select_related('area', 'brick').order_by('name'),
            request.user,
            'contact',
        )
        if module == 'customers':
            qs = qs.filter(is_customer=True)
        qs = filter_by_arabic_search(qs, ['name', 'code', 'mobile', 'phone'], q, raw_fields=['code', 'mobile', 'phone'], numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': obj.name,
                'label': obj.name,
                'subtext': " | ".join(p for p in [obj.code, obj.mobile, obj.area.name if obj.area else ''] if p),
            })

    elif module == 'purchase_orders':
        if not has_perm_or_admin(request.user, 'purchases:orders/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from purchases.models import PurchaseOrder
        qs = get_scoped_queryset(
            PurchaseOrder.objects.select_related('supplier').order_by('-id'),
            request.user,
            'purchaseorder',
        )
        qs = filter_by_arabic_search(qs, ['order_number', 'supplier__name'], q, raw_fields=['order_number'], numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': obj.order_number,
                'label': f"{obj.order_number} — {obj.supplier.name}",
                'subtext': f"{obj.order_date} | {obj.grand_total:,.2f} ج.م",
            })

    elif module == 'purchase_returns':
        if not has_perm_or_admin(request.user, 'purchases:returns/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from purchases.models import PurchaseReturnOrder
        qs = get_scoped_queryset(
            PurchaseReturnOrder.objects.select_related('supplier').order_by('-id'),
            request.user,
            'purchasereturnorder',
        )
        qs = filter_by_arabic_search(qs, ['order_number', 'supplier__name'], q, raw_fields=['order_number'], numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': obj.order_number,
                'label': f"{obj.order_number} — {obj.supplier.name}",
                'subtext': f"{obj.order_date} | {obj.grand_total:,.2f} ج.م",
            })

    elif module == 'products':
        if not has_perm_or_admin(request.user, 'catalog:products/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from catalog.models import Product
        qs = filter_by_arabic_search(
            Product.objects.select_related('category').order_by('name'),
            ['name', 'sku_code', 'barcode'],
            q,
            raw_fields=['sku_code', 'barcode'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.name,
                'label': f"{obj.name} ({obj.sku_code})",
                'subtext': f"{obj.category.name if obj.category else ''} | {obj.retail_price:,.2f} ج.م",
            })

    elif module == 'inventory_stocks':
        if not has_perm_or_admin(request.user, 'inventory:stocks/view'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from inventory.models import InventoryStock
        qs = get_scoped_queryset(
            InventoryStock.objects.select_related('product', 'warehouse').order_by('product__name'),
            request.user,
            'inventorystock',
        )
        qs = filter_by_arabic_search(qs, ['product__name', 'product__sku_code', 'warehouse__name'], q, raw_fields=['product__sku_code'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.product.name,
                'label': f"{obj.product.name} ({obj.product.sku_code})",
                'subtext': f"{obj.warehouse.name} | متاح: {int(obj.qty_available)}",
            })

    elif module == 'inventory_memos':
        if not has_perm_or_admin(request.user, 'inventory:memos/manage'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from inventory.models import InventoryMemo
        qs = get_scoped_queryset(
            InventoryMemo.objects.select_related('warehouse').order_by('-id'),
            request.user,
            'inventorymemo',
        )
        qs = filter_by_arabic_search(qs, ['memo_number', 'statement', 'warehouse__name'], q, raw_fields=['memo_number'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.memo_number,
                'label': f"{obj.memo_number} — {obj.warehouse.name}",
                'subtext': obj.statement[:50],
            })

    elif module == 'product_transfers':
        if not has_perm_or_admin(request.user, 'inventory:transfers/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from inventory.models import ProductTransferRequest
        qs = get_scoped_queryset(
            ProductTransferRequest.objects.select_related('source_warehouse', 'destination_warehouse').order_by('-id'),
            request.user,
            'producttransferrequest',
        )
        qs = filter_by_arabic_search(qs, ['reference_number', 'source_warehouse__name', 'destination_warehouse__name'], q, raw_fields=['reference_number'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.reference_number,
                'label': obj.reference_number,
                'subtext': f"{obj.source_warehouse.name} → {obj.destination_warehouse.name}",
            })

    elif module == 'warehouses':
        if not has_perm_or_admin(request.user, ['inventory:warehouses/manage', 'inventory:stocks/view']):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from inventory.models import Warehouse
        qs = get_scoped_queryset(Warehouse.objects.select_related('area').order_by('name'), request.user, 'warehouse')
        qs = filter_by_arabic_search(qs, ['name', 'code'], q, raw_fields=['code'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.name,
                'label': f"{obj.name} ({obj.code})",
                'subtext': obj.area.name if obj.area else '',
            })

    elif module == 'vaults':
        if not has_perm_or_admin(request.user, 'treasury:vaults/view'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from treasury.models import Vault
        qs = get_scoped_queryset(Vault.objects.select_related('assigned_user').order_by('name'), request.user, 'vault')
        qs = filter_by_arabic_search(qs, ['name'], q, numeric_id_field='serial_num')
        for obj in qs[:limit]:
            bal = obj.current_balance or 0
            results.append({
                'value': obj.name,
                'label': obj.name,
                'subtext': f"{bal:,.2f} ج.م عجز" if bal < 0 else f"{bal:,.2f} ج.م",
            })

    elif module == 'visits':
        if not has_perm_or_admin(request.user, 'activities:visits/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from activities.models import Visit
        qs = get_scoped_queryset(Visit.objects.select_related('contact', 'owner').order_by('-id'), request.user, 'visit')
        qs = filter_by_arabic_search(qs, ['contact__name', 'contact__code', 'owner__name'], q, raw_fields=['contact__code'], numeric_id_field='serial_num')
        for obj in qs[:limit]:
            results.append({
                'value': obj.contact.name,
                'label': f"#{obj.serial_num} — {obj.contact.name}",
                'subtext': f"{obj.date} | {obj.owner.name or obj.owner.username}",
            })

    elif module == 'agreements':
        if not has_perm_or_admin(request.user, 'activities:agreements/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from activities.models import Agreement
        qs = get_scoped_queryset(
            Agreement.objects.select_related('customer', 'position').prefetch_related('related_contacts').order_by('-id'),
            request.user, 'agreement',
        )
        qs = filter_by_arabic_search(
            qs,
            ['title', 'customer__name', 'customer__code', 'related_contacts__name', 'related_contacts__code'],
            q,
            raw_fields=['customer__code', 'related_contacts__code'],
            numeric_id_field='serial_num',
        ).distinct()
        for obj in qs[:limit]:
            contacts = obj.all_contacts
            cust_label = contacts[0].name if contacts else '—'
            if len(contacts) > 1:
                cust_label = f"{cust_label} (+{len(contacts) - 1})"
            results.append({
                'value': obj.title,
                'label': f"#{obj.serial_num} — {obj.title}",
                'subtext': f"{cust_label} | {obj.amount:,.2f} ج.م",
            })

    elif module == 'users':
        if not has_perm_or_admin(request.user, 'users:users/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from accounts.models import User
        qs = get_scoped_queryset(User.objects.select_related('role').order_by('name'), request.user, 'user')
        qs = filter_by_arabic_search(qs, ['name', 'username', 'email', 'code'], q, raw_fields=['username', 'code'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.name or obj.username,
                'label': f"{obj.name or obj.username} (@{obj.username})",
                'subtext': obj.role.display_name if obj.role else '',
            })

    elif module == 'vendor_payments':
        if not has_perm_or_admin(request.user, 'treasury:payments/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from treasury.models import VendorPayment
        model_cls = VendorPayment
        m_key = 'vendorpayment'
        qs = get_scoped_queryset(
            model_cls.objects.select_related('supplier', 'debit_transaction').order_by('-id'),
            request.user,
            m_key,
        )
        q_clean = q.lstrip('#').strip() if q.startswith('#') and q.lstrip('#').strip().isdigit() else q
        qs = filter_by_arabic_search(
            qs,
            ['supplier__name', 'debit_transaction__serial', 'reference_number', 'notes'],
            q_clean,
            numeric_id_field='serial_num',
        )
        is_numeric_q = q_clean.isdigit()
        for obj in qs[:limit]:
            tx_serial = obj.debit_transaction.serial if obj.debit_transaction_id else None
            tx_tag = f" (قيد #{tx_serial})" if tx_serial else ""
            if is_numeric_q and tx_serial and q_clean in str(tx_serial):
                val = str(tx_serial)
            elif is_numeric_q:
                val = str(obj.serial_num)
            else:
                val = obj.supplier.name
            results.append({
                'value': val,
                'label': f"#{obj.serial_num}{tx_tag} — {obj.supplier.name}",
                'subtext': f"{obj.amount:,.2f} ج.م",
            })

    elif module == 'vendor_transactions':
        if not has_perm_or_admin(request.user, 'treasury:vendors/transactions'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from treasury.models import VendorTransaction
        qs = get_scoped_queryset(
            VendorTransaction.objects.select_related('account__supplier').order_by('-serial'),
            request.user,
            'vendortransaction',
        )
        qs = filter_by_arabic_search(qs, ['description', 'account__supplier__name'], q, numeric_id_field='serial')
        for obj in qs[:limit]:
            results.append({
                'value': obj.account.supplier.name,
                'label': f"#{obj.serial} — {obj.account.supplier.name}",
                'subtext': obj.description or '',
            })

    elif module == 'categories':
        if not has_perm_or_admin(request.user, 'catalog:categories/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from catalog.models import ProductCategory
        qs = ProductCategory.objects.order_by('name')
        qs = filter_by_arabic_search(qs, ['name', 'code', 'description'], q, raw_fields=['code'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.name,
                'label': f"{obj.name} ({obj.code})",
                'subtext': obj.description or '',
            })

    elif module == 'roles':
        if not (request.user.is_superuser or getattr(request.user, 'is_super_admin', False)):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from accounts.models import Role
        qs = Role.objects.order_by('display_name')
        qs = filter_by_arabic_search(qs, ['display_name', 'name'], q, raw_fields=['name'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.display_name,
                'label': f"{obj.display_name} ({obj.name})",
                'subtext': 'مفعل' if obj.is_active else 'معطل',
            })

    elif module == 'audit_logs':
        if not has_perm_or_admin(request.user, 'settings:auditLogs/view'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from django.db.models import Q
        from accounts.models import SecurityAuditLog
        qs = SecurityAuditLog.objects.select_related('actor').order_by('-created_at').filter(
            Q(description__icontains=q) | Q(record_name__icontains=q) | Q(actor__name__icontains=q) | Q(actor__username__icontains=q)
        )
        for obj in qs[:limit]:
            actor_name = (obj.actor.name or obj.actor.username) if obj.actor else 'النظام'
            results.append({
                'value': obj.record_name or actor_name,
                'label': f"{obj.get_action_type_display()} — {actor_name}",
                'subtext': (obj.description or '')[:60],
            })

    elif module == 'finance_expenses':
        if not has_perm_or_admin(request.user, 'accounting:expenses/list'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from accounting.models import ExpenseVoucher
        qs = get_scoped_queryset(
            ExpenseVoucher.objects.select_related('expense_type', 'responsible_user', 'supplier', 'customer').order_by('-expense_date', '-id'),
            request.user, 'expensevoucher', 'view',
        )
        qs = filter_by_arabic_search(
            qs,
            ['voucher_number', 'description', 'reference_number', 'expense_type__name', 'responsible_user__name', 'supplier__name', 'customer__name'],
            q, raw_fields=['voucher_number', 'reference_number'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.voucher_number,
                'label': f"{obj.voucher_number} — {obj.expense_type.name}",
                'subtext': f"{obj.amount:,.2f} ج.م | {(obj.description or '')[:45]}",
            })

    elif module == 'finance_dashboard':
        if not has_perm_or_admin(request.user, 'accounting:dashboard/view'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        if has_perm_or_admin(request.user, 'accounting:expenses/list'):
            from accounting.models import ExpenseVoucher
            exp_qs = get_scoped_queryset(
                ExpenseVoucher.objects.select_related('expense_type').order_by('-expense_date', '-id'),
                request.user, 'expensevoucher', 'view',
            )
            exp_qs = filter_by_arabic_search(exp_qs, ['voucher_number', 'description', 'expense_type__name'], q, raw_fields=['voucher_number'])
            for obj in exp_qs[:5]:
                results.append({
                    'value': obj.voucher_number,
                    'label': f"مصروف {obj.voucher_number} — {obj.expense_type.name}",
                    'subtext': f"{obj.amount:,.2f} ج.م",
                })
        if has_perm_or_admin(request.user, 'sales:collections/list') and len(results) < limit:
            from sales.models import Collection
            col_qs = get_scoped_queryset(
                Collection.objects.select_related('customer').order_by('-collection_date', '-id'),
                request.user, 'collection', 'view',
            )
            col_qs = filter_by_arabic_search(col_qs, ['customer__name', 'notes'], q, numeric_id_field='serial_num')
            for obj in col_qs[:limit - len(results)]:
                results.append({
                    'value': obj.customer.name,
                    'label': f"تحصيل #{obj.serial_num} — {obj.customer.name}",
                    'subtext': f"{obj.amount:,.2f} ج.م",
                })

    elif module in ('hr_employees', 'hr_attendance', 'hr_targets'):
        perm_needed = {
            'hr_employees': 'hr:employees/list',
            'hr_attendance': ['hr:attendance/list', 'hr:attendance/checkin'],
            'hr_targets': 'hr:targets/view',
        }[module]
        if not has_perm_or_admin(request.user, perm_needed):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.models import Employee
        qs = get_scoped_queryset(
            Employee.objects.select_related('department', 'assigned_branch').order_by('full_name'),
            request.user, 'employee', 'view',
        )
        qs = filter_by_arabic_search(
            qs,
            ['full_name', 'full_name_en', 'employee_code', 'mobile', 'department__name'],
            q, raw_fields=['employee_code', 'mobile'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.full_name,
                'label': f"{obj.full_name} ({obj.employee_code})",
                'subtext': f"{obj.department.name if obj.department else ''} | {obj.assigned_branch.name if obj.assigned_branch else ''}",
            })

    elif module == 'hr_leaves':
        if not has_perm_or_admin(request.user, ['hr:leaves/list', 'hr:self_service/view']):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.models import LeaveRequest
        qs = get_scoped_queryset(
            LeaveRequest.objects.select_related('employee', 'leave_type').order_by('-created_at'),
            request.user, 'leaverequest', 'view',
        )
        qs = filter_by_arabic_search(
            qs, ['request_number', 'employee__full_name', 'leave_type__name', 'reason'],
            q, raw_fields=['request_number'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.employee.full_name,
                'label': f"{obj.request_number} — {obj.employee.full_name}",
                'subtext': f"{obj.leave_type.name} | {obj.start_date} ← {obj.end_date}",
            })

    elif module == 'hr_payroll':
        if not has_perm_or_admin(request.user, 'hr:payroll/view'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.models import PayrollRun
        qs = get_scoped_queryset(PayrollRun.objects.order_by('-year', '-month'), request.user, 'payrollrun', 'view')
        qs = filter_by_arabic_search(qs, ['run_code', 'notes'], q, raw_fields=['run_code'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.run_code,
                'label': f"{obj.run_code} ({obj.year}/{obj.month:02d})",
                'subtext': f"{obj.get_status_display()} | صافي: {obj.total_net:,.2f} ج.م",
            })

    elif module == 'hr_advances':
        if not has_perm_or_admin(request.user, ['hr:advances/list', 'hr:self_service/view']):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.models import EmployeeAdvance
        qs = get_scoped_queryset(
            EmployeeAdvance.objects.select_related('employee').order_by('-created_at'),
            request.user, 'employeeadvance', 'view',
        )
        qs = filter_by_arabic_search(
            qs, ['advance_number', 'employee__full_name', 'reason'],
            q, raw_fields=['advance_number'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.employee.full_name,
                'label': f"{obj.advance_number} — {obj.employee.full_name}",
                'subtext': f"{obj.amount:,.2f} ج.م | {obj.get_status_display()}",
            })

    elif module == 'hr_adjustments':
        if not has_perm_or_admin(request.user, ['hr:adjustments/list', 'hr:self_service/view']):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.models import EmployeeAdjustment
        qs = get_scoped_queryset(
            EmployeeAdjustment.objects.select_related('employee').order_by('-effective_date', '-id'),
            request.user, 'employeeadjustment', 'view',
        )
        qs = filter_by_arabic_search(
            qs, ['adjustment_number', 'employee__full_name', 'reason'],
            q, raw_fields=['adjustment_number'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.employee.full_name,
                'label': f"{obj.adjustment_number} — {obj.employee.full_name}",
                'subtext': f"{obj.get_adjustment_type_display()} | {obj.amount:,.2f} ج.م",
            })

    elif module == 'hr_company_lists':
        if not has_perm_or_admin(request.user, 'hr:company_lists/view'):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.policy_service import CompanyPolicyService
        qs = CompanyPolicyService.get_visible_items_queryset(request.user, include_archived=False)
        qs = filter_by_arabic_search(qs, ['code', 'title', 'category__title'], q, raw_fields=['code'])
        for obj in qs[:limit]:
            results.append({
                'value': obj.title,
                'label': f"{obj.code} — {obj.title}",
                'subtext': obj.category.title if obj.category else '',
            })

    elif module == 'hr_meetings':
        if not has_perm_or_admin(request.user, ['hr:meetings/list', 'hr:meetings/manage', 'hr:meetings/checkin']):
            return JsonResponse({'error': 'غير مصرح'}, status=403)
        from hr.models import Meeting
        qs = get_scoped_queryset(
            Meeting.objects.select_related('branch').order_by('-meeting_date', '-start_time'),
            request.user, 'meeting', 'view',
        )
        qs = filter_by_arabic_search(
            qs, ['meeting_number', 'title', 'location_name', 'branch__name'],
            q, raw_fields=['meeting_number'],
        )
        for obj in qs[:limit]:
            results.append({
                'value': obj.title,
                'label': f"{obj.meeting_number} — {obj.title}",
                'subtext': f"{obj.meeting_date} | {obj.branch.name if obj.branch else (obj.location_name or '-')}",
            })

    return JsonResponse({'results': results, 'count': len(results)})
