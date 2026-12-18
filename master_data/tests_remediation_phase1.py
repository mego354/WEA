"""
Phase 1 Financial Accuracy, R2 Storage Reliability & Operational Regression Tests.
Covers: ARCH-01, ARCH-02, R2-01, R2-02, R2-04, R2-05, PERF-05.
"""
from decimal import Decimal
import io
import tempfile
from unittest.mock import patch

from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from master_data.media_service import validate_attachments_from_request
from master_data.models import Area
from master_data.storage import CloudflareR2Storage, R2StorageError
from reports.section_registry import _handle_collections_summary
from sales.models import CustomerAccount
from sales.services import CollectionService
from treasury.models import Vault, VendorAccount
from treasury.services import TreasuryService


def _make_png_bytes(color=(30, 120, 200)):
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), color=color).save(buf, format="PNG")
    return buf.getvalue()


class Phase1FinancialAndStorageTests(TestCase):
    def setUp(self):
        self.area = Area.objects.create(name="Cairo P1")
        self.role, _ = Role.objects.get_or_create(name="superadmin", defaults={"is_super": True})
        self.user = User.objects.create_user(
            username="p1_admin",
            password="StrongPassword!123",
            role=self.role,
            is_superuser=True,
            is_staff=True,
        )
        self.vault = Vault.objects.create(
            name="Vault P1",
            vault_type="cash",
            current_balance=Decimal("10000.00"),
            is_active=True,
            area=self.area,
        )
        self.customer = Contact.objects.create(
            name="Customer P1",
            is_customer=True,
            is_supplier=False,
            status="customer",
            area=self.area,
        )
        self.supplier = Contact.objects.create(
            name="Supplier P1",
            is_supplier=True,
            is_customer=False,
            status="customer",
            area=self.area,
        )
        self.category = ProductCategory.objects.create(name="Cat P1")
        self.client = Client()
        self.client.force_login(self.user)

    def test_arch01_reversed_collection_excluded_from_report_and_list_kpis(self):
        CustomerAccount.get_or_create_for_customer(self.customer)
        c_active = CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault,
            amount=Decimal("300.00"),
            payment_method="cash",
            user=self.user,
        )
        c_rev = CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault,
            amount=Decimal("700.00"),
            payment_method="cash",
            user=self.user,
        )
        CollectionService.reverse_collection(c_rev, self.user, reason="Duplicate entry")

        today = timezone.localdate()
        sec = _handle_collections_summary(
            self.user,
            {"start_date": today, "end_date": today},
            {},
        )
        self.assertEqual(sec["summary_row"]["amount"], 300.0)

        resp = self.client.get(reverse("collections_list"))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context["stats"]["total_amount"], Decimal("300.00"))
        self.assertEqual(resp.context["stats"]["total_count"], 1)

    def test_arch02_normal_collection_and_vendor_payment_clamp_overdue_and_due_this_month(self):
        from sales.models import CustomerTransaction
        c_acc = CustomerAccount.get_or_create_for_customer(self.customer)
        CustomerTransaction.objects.create(
            account=c_acc,
            transaction_type="debit",
            reason="opening_balance",
            transaction_date=timezone.localdate(),
            debit=Decimal("1000.00"),
            credit=Decimal("0.00"),
            running_balance=Decimal("1000.00"),
            description="رصيد افتتاحي للاختبار",
            created_by=self.user,
        )
        c_acc.current_balance = Decimal("1000.00")
        c_acc.overdue_balance = Decimal("600.00")
        c_acc.due_this_month_balance = Decimal("400.00")
        c_acc.save()

        # Pay 700 -> remaining balance = 300. Under authoritative FIFO legacy-debt reduction
        # (AGENTS.md Rule C.29 / Decision 3 Option C), unallocated collection reduces legacy
        # overdue (600 -> 0) first, then the remaining 100 reduces due_this_month (400 -> 300).
        CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault,
            amount=Decimal("700.00"),
            payment_method="cash",
            user=self.user,
        )
        c_acc.refresh_from_db()
        self.assertEqual(c_acc.current_balance, Decimal("300.00"))
        self.assertEqual(c_acc.overdue_balance, Decimal("0.00"))
        self.assertEqual(c_acc.due_this_month_balance, Decimal("300.00"))

        # Vendor account clamping
        v_acc = VendorAccount.get_or_create_for_supplier(self.supplier)
        v_acc.current_balance = Decimal("500.00")
        v_acc.overdue_balance = Decimal("500.00")
        v_acc.save()

        TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal("500.00"),
            payment_method="cash",
            user=self.user,
        )
        v_acc.refresh_from_db()
        self.assertEqual(v_acc.current_balance, Decimal("0.00"))
        self.assertEqual(v_acc.overdue_balance, Decimal("0.00"))

    def test_r2_02_product_edit_thumbnail_replace_and_clear_deletes_old_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            with override_settings(MEDIA_ROOT=tmpdir):
                prod = Product.objects.create(
                    name="Thumb Prod",
                    sku_code="SKU-THUMB-1",
                    category=self.category,
                    retail_price=Decimal("50.00"),
                    default_purchase_cost=Decimal("25.00"),
                )
                # Upload initial thumbnail via product_edit
                img1 = SimpleUploadedFile("t1.png", _make_png_bytes((255, 0, 0)), content_type="image/png")
                resp1 = self.client.post(
                    reverse("product_edit", args=[prod.pk]),
                    {
                        "name": prod.name,
                        "sku_code": prod.sku_code,
                        "category": self.category.pk,
                        "retail_price": "50.00",
                        "default_purchase_cost": "25.00",
                        "tax_percentage": "0",
                        "unit": "علبة",
                        "thumbnail": img1,
                    },
                )
                self.assertEqual(resp1.status_code, 302)
                prod.refresh_from_db()
                old_key = prod.thumbnail.name
                self.assertTrue(bool(old_key))
                self.assertTrue(default_storage.exists(old_key))

                # Replace thumbnail -> old_key MUST be deleted post-commit
                img2 = SimpleUploadedFile("t2.png", _make_png_bytes((0, 255, 0)), content_type="image/png")
                with self.captureOnCommitCallbacks(execute=True):
                    resp2 = self.client.post(
                        reverse("product_edit", args=[prod.pk]),
                        {
                            "name": prod.name,
                            "sku_code": prod.sku_code,
                            "category": self.category.pk,
                            "retail_price": "50.00",
                            "default_purchase_cost": "25.00",
                            "tax_percentage": "0",
                            "unit": "علبة",
                            "thumbnail": img2,
                        },
                    )
                self.assertEqual(resp2.status_code, 302)
                prod.refresh_from_db()
                new_key = prod.thumbnail.name
                self.assertNotEqual(old_key, new_key)
                self.assertFalse(default_storage.exists(old_key))
                self.assertTrue(default_storage.exists(new_key))

                # Clear thumbnail -> new_key MUST be deleted post-commit
                with self.captureOnCommitCallbacks(execute=True):
                    resp3 = self.client.post(
                        reverse("product_edit", args=[prod.pk]),
                        {
                            "name": prod.name,
                            "sku_code": prod.sku_code,
                            "category": self.category.pk,
                            "retail_price": "50.00",
                            "default_purchase_cost": "25.00",
                            "tax_percentage": "0",
                            "unit": "علبة",
                            "clear_thumbnail": "1",
                        },
                    )
                self.assertEqual(resp3.status_code, 302)
                self.assertFalse(default_storage.exists(new_key))

    def test_r2_05_cache_control_and_percent_encoded_public_url(self):
        captured = {}

        class DummyS3:
            def put_object(self, **kwargs):
                captured.update(kwargs)

            def head_object(self, **kwargs):
                return {"ContentLength": len(captured["Body"])}

        storage = CloudflareR2Storage()
        storage._client = DummyS3()
        storage.bucket_name = "test-bucket"
        storage.custom_domain = "cdn.example.com"

        from django.core.files.base import ContentFile

        storage._save("products/thumbnails/دواء.png", ContentFile(b"abc"))
        self.assertEqual(captured.get("CacheControl"), "public, max-age=86400")
        pub_url = storage.url("products/thumbnails/دواء.png")
        self.assertIn("https://cdn.example.com/products/thumbnails/", pub_url)
        self.assertNotIn("دواء", pub_url)

        captured.clear()
        storage._save("attachments/sales/test.pdf", ContentFile(b"%PDF-1.4"))
        self.assertEqual(captured.get("CacheControl"), "private, no-store")

    def test_perf05_geocoding_search_uses_cache_on_second_call(self):
        cache.clear()
        fake_resp = io.BytesIO(
            b'[{"lat": "30.0444", "lon": "31.2357", "display_name": "Cairo, Egypt", "address": {"city": "Cairo"}}]'
        )
        fake_resp.__enter__ = lambda s: s
        fake_resp.__exit__ = lambda s, *a: None

        with patch("urllib.request.urlopen", return_value=fake_resp) as mock_open:
            r1 = self.client.get(reverse("geocoding_search_api"), {"q": "المعادي"})
            self.assertEqual(r1.status_code, 200)
            self.assertEqual(len(r1.json()["results"]), 1)
            self.assertEqual(mock_open.call_count, 1)

            # Second identical call must be served from cache (0 extra HTTP calls)
            r2 = self.client.get(reverse("geocoding_search_api"), {"q": "المعادي"})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(len(r2.json()["results"]), 1)
            self.assertEqual(mock_open.call_count, 1)
