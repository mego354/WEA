from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from hr.models import (
    AttendanceRecord,
    CompanyBranch,
    Employee,
    EmployeeBranchAssignment,
    EmployeeBranchHistory,
    EmployeeStatusHistory,
)
from hr.services import EmployeeService
from master_data.models import Area
from notifications.models import Notification


class Phase2HRHistoryEditingAndQuickFixesTests(TestCase):
    """Tests for audited EmployeeStatusHistory & EmployeeBranchHistory editing, stale leaving fix, and branch delete Q fix."""

    @classmethod
    def setUpTestData(cls):
        call_command('sync_permissions')
        cls.super_role = Role.objects.get(name='superadmin')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.rep_role = Role.objects.get(name='rep')

        cls.cairo = Area.objects.create(name='القاهرة HR', code='P2HR-CAI', area_type='governorate')
        cls.giza = Area.objects.create(name='الجيزة HR', code='P2HR-GIZ', area_type='governorate')

        cls.admin = User.objects.create_user(
            username='p2hr_admin', password='p', name='مدير الموارد', role=cls.super_role, is_superuser=True,
        )
        cls.giza_mgr = User.objects.create_user(
            username='p2hr_giza_mgr', password='p', name='مدير الجيزة', role=cls.mgr_role,
        )
        cls.giza_mgr.assigned_areas.add(cls.giza)
        cls.rep_user = User.objects.create_user(
            username='p2hr_rep', password='p', name='مندوب القاهرة', role=cls.rep_role,
        )
        cls.rep_user.assigned_areas.add(cls.cairo)

        cls.br_a = CompanyBranch.objects.create(code='P2-BRA', name='فرع أ', area=cls.cairo, latitude=Decimal('30.0444'), longitude=Decimal('31.2357'), is_active=True)
        cls.br_b = CompanyBranch.objects.create(code='P2-BRB', name='فرع ب', area=cls.cairo, latitude=Decimal('30.0544'), longitude=Decimal('31.2457'), is_active=True)
        cls.br_c = CompanyBranch.objects.create(code='P2-BRC', name='فرع ج', area=cls.cairo, latitude=Decimal('30.0644'), longitude=Decimal('31.2557'), is_active=True)
        cls.br_inactive = CompanyBranch.objects.create(code='P2-BRI', name='فرع موقوف', area=cls.cairo, latitude=Decimal('30.0744'), longitude=Decimal('31.2657'), is_active=False)

    def _make_emp(self, name='موظف اختبار', user=None, region=None, branch=None):
        return EmployeeService.create_employee(
            full_name=name,
            hiring_date=date(2025, 1, 1),
            basic_salary=Decimal('6000.00'),
            region=region or self.cairo,
            assigned_branch=branch or self.br_a,
            user=user,
            actor=self.admin,
        )

    def test_change_status_to_on_leave_clears_stale_leaving_fields(self):
        emp = self._make_emp(name='موظف إجازة')
        EmployeeService.change_status(
            emp, new_status='resigned', actor=self.admin,
            reason='استقالة مؤقتة', effective_date=date(2025, 6, 1),
        )
        emp.refresh_from_db()
        self.assertEqual(emp.leaving_date, date(2025, 6, 1))
        self.assertEqual(emp.leaving_reason, 'استقالة مؤقتة')

        # Transition resigned -> on_leave MUST clear stale leaving_date & leaving_reason
        EmployeeService.change_status(
            emp, new_status='on_leave', actor=self.admin,
            reason='عودة في إجازة طويلة', effective_date=date(2025, 7, 1),
        )
        emp.refresh_from_db()
        self.assertEqual(emp.employment_status, 'on_leave')
        self.assertIsNone(emp.leaving_date)
        self.assertEqual(emp.leaving_reason, '')

    def test_status_history_edit_older_propagates_and_latest_syncs_without_user_toggle(self):
        linked_u = User.objects.create_user(username='p2hr_linked_u', password='p', role=self.rep_role, is_active=True)
        emp = self._make_emp(name='موظف سلسلة حالة', user=linked_u)

        # Build chain: active -> on_leave (2025-03-01) -> resigned (2025-06-01)
        EmployeeService.change_status(
            emp, new_status='on_leave', actor=self.admin,
            reason='إجازة', effective_date=date(2025, 3, 1),
        )
        EmployeeService.change_status(
            emp, new_status='resigned', actor=self.admin,
            reason='استقالة', effective_date=date(2025, 6, 1),
        )
        recs = list(EmployeeStatusHistory.objects.filter(employee=emp).order_by('effective_date', 'created_at', 'id'))
        self.assertEqual(len(recs), 2)
        h1, h2 = recs[0], recs[1]

        # 1. Edit older record (h1): change new_status on_leave -> dismissed (reason required)
        notif_before = Notification.objects.filter(event_code='hr.employee_status_changed').count()
        EmployeeService.update_status_history(
            emp, h1.pk, actor=self.admin, new_status='dismissed',
            effective_date=date(2025, 3, 15), reason='فصل ثم تعديل',
        )
        h1.refresh_from_db()
        h2.refresh_from_db()
        emp.refresh_from_db()
        self.assertEqual(h1.new_status, 'dismissed')
        self.assertEqual(h1.effective_date, date(2025, 3, 15))
        # Propagated to next_record.previous_status!
        self.assertEqual(h2.previous_status, 'dismissed')
        # Current employee status (from h2) untouched, and NO notification for historical edit
        self.assertEqual(emp.employment_status, 'resigned')
        self.assertEqual(Notification.objects.filter(event_code='hr.employee_status_changed').count(), notif_before)

        # 2. Chronology violation rejected (h1 date > h2 date)
        with self.assertRaises(ValidationError):
            EmployeeService.update_status_history(
                emp, h1.pk, actor=self.admin, new_status='dismissed',
                effective_date=date(2025, 8, 1), reason='تاريخ خطأ',
            )

        # 3. Edit latest record (h2): change resigned -> on_leave -> syncs Employee, clears leaving fields, never toggles User.is_active
        EmployeeService.update_status_history(
            emp, h2.pk, actor=self.admin, new_status='on_leave',
            effective_date=date(2025, 6, 10), reason='تصحيح لحالة إجازة',
        )
        emp.refresh_from_db()
        linked_u.refresh_from_db()
        self.assertEqual(emp.employment_status, 'on_leave')
        self.assertIsNone(emp.leaving_date)
        self.assertEqual(emp.leaving_reason, '')
        self.assertTrue(linked_u.is_active)

        # Audit log written with registered action label
        log_qs = SecurityAuditLog.objects.filter(action_type='EMPLOYEE_STATUS_HISTORY_UPDATED', record_id=str(emp.pk))
        self.assertEqual(log_qs.count(), 2)
        self.assertIn('EMPLOYEE_STATUS_HISTORY_UPDATED', SecurityAuditLog.ACTION_LABELS)

    def test_branch_history_edit_older_propagates_latest_syncs_and_preserves_snapshots(self):
        emp = self._make_emp(name='موظف سلسلة فروع', branch=self.br_a)
        # Historical attendance snapshot at br_a MUST remain untouched after branch history edits
        att = AttendanceRecord.objects.create(
            employee=emp, work_date=date(2025, 2, 10), assigned_branch_snapshot=self.br_a, status='present',
        )
        # Build chain: br_a -> br_b (2025-03-01) -> br_c (2025-06-01)
        EmployeeService.change_branch(
            emp, new_branch=self.br_b, effective_date=date(2025, 3, 1), reason='نقل أول', actor=self.admin,
        )
        EmployeeService.change_branch(
            emp, new_branch=self.br_c, effective_date=date(2025, 6, 1), reason='نقل ثانٍ', actor=self.admin,
        )
        recs = list(EmployeeBranchHistory.objects.filter(employee=emp).order_by('effective_date', 'created_at', 'id'))
        # Note: create_employee also logs initial branch assignment if assigned_branch passed; inspect last two
        b_prev, b_last = recs[-2], recs[-1]
        self.assertEqual(b_prev.new_branch_id, self.br_b.pk)
        self.assertEqual(b_last.new_branch_id, self.br_c.pk)

        # Inactive new branch rejected
        with self.assertRaises(ValidationError):
            EmployeeService.update_branch_history(
                emp, b_last.pk, actor=self.admin, new_branch=self.br_inactive,
                effective_date=date(2025, 6, 1), reason='فرع غير نشط',
            )

        # Edit latest record (b_last): br_c -> br_a -> syncs emp.assigned_branch & primary assignment
        EmployeeService.update_branch_history(
            emp, b_last.pk, actor=self.admin, new_branch=self.br_a,
            effective_date=date(2025, 6, 5), reason='تصحيح الفرع النهائي',
        )
        emp.refresh_from_db()
        att.refresh_from_db()
        self.assertEqual(emp.assigned_branch_id, self.br_a.pk)
        primary_asgn = EmployeeBranchAssignment.objects.get(employee=emp, is_primary=True)
        self.assertEqual(primary_asgn.branch_id, self.br_a.pk)
        # Historical attendance snapshot completely untouched!
        self.assertEqual(att.assigned_branch_snapshot_id, self.br_a.pk)

        # Edit older record (b_prev): br_b -> br_c -> propagates to b_last.previous_branch!
        EmployeeService.update_branch_history(
            emp, b_prev.pk, actor=self.admin, new_branch=self.br_c,
            effective_date=date(2025, 3, 10), reason='تصحيح النقل الأول',
        )
        b_last.refresh_from_db()
        self.assertEqual(b_last.previous_branch_id, self.br_c.pk)

        # Audit log written with registered action label
        log_qs = SecurityAuditLog.objects.filter(action_type='EMPLOYEE_BRANCH_HISTORY_UPDATED', record_id=str(emp.pk))
        self.assertEqual(log_qs.count(), 2)
        self.assertIn('EMPLOYEE_BRANCH_HISTORY_UPDATED', SecurityAuditLog.ACTION_LABELS)

    def test_history_edit_views_enforce_permissions_datascope_and_idor(self):
        emp_cairo = self._make_emp(name='موظف القاهرة أمن', region=self.cairo, branch=self.br_a)
        emp_giza = self._make_emp(name='موظف الجيزة أمن', region=self.giza, branch=self.br_b)

        EmployeeService.change_status(emp_cairo, new_status='on_leave', actor=self.admin, reason='إجازة', effective_date=date(2025, 4, 1))
        EmployeeService.change_branch(emp_cairo, new_branch=self.br_b, effective_date=date(2025, 4, 1), reason='نقل', actor=self.admin)
        sh = EmployeeStatusHistory.objects.filter(employee=emp_cairo).first()
        bh = EmployeeBranchHistory.objects.filter(employee=emp_cairo).last()

        c = Client()
        # 1. Rep (lacks hr:employees/change_status & change_branch) -> 403
        c.force_login(self.rep_user)
        self.assertEqual(
            c.post(reverse('hr_employee_status_history_edit', args=[emp_cairo.pk, sh.pk]), {
                'new_status': 'active', 'effective_date': '2025-04-02', 'reason': 'x',
            }).status_code,
            403,
        )
        self.assertEqual(
            c.post(reverse('hr_employee_branch_history_edit', args=[emp_cairo.pk, bh.pk]), {
                'new_branch': str(self.br_c.pk), 'effective_date': '2025-04-02', 'reason': 'x',
            }).status_code,
            403,
        )

        # 2. Giza manager accessing Cairo employee (out of DataScope) -> 403 or 404
        c.force_login(self.giza_mgr)
        r_scope = c.post(reverse('hr_employee_status_history_edit', args=[emp_cairo.pk, sh.pk]), {
            'new_status': 'active', 'effective_date': '2025-04-02', 'reason': 'x',
        })
        self.assertIn(r_scope.status_code, (403, 404))

        # 3. Cross-employee IDOR (admin passes emp_giza.pk with emp_cairo's hist_id) -> 404!
        c.force_login(self.admin)
        r_idor_st = c.post(reverse('hr_employee_status_history_edit', args=[emp_giza.pk, sh.pk]), {
            'new_status': 'active', 'effective_date': '2025-04-02', 'reason': 'x',
        })
        self.assertEqual(r_idor_st.status_code, 404)
        r_idor_br = c.post(reverse('hr_employee_branch_history_edit', args=[emp_giza.pk, bh.pk]), {
            'new_branch': str(self.br_c.pk), 'effective_date': '2025-04-02', 'reason': 'x',
        })
        self.assertEqual(r_idor_br.status_code, 404)

        # 4. Authorized superadmin POST succeeds via HTTP
        r_ok = c.post(reverse('hr_employee_status_history_edit', args=[emp_cairo.pk, sh.pk]), {
            'new_status': 'resigned', 'effective_date': '2025-04-05', 'reason': 'تعديل عبر الواجهة',
        })
        self.assertEqual(r_ok.status_code, 302)
        emp_cairo.refresh_from_db()
        self.assertEqual(emp_cairo.employment_status, 'resigned')

    def test_branch_delete_with_history_no_nameerror_and_deactivates(self):
        br_hist = CompanyBranch.objects.create(code='P2-DEL', name='فرع للحذف', area=self.cairo, latitude=Decimal('30.0844'), longitude=Decimal('31.2757'), is_active=True)
        emp = self._make_emp(name='موظف حذف فرع', branch=self.br_a)
        EmployeeService.change_branch(emp, new_branch=br_hist, effective_date=date(2025, 3, 1), reason='نقل', actor=self.admin)
        EmployeeService.change_branch(emp, new_branch=self.br_b, effective_date=date(2025, 4, 1), reason='رجوع', actor=self.admin)
        # Now br_hist is NOT assigned_branch, ONLY referenced in EmployeeBranchHistory!
        c = Client()
        c.force_login(self.admin)
        resp = c.post(reverse('hr_settings'), {'section': 'branch_delete', 'branch_id': str(br_hist.pk)})
        self.assertEqual(resp.status_code, 302)
        br_hist.refresh_from_db()
        # Preserved & deactivated instead of NameError or destructive delete!
        self.assertFalse(br_hist.is_active)

    def test_employee_documents_modal_optional_title_notes_camera_and_mobile_dates(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.utils import timezone
        from hr.models import EmployeeDocument

        emp = self._make_emp(name='موظف مستندات')
        c = Client()
        c.force_login(self.admin)

        # 1. Detail page renders Documents modal with camera uploader, optional title/notes, pre-filled mobile date, and no dead modals
        resp_get = c.get(reverse('hr_employee_detail', args=[emp.pk]))
        self.assertEqual(resp_get.status_code, 200)
        html = resp_get.content.decode('utf-8')
        self.assertIn('id="addEmployeeDocumentModal"', html)
        self.assertIn('إضافة مستند', html)
        self.assertIn('العنوان (اختياري)', html)
        self.assertIn('ملاحظات (اختياري)', html)
        self.assertIn('data-erp-uploader="1"', html)
        self.assertIn('data-erp-camera-trigger="1"', html)
        self.assertIn(f'name="effective_date" value="{timezone.localdate().isoformat()}" dir="ltr"', html)
        self.assertNotIn('id="empAdvanceModal"', html)
        self.assertNotIn('id="empAdjModal"', html)
        self.assertNotIn('id="empLeaveModal"', html)

        # 2. Upload valid PDF with empty title & empty notes -> succeeds and falls back to filename in display
        pdf_bytes = b'%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n'
        upload_1 = SimpleUploadedFile('national_id_scan.pdf', pdf_bytes, content_type='application/pdf')
        resp_post1 = c.post(reverse('hr_employee_document_upload', args=[emp.pk]), {
            'document_type': 'national_id',
            'title': '',
            'notes': '',
            'file': upload_1,
        })
        self.assertEqual(resp_post1.status_code, 302)
        doc1 = EmployeeDocument.objects.filter(employee=emp).order_by('-id').first()
        self.assertIsNotNone(doc1)
        self.assertEqual(doc1.title, '')
        self.assertEqual(doc1.notes, '')
        self.assertEqual(doc1.original_filename, 'national_id_scan.pdf')
        self.assertIn('national_id_scan.pdf', str(doc1))

        # 3. Upload with custom title & notes -> both persisted & rendered cleanly
        upload_2 = SimpleUploadedFile('contract_2026.pdf', pdf_bytes, content_type='application/pdf')
        resp_post2 = c.post(reverse('hr_employee_document_upload', args=[emp.pk]), {
            'document_type': 'employment_contract',
            'title': 'عقد العمل السنوي',
            'notes': 'نسخة موقعة من الطرفين',
            'issue_date': '2026-01-01',
            'expiry_date': '2027-01-01',
            'file': upload_2,
        })
        self.assertEqual(resp_post2.status_code, 302)
        doc2 = EmployeeDocument.objects.filter(employee=emp, document_type='employment_contract').first()
        self.assertEqual(doc2.title, 'عقد العمل السنوي')
        self.assertEqual(doc2.notes, 'نسخة موقعة من الطرفين')

        resp_after = c.get(reverse('hr_employee_detail', args=[emp.pk]))
        after_html = resp_after.content.decode('utf-8')
        self.assertIn('national_id_scan.pdf', after_html)
        self.assertIn('عقد العمل السنوي', after_html)
        self.assertIn('نسخة موقعة من الطرفين', after_html)

        # 4. Unauthorized user (rep without hr:documents/manage) gets 403 on upload
        c.force_login(self.rep_user)
        upload_3 = SimpleUploadedFile('unauth.pdf', pdf_bytes, content_type='application/pdf')
        resp_unauth = c.post(reverse('hr_employee_document_upload', args=[emp.pk]), {
            'document_type': 'other',
            'file': upload_3,
        })
        self.assertEqual(resp_unauth.status_code, 403)

