from decimal import Decimal
from pathlib import Path
import re

from django.conf import settings
from django.template.loader import render_to_string
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from accounting.posting_service import AccountingSeedService
from catalog.models import Product, ProductCategory
from hr.models import CompanyBranch
from hr.services import HRSeedService
from inventory.models import Warehouse
from master_data.models import Area, ExpenseType
from treasury.models import Vault


class FormAndInputConsistencyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        HRSeedService.ensure_defaults()
        AccountingSeedService.ensure_chart_of_accounts()
        cls.super_role = Role.objects.get(name='superadmin')
        cls.admin = User.objects.create_superuser('form_admin', 'form_admin@example.com', 'Pass1234!', role=cls.super_role)
        cls.gov = Area.objects.create(name='القاهرة نماذج', code='FRM-CAI', area_type='governorate')
        cls.cat = ProductCategory.objects.create(name='أدوية نماذج', code='FRM-CAT')
        cls.prod = Product.objects.create(
            name='دواء قياسي',
            sku_code='FRM-001',
            category=cls.cat,
            retail_price=Decimal('12.50'),
            default_purchase_cost=Decimal('25.50'),
            tax_percentage=Decimal('14.00'),
        )
        cls.wh = Warehouse.objects.create(name='مخزن نماذج', code='FRM-WH', area=cls.gov)
        cls.branch = CompanyBranch.objects.create(
            code='FRM-BR', name='فرع النماذج', area=cls.gov,
            latitude=Decimal('30.044400'), longitude=Decimal('31.235700'),
        )
        cls.vault = Vault.objects.create(name='خزنة النماذج', vault_type='cash', current_balance=Decimal('5000.00'))

    def test_zero_native_confirm_or_alert_dialogs_across_templates(self):
        templates_dir = Path(settings.BASE_DIR) / 'templates'
        confirm_re = re.compile(r'\b(?:confirm|alert)\s*\(')
        hits = []
        for path in templates_dir.rglob('*.html'):
            text = path.read_text(encoding='utf-8')
            for lineno, line in enumerate(text.splitlines(), start=1):
                stripped = line.strip()
                if stripped.startswith('<!--') or stripped.startswith('{#') or stripped.startswith('//'):
                    continue
                if confirm_re.search(line):
                    hits.append(f"{path.relative_to(settings.BASE_DIR)}:{lineno}: {stripped[:80]}")
        self.assertEqual(hits, [], f"Native browser confirm()/alert() calls found: {hits}")

    def test_location_picker_renders_unlocalized_dot_decimals_under_arabic_locale(self):
        html = render_to_string('components/location_picker.html', {
            'picker_id': 'test_loc',
            'initial_lat': Decimal('30.044400'),
            'initial_lng': Decimal('31.235700'),
            'has_saved_location': True,
        })
        self.assertIn('value="30.044400"', html)
        self.assertIn('value="31.235700"', html)
        self.assertIn('Number("30.044400")', html)
        self.assertNotIn('30,0444', html)

    def test_hr_branch_edit_preserves_saved_gps_coordinates_and_map_height(self):
        self.client.force_login(self.admin)
        url = reverse('hr_settings_item_edit', args=['branches', self.branch.pk])
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'value="30.044400"')
        self.assertContains(res, 'value="31.235700"')
        self.assertContains(res, 'h-72')
        self.assertNotContains(res, '30,044400')

    def test_inventory_memo_create_renders_unlocalized_product_cost(self):
        self.client.force_login(self.admin)
        res = self.client.get(reverse('inventory_memo_create') + '?type=inward')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'Number("25.50')
        self.assertNotContains(res, 'Number("25,50')

    def test_product_edit_renders_unlocalized_prices_under_arabic_locale(self):
        self.client.force_login(self.admin)
        res = self.client.get(reverse('product_edit', args=[self.prod.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'value="12.50"')
        self.assertContains(res, 'value="25.50"')
        self.assertNotContains(res, 'value="12,50"')
        self.assertNotContains(res, 'value="25,50"')

    def test_expense_create_preserves_submitted_values_on_error_and_uses_shared_uploader(self):
        self.client.force_login(self.admin)
        et = ExpenseType.objects.filter(is_active=True).first()
        res_get = self.client.get(reverse('accounting_expense_create'))
        self.assertEqual(res_get.status_code, 200)
        self.assertContains(res_get, 'data-erp-uploader="1"')
        self.assertContains(res_get, 'data-erp-camera-trigger="1"')

        # Submit invalid negative/zero amount -> re-renders preserving description & reference
        res_post = self.client.post(reverse('accounting_expense_create'), {
            'expense_date': '2026-12-15',
            'expense_type': str(et.pk),
            'amount': '0',
            'payment_mode': 'paid_vault',
            'vault': str(self.vault.pk),
            'reference_number': 'REF-PRESERVE-99',
            'description': 'بيان مصروف محفوظ بعد الخطأ',
        })
        self.assertEqual(res_post.status_code, 200)
        self.assertContains(res_post, 'REF-PRESERVE-99')
        self.assertContains(res_post, 'بيان مصروف محفوظ بعد الخطأ')

    def test_login_preserves_entered_email_on_failure_and_bfcache_reenables_buttons(self):
        res = self.client.post(reverse('login'), {'email': 'typed_user@wea.com', 'password': 'wrong'})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'value="typed_user@wea.com"')
        base_html = (Path(settings.BASE_DIR) / 'templates' / 'layouts' / 'base.html').read_text(encoding='utf-8')
        self.assertIn('data-erp-auto-disabled', base_html)
        self.assertIn('textarea.mat-like-control', base_html)
