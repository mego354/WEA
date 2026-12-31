"""
Automated tests for Collection Statement PDFs (Stage 2 / Feature 2):
- Single collection PDF (`GET /sales/collections/<pk>/pdf/`) in simplified & detailed formats
- Filtered collections list PDF (`GET /sales/collections/pdf/`) in simplified & detailed formats
- RBAC (`sales:collections/pdf`), Role Settings integration, migration idempotency
- DataScope isolation (Rep OWN, Manager AREA, SuperAdmin ALL), IDOR & tampered filter protection
- Linked SalesOrder scope check, attachment URL protection, opt-in customer balance protection
- Audit logging (`PDF_GENERATED`), query efficiency (no N+1), and embedded Arabic TTF rendering
"""

import datetime
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounts.permission_registry import ERP_PERMISSIONS_CATALOG, get_all_registered_permissions
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import Area, ERPAttachment
from master_data.pdf_service import build_collections_list_pdf_payload, generate_collection_pdf
from sales.models import Collection, CustomerAccount, SalesOrder, SalesOrderItem
from treasury.models import Vault

User = get_user_model()


def _capture_story_text(fn, *args, **kwargs):
    """Run a ReportLab generator while also capturing all Paragraph/Table string content."""
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Table

    texts = []
    orig_build = SimpleDocTemplate.build

    def _extract_flowables(items):
        for item in items:
            if isinstance(item, Paragraph):
                texts.append(item.text or "")
            elif isinstance(item, Table):
                for row in getattr(item, "_cellvalues", []) or []:
                    for cell in row:
                        if isinstance(cell, str):
                            texts.append(cell)
                        elif isinstance(cell, Paragraph):
                            texts.append(cell.text or "")
                        elif isinstance(cell, (list, tuple)):
                            _extract_flowables(cell)
            elif hasattr(item, "_content"):
                _extract_flowables(item._content)

    def _spy_build(self, flowables, *b_args, **b_kwargs):
        _extract_flowables(flowables)
        return orig_build(self, flowables, *b_args, **b_kwargs)

    with patch.object(SimpleDocTemplate, "build", _spy_build):
        result = fn(*args, **kwargs)
    return result, "\n".join(texts)


class CollectionStatementPDFTests(TestCase):
    """Comprehensive verification of single and filtered-list Collection Statement PDFs."""

    def setUp(self):
        self.cairo_main = Area.objects.create(code="COL-CAI", name="القاهرة", area_type="governorate", parent=None)
        self.nasr_city = Area.objects.create(code="COL-NC", name="مدينة نصر", area_type="subarea", parent=self.cairo_main)
        self.giza_main = Area.objects.create(code="COL-GIZ", name="الجيزة", area_type="governorate", parent=None)
        self.dokki = Area.objects.create(code="COL-DOK", name="الدقي", area_type="subarea", parent=self.giza_main)

        self.super_user = User.objects.create_superuser(
            username="col_pdf_admin@weapharma.com",
            email="col_pdf_admin@weapharma.com",
            password="Password123!",
            first_name="أدمن",
            last_name="التحصيلات",
        )

        # Role with sales:collections/pdf + OWN scope (Rep)
        self.rep_role = Role.objects.create(name="col_pdf_rep", display_name="مندوب تحصيل PDF", is_rep=True)
        # Role with sales:collections/pdf + AREA scope (Manager)
        self.mgr_role = Role.objects.create(name="col_pdf_mgr", display_name="مدير منطقة PDF", is_area_manager=True)
        # Role WITHOUT sales:collections/pdf
        self.no_pdf_role = Role.objects.create(name="col_no_pdf_role", display_name="بدون صلاحية PDF", is_rep=False)

        for code in ("module:sales", "sales:collections/list", "sales:collections/view", "sales:collections/pdf"):
            perm = Permission.objects.filter(codename=code).first()
            if perm:
                self.rep_role.permissions.add(perm)
                self.mgr_role.permissions.add(perm)
        for code in ("module:sales", "sales:collections/list", "sales:collections/view"):
            perm = Permission.objects.filter(codename=code).first()
            if perm:
                self.no_pdf_role.permissions.add(perm)

        # Configure explicit DataScopes
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role,
            module="sales",
            defaults={"view_scope": RoleModuleScope.SCOPE_OWN, "manage_scope": RoleModuleScope.SCOPE_OWN},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role,
            module="sales",
            defaults={"view_scope": RoleModuleScope.SCOPE_AREA, "manage_scope": RoleModuleScope.SCOPE_AREA},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.no_pdf_role,
            module="sales",
            defaults={"view_scope": RoleModuleScope.SCOPE_ALL, "manage_scope": RoleModuleScope.SCOPE_ALL},
        )

        self.rep_a = User.objects.create_user(
            username="col_rep_a", password="Password123!", first_name="أحمد", last_name="مندوب", role=self.rep_role
        )
        self.rep_a.assigned_areas.add(self.nasr_city)

        self.rep_b = User.objects.create_user(
            username="col_rep_b", password="Password123!", first_name="محمود", last_name="مندوب", role=self.rep_role
        )
        self.rep_b.assigned_areas.add(self.nasr_city)

        self.mgr_giza = User.objects.create_user(
            username="col_mgr_giza", password="Password123!", first_name="مدير", last_name="الجيزة", role=self.mgr_role
        )
        self.mgr_giza.assigned_areas.add(self.giza_main)

        self.no_pdf_user = User.objects.create_user(
            username="col_no_pdf_user", password="Password123!", first_name="مستخدم", last_name="محدود", role=self.no_pdf_role
        )

        # Master data & customers
        self.customer_cairo = Contact.objects.create(
            serial_num=9101,
            name="صيدلية النور بالقاهرة",
            is_customer=True,
            status="customer",
            phone="01001112233",
            area=self.cairo_main,
            brick=self.nasr_city,
        )
        self.customer_giza = Contact.objects.create(
            serial_num=9102,
            name="صيدلية الدقي بالجيزة",
            is_customer=True,
            status="customer",
            phone="01009998877",
            area=self.giza_main,
            brick=self.dokki,
        )
        self.acct_cairo, _ = CustomerAccount.objects.get_or_create(customer=self.customer_cairo)
        self.acct_cairo.current_balance = Decimal("15750.00")
        self.acct_cairo.overdue_balance = Decimal("3200.00")
        self.acct_cairo.save()

        self.wh = Warehouse.objects.create(name="مخزن القاهرة للتحصيل", code="WH-COL-PDF", area=self.cairo_main)
        self.vault_cash = Vault.objects.create(name="خزنة النقدية الرئيسية", vault_type="cash", area=self.cairo_main)
        self.vault_bank = Vault.objects.create(name="حساب البنك التجاري", vault_type="bank", area=self.giza_main)

        self.cat = ProductCategory.objects.create(name="أدوية عامة")
        self.product = Product.objects.create(
            name="أموكسيسيلين 500 مجم",
            sku_code="AMOX-COL-500",
            retail_price=Decimal("100.00"),
            default_purchase_cost=Decimal("60.00"),
            category=self.cat,
        )

        # Sales order linked to Cairo customer
        self.order_cairo = SalesOrder.objects.create(
            customer=self.customer_cairo,
            source_warehouse=self.wh,
            status="delivered",
            grand_total=Decimal("5000.00"),
            subtotal=Decimal("5000.00"),
            created_by=self.rep_a,
        )
        SalesOrderItem.objects.create(
            order=self.order_cairo,
            product=self.product,
            quantity=Decimal("50.00"),
            unit_price=Decimal("100.00"),
        )

        today = timezone.localdate()
        # Collection 1: Linked to order, active, owned by rep_a (Cairo)
        self.col_linked = Collection.objects.create(
            customer=self.customer_cairo,
            sales_order=self.order_cairo,
            vault=self.vault_cash,
            amount=Decimal("2000.00"),
            payment_method="cash",
            collection_date=today,
            due_date=today + datetime.timedelta(days=15),
            notes="دفعة أولى من الفاتورة",
            created_by=self.rep_a,
        )
        # Collection 2: Sibling collection on same order, active, owned by rep_a
        self.col_sibling = Collection.objects.create(
            customer=self.customer_cairo,
            sales_order=self.order_cairo,
            vault=self.vault_cash,
            amount=Decimal("1000.00"),
            payment_method="bank_transfer",
            collection_date=today,
            notes="دفعة ثانية تحويل بنكي",
            created_by=self.rep_a,
        )
        # Collection 3: Standalone reversed collection owned by rep_b (Cairo)
        self.col_reversed = Collection.objects.create(
            customer=self.customer_cairo,
            sales_order=None,
            vault=self.vault_cash,
            amount=Decimal("750.00"),
            payment_method="cheque",
            collection_date=today - datetime.timedelta(days=5),
            is_reversed=True,
            reversal_reason="شيك مرتجع من البنك",
            reversed_by=self.super_user,
            reversed_at=timezone.now(),
            created_by=self.rep_b,
        )
        # Collection 4: Giza collection owned by mgr_giza
        self.col_giza = Collection.objects.create(
            customer=self.customer_giza,
            sales_order=None,
            vault=self.vault_bank,
            amount=Decimal("4500.00"),
            payment_method="instapay",
            collection_date=today - datetime.timedelta(days=2),
            notes="تحصيل فرع الجيزة",
            created_by=self.mgr_giza,
        )

        # Attach a file record to col_linked to verify filename-only rendering (no private URL leak)
        col_ct = ContentType.objects.get_for_model(Collection)
        self.attachment = ERPAttachment.objects.create(
            content_type=col_ct,
            object_id=self.col_linked.pk,
            file="attachments/private-secret-r2-token-999/receipt_scan.pdf",
            original_filename="receipt_scan_001.pdf",
            file_size_bytes=4096,
            uploaded_by=self.rep_a,
        )

        self.client = Client()

    def test_permission_registered_in_catalog_and_migration_idempotent(self):
        all_perms = [p["codename"] for p in get_all_registered_permissions()]
        self.assertIn("sales:collections/pdf", all_perms)
        collections_actions = [
            code for code, _label, _cat in ERP_PERMISSIONS_CATALOG["sales"]["pages"]["collections"]["actions"]
        ]
        self.assertIn("sales:collections/pdf", collections_actions)

        # Verify migration function is idempotent when invoked again
        from django.apps import apps
        import importlib

        mig = importlib.import_module("accounts.migrations.0029_add_collections_pdf_permission")
        mig.add_collections_pdf_permission_forward(apps, None)
        self.assertTrue(Permission.objects.filter(codename="sales:collections/pdf").exists())

    def test_single_collection_pdf_simple_and_detailed_inline_and_download(self):
        self.client.force_login(self.super_user)
        url = reverse("collection_pdf", args=[self.col_linked.pk])

        # Simplified inline preview
        res_simple = self.client.get(url, {"format": "simple"})
        self.assertEqual(res_simple.status_code, 200)
        self.assertEqual(res_simple["Content-Type"], "application/pdf")
        self.assertTrue(res_simple.content.startswith(b"%PDF-"))
        self.assertIn("inline;", res_simple["Content-Disposition"])
        self.assertIn(f"collection_{self.col_linked.serial_num}_simple.pdf", res_simple["Content-Disposition"])
        # Embedded TrueType Arabic font verification
        self.assertIn(b"DejaVuSans", res_simple.content)

        # Detailed direct download with signatures + story text capture
        res_detailed, story_text = _capture_story_text(
            self.client.get,
            url,
            {"format": "detailed", "download": "1", "include_signatures": "1"},
        )
        self.assertEqual(res_detailed.status_code, 200)
        self.assertEqual(res_detailed["Content-Type"], "application/pdf")
        self.assertTrue(res_detailed.content.startswith(b"%PDF-"))
        self.assertIn("attachment;", res_detailed["Content-Disposition"])
        self.assertIn(f"collection_{self.col_linked.serial_num}_detailed.pdf", res_detailed["Content-Disposition"])
        # Detailed should be richer/larger than simple (includes order items, sibling payments, attachments, signatures)
        self.assertGreater(len(res_detailed.content), len(res_simple.content))

        # Private file path/URL must NEVER leak into PDF story/stream, while filename is allowed
        self.assertNotIn("private-secret-r2-token-999", story_text)
        self.assertIn("receipt_scan_001.pdf", story_text)

        # Audit log recorded
        audit = SecurityAuditLog.objects.filter(
            actor=self.super_user, action_type="PDF_GENERATED", record_id=str(self.col_linked.pk)
        )
        self.assertEqual(audit.count(), 2)

    def test_single_collection_standalone_and_reversed(self):
        self.client.force_login(self.super_user)
        url = reverse("collection_pdf", args=[self.col_reversed.pk])
        res = self.client.get(url, {"format": "detailed"})
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.content.startswith(b"%PDF-"))

    def test_customer_balance_strictly_opt_in_and_permission_gated(self):
        # Rep A has sales:collections/pdf but does NOT have sales:customers/accounting
        (pdf_default, _), txt_default = _capture_story_text(
            generate_collection_pdf,
            self.col_linked,
            fmt="detailed",
            options={"include_customer_balance": False},
            user=self.rep_a,
        )
        (pdf_unauth_optin, _), txt_unauth = _capture_story_text(
            generate_collection_pdf,
            self.col_linked,
            fmt="detailed",
            options={"include_customer_balance": True},
            user=self.rep_a,
        )
        self.assertTrue(pdf_default.startswith(b"%PDF-"))
        self.assertTrue(pdf_unauth_optin.startswith(b"%PDF-"))
        # Without accounting permission, requesting include_customer_balance must NOT expose the 15,750.00 balance
        self.assertNotIn("15,750.00", txt_default)
        self.assertNotIn("15,750.00", txt_unauth)

        # SuperAdmin with explicit opt-in gets the overall customer balance section
        (pdf_auth_optin, _), txt_auth = _capture_story_text(
            generate_collection_pdf,
            self.col_linked,
            fmt="detailed",
            options={"include_customer_balance": True},
            user=self.super_user,
        )
        self.assertTrue(pdf_auth_optin.startswith(b"%PDF-"))
        self.assertIn("15,750.00", txt_auth)

    def test_linked_sales_order_respects_separate_object_access_check(self):
        """If can_user_access_object denies access to the linked SalesOrder, its line items must be omitted."""
        with patch("accounts.permissions.can_user_access_object", return_value=False):
            (pdf_restricted, _), txt_restricted = _capture_story_text(
                generate_collection_pdf, self.col_linked, fmt="detailed", user=self.rep_a
            )
        self.assertTrue(pdf_restricted.startswith(b"%PDF-"))
        self.assertNotIn("AMOX-COL-500", txt_restricted)

    def test_filtered_list_pdf_simple_detailed_totals_and_filters(self):
        self.client.force_login(self.super_user)
        url = reverse("collections_list_pdf")

        # 1. All collections — verify active total excludes reversed (2000 + 1000 + 4500 = 7500, NOT 8250)
        qs_all = Collection.objects.all()
        payload_simple = build_collections_list_pdf_payload(qs_all, {"active_filters": []}, fmt="simple", user=self.super_user)
        kpi_cards = payload_simple["sections"][0]["cards"]
        self.assertEqual(kpi_cards[0]["value"], 3)  # active_count
        self.assertEqual(kpi_cards[1]["value"], Decimal("7500.00"))  # active_amount excludes 750 reversed
        self.assertEqual(kpi_cards[3]["value"], 1)  # reversed_count
        self.assertEqual(len(payload_simple["sections"]), 2)  # KPI + Table only in simple mode

        # 2. Detailed mode adds Vault x Payment Method breakdown section
        payload_detailed = build_collections_list_pdf_payload(qs_all, {"active_filters": []}, fmt="detailed", user=self.super_user)
        self.assertEqual(len(payload_detailed["sections"]), 3)
        bd_rows = payload_detailed["sections"][2]["rows"]
        self.assertEqual(sum(r["total"] for r in bd_rows), Decimal("7500.00"))

        # 3. HTTP endpoint simple (portrait) & detailed (landscape) with filter preservation
        res_simple = self.client.get(url, {"format": "simple", "vault": str(self.vault_cash.pk)})
        self.assertEqual(res_simple.status_code, 200)
        self.assertEqual(res_simple["Content-Type"], "application/pdf")
        self.assertTrue(res_simple.content.startswith(b"%PDF-"))
        self.assertIn(b"DejaVuSans", res_simple.content)

        res_detailed = self.client.get(
            url,
            {
                "format": "detailed",
                "download": "1",
                "customer": str(self.customer_cairo.pk),
                "payment_method": "cash",
                "main_area": str(self.cairo_main.pk),
                "brick": str(self.nasr_city.pk),
                "search": "دفعة",
            },
        )
        self.assertEqual(res_detailed.status_code, 200)
        self.assertIn("attachment;", res_detailed["Content-Disposition"])
        self.assertTrue(res_detailed.content.startswith(b"%PDF-"))
        # Landscape A4 MediaBox has width > height (841.89 x 595.28)
        self.assertIn(b"841.889", res_detailed.content)

        # 4. Empty filtered result returns valid PDF cleanly
        res_empty = self.client.get(url, {"format": "simple", "search": "NON_EXISTENT_COLLECTION_XYZ_999"})
        self.assertEqual(res_empty.status_code, 200)
        self.assertTrue(res_empty.content.startswith(b"%PDF-"))

        # Audit log written for list PDF
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                actor=self.super_user, action_type="PDF_GENERATED", record_name="collections_list"
            ).exists()
        )

    def test_permission_enforcement_blocks_user_without_collections_pdf(self):
        self.client.force_login(self.no_pdf_user)
        res_single = self.client.get(reverse("collection_pdf", args=[self.col_linked.pk]))
        res_list = self.client.get(reverse("collections_list_pdf"))
        self.assertEqual(res_single.status_code, 403)
        self.assertEqual(res_list.status_code, 403)

        # UI controls hidden on collections_list for user without sales:collections/pdf
        res_page = self.client.get(reverse("collections_list"))
        self.assertEqual(res_page.status_code, 200)
        self.assertNotContains(res_page, 'onclick="openCollectionPdfModal(')

    def test_ui_controls_visible_for_authorized_user(self):
        self.client.force_login(self.super_user)
        res_page = self.client.get(reverse("collections_list"))
        self.assertEqual(res_page.status_code, 200)
        self.assertContains(res_page, "openCollectionPdfModal(")
        self.assertContains(res_page, 'id="collectionPdfModal"')
        self.assertContains(res_page, reverse("collections_list_pdf"))
        self.assertContains(res_page, reverse("collection_pdf", args=[self.col_linked.pk]))

    def test_datascope_isolation_and_idor_protection(self):
        # 1. Rep A (OWN scope) can export own collection, CANNOT access Rep B's or Giza's collection
        self.client.force_login(self.rep_a)
        self.assertEqual(self.client.get(reverse("collection_pdf", args=[self.col_linked.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("collection_pdf", args=[self.col_reversed.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("collection_pdf", args=[self.col_giza.pk])).status_code, 404)

        # 2. Tampered filter IDs fail closed (Rep A requesting Giza customer gets 0 rows, not Giza data)
        res_tampered, txt_tampered = _capture_story_text(
            self.client.get,
            reverse("collections_list_pdf"),
            {"format": "simple", "customer": str(self.customer_giza.pk)},
        )
        self.assertEqual(res_tampered.status_code, 200)
        self.assertNotIn("4,500.00", txt_tampered)

        # 3. Giza Manager (AREA scope) can export Giza collection, CANNOT access Cairo collection
        self.client.force_login(self.mgr_giza)
        self.assertEqual(self.client.get(reverse("collection_pdf", args=[self.col_giza.pk])).status_code, 200)
        self.assertEqual(self.client.get(reverse("collection_pdf", args=[self.col_linked.pk])).status_code, 404)
        self.assertEqual(self.client.get(reverse("collection_pdf", args=[self.col_reversed.pk])).status_code, 404)

    def test_list_pdf_query_count_bounded_no_n_plus_one(self):
        """Adding many collections must NOT cause N+1 SQL queries in collections_list_pdf."""
        today = timezone.localdate()
        Collection.objects.bulk_create([
            Collection(
                serial_num=9500 + i,
                customer=self.customer_cairo,
                vault=self.vault_cash,
                amount=Decimal("100.00"),
                payment_method="cash",
                collection_date=today,
                created_by=self.super_user,
            )
            for i in range(15)
        ])
        self.client.force_login(self.super_user)
        # Measure actual query count with CaptureQueriesContext for strict upper bound
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        with CaptureQueriesContext(connection) as ctx:
            res = self.client.get(reverse("collections_list_pdf"), {"format": "detailed"})
        self.assertEqual(res.status_code, 200)
        self.assertLessEqual(len(ctx), 18, f"Expected bounded queries without N+1, got {len(ctx)}")
