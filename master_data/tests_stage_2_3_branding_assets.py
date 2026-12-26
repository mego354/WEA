"""
Comprehensive Automated Verification for Phase 2B — Stage 2 (WEA Isolation / P0-01 + REV-011)
and Stage 3 (White-Labeling / P1-01 + Local Compiled Frontend Assets & Bundled PDF Fonts / P1-05).
"""

from datetime import date
from decimal import Decimal
from io import BytesIO
import os
from pathlib import Path
import re
import subprocess
from unittest.mock import patch

from django.conf import settings
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
import openpyxl

from accounts.management.commands.sync_permissions import sync_registered_permissions
from accounts.models import Role, SecurityAuditLog, User
from accounting.posting_service import AccountingSeedService
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from contacts.services import merge_missing_addresses
from inventory.models import InventoryStock, Warehouse
from master_data.excel_utils import export_to_excel_response
from master_data.formatting import build_brand_palette, format_money
from master_data.models import Area, CompanyProfile, DataSyncConfig
from master_data.pdf_builder import ERPReportPDFBuilder, render_report_payload_to_pdf
from master_data import pdf_core
from master_data.pdf_service import generate_order_pdf
from master_data.services import SettingsService
from notifications.formatters import format_currency, format_egp
from purchases.services import PurchaseOrderService
from sales.services import SalesOrderService


BASE_DIR = Path(settings.BASE_DIR)


class Stage2ZeroLeakAuditTests(TestCase):
    """P0-01 & REV-011: Verify zero tracked sensitive data, zero WEA PII/scripts, and neutral defaults."""

    def test_git_index_has_zero_xlsx_and_zero_media_files(self):
        res_xlsx = subprocess.run(
            ["git", "-c", "core.quotepath=false", "ls-files", "*.xlsx", "*/*.xlsx"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(res_xlsx.stdout.strip(), "", f"Tracked .xlsx files found: {res_xlsx.stdout}")

        res_media = subprocess.run(
            ["git", "ls-files", "media/"],
            cwd=str(BASE_DIR),
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(res_media.stdout.strip(), "", f"Tracked media/ files found: {res_media.stdout[:300]}")

    def test_wea_only_migration_scripts_and_w036_silencing_removed(self):
        removed_paths = [
            BASE_DIR / "master_data" / "wea_data",
            BASE_DIR / "master_data" / "wea_integration_service.py",
            BASE_DIR / "master_data" / "management" / "commands" / "wea_reset.py",
            BASE_DIR / "master_data" / "management" / "commands" / "wea_import.py",
            BASE_DIR / "master_data" / "management" / "commands" / "wea_reconcile.py",
            BASE_DIR / "master_data" / "management" / "commands" / "integrate_wea_data.py",
            BASE_DIR / "master_data" / "management" / "commands" / "reconstruct_wea_financials.py",
            BASE_DIR / "master_data" / "tests_wea_data.py",
        ]
        for p in removed_paths:
            self.assertFalse(p.exists(), f"WEA-only artifact still exists: {p}")

        settings_src = (BASE_DIR / "config" / "settings.py").read_text(encoding="utf-8")
        self.assertNotIn("models.W036", settings_src, "REV-011: models.W036 must not remain in SILENCED_SYSTEM_CHECKS")

    def test_zero_wea_pii_and_zero_brand_hex_in_active_codebase_and_templates(self):
        skip_dirs = {".git", "__pycache__", "node_modules", "staticfiles", "migrations", "docs"}
        pii_terms = [
            "184" + "791",
            "978-" + "339-684",
            "01111" + "787179",
            "01024" + "070412",
            "حدائق " + "الأهرام",
            "wea." + "pharm2020",
            "mandoby-app." + "iam.gserviceaccount.com",
        ]
        this_file = Path(__file__).resolve()

        # 1. Zero WEA legal PII in active source & templates
        for ext in ("*.html", "*.js", "*.css", "*.py"):
            for p in BASE_DIR.rglob(ext):
                if any(d in p.parts for d in skip_dirs) or p.resolve() == this_file:
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore")
                for term in pii_terms:
                    self.assertNotIn(term, txt, f"Found WEA PII '{term}' in {p}")

        # 2. Zero hardcoded WEA brand text or #27bebe in templates
        for p in (BASE_DIR / "templates").rglob("*.html"):
            txt = p.read_text(encoding="utf-8", errors="ignore")
            self.assertIsNone(re.search(r"\bwea\b", txt, re.I), f"Hardcoded 'WEA' found in template {p}")
            self.assertIsNone(re.search(r"#27bebe", txt, re.I), f"Hardcoded '#27bebe' found in template {p}")

        # 3. Zero #27bebe in non-test Python & JS
        for ext in ("*.js", "*.css", "*.py"):
            for p in BASE_DIR.rglob(ext):
                if any(d in p.parts for d in skip_dirs) or p.resolve() == this_file:
                    continue
                if p.name.startswith("test") or p.parent.name == "tests":
                    continue
                txt = p.read_text(encoding="utf-8", errors="ignore")
                self.assertIsNone(re.search(r"#27bebe|27BEBE", txt, re.I), f"Hardcoded #27bebe found in {p}")

    def test_fresh_company_profile_and_datasync_defaults_are_neutral(self):
        CompanyProfile.objects.all().delete()
        SettingsService.clear_cache()
        prof = CompanyProfile.objects.create(id=1)
        self.assertEqual(prof.company_name, "اسم الشركة")
        self.assertEqual(prof.short_name, "")
        self.assertEqual(prof.tagline, "")
        self.assertEqual(prof.commercial_registry, "")
        self.assertEqual(prof.tax_id, "")
        self.assertEqual(prof.phone, "")
        self.assertEqual(prof.address, "")
        self.assertEqual(prof.email, "")
        self.assertEqual(prof.currency, "EGP")
        self.assertEqual(prof.currency_symbol, "ج.م")
        self.assertEqual(prof.primary_color, "#0d9488")
        self.assertEqual(prof.export_prefix, "ERP")
        self.assertEqual(prof.country_code, "EG")
        self.assertEqual(prof.phone_country_code, "+20")
        self.assertEqual(prof.login_domain_suffix, "")
        self.assertEqual(prof.week_start_day, 5)
        self.assertEqual(prof.default_timezone, "Africa/Cairo")

        ds = DataSyncConfig.objects.create(sync_type="contacts", title="مزامنة جهات الاتصال")
        self.assertEqual(ds.service_account_email, "")

    def test_contact_6489_is_no_longer_special_cased(self):
        gov = Area.objects.create(code="S23-GOV", name="محافظة اختبار", area_type="governorate")
        brk = Area.objects.create(code="S23-BRK", name="خط اختبار", area_type="subarea", parent=gov)
        c = Contact.objects.create(serial_num=6489, name="عميل عادي", is_customer=True, area=gov, brick=brk)
        res = merge_missing_addresses(
            c,
            [{"title": "فرع جديد", "area": gov, "brick": brk, "street_address": "شارع 1"}],
            write_audit=False,
        )
        self.assertFalse(res["protected_skipped"])
        self.assertEqual(len(res["added_ids"]), 1)
        self.assertEqual(ContactAddress.objects.filter(contact=c).count(), 1)

    def test_login_domain_suffix_respects_company_profile_without_wea_hardcode(self):
        sync_registered_permissions()
        role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        User.objects.create_user(
            username="ali_nokhba",
            email="ali@nokhba.sa",
            password="Password123!",
            role=role,
            is_active=True,
        )
        User.objects.create_user(
            username="legacy_u",
            email="legacy_u@wea.com",
            password="Password123!",
            role=role,
            is_active=True,
        )

        # With blank login_domain_suffix, typing 'ali' does not auto-append any domain
        prof = CompanyProfile.get_settings()
        prof.login_domain_suffix = ""
        prof.save()
        SettingsService.clear_cache()

        res_no_dom = self.client.post(reverse("login"), {"email": "ali", "password": "Password123!"})
        self.assertEqual(res_no_dom.status_code, 200)

        # With login_domain_suffix='nokhba.sa', typing 'ali' resolves 'ali@nokhba.sa'
        prof.login_domain_suffix = "nokhba.sa"
        prof.save()
        SettingsService.clear_cache()

        res_ok = self.client.post(reverse("login"), {"email": "ali", "password": "Password123!"})
        self.assertEqual(res_ok.status_code, 302)


class Stage3WhiteLabelSwapTests(TestCase):
    """P1-01: Swapping CompanyProfile to a fictional brand updates every UI surface, print, PDF, Excel, and notification."""

    def setUp(self):
        sync_registered_permissions()
        AccountingSeedService.ensure_chart_of_accounts()
        self.super_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.admin = User.objects.create_superuser(
            username="wl_admin",
            email="wl_admin@nokhba.sa",
            password="Password123!",
            role=self.super_role,
        )
        self.gov = Area.objects.create(code="WL-GOV", name="الرياض", area_type="governorate")
        self.brk = Area.objects.create(code="WL-BRK", name="العليا", area_type="subarea", parent=self.gov)
        self.wh = Warehouse.objects.create(name="المستودع المركزي", code="WH-WL-1", is_active=True)
        self.cat = ProductCategory.objects.create(name="إلكترونيات", code="ELEC-WL")
        self.prod = Product.objects.create(
            name="جهاز اختبار",
            sku_code="DEV-WL-1",
            category=self.cat,
            retail_price=Decimal("250.00"),
            default_purchase_cost=Decimal("150.00"),
            is_active=True,
            sellable=True,
        )
        InventoryStock.objects.create(
            warehouse=self.wh, product=self.prod, qty_on_hand=Decimal("50.00"), product_cost=Decimal("150.00")
        )
        self.customer = Contact.objects.create(
            name="شركة العميل الذهبي", is_customer=True, status="customer", area=self.gov, brick=self.brk
        )
        self.supplier = Contact.objects.create(
            name="مورد التوريدات", is_supplier=True, status="customer", area=self.gov, brick=self.brk
        )

    def _apply_nokhba_branding_via_view(self):
        self.client.force_login(self.admin)
        resp = self.client.post(
            reverse("branding_settings"),
            {
                "company_name": "شركة النخبة",
                "short_name": "النخبة",
                "tagline": "منصة الأعمال التجارية المتكاملة",
                "commercial_registry": "CR-700123",
                "tax_id": "VAT-300456",
                "phone": "+966500000001",
                "address": "الرياض - طريق الملك فهد",
                "email": "info@nokhba.sa",
                "currency": "SAR",
                "currency_symbol": "ر.س",
                "primary_color": "#1d4ed8",
                "export_prefix": "NOKHBA",
                "login_domain_suffix": "nokhba.sa",
            },
        )
        self.assertEqual(resp.status_code, 302)
        SettingsService.clear_cache()

    def test_multi_brand_swap_updates_login_chrome_admin_print_pdf_excel_and_currency(self):
        self._apply_nokhba_branding_via_view()

        prof = CompanyProfile.get_settings()
        self.assertEqual(prof.company_name, "شركة النخبة")
        self.assertEqual(prof.currency, "SAR")
        self.assertEqual(prof.currency_symbol, "ر.س")
        self.assertEqual(prof.primary_color, "#1d4ed8")
        self.assertEqual(prof.export_prefix, "NOKHBA")
        self.assertTrue(SecurityAuditLog.objects.filter(action_type="SETTINGS_UPDATED").exists())

        # 1. Login page (unauthenticated)
        anon_client = self.client_class()
        res_login = anon_client.get(reverse("login"))
        self.assertEqual(res_login.status_code, 200)
        login_html = res_login.content.decode("utf-8")
        self.assertIn("شركة النخبة", login_html)
        self.assertIn("#1d4ed8", login_html)
        self.assertIn("nokhba.sa", login_html)
        self.assertNotIn("WEA", login_html)
        self.assertNotIn("#27bebe", login_html.lower())

        # 2. Base chrome (/home/)
        self.client.force_login(self.admin)
        res_home = self.client.get(reverse("home"))
        self.assertEqual(res_home.status_code, 200)
        home_html = res_home.content.decode("utf-8")
        self.assertIn("شركة النخبة", home_html)
        self.assertIn("النخبة", home_html)
        self.assertIn("عربي (SAR)", home_html)
        self.assertIn("#1d4ed8", home_html)
        self.assertNotIn("WEA PHARMA", home_html)
        self.assertNotIn("عربي (EGP)", home_html)
        self.assertNotIn("#27bebe", home_html.lower())

        # 3. Django Admin header
        res_admin = self.client.get(reverse("admin:index"))
        self.assertEqual(res_admin.status_code, 200)
        admin_html = res_admin.content.decode("utf-8")
        self.assertIn("شركة النخبة", admin_html)
        self.assertIn("#1d4ed8", admin_html)
        self.assertNotIn("WEA " + "Pharma", admin_html)
        self.assertNotIn("#27bebe", admin_html.lower())

        # 4. Print invoices (Sales & Purchase)
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            items_data=[{"product": self.prod, "quantity": Decimal("2"), "unit_price": Decimal("250.00")}],
            user=self.admin,
            order_date=date(2026, 5, 10),
        )
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            items_data=[{"product": self.prod, "quantity": Decimal("3"), "unit_price": Decimal("150.00")}],
            user=self.admin,
            order_date=date(2026, 5, 10),
        )
        for url in (
            reverse("sales_order_print", args=[so.pk]),
            reverse("purchase_order_print", args=[po.pk]),
        ):
            r_print = self.client.get(url)
            self.assertEqual(r_print.status_code, 200)
            p_html = r_print.content.decode("utf-8")
            self.assertIn("شركة النخبة", p_html)
            self.assertIn("ر.س", p_html)
            self.assertIn("#1d4ed8", p_html)
            self.assertNotIn("WEA", p_html)
            self.assertNotIn("ج.م", p_html)
            self.assertNotIn("#27bebe", p_html.lower())

        # 5. PDF Invoice + Structured PDF Report (dynamic brand color, currency, export prefix)
        brand_c, _, _ = pdf_core.get_brand_colors()
        self.assertEqual(brand_c.hexval().lower(), "0x1d4ed8")
        self.assertIn(pdf_core.ar("ر.س"), pdf_core.fmt_money_rtl(Decimal("500.00")))
        self.assertNotIn(pdf_core.ar("ج.م"), pdf_core.fmt_money_rtl(Decimal("500.00")))

        pdf_bytes, _inv_name = generate_order_pdf("salesorder", so, user=self.admin)
        self.assertTrue(pdf_bytes.startswith(b"%PDF"))

        rep_bytes, rep_name = render_report_payload_to_pdf(
            {"title": "تقرير المبيعات", "filename_prefix": "sales_summary", "sections": []},
            user=self.admin,
        )
        self.assertTrue(rep_bytes.startswith(b"%PDF"))
        self.assertTrue(rep_name.startswith("NOKHBA_"))
        self.assertNotIn("WEA", rep_name)

        # 6. Excel Exports (company name, brand fill color FF1D4ED8, NOKHBA_ filename)
        xls_resp = export_to_excel_response(
            data=[{"name": "بند 1", "amount": 500}],
            columns=[{"header": "الاسم", "key": "name"}, {"header": "القيمة", "key": "amount"}],
            filename="NOKHBA_Test_Export",
            report_title="تقرير تجريبي",
            user=self.admin,
        )
        self.assertIn("NOKHBA_Test_Export.xlsx", xls_resp["Content-Disposition"])
        wb = openpyxl.load_workbook(BytesIO(xls_resp.content))
        ws = wb.active
        self.assertIn("شركة النخبة", str(ws.cell(1, 1).value))
        self.assertNotIn("WEA", str(ws.cell(1, 1).value))
        # Locate table header cell fill color (matches #1d4ed8 -> FF1D4ED8)
        header_fills = {
            ws.cell(r, 1).fill.start_color.rgb
            for r in range(1, ws.max_row + 1)
            if ws.cell(r, 1).fill and ws.cell(r, 1).fill.start_color
        }
        self.assertIn("FF1D4ED8", header_fills)
        self.assertNotIn("FF27BEBE", header_fills)

        r_hr_exp = self.client.get(reverse("hr_employees_export"))
        self.assertEqual(r_hr_exp.status_code, 200)
        self.assertIn("NOKHBA_Employees_", r_hr_exp["Content-Disposition"])

        # 7. Centralized currency formatting, template filter, and notifications
        self.assertEqual(format_money(Decimal("1250.5")), "1,250.50 ر.س")
        self.assertEqual(format_currency(Decimal("1250.5")), "1,250.50 ر.س")
        self.assertEqual(format_egp(Decimal("1250.5")), "1,250.50 ر.س")
        rendered_tpl = Template("{{ val|money }} / {% currency_symbol %}").render(
            Context({"val": Decimal("99.50")})
        )
        self.assertEqual(rendered_tpl, "99.50 ر.س / ر.س")
        self.assertNotIn("ج.م", rendered_tpl)

        # 8. Brand palette generator outputs valid hex & RGB channels
        pal = build_brand_palette("#1d4ed8")
        self.assertEqual(pal["primary"], "#1d4ed8")
        self.assertEqual(pal["rgb_500"], "29 78 216")


class Stage3LocalAssetsAndBundledPDFFontTests(TestCase):
    """P1-05: Zero external CDN references, local compiled CSS/fonts/Leaflet, and OS-independent Arabic PDF."""

    def test_zero_cdn_urls_in_all_templates_and_fonts_css(self):
        forbidden_hosts = (
            "cdn.tailwindcss.com",
            "fonts.googleapis.com",
            "fonts.gstatic.com",
            "unpkg.com",
            "cdn.jsdelivr.net",
            "cdnjs.cloudflare.com",
        )
        scan_files = list((BASE_DIR / "templates").rglob("*.html")) + [
            BASE_DIR / "static" / "css" / "fonts.css",
        ]
        for p in scan_files:
            txt = p.read_text(encoding="utf-8", errors="ignore")
            for host in forbidden_hosts:
                self.assertNotIn(host, txt, f"External CDN host '{host}' found in {p}")

    def test_compiled_tailwind_self_hosted_fonts_and_leaflet_assets_exist(self):
        required_files = [
            BASE_DIR / "package.json",
            BASE_DIR / "tailwind.config.js",
            BASE_DIR / "static" / "css" / "src" / "app.css",
            BASE_DIR / "static" / "css" / "app.min.css",
            BASE_DIR / "static" / "css" / "fonts.css",
            BASE_DIR / "static" / "fonts" / "cairo" / "cairo-1.woff2",
            BASE_DIR / "static" / "fonts" / "material-symbols" / "MaterialSymbolsOutlined.woff2",
            BASE_DIR / "static" / "fonts" / "dejavu" / "DejaVuSans.ttf",
            BASE_DIR / "static" / "fonts" / "dejavu" / "DejaVuSans-Bold.ttf",
            BASE_DIR / "static" / "libs" / "leaflet" / "leaflet.css",
            BASE_DIR / "static" / "libs" / "leaflet" / "leaflet.js",
            BASE_DIR / "static" / "libs" / "leaflet" / "images" / "marker-icon.png",
            BASE_DIR / "static" / "libs" / "echarts.min.js",
        ]
        for f in required_files:
            self.assertTrue(f.is_file() and f.stat().st_size > 0, f"Missing or empty local asset: {f}")

        app_css = (BASE_DIR / "static" / "css" / "app.min.css").read_text(encoding="utf-8")
        self.assertGreater(len(app_css), 10000)
        self.assertIn(".bg-brand-500", app_css)
        self.assertIn("--brand-500-rgb", app_css)

    def test_leaflet_is_not_loaded_globally_in_base_template(self):
        base_html = (BASE_DIR / "templates" / "layouts" / "base.html").read_text(encoding="utf-8")
        self.assertNotIn("leaflet.js", base_html)
        self.assertNotIn("leaflet.css", base_html)

    def test_arabic_pdf_renders_using_bundled_static_fonts_without_os_font_dirs(self):
        real_exists = os.path.exists

        def _bundled_only_exists(path):
            p_str = str(path)
            if p_str.startswith(r"C:\Windows\Fonts") or p_str.startswith("/usr/share/fonts"):
                return False
            return real_exists(path)

        with patch("master_data.pdf_core.os.path.exists", side_effect=_bundled_only_exists):
            reg, bold = pdf_core._ensure_arabic_fonts(force_reload=True)
            self.assertEqual(reg, "ERPArabic")
            self.assertEqual(bold, "ERPArabic-Bold")
            self.assertIsNotNone(pdf_core._ACTIVE_FONT_PATHS[0])
            self.assertIn("static", str(pdf_core._ACTIVE_FONT_PATHS[0]).replace("\\", "/"))
            self.assertIn("fonts", str(pdf_core._ACTIVE_FONT_PATHS[0]).replace("\\", "/"))

            builder = ERPReportPDFBuilder(
                title="تقرير تجريبي بخط عربي مدمج",
                subtitle="اختبار توليد PDF بدون خطوط نظام التشغيل",
                period_label="2026-12-25",
            )
            builder.add_table(
                "ملخص الأصناف",
                columns=[
                    {"key": "name", "header": "الصنف"},
                    {"key": "amount", "header": "الإجمالي", "format": "money"},
                ],
                rows=[{"name": "منتج تجريبي عربي", "amount": Decimal("1234.50")}],
            )
            pdf_bytes = builder.build_bytes()
            self.assertTrue(pdf_bytes.startswith(b"%PDF"))
            self.assertGreater(len(pdf_bytes), 2000)
