from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, override_settings

from accounts.models import Role, RoleModuleScope, UserSettings
from activities.models import VisitTemplate
from master_data.models import (
    AccountTypeReportGroup,
    Area,
    CompanyProfile,
    ContactAccountType,
    ContactSpecialty,
    LocationSettings,
    PurchaseSettings,
    R2StorageConfig,
    SalesSettings,
)
from notifications.models import RoleNotificationRule
from notifications.services import NotificationService
from reports.models import ReportDefinition

User = get_user_model()


class DeploymentSafetyAndSettingsPreservationTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())
        NotificationService.seed_default_rules(overwrite=False)

    def test_sync_permissions_preserves_custom_roles_permissions_scopes_notifications_and_settings(self):
        manager = Role.objects.get(name=Role.ROLE_MANAGER)
        superadmin = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        target_user = User.objects.create_user(
            username='notif_target@wea.com', email='notif_target@wea.com', password='Password123!', role=manager
        )

        # Customize canonical role permission (remove one, add one explicit-only if absent)
        removed_perm = Permission.objects.get(codename='sales:orders/approve')
        manager.permissions.remove(removed_perm)

        # Toggle an EXPLICIT_ROLE_ONLY permission OFF on superadmin
        explicit_perm = Permission.objects.get(codename='treasury:vaults/settle')
        superadmin.permissions.remove(explicit_perm)

        # Customize a RoleModuleScope
        scope = RoleModuleScope.objects.get(role=manager, module='sales')
        scope.view_scope = 'all'
        scope.manage_scope = 'own'
        scope.save()

        # Create an active custom role (like rep_bypass_gps)
        custom_role = Role.objects.create(
            name='rep_bypass_gps',
            display_name='مندوب بتجاوز GPS',
            is_active=True,
            is_rep=True,
        )
        bypass_perm = Permission.objects.get(codename='activities:visits/bypass_gps_end')
        custom_role.permissions.add(bypass_perm)

        # Customize a RoleNotificationRule including specific_users targeting
        rule = RoleNotificationRule.objects.filter(role=manager).first()
        self.assertIsNotNone(rule)
        original_enabled = not rule.is_enabled
        rule.is_enabled = original_enabled
        rule.delivery_mode = 'in_app_only'
        rule.save()
        rule.specific_users.add(target_user)

        # Customize ALL singleton settings
        company = CompanyProfile.objects.get_or_create(id=1)[0]
        company.company_name = 'WEA Custom Host Name'
        company.save()
        loc = LocationSettings.objects.get_or_create(id=1)[0]
        loc.tolerance = 475
        loc.save()
        sales_cfg = SalesSettings.objects.get_or_create(id=1)[0]
        sales_cfg.require_manager_approval = False
        sales_cfg.save()
        purch_cfg = PurchaseSettings.objects.get_or_create(id=1)[0]
        purch_cfg.require_manager_approval = False
        purch_cfg.save()
        user_cfg = UserSettings.objects.get_or_create(id=1)[0]
        user_cfg.auto_create_rep_warehouse = not user_cfg.auto_create_rep_warehouse
        expected_auto_wh = user_cfg.auto_create_rep_warehouse
        user_cfg.save()
        from decimal import Decimal
        r2_cfg = R2StorageConfig.objects.get_or_create(id=1)[0]
        r2_cfg.usd_to_egp_rate = Decimal('54.75')
        r2_cfg.save()

        # Customize operational config tables
        report_group, _ = AccountTypeReportGroup.objects.get_or_create(
            name='مجموعة اختبار مخصصة',
            defaults={'code': 'custom_host_test_group', 'account_types': ['CustomHostAccountType'], 'is_active': True, 'display_order': 99},
        )
        specialty, _ = ContactSpecialty.objects.get_or_create(
            name='CustomHostSpecialty', defaults={'is_active': True}
        )
        account_type, _ = ContactAccountType.objects.get_or_create(
            name='CustomHostAccountType', defaults={'is_active': True}
        )
        report_def, _ = ReportDefinition.objects.get_or_create(
            slug='custom-host-report',
            defaults={
                'name': 'تقرير مخصص',
                'is_builtin': False,
                'is_active': True,
            },
        )
        visit_tpl, _ = VisitTemplate.objects.get_or_create(
            name='Custom Host Visit Template',
            defaults={'display_name_ar': 'قالب مخصص', 'active': True},
        )

        # Delete one catalog permission to prove sync_permissions re-creates missing definitions
        missing_codename = 'contacts:contacts/manage_gold'
        Permission.objects.filter(codename=missing_codename).delete()
        self.assertFalse(Permission.objects.filter(codename=missing_codename).exists())

        # Run sync_permissions TWICE (proves idempotency)
        call_command('sync_permissions', no_audit=True, stdout=StringIO())
        call_command('sync_permissions', no_audit=True, stdout=StringIO())

        # Missing catalog permission was recreated
        self.assertTrue(Permission.objects.filter(codename=missing_codename).exists())
        self.assertTrue(Permission.objects.filter(codename='contacts:contacts/delete_address').exists())

        # Canonical role customizations preserved
        manager.refresh_from_db()
        superadmin.refresh_from_db()
        self.assertFalse(manager.permissions.filter(codename='sales:orders/approve').exists())
        self.assertFalse(superadmin.permissions.filter(codename='treasury:vaults/settle').exists())

        # Custom role preserved and still active
        custom_role.refresh_from_db()
        self.assertTrue(custom_role.is_active)
        self.assertTrue(custom_role.permissions.filter(codename='activities:visits/bypass_gps_end').exists())

        # RoleModuleScope preserved
        scope.refresh_from_db()
        self.assertEqual(scope.view_scope, 'all')
        self.assertEqual(scope.manage_scope, 'own')

        # RoleNotificationRule & specific_users preserved (even after seed_notification_rules without --overwrite)
        call_command('seed_notification_rules', stdout=StringIO())
        rule.refresh_from_db()
        self.assertEqual(rule.is_enabled, original_enabled)
        self.assertEqual(rule.delivery_mode, 'in_app_only')
        self.assertEqual(list(rule.specific_users.values_list('id', flat=True)), [target_user.id])

        # All singleton settings preserved
        self.assertEqual(CompanyProfile.objects.get(id=1).company_name, 'WEA Custom Host Name')
        self.assertEqual(LocationSettings.objects.get(id=1).tolerance, 475)
        self.assertFalse(SalesSettings.objects.get(id=1).require_manager_approval)
        self.assertFalse(PurchaseSettings.objects.get(id=1).require_manager_approval)
        self.assertEqual(UserSettings.objects.get(id=1).auto_create_rep_warehouse, expected_auto_wh)
        self.assertEqual(R2StorageConfig.objects.get(id=1).usd_to_egp_rate, Decimal('54.75'))

        # Operational config tables preserved
        self.assertTrue(AccountTypeReportGroup.objects.filter(pk=report_group.pk).exists())
        self.assertTrue(ContactSpecialty.objects.filter(pk=specialty.pk).exists())
        self.assertTrue(ContactAccountType.objects.filter(pk=account_type.pk).exists())
        self.assertTrue(ReportDefinition.objects.filter(pk=report_def.pk, name='تقرير مخصص').exists())
        self.assertTrue(VisitTemplate.objects.filter(pk=visit_tpl.pk, display_name_ar='قالب مخصص').exists())

    @override_settings(DJANGO_ENV='production', DEBUG=False)
    def test_destructive_commands_refuse_production_without_explicit_confirmation(self):
        with self.assertRaises(CommandError):
            call_command('setup_permissions', no_audit=True, stdout=StringIO())

        with self.assertRaises(CommandError):
            call_command('setup_permissions', force_reset_roles=True, no_audit=True, stdout=StringIO())

        with self.assertRaises(CommandError):
            call_command('migrate_to_canonical_roles', stdout=StringIO())

        with self.assertRaises(CommandError):
            call_command('seed_notification_rules', overwrite=True, stdout=StringIO())

        # Safe commands succeed in production
        call_command('sync_permissions', no_audit=True, stdout=StringIO())
        call_command('setup_permissions', permissions_only=True, no_audit=True, stdout=StringIO())
        call_command('seed_notification_rules', stdout=StringIO())

    def test_dev_commands_refuse_production_with_debug_false_and_debug_true(self):
        existing_area_count = Area.objects.count()
        existing_tpl_count = VisitTemplate.objects.count()

        for debug_flag in (False, True):
            with override_settings(DJANGO_ENV='production', DEBUG=debug_flag):
                with self.assertRaises(CommandError):
                    call_command('seed_activities', templates_only=True, stdout=StringIO())
                with self.assertRaises(CommandError):
                    call_command('setup_egypt_areas', stdout=StringIO())
                with self.assertRaises(CommandError):
                    call_command('cleanup_test_activities', visit_ids=[99999], stdout=StringIO())

        # Zero DB mutations occurred while blocked
        self.assertEqual(Area.objects.count(), existing_area_count)
        self.assertEqual(VisitTemplate.objects.count(), existing_tpl_count)

    @override_settings(DJANGO_ENV='local')
    def test_dev_commands_remain_allowed_in_local_env(self):
        call_command('seed_activities', templates_only=True, stdout=StringIO())
        call_command('setup_egypt_areas', stdout=StringIO())
        call_command('cleanup_test_activities', stdout=StringIO())
        self.assertTrue(Area.objects.filter(code='01', parent__isnull=True).exists())

    @override_settings(DJANGO_ENV='local', SECRET_KEY='test-deployment-check-secure-key')
    def test_db_deploy_check_detects_missing_permissions_role_and_singletons_without_mutating(self):
        # Ensure core singletons exist first for baseline pass
        CompanyProfile.objects.get_or_create(id=1)
        LocationSettings.objects.get_or_create(id=1)
        SalesSettings.objects.get_or_create(id=1)
        PurchaseSettings.objects.get_or_create(id=1)

        # Baseline passes
        out = StringIO()
        call_command('db_deploy_check', stdout=out, stderr=StringIO())
        self.assertIn('Deployment check PASSED', out.getvalue())

        # 1. Missing permission definition detected (and NOT auto-created)
        Permission.objects.filter(codename='contacts:contacts/delete_address').delete()
        err = StringIO()
        with self.assertRaises(CommandError):
            call_command('db_deploy_check', stdout=StringIO(), stderr=err)
        self.assertIn('contacts:contacts/delete_address', err.getvalue())
        self.assertFalse(Permission.objects.filter(codename='contacts:contacts/delete_address').exists())
        call_command('sync_permissions', no_audit=True, stdout=StringIO())

        # 2. Inactive superadmin role detected (and NOT auto-reactivated)
        sa_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        sa_role.is_active = False
        sa_role.save(update_fields=['is_active'])
        err2 = StringIO()
        with self.assertRaises(CommandError):
            call_command('db_deploy_check', stdout=StringIO(), stderr=err2)
        self.assertIn('INACTIVE', err2.getvalue())
        sa_role.refresh_from_db()
        self.assertFalse(sa_role.is_active)
        sa_role.is_active = True
        sa_role.save(update_fields=['is_active'])

        # 3. Missing core singleton detected (and NOT auto-created!)
        SalesSettings.objects.filter(id=1).delete()
        err3 = StringIO()
        with self.assertRaises(CommandError):
            call_command('db_deploy_check', stdout=StringIO(), stderr=err3)
        self.assertIn('SalesSettings', err3.getvalue())
        self.assertFalse(SalesSettings.objects.filter(id=1).exists())

    def test_contact_delete_address_migration_preserves_existing_non_superadmin_roles(self):
        import importlib
        mig = importlib.import_module('accounts.migrations.0021_add_contact_delete_address_permission')
        from django.apps import apps as django_apps

        manager = Role.objects.get(name=Role.ROLE_MANAGER)
        rep = Role.objects.get(name=Role.ROLE_REP)
        superadmin = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        custom_role = Role.objects.create(name='custom_host_role', display_name='دور مخصص', is_active=True)

        manager_before = set(manager.permissions.values_list('codename', flat=True))
        rep_before = set(rep.permissions.values_list('codename', flat=True))
        custom_before = set(custom_role.permissions.values_list('codename', flat=True))

        # Remove permission then re-run forward migration function
        Permission.objects.filter(codename='contacts:contacts/delete_address').delete()
        mig.add_contact_delete_address_permission_forward(django_apps, connection.schema_editor())

        self.assertTrue(superadmin.permissions.filter(codename='contacts:contacts/delete_address').exists())
        self.assertEqual(set(manager.permissions.values_list('codename', flat=True)), manager_before)
        self.assertEqual(set(rep.permissions.values_list('codename', flat=True)), rep_before)
        self.assertEqual(set(custom_role.permissions.values_list('codename', flat=True)), custom_before)
        self.assertFalse(manager.permissions.filter(codename='contacts:contacts/delete_address').exists())
