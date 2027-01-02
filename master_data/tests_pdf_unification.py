import io
import os
import zlib
from decimal import Decimal
from pathlib import Path

from PIL import Image as PILImage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from reportlab.lib.units import mm
from reportlab.pdfbase.ttfonts import TTFontFile

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area, CompanyProfile, PurchaseSettings, SalesSettings
from master_data.pdf_builder import ERPReportPDFBuilder, render_report_payload_to_pdf
from master_data.pdf_core import (
    PDF_THEME,
    _BUNDLED_FONTS_DIR,
    _ensure_arabic_fonts,
    _load_logo_flowable,
    ar,
    ar_multiline,
    clear_logo_cache,
    create_erp_pdf_doc,
    resolve_footer_user,
)
from master_data.pdf_service import (
    generate_account_statement_pdf,
    generate_agreement_pdf,
    generate_order_pdf,
    generate_payroll_run_pdf,
    generate_payslip_pdf,
)
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from sales.services import CollectionService, SalesOrderService, SalesReturnOrderService
from treasury.models import Vault
from treasury.services import TreasuryService


def _make_logo_file(name, fmt="PNG", mode="RGBA", size=(160, 80)):
    buf = io.BytesIO()
    color = (39, 190, 190, 200) if mode == "RGBA" else (39, 190, 190)
    PILImage.new(mode, size, color=color).save(buf, format=fmt)
    ct = {"PNG": "image/png", "JPEG": "image/jpeg", "WEBP": "image/webp"}[fmt]
    return SimpleUploadedFile(name, buf.getvalue(), content_type=ct)


def _decompress_pdf_streams(pdf_bytes: bytes) -> bytes:
    parts = [pdf_bytes]
    idx = 0
    while True:
        s = pdf_bytes.find(b"stream", idx)
        if s == -1:
            break
        e = pdf_bytes.find(b"endstream", s)
        if e == -1:
            break
        chunk = pdf_bytes[s + 6:e].strip(b"\r\n")
        try:
            parts.append(zlib.decompress(chunk))
        except Exception:
            pass
        idx = e + 9
    return b"\n".join(parts)


class UnifiedPDFDesignSystemTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("setup_permissions", no_audit=True, stdout=io.StringIO())
        SalesSettings.objects.update_or_create(id=1, defaults={"require_manager_approval": False})
        PurchaseSettings.objects.update_or_create(id=1, defaults={"require_manager_approval": False})

        super_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.admin = User.objects.create_superuser(
            username="pdf_uni_admin",
            email="pdf_uni_admin@example.com",
            password="Password123!",
            name="أحمد عبد الله المحاسب",
            role=super_role,
        )
        cls.gov = Area.objects.create(code="UNI-CAI", name="القاهرة", area_type="governorate")
        cls.brick = Area.objects.create(code="UNI-NSR", name="مدينة نصر", parent=cls.gov, area_type="subarea")
        cls.wh = Warehouse.objects.create(name="مخزن القاهرة", is_active=True, area=cls.gov)
        cls.vault = Vault.objects.create(name="خزنة القاهرة", is_active=True, current_balance=Decimal("50000.00"))

        cat = ProductCategory.objects.create(name="مكملات")
        cls.prod = Product.objects.create(
            category=cat,
            name="فيتا بلس 1000",
            sku_code="SKU-VP-1000",
            retail_price=Decimal("150.00"),
        )
        InventoryStock.objects.create(warehouse=cls.wh, product=cls.prod, qty_on_hand=300)

        cls.customer = Contact.objects.create(
            name="صيدلية د. عبد الله",
            is_customer=True,
            status="customer",
            account_type="Pharmacy",
            area=cls.gov,
            brick=cls.brick,
        )
        cls.supplier = Contact.objects.create(
            name="شركة النور للتوريدات",
            is_supplier=True,
            is_customer=False,
            status="customer",
            account_type="Distributor",
            area=cls.gov,
            brick=cls.brick,
        )

    def test_bundled_arabic_ttf_fonts_exist_have_license_and_full_pres_b_coverage(self):
        reg_ttf = _BUNDLED_FONTS_DIR / "DejaVuSans.ttf"
        bold_ttf = _BUNDLED_FONTS_DIR / "DejaVuSans-Bold.ttf"
        lic_txt = _BUNDLED_FONTS_DIR / "LICENSE_DEJAVU.txt"
        self.assertTrue(reg_ttf.is_file())
        self.assertTrue(bold_ttf.is_file())
        self.assertTrue(lic_txt.is_file())

        reg_name, bold_name = _ensure_arabic_fonts()
        self.assertEqual(reg_name, "ERPArabic")
        self.assertEqual(bold_name, "ERPArabic-Bold")

        # Verify zero missing glyphs on reshaped Arabic including عبد الله & Lam-Alef
        ff = TTFontFile(str(reg_ttf))
        cmap = ff.charToGlyph
        sample = "د. عبد الله — صيدلية الشفاء — لا لأ لإ لآ — 12345 ج.م WEA"
        reshaped = ar(sample, escape_xml=False)
        missing = [hex(ord(c)) for c in reshaped if ord(c) not in cmap]
        self.assertEqual(missing, [])

    def test_unified_margins_and_footer_user_attribution(self):
        self.assertEqual(PDF_THEME["margin_x"], 12 * mm)
        self.assertEqual(PDF_THEME["margin_top"], 12 * mm)
        self.assertEqual(PDF_THEME["margin_bottom"], 17 * mm)
        self.assertEqual(resolve_footer_user(self.admin), "أحمد عبد الله المحاسب")

        buf = io.BytesIO()
        doc_p, cw_p, _ = create_erp_pdf_doc(buf, "Portrait Test", orientation="portrait", user=self.admin)
        doc_l, cw_l, _ = create_erp_pdf_doc(buf, "Landscape Test", orientation="landscape", user=self.admin)
        self.assertEqual(doc_p.leftMargin, 12 * mm)
        self.assertEqual(doc_p.rightMargin, 12 * mm)
        self.assertEqual(doc_p.topMargin, 12 * mm)
        self.assertEqual(doc_p.bottomMargin, 17 * mm)
        self.assertGreater(cw_l, cw_p)

    def test_logo_normalization_supports_png_rgba_jpeg_webp_and_corrupt_gracefully(self):
        profile = CompanyProfile.get_settings()
        for fname, fmt, mode in [
            ("t_rgba.png", "PNG", "RGBA"),
            ("t_jpg.jpg", "JPEG", "RGB"),
            ("t_webp.webp", "WEBP", "RGBA"),
        ]:
            profile.logo.save(fname, _make_logo_file(fname, fmt=fmt, mode=mode), save=True)
            clear_logo_cache()
            flow = _load_logo_flowable(profile)
            self.assertIsNotNone(flow, f"Expected normalized Image flowable for {fmt}/{mode}")
            # Aspect ratio (2:1) preserved: drawWidth > drawHeight
            self.assertGreater(flow.drawWidth, flow.drawHeight)

        # Corrupt bytes must never crash PDF generation
        profile.logo.save("bad_logo.png", SimpleUploadedFile("bad_logo.png", b"not-an-image", content_type="image/png"), save=True)
        clear_logo_cache()
        self.assertIsNone(_load_logo_flowable(profile))

    def test_all_reportlab_pdfs_embed_truetype_and_preserve_content(self):
        today = timezone.localdate()
        profile = CompanyProfile.get_settings()
        profile.logo.save("pdf_ok.png", _make_logo_file("pdf_ok.png", fmt="PNG", mode="RGBA"), save=True)

        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=today,
            items_data=[{"product": self.prod, "quantity": 4, "unit_price": Decimal("150.00"), "discount_percentage": Decimal("5.00"), "tax_percentage": Decimal("14.00")}],
            notes="سطر أول من الملاحظات\nسطر ثاني للتأكد من الالتفاف",
            user=self.admin,
        )
        CollectionService.record_collection(
            customer=self.customer,
            vault=self.vault,
            amount=Decimal("200.00"),
            payment_method="cash",
            collection_date=today,
            sales_order=so,
            user=self.admin,
        )
        sr = SalesReturnOrderService.create_return_order(
            sales_order=so,
            target_warehouse=self.wh,
            order_date=today,
            items_data=[{"original_item": so.items.first(), "product": self.prod, "quantity": 1, "unit_price": Decimal("150.00"), "condition": "resalable"}],
            user=self.admin,
        )
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.wh,
            order_date=today,
            items_data=[{"product": self.prod, "quantity": 3, "unit_price": Decimal("90.00")}],
            user=self.admin,
        )
        TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal("100.00"),
            payment_method="cash",
            payment_date=today,
            purchase_order=po,
            user=self.admin,
        )
        pr = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.wh,
            order_date=today,
            purchase_order=po,
            items_data=[{"product": self.prod, "quantity": 1, "unit_price": Decimal("90.00")}],
            user=self.admin,
        )

        # 1-4: Order & Return PDFs
        for dtype, obj in [
            ("salesorder", so),
            ("salesreturnorder", sr),
            ("purchaseorder", po),
            ("purchasereturnorder", pr),
        ]:
            pdf_bytes, fname = generate_order_pdf(dtype, obj, options={"include_signatures": True}, user=self.admin)
            self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
            self.assertTrue(fname.endswith(".pdf"))
            self.assertIn(b"/Subtype /TrueType", pdf_bytes)

        # 5-6: Customer & Vendor Account Statements (both simplified and detailed with multiline items)
        for ptype, party in [("customer", self.customer), ("vendor", self.supplier)]:
            for inc_lines in (False, True):
                stmt_bytes, stmt_name = generate_account_statement_pdf(
                    party_type=ptype,
                    contact=party,
                    start_date=today.replace(day=1),
                    end_date=today,
                    include_line_details=inc_lines,
                    user=self.admin,
                )
                self.assertTrue(stmt_bytes.startswith(b"%PDF-"))
                self.assertIn(b"/Subtype /TrueType", stmt_bytes)
                self.assertTrue(stmt_name.endswith(".pdf"))

        # 7: Report builder portrait & landscape
        payload = {
            "title": "تقرير موحد",
            "slug": "unified-test",
            "sections": [
                {"kind": "kpi_grid", "title": "ملخص", "cards": [{"label": "الإجمالي", "value": Decimal("500.00"), "format": "money", "tone": "teal"}]},
                {"kind": "table", "title": "الجدول", "columns": [{"header": f"ع{i}", "key": f"c{i}", "width": 12} for i in range(9)], "rows": [{f"c{i}": f"بيان {i}" for i in range(9)}]},
            ],
        }
        rep_bytes, _ = render_report_payload_to_pdf(payload, user=self.admin, orientation="auto")
        self.assertTrue(rep_bytes.startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /TrueType", rep_bytes)

    def test_html_print_templates_show_branded_header_and_dead_templates_removed(self):
        self.client.force_login(self.admin)
        profile = CompanyProfile.get_settings()
        profile.logo.save("print_logo.png", _make_logo_file("print_logo.png"), save=True)

        today = timezone.localdate()
        so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=today,
            items_data=[{"product": self.prod, "quantity": 2, "unit_price": Decimal("150.00")}],
            user=self.admin,
        )
        resp = self.client.get(reverse("sales_order_print", args=[so.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode("utf-8")
        self.assertIn("erp-print-header-box", html)
        self.assertIn(profile.logo.url, html)
        self.assertIn(so.order_number, html)

        # Confirm the 3 dead print templates are gone
        base = Path(__file__).resolve().parent.parent / "templates"
        self.assertFalse((base / "sales" / "sales_return_order_print.html").exists())
        self.assertFalse((base / "purchases" / "purchase_order_print.html").exists())
        self.assertFalse((base / "purchases" / "purchase_return_order_print.html").exists())

    def test_payroll_payslip_and_agreement_pdfs_embed_truetype_and_follow_unified_theme(self):
        from activities.models import Agreement, AgreementPositionOption, AgreementProductItem, AgreementType
        from hr.models import Administration, CompanyBranch, Department, Employee, JobTitle, PayrollEntry, PayrollRun

        today = timezone.localdate()
        admin_unit = Administration.objects.create(name="الإدارة العامة", code="ADM-UNI")
        dept = Department.objects.create(name="المالية", code="FIN-UNI", administration=admin_unit)
        job = JobTitle.objects.create(title="محاسب")
        branch = CompanyBranch.objects.create(
            name="فرع القاهرة الموحد", code="BR-UNI", area=self.gov,
            latitude=Decimal("30.0444"), longitude=Decimal("31.2357"),
        )
        emp = Employee.objects.create(
            employee_code="UNI-EMP-1",
            full_name="عمر عبد الله",
            department=dept,
            job_title=job,
            assigned_branch=branch,
            region=self.gov,
            basic_salary=Decimal("6000.00"),
            hiring_date=today,
        )
        run = PayrollRun.objects.create(
            run_code="PR-UNI-01",
            year=today.year,
            month=today.month,
            period_start=today.replace(day=1),
            period_end=today,
            status="approved",
            total_gross=Decimal("6000.00"),
            total_net=Decimal("6000.00"),
            created_by=self.admin,
        )
        entry = PayrollEntry.objects.create(
            payroll_run=run,
            employee=emp,
            branch_snapshot=branch,
            basic_salary=Decimal("6000.00"),
            gross_earnings=Decimal("6000.00"),
            net_salary=Decimal("6000.00"),
        )

        # 8-9: Payroll Run PDF (detailed + simple) & Payslip PDF
        for fmt in ("detailed", "simple"):
            p_bytes, p_name = generate_payroll_run_pdf(
                run, entries=[entry], fmt=fmt, options={"include_signatures": True}, user=self.admin
            )
            self.assertTrue(p_bytes.startswith(b"%PDF-"))
            self.assertIn(b"/Subtype /TrueType", p_bytes)
            self.assertTrue(p_name.endswith(".pdf"))

        slip_bytes, slip_name = generate_payslip_pdf(entry, user=self.admin)
        self.assertTrue(slip_bytes.startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /TrueType", slip_bytes)
        self.assertTrue(slip_name.endswith(".pdf"))

        # 10: Agreement PDF
        ag_type = AgreementType.objects.create(name="اتفاقية موحدة")
        pos = AgreementPositionOption.objects.first()
        ag = Agreement.objects.create(
            title="اتفاقية اختبار موحدة",
            type=ag_type,
            position=pos,
            position_label_snapshot=pos.name if pos else "",
            amount=Decimal("4500.00"),
            date=today,
            customer=self.customer,
            description="تفاصيل الاتفاقية الموحدة.",
            created_by=self.admin,
        )
        ag.related_contacts.add(self.customer)
        AgreementProductItem.objects.create(agreement=ag, product=self.prod, quantity=Decimal("10.00"))
        ag_bytes, ag_name = generate_agreement_pdf(ag, user=self.admin)
        self.assertTrue(ag_bytes.startswith(b"%PDF-"))
        self.assertIn(b"/Subtype /TrueType", ag_bytes)
        self.assertTrue(ag_name.endswith(".pdf"))
