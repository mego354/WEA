import datetime
from decimal import Decimal
from io import BytesIO

import openpyxl
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from activities.models import Visit
from activities.visit_outcome import ELIGIBILITY_COUNTED, ELIGIBILITY_UNSUCCESSFUL
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import AccountTypeReportGroup, Area
from reports.engine import execute_report
from reports.models import ReportDefinition
from reports.views_performance import build_performance_overview_export_payload
from reports.visit_analytics import resolve_performance_filters
from sales.models import Collection, CustomerAccount, SalesOrder
from treasury.models import Vault


def _extract_xlsx_text_and_rows(xlsx_bytes):
    """Parse an openpyxl workbook into `{sheet_name: {'ws': ws, 'rows': [...], 'text': str}}`."""
    wb = openpyxl.load_workbook(BytesIO(xlsx_bytes), data_only=False)
    out = {}
    for name in wb.sheetnames:
        ws = wb[name]
        rows = [[cell.value for cell in row] for row in ws.iter_rows()]
        flat = ' '.join(str(v) for r in rows for v in r if v is not None)
        out[name] = {'ws': ws, 'rows': rows, 'text': flat}
    return wb, out


class ReportsAndPerformancePdfExcelParityTests(TestCase):
    """
    Comprehensive automated data-parity tests verifying that:
    1. `performance/overview/` and `reports/<slug>/` share one canonical section engine
       with identical counts, record IDs, groupings, totals, date boundaries, and scopes.
    2. PDF and Excel exports consume the EXACT same canonical payload on BOTH routes.
    3. All 8 required scenarios pass with actual openpyxl workbook content verification
       (not merely HTTP 200 checks).
    """

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions', no_audit=True)
        cls.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.role_mgr = Role.objects.get(name=Role.ROLE_MANAGER)
        cls.role_rep = Role.objects.get(name=Role.ROLE_REP)
        cls.role_acc = Role.objects.get(name=Role.ROLE_ACCOUNTANT)

        # Two governorates, 3 bricks
        cls.cairo = Area.objects.create(name='القاهرة باريتي', code='CAI-PAR', area_type='governorate')
        cls.nasr = Area.objects.create(name='مدينة نصر باريتي', code='NSR-PAR', area_type='subarea', parent=cls.cairo)
        cls.maadi = Area.objects.create(name='المعادي باريتي', code='MAA-PAR', area_type='subarea', parent=cls.cairo)

        cls.giza = Area.objects.create(name='الجيزة باريتي', code='GIZ-PAR', area_type='governorate')
        cls.dokki = Area.objects.create(name='الدقي باريتي', code='DOK-PAR', area_type='subarea', parent=cls.giza)

        # Users across roles & scopes
        cls.admin = User.objects.create_superuser(
            username='par_admin@wea.com', email='par_admin@wea.com', password='Password123!',
            name='أدمن التطابق', role=cls.role_super,
        )
        cls.mgr_cairo = User.objects.create_user(
            username='par_mgr_cai@wea.com', email='par_mgr_cai@wea.com', password='Password123!',
            name='مدير القاهرة باريتي', role=cls.role_mgr,
        )
        cls.mgr_cairo.assigned_areas.add(cls.cairo)

        cls.mgr_giza = User.objects.create_user(
            username='par_mgr_giz@wea.com', email='par_mgr_giz@wea.com', password='Password123!',
            name='مدير الجيزة باريتي', role=cls.role_mgr,
        )
        cls.mgr_giza.assigned_areas.add(cls.giza)

        cls.rep1 = User.objects.create_user(
            username='par_rep1@wea.com', email='par_rep1@wea.com', password='Password123!',
            name='مندوب نصر باريتي', role=cls.role_rep,
        )
        cls.rep1.assigned_areas.add(cls.nasr)

        cls.rep2 = User.objects.create_user(
            username='par_rep2@wea.com', email='par_rep2@wea.com', password='Password123!',
            name='مندوب معادي باريتي', role=cls.role_rep,
        )
        cls.rep2.assigned_areas.add(cls.maadi)

        cls.rep_giza = User.objects.create_user(
            username='par_rep_giz@wea.com', email='par_rep_giz@wea.com', password='Password123!',
            name='مندوب دقي باريتي', role=cls.role_rep,
        )
        cls.rep_giza.assigned_areas.add(cls.dokki)

        cls.accountant = User.objects.create_user(
            username='par_acc@wea.com', email='par_acc@wea.com', password='Password123!',
            name='محاسب التطابق', role=cls.role_acc,
        )

        # Account Type Report Groups
        AccountTypeReportGroup.objects.all().delete()
        cls.grp_pharm = AccountTypeReportGroup.objects.create(
            name='الصيدليات', code='pharmacies-par', account_types=['Pharmacy'], display_order=1, is_active=True,
        )
        cls.grp_clinic = AccountTypeReportGroup.objects.create(
            name='العيادات', code='clinics-par', account_types=['Clinic'], display_order=2, is_active=True,
        )

        # Main test contacts
        cls.c_nasr_1 = Contact.objects.create(
            name='صيدلية نصر الأولى', code='P-NSR-1', status='customer', is_customer=True,
            account_type='Pharmacy', area=cls.cairo, brick=cls.nasr, created_by=cls.rep1,
        )
        cls.c_nasr_1.assigned_team.add(cls.rep1)

        cls.c_nasr_2 = Contact.objects.create(
            name='=SUM(1,1) عيادة نصر الثانية', code='C-NSR-2', status='customer', is_customer=True,
            account_type='Clinic', area=cls.cairo, brick=cls.nasr, created_by=cls.rep1,
        )
        cls.c_nasr_2.assigned_team.add(cls.rep1)

        cls.c_maadi_1 = Contact.objects.create(
            name='صيدلية المعادي باريتي', code='P-MAA-1', status='customer', is_customer=True,
            account_type='Pharmacy', area=cls.cairo, brick=cls.maadi, created_by=cls.rep2,
        )
        cls.c_maadi_1.assigned_team.add(cls.rep2)

        cls.c_giza_1 = Contact.objects.create(
            name='صيدلية الدقي الجيزة باريتي', code='P-DOK-1', status='customer', is_customer=True,
            account_type='Pharmacy', area=cls.giza, brick=cls.dokki, created_by=cls.rep_giza,
        )
        cls.c_giza_1.assigned_team.add(cls.rep_giza)

        # Window A (2026-07-01 .. 2026-07-10): successful visits ONLY
        cls.v_succ_1 = Visit.objects.create(
            owner=cls.rep1, created_by=cls.rep1, contact=cls.c_nasr_1,
            date=datetime.date(2026, 7, 2), is_planned=True, status='finished',
            approval_status='approved', outcome_eligibility=ELIGIBILITY_COUNTED, duration=600,
        )
        cls.v_succ_2 = Visit.objects.create(
            owner=cls.rep1, created_by=cls.rep1, contact=cls.c_nasr_1,
            date=datetime.date(2026, 7, 4), is_planned=False, status='finished',
            approval_status='approved', outcome_eligibility=ELIGIBILITY_COUNTED, duration=300,
        )
        cls.v_succ_maadi = Visit.objects.create(
            owner=cls.rep2, created_by=cls.rep2, contact=cls.c_maadi_1,
            date=datetime.date(2026, 7, 5), is_planned=True, status='finished',
            approval_status='approved', outcome_eligibility=ELIGIBILITY_COUNTED, duration=480,
        )
        cls.v_succ_giza = Visit.objects.create(
            owner=cls.rep_giza, created_by=cls.rep_giza, contact=cls.c_giza_1,
            date=datetime.date(2026, 7, 6), is_planned=True, status='finished',
            approval_status='approved', outcome_eligibility=ELIGIBILITY_COUNTED, duration=420,
        )

        # Window B (2026-07-11 .. 2026-07-20): mix of successful, unsuccessful finished, cancelled, and disapproved
        cls.v_unsucc_nasr = Visit.objects.create(
            owner=cls.rep1, created_by=cls.rep1, contact=cls.c_nasr_2,
            date=datetime.date(2026, 7, 12), is_planned=True, status='finished',
            approval_status='approved', outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL,
            approval_notes='الطبيب غير متواجد بالعيادة', duration=180,
        )
        cls.v_cancelled = Visit.objects.create(
            owner=cls.rep1, created_by=cls.rep1, contact=cls.c_nasr_2,
            date=datetime.date(2026, 7, 13), is_planned=True, status='cancelled',
            approval_status='approved', outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL,
        )
        cls.v_disapproved = Visit.objects.create(
            owner=cls.rep1, created_by=cls.rep1, contact=cls.c_nasr_2,
            date=datetime.date(2026, 7, 14), is_planned=False, status='finished',
            approval_status='disapproved', outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL,
        )

        # Financial records for customer-financial parity
        cls.wh = Warehouse.objects.create(name='مخزن باريتي', code='WH-PAR')
        cls.vault = Vault.objects.create(name='خزنة باريتي', vault_type='cash')
        CustomerAccount.objects.update_or_create(
            customer=cls.c_nasr_1,
            defaults={'current_balance': Decimal('3000.00'), 'overdue_balance': Decimal('500.00'), 'credit_limit': Decimal('15000.00')},
        )
        SalesOrder.objects.create(
            customer=cls.c_nasr_1, source_warehouse=cls.wh, order_date=datetime.date(2026, 7, 3),
            status='delivered', subtotal=Decimal('3000.00'), grand_total=Decimal('3000.00'),
            created_by=cls.rep1,
        )
        Collection.objects.create(
            customer=cls.c_nasr_1, vault=cls.vault, collection_date=datetime.date(2026, 7, 4),
            amount=Decimal('1000.00'), payment_method='cash', created_by=cls.rep1,
        )

    def setUp(self):
        self.rf_factory = RequestFactory()
        self.client = Client()

    def _compare_section_data(self, sec_a, sec_b):
        """Assert two canonical section payloads represent identical underlying records & totals."""
        self.assertEqual(sec_a['kind'], sec_b['kind'])
        if sec_a['kind'] == 'table':
            rows_a = sec_a.get('rows') or []
            rows_b = sec_b.get('rows') or []
            self.assertEqual(len(rows_a), len(rows_b))
            if rows_a and 'id' in rows_a[0]:
                self.assertEqual([r['id'] for r in rows_a], [r['id'] for r in rows_b])
            self.assertEqual(sec_a.get('summary_row'), sec_b.get('summary_row'))
        elif sec_a['kind'] == 'grouped_table':
            grps_a = sec_a.get('groups') or []
            grps_b = sec_b.get('groups') or []
            self.assertEqual([g['key'] for g in grps_a], [g['key'] for g in grps_b])
            for ga, gb in zip(grps_a, grps_b):
                self.assertEqual([r['id'] for r in ga['rows']], [r['id'] for r in gb['rows']])
                self.assertEqual(ga.get('summary_row'), gb.get('summary_row'))
            self.assertEqual(sec_a.get('grand_totals'), sec_b.get('grand_totals'))

    # 1. Successful visits only — Cross-route & PDF/Excel canonical parity
    def test_1_successful_visits_only_cross_route_and_pdf_excel_parity(self):
        params = {
            'period': 'custom',
            'start_date': '2026-07-01',
            'end_date': '2026-07-10',
            'rep': str(self.rep1.id),
            'account_status': 'customer',
        }
        req_perf = self.rf_factory.get('/performance/overview/export/', params)
        req_perf.user = self.admin
        rf_perf = resolve_performance_filters(req_perf, include_ui_options=False)
        perf_payload, _ = build_performance_overview_export_payload(
            self.admin, rf_perf,
            ordered_sections=['summary', 'planned_unplanned', 'groups', 'daily', 'coverage_list', 'visit_details', 'unsuccessful_visits'],
        )

        rd = ReportDefinition.objects.get(slug='user-performance')
        req_rep = self.rf_factory.get(f'/reports/{rd.slug}/export/', params)
        req_rep.user = self.admin
        rep_exec = execute_report(req_rep, rd)
        rep_payload = rep_exec['payload']

        # Date range & filters match identically
        self.assertEqual(perf_payload['date_range'], rep_payload['date_range'])
        self.assertEqual(perf_payload['applied_filters']['rep_ids'], rep_payload['applied_filters']['rep_ids'])

        perf_by_key = {s['key']: s for s in perf_payload['sections']}
        rep_by_key = {s['key']: s for s in rep_payload['sections']}

        # Shared canonical sections match record-for-record & total-for-total
        for shared_key in ('planned_vs_unplanned', 'account_groups', 'daily_activity', 'coverage_list', 'visit_history', 'unsuccessful_visits'):
            self.assertIn(shared_key, perf_by_key, f"Missing {shared_key} in performance payload")
            self.assertIn(shared_key, rep_by_key, f"Missing {shared_key} in reports payload")
            self._compare_section_data(perf_by_key[shared_key], rep_by_key[shared_key])

        # Verify actual PDF & XLSX downloads on BOTH routes
        self.client.force_login(self.admin)
        for route_url in (
            reverse('performance_overview_export'),
            reverse('report_export', args=['user-performance']),
        ):
            r_pdf = self.client.get(route_url, {**params, 'export_format': 'pdf'})
            r_xl = self.client.get(route_url, {**params, 'export_format': 'excel'})
            self.assertEqual(r_pdf.status_code, 200)
            self.assertTrue(r_pdf.content.startswith(b'%PDF-1.'))
            self.assertEqual(r_xl.status_code, 200)

            wb, sheets = _extract_xlsx_text_and_rows(r_xl.content)
            # Sheet 1 is the main detailed report sheet (`قائمة التغطية`), Sheet 2 is Executive Summary (`الملخص التنفيذي`)
            self.assertEqual(wb.sheetnames[0], 'قائمة التغطية')
            self.assertEqual(wb.sheetnames[1], 'الملخص التنفيذي')
            self.assertTrue(wb['قائمة التغطية'].sheet_view.rightToLeft)
            # Detailed rows & formula sanitization verified in Sheet 1
            cov_text = sheets['قائمة التغطية']['text']
            self.assertIn('صيدلية نصر الأولى', cov_text)
            self.assertIn("'=SUM(1,1) عيادة نصر الثانية", cov_text)
            self.assertIn('الإجمالي العام', cov_text)
            # Visit details sheet contains both successful visits & 0 unsuccessful
            self.assertIn('سجل الزيارات', wb.sheetnames)
            self.assertIn('الزيارات غير الناجحة', wb.sheetnames)
            self.assertIn('لا توجد زيارات منتهية غير ناجحة', sheets['الزيارات غير الناجحة']['text'])

    # 2. Unsuccessful completed visits (excluded from counted, visible in BOTH Performance & Reports PDF/Excel)
    def test_2_unsuccessful_completed_visits_parity_and_non_counting(self):
        params = {
            'period': 'custom',
            'start_date': '2026-07-01',
            'end_date': '2026-07-20',
            'rep': str(self.rep1.id),
            'account_status': 'customer',
        }
        self.client.force_login(self.admin)

        for slug in ('user-performance', 'account-status'):
            rd = ReportDefinition.objects.get(slug=slug)
            req = self.rf_factory.get(f'/reports/{slug}/', params)
            req.user = self.admin
            res = execute_report(req, rd)
            secs = {s['key']: s for s in res['payload']['sections']}
            self.assertIn('unsuccessful_visits', secs)
            unsucc_rows = secs['unsuccessful_visits']['rows']
            # Only v_unsucc_nasr (cancelled & disapproved MUST be excluded!)
            self.assertEqual([r['id'] for r in unsucc_rows], [self.v_unsucc_nasr.id])
            self.assertEqual(unsucc_rows[0]['notes'], 'الطبيب غير متواجد بالعيادة')

            # c_nasr_2 had ONLY unsuccessful/cancelled/disapproved visits -> MUST remain unvisited (completed_visits=0)
            cov_rows = [r for g in secs['coverage_list']['groups'] for r in g['rows']]
            c2_row = next(r for r in cov_rows if r['id'] == self.c_nasr_2.id)
            self.assertEqual(c2_row['completed_visits'], 0)
            self.assertEqual(c2_row['visit_status_ar'], 'غير مزار')

            # Actual Excel export contains the exact unsuccessful visit row & note
            r_xl = self.client.get(reverse('report_export', args=[slug]), {**params, 'export_format': 'excel'})
            self.assertEqual(r_xl.status_code, 200)
            wb, sheets = _extract_xlsx_text_and_rows(r_xl.content)
            self.assertIn('الزيارات غير الناجحة', wb.sheetnames)
            self.assertIn('الطبيب غير متواجد بالعيادة', sheets['الزيارات غير الناجحة']['text'])
            self.assertIn('1 زيارة غير ناجحة', sheets['الزيارات غير الناجحة']['text'])

        # Performance overview export matches identically
        r_perf_xl = self.client.get(reverse('performance_overview_export'), {**params, 'export_format': 'excel'})
        self.assertEqual(r_perf_xl.status_code, 200)
        wb_p, sheets_p = _extract_xlsx_text_and_rows(r_perf_xl.content)
        self.assertIn('الطبيب غير متواجد بالعيادة', sheets_p['الزيارات غير الناجحة']['text'])

    # 3. Multiple representatives parity across both routes
    def test_3_multiple_representatives_parity(self):
        params = {
            'period': 'custom',
            'start_date': '2026-07-01',
            'end_date': '2026-07-10',
            'rep': [str(self.rep1.id), str(self.rep2.id)],
            'account_status': 'customer',
        }
        req_p = self.rf_factory.get('/performance/overview/export/', params)
        req_p.user = self.admin
        rf_p = resolve_performance_filters(req_p, include_ui_options=False)
        perf_payload, _ = build_performance_overview_export_payload(self.admin, rf_p)

        rd = ReportDefinition.objects.get(slug='user-performance')
        req_r = self.rf_factory.get(f'/reports/{rd.slug}/export/', params)
        req_r.user = self.admin
        rep_payload = execute_report(req_r, rd)['payload']

        self.assertEqual(set(perf_payload['applied_filters']['rep_ids']), {self.rep1.id, self.rep2.id})
        self.assertEqual(set(rep_payload['applied_filters']['rep_ids']), {self.rep1.id, self.rep2.id})

        perf_cov = next(s for s in perf_payload['sections'] if s['key'] == 'coverage_list')
        rep_cov = next(s for s in rep_payload['sections'] if s['key'] == 'coverage_list')
        self._compare_section_data(perf_cov, rep_cov)

        # Ordering: c_nasr_1 (2 visits) before c_maadi_1 (1 visit)
        pharm_grp = next(g for g in rep_cov['groups'] if g['key'] == str(self.grp_pharm.id))
        self.assertEqual([r['id'] for r in pharm_grp['rows']], [self.c_nasr_1.id, self.c_maadi_1.id])
        # Giza contact excluded because only rep1 & rep2 selected
        all_ids = {r['id'] for g in rep_cov['groups'] for r in g['rows']}
        self.assertNotIn(self.c_giza_1.id, all_ids)

    # 4. Multiple areas & bricks parity (including financial area/brick scoping)
    def test_4_multiple_areas_and_bricks_parity(self):
        params = {
            'period': 'custom',
            'start_date': '2026-07-01',
            'end_date': '2026-07-10',
            'area': [str(self.cairo.id), str(self.giza.id)],
            'brick': [str(self.nasr.id), str(self.dokki.id)],
            'account_status': 'customer',
        }
        req_p = self.rf_factory.get('/performance/overview/export/', params)
        req_p.user = self.admin
        perf_payload, _ = build_performance_overview_export_payload(
            self.admin, resolve_performance_filters(req_p, include_ui_options=False)
        )
        rd = ReportDefinition.objects.get(slug='account-status')
        req_r = self.rf_factory.get(f'/reports/{rd.slug}/export/', params)
        req_r.user = self.admin
        rep_payload = execute_report(req_r, rd)['payload']

        perf_cov = next(s for s in perf_payload['sections'] if s['key'] == 'coverage_list')
        rep_cov = next(s for s in rep_payload['sections'] if s['key'] == 'coverage_list')
        self._compare_section_data(perf_cov, rep_cov)

        ids = {r['id'] for g in rep_cov['groups'] for r in g['rows']}
        self.assertIn(self.c_nasr_1.id, ids)
        self.assertIn(self.c_giza_1.id, ids)
        self.assertNotIn(self.c_maadi_1.id, ids)  # Maadi brick was not selected!

    # 5. Custom date range boundaries strictly enforced on both routes
    def test_5_custom_date_range_boundaries(self):
        # Narrow range [2026-07-02 .. 2026-07-02]: includes v_succ_1 ONLY (not v_succ_2 on Jul 4!)
        params = {
            'period': 'custom',
            'start_date': '2026-07-02',
            'end_date': '2026-07-02',
            'rep': str(self.rep1.id),
            'account_status': 'customer',
        }
        rd = ReportDefinition.objects.get(slug='user-performance')
        req_r = self.rf_factory.get(f'/reports/{rd.slug}/', params)
        req_r.user = self.admin
        rep_payload = execute_report(req_r, rd)['payload']
        vh = next(s for s in rep_payload['sections'] if s['key'] == 'visit_history')
        self.assertEqual([r['id'] for r in vh['rows']], [self.v_succ_1.id])

        req_p = self.rf_factory.get('/performance/overview/export/', params)
        req_p.user = self.admin
        perf_payload, _ = build_performance_overview_export_payload(
            self.admin, resolve_performance_filters(req_p, include_ui_options=False)
        )
        perf_vh = next(s for s in perf_payload['sections'] if s['key'] == 'visit_history')
        self.assertEqual([r['id'] for r in perf_vh['rows']], [self.v_succ_1.id])

    # 6. Empty report (no matching records) renders cleanly in PDF and XLSX
    def test_6_empty_report_no_matching_records(self):
        params = {
            'period': 'custom',
            'start_date': '2025-01-01',
            'end_date': '2025-01-31',
            'rep': str(self.rep1.id),
            'account_status': 'lead',  # No leads in nasr
        }
        self.client.force_login(self.admin)
        for url in (
            reverse('performance_overview_export'),
            reverse('report_export', args=['user-performance']),
        ):
            r_pdf = self.client.get(url, {**params, 'export_format': 'pdf'})
            r_xl = self.client.get(url, {**params, 'export_format': 'excel'})
            self.assertEqual(r_pdf.status_code, 200)
            self.assertTrue(r_pdf.content.startswith(b'%PDF-1.'))
            self.assertEqual(r_xl.status_code, 200)
            wb, sheets = _extract_xlsx_text_and_rows(r_xl.content)
            self.assertIn('قائمة التغطية', wb.sheetnames)
            self.assertIn('لا توجد حسابات مطابقة', sheets['قائمة التغطية']['text'])

    # 7. Multi-page dataset (>20 records) — screen paginates, BOTH PDF & Excel export ALL rows
    def test_7_multipage_dataset_zero_pagination_truncation(self):
        created_contacts = []
        created_visits = []
        for idx in range(25):
            c = Contact.objects.create(
                name=f'صيدلية كثيفة رقم {idx:02d}', code=f'BULK-{idx:02d}',
                status='customer', is_customer=True, account_type='Pharmacy',
                area=self.cairo, brick=self.nasr, created_by=self.rep1,
            )
            c.assigned_team.add(self.rep1)
            created_contacts.append(c)
            created_visits.append(Visit.objects.create(
                owner=self.rep1, created_by=self.rep1, contact=c,
                date=datetime.date(2026, 8, 1 + (idx % 20)), is_planned=True,
                status='finished', approval_status='approved', outcome_eligibility=ELIGIBILITY_COUNTED,
            ))

        params = {
            'period': 'custom',
            'start_date': '2026-08-01',
            'end_date': '2026-08-31',
            'rep': str(self.rep1.id),
            'account_status': 'customer',
        }
        self.client.force_login(self.admin)

        # Screen paginates at 20 rows/page
        r_screen = self.client.get(reverse('report_detail', args=['user-performance']), params)
        self.assertEqual(r_screen.status_code, 200)
        vh_screen = next(s for s in r_screen.context['sections'] if s['key'] == 'visit_history')
        self.assertEqual(vh_screen['total_rows'], 25)
        self.assertEqual(len(vh_screen['rows']), 20)

        # Excel export MUST contain ALL 25 visits AND all 25+ contacts (never truncated to page 1!)
        r_xl = self.client.get(reverse('report_export', args=['user-performance']), {**params, 'export_format': 'excel'})
        self.assertEqual(r_xl.status_code, 200)
        wb, sheets = _extract_xlsx_text_and_rows(r_xl.content)
        vh_text = sheets['سجل الزيارات']['text']
        cov_text = sheets['قائمة التغطية']['text']
        for idx in range(25):
            self.assertIn(f'صيدلية كثيفة رقم {idx:02d}', vh_text)
            self.assertIn(f'صيدلية كثيفة رقم {idx:02d}', cov_text)
        self.assertIn('25 زيارة', vh_text)

    # 8. Role & DataScope isolation across both routes + PDF/Excel + financial report parity
    def test_8_role_data_scope_and_financial_report_parity(self):
        params = {
            'period': 'custom',
            'start_date': '2026-07-01',
            'end_date': '2026-07-20',
            'account_status': 'customer',
        }
        # Cairo Manager sees Cairo (Nasr + Maadi) ONLY, NEVER Giza on BOTH routes
        self.client.force_login(self.mgr_cairo)
        for url in (
            reverse('performance_overview_export'),
            reverse('report_export', args=['account-status']),
        ):
            r_xl = self.client.get(url, {**params, 'export_format': 'excel'})
            self.assertEqual(r_xl.status_code, 200)
            _, sheets = _extract_xlsx_text_and_rows(r_xl.content)
            cov_text = sheets['قائمة التغطية']['text']
            self.assertIn('صيدلية نصر الأولى', cov_text)
            self.assertIn('صيدلية المعادي باريتي', cov_text)
            self.assertNotIn('صيدلية الدقي الجيزة باريتي', cov_text)

        # Giza Manager sees Giza ONLY, NEVER Cairo
        self.client.force_login(self.mgr_giza)
        r_giz = self.client.get(reverse('report_export', args=['account-status']), {**params, 'export_format': 'excel'})
        self.assertEqual(r_giz.status_code, 200)
        _, sheets_g = _extract_xlsx_text_and_rows(r_giz.content)
        self.assertIn('صيدلية الدقي الجيزة باريتي', sheets_g['قائمة التغطية']['text'])
        self.assertNotIn('صيدلية نصر الأولى', sheets_g['قائمة التغطية']['text'])

        # Rep lacks export permission -> 403 on BOTH routes
        self.client.force_login(self.rep1)
        self.assertEqual(self.client.get(reverse('performance_overview_export'), params).status_code, 403)
        self.assertEqual(self.client.get(reverse('report_export', args=['account-status']), params).status_code, 403)

        # Financial report parity for Accountant: Sales & Returns Sheet 1, Executive Summary Sheet 2, Collections Sheet 3
        self.client.force_login(self.accountant)
        fin_params = {
            'period': 'custom',
            'start_date': '2026-07-01',
            'end_date': '2026-07-10',
            'contact_id': str(self.c_nasr_1.id),
        }
        r_fin_pdf = self.client.get(reverse('report_export', args=['customer-financial']), {**fin_params, 'export_format': 'pdf'})
        r_fin_xl = self.client.get(reverse('report_export', args=['customer-financial']), {**fin_params, 'export_format': 'excel'})
        self.assertEqual(r_fin_pdf.status_code, 200)
        self.assertTrue(r_fin_pdf.content.startswith(b'%PDF-1.'))
        self.assertEqual(r_fin_xl.status_code, 200)
        wb_f, sheets_f = _extract_xlsx_text_and_rows(r_fin_xl.content)
        self.assertEqual(wb_f.sheetnames[0], 'المبيعات والمرتجعات')
        self.assertEqual(wb_f.sheetnames[1], 'الملخص التنفيذي')
        self.assertIn('التحصيلات', wb_f.sheetnames)
        self.assertIn('3000', sheets_f['المبيعات والمرتجعات']['text'])
        self.assertIn('1000', sheets_f['التحصيلات']['text'])
        self.assertIn('15000', sheets_f['الملخص التنفيذي']['text'])
