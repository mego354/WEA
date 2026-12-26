import datetime
from decimal import Decimal
from io import BytesIO

import openpyxl
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, SecurityAuditLog, User
from activities.models import Visit
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import AccountTypeReportGroup, Area
from reports.models import ReportDefinition
from sales.models import Collection, CustomerAccount, SalesOrder
from treasury.models import Vault


class NewReportsAndOverviewExportTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        cls.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.role_mgr = Role.objects.get(name=Role.ROLE_MANAGER)
        cls.role_acc = Role.objects.get(name=Role.ROLE_ACCOUNTANT)
        cls.role_rep = Role.objects.get(name=Role.ROLE_REP)
        cls.role_med = Role.objects.get(name=Role.ROLE_MEDICAL_REP)

        cls.cairo = Area.objects.create(name='القاهرة NR', code='CAI-NR', area_type='governorate')
        cls.nasr = Area.objects.create(name='مدينة نصر NR', code='NAS-NR', parent=cls.cairo, area_type='subarea')
        cls.giza = Area.objects.create(name='الجيزة NR', code='GIZ-NR', area_type='governorate')
        cls.dokki = Area.objects.create(name='الدقي NR', code='DOK-NR', parent=cls.giza, area_type='subarea')

        cls.admin = User.objects.create_user(
            username='nr_admin@wea.com', email='nr_admin@wea.com', password='Password123!',
            role=cls.role_super, name='سوبر أدمن', is_superuser=True, is_staff=True,
        )
        cls.mgr_cairo = User.objects.create_user(
            username='nr_mgr@wea.com', email='nr_mgr@wea.com', password='Password123!',
            role=cls.role_mgr, name='مدير القاهرة',
        )
        cls.mgr_cairo.assigned_areas.add(cls.cairo)

        cls.accountant = User.objects.create_user(
            username='nr_acc@wea.com', email='nr_acc@wea.com', password='Password123!',
            role=cls.role_acc, name='محاسب النظام',
        )
        cls.rep_nasr = User.objects.create_user(
            username='nr_rep@wea.com', email='nr_rep@wea.com', password='Password123!',
            role=cls.role_rep, name='مندوب مبيعات نصر',
        )
        cls.rep_nasr.assigned_areas.add(cls.nasr)

        cls.med_rep = User.objects.create_user(
            username='nr_med@wea.com', email='nr_med@wea.com', password='Password123!',
            role=cls.role_med, name='مندوب دعاية نصر',
        )
        cls.med_rep.assigned_areas.add(cls.nasr)

        cls.grp_pharm = AccountTypeReportGroup.objects.filter(name='الصيدليات').first() or AccountTypeReportGroup.objects.create(
            code='pharmacies_nr', name='الصيدليات', account_types=['Pharmacy'], display_order=1, is_active=True
        )
        cls.grp_clinic = AccountTypeReportGroup.objects.filter(name='المنشآت الطبية').first() or AccountTypeReportGroup.objects.create(
            code='medical_facilities_nr', name='المنشآت الطبية', account_types=['Clinic', 'Polyclinic'], display_order=2, is_active=True
        )

        # Contacts across groups & areas (including a formula-like name for injection test)
        cls.c_pharm = Contact.objects.create(
            name='صيدلية النور NR', status='customer', is_customer=True, account_type='Pharmacy',
            area=cls.cairo, brick=cls.nasr, created_by=cls.rep_nasr,
        )
        cls.c_pharm.assigned_team.add(cls.rep_nasr, cls.med_rep)

        cls.c_clinic_lead = Contact.objects.create(
            name='=CMD|عيادة الأمل NR', status='lead', is_customer=True, account_type='Clinic',
            area=cls.cairo, brick=cls.nasr, created_by=cls.rep_nasr,
        )
        cls.c_clinic_lead.assigned_team.add(cls.rep_nasr, cls.med_rep)

        cls.c_unclassified = Contact.objects.create(
            name='مخزن غير مصنف NR', status='customer', is_customer=True, account_type='Distributor',
            area=cls.cairo, brick=cls.nasr, created_by=cls.rep_nasr,
        )
        cls.c_unclassified.assigned_team.add(cls.rep_nasr)

        cls.c_giza = Contact.objects.create(
            name='صيدلية الجيزة السرية', status='customer', is_customer=True, account_type='Pharmacy',
            area=cls.giza, brick=cls.dokki, created_by=cls.admin,
        )

        cls.today = timezone.localdate()
        # Completed visit on c_pharm by rep_nasr
        Visit.objects.create(
            owner=cls.rep_nasr, contact=cls.c_pharm, date=cls.today,
            status='finished', is_planned=True, created_by=cls.rep_nasr,
        )

        # Financial data on c_pharm
        cls.wh = Warehouse.objects.create(name='مخزن NR', code='WH-NR')
        cls.vault = Vault.objects.create(name='خزنة NR', vault_type='cash')
        CustomerAccount.objects.update_or_create(
            customer=cls.c_pharm,
            defaults={'current_balance': Decimal('4500.00'), 'overdue_balance': Decimal('1200.00'), 'credit_limit': Decimal('10000.00')},
        )
        SalesOrder.objects.create(
            customer=cls.c_pharm, source_warehouse=cls.wh, order_date=cls.today,
            status='delivered', subtotal=Decimal('4500.00'), grand_total=Decimal('4500.00'),
            created_by=cls.rep_nasr,
        )
        Collection.objects.create(
            customer=cls.c_pharm, vault=cls.vault, collection_date=cls.today,
            amount=Decimal('1500.00'), payment_method='cash', created_by=cls.rep_nasr,
        )

    # ------------------------------------------------------------------
    # 1. LEGACY REMOVAL VERIFICATION
    # ------------------------------------------------------------------

    def test_removed_legacy_urls_return_404(self):
        c = Client()
        c.force_login(self.admin)
        for dead_path in (
            '/performance/analysis/',
            '/performance/daily/',
            '/performance/detailed/',
            '/reports/ar-aging/',
            '/reports/trial-balance/',
            '/reports/agreements-roi/',
            '/reports/customer-360/',
            '/reports/delivery-stock/',
            '/reports/net-sales/',
            '/reports/item-purchases/',
            '/reports/item-sales-by-customer/',
        ):
            self.assertEqual(c.get(dead_path).status_code, 404, f'Expected 404 for removed route: {dead_path}')

    # ------------------------------------------------------------------
    # 2. PERFORMANCE OVERVIEW COVERAGE LIST EXPORT (EXCEL & PDF)
    # ------------------------------------------------------------------

    def test_overview_coverage_export_excel_single_sheet_groups_and_formula_protection(self):
        c = Client()
        c.force_login(self.admin)
        before_audit = SecurityAuditLog.objects.filter(action_type='REPORT_EXPORTED').count()

        # Export ONLY Pharmacies & Clinics (explicitly account_status='all' to include lead clinic formula contact)
        resp = c.get(reverse('performance_overview_export'), {
            'selective': '1',
            'export_format': 'excel',
            'sections': 'coverage_list',
            'coverage_tab': 'all',
            'account_status': 'all',
            'groups_selective': '1',
            'export_groups': [str(self.grp_pharm.id), str(self.grp_clinic.id)],
        })
        self.assertEqual(resp.status_code, 200)
        self.assertIn('spreadsheetml', resp['Content-Type'])

        wb = openpyxl.load_workbook(BytesIO(resp.content))
        self.assertEqual(wb.sheetnames, ['قائمة التغطية'])
        ws = wb['قائمة التغطية']
        all_vals = [str(cell.value or '') for row in ws.iter_rows() for cell in row]
        joined = ' '.join(all_vals)

        # Included groups present, unclassified excluded
        self.assertIn('المجموعة', joined)
        self.assertIn('صيدلية النور NR', joined)
        self.assertNotIn('مخزن غير مصنف NR', joined)
        # Formula injection sanitized with leading apostrophe
        self.assertTrue(any(v.startswith("'=CMD|") for v in all_vals))

        # Audit log recorded
        after_audit = SecurityAuditLog.objects.filter(action_type='REPORT_EXPORTED').count()
        self.assertEqual(after_audit - before_audit, 1)

    def test_overview_coverage_export_pdf_and_scope_isolation(self):
        c = Client()
        c.force_login(self.mgr_cairo)

        # Cairo manager requests PDF export (even tampering Giza area -> must fail closed / never leak Giza)
        resp = c.get(reverse('performance_overview_export'), {
            'selective': '1',
            'export_format': 'pdf',
            'sections': ['summary', 'coverage_list'],
            'coverage_tab': 'all',
            'groups_selective': '1',
            'export_groups': [str(self.grp_pharm.id), 'unclassified'],
        })
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp['Content-Type'], 'application/pdf')
        self.assertTrue(resp.content.startswith(b'%PDF-1.'))

        # Verify Excel export for Cairo manager excludes Giza customer completely
        resp_xl = c.get(reverse('performance_overview_export'), {
            'selective': '1',
            'export_format': 'excel',
            'sections': 'coverage_list',
            'coverage_tab': 'all',
        })
        wb = openpyxl.load_workbook(BytesIO(resp_xl.content))
        ws = wb['قائمة التغطية']
        text = ' '.join(str(cell.value or '') for row in ws.iter_rows() for cell in row)
        self.assertIn('صيدلية النور NR', text)
        self.assertNotIn('صيدلية الجيزة السرية', text)

    # ------------------------------------------------------------------
    # 3. BUILT-IN REPORTS, SEPARATION & ROLE PERMISSIONS
    # ------------------------------------------------------------------

    def test_four_builtin_reports_seeded_and_accessible(self):
        slugs = set(ReportDefinition.objects.filter(is_builtin=True).values_list('slug', flat=True))
        self.assertEqual(
            slugs,
            {
                'user-performance',
                'customer-field-activity',
                'customer-financial',
                'account-status',
                'inventory-valuation-lots',
                'sales-margin-analysis',
                'ar-ap-aging',
                'purchases-vendor-summary',
                'hr-attendance-payroll',
            },
        )

        c = Client()
        c.force_login(self.admin)
        hub = c.get(reverse('reports_hub'))
        self.assertEqual(hub.status_code, 200)
        self.assertContains(hub, 'تقرير أداء المستخدم')
        self.assertContains(hub, 'تقرير النشاط الميداني للعميل')
        self.assertContains(hub, 'التقرير المالي للعميل')
        self.assertContains(hub, 'تقرير حالة الحسابات')

    def test_customer_field_activity_vs_customer_financial_strict_permission_separation(self):
        # 1. Field Activity Report contains ZERO financial sections and renders/exports cleanly with Visit records
        field_def = ReportDefinition.objects.get(slug='customer-field-activity')
        for fin_key in ('sales_and_returns', 'collections_summary', 'account_balance', 'credit_info'):
            self.assertNotIn(fin_key, field_def.enabled_sections)

        c_adm = Client()
        c_adm.force_login(self.admin)
        r_field = c_adm.get(reverse('report_detail', args=['customer-field-activity']), {'contact_id': self.c_pharm.id})
        self.assertEqual(r_field.status_code, 200)
        self.assertContains(r_field, 'صيدلية النور NR')
        # Single-customer report shows planned vs unplanned % and omits 'الحسابات غير المزارة'
        kpi_sec = next(s for s in r_field.context['sections'] if s['key'] == 'visit_kpis')
        kpi_labels = [card['label'] for card in kpi_sec['cards']]
        self.assertIn('نسبة المخطط مقابل غير المخطط', kpi_labels)
        self.assertNotIn('الحسابات غير المزارة', kpi_labels)
        self.assertEqual(
            c_adm.get(reverse('report_export', args=['customer-field-activity']), {'contact_id': self.c_pharm.id, 'export_format': 'pdf'}).status_code,
            200,
        )
        self.assertEqual(
            c_adm.get(reverse('report_export', args=['customer-field-activity']), {'contact_id': self.c_pharm.id, 'export_format': 'excel'}).status_code,
            200,
        )

        # 2. A field-only user with reports:hub/view + performance:overview/view (NO sales/accounting perms)
        #    MUST see all 4 financial sections as 'restricted' and NEVER receive financial values!
        from accounts.models import Permission, RoleModuleScope
        field_only_role = Role.objects.create(name='field_only_nr', display_name='ميداني فقط')
        for code in ('module:reports', 'reports:hub/view', 'module:performance', 'performance:overview/view', 'module:contacts', 'contacts:contacts/view'):
            p = Permission.objects.filter(codename=code).first()
            if p:
                field_only_role.permissions.add(p)
        RoleModuleScope.objects.update_or_create(
            role=field_only_role, module='contacts',
            defaults={'view_scope': RoleModuleScope.SCOPE_ALL, 'manage_scope': RoleModuleScope.SCOPE_OWN},
        )
        field_only_user = User.objects.create_user(
            username='nr_field_only@wea.com', email='nr_field_only@wea.com', password='Password123!',
            role=field_only_role, name='مستخدم ميداني فقط',
        )

        c_fo = Client()
        c_fo.force_login(field_only_user)
        resp_fo = c_fo.get(reverse('report_detail', args=['customer-financial']), {'contact_id': self.c_pharm.id})
        self.assertEqual(resp_fo.status_code, 200)
        secs = resp_fo.context['sections']
        fin_secs = [s for s in secs if s['key'] in ('sales_and_returns', 'collections_summary', 'account_balance', 'credit_info')]
        self.assertEqual(len(fin_secs), 4)
        for s in fin_secs:
            self.assertEqual(s['kind'], 'restricted')
        self.assertNotContains(resp_fo, '4500.00')

        # Field-only user & Medical Rep cannot export (no reports:hub/export)
        for u in (field_only_user, self.med_rep):
            cu = Client()
            cu.force_login(u)
            self.assertEqual(
                cu.get(reverse('report_export', args=['customer-financial']), {'contact_id': self.c_pharm.id}).status_code,
                403,
            )

        # 3. Accountant has sales/collections/accounting perms -> sees real financial values + can export PDF & Excel!
        c_acc = Client()
        c_acc.force_login(self.accountant)
        resp_acc = c_acc.get(reverse('report_detail', args=['customer-financial']), {'contact_id': self.c_pharm.id})
        self.assertEqual(resp_acc.status_code, 200)
        acc_secs = {s['key']: s for s in resp_acc.context['sections']}
        self.assertEqual(acc_secs['account_balance']['kind'], 'kpi_grid')
        self.assertEqual(acc_secs['account_balance']['cards'][0]['value'], 4500.0)
        self.assertEqual(acc_secs['sales_and_returns']['kind'], 'table')
        self.assertEqual(acc_secs['collections_summary']['kind'], 'table')
        self.assertEqual(acc_secs['credit_info']['kind'], 'key_value')

        resp_pdf = c_acc.get(reverse('report_export', args=['customer-financial']), {'contact_id': self.c_pharm.id, 'export_format': 'pdf'})
        self.assertEqual(resp_pdf.status_code, 200)
        self.assertTrue(resp_pdf.content.startswith(b'%PDF-1.'))

        resp_xl = c_acc.get(reverse('report_export', args=['customer-financial']), {'contact_id': self.c_pharm.id, 'export_format': 'excel'})
        self.assertEqual(resp_xl.status_code, 200)
        self.assertIn('spreadsheetml', resp_xl['Content-Type'])

    def test_required_inputs_and_rep_cannot_probe_another_user_or_area(self):
        c_admin = Client()
        c_admin.force_login(self.admin)
        # Missing required `rep` on user-performance -> ready=False on screen, 400 on AJAX export
        r_empty = c_admin.get(reverse('report_detail', args=['user-performance']))
        self.assertEqual(r_empty.status_code, 200)
        self.assertFalse(r_empty.context['ready'])
        r_exp_fail = c_admin.get(
            reverse('report_export', args=['user-performance']),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_exp_fail.status_code, 400)

        # Manager trying to view Giza customer on customer-field-activity -> fails closed (0 visits, no profile leak)
        c_mgr = Client()
        c_mgr.force_login(self.mgr_cairo)
        r_giza = c_mgr.get(reverse('report_detail', args=['customer-field-activity']), {'contact_id': self.c_giza.id})
        self.assertEqual(r_giza.status_code, 200)
        self.assertFalse(r_giza.context['ready'])
        self.assertNotContains(r_giza, 'صيدلية الجيزة السرية')

    # ------------------------------------------------------------------
    # 4. GLOBAL REPORT SETTINGS & SECURITY VALIDATION
    # ------------------------------------------------------------------

    def test_global_report_settings_crud_protection_and_validation(self):
        # Non-admins denied /settings/reports/
        for u in (self.mgr_cairo, self.accountant, self.rep_nasr, self.med_rep):
            c = Client()
            c.force_login(u)
            self.assertEqual(c.get(reverse('reports_settings_list')).status_code, 403)

        c_admin = Client()
        c_admin.force_login(self.admin)
        self.assertEqual(c_admin.get(reverse('reports_settings_list')).status_code, 200)

        # Create custom report globally
        resp_create = c_admin.post(reverse('reports_settings_create'), {
            'name': 'تقرير الصيدليات المخصص',
            'description': 'تقرير مخصص على مستوى النظام',
            'icon': 'fact_check',
            'default_export_format': 'pdf',
            'display_order': '20',
            'is_active': '1',
            'enabled_filters': ['date_range', 'area', 'account_groups'],
            'required_filters': ['date_range'],
            'enabled_sections': ['visit_kpis', 'coverage_list'],
            'sections_order': 'visit_kpis,coverage_list',
        })
        self.assertEqual(resp_create.status_code, 302)
        custom = ReportDefinition.objects.get(name='تقرير الصيدليات المخصص')
        self.assertFalse(custom.is_builtin)

        # Visible globally to Manager on /reports/
        c_mgr = Client()
        c_mgr.force_login(self.mgr_cairo)
        self.assertContains(c_mgr.get(reverse('reports_hub')), 'تقرير الصيدليات المخصص')

        # Disable custom report -> direct URL returns 404
        c_admin.post(reverse('reports_settings_toggle', args=[custom.pk]))
        custom.refresh_from_db()
        self.assertFalse(custom.is_active)
        self.assertEqual(c_mgr.get(reverse('report_detail', args=[custom.slug])).status_code, 404)
        self.assertEqual(c_mgr.get(reverse('report_export', args=[custom.slug])).status_code, 404)

        # Built-in report cannot be permanently deleted (via view or ORM)
        builtin = ReportDefinition.objects.get(slug='user-performance')
        c_admin.post(reverse('reports_settings_delete', args=[builtin.pk]))
        self.assertTrue(ReportDefinition.objects.filter(pk=builtin.pk).exists())
        with self.assertRaises(ValidationError):
            builtin.delete()

        # Invalid section / filter keys rejected on model validation
        bad = ReportDefinition(
            slug='bad-sql-injection',
            name='خبيث',
            filter_config=[{'key': 'SELECT * FROM accounts_user', 'required': False}],
            enabled_sections=['visit_kpis'],
        )
        with self.assertRaises(ValidationError):
            bad.full_clean()

        bad_sec = ReportDefinition(
            slug='bad-sec',
            name='قسم خبيث',
            filter_config=[{'key': 'date_range', 'required': True}],
            enabled_sections=['eval_python'],
        )
        with self.assertRaises(ValidationError):
            bad_sec.full_clean()

        # Custom report delete succeeds and logs audit
        c_admin.post(reverse('reports_settings_delete', args=[custom.pk]))
        self.assertFalse(ReportDefinition.objects.filter(pk=custom.pk).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='REPORT_DEF_DELETED').exists())


    def test_report_runner_paginates_tables_while_exports_return_full_dataset(self):
        # Seed 12 extra Pharmacy accounts in Cairo so coverage_list spans 3 pages at per_page=5
        Contact.objects.bulk_create([
            Contact(
                serial_num=95000 + i,
                name=f'صيدلية ترقيم {i:02d}',
                status='customer',
                is_customer=True,
                account_type='Pharmacy',
                area=self.cairo,
                brick=self.nasr,
                created_by=self.rep_nasr,
            )
            for i in range(12)
        ])

        c = Client()
        c.force_login(self.admin)

        # Page 1 of account-status with per_page=5 -> Pharmacies group shows 5 rows on screen, total >= 13
        resp_p1 = c.get(reverse('report_detail', args=['account-status']), {
            'account_status': 'customer',
            'area': self.cairo.id,
            'per_page': '5',
        })
        self.assertEqual(resp_p1.status_code, 200)
        cov_sec = next(s for s in resp_p1.context['sections'] if s['key'] == 'coverage_list')
        pharm_grp = next(g for g in cov_sec['groups'] if g['key'] == str(self.grp_pharm.id))
        self.assertEqual(len(pharm_grp['rows']), 5)
        self.assertGreaterEqual(pharm_grp['page_obj'].paginator.count, 13)
        self.assertGreaterEqual(pharm_grp['page_obj'].paginator.num_pages, 3)
        self.assertContains(resp_p1, f"page_coverage_list_{self.grp_pharm.id}=2")

        # Page 2 returns next 5 rows
        resp_p2 = c.get(reverse('report_detail', args=['account-status']), {
            'account_status': 'customer',
            'area': self.cairo.id,
            'per_page': '5',
            f'page_coverage_list_{self.grp_pharm.id}': '2',
        })
        self.assertEqual(resp_p2.status_code, 200)
        cov_sec2 = next(s for s in resp_p2.context['sections'] if s['key'] == 'coverage_list')
        pharm_grp2 = next(g for g in cov_sec2['groups'] if g['key'] == str(self.grp_pharm.id))
        self.assertEqual(pharm_grp2['page_obj'].number, 2)
        self.assertEqual(len(pharm_grp2['rows']), 5)

        # Excel export STILL contains ALL >= 13 pharmacy rows (not sliced to 5!)
        resp_xl = c.get(reverse('report_export', args=['account-status']), {
            'account_status': 'customer',
            'area': self.cairo.id,
            'per_page': '5',
            'export_format': 'excel',
        })
        self.assertEqual(resp_xl.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(resp_xl.content))
        ws = wb['قائمة التغطية']
        all_text = ' '.join(str(cell.value or '') for row in ws.iter_rows() for cell in row)
        self.assertIn('صيدلية ترقيم 00', all_text)
        self.assertIn('صيدلية ترقيم 11', all_text)
