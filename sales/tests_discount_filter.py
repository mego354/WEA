import io
from decimal import Decimal

import openpyxl
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import Area
from sales.models import SalesOrder


class SalesOrderDiscountPercentageFilterTests(TestCase):
    """
    Phase 4 Regression Suite for the `/sales/` Total Discount Percentage Range Filter
    (`discount_pct_min` .. `discount_pct_max`).

    Formula:
      total_discount_pct = ((items_discount_total + custom_discount_amount) / subtotal) * 100
      or 0.00% when subtotal <= 0.
    """

    def setUp(self):
        self.area_cai = Area.objects.create(name='القاهرة خصم', code='DISC_CAI', area_type='governorate')
        self.brick_nasr = Area.objects.create(name='مدينة نصر خصم', code='DISC_NASR', parent=self.area_cai, area_type='subarea')
        self.area_alex = Area.objects.create(name='الإسكندرية خصم', code='DISC_ALEX', area_type='governorate')
        self.brick_smouha = Area.objects.create(name='سموحة خصم', code='DISC_SMOUHA', parent=self.area_alex, area_type='subarea')

        self.super_role = Role.objects.get(name='superadmin')
        self.rep_role = Role.objects.get(name='rep')

        self.admin = User.objects.create_superuser(
            username='disc_admin', email='disc_admin@example.com', password='Password123!', role=self.super_role
        )
        self.rep = User.objects.create_user(
            username='disc_rep', email='disc_rep@example.com', password='Password123!', role=self.rep_role
        )
        self.rep.assigned_areas.add(self.area_cai, self.brick_nasr)

        self.wh = Warehouse.objects.create(name='مخزن خصم', area=self.area_cai, is_active=True)
        self.cust_cai = Contact.objects.create(
            name='صيدلية القاهرة للخصم', is_customer=True, status='customer',
            area=self.area_cai, brick=self.brick_nasr, created_by=self.admin,
        )
        self.cust_alex = Contact.objects.create(
            name='صيدلية الإسكندرية للخصم', is_customer=True, status='customer',
            area=self.area_alex, brick=self.brick_smouha, created_by=self.admin,
        )

        today = timezone.localdate()
        # 1. 0% discount (subtotal=1000, disc=0)
        self.o_zero = SalesOrder.objects.create(
            customer=self.cust_cai, source_warehouse=self.wh, order_date=today,
            subtotal=Decimal('1000.00'), items_discount_total=Decimal('0.00'),
            custom_discount_amount=Decimal('0.00'), grand_total=Decimal('1000.00'),
            status='delivered', created_by=self.rep,
        )
        # 2. subtotal=0 (treated as 0.00%)
        self.o_zero_sub = SalesOrder.objects.create(
            customer=self.cust_cai, source_warehouse=self.wh, order_date=today,
            subtotal=Decimal('0.00'), items_discount_total=Decimal('0.00'),
            custom_discount_amount=Decimal('0.00'), grand_total=Decimal('0.00'),
            status='delivered', created_by=self.admin,
        )
        # 3. Line-item discount only: 10.5% (105 / 1000)
        self.o_item_10_5 = SalesOrder.objects.create(
            customer=self.cust_cai, source_warehouse=self.wh, order_date=today,
            subtotal=Decimal('1000.00'), items_discount_total=Decimal('105.00'),
            custom_discount_amount=Decimal('0.00'), grand_total=Decimal('895.00'),
            status='delivered', created_by=self.rep,
        )
        # 4. Invoice custom discount only: 20% (200 / 1000)
        self.o_custom_20 = SalesOrder.objects.create(
            customer=self.cust_cai, source_warehouse=self.wh, order_date=today,
            subtotal=Decimal('1000.00'), items_discount_total=Decimal('0.00'),
            custom_discount_percentage=Decimal('20.00'), custom_discount_amount=Decimal('200.00'),
            grand_total=Decimal('800.00'), status='delivered', created_by=self.admin,
        )
        # 5. Combined line-item (150) + custom (100) = 250 / 1000 = 25.00%
        self.o_combined_25 = SalesOrder.objects.create(
            customer=self.cust_cai, source_warehouse=self.wh, order_date=today,
            subtotal=Decimal('1000.00'), items_discount_total=Decimal('150.00'),
            custom_discount_amount=Decimal('100.00'), grand_total=Decimal('750.00'),
            status='delivered', created_by=self.admin,
        )
        # 6. Out-of-scope Alex order with 35% discount (350 / 1000)
        self.o_alex_35 = SalesOrder.objects.create(
            customer=self.cust_alex, source_warehouse=self.wh, order_date=today,
            subtotal=Decimal('1000.00'), items_discount_total=Decimal('350.00'),
            custom_discount_amount=Decimal('0.00'), grand_total=Decimal('650.00'),
            status='delivered', created_by=self.admin,
        )

    def _order_ids(self, resp):
        return {o.id for o in resp.context['orders']}

    def test_min_only_max_only_and_combined_range(self):
        c = Client()
        c.force_login(self.admin)

        # Min only (>= 20%) -> 20%, 25%, 35%
        r_min = c.get(reverse('sales_orders_list'), {'discount_pct_min': '20'})
        self.assertEqual(r_min.status_code, 200)
        self.assertEqual(self._order_ids(r_min), {self.o_custom_20.id, self.o_combined_25.id, self.o_alex_35.id})

        # Max only (<= 10.5%) -> 0%, subtotal=0 (0%), 10.5%
        r_max = c.get(reverse('sales_orders_list'), {'discount_pct_max': '10.5'})
        self.assertEqual(r_max.status_code, 200)
        self.assertEqual(self._order_ids(r_max), {self.o_zero.id, self.o_zero_sub.id, self.o_item_10_5.id})

        # Combined range (10.5% to 25%) -> 10.5%, 20%, 25%
        r_range = c.get(reverse('sales_orders_list'), {'discount_pct_min': '10.5', 'discount_pct_max': '25'})
        self.assertEqual(r_range.status_code, 200)
        self.assertEqual(self._order_ids(r_range), {self.o_item_10_5.id, self.o_custom_20.id, self.o_combined_25.id})
        # KPI total_orders and total_value match filtered orders (895 + 800 + 750 = 2445)
        self.assertEqual(r_range.context['stats']['total_orders'], 3)
        self.assertEqual(r_range.context['stats']['total_value'], Decimal('2445.00'))

    def test_arabic_indic_numerals_and_invalid_bounds(self):
        c = Client()
        c.force_login(self.admin)

        # Arabic-Indic numerals: ١٠.٥ to ٢٥
        r_ar = c.get(reverse('sales_orders_list'), {'discount_pct_min': '١٠.٥', 'discount_pct_max': '٢٥'})
        self.assertEqual(r_ar.status_code, 200)
        self.assertEqual(self._order_ids(r_ar), {self.o_item_10_5.id, self.o_custom_20.id, self.o_combined_25.id})

        # min > max returns 0 orders cleanly (no crash)
        r_inverted = c.get(reverse('sales_orders_list'), {'discount_pct_min': '40', 'discount_pct_max': '10'})
        self.assertEqual(r_inverted.status_code, 200)
        self.assertEqual(self._order_ids(r_inverted), set())

        # Invalid, negative, and >100 values are ignored gracefully (no 500)
        for bad_params in (
            {'discount_pct_min': 'abc'},
            {'discount_pct_min': '-5'},
            {'discount_pct_max': '150'},
        ):
            r_bad = c.get(reverse('sales_orders_list'), bad_params)
            self.assertEqual(r_bad.status_code, 200)
            self.assertEqual(len(self._order_ids(r_bad)), 6)

    def test_hidden_search_preservation_active_chips_and_export_parity(self):
        c = Client()
        c.force_login(self.admin)

        resp = c.get(reverse('sales_orders_list'), {'discount_pct_min': '15', 'discount_pct_max': '30'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '<input type="hidden" name="discount_pct_min" value="15">')
        self.assertContains(resp, '<input type="hidden" name="discount_pct_max" value="30">')
        self.assertContains(resp, 'الحد الأدنى لنسبة الخصم')
        self.assertContains(resp, 'الحد الأقصى لنسبة الخصم')

        # Excel export respects the exact same discount range (20% and 25% orders only)
        xl = c.get(reverse('sales_orders_export'), {'discount_pct_min': '15', 'discount_pct_max': '30'})
        self.assertEqual(xl.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(xl.content))
        ws = wb.active
        self.assertIsNone(ws.freeze_panes)
        # Rows 1-5 are title/meta/header; rows 6-7 are the 2 matching orders
        data_rows = [row for row in ws.iter_rows(min_row=6, values_only=True) if any(row)]
        self.assertEqual(len(data_rows), 2)

    def test_datascope_isolation_with_discount_filter(self):
        c = Client()
        c.force_login(self.rep)

        # Rep (OWN scope) created o_zero (0%) and o_item_10_5 (10.5%), NOT o_alex_35 (35%)
        r = c.get(reverse('sales_orders_list'), {'discount_pct_min': '10', 'discount_pct_max': '50'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self._order_ids(r), {self.o_item_10_5.id})
        self.assertNotIn(self.o_alex_35.id, self._order_ids(r))
