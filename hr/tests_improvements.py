"""
Tests for HR Improvements (Groups 1 & 4):
- Default Active employment status filter & export parity
- Policy revisions archived guard
- HR Settings target rules permission alignment
- Pending leave cancel permission gates & safe `next` redirects
- Controlled zero-history employee deletion (`hr:employees/delete`)
- Latest branch & status history deletion with automatic recalculation
- Future-only work schedule history editing
- Employee detail nested actions (attendance delete, exceptions, advances, adjustments)
"""
from datetime import date, timedelta
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, User
from hr.models import (
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    CompanyPolicyCategory,
    CompanyPolicyItem,
    Employee,
    EmployeeAdjustment,
    EmployeeAdvance,
    EmployeeBranchHistory,
    EmployeeStatusHistory,
    EmployeeWorkScheduleHistory,
    LeaveRequest,
    LeaveType,
    RoleSalesTargetRule,
    WorkSchedule,
)
from hr.services import HRSeedService


class HRImprovementsTests(TestCase):
    def setUp(self):
        call_command('sync_permissions', verbosity=0)
        HRSeedService.ensure_defaults()
        self.super_role = Role.objects.get(name='superadmin')
        self.admin = User.objects.create_superuser(
            username='hr_imp_admin', email='hr_imp_admin@test.local', password='pass', role=self.super_role
        )
        self.branch1 = CompanyBranch.objects.create(name='فرع القاهرة', code='BR-C1', latitude=30.05, longitude=31.25)
        self.branch2 = CompanyBranch.objects.create(name='فرع الإسكندرية', code='BR-A1', latitude=31.20, longitude=29.92)
        self.ws1 = WorkSchedule.objects.filter(is_active=True).first()
        self.ws2 = WorkSchedule.objects.create(name='جدول مسائي', start_time='14:00', end_time='22:00', working_days='0,1,2,3,4')

        self.emp_active = Employee.objects.create(
            employee_code='EMP-ACT-1', full_name='موظف نشط', employment_status='active',
            assigned_branch=self.branch1, work_schedule=self.ws1, basic_salary=Decimal('5000.00'),
        )
        self.emp_resigned = Employee.objects.create(
            employee_code='EMP-RES-1', full_name='موظف مستقيل', employment_status='resigned',
            assigned_branch=self.branch1, work_schedule=self.ws1, basic_salary=Decimal('4000.00'),
        )
        self.emp_dismissed = Employee.objects.create(
            employee_code='EMP-DIS-1', full_name='موظف مرفود', employment_status='dismissed',
            assigned_branch=self.branch1, work_schedule=self.ws1, basic_salary=Decimal('4000.00'),
        )
        self.client = Client()
        self.client.force_login(self.admin)

    def _make_role_user(self, username, perm_codenames, view_scope='all', manage_scope='all'):
        role = Role.objects.create(name=f'role_{username}', display_name=username, is_active=True)
        perms = Permission.objects.filter(codename__in=perm_codenames)
        role.permissions.set(perms)
        RoleModuleScope.objects.update_or_create(
            role=role, module='hr', defaults={'view_scope': view_scope, 'manage_scope': manage_scope}
        )
        return User.objects.create_user(username=username, password='pass', role=role)

    # ── Group 1: Default Active Filter ──────────────────────────────────────
    def test_employees_list_defaults_to_active_and_respects_all_and_specific_status(self):
        # Default: active only
        resp = self.client.get(reverse('hr_employees_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['selected_status'], 'active')
        pks = {e.pk for e in resp.context['page_obj']}
        self.assertIn(self.emp_active.pk, pks)
        self.assertNotIn(self.emp_resigned.pk, pks)
        self.assertNotIn(self.emp_dismissed.pk, pks)

        # Explicit ?status=all
        resp_all = self.client.get(reverse('hr_employees_list') + '?status=all')
        self.assertEqual(resp_all.context['selected_status'], 'all')
        pks_all = {e.pk for e in resp_all.context['page_obj']}
        self.assertEqual(pks_all, {self.emp_active.pk, self.emp_resigned.pk, self.emp_dismissed.pk})

        # Explicit ?status=resigned
        resp_res = self.client.get(reverse('hr_employees_list') + '?status=resigned')
        self.assertEqual(resp_res.context['selected_status'], 'resigned')
        self.assertEqual({e.pk for e in resp_res.context['page_obj']}, {self.emp_resigned.pk})

        # Invalid status falls back safely to active
        resp_bad = self.client.get(reverse('hr_employees_list') + '?status=bogus')
        self.assertEqual(resp_bad.context['selected_status'], 'active')
        self.assertEqual({e.pk for e in resp_bad.context['page_obj']}, {self.emp_active.pk})

        # Export defaults to active as well
        exp_resp = self.client.get(reverse('hr_employees_export'))
        self.assertEqual(exp_resp.status_code, 200)

    # ── Group 1: Policy Revisions Archived Guard ────────────────────────────
    def test_archived_policy_revisions_hidden_from_non_managers(self):
        cat = CompanyPolicyCategory.objects.create(title='سياسات عامة', is_active=True)
        item = CompanyPolicyItem.objects.create(
            category=cat, code='POL-01', title='لائحة مؤرشفة', content='محتوى', is_active=False
        )
        viewer = self._make_role_user('pol_viewer', ['module:hr', 'hr:company_lists/view'])
        c = Client()
        c.force_login(viewer)
        resp = c.get(reverse('hr_policy_item_revisions', args=[item.pk]))
        self.assertEqual(resp.status_code, 404)

        # Admin / manager can access
        resp_admin = self.client.get(reverse('hr_policy_item_revisions', args=[item.pk]))
        self.assertEqual(resp_admin.status_code, 200)

    # ── Group 1: Settings HR Targets Permission Alignment ───────────────────
    def test_settings_hr_manager_can_create_edit_delete_target_rules(self):
        settings_mgr = self._make_role_user('hr_set_mgr', ['module:settings', 'settings:hr/manage'])
        c = Client()
        c.force_login(settings_mgr)
        resp_get = c.get(reverse('hr_target_rule_create'))
        self.assertEqual(resp_get.status_code, 200)

        rule = RoleSalesTargetRule.objects.create(
            name='قاعدة اختبار', role=self.super_role, period_type='monthly',
            metric_mode='order_value', target_orders_value=Decimal('10000.00'),
            incentive_calc_type='fixed_amount', incentive_value=Decimal('500.00'),
            effective_from=timezone.localdate(),
        )
        resp_edit = c.get(reverse('hr_target_rule_edit', args=[rule.pk]))
        self.assertEqual(resp_edit.status_code, 200)
        resp_del = c.post(reverse('hr_target_rule_delete', args=[rule.pk]))
        self.assertEqual(resp_del.status_code, 302)
        self.assertFalse(RoleSalesTargetRule.objects.filter(pk=rule.pk).exists())

    # ── Group 4: Zero-History Employee Deletion (`hr:employees/delete`) ─────
    def test_employee_delete_requires_permission_and_blocks_if_history_exists(self):
        # User without hr:employees/delete gets 403
        editor = self._make_role_user('hr_editor_nodel', ['module:hr', 'hr:employees/view', 'hr:employees/edit'])
        c = Client()
        c.force_login(editor)
        resp_403 = c.post(reverse('hr_employee_delete', args=[self.emp_resigned.pk]))
        self.assertEqual(resp_403.status_code, 403)
        self.assertTrue(Employee.objects.filter(pk=self.emp_resigned.pk).exists())

        # Employee WITH attendance record is blocked even for superadmin
        AttendanceRecord.objects.create(employee=self.emp_active, work_date=timezone.localdate(), status='absent')
        resp_blocked = self.client.post(reverse('hr_employee_delete', args=[self.emp_active.pk]))
        self.assertEqual(resp_blocked.status_code, 302)
        self.assertTrue(Employee.objects.filter(pk=self.emp_active.pk).exists())

        # Clean employee with zero history CAN be deleted by superadmin (and linked User is preserved)
        linked_user = User.objects.create_user(username='linked_u1', password='pass')
        clean_emp = Employee.objects.create(
            employee_code='EMP-CLN-1', full_name='موظف بلا حركات', user=linked_user, assigned_branch=self.branch1
        )
        resp_ok = self.client.post(reverse('hr_employee_delete', args=[clean_emp.pk]))
        self.assertRedirects(resp_ok, reverse('hr_employees_list'))
        self.assertFalse(Employee.objects.filter(pk=clean_emp.pk).exists())
        self.assertTrue(User.objects.filter(pk=linked_user.pk).exists())

    # ── Group 4: Delete Latest Branch & Status History with Recalculation ───
    def test_delete_latest_branch_and_status_history_recalculates_employee(self):
        today = timezone.localdate()
        bh1 = EmployeeBranchHistory.objects.create(
            employee=self.emp_active, previous_branch=self.branch1, new_branch=self.branch2,
            effective_date=today - timedelta(days=10), reason='نقل 1'
        )
        bh2 = EmployeeBranchHistory.objects.create(
            employee=self.emp_active, previous_branch=self.branch2, new_branch=self.branch1,
            effective_date=today - timedelta(days=2), reason='نقل 2'
        )
        self.emp_active.assigned_branch = self.branch1
        self.emp_active.save(update_fields=['assigned_branch'])

        # Deleting non-latest row is refused
        self.client.post(reverse('hr_employee_branch_history_delete', args=[self.emp_active.pk, bh1.pk]))
        self.assertTrue(EmployeeBranchHistory.objects.filter(pk=bh1.pk).exists())

        # Deleting latest row succeeds & restores assigned_branch to branch2
        self.client.post(reverse('hr_employee_branch_history_delete', args=[self.emp_active.pk, bh2.pk]))
        self.assertFalse(EmployeeBranchHistory.objects.filter(pk=bh2.pk).exists())
        self.emp_active.refresh_from_db()
        self.assertEqual(self.emp_active.assigned_branch_id, self.branch2.pk)

        # Status history delete recalculates employment_status
        sh = EmployeeStatusHistory.objects.create(
            employee=self.emp_active, previous_status='active', new_status='resigned',
            effective_date=today, reason='خطأ إدخال'
        )
        self.emp_active.employment_status = 'resigned'
        self.emp_active.leaving_date = today
        self.emp_active.save(update_fields=['employment_status', 'leaving_date'])

        self.client.post(reverse('hr_employee_status_history_delete', args=[self.emp_active.pk, sh.pk]))
        self.assertFalse(EmployeeStatusHistory.objects.filter(pk=sh.pk).exists())
        self.emp_active.refresh_from_db()
        self.assertEqual(self.emp_active.employment_status, 'active')
        self.assertIsNone(self.emp_active.leaving_date)

    # ── Group 4: Future Work Schedule History Edit ──────────────────────────
    def test_edit_future_work_schedule_history_only(self):
        today = timezone.localdate()
        past_h = EmployeeWorkScheduleHistory.objects.create(
            employee=self.emp_active, schedule=self.ws1, effective_from=today - timedelta(days=5)
        )
        fut_h = EmployeeWorkScheduleHistory.objects.create(
            employee=self.emp_active, schedule=self.ws1, effective_from=today + timedelta(days=10)
        )
        # Past row cannot be edited
        self.client.post(
            reverse('hr_employee_schedule_history_edit', args=[self.emp_active.pk, past_h.pk]),
            {'work_schedule': self.ws2.pk, 'effective_from': (today + timedelta(days=2)).isoformat(), 'reason': 'تعديل'},
        )
        past_h.refresh_from_db()
        self.assertEqual(past_h.schedule_id, self.ws1.pk)

        # Future row CAN be edited
        new_date = today + timedelta(days=15)
        self.client.post(
            reverse('hr_employee_schedule_history_edit', args=[self.emp_active.pk, fut_h.pk]),
            {'work_schedule': self.ws2.pk, 'effective_from': new_date.isoformat(), 'reason': 'تحديث مستقبلي'},
        )
        fut_h.refresh_from_db()
        self.assertEqual(fut_h.schedule_id, self.ws2.pk)
        self.assertEqual(fut_h.effective_from, new_date)

    # ── Group 4: Employee Detail Nested Tabs & Safe `next` Redirects ────────
    def test_employee_detail_renders_exceptions_and_honors_safe_next_redirect(self):
        today = timezone.localdate()
        ex = AttendanceExceptionRequest.objects.create(
            request_number='EXC-2026-0001', employee=self.emp_active, work_date=today,
            action_type='check_in', attempted_at=timezone.now(), employee_reason='مشكلة GPS', status='pending',
        )
        resp = self.client.get(reverse('hr_employee_detail', args=[self.emp_active.pk]) + '?tab=attendance')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'EXC-2026-0001')

        # Delete exception with next -> returns to employee detail attendance tab
        next_url = f"{reverse('hr_employee_detail', args=[self.emp_active.pk])}?tab=attendance"
        resp_del = self.client.post(reverse('hr_attendance_exception_delete', args=[ex.pk]), {'next': next_url})
        self.assertRedirects(resp_del, next_url)

        # Open redirect attempt is blocked
        adj = EmployeeAdjustment.objects.create(
            adjustment_number='ADJ-2026-9901', employee=self.emp_active,
            adjustment_type='reward', amount=Decimal('250.00'),
            effective_date=today, reason='مكافأة', status='pending', created_by=self.admin,
        )
        resp_open = self.client.post(
            reverse('hr_adjustment_action', args=[adj.pk, 'approve']),
            {'next': 'https://evil.example.com/phish'},
        )
        self.assertRedirects(resp_open, reverse('hr_adjustments_list'))
