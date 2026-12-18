from datetime import date
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.urls import reverse

from accounts.models import Role, User
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from hr.leave_service import LeaveService
from hr.models import LeaveType
from hr.services import EmployeeService, HRSeedService
from master_data.management.commands.migrate_media_to_r2 import (
    MEDIA_MODEL_SPECS,
    collect_db_media_inventory,
)
from master_data.media_service import ATTACHMENT_MODEL_MAP, is_storage_key_referenced, store_attachment
from master_data.models import Area, ExpenseType
from master_data.storage import PRIVATE_KEY_PREFIXES
from treasury.models import Vault


VALID_PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


class IntegrationPhase4R2MediaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        AccountingSeedService.ensure_chart_of_accounts()
        HRSeedService.ensure_defaults()
        cls.super_role = Role.objects.get(name='superadmin')
        cls.rep_role = Role.objects.get(name='rep')
        cls.admin = User.objects.create_superuser('r2_admin', 'r2_admin@example.com', 'Pass1234!', role=cls.super_role)
        cls.rep1 = User.objects.create_user('r2_rep1', 'r2_rep1@example.com', 'Pass1234!', role=cls.rep_role)
        cls.rep2 = User.objects.create_user('r2_rep2', 'r2_rep2@example.com', 'Pass1234!', role=cls.rep_role)
        cls.gov = Area.objects.create(name='القاهرة R2', code='R2-CAI', area_type='governorate')
        cls.emp1 = EmployeeService.create_employee(actor=cls.admin, full_name='موظف R2 1', user=cls.rep1, region=cls.gov)
        cls.emp2 = EmployeeService.create_employee(actor=cls.admin, full_name='موظف R2 2', user=cls.rep2, region=cls.gov)

    def test_all_nine_media_models_registered_and_private_prefixes_set(self):
        spec_names = {s[0] for s in MEDIA_MODEL_SPECS}
        self.assertEqual(len(MEDIA_MODEL_SPECS), 9)
        self.assertIn('hr.Employee', spec_names)
        self.assertIn('hr.EmployeeDocument', spec_names)
        self.assertIn('hr.LeaveRequest', spec_names)
        self.assertIn('expensevoucher', ATTACHMENT_MODEL_MAP)
        self.assertIn('hr/documents/', PRIVATE_KEY_PREFIXES)
        self.assertIn('hr/photos/', PRIVATE_KEY_PREFIXES)

    def test_expense_voucher_attachment_roundtrip_no_404(self):
        vault = Vault.objects.create(name='خزنة R2', vault_type='cash', current_balance=Decimal('5000.00'))
        et = ExpenseType.objects.filter(is_active=True).first()
        voucher = ExpenseService.create_expense(
            expense_date=date(2026, 12, 15), expense_type=et, amount=Decimal('150.00'),
            description='مصروف بمرفق', user=self.admin, payment_mode='paid_vault', vault=vault,
        )
        uploaded = SimpleUploadedFile('receipt.pdf', VALID_PDF, content_type='application/pdf')
        att, _ = store_attachment(voucher, uploaded, self.admin)
        self.assertTrue(is_storage_key_referenced(att.storage_key))

        self.client.force_login(self.admin)
        res = self.client.get(reverse('erp_attachment_download', args=[att.pk]))
        self.assertEqual(res.status_code, 200)

    def test_leave_attachment_validation_reference_and_idor_protection(self):
        lt = LeaveType.objects.filter(is_active=True, requires_attachment=False).first()
        LeaveService.ensure_employee_balances(self.emp1, 2026)

        # Reject dangerous file extension
        bad_file = SimpleUploadedFile('malware.exe', b'MZ\x90\x00', content_type='application/octet-stream')
        with self.assertRaises(ValidationError):
            LeaveService.submit_request(
                employee=self.emp1, leave_type=lt, start_date=date(2026, 12, 23), end_date=date(2026, 12, 23),
                actor=self.rep1, reason='Bad file test', attachment=bad_file,
            )

        # Accept valid PDF
        good_file = SimpleUploadedFile('medical.pdf', VALID_PDF, content_type='application/pdf')
        lr = LeaveService.submit_request(
            employee=self.emp1, leave_type=lt, start_date=date(2026, 12, 24), end_date=date(2026, 12, 24),
            actor=self.rep1, reason='Valid medical certificate', attachment=good_file,
        )
        self.assertTrue(bool(lr.attachment.name))
        self.assertTrue(is_storage_key_referenced(lr.attachment.name))

        # Self can download (200)
        self.client.force_login(self.rep1)
        res_self = self.client.get(reverse('hr_leave_attachment_download', args=[lr.pk]))
        self.assertEqual(res_self.status_code, 200)

        # Peer rep MUST get 403 (IDOR blocked)
        self.client.force_login(self.rep2)
        res_peer = self.client.get(reverse('hr_leave_attachment_download', args=[lr.pk]))
        self.assertEqual(res_peer.status_code, 403)

    def test_collect_db_media_inventory_includes_all_hr_models(self):
        """Regression: collect_db_media_inventory must scan hr.Employee, hr.EmployeeDocument, and hr.LeaveRequest."""
        doc = EmployeeService.upload_document(
            self.emp1,
            uploaded_file=SimpleUploadedFile('contract.pdf', VALID_PDF, content_type='application/pdf'),
            document_type='contract',
            title='عقد عمل اختباري',
            actor=self.admin,
        )
        lt = LeaveType.objects.filter(is_active=True, requires_attachment=False).first()
        LeaveService.ensure_employee_balances(self.emp1, 2026)
        lr = LeaveService.submit_request(
            employee=self.emp1, leave_type=lt, start_date=date(2026, 12, 27), end_date=date(2026, 12, 27),
            actor=self.rep1, reason='Inventory check leave',
            attachment=SimpleUploadedFile('leave_doc.pdf', VALID_PDF, content_type='application/pdf'),
        )
        inv = collect_db_media_inventory()
        self.assertIn('hr.Employee', inv['model_counts'])
        self.assertIn('hr.EmployeeDocument', inv['model_counts'])
        self.assertIn('hr.LeaveRequest', inv['model_counts'])
        self.assertIn(doc.storage_key, inv['refs'])
        self.assertIn(lr.attachment.name, inv['refs'])
