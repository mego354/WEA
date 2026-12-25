"""
Stage 1C Comprehensive Regression & Concurrency Test Suite:
- P0-07: EOS GL balance & auth, Opening Balance advance filter, Vendor Installment concurrency,
         Backdated Sales/Return/Purchase ledger dates, Purchase AJAX status transitions.
- P0-08: Audit notification event-specific deduplication, terminal PushDeliveryAttempt pruning,
         Push queue health monitoring (FCM enabled vs disabled).
- P0-09: MySQL-safe nullable unique sentinel columns (Visit, VisitTemplateQuestion,
         VisitPlanEditRequest) & Centralized DocumentSequenceService concurrency/prefix/compat tests.
"""

import io
import json
import threading
from datetime import date, timedelta
from decimal import Decimal
from unittest.mock import patch

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, SecurityAuditLog, User
from accounts.management.commands.sync_permissions import sync_registered_permissions
from accounting.models import Account, AccountingSettings, FiscalPeriod, FiscalYear, JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService
from activities.models import (
    Agreement,
    AgreementType,
    Visit,
    VisitPlan,
    VisitPlanEditRequest,
    VisitTemplate,
    VisitTemplateQuestion,
)
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from hr.models import CompanyBranch, Employee, EmployeeAdvance, EndOfServiceSettlement
from hr.payroll_service import EmployeeAdvanceService, EndOfServiceService
from inventory.models import InventoryStock, ProductTransferRequest, Warehouse
from master_data.models import Area, DocumentSequence, ExpenseType, PurchaseSettings, SalesSettings
from master_data.sequence_service import DocumentSequenceService
from notifications.hooks import dispatch_from_audit_log
from notifications.models import Notification, NotificationDevice, PushDeliveryAttempt, RoleNotificationRule
from notifications.services import NotificationService
from purchases.models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder
from purchases.services import PurchaseOrderService
from sales.models import Collection, CustomerAccount, CustomerTransaction, SalesOrder, SalesReturnOrder
from sales.services import SalesOrderService, SalesReturnOrderService
from treasury.models import Settlement, Vault, VendorAccount, VendorInstallment, VendorPayment, VendorTransaction
from treasury.services import TreasuryService


def _ensure_open_fiscal_year(year: int):
    from accounting.posting_service import FiscalPeriodService
    for m in range(1, 13):
        FiscalPeriodService.get_period_for_date(date(year, m, 1))
    return FiscalYear.objects.filter(start_date__year=year).first()


class Stage1CP007FinancialIntegrityTests(TestCase):
    """P0-07 Tasks 1, 2, 4, 5 — deterministic financial integrity regression tests."""

    @classmethod
    def setUpTestData(cls):
        sync_registered_permissions()
        AccountingSeedService.ensure_chart_of_accounts()
        _ensure_open_fiscal_year(2026)
        _ensure_open_fiscal_year(2027)

    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep', defaults={'display_name': 'مندوب دعاية', 'is_super': False}
        )
        self.gov, _ = Area.objects.get_or_create(
            code='S1C-GOV', defaults={'name': 'القاهرة 1C', 'area_type': 'governorate'}
        )
        self.brick, _ = Area.objects.get_or_create(
            code='S1C-BRK', defaults={'name': 'مدينة نصر 1C', 'area_type': 'subarea', 'parent': self.gov}
        )
        self.admin = User.objects.create_superuser(
            username='s1c_admin', email='s1c_admin@example.com', password='Pass123456!', role=self.super_role
        )
        self.rep = User.objects.create_user(
            username='s1c_rep', email='s1c_rep@example.com', password='Pass123456!', role=self.rep_role
        )
        self.rep.assigned_areas.add(self.brick)

        self.branch = CompanyBranch.objects.create(
            name='فرع 1C',
            code='BR-S1C',
            area=self.gov,
            latitude=Decimal('30.044400'),
            longitude=Decimal('31.235700'),
            is_active=True,
        )
        self.company_vault = Vault.objects.create(
            name='خزنة رئيسية 1C', vault_type='cash', current_balance=Decimal('100000.00'), is_active=True
        )
        self.rep_vault = Vault.objects.create(
            name='عهدة مندوب 1C',
            vault_type='cash',
            is_rep_vault=True,
            assigned_user=self.rep,
            current_balance=Decimal('5000.00'),
            is_active=True,
        )
        self.emp = Employee.objects.create(
            employee_code='EMP-S1C-1',
            full_name='موظف اختبار 1C',
            user=self.rep,
            hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('12000.00'),
            default_allowances=Decimal('2000.00'),
            employment_status='active',
            region=self.gov,
            assigned_branch=self.branch,
        )
        self.warehouse = Warehouse.objects.create(name='مخزن 1C', code='WH-S1C', is_active=True)
        self.cat = ProductCategory.objects.create(name='تصنيف 1C', code='CAT-S1C')
        self.product = Product.objects.create(
            name='صنف اختبار 1C',
            sku_code='PRD-S1C',
            category=self.cat,
            retail_price=Decimal('100.00'),
            default_purchase_cost=Decimal('60.00'),
            is_active=True,
            sellable=True,
        )
        InventoryStock.objects.create(
            warehouse=self.warehouse,
            product=self.product,
            qty_on_hand=Decimal('500.00'),
            product_cost=Decimal('60.00'),
        )
        self.customer = Contact.objects.create(
            name='عميل 1C', is_customer=True, status='customer', area=self.gov, brick=self.brick
        )
        self.supplier = Contact.objects.create(
            name='مورد 1C', is_supplier=True, status='customer', area=self.gov, brick=self.brick
        )
        acc_cfg = AccountingSettings.get_settings()
        acc_cfg.auto_post_operational_entries = True
        acc_cfg.auto_post_start_date = date(2026, 1, 1)
        acc_cfg.save()

    # --- Task 1: EOS Settlement GL Balance & Authorization ---

    def test_eos_payroll_only_advance_posts_balanced_gl(self):
        adv_po = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('2000.00'),
            installments_count=2,
            advance_date=date(2026, 5, 1),
            start_year=2026,
            start_month=6,
            payout_mode='payroll_only',
            actor=self.admin,
        )
        eos = EndOfServiceService.create_and_pay_settlement(
            employee=self.emp,
            prorated_salary=Decimal('6000.00'),
            advance_recovery=Decimal('2000.00'),
            vault=self.company_vault,
            settlement_date=date(2026, 5, 20),
            actor=self.admin,
        )
        self.assertIsNotNone(eos.journal_entry)
        je = eos.journal_entry
        self.assertEqual(je.total_debit, Decimal('4000.00'))
        self.assertEqual(je.total_credit, Decimal('4000.00'))
        self.assertEqual(eos.net_settlement, Decimal('4000.00'))
        adv_po.refresh_from_db()
        self.assertEqual(adv_po.status, 'repaid')
        self.assertEqual(adv_po.remaining_amount, Decimal('0.00'))
        # Account 1400 must NOT be credited for payroll-only advance
        self.assertFalse(je.lines.filter(account__code='1400').exists())

    def test_eos_mixed_vault_and_payroll_only_advances_balanced_gl(self):
        adv_vault = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('1500.00'),
            installments_count=3,
            advance_date=date(2026, 4, 1),
            start_year=2026,
            start_month=5,
            payout_mode='vault_disbursement',
            actor=self.admin,
        )
        EmployeeAdvanceService.approve_and_disburse(
            adv_vault, vault=self.company_vault, disburse_date=date(2026, 4, 1), actor=self.admin
        )
        adv_po = EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('1000.00'),
            installments_count=2,
            advance_date=date(2026, 4, 10),
            start_year=2026,
            start_month=5,
            payout_mode='payroll_only',
            actor=self.admin,
        )
        # Partially repay vault advance by 500 -> remaining 1000 vault + 1000 payroll_only = 2000 total
        EmployeeAdvanceService.record_cash_repayment(
            adv_vault, amount=Decimal('500.00'), vault=self.company_vault, payment_date=date(2026, 4, 15), actor=self.admin
        )

        eos = EndOfServiceService.create_and_pay_settlement(
            employee=self.emp,
            prorated_salary=Decimal('7000.00'),
            leave_encashment=Decimal('500.00'),
            advance_recovery=Decimal('2000.00'),
            custody_recovery=Decimal('500.00'),
            vault=self.company_vault,
            settlement_date=date(2026, 5, 25),
            actor=self.admin,
        )
        je = eos.journal_entry
        self.assertIsNotNone(je)
        # gross = 7500; payroll_only_recovered = 1000 => DR 6100 = 6500
        # CR 1400 = 1000, CR 1130 = 500, CR 1110 (vault) = 5000 => Total CR = 6500
        self.assertEqual(je.total_debit, Decimal('6500.00'))
        self.assertEqual(je.total_credit, Decimal('6500.00'))
        self.assertEqual(je.lines.get(account__code='6100').debit, Decimal('6500.00'))
        self.assertEqual(je.lines.get(account__code='1400').credit, Decimal('1000.00'))
        self.assertEqual(je.lines.get(account__code='1130').credit, Decimal('500.00'))
        self.assertEqual(eos.net_settlement, Decimal('5000.00'))
        adv_vault.refresh_from_db()
        adv_po.refresh_from_db()
        self.assertEqual(adv_vault.status, 'repaid')
        self.assertEqual(adv_po.status, 'repaid')

    def test_eos_zero_net_full_payroll_only_advance_does_not_crash(self):
        EmployeeAdvanceService.create_advance(
            employee=self.emp,
            amount=Decimal('3000.00'),
            installments_count=1,
            advance_date=date(2026, 5, 1),
            start_year=2026,
            start_month=6,
            payout_mode='payroll_only',
            actor=self.admin,
        )
        eos = EndOfServiceService.create_and_pay_settlement(
            employee=self.emp,
            prorated_salary=Decimal('3000.00'),
            advance_recovery=Decimal('3000.00'),
            vault=None,
            settlement_date=date(2026, 5, 28),
            actor=self.admin,
        )
        self.assertEqual(eos.net_settlement, Decimal('0.00'))
        self.assertIsNone(eos.journal_entry)

    def test_eos_blocks_unauthorized_actor(self):
        with self.assertRaises(ValidationError):
            EndOfServiceService.create_and_pay_settlement(
                employee=self.emp,
                prorated_salary=Decimal('1000.00'),
                vault=self.company_vault,
                settlement_date=date(2026, 5, 28),
                actor=self.rep,
            )

    def test_eos_rejects_none_actor_and_negative_monetary_inputs(self):
        """REV-003: EndOfServiceService requires an authenticated actor and non-negative monetary fields."""
        with self.assertRaises(ValidationError):
            EndOfServiceService.create_and_pay_settlement(
                employee=self.emp,
                prorated_salary=Decimal('1000.00'),
                vault=self.company_vault,
                settlement_date=date(2026, 5, 28),
                actor=None,
            )

        for field_name in (
            'prorated_salary',
            'leave_encashment',
            'other_entitlements',
            'advance_recovery',
            'custody_recovery',
            'other_deductions',
        ):
            kwargs = {
                'employee': self.emp,
                'prorated_salary': Decimal('1000.00'),
                'vault': self.company_vault,
                'settlement_date': date(2026, 5, 28),
                'actor': self.admin,
            }
            kwargs[field_name] = Decimal('-10.00')
            with self.assertRaises(ValidationError, msg=f"Negative {field_name} should raise ValidationError"):
                EndOfServiceService.create_and_pay_settlement(**kwargs)

    # --- Task 2: Opening Balance Advance Filter ---

    def test_opening_balance_excludes_payroll_only_advances_and_reconciles(self):
        # Turn auto-post off before creating pre-cutover operational balances
        acc_cfg = AccountingSettings.get_settings()
        acc_cfg.auto_post_operational_entries = False
        acc_cfg.save()

        # Vault-disbursed advance (remaining = 1200) -> MUST be in GL 1400
        adv_v = EmployeeAdvance.objects.create(
            advance_number='ADV-OB-0001',
            employee=self.emp,
            amount=Decimal('2000.00'),
            repaid_amount=Decimal('800.00'),
            remaining_amount=Decimal('1200.00'),
            installments_count=2,
            monthly_installment=Decimal('1000.00'),
            start_year=2026,
            start_month=1,
            payout_mode='vault_disbursement',
            status='partially_repaid',
        )
        # Payroll-only advance (remaining = 3000) -> MUST be excluded from GL 1400
        EmployeeAdvance.objects.create(
            advance_number='ADV-OB-0002',
            employee=self.emp,
            amount=Decimal('3000.00'),
            repaid_amount=Decimal('0.00'),
            remaining_amount=Decimal('3000.00'),
            installments_count=3,
            monthly_installment=Decimal('1000.00'),
            start_year=2026,
            start_month=1,
            payout_mode='payroll_only',
            status='partially_repaid',
        )
        # Repaid vault advance -> MUST be excluded
        EmployeeAdvance.objects.create(
            advance_number='ADV-OB-0003',
            employee=self.emp,
            amount=Decimal('500.00'),
            repaid_amount=Decimal('500.00'),
            remaining_amount=Decimal('0.00'),
            installments_count=1,
            monthly_installment=Decimal('500.00'),
            start_year=2026,
            start_month=1,
            payout_mode='vault_disbursement',
            status='repaid',
        )
        self.assertEqual(adv_v.remaining_amount, Decimal('1200.00'))

        out = io.StringIO()
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2026-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2026-01-01',
            '--actor', self.admin.username,
            stdout=out,
        )
        ob_je = JournalEntry.objects.filter(source_type='opening_balance', status='posted').first()
        self.assertIsNotNone(ob_je)
        line_1400 = ob_je.lines.get(account__code='1400')
        self.assertEqual(line_1400.debit, Decimal('1200.00'))

        # Re-running must be idempotent (zero duplicate entries)
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2026-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2026-01-01',
            '--actor', self.admin.username,
            stdout=out,
        )
        self.assertEqual(JournalEntry.objects.filter(source_type='opening_balance', status='posted').count(), 1)

        # Reconcile against FinancialReportingService
        recon = FinancialReportingService.get_subledger_reconciliation()
        row_1400 = next(r for r in recon if '1400' in r.get('label', ''))
        self.assertEqual(Decimal(str(row_1400['variance'])), Decimal('0.00'))
        self.assertEqual(Decimal(str(row_1400['gl_balance'])), Decimal('1200.00'))
        self.assertEqual(Decimal(str(row_1400['subledger_balance'])), Decimal('1200.00'))

    # --- Task 4: Backdated Sales / Sales Return / Purchase Ledger Dates ---

    def test_backdated_sales_order_and_return_and_edit_sync_ledger_dates(self):
        backdate = date(2026, 2, 10)
        order = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.warehouse,
            items_data=[{'product': self.product, 'quantity': Decimal('5'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
            order_date=backdate,
        )
        tx = CustomerTransaction.objects.get(sales_order=order, is_reversed=False)
        self.assertEqual(tx.transaction_date, backdate)

        gl_je = JournalEntry.objects.get(source_model='salesorder', source_id=order.pk, source_event_key=f'so:fin:post:{order.pk}', status='posted')
        self.assertEqual(gl_je.entry_date, backdate)

        # Edit order WITHOUT changing date -> original backdate preserved
        SalesOrderService.update_order(
            order=order,
            customer=self.customer,
            source_warehouse=self.warehouse,
            items_data=[{'product': self.product, 'quantity': Decimal('6'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
            order_date=backdate,
        )
        tx.refresh_from_db()
        self.assertEqual(tx.transaction_date, backdate)

        # Edit order WITH intentionally changed date -> ledger & active GL move to new date
        new_date = date(2026, 3, 5)
        SalesOrderService.update_order(
            order=order,
            customer=self.customer,
            source_warehouse=self.warehouse,
            items_data=[{'product': self.product, 'quantity': Decimal('6'), 'unit_price': Decimal('100.00')}],
            user=self.admin,
            order_date=new_date,
        )
        tx.refresh_from_db()
        self.assertEqual(tx.transaction_date, new_date)
        active_gl = JournalEntry.objects.get(
            source_model='salesorder', source_id=order.pk, source_event_key=f'so:fin:post:{order.pk}', status='posted'
        )
        self.assertEqual(active_gl.entry_date, new_date)
        # REV-004: Active COGS journal must also move to new_date alongside revenue journal
        active_cogs_gl = JournalEntry.objects.get(
            source_model='salesorder', source_id=order.pk, source_event_key=f'so:cogs:post:{order.pk}', status='posted'
        )
        self.assertEqual(active_cogs_gl.entry_date, new_date)

        # Backdated SalesReturnOrder -> credit tx matches return order_date
        ret_date = date(2026, 3, 8)
        orig_item = order.items.first()
        ret = SalesReturnOrderService.create_return_order(
            sales_order=order,
            target_warehouse=self.warehouse,
            order_date=ret_date,
            items_data=[{'original_item_id': orig_item.id, 'quantity': Decimal('1'), 'condition': 'resalable'}],
            user=self.admin,
        )
        ret_tx = CustomerTransaction.objects.get(sales_return_order=ret, is_reversed=False)
        self.assertEqual(ret_tx.transaction_date, ret_date)

        # REV-004: SalesReturnOrder with omitted order_date defaults to Cairo localdate()
        ret_default = SalesReturnOrderService.create_return_order(
            sales_order=order,
            target_warehouse=self.warehouse,
            order_date=None,
            items_data=[{'original_item_id': orig_item.id, 'quantity': Decimal('1'), 'condition': 'resalable'}],
            user=self.admin,
        )
        self.assertEqual(ret_default.order_date, timezone.localdate())
        ret_default_tx = CustomerTransaction.objects.get(sales_return_order=ret_default, is_reversed=False)
        self.assertEqual(ret_default_tx.transaction_date, timezone.localdate())

    def test_backdated_purchase_order_invoice_and_edit_sync_ledger_and_gl_dates(self):
        """REV-004: PurchaseOrder invoice & order_date edit sync VendorTransaction, VendorAccount & po:fin GL."""
        backdate = date(2026, 1, 20)
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            items_data=[{'product': self.product, 'quantity': Decimal('10'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
            order_date=backdate,
        )
        vtx = VendorTransaction.objects.get(purchase_order=po, reason='purchase', is_reversed=False)
        self.assertEqual(vtx.transaction_date, backdate)
        v_acc = VendorAccount.objects.get(supplier=self.supplier)
        self.assertEqual(v_acc.last_transaction_date, backdate)
        po_je = JournalEntry.objects.get(
            source_model='purchaseorder', source_id=po.pk, source_event_key=f'po:fin:post:{po.pk}', status='posted'
        )
        self.assertEqual(po_je.entry_date, backdate)

        # Edit PO with new order_date -> VendorTransaction, VendorAccount, and active po:fin GL all sync
        new_po_date = date(2026, 3, 18)
        PurchaseOrderService.update_order(
            order=po,
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            items_data=[{'product': self.product, 'quantity': Decimal('10'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
            order_date=new_po_date,
        )
        vtx.refresh_from_db()
        v_acc.refresh_from_db()
        self.assertEqual(vtx.transaction_date, new_po_date)
        self.assertEqual(v_acc.last_transaction_date, new_po_date)
        po_je_after = JournalEntry.objects.get(
            source_model='purchaseorder', source_id=po.pk, source_event_key=f'po:fin:post:{po.pk}', status='posted'
        )
        self.assertEqual(po_je_after.entry_date, new_po_date)

    # --- Task 5: Purchase AJAX Status Transitions ---

    def _create_pending_po(self):
        po = PurchaseOrder.objects.create(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=date(2026, 4, 1),
            status='pending',
            created_by=self.admin,
        )
        PurchaseOrderItem.objects.create(
            order=po, product=self.product, quantity=Decimal('10'), unit_price=Decimal('60.00')
        )
        po.recalculate_totals()
        return po

    def test_purchase_ajax_pending_to_picked_and_settled_and_idempotency(self):
        self.client.force_login(self.admin)

        # 1. pending -> picked succeeds cleanly without ValidationError; posts stock & financials once
        po1 = self._create_pending_po()
        qty_before = InventoryStock.objects.get(warehouse=self.warehouse, product=self.product).qty_on_hand
        resp1 = self.client.post(
            reverse('purchase_order_update_status_ajax', args=[po1.pk]),
            {'status': 'picked'},
            headers={'x-requested-with': 'XMLHttpRequest'},
        )
        self.assertEqual(resp1.status_code, 200)
        po1.refresh_from_db()
        self.assertEqual(po1.status, 'settled')
        self.assertTrue(po1.stock_posted)
        self.assertTrue(po1.financial_posted)
        qty_after1 = InventoryStock.objects.get(warehouse=self.warehouse, product=self.product).qty_on_hand
        self.assertEqual(qty_after1, qty_before + Decimal('10.00'))
        self.assertEqual(VendorTransaction.objects.filter(purchase_order=po1, reason='purchase', is_reversed=False).count(), 1)

        # 2. pending -> settled succeeds cleanly and repeated AJAX call is idempotent
        po2 = self._create_pending_po()
        resp2 = self.client.post(
            reverse('purchase_order_update_status_ajax', args=[po2.pk]),
            {'status': 'settled'},
            headers={'x-requested-with': 'XMLHttpRequest'},
        )
        self.assertEqual(resp2.status_code, 200)
        resp2_retry = self.client.post(
            reverse('purchase_order_update_status_ajax', args=[po2.pk]),
            {'status': 'settled'},
            headers={'x-requested-with': 'XMLHttpRequest'},
        )
        self.assertEqual(resp2_retry.status_code, 200)
        qty_after2 = InventoryStock.objects.get(warehouse=self.warehouse, product=self.product).qty_on_hand
        self.assertEqual(qty_after2, qty_after1 + Decimal('10.00'))
        self.assertEqual(VendorTransaction.objects.filter(purchase_order=po2, reason='purchase', is_reversed=False).count(), 1)

        # 3. Invalid transition (settled -> cancelled) returns 400
        resp_bad = self.client.post(
            reverse('purchase_order_update_status_ajax', args=[po2.pk]),
            {'status': 'cancelled'},
            headers={'x-requested-with': 'XMLHttpRequest'},
        )
        self.assertEqual(resp_bad.status_code, 400)

        # 4. Unauthorized user receives 403
        self.client.force_login(self.rep)
        po3 = self._create_pending_po()
        resp_unauth = self.client.post(
            reverse('purchase_order_update_status_ajax', args=[po3.pk]),
            {'status': 'settled'},
            headers={'x-requested-with': 'XMLHttpRequest'},
        )
        self.assertEqual(resp_unauth.status_code, 403)

    def test_purchase_ajax_pending_to_picked_or_settled_requires_invoice_permission(self):
        """REV-008: User with approve+stock but WITHOUT purchases:orders/invoice gets 403 on pending->picked/settled."""
        from accounts.models import RoleModuleScope

        perm_map, _, _ = sync_registered_permissions()
        stock_approver_role = Role.objects.create(
            name='po_approve_stock_only', display_name='اعتماد ومخزون مشتريات بدون فوترة', is_active=True
        )
        stock_approver_role.permissions.set([
            perm_map['module:purchases'],
            perm_map['purchases:orders/list'],
            perm_map['purchases:orders/view'],
            perm_map['purchases:orders/approve'],
            perm_map['purchases:orders/stock'],
        ])
        for mod in ('purchases', 'inventory', 'contacts'):
            RoleModuleScope.objects.update_or_create(
                role=stock_approver_role, module=mod, defaults={'view_scope': 'all', 'manage_scope': 'all'}
            )
        stock_user = User.objects.create_user(
            username='po_stock_no_inv', email='po_stock_no_inv@example.com',
            password='Pass123456!', role=stock_approver_role,
        )
        self.client.force_login(stock_user)

        po_pending = self._create_pending_po()
        for target_status in ('picked', 'settled'):
            resp = self.client.post(
                reverse('purchase_order_update_status_ajax', args=[po_pending.pk]),
                {'status': target_status},
                headers={'x-requested-with': 'XMLHttpRequest'},
            )
            self.assertEqual(resp.status_code, 403, f"pending -> {target_status} must require purchases:orders/invoice")
            po_pending.refresh_from_db()
            self.assertEqual(po_pending.status, 'pending')
            self.assertFalse(po_pending.stock_posted)
            self.assertFalse(po_pending.financial_posted)

        # Legitimate stock-only transition (approved -> picked) still succeeds without invoice permission
        po_approved = self._create_pending_po()
        PurchaseOrder.objects.filter(pk=po_approved.pk).update(status='approved')
        resp_ok = self.client.post(
            reverse('purchase_order_update_status_ajax', args=[po_approved.pk]),
            {'status': 'picked'},
            headers={'x-requested-with': 'XMLHttpRequest'},
        )
        self.assertEqual(resp_ok.status_code, 200)
        po_approved.refresh_from_db()
        self.assertEqual(po_approved.status, 'picked')
        self.assertTrue(po_approved.stock_posted)
        self.assertFalse(po_approved.financial_posted)


class Stage1CP008NotificationReliabilityTests(TestCase):
    """P0-08: Audit dedupe_key per log entry, safe terminal push pruning, queue health monitoring."""

    @classmethod
    def setUpTestData(cls):
        sync_registered_permissions()

    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True}
        )
        self.actor = User.objects.create_superuser(
            username='s1c_n_actor', email='s1c_na@example.com', password='Pass123456!', role=self.super_role
        )
        self.recipient = User.objects.create_superuser(
            username='s1c_n_recip', email='s1c_nr@example.com', password='Pass123456!', role=self.super_role
        )
        RoleNotificationRule.objects.update_or_create(
            role=self.super_role,
            event_code='sales.order_updated',
            defaults={'is_enabled': True, 'delivery_mode': 'all_in_scope', 'same_area_only': False, 'include_actor': False},
        )
        self.device = NotificationDevice.objects.create(
            user=self.recipient,
            platform='android',
            device_token='fcm_stage1c_dummy_device_token_1234567890',
            is_active=True,
        )

    def test_repeated_audit_edits_generate_distinct_notifications_while_same_log_replay_is_idempotent(self):
        log1 = SecurityAuditLog.objects.create(
            actor=self.actor,
            action_type='SALES_ORDER_UPDATED',
            module='sales',
            record_id='901',
            record_name='SO-901',
            description='تعديل أول',
            status='SUCCESS',
        )
        log2 = SecurityAuditLog.objects.create(
            actor=self.actor,
            action_type='SALES_ORDER_UPDATED',
            module='sales',
            record_id='901',
            record_name='SO-901',
            description='تعديل ثانٍ',
            status='SUCCESS',
        )
        # Signal already ran inside on_commit? In TestCase (atomic), trigger explicitly & replay log1
        Notification.objects.filter(recipient=self.recipient).delete()
        with self.captureOnCommitCallbacks(execute=True):
            dispatch_from_audit_log(log1)
            dispatch_from_audit_log(log1)  # exact same log entry replay -> MUST dedupe
            dispatch_from_audit_log(log2)  # distinct second edit -> MUST NOT be suppressed

        notifs = list(Notification.objects.filter(recipient=self.recipient, event_code='sales.order_updated'))
        self.assertEqual(len(notifs), 2)
        keys = {n.dedupe_key for n in notifs}
        self.assertEqual(keys, {f'audit:SALES_ORDER_UPDATED:901:log{log1.pk}', f'audit:SALES_ORDER_UPDATED:901:log{log2.pk}'})

    def test_prune_old_notifications_prunes_terminal_push_attempts_and_preserves_active_rows(self):
        old_dt = timezone.now() - timedelta(days=120)
        recent_dt = timezone.now() - timedelta(days=5)

        n_old = Notification.objects.create(recipient=self.recipient, event_code='sales.order_updated', title='قديم', body='قديم')
        Notification.objects.filter(pk=n_old.pk).update(created_at=old_dt)
        n_new = Notification.objects.create(recipient=self.recipient, event_code='sales.order_updated', title='حديث', body='حديث')
        Notification.objects.filter(pk=n_new.pk).update(created_at=recent_dt)

        def _mk_attempt(status_val, created_dt, locked=False):
            a = PushDeliveryAttempt.objects.create(
                device=self.device,
                recipient=self.recipient,
                status=status_val,
                locked_at=timezone.now() if locked else None,
            )
            PushDeliveryAttempt.objects.filter(pk=a.pk).update(created_at=created_dt)
            return a

        old_sent = _mk_attempt('sent', old_dt)
        old_dead = _mk_attempt('dead_letter', old_dt)
        old_invalid = _mk_attempt('invalid_token', old_dt)
        old_pending = _mk_attempt('pending', old_dt)
        old_retrying = _mk_attempt('retrying', old_dt)
        old_locked_sent = _mk_attempt('sent', old_dt, locked=True)
        new_sent = _mk_attempt('sent', recent_dt)

        # Dry run deletes nothing
        out = io.StringIO()
        call_command('prune_old_notifications', '--days', '90', '--dry-run', stdout=out)
        self.assertIn('[DRY-RUN]', out.getvalue())
        self.assertTrue(Notification.objects.filter(pk=n_old.pk).exists())
        self.assertTrue(PushDeliveryAttempt.objects.filter(pk=old_sent.pk).exists())

        # Real run deletes old notification + old unlocked terminal push attempts ONLY
        call_command('prune_old_notifications', '--days', '90', stdout=out)
        self.assertFalse(Notification.objects.filter(pk=n_old.pk).exists())
        self.assertTrue(Notification.objects.filter(pk=n_new.pk).exists())

        self.assertFalse(PushDeliveryAttempt.objects.filter(pk=old_sent.pk).exists())
        self.assertFalse(PushDeliveryAttempt.objects.filter(pk=old_dead.pk).exists())
        self.assertFalse(PushDeliveryAttempt.objects.filter(pk=old_invalid.pk).exists())

        self.assertTrue(PushDeliveryAttempt.objects.filter(pk=old_pending.pk).exists())
        self.assertTrue(PushDeliveryAttempt.objects.filter(pk=old_retrying.pk).exists())
        self.assertTrue(PushDeliveryAttempt.objects.filter(pk=old_locked_sent.pk).exists())
        self.assertTrue(PushDeliveryAttempt.objects.filter(pk=new_sent.pk).exists())

    def test_push_queue_health_silent_when_fcm_disabled_and_warns_when_fcm_enabled_with_stale_pending(self):
        stale_dt = timezone.now() - timedelta(minutes=45)
        att = PushDeliveryAttempt.objects.create(device=self.device, recipient=self.recipient, status='pending')
        PushDeliveryAttempt.objects.filter(pk=att.pk).update(created_at=stale_dt)

        # 1. FCM disabled -> healthy, zero false warnings
        with patch('notifications.fcm_provider.FCMProvider.validate_configuration', return_value={'fcm_configured': False, 'errors': []}):
            h_off = NotificationService.get_push_queue_health(stale_minutes=15)
            self.assertFalse(h_off['fcm_configured'])
            self.assertTrue(h_off['is_healthy'])
            self.assertEqual(h_off['warnings'], [])

        # 2. FCM enabled -> degraded with clear warning & zero token exposure
        with patch('notifications.fcm_provider.FCMProvider.validate_configuration', return_value={'fcm_configured': True, 'errors': []}):
            h_on = NotificationService.get_push_queue_health(stale_minutes=15)
            self.assertTrue(h_on['fcm_configured'])
            self.assertFalse(h_on['is_healthy'])
            self.assertEqual(h_on['stale_pending_count'], 1)
            self.assertTrue(len(h_on['warnings']) >= 1)
            self.assertNotIn(self.device.device_token, json.dumps(h_on))


class Stage1CP009SentinelsAndSequencesTests(TestCase):
    """P0-09: MySQL-safe unique sentinels & DocumentSequenceService formatting/compatibility tests."""

    @classmethod
    def setUpTestData(cls):
        sync_registered_permissions()

    def setUp(self):
        self.role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True}
        )
        self.user = User.objects.create_superuser(
            username='s1c_seq_u', email='s1c_seq@example.com', password='Pass123456!', role=self.role
        )
        self.gov, _ = Area.objects.get_or_create(code='S1C-G2', defaults={'name': 'جيزة 1C', 'area_type': 'governorate'})
        self.brick, _ = Area.objects.get_or_create(code='S1C-B2', defaults={'name': 'دقي 1C', 'area_type': 'subarea', 'parent': self.gov})
        self.contact = Contact.objects.create(name='د. تسلسل 1C', is_customer=True, status='customer', area=self.gov, brick=self.brick)
        self.tpl = VisitTemplate.objects.create(name='s1c_tpl', display_name_ar='قالب 1C')

    def test_visit_active_open_owner_sentinel_enforced_at_db_and_cleared_on_partial_update_fields(self):
        v1 = Visit.objects.create(
            owner=self.user,
            contact=self.contact,
            template=self.tpl,
            date=timezone.localdate(),
            status='started',
            started_at=timezone.now(),
        )
        self.assertEqual(v1.active_open_owner_id, self.user.pk)

        # Even bypassing Visit.save() via bulk_create, the DB UNIQUE index rejects a second open visit for same owner
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Visit.objects.bulk_create([
                    Visit(
                        serial_num=999991,
                        owner=self.user,
                        contact=self.contact,
                        template=self.tpl,
                        date=timezone.localdate(),
                        status='started',
                        started_at=timezone.now(),
                        active_open_owner_id=self.user.pk,
                    )
                ])

        # Ending v1 via partial update_fields=['status', 'ended_at'] MUST clear active_open_owner_id=None
        v1.status = 'finished'
        v1.ended_at = timezone.now()
        v1.save(update_fields=['status', 'ended_at'])
        v1.refresh_from_db()
        self.assertIsNone(v1.active_open_owner_id)

        # Now a second open visit for same owner succeeds, AND multiple finished visits coexist cleanly
        v2 = Visit.objects.create(
            owner=self.user,
            contact=self.contact,
            template=self.tpl,
            date=timezone.localdate(),
            status='started',
            started_at=timezone.now(),
        )
        self.assertEqual(v2.active_open_owner_id, self.user.pk)
        v2.status = 'finished'
        v2.ended_at = timezone.now()
        v2.save(update_fields=['status', 'ended_at'])
        self.assertEqual(Visit.objects.filter(owner=self.user, status='finished', active_open_owner_id__isnull=True).count(), 2)

    def test_template_question_active_system_key_and_plan_edit_request_sentinels(self):
        # Multiple blank-key questions allowed
        q1 = VisitTemplateQuestion.objects.create(template=self.tpl, text_ar='سؤال 1', question_type='text', system_key='')
        q2 = VisitTemplateQuestion.objects.create(template=self.tpl, text_ar='سؤال 2', question_type='text', system_key='')
        self.assertIsNone(q1.active_system_key)
        self.assertIsNone(q2.active_system_key)

        # Unique non-blank system_key per template enforced at DB level
        qo = VisitTemplateQuestion.objects.create(template=self.tpl, text_ar='نتيجة الزيارة', question_type='single_choice', system_key='visit_outcome')
        self.assertEqual(qo.active_system_key, 'visit_outcome')
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                VisitTemplateQuestion.objects.bulk_create([
                    VisitTemplateQuestion(
                        template=self.tpl,
                        text_ar='مكرر',
                        question_type='single_choice',
                        system_key='visit_outcome',
                        active_system_key='visit_outcome',
                    )
                ])

        # VisitPlanEditRequest pending_plan_id sentinel
        plan = VisitPlan.objects.create(plan_id='VP-S1C-1', assignee=self.user, date=timezone.localdate(), created_by=self.user)
        r1 = VisitPlanEditRequest.objects.create(plan=plan, requested_by=self.user, status='pending')
        self.assertEqual(r1.pending_plan_id, plan.pk)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                VisitPlanEditRequest.objects.bulk_create([
                    VisitPlanEditRequest(plan=plan, requested_by=self.user, status='pending', pending_plan_id=plan.pk)
                ])
        r1.status = 'completed'
        r1.save(update_fields=['status'])
        r1.refresh_from_db()
        self.assertIsNone(r1.pending_plan_id)

        # Multiple completed requests coexist cleanly
        r2 = VisitPlanEditRequest.objects.create(plan=plan, requested_by=self.user, status='completed')
        self.assertIsNone(r2.pending_plan_id)

    def test_document_sequence_preserves_legacy_formats_handles_explicit_serials_and_custom_prefix(self):
        # Legacy default prefixes & starts preserved
        c1 = Contact.objects.create(name='C-Seq-1', is_customer=True, status='customer', area=self.gov, brick=self.brick)
        c2 = Contact.objects.create(name='C-Seq-2', is_customer=True, status='customer', area=self.gov, brick=self.brick)
        self.assertEqual(c2.serial_num, c1.serial_num + 1)

        # Explicit high serial inserted manually -> next auto serial advances safely past it
        Contact.objects.create(serial_num=6489, name='C-Seq-High', is_customer=True, status='customer', area=self.gov, brick=self.brick)
        c3 = Contact.objects.create(name='C-Seq-AfterHigh', is_customer=True, status='customer', area=self.gov, brick=self.brick)
        self.assertGreater(c3.serial_num, 6489)

        # Agreement starts >= 223
        ag_type, _ = AgreementType.objects.get_or_create(name='s1c_ag_type', defaults={'display_name_ar': 'اتفاقية تجارية'})
        ag = Agreement.objects.create(title='اتفاقية 1C', type=ag_type, customer=self.contact, created_by=self.user)
        self.assertGreaterEqual(ag.serial_num, 223)

        # Custom company prefix configured in DocumentSequence works transparently
        DocumentSequence.objects.update_or_create(
            doc_type='sales_order',
            scope_key='',
            defaults={'prefix': 'ACME-SO-', 'padding': 4, 'next_number': 700},
        )
        wh = Warehouse.objects.create(name='WH-PFX', code='WH-PFX', is_active=True)
        so = SalesOrder.objects.create(customer=self.contact, source_warehouse=wh, created_by=self.user)
        self.assertEqual(so.serial_num, 700)
        self.assertEqual(so.order_number, 'ACME-SO-0700')

        # Yearly formatted sequence (JournalEntry)
        AccountingSeedService.ensure_chart_of_accounts()
        _ensure_open_fiscal_year(2028)
        je_num = AccountingPostingService._next_entry_number(date(2028, 1, 15))
        self.assertEqual(je_num, 'JE-2028-00001')
        je_num2 = AccountingPostingService._next_entry_number(date(2028, 1, 16))
        self.assertEqual(je_num2, 'JE-2028-00002')

    def test_db_deploy_check_detects_open_visit_sentinel_anomalies_read_only(self):
        """REV-005: db_deploy_check surfaces open-visit sentinel anomalies without mutating the DB."""
        from master_data.management.commands.db_deploy_check import Command as DbDeployCheckCommand

        cmd = DbDeployCheckCommand(stdout=io.StringIO(), stderr=io.StringIO())
        errors_clean, warnings_clean = [], []
        cmd._check_host_configuration_integrity(errors_clean, warnings_clean)
        self.assertFalse(any('Open-visit sentinel anomaly' in w for w in warnings_clean))
        self.assertIn('Open Visits   : OK', cmd.stdout.getvalue())

        # Simulate a legacy open visit with NULL active_open_owner_id sentinel
        v = Visit.objects.create(
            owner=self.user,
            contact=self.contact,
            template=self.tpl,
            date=timezone.localdate(),
            status='started',
            started_at=timezone.now(),
        )
        Visit.objects.filter(pk=v.pk).update(active_open_owner_id=None)

        cmd2 = DbDeployCheckCommand(stdout=io.StringIO(), stderr=io.StringIO())
        errors_anom, warnings_anom = [], []
        cmd2._check_host_configuration_integrity(errors_anom, warnings_anom)
        self.assertTrue(
            any('Open-visit sentinel anomaly' in w and '1 open visit(s)' in w for w in warnings_anom),
            f"Expected sentinel anomaly warning, got: {warnings_anom}",
        )
        # Strictly read-only: row untouched
        v.refresh_from_db()
        self.assertIsNone(v.active_open_owner_id)


class Stage1CConcurrencyTransactionTests(TransactionTestCase):
    """
    Real multi-threaded concurrency tests (TransactionTestCase).
    On MySQL/InnoDB these exercise true row-level locking (`SELECT ... FOR UPDATE`).
    On SQLite in-memory tests validate atomicity, monotonic sequences, and non-over-allocation.
    """

    def setUp(self):
        sync_registered_permissions()
        AccountingSeedService.ensure_chart_of_accounts()
        acc_cfg = AccountingSettings.get_settings()
        acc_cfg.auto_post_operational_entries = False
        acc_cfg.save()
        self.role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True}
        )
        self.admin = User.objects.create_superuser(
            username='s1c_conc_admin', email='s1c_conc@example.com', password='Pass123456!', role=self.role
        )
        self.gov, _ = Area.objects.get_or_create(code='S1C-CG', defaults={'name': 'القاهرة C', 'area_type': 'governorate'})
        self.brick, _ = Area.objects.get_or_create(code='S1C-CB', defaults={'name': 'المعادي C', 'area_type': 'subarea', 'parent': self.gov})
        self.supplier = Contact.objects.create(
            name='مورد تزامن 1C', is_supplier=True, status='customer', area=self.gov, brick=self.brick
        )
        self.vault = Vault.objects.create(
            name='خزنة تزامن 1C', vault_type='cash', current_balance=Decimal('50000.00'), is_active=True
        )
        self.wh = Warehouse.objects.create(name='مخزن تزامن 1C', code='WH-CONC', is_active=True)
        self.cat = ProductCategory.objects.create(name='فئة تزامن', code='CAT-CONC')
        self.prod = Product.objects.create(
            name='صنف تزامن', sku_code='PRD-CONC', category=self.cat, retail_price=Decimal('100.00'), default_purchase_cost=Decimal('50.00')
        )

    def test_vendor_installment_partial_sequential_and_reversal_integrity(self):
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            items_data=[{'product': self.prod, 'quantity': Decimal('20'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
            order_date=date(2026, 6, 1),
        )
        self.assertEqual(po.grand_total, Decimal('1000.00'))
        inst = VendorInstallment.objects.get(transaction__purchase_order=po)
        self.assertEqual(inst.open_amount, Decimal('1000.00'))

        p1 = TreasuryService.record_vendor_payment(
            supplier=self.supplier, vault=self.vault, amount=Decimal('400.00'), user=self.admin, purchase_order=po
        )
        p2 = TreasuryService.record_vendor_payment(
            supplier=self.supplier, vault=self.vault, amount=Decimal('600.00'), user=self.admin, purchase_order=po
        )
        inst.refresh_from_db()
        self.assertTrue(inst.is_settled)
        self.assertEqual(inst.closed_amount, Decimal('1000.00'))
        self.assertEqual(inst.open_amount, Decimal('0.00'))

        # Third payment against fully settled PO must fail (cap enforcement)
        with self.assertRaises(ValidationError):
            TreasuryService.record_vendor_payment(
                supplier=self.supplier, vault=self.vault, amount=Decimal('1.00'), user=self.admin, purchase_order=po
            )

        # Reversing p1 restores exact 400.00 open_amount
        TreasuryService.reverse_vendor_payment(p1, self.admin, reason='اختبار عكس')
        inst.refresh_from_db()
        self.assertFalse(inst.is_settled)
        self.assertEqual(inst.closed_amount, Decimal('600.00'))
        self.assertEqual(inst.open_amount, Decimal('400.00'))
        self.assertIsNotNone(p2.pk)

    def test_concurrent_vendor_payments_cannot_overallocate_installment(self):
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            items_data=[{'product': self.prod, 'quantity': Decimal('20'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
            order_date=date(2026, 6, 2),
        )
        # Skip multi-thread SQLite in-memory locking contention; run true threads on MySQL/Postgres,
        # and deterministic sequential-barrier verification on SQLite :memory:.
        if connection.vendor == 'sqlite':
            p1 = TreasuryService.record_vendor_payment(
                supplier=self.supplier, vault=self.vault, amount=Decimal('700.00'), user=self.admin, purchase_order=po
            )
            with self.assertRaises(ValidationError):
                TreasuryService.record_vendor_payment(
                    supplier=self.supplier, vault=self.vault, amount=Decimal('500.00'), user=self.admin, purchase_order=po
                )
            inst = VendorInstallment.objects.get(transaction__purchase_order=po)
            self.assertEqual(inst.closed_amount, Decimal('700.00'))
            self.assertEqual(inst.open_amount, Decimal('300.00'))
            self.assertEqual(p1.amount, Decimal('700.00'))
            return

        # True multi-threaded race on MySQL/InnoDB: 2 threads simultaneously try to pay 700 on a 1000 PO
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                p = TreasuryService.record_vendor_payment(
                    supplier=self.supplier, vault=self.vault, amount=Decimal('700.00'), user=self.admin, purchase_order=po
                )
                results.append(p.pk)
            except Exception as exc:
                errors.append(exc)
            finally:
                close_old_connections()

        threads = [threading.Thread(target=worker) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)

        self.assertEqual(len(results), 1, f"Expected exactly 1 payment to succeed; got results={results}, errors={errors}")
        self.assertEqual(len(errors), 1)
        inst = VendorInstallment.objects.get(transaction__purchase_order=po)
        self.assertEqual(inst.closed_amount, Decimal('700.00'))
        self.assertEqual(inst.open_amount, Decimal('300.00'))
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('49300.00'))

    def test_document_sequence_concurrent_allocation_uniqueness(self):
        if connection.vendor == 'sqlite':
            nums = [
                DocumentSequenceService.next_serial('stage1c_stress', default_start=100)
                for _ in range(20)
            ]
            self.assertEqual(nums, list(range(100, 120)))
            return

        # True multi-threaded MySQL/InnoDB stress test: 10 threads allocate 5 serials each = 50 unique monotonic serials
        barrier = threading.Barrier(10)
        allocated = []
        lock = threading.Lock()
        errors = []

        def worker():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                local_vals = []
                for _ in range(5):
                    local_vals.append(DocumentSequenceService.next_serial('stage1c_mysql_stress', default_start=1))
                with lock:
                    allocated.extend(local_vals)
            except Exception as exc:
                with lock:
                    errors.append(exc)
            finally:
                close_old_connections()

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)

        self.assertEqual(errors, [])
        self.assertEqual(len(allocated), 50)
        self.assertEqual(sorted(allocated), list(range(1, 51)))

    def test_concurrent_vendor_payment_and_reversal_same_vault_and_po_no_deadlock(self):
        """REV-001: reverse_vendor_payment locks Vault strictly before PurchaseOrder, avoiding InnoDB deadlock."""
        import inspect

        rev_src = inspect.getsource(TreasuryService.reverse_vendor_payment)
        vault_lock_idx = rev_src.find('Vault.objects.select_for_update()')
        po_lock_idx = rev_src.find('PurchaseOrder.objects.select_for_update()')
        self.assertGreater(vault_lock_idx, -1)
        self.assertGreater(po_lock_idx, -1)
        self.assertLess(
            vault_lock_idx, po_lock_idx,
            "reverse_vendor_payment must lock Vault strictly before PurchaseOrder to match record/update lock order",
        )

        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            items_data=[{'product': self.prod, 'quantity': Decimal('20'), 'unit_price': Decimal('50.00')}],
            user=self.admin,
            order_date=date(2026, 6, 3),
        )
        p1 = TreasuryService.record_vendor_payment(
            supplier=self.supplier, vault=self.vault, amount=Decimal('400.00'), user=self.admin, purchase_order=po
        )

        if connection.vendor == 'sqlite':
            TreasuryService.record_vendor_payment(
                supplier=self.supplier, vault=self.vault, amount=Decimal('300.00'), user=self.admin, purchase_order=po
            )
            TreasuryService.reverse_vendor_payment(p1, self.admin, reason='اختبار ترتيب الأقفال')
            self.vault.refresh_from_db()
            inst = VendorInstallment.objects.get(transaction__purchase_order=po)
            self.assertEqual(self.vault.current_balance, Decimal('49700.00'))
            self.assertEqual(inst.closed_amount, Decimal('300.00'))
            self.assertEqual(inst.open_amount, Decimal('700.00'))
            return

        # True multi-threaded InnoDB concurrency test on same (Vault, PurchaseOrder) pair
        barrier = threading.Barrier(2)
        errors = []

        def do_pay():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                TreasuryService.record_vendor_payment(
                    supplier=self.supplier, vault=self.vault, amount=Decimal('300.00'), user=self.admin, purchase_order=po
                )
            except Exception as exc:
                errors.append(('pay', exc))
            finally:
                close_old_connections()

        def do_reverse():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                TreasuryService.reverse_vendor_payment(p1, self.admin, reason='عكس متزامن')
            except Exception as exc:
                errors.append(('reverse', exc))
            finally:
                close_old_connections()

        t1 = threading.Thread(target=do_pay)
        t2 = threading.Thread(target=do_reverse)
        t1.start()
        t2.start()
        t1.join(timeout=15)
        t2.join(timeout=15)

        self.assertEqual(errors, [], f"Concurrent payment + reversal should never deadlock; got {errors}")
        self.vault.refresh_from_db()
        inst = VendorInstallment.objects.get(transaction__purchase_order=po)
        self.assertEqual(self.vault.current_balance, Decimal('49700.00'))
        self.assertEqual(inst.closed_amount, Decimal('300.00'))
        self.assertEqual(inst.open_amount, Decimal('700.00'))
