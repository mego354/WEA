"""
Comprehensive automated tests for Phase 2 Finance & HR Restructure (Phases A–F):
- DataScope get_scoped_choices('users')
- Finance Dashboard & Expenses filters + PDF KPI grid + Financial Statements PDF
- Scoped Auto-Approval (Expenses + Attendance GPS Exceptions)
- Work Schedules (working days, break deduction, overnight shifts, history, snapshots, bulk assign, safe delete)
- Dedicated HR Management pages (/hr/leaves/balances/, /hr/payroll/generate/ draft-only, /hr/company-lists/categories/)
- Attendance collapsed & paginated GPS exceptions
- Scoped Smart Search API for Finance & HR
- Vendor Bills safe removal
"""

from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, User
from accounts.scope_service import ScopeResolutionService
from accounting.dashboard_service import FinancialDashboardService
from accounting.models import AccountingSettings, ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from hr.attendance_service import AttendanceService
from hr.models import (
    Administration,
    AttendanceExceptionRequest,
    AttendanceRecord,
    CompanyBranch,
    CompanyPolicyCategory,
    Department,
    Employee,
    EmployeeWorkScheduleHistory,
    PayrollRun,
    WorkSchedule,
)
from hr.policy_service import CompanyPolicyService
from hr.schedule_service import WorkScheduleService
from hr.services import EmployeeService, HRSeedService
from master_data.models import Area, ExpenseType
from treasury.models import Vault


class Phase2FinanceAndHRAuditTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()

        cls.cairo = Area.objects.create(name='القاهرة', code='CAI')
        cls.nasr_city = Area.objects.create(name='مدينة نصر', code='NSR', parent=cls.cairo)
        cls.giza = Area.objects.create(name='الجيزة', code='GIZ')
        cls.dokki = Area.objects.create(name='الدقي', code='DOK', parent=cls.giza)

        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.rep_role = Role.objects.get(name='medical_rep')

        cls.superadmin = User.objects.create_superuser('sa_p2', 'sa_p2@wea.local', 'pass123', name='مدير النظام', role=cls.super_role)

        cls.cairo_mgr = User.objects.create_user('mgr_cai_p2', 'mc@wea.local', 'pass123', name='مدير القاهرة', role=cls.mgr_role)
        cls.cairo_mgr.assigned_areas.add(cls.cairo)

        cls.giza_mgr = User.objects.create_user('mgr_giz_p2', 'mg@wea.local', 'pass123', name='مدير الجيزة', role=cls.mgr_role)
        cls.giza_mgr.assigned_areas.add(cls.giza)

        cls.cairo_rep = User.objects.create_user('rep_cai_p2', 'rc@wea.local', 'pass123', name='مندوب مدينة نصر', role=cls.rep_role)
        cls.cairo_rep.assigned_areas.add(cls.nasr_city)

        cls.admin_div = Administration.objects.create(name='الإدارة التجارية')
        cls.dept = Department.objects.create(name='المبيعات الطبية', administration=cls.admin_div)
        cls.branch_cairo = CompanyBranch.objects.create(
            code='BR-CAI', name='فرع القاهرة', area=cls.cairo, brick=cls.nasr_city,
            latitude=Decimal('30.0561'), longitude=Decimal('31.3301'), gps_tolerance_meters=200, is_active=True,
        )

        cls.emp_cairo = EmployeeService.create_employee(
            actor=cls.superadmin,
            full_name='أحمد القاهري',
            department=cls.dept,
            region=cls.cairo,
            assigned_branch=cls.branch_cairo,
            basic_salary=Decimal('10000.00'),
            hiring_date=date(2025, 1, 1),
        )
        cls.emp_giza = EmployeeService.create_employee(
            actor=cls.superadmin,
            full_name='محمود الجيزاوي',
            department=cls.dept,
            region=cls.giza,
            basic_salary=Decimal('9000.00'),
            hiring_date=date(2025, 1, 1),
        )

        cls.vault = Vault.objects.create(
            name='خزنة القاهرة الرئيسية',
            vault_type='cash',
            area=cls.cairo,
            current_balance=Decimal('100000.00'),
            is_active=True,
        )
        cls.exp_type = ExpenseType.objects.create(name='إيجار ومرافق', category='general', is_active=True)

    # ── Phase A: DataScope 'users' & Finance Filters & PDF KPIs ───────────────
    def test_scoped_choices_users_respects_four_tier_scope(self):
        all_users = list(ScopeResolutionService.get_scoped_choices(self.superadmin, 'users', 'accounting', 'view'))
        self.assertIn(self.cairo_mgr, all_users)
        self.assertIn(self.giza_mgr, all_users)

        # Ensure manager role has AREA scope on accounting
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role, module='accounting', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )
        cairo_users = list(ScopeResolutionService.get_scoped_choices(self.cairo_mgr, 'users', 'accounting', 'view'))
        self.assertIn(self.cairo_mgr, cairo_users)
        self.assertIn(self.cairo_rep, cairo_users)
        self.assertNotIn(self.giza_mgr, cairo_users)

        rep_users = list(ScopeResolutionService.get_scoped_choices(self.cairo_rep, 'users', 'accounting', 'view'))
        self.assertEqual([u.pk for u in rep_users], [self.cairo_rep.pk])

    def test_finance_dashboard_filters_and_pdf_kpis_non_empty(self):
        ExpenseService.create_expense(
            expense_date=timezone.localdate(),
            expense_type=self.exp_type,
            amount=Decimal('1250.00'),
            description='مصروف اختبار لوحة المعلومات',
            user=self.superadmin,
            payment_mode='paid_vault',
            vault=self.vault,
            area=self.cairo,
            brick=self.nasr_city,
            responsible_user=self.cairo_rep,
        )
        c = Client()
        c.force_login(self.superadmin)
        resp = c.get(reverse('accounting_dashboard'), {
            'main_area': str(self.cairo.pk),
            'brick': str(self.nasr_city.pk),
            'responsible_user': str(self.cairo_rep.pk),
        })
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(len(resp.context['geo']['allowed_areas']) >= 1)
        self.assertTrue(len(resp.context['responsible_users']) >= 1)
        self.assertTrue(len(resp.context['active_filters']) >= 3)

        # PDF export must produce valid PDF with populated 'cards' KPI grid
        payload = FinancialDashboardService.build_export_payload(resp.wsgi_request)
        kpi_sec = payload['sections'][0]
        self.assertEqual(kpi_sec['kind'], 'kpi_grid')
        self.assertIn('cards', kpi_sec)
        self.assertGreaterEqual(len(kpi_sec['cards']), 4)

        pdf_resp = c.get(reverse('accounting_dashboard_export'), {'format': 'pdf'})
        self.assertEqual(pdf_resp.status_code, 200)
        self.assertEqual(pdf_resp['Content-Type'], 'application/pdf')
        self.assertTrue(pdf_resp.content.startswith(b'%PDF-'))

    # ── Phase B: Vendor Bills Removal & Expenses Filter Drawer ────────────────
    def test_vendor_bills_routes_removed_and_expenses_filters_work(self):
        c = Client()
        c.force_login(self.superadmin)
        self.assertEqual(c.get('/finance/vendor-bills/').status_code, 404)
        exp_resp = c.get(reverse('accounting_expenses_list'), {'responsible_user': str(self.cairo_rep.pk)})
        self.assertEqual(exp_resp.status_code, 200)
        self.assertNotContains(exp_resp, 'tab=vendor_bills')

    # ── Phase A5: Scoped Auto-Approval (Expenses & GPS Exceptions) ────────────
    def test_expense_and_gps_exception_scoped_auto_approval(self):
        cfg = AccountingSettings.get_settings()
        cfg.require_expense_approval_above = Decimal('500.00')
        cfg.save()

        # Superadmin has approve perm + ALL scope -> auto-approved (posted)
        v_auto = ExpenseService.create_expense(
            expense_date=timezone.localdate(),
            expense_type=self.exp_type,
            amount=Decimal('900.00'),
            description='اعتماد تلقائي',
            user=self.superadmin,
            payment_mode='paid_vault',
            vault=self.vault,
            area=self.cairo,
        )
        self.assertEqual(v_auto.status, 'posted')

        # Rep lacks approve perm -> stays pending_approval
        v_pend = ExpenseService.create_expense(
            expense_date=timezone.localdate(),
            expense_type=self.exp_type,
            amount=Decimal('900.00'),
            description='بانتظار الاعتماد',
            user=self.cairo_rep,
            payment_mode='paid_vault',
            vault=self.vault,
            area=self.cairo,
        )
        self.assertEqual(v_pend.status, 'pending_approval')

        # Attendance GPS exception auto-approves for authorized approver within DataScope
        exc = AttendanceService.submit_exception_request(
            employee=self.emp_cairo,
            actor=self.superadmin,
            action_type='check_in',
            employee_reason='اختبار اعتماد تلقائي',
            work_date=date(2026, 3, 10),
            attempted_at=timezone.make_aware(datetime(2026, 3, 10, 9, 5)),
        )
        self.assertEqual(exc.status, 'approved')
        self.assertIsNotNone(exc.attendance_record)

    # ── Phase C: Work Schedules, Overnight, Break, History, Snapshots, Bulk ───
    def test_work_schedule_overnight_break_snapshots_and_bulk_assign(self):
        night_ws = WorkSchedule.objects.create(
            name='وردية ليلية اختبار',
            start_time=time(22, 0),
            end_time=time(6, 0),
            working_days=[6, 0, 1, 2, 3],
            break_minutes=60,
            is_overnight=True,
            grace_minutes=15,
            standard_work_hours=Decimal('7.00'),
            is_active=True,
        )
        WorkScheduleService.assign_schedule(
            employee=self.emp_cairo,
            schedule=night_ws,
            effective_from=date(2026, 4, 1),
            actor=self.superadmin,
            reason='تعيين وردية ليلية',
        )
        self.assertEqual(
            WorkScheduleService.get_effective_schedule(self.emp_cairo, date(2026, 4, 5)),
            night_ws,
        )
        # Overlap on same effective date must raise ValidationError
        with self.assertRaises(ValidationError):
            WorkScheduleService.assign_schedule(
                employee=self.emp_cairo,
                schedule=night_ws,
                effective_from=date(2026, 4, 1),
                actor=self.superadmin,
            )

        # Record attendance with overnight check-in/out & break deduction
        tz = timezone.get_current_timezone()
        rec = AttendanceService.check_in(
            employee=self.emp_cairo,
            actor=self.superadmin,
            work_date=date(2026, 4, 5),
            timestamp=timezone.make_aware(datetime(2026, 4, 5, 22, 5), tz),
            force_bypass=True,
            bypass_reason='اختبار',
        )
        rec = AttendanceService.check_out(
            employee=self.emp_cairo,
            actor=self.superadmin,
            work_date=date(2026, 4, 5),
            timestamp=timezone.make_aware(datetime(2026, 4, 6, 6, 5), tz),
            force_bypass=True,
            bypass_reason='اختبار',
        )
        # 8h gross - 60m break = 420m net worked = 7h standard -> 0 overtime, 0 late
        self.assertEqual(rec.worked_minutes, 420)
        self.assertEqual(rec.late_minutes, 0)
        self.assertEqual(rec.schedule_name_snapshot, 'وردية ليلية اختبار')

        # Modifying the schedule later must NOT rewrite the historical AttendanceRecord snapshot
        night_ws.name = 'اسم معدل لاحقاً'
        night_ws.break_minutes = 0
        night_ws.save()
        rec.refresh_from_db()
        self.assertEqual(rec.schedule_name_snapshot, 'وردية ليلية اختبار')
        self.assertEqual(rec.schedule_break_minutes_snapshot, 60)

        # Safe deletion guard: cannot delete referenced schedule
        with self.assertRaises(ValidationError):
            WorkScheduleService.delete_schedule(night_ws, actor=self.superadmin)

        # Bulk assign with DataScope: Cairo manager cannot assign Giza employee
        from accounts.models import Permission
        perm_edit = Permission.objects.get(codename='hr:employees/edit')
        self.mgr_role.permissions.add(perm_edit)
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role, module='hr', defaults={'view_scope': 'area', 'manage_scope': 'area'}
        )
        day_ws = WorkSchedule.objects.create(
            name='وردية صباحية اختبار',
            start_time=time(9, 0),
            end_time=time(17, 0),
            working_days=[6, 0, 1, 2, 3],
            break_minutes=30,
            is_overnight=False,
            is_active=True,
        )
        res = WorkScheduleService.bulk_assign_schedule(
            employee_ids=[self.emp_cairo.pk, self.emp_giza.pk],
            schedule=day_ws,
            effective_from=date(2026, 5, 1),
            actor=self.cairo_mgr,
            reason='تحديث جماعي',
        )
        self.assertEqual(res['assigned_count'], 1)
        self.assertEqual(res['skipped_count'], 1)
        self.assertEqual(res['succeeded'][0]['employee_id'], self.emp_cairo.pk)

    # ── Phase D: Dedicated Management Pages & Draft-Only Payroll ──────────────
    def test_dedicated_pages_and_draft_only_payroll(self):
        c = Client()
        c.force_login(self.superadmin)

        # Leave balances management page
        self.assertEqual(c.get(reverse('hr_leaves_balances')).status_code, 200)

        # Payroll generate GET readiness + POST always creates DRAFT (even for superadmin with approve perm!)
        self.assertEqual(c.get(reverse('hr_payroll_generate')).status_code, 200)
        post_resp = c.post(reverse('hr_payroll_generate'), {'year': 2026, 'month': 8, 'notes': 'اختبار مسودة'})
        self.assertEqual(post_resp.status_code, 302)
        run = PayrollRun.objects.get(year=2026, month=8)
        self.assertEqual(run.status, 'draft')
        self.assertIsNone(run.accrual_journal_entry)

        # Company Lists Category Management (create, edit by PK, delete guard)
        cat = CompanyPolicyService.create_category(title='تصنيف اختباري', actor=self.superadmin)
        self.assertEqual(c.get(reverse('hr_policy_categories')).status_code, 200)
        CompanyPolicyService.create_item(
            category=cat, code='POL-TST-1', title='بند اختبار', content='نص تجريبي', actor=self.superadmin
        )
        with self.assertRaises(ValidationError):
            CompanyPolicyService.delete_category(cat, actor=self.superadmin)

        # Attendance GPS exceptions collapsed by default & Meetings list renders cleanly
        att_resp = c.get(reverse('hr_attendance_list'))
        self.assertEqual(att_resp.status_code, 200)
        self.assertFalse(att_resp.context['show_exceptions'])
        self.assertEqual(c.get(reverse('hr_meetings_list')).status_code, 200)

        # Settings HR & Accounting tabs + dedicated create/edit pages
        for hr_tab in ('general', 'leave_types', 'rules', 'holidays', 'schedules', 'branches', 'salaries', 'targets'):
            self.assertEqual(c.get(reverse('hr_settings'), {'tab': hr_tab}).status_code, 200)
        for entity in ('leave_types', 'rules', 'holidays', 'schedules', 'branches', 'salaries'):
            self.assertEqual(c.get(reverse('hr_settings_item_create', args=[entity])).status_code, 200)
        for acc_tab in ('general', 'categories'):
            self.assertEqual(c.get(reverse('accounting_settings'), {'tab': acc_tab}).status_code, 200)
        self.assertEqual(c.get(reverse('accounting_expense_type_create')).status_code, 200)

        # Safe Settings Delete: unreferenced items physically delete; referenced items safely deactivate
        from hr.models import LeaveType, RoleSalaryDefault
        lt_unused = LeaveType.objects.create(code='temp_del_lt', name='إجازة مؤقتة للحذف')
        c.post(reverse('hr_settings'), {'section': 'leave_type_delete', 'lt_id': lt_unused.pk})
        self.assertFalse(LeaveType.objects.filter(pk=lt_unused.pk).exists())

        rsd_tmp = RoleSalaryDefault.objects.create(role=self.rep_role, default_basic_salary=Decimal('5000.00'))
        c.post(reverse('hr_settings'), {'section': 'role_salary_delete', 'rsd_id': rsd_tmp.pk})
        self.assertFalse(RoleSalaryDefault.objects.filter(pk=rsd_tmp.pk).exists())

        et_unused = ExpenseType.objects.create(name='بند مؤقت للحذف', category='general', is_active=True)
        c.post(reverse('accounting_settings'), {'section': 'expense_type_delete', 'et_id': et_unused.pk})
        self.assertFalse(ExpenseType.objects.filter(pk=et_unused.pk).exists())

        # Referenced ExpenseType must deactivate safely without affecting existing ExpenseVoucher
        ExpenseService.create_expense(
            expense_date=timezone.localdate(),
            expense_type=self.exp_type,
            amount=Decimal('200.00'),
            description='مصروف لحماية البند',
            user=self.superadmin,
            payment_mode='paid_vault',
            vault=self.vault,
            area=self.cairo,
        )
        c.post(reverse('accounting_settings'), {'section': 'expense_type_delete', 'et_id': self.exp_type.pk})
        self.exp_type.refresh_from_db()
        self.assertFalse(self.exp_type.is_active)

    # ── Phase E & F: Smart Search API & Financial Statements PDF ──────────────
    def test_smart_search_api_and_financial_statements_pdf(self):
        c = Client()
        c.force_login(self.superadmin)
        for mod in ('finance_expenses', 'finance_dashboard', 'hr_employees', 'hr_leaves', 'hr_payroll', 'hr_company_lists', 'hr_meetings'):
            r = c.get(reverse('list_suggestions_api'), {'module': mod, 'q': 'أحمد'})
            self.assertEqual(r.status_code, 200, f"Smart search failed for module={mod}")
            self.assertIn('results', r.json())

        for tab in ('trial_balance', 'balance_sheet', 'cash_flow', 'reconciliation', 'pnl', 'annual_summary'):
            r = c.get(reverse('accounting_statements_export'), {'tab': tab, 'format': 'pdf', 'year': 2026})
            self.assertEqual(r.status_code, 200, f"Statements PDF failed for tab={tab}")
            self.assertEqual(r['Content-Type'], 'application/pdf')
            self.assertTrue(r.content.startswith(b'%PDF-'))
