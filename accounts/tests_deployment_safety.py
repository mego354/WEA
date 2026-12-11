from io import StringIO
from unittest.mock import patch

from django.contrib.auth.models import Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase, override_settings

from accounts.models import Role, RoleModuleScope
from master_data.models import LocationSettings, PurchaseSettings, SalesSettings
from notifications.models import RoleNotificationRule
from notifications.services import NotificationService


class DeploymentSafetyAndSettingsPreservationTests(TestCase):
    def setUp(self):
        call_command('setup_permissions', no_audit=True, stdout=StringIO())
        NotificationService.seed_default_rules(overwrite=False)

    def test_sync_permissions_preserves_custom_roles_permissions_scopes_notifications_and_settings(self):
        manager = Role.objects.get(name=Role.ROLE_MANAGER)
        superadmin = Role.objects.get(name=Role.ROLE_SUPERADMIN)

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

        # Customize a RoleNotificationRule
        rule = RoleNotificationRule.objects.filter(role=manager).first()
        self.assertIsNotNone(rule)
        original_enabled = not rule.is_enabled
        rule.is_enabled = original_enabled
        rule.save()

        # Customize singleton settings
        loc = LocationSettings.objects.get_or_create(id=1)[0]
        loc.tolerance = 475
        loc.save()
        sales_cfg = SalesSettings.objects.get_or_create(id=1)[0]
        sales_cfg.require_manager_approval = False
        sales_cfg.save()
        purch_cfg = PurchaseSettings.objects.get_or_create(id=1)[0]
        purch_cfg.require_manager_approval = False
        purch_cfg.save()

        # Delete one catalog permission to prove sync_permissions re-creates missing definitions
        missing_codename = 'contacts:contacts/manage_gold'
        Permission.objects.filter(codename=missing_codename).delete()
        self.assertFalse(Permission.objects.filter(codename=missing_codename).exists())

        # Run sync_permissions TWICE (proves idempotency)
        call_command('sync_permissions', no_audit=True, stdout=StringIO())
        call_command('sync_permissions', no_audit=True, stdout=StringIO())

        # Missing catalog permission was recreated
        self.assertTrue(Permission.objects.filter(codename=missing_codename).exists())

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

        # RoleNotificationRule preserved (even after seed_notification_rules without --overwrite)
        call_command('seed_notification_rules', stdout=StringIO())
        rule.refresh_from_db()
        self.assertEqual(rule.is_enabled, original_enabled)

        # Singleton settings preserved
        self.assertEqual(LocationSettings.objects.get(id=1).tolerance, 475)
        self.assertFalse(SalesSettings.objects.get(id=1).require_manager_approval)
        self.assertFalse(PurchaseSettings.objects.get(id=1).require_manager_approval)

    @override_settings(DJANGO_ENV='production')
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
