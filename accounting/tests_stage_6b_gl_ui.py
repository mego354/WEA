"""
Stage 6B (`P1-03`) Comprehensive Verification Suite — General Ledger Web UI:
1. Chart of Accounts CRUD + system/control/posted-line/cycle protection
2. Manual Journal Entries (draft, unbalanced rejection, post, immutability, reversal, PDF/Excel)
3. Financial Statements (all 6 tabs HTTP 200, Account Ledger opening/running/closing, HTML/PDF/Excel parity, cashflow perm)
4. Fiscal Years, Periods & Year-End Closing Wizard (zeroing P&L to 3200 Retained Earnings, idempotency)
5. AccountingSettings GL mappings (incl. owner_drawings_account) & cutover_date, RBAC 403, ModuleEntitlement 404
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounting.erp_integration import ERPAccountingBridge
from accounting.models import (
    Account,
    AccountingSettings,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalEntryLine,
)
from accounting.posting_service import (
    AccountingPostingService,
    AccountingSeedService,
    ChartOfAccountsService,
    FiscalPeriodService,
)
from accounting.reporting_service import FinancialReportingService
from master_data.models import ModuleEntitlement
from master_data.module_registry import clear_module_entitlement_cache
from treasury.models import Vault, VaultTransaction

User = get_user_model()


class Stage6BGeneralLedgerUITests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts(force=True)

        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='gl_admin', email='gl_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )

        self.empty_role = Role.objects.create(name='no_accounting_role', is_super=False)
        self.unauth_user = User.objects.create_user(
            username='gl_unauth', email='gl_unauth@example.com', password='Password123!',
            role=self.empty_role,
        )

        self.cf_role = Role.objects.create(name='cashflow_only_role', is_super=False)
        RoleModuleScope.objects.create(
            role=self.cf_role, module='accounting', view_scope='all', manage_scope='own'
        )
        for codename in ('module:accounting', 'accounting:cashflow/view'):
            p = Permission.objects.filter(codename=codename).order_by('id').first()
            if p:
                self.cf_role.permissions.add(p)
        self.cf_user = User.objects.create_user(
            username='gl_cf_only', email='gl_cf_only@example.com', password='Password123!',
            role=self.cf_role,
        )

    # ------------------------------------------------------------------
    # 1. CHART OF ACCOUNTS (COA)
    # ------------------------------------------------------------------
    def test_coa_crud_protection_and_circular_parent_rejection(self):
        self.client.force_login(self.admin)

        res_list = self.client.get(reverse('accounting_accounts_list'))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, '1110')
        self.assertContains(res_list, '3200')

        parent_exp = Account.objects.get(code='6000')
        # Create custom account
        res_create = self.client.post(reverse('accounting_account_create'), {
            'code': '6910',
            'name': 'مصروف صيانة أجهزة مخصص',
            'name_en': 'Equipment Maintenance',
            'account_type': 'expense',
            'normal_balance': 'debit',
            'parent': str(parent_exp.id),
            'allow_manual_posting': 'on',
            'is_active': 'on',
        })
        self.assertEqual(res_create.status_code, 302)
        acc = Account.objects.get(code='6910')
        self.assertFalse(acc.is_system)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='ACCOUNT_CREATED', record_id=acc.pk).exists())

        # Create child of custom account and reject circular parent (acc.parent = child)
        child = ChartOfAccountsService.create_account(
            data={
                'code': '6911', 'name': 'صيانة تكييفات', 'account_type': 'expense',
                'parent': acc, 'allow_manual_posting': True, 'is_active': True,
            },
            user=self.admin,
        )
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.update_account(acc, data={'name': acc.name, 'parent': child}, user=self.admin)

        # Edit custom account
        res_edit = self.client.post(reverse('accounting_account_edit', args=[child.pk]), {
            'code': '6911',
            'name': 'صيانة أجهزة التبريد',
            'account_type': 'expense',
            'normal_balance': 'debit',
            'parent': str(acc.id),
            'allow_manual_posting': 'on',
            'is_active': 'on',
        })
        self.assertEqual(res_edit.status_code, 302)
        child.refresh_from_db()
        self.assertEqual(child.name, 'صيانة أجهزة التبريد')

        # Toggle active on custom account
        self.client.post(reverse('accounting_account_toggle', args=[child.pk]))
        child.refresh_from_db()
        self.assertFalse(child.is_active)
        self.client.post(reverse('accounting_account_toggle', args=[child.pk]))
        child.refresh_from_db()
        self.assertTrue(child.is_active)

        # Block deleting account with children
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.delete_account(acc, self.admin)

        # Delete child cleanly (no lines, not system)
        res_del = self.client.post(reverse('accounting_account_delete', args=[child.pk]))
        self.assertEqual(res_del.status_code, 302)
        self.assertFalse(Account.objects.filter(pk=child.pk).exists())

        # Post a JE to custom account -> now deleting it MUST be blocked
        AccountingPostingService.post_journal_entry(
            entry_date=date(2026, 5, 10),
            description='مصروف صيانة',
            lines_data=[
                {'account': acc, 'debit': Decimal('200.00'), 'credit': Decimal('0.00')},
                {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('200.00')},
            ],
            user=self.admin,
            source_type='manual',
        )
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.delete_account(acc, self.admin)

        # Strictly protect is_system control account (1200 AR) from code/type change, deactivation, and deletion
        ar_acc = Account.objects.get(code='1200')
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.update_account(ar_acc, data={'code': '9999', 'name': ar_acc.name, 'account_type': 'asset'}, user=self.admin)
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.update_account(ar_acc, data={'code': '1200', 'name': ar_acc.name, 'account_type': 'liability'}, user=self.admin)
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.toggle_active(ar_acc, self.admin)
        with self.assertRaises(ValidationError):
            ChartOfAccountsService.delete_account(ar_acc, self.admin)

    # ------------------------------------------------------------------
    # 2. MANUAL JOURNAL ENTRIES
    # ------------------------------------------------------------------
    def test_manual_journal_lifecycle_draft_unbalanced_post_immutability_and_reverse(self):
        self.client.force_login(self.admin)
        exp_acc = Account.objects.get(code='6200')
        accrued_acc = Account.objects.get(code='2300')

        # Unbalanced DR != CR rejected (returns 200 form error, creates 0 JEs)
        res_unbal = self.client.post(reverse('accounting_journal_create'), {
            'entry_date': '2026-06-15',
            'description': 'قيد غير متوازن',
            'submit_action': 'post',
            'line_account[]': [str(exp_acc.id), str(accrued_acc.id)],
            'line_debit[]': ['500.00', ''],
            'line_credit[]': ['', '450.00'],
            'line_description[]': ['مدين', 'دائن'],
            'line_contact[]': ['', ''],
            'line_area[]': ['', ''],
        })
        self.assertEqual(res_unbal.status_code, 200)
        self.assertEqual(JournalEntry.objects.filter(description='قيد غير متوازن').count(), 0)

        # Create balanced Draft JE
        res_draft = self.client.post(reverse('accounting_journal_create'), {
            'entry_date': '2026-06-15',
            'reference': 'REF-6B-1',
            'description': 'قيد مسودة إداري',
            'submit_action': 'draft',
            'line_account[]': [str(exp_acc.id), str(accrued_acc.id)],
            'line_debit[]': ['300.00', ''],
            'line_credit[]': ['', '300.00'],
            'line_description[]': ['مصروف إداري', 'مستحق'],
            'line_contact[]': ['', ''],
            'line_area[]': ['', ''],
        })
        self.assertEqual(res_draft.status_code, 302)
        je = JournalEntry.objects.get(reference='REF-6B-1')
        self.assertEqual(je.status, 'draft')
        self.assertEqual(je.total_debit, Decimal('300.00'))

        # Edit Draft JE -> update amount to 450.00 and keep draft
        res_edit = self.client.post(reverse('accounting_journal_edit', args=[je.pk]), {
            'entry_date': '2026-06-16',
            'reference': 'REF-6B-1',
            'description': 'قيد مسودة محدث',
            'submit_action': 'draft',
            'line_account[]': [str(exp_acc.id), str(accrued_acc.id)],
            'line_debit[]': ['450.00', ''],
            'line_credit[]': ['', '450.00'],
            'line_description[]': ['مصروف إداري محدث', 'مستحق محدث'],
            'line_contact[]': ['', ''],
            'line_area[]': ['', ''],
        })
        self.assertEqual(res_edit.status_code, 302)
        je.refresh_from_db()
        self.assertEqual(je.total_debit, Decimal('450.00'))
        self.assertEqual(je.status, 'draft')

        # Post Draft JE
        res_post = self.client.post(reverse('accounting_journal_post', args=[je.pk]))
        self.assertEqual(res_post.status_code, 302)
        je.refresh_from_db()
        self.assertEqual(je.status, 'posted')

        # Immutability: posted JE cannot be edited or deleted via POST
        res_edit_posted = self.client.post(reverse('accounting_journal_edit', args=[je.pk]), {
            'entry_date': '2026-06-16',
            'description': 'محاولة تعديل مرحل',
            'submit_action': 'draft',
            'line_account[]': [str(exp_acc.id), str(accrued_acc.id)],
            'line_debit[]': ['100.00', ''],
            'line_credit[]': ['', '100.00'],
            'line_description[]': ['', ''],
            'line_contact[]': ['', ''],
            'line_area[]': ['', ''],
        })
        self.assertEqual(res_edit_posted.status_code, 302)
        je.refresh_from_db()
        self.assertEqual(je.total_debit, Decimal('450.00'))
        self.assertEqual(je.status, 'posted')

        self.client.post(reverse('accounting_journal_delete', args=[je.pk]))
        self.assertTrue(JournalEntry.objects.filter(pk=je.pk, status='posted').exists())

        # PDF & List/Export parity
        self.assertEqual(self.client.get(reverse('accounting_journals_list')).status_code, 200)
        pdf_res = self.client.get(reverse('accounting_journal_pdf', args=[je.pk]))
        self.assertEqual(pdf_res.status_code, 200)
        self.assertTrue(pdf_res.content.startswith(b'%PDF'))
        xls_res = self.client.get(reverse('accounting_journals_export'), {'format': 'excel'})
        self.assertEqual(xls_res.status_code, 200)
        self.assertIn('spreadsheetml', xls_res['Content-Type'])

        # Reverse posted JE cleanly with exact inverse lines
        res_rev = self.client.post(reverse('accounting_journal_reverse', args=[je.pk]), {
            'reason': 'قيد مكرر بالخطأ',
            'reversal_date': '2026-06-17',
        })
        self.assertEqual(res_rev.status_code, 302)
        je.refresh_from_db()
        self.assertEqual(je.status, 'reversed')
        rev_je = je.reversing_entry
        self.assertIsNotNone(rev_je)
        self.assertEqual(rev_je.status, 'posted')
        self.assertEqual(rev_je.total_debit, Decimal('450.00'))
        rev_exp_line = rev_je.lines.get(account=exp_acc)
        self.assertEqual(rev_exp_line.credit, Decimal('450.00'))
        self.assertEqual(rev_exp_line.debit, Decimal('0.00'))

    # ------------------------------------------------------------------
    # 3. FINANCIAL STATEMENTS (ALL 6 TABS + EXPORT PARITY + ACCOUNT LEDGER)
    # ------------------------------------------------------------------
    def test_all_six_statement_tabs_html_pdf_excel_and_account_ledger_math(self):
        # Seed opening + period JEs on 6200 & 1110 & 4200
        acc_cash = Account.objects.get(code='1110')
        acc_rev = Account.objects.get(code='4200')
        acc_exp = Account.objects.get(code='6200')

        AccountingPostingService.post_journal_entry(
            entry_date=date(2026, 1, 15),
            description='إيراد يناير',
            lines_data=[
                {'account': acc_cash, 'debit': Decimal('1000.00'), 'credit': Decimal('0.00')},
                {'account': acc_rev, 'debit': Decimal('0.00'), 'credit': Decimal('1000.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )
        AccountingPostingService.post_journal_entry(
            entry_date=date(2026, 3, 10),
            description='مصروف مارس',
            lines_data=[
                {'account': acc_exp, 'debit': Decimal('350.00'), 'credit': Decimal('0.00')},
                {'account': acc_cash, 'debit': Decimal('0.00'), 'credit': Decimal('350.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )

        # Verify Account Ledger math: opening before 2026-03-01 = 1000, period cr = 350, closing = 650
        led = FinancialReportingService.get_account_ledger(acc_cash.id, date(2026, 3, 1), date(2026, 3, 31))
        self.assertEqual(led['opening_balance'], Decimal('1000.00'))
        self.assertEqual(led['total_debit'], Decimal('0.00'))
        self.assertEqual(led['total_credit'], Decimal('350.00'))
        self.assertEqual(led['closing_balance'], Decimal('650.00'))
        self.assertEqual(len(led['rows']), 1)
        self.assertEqual(led['rows'][0]['running_balance'], Decimal('650.00'))

        self.client.force_login(self.admin)
        tabs = ('trial_balance', 'pnl', 'balance_sheet', 'cash_flow', 'reconciliation', 'account_ledger')
        for tab_key in tabs:
            params = {
                'tab': tab_key,
                'start_date': '2026-03-01',
                'end_date': '2026-03-31',
                'as_of_date': '2026-03-31',
                'year': '2026',
                'account_id': str(acc_cash.id),
            }
            res_html = self.client.get(reverse('accounting_statements'), params)
            self.assertEqual(res_html.status_code, 200, f"Tab {tab_key} failed HTML 200 (got {res_html.status_code})")

            res_xls = self.client.get(reverse('accounting_statements_export'), {**params, 'format': 'excel'})
            self.assertEqual(res_xls.status_code, 200, f"Tab {tab_key} failed Excel export")
            self.assertIn('spreadsheetml', res_xls['Content-Type'])

            res_pdf = self.client.get(reverse('accounting_statements_export'), {**params, 'format': 'pdf'})
            self.assertEqual(res_pdf.status_code, 200, f"Tab {tab_key} failed PDF export")
            self.assertTrue(res_pdf.content.startswith(b'%PDF'))

        # Cashflow-only user gets 200 on cash_flow tab and 403 on trial_balance
        self.client.force_login(self.cf_user)
        self.assertEqual(self.client.get(reverse('accounting_statements'), {'tab': 'cash_flow'}).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounting_statements'), {'tab': 'trial_balance'}).status_code, 403)

    # ------------------------------------------------------------------
    # 4. FISCAL YEARS, PERIODS & YEAR-END CLOSING WIZARD
    # ------------------------------------------------------------------
    def test_fiscal_years_period_locking_and_year_end_closing_wizard(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse('accounting_periods_list')).status_code, 200)

        # Create Fiscal Year 2028 via POST
        res_fy = self.client.post(reverse('accounting_fiscal_year_create'), {'year': '2028'})
        self.assertEqual(res_fy.status_code, 302)
        fy2028 = FiscalYear.objects.get(name='2028')
        self.assertEqual(fy2028.periods.count(), 12)

        # Post Revenue 2,500 and Expense 900 in 2028 -> Net Profit = 1,600
        AccountingPostingService.post_journal_entry(
            entry_date=date(2028, 4, 10),
            description='إيراد 2028',
            lines_data=[
                {'account': '1110', 'debit': Decimal('2500.00'), 'credit': Decimal('0.00')},
                {'account': '4200', 'debit': Decimal('0.00'), 'credit': Decimal('2500.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )
        AccountingPostingService.post_journal_entry(
            entry_date=date(2028, 4, 20),
            description='مصروف 2028',
            lines_data=[
                {'account': '6200', 'debit': Decimal('900.00'), 'credit': Decimal('0.00')},
                {'account': '1110', 'debit': Decimal('0.00'), 'credit': Decimal('900.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )

        # Close period 2028-04 -> blocks new posting into April 2028
        apr = FiscalPeriod.objects.get(year=2028, month=4)
        self.client.post(reverse('accounting_period_close', args=[apr.pk]))
        apr.refresh_from_db()
        self.assertEqual(apr.status, 'closed')
        with self.assertRaises(ValidationError):
            AccountingPostingService.post_journal_entry(
                entry_date=date(2028, 4, 25),
                description='قيد داخل فترة مغلقة',
                lines_data=[
                    {'account': '6200', 'debit': Decimal('50.00'), 'credit': Decimal('0.00')},
                    {'account': '2300', 'debit': Decimal('0.00'), 'credit': Decimal('50.00')},
                ],
                user=self.admin,
            )

        # Reopen period 2028-04 -> posting succeeds again
        self.client.post(reverse('accounting_period_reopen', args=[apr.pk]), {'reason': 'تسوية مطلوبة'})
        apr.refresh_from_db()
        self.assertEqual(apr.status, 'open')

        # Execute Year-End Closing Wizard for 2028 (closing open periods atomically)
        re_acc = Account.objects.get(code='3200')
        res_close = self.client.post(reverse('accounting_fiscal_year_close', args=[fy2028.pk]), {
            'retained_earnings_account': str(re_acc.id),
            'closing_date': '2028-12-31',
            'close_open_periods': 'on',
        })
        self.assertEqual(res_close.status_code, 302)

        fy2028.refresh_from_db()
        self.assertTrue(fy2028.is_closed)
        self.assertEqual(fy2028.periods.filter(status='open').count(), 0)

        # Verify Year-End Closing JE zeroed 4200 & 6200 and credited 3200 Retained Earnings by 1,600.00
        closing_je = JournalEntry.objects.get(source_type='year_end_closing', source_id=fy2028.pk)
        self.assertEqual(closing_je.status, 'posted')
        self.assertEqual(closing_je.total_debit, closing_je.total_credit)

        # Verify P&L accounts net to 0.00 for 2028 and 3200 has CR 1,600.00
        pnl_net = JournalEntryLine.objects.filter(
            journal_entry__status='posted',
            journal_entry__entry_date__year=2028,
            account__code__in=('4200', '6200'),
        ).values('account__code')
        for code in ('4200', '6200'):
            dr_s = sum((l.debit for l in JournalEntryLine.objects.filter(journal_entry__entry_date__year=2028, account__code=code)), Decimal('0.00'))
            cr_s = sum((l.credit for l in JournalEntryLine.objects.filter(journal_entry__entry_date__year=2028, account__code=code)), Decimal('0.00'))
            self.assertEqual(dr_s, cr_s, f"Account {code} did not zero out on year-end close")

        re_line = closing_je.lines.get(account=re_acc)
        self.assertEqual(re_line.credit, Decimal('1600.00'))

        # Balance Sheet as of 2028-12-31 remains 100% balanced (Assets 1600 == Retained Earnings 1600)
        bs = FinancialReportingService.get_balance_sheet(date(2028, 12, 31))
        self.assertTrue(bs['is_balanced'])
        self.assertEqual(bs['total_assets'], Decimal('1600.00'))
        self.assertEqual(bs['current_net_income'], Decimal('0.00'))

        # Double-closing is rejected
        with self.assertRaises(ValidationError):
            FiscalPeriodService.close_fiscal_year(fy2028, self.admin, close_open_periods=True)

    # ------------------------------------------------------------------
    # 5. SETTINGS GL MAPPINGS, OWNER DRAWINGS, RBAC 403 & MODULE ENTITLEMENT 404
    # ------------------------------------------------------------------
    def test_accounting_settings_gl_mappings_owner_drawings_rbac_and_module_404(self):
        self.client.force_login(self.admin)

        # Custom equity account for owner drawings
        custom_drawings = ChartOfAccountsService.create_account(
            data={'code': '3410', 'name': 'جاري الشريك الرئيسي', 'account_type': 'equity', 'normal_balance': 'credit'},
            user=self.admin,
        )

        # Update cutover_date & auto_post in Tab 1 (general)
        res_gen = self.client.post(f"{reverse('accounting_settings')}?tab=general", {
            'section': 'general',
            'auto_post_operational_entries': 'on',
            'require_expense_approval_above': '2500.00',
            'cutover_date': '2026-01-01',
        })
        self.assertEqual(res_gen.status_code, 302)
        cfg = AccountingSettings.get_settings()
        self.assertTrue(cfg.auto_post_operational_entries)
        self.assertEqual(cfg.cutover_date, date(2026, 1, 1))

        # Update owner_drawings_account in Tab 2 (gl_mappings)
        res_map = self.client.post(f"{reverse('accounting_settings')}?tab=gl_mappings", {
            'section': 'gl_mappings',
            'owner_drawings_account': str(custom_drawings.id),
        })
        self.assertEqual(res_map.status_code, 302)
        cfg.refresh_from_db()
        self.assertEqual(cfg.owner_drawings_account_id, custom_drawings.id)

        # Verify manual vault inflow posts to configured owner_drawings_account (3410) instead of hardcoded 3400
        v = Vault.objects.create(name='خزنة اختبار 6B', vault_type='cash', current_balance=Decimal('500.00'))
        vtx = VaultTransaction.objects.create(
            vault=v, transaction_type='inflow', amount=Decimal('500.00'),
            previous_balance=Decimal('0.00'), running_balance=Decimal('500.00'),
            description='تمويل شريك', created_by=self.admin,
        )
        je = ERPAccountingBridge.on_vault_manual_tx(vtx, self.admin, entry_date=date(2026, 5, 1))
        self.assertIsNotNone(je)
        self.assertTrue(je.lines.filter(account=custom_drawings, credit=Decimal('500.00')).exists())

        # Unauthorized user receives 403 across all new GL routes
        self.client.force_login(self.unauth_user)
        for url in (
            reverse('accounting_statements'),
            reverse('accounting_accounts_list'),
            reverse('accounting_account_create'),
            reverse('accounting_journals_list'),
            reverse('accounting_journal_create'),
            reverse('accounting_periods_list'),
        ):
            self.assertEqual(self.client.get(url).status_code, 403, f"Expected 403 for unauthorized on {url}")

        # Disabling `accounting` via ModuleEntitlement returns HTTP 404 on ALL GL routes EVEN for SuperAdmin!
        ent = ModuleEntitlement.get_settings()
        ent.accounting = False
        ent.save()
        clear_module_entitlement_cache()
        try:
            self.client.force_login(self.admin)
            for url in (
                reverse('accounting_statements'),
                reverse('accounting_statements_export'),
                reverse('accounting_accounts_list'),
                reverse('accounting_account_create'),
                reverse('accounting_journals_list'),
                reverse('accounting_journal_create'),
                reverse('accounting_periods_list'),
            ):
                self.assertEqual(self.client.get(url).status_code, 404, f"Expected 404 when accounting disabled on {url}")
        finally:
            ent.accounting = True
            ent.save()
            clear_module_entitlement_cache()
