"""
Tests for Finance Improvements (Groups 2 & 3):
- Optional ExpenseVoucher.customer FK, async customer search API, DataScope & historical compatibility
- GL JournalEntryLine.contact precedence (supplier or customer) & vendor/customer/general stats breakdown
- Finance Dashboard expense reconciliation, drill-down, responsible_user NULL alignment
- Payroll accrual penalty subtraction (`gross_earnings - other_deductions`)
- HR Adjustments in Finance Dashboard (approved vs applied, zero double-counting, RBAC)
- P&L category filtering (active Settings categories only, UNMAPPED protection, HTML/PDF/Excel parity)
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, User
from accounting.dashboard_service import FinancialDashboardService
from accounting.models import ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.reporting_service import FinancialReportingService
from accounting.services import ExpenseService
from contacts.models import Contact
from hr.models import Employee, EmployeeAdjustment, PayrollEntry, PayrollRun
from hr.services import HRSeedService
from master_data.models import Area, ExpenseType
from treasury.models import Vault


class FinanceImprovementsTests(TestCase):
    def setUp(self):
        call_command('sync_permissions', verbosity=0)
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()
        self.super_role = Role.objects.get(name='superadmin')
        self.admin = User.objects.create_superuser(
            username='fin_imp_admin', email='fin_imp@test.local', password='pass', role=self.super_role
        )
        self.area_cairo = Area.objects.create(name='القاهرة', code='CAI-IMP')
        self.area_giza = Area.objects.create(name='الجيزة', code='GIZ-IMP')
        self.vault = Vault.objects.create(name='خزنة رئيسية', current_balance=Decimal('50000.00'), is_active=True)

        self.supplier = Contact.objects.create(
            name='مورد أ', is_supplier=True, is_customer=False, status='customer', area=self.area_cairo
        )
        self.customer_cairo = Contact.objects.create(
            name='عميل القاهرة', is_customer=True, status='customer', area=self.area_cairo
        )
        self.customer_giza = Contact.objects.create(
            name='عميل الجيزة', is_customer=True, status='customer', area=self.area_giza
        )
        self.et_general = ExpenseType.objects.filter(is_active=True, category='general').first() or ExpenseType.objects.create(
            name='إيجار', category='general', is_active=True
        )
        self.et_visit = ExpenseType.objects.create(name='مصروف زيارة اختبار', category='visit', is_active=True)
        self.et_inactive = ExpenseType.objects.create(name='بند معطل', category='general', is_active=False)

        self.client = Client()
        self.client.force_login(self.admin)

    # ── Group 2: Expense Customer Field, Search API, GL & Stats ─────────────
    def test_expense_customer_create_edit_clear_gl_precedence_and_stats(self):
        today = timezone.localdate()

        # 1. Create with customer only -> GL contact = customer
        v_cust = ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_general, amount=Decimal('300.00'),
            description='مصروف لعميل', user=self.admin, vault=self.vault, customer=self.customer_cairo,
        )
        self.assertEqual(v_cust.customer_id, self.customer_cairo.pk)
        debit_line = v_cust.journal_entry.lines.filter(debit__gt=0).first()
        self.assertEqual(debit_line.contact_id, self.customer_cairo.pk)

        # 2. Create with BOTH supplier and customer -> supplier takes precedence on GL
        v_both = ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_general, amount=Decimal('400.00'),
            description='مصروف مورد وعميل', user=self.admin, vault=self.vault,
            supplier=self.supplier, customer=self.customer_cairo,
        )
        debit_both = v_both.journal_entry.lines.filter(debit__gt=0).first()
        self.assertEqual(debit_both.contact_id, self.supplier.pk)

        # 3. Create general (neither)
        ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_general, amount=Decimal('100.00'),
            description='مصروف عام', user=self.admin, vault=self.vault,
        )

        # Verify stats breakdown on expenses_list
        resp = self.client.get(reverse('accounting_expenses_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['total_posted'], Decimal('800.00'))
        self.assertEqual(resp.context['total_posted_supplier'], Decimal('400.00'))
        self.assertEqual(resp.context['total_posted_customer'], Decimal('700.00'))
        self.assertEqual(resp.context['total_posted_general'], Decimal('100.00'))

        # 4. Edit & clear customer via service
        ExpenseService.update_expense(v_cust, user=self.admin, customer=None)
        v_cust.refresh_from_db()
        self.assertIsNone(v_cust.customer_id)

        # 5. Historical inactive customer preserved on edit via POST
        v_hist = ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_general, amount=Decimal('150.00'),
            description='مصروف تاريخي', user=self.admin, vault=self.vault, customer=self.customer_cairo,
        )
        self.customer_cairo.status = 'inactive'
        self.customer_cairo.save(update_fields=['status'])
        resp_edit = self.client.post(reverse('accounting_expense_edit', args=[v_hist.pk]), {
            'expense_date': today.isoformat(),
            'expense_type': str(self.et_general.pk),
            'amount': '150.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'customer': str(self.customer_cairo.pk),
            'description': 'مصروف تاريخي معدل',
        })
        self.assertRedirects(resp_edit, reverse('accounting_expenses_list'))
        v_hist.refresh_from_db()
        self.assertEqual(v_hist.customer_id, self.customer_cairo.pk)

    def test_accounting_customers_search_api_enforces_permission_and_datascope(self):
        # Role with Cairo area scope only
        role = Role.objects.create(name='fin_area_test', display_name='Fin Area', is_active=True)
        perms = Permission.objects.filter(codename__in=['module:accounting', 'accounting:expenses/create'])
        role.permissions.set(perms)
        RoleModuleScope.objects.update_or_create(role=role, module='contacts', defaults={'view_scope': 'area', 'manage_scope': 'own'})
        RoleModuleScope.objects.update_or_create(role=role, module='accounting', defaults={'view_scope': 'area', 'manage_scope': 'area'})
        RoleModuleScope.objects.update_or_create(role=role, module='treasury', defaults={'view_scope': 'all', 'manage_scope': 'all'})
        u = User.objects.create_user(username='fin_cairo_u', password='pass', role=role)
        u.assigned_areas.add(self.area_cairo)

        c = Client()
        c.force_login(u)
        resp = c.get(reverse('accounting_customers_search_api') + '?q=عميل')
        self.assertEqual(resp.status_code, 200)
        ids = {r['id'] for r in resp.json()['results']}
        self.assertIn(self.customer_cairo.pk, ids)
        self.assertNotIn(self.customer_giza.pk, ids)

        # Submitting out-of-scope customer_giza on expense_create is rejected
        resp_post = c.post(reverse('accounting_expense_create'), {
            'expense_date': timezone.localdate().isoformat(),
            'expense_type': str(self.et_general.pk),
            'amount': '50.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'customer': str(self.customer_giza.pk),
            'description': 'محاولة خارج النطاق',
        })
        self.assertEqual(resp_post.status_code, 200)
        self.assertFalse(ExpenseVoucher.objects.filter(description='محاولة خارج النطاق').exists())

    # ── Group 3: Dashboard Reconciliation, Payroll Penalty Fix & HR Adjustments ──
    def test_dashboard_hr_adjustments_no_double_counting_and_payroll_penalty_fix(self):
        today = timezone.localdate()
        emp = Employee.objects.create(employee_code='EMP-FIN-1', full_name='موظف مالي', basic_salary=Decimal('5000.00'))

        # Approved (unapplied) adjustments: +500 reward, +200 allowance, -100 penalty -> net +600
        EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-1001', employee=emp, adjustment_type='reward',
            amount=Decimal('500.00'), effective_date=today, reason='مكافأة', status='approved', created_by=self.admin,
        )
        EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-1002', employee=emp, adjustment_type='allowance',
            amount=Decimal('200.00'), effective_date=today, reason='بدل', status='approved', created_by=self.admin,
        )
        EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-1003', employee=emp, adjustment_type='penalty',
            amount=Decimal('100.00'), effective_date=today, reason='جزاء', status='approved', created_by=self.admin,
        )
        # Applied adjustment: +300 reward (already in payroll — must NOT be double counted)
        EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-1004', employee=emp, adjustment_type='reward',
            amount=Decimal('300.00'), effective_date=today, reason='مدرج', status='applied', created_by=self.admin,
        )

        # Approved payroll run with gross 5300 and other_deductions (penalty) 200 -> accrual must be 5100
        run = PayrollRun.objects.create(
            run_code='PR-2026-FIN1', year=today.year, month=today.month,
            period_start=date(today.year, today.month, 1), period_end=today,
            status='approved', approved_at=timezone.now(), approved_by=self.admin,
        )
        PayrollEntry.objects.create(
            payroll_run=run, employee=emp, basic_salary=Decimal('5000.00'),
            incentives_bonuses=Decimal('300.00'), gross_earnings=Decimal('5300.00'),
            other_deductions=Decimal('200.00'), total_deductions=Decimal('200.00'),
            net_salary=Decimal('5100.00'),
        )

        resp = self.client.get(reverse('accounting_dashboard'))
        self.assertEqual(resp.status_code, 200)
        kpis = resp.context['kpis']

        # Cash outflows MUST be 0 (adjustments are non-cash)
        self.assertEqual(kpis['actual_cash_outflows'], Decimal('0.00'))
        # Payroll accrual subtracts other_deductions (5300 - 200 = 5100)
        self.assertEqual(kpis['non_cash_payroll_accruals'], Decimal('5100.00'))
        # Approved unapplied adjustments net = 500 + 200 - 100 = 600
        self.assertEqual(kpis['hr_adj_approved_rewards'], Decimal('500.00'))
        self.assertEqual(kpis['hr_adj_approved_allowances'], Decimal('200.00'))
        self.assertEqual(kpis['hr_adj_approved_penalties'], Decimal('100.00'))
        self.assertEqual(kpis['hr_adj_approved_net'], Decimal('600.00'))
        # Applied adjustments reported separately without inflating accruals
        self.assertEqual(kpis['hr_adj_applied_net'], Decimal('300.00'))
        self.assertEqual(kpis['total_non_cash_accruals'], Decimal('5100.00'))

    # ── Group 3: P&L Category Filtering & Full Total Preservation ───────────
    def test_pnl_category_filtering_uses_settings_active_only_and_preserves_totals(self):
        today = timezone.localdate()
        ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_general, amount=Decimal('600.00'),
            description='مصروف عام', user=self.admin, vault=self.vault,
        )
        ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_visit, amount=Decimal('250.00'),
            description='مصروف زيارة', user=self.admin, vault=self.vault,
        )

        # Settings categories list includes both general & visit active, never inactive
        cats = FinancialReportingService.get_pnl_expense_categories()
        cat_ids = {c.id for c in cats}
        self.assertIn(self.et_general.id, cat_ids)
        self.assertIn(self.et_visit.id, cat_ids)
        self.assertNotIn(self.et_inactive.id, cat_ids)

        # Filtered P&L shows only selected category column, but preserves full total_expenses (850.00) & net_profit (-850.00)
        pnl_filtered = FinancialReportingService.get_monthly_pnl(today.year, category_ids=[self.et_general.id])
        self.assertEqual([c[0] for c in pnl_filtered['workbook_categories']], [f'et_{self.et_general.id}'])
        self.assertEqual(pnl_filtered['ytd']['selected_categories_total'], Decimal('600.00'))
        self.assertEqual(pnl_filtered['ytd']['total_expenses'], Decimal('850.00'))
        self.assertEqual(pnl_filtered['ytd']['net_profit'], Decimal('-850.00'))

        # Legacy /finance/statements/?categories= redirects cleanly to Consolidated Dashboard with expense_type mapped
        resp_html = self.client.get(reverse('accounting_statements') + f'?tab=pnl&year={today.year}&categories={self.et_general.id}')
        self.assertEqual(resp_html.status_code, 302)
        self.assertIn(f'expense_type={self.et_general.id}', resp_html['Location'])

        resp_xlsx = self.client.get(
            reverse('accounting_statements_export') + f'?tab=pnl&year={today.year}&categories={self.et_general.id}&format=excel',
            follow=True,
        )
        self.assertEqual(resp_xlsx.status_code, 200)

    def test_expenses_list_date_filter_presets_custom_and_chip_removal(self):
        today = timezone.localdate()
        old_date = today - timedelta(days=45)
        v_today = ExpenseService.create_expense(
            expense_date=today, expense_type=self.et_general, amount=Decimal('120.00'),
            description='مصروف اليوم', user=self.admin, vault=self.vault,
        )
        v_old = ExpenseService.create_expense(
            expense_date=old_date, expense_type=self.et_general, amount=Decimal('230.00'),
            description='مصروف قديم', user=self.admin, vault=self.vault,
        )

        # Default (all time) -> both
        r_all = self.client.get(reverse('accounting_expenses_list'))
        self.assertEqual({v.pk for v in r_all.context['page_obj']}, {v_today.pk, v_old.pk})

        # Preset today -> today only
        r_today = self.client.get(
            reverse('accounting_expenses_list') + f'?preset=today&start_date={today.isoformat()}&end_date={today.isoformat()}'
        )
        self.assertEqual({v.pk for v in r_today.context['page_obj']}, {v_today.pk})
        self.assertEqual(r_today.context['total_posted'], Decimal('120.00'))
        # Removing the preset chip must NOT leave start_date/end_date in the link
        self.assertNotContains(r_today, f'start_date={today.isoformat()}&amp;end_date={today.isoformat()}&amp;page=1')

        # Custom range -> old only
        r_custom = self.client.get(
            reverse('accounting_expenses_list') + f'?preset=custom&start_date={old_date.isoformat()}&end_date={old_date.isoformat()}'
        )
        self.assertEqual({v.pk for v in r_custom.context['page_obj']}, {v_old.pk})
        self.assertEqual(r_custom.context['total_posted'], Decimal('230.00'))
