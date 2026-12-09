import io
from decimal import Decimal

import openpyxl
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, User
from accounts.permission_registry import normalize_permission_codename
from activities.models import Visit
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from inventory.models import Warehouse
from master_data.models import AccountTypeReportGroup, Area
from reports.models import ReportDefinition
from reports.visit_analytics import VisitAnalyticsService, resolve_performance_filters
from sales.models import CustomerAccount, SalesOrder


class ReportsParityAndPerRepStatisticsTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.today = timezone.localdate()

        self.gov_cairo = Area.objects.create(name='القاهرة', code='CAI-RP', area_type='governorate')
        self.brick_nasr = Area.objects.create(
            name='مدينة نصر', code='NSR-RP', area_type='subarea', parent=self.gov_cairo
        )
        self.gov_giza = Area.objects.create(name='الجيزة', code='GIZ-RP', area_type='governorate')
        self.brick_dokki = Area.objects.create(
            name='الدقي', code='DOK-RP', area_type='subarea', parent=self.gov_giza
        )

        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام', 'is_super': True, 'is_active': True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep',
            defaults={'display_name': 'مندوب دعاية', 'is_rep': True, 'is_active': True},
        )
        self.admin = User.objects.create_superuser(
            username='rep_admin@example.com',
            email='rep_admin@example.com',
            password='Password123!',
            name='مدير التقارير',
            role=self.super_role,
        )
        self.rep1 = User.objects.create_user(
            username='rep1_rp@example.com',
            email='rep1_rp@example.com',
            password='Password123!',
            name='أحمد المندوب',
            role=self.rep_role,
        )
        self.rep2 = User.objects.create_user(
            username='rep2_rp@example.com',
            email='rep2_rp@example.com',
            password='Password123!',
            name='سارة المندوبة',
            role=self.rep_role,
        )
        self.rep_zero = User.objects.create_user(
            username='rep_zero_rp@example.com',
            email='rep_zero_rp@example.com',
            password='Password123!',
            name='خالد بلا نشاط',
            role=self.rep_role,
        )
        self.rep1.assigned_areas.add(self.brick_nasr)
        self.rep2.assigned_areas.add(self.brick_nasr)
        self.rep_zero.assigned_areas.add(self.brick_nasr)

        self.grp_pharma = AccountTypeReportGroup.objects.create(
            name='صيدليات', code='pharma_grp', account_types=['صيدلية'], is_active=True
        )
        self.c1 = Contact.objects.create(
            name='صيدلية الشفاء',
            is_customer=True,
            status='customer',
            account_type='صيدلية',
            area=self.gov_cairo,
            brick=self.brick_nasr,
        )
        # 2 addresses in Cairo to test M2M anti-double-counting
        ContactAddress.objects.create(contact=self.c1, title='فرع 1', area=self.gov_cairo, brick=self.brick_nasr, is_main=True)
        ContactAddress.objects.create(contact=self.c1, title='فرع 2', area=self.gov_cairo, brick=self.brick_nasr, is_main=False)

        self.c2 = Contact.objects.create(
            name='عيادة النور',
            is_customer=True,
            status='customer',
            account_type='عيادة',
            area=self.gov_cairo,
            brick=self.brick_nasr,
        )
        self.lead_contact = Contact.objects.create(
            name='عميل محتمل ليد',
            is_customer=True,
            status='lead',
            account_type='صيدلية',
            area=self.gov_cairo,
            brick=self.brick_nasr,
        )

        self.cat = ProductCategory.objects.create(name='أدوية')
        self.prod = Product.objects.create(
            name='كبسولات اختبار',
            sku_code='SKU-RP-1',
            category=self.cat,
            retail_price=Decimal('100.00'),
        )

        v1 = Visit.objects.create(
            contact=self.c1,
            owner=self.rep1,
            created_by=self.rep1,
            date=self.today,
            status='finished',
            approval_status='approved',
            is_planned=True,
        )
        v1.detailed_products.add(self.prod)

        Visit.objects.create(
            contact=self.c2,
            owner=self.rep2,
            created_by=self.rep2,
            date=self.today,
            status='finished',
            approval_status='approved',
            is_planned=False,
        )
        Visit.objects.create(
            contact=self.lead_contact,
            owner=self.rep1,
            created_by=self.rep1,
            date=self.today,
            status='finished',
            approval_status='approved',
            is_planned=False,
        )

        self.report_user_perf, _ = ReportDefinition.objects.get_or_create(
            slug='user-performance',
            defaults={
                'name': 'تقرير أداء المناديب',
                'enabled_sections': ['visit_kpis', 'account_groups', 'top_detailed_products', 'coverage_list'],
                'filter_config': [{'key': 'rep', 'required': False}, {'key': 'area', 'required': False}],
                'default_filters': {'period': 'this_month'},
                'is_active': True,
            },
        )
        self.report_fin, _ = ReportDefinition.objects.get_or_create(
            slug='customer-financial',
            defaults={
                'name': 'التقرير المالي للعملاء',
                'enabled_sections': ['financial_kpis', 'credit_info'],
                'filter_config': [{'key': 'customer', 'required': False}, {'key': 'rep', 'required': False}],
                'default_filters': {'period': 'this_month'},
                'is_active': True,
            },
        )
        self.client.force_login(self.admin)

    def test_per_rep_statistics_decision_1_web_pdf_excel_parity(self):
        # 1. No explicit rep filter -> rep1 & rep2 included, rep_zero EXCLUDED
        ov_resp = self.client.get(reverse('performance_overview'))
        self.assertEqual(ov_resp.status_code, 200)
        per_rep = ov_resp.context['per_rep_stats']
        self.assertIsNotNone(per_rep)
        rep_names = [r['rep_name'] for r in per_rep['rows']]
        self.assertIn('أحمد المندوب', rep_names)
        self.assertIn('سارة المندوبة', rep_names)
        self.assertNotIn('خالد بلا نشاط', rep_names)
        # Overall working_days is deduplicated (1 day, not 1+1=2)
        self.assertEqual(per_rep['summary_row']['working_days'], 1)
        self.assertIn('إحصائيات الأداء لكل مندوب', ov_resp.content.decode('utf-8'))

        # 2. Explicit rep filter including zero-activity rep -> BOTH included
        ov_explicit = self.client.get(
            reverse('performance_overview'),
            {'rep': [str(self.rep1.id), str(self.rep_zero.id)]},
        )
        self.assertEqual(ov_explicit.status_code, 200)
        exp_names = [r['rep_name'] for r in ov_explicit.context['per_rep_stats']['rows']]
        self.assertIn('أحمد المندوب', exp_names)
        self.assertIn('خالد بلا نشاط', exp_names)

        # 3. Single rep -> per_rep_stats is None
        ov_single = self.client.get(reverse('performance_overview'), {'rep': str(self.rep1.id)})
        self.assertEqual(ov_single.status_code, 200)
        self.assertIsNone(ov_single.context['per_rep_stats'])

        # 4. Performance Overview Excel & PDF exports contain per-rep statistics & top_detailed_products
        xl_resp = self.client.get(reverse('performance_overview_export'), {'format': 'excel'})
        self.assertEqual(xl_resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(xl_resp.content))
        all_xl_text = " ".join(
            str(cell.value) for ws in wb.worksheets for row in ws.iter_rows() for cell in row if cell.value is not None
        )
        self.assertIn('أحمد المندوب', all_xl_text)
        self.assertIn('سارة المندوبة', all_xl_text)
        self.assertIn('كبسولات اختبار', all_xl_text)

        pdf_resp = self.client.get(reverse('performance_overview_export'), {'format': 'pdf'})
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertTrue(pdf_resp.content.startswith(b'%PDF'))

        # 5. /reports/user-performance/ HTML + Excel + PDF include per-rep stats (rep filter is required on user-performance)
        rep_params = {'rep': [str(self.rep1.id), str(self.rep2.id)]}
        rep_html_resp = self.client.get(reverse('report_detail', args=['user-performance']), rep_params)
        self.assertEqual(rep_html_resp.status_code, 200)
        rep_html = rep_html_resp.content.decode('utf-8')
        self.assertIn('إحصائيات الأداء لكل مندوب', rep_html)
        self.assertIn('أحمد المندوب', rep_html)

        cov_html_resp = self.client.get(reverse('report_detail', args=['account-status']))
        self.assertEqual(cov_html_resp.status_code, 200)
        self.assertIn('ملخص التغطية والإجمالي العام للمجموعات', cov_html_resp.content.decode('utf-8'))

        rep_xl = self.client.get(reverse('report_export', args=['user-performance']), {**rep_params, 'format': 'excel'})
        self.assertEqual(rep_xl.status_code, 200)
        wb2 = openpyxl.load_workbook(io.BytesIO(rep_xl.content))
        xl2_text = " ".join(
            str(cell.value) for ws in wb2.worksheets for row in ws.iter_rows() for cell in row if cell.value is not None
        )
        self.assertIn('أحمد المندوب', xl2_text)
        self.assertIn('سارة المندوبة', xl2_text)

        rep_pdf = self.client.get(reverse('report_export', args=['user-performance']), {**rep_params, 'format': 'pdf'})
        self.assertEqual(rep_pdf.status_code, 200)
        self.assertTrue(rep_pdf.content.startswith(b'%PDF'))

    def test_m2m_top_detailed_products_no_double_count_and_lead_contact_auto_visible(self):
        # Filtering by area joins contact__addresses (c1 has 2 addresses!) -> detailing count MUST stay 1, not 2
        resp = self.client.get(reverse('performance_overview'), {'area': str(self.gov_cairo.id)})
        self.assertEqual(resp.status_code, 200)
        top_prods = resp.context['top_detailed_products']
        self.assertEqual(len(top_prods), 1)
        self.assertEqual(top_prods[0]['count'], 1)

        # Explicit Lead contact_id auto-expands account_status so Lead visit is visible
        lead_resp = self.client.get(reverse('performance_overview'), {'contact_id': str(self.lead_contact.id)})
        self.assertEqual(lead_resp.status_code, 200)
        self.assertEqual(lead_resp.context['selected_account_status'], 'all')
        self.assertEqual(lead_resp.context['analytics']['total_completed_visits'], 1)

    def test_credit_info_never_leaks_without_contact_and_report_def_preserves_default_filters(self):
        CustomerAccount.objects.update_or_create(customer=self.c1, defaults={'credit_limit': Decimal('77777.00')})
        fin_resp = self.client.get(reverse('report_detail', args=['customer-financial']))
        self.assertEqual(fin_resp.status_code, 200)
        self.assertNotIn('77777', fin_resp.content.decode('utf-8'))

        # Editing ReportDefinition without default_period/default_account_status preserves existing default_filters
        self.report_user_perf.default_filters = {'period': 'last_month', 'account_status': 'all'}
        self.report_user_perf.save()
        edit_resp = self.client.post(
            reverse('reports_settings_edit', args=[self.report_user_perf.pk]),
            {
                'name': self.report_user_perf.name,
                'description': 'وصف محدث',
                'icon': 'summarize',
                'default_export_format': 'pdf',
                'is_active': '1',
                'display_order': '1',
                'enabled_sections': ['visit_kpis'],
            },
        )
        self.assertEqual(edit_resp.status_code, 302)
        self.report_user_perf.refresh_from_db()
        self.assertEqual(self.report_user_perf.default_filters, {'period': 'last_month', 'account_status': 'all'})

    def test_mixed_valid_and_unauthorized_area_filter_fails_closed(self):
        mgr_role = Role.objects.create(name='cairo_mgr_rp', display_name='مدير القاهرة', is_active=True)
        ct = ContentType.objects.get_for_model(User)
        for code in ('module:performance', 'module:reports', 'reports:performance/view', 'performance:overview/view', 'module:activities', 'activities:visits/list'):
            norm = normalize_permission_codename(code)
            perm = Permission.objects.filter(codename=norm).first() or Permission.objects.create(
                codename=norm, content_type=ct, name=code
            )
            mgr_role.permissions.add(perm)
        for mod in ('activities', 'contacts'):
            RoleModuleScope.objects.create(role=mgr_role, module=mod, view_scope='area', manage_scope='area')
        mgr = User.objects.create_user(
            username='cairo_mgr_rp@example.com', email='cairo_mgr_rp@example.com', password='Password123!', role=mgr_role
        )
        mgr.assigned_areas.add(self.gov_cairo)

        self.client.force_login(mgr)
        resp = self.client.get(
            reverse('performance_overview'),
            {'area': [str(self.gov_cairo.id), str(self.gov_giza.id)]},
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.context['rf']['unauthorized_filter'])
        self.assertEqual(resp.context['analytics']['total_completed_visits'], 0)
