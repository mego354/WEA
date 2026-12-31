from datetime import date, time
from decimal import Decimal
from pathlib import Path
import re

from django.conf import settings
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, User
from accounts.permission_registry import get_all_registered_permissions
from accounts.permissions import can_user_access_object, get_scoped_queryset
from accounting.models import AccountingSettings
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from hr.leave_service import LeaveService
from hr.models import (
    CompanyBranch,
    Employee,
    EmployeeAdvance,
    HRSettings,
    LeaveType,
    Meeting,
    MeetingAttendance,
    PayrollEntry,
    PayrollRun,
    WorkSchedule,
)
from hr.services import EmployeeService, HRSeedService
from master_data.models import Area, ExpenseType
from notifications.registry import NOTIFICATION_EVENTS_BY_CODE, NOTIFICATION_EVENTS_CATALOG
from treasury.models import Vault


class IntegrationPhase2SecurityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        HRSeedService.ensure_defaults()
        AccountingSeedService.ensure_chart_of_accounts()

        cls.cairo = Area.objects.create(name='القاهرة اختبار', code='SEC-CAI', area_type='governorate')
        cls.nasr = Area.objects.create(name='مدينة نصر اختبار', code='SEC-NASR', area_type='subarea', parent=cls.cairo)
        cls.maadi = Area.objects.create(name='المعادي اختبار', code='SEC-MAADI', area_type='subarea', parent=cls.cairo)
        cls.giza = Area.objects.create(name='الجيزة اختبار', code='SEC-GIZA', area_type='governorate')
        cls.dokki = Area.objects.create(name='الدقي اختبار', code='SEC-DOKKI', area_type='subarea', parent=cls.giza)

        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.acc_role = Role.objects.get(name='accountant')
        cls.rep_role = Role.objects.get(name='rep')

        cls.admin_user = User.objects.create_superuser('sec_admin', 'sec_admin@example.com', 'Pass1234!', role=cls.super_role)
        cls.cairo_mgr = User.objects.create_user('sec_cairo_mgr', 'cmgr@example.com', 'Pass1234!', role=cls.mgr_role)
        cls.cairo_mgr.assigned_areas.add(cls.cairo)

        cls.giza_rep = User.objects.create_user('sec_giza_rep', 'grep@example.com', 'Pass1234!', role=cls.rep_role)
        cls.giza_rep.assigned_areas.add(cls.dokki)

        cls.cairo_rep = User.objects.create_user('sec_cairo_rep', 'crep@example.com', 'Pass1234!', role=cls.rep_role)
        cls.cairo_rep.assigned_areas.add(cls.nasr)

        cls.accountant = User.objects.create_user('sec_accountant', 'acc@example.com', 'Pass1234!', role=cls.acc_role)

        cls.emp_cairo_mgr = EmployeeService.create_employee(
            actor=cls.admin_user, full_name='مدير القاهرة', user=cls.cairo_mgr,
            region=cls.cairo, basic_salary=Decimal('12000.00'),
        )
        cls.emp_giza = EmployeeService.create_employee(
            actor=cls.admin_user, full_name='مندوب الجيزة', user=cls.giza_rep,
            region=cls.giza, brick=cls.dokki, basic_salary=Decimal('6000.00'),
        )
        cls.emp_cairo = EmployeeService.create_employee(
            actor=cls.admin_user, full_name='مندوب القاهرة', user=cls.cairo_rep,
            region=cls.cairo, brick=cls.nasr, basic_salary=Decimal('5500.00'),
        )

    def test_all_referenced_permission_codenames_are_registered(self):
        """Automated guard: every permission codename referenced in hr/, accounting/, and list_search_api.py must exist in ERP_PERMISSIONS_CATALOG."""
        registered = {p['codename'] for p in get_all_registered_permissions()}
        base_dir = Path(settings.BASE_DIR)
        targets = (
            list((base_dir / 'hr').rglob('*.py'))
            + list((base_dir / 'accounting').rglob('*.py'))
            + [base_dir / 'master_data' / 'list_search_api.py']
        )
        perm_re = re.compile(
            r"""['"]((?:hr|accounting|settings|sales|treasury|purchases|inventory|contacts|activities|catalog|accounts|reports|performance|notifications):[a-z0-9_]+/[a-z0-9_]+)['"]"""
        )
        missing = []
        for path in targets:
            if 'tests' in path.name or 'migrations' in path.parts:
                continue
            text = path.read_text(encoding='utf-8')
            for match in perm_re.findall(text):
                if match not in registered:
                    missing.append((str(path.relative_to(base_dir)), match))
        self.assertEqual(missing, [], f"Unregistered permission codenames found: {missing}")

    def test_payslip_cross_area_idor_and_draft_self_protection(self):
        run = PayrollRun.objects.create(
            run_code='PR-2026-11', year=2026, month=11,
            period_start=date(2026, 11, 1), period_end=date(2026, 11, 30),
            status='draft', created_by=self.admin_user,
        )
        entry_cairo = PayrollEntry.objects.create(
            payroll_run=run, employee=self.emp_cairo, basic_salary=Decimal('5500.00'), net_salary=Decimal('5500.00')
        )
        entry_giza = PayrollEntry.objects.create(
            payroll_run=run, employee=self.emp_giza, basic_salary=Decimal('6000.00'), net_salary=Decimal('6000.00')
        )
        # Ensure cairo manager has hr:payroll/view
        from django.contrib.auth.models import Permission
        self.mgr_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:payroll/view'),
        )
        self.client.force_login(self.cairo_mgr)
        # Cairo manager CAN view Cairo rep's payslip, but MUST get 403 on Giza rep's payslip
        res_ok = self.client.get(reverse('hr_payroll_entry_payslip', args=[entry_cairo.pk]))
        self.assertEqual(res_ok.status_code, 200)
        res_idor = self.client.get(reverse('hr_payroll_entry_payslip', args=[entry_giza.pk]))
        self.assertEqual(res_idor.status_code, 403)

        # Employee CANNOT view own draft payslip
        self.client.force_login(self.giza_rep)
        res_draft = self.client.get(reverse('hr_payroll_entry_payslip', args=[entry_giza.pk]))
        self.assertEqual(res_draft.status_code, 403)

    def test_accounting_statements_enforces_all_scope_isolation(self):
        """BONUS-02: Company-wide GL statements & exports strictly require accounting view_scope='all'."""
        from django.contrib.auth.models import Permission
        self.mgr_role.permissions.add(
            Permission.objects.get(codename='module:accounting'),
            Permission.objects.get(codename='accounting:reports/view'),
            Permission.objects.get(codename='accounting:reports/export'),
        )
        # Cairo area manager (accounting view_scope='area') MUST be blocked from company-wide GL statements
        self.client.force_login(self.cairo_mgr)
        self.assertEqual(self.client.get(reverse('accounting_statements')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_statements_export')).status_code, 403)

        # Accountant with accounting view_scope='all' accesses statements & exports cleanly
        self.client.force_login(self.accountant)
        self.assertEqual(self.client.get(reverse('accounting_statements')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounting_statements_export')).status_code, 200)

    def test_meeting_invited_user_cannot_manage_hq_meeting(self):
        hq_meeting = Meeting.objects.create(
            meeting_number='MTG-2026-0001',
            title='HQ Executive Sync',
            meeting_date=date(2026, 12, 20),
            start_time=time(10, 0),
            end_time=time(11, 0),
            organizer=self.admin_user,
            created_by=self.admin_user,
        )
        MeetingAttendance.objects.create(meeting=hq_meeting, employee=self.emp_giza, status='invited')
        # Invited Giza rep can VIEW the meeting, but MUST NOT pass MANAGE check
        self.assertTrue(can_user_access_object(self.giza_rep, hq_meeting, 'view'))
        self.assertFalse(can_user_access_object(self.giza_rep, hq_meeting, 'manage'))

    def test_accountant_financial_hr_access_without_hr_admin_escalation(self):
        """Decision 2.3: Accountant manages company-wide payroll/advances, NOT employee profiles/leaves/meetings."""
        run = PayrollRun.objects.create(
            run_code='PR-2026-10', year=2026, month=10,
            period_start=date(2026, 10, 1), period_end=date(2026, 10, 31),
            status='draft', created_by=self.admin_user,
        )
        entry = PayrollEntry.objects.create(
            payroll_run=run, employee=self.emp_giza, basic_salary=Decimal('6000.00'), net_salary=Decimal('6000.00')
        )
        adv = EmployeeAdvance.objects.create(
            advance_number='ADV-2026-0001', employee=self.emp_giza, amount=Decimal('1000.00'),
            installments_count=2, monthly_installment=Decimal('500.00'),
            start_year=2026, start_month=10, created_by=self.admin_user,
        )
        self.assertTrue(can_user_access_object(self.accountant, run, 'manage'))
        self.assertTrue(can_user_access_object(self.accountant, entry, 'manage'))
        self.assertTrue(can_user_access_object(self.accountant, adv, 'manage'))
        # Non-financial HR records remain blocked for manage
        self.assertFalse(can_user_access_object(self.accountant, self.emp_giza, 'manage'))
        ws = WorkSchedule.objects.first()
        self.assertFalse(can_user_access_object(self.accountant, ws, 'manage'))

    def test_hr_config_models_require_manage_permission(self):
        ws = WorkSchedule.objects.first()
        self.assertTrue(can_user_access_object(self.giza_rep, ws, 'view'))
        self.assertFalse(can_user_access_object(self.giza_rep, ws, 'manage'))
        self.assertFalse(can_user_access_object(self.giza_rep, ws, 'delete'))

    def test_hr_leave_self_approval_aligned_with_rule_c11(self):
        """Phase 3 configurable self-approval: HRSettings.allow_self_leave_approval governs own-leave auto-approval."""
        cfg = HRSettings.get_settings()
        cfg.allow_self_leave_approval = False
        cfg.save(update_fields=['allow_self_leave_approval'])
        lt = LeaveType.objects.filter(is_active=True, requires_attachment=False).first()
        LeaveService.ensure_employee_balances(self.emp_cairo_mgr, 2026)
        lr_pending = LeaveService.submit_request(
            employee=self.emp_cairo_mgr,
            leave_type=lt,
            start_date=date(2026, 12, 22),
            end_date=date(2026, 12, 22),
            actor=self.cairo_mgr,
            reason='Self approval disabled',
        )
        self.assertEqual(lr_pending.status, 'pending')

        cfg.allow_self_leave_approval = True
        cfg.save(update_fields=['allow_self_leave_approval'])
        lr_approved = LeaveService.submit_request(
            employee=self.emp_cairo_mgr,
            leave_type=lt,
            start_date=date(2026, 12, 23),
            end_date=date(2026, 12, 23),
            actor=self.cairo_mgr,
            reason='Self approval enabled',
        )
        self.assertEqual(lr_approved.status, 'approved')

    def test_accrued_expense_blocked_in_service_decision_2_2(self):
        et = ExpenseType.objects.filter(is_active=True).first()
        with self.assertRaises(ValidationError):
            ExpenseService.create_expense(
                expense_date=date(2026, 12, 15),
                expense_type=et,
                amount=Decimal('250.00'),
                description='Unsupported accrued expense',
                user=self.admin_user,
                payment_mode='accrued',
            )

    def test_expense_voucher_brick_and_responsible_user_scope(self):
        vault = Vault.objects.create(name='خزنة اختبار النطاق', vault_type='cash', current_balance=Decimal('5000.00'))
        et = ExpenseType.objects.filter(is_active=True).first()
        v_nasr = ExpenseService.create_expense(
            expense_date=date(2026, 12, 15), expense_type=et, amount=Decimal('100.00'),
            description='Nasr brick expense', user=self.admin_user, payment_mode='paid_vault',
            vault=vault, area=self.cairo, brick=self.nasr, responsible_user=self.admin_user,
        )
        v_maadi = ExpenseService.create_expense(
            expense_date=date(2026, 12, 15), expense_type=et, amount=Decimal('100.00'),
            description='Maadi brick expense', user=self.admin_user, payment_mode='paid_vault',
            vault=vault, area=self.cairo, brick=self.maadi, responsible_user=self.admin_user,
        )
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='accounting', defaults={'view_scope': 'brick', 'manage_scope': 'own'}
        )
        scoped = get_scoped_queryset(v_nasr.__class__.objects.all(), self.cairo_rep, 'expensevoucher', 'view')
        self.assertIn(v_nasr, scoped)
        self.assertNotIn(v_maadi, scoped)

    def test_notifications_catalog_integrity(self):
        self.assertIn('accounting.vendor_bill_posted', NOTIFICATION_EVENTS_BY_CODE)
        self.assertIn('system.backup_failed', NOTIFICATION_EVENTS_BY_CODE)
        self.assertEqual(len(NOTIFICATION_EVENTS_CATALOG), 118)
        self.assertIn('accountant', NOTIFICATION_EVENTS_BY_CODE['hr.meeting_scheduled']['default_roles'])
        self.assertNotIn('accountant', NOTIFICATION_EVENTS_BY_CODE['hr.leave_cancelled']['default_roles'])
        # Confirm auto_post_operational_entries defaults to False (Decision 2.1)
        self.assertFalse(AccountingSettings.get_settings().auto_post_operational_entries)

    def test_expense_service_rejects_arbitrary_payment_mode_allowlist(self):
        """SEC-01: Any payment_mode other than 'paid_vault' must be rejected (cannot bypass accrued disable)."""
        et = ExpenseType.objects.filter(is_active=True).first()
        with self.assertRaises(ValidationError):
            ExpenseService.create_expense(
                expense_date=date(2026, 12, 15),
                expense_type=et,
                amount=Decimal('100.00'),
                description='Arbitrary mode bypass attempt',
                user=self.admin_user,
                payment_mode='custom_bypass',
            )

    def test_rolesalarydefault_not_leaked_when_hr_view_scope_all(self):
        """Shared #3: Accountant (hr view_scope=all, no salary/settings perm) must NOT see RoleSalaryDefault."""
        from hr.models import RoleSalaryDefault
        RoleSalaryDefault.objects.update_or_create(
            role=self.rep_role,
            defaults={'default_basic_salary': Decimal('7500.00')},
        )
        qs = get_scoped_queryset(RoleSalaryDefault.objects.all(), self.accountant, 'rolesalarydefault', 'view')
        self.assertEqual(qs.count(), 0)

    def test_area_manager_cannot_generate_company_wide_payroll(self):
        """SEC-02: Area manager lacks hr/accounting manage_scope='all' and cannot generate company-wide payroll."""
        from django.contrib.auth.models import Permission
        from hr.payroll_service import PayrollService
        self.mgr_role.permissions.add(
            Permission.objects.get(codename='module:hr'),
            Permission.objects.get(codename='hr:payroll/prepare'),
        )
        with self.assertRaises(ValidationError):
            PayrollService.generate_payroll_run(year=2026, month=9, actor=self.cairo_mgr)

    def test_open_redirect_and_xss_next_url_sanitized_in_hr(self):
        """SEC-05 & SEC-06: javascript: and //evil.com next params must be stripped/blocked."""
        self.client.force_login(self.admin_user)
        res = self.client.get(reverse('hr_leave_create') + '?next=javascript:alert(1)')
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, 'javascript:alert(1)')
        res_post = self.client.post(
            reverse('hr_employee_assign_schedule', args=[self.emp_cairo.pk]),
            {'work_schedule': WorkSchedule.objects.first().pk, 'next': 'https://evil.example/phish'},
        )
        self.assertEqual(res_post.status_code, 302)
        self.assertNotIn('evil.example', res_post['Location'])
