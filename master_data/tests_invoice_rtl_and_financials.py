from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from inventory.models import InventoryStock, Warehouse
from master_data.invoice_context import build_order_invoice_context, get_order_status_ar
from master_data.models import Area, PurchaseSettings, SalesSettings
from master_data.pdf_core import _get_styles, ar, ar_multiline, fmt_money_rtl, rtl_kv_paragraph
from master_data.pdf_service import generate_order_pdf
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from sales.services import CollectionService, SalesOrderService, SalesReturnOrderService
from treasury.models import Vault
from treasury.services import TreasuryService


class InvoiceRTLAndFinancialBreakdownTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())
        SalesSettings.objects.update_or_create(id=1, defaults={'require_manager_approval': False})
        PurchaseSettings.objects.update_or_create(id=1, defaults={'require_manager_approval': False})

        self.superadmin = User.objects.create_superuser(
            username='sa_inv', password='pw', email='sa_inv@test.com',
            role=Role.objects.get(name=Role.ROLE_SUPERADMIN),
        )
        self.gov = Area.objects.create(code='GOV-INV', name='القاهرة', area_type='governorate')
        self.brick = Area.objects.create(code='BRK-INV', name='مدينة نصر', parent=self.gov, area_type='subarea')
        self.wh = Warehouse.objects.create(name='المخزن الرئيسي', is_active=True, area=self.gov)
        self.vault = Vault.objects.create(name='الخزنة الرئيسية', is_active=True, current_balance=Decimal('50000.00'))

        cat = ProductCategory.objects.create(name='أدوية')
        self.prod = Product.objects.create(category=cat, name='باراسيتامول 500', sku_code='SKU-PARA-500', retail_price=Decimal('100.00'))
        InventoryStock.objects.create(warehouse=self.wh, product=self.prod, qty_on_hand=200)

        self.customer = Contact.objects.create(
            name='صيدلية الشفاء', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov, brick=self.brick,
        )
        self.supplier = Contact.objects.create(
            name='شركة التوريد الدوائي', is_supplier=True, is_customer=False, status='customer',
            account_type='Distributor', area=self.gov, brick=self.brick,
        )

    def test_rtl_pdf_helpers_fix_kv_ordering_multiline_wrapping_and_currency(self):
        styles = _get_styles()
        p = rtl_kv_paragraph('الحالة', 'قيد المراجعة', styles['body'])
        # Visual LTR order in ReportLab: value comes BEFORE bold label+colon so Arabic reads right-to-left
        idx_val = p.text.find(ar('قيد المراجعة'))
        idx_lbl = p.text.find(f"<b>{ar('الحالة:')}</b>")
        self.assertGreaterEqual(idx_val, 0)
        self.assertGreater(idx_lbl, idx_val)

        # Multiline Arabic preserves line breaks as <br/>
        wrapped = ar_multiline("السطر الأول من الملاحظات\nالسطر الثاني من الملاحظات", font_size=8.5, max_width=200)
        self.assertIn("<br/>", wrapped)
        parts = wrapped.split("<br/>")
        self.assertEqual(parts[0], ar("السطر الأول من الملاحظات"))
        self.assertEqual(parts[1], ar("السطر الثاني من الملاحظات"))

        # Currency RTL formatting places currency symbol before digits for ReportLab LTR rendering
        money_str = fmt_money_rtl(Decimal('1250.50'))
        self.assertTrue(money_str.startswith(ar('ج.م')))
        self.assertIn('1,250.50', money_str)

    def test_canonical_invoice_context_pdf_and_print_across_all_four_document_types(self):
        today = timezone.localdate()

        self.cust_addr = ContactAddress.objects.create(
            contact=self.customer, title='فرع مدينة نصر', street_address='عنوان التسليم الخاص بالطلب',
            area=self.gov, brick=self.brick, is_main=True,
        )
        # 1. Sales Order with discount, shipping, active collection, AND reversed collection (excluded!)
        so = SalesOrderService.create_order(
            customer=self.customer, source_warehouse=self.wh, order_date=today,
            items_data=[{
                'product': self.prod, 'quantity': 10, 'unit_price': Decimal('100.00'),
                'discount_percentage': Decimal('10.00'), 'tax_percentage': Decimal('14.00'),
            }],
            shipping_fees=Decimal('50.00'),
            delivery_address=self.cust_addr,
            notes='ملاحظة هامة على فاتورة البيع',
            user=self.superadmin,
        )
        col_active = CollectionService.record_collection(
            customer=self.customer, amount=Decimal('300.00'), vault=self.vault,
            payment_method='cash', collection_date=today, sales_order=so, user=self.superadmin,
        )
        col_rev = CollectionService.record_collection(
            customer=self.customer, amount=Decimal('200.00'), vault=self.vault,
            payment_method='cash', collection_date=today, sales_order=so, user=self.superadmin,
        )
        CollectionService.reverse_collection(col_rev, reason='خطأ إدخال', user=self.superadmin)

        ctx_so = build_order_invoice_context(so, user=self.superadmin)
        self.assertEqual(ctx_so['status_ar'], 'تمت الفوترة')
        self.assertNotIn('/', ctx_so['status_ar'])
        self.assertIn('عنوان التسليم الخاص بالطلب', ctx_so['party_address'])
        self.assertEqual(ctx_so['total_paid'], Decimal('300.00'))
        self.assertEqual(len(ctx_so['payments']), 1)  # reversed collection excluded!
        self.assertEqual(ctx_so['remaining_due'], so.grand_total - Decimal('300.00'))
        self.assertNotIn('account_balance', ctx_so)

        # 2. Sales Return
        sr = SalesReturnOrderService.create_return_order(
            sales_order=so, target_warehouse=self.wh, order_date=today,
            items_data=[{'original_item': so.items.first(), 'product': self.prod, 'quantity': 2, 'unit_price': Decimal('100.00'), 'condition': 'resalable'}],
            user=self.superadmin,
        )
        ctx_sr = build_order_invoice_context(sr, user=self.superadmin)
        self.assertEqual(ctx_sr['parent_order_number'], so.order_number)
        self.assertEqual(ctx_sr['lines'][0]['condition'], 'resalable')

        # 3. Purchase Order + active payment
        po = PurchaseOrderService.create_order(
            supplier=self.supplier, target_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': 5, 'unit_price': Decimal('60.00'), 'tax_percentage': Decimal('14.00')}],
            shipping_fees=Decimal('20.00'),
            user=self.superadmin,
        )
        TreasuryService.record_vendor_payment(
            supplier=self.supplier, vault=self.vault, amount=Decimal('100.00'),
            payment_method='cash', payment_date=today, purchase_order=po, user=self.superadmin,
        )
        ctx_po = build_order_invoice_context(po, user=self.superadmin)
        self.assertEqual(ctx_po['total_paid'], Decimal('100.00'))
        self.assertEqual(ctx_po['remaining_due'], po.grand_total - Decimal('100.00'))

        # 4. Purchase Return
        pr = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier, warehouse=self.wh, order_date=today,
            purchase_order=po,
            items_data=[{'product': self.prod, 'quantity': 1, 'unit_price': Decimal('60.00')}],
            user=self.superadmin,
        )
        ctx_pr = build_order_invoice_context(pr, user=self.superadmin)
        self.assertEqual(ctx_pr['parent_order_number'], po.order_number)

        # Verify PDF & HTML print views for ALL 4 document types
        self.client.force_login(self.superadmin)
        for doc_type, obj, print_url_name, pdf_url_name in [
            ('salesorder', so, 'sales_order_print', 'sales_order_pdf'),
            ('salesreturnorder', sr, 'sales_return_order_print', 'sales_return_order_pdf'),
            ('purchaseorder', po, 'purchase_order_print', 'purchase_order_pdf'),
            ('purchasereturnorder', pr, 'purchase_return_order_print', 'purchase_return_order_pdf'),
        ]:
            pdf_bytes, _ = generate_order_pdf(doc_type, obj, user=self.superadmin)
            self.assertTrue(pdf_bytes.startswith(b'%PDF'))

            p_resp = self.client.get(reverse(print_url_name, args=[obj.pk]))
            self.assertEqual(p_resp.status_code, 200)
            self.assertContains(p_resp, obj.order_number)
            self.assertNotContains(p_resp, 'الرصيد السابق')

            pdf_resp = self.client.get(reverse(pdf_url_name, args=[obj.pk]))
            self.assertEqual(pdf_resp.status_code, 200)
            self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')

        # Verify Sales Order detail action menu matches list view PDF modal trigger and ordering
        detail_resp = self.client.get(reverse('sales_order_detail', args=[so.pk]))
        self.assertEqual(detail_resp.status_code, 200)
        detail_html = detail_resp.content.decode('utf-8')
        pdf_call = f"openOrderPdfModal('{reverse('sales_order_pdf', args=[so.pk])}'"
        print_href = f"href=\"{reverse('sales_order_print', args=[so.pk])}\""
        self.assertIn('toggleDetailActionMenu(this, event)', detail_html)
        self.assertIn(pdf_call, detail_html)
        self.assertIn(print_href, detail_html)
        self.assertLess(detail_html.index(pdf_call), detail_html.index(print_href))
