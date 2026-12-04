import datetime
from pathlib import Path
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import RequestFactory, TestCase
from django.utils import timezone

from accounts.models import Role, SecurityAuditLog
from activities.models import Visit, VisitPlan, VisitPlanEditRequest, VisitTemplate, VisitTemplateQuestion
from contacts.models import Contact
from master_data.db_ops.backup import BackupMetadata, plan_retention_cleanup
from master_data.db_ops.safety import assert_local_only_target, get_db_status_dict
from master_data.models import Area, CompanyProfile
from master_data.templatetags.erp_tags import get_admin_dashboard_metrics
from sales.models import CustomerTransaction
from treasury.models import VaultTransaction

User = get_user_model()


class DatabasePortabilityAndAdminSecurityTests(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.sa_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'Super Admin', 'is_super': True, 'is_active': True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MEDICAL_REP,
            defaults={'display_name': 'Medical Rep', 'is_rep': True, 'is_active': True},
        )
        self.superadmin = User.objects.create_superuser(
            username='db_test_sa', email='sa@test.local', password='Password123!', role=self.sa_role
        )
        self.staff_rep = User.objects.create_user(
            username='db_test_staff', email='staff@test.local', password='Password123!', role=self.rep_role, is_staff=True
        )
        self.area = Area.objects.create(name='Test Gov', code='TGOV')
        self.contact = Contact.objects.create(name='Dr. Test', is_customer=True, status='customer', area=self.area)
        self.template = VisitTemplate.objects.create(name='test_tpl', display_name_ar='نموذج اختبار')

    def test_db_status_never_exposes_password(self):
        status = get_db_status_dict()
        self.assertTrue(status['connected'])
        self.assertNotIn('password', status)
        self.assertIn('password_configured', status)

    def test_local_guard_blocks_production_env(self):
        with self.settings(DJANGO_ENV='production'):
            with self.assertRaises(RuntimeError):
                assert_local_only_target('db_restore')

    def test_partial_unique_guards_work_on_both_engines(self):
        today = timezone.localdate()
        # 1. Single open visit per owner
        Visit.objects.create(
            contact=self.contact, owner=self.superadmin, date=today, status='started', ended_at=None
        )
        with self.assertRaises(ValidationError):
            Visit.objects.create(
                contact=self.contact, owner=self.superadmin, date=today, status='started', ended_at=None
            )

        # 2. Single pending edit request per plan
        plan = VisitPlan.objects.create(
            plan_id='VP-TEST-1', assignee=self.superadmin, date=today, created_by=self.superadmin
        )
        VisitPlanEditRequest.objects.create(
            plan=plan, requested_by=self.superadmin, status='pending'
        )
        with self.assertRaises(ValidationError):
            VisitPlanEditRequest.objects.create(
                plan=plan, requested_by=self.superadmin, status='pending'
            )

        # 3. Unique non-empty system_key per template (multiple empty keys allowed)
        VisitTemplateQuestion.objects.create(template=self.template, text_ar='Q1', system_key='', order=1)
        VisitTemplateQuestion.objects.create(template=self.template, text_ar='Q2', system_key='', order=2)
        VisitTemplateQuestion.objects.create(template=self.template, text_ar='Outcome', system_key='visit_outcome', order=3)
        with self.assertRaises(ValidationError):
            VisitTemplateQuestion.objects.create(template=self.template, text_ar='Outcome 2', system_key='visit_outcome', order=4)

    def test_immutable_admin_blocks_add_change_delete_but_singleton_editable(self):
        req = self.rf.get('/admin/')
        req.user = self.superadmin
        for model in (CustomerTransaction, VaultTransaction):
            ma = admin.site._registry[model]
            self.assertFalse(ma.has_add_permission(req))
            self.assertFalse(ma.has_change_permission(req))
            self.assertFalse(ma.has_delete_permission(req))

        cp_admin = admin.site._registry[CompanyProfile]
        self.assertTrue(cp_admin.has_change_permission(req))
        self.assertFalse(cp_admin.has_delete_permission(req))

    def test_contact_admin_gold_actions_work_and_audit(self):
        req = self.rf.post('/admin/contacts/contact/')
        req.user = self.superadmin
        ma = admin.site._registry[Contact]
        with patch.object(ma, 'message_user'):
            ma.mark_gold(req, Contact.objects.filter(pk=self.contact.pk))
        self.contact.refresh_from_db()
        self.assertTrue(self.contact.is_gold)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='CONTACT_GOLD_UPDATED', record_id=self.contact.pk).exists())

        with patch.object(ma, 'message_user'):
            ma.unmark_gold(req, Contact.objects.filter(pk=self.contact.pk))
        self.contact.refresh_from_db()
        self.assertFalse(self.contact.is_gold)

    def test_visit_plan_admin_blocks_deleting_plan_with_started_visit(self):
        today = timezone.localdate()
        plan = VisitPlan.objects.create(
            plan_id='VP-LOCK-1', assignee=self.superadmin, date=today, created_by=self.superadmin
        )
        Visit.objects.create(
            contact=self.contact, owner=self.superadmin, plan=plan, date=today, status='started', ended_at=None
        )
        req = self.rf.post('/admin/activities/visitplan/')
        req.user = self.superadmin
        ma = admin.site._registry[VisitPlan]
        with self.assertRaises(PermissionDenied):
            ma.delete_model(req, plan)

    def test_admin_dashboard_metrics_restricted_for_non_superadmin_staff(self):
        req_staff = self.rf.get('/admin/')
        req_staff.user = self.staff_rep
        m_staff = get_admin_dashboard_metrics({'request': req_staff})
        self.assertTrue(m_staff['restricted'])
        self.assertEqual(m_staff['sales']['total_orders'], 0)

        req_sa = self.rf.get('/admin/')
        req_sa.user = self.superadmin
        m_sa = get_admin_dashboard_metrics({'request': req_sa})
        self.assertFalse(m_sa['restricted'])

    def test_retention_planner_never_deletes_last_backup(self):
        now = datetime.datetime.now()
        fake = [
            BackupMetadata(Path(f'mysql_daily_{(now - datetime.timedelta(days=i)):%Y%m%d}_030000.sql.gz'), 'mysql', 'daily', now - datetime.timedelta(days=i), 1024, True)
            for i in range(12)
        ]
        with patch('master_data.db_ops.backup.list_backups', return_value=fake):
            plan = plan_retention_cleanup(keep_daily=3, keep_weekly=1, keep_monthly=1, keep_pre_deploy=1)
        self.assertGreaterEqual(len(plan['keep']), 3)
        self.assertGreater(len(plan['delete']), 0)
