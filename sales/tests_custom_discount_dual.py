from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area
from purchases.models import PurchaseOrder
from sales.models import SalesOrder

User = get_user_model()


class DualCustomDiscountOrderTests(TestCase):
    """
    Verifies bidirectional custom order discount (percentage % <-> money amount EGP)
    across all 4 order views (Sales Create/Edit, Purchases Create/Edit) and domain services.
    """

    def setUp(self):
        self.sa = User.objects.create_superuser(
            username='sa_dual_disc',
            email='sa_dual_disc@wea.test',
            password='Password123!',
            name='Super Admin',
        )
        self.area = Area.objects.create(name='القاهرة خصم', code='CAI_DUAL')
        self.brick = Area.objects.create(name='مدينة نصر خصم', code='NSR_DUAL', parent=self.area)
        self.customer = Contact.objects.create(
            name='صيدلية الاختبار للخصم',
            code='CUST_DUAL_1',
            is_customer=True,
            status='customer',
            area=self.area,
            brick=self.brick,
            account_type='Pharmacy',
        )
        self.supplier = Contact.objects.create(
            name='مورد الاختبار للخصم',
            code='SUP_DUAL_1',
            is_supplier=True,
            status='customer',
            area=self.area,
            brick=self.brick,
            account_type='Distributor',
        )
        self.wh = Warehouse.objects.create(name='مخزن اختبار الخصم', area=self.area, is_active=True)
        self.cat = ProductCategory.objects.create(name='فئة اختبار خصم')
        self.product = Product.objects.create(
            name='دواء اختبار خصم',
            sku_code='SKU_DUAL_01',
            category=self.cat,
            retail_price=Decimal('100.00'),
            default_purchase_cost=Decimal('50.00'),
            is_active=True,
            sellable=True,
        )
        InventoryStock.objects.create(
            warehouse=self.wh,
            product=self.product,
            qty_on_hand=Decimal('100.00'),
            qty_reserved=Decimal('0.00'),
            product_cost=Decimal('50.00'),
        )
        self.client.force_login(self.sa)
        self.today_str = timezone.localdate().isoformat()

    def test_all_four_order_forms_render_dual_discount_inputs(self):
        # 1. Sales Create & Purchase Create
        for url_name in ('sales_order_create', 'purchase_order_create'):
            res = self.client.get(reverse(url_name))
            self.assertEqual(res.status_code, 200)
            html = res.content.decode('utf-8')
            self.assertIn('name="custom_discount_percentage"', html)
            self.assertIn('name="custom_discount_amount"', html)
            self.assertIn('name="custom_discount_mode"', html)
            self.assertIn('order_form_calc.js', html)

        # Create one SO and one PO to check Edit views
        so = self._create_so_via_post(mode='amount', amount='100.00', pct='33.33')
        po = self._create_po_via_post(mode='amount', amount='100.00', pct='33.33')

        for url_name, pk in (('sales_order_edit', so.pk), ('purchase_order_edit', po.pk)):
            res = self.client.get(reverse(url_name, args=[pk]))
            self.assertEqual(res.status_code, 200)
            html = res.content.decode('utf-8')
            self.assertIn('name="custom_discount_percentage"', html)
            self.assertIn('name="custom_discount_amount"', html)
            self.assertIn('name="custom_discount_mode"', html)
            self.assertIn('value="100.00"', html)
            self.assertIn('value="33.33"', html)

    def _create_so_via_post(self, *, mode='percentage', pct='0.00', amount='0.00', qty='3', price='100.00'):
        res = self.client.post(reverse('sales_order_create'), {
            'customer': str(self.customer.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': mode,
            'custom_discount_percentage': pct,
            'custom_discount_amount': amount,
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': [qty],
            'unit_price[]': [price],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res.status_code, 302)
        return SalesOrder.objects.order_by('-id').first()

    def _create_po_via_post(self, *, mode='percentage', pct='0.00', amount='0.00', qty='3', price='100.00'):
        res = self.client.post(reverse('purchase_order_create'), {
            'supplier': str(self.supplier.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': mode,
            'custom_discount_percentage': pct,
            'custom_discount_amount': amount,
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': [qty],
            'unit_price[]': [price],
            'batch_number[]': [''],
            'expiry_date[]': [''],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res.status_code, 302)
        return PurchaseOrder.objects.order_by('-id').first()

    def test_sales_order_create_and_edit_exact_amount_and_percentage_modes(self):
        # Create with exact money discount: 100.00 off 300.00 -> exact 100.00 (no 99.99 drift), pct=33.33%, grand=200.00
        so = self._create_so_via_post(mode='amount', amount='100.00', pct='0.00')
        self.assertEqual(so.subtotal, Decimal('300.00'))
        self.assertEqual(so.custom_discount_amount, Decimal('100.00'))
        self.assertEqual(so.custom_discount_percentage, Decimal('33.33'))
        self.assertEqual(so.grand_total, Decimal('200.00'))

        # Edit to percentage mode: 15% off 400.00 -> amount=60.00, grand=340.00
        res_edit_pct = self.client.post(reverse('sales_order_edit', args=[so.pk]), {
            'customer': str(self.customer.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': 'percentage',
            'custom_discount_percentage': '15.00',
            'custom_discount_amount': '100.00',
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['4'],
            'unit_price[]': ['100.00'],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res_edit_pct.status_code, 302)
        so.refresh_from_db()
        self.assertEqual(so.custom_discount_percentage, Decimal('15.00'))
        self.assertEqual(so.custom_discount_amount, Decimal('60.00'))
        self.assertEqual(so.grand_total, Decimal('340.00'))

        # Edit back to exact amount mode: 75.00 off 400.00 -> pct=18.75%, grand=325.00
        res_edit_amt = self.client.post(reverse('sales_order_edit', args=[so.pk]), {
            'customer': str(self.customer.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': 'amount',
            'custom_discount_percentage': '15.00',
            'custom_discount_amount': '75.00',
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['4'],
            'unit_price[]': ['100.00'],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res_edit_amt.status_code, 302)
        so.refresh_from_db()
        self.assertEqual(so.custom_discount_amount, Decimal('75.00'))
        self.assertEqual(so.custom_discount_percentage, Decimal('18.75'))
        self.assertEqual(so.grand_total, Decimal('325.00'))

    def test_purchase_order_create_and_edit_exact_amount_and_percentage_modes(self):
        # Create with exact money discount: 100.00 off 300.00 -> exact 100.00, pct=33.33%, grand=200.00
        po = self._create_po_via_post(mode='amount', amount='100.00', pct='0.00')
        self.assertEqual(po.subtotal, Decimal('300.00'))
        self.assertEqual(po.custom_discount_amount, Decimal('100.00'))
        self.assertEqual(po.custom_discount_percentage, Decimal('33.33'))
        self.assertEqual(po.grand_total, Decimal('200.00'))

        # Edit to percentage mode: 20% off 500.00 -> amount=100.00, grand=400.00
        res_edit_pct = self.client.post(reverse('purchase_order_edit', args=[po.pk]), {
            'supplier': str(self.supplier.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': 'percentage',
            'custom_discount_percentage': '20.00',
            'custom_discount_amount': '50.00',
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['5'],
            'unit_price[]': ['100.00'],
            'batch_number[]': [''],
            'expiry_date[]': [''],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res_edit_pct.status_code, 302)
        po.refresh_from_db()
        self.assertEqual(po.custom_discount_percentage, Decimal('20.00'))
        self.assertEqual(po.custom_discount_amount, Decimal('100.00'))
        self.assertEqual(po.grand_total, Decimal('400.00'))

        # Edit back to exact amount mode: 125.00 off 500.00 -> pct=25.00%, grand=375.00
        res_edit_amt = self.client.post(reverse('purchase_order_edit', args=[po.pk]), {
            'supplier': str(self.supplier.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': 'amount',
            'custom_discount_percentage': '20.00',
            'custom_discount_amount': '125.00',
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['5'],
            'unit_price[]': ['100.00'],
            'batch_number[]': [''],
            'expiry_date[]': [''],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res_edit_amt.status_code, 302)
        po.refresh_from_db()
        self.assertEqual(po.custom_discount_amount, Decimal('125.00'))
        self.assertEqual(po.custom_discount_percentage, Decimal('25.00'))
        self.assertEqual(po.grand_total, Decimal('375.00'))

    def test_custom_discount_amount_exceeding_items_net_rejected_on_sales_and_purchases(self):
        # Sales order: 350.00 discount on 300.00 subtotal -> rejected, zero order created, form_data preserved
        res_so = self.client.post(reverse('sales_order_create'), {
            'customer': str(self.customer.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': 'amount',
            'custom_discount_percentage': '0.00',
            'custom_discount_amount': '350.00',
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['3'],
            'unit_price[]': ['100.00'],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res_so.status_code, 200)
        self.assertEqual(SalesOrder.objects.count(), 0)
        self.assertContains(res_so, '350.00')

        # Purchase order: 350.00 discount on 300.00 subtotal -> rejected (400), zero order created, form_data preserved
        res_po = self.client.post(reverse('purchase_order_create'), {
            'supplier': str(self.supplier.pk),
            'warehouse': str(self.wh.pk),
            'order_date': self.today_str,
            'custom_discount_mode': 'amount',
            'custom_discount_percentage': '0.00',
            'custom_discount_amount': '350.00',
            'shipping_fees': '0.00',
            'product_id[]': [str(self.product.pk)],
            'quantity[]': ['3'],
            'unit_price[]': ['100.00'],
            'batch_number[]': [''],
            'expiry_date[]': [''],
            'discount_percentage[]': ['0.00'],
            'tax_percentage[]': ['0.00'],
        })
        self.assertEqual(res_po.status_code, 400)
        self.assertEqual(PurchaseOrder.objects.count(), 0)
        self.assertContains(res_po, '350.00', status_code=400)
