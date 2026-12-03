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
