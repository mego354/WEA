from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from contacts.models import Contact
from master_data.models import AccountTypeReportGroup, Area, CompanyProfile
from master_data.services import SettingsService
from reports.engine import execute_report
from reports.models import ReportDefinition


class ReportsAccountTypeGroupsDefaultAndEmptySelectionTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())
        self.superadmin = User.objects.create_superuser(
            username='sa_rep_grp', password='pw', email='sa_rg@test.com',
            role=Role.objects.get(name=Role.ROLE_SUPERADMIN),
        )
        self.gov = Area.objects.create(code='GOV-RG', name='القاهرة', area_type='governorate')
        self.brick = Area.objects.create(code='BRK-RG', name='المعادي', parent=self.gov, area_type='subarea')

        AccountTypeReportGroup.objects.all().delete()
        self.grp_pharm = AccountTypeReportGroup.objects.create(
            name='الصيدليات', code='pharmacies_t', account_types=['Pharmacy'],
            display_order=1, is_active=True, default_selected=True,
        )
        self.grp_clinics = AccountTypeReportGroup.objects.create(
            name='العيادات', code='clinics_t', account_types=['Clinic'],
            display_order=2, is_active=True, default_selected=False,
        )
        profile, _ = CompanyProfile.objects.get_or_create(id=1)
        profile.unclassified_report_group_default_selected = False
        profile.save()
        SettingsService.clear_cache()

        Contact.objects.create(name='صيدلية 1', is_customer=True, status='customer', account_type='Pharmacy', area=self.gov, brick=self.brick)
        Contact.objects.create(name='عيادة 1', is_customer=True, status='customer', account_type='Clinic', area=self.gov, brick=self.brick)
        Contact.objects.create(name='موزع 1', is_customer=True, status='customer', account_type='Distributor', area=self.gov, brick=self.brick)

        self.report_def = ReportDefinition.objects.get(slug='account-status')

    def test_default_selected_applied_on_initial_load_and_user_can_override(self):
        self.client.force_login(self.superadmin)
        url = reverse('report_detail', args=[self.report_def.slug])

        # Initial load: only Pharmacy group is default_selected=True
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['selected_group_keys'], [str(self.grp_pharm.id)])
        # Original checkbox bar restored with default_selected respected
        self.assertContains(resp, 'toggleRepGroups(')
        self.assertContains(resp, 'rep-grp-cb')

        # User explicitly overrides to select Clinics group (even though default_selected=False)
        resp_override = self.client.get(url, {'groups_selective': '1', 'export_groups': [str(self.grp_clinics.id)]})
        self.assertEqual(resp_override.status_code, 200)
        self.assertEqual(resp_override.context['selected_group_keys'], [str(self.grp_clinics.id)])
        self.assertIn('العيادات', resp_override.context['rf']['filter_summary'])

    def test_explicit_empty_selection_returns_zero_consistently_everywhere(self):
        self.client.force_login(self.superadmin)
        url = reverse('report_detail', args=[self.report_def.slug])

        # groups_selective=1 with 0 export_groups selected -> MUST return 0 everywhere
        resp = self.client.get(url, {'groups_selective': '1'})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['selected_group_keys'], [])
        self.assertTrue(resp.context['rf']['export_groups_empty'])
        self.assertIn('0 محددة', resp.context['rf']['filter_summary'])

        for sec in resp.context['sections']:
            if sec['key'] == 'account_groups':
                self.assertEqual(sec.get('rows', []), [])
            elif sec['key'] == 'coverage_list':
                self.assertEqual(sec.get('groups', []), [])

        # PDF & Excel exports succeed with identical empty filter summary
        pdf_resp = self.client.get(reverse('report_export', args=[self.report_def.slug]), {'groups_selective': '1', 'format': 'pdf'})
        self.assertEqual(pdf_resp.status_code, 200)
        xls_resp = self.client.get(reverse('report_export', args=[self.report_def.slug]), {'groups_selective': '1', 'format': 'excel'})
        self.assertEqual(xls_resp.status_code, 200)

    def test_unclassified_default_toggle_endpoint(self):
        self.client.force_login(self.superadmin)
        resp = self.client.post(
            reverse('report_group_toggle_unclassified_default'),
            {'unclassified_default_selected': '1'},
        )
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(CompanyProfile.objects.get(id=1).unclassified_report_group_default_selected)

    def test_multi_rep_per_agent_statistics_match_single_rep_brick_and_address_portfolios(self):
        from django.test import RequestFactory
        from django.utils import timezone
        from activities.models import Visit
        from contacts.models import ContactAddress
        from reports.visit_analytics import VisitAnalyticsService, resolve_performance_filters

        gov = Area.objects.create(name="Gov-MR", code="GMR1")
        brick1 = Area.objects.create(name="Brick-MR-1", code="BMR1", parent=gov)
        brick2 = Area.objects.create(name="Brick-MR-2", code="BMR2", parent=gov)
        rep_role = Role.objects.filter(name="medical_rep").first() or Role.objects.create(
            name="rep_mr_test", is_super=False, is_active=True
        )
        rep1 = User.objects.create_user(username="rep_mr_1", password="Password123!", role=rep_role, name="Rep One")
        rep1.assigned_areas.add(brick1)
        rep2 = User.objects.create_user(username="rep_mr_2", password="Password123!", role=rep_role, name="Rep Two")
        rep2.assigned_areas.add(brick2)

        # Rep 1 has 2 customers in brick1: one via Contact.brick, one via ContactAddress.brick ONLY
        c1_direct = Contact.objects.create(
            name="C1 Direct", is_customer=True, status="customer", account_type="Pharmacy", area=gov, brick=brick1
        )
        c1_addr_only = Contact.objects.create(
            name="C1 Addr Only", is_customer=True, status="customer", account_type="Pharmacy", area=gov, brick=None
        )
        ContactAddress.objects.create(contact=c1_addr_only, street_address="Addr 1", area=gov, brick=brick1)

        # Rep 2 has 3 customers in brick2
        c2_a = Contact.objects.create(
            name="C2 A", is_customer=True, status="customer", account_type="Pharmacy", area=gov, brick=brick2
        )
        Contact.objects.create(
            name="C2 B", is_customer=True, status="customer", account_type="Pharmacy", area=gov, brick=brick2
        )
        Contact.objects.create(
            name="C2 C", is_customer=True, status="customer", account_type="Pharmacy", area=gov, brick=brick2
        )

        today = timezone.localdate()
        # Rep 1 visits c1_addr_only (completed)
        Visit.objects.create(
            contact=c1_addr_only, owner=rep1, created_by=rep1, date=today,
            status="finished", approval_status="approved", is_planned=False, outcome_eligibility="counted",
        )
        # Rep 2 visits c2_a (completed planned)
        Visit.objects.create(
            contact=c2_a, owner=rep2, created_by=rep2, date=today,
            status="finished", approval_status="approved", is_planned=True, outcome_eligibility="counted",
        )

        factory = RequestFactory()
        req_multi = factory.get("/performance/overview/", {"rep": [str(rep1.id), str(rep2.id)], "period": "this_month"})
        req_multi.user = self.superadmin
        rf_multi = resolve_performance_filters(req_multi)
        per_rep = VisitAnalyticsService.get_per_rep_statistics(self.superadmin, rf_multi)
        self.assertIsNotNone(per_rep)
        rows_by_id = {r["rep_id"]: r for r in per_rep["rows"]}

        # Compare each rep's multi-rep row against their single-rep analytics bundle!
        for rep, exp_elig, exp_vis in [(rep1, 2, 1), (rep2, 3, 1)]:
            req_single = factory.get("/performance/overview/", {"rep": str(rep.id), "period": "this_month"})
            req_single.user = self.superadmin
            rf_single = resolve_performance_filters(req_single)
            single_bundle = VisitAnalyticsService.get_analytics_bundle(self.superadmin, rf_single, include_daily_series=False, include_groups=False)
            acc_sum = single_bundle["accounts_summary"]
            row = rows_by_id[rep.id]
            self.assertEqual(row["eligible_accounts"], exp_elig)
            self.assertEqual(row["visited_accounts"], exp_vis)
            self.assertEqual(row["unvisited_accounts"], exp_elig - exp_vis)
            self.assertEqual(row["eligible_accounts"], acc_sum["eligible_accounts"])
            self.assertEqual(row["visited_accounts"], acc_sum["visited_accounts"])
            self.assertEqual(row["unvisited_accounts"], acc_sum["unvisited_accounts"])
            self.assertEqual(row["coverage_pct"], acc_sum["coverage_pct"])
            self.assertEqual(row["completed_visits"], single_bundle["total_completed_visits"])
            self.assertEqual(row["planned_visits"], single_bundle["planned_total"])
            self.assertEqual(row["plan_adherence_pct"], single_bundle["plan_completion_pct"])
