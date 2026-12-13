import io
import openpyxl
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from activities.models import Visit, VisitTemplate
from contacts.models import Contact
from master_data.models import Area

User = get_user_model()


class VisitsListOrderingTests(TestCase):
    """Comprehensive tests for canonical Visits List & Export Ordering:
    1. date DESC
    2. Bucket 0 (ended_at present, including ended-only edge case): ended_at DESC, started_at DESC NULLS LAST, id DESC
    3. Bucket 1 (started_at present, ended_at NULL): started_at DESC, id DESC
    4. Bucket 2 (both timestamps NULL): id DESC
    """

    def setUp(self):
        self.user = User.objects.create_superuser(
            username='sa_order@wea.com', email='sa_order@wea.com', password='Password123!'
        )
        self.gov = Area.objects.create(code='GOV-ORD-1', name='القاهرة ترتيب', area_type='governorate')
        self.contact = Contact.objects.create(
            name='صيدلية الترتيب', is_customer=True, status='customer', area=self.gov
        )
        self.tpl = VisitTemplate.objects.create(name='Order Tpl', display_name_ar='قالب ترتيب', active=True)

        self.d_today = timezone.localdate()
        self.d_yesterday = self.d_today - timedelta(days=1)

        base_today = timezone.make_aware(datetime.combine(self.d_today, datetime.min.time()))
        base_yest = timezone.make_aware(datetime.combine(self.d_yesterday, datetime.min.time()))

        # Bucket 0: ended_at present (including equal ended_at broken by started_at DESC, equal both broken by id DESC, and ended-only)
        self.v_today_b0_latest = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='finished', approval_status='approved',
            started_at=base_today + timedelta(hours=14),
            ended_at=base_today + timedelta(hours=15),
        )
        self.v_today_b0_eq_end_early_start = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='finished', approval_status='approved',
            started_at=base_today + timedelta(hours=9),
            ended_at=base_today + timedelta(hours=12),
        )
        self.v_today_b0_eq_end_late_start_id1 = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='finished', approval_status='approved',
            started_at=base_today + timedelta(hours=11),
            ended_at=base_today + timedelta(hours=12),
        )
        self.v_today_b0_eq_end_late_start_id2 = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='finished', approval_status='approved',
            started_at=base_today + timedelta(hours=11),
            ended_at=base_today + timedelta(hours=12),
        )
        # Historical edge case: ended_at present, started_at NULL -> Bucket 0 (after equal ended_at with started_at)
        self.v_today_b0_ended_only = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='finished', approval_status='approved',
            started_at=None,
            ended_at=base_today + timedelta(hours=12),
        )

        # Bucket 1: started_at present, ended_at NULL
        self.v_today_b1_start_only = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='started', approval_status='approved',
            started_at=base_today + timedelta(hours=16),
            ended_at=None,
        )

        # Bucket 2: neither started_at nor ended_at (planned visits -> id DESC)
        self.v_today_b2_none_id1 = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='planned', approval_status='approved',
            started_at=None, ended_at=None,
        )
        self.v_today_b2_none_id2 = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_today,
            status='planned', approval_status='approved',
            started_at=None, ended_at=None,
        )

        # Previous date (even with later clock time, must appear after ALL today visits)
        self.v_yesterday_late = Visit.objects.create(
            contact=self.contact, template=self.tpl, owner=self.user, date=self.d_yesterday,
            status='finished', approval_status='approved',
            started_at=base_yest + timedelta(hours=20),
            ended_at=base_yest + timedelta(hours=22),
        )

        self.expected_full_order = [
            self.v_today_b0_latest.pk,
            self.v_today_b0_eq_end_late_start_id2.pk,
            self.v_today_b0_eq_end_late_start_id1.pk,
            self.v_today_b0_eq_end_early_start.pk,
            self.v_today_b0_ended_only.pk,
            self.v_today_b1_start_only.pk,
            self.v_today_b2_none_id2.pk,
            self.v_today_b2_none_id1.pk,
            self.v_yesterday_late.pk,
        ]

    def test_visits_list_full_bucket_ordering_including_planned_nulls(self):
        client = Client()
        client.force_login(self.user)
        # Use show_other_statuses=yes so planned/cancelled visits (Bucket 2) are included
        res = client.get(reverse('visits_list') + '?show_other_statuses=yes&per_page=50')
        self.assertEqual(res.status_code, 200)
        ordered_ids = [v.pk for v in res.context['visits']]
        self.assertEqual(ordered_ids, self.expected_full_order)

    def test_visits_list_pagination_preserves_strict_ordering(self):
        client = Client()
        client.force_login(self.user)
        # Paginate with per_page=4 across 3 pages -> concatenated order must match full order exactly
        collected = []
        for page_num in (1, 2, 3):
            res = client.get(reverse('visits_list') + f'?show_other_statuses=yes&per_page=4&page={page_num}')
            self.assertEqual(res.status_code, 200)
            collected.extend(v.pk for v in res.context['visits'])
        self.assertEqual(collected, self.expected_full_order)

    def test_visits_list_filter_preserves_ordering(self):
        client = Client()
        client.force_login(self.user)
        res = client.get(reverse('visits_list') + '?show_other_statuses=yes&status=finished')
        self.assertEqual(res.status_code, 200)
        ordered_ids = [v.pk for v in res.context['visits']]
        self.assertEqual(
            ordered_ids,
            [
                self.v_today_b0_latest.pk,
                self.v_today_b0_eq_end_late_start_id2.pk,
                self.v_today_b0_eq_end_late_start_id1.pk,
                self.v_today_b0_eq_end_early_start.pk,
                self.v_today_b0_ended_only.pk,
                self.v_yesterday_late.pk,
            ],
        )

    def test_visits_export_matches_list_ordering(self):
        client = Client()
        client.force_login(self.user)
        res = client.get(reverse('visits_export') + '?show_other_statuses=yes')
        self.assertEqual(res.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(res.content))
        ws = wb.active
        serial_cells = []
        for row in ws.iter_rows(values_only=True):
            if row and isinstance(row[0], str) and row[0].startswith('#'):
                serial_cells.append(row[0])
        expected_serials = [
            f'#{Visit.objects.get(pk=pk).serial_num}' for pk in self.expected_full_order
        ]
        self.assertEqual(serial_cells, expected_serials)


class VisitsApprovalStatCardsFilterTests(TestCase):
    """Tests for clickable Pending ('قيد الاعتماد') and Approved ('معتمدة') stat cards on /visits/,
    query preservation, pagination reset, inline reset button, export parity, and DataScope."""

    def setUp(self):
        from io import StringIO
        from django.core.management import call_command
        from accounts.models import Role, RoleModuleScope

        call_command('setup_permissions', no_audit=True, stdout=StringIO())

        self.cairo = Area.objects.create(code='GOV-VST-C', name='القاهرة زيارات', area_type='governorate')
        self.nasr = Area.objects.create(code='BRK-VST-N', name='نصر زيارات', parent=self.cairo, area_type='subarea')
        self.giza = Area.objects.create(code='GOV-VST-G', name='الجيزة زيارات', area_type='governorate')
        self.dokki = Area.objects.create(code='BRK-VST-D', name='دقي زيارات', parent=self.giza, area_type='subarea')

        self.superadmin = User.objects.create_superuser(
            username='sa_vstat@wea.com', email='sa_vstat@wea.com', password='Password123!'
        )
        mgr_role = Role.objects.get(name=Role.ROLE_MANAGER)
        rep_role = Role.objects.get(name=Role.ROLE_REP)
        RoleModuleScope.objects.update_or_create(
            role=mgr_role, module='activities', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )
        RoleModuleScope.objects.update_or_create(
            role=rep_role, module='activities', defaults={'view_scope': 'own', 'manage_scope': 'own'}
        )

        self.mgr_cairo = User.objects.create_user(
            username='mgr_vstat@wea.com', email='mgr_vstat@wea.com', password='Password123!', role=mgr_role
        )
        self.mgr_cairo.assigned_areas.add(self.cairo)

        self.rep_cairo = User.objects.create_user(
            username='rep_vstat@wea.com', email='rep_vstat@wea.com', password='Password123!', role=rep_role
        )
        self.rep_cairo.assigned_areas.add(self.nasr)

        self.rep_giza = User.objects.create_user(
            username='rep_giza_vstat@wea.com', email='rep_giza_vstat@wea.com', password='Password123!', role=rep_role
        )
        self.rep_giza.assigned_areas.add(self.dokki)

        self.c_cairo = Contact.objects.create(
            name='صيدلية النصر المميزة', is_customer=True, status='customer', area=self.cairo, brick=self.nasr
        )
        self.c_giza = Contact.objects.create(
            name='صيدلية الدقي المميزة', is_customer=True, status='customer', area=self.giza, brick=self.dokki
        )
        self.tpl = VisitTemplate.objects.create(name='Stat Tpl', display_name_ar='قالب إحصائيات', active=True)
        today = timezone.localdate()

        self.v_cairo_pending = Visit.objects.create(
            contact=self.c_cairo, template=self.tpl, owner=self.rep_cairo, date=today,
            status='finished', approval_status='pending', is_planned=True,
        )
        self.v_cairo_approved = Visit.objects.create(
            contact=self.c_cairo, template=self.tpl, owner=self.rep_cairo, date=today,
            status='finished', approval_status='approved', is_planned=False,
        )
        self.v_giza_pending = Visit.objects.create(
            contact=self.c_giza, template=self.tpl, owner=self.rep_giza, date=today,
            status='finished', approval_status='pending', is_planned=True,
        )
        self.v_giza_approved = Visit.objects.create(
            contact=self.c_giza, template=self.tpl, owner=self.rep_giza, date=today,
            status='finished', approval_status='approved', is_planned=False,
        )

    def test_stat_cards_render_clickable_links_preserving_filters_and_resetting_page(self):
        client = Client()
        client.force_login(self.superadmin)
        res = client.get(reverse('visits_list') + '?search=صيدلية&plan_type=planned&page=2&per_page=10')
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertIn('approval_status=pending', html)
        self.assertIn('approval_status=approved', html)
        self.assertIn('page=1', html)
        self.assertIn('plan_type=planned', html)
        self.assertIn('per_page=10', html)

    def test_pending_and_approved_filters_ui_chips_inline_reset_pagination_and_export(self):
        client = Client()
        client.force_login(self.superadmin)

        # 1. Pending filter
        res_p = client.get(reverse('visits_list') + '?approval_status=pending&page=1')
        self.assertEqual(res_p.status_code, 200)
        self.assertEqual(res_p.context['selected_approval_statuses'], ['pending'])
        p_ids = {v.pk for v in res_p.context['visits']}
        self.assertEqual(p_ids, {self.v_cairo_pending.pk, self.v_giza_pending.pk})
        self.assertContains(res_p, 'حالة الاعتماد')
        self.assertContains(res_p, 'قيد الاعتماد')
        self.assertContains(res_p, f'href="{reverse("visits_list")}"')

        # 2. Approved filter
        res_a = client.get(reverse('visits_list') + '?approval_status=approved&page=1')
        self.assertEqual(res_a.status_code, 200)
        self.assertEqual(res_a.context['selected_approval_statuses'], ['approved'])
        a_ids = {v.pk for v in res_a.context['visits']}
        self.assertEqual(a_ids, {self.v_cairo_approved.pk, self.v_giza_approved.pk})

        # 3. Pagination preserves approval_status
        res_pg = client.get(reverse('visits_list') + '?approval_status=pending&per_page=1&page=1')
        self.assertEqual(res_pg.status_code, 200)
        self.assertContains(res_pg, 'approval_status=pending')
        self.assertContains(res_pg, 'page=2')

        # 4. Clearing filter restores all 4 visits
        res_clear = client.get(reverse('visits_list'))
        self.assertEqual(res_clear.status_code, 200)
        self.assertEqual(res_clear.context['total_count'], 4)

        # 5. Excel export respects approval_status=pending
        res_exp = client.get(reverse('visits_export') + '?approval_status=pending')
        self.assertEqual(res_exp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(res_exp.content))
        ws = wb.active
        exported_serials = {
            row[0] for row in ws.iter_rows(values_only=True)
            if row and isinstance(row[0], str) and row[0].startswith('#')
        }
        self.assertEqual(
            exported_serials,
            {f'#{self.v_cairo_pending.serial_num}', f'#{self.v_giza_pending.serial_num}'},
        )

    def test_pending_and_approved_counts_and_results_respect_datascope(self):
        client = Client()

        # OWN scope (Cairo Rep): sees only own 1 pending + 1 approved
        client.force_login(self.rep_cairo)
        res_rep = client.get(reverse('visits_list') + '?approval_status=pending')
        self.assertEqual(res_rep.status_code, 200)
        self.assertEqual(res_rep.context['pending_count'], 1)
        self.assertEqual([v.pk for v in res_rep.context['visits']], [self.v_cairo_pending.pk])

        # AREA scope (Cairo Manager): sees Cairo visits only (never Giza)
        client.force_login(self.mgr_cairo)
        res_mgr = client.get(reverse('visits_list') + '?approval_status=pending')
        self.assertEqual(res_mgr.status_code, 200)
        self.assertEqual(res_mgr.context['pending_count'], 1)
        self.assertEqual([v.pk for v in res_mgr.context['visits']], [self.v_cairo_pending.pk])

        # ALL scope (SuperAdmin): sees both Cairo + Giza pending visits
        client.force_login(self.superadmin)
        res_sa = client.get(reverse('visits_list') + '?approval_status=pending')
        self.assertEqual(res_sa.status_code, 200)
        self.assertEqual(res_sa.context['pending_count'], 2)
        self.assertEqual({v.pk for v in res_sa.context['visits']}, {self.v_cairo_pending.pk, self.v_giza_pending.pk})
