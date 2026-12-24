"""
Phase 2 Automated Tests: Full HR Payroll Deletion across all 6 statuses
(draft, submitted, approved, partially_paid, paid, reversed), GL/Vault/Subledger
0.00 variance reconciliation, closed period & scope guards, audit & notifications.
"""

from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounting.models import AccountingSettings, FiscalPeriod, JournalEntry
from accounting.posting_service import AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from hr.adjustment_service import AdjustmentService
from hr.models import (
    CompanyBranch,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    PayrollDisbursement,
    PayrollEntry,
    PayrollRun,
)
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from master_data.models import Area
from notifications.models import Notification
from treasury.models import Vault, VaultTransaction


class PayrollFullDeletionTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.admin = User.objects.create_superuser(
            username='pr_del_admin', email='prd@test.com', password='pass', role=self.super_role
        )
        self.gov = Area.objects.create(name='القاهرة', code='PRD_CAI', area_type='governorate')
        self.branch = CompanyBranch.objects.create(
            name='فرع رئيسي', code='PRD-HQ', area=self.gov,
            latitude=Decimal('30.044400'), longitude=Decimal('31.235700'),
        )
        self.vault = Vault.objects.create(
            name='خزنة المرتبات', vault_type='cash', current_balance=Decimal('100000.00'),
            area=self.gov, is_active=True
        )
        self.rep_vault = Vault.objects.create(
            name='عهدة المندوب', vault_type='cash', current_balance=Decimal('5000.00'),
            area=self.gov, is_active=True
        )
        self.emp = Employee.objects.create(
            employee_code='EMP-PRD-1',
            full_name='أحمد محمود',
            hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('1000.00'),
            employment_status='active',
            region=self.gov,
            assigned_branch=self.branch,
        )
        self.client.force_login(self.admin)

    def test_delete_paid_payroll_run_restores_all_vaults_advances_adjustments_and_gl_zero_variance(self):
        # 1. Create an approved reward adjustment & disbursed advance
        adj = AdjustmentService.create_adjustment(
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('500.00'),
            effective_date=date(2027, 3, 10),
            reason='مكافأة شهر مارس',
            actor=self.admin,
        )
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('2000.00'),
            installments_count=2,
            start_year=2027,
            start_month=3,
            payout_mode='vault_disbursement',
            reason='سلفة مارس',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(
            adv, vault=self.vault, disburse_date=date(2027, 3, 1), actor=self.admin
        )
        vault_after_adv = Vault.objects.get(pk=self.vault.pk).current_balance
        self.assertEqual(vault_after_adv, Decimal('98000.00'))

        # 2. Generate -> set custody offset -> Approve -> Disburse fully (status='paid')
        run = PayrollService.generate_payroll_run(year=2027, month=3, actor=self.admin)
        entry = run.entries.get(employee=self.emp)
        entry.custody_vault = self.rep_vault
        entry.save(update_fields=['custody_vault'])
        PayrollService.update_payroll_entry(
            entry,
            collection_custody_deduction=Decimal('300.00'),
            actor=self.admin,
        )
        run = PayrollService.approve_payroll_run(run, actor=self.admin)
        entry.refresh_from_db()
        self.assertEqual(entry.advance_deduction, Decimal('1000.00'))
        PayrollService.disburse_entry(
            entry,
            vault=self.vault,
            amount=entry.remaining_to_pay,
            payment_date=date(2027, 3, 31),
            actor=self.admin,
        )
        run.refresh_from_db()
        self.assertEqual(run.status, 'paid')

        # Confirm missing reason is rejected
        with self.assertRaises(ValidationError):
            PayrollService.delete_payroll_run(run, actor=self.admin, reason='')

        # 3. Full delete of PAID run
        run_pk = run.pk
        run_code = run.run_code
        snap = PayrollService.delete_payroll_run(
            run,
            actor=self.admin,
            reason='تصحيح خطأ احتساب كشف مارس',
            reversal_date=date(2027, 3, 31),
        )
        self.assertEqual(snap['previous_status'], 'paid')
        self.assertEqual(len(snap['reversed_disbursements']), 1)

        # PayrollRun, PayrollEntry, PayrollDisbursement removed
        self.assertFalse(PayrollRun.objects.filter(pk=run_pk).exists())
        self.assertFalse(PayrollEntry.objects.filter(payroll_run_id=run_pk).exists())
        self.assertEqual(PayrollDisbursement.objects.count(), 0)

        # Vaults 100% restored to exact pre-payroll balances
        self.vault.refresh_from_db()
        self.rep_vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, vault_after_adv)
        self.assertEqual(self.rep_vault.current_balance, Decimal('5000.00'))

        # Advance restored cleanly
        adv.refresh_from_db()
        self.assertEqual(adv.repaid_amount, Decimal('0.00'))
        self.assertEqual(adv.remaining_amount, Decimal('2000.00'))
        self.assertEqual(adv.status, 'disbursed')

        # Adjustment restored to approved & unlinked
        adj.refresh_from_db()
        self.assertEqual(adj.status, 'approved')
        self.assertIsNone(adj.payroll_entry_id)

        # Immutable VaultTransaction & JournalEntry records preserved
        self.assertTrue(VaultTransaction.objects.filter(reference_type='payroll_payment', is_reversed=True).exists())
        self.assertTrue(VaultTransaction.objects.filter(reference_type='payroll_payment_reversal').exists())
        self.assertTrue(VaultTransaction.objects.filter(reference_type='payroll_custody_offset_reversal').exists())
        self.assertTrue(JournalEntry.objects.filter(source_model='payrollrun', status='reversed').exists())

        # Subledger Reconciliation = 0.00 variance for Salaries Payable (2200) and Advances (1400)
        recon = FinancialReportingService.get_subledger_reconciliation()
        for row in recon:
            if row.get('account_code') in ('2200', '1400'):
                self.assertEqual(Decimal(str(row['variance'])), Decimal('0.00'), f"Variance mismatch on {row}")

        # Audit log recorded
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='PAYROLL_DELETED', record_name=run_code).exists()
        )
        # No duplicate reversal notifications
        self.assertEqual(Notification.objects.filter(event_code='hr.payroll_reversed').count(), 0)
        self.assertEqual(Notification.objects.filter(event_code='hr.disbursement_reversed').count(), 0)

    def test_delete_submitted_partially_paid_and_reversed_runs(self):
        # Submitted
        r_sub = PayrollService.generate_payroll_run(year=2027, month=4, actor=self.admin)
        PayrollRun.objects.filter(pk=r_sub.pk).update(status='submitted')
        r_sub.refresh_from_db()
        PayrollService.delete_payroll_run(r_sub, actor=self.admin)
        self.assertFalse(PayrollRun.objects.filter(pk=r_sub.pk).exists())

        # Partially paid
        r_pp = PayrollService.generate_payroll_run(year=2027, month=5, actor=self.admin)
        r_pp = PayrollService.approve_payroll_run(r_pp, actor=self.admin)
        e_pp = r_pp.entries.get(employee=self.emp)
        PayrollService.disburse_entry(e_pp, vault=self.vault, amount=Decimal('1000.00'), payment_date=date(2027, 5, 31), actor=self.admin)
        r_pp.refresh_from_db()
        self.assertEqual(r_pp.status, 'partially_paid')
        PayrollService.delete_payroll_run(r_pp, actor=self.admin, reason='حذف جزئي', reversal_date=date(2027, 5, 31))
        self.assertFalse(PayrollRun.objects.filter(pk=r_pp.pk).exists())
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('100000.00'))

        # Already reversed run can now be cleanly deleted
        r_rev = PayrollService.generate_payroll_run(year=2027, month=6, actor=self.admin)
        r_rev = PayrollService.approve_payroll_run(r_rev, actor=self.admin)
        r_rev = PayrollService.reverse_payroll_run(r_rev, actor=self.admin, reason='عكس أولي', reversal_date=date(2027, 6, 30))
        self.assertEqual(r_rev.status, 'reversed')
        PayrollService.delete_payroll_run(r_rev, actor=self.admin, reason='تنظيف كشف معكوس')
        self.assertFalse(PayrollRun.objects.filter(pk=r_rev.pk).exists())

    def test_closed_fiscal_period_blocks_deletion_atomically(self):
        run = PayrollService.generate_payroll_run(year=2027, month=7, actor=self.admin)
        run = PayrollService.approve_payroll_run(run, actor=self.admin)
        entry = run.entries.get(employee=self.emp)
        PayrollService.disburse_entry(entry, vault=self.vault, amount=Decimal('2000.00'), payment_date=date(2027, 7, 31), actor=self.admin)
        bal_before = Vault.objects.get(pk=self.vault.pk).current_balance

        fp = FiscalPeriod.objects.filter(start_date__lte=date(2027, 7, 31), end_date__gte=date(2027, 7, 31)).first()
        self.assertIsNotNone(fp)
        fp.status = 'closed'
        fp.save(update_fields=['status'])

        with self.assertRaises(ValidationError):
            PayrollService.delete_payroll_run(run, actor=self.admin, reason='محاولة بفترة مغلقة', reversal_date=date(2027, 7, 31))

        # Complete atomic rollback
        self.assertTrue(PayrollRun.objects.filter(pk=run.pk).exists())
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).current_balance, bal_before)

    def test_delete_permission_and_http_endpoint_enforcement(self):
        role_no_del = Role.objects.create(name='pr_viewer_only', display_name='PR Viewer')
        for code in ('module:hr', 'hr:payroll/view', 'hr:payroll/prepare'):
            p, _ = Permission.objects.get_or_create(codename=code, defaults={'name': code})
            role_no_del.permissions.add(p)
        RoleModuleScope.objects.create(role=role_no_del, module='hr', view_scope='all', manage_scope='all')
        u = User.objects.create_user(username='pr_no_del', password='pass', role=role_no_del)

        run = PayrollService.generate_payroll_run(year=2027, month=8, actor=self.admin)
        run = PayrollService.approve_payroll_run(run, actor=self.admin)

        self.client.force_login(u)
        resp = self.client.post(reverse('hr_payroll_delete', args=[run.pk]), {'reason': 'غير مصرح'})
        self.assertEqual(resp.status_code, 403)
        self.assertTrue(PayrollRun.objects.filter(pk=run.pk).exists())

        # SuperAdmin succeeds via POST
        self.client.force_login(self.admin)
        resp_ok = self.client.post(reverse('hr_payroll_delete', args=[run.pk]), {'reason': 'حذف مصرح به'})
        self.assertEqual(resp_ok.status_code, 302)
        self.assertFalse(PayrollRun.objects.filter(pk=run.pk).exists())
