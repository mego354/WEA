from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase

from accounts.models import SecurityAuditLog, User
from contacts.models import Contact
from inventory.models import Warehouse
from sales.management.commands.repair_missing_sales_ledger import find_orders_missing_ledger
from sales.models import CustomerAccount, CustomerTransaction, SalesOrder


class RepairMissingSalesLedgerTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_user(username='adm_rml', password='Password123!', is_superuser=True)
        self.wh = Warehouse.objects.create(name='WH-RML', assigned_user=self.admin, is_active=True)
        self.customer = Contact.objects.create(
            name='C RML', is_customer=True, status='customer', account_type='Pharmacy', created_by=self.admin,
        )
        self.account = CustomerAccount.get_or_create_for_customer(self.customer)

        def mk(number, total):
            return SalesOrder.objects.create(
                customer=self.customer, source_warehouse=self.wh, order_date=date(2026, 11, 25),
                status='invoiced', financial_posted=True, grand_total=Decimal(total), subtotal=Decimal(total),
                order_number=number, serial_num=int(number.lstrip('#')), created_by=self.admin,
            )

        self.present = mk('#1001', '100.00')
        self.missing = mk('#1002', '475.00')
        # Legacy-style ledger row for #1001 (no FK), as imported from Excel.
        CustomerTransaction.objects.create(
            account=self.account, transaction_type='debit', reason='sales', transaction_date=date(2026, 11, 25),
            debit=Decimal('100.00'), credit=Decimal('0.00'), running_balance=Decimal('100.00'),
            description='sales #1001', created_by=None,
        )
        self.account.current_balance = Decimal('100.00')
        self.account.save(update_fields=['current_balance'])

    def _run(self, *args):
        out = StringIO()
        call_command('repair_missing_sales_ledger', *args, stdout=out)
        return out.getvalue()

    def test_detects_only_missing_order(self):
        ids = {o.pk for o in find_orders_missing_ledger()}
        self.assertIn(self.missing.pk, ids)
        self.assertNotIn(self.present.pk, ids)

    def test_dry_run_writes_nothing(self):
        before = CustomerTransaction.objects.count()
        self._run()
        self.assertEqual(CustomerTransaction.objects.count(), before)

    def test_apply_creates_debit_raises_balance_and_is_idempotent(self):
        self._run('--apply')
        tx = CustomerTransaction.objects.get(sales_order=self.missing)
        self.assertEqual(tx.debit, Decimal('475.00'))
        self.assertEqual(tx.transaction_type, 'debit')
        self.account.refresh_from_db()
        self.assertEqual(self.account.current_balance, Decimal('575.00'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='CUSTOMER_LEDGER_BACKFILLED').exists())
        count = CustomerTransaction.objects.count()
        self._run('--apply')
        self.assertEqual(CustomerTransaction.objects.count(), count)
        self.account.refresh_from_db()
        self.assertEqual(self.account.current_balance, Decimal('575.00'))
