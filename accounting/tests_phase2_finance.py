from datetime import date
from decimal import Decimal

from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from accounts.models import Role, User
from accounting.dashboard_service import FinancialDashboardService
from accounting.models import Account, AccountingSettings, ExpenseVoucher
from accounting.posting_service import AccountingPostingService, AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService
from activities.models import Agreement, AgreementType
from contacts.models import Contact
from hr.payroll_service import EmployeeAdvanceService
from hr.services import EmployeeService
from master_data.models import Area, ExpenseType
from sales.models import Collection, CustomerAccount, CustomerTransaction
from treasury.models import Vault, VendorAccount, VendorTransaction
from treasury.services import TreasuryService


class Phase2FinanceDashboardTests(TestCase):
    """Comprehensive tests for Phase 2 Finance Dashboard accuracy, DataScope, filters, toggle & expenses naming."""

    @classmethod
    def setUpTestData(cls):
        call_command('sync_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        cls.super_role = Role.objects.get(name='superadmin')
        cls.acc_role = Role.objects.get(name='accountant')
        cls.admin = User.objects.create_user(
            username='p2_fin_admin', password='p', name='المدير المالي', role=cls.super_role, is_superuser=True,
        )
        cls.accountant = User.objects.create_user(
            username='p2_fin_acc', password='p', name='محاسب الشركة', role=cls.acc_role,
        )
        cls.other_user = User.objects.create_user(
            username='p2_fin_other', password='p', name='مسؤول آخر', role=cls.acc_role,
        )

        cls.cairo = Area.objects.create(name='القاهرة P2', code='P2-CAI', area_type='governorate')
        cls.maadi = Area.objects.create(name='المعادي P2', code='P2-MAA', area_type='brick', parent=cls.cairo)
        cls.giza = Area.objects.create(name='الجيزة P2', code='P2-GIZ', area_type='governorate')
        cls.dokki = Area.objects.create(name='الدقي P2', code='P2-DOK', area_type='brick', parent=cls.giza)

        cls.vault_cairo = Vault.objects.create(
            name='خزنة القاهرة P2', vault_type='cash', current_balance=Decimal('20000.00'),
            area=cls.cairo, assigned_user=cls.admin, is_active=True,
        )
        cls.vault_giza = Vault.objects.create(
            name='خزنة الجيزة P2', vault_type='cash', current_balance=Decimal('15000.00'),
            area=cls.giza, assigned_user=cls.other_user, is_active=True,
        )

        cls.et_admin = ExpenseType.objects.filter(is_active=True, gl_account__code='6200').first()
        cls.et_mkt = ExpenseType.objects.filter(is_active=True, gl_account__code='6600').first()
        cls.ag_type, _ = AgreementType.objects.get_or_create(name='رعاية P2')

        # Customer with brick-only parent Cairo and authoritative ledger balance != raw current_balance
        cls.cust_cairo = Contact.objects.create(
            name='صيدلية المعادي P2', is_customer=True, status='customer', area=cls.cairo, brick=cls.maadi,
        )
        cls.ca_cairo, _ = CustomerAccount.objects.update_or_create(customer=cls.cust_cairo, defaults={'current_balance': Decimal('100.00')})
        CustomerTransaction.objects.create(
            account=cls.ca_cairo, transaction_type='debit', debit=Decimal('2500.00'),
            transaction_date=date(2027, 4, 1), reason='sale', description='مبيعات', created_by=cls.admin,
        )
        CustomerTransaction.objects.create(
            account=cls.ca_cairo, transaction_type='credit', credit=Decimal('500.00'),
            transaction_date=date(2027, 4, 2), reason='collection', description='تحصيل', created_by=cls.admin,
        )
        # Authoritative effective_balance = 2500 - 500 = 2000.00 (NOT stale current_balance 100.00!)

        cls.supp_cairo = Contact.objects.create(
            name='مورد المعادي P2', is_supplier=True, is_customer=False, status='customer', area=cls.cairo, brick=cls.maadi,
        )
        cls.va_cairo, _ = VendorAccount.objects.update_or_create(supplier=cls.supp_cairo, defaults={'current_balance': Decimal('50.00')})
        VendorTransaction.objects.create(
            account=cls.va_cairo, transaction_type='credit', credit=Decimal('4000.00'),
            transaction_date=date(2027, 4, 1), reason='purchase', description='مشتريات', created_by=cls.admin,
        )
        VendorTransaction.objects.create(
            account=cls.va_cairo, transaction_type='debit', debit=Decimal('1000.00'),
            transaction_date=date(2027, 4, 2), reason='purchase_payments', description='سداد', created_by=cls.admin,
        )
        # Authoritative effective_balance = 4000 - 1000 = 3000.00 (NOT stale current_balance 50.00!)

    def test_authoritative_receivables_payables_and_paid_vault_expenses_only(self):
        tx_date = date(2027, 4, 10)
        # Paid expense (1250.75) -> counted in cash_out_expenses
        ExpenseService.create_expense(
            expense_date=tx_date, expense_type=self.et_admin, amount=Decimal('1250.75'),
            description='مصروف إداري نقدي', user=self.admin, payment_mode='paid_vault',
            vault=self.vault_cairo, area=self.cairo, brick=self.maadi,
            responsible_user=self.accountant, reference_number='REF-P2-999',
        )
        # Accrued expense (900.00) -> NOT counted in cash_out_expenses, only non_cash_accrued_expenses
        ExpenseVoucher.objects.create(
            voucher_number='EXP-ACCR-P2-1', expense_date=tx_date, expense_type=self.et_mkt,
            gl_account=self.et_mkt.gl_account, amount=Decimal('900.00'), description='مستحق',
            payment_mode='accrued', area=self.cairo, brick=self.maadi,
            responsible_user=self.accountant, status='posted', created_by=self.admin,
        )
        # Agreements: done (5000) + approved (3000) counted; pending (9999) + cancelled (8888) excluded!
        Agreement.objects.create(
            customer=self.cust_cairo, type=self.ag_type, title='اتفاقية منفذة',
            date=tx_date, amount=Decimal('5000.00'), status='done', created_by=self.admin,
        )
        Agreement.objects.create(
            customer=self.cust_cairo, type=self.ag_type, title='اتفاقية معتمدة',
            date=tx_date, amount=Decimal('3000.00'), status='approved', created_by=self.admin,
        )
        Agreement.objects.create(
            customer=self.cust_cairo, type=self.ag_type, title='اتفاقية معلقة',
            date=tx_date, amount=Decimal('9999.00'), status='pending', created_by=self.admin,
        )

        rf = RequestFactory()
        req = rf.get('/finance/dashboard/', {'start_date': '2027-04-01', 'end_date': '2027-04-30'})
        req.user = self.admin
        data = FinancialDashboardService.get_dashboard_data(req)
        k = data['kpis']

        # Paid-vault expenses strictly
        self.assertEqual(k['cash_out_expenses'], Decimal('1250.75'))
        self.assertEqual(k['non_cash_accrued_expenses'], Decimal('900.00'))
        # Pie chart matches paid-vault expenses only (1250.75, NOT 2150.75!)
        self.assertEqual(sum(c['value'] for c in data['expense_categories']), 1250.75)
        # Authoritative receivables & payables match due-metrics services, NOT stale raw current_balance
        self.assertEqual(k['outstanding_receivables'], Decimal('2000.00'))
        self.assertEqual(k['outstanding_payables'], Decimal('3000.00'))
        # Agreements include approved + done only (5000 + 3000 = 8000, excluding pending 9999)
        self.assertEqual(k['agreements_total'], Decimal('8000.00'))

        # Search by reference_number works on dashboard
        req_ref = rf.get('/finance/dashboard/', {
            'start_date': '2027-04-01', 'end_date': '2027-04-30', 'search': 'REF-P2-999',
        })
        req_ref.user = self.admin
        self.assertEqual(FinancialDashboardService.get_dashboard_data(req_ref)['kpis']['cash_out_expenses'], Decimal('1250.75'))

        # Vault liquidity respects vault and area filters
        req_v = rf.get('/finance/dashboard/', {
            'start_date': '2027-04-01', 'end_date': '2027-04-30', 'vault': str(self.vault_giza.pk),
        })
        req_v.user = self.admin
        self.assertEqual(FinancialDashboardService.get_dashboard_data(req_v)['kpis']['vault_total_liquidity'], Decimal('15000.00'))

        # Export summary row does NOT sum unsigned inflows + outflows; reports signed net_cash_flow
        payload = FinancialDashboardService.build_export_payload(req)
        table_sec = [s for s in payload['sections'] if s['kind'] == 'table'][0]
        self.assertEqual(table_sec['summary_row']['amount'], k['net_cash_flow'])

    def test_empty_source_selection_and_expense_type_isolation(self):
        tx_date = date(2027, 4, 12)
        Collection.objects.create(
            customer=self.cust_cairo, amount=Decimal('4000.00'),
            collection_date=tx_date, payment_method='cash', vault=self.vault_cairo, created_by=self.admin,
        )
        ExpenseService.create_expense(
            expense_date=tx_date, expense_type=self.et_admin, amount=Decimal('300.00'),
            description='بند إداري', user=self.admin, payment_mode='paid_vault',
            vault=self.vault_cairo, area=self.cairo,
        )
        rf = RequestFactory()
        # Submitting sources_submitted=1 with zero source params produces empty selection (NOT all 7!)
        req_empty = rf.get('/finance/dashboard/', {
            'start_date': '2027-04-01', 'end_date': '2027-04-30', 'sources_submitted': '1',
        })
        req_empty.user = self.admin
        data_empty = FinancialDashboardService.get_dashboard_data(req_empty)
        self.assertEqual(data_empty['filters']['active_sources'], [])
        self.assertEqual(data_empty['kpis']['actual_cash_inflows'], Decimal('0.00'))
        self.assertEqual(data_empty['kpis']['vault_total_liquidity'], Decimal('0.00'))
        self.assertEqual(len(data_empty['unified_rows']), 0)

        # Filtering by expense_type isolates to expenses source (does NOT leak collections!)
        req_et = rf.get('/finance/dashboard/', {
            'start_date': '2027-04-01', 'end_date': '2027-04-30', 'expense_type': str(self.et_admin.pk),
        })
        req_et.user = self.admin
        data_et = FinancialDashboardService.get_dashboard_data(req_et)
        self.assertEqual(data_et['kpis']['cash_out_expenses'], Decimal('300.00'))
        self.assertEqual(data_et['kpis']['actual_cash_inflows'], Decimal('0.00'))

    def test_advance_repayment_area_scoping_and_unified_rows(self):
        emp_cairo = EmployeeService.create_employee(
            full_name='موظف القاهرة', hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('5000.00'), region=self.cairo, brick=self.maadi, actor=self.admin,
        )
        emp_giza = EmployeeService.create_employee(
            full_name='موظف الجيزة', hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('5000.00'), region=self.giza, brick=self.dokki, actor=self.admin,
        )
        adv_c = EmployeeAdvanceService.create_advance(
            employee=emp_cairo, amount=Decimal('1000.00'), installments_count=2,
            start_year=2027, start_month=5, actor=self.admin, payout_mode='vault_disbursement',
        )
        EmployeeAdvanceService.approve_and_disburse(adv_c, vault=self.vault_cairo, actor=self.admin)
        EmployeeAdvanceService.record_cash_repayment(adv_c, amount=Decimal('400.00'), vault=self.vault_cairo, actor=self.admin)

        adv_g = EmployeeAdvanceService.create_advance(
            employee=emp_giza, amount=Decimal('1000.00'), installments_count=2,
            start_year=2027, start_month=5, actor=self.admin, payout_mode='vault_disbursement',
        )
        EmployeeAdvanceService.approve_and_disburse(adv_g, vault=self.vault_cairo, actor=self.admin)
        EmployeeAdvanceService.record_cash_repayment(adv_g, amount=Decimal('600.00'), vault=self.vault_cairo, actor=self.admin)

        today = date.today()
        rf = RequestFactory()
        # Filter to Cairo -> only Cairo repayment (400.00), NOT Giza (600.00), AND appears in unified_rows
        req_c = rf.get('/finance/dashboard/', {
            'start_date': today.replace(day=1).isoformat(),
            'end_date': today.isoformat(),
            'main_area': str(self.cairo.pk),
            'source': 'payrolls',
        })
        req_c.user = self.admin
        data_c = FinancialDashboardService.get_dashboard_data(req_c)
        self.assertEqual(data_c['kpis']['cash_in_advance_repayments'], Decimal('400.00'))
        rep_rows = [r for r in data_c['unified_rows'] if r['source_label'] == 'سداد سلفة موظف']
        self.assertEqual(len(rep_rows), 1)
        self.assertEqual(rep_rows[0]['amount'], Decimal('400.00'))

    def test_dashboard_stats_toggle_markup_and_expenses_naming(self):
        c = Client()
        c.force_login(self.accountant)
        resp_dash = c.get(reverse('accounting_dashboard'))
        self.assertEqual(resp_dash.status_code, 200)
        html = resp_dash.content.decode('utf-8')
        self.assertIn('id="fin-stats-panel"', html)
        self.assertIn('wea_fin_dashboard_stats_v1', html)
        self.assertIn('إخفاء الإحصائيات', html)
        self.assertNotIn('المصروفات وفواتير الموردين', html)

        resp_exp = c.get(reverse('accounting_expenses_list'))
        self.assertEqual(resp_exp.status_code, 200)
        exp_html = resp_exp.content.decode('utf-8')
        self.assertIn('>المصروفات<', exp_html)
        self.assertNotIn('المصروفات وفواتير الموردين', exp_html)

        # Union-scoped geo APIs work for accountant
        r_areas = c.get(reverse('accounting_search_areas_api'))
        self.assertEqual(r_areas.status_code, 200)
        self.assertIn('results', r_areas.json())
        r_bricks = c.get(reverse('accounting_search_bricks_api'), {'main_area': str(self.cairo.pk)})
        self.assertEqual(r_bricks.status_code, 200)
        self.assertTrue(any(b['id'] == self.maadi.pk for b in r_bricks.json()['results']))


class Phase2FinanceStatementsTests(TestCase):
    """Tests for Settings-driven GL P&L, Cash Flow reversal fix, Supplier Statement, GL picker & Export Auth."""

    @classmethod
    def setUpTestData(cls):
        call_command('sync_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        cls.super_role = Role.objects.get(name='superadmin')
        cls.admin = User.objects.create_user(
            username='p2_stmt_admin', password='p', name='مدير القوائم', role=cls.super_role, is_superuser=True,
        )
        cls.gov = Area.objects.create(name='القاهرة قوائم', code='P2S-CAI', area_type='governorate')
        cls.vault = Vault.objects.create(
            name='خزنة القوائم P2', vault_type='cash', current_balance=Decimal('50000.00'), is_active=True,
        )
        cls.supp = Contact.objects.create(
            name='مورد القوائم P2', is_supplier=True, is_customer=False, status='customer', area=cls.gov,
        )

    def test_gl_driven_pnl_dynamic_expense_types_and_unmapped_column(self):
        from django.utils import timezone
        today = timezone.localdate()
        yr = today.year
        # Create two active ExpenseTypes sharing account 6400 + one inactive ExpenseType
        acc_6400 = Account.objects.get(code='6400')
        acc_5300 = Account.objects.get(code='5300')
        et_custom_a = ExpenseType.objects.create(name='بند نقل أ', gl_account=acc_6400, display_order=91, is_active=True)
        et_custom_b = ExpenseType.objects.create(name='بند نقل ب', gl_account=acc_6400, display_order=92, is_active=True)
        et_inactive = ExpenseType.objects.create(name='بند معطل P2', gl_account=acc_6400, display_order=93, is_active=False)

        # Post vouchers to custom_a (1200) and custom_b (800), plus one reversed voucher (500)
        ExpenseService.create_expense(
            expense_date=today, expense_type=et_custom_a, amount=Decimal('1200.00'),
            description='نقل أ', user=self.admin, payment_mode='paid_vault', vault=self.vault,
        )
        ExpenseService.create_expense(
            expense_date=today, expense_type=et_custom_b, amount=Decimal('800.00'),
            description='نقل ب', user=self.admin, payment_mode='paid_vault', vault=self.vault,
        )
        ev_rev = ExpenseService.create_expense(
            expense_date=today, expense_type=et_custom_a, amount=Decimal('500.00'),
            description='نقل معكوس', user=self.admin, payment_mode='paid_vault', vault=self.vault,
        )
        ExpenseService.reverse_expense(ev_rev, self.admin, reason='تصحيح')

        pnl = FinancialReportingService.get_monthly_pnl(yr)
        cat_keys = [c for c, _, _ in pnl['workbook_categories']]
        cat_labels = [lbl for _, lbl, _ in pnl['workbook_categories']]

        # Active categories present, inactive category absent, NO UNMAPPED column when zero!
        self.assertIn(f'et_{et_custom_a.id}', cat_keys)
        self.assertIn(f'et_{et_custom_b.id}', cat_keys)
        self.assertNotIn(f'et_{et_inactive.id}', cat_keys)
        self.assertNotIn('UNMAPPED', cat_keys)
        self.assertNotIn('غير مصنف / قيود أخرى', cat_labels)

        # Exact attribution with ZERO cross-collision on shared 6400 and ZERO phantom reversal leakage
        self.assertEqual(pnl['ytd']['expenses_by_code'][f'et_{et_custom_a.id}'], Decimal('1200.00'))
        self.assertEqual(pnl['ytd']['expenses_by_code'][f'et_{et_custom_b.id}'], Decimal('800.00'))
        self.assertEqual(pnl['ytd']['total_expenses'], Decimal('2000.00'))

        # Now post a direct GL entry on 5300 (no active ExpenseType mapped) -> UNMAPPED appears!
        acc_cash = Account.objects.get(code='1110')
        AccountingPostingService.post_journal_entry(
            entry_date=today,
            description='تسوية مخزون مباشرة',
            lines_data=[
                {'account': acc_5300, 'debit': Decimal('350.00'), 'credit': Decimal('0.00')},
                {'account': acc_cash, 'debit': Decimal('0.00'), 'credit': Decimal('350.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )
        pnl2 = FinancialReportingService.get_monthly_pnl(yr)
        self.assertTrue(pnl2['has_unmapped'])
        self.assertEqual(pnl2['workbook_categories'][-1][0], 'UNMAPPED')
        self.assertEqual(pnl2['workbook_categories'][-1][1], 'غير مصنف / قيود أخرى')
        self.assertEqual(pnl2['ytd']['expenses_by_code']['UNMAPPED'], Decimal('350.00'))
        self.assertEqual(pnl2['ytd']['total_expenses'], Decimal('2350.00'))

        # Auto-post warning banner shown when auto_post_operational_entries=False (default)
        self.assertFalse(pnl2['auto_post_operational_entries'])
        c = Client()
        c.force_login(self.admin)
        resp_html = c.get(reverse('accounting_statements'), {'tab': 'pnl', 'year': str(yr)})
        self.assertEqual(resp_html.status_code, 200)
        html = resp_html.content.decode('utf-8')
        self.assertIn('الترحيل الآلي غير مفعل', html)
        self.assertIn('بند نقل أ', html)
        self.assertIn('غير مصنف / قيود أخرى', html)
        self.assertNotIn('بند معطل P2', html)

        # PDF & Excel exports both succeed with dynamic categories
        r_pdf = c.get(reverse('accounting_statements_export'), {'tab': 'pnl', 'year': str(yr), 'format': 'pdf'})
        self.assertEqual(r_pdf.status_code, 200)
        self.assertTrue(r_pdf.content.startswith(b'%PDF'))

        r_xls = c.get(reverse('accounting_statements_export'), {'tab': 'pnl', 'year': str(yr), 'format': 'excel'})
        self.assertEqual(r_xls.status_code, 200)
        import io, openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(r_xls.content))
        ws = wb.active
        all_vals = [str(cell.value or '') for row in ws.iter_rows() for cell in row]
        self.assertTrue(any('بند نقل أ' in v for v in all_vals))
        self.assertTrue(any('غير مصنف / قيود أخرى' in v for v in all_vals))
        self.assertTrue(any('الترحيل الآلي' in v for v in all_vals))

    def test_cash_flow_excludes_same_period_edited_and_reversed_pairs(self):
        from django.utils import timezone
        today = timezone.localdate()
        et = ExpenseType.objects.filter(is_active=True, gl_account__code='6200').first()
        ev = ExpenseService.create_expense(
            expense_date=today, expense_type=et, amount=Decimal('1000.00'),
            description='مصروف قبل التعديل', user=self.admin, payment_mode='paid_vault', vault=self.vault,
        )
        # Edit posted expense 1000 -> 1001 (reverses original JE and posts replacement JE)
        ExpenseService.update_expense(
            ev, user=self.admin, expense_date=today, expense_type=et,
            amount=Decimal('1001.00'), description='مصروف بعد التعديل', payment_mode='paid_vault',
            vault=self.vault,
        )
        cf = FinancialReportingService.get_cash_flow(today.replace(day=1), today)
        # Must NOT inflate inflows=1000, outflows=2001! Must be inflows=0, outflows=1001!
        self.assertEqual(cf['total_inflows'], Decimal('0.00'))
        self.assertEqual(cf['total_outflows'], Decimal('1001.00'))
        self.assertEqual(cf['net_change'], Decimal('-1001.00'))

    def test_supplier_statement_excludes_reversed_pair_from_totals(self):
        va, _ = VendorAccount.objects.update_or_create(supplier=self.supp, defaults={'current_balance': Decimal('0.00')})
        VendorTransaction.objects.create(
            account=va, transaction_type='credit', credit=Decimal('5000.00'),
            transaction_date=date(2027, 7, 1), reason='purchase', description='فاتورة أصلية', created_by=self.admin,
        )
        va.current_balance = Decimal('5000.00')
        va.save(update_fields=['current_balance'])

        # Record a vendor settlement (debit 1000) and reverse it
        tx_settle, _ = TreasuryService.record_vendor_settlement(
            supplier=self.supp, direction='debit', amount=Decimal('1000.00'),
            reason_note='تسوية خاطئة', user=self.admin,
        )
        TreasuryService.reverse_vendor_settlement(tx_settle.pk, user=self.admin, reason_note='عكس التسوية')

        stmt = FinancialReportingService.get_supplier_statement(self.supp)
        # Active totals must reflect ONLY the 5000 invoice — NOT 6000 credit / 1000 debit!
        self.assertEqual(stmt['total_credit'], Decimal('5000.00'))
        self.assertEqual(stmt['total_debit'], Decimal('0.00'))
        self.assertEqual(stmt['closing_balance'], Decimal('5000.00'))
        self.assertEqual(stmt['current_balance'], Decimal('5000.00'))
        # Audit rows still preserved (3 rows total)
        self.assertEqual(len(stmt['rows']), 3)

    def test_gl_account_picker_rejects_header_and_cogs_accounts(self):
        c = Client()
        c.force_login(self.admin)
        acc_5000 = Account.objects.get(code='5000')
        acc_5100 = Account.objects.get(code='5100')
        acc_6000 = Account.objects.get(code='6000')

        resp_get = c.get(reverse('accounting_expense_type_create'))
        self.assertEqual(resp_get.status_code, 200)
        picker_codes = {a.code for a in resp_get.context['expense_accounts']}
        self.assertNotIn('5000', picker_codes)
        self.assertNotIn('5100', picker_codes)
        self.assertNotIn('6000', picker_codes)
        self.assertIn('6200', picker_codes)

        for forbidden_acc in (acc_5000, acc_5100, acc_6000):
            resp_post = c.post(reverse('accounting_expense_type_create'), {
                'name': f'بند مرفوض {forbidden_acc.code}',
                'gl_account': str(forbidden_acc.pk),
                'category': 'general',
                'display_order': '10',
                'is_active': 'on',
            })
            self.assertEqual(resp_post.status_code, 200)
            self.assertFalse(ExpenseType.objects.filter(name=f'بند مرفوض {forbidden_acc.code}').exists())

    def test_statement_export_requires_reports_view_permission(self):
        from accounts.models import Permission, RoleModuleScope
        export_only_role = Role.objects.create(name='export_only_test', display_name='Export Only', is_active=True)
        perm_export = Permission.objects.get(codename='accounting:reports/export')
        export_only_role.permissions.add(perm_export)
        RoleModuleScope.objects.update_or_create(
            role=export_only_role, module='accounting',
            defaults={'view_scope': 'all', 'manage_scope': 'none'},
        )
        u_exp = User.objects.create_user(username='p2_export_only', password='p', role=export_only_role)
        c = Client()
        c.force_login(u_exp)
        resp = c.get(reverse('accounting_statements_export'), {'tab': 'pnl', 'year': '2027', 'format': 'excel'})
        self.assertEqual(resp.status_code, 403)

