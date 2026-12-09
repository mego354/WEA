import datetime
from decimal import Decimal

from django.contrib.admin.sites import AdminSite
from django.core.exceptions import ValidationError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import Area
from purchases.admin import (
    PurchaseOrderAdmin,
    PurchaseOrderItemInline,
    PurchaseReturnOrderAdmin,
    PurchaseReturnOrderItemInline,
)
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from treasury.models import Vault, VendorAccount, VendorInstallment, VendorTransaction
from treasury.services import TreasuryService


@override_settings(LANGUAGE_CODE='ar', USE_L10N=True)
class PurchaseOrderAndReturnEditRegressionTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.rf = RequestFactory()
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام', 'is_super': True, 'is_active': True},
        )
        self.admin = User.objects.create_superuser(
            username='po_reg@example.com',
            email='po_reg@example.com',
            password='Password123!',
            role=self.super_role,
        )
        self.gov = Area.objects.create(name='القاهرة', code='CAI-PR', area_type='governorate')
        self.supplier = Contact.objects.create(
            name='شركة الدواء المتحدة',
            code='SUP-PR-1',
            is_supplier=True,
            status='customer',
            area=self.gov,
        )
        self.warehouse = Warehouse.objects.create(name='مخزن المشتريات', code='WH-PR-1', area=self.gov)
        self.vault = Vault.objects.create(
            name='خزنة رئيسية',
            vault_type='cash',
            current_balance=Decimal('50000.00'),
        )
        self.cat = ProductCategory.objects.create(name='أدوية')
        self.product = Product.objects.create(
            name='أموكسيسيلين 500',
            sku_code='P-PR-1',
            category=self.cat,
            retail_price=Decimal('80.50'),
            default_purchase_cost=Decimal('50.25'),
            tax_percentage=Decimal('14.00'),
        )
        self.client.force_login(self.admin)

    def test_purchase_order_edit_with_payments_returns_and_vendor_tx_integrity(self):
        order = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                'product': self.product,
                'quantity': 10,
                'unit_price': Decimal('50.25'),
                'discount_percentage': Decimal('10.00'),
                'tax_percentage': Decimal('14.00'),
            }],
            shipping_fees=Decimal('30.50'),
            custom_discount_percentage=Decimal('5.00'),
            due_date=timezone.localdate() + datetime.timedelta(days=30),
            user=self.admin,
        )
        # Superadmin auto-approves & posts stock + ledger on create_order
        order.refresh_from_db()
        invoice_tx = order.get_posted_invoice_transaction()
        self.assertIsNotNone(invoice_tx)

        # Record 1 cleared payment + 1 reversed payment
        p1 = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal('200.00'),
            purchase_order=order,
            user=self.admin,
        )
        p2 = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal('150.00'),
            purchase_order=order,
            user=self.admin,
        )
        TreasuryService.reverse_vendor_payment(p2, reason='عكس دفعة اختبار', user=self.admin)
        payment_debit_tx = VendorTransaction.objects.filter(
            purchase_order=order, transaction_type='debit', reason='purchase_payments', is_reversed=False
        ).first()
        self.assertIsNotNone(payment_debit_tx)
        orig_payment_debit = payment_debit_tx.debit

        # Record an active linked purchase return of qty=2
        ret = PurchaseReturnOrderService.create_return_order(
            supplier=self.supplier,
            warehouse=self.warehouse,
            items_data=[{
                'product': self.product,
                'quantity': 2,
                'unit_price': Decimal('50.25'),
                'tax_percentage': Decimal('14.00'),
                'expiry_date': datetime.date(2028, 1, 15),
            }],
            purchase_order=order,
            user=self.admin,
        )
        # GET edit page under Arabic locale -> dot decimals, no crash
        get_resp = self.client.get(reverse('purchase_order_edit', args=[order.pk]))
        self.assertEqual(get_resp.status_code, 200)
        html = get_resp.content.decode('utf-8')
        self.assertIn('value="50.25"', html)
        self.assertIn('value="30.50"', html)
        self.assertNotIn('value="50,25"', html)

        # Reducing qty below already returned qty (2) must fail
        with self.assertRaises(ValidationError):
            PurchaseOrderService.update_order(
                order,
                supplier=self.supplier,
                target_warehouse=self.warehouse,
                order_date=order.order_date,
                items_data=[{
                    'product': self.product,
                    'quantity': 1,
                    'unit_price': Decimal('50.25'),
                    'discount_percentage': Decimal('0.00'),
                    'tax_percentage': Decimal('14.00'),
                }],
                user=self.admin,
            )

        # Valid edit: reset discounts to 0, qty=12 -> must NOT overwrite payment debit tx
        post_resp = self.client.post(
            reverse('purchase_order_edit', args=[order.pk]),
            {
                'supplier': self.supplier.pk,
                'warehouse': self.warehouse.pk,
                'order_date': str(order.order_date),
                'due_date': str(timezone.localdate() + datetime.timedelta(days=45)),
                'shipping_fees': '30.50',
                'custom_discount_percentage': '0',
                'notes': 'تعديل أمر شراء بعد الدفع',
                'product_id[]': [str(self.product.pk)],
                'quantity[]': ['12'],
                'unit_price[]': ['50.25'],
                'discount_percentage[]': ['0'],
                'tax_percentage[]': ['14.00'],
            },
        )
        self.assertEqual(post_resp.status_code, 302)
        order.refresh_from_db()
        item = order.items.get()
        self.assertEqual(item.discount_percentage, Decimal('0.00'))
        self.assertEqual(item.discount_amount, Decimal('0.00'))
        self.assertEqual(order.custom_discount_amount, Decimal('0.00'))
        # Payment debit transaction remained untouched
        payment_debit_tx.refresh_from_db()
        self.assertEqual(payment_debit_tx.debit, orig_payment_debit)
        # Purchase credit transaction updated to new grand_total
        invoice_tx.refresh_from_db()
        self.assertEqual(invoice_tx.credit, order.grand_total)
        # VendorInstallment synced if present
        inst = VendorInstallment.objects.filter(transaction__purchase_order=order).first()
        if inst:
            self.assertEqual(inst.total_amount, order.grand_total)

        # Purchase return edit GET + compatibility alias + Decision 2 price lock
        pr_get = self.client.get(reverse('purchase_return_order_edit', args=[ret.pk]))
        self.assertEqual(pr_get.status_code, 200)
        self.assertIn('2028-01-15', pr_get.content.decode('utf-8'))
        alias_resp = self.client.get(f'/purchase-return-orders/{ret.pk}/edit/')
        self.assertEqual(alias_resp.status_code, 200)

        PurchaseReturnOrderService.update_return_order(
            ret,
            items_data=[{
                'product': self.product,
                'quantity': 3,
                'unit_price': Decimal('999.00'),
                'tax_percentage': Decimal('0.00'),
                'expiry_date': datetime.date(2028, 1, 15),
            }],
            user=self.admin,
        )
        ret.refresh_from_db()
        ret_item = ret.items.get()
        self.assertEqual(ret_item.quantity, 3)
        self.assertEqual(ret_item.unit_price, Decimal('50.25'))
        self.assertEqual(ret_item.tax_percentage, Decimal('14.00'))
        self.assertEqual(ret_item.product_expiry_date, datetime.date(2028, 1, 15))

    def test_purchase_order_edit_invalid_post_returns_400_and_preserves_data(self):
        order = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{
                'product': self.product,
                'quantity': 5,
                'unit_price': Decimal('50.25'),
            }],
            user=self.admin,
        )
        resp = self.client.post(
            reverse('purchase_order_edit', args=[order.pk]),
            {
                'supplier': self.supplier.pk,
                'warehouse': self.warehouse.pk,
                'order_date': str(order.order_date),
                'shipping_fees': 'not-a-number',
                'custom_discount_percentage': '0',
                'notes': 'ملاحظة محفوظة',
                'product[]': [str(self.product.pk)],
                'quantity[]': ['5'],
                'unit_price[]': ['50.25'],
                'discount_percentage[]': ['0'],
                'tax_percentage[]': ['14.00'],
            },
        )
        self.assertEqual(resp.status_code, 400)
        self.assertIn('ملاحظة محفوظة', resp.content.decode('utf-8'))

    def test_purchases_admin_protects_financial_fields_and_inlines(self):
        site = AdminSite()
        req = self.rf.get('/admin/')
        req.user = self.admin
        po_admin = PurchaseOrderAdmin(PurchaseOrder, site)
        pr_admin = PurchaseReturnOrderAdmin(PurchaseReturnOrder, site)
        self.assertFalse(po_admin.has_add_permission(req))
        self.assertFalse(pr_admin.has_add_permission(req))
        self.assertIn('grand_total', po_admin.get_readonly_fields(req))
        self.assertIn('target_warehouse', po_admin.get_readonly_fields(req))
        self.assertIn('grand_total', pr_admin.get_readonly_fields(req))
        po_inline = PurchaseOrderItemInline(PurchaseOrder, site)
        pr_inline = PurchaseReturnOrderItemInline(PurchaseReturnOrder, site)
        self.assertFalse(po_inline.has_add_permission(req))
        self.assertFalse(po_inline.has_change_permission(req))
        self.assertFalse(po_inline.has_delete_permission(req))
        self.assertFalse(pr_inline.has_add_permission(req))
        self.assertFalse(pr_inline.has_change_permission(req))
        self.assertFalse(pr_inline.has_delete_permission(req))
