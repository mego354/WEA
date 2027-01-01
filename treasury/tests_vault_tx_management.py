"""
Comprehensive tests for Unified Treasury Vault Transaction Management:
- Complete linked-transaction blocklist & pre-cutover protection
- Standalone manual vault transaction editing & reverse-only permission fix
- Paired vault transfer FK, legacy pairing/ambiguity protection, reversal & editing
- Delegated reversal/deletion for VendorPayment, Collection, ExpenseVoucher,
  RevenueVoucher, PayrollDisbursement, and EmployeeAdvance
- Original VaultTransaction is_reversed synchronization
- Cross-period open posting dates (Decision 2), GL reconciliation, RBAC/DataScope, and O(1) queries
"""

from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounting.models import AccountingSettings, FiscalPeriod, JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService, FiscalPeriodService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService, RevenueService
from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from contacts.models import Contact
from hr.models import CompanyBranch, Employee, EmployeeAdvance
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from master_data.models import Area, ExpenseType
from sales.models import Collection, CustomerAccount
from sales.services import CollectionService
from treasury.models import Vault, VaultTransaction, VendorAccount, VendorPayment
from treasury.services import TreasuryService, VaultService
from treasury.transaction_orchestrator import VaultTransactionOrchestrator


class TreasuryVaultTransactionManagementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts(force=True)

    def setUp(self):
        self.cfg = AccountingSettings.get_settings()
        self.cfg.auto_post_operational_entries = True
        self.cfg.cutover_date = date(2020, 1, 1)
        self.cfg.save(update_fields=['auto_post_operational_entries', 'cutover_date'])

        self.cairo = Area.objects.create(name='القاهرة', code='TX-CAIRO', area_type='governorate')
        self.giza = Area.objects.create(name='الجيزة', code='TX-GIZA', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر', code='TX-NASR', area_type='subarea', parent=self.cairo)
        self.dokki = Area.objects.create(name='الدقي', code='TX-DOKKI', area_type='subarea', parent=self.giza)

        self.role_super = Role.objects.get(name='superadmin')
        self.role_manager = Role.objects.get(name='manager')
        self.superadmin = User.objects.create_superuser(
            username='tx_super', email='tx_super@wea.test', password='pw',
            name='مدير أعلى', role=self.role_super,
        )
        self.cairo_mgr = User.objects.create_user(
            username='tx_cairo_mgr', email='tx_cm@wea.test', password='pw',
            name='مدير القاهرة', role=self.role_manager,
        )
        self.cairo_mgr.assigned_areas.add(self.cairo)

        self.vault_a = Vault.objects.create(
            name='خزنة القاهرة الرئيسية', vault_type='cash', area=self.cairo, current_balance=Decimal('50000.00')
        )
        self.vault_b = Vault.objects.create(
            name='خزنة البنك الأهلي', vault_type='bank', area=self.cairo, current_balance=Decimal('20000.00')
        )
        self.vault_giza = Vault.objects.create(
            name='خزنة الجيزة', vault_type='cash', area=self.giza, current_balance=Decimal('15000.00')
        )

        self.supplier = Contact.objects.create(
            name='مورد الأدوية المتحد', is_supplier=True, is_customer=False, status='customer',
            area=self.cairo, brick=self.nasr,
        )
        self.customer = Contact.objects.create(
            name='صيدلية الأمل', is_customer=True, is_supplier=False, status='customer',
            area=self.cairo, brick=self.nasr,
        )
        self.exp_type = ExpenseType.objects.filter(is_active=True, gl_account__isnull=False).first()

        self.client = Client()
        self.client.force_login(self.superadmin)

    # ------------------------------------------------------------------
    # 1. Blocklist Hardening & Pre-Cutover Protection
    # ------------------------------------------------------------------
    def test_blocklist_rejects_all_linked_adjustment_and_opening_types(self):
        """Central reverse_vault_transaction must reject every linked, adjustment, opening, and reversal type."""
        blocked_types = [
            'opening_balance',
            'vault_transfer_out',
            'vault_transfer_in',
            'vault_transfer_reversal',
            'vendor_payment',
            'vendor_payment_adjustment',
            'vendor_payment_transfer_out',
            'vendor_payment_transfer_in',
            'customer_collection',
            'collection_adjustment',
            'expense_voucher',
            'expense_voucher_edit',
            'revenue_voucher',
            'employee_advance',
            'employee_advance_adjustment',
            'employee_advance_repayment',
            'payroll_payment',
            'payroll_custody_offset',
            'payroll_custody_offset_adjustment',
            'eos_settlement',
            'eos_custody_offset',
            'manual_adjustment',
            'reversal',
        ]
        for ref_type in blocked_types:
            tx = VaultTransaction.objects.create(
                vault=self.vault_a,
                transaction_type='outflow',
                amount=Decimal('100.00'),
                running_balance=self.vault_a.current_balance,
                reference_type=ref_type,
                description=f'test {ref_type}',
                created_by=self.superadmin,
            )
            with self.assertRaises(ValidationError, msg=f"reference_type={ref_type} must be blocked"):
                TreasuryService.reverse_vault_transaction(tx_id=tx.id, user=self.superadmin, reason='اختبار')

    def test_pre_cutover_vault_transaction_protected_when_opening_balance_posted(self):
        """Decision 2: Historical VT dated before active cutover opening JE cannot be edited or reversed."""
        today = timezone.localdate()
        self.cfg.cutover_date = today
        self.cfg.save(update_fields=['cutover_date'])
        AccountingPostingService.post_journal_entry(
            entry_date=today,
            description='رصيد افتتاحي للقطع',
            lines_data=[
                {'account': '1110', 'debit': Decimal('1000.00'), 'credit': Decimal('0.00')},
                {'account': '3300', 'debit': Decimal('0.00'), 'credit': Decimal('1000.00')},
            ],
            user=self.superadmin,
            source_type='opening_balance',
            allow_control_account=True,
        )
        old_tx = TreasuryService.deposit_funds(
            self.vault_a, Decimal('500.00'), self.superadmin, 'إيداع قديم'
        )
        old_dt = timezone.now() - timedelta(days=5)
        VaultTransaction.objects.filter(pk=old_tx.pk).update(created_at=old_dt)

        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(tx_id=old_tx.pk, user=self.superadmin, reason='محاولة')
        with self.assertRaises(ValidationError):
            TreasuryService.update_manual_vault_transaction(
                old_tx.pk, self.superadmin, amount=Decimal('600.00'), reason='تعديل قديم'
            )

    # ------------------------------------------------------------------
    # 2. Standalone Manual Transaction Edit & Reverse-Only Permission Fix
    # ------------------------------------------------------------------
    def test_reverse_only_role_can_reverse_standalone_tx_without_withdraw_perm(self):
        """Fix verification: user with treasury:transactions/reverse ONLY (no create/transfer/payment) can reverse standalone tx."""
        rev_role = Role.objects.create(name='custom_reverser', display_name='مراجع عكس', is_active=True)
        perms = Permission.objects.filter(
            codename__in=['module:treasury', 'treasury:transactions/list', 'treasury:transactions/reverse']
        )
        rev_role.permissions.set(perms)
        RoleModuleScope.objects.create(role=rev_role, module='treasury', view_scope='all', manage_scope='all')
        reverser = User.objects.create_user(
            username='tx_rev_only', email='tx_rev@wea.test', password='pw', role=rev_role
        )

        dep_tx = TreasuryService.deposit_funds(self.vault_a, Decimal('1200.00'), self.superadmin, 'إيداع اختباري')
        self.client.force_login(reverser)
        resp = self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': dep_tx.pk}), {'reason': 'تصحيح'})
        self.assertEqual(resp.status_code, 302)
        dep_tx.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.assertTrue(dep_tx.is_reversed)
        self.assertEqual(self.vault_a.current_balance, Decimal('50000.00'))

    def test_manual_transaction_edit_amount_and_cross_vault_preserves_immutability_and_gl(self):
        """Editing a manual deposit via reverse-and-repost updates vaults, GL 3400, and keeps original immutable."""
        dep = TreasuryService.deposit_funds(self.vault_a, Decimal('2000.00'), self.superadmin, 'إيداع مبدئي')
        self.vault_a.refresh_from_db()
        self.assertEqual(self.vault_a.current_balance, Decimal('52000.00'))

        new_tx = TreasuryService.update_manual_vault_transaction(
            dep.pk,
            self.superadmin,
            amount=Decimal('3500.00'),
            vault=self.vault_b,
            description='إيداع معدل في البنك',
            reason='تصحيح الخزنة والمبلغ',
        )
        dep.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()

        self.assertTrue(dep.is_reversed)
        self.assertIsNotNone(dep.reversal_transaction)
        self.assertFalse(new_tx.is_reversed)
        self.assertEqual(new_tx.vault_id, self.vault_b.id)
        self.assertEqual(new_tx.amount, Decimal('3500.00'))
        self.assertEqual(self.vault_a.current_balance, Decimal('50000.00'))
        self.assertEqual(self.vault_b.current_balance, Decimal('23500.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VAULT_TRANSACTION_UPDATED', record_id=str(new_tx.pk)).exists())
        # Old JE reversed, new JE posted for 3500
        self.assertFalse(JournalEntry.objects.filter(source_model='vaulttransaction', source_id=dep.pk, status='posted').exists())
        self.assertTrue(JournalEntry.objects.filter(source_model='vaulttransaction', source_id=new_tx.pk, status='posted', total_debit=Decimal('3500.00')).exists())

    def test_manual_transaction_cross_period_reversal_in_closed_period(self):
        """Decision 2: Reversing a tx whose original FiscalPeriod is closed posts reversal in current open period."""
        today = timezone.localdate()
        prev_month_date = (today.replace(day=1) - timedelta(days=1))
        FiscalPeriodService.ensure_fiscal_year(prev_month_date.year)
        dep = TreasuryService.deposit_funds(
            self.vault_a, Decimal('1000.00'), self.superadmin, 'إيداع شهر سابق', transaction_date=prev_month_date
        )
        closed_fp = FiscalPeriodService.get_period_for_date(prev_month_date)
        FiscalPeriodService.close_period(closed_fp, self.superadmin)

        rev = TreasuryService.reverse_vault_transaction(tx_id=dep.pk, user=self.superadmin, reason='عكس عابر للفترات')
        dep.refresh_from_db()
        self.assertTrue(dep.is_reversed)
        self.assertEqual(rev.amount, Decimal('1000.00'))
        # Closed period stays closed; reversing JE posted in today's open period
        closed_fp.refresh_from_db()
        self.assertEqual(closed_fp.status, 'closed')
        rev_je = JournalEntry.objects.filter(source_type='reversal', status='posted').order_by('-id').first()
        self.assertIsNotNone(rev_je)
        self.assertEqual(rev_je.entry_date, today)

    # ------------------------------------------------------------------
    # 3. Paired Vault Transfers: Pairing, Reversal, Editing & Ambiguity Guard
    # ------------------------------------------------------------------
    def test_paired_vault_transfer_reverse_from_either_leg_and_edit(self):
        out_tx, in_tx = TreasuryService.transfer_funds(
            self.vault_a, self.vault_b, Decimal('4000.00'), self.superadmin, notes='تمويل بنك'
        )
        self.assertEqual(out_tx.paired_transaction_id, in_tx.id)
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.assertEqual(self.vault_a.current_balance, Decimal('46000.00'))
        self.assertEqual(self.vault_b.current_balance, Decimal('24000.00'))

        # Edit from the INFLOW leg (change amount 4000 -> 6000 and dest vault_b -> vault_giza)
        new_out, new_in = TreasuryService.update_vault_transfer(
            in_tx.pk,
            self.superadmin,
            source_vault=self.vault_a,
            destination_vault=self.vault_giza,
            amount=Decimal('6000.00'),
            reason='تعديل الوجهة والمبلغ',
        )
        out_tx.refresh_from_db()
        in_tx.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.vault_giza.refresh_from_db()

        self.assertTrue(out_tx.is_reversed)
        self.assertTrue(in_tx.is_reversed)
        self.assertEqual(new_out.paired_transaction_id, new_in.id)
        self.assertEqual(self.vault_a.current_balance, Decimal('44000.00'))
        self.assertEqual(self.vault_b.current_balance, Decimal('20000.00'))
        self.assertEqual(self.vault_giza.current_balance, Decimal('21000.00'))

        # Reverse the new transfer from the INFLOW leg via orchestrated HTTP POST
        resp = self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': new_in.pk}), {'reason': 'إلغاء التحويل'})
        self.assertEqual(resp.status_code, 302)
        new_out.refresh_from_db()
        new_in.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.vault_giza.refresh_from_db()
        self.assertTrue(new_out.is_reversed)
        self.assertTrue(new_in.is_reversed)
        self.assertEqual(self.vault_a.current_balance, Decimal('50000.00'))
        self.assertEqual(self.vault_giza.current_balance, Decimal('15000.00'))
        self.assertFalse(JournalEntry.objects.filter(source_model='vaulttransaction', source_id=new_out.pk, status='posted').exists())

        # Repeated reversal blocked
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transfer(new_out.pk, self.superadmin, reason='مكرر')

    def test_transfer_reversal_blocks_ambiguous_legacy_pair_and_insufficient_dest_balance(self):
        # 1. Ambiguous legacy unpaired transfers (2 identical pairs at exact same timestamp)
        t1_out = VaultTransaction.objects.create(
            vault=self.vault_a, transaction_type='outflow', amount=Decimal('500.00'),
            running_balance=Decimal('49500.00'), reference_type='vault_transfer_out',
            reference_id=self.vault_b.id, description='legacy 1', created_by=self.superadmin,
        )
        t1_in = VaultTransaction.objects.create(
            vault=self.vault_b, transaction_type='inflow', amount=Decimal('500.00'),
            running_balance=Decimal('20500.00'), reference_type='vault_transfer_in',
            reference_id=self.vault_a.id, description='legacy 1', created_by=self.superadmin,
        )
        t2_out = VaultTransaction.objects.create(
            vault=self.vault_a, transaction_type='outflow', amount=Decimal('500.00'),
            running_balance=Decimal('49000.00'), reference_type='vault_transfer_out',
            reference_id=self.vault_b.id, description='legacy 2', created_by=self.superadmin,
        )
        t2_in = VaultTransaction.objects.create(
            vault=self.vault_b, transaction_type='inflow', amount=Decimal('500.00'),
            running_balance=Decimal('21000.00'), reference_type='vault_transfer_in',
            reference_id=self.vault_a.id, description='legacy 2', created_by=self.superadmin,
        )
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transfer(t1_out.pk, self.superadmin, reason='غامض')

        # 2. Insufficient destination balance blocks reversal
        out_tx, in_tx = TreasuryService.transfer_funds(self.vault_a, self.vault_b, Decimal('10000.00'), self.superadmin)
        Vault.objects.filter(pk=self.vault_b.pk).update(current_balance=Decimal('100.00'))
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transfer(out_tx.pk, self.superadmin, reason='رصيد غير كاف')

    def test_transfer_reversal_enforces_manage_scope_on_both_vaults(self):
        """Cairo manager cannot reverse a transfer touching Giza vault."""
        perm_list = Permission.objects.filter(
            codename__in=['module:treasury', 'treasury:vaults/transfer', 'treasury:transactions/reverse', 'treasury:transactions/list']
        )
        self.role_manager.permissions.add(*perm_list)
        out_tx, _ = TreasuryService.transfer_funds(self.vault_a, self.vault_giza, Decimal('1000.00'), self.superadmin)
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transfer(out_tx.pk, self.cairo_mgr, reason='خارج النطاق')

    # ------------------------------------------------------------------
    # 4. Delegated Linked Reversals, Deletions & Original VT is_reversed Sync
    # ------------------------------------------------------------------
    def test_delegated_vendor_payment_and_collection_reversals_mark_original_vtx_reversed(self):
        # Vendor payment + edit -> delegated reverse
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier, vault=self.vault_a, amount=Decimal('3000.00'), user=self.superadmin
        )
        TreasuryService.update_vendor_payment(vp, self.superadmin, amount=Decimal('3500.00'), reason='زيادة')
        orig_vp_vtx = VaultTransaction.objects.get(reference_type='vendor_payment', reference_id=vp.serial_num)
        adj_vp_vtx = VaultTransaction.objects.get(reference_type='vendor_payment_adjustment', reference_id=vp.serial_num)

        resp = self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': orig_vp_vtx.pk}), {'reason': 'عكس مورد'})
        self.assertEqual(resp.status_code, 302)
        vp.refresh_from_db()
        orig_vp_vtx.refresh_from_db()
        adj_vp_vtx.refresh_from_db()
        self.assertTrue(vp.is_reversed)
        self.assertTrue(orig_vp_vtx.is_reversed)
        self.assertTrue(adj_vp_vtx.is_reversed)
        self.vault_a.refresh_from_db()
        self.assertEqual(self.vault_a.current_balance, Decimal('50000.00'))

        # Customer collection + edit -> delegated reverse
        col = CollectionService.record_collection(
            customer=self.customer, vault=self.vault_a, amount=Decimal('2500.00'), user=self.superadmin
        )
        CollectionService.update_collection(col, self.superadmin, amount=Decimal('2800.00'), reason='تعديل')
        orig_col_vtx = VaultTransaction.objects.get(reference_type='customer_collection', reference_id=col.serial_num)
        adj_col_vtx = VaultTransaction.objects.get(reference_type='collection_adjustment', reference_id=col.serial_num)

        resp = self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': orig_col_vtx.pk}), {'reason': 'عكس تحصيل'})
        self.assertEqual(resp.status_code, 302)
        col.refresh_from_db()
        orig_col_vtx.refresh_from_db()
        adj_col_vtx.refresh_from_db()
        self.assertTrue(col.is_reversed)
        self.assertTrue(orig_col_vtx.is_reversed)
        self.assertTrue(adj_col_vtx.is_reversed)
        self.vault_a.refresh_from_db()
        self.assertEqual(self.vault_a.current_balance, Decimal('50000.00'))

    def test_delegated_expense_revenue_advance_and_payroll_disbursement_workflows(self):
        today = timezone.localdate()
        # 1. Expense reverse + post-reversal delete
        exp = ExpenseService.create_expense(
            expense_date=today, expense_type=self.exp_type, amount=Decimal('800.00'),
            description='مصروف إداري', payment_mode='paid_vault', vault=self.vault_a, user=self.superadmin,
        )
        exp_vtx = exp.vault_transaction
        self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': exp_vtx.pk}), {'reason': 'عكس مصروف'})
        exp.refresh_from_db()
        exp_vtx.refresh_from_db()
        self.assertEqual(exp.status, 'reversed')
        self.assertTrue(exp_vtx.is_reversed)

        self.client.post(reverse('vault_transaction_delete', kwargs={'pk': exp_vtx.pk}), {'reason': 'حذف معكوس'})
        # Voucher deleted, immutable VT preserved!
        from accounting.models import ExpenseVoucher
        self.assertFalse(ExpenseVoucher.objects.filter(pk=exp.pk).exists())
        self.assertTrue(VaultTransaction.objects.filter(pk=exp_vtx.pk).exists())

        # 2. Revenue reverse
        rev = RevenueService.create_revenue(
            revenue_date=today, amount=Decimal('600.00'), description='إيراد متنوع', vault=self.vault_a, user=self.superadmin
        )
        self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': rev.vault_transaction_id}), {'reason': 'عكس إيراد'})
        rev.refresh_from_db()
        self.assertEqual(rev.status, 'reversed')

        # 3. Employee Advance disbursement reversal + cash repayment reversal
        emp = Employee.objects.create(
            employee_code='EMP-TX-1', full_name='موظف سلف', hiring_date=today - timedelta(days=90),
            basic_salary=Decimal('10000.00'), region=self.cairo, employment_status='active',
        )
        adv = EmployeeAdvanceService.create_advance(
            employee=emp, amount=Decimal('2000.00'), installments_count=2,
            start_year=today.year, start_month=today.month, reason='سلفة', actor=self.superadmin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.vault_a, actor=self.superadmin)
        EmployeeAdvanceService.record_cash_repayment(adv, vault=self.vault_a, amount=Decimal('500.00'), actor=self.superadmin)
        repay_vtx = VaultTransaction.objects.get(reference_type='employee_advance_repayment', reference_id=adv.pk)

        self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': repay_vtx.pk}), {'reason': 'عكس سداد سلفة'})
        adv.refresh_from_db()
        self.assertEqual(adv.repaid_amount, Decimal('0.00'))

        # Now disburse reversal works cleanly
        self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': adv.vault_transaction_id}), {'reason': 'عكس صرف سلفة'})
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'cancelled')

        # 4. Payroll disbursement delegated reversal
        run = PayrollService.generate_payroll_run(year=today.year, month=today.month, actor=self.superadmin)
        PayrollService.approve_payroll_run(run, actor=self.superadmin)
        entry = run.entries.get(employee=emp)
        disb = PayrollService.disburse_entry(entry, vault=self.vault_a, amount=Decimal('4000.00'), actor=self.superadmin)

        self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': disb.vault_transaction_id}), {'reason': 'عكس صرف راتب'})
        disb.refresh_from_db()
        entry.refresh_from_db()
        run.refresh_from_db()
        self.assertTrue(disb.is_reversed)
        self.assertEqual(entry.paid_amount, Decimal('0.00'))
        self.assertEqual(entry.payment_status, 'unpaid')
        self.assertEqual(run.status, 'approved')

    # ------------------------------------------------------------------
    # 5. Cross-Module Security & Bounded Query Performance
    # ------------------------------------------------------------------
    def test_treasury_reverse_perm_alone_cannot_reverse_expense_or_collection_or_payroll(self):
        rev_only_role = Role.objects.create(name='treasury_only_rev', display_name='خزنة فقط', is_active=True)
        rev_only_role.permissions.set(Permission.objects.filter(
            codename__in=['module:treasury', 'treasury:transactions/list', 'treasury:transactions/reverse']
        ))
        RoleModuleScope.objects.create(role=rev_only_role, module='treasury', view_scope='all', manage_scope='all')
        t_user = User.objects.create_user(username='t_only', email='t_only@wea.test', password='pw', role=rev_only_role)

        exp = ExpenseService.create_expense(
            expense_date=timezone.localdate(), expense_type=self.exp_type, amount=Decimal('200.00'),
            description='مصروف محمي', payment_mode='paid_vault', vault=self.vault_a, user=self.superadmin,
        )
        col = CollectionService.record_collection(
            customer=self.customer, vault=self.vault_a, amount=Decimal('300.00'), user=self.superadmin,
        )
        col_vtx = VaultTransaction.objects.get(reference_type='customer_collection', reference_id=col.serial_num)

        self.client.force_login(t_user)
        r_exp = self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': exp.vault_transaction_id}), {'reason': 'محاولة'})
        r_col = self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': col_vtx.pk}), {'reason': 'محاولة'})
        self.assertEqual(r_exp.status_code, 403)
        self.assertEqual(r_col.status_code, 403)

    def test_vault_transactions_list_batch_resolver_bounded_queries_and_ui(self):
        TreasuryService.deposit_funds(self.vault_a, Decimal('100.00'), self.superadmin, 'يدوي')
        TreasuryService.transfer_funds(self.vault_a, self.vault_b, Decimal('200.00'), self.superadmin)
        TreasuryService.record_vendor_payment(self.supplier, self.vault_a, Decimal('300.00'), self.superadmin)
        CollectionService.record_collection(self.customer, self.vault_a, Decimal('400.00'), self.superadmin)

        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        # Prime user permission cache before comparing O(1) scaling (5 rows vs 25+ rows)
        self.superadmin.has_permission('treasury:transactions/reverse')

        txs_small = list(VaultTransaction.objects.select_related('vault', 'created_by', 'paired_transaction').all())
        with CaptureQueriesContext(connection) as ctx_small:
            meta_small = VaultTransactionOrchestrator.resolve_batch(txs_small, self.superadmin)
        self.assertEqual(len(meta_small), len(txs_small))

        # Add 16 more rows across multiple types and verify query count does NOT scale with row count (0 N+1)
        for i in range(4):
            TreasuryService.deposit_funds(self.vault_a, Decimal('10.00'), self.superadmin, f'يدوي {i}')
            TreasuryService.transfer_funds(self.vault_a, self.vault_b, Decimal('20.00'), self.superadmin)
            TreasuryService.record_vendor_payment(self.supplier, self.vault_a, Decimal('30.00'), self.superadmin)
            CollectionService.record_collection(self.customer, self.vault_a, Decimal('40.00'), self.superadmin)

        txs_large = list(VaultTransaction.objects.select_related('vault', 'created_by', 'paired_transaction').all())
        self.assertGreaterEqual(len(txs_large), 20)
        with CaptureQueriesContext(connection) as ctx_large:
            meta_large = VaultTransactionOrchestrator.resolve_batch(txs_large, self.superadmin)
        self.assertEqual(len(meta_large), len(txs_large))
        self.assertLessEqual(len(ctx_large), len(ctx_small))
        self.assertLessEqual(len(ctx_large), 15)

        resp = self.client.get(reverse('vault_transactions_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'المصدر / المرجع')
        self.assertContains(resp, 'تحويل خزن')
        self.assertContains(resp, 'سداد مورد')
        self.assertContains(resp, 'تحصيل عميل')

        # Source category filter + Excel export parity + vault_detail badge
        resp_flt = self.client.get(reverse('vault_transactions_list') + '?source_category=transfer')
        self.assertEqual(resp_flt.status_code, 200)
        resp_exp = self.client.get(reverse('vault_transactions_export') + '?source_category=transfer')
        self.assertEqual(resp_exp.status_code, 200)
        resp_vd = self.client.get(reverse('vault_detail', kwargs={'pk': self.vault_a.pk}))
        self.assertEqual(resp_vd.status_code, 200)
        self.assertContains(resp_vd, 'المصدر')

    def test_http_edit_manual_and_transfer_endpoints_and_custody_offset_remains_blocked(self):
        dep = TreasuryService.deposit_funds(self.vault_a, Decimal('500.00'), self.superadmin, 'إيداع HTTP')
        r_edit = self.client.post(
            reverse('vault_transaction_edit', kwargs={'pk': dep.pk}),
            {
                'amount': '750.00',
                'vault_id': str(self.vault_b.pk),
                'description': 'إيداع مصحح عبر HTTP',
                'reason': 'تصحيح خزنة ومبلغ',
            },
        )
        self.assertEqual(r_edit.status_code, 302)
        dep.refresh_from_db()
        self.assertTrue(dep.is_reversed)
        self.vault_b.refresh_from_db()
        self.assertEqual(self.vault_b.current_balance, Decimal('20750.00'))

        out_tx, _in_tx = TreasuryService.transfer_funds(self.vault_a, self.vault_b, Decimal('400.00'), self.superadmin)
        r_tr = self.client.post(
            reverse('vault_transaction_edit', kwargs={'pk': out_tx.pk}),
            {
                'amount': '600.00',
                'source_vault': str(self.vault_a.pk),
                'destination_vault': str(self.vault_b.pk),
                'description': 'تحويل معدل عبر HTTP',
                'reason': 'تعديل قيمة التحويل',
            },
        )
        self.assertEqual(r_tr.status_code, 302)
        out_tx.refresh_from_db()
        self.assertTrue(out_tx.is_reversed)

        # Cross-scope IDOR attempt by Cairo manager on Giza vault tx must fail (403/404)
        giza_dep = TreasuryService.deposit_funds(self.vault_giza, Decimal('100.00'), self.superadmin, 'جيزة')
        self.client.force_login(self.cairo_mgr)
        r_idor = self.client.post(
            reverse('vault_transaction_edit', kwargs={'pk': giza_dep.pk}),
            {'amount': '200.00', 'vault': str(self.vault_giza.pk), 'reason': 'اختراق'},
        )
        self.assertIn(r_idor.status_code, (403, 404))

        # Payroll custody offset remains blocked from isolated reversal even for superadmin
        self.client.force_login(self.superadmin)
        custody_tx = VaultTransaction.objects.create(
            vault=self.vault_a, transaction_type='withdrawal', amount=Decimal('150.00'),
            running_balance=self.vault_a.current_balance,
            reference_type='payroll_custody_offset', reference_id=999,
            created_by=self.superadmin,
        )
        r_cust = self.client.post(
            reverse('vault_transaction_reverse', kwargs={'pk': custody_tx.pk}),
            {'reason': 'محاولة عكس عهدة'},
        )
        self.assertEqual(r_cust.status_code, 302)
        custody_tx.refresh_from_db()
        self.assertFalse(custody_tx.is_reversed)

    def test_delegated_delete_for_reversed_expense_and_eligible_advance(self):
        exp = ExpenseService.create_expense(
            expense_date=timezone.localdate(), expense_type=self.exp_type, amount=Decimal('300.00'),
            description='مصروف قابل للحذف', payment_mode='paid_vault', vault=self.vault_a, user=self.superadmin,
        )
        # First reverse via orchestrator endpoint, then delete via orchestrator delete endpoint
        r_rev = self.client.post(
            reverse('vault_transaction_reverse', kwargs={'pk': exp.vault_transaction_id}),
            {'reason': 'عكس قبل الحذف'},
        )
        self.assertEqual(r_rev.status_code, 302)
        r_del = self.client.post(
            reverse('vault_transaction_delete', kwargs={'pk': exp.vault_transaction_id}),
            {'reason': 'حذف السند المعكوس'},
        )
        self.assertEqual(r_del.status_code, 302)
        from accounting.models import ExpenseVoucher
        self.assertFalse(ExpenseVoucher.objects.filter(pk=exp.pk).exists())
        # Ledger VaultTransaction remains immutable in history
        self.assertTrue(VaultTransaction.objects.filter(pk=exp.vault_transaction_id, is_reversed=True).exists())

    def test_unknown_reference_type_fails_closed_and_vp_revenue_require_own_perms(self):
        """Phase 3 hardening: unknown ref types fail closed; treasury:transactions/reverse cannot reverse VP or Revenue."""
        unk_tx = VaultTransaction.objects.create(
            vault=self.vault_a, transaction_type='inflow', amount=Decimal('50.00'),
            running_balance=self.vault_a.current_balance,
            reference_type='unclassified_external_sync', reference_id=77,
            description='حركة غير مصنفة', created_by=self.superadmin,
        )
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(tx_id=unk_tx.pk, user=self.superadmin, reason='اختبار')

        meta = VaultTransactionOrchestrator.resolve_batch([unk_tx], self.superadmin)[unk_tx.pk]
        self.assertFalse(meta['can_reverse'])
        self.assertFalse(meta['can_edit'])
        self.assertTrue(meta['is_immutable'])

        # User with ONLY treasury:transactions/reverse MUST NOT reverse VendorPayment or RevenueVoucher
        rev_only_role = Role.objects.create(name='tx_rev_strict_role', display_name='عكس فقط صارم', is_active=True)
        rev_only_role.permissions.add(*Permission.objects.filter(
            codename__in=['module:treasury', 'treasury:transactions/list', 'treasury:transactions/reverse']
        ))
        RoleModuleScope.objects.create(role=rev_only_role, module='treasury', view_scope='all', manage_scope='all')
        RoleModuleScope.objects.create(role=rev_only_role, module='accounting', view_scope='all', manage_scope='all')
        strict_u = User.objects.create_user(username='strict_rev_u', email='sr@wea.test', password='pw', role=rev_only_role)

        vp = TreasuryService.record_vendor_payment(self.supplier, self.vault_a, Decimal('250.00'), self.superadmin)
        vp_vtx = VaultTransaction.objects.get(reference_type='vendor_payment', reference_id=vp.serial_num)
        rev_v = RevenueService.create_revenue(
            revenue_date=timezone.localdate(), amount=Decimal('150.00'),
            description='إيراد محمي', vault=self.vault_a, user=self.superadmin,
        )
        rev_vtx = VaultTransaction.objects.get(reference_type='revenue_voucher', reference_id=rev_v.pk)

        strict_meta = VaultTransactionOrchestrator.resolve_batch([vp_vtx, rev_vtx], strict_u)
        self.assertFalse(strict_meta[vp_vtx.pk]['can_reverse'])
        self.assertFalse(strict_meta[rev_vtx.pk]['can_reverse'])

        self.client.force_login(strict_u)
        self.assertEqual(
            self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': vp_vtx.pk}), {'reason': 'اختبار'}).status_code,
            403,
        )
        self.assertEqual(
            self.client.post(reverse('vault_transaction_reverse', kwargs={'pk': rev_vtx.pk}), {'reason': 'اختبار'}).status_code,
            403,
        )

    def test_ambiguous_legacy_transfer_hides_ui_actions_in_resolve_batch(self):
        """Ambiguous unpaired legacy transfer legs must not expose clickable Edit/Reverse buttons."""
        t1_out = VaultTransaction.objects.create(
            vault=self.vault_a, transaction_type='outflow', amount=Decimal('333.00'),
            running_balance=Decimal('49667.00'), reference_type='vault_transfer_out',
            reference_id=self.vault_b.id, created_by=self.superadmin,
        )
        VaultTransaction.objects.create(
            vault=self.vault_b, transaction_type='inflow', amount=Decimal('333.00'),
            running_balance=Decimal('20333.00'), reference_type='vault_transfer_in',
            reference_id=self.vault_a.id, created_by=self.superadmin,
        )
        VaultTransaction.objects.create(
            vault=self.vault_a, transaction_type='outflow', amount=Decimal('333.00'),
            running_balance=Decimal('49334.00'), reference_type='vault_transfer_out',
            reference_id=self.vault_b.id, created_by=self.superadmin,
        )
        VaultTransaction.objects.create(
            vault=self.vault_b, transaction_type='inflow', amount=Decimal('333.00'),
            running_balance=Decimal('20666.00'), reference_type='vault_transfer_in',
            reference_id=self.vault_a.id, created_by=self.superadmin,
        )
        meta = VaultTransactionOrchestrator.resolve_batch([t1_out], self.superadmin)[t1_out.pk]
        self.assertFalse(meta['can_edit'])
        self.assertFalse(meta['can_reverse'])
        self.assertIn('غير مقترن', meta['unavailable_reason'])

    def test_balance_exceeding_permission_allows_reversing_transfer_manual_and_collection_on_negative_vault(self):
        """
        Reproduces user report: reversing a 1,000 EGP vault transfer (or manual deposit /
        collection / edit) when destination vault is already negative (-5,850 EGP) succeeds
        when the user holds explicit `treasury:payments/allow_vault_balance_exceeding`
        and fails cleanly without it (no SuperAdmin auto-bypass).
        """
        out_tx, in_tx = TreasuryService.transfer_funds(
            self.vault_a, self.vault_b, Decimal('1000.00'), self.superadmin, notes='تحويل للخزنة الرئيسية'
        )
        # Simulate destination vault already in deficit (-5,850.00 EGP)
        Vault.objects.filter(pk=self.vault_b.pk).update(current_balance=Decimal('-5850.00'))

        # 1. Remove explicit overdraft permission from superadmin -> HTTP reverse MUST fail cleanly
        exceed_perm = Permission.objects.get(codename=TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)
        self.role_super.permissions.remove(exceed_perm)
        actor_no_exceed = User.objects.get(pk=self.superadmin.pk)
        self.client.force_login(actor_no_exceed)

        r_blocked = self.client.post(
            reverse('vault_transaction_reverse', kwargs={'pk': out_tx.pk}),
            {'reason': 'محاولة عكس بدون صلاحية التجاوز'},
        )
        self.assertEqual(r_blocked.status_code, 302)
        out_tx.refresh_from_db()
        in_tx.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.assertFalse(out_tx.is_reversed)
        self.assertFalse(in_tx.is_reversed)
        self.assertEqual(self.vault_b.current_balance, Decimal('-5850.00'))

        # 2. Grant explicit overdraft permission -> HTTP reverse MUST succeed (-5850 -> -6850) + audit!
        self.role_super.permissions.add(exceed_perm)
        actor_with_exceed = User.objects.get(pk=self.superadmin.pk)
        self.client.force_login(actor_with_exceed)

        bal_a_before = Vault.objects.get(pk=self.vault_a.pk).current_balance
        r_ok = self.client.post(
            reverse('vault_transaction_reverse', kwargs={'pk': out_tx.pk}),
            {'reason': 'عكس تحويل مع صلاحية تجاوز الرصيد'},
        )
        self.assertEqual(r_ok.status_code, 302)
        out_tx.refresh_from_db()
        in_tx.refresh_from_db()
        self.vault_a.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.assertTrue(out_tx.is_reversed)
        self.assertTrue(in_tx.is_reversed)
        self.assertEqual(self.vault_a.current_balance, bal_a_before + Decimal('1000.00'))
        self.assertEqual(self.vault_b.current_balance, Decimal('-6850.00'))
        audit = SecurityAuditLog.objects.filter(action_type='VAULT_TRANSFER_REVERSED', record_id=str(out_tx.id)).latest('id')
        self.assertTrue(audit.new_values.get('vault_balance_exceeded'))
        self.assertEqual(audit.new_values.get('overdraft_amount'), '6850.00')
        self.assertEqual(audit.new_values.get('override_permission_used'), TreasuryService.VAULT_BALANCE_EXCEEDING_PERM)

        # 3. Standalone manual deposit reversal & collection reversal on negative vault also succeed with perm
        dep = TreasuryService.deposit_funds(self.vault_b, Decimal('500.00'), actor_with_exceed, 'إيداع على عجز')
        # vault_b is now -6350.00; reversing 500 deposit brings it back to -6850.00
        r_dep = self.client.post(
            reverse('vault_transaction_reverse', kwargs={'pk': dep.pk}),
            {'reason': 'عكس إيداع على خزنة سالبة'},
        )
        self.assertEqual(r_dep.status_code, 302)
        dep.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.assertTrue(dep.is_reversed)
        self.assertEqual(self.vault_b.current_balance, Decimal('-6850.00'))

        col = CollectionService.record_collection(self.customer, self.vault_b, Decimal('400.00'), actor_with_exceed)
        col_vtx = VaultTransaction.objects.get(reference_type='customer_collection', reference_id=col.serial_num)
        r_col = self.client.post(
            reverse('vault_transaction_reverse', kwargs={'pk': col_vtx.pk}),
            {'reason': 'عكس تحصيل على خزنة سالبة'},
        )
        self.assertEqual(r_col.status_code, 302)
        col.refresh_from_db()
        col_vtx.refresh_from_db()
        self.vault_b.refresh_from_db()
        self.assertTrue(col.is_reversed)
        self.assertTrue(col_vtx.is_reversed)
        self.assertEqual(self.vault_b.current_balance, Decimal('-6850.00'))
