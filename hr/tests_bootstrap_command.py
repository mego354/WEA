from decimal import Decimal
from io import StringIO
import os
import tempfile

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
import openpyxl

from accounts.models import Role
from hr.models import (
    CompanyBranch,
    Department,
    Employee,
    EmployeeWorkScheduleHistory,
    RoleSalaryDefault,
    WorkSchedule,
)

User = get_user_model()


class HRBootstrapEmployeesCommandTests(TestCase):
    """Tests Month-1 stop parsing, idempotent branch/schedule/role-default/employee creation, and PII-free output."""

    def setUp(self):
        self.sa_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True})
        self.mgr_role, _ = Role.objects.get_or_create(name='manager', defaults={'display_name': 'مدير منطقة', 'is_area_manager': True})
        self.rep_role, _ = Role.objects.get_or_create(name='medical_rep', defaults={'display_name': 'مندوب دعاية', 'is_rep': True})

        self.sa = User.objects.create_superuser(
            username='admin_boot',
            email='admin_boot@wea.test',
            password='Password123!',
            name='Admin Boot',
            role=self.sa_role,
        )
        self.rep_user = User.objects.create_user(
            username='sara.hassan',
            email='sara@wea.test',
            password='Password123!',
            first_name='Sara',
            name='Sara Hassan',
            role=self.rep_role,
        )

    def _build_temp_workbook(self) -> str:
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'مرتبات 2027'
        ws.cell(1, 1, 'Test Company')
        ws.cell(5, 1, 'م')
        ws.cell(5, 2, 'اسم الموظف')
        ws.cell(5, 3, 'الوظيفة / القسم')
        ws.cell(5, 4, 'الراتب الأساسي')

        # Month 1 rows (rows 6-7)
        ws.cell(6, 1, 1)
        ws.cell(6, 2, 'Sara Hassan')
        ws.cell(6, 3, 'Medical Representative')
        ws.cell(6, 4, 12000)
        ws.cell(6, 5, 500)
        ws.cell(6, 9, 100)
        ws.cell(6, 10, 200)
        ws.cell(6, 17, 'InstaPay Ref')

        ws.cell(7, 1, 2)
        ws.cell(7, 2, 'Omar Khaled')
        ws.cell(7, 3, 'District manager')
        ws.cell(7, 4, 25000)
        ws.cell(7, 5, 0)
        ws.cell(7, 9, 150)
        ws.cell(7, 10, 300)
        ws.cell(7, 17, 'Bank IBAN Ref')

        # Month 1 total row (col 1 has 'الإجمالي', col 2 is None — must stop parsing here!)
        ws.cell(8, 1, 'الإجمالي')
        ws.cell(8, 2, None)

        # Month 2 stacked repeat block (must NEVER be parsed)
        ws.cell(12, 1, 'م')
        ws.cell(12, 2, 'اسم الموظف')
        ws.cell(12, 3, 'الوظيفة / القسم')
        ws.cell(13, 1, 1)
        ws.cell(13, 2, 'Month Two Phantom')
        ws.cell(13, 3, 'Medical Representative')
        ws.cell(13, 4, 99999)

        tmp = tempfile.NamedTemporaryFile(suffix='.xlsx', delete=False)
        tmp.close()
        wb.save(tmp.name)
        return tmp.name

    def test_dry_run_apply_and_idempotency_with_month1_stop(self):
        wb_path = self._build_temp_workbook()
        try:
            # 1. Dry-run makes zero writes and stops at Month 1 (2 rows, ignoring Month 2 phantom & header)
            out_dry = StringIO()
            call_command('hr_bootstrap_employees', workbook=wb_path, stdout=out_dry)
            dry_text = out_dry.getvalue()
            self.assertIn('Workbook Month-1 rows parsed: 2', dry_text)
            self.assertIn('New matched to ERP user:      1', dry_text)
            self.assertIn('New without ERP login:        1', dry_text)
            self.assertNotIn('Sara Hassan', dry_text)
            self.assertNotIn('12000', dry_text)
            self.assertEqual(Employee.objects.count(), 0)
            self.assertEqual(CompanyBranch.objects.count(), 0)

            # 2. Missing confirmation rejected
            with self.assertRaises(CommandError):
                call_command('hr_bootstrap_employees', workbook=wb_path, apply=True, confirm='WRONG', stdout=StringIO())

            # 3. Apply Pass 1 creates branch, 3 schedules, role defaults, departments, and exactly 2 employees
            out_apply = StringIO()
            call_command(
                'hr_bootstrap_employees',
                workbook=wb_path,
                apply=True,
                confirm='IMPORT EMPLOYEES',
                stdout=out_apply,
            )
            self.assertEqual(Employee.objects.count(), 2)
            self.assertFalse(Employee.objects.filter(full_name__icontains='Phantom').exists())
            self.assertEqual(CompanyBranch.objects.filter(code='HQ-01').count(), 1)
            self.assertEqual(WorkSchedule.objects.count(), 3)
            self.assertEqual(RoleSalaryDefault.objects.filter(role=self.rep_role).first().default_basic_salary, Decimal('12000.00'))
            self.assertEqual(RoleSalaryDefault.objects.filter(role=self.mgr_role).first().default_basic_salary, Decimal('25000.00'))
            self.assertTrue(Department.objects.filter(code='DEPT-MED').exists())

            sara_emp = Employee.objects.get(user=self.rep_user)
            self.assertEqual(sara_emp.basic_salary, Decimal('12000.00'))
            self.assertEqual(sara_emp.assigned_branch.code, 'HQ-01')
            self.assertEqual(sara_emp.attendance_gps_mode, 'gps_capture_only')
            self.assertTrue(EmployeeWorkScheduleHistory.objects.filter(employee=sara_emp).exists())

            # 4. Apply Pass 2 is 100% idempotent (0 new records)
            out_pass2 = StringIO()
            call_command(
                'hr_bootstrap_employees',
                workbook=wb_path,
                apply=True,
                confirm='IMPORT EMPLOYEES',
                stdout=out_pass2,
            )
            self.assertIn('Employees created=0, skipped=2', out_pass2.getvalue())
            self.assertEqual(Employee.objects.count(), 2)
            self.assertEqual(CompanyBranch.objects.count(), 1)
            self.assertEqual(WorkSchedule.objects.count(), 3)
        finally:
            if os.path.exists(wb_path):
                os.unlink(wb_path)
