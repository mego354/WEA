from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, User
from hr.models import Administration, Department, Employee, JobTitle
from hr.services import EmployeeService, HRSeedService
from master_data.models import Area


class UserDetailEmployeeProfileLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        HRSeedService.ensure_defaults()
        cls.cairo = Area.objects.create(name='القاهرة ربط', code='UEM-CAI', area_type='governorate')
        cls.nasr = Area.objects.create(name='مدينة نصر ربط', code='UEM-NASR', area_type='subarea', parent=cls.cairo)
        cls.giza = Area.objects.create(name='الجيزة ربط', code='UEM-GIZA', area_type='governorate')
        cls.dokki = Area.objects.create(name='الدقي ربط', code='UEM-DOKKI', area_type='subarea', parent=cls.giza)

        cls.admin_dept_root = Administration.objects.create(name='إدارة المبيعات ربط', code='UEM-ADM')
        cls.dept = Department.objects.create(name='المبيعات الميدانية', code='UEM-DEPT', administration=cls.admin_dept_root)
        cls.job = JobTitle.objects.create(title='مندوب مبيعات طبي')

        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.acc_role = Role.objects.get(name='accountant')
        cls.rep_role = Role.objects.get(name='rep')

        cls.admin = User.objects.create_superuser('uem_admin', 'uem_admin@example.com', 'Pass1234!', role=cls.super_role, name='مدير النظام')
        cls.cairo_mgr = User.objects.create_user('uem_cmgr', 'uem_cmgr@example.com', 'Pass1234!', role=cls.mgr_role, name='مدير القاهرة')
        cls.cairo_mgr.assigned_areas.add(cls.cairo)
        cls.giza_mgr = User.objects.create_user('uem_gmgr', 'uem_gmgr@example.com', 'Pass1234!', role=cls.mgr_role, name='مدير الجيزة')
        cls.giza_mgr.assigned_areas.add(cls.giza)
        cls.accountant = User.objects.create_user('uem_acc', 'uem_acc@example.com', 'Pass1234!', role=cls.acc_role, name='محاسب الشركة')

        cls.linked_rep = User.objects.create_user('uem_rep1', 'uem_rep1@example.com', 'Pass1234!', role=cls.rep_role, name='أحمد المندوب')
        cls.linked_rep.assigned_areas.add(cls.nasr)

        cls.unlinked_rep = User.objects.create_user('uem_rep2', 'uem_rep2@example.com', 'Pass1234!', role=cls.rep_role, name='سارة غير مربوطة')
        cls.unlinked_rep.assigned_areas.add(cls.nasr)

        cls.inactive_unlinked_user = User.objects.create_user(
            'uem_inactive', 'uem_inactive@example.com', 'Pass1234!', role=cls.rep_role, name='حساب معطل', is_active=False
        )
        cls.inactive_unlinked_user.assigned_areas.add(cls.nasr)

        cls.emp_linked = EmployeeService.create_employee(
            actor=cls.admin,
            full_name='أحمد محمد الموظف',
            user=cls.linked_rep,
            department=cls.dept,
            job_title=cls.job,
            region=cls.cairo,
            brick=cls.nasr,
            national_id='29901011234567',
            date_of_birth=date(1999, 1, 1),
            address='شارع عباس العقاد السري 123',
            basic_salary=Decimal('14567.89'),
            payout_bank_name='البنك التجاري السري',
            payout_account_ref='EG99000111222333',
        )

    def test_linked_employee_shown_to_superadmin_without_sensitive_fields(self):
        self.client.force_login(self.admin)
        res = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res.status_code, 200)
        emp_url = reverse('hr_employee_detail', args=[self.emp_linked.pk])
        self.assertContains(res, self.emp_linked.full_name)
        self.assertContains(res, self.emp_linked.employee_code)
        self.assertContains(res, self.job.title)
        self.assertContains(res, self.dept.name)
        self.assertContains(res, emp_url)
        # Sensitive fields MUST NOT appear in User Detail page
        self.assertNotContains(res, '29901011234567')
        self.assertNotContains(res, '14567.89')
        self.assertNotContains(res, '14,567.89')
        self.assertNotContains(res, 'شارع عباس العقاد السري 123')
        self.assertNotContains(res, 'EG99000111222333')
        self.assertNotContains(res, '1999-01-01')

    def test_unlinked_user_shows_empty_state_and_create_link_without_auto_creation(self):
        initial_count = Employee.objects.count()
        self.client.force_login(self.admin)
        res = self.client.get(reverse('user_detail', args=[self.unlinked_rep.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'لا يوجد ملف موظف مرتبط بهذا الحساب')
        create_url = f"{reverse('hr_employee_create')}?user={self.unlinked_rep.pk}"
        self.assertContains(res, create_url)
        # Opening user_detail must never create an employee record automatically
        self.assertEqual(Employee.objects.count(), initial_count)

        # Following create-link pre-selects the unlinked user
        res_create = self.client.get(create_url)
        self.assertEqual(res_create.status_code, 200)
        self.assertEqual(res_create.context['form_data'].get('user'), str(self.unlinked_rep.pk))

    def test_inactive_unlinked_user_hides_create_link_cta(self):
        self.client.force_login(self.admin)
        res = self.client.get(reverse('user_detail', args=[self.inactive_unlinked_user.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'لا يوجد ملف موظف مرتبط بهذا الحساب')
        self.assertNotContains(res, f"{reverse('hr_employee_create')}?user={self.inactive_unlinked_user.pk}")

    def test_unauthorized_user_without_hr_perms_does_not_see_employee_card_or_link(self):
        custom_role = Role.objects.create(name='user_viewer_only', display_name='عارض مستخدمين فقط', is_active=True)
        custom_role.permissions.add(
            Permission.objects.get(codename='module:accounts'),
            Permission.objects.get(codename='users:users/list'),
            Permission.objects.get(codename='users:users/view'),
        )
        RoleModuleScope.objects.update_or_create(
            role=custom_role, module='accounts', defaults={'view_scope': 'all', 'manage_scope': 'own'}
        )
        viewer = User.objects.create_user('uem_viewer', 'uem_viewer@example.com', 'Pass1234!', role=custom_role)
        self.client.force_login(viewer)
        res = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, reverse('hr_employee_detail', args=[self.emp_linked.pk]))
        self.assertNotContains(res, self.emp_linked.employee_code)
        self.assertNotContains(res, self.emp_linked.full_name)

        # Direct access to destination employee detail must be denied
        res_dest = self.client.get(reverse('hr_employee_detail', args=[self.emp_linked.pk]))
        self.assertEqual(res_dest.status_code, 403)

    def test_out_of_scope_hr_user_does_not_receive_employee_details_or_link(self):
        # Role can view ALL accounts.User, has hr:employees/view, but HR scope is AREA (Giza only)
        giza_hr_role = Role.objects.create(name='giza_hr_viewer', display_name='موارد بشرية الجيزة', is_active=True)
        giza_hr_role.permissions.add(
            Permission.objects.get(codename='module:accounts'),
            Permission.objects.get(codename='users:users/view'),
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:employees/view'),
            Permission.objects.get(codename='hr:employees/create'),
        )
        RoleModuleScope.objects.update_or_create(
            role=giza_hr_role, module='accounts', defaults={'view_scope': 'all', 'manage_scope': 'own'}
        )
        RoleModuleScope.objects.update_or_create(
            role=giza_hr_role, module='hr', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )
        giza_hr = User.objects.create_user('uem_gizahr', 'uem_gizahr@example.com', 'Pass1234!', role=giza_hr_role)
        giza_hr.assigned_areas.add(self.giza)

        self.client.force_login(giza_hr)
        res = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res.status_code, 200)
        # Must NOT expose Cairo employee's name, code, link, or create-duplicate CTA
        self.assertNotContains(res, self.emp_linked.full_name)
        self.assertNotContains(res, self.emp_linked.employee_code)
        self.assertNotContains(res, reverse('hr_employee_detail', args=[self.emp_linked.pk]))
        self.assertNotContains(res, reverse('hr_employee_create'))
        self.assertContains(res, 'خارج نطاق صلاحية العرض')

        # Direct access to Cairo employee detail returns 404 (filtered out by DataScope)
        res_dest = self.client.get(reverse('hr_employee_detail', args=[self.emp_linked.pk]))
        self.assertEqual(res_dest.status_code, 404)

    def test_in_scope_manager_and_accountant_and_self_user_access(self):
        # 1. Cairo Manager with users:users/view + hr:employees/view sees Cairo rep's linked employee
        self.mgr_role.permissions.add(
            Permission.objects.get(codename='module:accounts'),
            Permission.objects.get(codename='users:users/view'),
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:employees/view'),
        )
        self.client.force_login(self.cairo_mgr)
        res_mgr = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res_mgr.status_code, 200)
        self.assertContains(res_mgr, reverse('hr_employee_detail', args=[self.emp_linked.pk]))

        # 2. Accountant granted users:users/view + hr:employees/view with accounts all / hr all
        RoleModuleScope.objects.update_or_create(
            role=self.acc_role, module='accounts', defaults={'view_scope': 'all', 'manage_scope': 'own'}
        )
        self.acc_role.permissions.add(
            Permission.objects.get(codename='module:accounts'),
            Permission.objects.get(codename='users:users/view'),
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:employees/view'),
        )
        self.client.force_login(self.accountant)
        res_acc = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res_acc.status_code, 200)
        self.assertContains(res_acc, reverse('hr_employee_detail', args=[self.emp_linked.pk]))
        self.assertNotContains(res_acc, '29901011234567')

        # 3. Ordinary user viewing own user detail with hr:self_service/view sees own employee profile link
        self.rep_role.permissions.add(
            Permission.objects.get(codename='module:accounts'),
            Permission.objects.get(codename='users:users/view'),
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:self_service/view'),
        )
        self.client.force_login(self.linked_rep)
        res_self = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res_self.status_code, 200)
        self.assertContains(res_self, reverse('hr_employee_detail', args=[self.emp_linked.pk]))

    def test_inactive_employee_status_displayed_safely_and_duplicate_link_blocked(self):
        # Mark linked employee resigned (without deactivating user)
        EmployeeService.change_status(
            self.emp_linked, new_status='resigned', actor=self.admin, reason='استقالة اختبارية', deactivate_linked_user=False
        )
        self.client.force_login(self.admin)
        res = self.client.get(reverse('user_detail', args=[self.linked_rep.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'مستقيل')
        self.assertContains(res, reverse('hr_employee_detail', args=[self.emp_linked.pk]))

        # Duplicate employee-user linkage must be rejected at both service and view layers
        with self.assertRaises(ValidationError):
            EmployeeService.create_employee(
                actor=self.admin, full_name='محاولة ربط مكررة', user=self.linked_rep, region=self.cairo
            )
        res_dup = self.client.post(
            reverse('hr_employee_create'),
            {'full_name': 'محاولة ربط مكررة', 'user': str(self.linked_rep.pk), 'hiring_date': '2026-12-01'},
        )
        self.assertEqual(res_dup.status_code, 200)
        self.assertEqual(Employee.objects.filter(user=self.linked_rep).count(), 1)
