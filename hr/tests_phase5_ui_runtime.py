"""Phase 5 regression tests: runtime bug fixes, Arabic l10n unlocalize, bulk forms, and Admin hardening."""
from datetime import date
from decimal import Decimal

from django.contrib.admin.sites import site as admin_site
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import translation

from accounts.models import Role, User
from accounting.models import Account, AccountingSettings
from hr.models import Employee, PayrollRun
from master_data.models import Area


class Phase5RuntimeUIAdminTests(TestCase):
    def setUp(self):
        self.sa_role = Role.objects.get(name='superadmin')
        self.admin = User.objects.create_user(
            username='p5_admin', password='Password123!', name='P5 Admin',
            role=self.sa_role, is_superuser=True, is_staff=True,
        )
        self.area = Area.objects.create(name='القاهرة P5', code='P5-CAI', area_type='governorate')
        self.emp = Employee.objects.create(
            employee_code='EMP-P5-01', full_name='موظف اختبار 5',
            hiring_date=date(2025, 1, 1), basic_salary=Decimal('12345.50'),
            region=self.area,
        )
        self.client = Client()
        self.client.force_login(self.admin)

    def test_adjustments_list_renders_without_attribute_error(self):
        resp = self.client.get(reverse('hr_adjustments_list'))
        self.assertEqual(resp.status_code, 200)

    def test_accounting_settings_blank_threshold_defaults_to_zero(self):
        resp = self.client.post(reverse('accounting_settings'), {
            'section': 'general',
            'payroll_expense_presentation': 'gross',
            'require_expense_approval_above': '',
        })
        self.assertEqual(resp.status_code, 302)
        cfg = AccountingSettings.get_settings()
        self.assertEqual(cfg.require_expense_approval_above, Decimal('0.00'))

    def test_arabic_locale_unlocalize_on_number_inputs(self):
        with translation.override('ar'):
            resp = self.client.get(reverse('hr_employee_edit', args=[self.emp.pk]))
            self.assertEqual(resp.status_code, 200)
            html = resp.content.decode('utf-8')
            self.assertIn('value="12345.50"', html)

    def test_bulk_form_field_names_match_views(self):
        r_emp = self.client.get(reverse('hr_employees_list'))
        self.assertEqual(r_emp.status_code, 200)
        html_emp = r_emp.content.decode('utf-8')
        self.assertIn('name="bulk_action"', html_emp)
        self.assertIn('name="bulk_branch_id"', html_emp)
        self.assertIn('name="bulk_schedule_id"', html_emp)

        r_lv = self.client.get(reverse('hr_leaves_list'))
        self.assertEqual(r_lv.status_code, 200)
        self.assertIn('name="bulk_action"', r_lv.content.decode('utf-8'))

    def test_admin_readonly_hardening(self):
        emp_admin = admin_site._registry[Employee]
        self.assertIn('basic_salary', emp_admin.readonly_fields)
        pr_admin = admin_site._registry[PayrollRun]
        self.assertIn('accrual_journal_entry', pr_admin.readonly_fields)
        self.assertIn('status', pr_admin.readonly_fields)
        acc_admin = admin_site._registry[Account]
        self.assertIn('is_system', acc_admin.readonly_fields)
