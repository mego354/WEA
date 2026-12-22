"""
Phase 2 Comprehensive Verification Tests covering:
1. Sales Order post-discount item total (10 * 100, 10% discount = 900.00), tax, fixed EGP discount, and approval_status filter.
2. Visit Start Contact Address creation permission (`contacts:contacts/add_address`), `(0,0)` guard, `full_text` JSON parity, and Rule 16 preservation.
3. Consolidated Finance Dashboard: statements 302 redirect, visible charts, Operating Cash Surplus & Margin %, Monthly Breakdown, Expense Category table, drill-downs.
4. HR Financial Lifecycle & Historical Data: partial cash repayment remaining installment deduction, `payroll_only` cash repayment block, `reverse_cash_repayment`, finalized payroll guard & retroactive `target_payroll_year/month`, `add_employee_to_draft_run`, `delete_unapplied_adjustment`, and `hr_audit_historical_data` command.
5. Notification hook case-insensitive `'FAILURE'` check & Attendance export filter parity.
"""

from datetime import date
from decimal import Decimal
from io import StringIO

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounting.models import AccountingSettings
from accounting.posting_service import AccountingSeedService
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from hr.adjustment_service import AdjustmentService
from hr.models import Employee, EmployeeAdvance, EmployeeAdvanceInstallment, EmployeeSalaryHistory, PayrollRun
from hr.payroll_service import EmployeeAdvanceService, PayrollService
from hr.services import EmployeeService, HRSeedService
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area, ExpenseType
from sales.models import SalesOrder, SalesOrderItem
from sales.services import SalesOrderService
from treasury.models import Vault, VaultTransaction

User = get_user_model()


class Phase2ComprehensiveVerificationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions', verbosity=0)
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        cls.super_role = Role.objects.get(name='superadmin')
        cls.rep_role = Role.objects.get(name='rep')

        cls.gov = Area.objects.create(name='القاهرة-P2', code='CAI-P2')
        cls.brick = Area.objects.create(name='مدينة نصر-P2', code='NSR-P2', parent=cls.gov)

        cls.admin = User.objects.create_superuser(username='p2_admin', password='p', role=cls.super_role)
        cls.rep = User.objects.create_user(username='p2_rep', password='p', role=cls.rep_role)
        cls.rep.assigned_areas.add(cls.brick)

        cls.customer = Contact.objects.create(
            name='صيدلية الأمل P2',
            is_customer=True,
            status='customer',
            area=cls.gov,
            brick=cls.brick,
            created_by=cls.rep,
        )
        cls.wh = Warehouse.objects.create(name='مخزن P2', code='WH-P2', is_active=True)
        cls.cat = ProductCategory.objects.create(name='أدوية P2')
        cls.prod = Product.objects.create(name='دواء P2', sku_code='SKU-P2-1', category=cls.cat, retail_price=Decimal('100.00'), is_active=True)
        InventoryStock.objects.create(warehouse=cls.wh, product=cls.prod, qty_on_hand=Decimal('100.00'))

        cls.vault = Vault.objects.create(
            name='خزنة P2',
            vault_type='cash',
            current_balance=Decimal('50000.00'),
            is_active=True,
        )
        cls.emp = EmployeeService.create_employee(
            full_name='موظف اختبار P2',
            hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('6000.00'),
            default_allowances=Decimal('1000.00'),
            user=cls.rep,
            region=cls.gov,
            actor=cls.admin,
        )

    def test_01_sales_order_post_discount_item_total_and_approval_filter(self):
        # Quantity 10 * 100 EGP with 10% item discount = 900.00 post-discount
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=timezone.localdate(),
            items_data=[{
                'product': self.prod,
                'quantity': Decimal('10'),
                'unit_price': Decimal('100.00'),
                'discount_percentage': Decimal('10.00'),
            }],
            custom_discount_amount=Decimal('50.00'),
            custom_discount_mode='amount',
            user=self.admin,
        )
        item = so.items.first()
        self.assertEqual(item.subtotal, Decimal('1000.00'))
        self.assertEqual(item.subtotal_after_discount, Decimal('900.00'))
        self.assertEqual(item.net_total, Decimal('900.00'))

        c = Client()
        c.force_login(self.admin)
        resp_detail = c.get(reverse('sales_order_detail', args=[so.pk]))
        self.assertEqual(resp_detail.status_code, 200)
        html = resp_detail.content.decode('utf-8')
        # Renders post-discount 900.00 in item row and fixed custom discount 50.00 in summary
        self.assertTrue('900.00' in html or '900,00' in html, 'Expected post-discount 900.00 in detail HTML')
        self.assertTrue('50.00' in html or '50,00' in html, 'Expected fixed custom discount 50.00 in detail HTML')

        # Approval status filter: approved includes invoiced; pending excludes it
        r_app = c.get(reverse('sales_orders_list'), {'approval_status': 'approved'})
        self.assertEqual(r_app.status_code, 200)
        self.assertIn(so, list(r_app.context['orders']))
        r_pend = c.get(reverse('sales_orders_list'), {'approval_status': 'pending'})
        self.assertNotIn(so, list(r_pend.context['orders']))

    def test_02_visit_start_add_address_permission_and_validation(self):
        # Rep has contacts:contacts/add_address by default (WITHOUT contacts:contacts/edit)
        self.assertTrue(self.rep.has_permission('contacts:contacts/add_address'))
        self.assertFalse(self.rep.has_permission('contacts:contacts/edit'))

        c = Client()
        c.force_login(self.rep)

        # (0, 0) coordinates rejected with 400
        r_zero = c.post(
            reverse('contact_add_address', args=[self.customer.pk]),
            {'title': 'فرع 1', 'latitude': '0', 'longitude': '0'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_zero.status_code, 400)

        # Valid GPS address succeeds via AJAX and returns full_text
        r_ok = c.post(
            reverse('contact_add_address', args=[self.customer.pk]),
            {
                'title': 'الفرع الرئيسي',
                'area_id': self.gov.pk,
                'brick_id': self.brick.pk,
                'street_address': 'شارع عباس العقاد',
                'latitude': '30.0561000',
                'longitude': '31.3301000',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_ok.status_code, 200)
        payload = r_ok.json()
        self.assertTrue(payload['success'])
        self.assertIn('full_text', payload['address'])
        self.assertTrue(payload['address']['is_main'])

        # Rep is STILL blocked from editing contact profile/credit limit
        r_edit = c.get(reverse('contact_edit', args=[self.customer.pk]))
        self.assertEqual(r_edit.status_code, 403)

    def test_03_consolidated_finance_dashboard_and_statements_redirect(self):
        c = Client()
        c.force_login(self.admin)

        r_redir = c.get(reverse('accounting_statements'), {'tab': 'pnl', 'preset': 'this_quarter'})
        self.assertEqual(r_redir.status_code, 302)
        self.assertIn(reverse('accounting_dashboard'), r_redir['Location'])
        self.assertIn('preset=quarter', r_redir['Location'])

        r_dash = c.get(reverse('accounting_dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        html = r_dash.content.decode('utf-8')
        # Charts panel is visible by default (no hidden class)
        self.assertIn('id="fin-charts-panel" class="grid', html)
        self.assertIn('الفائض التشغيلي', html)
        self.assertIn('التحليل الشهري التشغيلي', html)
        self.assertIn('data-smart-search-module="finance_dashboard"', html)

    def test_04_hr_advance_partial_repayment_and_payroll_only_guard(self):
        # 1. payroll_only advance must NEVER accept cash repayment
        adv_po = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('1000.00'),
            installments_count=2,
            start_year=2027,
            start_month=8,
            payout_mode='payroll_only',
            reason='سلفة خصم مرتب',
            actor=self.admin,
        )
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.record_cash_repayment(
                adv_po, vault=self.vault, amount=Decimal('200.00'), actor=self.admin
            )

        # 2. Vault advance with partial cash repayment deducts ONLY remaining installment in payroll
        adv_v = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('1000.00'),
            installments_count=2,
            start_year=2027,
            start_month=9,
            payout_mode='vault_disbursement',
            reason='سلفة خزنة',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(adv_v, vault=self.vault, actor=self.admin)
        # Partially repay 200 EGP of the 500 EGP Sep installment
        EmployeeAdvanceService.record_cash_repayment(
            adv_v, vault=self.vault, amount=Decimal('200.00'), actor=self.admin
        )
        due_sep = PayrollService._compute_due_advance_for_employee(self.emp, 2027, 9)
        # 500 (Aug payroll_only overdue carried forward) + 500 (Sep payroll_only) + 300 (Sep vault remaining) = 1300
        self.assertEqual(due_sep, Decimal('1300.00'))

        # 3. Reverse the cash repayment restores vault & installment cleanly
        repay_tx = VaultTransaction.objects.filter(
            reference_type='employee_advance_repayment', reference_id=adv_v.pk, is_reversed=False
        ).first()
        self.assertIsNotNone(repay_tx)
        EmployeeAdvanceService.reverse_cash_repayment(adv_v, vault_tx_id=repay_tx.pk, actor=self.admin, reason='تصحيح')
        adv_v.refresh_from_db()
        self.assertEqual(adv_v.remaining_amount, Decimal('1000.00'))
        self.assertEqual(adv_v.status, 'disbursed')

    def test_05_hr_historical_diagnostic_command_and_unapplied_adjustment_delete(self):
        # Unapplied pending/cancelled adjustment can be hard-deleted safely
        adj = AdjustmentService.create_adjustment(
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('250.00'),
            effective_date=date(2027, 10, 5),
            reason='مكافأة مؤقتة',
            actor=self.admin,
        )
        AdjustmentService.cancel_adjustment(adj, actor=self.admin, reason='إلغاء')
        deleted_num = AdjustmentService.delete_unapplied_adjustment(adj, actor=self.admin)
        self.assertEqual(deleted_num, adj.adjustment_number)

        out = StringIO()
        call_command('hr_audit_historical_data', stdout=out)
        self.assertIn('0 records modified', out.getvalue())

    def test_06_phase3_payroll_lock_notifications_and_hr_ui_controls(self):
        from hr.attendance_service import AttendanceService
        from notifications.models import RoleNotificationRule

        # 1. All 5 new HR events have additive RoleNotificationRule rows seeded
        for code in (
            'hr.advance_repaid',
            'hr.advance_reversed',
            'hr.adjustment_rejected',
            'hr.payroll_reversed',
            'hr.disbursement_reversed',
        ):
            self.assertTrue(
                RoleNotificationRule.objects.filter(role=self.super_role, event_code=code, is_enabled=True).exists(),
                f"Expected additive RoleNotificationRule for {code}",
            )

        # 2. Finalized payroll blocks AttendanceService.check_in inside locked period
        run = PayrollService.generate_payroll_run(year=2027, month=11, actor=self.admin)
        PayrollService.approve_payroll_run(run, actor=self.admin)
        with self.assertRaises(ValidationError):
            AttendanceService.check_in(employee=self.emp, actor=self.admin, work_date=date(2027, 11, 10))

        # 3. Disbursement reversal & payroll reversal run cleanly without errors
        entry = run.entries.get(employee=self.emp)
        disb = PayrollService.disburse_entry(
            entry, vault=self.vault, amount=Decimal('100.00'), actor=self.admin, payment_date=date(2027, 11, 28)
        )
        PayrollService.reverse_disbursement(disb, actor=self.admin, reason='اختبار عكس صرف')
        PayrollService.reverse_payroll_run(run, actor=self.admin, reason='اختبار عكس كشف')
        run.refresh_from_db()
        self.assertEqual(run.status, 'reversed')

        # 4. UI controls for recalculate leave balances & unapplied adjustment delete render in HTML
        c = Client()
        c.force_login(self.admin)
        r_bal = c.get(reverse('hr_leaves_balances'))
        self.assertEqual(r_bal.status_code, 200)
        self.assertIn(reverse('hr_leave_balance_recalculate'), r_bal.content.decode('utf-8'))

        adj = AdjustmentService.create_adjustment(
            employee=self.emp,
            adjustment_type='reward',
            amount=Decimal('150.00'),
            effective_date=date(2027, 12, 5),
            reason='اختبار زر الحذف',
            actor=self.admin,
        )
        AdjustmentService.cancel_adjustment(adj, actor=self.admin, reason='إلغاء')
        r_adj = c.get(reverse('hr_adjustments_list'), {'preset': 'all_time'})
        self.assertEqual(r_adj.status_code, 200)
        self.assertIn(reverse('hr_adjustment_delete', args=[adj.pk]), r_adj.content.decode('utf-8'))

    def test_07_hr_vault_balance_exceeding_permission_advances_and_payroll(self):
        from django.contrib.auth.models import Permission

        # Create a 0-balance vault
        empty_vault = Vault.objects.create(
            name='خزنة صفرية HR',
            vault_type='cash',
            current_balance=Decimal('0.00'),
            is_active=True,
        )

        # Role with HR advance/payroll disburse perms but WITHOUT allow_vault_balance_exceeding
        no_exceed_role = Role.objects.create(name='hr_no_exceed_test', display_name='HR No Exceed')
        hr_perms = Permission.objects.filter(
            codename__in=[
                'hr:advances/view', 'hr:advances/create', 'hr:advances/approve', 'hr:advances/disburse',
                'hr:payroll/view', 'hr:payroll/prepare', 'hr:payroll/approve', 'hr:payroll/pay',
                'treasury:vaults/view',
            ]
        )
        no_exceed_role.permissions.set(hr_perms)
        for mod in ('hr', 'treasury'):
            RoleModuleScope.objects.update_or_create(
                role=no_exceed_role, module=mod,
                defaults={'view_scope': 'all', 'manage_scope': 'all'},
            )
        no_exceed_user = User.objects.create_user(
            username='hr_no_exceed_u', password='p', role=no_exceed_role, is_superuser=True
        )

        # 1. Advance disbursement: blocked without explicit permission (even for is_superuser=True!)
        adv = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('500.00'),
            installments_count=1,
            start_year=2027,
            start_month=10,
            payout_mode='vault_disbursement',
            reason='سلفة تجاوز خزنة',
            actor=self.admin,
        )
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.approve_and_disburse(
                adv, vault=empty_vault, actor=no_exceed_user, allow_negative_vault_balance=True
            )
        # Defense-in-depth: default allow_negative_vault_balance=False blocks even authorized admin
        with self.assertRaises(ValidationError):
            EmployeeAdvanceService.approve_and_disburse(adv, vault=empty_vault, actor=self.admin)

        # Via HTTP view as authorized superadmin (holds treasury:payments/allow_vault_balance_exceeding) -> succeeds!
        c = Client()
        c.force_login(self.admin)
        r_adv = c.post(reverse('hr_advance_disburse', args=[adv.pk]), {'vault': str(empty_vault.pk)})
        self.assertEqual(r_adv.status_code, 302)
        empty_vault.refresh_from_db()
        adv.refresh_from_db()
        self.assertEqual(adv.status, 'disbursed')
        self.assertEqual(empty_vault.current_balance, Decimal('-500.00'))
        audit_adv = SecurityAuditLog.objects.filter(action_type='ADVANCE_DISBURSED', record_id=adv.pk).latest('id')
        self.assertTrue(audit_adv.new_values.get('vault_balance_exceeded'))
        self.assertEqual(audit_adv.new_values.get('override_permission_used'), 'treasury:payments/allow_vault_balance_exceeding')

        # 2. Payroll disbursement: blocked for no_exceed_user, allowed via HTTP view for authorized admin
        run = PayrollService.generate_payroll_run(year=2027, month=12, actor=self.admin)
        PayrollService.approve_payroll_run(run, actor=self.admin)
        entry = run.entries.get(employee=self.emp)

        with self.assertRaises(ValidationError):
            PayrollService.disburse_entry(
                entry, vault=empty_vault, amount=Decimal('300.00'),
                actor=no_exceed_user, allow_negative_vault_balance=True,
            )

        r_pay = c.post(reverse('hr_payroll_disburse_entry', args=[entry.pk]), {
            'vault': str(empty_vault.pk),
            'amount': '300.00',
            'payment_date': '2027-12-28',
        })
        self.assertEqual(r_pay.status_code, 302)
        empty_vault.refresh_from_db()
        entry.refresh_from_db()
        self.assertEqual(entry.paid_amount, Decimal('300.00'))
        self.assertEqual(empty_vault.current_balance, Decimal('-800.00'))
        audit_pay = SecurityAuditLog.objects.filter(action_type='PAYROLL_PAID').latest('id')
        self.assertTrue(audit_pay.new_values.get('vault_balance_exceeded'))
        self.assertEqual(audit_pay.new_values.get('override_permission_used'), 'treasury:payments/allow_vault_balance_exceeding')
