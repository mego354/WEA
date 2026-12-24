"""
Phase 1 Automated Verification: Finance Dashboard Charts, Responsive Lifecycle,
Donut Category Aggregation & Drill-Down Navigation Integrity.
"""

from datetime import date
from decimal import Decimal
import json
from urllib.parse import parse_qs, urlparse

from django.test import TestCase
from django.urls import reverse

from accounting.models import ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from accounts.models import Permission, Role, RoleModuleScope, User
from contacts.models import Contact
from master_data.models import Area, ExpenseType
from sales.models import Collection
from treasury.models import Vault


class FinanceDashboardChartsAndNavigationTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.admin = User.objects.create_superuser(
            username='fin_charts_admin', email='fc@test.com', password='pass', role=self.super_role
        )
        self.gov_cairo = Area.objects.create(name='القاهرة', code='FC_CAI', area_type='governorate')
        self.brick_nasr = Area.objects.create(name='مدينة نصر', code='FC_NASR', area_type='subarea', parent=self.gov_cairo)
        self.gov_giza = Area.objects.create(name='الجيزة', code='FC_GIZ', area_type='governorate')

        self.vault = Vault.objects.create(
            name='خزنة رئيسية', vault_type='cash', current_balance=Decimal('500000.00'),
            area=self.gov_cairo, is_active=True
        )
        self.customer = Contact.objects.create(
            name='صيدلية الأمل', is_customer=True, status='customer',
            area=self.gov_cairo, brick=self.brick_nasr, account_type='Pharmacy'
        )
        self.supplier_cairo = Contact.objects.create(
            name='مورد القاهرة', is_supplier=True, status='customer',
            area=self.gov_cairo, brick=self.brick_nasr, account_type='Company'
        )
        self.supplier_giza = Contact.objects.create(
            name='مورد الجيزة', is_supplier=True, status='customer',
            area=self.gov_giza, account_type='Company'
        )

        # Create 14 distinct expense categories to test top-12 + "أخرى" aggregation
        self.expense_types = []
        for idx in range(1, 15):
            et = ExpenseType.objects.create(name=f'بند مصروف {idx:02d}', category='general', is_active=True)
            self.expense_types.append(et)
            ExpenseService.create_expense(
                user=self.admin,
                expense_type=et,
                amount=Decimal(str(idx * 100)),
                expense_date=date(2026, 6, min(28, idx)),
                payment_mode='paid_vault',
                vault=self.vault,
                area=self.gov_cairo,
                brick=self.brick_nasr,
                description=f'سند رقم {idx}',
            )

        self.client.force_login(self.admin)

    def test_donut_aggregates_above_12_into_other_and_reconciles_percentages(self):
        url = reverse('accounting_dashboard') + '?preset=custom&start_date=2026-06-01&end_date=2026-06-30'
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)

        cats = resp.context['expense_categories_data']
        # 12 individual slices + 1 aggregated "أخرى" slice = 13 total
        self.assertEqual(len(cats), 13)
        other = cats[-1]
        self.assertEqual(other['name'], 'أخرى')
        self.assertIsNone(other['id'])
        self.assertTrue(other['is_other'])
        # Remaining 2 smallest categories are 100 + 200 = 300
        self.assertAlmostEqual(other['value'], 300.0, places=2)
        total_chart = sum(c['value'] for c in cats)
        self.assertAlmostEqual(total_chart, float(resp.context['kpis']['cash_out_expenses']), places=2)
        total_pct = sum(c['pct'] for c in cats)
        self.assertGreaterEqual(total_pct, 99.5)
        self.assertLessEqual(total_pct, 100.5)

    def test_trend_series_includes_dates_meta_for_daily_and_monthly_granularity(self):
        # Daily (<= 45 days)
        r_daily = self.client.get(
            reverse('accounting_dashboard') + '?preset=custom&start_date=2026-06-01&end_date=2026-06-30'
        )
        self.assertEqual(r_daily.status_code, 200)
        ts = r_daily.context['trend_series_data']
        self.assertEqual(ts['granularity'], 'daily')
        self.assertEqual(len(ts['dates']), len(ts['dates_meta']))
        self.assertEqual(ts['dates_meta'][0]['start'], ts['dates'][0])
        self.assertEqual(ts['dates_meta'][0]['end'], ts['dates'][0])

        # Monthly (> 45 days across >1 month)
        ExpenseService.create_expense(
            user=self.admin, expense_type=self.expense_types[0], amount=Decimal('500.00'),
            expense_date=date(2026, 8, 5), payment_mode='paid_vault', vault=self.vault,
            area=self.gov_cairo, description='مصروف أغسطس',
        )
        r_monthly = self.client.get(
            reverse('accounting_dashboard') + '?preset=custom&start_date=2026-06-01&end_date=2026-08-31'
        )
        ts_m = r_monthly.context['trend_series_data']
        self.assertEqual(ts_m['granularity'], 'monthly')
        self.assertEqual(len(ts_m['dates']), len(ts_m['dates_meta']))
        self.assertEqual(ts_m['dates_meta'][0]['start'], '2026-06-01')
        self.assertEqual(ts_m['dates_meta'][0]['end'], '2026-06-30')

    def test_chart_markup_mobile_touch_safety_and_lifecycle_helper(self):
        resp = self.client.get(
            reverse('accounting_dashboard') + '?preset=custom&start_date=2026-06-01&end_date=2026-06-30'
        )
        html = resp.content.decode('utf-8')
        self.assertIn('js/erp_charts.js', html)
        self.assertIn('min-w-0 overflow-hidden', html)
        self.assertIn('touch-action: pan-y', html)
        self.assertIn('containLabel: true', html)
        self.assertIn('finExpenseCatLegend', html)
        self.assertIn('buildTrendPeriodDrillUrl', html)
        self.assertIn('buildExpenseCategoryDrillUrl', html)
        # Backend-ready multi-select controls rendered via choice_multiselect
        self.assertIn('fin_resp_users', html)
        self.assertIn('fin_vaults', html)
        self.assertIn('fin_expense_types', html)

    def test_drilldown_urls_fix_collections_ap_payroll_advances_and_no_duplicate_expense_type(self):
        et_id = self.expense_types[-1].id
        url = (
            reverse('accounting_dashboard')
            + f'?preset=quarter&start_date=2026-04-01&end_date=2026-06-30'
            + f'&main_area={self.gov_cairo.id}&responsible_user={self.admin.id}&expense_type={et_id}'
        )
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)

        # 1. expenses_drilldown_base_no_type omits expense_type so clicking category never duplicates it
        no_type_qs = parse_qs(resp.context['expenses_drilldown_base_no_type'])
        self.assertNotIn('expense_type', no_type_qs)
        self.assertEqual(no_type_qs['main_area'], [str(self.gov_cairo.id)])

        # 2. collections_drilldown_qs uses created_by (NOT responsible_user)
        col_qs = parse_qs(resp.context['collections_drilldown_qs'])
        self.assertEqual(col_qs.get('created_by'), [str(self.admin.id)])
        self.assertNotIn('responsible_user', col_qs)

        # 3. unpaid_payroll_drilldown_qs includes both approved and partially_paid
        up_qs = parse_qs(resp.context['unpaid_payroll_drilldown_qs'])
        self.assertEqual(set(up_qs.get('status', [])), {'approved', 'partially_paid'})

        # 4. advances_outstanding_drilldown_qs is live (no date restriction)
        adv_out_qs = parse_qs(resp.context['advances_outstanding_drilldown_qs'])
        self.assertNotIn('date_from', adv_out_qs)
        self.assertNotIn('date_to', adv_out_qs)
        self.assertNotIn('preset', adv_out_qs)

        # 5. advances_drilldown_qs (disbursed cash-out) includes payout_mode=vault_disbursement
        adv_disb_qs = parse_qs(resp.context['advances_drilldown_qs'])
        self.assertEqual(adv_disb_qs.get('payout_mode'), ['vault_disbursement'])

        # 6. month_link_base_qs preserves active filters
        m_qs = parse_qs(resp.context['month_link_base_qs'])
        self.assertEqual(m_qs.get('main_area'), [str(self.gov_cairo.id)])
        self.assertEqual(m_qs.get('responsible_user'), [str(self.admin.id)])
        self.assertEqual(m_qs.get('expense_type'), [str(et_id)])

        # 7. All drill-down destinations resolve to HTTP 200 cleanly
        targets = [
            reverse('accounting_expenses_list') + '?' + resp.context['expenses_drilldown_base_no_type'] + f'&status=posted&payment_mode=paid_vault&expense_type={et_id}',
            reverse('collections_list') + '?' + resp.context['collections_drilldown_qs'],
            reverse('vendor_payments_list') + '?' + resp.context['vendor_payments_drilldown_qs'],
            reverse('accounting_vendors_list') + '?' + resp.context['ap_drilldown_qs'],
            reverse('hr_payroll_list') + '?' + resp.context['unpaid_payroll_drilldown_qs'],
            reverse('hr_advances_list') + '?' + resp.context['advances_drilldown_qs'],
            reverse('vaults_list') + '?' + resp.context['vaults_drilldown_qs'],
        ]
        for t in targets:
            r = self.client.get(t)
            self.assertEqual(r.status_code, 200, f'Drill-down failed for {t}: HTTP {r.status_code}')

    def test_accounting_vendors_list_and_export_filter_by_main_area(self):
        from treasury.models import VendorAccount
        VendorAccount.objects.get_or_create(supplier=self.supplier_cairo, defaults={'current_balance': Decimal('1000.00')})
        VendorAccount.objects.get_or_create(supplier=self.supplier_giza, defaults={'current_balance': Decimal('2000.00')})

        r = self.client.get(reverse('accounting_vendors_list') + f'?main_area={self.gov_cairo.id}')
        self.assertEqual(r.status_code, 200)
        names = [a.supplier.name for a in r.context['accounts']]
        self.assertIn('مورد القاهرة', names)
        self.assertNotIn('مورد الجيزة', names)

        r_exp = self.client.get(reverse('accounting_vendors_export') + f'?main_area={self.gov_cairo.id}')
        self.assertEqual(r_exp.status_code, 200)

    def test_dashboard_hides_unauthorized_vault_and_expense_drilldowns(self):
        role = Role.objects.create(name='fin_dash_only', display_name='Dashboard Only')
        for code in ('module:accounting', 'accounting:dashboard/view'):
            p, _ = Permission.objects.get_or_create(codename=code, defaults={'name': code})
            role.permissions.add(p)
        RoleModuleScope.objects.create(role=role, module='accounting', view_scope='all', manage_scope='own')
        u = User.objects.create_user(username='dash_only_user', password='pass', role=role)
        self.client.force_login(u)

        resp = self.client.get(reverse('accounting_dashboard'))
        self.assertEqual(resp.status_code, 200)
        self.assertFalse(resp.context['can_view_vaults'])
        self.assertFalse(resp.context['can_view_expenses'])
        html = resp.content.decode('utf-8')
        self.assertNotIn(f'href="{reverse("vaults_list")}', html)
        self.assertNotIn(f'href="{reverse("accounting_expenses_list")}', html)
