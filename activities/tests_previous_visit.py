"""
Automated tests for Feature 1 / Stage 3 — Previous Visit Information During Visit Initiation:
- Shared service `activities.services.get_previous_visit_payload` (Decision D1)
- JSON API `GET /visits/api/previous-visit/`
- All 3 UI entry points: Unplanned (`/visits/create/`), Planned Detail (`/visits/<pk>/`), Agenda (`/agenda/`)
- Outcome badges (`زيارة ناجحة`, `زيارة غير ناجحة`, `مكتملة`), empty Q&A, `suggested_products` resolution
- Status/approval exclusions (`disapproved`, `cancelled`, `planned`, `started`) and `exclude_visit_id`
- RBAC, Rep OWN scope isolation, Manager AREA scope isolation, unauthorized contact non-disclosure
- Malformed parameter safety, XSS escaping in `json_script`, and query-count / N+1 protection
"""

import datetime
import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client, TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope
from activities.models import Visit, VisitTemplate, VisitTemplateQuestion
from activities.services import get_previous_visit_payload
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from master_data.models import Area

User = get_user_model()


class PreviousVisitFeatureTests(TestCase):
    """Comprehensive tests for previous visit retrieval, API, UI entry points, and DataScope."""

    def setUp(self):
        self.cairo_main = Area.objects.create(code="PV-CAI", name="القاهرة", area_type="governorate", parent=None)
        self.nasr_city = Area.objects.create(code="PV-NC", name="مدينة نصر", area_type="subarea", parent=self.cairo_main)
        self.giza_main = Area.objects.create(code="PV-GIZ", name="الجيزة", area_type="governorate", parent=None)
        self.dokki = Area.objects.create(code="PV-DOK", name="الدقي", area_type="subarea", parent=self.giza_main)

        self.super_user = User.objects.create_superuser(
            username="pv_admin@weapharma.com",
            email="pv_admin@weapharma.com",
            password="Password123!",
            first_name="أدمن",
            last_name="الزيارات",
        )

        # Roles with explicit DataScopes
        self.rep_role = Role.objects.create(name="pv_rep_role", display_name="مندوب زيارات", is_rep=True)
        self.mgr_role = Role.objects.create(name="pv_mgr_role", display_name="مدير منطقة", is_area_manager=True)
        self.no_visit_role = Role.objects.create(name="pv_no_visit_role", display_name="بدون صلاحية زيارات", is_rep=False)

        visit_perms = (
            "module:activities",
            "module:contacts",
            "activities:visits/list",
            "activities:visits/view",
            "activities:visits/create",
            "activities:planned/list",
            "activities:agenda/view",
            "contacts:contacts/list",
            "contacts:contacts/view",
        )
        for code in visit_perms:
            perm = Permission.objects.filter(codename=code).first()
            if perm:
                self.rep_role.permissions.add(perm)
                self.mgr_role.permissions.add(perm)

        RoleModuleScope.objects.update_or_create(
            role=self.rep_role,
            module="activities",
            defaults={"view_scope": RoleModuleScope.SCOPE_OWN, "manage_scope": RoleModuleScope.SCOPE_OWN},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role,
            module="contacts",
            defaults={"view_scope": RoleModuleScope.SCOPE_BRICK, "manage_scope": RoleModuleScope.SCOPE_BRICK},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role,
            module="activities",
            defaults={"view_scope": RoleModuleScope.SCOPE_AREA, "manage_scope": RoleModuleScope.SCOPE_AREA},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role,
            module="contacts",
            defaults={"view_scope": RoleModuleScope.SCOPE_AREA, "manage_scope": RoleModuleScope.SCOPE_AREA},
        )

        self.rep_a = User.objects.create_user(
            username="pv_rep_a", password="Password123!", first_name="أحمد", last_name="أول", role=self.rep_role
        )
        self.rep_a.assigned_areas.add(self.nasr_city)

        self.rep_b = User.objects.create_user(
            username="pv_rep_b", password="Password123!", first_name="كريم", last_name="ثاني", role=self.rep_role
        )
        self.rep_b.assigned_areas.add(self.nasr_city)

        self.mgr_giza = User.objects.create_user(
            username="pv_mgr_giza", password="Password123!", first_name="مدير", last_name="الجيزة", role=self.mgr_role
        )
        self.mgr_giza.assigned_areas.add(self.giza_main)

        self.no_visit_user = User.objects.create_user(
            username="pv_no_visit", password="Password123!", first_name="بدون", last_name="صلاحية", role=self.no_visit_role
        )

        # Contacts
        self.contact_cairo = Contact.objects.create(
            serial_num=9301,
            name="د. حسام عيادة مدينة نصر",
            is_customer=True,
            status="customer",
            account_type="Doctor",
            area=self.cairo_main,
            brick=self.nasr_city,
        )
        self.contact_giza = Contact.objects.create(
            serial_num=9302,
            name="د. سارة عيادة الدقي",
            is_customer=True,
            status="customer",
            account_type="Doctor",
            area=self.giza_main,
            brick=self.dokki,
        )
        self.contact_empty = Contact.objects.create(
            serial_num=9303,
            name="صيدلية جديدة بلا زيارات",
            is_customer=True,
            status="customer",
            account_type="Pharmacy",
            area=self.cairo_main,
            brick=self.nasr_city,
        )

        # Products & Visit Template with questions
        self.cat = ProductCategory.objects.create(name="مضادات حيوية")
        self.prod_1 = Product.objects.create(
            name="ويافلوكس 500",
            sku_code="PV-WFLX-500",
            retail_price=Decimal("80.00"),
            default_purchase_cost=Decimal("45.00"),
            category=self.cat,
        )
        self.prod_2 = Product.objects.create(
            name="كالما سيتامول",
            sku_code="PV-CALM-200",
            retail_price=Decimal("40.00"),
            default_purchase_cost=Decimal("20.00"),
            category=self.cat,
        )

        self.template = VisitTemplate.objects.create(
            name="Doctor Call Template",
            display_name_ar="قالب زيارة طبيب",
            active=True,
        )
        self.q_outcome = VisitTemplateQuestion.objects.create(
            template=self.template,
            order=1,
            text_ar="نتيجة الزيارة",
            question_type="single_choice",
            system_key="visit_outcome",
            options=[
                {"value": "successful", "text_ar": "زيارة ناجحة"},
                {"value": "unsuccessful", "text_ar": "زيارة غير ناجحة"},
            ],
        )
        self.q_products = VisitTemplateQuestion.objects.create(
            template=self.template,
            order=2,
            text_ar="المنتجات المقترحة",
            question_type="suggested_products",
        )
        self.q_notes = VisitTemplateQuestion.objects.create(
            template=self.template,
            order=3,
            text_ar="ملخص النقاش مع الطبيب",
            question_type="text",
        )

        self.today = timezone.localdate()
        self.client = Client()

    def _make_visit(
        self,
        *,
        contact,
        owner,
        date_offset_days=0,
        status="finished",
        approval_status="approved",
        outcome_eligibility="counted",
        answers=None,
        approval_notes="",
        is_planned=False,
    ):
        v_date = self.today - datetime.timedelta(days=date_offset_days)
        now_dt = timezone.now() - datetime.timedelta(days=date_offset_days)
        return Visit.objects.create(
            contact=contact,
            owner=owner,
            created_by=owner,
            template=self.template,
            date=v_date,
            status=status,
            approval_status=approval_status,
            outcome_eligibility=outcome_eligibility,
            is_planned=is_planned,
            started_at=now_dt if status in ("started", "finished") else None,
            ended_at=now_dt if status == "finished" else None,
            questionnaire_answers=answers if answers is not None else {},
            approval_notes=approval_notes,
        )

    def test_previous_visit_with_answers_and_suggested_products_resolution(self):
        v_prev = self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=3,
            outcome_eligibility="counted",
            answers={
                str(self.q_outcome.id): "successful",
                str(self.q_products.id): [str(self.prod_1.id), str(self.prod_2.id)],
                str(self.q_notes.id): "الطبيب طلب عينات جديدة <script>alert(1)</script>",
            },
            approval_notes="متابعة ممتازة مع الطبيب",
        )

        payload = get_previous_visit_payload(self.rep_a, self.contact_cairo)
        self.assertTrue(payload["has_previous"])
        v = payload["visit"]
        self.assertEqual(v["id"], v_prev.pk)
        self.assertEqual(v["outcome_label"], "زيارة ناجحة")
        self.assertEqual(v["outcome_tone"], "emerald")
        self.assertEqual(v["template_name"], "قالب زيارة طبيب")
        self.assertEqual(v["answers_count"], 3)
        self.assertIn("متابعة ممتازة", v["notes"])
        self.assertTrue(v["detail_url"].endswith(f"/{v_prev.pk}/"))

        # Verify suggested_products resolved to Arabic product names (not raw numeric IDs)
        prod_q = next(item for item in v["qa_list"] if item["question_type"] == "suggested_products")
        self.assertIn("ويافلوكس 500", prod_q["answer"])
        self.assertIn("كالما سيتامول", prod_q["answer"])

    def test_previous_visit_without_answers_still_returns_overview(self):
        v_empty_qa = self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=2,
            outcome_eligibility="unknown",
            answers={},
        )
        payload = get_previous_visit_payload(self.rep_a, self.contact_cairo)
        self.assertTrue(payload["has_previous"])
        self.assertEqual(payload["visit"]["id"], v_empty_qa.pk)
        self.assertEqual(payload["visit"]["outcome_label"], "مكتملة")
        self.assertEqual(payload["visit"]["outcome_tone"], "slate")
        self.assertEqual(payload["visit"]["answers_count"], 0)
        self.assertEqual(payload["visit"]["qa_list"], [])

    def test_unsuccessful_finished_visit_is_included_with_clear_badge(self):
        v_unsucc = self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=1,
            outcome_eligibility="unsuccessful",
            answers={str(self.q_outcome.id): "unsuccessful", str(self.q_notes.id): "الطبيب لم يكن متواجداً"},
        )
        payload = get_previous_visit_payload(self.rep_a, self.contact_cairo)
        self.assertTrue(payload["has_previous"])
        self.assertEqual(payload["visit"]["id"], v_unsucc.pk)
        self.assertEqual(payload["visit"]["outcome_eligibility"], "unsuccessful")
        self.assertEqual(payload["visit"]["outcome_label"], "زيارة غير ناجحة")
        self.assertEqual(payload["visit"]["outcome_tone"], "rose")

    def test_no_previous_visit_returns_has_previous_false(self):
        payload = get_previous_visit_payload(self.rep_a, self.contact_empty)
        self.assertEqual(payload, {"has_previous": False, "visit": None})

    def test_excludes_disapproved_cancelled_planned_and_started_visits(self):
        # Older eligible visit
        v_eligible = self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=10,
            status="finished",
            approval_status="approved",
            outcome_eligibility="counted",
        )
        # Newer ineligible visits
        self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=1,
            status="finished",
            approval_status="disapproved",
        )
        self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=1,
            status="cancelled",
            approval_status="approved",
        )
        self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=0,
            status="planned",
            approval_status="approved",
            is_planned=True,
        )
        self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=0,
            status="started",
            approval_status="approved",
        )

        payload = get_previous_visit_payload(self.rep_a, self.contact_cairo)
        self.assertTrue(payload["has_previous"])
        self.assertEqual(payload["visit"]["id"], v_eligible.pk)

    def test_exclude_visit_id_skips_current_visit(self):
        v_older = self._make_visit(contact=self.contact_cairo, owner=self.rep_a, date_offset_days=5)
        v_newer = self._make_visit(contact=self.contact_cairo, owner=self.rep_a, date_offset_days=1)

        p_default = get_previous_visit_payload(self.rep_a, self.contact_cairo)
        self.assertEqual(p_default["visit"]["id"], v_newer.pk)

        p_excluded = get_previous_visit_payload(self.rep_a, self.contact_cairo, exclude_visit_id=v_newer.pk)
        self.assertEqual(p_excluded["visit"]["id"], v_older.pk)

    def test_datascope_isolation_rep_own_manager_area_and_non_disclosure(self):
        # Rep B finished a visit for Cairo contact; Rep A did NOT
        v_rep_b = self._make_visit(contact=self.contact_cairo, owner=self.rep_b, date_offset_days=2)
        # SuperAdmin / Giza manager finished visit for Giza contact
        v_giza = self._make_visit(contact=self.contact_giza, owner=self.mgr_giza, date_offset_days=2)

        api_url = reverse("visit_previous_info_api")

        # 1. Rep A (OWN scope) CANNOT see Rep B's visit on same contact
        self.client.force_login(self.rep_a)
        res_a_same = self.client.get(api_url, {"contact_id": str(self.contact_cairo.pk)})
        self.assertEqual(res_a_same.status_code, 200)
        self.assertEqual(res_a_same.json(), {"has_previous": False, "visit": None})

        # 2. Rep A requesting Giza contact (out of brick/area scope) gets identical non-disclosing empty response
        res_a_giza = self.client.get(api_url, {"contact_id": str(self.contact_giza.pk)})
        self.assertEqual(res_a_giza.status_code, 200)
        self.assertEqual(res_a_giza.json(), {"has_previous": False, "visit": None})

        # 3. Giza Manager (AREA scope) sees Giza visit, NEVER sees Cairo visit
        self.client.force_login(self.mgr_giza)
        res_mgr_giza = self.client.get(api_url, {"contact_id": str(self.contact_giza.pk)})
        self.assertEqual(res_mgr_giza.status_code, 200)
        self.assertTrue(res_mgr_giza.json()["has_previous"])
        self.assertEqual(res_mgr_giza.json()["visit"]["id"], v_giza.pk)

        res_mgr_cairo = self.client.get(api_url, {"contact_id": str(self.contact_cairo.pk)})
        self.assertEqual(res_mgr_cairo.status_code, 200)
        self.assertEqual(res_mgr_cairo.json(), {"has_previous": False, "visit": None})

        # 4. SuperAdmin (ALL scope) sees Rep B's Cairo visit
        self.client.force_login(self.super_user)
        res_super = self.client.get(api_url, {"contact_id": str(self.contact_cairo.pk)})
        self.assertEqual(res_super.status_code, 200)
        self.assertTrue(res_super.json()["has_previous"])
        self.assertEqual(res_super.json()["visit"]["id"], v_rep_b.pk)

    def test_api_permission_and_malformed_parameters(self):
        api_url = reverse("visit_previous_info_api")

        # User without visit permissions is blocked (403)
        self.client.force_login(self.no_visit_user)
        self.assertEqual(self.client.get(api_url, {"contact_id": str(self.contact_cairo.pk)}).status_code, 403)

        # Malformed params never produce HTTP 500
        self.client.force_login(self.rep_a)
        for bad_params in (
            {},
            {"contact_id": ""},
            {"contact_id": "abc"},
            {"contact_id": "-1"},
            {"contact_id": "9999999"},
            {"contact_id": str(self.contact_cairo.pk), "exclude_visit_id": "not-an-int"},
        ):
            res = self.client.get(api_url, bad_params)
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.json(), {"has_previous": False, "visit": None})

    def test_three_visit_start_ui_entry_points_and_xss_safe_json_script(self):
        v_prev = self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=3,
            outcome_eligibility="counted",
            answers={str(self.q_notes.id): "ملاحظة اختبار </script><script>alert('xss')</script>"},
        )
        v_planned = self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=0,
            status="planned",
            approval_status="approved",
            is_planned=True,
        )

        self.client.force_login(self.rep_a)

        # 1. Unplanned visit create page
        res_create = self.client.get(reverse("visit_create"))
        self.assertEqual(res_create.status_code, 200)
        self.assertContains(res_create, 'id="unplanned-prev-visit-root"')
        self.assertContains(res_create, 'id="visit-answers-modal"')
        self.assertContains(res_create, "z-[70]")
        self.assertContains(res_create, "openVisitAnswersModalWithData")

        # 2. Planned visit detail page (preloaded server-side into safe json_script)
        res_detail = self.client.get(reverse("visit_detail", args=[v_planned.pk]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, 'id="detail-start-prev-visit-root"')
        self.assertContains(res_detail, 'id="detail-previous-visit-data"')
        self.assertContains(res_detail, 'id="visit-answers-modal"')
        # Verify raw unescaped </script> is NOT injected into HTML
        self.assertNotContains(res_detail, "</script><script>alert('xss')</script>")
        self.assertEqual(res_detail.context["previous_visit_data"]["visit"]["id"], v_prev.pk)

        # 3. Agenda page (async modal loading — zero per-visit previous-visit SQL on initial render)
        with CaptureQueriesContext(connection) as agenda_ctx:
            res_agenda = self.client.get(reverse("agenda"))
        self.assertEqual(res_agenda.status_code, 200)
        self.assertContains(res_agenda, 'id="agenda-start-prev-visit-root"')
        self.assertContains(res_agenda, 'id="visit-answers-modal"')
        self.assertContains(res_agenda, "ERPPreviousVisit.load('agenda-start-prev-visit'")
        self.assertLessEqual(len(agenda_ctx), 25, f"Agenda page query count grew unexpectedly: {len(agenda_ctx)}")

    def test_previous_visit_api_query_count_bounded_no_n_plus_one(self):
        self._make_visit(
            contact=self.contact_cairo,
            owner=self.rep_a,
            date_offset_days=2,
            answers={
                str(self.q_outcome.id): "successful",
                str(self.q_products.id): [str(self.prod_1.id), str(self.prod_2.id)],
                str(self.q_notes.id): "نص اختبار",
            },
        )
        self.client.force_login(self.rep_a)
        api_url = reverse("visit_previous_info_api")
        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get(api_url, {"contact_id": str(self.contact_cairo.pk)})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.json()["has_previous"])
        # Tightly bounded query count (session/user + contact + scope + visit + 2 prefetches + 1 product batch)
        self.assertLessEqual(len(ctx), 15, f"Expected bounded queries without N+1, got {len(ctx)}")
