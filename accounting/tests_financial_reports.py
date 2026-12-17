from datetime import date
from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from accounting.models import Account, JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService
from accounts.models import Role, User
from contacts.models import Contact
from master_data.models import Area, ExpenseType
from sales.models import CustomerAccount
from treasury.models import Vault


class FinancialReportsAndOpeningBalanceTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        self.role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True})
        self.admin = User.objects.create_user(username='fin_admin', password='p', role=self.role, is_superuser=True)
        self.gov = Area.objects.create(name='Cairo', code='FR-CAI', area_type='governorate')
        self.vault = Vault.objects.create(name='Main Cash', vault_type='cash', current_balance=Decimal('5000.00'), is_active=True)
        self.cust = Contact.objects.create(name='Test Customer', is_customer=True, status='customer', area=self.gov)
        CustomerAccount.objects.update_or_create(customer=self.cust, defaults={'current_balance': Decimal('2000.00')})

    def test_opening_balance_dry_run_and_apply_idempotent(self):
        out = StringIO()
        call_command('accounting_init_opening_balances', '--cutoff-date', '2027-01-01', stdout=out)
        self.assertIn('DRY-RUN COMPLETE', out.getvalue())
        self.assertEqual(JournalEntry.objects.filter(source_type='opening_balance').count(), 0)

        out2 = StringIO()
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2027-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2027-01-01',
            stdout=out2,
        )
        self.assertEqual(JournalEntry.objects.filter(source_type='opening_balance').count(), 1)
        je = JournalEntry.objects.get(source_type='opening_balance')
        self.assertEqual(je.total_debit, je.total_credit)
        self.assertEqual(je.total_debit, Decimal('7000.00'))

        # Verify subledger reconciliation matches 100%
        rec = FinancialReportingService.get_subledger_reconciliation()
        rec_map = {r['label']: r for r in rec}
        self.assertTrue(rec_map['العملاء (AR — 1200)']['is_matched'])
        self.assertTrue(rec_map['الخزن والبنوك والعهد (1110+1120+1130)']['is_matched'])

        # Idempotent second run refuses duplicate
        out3 = StringIO()
        call_command(
            'accounting_init_opening_balances',
            '--cutoff-date', '2027-01-01',
            '--apply',
            '--confirm', 'POST OPENING 2027-01-01',
            stdout=out3,
        )
        self.assertIn('ALREADY posted', out3.getvalue())
        self.assertEqual(JournalEntry.objects.filter(source_type='opening_balance').count(), 1)

    def test_trial_balance_pnl_balance_sheet_cash_flow(self):
        # Post opening + sales revenue + expense
        acc_cash = Account.objects.get(code='1110')
        acc_rev = Account.objects.get(code='4100')
        AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 2, 10),
            description='Direct cash revenue test',
            lines_data=[
                {'account': acc_cash, 'debit': Decimal('10000.00'), 'credit': Decimal('0.00')},
                {'account': acc_rev, 'debit': Decimal('0.00'), 'credit': Decimal('10000.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )
        et = ExpenseType.objects.filter(is_active=True, gl_account__isnull=False).first()
        ExpenseService.create_expense(
            expense_date=date(2027, 2, 15),
            expense_type=et,
            amount=Decimal('1500.00'),
            description='Office supplies',
            user=self.admin,
            payment_mode='paid_vault',
            vault=self.vault,
        )

        tb = FinancialReportingService.get_trial_balance(date(2027, 1, 1), date(2027, 12, 31))
        self.assertTrue(tb['is_balanced'])

        pnl = FinancialReportingService.get_monthly_pnl(2027)
        self.assertEqual(pnl['ytd']['sales_revenue'], Decimal('10000.00'))
        self.assertEqual(pnl['ytd']['total_expenses'], Decimal('1500.00'))
        self.assertEqual(pnl['ytd']['net_profit'], Decimal('8500.00'))

        bs = FinancialReportingService.get_balance_sheet(date(2027, 12, 31))
        self.assertTrue(bs['is_balanced'])
        self.assertEqual(bs['current_net_income'], Decimal('8500.00'))

        cf = FinancialReportingService.get_cash_flow(date(2027, 1, 1), date(2027, 12, 31))
        self.assertEqual(cf['total_inflows'], Decimal('10000.00'))
        self.assertEqual(cf['total_outflows'], Decimal('1500.00'))
        self.assertEqual(cf['net_change'], Decimal('8500.00'))
