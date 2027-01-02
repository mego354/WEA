"""
Unified 7-Source Financial Dashboard Service for WEA Pharma ERP (`/finance/dashboard/`).

Strict Accounting Classification (Zero Double-Counting):
1. Actual Cash Inflows:
   - Customer Collections (`sales.Collection`, `is_reversed=False`)
   - Cash Repayments of Employee Advances (`treasury.VaultTransaction`, `reference_type='employee_advance_repayment'`)
2. Actual Cash Outflows:
   - Vendor Payments (`treasury.VendorPayment`, `is_reversed=False`)
   - Paid Operating Expenses (`accounting.ExpenseVoucher`, `status='posted'`, `payment_mode='paid_vault'`)
   - Actual Payroll Disbursements (`hr.PayrollDisbursement`, `is_reversed=False`)
   - Actual Vault-Disbursed Employee Advances (`hr.EmployeeAdvance`, `payout_mode='vault_disbursement'`, `disbursed_at` in range)
3. Non-Cash Accounting Movements (never mixed into cash flow):
   - Accrued Operating Expenses (`ExpenseVoucher`, `payment_mode='accrued'`, `status='posted'`)
   - Approved Payroll Accruals (`PayrollRun`, `status in ('approved', 'partially_paid', 'paid')`)
   - Customer Account non-collection movements (`CustomerTransaction` excluding `reason='collection'`)
   - Vendor Account non-payment movements (`VendorTransaction` excluding `reason='payment'`)
4. Contractual Indicators (never counted as collected revenue):
   - Agreements (`activities.Agreement`), separated by status
5. Outstanding Balances & Liabilities:
   - Customer Receivables (`CustomerAccount.current_balance`)
   - Vendor Payables (`VendorAccount.current_balance`)
   - Unpaid Approved Payroll Liabilities (`sum(net_salary - paid_amount)` on approved/partially_paid runs)
   - Outstanding Employee Advances (`sum(remaining_amount)` on active advances)

Every source is independently gated by its module RBAC permission + `ScopeResolutionService`.
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.paginator import Paginator
from django.db.models import Count, DecimalField, ExpressionWrapper, F, Q, Sum, Value
from django.db.models.functions import Coalesce, TruncDate
from django.utils import timezone

from accounts.permissions import get_scoped_queryset, has_perm_or_admin
from accounts.scope_service import ScopeResolutionService
from accounting.models import ExpenseVoucher
from activities.models import Agreement
from hr.models import EmployeeAdjustment, EmployeeAdvance, PayrollDisbursement, PayrollEntry, PayrollRun
from master_data.date_filter_utils import resolve_date_range
from master_data.filter_utils import build_contact_area_q, parse_multi_int
from sales.models import Collection, CustomerAccount, CustomerTransaction
from treasury.models import Vault, VaultTransaction, VendorAccount, VendorPayment, VendorTransaction

ZERO = Decimal('0.00')

SOURCE_DEFINITIONS = [
    ('collections', 'التحصيلات النقدية', 'sales:collections/list', 'cash_in'),
    ('vendor_payments', 'مدفوعات الموردين', 'treasury:payments/list', 'cash_out'),
    ('expenses', 'المصروفات', 'accounting:expenses/list', 'mixed'),
    ('agreements', 'الاتفاقيات التعاقدية', 'activities:agreements/list', 'contractual'),
    ('payrolls', 'المرتبات والسلف', 'hr:payroll/view', 'mixed'),
    ('customer_accounts', 'حسابات العملاء', 'sales:customers/accounting', 'non_cash'),
    ('vendor_accounts', 'حسابات الموردين', 'treasury:vendors/accounting', 'non_cash'),
    ('hr_adjustments', 'التعديلات الوظيفية', 'hr:adjustments/list', 'non_cash'),
]

SOURCE_MODULE_MAP = {
    'collections': 'sales',
    'vendor_payments': 'treasury',
    'expenses': 'accounting',
    'agreements': 'activities',
    'payrolls': 'hr',
    'customer_accounts': 'sales',
    'vendor_accounts': 'treasury',
    'hr_adjustments': 'hr',
}

EXPORT_TABLE_COLUMNS = [
    {'header': 'التاريخ', 'key': 'tx_date', 'col_code': 'tx_date', 'width': 13, 'pdf_weight': 1.1, 'required': True, 'align': 'center'},
    {'header': 'المصدر', 'key': 'source_label', 'col_code': 'source', 'width': 18, 'pdf_weight': 1.4, 'required': True, 'align': 'right'},
    {'header': 'التصنيف المحاسبي', 'key': 'category_label', 'col_code': 'category', 'width': 16, 'pdf_weight': 1.3, 'required': False, 'align': 'center'},
    {'header': 'المرجع', 'key': 'reference', 'col_code': 'reference', 'width': 16, 'pdf_weight': 1.2, 'required': False, 'align': 'center'},
    {'header': 'الطرف / البيان', 'key': 'counterparty', 'col_code': 'counterparty', 'width': 28, 'pdf_weight': 2.2, 'required': False, 'align': 'right'},
    {'header': 'المنطقة / الخط', 'key': 'location', 'col_code': 'location', 'width': 18, 'pdf_weight': 1.3, 'required': False, 'align': 'right'},
    {'header': 'المسؤول', 'key': 'responsible', 'col_code': 'responsible', 'width': 16, 'pdf_weight': 1.2, 'required': False, 'align': 'right'},
    {'header': 'الخزنة / الطريقة', 'key': 'vault_or_method', 'col_code': 'vault', 'width': 16, 'pdf_weight': 1.2, 'required': False, 'align': 'right'},
    {'header': 'الحالة', 'key': 'status_label', 'col_code': 'status', 'width': 14, 'pdf_weight': 1.0, 'required': False, 'align': 'center'},
    {'header': 'المبلغ (ج.م)', 'key': 'amount', 'col_code': 'amount', 'width': 15, 'pdf_weight': 1.2, 'required': True, 'align': 'center', 'format': 'money'},
]


def _parse_int_list(raw_list):
    out = []
    for item in raw_list:
        for part in str(item).split(','):
            part = part.strip()
            if part.isdigit():
                out.append(int(part))
    return out


class FinancialDashboardService:
    @classmethod
    def get_authorized_sources(cls, user):
        """Return list of source codes the user is individually permitted to inspect."""
        authorized = []
        for code, label, perm, _cat in SOURCE_DEFINITIONS:
            if code == 'payrolls':
                if has_perm_or_admin(user, 'hr:payroll/view') or has_perm_or_admin(user, 'hr:advances/list'):
                    authorized.append(code)
            elif has_perm_or_admin(user, perm):
                authorized.append(code)
        return authorized

    @classmethod
    def get_finance_geo_choices(cls, user, authorized_sources=None):
        """Return union of authorized governorate and brick QuerySets across financial modules."""
        from master_data.models import Area

        is_super = bool(user.is_superuser or getattr(user, 'is_super_admin', False))
        if is_super:
            return (
                Area.objects.filter(parent__isnull=True, is_company_area=False).order_by('name'),
                Area.objects.filter(parent__isnull=False, is_company_area=False).select_related('parent').order_by('name'),
            )

        if authorized_sources is None:
            authorized_sources = cls.get_authorized_sources(user)
        modules = {'accounting'}
        for sc in authorized_sources:
            mod = SOURCE_MODULE_MAP.get(sc)
            if mod:
                modules.add(mod)

        gov_ids = set()
        brick_ids = set()
        for mod in modules:
            gov_ids.update(ScopeResolutionService.get_scoped_choices(user, 'governorates', mod, 'view').values_list('id', flat=True))
            brick_ids.update(ScopeResolutionService.get_scoped_choices(user, 'bricks', mod, 'view').values_list('id', flat=True))

        gov_qs = Area.objects.filter(id__in=gov_ids, is_company_area=False).order_by('name') if gov_ids else Area.objects.none()
        brick_qs = Area.objects.filter(id__in=brick_ids, is_company_area=False).select_related('parent').order_by('name') if brick_ids else Area.objects.none()
        return gov_qs, brick_qs

    @classmethod
    def _resolve_finance_geo_filters(cls, request, authorized_sources):
        from master_data.models import Area

        raw_area_ids = parse_multi_int(request.GET, 'main_area', 'area_id', 'governorate')
        raw_brick_ids = parse_multi_int(request.GET, 'brick', 'brick_id')
        if not raw_area_ids and not raw_brick_ids:
            return [], [], [], []

        auth_areas_qs, auth_bricks_qs = cls.get_finance_geo_choices(request.user, authorized_sources)
        auth_area_ids = set(auth_areas_qs.values_list('id', flat=True))
        auth_brick_parent_map = dict(auth_bricks_qs.values_list('id', 'parent_id'))

        area_ids = [aid for aid in raw_area_ids if aid in auth_area_ids]
        brick_ids = [
            bid for bid in raw_brick_ids
            if bid in auth_brick_parent_map and (not area_ids or auth_brick_parent_map[bid] in area_ids)
        ]

        selected_areas_chips = (
            list(Area.objects.filter(id__in=area_ids).values('id', 'name', 'code')) if area_ids else []
        )
        selected_bricks_chips = (
            [
                {
                    'id': b.id,
                    'name': b.name,
                    'code': b.code or '',
                    'parent_id': b.parent_id,
                    'parent_name': b.parent.name if b.parent else '',
                }
                for b in Area.objects.filter(id__in=brick_ids).select_related('parent')
            ]
            if brick_ids else []
        )
        return area_ids, brick_ids, selected_areas_chips, selected_bricks_chips

    @classmethod
    def parse_filters(cls, request):
        user = request.user
        start_date, end_date, preset, start_str, end_str = resolve_date_range(request, default_preset='this_month')
        today = timezone.localdate()
        if not start_date:
            start_date = date(today.year, today.month, 1)
        if not end_date:
            end_date = today

        authorized_sources = cls.get_authorized_sources(user)
        selected_area_ids, selected_brick_ids, selected_areas_chips, selected_bricks_chips = cls._resolve_finance_geo_filters(
            request, authorized_sources
        )
        allowed_areas_qs, allowed_bricks_qs = cls.get_finance_geo_choices(user, authorized_sources)
        allowed_areas = list(allowed_areas_qs)
        allowed_bricks = list(allowed_bricks_qs)

        sources_submitted = request.GET.get('sources_submitted') == '1'
        raw_sources = [s.strip() for s in request.GET.getlist('source') if s.strip()]
        if raw_sources:
            active_sources = [s for s in raw_sources if s in authorized_sources]
        elif sources_submitted:
            active_sources = []
        else:
            active_sources = list(authorized_sources)

        # Server-side DataScope validation for responsible_user & vault IDs (single fetch, reused downstream)
        scoped_users = list(ScopeResolutionService.get_scoped_choices(user, 'users', 'accounting', 'view'))
        scoped_user_map = {u.id: u for u in scoped_users}
        raw_resp_ids = _parse_int_list(request.GET.getlist('responsible_user'))
        if raw_resp_ids:
            valid_resp_ids = [uid for uid in raw_resp_ids if uid in scoped_user_map]
            resp_user_ids = valid_resp_ids if valid_resp_ids else [-1]
        else:
            resp_user_ids = []

        scoped_vaults = list(
            ScopeResolutionService.get_scoped_choices(user, 'vaults', 'treasury', 'view').select_related('area')
        )
        scoped_vault_map = {v.id: v for v in scoped_vaults}
        raw_vault_ids = _parse_int_list(request.GET.getlist('vault'))
        if raw_vault_ids:
            valid_vault_ids = [vid for vid in raw_vault_ids if vid in scoped_vault_map]
            vault_ids = valid_vault_ids if valid_vault_ids else [-1]
        else:
            vault_ids = []

        expense_type_ids = _parse_int_list(request.GET.getlist('expense_type'))
        search = (request.GET.get('search') or '').strip()

        from master_data.filter_utils import build_active_filters
        from master_data.models import ExpenseType

        extra_chips = []
        for uid in [x for x in resp_user_ids if x in scoped_user_map]:
            u_obj = scoped_user_map[uid]
            extra_chips.append({
                'label': 'المسؤول',
                'value': u_obj.name or u_obj.username,
                'param': 'responsible_user',
                'remove_value': str(uid),
            })
        for vid in [x for x in vault_ids if x in scoped_vault_map]:
            extra_chips.append({
                'label': 'الخزنة',
                'value': scoped_vault_map[vid].name,
                'param': 'vault',
                'remove_value': str(vid),
            })
        if expense_type_ids:
            for et in ExpenseType.objects.filter(id__in=expense_type_ids):
                extra_chips.append({
                    'label': 'بند المصروف',
                    'value': et.name,
                    'param': 'expense_type',
                    'remove_value': str(et.id),
                })
        if (raw_sources or sources_submitted) and set(active_sources) != set(authorized_sources):
            src_label_map = {c: l for c, l, _p, _k in SOURCE_DEFINITIONS}
            for sc in active_sources:
                extra_chips.append({
                    'label': 'المصدر',
                    'value': src_label_map.get(sc, sc),
                    'param': 'source',
                    'remove_value': sc,
                })

        active_filters = build_active_filters(
            search=search,
            date_preset=preset or '',
            default_date_preset='this_month',
            start_str=start_str or '',
            end_str=end_str or '',
            start_param='start_date',
            end_param='end_date',
            selected_areas_chips=selected_areas_chips,
            area_param='main_area',
            selected_bricks_chips=selected_bricks_chips,
            brick_param='brick',
            extra_chips=extra_chips,
        )

        date_ctx = {
            'start_date': start_date,
            'end_date': end_date,
            'start_str': start_date.isoformat(),
            'end_str': end_date.isoformat(),
            'preset': preset or 'this_month',
        }
        geo = {
            'selected_area_ids': selected_area_ids,
            'selected_brick_ids': selected_brick_ids,
            'selected_areas_chips': selected_areas_chips,
            'selected_bricks_chips': selected_bricks_chips,
            'allowed_areas': allowed_areas,
            'allowed_bricks': allowed_bricks,
        }
        return {
            'start_date': start_date,
            'end_date': end_date,
            'date_ctx': date_ctx,
            'geo': geo,
            'area_ids': selected_area_ids,
            'brick_ids': selected_brick_ids,
            'authorized_sources': authorized_sources,
            'active_sources': active_sources,
            'selected_sources': raw_sources,
            'sources_submitted': sources_submitted,
            'responsible_user_ids': resp_user_ids,
            'vault_ids': vault_ids,
            'expense_type_ids': expense_type_ids,
            'search': search,
            'active_filters': active_filters,
            'scoped_vaults': scoped_vaults,
            'scoped_users': scoped_users,
        }

    @classmethod
    def get_dashboard_data(cls, request, include_all_rows_for_export=False):
        user = request.user
        f = cls.parse_filters(request)
        sd, ed = f['start_date'], f['end_date']
        active = set(f['active_sources'])
        area_ids = f['area_ids']
        brick_ids = f['brick_ids']
        resp_ids = f['responsible_user_ids']
        vault_ids = f['vault_ids']
        et_ids = f['expense_type_ids']
        search = f['search']

        # When filtering by ExpenseType, only the 'expenses' source can match — never mix unfiltered sources
        effective_active = (active & {'expenses'}) if et_ids else active

        # Truncation tracking for web view slices
        is_truncated = False
        truncated_limits = {}

        def _slice_with_truncation(qs, limit, key):
            nonlocal is_truncated
            if include_all_rows_for_export:
                return list(qs)
            items = list(qs[:limit + 1])
            if len(items) > limit:
                is_truncated = True
                truncated_limits[key] = limit
                return items[:limit]
            return items

        # Accumulators
        cash_in_collections = ZERO
        cash_in_advance_repayments = ZERO
        cash_out_vendor_payments = ZERO
        cash_out_expenses = ZERO
        cash_out_payroll = ZERO
        cash_out_advances = ZERO

        non_cash_accrued_expenses = ZERO
        non_cash_payroll_accruals = ZERO
        non_cash_customer_movements = ZERO
        non_cash_vendor_movements = ZERO
        pending_expenses_total = ZERO
        total_vendor_bills = ZERO
        expenses_posted_supplier = ZERO
        expenses_posted_customer = ZERO
        expenses_posted_general = ZERO

        hr_adj_approved_rewards = ZERO
        hr_adj_approved_allowances = ZERO
        hr_adj_approved_penalties = ZERO
        hr_adj_approved_net = ZERO
        hr_adj_applied_rewards = ZERO
        hr_adj_applied_allowances = ZERO
        hr_adj_applied_penalties = ZERO
        hr_adj_applied_net = ZERO
        hr_adj_pending_count = 0

        agreements_total = ZERO
        agreements_by_status = {}

        outstanding_receivables = ZERO
        outstanding_payables = ZERO
        unpaid_payroll_liabilities = ZERO
        outstanding_advances = ZERO
        outstanding_vault_advances = ZERO
        outstanding_payroll_only_advances = ZERO
        has_payroll_perm = has_perm_or_admin(user, 'hr:payroll/view')
        has_advances_perm = has_perm_or_admin(user, 'hr:advances/list')

        unified_rows = []
        trend_in = {}
        trend_out = {}
        monthly_buckets = {}
        expense_categories_chart = []
        expense_category_rows = []
        pending_expenses_count = 0
        salary_voucher_overlap_total = ZERO
        excluded_reversals_count = 0

        from django.urls import reverse
        from urllib.parse import quote

        def _add_monthly(dt_obj, field, amt):
            if not dt_obj or not amt:
                return
            m_key = f"{dt_obj.year:04d}-{dt_obj.month:02d}"
            b = monthly_buckets.get(m_key)
            if b is None:
                b = {
                    'month_key': m_key,
                    'year': dt_obj.year,
                    'month': dt_obj.month,
                    'collections': ZERO,
                    'advance_repayments': ZERO,
                    'vendor_payments': ZERO,
                    'paid_expenses': ZERO,
                    'payroll_disbursements': ZERO,
                    'vault_advances': ZERO,
                }
                monthly_buckets[m_key] = b
            b[field] = b[field] + amt

        def _safe_url(name, *args, qs_str=''):
            try:
                base = reverse(name, args=args)
                return f"{base}?{qs_str}" if qs_str else base
            except Exception:
                return ''

        # ── 1. COLLECTIONS (Actual Cash Inflow) ──────────────────────────────────
        if 'collections' in effective_active:
            col_qs = get_scoped_queryset(
                Collection.objects.filter(
                    is_reversed=False,
                    collection_date__gte=sd,
                    collection_date__lte=ed,
                ).select_related('customer', 'customer__area', 'customer__area__parent', 'vault', 'created_by'),
                user, 'collection', 'view',
            )
            if area_ids:
                col_qs = col_qs.filter(build_contact_area_q(area_ids, prefix='customer'))
            if brick_ids:
                col_qs = col_qs.filter(Q(customer__brick_id__in=brick_ids) | Q(customer__area_id__in=brick_ids))
            if resp_ids:
                col_qs = col_qs.filter(created_by_id__in=resp_ids)
            if vault_ids:
                col_qs = col_qs.filter(vault_id__in=vault_ids)
            if search:
                col_qs = col_qs.filter(
                    Q(customer__name__icontains=search) | Q(serial_num__icontains=search) | Q(notes__icontains=search)
                )
            flat_col_qs = Collection.objects.filter(id__in=col_qs.values('id')).select_related(
                'customer', 'customer__area', 'customer__area__parent', 'vault', 'created_by'
            )
            cash_in_collections = flat_col_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

            for row in flat_col_qs.values('collection_date').annotate(t=Sum('amount')):
                d_val = row['collection_date']
                amt_v = row['t'] or ZERO
                d_key = d_val.isoformat()
                trend_in[d_key] = trend_in.get(d_key, ZERO) + amt_v
                _add_monthly(d_val, 'collections', amt_v)

            can_view_sales_orders = has_perm_or_admin(user, 'sales:orders/view')
            col_slice = _slice_with_truncation(flat_col_qs.order_by('-collection_date', '-id'), 300, 'collections')
            for c in col_slice:
                loc = c.customer.area.name if (c.customer and c.customer.area) else '-'
                ref_str = str(getattr(c, 'serial_num', '') or f"COL-{c.pk}")
                search_hint = str(getattr(c, 'serial_num', '') or (c.customer.name if c.customer else ''))
                detail_url = (
                    _safe_url('sales_order_detail', c.sales_order_id)
                    if (getattr(c, 'sales_order_id', None) and can_view_sales_orders)
                    else _safe_url('collections_list', qs_str=f"search={quote(search_hint)}" if search_hint else '')
                )
                unified_rows.append({
                    'tx_date': c.collection_date,
                    'source': 'collections',
                    'source_label': 'تحصيل عميل',
                    'category': 'cash_in',
                    'category_label': 'تدفق نقدي داخل',
                    'reference': ref_str,
                    'detail_url': detail_url,
                    'counterparty': c.customer.name if c.customer else '-',
                    'location': loc,
                    'responsible': (c.created_by.name or c.created_by.username) if c.created_by else '-',
                    'vault_or_method': c.vault.name if c.vault else c.get_payment_method_display(),
                    'status_label': 'محصل',
                    'amount': c.amount,
                    'signed_amount': c.amount,
                })

        # ── 2. VENDOR PAYMENTS (Actual Cash Outflow) ─────────────────────────────
        if 'vendor_payments' in effective_active:
            vp_qs = get_scoped_queryset(
                VendorPayment.objects.filter(
                    is_reversed=False,
                    payment_date__gte=sd,
                    payment_date__lte=ed,
                ).select_related('supplier', 'supplier__area', 'vault', 'created_by'),
                user, 'vendorpayment', 'view',
            )
            if area_ids:
                vp_qs = vp_qs.filter(build_contact_area_q(area_ids, prefix='supplier'))
            if brick_ids:
                vp_qs = vp_qs.filter(Q(supplier__brick_id__in=brick_ids) | Q(supplier__area_id__in=brick_ids))
            if resp_ids:
                vp_qs = vp_qs.filter(created_by_id__in=resp_ids)
            if vault_ids:
                vp_qs = vp_qs.filter(vault_id__in=vault_ids)
            if search:
                vp_qs = vp_qs.filter(
                    Q(supplier__name__icontains=search) | Q(notes__icontains=search)
                )
            flat_vp_qs = VendorPayment.objects.filter(id__in=vp_qs.values('id')).select_related(
                'supplier', 'supplier__area', 'vault', 'created_by'
            )
            cash_out_vendor_payments = flat_vp_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

            for row in flat_vp_qs.values('payment_date').annotate(t=Sum('amount')):
                d_val = row['payment_date']
                amt_v = row['t'] or ZERO
                d_key = d_val.isoformat()
                trend_out[d_key] = trend_out.get(d_key, ZERO) + amt_v
                _add_monthly(d_val, 'vendor_payments', amt_v)

            can_view_purchase_orders = has_perm_or_admin(user, 'purchases:orders/view')
            vp_slice = _slice_with_truncation(flat_vp_qs.order_by('-payment_date', '-id'), 300, 'vendor_payments')
            for vp in vp_slice:
                ref_str = str(getattr(vp, 'serial_num', '') or f"VP-{vp.pk}")
                vp_search_hint = vp.supplier.name if vp.supplier else (str(vp.serial_num) if getattr(vp, 'serial_num', None) else '')
                detail_url = (
                    _safe_url('purchase_order_detail', vp.purchase_order_id)
                    if (getattr(vp, 'purchase_order_id', None) and can_view_purchase_orders)
                    else _safe_url('vendor_payments_list', qs_str=f"search={quote(vp_search_hint)}" if vp_search_hint else '')
                )
                unified_rows.append({
                    'tx_date': vp.payment_date,
                    'source': 'vendor_payments',
                    'source_label': 'دفعة مورد',
                    'category': 'cash_out',
                    'category_label': 'تدفق نقدي خارج',
                    'reference': ref_str,
                    'detail_url': detail_url,
                    'counterparty': vp.supplier.name if vp.supplier else '-',
                    'location': vp.supplier.area.name if (vp.supplier and vp.supplier.area) else '-',
                    'responsible': (vp.created_by.name or vp.created_by.username) if vp.created_by else '-',
                    'vault_or_method': vp.vault.name if vp.vault else vp.get_payment_method_display(),
                    'status_label': 'مدفوع',
                    'amount': vp.amount,
                    'signed_amount': -vp.amount,
                })

        # ── 3. OPERATING EXPENSES (Paid = Cash Outflow | Accrued = Non-Cash) ────
        if 'expenses' in effective_active:
            def _apply_expense_filters(base_qs):
                if area_ids:
                    base_qs = base_qs.filter(Q(area_id__in=area_ids) | Q(brick__parent_id__in=area_ids))
                if brick_ids:
                    base_qs = base_qs.filter(brick_id__in=brick_ids)
                if resp_ids:
                    base_qs = base_qs.filter(
                        Q(responsible_user_id__in=resp_ids)
                        | Q(responsible_user__isnull=True, created_by_id__in=resp_ids)
                    )
                if vault_ids:
                    base_qs = base_qs.filter(vault_id__in=vault_ids)
                if et_ids:
                    base_qs = base_qs.filter(expense_type_id__in=et_ids)
                if search:
                    base_qs = base_qs.filter(
                        Q(voucher_number__icontains=search)
                        | Q(description__icontains=search)
                        | Q(reference_number__icontains=search)
                        | Q(expense_type__name__icontains=search)
                        | Q(responsible_user__name__icontains=search)
                        | Q(supplier__name__icontains=search)
                        | Q(customer__name__icontains=search)
                    )
                return base_qs

            exp_qs = _apply_expense_filters(
                get_scoped_queryset(
                    ExpenseVoucher.objects.filter(
                        status='posted',
                        expense_date__gte=sd,
                        expense_date__lte=ed,
                    ).select_related('expense_type', 'vault', 'area', 'brick', 'responsible_user', 'created_by', 'supplier', 'customer'),
                    user, 'expensevoucher', 'view',
                )
            )

            paid_exp_qs = exp_qs.filter(payment_mode='paid_vault')
            accr_exp_qs = exp_qs.filter(payment_mode='accrued')
            cash_out_expenses = paid_exp_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            non_cash_accrued_expenses = accr_exp_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            expenses_posted_supplier = exp_qs.filter(supplier__isnull=False).aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            expenses_posted_customer = exp_qs.filter(customer__isnull=False).aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            expenses_posted_general = exp_qs.filter(supplier__isnull=True, customer__isnull=True).aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

            pend_exp_qs = _apply_expense_filters(
                get_scoped_queryset(
                    ExpenseVoucher.objects.filter(
                        status='pending_approval',
                        expense_date__gte=sd,
                        expense_date__lte=ed,
                    ),
                    user, 'expensevoucher', 'view',
                )
            )
            pend_exp_agg = pend_exp_qs.aggregate(t=Coalesce(Sum('amount'), ZERO), c=Count('id'))
            pending_expenses_total = pend_exp_agg['t']
            pending_expenses_count = pend_exp_agg['c'] or 0

            excluded_reversals_count += _apply_expense_filters(
                get_scoped_queryset(
                    ExpenseVoucher.objects.filter(
                        status='reversed',
                        expense_date__gte=sd,
                        expense_date__lte=ed,
                    ),
                    user, 'expensevoucher', 'view',
                )
            ).count()

            salary_voucher_overlap_total = paid_exp_qs.filter(
                Q(gl_account__code='6100')
                | Q(expense_type__name__icontains='مرتب')
                | Q(expense_type__name__icontains='راتب')
            ).aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

            for row in paid_exp_qs.values('expense_date').annotate(t=Sum('amount')):
                d_val = row['expense_date']
                amt_v = row['t'] or ZERO
                d_key = d_val.isoformat()
                trend_out[d_key] = trend_out.get(d_key, ZERO) + amt_v
                _add_monthly(d_val, 'paid_expenses', amt_v)

            # Full dynamic expense category table & Donut chart (strictly paid_vault cash expenses)
            raw_cat_rows = list(
                paid_exp_qs.values('expense_type_id', 'expense_type__name')
                .annotate(t=Coalesce(Sum('amount'), ZERO), c=Count('id'))
                .order_by('-t')
            )
            for r in raw_cat_rows:
                amt_v = r['t'] or ZERO
                pct_v = ((amt_v / cash_out_expenses) * Decimal('100')).quantize(Decimal('0.1')) if cash_out_expenses > ZERO else Decimal('0.0')
                expense_category_rows.append({
                    'id': r['expense_type_id'],
                    'name': r['expense_type__name'] or 'أخرى',
                    'count': r['c'] or 0,
                    'amount': amt_v,
                    'pct': pct_v,
                })
            expense_categories_chart = [
                {
                    'id': r['id'],
                    'name': r['name'],
                    'value': float(r['amount']),
                    'count': r['count'],
                    'pct': float(r['pct']),
                    'is_other': False,
                }
                for r in expense_category_rows[:12]
            ]
            if len(expense_category_rows) > 12:
                rest_rows = expense_category_rows[12:]
                rest_amt = sum((r['amount'] for r in rest_rows), ZERO)
                rest_cnt = sum((r['count'] for r in rest_rows), 0)
                rest_pct = (
                    ((rest_amt / cash_out_expenses) * Decimal('100')).quantize(Decimal('0.1'))
                    if cash_out_expenses > ZERO else Decimal('0.0')
                )
                if rest_amt > ZERO:
                    expense_categories_chart.append({
                        'id': None,
                        'name': 'أخرى',
                        'value': float(rest_amt),
                        'count': rest_cnt,
                        'pct': float(rest_pct),
                        'is_other': True,
                    })

            exp_slice = _slice_with_truncation(exp_qs.order_by('-expense_date', '-id'), 300, 'expenses')
            for ex in exp_slice:
                is_cash = ex.payment_mode == 'paid_vault'
                loc_parts = [p for p in [ex.area.name if ex.area else '', ex.brick.name if ex.brick else ''] if p]
                resp_u = ex.responsible_user or ex.created_by
                unified_rows.append({
                    'tx_date': ex.expense_date,
                    'source': 'expenses',
                    'source_label': 'مصروف',
                    'category': 'cash_out' if is_cash else 'non_cash',
                    'category_label': 'تدفق نقدي خارج' if is_cash else 'استحقاق غير نقدي',
                    'reference': ex.voucher_number,
                    'detail_url': _safe_url('accounting_expenses_list', qs_str=f"search={quote(ex.voucher_number)}"),
                    'counterparty': f"{ex.expense_type.name}: {ex.description[:60]}",
                    'location': ' / '.join(loc_parts) or '-',
                    'responsible': (resp_u.name or resp_u.username) if resp_u else '-',
                    'vault_or_method': ex.vault.name if ex.vault else 'مستحق الدفع',
                    'status_label': ex.get_payment_mode_display(),
                    'amount': ex.amount,
                    'signed_amount': -ex.amount if is_cash else ZERO,
                })

        # ── 4. AGREEMENTS (Contractual Indicators — Never Cash!) ────────────────
        if 'agreements' in effective_active and not vault_ids:
            from activities.services import AgreementService
            ag_qs = get_scoped_queryset(
                Agreement.objects.filter(
                    date__gte=sd,
                    date__lte=ed,
                    status__in=('approved', 'done'),
                ).select_related('customer', 'customer__area', 'customer__area__parent', 'type', 'created_by')
                .prefetch_related('related_contacts__area', 'related_contacts__brick'),
                user, 'agreement', 'view',
            )
            if area_ids:
                ag_qs = ag_qs.filter(
                    build_contact_area_q(area_ids, prefix='customer')
                    | build_contact_area_q(area_ids, prefix='related_contacts', include_addresses=False)
                ).distinct()
            if brick_ids:
                ag_qs = ag_qs.filter(
                    Q(customer__brick_id__in=brick_ids)
                    | Q(customer__area_id__in=brick_ids)
                    | Q(related_contacts__brick_id__in=brick_ids)
                    | Q(related_contacts__area_id__in=brick_ids)
                ).distinct()
            if resp_ids:
                ag_qs = ag_qs.filter(created_by_id__in=resp_ids)
            if search:
                ag_qs = ag_qs.filter(
                    Q(customer__name__icontains=search)
                    | Q(related_contacts__name__icontains=search)
                    | Q(type__name__icontains=search)
                    | Q(title__icontains=search)
                    | Q(description__icontains=search)
                ).distinct()

            # Aggregate over distinct PKs so multi-client M2M joins never double-count agreement amounts
            distinct_ag_ids = ag_qs.values('pk').distinct()
            ag_distinct_qs = Agreement.objects.filter(pk__in=distinct_ag_ids)
            agreements_total = ag_distinct_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            for row in ag_distinct_qs.values('status').annotate(t=Sum('amount')):
                agreements_by_status[row['status']] = row['t'] or ZERO

            can_view_agreements = has_perm_or_admin(user, 'activities:agreements/view')
            ag_slice = _slice_with_truncation(ag_qs.order_by('-date', '-id'), 200, 'agreements')
            for ag in ag_slice:
                safe_contacts = AgreementService.build_privacy_safe_contacts(ag, user)
                if safe_contacts:
                    cp_name = safe_contacts[0]['name'] if len(safe_contacts) == 1 else f"{safe_contacts[0]['name']} (+{len(safe_contacts) - 1})"
                else:
                    cp_name = '-'
                # Decision Q6 privacy: expose area/location strictly from in-scope contacts only
                in_scope_locs = [c['area_brick'] for c in safe_contacts if c['in_scope'] and c['area_brick']]
                loc_str = in_scope_locs[0] if in_scope_locs else '-'
                unified_rows.append({
                    'tx_date': ag.date,
                    'source': 'agreements',
                    'source_label': 'اتفاقية تعاقدية',
                    'category': 'contractual',
                    'category_label': 'مؤشر تعاقدي',
                    'reference': ag.serial_num or f"AGR-{ag.pk}",
                    'detail_url': _safe_url('agreement_detail', ag.pk) if can_view_agreements else '',
                    'counterparty': f"{cp_name} ({ag.type.name if ag.type else ag.title})",
                    'location': loc_str,
                    'responsible': (ag.created_by.name or ag.created_by.username) if ag.created_by else '-',
                    'vault_or_method': 'تعاقدي (غير نقدي)',
                    'status_label': ag.get_status_display() if hasattr(ag, 'get_status_display') else ag.status,
                    'amount': ag.amount or ZERO,
                    'signed_amount': ZERO,
                })

        # ── 5. PAYROLLS & ADVANCES ──────────────────────────────────────────────
        if 'payrolls' in effective_active:
            emp_area_q = (
                Q(employee__region_id__in=area_ids) | Q(employee__brick__parent_id__in=area_ids)
                if area_ids else Q()
            )
            if has_perm_or_admin(user, 'hr:payroll/view'):
                disb_qs = get_scoped_queryset(
                    PayrollDisbursement.objects.filter(
                        is_reversed=False,
                        payment_date__gte=sd,
                        payment_date__lte=ed,
                    ).select_related('payroll_entry__employee', 'payroll_entry__employee__region', 'payroll_entry__payroll_run', 'vault', 'created_by'),
                    user, 'payrolldisbursement', 'view',
                )
                if area_ids:
                    disb_qs = disb_qs.filter(
                        Q(payroll_entry__employee__region_id__in=area_ids)
                        | Q(payroll_entry__employee__brick__parent_id__in=area_ids)
                    )
                if brick_ids:
                    disb_qs = disb_qs.filter(payroll_entry__employee__brick_id__in=brick_ids)
                if resp_ids:
                    disb_qs = disb_qs.filter(Q(created_by_id__in=resp_ids) | Q(payroll_entry__employee__user_id__in=resp_ids))
                if vault_ids:
                    disb_qs = disb_qs.filter(vault_id__in=vault_ids)
                if search:
                    disb_qs = disb_qs.filter(
                        Q(payroll_entry__employee__full_name__icontains=search) | Q(payroll_entry__payroll_run__run_code__icontains=search)
                    )
                cash_out_payroll = disb_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

                for row in disb_qs.values('payment_date').annotate(t=Sum('amount')):
                    d_val = row['payment_date']
                    amt_v = row['t'] or ZERO
                    d_key = d_val.isoformat()
                    trend_out[d_key] = trend_out.get(d_key, ZERO) + amt_v
                    _add_monthly(d_val, 'payroll_disbursements', amt_v)

                disb_slice = _slice_with_truncation(disb_qs.order_by('-payment_date', '-id'), 200, 'payroll_disbursements')
                for d in disb_slice:
                    unified_rows.append({
                        'tx_date': d.payment_date,
                        'source': 'payrolls',
                        'source_label': 'صرف راتب',
                        'category': 'cash_out',
                        'category_label': 'تدفق نقدي خارج',
                        'reference': d.payroll_entry.payroll_run.run_code,
                        'detail_url': _safe_url('hr_payroll_detail', d.payroll_entry.payroll_run_id),
                        'counterparty': d.payroll_entry.employee.full_name,
                        'location': d.payroll_entry.employee.region.name if d.payroll_entry.employee.region else '-',
                        'responsible': (d.created_by.name or d.created_by.username) if d.created_by else '-',
                        'vault_or_method': d.vault.name if d.vault else d.get_payment_method_display(),
                        'status_label': 'منصرف',
                        'amount': d.amount,
                        'signed_amount': -d.amount,
                    })

                if not vault_ids:
                    # Non-cash payroll accruals in period (aligned with PayrollRun.period_end to match GL 6100)
                    scoped_entries = get_scoped_queryset(
                        PayrollEntry.objects.filter(
                            payroll_run__status__in=('approved', 'partially_paid', 'paid'),
                        ),
                        user, 'payrollentry', 'view',
                    )
                    if area_ids:
                        scoped_entries = scoped_entries.filter(emp_area_q)
                    if brick_ids:
                        scoped_entries = scoped_entries.filter(employee__brick_id__in=brick_ids)
                    if resp_ids:
                        scoped_entries = scoped_entries.filter(employee__user_id__in=resp_ids)
                    if search:
                        scoped_entries = scoped_entries.filter(
                            Q(employee__full_name__icontains=search) | Q(payroll_run__run_code__icontains=search)
                        )
                    accrual_entries = scoped_entries.filter(
                        payroll_run__period_end__gte=sd,
                        payroll_run__period_end__lte=ed,
                    )
                    raw_payroll_accruals = accrual_entries.aggregate(
                        t=Coalesce(
                            Sum(
                                ExpressionWrapper(
                                    F('gross_earnings') - F('other_deductions'),
                                    output_field=DecimalField(max_digits=14, decimal_places=2),
                                )
                            ),
                            ZERO,
                        )
                    )['t']
                    from hr.models import EmployeeAdvanceInstallment
                    payroll_only_adv_ded = EmployeeAdvanceInstallment.objects.filter(
                        payroll_entry_id__in=accrual_entries.values('pk'),
                        status='deducted',
                        advance__payout_mode='payroll_only',
                    ).aggregate(t=Coalesce(Sum('paid_amount'), ZERO))['t']
                    non_cash_payroll_accruals = max(ZERO, raw_payroll_accruals - payroll_only_adv_ded)

                    unpaid_payroll_liabilities = scoped_entries.filter(
                        payroll_run__status__in=('approved', 'partially_paid'),
                    ).aggregate(
                        t=Coalesce(
                            Sum(ExpressionWrapper(F('net_salary') - F('paid_amount'), output_field=DecimalField(max_digits=14, decimal_places=2))),
                            ZERO,
                        )
                    )['t']

            if has_perm_or_admin(user, 'hr:advances/list'):
                tz = timezone.get_current_timezone()
                sd_dt = timezone.make_aware(datetime.combine(sd, time.min), tz)
                ed_dt_excl = timezone.make_aware(datetime.combine(ed + timedelta(days=1), time.min), tz)
                adv_base_scoped = get_scoped_queryset(
                    EmployeeAdvance.objects.select_related('employee', 'employee__region', 'vault', 'created_by'),
                    user, 'employeeadvance', 'view',
                )
                if area_ids:
                    adv_base_scoped = adv_base_scoped.filter(emp_area_q)
                if brick_ids:
                    adv_base_scoped = adv_base_scoped.filter(employee__brick_id__in=brick_ids)

                adv_qs = adv_base_scoped.filter(
                    payout_mode='vault_disbursement',
                    status__in=('disbursed', 'partially_repaid', 'repaid'),
                    disbursed_at__gte=sd_dt,
                    disbursed_at__lt=ed_dt_excl,
                )
                if resp_ids:
                    adv_qs = adv_qs.filter(Q(created_by_id__in=resp_ids) | Q(employee__user_id__in=resp_ids))
                if vault_ids:
                    adv_qs = adv_qs.filter(vault_id__in=vault_ids)
                if search:
                    adv_qs = adv_qs.filter(
                        Q(advance_number__icontains=search)
                        | Q(employee__full_name__icontains=search)
                        | Q(reason__icontains=search)
                    )
                cash_out_advances = adv_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']

                # Aggregate trend_out & monthly across full queryset (not truncated)
                for dt_val, amt_val in adv_qs.values_list('disbursed_at', 'amount'):
                    if dt_val and amt_val:
                        local_d = timezone.localtime(dt_val).date()
                        d_key = local_d.isoformat()
                        trend_out[d_key] = trend_out.get(d_key, ZERO) + amt_val
                        _add_monthly(local_d, 'vault_advances', amt_val)

                adv_slice = _slice_with_truncation(adv_qs.order_by('-disbursed_at'), 150, 'advances')
                for adv in adv_slice:
                    adv_dt = timezone.localtime(adv.disbursed_at).date()
                    unified_rows.append({
                        'tx_date': adv_dt,
                        'source': 'payrolls',
                        'source_label': 'صرف سلفة موظف',
                        'category': 'cash_out',
                        'category_label': 'تدفق نقدي خارج',
                        'reference': adv.advance_number,
                        'detail_url': _safe_url('hr_advances_list', qs_str=f"search={quote(adv.advance_number)}"),
                        'counterparty': adv.employee.full_name,
                        'location': adv.employee.region.name if adv.employee.region else '-',
                        'responsible': (adv.created_by.name or adv.created_by.username) if adv.created_by else '-',
                        'vault_or_method': adv.vault.name if adv.vault else '-',
                        'status_label': adv.get_status_display(),
                        'amount': adv.amount,
                        'signed_amount': -adv.amount,
                    })

                # Cash advance repayments (Actual Cash Inflow — consistently scoped via EmployeeAdvance HR scope;
                # explicit vault filter still enforces authorized vaults from parse_filters)
                rep_tx_qs = VaultTransaction.objects.filter(
                    reference_type='employee_advance_repayment',
                    transaction_type='inflow',
                    is_reversed=False,
                    created_at__gte=sd_dt,
                    created_at__lt=ed_dt_excl,
                    reference_id__in=adv_base_scoped.values('pk'),
                ).select_related('vault', 'created_by')
                if vault_ids:
                    rep_tx_qs = rep_tx_qs.filter(vault_id__in=vault_ids)
                if resp_ids:
                    rep_adv_user_ids = adv_base_scoped.filter(
                        Q(created_by_id__in=resp_ids) | Q(employee__user_id__in=resp_ids)
                    ).values('pk')
                    rep_tx_qs = rep_tx_qs.filter(Q(created_by_id__in=resp_ids) | Q(reference_id__in=rep_adv_user_ids))
                if search:
                    rep_search_adv_ids = adv_base_scoped.filter(
                        Q(advance_number__icontains=search)
                        | Q(employee__full_name__icontains=search)
                        | Q(reason__icontains=search)
                    ).values('pk')
                    rep_tx_qs = rep_tx_qs.filter(Q(description__icontains=search) | Q(reference_id__in=rep_search_adv_ids))
                cash_in_advance_repayments = rep_tx_qs.aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
                for dt_val, amt_val in rep_tx_qs.values_list('created_at', 'amount'):
                    if dt_val and amt_val:
                        local_d = timezone.localtime(dt_val).date()
                        d_key = local_d.isoformat()
                        trend_in[d_key] = trend_in.get(d_key, ZERO) + amt_val
                        _add_monthly(local_d, 'advance_repayments', amt_val)

                rep_slice = _slice_with_truncation(rep_tx_qs.order_by('-created_at', '-id'), 150, 'advance_repayments')
                if rep_slice:
                    rep_adv_ids = [tx.reference_id for tx in rep_slice if tx.reference_id]
                    adv_meta = {
                        a.pk: a
                        for a in EmployeeAdvance.objects.filter(pk__in=rep_adv_ids).select_related('employee', 'employee__region')
                    }
                    for tx in rep_slice:
                        adv_obj = adv_meta.get(tx.reference_id)
                        rep_dt = timezone.localtime(tx.created_at).date()
                        ref_adv = adv_obj.advance_number if adv_obj else f"ADV-REP-{tx.pk}"
                        unified_rows.append({
                            'tx_date': rep_dt,
                            'source': 'payrolls',
                            'source_label': 'سداد سلفة موظف',
                            'category': 'cash_in',
                            'category_label': 'تدفق نقدي داخل',
                            'reference': ref_adv,
                            'detail_url': _safe_url('hr_advances_list', qs_str=f"search={quote(ref_adv)}"),
                            'counterparty': adv_obj.employee.full_name if adv_obj else (tx.description or '-'),
                            'location': (adv_obj.employee.region.name if (adv_obj and adv_obj.employee.region) else '-'),
                            'responsible': (tx.created_by.name or tx.created_by.username) if tx.created_by else '-',
                            'vault_or_method': tx.vault.name if tx.vault else '-',
                            'status_label': 'مسدد نقداً',
                            'amount': tx.amount,
                            'signed_amount': tx.amount,
                        })

                # Live point-in-time outstanding advances: BOTH vault_disbursement (disbursed|partially_repaid)
                # AND payroll_only (approved|partially_repaid), respecting non-date filters consistently.
                outstanding_adv_qs = adv_base_scoped.filter(
                    Q(payout_mode='vault_disbursement', status__in=('disbursed', 'partially_repaid'))
                    | Q(payout_mode='payroll_only', status__in=('approved', 'partially_repaid'))
                )
                if resp_ids:
                    outstanding_adv_qs = outstanding_adv_qs.filter(Q(created_by_id__in=resp_ids) | Q(employee__user_id__in=resp_ids))
                if vault_ids:
                    outstanding_adv_qs = outstanding_adv_qs.filter(vault_id__in=vault_ids)
                if search:
                    outstanding_adv_qs = outstanding_adv_qs.filter(
                        Q(advance_number__icontains=search)
                        | Q(employee__full_name__icontains=search)
                        | Q(reason__icontains=search)
                    )
                outstanding_vault_advances = outstanding_adv_qs.filter(payout_mode='vault_disbursement').aggregate(
                    t=Coalesce(Sum('remaining_amount'), ZERO)
                )['t']
                outstanding_payroll_only_advances = outstanding_adv_qs.filter(payout_mode='payroll_only').aggregate(
                    t=Coalesce(Sum('remaining_amount'), ZERO)
                )['t']
                outstanding_advances = outstanding_vault_advances + outstanding_payroll_only_advances

        # ── 6. CUSTOMER ACCOUNTS (Non-Cash Subledger Movements + Authoritative Receivables) ────
        if 'customer_accounts' in effective_active and not vault_ids:
            from sales.services import CustomerAccountService

            ca_qs = get_scoped_queryset(CustomerAccount.objects.select_related('customer__area'), user, 'customeraccount', 'view')
            if area_ids:
                ca_qs = ca_qs.filter(build_contact_area_q(area_ids, prefix='customer'))
            if brick_ids:
                ca_qs = ca_qs.filter(Q(customer__brick_id__in=brick_ids) | Q(customer__area_id__in=brick_ids))
            acc_rows = list(
                CustomerAccount.objects.filter(id__in=ca_qs.values('id'))
                .values('id', 'customer_id', 'current_balance', 'overdue_balance', 'due_this_month_balance')
            )
            due_metrics_map = CustomerAccountService.compute_accounts_due_metrics(acc_rows)
            outstanding_receivables = sum(
                (m['effective_balance'] for m in due_metrics_map.values() if m['effective_balance'] > ZERO),
                ZERO,
            )

            ct_qs = get_scoped_queryset(
                CustomerTransaction.objects.filter(
                    is_reversed=False,
                    transaction_date__gte=sd,
                    transaction_date__lte=ed,
                ).exclude(reason='collection').select_related('account__customer', 'account__customer__area', 'created_by'),
                user, 'customertransaction', 'view',
            )
            if area_ids:
                ct_qs = ct_qs.filter(build_contact_area_q(area_ids, prefix='account__customer'))
            if brick_ids:
                ct_qs = ct_qs.filter(Q(account__customer__brick_id__in=brick_ids) | Q(account__customer__area_id__in=brick_ids))
            if resp_ids:
                ct_qs = ct_qs.filter(created_by_id__in=resp_ids)
            if search:
                ct_qs = ct_qs.filter(Q(account__customer__name__icontains=search) | Q(description__icontains=search))
            ct_agg = ct_qs.aggregate(d=Coalesce(Sum('debit'), ZERO), c=Coalesce(Sum('credit'), ZERO))
            non_cash_customer_movements = ct_agg['d'] + ct_agg['c']

            can_view_contact = has_perm_or_admin(user, 'contacts:contacts/view')
            can_view_ar_list = has_perm_or_admin(user, 'sales:customers/accounting')
            ct_slice = _slice_with_truncation(ct_qs.order_by('-transaction_date', '-id'), 150, 'customer_accounts')
            for ct in ct_slice:
                cust = ct.account.customer if ct.account else None
                amt = ct.debit if ct.debit else ct.credit
                if cust and can_view_contact and ScopeResolutionService.can_user_access_object(user, cust, 'view'):
                    ct_detail_url = _safe_url('contact_detail', cust.pk)
                elif can_view_ar_list:
                    ct_detail_url = _safe_url('accounting_customers_list', qs_str=f"search={quote(cust.name)}" if cust else '')
                else:
                    ct_detail_url = ''
                unified_rows.append({
                    'tx_date': ct.transaction_date,
                    'source': 'customer_accounts',
                    'source_label': 'حركة حساب عميل',
                    'category': 'non_cash',
                    'category_label': 'حركة حساب غير نقدية',
                    'reference': f"CT-{ct.serial or ct.pk}",
                    'detail_url': ct_detail_url,
                    'counterparty': cust.name if cust else '-',
                    'location': cust.area.name if (cust and cust.area) else '-',
                    'responsible': (ct.created_by.name or ct.created_by.username) if ct.created_by else '-',
                    'vault_or_method': ct.get_reason_display() if hasattr(ct, 'get_reason_display') else ct.reason,
                    'status_label': ct.get_transaction_type_display() if hasattr(ct, 'get_transaction_type_display') else ct.transaction_type,
                    'amount': amt,
                    'signed_amount': ZERO,
                })

        # ── 7. VENDOR ACCOUNTS (Non-Cash Subledger Movements + Authoritative Payables) ────────
        if 'vendor_accounts' in effective_active and not vault_ids:
            from treasury.services import TreasuryService

            va_qs = get_scoped_queryset(VendorAccount.objects.select_related('supplier__area'), user, 'vendoraccount', 'view')
            if area_ids:
                va_qs = va_qs.filter(build_contact_area_q(area_ids, prefix='supplier'))
            if brick_ids:
                va_qs = va_qs.filter(Q(supplier__brick_id__in=brick_ids) | Q(supplier__area_id__in=brick_ids))
            v_acc_rows = list(
                VendorAccount.objects.filter(id__in=va_qs.values('id'))
                .only('id', 'supplier_id', 'current_balance', 'overdue_balance')
            )
            vendor_due_map = TreasuryService.compute_vendor_due_metrics(v_acc_rows)
            outstanding_payables = sum(
                (m['effective_balance'] for m in vendor_due_map.values()),
                ZERO,
            )

            vt_qs = get_scoped_queryset(
                VendorTransaction.objects.filter(
                    is_reversed=False,
                    transaction_date__gte=sd,
                    transaction_date__lte=ed,
                ).exclude(reason='payment').select_related('account__supplier', 'account__supplier__area', 'created_by'),
                user, 'vendortransaction', 'view',
            )
            if area_ids:
                vt_qs = vt_qs.filter(build_contact_area_q(area_ids, prefix='account__supplier'))
            if brick_ids:
                vt_qs = vt_qs.filter(Q(account__supplier__brick_id__in=brick_ids) | Q(account__supplier__area_id__in=brick_ids))
            if resp_ids:
                vt_qs = vt_qs.filter(created_by_id__in=resp_ids)
            if search:
                vt_qs = vt_qs.filter(Q(account__supplier__name__icontains=search) | Q(description__icontains=search))
            vt_agg = vt_qs.aggregate(d=Coalesce(Sum('debit'), ZERO), c=Coalesce(Sum('credit'), ZERO))
            non_cash_vendor_movements = vt_agg['d'] + vt_agg['c']

            can_view_supp_stmt = has_perm_or_admin(user, 'accounting:reports/view')
            can_view_ap_list = has_perm_or_admin(user, 'treasury:vendors/accounting')
            vt_slice = _slice_with_truncation(vt_qs.order_by('-transaction_date', '-id'), 150, 'vendor_accounts')
            for vt in vt_slice:
                supp = vt.account.supplier if vt.account else None
                amt = vt.credit if vt.credit else vt.debit
                if supp and can_view_supp_stmt:
                    vt_detail_url = _safe_url('accounting_supplier_statement', supp.pk)
                elif can_view_ap_list:
                    vt_detail_url = _safe_url('accounting_vendors_list', qs_str=f"search={quote(supp.name)}" if supp else '')
                else:
                    vt_detail_url = ''
                unified_rows.append({
                    'tx_date': vt.transaction_date,
                    'source': 'vendor_accounts',
                    'source_label': 'حركة حساب مورد',
                    'category': 'non_cash',
                    'category_label': 'حركة حساب غير نقدية',
                    'reference': f"VT-{vt.serial or vt.pk}",
                    'detail_url': vt_detail_url,
                    'counterparty': supp.name if supp else '-',
                    'location': supp.area.name if (supp and supp.area) else '-',
                    'responsible': (vt.created_by.name or vt.created_by.username) if vt.created_by else '-',
                    'vault_or_method': vt.get_reason_display() if hasattr(vt, 'get_reason_display') else vt.reason,
                    'status_label': vt.get_transaction_type_display() if hasattr(vt, 'get_transaction_type_display') else vt.transaction_type,
                    'amount': amt,
                    'signed_amount': ZERO,
                })

        # ── 8. HR ADJUSTMENTS (Non-Cash Payroll Modifiers — Zero Double-Counting) ──
        if 'hr_adjustments' in effective_active and not vault_ids and has_perm_or_admin(user, 'hr:adjustments/list'):
            adj_qs = get_scoped_queryset(
                EmployeeAdjustment.objects.filter(
                    effective_date__gte=sd,
                    effective_date__lte=ed,
                ).select_related('employee', 'employee__region', 'employee__brick', 'employee__user', 'created_by'),
                user, 'employeeadjustment', 'view',
            )
            if area_ids:
                adj_qs = adj_qs.filter(
                    Q(employee__region_id__in=area_ids) | Q(employee__brick__parent_id__in=area_ids)
                )
            if brick_ids:
                adj_qs = adj_qs.filter(employee__brick_id__in=brick_ids)
            if resp_ids:
                adj_qs = adj_qs.filter(Q(created_by_id__in=resp_ids) | Q(employee__user_id__in=resp_ids))
            if search:
                adj_qs = adj_qs.filter(
                    Q(adjustment_number__icontains=search)
                    | Q(employee__full_name__icontains=search)
                    | Q(reason__icontains=search)
                )

            approved_adj = adj_qs.filter(status='approved')
            hr_adj_approved_rewards = approved_adj.filter(adjustment_type='reward').aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            hr_adj_approved_allowances = approved_adj.filter(adjustment_type='allowance').aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            hr_adj_approved_penalties = approved_adj.filter(adjustment_type='penalty').aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            hr_adj_approved_net = (hr_adj_approved_rewards + hr_adj_approved_allowances) - hr_adj_approved_penalties

            applied_adj = adj_qs.filter(status='applied')
            hr_adj_applied_rewards = applied_adj.filter(adjustment_type='reward').aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            hr_adj_applied_allowances = applied_adj.filter(adjustment_type='allowance').aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            hr_adj_applied_penalties = applied_adj.filter(adjustment_type='penalty').aggregate(t=Coalesce(Sum('amount'), ZERO))['t']
            hr_adj_applied_net = (hr_adj_applied_rewards + hr_adj_applied_allowances) - hr_adj_applied_penalties

            hr_adj_pending_count = adj_qs.filter(status='pending').count()

            adj_slice = _slice_with_truncation(
                adj_qs.filter(status__in=('approved', 'applied')).order_by('-effective_date', '-id'),
                200,
                'hr_adjustments',
            )
            for adj in adj_slice:
                is_pos = adj.is_positive
                type_lbl = adj.get_adjustment_type_display()
                status_lbl = (
                    'معتمد (التزام مرتب قادم)'
                    if adj.status == 'approved'
                    else 'مدرج بالمرتبات — غير مضاف للإجمالي لتجنب التكرار'
                )
                unified_rows.append({
                    'tx_date': adj.effective_date,
                    'source': 'hr_adjustments',
                    'source_label': f"تعديل وظيفي ({type_lbl})",
                    'category': 'non_cash',
                    'category_label': 'تعديل مرتب غير نقدي',
                    'reference': adj.adjustment_number,
                    'detail_url': _safe_url('hr_adjustments_list', qs_str=f"search={quote(adj.adjustment_number)}"),
                    'counterparty': f"{adj.employee.full_name} — {(adj.reason or '')[:55]}",
                    'location': adj.employee.region.name if adj.employee.region else '-',
                    'responsible': (adj.created_by.name or adj.created_by.username) if adj.created_by else '-',
                    'vault_or_method': 'مؤثر على الراتب (+)' if is_pos else 'خصم من الراتب (-)',
                    'status_label': status_lbl,
                    'amount': adj.amount if is_pos else -adj.amount,
                    'signed_amount': ZERO,
                })

        # Sort unified stream newest-first
        unified_rows.sort(key=lambda r: (r['tx_date'] or date.min, str(r['reference'])), reverse=True)

        actual_cash_inflows = cash_in_collections + cash_in_advance_repayments
        actual_cash_outflows = cash_out_vendor_payments + cash_out_expenses + cash_out_payroll + cash_out_advances
        net_cash_flow = actual_cash_inflows - actual_cash_outflows
        operating_cash_outflows = cash_out_vendor_payments + cash_out_expenses + cash_out_payroll
        operating_cash_surplus = cash_in_collections - operating_cash_outflows
        operating_margin_pct = (
            ((operating_cash_surplus / cash_in_collections) * Decimal('100')).quantize(Decimal('0.1'))
            if cash_in_collections > ZERO
            else Decimal('0.0')
        )
        total_non_cash_accruals = non_cash_accrued_expenses + non_cash_payroll_accruals

        # Build Monthly Operational Breakdown (reconciling identically with KPIs)
        import calendar
        monthly_breakdown = []
        for m_key in sorted(monthly_buckets.keys()):
            b = monthly_buckets[m_key]
            m_in = b['collections'] + b['advance_repayments']
            m_out = b['vendor_payments'] + b['paid_expenses'] + b['payroll_disbursements'] + b['vault_advances']
            m_op_out = b['vendor_payments'] + b['paid_expenses'] + b['payroll_disbursements']
            m_op_surplus = b['collections'] - m_op_out
            m_margin = (
                ((m_op_surplus / b['collections']) * Decimal('100')).quantize(Decimal('0.1'))
                if b['collections'] > ZERO else Decimal('0.0')
            )
            last_d = calendar.monthrange(b['year'], b['month'])[1]
            monthly_breakdown.append({
                'month_key': m_key,
                'month_start': f"{b['year']:04d}-{b['month']:02d}-01",
                'month_end': f"{b['year']:04d}-{b['month']:02d}-{last_d:02d}",
                'collections': b['collections'],
                'advance_repayments': b['advance_repayments'],
                'vendor_payments': b['vendor_payments'],
                'paid_expenses': b['paid_expenses'],
                'payroll_disbursements': b['payroll_disbursements'],
                'vault_advances': b['vault_advances'],
                'total_inflows': m_in,
                'total_outflows': m_out,
                'net_cash_flow': m_in - m_out,
                'operating_surplus': m_op_surplus,
                'margin_pct': m_margin,
            })

        # Build auto-granularity Cash-Flow Trend (daily <= 45 days, monthly > 45 days) with Net line
        use_monthly_trend = (ed - sd).days > 45 and len(monthly_breakdown) > 1
        if use_monthly_trend:
            trend_series = {
                'granularity': 'monthly',
                'dates': [m['month_key'] for m in monthly_breakdown],
                'dates_meta': [
                    {'label': m['month_key'], 'start': m['month_start'], 'end': m['month_end']}
                    for m in monthly_breakdown
                ],
                'inflows': [float(m['total_inflows']) for m in monthly_breakdown],
                'outflows': [float(m['total_outflows']) for m in monthly_breakdown],
                'net': [float(m['net_cash_flow']) for m in monthly_breakdown],
            }
        else:
            all_days = sorted(set(trend_in.keys()) | set(trend_out.keys()))
            trend_series = {
                'granularity': 'daily',
                'dates': all_days,
                'dates_meta': [
                    {'label': d, 'start': d, 'end': d}
                    for d in all_days
                ],
                'inflows': [float(trend_in.get(d, ZERO)) for d in all_days],
                'outflows': [float(trend_out.get(d, ZERO)) for d in all_days],
                'net': [float(trend_in.get(d, ZERO) - trend_out.get(d, ZERO)) for d in all_days],
            }

        # Data Integrity & Reconciliation Warnings
        warnings = []
        if cash_out_payroll > ZERO and salary_voucher_overlap_total > ZERO:
            warnings.append({
                'code': 'payroll_salary_overlap',
                'tone': 'amber',
                'title': 'تنبيه تداخل محتمل بين صرف المرتبات وسندات مصروفات الرواتب',
                'detail': f"تم تسجيل صرف مرتبات ({cash_out_payroll:,.2f} ج.م) وسندات مصروفات رواتب ({salary_voucher_overlap_total:,.2f} ج.م) في نفس الفترة — يرجى المراجعة لتجنب الازدواج.",
                'url': _safe_url('accounting_expenses_list', qs_str=f"start_date={sd.isoformat()}&end_date={ed.isoformat()}&status=posted&payment_mode=paid_vault"),
                'url_label': 'مراجعة سندات المصروفات',
            })
        if pending_expenses_count > 0:
            warnings.append({
                'code': 'pending_expenses',
                'tone': 'sky',
                'title': f"سندات مصروفات بانتظار الاعتماد ({pending_expenses_count})",
                'detail': f"إجمالي {pending_expenses_total:,.2f} ج.م غير مدرجة في التدفقات النقدية الخارجة حتى اعتمادها.",
                'url': _safe_url('accounting_expenses_list', qs_str=f"start_date={sd.isoformat()}&end_date={ed.isoformat()}&status=pending_approval"),
                'url_label': 'مراجعة واعتماد المصروفات',
            })
        if hr_adj_pending_count > 0:
            warnings.append({
                'code': 'pending_hr_adjustments',
                'tone': 'violet',
                'title': f"تعديلات وظيفية قيد المراجعة ({hr_adj_pending_count})",
                'detail': "مكافآت أو بدلات أو جزاءات بانتظار الاعتماد قبل إدراجها في كشوف المرتبات.",
                'url': _safe_url('hr_adjustments_list', qs_str=f"status=pending&date_from={sd.isoformat()}&date_to={ed.isoformat()}"),
                'url_label': 'مراجعة التعديلات الوظيفية',
            })
        if excluded_reversals_count > 0:
            warnings.append({
                'code': 'excluded_reversals',
                'tone': 'slate',
                'title': f"تم استبعاد {excluded_reversals_count} سند مصروف معكوس تلقائياً",
                'detail': "جميع الحركات المعكوسة مستبعدة من التدفقات النقدية للحفاظ على دقة الأرقام.",
                'url': _safe_url('accounting_expenses_list', qs_str=f"start_date={sd.isoformat()}&end_date={ed.isoformat()}&status=reversed"),
                'url_label': 'عرض السندات المعكوسة',
            })

        # Vault summary (reuses already-fetched scoped_vaults and applies active filters)
        vaults_for_liq = list(f['scoped_vaults'])
        if not effective_active:
            vaults_for_liq = []
        else:
            if vault_ids:
                v_set = set(vault_ids)
                vaults_for_liq = [v for v in vaults_for_liq if v.id in v_set]
            if area_ids:
                a_set = set(area_ids)
                vaults_for_liq = [
                    v for v in vaults_for_liq
                    if v.area_id in a_set or (v.area_id and v.area and v.area.parent_id in a_set)
                ]
            if brick_ids:
                b_set = set(brick_ids)
                vaults_for_liq = [v for v in vaults_for_liq if v.area_id in b_set]
            if resp_ids:
                r_set = set(resp_ids)
                vaults_for_liq = [v for v in vaults_for_liq if v.assigned_user_id in r_set]
        vault_total_liquidity = sum(((v.current_balance or ZERO) for v in vaults_for_liq), ZERO)

        # Pagination for web view
        page_num = request.GET.get('page') or 1
        paginator = Paginator(unified_rows, 30)
        page_obj = paginator.get_page(page_num)

        kpis = {
            'actual_cash_inflows': actual_cash_inflows,
            'actual_cash_outflows': actual_cash_outflows,
            'net_cash_flow': net_cash_flow,
            'operating_cash_outflows': operating_cash_outflows,
            'operating_cash_surplus': operating_cash_surplus,
            'operating_margin_pct': operating_margin_pct,
            'cash_in_collections': cash_in_collections,
            'cash_in_advance_repayments': cash_in_advance_repayments,
            'cash_out_vendor_payments': cash_out_vendor_payments,
            'cash_out_expenses': cash_out_expenses,
            'cash_out_payroll': cash_out_payroll,
            'cash_out_advances': cash_out_advances,
            'non_cash_accrued_expenses': non_cash_accrued_expenses,
            'non_cash_payroll_accruals': non_cash_payroll_accruals,
            'total_non_cash_accruals': total_non_cash_accruals,
            'non_cash_customer_movements': non_cash_customer_movements,
            'non_cash_vendor_movements': non_cash_vendor_movements,
            'agreements_total': agreements_total,
            'agreements_by_status': agreements_by_status,
            'outstanding_receivables': outstanding_receivables,
            'outstanding_payables': outstanding_payables,
            'unpaid_payroll_liabilities': unpaid_payroll_liabilities,
            'outstanding_advances': outstanding_advances,
            'outstanding_vault_advances': outstanding_vault_advances,
            'outstanding_payroll_only_advances': outstanding_payroll_only_advances,
            'has_payroll_perm': has_payroll_perm,
            'has_advances_perm': has_advances_perm,
            'vault_total_liquidity': vault_total_liquidity,
            'transactions_count': len(unified_rows),
            'is_truncated': is_truncated,
            # Backwards-compatible KPI aliases
            'total_collections': cash_in_collections,
            'total_vendor_payments': cash_out_vendor_payments,
            'total_paid_expenses': cash_out_expenses,
            'total_accrued_expenses': non_cash_accrued_expenses,
            'total_operating_expenses': cash_out_expenses + non_cash_accrued_expenses,
            'expenses_posted_supplier': expenses_posted_supplier,
            'expenses_posted_customer': expenses_posted_customer,
            'expenses_posted_general': expenses_posted_general,
            'total_vendor_bills': total_vendor_bills,
            'pending_expenses_total': pending_expenses_total,
            'hr_adj_approved_rewards': hr_adj_approved_rewards,
            'hr_adj_approved_allowances': hr_adj_approved_allowances,
            'hr_adj_approved_penalties': hr_adj_approved_penalties,
            'hr_adj_approved_net': hr_adj_approved_net,
            'hr_adj_applied_rewards': hr_adj_applied_rewards,
            'hr_adj_applied_allowances': hr_adj_applied_allowances,
            'hr_adj_applied_penalties': hr_adj_applied_penalties,
            'hr_adj_applied_net': hr_adj_applied_net,
            'hr_adj_pending_count': hr_adj_pending_count,
            'net_cash_movement': net_cash_flow,
        }

        return {
            'filters': f,
            'kpis': kpis,
            'source_definitions': [
                {'code': c, 'label': l, 'authorized': c in f['authorized_sources'], 'active': c in active}
                for c, l, _p, _k in SOURCE_DEFINITIONS
            ],
            'effective_sources': sorted(effective_active),
            'is_truncated': is_truncated,
            'truncated_limits': truncated_limits,
            'unified_rows': unified_rows,
            'page_obj': page_obj,
            'trend_series': trend_series,
            'expense_categories': expense_categories_chart,
            'expense_category_rows': expense_category_rows,
            'monthly_breakdown': monthly_breakdown,
            'warnings': warnings,
            'export_columns': EXPORT_TABLE_COLUMNS,
        }

    @classmethod
    def build_export_payload(cls, request, selected_col_keys=None):
        """
        Build canonical ERPReportPDFBuilder + export_structured_report_excel payload
        matching the exact filtered Unified Financial Dashboard state.
        """
        from master_data.pdf_builder import filter_payload_columns

        data = cls.get_dashboard_data(request, include_all_rows_for_export=True)
        k = data['kpis']
        f = data['filters']
        rows = data['unified_rows']

        active_labels = [
            s['label'] for s in data['source_definitions'] if s['active']
        ]
        filter_summary = f"المصادر النشطة: {', '.join(active_labels) or 'لا يوجد'}"
        if f['search']:
            filter_summary += f" | بحث: {f['search']}"

        active_set = set(data.get('effective_sources', f['active_sources']))
        kpi_cards = [
            {
                'label': 'التدفقات النقدية الداخلة (فعلي)',
                'value': k['actual_cash_inflows'],
                'format': 'money',
                'tone': 'emerald',
                'sub': f"تحصيلات: {k['cash_in_collections']:,.2f} | سداد سلف: {k['cash_in_advance_repayments']:,.2f}",
            },
            {
                'label': 'التدفقات النقدية الخارجة (فعلي)',
                'value': k['actual_cash_outflows'],
                'format': 'money',
                'tone': 'rose',
                'sub': f"موردين: {k['cash_out_vendor_payments']:,.2f} | مصروفات: {k['cash_out_expenses']:,.2f} | مرتبات: {k['cash_out_payroll']:,.2f} | سلف: {k['cash_out_advances']:,.2f}",
            },
            {
                'label': 'صافي التدفق النقدي الفعلي',
                'value': k['net_cash_flow'],
                'format': 'money',
                'tone': 'teal' if k['net_cash_flow'] >= ZERO else 'rose',
                'sub': f"فائض تشغيلي: {k['operating_cash_surplus']:,.2f} ({k['operating_margin_pct']}%) | سيولة الخزن: {k['vault_total_liquidity']:,.2f}",
            },
            {
                'label': 'الاستحقاقات غير النقدية',
                'value': k['total_non_cash_accruals'],
                'format': 'money',
                'tone': 'amber',
                'sub': f"مصروفات مستحقة: {k['non_cash_accrued_expenses']:,.2f} | رواتب: {k['non_cash_payroll_accruals']:,.2f}",
            },
        ]
        if 'agreements' in active_set:
            kpi_cards.append({
                'label': 'التعاقدات والاتفاقيات (غير نقدي)',
                'value': k['agreements_total'],
                'format': 'money',
                'tone': 'indigo',
            })

        balance_cards = []
        if 'customer_accounts' in active_set:
            balance_cards.append({
                'label': 'ذمم العملاء القائمة',
                'value': k['outstanding_receivables'],
                'format': 'money',
                'tone': 'indigo',
            })
        if 'vendor_accounts' in active_set:
            balance_cards.append({
                'label': 'مستحقات الموردين',
                'value': k['outstanding_payables'],
                'format': 'money',
                'tone': 'rose',
            })
        if 'payrolls' in active_set:
            if k.get('has_payroll_perm'):
                balance_cards.append({
                    'label': 'مرتبات معتمدة غير منصرفة',
                    'value': k['unpaid_payroll_liabilities'],
                    'format': 'money',
                    'tone': 'amber',
                })
            if k.get('has_advances_perm'):
                balance_cards.append({
                    'label': 'سلف موظفين قائمة',
                    'value': k['outstanding_advances'],
                    'format': 'money',
                    'tone': 'slate',
                    'sub': f"خزنة: {k.get('outstanding_vault_advances', ZERO):,.2f} | خصم مرتب: {k.get('outstanding_payroll_only_advances', ZERO):,.2f}",
                })

        summary_row = {
            'tx_date': 'صافي النقدية',
            'source_label': f"{len(rows)} حركة",
            'category_label': 'داخل − خارج',
            'reference': '',
            'counterparty': (
                f"داخل: {k['actual_cash_inflows']:,.2f} | "
                f"خارج: {k['actual_cash_outflows']:,.2f} | "
                f"استحقاقات: {k['total_non_cash_accruals']:,.2f}"
            ),
            'location': '',
            'responsible': '',
            'vault_or_method': '',
            'status_label': '',
            'amount': k['net_cash_flow'],
        }

        sections = [
            {
                'kind': 'kpi_grid',
                'title': 'ملخص المؤشرات المالية والنقدية',
                'cols': 4 if len(kpi_cards) <= 4 else 3,
                'cards': kpi_cards,
            },
        ]
        if balance_cards:
            sections.append({
                'kind': 'kpi_grid',
                'title': 'الأرصدة والالتزامات القائمة',
                'cols': min(4, max(2, len(balance_cards))),
                'cards': balance_cards,
            })
        sections.append({
            'kind': 'table',
            'title': 'سجل الحركات المالية الموحد',
            'sheet_title': 'الحركات المالية الموحدة',
            'columns': EXPORT_TABLE_COLUMNS,
            'rows': rows,
            'summary_row': summary_row,
        })
        if data.get('monthly_breakdown'):
            sections.append({
                'kind': 'table',
                'title': 'التحليل الشهري للتدفقات النقدية والتشغيلية',
                'sheet_title': 'التحليل الشهري',
                'columns': [
                    {'key': 'month_key', 'header': 'الشهر', 'align': 'center', 'width': 14},
                    {'key': 'collections', 'header': 'التحصيلات', 'format': 'money', 'align': 'right', 'width': 16},
                    {'key': 'vendor_payments', 'header': 'مدفوعات الموردين', 'format': 'money', 'align': 'right', 'width': 16},
                    {'key': 'paid_expenses', 'header': 'المصروفات النقدية', 'format': 'money', 'align': 'right', 'width': 16},
                    {'key': 'payroll_disbursements', 'header': 'صرف المرتبات', 'format': 'money', 'align': 'right', 'width': 16},
                    {'key': 'operating_surplus', 'header': 'الفائض التشغيلي', 'format': 'money', 'align': 'right', 'width': 16},
                    {'key': 'net_cash_flow', 'header': 'صافي التدفق النقدي', 'format': 'money', 'align': 'right', 'width': 16},
                ],
                'rows': data['monthly_breakdown'],
                'summary_row': {
                    'month_key': 'الإجمالي',
                    'collections': k['cash_in_collections'],
                    'vendor_payments': k['cash_out_vendor_payments'],
                    'paid_expenses': k['cash_out_expenses'],
                    'payroll_disbursements': k['cash_out_payroll'],
                    'operating_surplus': k['operating_cash_surplus'],
                    'net_cash_flow': k['net_cash_flow'],
                },
            })
        if data.get('expense_category_rows'):
            sections.append({
                'kind': 'table',
                'title': 'تفصيل المصروفات النقدية حسب الفئة',
                'sheet_title': 'فئات المصروفات',
                'columns': [
                    {'key': 'name', 'header': 'فئة المصروف', 'align': 'right', 'width': 26},
                    {'key': 'count', 'header': 'عدد السندات', 'align': 'center', 'width': 14},
                    {'key': 'amount', 'header': 'الإجمالي (ج.م)', 'format': 'money', 'align': 'right', 'width': 18},
                    {'key': 'pct', 'header': 'النسبة %', 'align': 'center', 'width': 12},
                ],
                'rows': data['expense_category_rows'],
                'summary_row': {
                    'name': 'إجمالي المصروفات النقدية',
                    'count': sum(r['count'] for r in data['expense_category_rows']),
                    'amount': k['cash_out_expenses'],
                    'pct': Decimal('100.0') if k['cash_out_expenses'] > ZERO else Decimal('0.0'),
                },
            })

        payload = {
            'title': 'تقرير لوحة المعلومات المالية الموحدة',
            'subtitle': 'الفصل المحاسبي الكامل بين التدفقات النقدية الفعلية والاستحقاقات غير النقدية والمؤشرات التعاقدية',
            'period_label': f"{f['start_date'].isoformat()} ← {f['end_date'].isoformat()}",
            'filter_summary': filter_summary,
            'filename_prefix': 'WEA_Unified_Financials',
            'sections': sections,
        }
        if selected_col_keys:
            payload = filter_payload_columns(payload, selected_col_keys)
        return payload
