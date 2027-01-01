"""
Unified Treasury Vault Transaction Management Orchestrator.

Centralizes:
1. O(1) batch resolution of VaultTransaction origin descriptors (category, parent record,
   URL, available actions, required permissions, and Arabic financial-impact explanations)
   for `/treasury/vault-transactions/` and `/treasury/vaults/<pk>/`.
2. Safe delegated atomic reversal (`reverse_transaction`) routing every linked
   transaction strictly through its authoritative owning service after verifying
   owning-module permissions and object-level `manage` DataScope.
3. Safe delegated deletion (`delete_linked_record`) strictly for owning business domains
   that support financially safe deletion while preserving immutable VaultTransaction
   and JournalEntry audit records.
"""

from decimal import Decimal
from typing import Dict, List, Optional

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.urls import reverse

from accounts.permissions import (
    can_user_access_object,
    has_explicit_role_permission,
    has_perm_or_admin,
)
from accounts.scope_service import ScopeResolutionService
from treasury.models import Vault, VaultTransaction, VendorPayment
from treasury.services import TreasuryService


SOURCE_CATEGORY_CHOICES = [
    ('manual', 'حركات يدوية (إيداع / صرف)'),
    ('transfer', 'تحويل بين خزن'),
    ('vendor_payment', 'سداد مورد'),
    ('collection', 'تحصيل عميل'),
    ('expense', 'مصروفات تشغيلية'),
    ('revenue', 'إيرادات أخرى'),
    ('payroll', 'مرتبات وعهد رواتب'),
    ('advance', 'سلف الموظفين'),
    ('settlement', 'تسوية تصفير خزنة'),
    ('opening', 'رصيد افتتاحي'),
    ('reversal', 'حركات عكس وتسوية'),
    ('eos', 'تسوية نهاية خدمة'),
    ('legacy', 'حركات تاريخية / أخرى'),
]

SOURCE_CATEGORY_REF_TYPES = {
    'manual': ('deposit', 'withdrawal', 'manual_entry', 'manual_adjustment'),
    'transfer': ('vault_transfer_out', 'vault_transfer_in'),
    'vendor_payment': (
        'vendor_payment',
        'vendor_payment_adjustment',
        'vendor_payment_transfer_out',
        'vendor_payment_transfer_in',
    ),
    'collection': ('customer_collection', 'collection_adjustment'),
    'expense': ('expense_voucher', 'expense_voucher_edit'),
    'revenue': ('revenue_voucher',),
    'payroll': ('payroll_payment', 'payroll_custody_offset', 'payroll_custody_offset_adjustment'),
    'advance': ('employee_advance', 'employee_advance_adjustment', 'employee_advance_repayment'),
    'settlement': ('vault_zero_balance',),
    'opening': ('opening_balance',),
    'reversal': TreasuryService.REVERSAL_REFERENCE_TYPES,
    'eos': ('eos_settlement', 'eos_custody_offset'),
}

CATEGORY_META = {
    'manual': ('حركة يدوية', 'bg-slate-100 text-slate-700 border-slate-200'),
    'transfer': ('تحويل خزن', 'bg-sky-50 text-sky-700 border-sky-200'),
    'vendor_payment': ('سداد مورد', 'bg-amber-50 text-amber-800 border-amber-200'),
    'collection': ('تحصيل عميل', 'bg-emerald-50 text-emerald-700 border-emerald-200'),
    'expense': ('مصروف تشغيلي', 'bg-rose-50 text-rose-700 border-rose-200'),
    'revenue': ('إيراد آخر', 'bg-teal-50 text-teal-700 border-teal-200'),
    'payroll': ('مرتبات', 'bg-indigo-50 text-indigo-700 border-indigo-200'),
    'advance': ('سلفة موظف', 'bg-violet-50 text-violet-700 border-violet-200'),
    'settlement': ('تصفير رصيد', 'bg-purple-50 text-purple-700 border-purple-200'),
    'opening': ('رصيد افتتاحي', 'bg-cyan-50 text-cyan-800 border-cyan-200'),
    'reversal': ('حركة عكس', 'bg-fuchsia-50 text-fuchsia-700 border-fuchsia-200'),
    'eos': ('نهاية خدمة', 'bg-orange-50 text-orange-800 border-orange-200'),
    'legacy': ('حركة تاريخية', 'bg-zinc-100 text-zinc-600 border-zinc-200'),
}


def classify_reference_type(reference_type: str) -> str:
    rt = (reference_type or '').strip()
    if rt in TreasuryService.REVERSAL_REFERENCE_TYPES:
        return 'reversal'
    for cat, types in SOURCE_CATEGORY_REF_TYPES.items():
        if cat != 'reversal' and rt in types:
            return cat
    return 'legacy'


def apply_source_category_filter(qs, selected_categories: List[str]):
    from django.db.models import Q

    if not selected_categories:
        return qs
    known_ref_types = set()
    for types in SOURCE_CATEGORY_REF_TYPES.values():
        known_ref_types.update(types)

    q = Q()
    for cat in selected_categories:
        if cat == 'legacy':
            q |= ~Q(reference_type__in=known_ref_types)
        elif cat in SOURCE_CATEGORY_REF_TYPES:
            q |= Q(reference_type__in=SOURCE_CATEGORY_REF_TYPES[cat])
    return qs.filter(q) if q else qs


class VaultTransactionOrchestrator:
    """Batch-resolves VaultTransaction management descriptors and dispatches safe mutations."""

    @classmethod
    def resolve_batch(cls, tx_list: List[VaultTransaction], user) -> Dict[int, dict]:
        """
        Resolves management metadata for every VaultTransaction in `tx_list`
        using bounded O(1) bulk queries (zero per-row N+1 queries).
        """
        if not tx_list:
            return {}

        from accounting.models import ExpenseVoucher, JournalEntry, RevenueVoucher
        from accounting.posting_service import AccountingPostingService
        from hr.models import (
            EmployeeAdvance,
            EndOfServiceSettlement,
            PayrollDisbursement,
            PayrollEntry,
        )
        from sales.models import Collection

        # Collect IDs by category for single-query batch preloading
        vp_serials = set()
        col_serials = set()
        exp_ids = set()
        rev_ids = set()
        adv_ids = set()
        payroll_tx_ids = set()
        custody_entry_ids = set()
        eos_ids = set()
        transfer_tx_ids = set()
        transfer_partner_vault_ids = set()
        tx_vault_ids = {tx.vault_id for tx in tx_list if tx.vault_id}

        for tx in tx_list:
            rt = tx.reference_type or ''
            rid = tx.reference_id
            if rt in SOURCE_CATEGORY_REF_TYPES['vendor_payment'] and rid:
                vp_serials.add(rid)
            elif rt in SOURCE_CATEGORY_REF_TYPES['collection'] and rid:
                col_serials.add(rid)
            elif rt in SOURCE_CATEGORY_REF_TYPES['expense'] and rid:
                exp_ids.add(rid)
            elif rt == 'revenue_voucher' and rid:
                rev_ids.add(rid)
            elif rt in SOURCE_CATEGORY_REF_TYPES['advance'] and rid:
                adv_ids.add(rid)
            elif rt == 'payroll_payment':
                payroll_tx_ids.add(tx.id)
                if rid:
                    custody_entry_ids.add(rid)
            elif rt in ('payroll_custody_offset', 'payroll_custody_offset_adjustment') and rid:
                custody_entry_ids.add(rid)
            elif rt in ('eos_settlement', 'eos_custody_offset') and rid:
                eos_ids.add(rid)
            elif rt in ('vault_transfer_out', 'vault_transfer_in'):
                transfer_tx_ids.add(tx.id)
                if rid:
                    transfer_partner_vault_ids.add(rid)

        # Pre-cutover check (single O(1) check per batch)
        cfg = AccountingPostingService.get_settings()
        cutover_active_date = None
        if cfg.cutover_date and JournalEntry.objects.filter(
            source_type='opening_balance',
            status='posted',
            entry_date__gte=cfg.cutover_date,
        ).exists():
            cutover_active_date = cfg.cutover_date

        # Batch-load manage-scoped vaults for user
        all_check_vault_ids = tx_vault_ids | transfer_partner_vault_ids
        manageable_vault_ids = set(
            ScopeResolutionService.get_scoped_queryset(
                Vault.objects.filter(pk__in=all_check_vault_ids), user, 'vault', 'manage'
            ).values_list('pk', flat=True)
        ) if all_check_vault_ids else set()
        owned_vault_ids = set(
            Vault.objects.filter(pk__in=all_check_vault_ids, assigned_user_id=user.id).values_list('pk', flat=True)
        ) if all_check_vault_ids and getattr(user, 'id', None) else set()
        partner_vaults_map = {
            v.id: v
            for v in Vault.objects.filter(pk__in=transfer_partner_vault_ids).only('id', 'name', 'is_active')
        } if transfer_partner_vault_ids else {}

        # Batch-load transfer counterpart links for vault_transfer_in rows
        inflow_to_outflow_map = {}
        if transfer_tx_ids:
            for out_id, in_id in VaultTransaction.objects.filter(
                paired_transaction_id__in=transfer_tx_ids
            ).values_list('id', 'paired_transaction_id'):
                inflow_to_outflow_map[in_id] = out_id

        # Batch-load owning models + manage scope IDs (O(1) per present category)
        vp_map = {}
        vp_manage_ids = set()
        vp_view_ids = set()
        if vp_serials:
            vps = list(
                VendorPayment.objects.filter(serial_num__in=vp_serials)
                .select_related('supplier', 'vault', 'purchase_order')
            )
            vp_map = {p.serial_num: p for p in vps}
            vp_pks = [p.pk for p in vps]
            if vp_pks:
                vp_view_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        VendorPayment.objects.filter(pk__in=vp_pks), user, 'vendorpayment', 'view'
                    ).values_list('pk', flat=True)
                )
                vp_manage_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        VendorPayment.objects.filter(pk__in=vp_pks), user, 'vendorpayment', 'manage'
                    ).values_list('pk', flat=True)
                )

        col_map = {}
        col_manage_ids = set()
        col_view_ids = set()
        if col_serials:
            cols = list(
                Collection.objects.filter(serial_num__in=col_serials)
                .select_related('customer', 'vault', 'sales_order')
            )
            col_map = {c.serial_num: c for c in cols}
            col_pks = [c.pk for c in cols]
            if col_pks:
                col_view_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        Collection.objects.filter(pk__in=col_pks), user, 'collection', 'view'
                    ).values_list('pk', flat=True)
                )
                col_manage_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        Collection.objects.filter(pk__in=col_pks), user, 'collection', 'manage'
                    ).values_list('pk', flat=True)
                )

        exp_map = {}
        exp_manage_ids = set()
        exp_view_ids = set()
        if exp_ids:
            exps = list(
                ExpenseVoucher.objects.filter(pk__in=exp_ids)
                .select_related('expense_type', 'vault', 'supplier', 'customer')
            )
            exp_map = {e.pk: e for e in exps}
            if exp_map:
                exp_view_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        ExpenseVoucher.objects.filter(pk__in=exp_map.keys()), user, 'expensevoucher', 'view'
                    ).values_list('pk', flat=True)
                )
                exp_manage_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        ExpenseVoucher.objects.filter(pk__in=exp_map.keys()), user, 'expensevoucher', 'manage'
                    ).values_list('pk', flat=True)
                )

        rev_map = {}
        rev_manage_ids = set()
        if rev_ids:
            revs = list(RevenueVoucher.objects.filter(pk__in=rev_ids).select_related('vault'))
            rev_map = {r.pk: r for r in revs}
            if rev_map:
                rev_manage_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        RevenueVoucher.objects.filter(pk__in=rev_map.keys()), user, 'revenuevoucher', 'manage'
                    ).values_list('pk', flat=True)
                )

        adv_map = {}
        adv_manage_ids = set()
        adv_view_ids = set()
        if adv_ids:
            advs = list(EmployeeAdvance.objects.filter(pk__in=adv_ids).select_related('employee', 'vault'))
            adv_map = {a.pk: a for a in advs}
            if adv_map:
                adv_view_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        EmployeeAdvance.objects.filter(pk__in=adv_map.keys()), user, 'employeeadvance', 'view'
                    ).values_list('pk', flat=True)
                )
                adv_manage_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        EmployeeAdvance.objects.filter(pk__in=adv_map.keys()), user, 'employeeadvance', 'manage'
                    ).values_list('pk', flat=True)
                )

        disb_by_vtx = {}
        disb_manage_ids = set()
        if payroll_tx_ids:
            disbs = list(
                PayrollDisbursement.objects.filter(vault_transaction_id__in=payroll_tx_ids)
                .select_related('payroll_entry', 'payroll_entry__employee', 'payroll_entry__payroll_run', 'vault')
            )
            disb_by_vtx = {d.vault_transaction_id: d for d in disbs}
            if disbs:
                disb_manage_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        PayrollDisbursement.objects.filter(pk__in=[d.pk for d in disbs]),
                        user, 'payrolldisbursement', 'manage',
                    ).values_list('pk', flat=True)
                )

        entry_map = {}
        entry_view_ids = set()
        if custody_entry_ids:
            entries = list(
                PayrollEntry.objects.filter(pk__in=custody_entry_ids)
                .select_related('employee', 'payroll_run')
            )
            entry_map = {e.pk: e for e in entries}
            if entry_map:
                entry_view_ids = set(
                    ScopeResolutionService.get_scoped_queryset(
                        PayrollEntry.objects.filter(pk__in=entry_map.keys()),
                        user, 'payrollentry', 'view',
                    ).values_list('pk', flat=True)
                )

        eos_map = {}
        if eos_ids:
            eos_map = {
                s.pk: s
                for s in EndOfServiceSettlement.objects.filter(pk__in=eos_ids).select_related('employee')
            }

        # Precompute permission flags once per batch
        is_super = bool(getattr(user, 'is_superuser', False) or getattr(user, 'is_super_admin', False))
        p_tx_edit = has_perm_or_admin(user, 'treasury:transactions/edit')
        p_tx_reverse = has_perm_or_admin(user, 'treasury:transactions/reverse')
        p_vault_transfer = has_perm_or_admin(user, 'treasury:vaults/transfer')
        p_vault_settle = has_explicit_role_permission(user, TreasuryService.VAULT_SETTLE_PERM)
        p_vp_list = has_perm_or_admin(user, 'treasury:payments/list')
        p_vp_edit = has_perm_or_admin(user, 'treasury:payments/edit')
        p_vp_rev = has_perm_or_admin(user, 'treasury:payments/reverse')
        p_col_list = has_perm_or_admin(user, 'sales:collections/list')
        p_col_edit = has_perm_or_admin(user, 'sales:collections/edit')
        p_col_del = has_perm_or_admin(user, 'sales:collections/delete')
        p_exp_list = has_perm_or_admin(user, 'accounting:expenses/list')
        p_exp_edit = has_perm_or_admin(user, 'accounting:expenses/edit')
        p_exp_rev = has_perm_or_admin(user, 'accounting:expenses/reverse')
        p_exp_del = has_perm_or_admin(user, 'accounting:expenses/delete')
        p_rev_rev = has_perm_or_admin(user, 'accounting:journals/reverse')
        p_pay_view = has_perm_or_admin(user, 'hr:payroll/view')
        p_pay_rev = has_perm_or_admin(user, 'hr:payroll/reverse')
        p_pay_edit_posted = has_perm_or_admin(user, 'hr:payroll/edit_posted')
        p_adv_list = has_perm_or_admin(user, 'hr:advances/list')
        p_adv_edit = has_perm_or_admin(user, 'hr:advances/edit')
        p_adv_disb = has_perm_or_admin(user, 'hr:advances/disburse')
        p_adv_del = has_perm_or_admin(user, 'hr:advances/delete')

        def _can_manage_vault(vid):
            return bool(is_super or vid in manageable_vault_ids or vid in owned_vault_ids)

        results = {}
        for tx in tx_list:
            rt = (tx.reference_type or '').strip()
            cat = classify_reference_type(rt)
            cat_label, cat_badge = CATEGORY_META.get(cat, CATEGORY_META['legacy'])

            from django.utils import timezone as _tz
            tx_date = _tz.localtime(tx.created_at).date() if tx.created_at else _tz.localdate()
            is_pre_cutover = bool(cutover_active_date and tx_date < cutover_active_date)

            info = {
                'category': cat,
                'category_label': cat_label,
                'category_badge': cat_badge,
                'parent_label': '',
                'parent_url': '',
                'is_immutable': bool(tx.is_reversed or cat == 'reversal'),
                'is_pre_cutover': is_pre_cutover,
                'can_edit': False,
                'edit_mode': None,  # 'modal_manual' | 'modal_transfer' | 'redirect'
                'edit_url': '',
                'can_reverse': False,
                'reverse_title': '',
                'reverse_warning': '',
                'can_delete': False,
                'delete_title': '',
                'delete_warning': '',
                'unavailable_reason': '',
                'transfer_src_vault_id': None,
                'transfer_dst_vault_id': None,
                'transfer_src_vault_name': '',
                'transfer_dst_vault_name': '',
                'transfer_paired': False,
            }

            if tx.is_reversed:
                info['unavailable_reason'] = 'هذه الحركة معكوسة بالفعل.'
            elif cat == 'reversal':
                info['unavailable_reason'] = 'حركة عكس / تسوية تاريخية غير قابلة للتعديل أو العكس.'

            # Resolve by category
            if cat == 'manual' and rt in TreasuryService.STANDALONE_EDITABLE_REFERENCE_TYPES:
                info['parent_label'] = (
                    'إيداع يدوي' if rt == 'deposit'
                    else ('صرف يدوي' if rt == 'withdrawal' else 'قيد خزينة يدوي')
                )
                if not tx.is_reversed and not is_pre_cutover:
                    if p_tx_edit and _can_manage_vault(tx.vault_id):
                        info['can_edit'] = True
                        info['edit_mode'] = 'modal_manual'
                        info['edit_url'] = reverse('vault_transaction_edit', kwargs={'pk': tx.id})
                    if p_tx_reverse and _can_manage_vault(tx.vault_id):
                        info['can_reverse'] = True
                        info['reverse_title'] = f"عكس الحركة النقدية #{tx.id}"
                        info['reverse_warning'] = (
                            f"سيتم إنشاء حركة عكسية بقيمة {tx.amount:,.2f} ج.م على خزنة ({tx.vault.name}) "
                            f"وموازنة الرصيد وعكس القيد المحاسبي المرتبط (إن وجد) مع الاحتفاظ بالحركة الأصلية."
                        )
                elif is_pre_cutover and not tx.is_reversed:
                    info['unavailable_reason'] = f"حركة تاريخية قبل تاريخ قطع الأرصدة ({cutover_active_date})."

            elif cat == 'opening':
                info['parent_label'] = 'رصيد افتتاحي للخزنة'
                info['is_immutable'] = True
                info['unavailable_reason'] = 'الرصيد الافتتاحي محمي ولا يُعكس أو يُعدل كحركة عادية حفاظاً على الأرصدة الافتتاحية.'

            elif cat == 'settlement':
                info['parent_label'] = f"تصفير رصيد ({tx.vault.name})"
                info['parent_url'] = reverse('vault_detail', kwargs={'pk': tx.vault_id})
                if not tx.is_reversed and not is_pre_cutover and p_tx_reverse and p_vault_settle and _can_manage_vault(tx.vault_id):
                    info['can_reverse'] = True
                    info['reverse_title'] = f"عكس تسوية تصفير الرصيد #{tx.id}"
                    info['reverse_warning'] = (
                        f"سيتم عكس تسوية تصفير رصيد خزنة ({tx.vault.name}) واستعادة الفارق "
                        f"({tx.amount:,.2f} ج.م) وعكس القيد المحاسبي المرتبط."
                    )

            elif cat == 'transfer':
                partner_v = partner_vaults_map.get(tx.reference_id)
                if rt == 'vault_transfer_out':
                    src_id, dst_id = tx.vault_id, tx.reference_id
                    src_name = tx.vault.name
                    dst_name = partner_v.name if partner_v else f"خزنة #{tx.reference_id}"
                    has_pair = bool(tx.paired_transaction_id)
                else:
                    src_id, dst_id = tx.reference_id, tx.vault_id
                    src_name = partner_v.name if partner_v else f"خزنة #{tx.reference_id}"
                    dst_name = tx.vault.name
                    has_pair = bool(tx.id in inflow_to_outflow_map)

                info['transfer_src_vault_id'] = src_id
                info['transfer_dst_vault_id'] = dst_id
                info['transfer_src_vault_name'] = src_name
                info['transfer_dst_vault_name'] = dst_name
                info['transfer_paired'] = has_pair
                info['parent_label'] = f"{src_name} ← {dst_name}"
                if partner_v:
                    info['parent_url'] = reverse('vault_detail', kwargs={'pk': partner_v.id})

                both_manageable = bool(src_id and dst_id and _can_manage_vault(src_id) and _can_manage_vault(dst_id))
                pair_resolvable = has_pair
                if not pair_resolvable and not tx.is_reversed:
                    p_out, p_in = TreasuryService.resolve_paired_transfer_legs(tx, lock=False)
                    pair_resolvable = bool(p_out and p_in)
                    info['transfer_paired'] = pair_resolvable

                if not tx.is_reversed and not is_pre_cutover:
                    if not pair_resolvable:
                        info['unavailable_reason'] = (
                            'تحويل تاريخي غير مقترن بشكل قاطع؛ لا يمكن عكسه أو تعديله تلقائياً حفاظاً على توازن الخزائن.'
                        )
                    else:
                        if p_vault_transfer and p_tx_edit and both_manageable:
                            info['can_edit'] = True
                            info['edit_mode'] = 'modal_transfer'
                            info['edit_url'] = reverse('vault_transaction_edit', kwargs={'pk': tx.id})
                        if p_vault_transfer and p_tx_reverse and both_manageable:
                            info['can_reverse'] = True
                            info['reverse_title'] = f"عكس التحويل النقدي ({src_name} ← {dst_name})"
                            info['reverse_warning'] = (
                                f"سيتم عكس طرفي التحويل معاً بقيمة {tx.amount:,.2f} ج.م: "
                                f"خصم المبلغ من ({dst_name}) ورده إلى ({src_name})، وتعليم كلتا الحركتين كمعكوستين، "
                                f"وعكس القيد المحاسبي المرتبط ذرياً."
                            )
                elif is_pre_cutover and not tx.is_reversed:
                    info['unavailable_reason'] = f"تحويل تاريخي قبل تاريخ القطع ({cutover_active_date})."

            elif cat == 'vendor_payment':
                vp = vp_map.get(tx.reference_id)
                if vp:
                    info['parent_label'] = f"سند صرف #{vp.serial_num} — {vp.supplier.name}"
                    if p_vp_list and vp.pk in vp_view_ids:
                        info['parent_url'] = f"{reverse('vendor_payments_list')}?search={vp.serial_num}"
                    if vp.is_reversed or vp.status == 'reversed':
                        info['is_immutable'] = True
                        info['unavailable_reason'] = f"سند الصرف #{vp.serial_num} معكوس بالفعل."
                    else:
                        in_manage = vp.pk in vp_manage_ids
                        if p_vp_edit and in_manage:
                            info['can_edit'] = True
                            info['edit_mode'] = 'redirect'
                            info['edit_url'] = reverse('vendor_payment_edit', kwargs={'pk': vp.pk})
                        if p_vp_rev and in_manage and _can_manage_vault(vp.vault_id):
                            info['can_reverse'] = True
                            info['reverse_title'] = f"عكس سند صرف المورد #{vp.serial_num}"
                            info['reverse_warning'] = (
                                f"سيتم عكس سند صرف المورد #{vp.serial_num} ({vp.supplier.name}) بقيمة {vp.amount:,.2f} ج.م: "
                                f"رد المبلغ إلى خزنة ({vp.vault.name})، وتحديث رصيد حساب المورد، وإعادة فتح الأقساط المسوّاة، "
                                f"وتحديث المتبقي على أمر الشراء (إن وجد)، وعكس القيد المحاسبي المرتبط."
                            )
                else:
                    info['parent_label'] = f"سند صرف #{tx.reference_id or tx.id}"
                    info['unavailable_reason'] = 'تعذر العثور على سند الصرف الأصلي.'

            elif cat == 'collection':
                col = col_map.get(tx.reference_id)
                if col:
                    info['parent_label'] = f"سند تحصيل #{col.serial_num} — {col.customer.name}"
                    if p_col_list and col.pk in col_view_ids:
                        info['parent_url'] = f"{reverse('collections_list')}?search={col.serial_num}"
                    if col.is_reversed:
                        info['is_immutable'] = True
                        info['unavailable_reason'] = f"سند التحصيل #{col.serial_num} معكوس / محذوف بالفعل."
                    else:
                        in_manage = col.pk in col_manage_ids
                        if p_col_edit and in_manage:
                            info['can_edit'] = True
                            info['edit_mode'] = 'redirect'
                            info['edit_url'] = reverse('collection_edit', kwargs={'pk': col.pk})
                        if p_col_del and in_manage and _can_manage_vault(col.vault_id):
                            info['can_reverse'] = True
                            info['reverse_title'] = f"عكس / إلغاء سند التحصيل #{col.serial_num}"
                            info['reverse_warning'] = (
                                f"سيتم عكس سند التحصيل #{col.serial_num} للعميل ({col.customer.name}) بقيمة {col.amount:,.2f} ج.م: "
                                f"خصم المبلغ من خزنة ({col.vault.name})، وإعادة المديونية لحساب العميل وأمر البيع (إن وجد)، "
                                f"وعكس القيد المحاسبي المرتبط دون حذف السجل التاريخي."
                            )
                else:
                    info['parent_label'] = f"سند تحصيل #{tx.reference_id or tx.id}"
                    info['unavailable_reason'] = 'تعذر العثور على سند التحصيل الأصلي.'

            elif cat == 'expense':
                exp = exp_map.get(tx.reference_id)
                if exp:
                    info['parent_label'] = f"{exp.voucher_number} — {exp.expense_type.name}"
                    if p_exp_list and exp.pk in exp_view_ids:
                        info['parent_url'] = f"{reverse('accounting_expenses_list')}?search={exp.voucher_number}"
                    in_manage = exp.pk in exp_manage_ids
                    if exp.status == 'posted':
                        if p_exp_edit and in_manage:
                            info['can_edit'] = True
                            info['edit_mode'] = 'redirect'
                            info['edit_url'] = reverse('accounting_expense_edit', kwargs={'pk': exp.pk})
                        if p_exp_rev and in_manage and _can_manage_vault(exp.vault_id):
                            info['can_reverse'] = True
                            info['reverse_title'] = f"عكس سند المصروف {exp.voucher_number}"
                            info['reverse_warning'] = (
                                f"سيتم عكس سند المصروف {exp.voucher_number} ({exp.expense_type.name}) بقيمة {exp.amount:,.2f} ج.م: "
                                f"رد المبلغ إلى خزنة ({exp.vault.name if exp.vault else ''}) وعكس القيد المحاسبي بالكامل."
                            )
                    elif exp.status == 'reversed':
                        info['is_immutable'] = True
                        if p_exp_del and in_manage:
                            info['can_delete'] = True
                            info['delete_title'] = f"حذف سند المصروف المعكوس {exp.voucher_number}"
                            info['delete_warning'] = (
                                f"سيتم حذف سند المصروف المعكوس ({exp.voucher_number}) نهائياً مع الاحتفاظ بحركات الخزينة "
                                f"والقيود المحاسبية العكسية كسجل تدقيق دائم."
                            )
                else:
                    info['parent_label'] = f"مصروف #{tx.reference_id or tx.id}"
                    info['unavailable_reason'] = 'سند المصروف المرتبط محذوف بعد عكسه.'

            elif cat == 'revenue':
                rev = rev_map.get(tx.reference_id)
                if rev:
                    info['parent_label'] = f"سند إيراد {rev.voucher_number}"
                    if rev.status == 'posted' and p_rev_rev and rev.pk in rev_manage_ids and _can_manage_vault(rev.vault_id):
                        info['can_reverse'] = True
                        info['reverse_title'] = f"عكس سند الإيراد {rev.voucher_number}"
                        info['reverse_warning'] = (
                            f"سيتم عكس سند الإيراد {rev.voucher_number} بقيمة {rev.amount:,.2f} ج.م: "
                            f"خصم المبلغ من خزنة ({rev.vault.name}) وعكس قيد الإيراد في الأستاذ العام."
                        )
                    elif rev.status == 'reversed':
                        info['is_immutable'] = True
                        info['unavailable_reason'] = f"سند الإيراد {rev.voucher_number} معكوس بالفعل."
                else:
                    info['parent_label'] = f"إيراد #{tx.reference_id or tx.id}"

            elif cat == 'payroll':
                if rt == 'payroll_payment':
                    disb = disb_by_vtx.get(tx.id)
                    if disb:
                        entry = disb.payroll_entry
                        run = entry.payroll_run
                        info['parent_label'] = f"صرف راتب {run.run_code} — {entry.employee.full_name}"
                        if p_pay_view and entry.pk in entry_view_ids:
                            info['parent_url'] = reverse('hr_payroll_entry_payslip', kwargs={'entry_id': entry.pk})
                        if disb.is_reversed:
                            info['is_immutable'] = True
                            info['unavailable_reason'] = 'سند صرف الراتب معكوس بالفعل.'
                        elif p_pay_rev and disb.pk in disb_manage_ids and _can_manage_vault(disb.vault_id):
                            info['can_reverse'] = True
                            info['reverse_title'] = f"عكس سند صرف راتب {entry.employee.full_name}"
                            info['reverse_warning'] = (
                                f"سيتم عكس سند صرف راتب ({entry.employee.full_name}) في كشف {run.run_code} "
                                f"بقيمة {disb.amount:,.2f} ج.م: رد المبلغ لخزنة ({disb.vault.name})، "
                                f"وتحديث المنصرف والمتبقي وحالة الصرف في كشف المرتبات، وعكس القيد المحاسبي (2200)."
                            )
                    else:
                        entry = entry_map.get(tx.reference_id)
                        if entry:
                            info['parent_label'] = f"صرف راتب {entry.payroll_run.run_code} — {entry.employee.full_name}"
                            if p_pay_view and entry.pk in entry_view_ids:
                                info['parent_url'] = reverse('hr_payroll_detail', kwargs={'pk': entry.payroll_run_id})
                        else:
                            info['parent_label'] = 'صرف راتب (كشف محذوف)'
                        info['unavailable_reason'] = 'سند الصرف غير مرتبط أو تم حذف كشف المرتبات.'
                else:
                    # payroll_custody_offset / payroll_custody_offset_adjustment
                    entry = entry_map.get(tx.reference_id)
                    if entry:
                        run = entry.payroll_run
                        info['parent_label'] = f"عهدة راتب {run.run_code} — {entry.employee.full_name}"
                        if p_pay_view and entry.pk in entry_view_ids:
                            info['parent_url'] = reverse('hr_payroll_detail', kwargs={'pk': run.pk})
                        if p_pay_edit_posted and run.status in ('approved', 'partially_paid', 'paid'):
                            info['can_edit'] = True
                            info['edit_mode'] = 'redirect'
                            info['edit_url'] = reverse('hr_payroll_detail', kwargs={'pk': run.pk})
                        info['unavailable_reason'] = 'مقاصة عهدة التحصيلات جزء من قيد استحقاق المرتبات؛ تُعدّل من شاشة كشف المرتبات.'
                    else:
                        info['parent_label'] = 'مقاصة عهدة راتب (كشف محذوف)'
                        info['unavailable_reason'] = 'كشف المرتبات المرتبط غير موجود.'

            elif cat == 'advance':
                adv = adv_map.get(tx.reference_id)
                if adv:
                    info['parent_label'] = f"سلفة {adv.advance_number} — {adv.employee.full_name}"
                    if p_adv_list and adv.pk in adv_view_ids:
                        info['parent_url'] = f"{reverse('hr_advances_list')}?search={adv.advance_number}"
                    in_manage = adv.pk in adv_manage_ids
                    if adv.status not in ('rejected', 'cancelled') and p_adv_edit and in_manage:
                        info['can_edit'] = True
                        info['edit_mode'] = 'redirect'
                        info['edit_url'] = reverse('hr_advance_edit', kwargs={'pk': adv.pk})
                    if not tx.is_reversed:
                        if rt == 'employee_advance_repayment':
                            if p_adv_disb and p_pay_rev and in_manage and _can_manage_vault(tx.vault_id):
                                info['can_reverse'] = True
                                info['reverse_title'] = f"عكس سداد نقدي للسلفة {adv.advance_number}"
                                info['reverse_warning'] = (
                                    f"سيتم عكس السداد النقدي بقيمة {tx.amount:,.2f} ج.م لسلفة ({adv.employee.full_name}): "
                                    f"خصم المبلغ من خزنة ({tx.vault.name})، وإعادة فتح الأقساط المتأثرة، وتحديث رصيد السلفة، "
                                    f"وعكس القيد المحاسبي (1400)."
                                )
                        elif rt == 'employee_advance':
                            if (
                                adv.status == 'disbursed'
                                and adv.repaid_amount == Decimal('0.00')
                                and p_adv_disb
                                and p_pay_rev
                                and in_manage
                                and _can_manage_vault(tx.vault_id)
                            ):
                                info['can_reverse'] = True
                                info['reverse_title'] = f"عكس صرف السلفة {adv.advance_number}"
                                info['reverse_warning'] = (
                                    f"سيتم عكس صرف سلفة ({adv.advance_number} — {adv.employee.full_name}) بقيمة {adv.amount:,.2f} ج.م: "
                                    f"رد المبلغ للخزنة وإلغاء السلفة وعكس القيد المحاسبي (1400)."
                                )
                            elif not info['unavailable_reason']:
                                info['unavailable_reason'] = 'السلفة بها أقساط مسددة؛ يمكنك تعديلها أو حذفها بالكامل عبر إدارة السلف.'
                        else:
                            info['unavailable_reason'] = 'حركة تسوية تعديل سلفة؛ يتم التحكم بها من خلال تعديل أو حذف السلفة الأصلية.'
                    if p_adv_del and in_manage:
                        info['can_delete'] = True
                        info['delete_title'] = f"حذف السلفة {adv.advance_number} وعكس آثارها"
                        info['delete_warning'] = (
                            f"سيتم حذف السلفة ({adv.advance_number} — {adv.employee.full_name}) وعكس صرفها وأي سداد نقدي "
                            f"مرتبط بها ذرياً (يُرفض الحذف تلقائياً إذا كانت مرتبطة بكشف مرتبات معتمد أو تسوية نهاية خدمة)."
                        )
                else:
                    info['parent_label'] = f"سلفة موظف #{tx.reference_id or tx.id} (محذوفة)"
                    info['unavailable_reason'] = 'السلفة الأصلية تم حذفها وعكس آثارها المالية.'

            elif cat == 'eos':
                eos = eos_map.get(tx.reference_id)
                info['parent_label'] = (
                    f"تسوية نهاية خدمة {eos.settlement_number} — {eos.employee.full_name}"
                    if eos else f"تسوية نهاية خدمة #{tx.reference_id or tx.id}"
                )
                info['is_immutable'] = True
                info['unavailable_reason'] = (
                    'تسوية نهاية الخدمة تجمع بين خزنة الصرف وعهدة المندوب واسترداد السلف ولا يمكن عكس طرف واحد منها منفرداً.'
                )

            else:
                # Legacy / imported / unclassified historical row -> fail-closed unless blank manual ref
                info['parent_label'] = rt or 'حركة يدوية تاريخية'
                if rt == '' and not tx.is_reversed and not is_pre_cutover and p_tx_reverse and _can_manage_vault(tx.vault_id):
                    info['can_reverse'] = True
                    info['reverse_title'] = f"عكس الحركة النقدية #{tx.id}"
                    info['reverse_warning'] = (
                        f"سيتم إنشاء حركة عكسية بقيمة {tx.amount:,.2f} ج.م "
                        f"على خزنة ({tx.vault.name}) مع الاحتفاظ بالحركة الأصلية."
                    )
                elif is_pre_cutover and not tx.is_reversed:
                    info['unavailable_reason'] = f"حركة تاريخية قبل تاريخ قطع الأرصدة ({cutover_active_date})."
                elif not tx.is_reversed:
                    info['is_immutable'] = True
                    info['unavailable_reason'] = (
                        f"حركة تاريخية / غير مصنفة ({rt}) محمية ضد العكس المنفرد حفاظاً على توازن الدفاتر."
                    )

            results[tx.id] = info

        return results

    @classmethod
    def reverse_transaction(cls, tx: VaultTransaction, user, reason: str = '', request=None) -> dict:
        """
        Centralized safe reversal dispatcher for `/treasury/vault-transactions/<pk>/reverse/`.
        Enforces exact owning-module permissions, object-level `manage` DataScope,
        and delegates strictly to the authoritative domain service.
        Returns a summary dict with `message` and `reversal_id` (when applicable).
        """
        from accounting.models import ExpenseVoucher, RevenueVoucher
        from accounting.posting_service import AccountingPostingService
        from accounting.services import ExpenseService, RevenueService
        from hr.models import EmployeeAdvance, PayrollDisbursement
        from hr.payroll_service import EmployeeAdvanceService, PayrollService
        from sales.models import Collection
        from sales.services import CollectionService

        rt = (tx.reference_type or '').strip()
        cat = classify_reference_type(rt)
        clean_reason = (reason or '').strip()

        if tx.is_reversed:
            raise ValidationError(f"الحركة #{tx.id} معكوسة بالفعل مسبقاً.")
        if cat == 'reversal':
            raise ValidationError("لا يمكن عكس حركة عكس / تسوية سابقة.")
        if cat == 'opening':
            raise ValidationError("لا يمكن عكس قيد الرصيد الافتتاحي للخزنة بشكل منفرد حفاظاً على توازن الأرصدة الافتتاحية.")

        def _user_can_manage_vault(vault_obj_or_id):
            vid = vault_obj_or_id.pk if hasattr(vault_obj_or_id, 'pk') else vault_obj_or_id
            if not vid:
                return False
            if getattr(user, 'is_superuser', False) or getattr(user, 'is_super_admin', False):
                return True
            if ScopeResolutionService.get_scoped_queryset(
                Vault.objects.filter(pk=vid), user, 'vault', 'manage'
            ).exists():
                return True
            return Vault.objects.filter(pk=vid, assigned_user_id=getattr(user, 'id', None)).exists()

        can_exceed_vault = has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)

        # 1. Standalone manual & settlement transactions -> TreasuryService.reverse_vault_transaction
        if cat in ('manual', 'settlement', 'legacy'):
            if rt not in TreasuryService.STANDALONE_REVERSIBLE_REFERENCE_TYPES:
                raise ValidationError(
                    f"لا يمكن عكس حركة خزينة ذات مرجع غير قياسي ({rt}) بشكل منفرد حفاظاً على سلامة الدفاتر."
                )
            if tx.transaction_type == 'settlement':
                if not (
                    has_perm_or_admin(user, 'treasury:transactions/reverse')
                    and has_explicit_role_permission(user, TreasuryService.VAULT_SETTLE_PERM)
                ):
                    raise PermissionDenied("عكس تسوية تصفير رصيد الخزنة يتطلب صلاحية عكس الحركات وصلاحية تصفير رصيد الخزنة.")
                if not can_user_access_object(user, tx.vault, 'settle'):
                    raise PermissionDenied("لا يمكنك عكس تسوية خزنة خارج نطاق صلاحياتك.")
            else:
                if not has_perm_or_admin(user, 'treasury:transactions/reverse'):
                    raise PermissionDenied("ليس لديك صلاحية عكس حركات الخزينة.")
                if not can_user_access_object(user, tx.vault, 'reverse'):
                    raise PermissionDenied("لا يمكنك عكس حركة خزنة خارج نطاق صلاحياتك.")
            rev = TreasuryService.reverse_vault_transaction(
                tx_id=tx.id,
                user=user,
                reason=clean_reason or 'عكس حركة خزينة',
                allow_negative_vault_balance=can_exceed_vault,
            )
            return {
                'message': f"تم عكس الحركة #{tx.id} بنجاح بحركة تسوية عكسية #{rev.id}.",
                'reversal_id': rev.id,
            }

        # 2. Paired internal vault transfer -> TreasuryService.reverse_vault_transfer
        if cat == 'transfer':
            if not (
                has_perm_or_admin(user, 'treasury:vaults/transfer')
                and has_perm_or_admin(user, 'treasury:transactions/reverse')
            ):
                raise PermissionDenied("عكس التحويل بين الخزن يتطلب صلاحيتي التحويل بين الخزن وعكس الحركات.")
            rev_dst, rev_src = TreasuryService.reverse_vault_transfer(
                tx_id=tx.id,
                user=user,
                reason=clean_reason or 'عكس تحويل بين خزن',
                allow_negative_vault_balance=can_exceed_vault,
                request=request,
            )
            return {
                'message': f"تم عكس التحويل النقدي بالكامل (حركتا العكس #{rev_dst.id} و #{rev_src.id}) واستعادة رصيد كلتا الخزنتين.",
                'reversal_id': rev_src.id,
            }

        # 3. Supplier payment -> TreasuryService.reverse_vendor_payment
        if cat == 'vendor_payment':
            if not has_perm_or_admin(user, 'treasury:payments/reverse'):
                raise PermissionDenied("عكس سند صرف مورد يتطلب صلاحية عكس سندات صرف الموردين (treasury:payments/reverse).")
            vp = VendorPayment.objects.select_related('supplier', 'vault', 'purchase_order').filter(
                serial_num=tx.reference_id
            ).first()
            if not vp:
                raise ValidationError("تعذر العثور على سند صرف المورد المرتبط بهذه الحركة.")
            if not (can_user_access_object(user, vp, 'manage') and _user_can_manage_vault(vp.vault_id)):
                raise PermissionDenied("سند صرف المورد أو الخزنة خارج نطاق إدارتك.")
            TreasuryService.reverse_vendor_payment(vp, user, reason=clean_reason or 'عكس سند صرف مورد من سجل حركات الخزن')
            return {
                'message': f"تم عكس سند صرف المورد #{vp.serial_num} ({vp.supplier.name}) واستعادة رصيد الخزنة وحساب المورد والأقساط بنجاح.",
                'reversal_id': vp.serial_num,
            }

        # 4. Customer collection -> CollectionService.reverse_collection
        if cat == 'collection':
            if not has_perm_or_admin(user, 'sales:collections/delete'):
                raise PermissionDenied("عكس سند تحصيل عميل يتطلب صلاحية حذف/عكس سندات التحصيل (sales:collections/delete).")
            col = Collection.objects.select_related('customer', 'vault', 'sales_order').filter(
                serial_num=tx.reference_id
            ).first()
            if not col:
                raise ValidationError("تعذر العثور على سند التحصيل المرتبط بهذه الحركة.")
            if not (can_user_access_object(user, col, 'manage') and _user_can_manage_vault(col.vault_id)):
                raise PermissionDenied("سند التحصيل أو الخزنة خارج نطاق صلاحياتك.")
            CollectionService.reverse_collection(
                col,
                user,
                reason=clean_reason or 'عكس سند تحصيل من سجل حركات الخزن',
                action_label='delete',
                allow_negative_vault_balance=can_exceed_vault,
                request=request,
            )
            return {
                'message': f"تم عكس سند التحصيل #{col.serial_num} للعميل ({col.customer.name}) وتحديث رصيد الخزنة وحساب العميل بنجاح.",
                'reversal_id': col.serial_num,
            }

        # 5. Operating expense -> ExpenseService.reverse_expense
        if cat == 'expense':
            if not has_perm_or_admin(user, 'accounting:expenses/reverse'):
                raise PermissionDenied("عكس سند مصروف يتطلب صلاحية عكس المصروفات (accounting:expenses/reverse).")
            exp = ExpenseVoucher.objects.select_related('expense_type', 'vault', 'journal_entry').filter(
                pk=tx.reference_id
            ).first()
            if not exp:
                raise ValidationError("تعذر العثور على سند المصروف المرتبط بهذه الحركة.")
            if not (can_user_access_object(user, exp, 'manage') and (not exp.vault_id or _user_can_manage_vault(exp.vault_id))):
                raise PermissionDenied("سند المصروف أو الخزنة خارج نطاق صلاحياتك.")
            from django.utils import timezone as _tz
            open_rev_date = AccountingPostingService.resolve_open_posting_date(
                max(_tz.localdate(), exp.expense_date)
            )
            ExpenseService.reverse_expense(
                exp, user, reason=clean_reason or 'عكس مصروف من سجل حركات الخزن',
                reversal_date=open_rev_date, request=request,
            )
            return {
                'message': f"تم عكس سند المصروف {exp.voucher_number} ورد المبلغ للخزنة وعكس القيد المحاسبي بنجاح.",
                'reversal_id': exp.pk,
            }

        # 6. Revenue voucher -> RevenueService.reverse_revenue
        if cat == 'revenue':
            if not has_perm_or_admin(user, 'accounting:journals/reverse'):
                raise PermissionDenied("عكس سند الإيراد يتطلب صلاحية عكس القيود المحاسبية (accounting:journals/reverse).")
            rev = RevenueVoucher.objects.select_related('vault', 'journal_entry').filter(pk=tx.reference_id).first()
            if not rev:
                raise ValidationError("تعذر العثور على سند الإيراد المرتبط بهذه الحركة.")
            if not (can_user_access_object(user, rev, 'manage') and _user_can_manage_vault(rev.vault_id)):
                raise PermissionDenied("سند الإيراد أو الخزنة خارج نطاق صلاحياتك.")
            from django.utils import timezone as _tz
            can_exceed = has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
            open_rev_date = AccountingPostingService.resolve_open_posting_date(max(_tz.localdate(), rev.revenue_date))
            RevenueService.reverse_revenue(
                rev, user, reason=clean_reason or 'عكس سند إيراد',
                reversal_date=open_rev_date, allow_negative_vault_balance=can_exceed, request=request,
            )
            return {
                'message': f"تم عكس سند الإيراد {rev.voucher_number} وتحديث الخزنة والأستاذ العام بنجاح.",
                'reversal_id': rev.pk,
            }

        # 7. HR Payroll Disbursement -> PayrollService.reverse_disbursement
        if cat == 'payroll':
            if rt != 'payroll_payment':
                raise ValidationError(
                    "حركة مقاصة عهدة التحصيلات جزء من استحقاق كشف المرتبات ولا يمكن عكسها منفردة؛ "
                    "يرجى تعديل قسيمة الراتب أو عكس كشف المرتبات من شاشة المرتبات."
                )
            if not has_perm_or_admin(user, 'hr:payroll/reverse'):
                raise PermissionDenied("عكس سند صرف راتب يتطلب صلاحية عكس المرتبات (hr:payroll/reverse).")
            disb = PayrollDisbursement.objects.select_related(
                'payroll_entry', 'payroll_entry__payroll_run', 'payroll_entry__employee', 'vault'
            ).filter(vault_transaction_id=tx.id).first()
            if not disb:
                raise ValidationError("تعذر العثور على سند صرف الراتب المرتبط بهذه الحركة.")
            if not (
                can_user_access_object(user, disb.payroll_entry.payroll_run, 'manage')
                and can_user_access_object(user, disb, 'manage')
                and _user_can_manage_vault(disb.vault_id)
            ):
                raise PermissionDenied("سند صرف الراتب أو الخزنة خارج نطاق صلاحياتك.")
            from django.utils import timezone as _tz
            open_rev_date = AccountingPostingService.resolve_open_posting_date(max(_tz.localdate(), disb.payment_date))
            PayrollService.reverse_disbursement(
                disb, actor=user, reason=clean_reason or 'عكس صرف راتب من سجل حركات الخزن',
                reversal_date=open_rev_date, request=request,
            )
            return {
                'message': (
                    f"تم عكس سند صرف راتب ({disb.payroll_entry.employee.full_name}) بقيمة {disb.amount:,.2f} ج.م "
                    f"ورد المبلغ للخزنة وتحديث كشف المرتبات بنجاح."
                ),
                'reversal_id': disb.pk,
            }

        # 8. HR Employee Advances -> EmployeeAdvanceService
        if cat == 'advance':
            if not (
                has_perm_or_admin(user, 'hr:advances/disburse')
                and has_perm_or_admin(user, 'hr:payroll/reverse')
            ):
                raise PermissionDenied("عكس حركات السلف يتطلب صلاحيتي صرف السلف وعكس المرتبات.")
            adv = EmployeeAdvance.objects.select_related('employee', 'vault').filter(pk=tx.reference_id).first()
            if not adv:
                raise ValidationError("تعذر العثور على السلفة المرتبطة بهذه الحركة.")
            if not (can_user_access_object(user, adv, 'manage') and _user_can_manage_vault(tx.vault_id)):
                raise PermissionDenied("السلفة أو الخزنة خارج نطاق صلاحياتك.")
            from django.utils import timezone as _tz
            can_exceed = has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
            open_rev_date = AccountingPostingService.resolve_open_posting_date(max(_tz.localdate(), adv.advance_date))
            if rt == 'employee_advance_repayment':
                EmployeeAdvanceService.reverse_cash_repayment(
                    adv,
                    vault_tx_id=tx.id,
                    actor=user,
                    reason=clean_reason or 'عكس سداد نقدي لسلفة من سجل حركات الخزن',
                    reversal_date=open_rev_date,
                    allow_negative_vault_balance=can_exceed,
                    request=request,
                )
                return {
                    'message': f"تم عكس السداد النقدي للسلفة {adv.advance_number} وتحديث الخزنة والأقساط بنجاح.",
                    'reversal_id': adv.pk,
                }
            if rt == 'employee_advance':
                EmployeeAdvanceService.reverse_advance_disbursement(
                    adv,
                    actor=user,
                    reason=clean_reason or 'عكس صرف سلفة من سجل حركات الخزن',
                    reversal_date=open_rev_date,
                    request=request,
                )
                return {
                    'message': f"تم عكس صرف السلفة {adv.advance_number} ورد المبلغ للخزنة وعكس القيد المحاسبي بنجاح.",
                    'reversal_id': adv.pk,
                }
            raise ValidationError("حركة تعديل السلفة لا تُعكس بشكل منفرد؛ يرجى تعديل السلفة الأصلية أو حذفها من شاشة السلف.")

        if cat == 'eos':
            raise ValidationError(
                "تسوية نهاية الخدمة لا تدعم العكس المنفرد من حركات الخزن لارتباطها بعهدة المندوب واسترداد السلف والقيود المركبة."
            )

        raise ValidationError("نوع الحركة غير مدعوم للعكس التلقائي.")

    @classmethod
    def delete_linked_record(cls, tx: VaultTransaction, user, reason: str = '', request=None) -> dict:
        """
        Delegates deletion strictly to owning domain services that support safe
        deletion while preserving immutable VaultTransaction & JournalEntry rows.
        Never physically deletes a VaultTransaction.
        """
        from accounting.models import ExpenseVoucher
        from accounting.services import ExpenseService
        from hr.models import EmployeeAdvance
        from hr.payroll_service import EmployeeAdvanceService
        from sales.models import Collection
        from sales.services import CollectionService

        rt = (tx.reference_type or '').strip()
        cat = classify_reference_type(rt)
        clean_reason = (reason or '').strip()

        if cat == 'expense':
            if not has_perm_or_admin(user, 'accounting:expenses/delete'):
                raise PermissionDenied("حذف سند المصروف المعكوس يتطلب صلاحية حذف المصروفات (accounting:expenses/delete).")
            exp = ExpenseVoucher.objects.filter(pk=tx.reference_id).first()
            if not exp:
                raise ValidationError("سند المصروف غير موجود أو تم حذفه مسبقاً.")
            if not can_user_access_object(user, exp, 'manage'):
                raise PermissionDenied("سند المصروف خارج نطاق صلاحياتك.")
            v_num = ExpenseService.delete_reversed_expense(exp, user, request=request)
            return {'message': f"تم حذف سند المصروف المعكوس ({v_num}) بنجاح مع الاحتفاظ بسجل الحركات التاريخي."}

        if cat == 'advance':
            if not has_perm_or_admin(user, 'hr:advances/delete'):
                raise PermissionDenied("حذف السلفة يتطلب صلاحية حذف السلف (hr:advances/delete).")
            adv = EmployeeAdvance.objects.select_related('employee', 'vault').filter(pk=tx.reference_id).first()
            if not adv:
                raise ValidationError("السلفة غير موجودة أو تم حذفها مسبقاً.")
            if not can_user_access_object(user, adv, 'manage'):
                raise PermissionDenied("السلفة خارج نطاق صلاحياتك.")
            can_exceed = has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
            snap = EmployeeAdvanceService.delete_advance(
                adv,
                actor=user,
                reason=clean_reason,
                allow_negative_vault_balance=can_exceed,
                request=request,
            )
            return {'message': f"تم حذف السلفة ({snap['advance_number']}) وعكس آثارها المالية بنجاح."}

        if cat == 'collection':
            if not has_perm_or_admin(user, 'sales:collections/delete'):
                raise PermissionDenied("حذف / عكس سند التحصيل يتطلب صلاحية sales:collections/delete.")
            col = Collection.objects.select_related('customer', 'vault').filter(serial_num=tx.reference_id).first()
            if not col:
                raise ValidationError("سند التحصيل غير موجود.")
            if not can_user_access_object(user, col, 'manage'):
                raise PermissionDenied("سند التحصيل خارج نطاق صلاحياتك.")
            can_exceed = has_explicit_role_permission(user, TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
            CollectionService.reverse_collection(
                col,
                user,
                reason=clean_reason or 'حذف وعكس سند التحصيل',
                action_label='delete',
                allow_negative_vault_balance=can_exceed,
                request=request,
            )
            return {'message': f"تم حذف وعكس سند التحصيل #{col.serial_num} بنجاح."}

        raise ValidationError(
            "حركات الخزينة قيود مالية غير قابلة للحذف المباشر؛ استخدم العكس المالي أو التعديل المعتمد للحفاظ على توازن الدفاتر."
        )
