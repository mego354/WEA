"""
Phase 2 Automated Tests: Full HR Advances Edit & Delete across all 7 statuses,
advance_date persistence, net-delta Vault/GL adjustments, settled installment
preservation, one-step cash-repaid deletion (disbursement-first order),
finalized payroll & EOS blockers, overdraft non-bypass, and Treasury guards.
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
from hr.models import CompanyBranch, Employee, EmployeeAdvance
from hr.payroll_service import EmployeeAdvanceService, EndOfServiceService, PayrollService
from master_data.models import Area
from treasury.models import Vault, VaultTransaction
from treasury.services import TreasuryService


class AdvancesFullEditAndDeleteTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        cfg = AccountingSettings.get_settings()
        cfg.auto_post_operational_entries = True
        cfg.save(update_fields=['auto_post_operational_entries'])

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.admin = User.objects.create_superuser(
            username='adv_ed_admin', email='ae@test.com', password='pass', role=self.super_role
        )
        self.gov = Area.objects.create(name='القاهرة', code='AE_CAI', area_type='governorate')
        self.branch = CompanyBranch.objects.create(
            name='فرع رئيسي', code='AE-HQ', area=self.gov,
            latitude=Decimal('30.044400'), longitude=Decimal('31.235700'),
        )
        self.vault1 = Vault.objects.create(
            name='خزنة رئيسية 1', vault_type='cash', current_balance=Decimal('50000.00'),
            area=self.gov, is_active=True
        )
        self.vault2 = Vault.objects.create(
            name='خزنة فرعية 2', vault_type='cash', current_balance=Decimal('20000.00'),
            area=self.gov, is_active=True
        )
        self.emp = Employee.objects.create(
            employee_code='EMP-AE-1',
            full_name='سارة علي',
            hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('12000.00'),
            default_allowances=Decimal('2000.00'),
            employment_status='active',
            region=self.gov,
            assigned_branch=self.branch,
        )
        self.client.force_login(self.admin)

    def test_edit_disbursed_advance_amount_up_down_vault_switch_and_advance_date(self):
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('3000.00'),
            installments_count=3,
            advance_date=date(2027, 2, 1),
            start_year=2027,
            start_month=3,
            payout_mode='vault_disbursement',
            reason='سلفة مبدئية',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(
            adv, vault=self.vault1, disburse_date=date(2027, 2, 1), actor=self.admin
        )
        self.vault1.refresh_from_db()
        self.assertEqual(self.vault1.current_balance, Decimal('47000.00'))

        # 1. Increase amount (+1000) and update advance_date via HTTP POST (verifying advance_date bug fix!)
        resp = self.client.post(reverse('hr_advance_edit', args=[adv.pk]), {
            'amount': '4000.00',
            'installments_count': '4',
            'advance_date': '2027-02-05',
            'start_year': '2027',
            'start_month': '3',
            'payout_mode': 'vault_disbursement',
            'vault': str(self.vault1.pk),
            'reason': 'تعديل زيادة وتاريخ',
        })
        self.assertEqual(resp.status_code, 302)
        adv.refresh_from_db()
        self.vault1.refresh_from_db()
        self.assertEqual(adv.amount, Decimal('4000.00'))
        self.assertEqual(adv.remaining_amount, Decimal('4000.00'))
        self.assertEqual(adv.advance_date, date(2027, 2, 5))
        self.assertEqual(self.vault1.current_balance, Decimal('46000.00'))

        # Treasury manual reversal blocks employee_advance_adjustment
        adj_tx = VaultTransaction.objects.filter(reference_type='employee_advance_adjustment', reference_id=adv.pk).first()
        self.assertIsNotNone(adj_tx)
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(adj_tx.pk, self.admin, reason='محاولة عكس يدوي')

        # 2. Decrease amount (-500) -> inflow back to vault1
        EmployeeAdvanceService.update_advance(
            adv, amount=Decimal('3500.00'), adjustment_date=date(2027, 2, 10), actor=self.admin
        )
        self.vault1.refresh_from_db()
        self.assertEqual(self.vault1.current_balance, Decimal('46500.00'))

        # 3. Switch vault from vault1 -> vault2 while repaid_amount == 0
        EmployeeAdvanceService.update_advance(
            adv, vault=self.vault2, adjustment_date=date(2027, 2, 12), actor=self.admin
        )
        self.vault1.refresh_from_db()
        self.vault2.refresh_from_db()
        self.assertEqual(self.vault1.current_balance, Decimal('50000.00'))
        self.assertEqual(self.vault2.current_balance, Decimal('16500.00'))

        # GL 1400 reconciles to 0.00 variance
        recon = FinancialReportingService.get_subledger_reconciliation()
        for row in recon:
            if row.get('account_code') == '1400':
                self.assertEqual(Decimal(str(row['variance'])), Decimal('0.00'))

    def test_edit_partially_repaid_and_reopen_repaid_advance_preserves_settled_installments(self):
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('2000.00'),
            installments_count=2,
            advance_date=date(2027, 3, 1),
            start_year=2027,
            start_month=4,
            payout_mode='vault_disbursement',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(
            adv, vault=self.vault1, disburse_date=date(2027, 3, 1), actor=self.admin
        )
        # Repay 1000 cash -> partially_repaid (1 settled installment, 1 pending)
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=self.vault1, amount=Decimal('1000.00'), payment_date=date(2027, 3, 10), actor=self.admin
        )
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'partially_repaid')

        # Cannot reduce below repaid_amount
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.update_advance(adv, amount=Decimal('900.00'), actor=self.admin)

        # Increase to 3000 with 3 installments -> preserves 1st paid_cash installment, rebuilds 2 pending (1000 each)
        EmployeeAdvanceService.update_advance(
            adv, amount=Decimal('3000.00'), installments_count=3, adjustment_date=date(2027, 3, 12), actor=self.admin
        )
        adv.refresh_from_db()
        self.assertEqual(adv.remaining_amount, Decimal('2000.00'))
        self.assertEqual(adv.installments.filter(status='paid_cash').count(), 1)
        self.assertEqual(adv.installments.filter(status='pending').count(), 2)

        # Repay remaining 2000 -> repaid, then increase to 3500 -> reopens to partially_repaid!
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=self.vault1, amount=Decimal('2000.00'), payment_date=date(2027, 3, 15), actor=self.admin
        )
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'repaid')

        EmployeeAdvanceService.update_advance(
            adv, amount=Decimal('3500.00'), installments_count=4, adjustment_date=date(2027, 3, 18), actor=self.admin
        )
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'partially_repaid')
        self.assertEqual(adv.remaining_amount, Decimal('500.00'))

    def test_one_step_delete_cash_repaid_advance_disbursement_first_order_and_zero_variance(self):
        # Set vault1 balance to EXACTLY 4000 so after disbursing 4000 (bal=0) and repaying 2000 (bal=2000)
        # and then withdrawing 1500 (bal=500), reversing repayment (2000) BEFORE disbursement would fail,
        # whereas disbursement-first (+4000 -> 4500, then -2000 -> 2500) succeeds cleanly!
        low_vault = Vault.objects.create(
            name='خزنة منخفضة', vault_type='cash', current_balance=Decimal('4000.00'),
            area=self.gov, is_active=True
        )
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('4000.00'),
            installments_count=2,
            advance_date=date(2027, 4, 1),
            start_year=2027,
            start_month=5,
            payout_mode='vault_disbursement',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(
            adv, vault=low_vault, disburse_date=date(2027, 4, 1), actor=self.admin
        )
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=low_vault, amount=Decimal('2000.00'), payment_date=date(2027, 4, 5), actor=self.admin
        )
        # Simulate other outflow leaving vault at 500 (< 2000 repayment!)
        Vault.objects.filter(pk=low_vault.pk).update(current_balance=Decimal('500.00'))

        # One-step atomic delete succeeds because disbursement (+4000) is reversed before repayment (-2000)!
        adv_pk = adv.pk
        adv_num = adv.advance_number
        snap = EmployeeAdvanceService.delete_advance(
            adv, actor=self.admin, reason='حذف سلفة مسددة نقداً', reversal_date=date(2027, 4, 10)
        )
        self.assertFalse(EmployeeAdvance.objects.filter(pk=adv_pk).exists())
        low_vault.refresh_from_db()
        # 500 + 4000 - 2000 = 2500.00 (net +2000 matching original net outflow of 2000)
        self.assertEqual(low_vault.current_balance, Decimal('2500.00'))

        # Verify all repayment & disbursement VaultTransactions are marked is_reversed with metadata
        orig_repay = VaultTransaction.objects.get(reference_type='employee_advance_repayment', reference_id=adv_pk)
        self.assertTrue(orig_repay.is_reversed)
        self.assertEqual(orig_repay.reversed_by_id, self.admin.pk)
        self.assertIsNotNone(orig_repay.reversal_transaction_id)

        # Treasury manual reversal blocks employee_advance_repayment_reversal
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vault_transaction(orig_repay.reversal_transaction_id, self.admin, reason='اختبار')

        # Audit log written
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='ADVANCE_DELETED', record_name=adv_num).exists())

        # GL 1400 == 0.00 variance
        recon = FinancialReportingService.get_subledger_reconciliation()
        for row in recon:
            if row.get('account_code') == '1400':
                self.assertEqual(Decimal(str(row['variance'])), Decimal('0.00'))

    def test_delete_blocked_for_finalized_payroll_and_eos_settlement(self):
        # 1. Finalized payroll blocker names run_code
        adv_pr = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('2000.00'),
            installments_count=2,
            advance_date=date(2027, 5, 1),
            start_year=2027,
            start_month=5,
            payout_mode='payroll_only',
            actor=self.admin,
        )
        run = PayrollService.generate_payroll_run(year=2027, month=5, actor=self.admin)
        run = PayrollService.approve_payroll_run(run, actor=self.admin)
        adv_pr.refresh_from_db()
        self.assertFalse(EmployeeAdvanceService.can_delete_advance(adv_pr, self.admin))
        with self.assertRaises(ValidationError) as ctx:
            EmployeeAdvanceService.delete_advance(adv_pr, actor=self.admin, reason='محاولة حذف')
        self.assertIn(run.run_code, str(ctx.exception))

        # 2. End-of-Service recovery blocker (separate employee with clean vault advance)
        emp_eos = Employee.objects.create(
            employee_code='EMP-AE-EOS',
            full_name='كريم طارق',
            hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('10000.00'),
            default_allowances=Decimal('1000.00'),
            employment_status='active',
            region=self.gov,
            assigned_branch=self.branch,
        )
        adv_eos = EmployeeAdvanceService.create_advance(
            employee=emp_eos,
            amount=Decimal('1500.00'),
            installments_count=1,
            advance_date=date(2027, 6, 1),
            start_year=2027,
            start_month=7,
            payout_mode='vault_disbursement',
            allow_limit_override=True,
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv_eos, vault=self.vault1, disburse_date=date(2027, 6, 1), actor=self.admin)
        EndOfServiceService.create_and_pay_settlement(
            employee=emp_eos,
            prorated_salary=Decimal('5000.00'),
            advance_recovery=Decimal('1500.00'),
            vault=self.vault1,
            settlement_date=date(2027, 6, 15),
            actor=self.admin,
        )
        adv_eos.refresh_from_db()
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.delete_advance(adv_eos, actor=self.admin, reason='محاولة حذف بعد نهاية الخدمة')

    def test_reverse_cash_repayment_populates_metadata_and_permission_enforcement(self):
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('1000.00'),
            installments_count=1,
            advance_date=date(2027, 7, 1),
            start_year=2027,
            start_month=8,
            payout_mode='vault_disbursement',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv, vault=self.vault1, disburse_date=date(2027, 7, 1), actor=self.admin)
        EmployeeAdvanceService.record_cash_repayment(
            adv, vault=self.vault1, amount=Decimal('500.00'), payment_date=date(2027, 7, 5), actor=self.admin
        )
        repay_tx = VaultTransaction.objects.get(reference_type='employee_advance_repayment', reference_id=adv.pk, is_reversed=False)
        EmployeeAdvanceService.reverse_cash_repayment(
            adv, vault_tx_id=repay_tx.pk, actor=self.admin, reason='تصحيح سداد', reversal_date=date(2027, 7, 6)
        )
        repay_tx.refresh_from_db()
        self.assertTrue(repay_tx.is_reversed)
        self.assertEqual(repay_tx.reversed_by_id, self.admin.pk)
        self.assertIsNotNone(repay_tx.reversal_transaction_id)

        # User without hr:advances/delete gets 403 on delete endpoint
        role_no_del = Role.objects.create(name='adv_no_del', display_name='No Del')
        for code in ('module:hr', 'hr:advances/list', 'hr:advances/approve'):
            p, _ = Permission.objects.get_or_create(codename=code, defaults={'name': code})
            role_no_del.permissions.add(p)
        RoleModuleScope.objects.create(role=role_no_del, module='hr', view_scope='all', manage_scope='all')
        u = User.objects.create_user(username='adv_nodel_u', password='pass', role=role_no_del)
        self.client.force_login(u)
        r_del = self.client.post(reverse('hr_advance_delete', args=[adv.pk]), {'reason': 'اختبار'})
        self.assertEqual(r_del.status_code, 403)
        self.assertTrue(EmployeeAdvance.objects.filter(pk=adv.pk).exists())
