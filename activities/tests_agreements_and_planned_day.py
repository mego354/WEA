from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from activities.models import Agreement, AgreementPositionOption, AgreementType, PlannedVisitDay, PlannedVisitItem, VisitPlan
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from master_data.models import Area, LocationSettings


class AgreementsAndPlannedVisitsDayNameTests(TestCase):
    def setUp(self):
        self.area = Area.objects.create(name="Cairo-AG", code="CAI-AG")
        self.brick = Area.objects.create(name="Nasr-AG", code="NASR-AG", parent=self.area)
        self.admin = User.objects.create_superuser(
            username="admin_ag", email="admin_ag@example.com", password="Password123!"
        )
        self.customer = Contact.objects.create(
            name="Clinic AG",
            is_customer=True,
            status="customer",
            account_type="Clinic",
            area=self.area,
            brick=self.brick,
            created_by=self.admin,
        )
        self.ag_type = AgreementType.objects.create(name="رعاية مؤتمر")
        self.ag_pos = AgreementPositionOption.objects.order_by("order", "id").first()
        self.cat = ProductCategory.objects.create(name="تصنيف اختبار", code="CAT-AG-DAY")
        self.prod = Product.objects.create(
            name="منتج اختبار", sku_code="SKU-AG-DAY", category=self.cat,
            retail_price=Decimal("50.00"), default_purchase_cost=Decimal("25.00"),
        )

    def test_agreements_with_null_creator_renders_list_detail_and_export(self):
        ag = Agreement.objects.create(
            customer=self.customer,
            type=self.ag_type,
            title="اتفاقية مستوردة بدون منشئ",
            amount=Decimal("2500.00"),
            date=timezone.localdate(),
            status="new",
            created_by=None,
        )
        self.client.force_login(self.admin)

        res_list = self.client.get(reverse("agreements_list"))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, "اتفاقية مستوردة بدون منشئ")
        self.assertContains(res_list, "النظام")

        res_detail = self.client.get(reverse("agreement_detail", args=[ag.pk]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, "اتفاقية مستوردة بدون منشئ")
        self.assertContains(res_detail, "النظام")

        res_export = self.client.get(reverse("agreements_export"))
        self.assertEqual(res_export.status_code, 200)

    def test_agreements_full_crud_approval_bulk_status_and_delete(self):
        loc = LocationSettings.get_settings()
        loc.require_manager_approval_for_agreements = True
        loc.save(update_fields=["require_manager_approval_for_agreements"])

        self.client.force_login(self.admin)
        today_str = timezone.localdate().isoformat()

        # 1. Create
        res_create = self.client.post(
            reverse("agreement_create"),
            {
                "customer": self.customer.pk,
                "type": self.ag_type.pk,
                "position": self.ag_pos.pk,
                "title": "اتفاقية اختبار شاملة",
                "amount": "1500.00",
                "date": today_str,
                "product_id[]": [self.prod.pk],
                "product_qty[]": ["5"],
                "description": "تفاصيل الاتفاقية",
            },
        )
        self.assertEqual(res_create.status_code, 302)
        ag = Agreement.objects.get(title="اتفاقية اختبار شاملة")

        # 2. Force to 'new' so edit & approve flows can be verified end-to-end
        ag.status = "new"
        ag.save(update_fields=["status"])

        res_edit = self.client.post(
            reverse("agreement_edit", args=[ag.pk]),
            {
                "customer": self.customer.pk,
                "type": self.ag_type.pk,
                "position": self.ag_pos.pk,
                "title": "اتفاقية اختبار معدلة",
                "amount": "1800.00",
                "date": today_str,
                "product_id[]": [self.prod.pk],
                "product_qty[]": ["8"],
                "description": "تفاصيل محدثة",
            },
        )
        self.assertEqual(res_edit.status_code, 302)
        ag.refresh_from_db()
        self.assertEqual(ag.title, "اتفاقية اختبار معدلة")
        self.assertEqual(ag.amount, Decimal("1800.00"))

        # 3. Approve action
        res_approve = self.client.post(reverse("agreement_action", args=[ag.pk, "approve"]))
        self.assertEqual(res_approve.status_code, 302)
        ag.refresh_from_db()
        self.assertEqual(ag.status, "done")

        # 4. Bulk status change back to 'new'
        res_bulk = self.client.post(
            reverse("agreements_bulk_status"),
            {"status": "new", "selected_ids": [str(ag.pk)]},
        )
        self.assertEqual(res_bulk.status_code, 302)
        ag.refresh_from_db()
        self.assertEqual(ag.status, "new")

        # 5. Delete
        res_del = self.client.post(reverse("agreement_delete", args=[ag.pk]))
        self.assertEqual(res_del.status_code, 302)
        self.assertFalse(Agreement.objects.filter(pk=ag.pk).exists())

    def test_planned_visits_shows_arabic_day_name_beside_plan_id(self):
        today = timezone.localdate()
        plan_day = PlannedVisitDay.objects.create(assignee=self.admin, date=today)
        plan = VisitPlan.objects.create(
            assignee=self.admin,
            created_by=self.admin,
            date=today,
            comment="خطة اختبار",
            approval_status="approved",
        )
        PlannedVisitItem.objects.create(
            plan_day=plan_day,
            plan=plan,
            contact=self.customer,
            order=1,
        )

        self.client.force_login(self.admin)
        res = self.client.get(
            reverse("planned_visits_list"),
            {"date_from": today.isoformat(), "date_to": today.isoformat()},
        )
        self.assertEqual(res.status_code, 200)
        arabic_days = {
            0: "الاثنين",
            1: "الثلاثاء",
            2: "الأربعاء",
            3: "الخميس",
            4: "الجمعة",
            5: "السبت",
            6: "الأحد",
        }
        expected_day_name = arabic_days[today.weekday()]
        html = res.content.decode("utf-8")
        # Plan ID and Arabic day name must appear right next to each other in the plan header
        self.assertIn(plan.plan_id, html)
        idx_plan = html.index(plan.plan_id)
        snippet = html[idx_plan:idx_plan + 500]
        self.assertIn(expected_day_name, snippet)
