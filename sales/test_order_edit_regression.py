import datetime
from decimal import Decimal

from django.contrib.admin.sites import AdminSite
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area
from sales.admin import (
    SalesOrderAdmin,
    SalesOrderItemInline,
    SalesReturnOrderAdmin,
    SalesReturnOrderItemInline,
)
from sales.models import (
    CustomerAccount,
    SalesOrder,
    SalesOrderItem,
    SalesReturnOrder,
    SalesReturnOrderItem,
)
from sales.services import SalesOrderService, SalesReturnOrderService


@override_settings(LANGUAGE_CODE='ar', USE_L10N=True)
class SalesOrderAndReturnEditRegressionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.rf = RequestFactory()
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام', 'is_super': True, 'is_active': True},
        )
        self.admin = User.objects.create_superuser(
            username='sales_reg@example.com',
            email='sales_reg@example.com',
            password='Password123!',
            role=self.super_role,
        )
        self.gov = Area.objects.create(name='القاهرة', code='CAI-SR', area_type='governorate')
        self.brick = Area.objects.create(name='المعادي', code='MAD-SR', area_type='subarea', parent=self.gov)
        self.customer = Contact.objects.create(
            name='صيدلية النور',
            code='CUST-SR-1',
            is_customer=True,
            status='customer',
            area=self.gov,
            brick=self.brick,
        )
        self.warehouse = Warehouse.objects.create(name='مخزن القاهرة', code='WH-SR-1', area=self.gov)
        self.cat = ProductCategory.objects.create(name='أدوية')
        self.product = Product.objects.create(
            name='باراسيتامول 500',
            sku_code='P-SR-1',
            category=self.cat,
            retail_price=Decimal('125.50'),
            default_purchase_cost=Decimal('80.00'),
            tax_percentage=Decimal('14.00'),
        )
        InventoryStock.objects.create(
            warehouse=self.warehouse,
            product=self.product,
            qty_on_hand=Decimal('100.00'),
            qty_reserved=Decimal('0.00'),
        )
        self.client.force_login(self.admin)

    def test_sales_order_edit_arabic_dot_decimals_tax_preservation_and_discount_zero_reset(self):
        order = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                'product': self.product,
                'quantity': 4,
                'unit_price': Decimal('125.50'),
                'discount_percentage': Decimal('10.00'),
                'tax_percentage': Decimal('14.00'),
            }],
            shipping_fees=Decimal('25.75'),
            custom_discount_percentage=Decimal('5.00'),
            user=self.admin,
        )
        resp = self.client.get(reverse('sales_order_edit', args=[order.pk]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        # Dot decimals, never Arabic comma decimals in inputs/JSON
        self.assertIn('125.50', html)
        self.assertIn('value="25.75"', html)
        self.assertIn('value="5.00"', html)
        self.assertNotIn('value="125,50"', html)
        self.assertNotIn('value="25,75"', html)

        # Round-trip edit: reset both item discount and order discount to 0, keep price & shipping
        post_resp = self.client.post(
            reverse('sales_order_edit', args=[order.pk]),
            {
                'customer': self.customer.pk,
                'source_warehouse': self.warehouse.pk,
                'order_date': str(order.order_date),
                'due_date': str(timezone.localdate() + datetime.timedelta(days=15)),
                'shipping_fees': '25.75',
                'custom_discount_percentage': '0',
                'notes': 'تعديل بعد تصفير الخصم',
                'product_id[]': [str(self.product.pk)],
                'quantity[]': ['4'],
                'unit_price[]': ['125.50'],
                'discount_percentage[]': ['0'],
                'tax_percentage[]': ['14.00'],
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        order.refresh_from_db()
        item = order.items.get()
        self.assertEqual(item.discount_percentage, Decimal('0.00'))
        self.assertEqual(item.discount_amount, Decimal('0.00'))
        self.assertEqual(item.tax_percentage, Decimal('14.00'))
        self.assertEqual(order.custom_discount_percentage, Decimal('0.00'))
        self.assertEqual(order.custom_discount_amount, Decimal('0.00'))
        # 4 * 125.50 = 502.00; tax 14% = 70.28; shipping = 25.75 => 598.03
        self.assertEqual(order.grand_total, Decimal('598.03'))

    def test_standalone_sales_return_edit_and_linked_price_lock(self):
        # 1. Historical standalone sales return (sales_order=None)
        standalone = SalesReturnOrder.objects.create(
            customer=self.customer,
            target_warehouse=self.warehouse,
            sales_order=None,
            status='settled',
            created_by=self.admin,
        )
        SalesReturnOrderItem.objects.create(
            order=standalone,
            product=self.product,
            quantity=Decimal('2'),
            unit_price=Decimal('100.50'),
            discount_percentage=Decimal('5.00'),
            tax_percentage=Decimal('14.00'),
            condition='resalable',
            expiry_date=datetime.date(2027, 6, 30),
        )
        standalone.recalculate_totals()
        get_resp = self.client.get(reverse('sales_return_order_edit', args=[standalone.pk]))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode('utf-8')
        self.assertIn('100.50', html)
        self.assertIn('2027-06-30', html)

        # Compatibility URL alias works too
        alias_resp = self.client.get(f'/sales-return-orders/{standalone.pk}/edit/')
        self.assertEqual(alias_resp.status_code, 200)

        post_resp = self.client.post(
            reverse('sales_return_order_edit', args=[standalone.pk]),
            {
                'reason': 'تعديل مرتجع مستقل',
                'product_id[]': [str(self.product.pk)],
                'quantity[]': ['3'],
                'unit_price[]': ['110.25'],
                'discount_percentage[]': ['0'],
                'tax_percentage[]': ['14.00'],
                'condition[]': ['resalable'],
                'expiry_date[]': ['2027-06-30'],
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        standalone.refresh_from_db()
        s_item = standalone.items.get()
        self.assertEqual(s_item.quantity, 3)
        self.assertEqual(s_item.unit_price, Decimal('110.25'))
        self.assertEqual(s_item.expiry_date, datetime.date(2027, 6, 30))

        # 2. Linked sales return: Decision 2 locks price/discount/tax to original order
        order = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                'product': self.product,
                'quantity': 5,
                'unit_price': Decimal('120.00'),
                'discount_percentage': Decimal('10.00'),
                'tax_percentage': Decimal('14.00'),
            }],
            user=self.admin,
        )
        orig_order_item = order.items.first()
        orig_order_item.tax_percentage = Decimal('14.00')
        orig_order_item.save()
        linked = SalesReturnOrderService.create_return_order(
            customer=self.customer,
            warehouse=self.warehouse,
            items_data=[{
                'original_item_id': orig_order_item.id,
                'product': self.product,
                'quantity': 1,
                'unit_price': Decimal('120.00'),
                'discount_percentage': Decimal('10.00'),
                'tax_percentage': Decimal('14.00'),
                'condition': 'resalable',
            }],
            sales_order=order,
            user=self.admin,
        )
        # Attempt to tamper price/discount/tax on linked return -> locked to orig_item
        SalesReturnOrderService.update_return_order(
            linked,
            items_data=[{
                'original_item_id': orig_order_item.id,
                'product': self.product,
                'quantity': 2,
                'unit_price': Decimal('999.00'),
                'discount_percentage': Decimal('0.00'),
                'tax_percentage': Decimal('0.00'),
                'condition': 'resalable',
            }],
            user=self.admin,
        )
        linked.refresh_from_db()
        l_item = linked.items.get()
        self.assertEqual(l_item.quantity, 2)
        self.assertEqual(l_item.unit_price, Decimal('120.00'))
        self.assertEqual(l_item.discount_percentage, Decimal('10.00'))
        self.assertEqual(l_item.tax_percentage, Decimal('14.00'))

    def test_sales_admin_protects_financial_fields_and_inlines(self):
        site = AdminSite()
        req = self.rf.get('/admin/')
        req.user = self.admin
        so_admin = SalesOrderAdmin(SalesOrder, site)
        sr_admin = SalesReturnOrderAdmin(SalesReturnOrder, site)
        self.assertFalse(so_admin.has_add_permission(req))
        self.assertFalse(sr_admin.has_add_permission(req))
        self.assertIn('grand_total', so_admin.get_readonly_fields(req))
        self.assertIn('source_warehouse', so_admin.get_readonly_fields(req))
        self.assertIn('grand_total', sr_admin.get_readonly_fields(req))
        so_inline = SalesOrderItemInline(SalesOrder, site)
        sr_inline = SalesReturnOrderItemInline(SalesReturnOrder, site)
        self.assertFalse(so_inline.has_add_permission(req))
        self.assertFalse(so_inline.has_change_permission(req))
        self.assertFalse(so_inline.has_delete_permission(req))
        self.assertFalse(sr_inline.has_add_permission(req))
        self.assertFalse(sr_inline.has_change_permission(req))
        self.assertFalse(sr_inline.has_delete_permission(req))
