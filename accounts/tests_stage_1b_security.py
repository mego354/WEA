from datetime import date
from decimal import Decimal

from django.contrib.auth.models import Permission
from django.contrib.sessions.models import Session
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.management.commands.setup_permissions import bootstrap_permissions_for_migration
from accounts.management.commands.sync_permissions import sync_registered_permissions
from accounts.models import Role, RoleModuleScope, User
from accounting.models import AccountingSettings, ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from activities.models import Agreement, AgreementType, PlannedVisitDay, PlannedVisitItem, Visit, VisitTemplate
from contacts.models import Contact
from contacts.services import delete_contact_safely
from master_data.models import Area, ExpenseType
from master_data.url_utils import safe_redirect_url
from sales.models import CustomerAccount, CustomerTransaction
from treasury.models import Vault, VaultTransaction, VendorAccount, VendorTransaction
from treasury.services import TreasuryService


class Stage1BMigrationSafetyTests(TestCase):
    """P0-02: Clean-slate production migration bootstrap & populated DB protection."""

    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_bootstrap_permissions_for_migration_succeeds_on_empty_prod_db_and_is_idempotent(self):
        Role.objects.all().delete()
        self.assertEqual(Role.objects.count(), 0)

        perm_map = bootstrap_permissions_for_migration()
        self.assertGreaterEqual(len(perm_map), 269)
        self.assertEqual(Role.objects.count(), 5)
        self.assertTrue(Role.objects.filter(name=Role.ROLE_SUPERADMIN, is_active=True).exists())

        # Re-running is idempotent and creates no duplicates
        perm_count_before = Permission.objects.count()
        bootstrap_permissions_for_migration()
        self.assertEqual(Permission.objects.count(), perm_count_before)
        self.assertEqual(Role.objects.count(), 5)

    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_bootstrap_permissions_preserves_custom_roles_on_populated_db(self):
        custom_role = Role.objects.create(
            name='custom_stage1b_role',
            display_name='دور مخصص',
            is_active=True,
        )
        bootstrap_permissions_for_migration()
        custom_role.refresh_from_db()
        self.assertTrue(custom_role.is_active)

    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_cli_setup_permissions_still_blocks_production_without_force_flags(self):
        with self.assertRaises(CommandError) as ctx:
            call_command('setup_permissions', no_audit=True)
        self.assertIn('SAFETY BLOCK', str(ctx.exception))

    @override_settings(DJANGO_ENV='production', IS_PRODUCTION=True)
    def test_bootstrap_permissions_for_migration_uses_historical_apps_models_exclusively(self):
        """REV-007: Historical migrations 0005/0011 must never query live runtime accounts.models.Role."""
        from types import SimpleNamespace
        from unittest.mock import patch
        from django.apps import apps as django_apps
        from django.db import connection

        class _ForbiddenRuntimeModel:
            @property
            def objects(self):
                raise AssertionError("Live runtime model must not be queried during historical migrations")

        Role.objects.all().delete()
        self.assertEqual(Role.objects.count(), 0)

        with patch('accounts.management.commands.setup_permissions.Role', _ForbiddenRuntimeModel()), \
             patch('accounts.management.commands.setup_permissions.RoleModuleScope', _ForbiddenRuntimeModel()):
            perm_map = bootstrap_permissions_for_migration(
                apps=django_apps,
                schema_editor=SimpleNamespace(connection=connection),
            )

        self.assertGreaterEqual(len(perm_map), 269)
        self.assertEqual(Role.objects.count(), 5)
        self.assertTrue(Role.objects.filter(name=Role.ROLE_SUPERADMIN, is_active=True).exists())


class Stage1BExpenseApprovalSecurityTests(TestCase):
    """P0-03: Expense edit/delete permissions & service-layer approval threshold enforcement."""

    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        self.perm_map, _, _ = sync_registered_permissions()
        self.area = Area.objects.create(name='القاهرة مصروف أمني', code='CAI-EXP-SEC')
        self.vault = Vault.objects.create(
            name='خزنة اختبار المصروفات',
            vault_type='cash',
            area=self.area,
            current_balance=Decimal('10000.00'),
            is_active=True,
        )
        self.exp_type = ExpenseType.objects.create(name='مصروف اختبار أمني', is_active=True)
        cfg = AccountingSettings.get_settings()
        cfg.require_expense_approval_above = Decimal('500.00')
        cfg.save(update_fields=['require_expense_approval_above'])

        self.create_only_role = Role.objects.create(name='exp_create_only', display_name='منشئ فقط', is_active=True)
        self.create_only_role.permissions.set([
            self.perm_map['module:accounting'], self.perm_map['module:treasury'],
            self.perm_map['accounting:expenses/list'], self.perm_map['accounting:expenses/create'],
            self.perm_map['treasury:vaults/view'],
        ])
        self.edit_only_role = Role.objects.create(name='exp_edit_only', display_name='معدل فقط', is_active=True)
        self.edit_only_role.permissions.set([
            self.perm_map['module:accounting'], self.perm_map['module:treasury'],
            self.perm_map['accounting:expenses/list'], self.perm_map['accounting:expenses/create'],
            self.perm_map['accounting:expenses/edit'], self.perm_map['treasury:vaults/view'],
        ])
        self.reverse_only_role = Role.objects.create(name='exp_reverse_only', display_name='عاكس فقط', is_active=True)
        self.reverse_only_role.permissions.set([
            self.perm_map['module:accounting'], self.perm_map['module:treasury'],
            self.perm_map['accounting:expenses/list'], self.perm_map['accounting:expenses/reverse'],
        ])
        self.approver_role = Role.objects.create(name='exp_approver', display_name='معتمد مصروفات', is_active=True)
        self.approver_role.permissions.set([
            self.perm_map['module:accounting'], self.perm_map['module:treasury'],
            self.perm_map['accounting:expenses/list'], self.perm_map['accounting:expenses/create'],
            self.perm_map['accounting:expenses/edit'], self.perm_map['accounting:expenses/approve'],
            self.perm_map['accounting:expenses/reverse'], self.perm_map['accounting:expenses/delete'],
            self.perm_map['treasury:vaults/view'],
        ])
        for role in (self.create_only_role, self.edit_only_role, self.reverse_only_role, self.approver_role):
            for mod in ('accounting', 'treasury', 'contacts'):
                RoleModuleScope.objects.update_or_create(
                    role=role, module=mod, defaults={'view_scope': 'all', 'manage_scope': 'all'}
                )

        self.creator = User.objects.create_user(username='exp_creator', email='ec@t.local', password='Password123!', role=self.create_only_role)
        self.editor = User.objects.create_user(username='exp_editor', email='ee@t.local', password='Password123!', role=self.edit_only_role)
        self.reverser = User.objects.create_user(username='exp_reverser', email='er@t.local', password='Password123!', role=self.reverse_only_role)
        self.approver = User.objects.create_user(username='exp_approver', email='ea@t.local', password='Password123!', role=self.approver_role)

    def test_create_only_user_blocked_from_editing_posted_expense(self):
        v = ExpenseService.create_expense(
            expense_date=date(2026, 12, 20), expense_type=self.exp_type,
            amount=Decimal('100.00'), description='مصروف منخفض',
            user=self.creator, payment_mode='paid_vault', vault=self.vault,
        )
        self.assertEqual(v.status, 'posted')
        self.client.force_login(self.creator)
        res = self.client.post(reverse('accounting_expense_edit', args=[v.pk]), {
            'expense_date': '2026-12-20', 'expense_type': str(self.exp_type.pk),
            'amount': '5000.00', 'payment_mode': 'paid_vault', 'payment_method': 'cash',
            'vault': str(self.vault.pk), 'description': 'محاولة تجاوز حد الاعتماد',
        })
        self.assertEqual(res.status_code, 403)
        v.refresh_from_db()
        self.assertEqual(v.amount, Decimal('100.00'))

    def test_edit_only_user_cannot_bypass_threshold_on_posted_expense_in_service_or_view(self):
        v = ExpenseService.create_expense(
            expense_date=date(2026, 12, 20), expense_type=self.exp_type,
            amount=Decimal('200.00'), description='مصروف مرحل',
            user=self.editor, payment_mode='paid_vault', vault=self.vault,
        )
        self.assertEqual(v.status, 'posted')
        bal_before = Vault.objects.get(pk=self.vault.pk).current_balance

        with self.assertRaises(ValidationError):
            ExpenseService.update_expense(v, user=self.editor, amount=Decimal('1500.00'))

        v.refresh_from_db()
        self.assertEqual(v.amount, Decimal('200.00'))
        self.assertEqual(v.status, 'posted')
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).current_balance, bal_before)

        # Approver CAN edit above threshold
        ExpenseService.update_expense(v, user=self.approver, amount=Decimal('1500.00'))
        v.refresh_from_db()
        self.assertEqual(v.amount, Decimal('1500.00'))
        self.assertEqual(Vault.objects.get(pk=self.vault.pk).current_balance, bal_before - Decimal('1300.00'))

    def test_reverse_only_user_cannot_delete_reversed_expense_and_unauthorized_cannot_approve(self):
        v = ExpenseService.create_expense(
            expense_date=date(2026, 12, 20), expense_type=self.exp_type,
            amount=Decimal('900.00'), description='مصروف معلق',
            user=self.creator, payment_mode='paid_vault', vault=self.vault,
        )
        self.assertEqual(v.status, 'pending_approval')

        with self.assertRaises(ValidationError):
            ExpenseService.approve_expense(v, user=self.editor)

        ExpenseService.approve_expense(v, user=self.approver)
        ExpenseService.reverse_expense(v, user=self.reverser, reason='عكس')
        v.refresh_from_db()
        self.assertEqual(v.status, 'reversed')

        self.client.force_login(self.reverser)
        res = self.client.post(reverse('accounting_expense_delete', args=[v.pk]))
        self.assertEqual(res.status_code, 403)
        self.assertTrue(ExpenseVoucher.objects.filter(pk=v.pk).exists())

    def test_expense_edit_evaluates_approve_scope_against_updated_area(self):
        """REV-010: Relocating a posted expense to an out-of-scope area cannot bypass approval threshold."""
        area_b = Area.objects.create(name='الجيزة مصروف أمني', code='GIZ-EXP-SEC')
        area_approver_role = Role.objects.create(
            name='exp_area_approver', display_name='معتمد مصروفات منطقة', is_active=True
        )
        area_approver_role.permissions.set([
            self.perm_map['module:accounting'],
            self.perm_map['module:treasury'],
            self.perm_map['accounting:expenses/list'],
            self.perm_map['accounting:expenses/edit'],
            self.perm_map['accounting:expenses/approve'],
            self.perm_map['treasury:vaults/view'],
        ])
        RoleModuleScope.objects.update_or_create(
            role=area_approver_role, module='accounting',
            defaults={'view_scope': 'area', 'manage_scope': 'area'},
        )
        RoleModuleScope.objects.update_or_create(
            role=area_approver_role, module='treasury',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )
        area_mgr = User.objects.create_user(
            username='exp_area_mgr', email='eam@t.local', password='Password123!', role=area_approver_role
        )
        area_mgr.assigned_areas.set([self.area])

        # Voucher created by company-wide approver in Area A (below threshold 500)
        v = ExpenseService.create_expense(
            expense_date=date(2026, 12, 20),
            expense_type=self.exp_type,
            amount=Decimal('200.00'),
            description='مصروف منطقة أ',
            user=self.approver,
            payment_mode='paid_vault',
            vault=self.vault,
            area=self.area,
        )
        self.assertEqual(v.status, 'posted')

        # Attempting to move voucher to Area B (outside area_mgr's scope) AND exceed threshold must fail
        with self.assertRaises(ValidationError):
            ExpenseService.update_expense(
                v, user=area_mgr, amount=Decimal('1500.00'), area=area_b
            )

        v.refresh_from_db()
        self.assertEqual(v.amount, Decimal('200.00'))
        self.assertEqual(v.area_id, self.area.pk)

        # Staying within Area A succeeds because area_mgr holds approve permission in Area A
        ExpenseService.update_expense(
            v, user=area_mgr, amount=Decimal('1500.00'), area=self.area
        )
        v.refresh_from_db()
        self.assertEqual(v.amount, Decimal('1500.00'))
        self.assertEqual(v.area_id, self.area.pk)


class Stage1BContactDeletionProtectionTests(TestCase):
    """P0-04: Contact deletion protects operational & financial history while allowing unused shells."""

    def setUp(self):
        self.area = Area.objects.create(name='القاهرة جهات', code='CAI-CNT-P04')
        self.brick = Area.objects.create(name='المعادي جهات', code='MAD-CNT-P04', parent=self.area)
        self.superadmin_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.admin = User.objects.create_superuser(
            username='cnt_admin', email='cnt_admin@t.local', password='Password123!',
            role=self.superadmin_role,
        )
        self.tpl = VisitTemplate.objects.create(name='قالب اختبار', active=True)
        self.agr_type = AgreementType.objects.create(name='اتفاقية اختبار')

    def _make_contact(self, name, is_customer=True, is_supplier=False):
        return Contact.objects.create(
            name=name, is_customer=is_customer, is_supplier=is_supplier,
            status='customer', area=self.area, brick=self.brick, created_by=self.admin,
        )

    def test_contact_with_visit_agreement_planned_or_ledger_cannot_be_deleted(self):
        c_visit = self._make_contact('عميل بزيارة')
        Visit.objects.create(contact=c_visit, owner=self.admin, template=self.tpl, date=date(2026, 12, 20))
        with self.assertRaises(ValidationError):
            delete_contact_safely(c_visit, user=self.admin)
        self.assertTrue(Contact.objects.filter(pk=c_visit.pk).exists())

        c_agr = self._make_contact('عميل باتفاقية')
        Agreement.objects.create(title='اتفاقية', type=self.agr_type, customer=c_agr, amount=Decimal('100.00'))
        with self.assertRaises(ValidationError):
            delete_contact_safely(c_agr, user=self.admin)
        self.assertTrue(Contact.objects.filter(pk=c_agr.pk).exists())

        c_plan = self._make_contact('عميل بخطة')
        pday = PlannedVisitDay.objects.create(assignee=self.admin, date=date(2026, 12, 21))
        PlannedVisitItem.objects.create(plan_day=pday, contact=c_plan, template=self.tpl)
        with self.assertRaises(ValidationError):
            delete_contact_safely(c_plan, user=self.admin)
        self.assertTrue(Contact.objects.filter(pk=c_plan.pk).exists())

        c_cust_tx = self._make_contact('عميل برصيد افتتاحي')
        c_acc = CustomerAccount.get_or_create_for_customer(c_cust_tx)
        CustomerTransaction.objects.create(
            account=c_acc, transaction_type='debit', reason='opening',
            debit=Decimal('500.00'), running_balance=Decimal('500.00'), description='رصيد افتتاحي',
        )
        with self.assertRaises(ValidationError):
            delete_contact_safely(c_cust_tx, user=self.admin)
        self.assertTrue(CustomerTransaction.objects.filter(account=c_acc).exists())

        c_vend_tx = self._make_contact('مورد برصيد افتتاحي', is_customer=False, is_supplier=True)
        v_acc = VendorAccount.get_or_create_for_supplier(c_vend_tx)
        VendorTransaction.objects.create(
            account=v_acc, transaction_type='credit', reason='opening',
            credit=Decimal('750.00'), running_balance=Decimal('750.00'), description='رصيد مورد افتتاحي',
        )
        with self.assertRaises(ValidationError):
            delete_contact_safely(c_vend_tx, user=self.admin)
        self.assertTrue(VendorTransaction.objects.filter(account=v_acc).exists())

    def test_unused_contact_with_empty_auto_account_shells_deletes_safely(self):
        c_empty = self._make_contact('عميل جديد فارغ', is_customer=True, is_supplier=True)
        CustomerAccount.get_or_create_for_customer(c_empty)
        VendorAccount.get_or_create_for_supplier(c_empty)
        deleted = delete_contact_safely(c_empty, user=self.admin)
        self.assertEqual(deleted['id'], c_empty.pk)
        self.assertFalse(Contact.objects.filter(pk=c_empty.pk).exists())

    def test_contact_referenced_in_journal_entry_line_cannot_be_deleted(self):
        """REV-006: Deleting a contact referenced on an immutable GL JournalEntryLine must be blocked."""
        from accounting.models import JournalEntryLine
        from accounting.posting_service import AccountingPostingService, FiscalPeriodService

        AccountingSeedService.ensure_chart_of_accounts()
        FiscalPeriodService.get_period_for_date(date(2026, 12, 20))
        c_je = self._make_contact('عميل مرتبط بقيد يومية')
        acc_cash = AccountingPostingService.get_account_by_code('1110')
        acc_rev = AccountingPostingService.get_account_by_code('4100')

        AccountingPostingService.post_journal_entry(
            entry_date=date(2026, 12, 20),
            description='قيد اختبار حماية جهة اتصال',
            lines_data=[
                {'account': acc_cash, 'debit': Decimal('100.00'), 'credit': Decimal('0.00'), 'contact': c_je},
                {'account': acc_rev, 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
            ],
            user=self.admin,
            source_type='manual',
            allow_control_account=True,
        )

        with self.assertRaises(ValidationError) as ctx:
            delete_contact_safely(c_je, user=self.admin)
        self.assertIn('قيود يومية محاسبية', str(ctx.exception))
        self.assertTrue(Contact.objects.filter(pk=c_je.pk).exists())
        self.assertTrue(JournalEntryLine.objects.filter(contact=c_je).exists())


class Stage1BVaultReversalAllowlistTests(TestCase):
    """P0-05: Strict explicit allowlist for manual VaultTransaction reversals."""

    def setUp(self):
        self.area = Area.objects.create(name='القاهرة خزنة', code='CAI-VLT-P05')
        self.superadmin_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.admin = User.objects.create_superuser(
            username='vlt_admin', email='vlt_admin@t.local', password='Password123!',
            role=self.superadmin_role,
        )
        self.vault = Vault.objects.create(
            name='خزنة اختبار العكس', vault_type='cash', area=self.area,
            current_balance=Decimal('1000.00'), is_active=True,
        )

    def test_protected_and_unknown_reference_types_cannot_be_reversed_manually(self):
        blocked_types = [
            'expense_voucher_edit',
            'vendor_payment_adjustment',
            'vendor_payment_transfer_out',
            'vendor_payment_transfer_in',
            'collection_adjustment',
            'opening_balance',
            'vendor_payment',
            'customer_collection',
            'payroll_payment',
            'employee_advance',
            'vault_transfer_out',
            'some_unknown_future_type',
        ]
        for rtype in blocked_types:
            tx = VaultTransaction.objects.create(
                vault=self.vault, transaction_type='outflow',
                previous_balance=Decimal('1000.00'), amount=Decimal('50.00'),
                running_balance=Decimal('950.00'), reference_type=rtype,
                description=f'test {rtype}', created_by=self.admin,
            )
            with self.assertRaises(ValidationError, msg=f"Should block manual reversal of {rtype}"):
                TreasuryService.reverse_vault_transaction(tx_id=tx.pk, user=self.admin)

    def test_standalone_deposit_can_be_reversed_manually(self):
        dep_tx = TreasuryService.deposit_funds(
            vault=self.vault, amount=Decimal('250.00'), description='إيداع يدوي', user=self.admin
        )
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('1250.00'))

        TreasuryService.reverse_vault_transaction(tx_id=dep_tx.pk, user=self.admin, reason='خطأ')
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('1000.00'))


class Stage1BApplicationSecurityP06Tests(TestCase):
    """P0-06: Open redirects, started-visit edit, POST logout, session revocation, scopes, API limits."""

    def setUp(self):
        self.perm_map, _, _ = sync_registered_permissions()
        self.cairo = Area.objects.create(name='القاهرة أمن', code='CAI-P06')
        self.nasr = Area.objects.create(name='مدينة نصر أمن', code='NSR-P06', parent=self.cairo)
        self.giza = Area.objects.create(name='الجيزة أمن', code='GIZ-P06')
        self.dokki = Area.objects.create(name='الدقي أمن', code='DOK-P06', parent=self.giza)

        self.superadmin_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.manager_role = Role.objects.get(name=Role.ROLE_MANAGER)
        self.rep_role = Role.objects.get(name=Role.ROLE_REP)

        self.admin = User.objects.create_superuser(
            username='sec_admin', email='sec_admin@t.local', password='Password123!',
            role=self.superadmin_role,
        )
        self.cairo_mgr = User.objects.create_user(
            username='sec_cmgr', email='sec_cmgr@t.local', password='Password123!',
            role=self.manager_role,
        )
        self.cairo_mgr.assigned_areas.set([self.cairo])
        self.giza_rep = User.objects.create_user(
            username='sec_grep', email='sec_grep@t.local', password='Password123!',
            role=self.rep_role,
        )
        self.giza_rep.assigned_areas.set([self.dokki])

    def test_safe_redirect_url_blocks_external_and_protocol_relative(self):
        rf = RequestFactory()
        req = rf.get('/', HTTP_HOST='testserver')
        self.assertEqual(safe_redirect_url(req, 'https://evil.com/phish', 'home'), reverse('home'))
        self.assertEqual(safe_redirect_url(req, '//evil.com/phish', 'home'), reverse('home'))
        self.assertEqual(safe_redirect_url(req, '/\\evil.com', 'home'), reverse('home'))
        self.assertEqual(safe_redirect_url(req, 'javascript:alert(1)', 'home'), reverse('home'))
        self.assertEqual(safe_redirect_url(req, '/contacts/1/?tab=overview', 'home'), '/contacts/1/?tab=overview')

    def test_logout_requires_post_and_rejects_get(self):
        self.client.force_login(self.admin)
        res_get = self.client.get(reverse('logout'))
        self.assertEqual(res_get.status_code, 405)
        self.assertTrue(self.client.session.get('_auth_user_id'))

        res_post = self.client.post(reverse('logout'))
        self.assertEqual(res_post.status_code, 302)
        self.assertFalse(self.client.session.get('_auth_user_id'))

    def test_password_reset_revokes_target_sessions_without_revoking_admin(self):
        target_client = Client()
        self.assertTrue(target_client.login(username='sec_grep', password='Password123!'))
        target_session_key = target_client.session.session_key
        self.assertTrue(Session.objects.filter(session_key=target_session_key).exists())

        self.client.force_login(self.admin)
        admin_session_key = self.client.session.session_key
        res = self.client.post(reverse('user_reset_password', args=[self.giza_rep.pk]), {
            'new_password': 'NewPassword456!',
            'confirm_password': 'NewPassword456!',
        })
        self.assertEqual(res.status_code, 302)
        self.assertFalse(Session.objects.filter(session_key=target_session_key).exists())
        self.assertTrue(Session.objects.filter(session_key=admin_session_key).exists())

    def test_invalid_role_scopes_rejected_atomically(self):
        self.client.force_login(self.admin)
        res = self.client.post(reverse('role_create'), {
            'name': 'bad_scope_role',
            'display_name': 'دور بنطاق غير صالح',
            'view_scope_sales': 'invalid_all_plus',
        })
        self.assertEqual(res.status_code, 302)
        self.assertFalse(Role.objects.filter(name='bad_scope_role').exists())

    def test_user_create_false_is_active_stays_false(self):
        self.client.force_login(self.admin)
        res = self.client.post(reverse('user_create'), {
            'name': 'مستخدم غير مفعل',
            'email': 'inactive_test@t.local',
            'password': 'Password123!',
            'confirm_password': 'Password123!',
            'role': str(self.rep_role.pk),
            'is_active': 'false',
            'assigned_areas': [str(self.nasr.pk)],
        })
        self.assertEqual(res.status_code, 302)
        u = User.objects.get(email='inactive_test@t.local')
        self.assertFalse(u.is_active)

    def test_audit_log_search_requires_superadmin(self):
        self.client.force_login(self.cairo_mgr)
        res = self.client.get(reverse('list_suggestions_api') + '?module=audit_logs&q=a')
        self.assertEqual(res.status_code, 403)

    def test_customers_search_api_clamps_invalid_and_huge_limits(self):
        self.client.force_login(self.admin)
        res_bad = self.client.get(reverse('customers_search_api') + '?limit=abc')
        self.assertEqual(res_bad.status_code, 200)
        res_huge = self.client.get(reverse('customers_search_api') + '?limit=999999')
        self.assertEqual(res_huge.status_code, 200)

    def test_started_visit_cannot_swap_template_or_contact_and_cross_scope_duplicate_check_blocked(self):
        tpl = VisitTemplate.objects.create(name='قالب أمن 1', active=True)
        tpl2 = VisitTemplate.objects.create(name='قالب أمن 2', active=True)
        contact = Contact.objects.create(
            name='عميل زيارة أمن', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=self.admin,
        )
        visit = Visit.objects.create(
            contact=contact, owner=self.cairo_mgr, template=tpl,
            date=date(2026, 12, 20), status='started', started_at=timezone.now(),
        )
        self.client.force_login(self.admin)
        res_edit = self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'template': str(tpl2.pk),
            'date': '2026-12-25',
        })
        self.assertEqual(res_edit.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.template_id, tpl.pk)
        self.assertEqual(visit.date, date(2026, 12, 20))

        # Cairo manager cannot probe Giza rep via duplicate visit check API
        self.client.force_login(self.cairo_mgr)
        res_dup = self.client.get(
            reverse('visit_check_duplicate_api')
            + f'?contact_id={contact.pk}&date=2026-12-20&owner_id={self.giza_rep.pk}'
        )
        self.assertEqual(res_dup.status_code, 403)

    def test_delete_user_safely_blocks_active_open_visit_and_keeps_sentinel_synced(self):
        """REV-002: Deleting a user with an open visit is blocked; archiving closed visits clears sentinel."""
        from accounts.services import delete_user_safely

        open_rep = User.objects.create_user(
            username='open_visit_rep', email='open_visit_rep@t.local',
            password='Password123!', role=self.rep_role,
        )
        open_rep.assigned_areas.set([self.nasr])
        tpl = VisitTemplate.objects.create(name='قالب حارس حذف مستخدم', active=True)
        contact = Contact.objects.create(
            name='عميل حارس حذف', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=self.admin,
        )
        visit = Visit.objects.create(
            contact=contact, owner=open_rep, template=tpl,
            date=timezone.localdate(), status='started', started_at=timezone.now(),
        )
        self.assertEqual(visit.active_open_owner_id, open_rep.pk)

        # Must block deletion while open visit exists
        with self.assertRaises(ValidationError):
            delete_user_safely(open_rep, actor=self.admin)
        visit.refresh_from_db()
        self.assertTrue(User.objects.filter(pk=open_rep.pk).exists())
        self.assertEqual(visit.owner_id, open_rep.pk)
        self.assertEqual(visit.active_open_owner_id, open_rep.pk)

        # Once the visit is ended, deletion succeeds and archived visit keeps active_open_owner_id=None
        visit.status = 'finished'
        visit.ended_at = timezone.now()
        visit.save(update_fields=['status', 'ended_at'])
        delete_user_safely(open_rep, actor=self.admin)

        self.assertFalse(User.objects.filter(pk=open_rep.pk).exists())
        visit.refresh_from_db()
        self.assertEqual(visit.owner.username, 'historical_archive@wea.com')
        self.assertIsNone(visit.active_open_owner_id)
