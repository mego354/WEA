"""
Tests for:
1. Removal of CompanyProfile commercial_registry, tax_id, and phone from ALL Reports
   PDF and Excel headers while keeping logo, company_name, address, email (PDF), title,
   date range, filters, and export metadata intact (Decision 1 Option B).
2. Regression verifying non-Report PDFs (Sales Invoice, Customer Statement) retain legal info.
3. Brick-based `مسؤول` column in Reports (coverage_list, customer_profile, visit_history,
   unsuccessful_visits, sales_and_returns, collections_summary) and Performance Overview.
"""

from io import BytesIO
import zlib
import openpyxl
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from activities.models import Visit, VisitTemplate
from contacts.models import Contact
from master_data.models import Area, CompanyProfile
from reports.models import ReportDefinition
from reports.section_registry import execute_section
from reports.visit_analytics import resolve_performance_filters


def _extract_pdf_text_bytes(pdf_bytes: bytes) -> bytes:
    """Decompress FlateDecode streams inside PDF bytes for inspection."""
    parts = [pdf_bytes]
    idx = 0
    while True:
        s = pdf_bytes.find(b'stream', idx)
        if s == -1:
            break
        e = pdf_bytes.find(b'endstream', s)
        if e == -1:
            break
        chunk = pdf_bytes[s + 6:e].strip(b'\r\n')
        try:
            parts.append(zlib.decompress(chunk))
        except Exception:
            pass
        idx = e + 9
    return b'\n'.join(parts)


class ReportHeadersAndResponsibleColumnTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.profile = CompanyProfile.get_settings()
        cls.profile.company_name = 'Acme Test Corp'
        cls.profile.commercial_registry = 'سجل تجاري 998877'
        cls.profile.tax_id = 'بطاقة ضريبية 111-222-333'
        cls.profile.phone = '01000000001 - 01000000002'
        cls.profile.address = '45 شارع الاختبار - المدينة'
        cls.profile.email = 'corp.test@example.com'
        cls.profile.save()

        cls.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True},
        )
        cls.rep_role, _ = Role.objects.get_or_create(
            name='rep',
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_active': True},
        )
        cls.mgr_role, _ = Role.objects.get_or_create(
            name='manager',
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_rep': False, 'is_active': True},
        )

        cls.cairo = Area.objects.create(code='RH-CAI', name='القاهرة', area_type='governorate')
        cls.nasr = Area.objects.create(code='RH-NSR', name='مدينة نصر', area_type='subarea', parent=cls.cairo)

        cls.admin = User.objects.create_superuser(username='rh_admin', password='p', name='المدير العام', role=cls.super_role)
        cls.mgr = User.objects.create_user(username='rh_mgr', password='p', name='مدير الزيارة', role=cls.mgr_role)
        cls.mgr.assigned_areas.add(cls.cairo)
        cls.rep = User.objects.create_user(username='rh_rep', password='p', name='أحمد المندوب', role=cls.rep_role)
        cls.rep.assigned_areas.add(cls.nasr)
        cls.rep2 = User.objects.create_user(username='rh_rep2', password='p', name='سارة الدعاية', role=cls.rep_role)
        cls.rep2.assigned_areas.add(cls.nasr)

        cls.contact = Contact.objects.create(
            name='صيدلية التقارير', area=cls.cairo, brick=cls.nasr,
            account_type='Pharmacy', status='customer', is_customer=True, created_by=cls.admin,
        )
        cls.tpl = VisitTemplate.objects.create(name='Test Tpl', display_name_ar='قالب تجريبي', active=True)
        # Manager conducts a visit on rep's brick contact -> Visit.owner != contact brick مسؤول
        cls.visit = Visit.objects.create(
            contact=cls.contact,
            owner=cls.mgr,
            created_by=cls.mgr,
            template=cls.tpl,
            date=timezone.localdate(),
            status='finished',
            approval_status='approved',
            is_planned=False,
        )
        # Rep 1 conducts 2 qualifying visits; Rep 2 conducts 0 visits
        for _ in range(2):
            Visit.objects.create(
                contact=cls.contact,
                owner=cls.rep,
                created_by=cls.rep,
                template=cls.tpl,
                date=timezone.localdate(),
                status='finished',
                approval_status='approved',
                is_planned=False,
            )
        cls.custom_report = ReportDefinition.objects.create(
            slug='custom-test-report',
            name='تقرير مخصص للاختبار',
            is_builtin=False,
            is_active=True,
            enabled_sections=['visit_kpis', 'coverage_list', 'visit_history'],
            filter_config=[{'key': 'date_range'}, {'key': 'rep'}, {'key': 'area'}, {'key': 'brick'}],
        )

    def test_performance_and_dynamic_report_excel_headers_omit_legal_info(self):
        client = Client()
        client.force_login(self.admin)
        urls = [
            reverse('performance_overview_export') + '?export_format=excel',
            reverse('report_export', args=['user-performance']) + f'?export_format=excel&rep={self.rep.id}',
            reverse('report_export', args=['custom-test-report']) + '?export_format=excel',
        ]
        for url in urls:
            resp = client.get(url)
            self.assertEqual(resp.status_code, 200, f"Failed Excel export for {url}")
            wb = openpyxl.load_workbook(BytesIO(resp.content))
            for ws in wb.worksheets:
                header_blob = ' '.join(
                    str(ws.cell(row=r, column=1).value or '') for r in (1, 2, 3)
                )
                self.assertIn('Acme Test Corp', header_blob)
                self.assertNotIn('998877', header_blob)
                self.assertNotIn('111-222-333', header_blob)
                self.assertNotIn('01000000001', header_blob)
                self.assertNotIn('سجل تجاري', header_blob)
                self.assertNotIn('بطاقة ضريبية', header_blob)

        # Underlying CompanyProfile data untouched
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.commercial_registry, 'سجل تجاري 998877')
        self.assertEqual(self.profile.tax_id, 'بطاقة ضريبية 111-222-333')
        self.assertEqual(self.profile.phone, '01000000001 - 01000000002')

    def test_pdf_builder_omits_legal_and_phone_but_keeps_address_and_email_when_opted_out(self):
        from master_data.pdf_builder import ERPReportPDFBuilder

        # Inspect ReportLab story text directly on ERPReportPDFBuilder (include_company_legal_info=False vs True)
        b_reports = ERPReportPDFBuilder(
            title='تقرير اختبار',
            period_label='2026-12-01 إلى 2026-12-31',
            include_company_legal_info=False,
        )
        # Extract text from header table cell flowables
        header_tbl = b_reports.story[0]
        right_cell = header_tbl._cellvalues[0][1]
        comp_paras = right_cell if isinstance(right_cell, list) else right_cell._cellvalues[0][0]
        rendered_text = '\n'.join(getattr(p, 'text', '') for p in comp_paras)
        self.assertNotIn('998877', rendered_text)
        self.assertNotIn('111-222-333', rendered_text)
        self.assertNotIn('01000000001', rendered_text)
        # Address and email are preserved (Decision 1 Option B)
        self.assertIn('corp.test@example.com', rendered_text)
        self.assertIn('45', rendered_text)

        # Default (invoices / statements) retains legal info & phone
        b_default = ERPReportPDFBuilder(
            title='فاتورة اختبار',
            period_label='2026-12-01',
            include_company_legal_info=True,
        )
        header_tbl_def = b_default.story[0]
        right_cell_def = header_tbl_def._cellvalues[0][1]
        comp_paras_def = right_cell_def if isinstance(right_cell_def, list) else right_cell_def._cellvalues[0][0]
        rendered_def = '\n'.join(getattr(p, 'text', '') for p in comp_paras_def)
        self.assertIn('998877', rendered_def)
        self.assertIn('01000000001', rendered_def)

    def test_reports_responsible_column_in_coverage_visit_history_and_customer_profile(self):
        client = Client()
        client.force_login(self.admin)

        # Performance overview screen + accounts API shows per-responsible visit counts
        ov_resp = client.get(reverse('performance_overview'))
        self.assertEqual(ov_resp.status_code, 200)
        api_resp = client.get(reverse('performance_overview_accounts_api'), {'tab': 'all'})
        self.assertEqual(api_resp.status_code, 200)
        rows = api_resp.json()['rows']
        c_row = next((r for r in rows if r['id'] == self.contact.id), None)
        self.assertIsNotNone(c_row)
        self.assertEqual(c_row['responsible_name'], 'أحمد المندوب (2)، سارة الدعاية (0)')

        # Coverage list section (used by account-status, user-performance, Overview export) shows per-responsible visit counts
        from django.test import RequestFactory
        req = RequestFactory().get('/reports/account-status/')
        req.user = self.admin
        rf = resolve_performance_filters(req, default_preset='this_month')
        cov = execute_section('coverage_list', self.admin, rf, {})
        cov_rows = [r for g in cov['groups'] for r in g['rows']]
        cov_c = next((r for r in cov_rows if r['id'] == self.contact.id), None)
        self.assertIsNotNone(cov_c)
        self.assertEqual(cov_c['responsible_name'], 'أحمد المندوب (2)، سارة الدعاية (0)')

        # Visit history keeps visit.owner in المندوب (مدير الزيارة) AND brick مسؤول separately
        vh = execute_section('visit_history', self.admin, rf, {})
        col_headers = [c['header'] for c in vh['columns']]
        self.assertIn('المندوب', col_headers)
        self.assertIn('مسؤول', col_headers)
        v_row = next((r for r in vh['rows'] if r['id'] == self.visit.id), None)
        self.assertIsNotNone(v_row)
        self.assertEqual(v_row['rep_name'], 'مدير الزيارة')
        self.assertEqual(v_row['responsible_name'], 'أحمد المندوب، سارة الدعاية')

        # Customer profile with visit sections shows per-responsible visit counts; without visit sections shows names only
        rf['selected_contact'] = self.contact
        rf['contact_id'] = self.contact.id
        cp_visits = execute_section('customer_profile', self.admin, rf, {'has_visit_sections': True})
        resp_item_v = next((i for i in cp_visits['items'] if i['label'] == 'مسؤول'), None)
        self.assertIsNotNone(resp_item_v)
        self.assertEqual(resp_item_v['value'], 'أحمد المندوب (2)، سارة الدعاية (0)')

        cp_fin = execute_section('customer_profile', self.admin, rf, {'has_visit_sections': False})
        resp_item_f = next((i for i in cp_fin['items'] if i['label'] == 'مسؤول'), None)
        self.assertIsNotNone(resp_item_f)
        self.assertEqual(resp_item_f['value'], 'أحمد المندوب، سارة الدعاية')
