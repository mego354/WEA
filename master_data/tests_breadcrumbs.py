"""
Tests for Centralized Application-Wide Breadcrumb System (`master_data/breadcrumbs.py`
& `templates/components/breadcrumbs.html`).
"""
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, User
from accounting.posting_service import AccountingSeedService
from hr.models import Employee
from hr.services import HRSeedService


class BreadcrumbSystemTests(TestCase):
    def setUp(self):
        call_command('sync_permissions', verbosity=0)
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()
        self.super_role = Role.objects.get(name='superadmin')
        self.admin = User.objects.create_superuser(
            username='bc_admin', email='bc@test.local', password='pass', role=self.super_role
        )
        self.emp = Employee.objects.create(employee_code='EMP-BC-1', full_name='أحمد محمود')
        self.client = Client()
        self.client.force_login(self.admin)

    def test_representative_pages_render_semantic_breadcrumbs_and_tabs(self):
        # Home
        r_home = self.client.get(reverse('home'))
        self.assertEqual(r_home.status_code, 200)
        self.assertContains(r_home, 'aria-label="breadcrumb"')
        self.assertContains(r_home, 'aria-current="page"')
        self.assertContains(r_home, 'الرئيسية')

        # HR employees list
        r_emps = self.client.get(reverse('hr_employees_list'))
        self.assertEqual(r_emps.status_code, 200)
        self.assertContains(r_emps, 'الموارد البشرية')
        self.assertContains(r_emps, 'الموظفون')
        self.assertContains(r_emps, 'rtl:rotate-0 ltr:rotate-180')

        # HR employee detail with ?tab=financials
        r_emp = self.client.get(reverse('hr_employee_detail', args=[self.emp.pk]) + '?tab=financials')
        self.assertEqual(r_emp.status_code, 200)
        self.assertContains(r_emp, 'أحمد محمود')
        self.assertContains(r_emp, 'المالية والراتب')

        # Legacy /finance/statements/?tab=pnl redirects cleanly to Finance Dashboard
        r_pnl = self.client.get(reverse('accounting_statements') + '?tab=pnl')
        self.assertEqual(r_pnl.status_code, 302)
        self.assertIn(reverse('accounting_dashboard'), r_pnl['Location'])

        # Finance dashboard & expenses
        r_dash = self.client.get(reverse('accounting_dashboard'))
        self.assertEqual(r_dash.status_code, 200)
        self.assertContains(r_dash, 'لوحة المعلومات المالية')

        r_exp = self.client.get(reverse('accounting_expenses_list'))
        self.assertEqual(r_exp.status_code, 200)
        self.assertContains(r_exp, 'المصروفات')

    def test_permission_safe_parent_links_for_self_service_employee(self):
        role = Role.objects.create(name='self_only_bc', display_name='Self Only', is_active=True)
        perms = Permission.objects.filter(codename__in=['module:hr', 'hr:self_service/view'])
        role.permissions.set(perms)
        RoleModuleScope.objects.update_or_create(role=role, module='hr', defaults={'view_scope': 'own', 'manage_scope': 'own'})
        self_user = User.objects.create_user(username='self_bc_u', password='pass', role=role)
        emp = Employee.objects.create(employee_code='EMP-SELF-1', full_name='موظف ذاتي', user=self_user)

        c = Client()
        c.force_login(self_user)
        resp = c.get(reverse('hr_employee_detail', args=[emp.pk]))
        self.assertEqual(resp.status_code, 200)
        # Must NOT render clickable <a href="/hr/employees/"> for user lacking hr:employees/list
        self.assertNotContains(resp, f'href="{reverse("hr_employees_list")}"')
        self.assertContains(resp, 'الموظفون')
        self.assertContains(resp, 'موظف ذاتي')

    def test_login_page_excludes_erp_breadcrumbs(self):
        anon = Client()
        resp = anon.get(reverse('login'))
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'aria-label="breadcrumb"')
