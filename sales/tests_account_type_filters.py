from decimal import Decimal
from io import StringIO

from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.models import Area, SalesSettings
from sales.models import SalesOrder, SalesReturnOrder
from sales.services import SalesOrderService, SalesReturnOrderService


class SalesAndReturnsAccountTypeFilterTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())
        SalesSettings.objects.update_or_create(id=1, defaults={'require_manager_approval': False})

        self.gov_cairo = Area.objects.create(code='GOV-CAI-F', name='القاهرة', area_type='governorate')
        self.brick_nasr = Area.objects.create(code='BRK-NSR-F', name='مدينة نصر', parent=self.gov_cairo, area_type='subarea')
        self.gov_giza = Area.objects.create(code='GOV-GIZ-F', name='الجيزة', area_type='governorate')
        self.brick_dokki = Area.objects.create(code='BRK-DOK-F', name='الدقي', parent=self.gov_giza, area_type='subarea')

        self.superadmin = User.objects.create_superuser(
            username='sa_filter', password='pw', email='sa_f@test.com',
            role=Role.objects.get(name=Role.ROLE_SUPERADMIN),
        )
        self.rep = User.objects.create_user(
            username='rep_filter', password='pw', email='rep_f@test.com',
            role=Role.objects.get(name=Role.ROLE_REP),
        )
        self.rep.assigned_areas.add(self.brick_nasr)

        self.wh = Warehouse.objects.create(name='مخزن فلاتر', is_active=True, area=self.gov_cairo)
        self.rep_wh = Warehouse.objects.filter(assigned_user=self.rep).first() or self.wh
        cat = ProductCategory.objects.create(name='أدوية فلاتر')
        self.prod = Product.objects.create(category=cat, name='دواء فلاتر', sku_code='SKU-FLT-1', retail_price=Decimal('100.00'))
        InventoryStock.objects.create(warehouse=self.wh, product=self.prod, qty_on_hand=500)
        if self.rep_wh.pk != self.wh.pk:
            InventoryStock.objects.create(warehouse=self.rep_wh, product=self.prod, qty_on_hand=500)

        self.c_clinic = Contact.objects.create(
            name='عيادة النور', is_customer=True, status='customer', account_type='Clinic',
            area=self.gov_cairo, brick=self.brick_nasr,
        )
        self.c_pharm = Contact.objects.create(
            name='صيدلية الشفاء', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov_cairo, brick=self.brick_nasr,
        )
        self.c_hosp = Contact.objects.create(
            name='مستشفى الجيزة', is_customer=True, status='customer', account_type='Hospital',
            area=self.gov_giza, brick=self.brick_dokki,
        )

        today = timezone.localdate()
        self.so_clinic = SalesOrderService.create_order(
            customer=self.c_clinic, source_warehouse=self.rep_wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': 2, 'unit_price': Decimal('100.00')}],
            user=self.rep,
        )
        self.so_pharm = SalesOrderService.create_order(
            customer=self.c_pharm, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': 3, 'unit_price': Decimal('100.00')}],
            user=self.superadmin,
        )
        self.so_hosp = SalesOrderService.create_order(
            customer=self.c_hosp, source_warehouse=self.wh, order_date=today,
            items_data=[{'product': self.prod, 'quantity': 4, 'unit_price': Decimal('100.00')}],
            user=self.superadmin,
        )

        self.sr_clinic = SalesReturnOrderService.create_return_order(
            sales_order=self.so_clinic, target_warehouse=self.rep_wh, order_date=today,
            items_data=[{'original_item': self.so_clinic.items.first(), 'product': self.prod, 'quantity': 1, 'unit_price': Decimal('100.00'), 'condition': 'resalable'}],
            user=self.rep,
        )
        self.sr_pharm = SalesReturnOrderService.create_return_order(
            sales_order=self.so_pharm, target_warehouse=self.wh, order_date=today,
            items_data=[{'original_item': self.so_pharm.items.first(), 'product': self.prod, 'quantity': 1, 'unit_price': Decimal('100.00'), 'condition': 'resalable'}],
            user=self.superadmin,
        )

    def test_sales_orders_single_multi_export_and_scope(self):
        self.client.force_login(self.superadmin)
        url = reverse('sales_orders_list')

        # Single selection
        resp = self.client.get(url, {'account_type': ['Clinic']})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'account-type-option" data-value="Clinic"')
        self.assertContains(resp, 'account-type-option" data-value="Pharmacy"')
        ids = [o.id for o in resp.context['orders']]
        self.assertEqual(ids, [self.so_clinic.id])
        self.assertEqual(resp.context['stats']['total_orders'], 1)

        # Multi selection + search preservation
        resp = self.client.get(url, {'account_type': ['Clinic', 'Pharmacy'], 'search': 'صيدلية'})
        self.assertEqual(resp.status_code, 200)
        ids = [o.id for o in resp.context['orders']]
        self.assertEqual(ids, [self.so_pharm.id])
        self.assertContains(resp, 'name="account_type" value="Clinic"')
        self.assertContains(resp, 'name="account_type" value="Pharmacy"')
        self.assertContains(resp, 'account-type-option" data-value="Clinic"')
        self.assertContains(resp, 'account-type-option" data-value="Pharmacy"')

        # Export matches filtered results
        exp = self.client.get(reverse('sales_orders_export'), {'account_type': ['Clinic']})
        self.assertEqual(exp.status_code, 200)
        self.assertIn('spreadsheetml', exp['Content-Type'])

        # DataScope isolation: Rep (OWN scope) cannot retrieve superadmin's Hospital order
        self.client.force_login(self.rep)
        resp_rep = self.client.get(url, {'account_type': ['Hospital']})
        self.assertEqual(resp_rep.status_code, 200)
        self.assertEqual(list(resp_rep.context['orders']), [])

    def test_sales_returns_single_multi_export_and_scope(self):
        self.client.force_login(self.superadmin)
        url = reverse('sales_return_orders_list')

        resp = self.client.get(url, {'account_type': ['Pharmacy']})
        self.assertEqual(resp.status_code, 200)
        ids = [r.id for r in resp.context['returns']]
        self.assertEqual(ids, [self.sr_pharm.id])
        self.assertEqual(resp.context['stats']['total_orders'], 1)

        resp_multi = self.client.get(url, {'account_type': ['Clinic', 'Pharmacy']})
        self.assertEqual(resp_multi.status_code, 200)
        self.assertEqual(set(r.id for r in resp_multi.context['returns']), {self.sr_clinic.id, self.sr_pharm.id})

        exp = self.client.get(reverse('sales_return_orders_export'), {'account_type': ['Clinic']})
        self.assertEqual(exp.status_code, 200)
        self.assertIn('spreadsheetml', exp['Content-Type'])

        # Rep cannot see superadmin's Pharmacy return
        self.client.force_login(self.rep)
        resp_rep = self.client.get(url, {'account_type': ['Pharmacy']})
        self.assertEqual(resp_rep.status_code, 200)
        self.assertEqual(list(resp_rep.context['returns']), [])
