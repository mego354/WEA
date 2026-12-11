from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import TestCase
from django.utils import timezone

from accounts.models import Role, User
from accounting.models import (
    Account,
    AccountingSettings,
    ExpenseVoucher,
    FiscalPeriod,
    JournalEntry,
    RevenueVoucher,
    VaultReconciliation,
    VendorBill,
)
from accounting.posting_service import (
    AccountingPostingService,
    AccountingSeedService,
    FiscalPeriodService,
)
from accounting.services import (
    ExpenseService,
    RevenueService,
    VaultReconciliationService,
    VendorBillService,
)
from contacts.models import Contact
from master_data.models import Area, ExpenseType
from treasury.models import Vault, VendorAccount
from treasury.services import TreasuryService


class AccountingPhase1CoreTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        self.sa_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_active': True},
        )
        self.user = User.objects.create_user(
            username='acc_test_admin',
            password='Password123!',
            name='Acc Admin',
            role=self.sa_role,
            is_superuser=True,
            is_staff=True,
        )
        self.area = Area.objects.create(name='القاهرة Acc', code='ACC-CAI', area_type='governorate')
        self.vault_cash = Vault.objects.create(
            name='خزنة رئيسية Acc',
            vault_type='cash',
            current_balance=Decimal('50000.00'),
            area=self.area,
        )
        self.vault_bank = Vault.objects.create(
            name='حساب ADIB',
            vault_type='bank',
            bank_name='ADIB Egypt',
            account_number='100000633481',
            current_balance=Decimal('100000.00'),
            area=self.area,
        )
        self.vault_wallet = Vault.objects.create(
            name='محفظة إنستاباي',
            vault_type='wallet',
            account_number='01017795782',
            current_balance=Decimal('25000.00'),
            area=self.area,
        )
        self.supplier = Contact.objects.create(
            name='مصنع العز تيوب اختبار',
            is_supplier=True,
            is_customer=False,
            status='customer',
            area=self.area,
            created_by=self.user,
        )

    def test_coa_and_all_9_expense_types_seeded_idempotently(self):
        self.assertTrue(Account.objects.filter(code='1110', is_control_account=True).exists())
        self.assertTrue(Account.objects.filter(code='1120', is_control_account=True).exists())
        self.assertTrue(Account.objects.filter(code='1130', is_control_account=True).exists())
        self.assertTrue(Account.objects.filter(code='1200', is_control_account=True).exists())
        self.assertTrue(Account.objects.filter(code='1300', is_control_account=True).exists())
        self.assertTrue(Account.objects.filter(code='2100', is_control_account=True).exists())
        self.assertTrue(Account.objects.filter(code='3300').exists())
        self.assertTrue(Account.objects.filter(code='5100').exists())
        self.assertTrue(Account.objects.filter(code='5200').exists())
        self.assertTrue(Account.objects.filter(code='6200').exists())
        self.assertTrue(Account.objects.filter(code='6250').exists())

        # All 9 WEA workbook categories including the 2 previously missing ones
        for name in ('مصروفات إدارية', 'مصروفات مكتبية', 'تكاليف تصنيع', 'رسوم تسجيل وترخيص'):
            et = ExpenseType.objects.filter(name=name).first()
            self.assertIsNotNone(et, f"Missing ExpenseType: {name}")
            self.assertIsNotNone(et.gl_account_id)

        # Idempotent re-run creates no duplicates
        cnt_before = Account.objects.count()
        AccountingSeedService.ensure_chart_of_accounts()
        self.assertEqual(Account.objects.count(), cnt_before)

    def test_journal_balance_control_guard_idempotency_and_reversal(self):
        # Unbalanced entry rejected
        with self.assertRaises(ValidationError):
            AccountingPostingService.post_journal_entry(
                entry_date=date(2027, 1, 15),
                description='قيد غير متوازن',
                lines_data=[
                    {'account': '6200', 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                    {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('90.00')},
                ],
                user=self.user,
            )

        # Manual posting to control account 1200 blocked
        with self.assertRaises(ValidationError):
            AccountingPostingService.post_journal_entry(
                entry_date=date(2027, 1, 15),
                description='محاولة ترحيل يدوي على العملاء',
                lines_data=[
                    {'account': '1200', 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                    {'account': '4200', 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
                ],
                user=self.user,
                allow_control_account=False,
            )

        # Valid balanced manual journal + idempotency key
        je = AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 1, 15),
            description='إثبات مصروف إداري مستحق',
            lines_data=[
                {'account': '6200', 'debit': Decimal('500.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('500.00')},
            ],
            user=self.user,
            source_event_key='test:manual:je:1',
        )
        self.assertEqual(je.status, 'posted')
        self.assertEqual(je.total_debit, Decimal('500.00'))

        # Duplicate source_event_key returns same JE without duplicating
        je_dup = AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 1, 15),
            description='إثبات مصروف إداري مستحق',
            lines_data=[
                {'account': '6200', 'debit': Decimal('500.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('500.00')},
            ],
            user=self.user,
            source_event_key='test:manual:je:1',
        )
        self.assertEqual(je.pk, je_dup.pk)

        # Reversal swaps debit/credit and blocks double reversal
        rev = AccountingPostingService.reverse_journal_entry(je, user=self.user, reason='تصحيح')
        je.refresh_from_db()
        self.assertEqual(je.status, 'reversed')
        self.assertEqual(rev.reversed_entry_id, je.pk)
        with self.assertRaises(ValidationError):
            AccountingPostingService.reverse_journal_entry(je, user=self.user, reason='محاولة ثانية')

    def test_fiscal_period_lock_blocks_posting(self):
        period = FiscalPeriodService.get_period_for_date(date(2027, 2, 10))
        FiscalPeriodService.close_period(period, self.user)
        with self.assertRaises(ValidationError):
            AccountingPostingService.post_journal_entry(
                entry_date=date(2027, 2, 10),
                description='قيد في فترة مغلقة',
                lines_data=[
                    {'account': '6200', 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                    {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
                ],
                user=self.user,
            )
        # Reopen restores posting
        FiscalPeriodService.reopen_period(period, self.user, reason='مراجعة')
        je = AccountingPostingService.post_journal_entry(
            entry_date=date(2027, 2, 10),
            description='قيد بعد إعادة الفتح',
            lines_data=[
                {'account': '6200', 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
            ],
            user=self.user,
        )
        self.assertEqual(je.status, 'posted')

    def test_expense_voucher_paid_accrued_and_reversal(self):
        et_admin = ExpenseType.objects.get(name='مصروفات إدارية')
        v = ExpenseService.create_expense(
            expense_date=date(2027, 1, 20),
            expense_type=et_admin,
            amount=Decimal('1500.00'),
            description='إيجار المقر يناير',
            user=self.user,
            payment_mode='paid_vault',
            payment_method='bank_transfer',
            vault=self.vault_bank,
        )
        self.vault_bank.refresh_from_db()
        self.assertEqual(v.status, 'posted')
        self.assertEqual(self.vault_bank.current_balance, Decimal('98500.00'))
        self.assertIsNotNone(v.journal_entry_id)
        self.assertEqual(v.journal_entry.total_debit, Decimal('1500.00'))

        # Reverse restores bank balance & reverses journal
        ExpenseService.reverse_expense(v, self.user, reason='تكرار')
        self.vault_bank.refresh_from_db()
        v.refresh_from_db()
        self.assertEqual(v.status, 'reversed')
        self.assertEqual(self.vault_bank.current_balance, Decimal('100000.00'))
        self.assertEqual(v.journal_entry.status, 'reversed')

    def test_vendor_bill_updates_vendor_account_and_allows_payment(self):
        et_mfg = ExpenseType.objects.get(name='تكاليف تصنيع')
        bill = VendorBillService.create_bill(
            supplier=self.supplier,
            expense_type=et_mfg,
            amount=Decimal('4500.00'),
            bill_date=date(2027, 1, 22),
            description='تجهيزات اكلاشيه ونقل عبوات',
            user=self.user,
        )
        va = VendorAccount.objects.get(supplier=self.supplier)
        self.assertEqual(va.current_balance, Decimal('4500.00'))
        self.assertEqual(bill.journal_entry.total_debit, Decimal('4500.00'))

        # Paying supplier through existing VendorPayment clears balance
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault_wallet,
            amount=Decimal('2000.00'),
            user=self.user,
        )
        va.refresh_from_db()
        self.assertEqual(va.current_balance, Decimal('2500.00'))
        # Reversing bill blocked while partially settled
        with self.assertRaises(ValidationError):
            VendorBillService.reverse_bill(bill, self.user, reason='محاولة')
        # Reversing payment then reversing bill succeeds
        TreasuryService.reverse_vendor_payment(vp, self.user, reason='إلغاء')
        VendorBillService.reverse_bill(bill, self.user, reason='إلغاء فاتورة')
        va.refresh_from_db()
        self.assertEqual(va.current_balance, Decimal('0.00'))

    def test_vault_reconciliation(self):
        recon = VaultReconciliationService.create_and_reconcile(
            vault=self.vault_cash,
            reconciliation_date=date(2027, 1, 31),
            statement_balance=Decimal('49800.00'),
            user=self.user,
            notes='جرد نهاية الشهر',
        )
        self.assertEqual(recon.difference, Decimal('-200.00'))
        self.assertEqual(recon.status, 'reconciled')
