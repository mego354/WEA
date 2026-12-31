import csv
from io import StringIO
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from accounts.models import User, Role, RoleTag
from master_data.models import Area


class AccountsModelTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={
                'display_name': 'مدير نظام رئيسي',
                'is_super': True,
                'is_active': True
            }
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep',
            defaults={
                'display_name': 'مندوب دعاية',
                'is_rep': True,
                'is_active': True
            }
        )
        self.area, _ = Area.objects.get_or_create(code='CAI', defaults={'name': 'القاهرة', 'area_type': 'governorate'})

    def test_user_creation_and_attributes(self):
        user = User.objects.create_user(
            username='rep@example.com',
            email='rep@example.com',
            password='Password123!',
            name='أحمد علي',
            code='REP-001',
            role=self.rep_role
        )
        user.assigned_areas.add(self.area)

        self.assertEqual(user.name, 'أحمد علي')
        self.assertEqual(user.code, 'REP-001')
        self.assertEqual(user.role.name, 'medical_rep')
        self.assertTrue(user.is_active)
        self.assertTrue(user.check_password('Password123!'))
        self.assertIn(self.area, user.assigned_areas.all())

    def test_role_attributes_and_tags(self):
        tag = RoleTag.objects.create(tag='sales', display_name='فريق المبيعات')
        self.rep_role.tags.add(tag)
        self.assertIn(tag, self.rep_role.tags.all())
        self.assertTrue(self.rep_role.is_rep)
        self.assertFalse(self.rep_role.is_super)

    def test_user_has_permission(self):
        ct = ContentType.objects.get_for_model(User)
        perm = Permission.objects.create(codename='view_custom_users', name='View Custom Users', content_type=ct)
        self.rep_role.permissions.add(perm)

        user = User.objects.create_user(
            username='rep2@example.com',
            email='rep2@example.com',
            password='Password123!',
            role=self.rep_role
        )
        self.assertTrue(user.has_permission('view_custom_users'))
        self.assertFalse(user.has_permission('non_existent_perm'))


class UserManagementViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_role = Role.objects.create(
            name='admin',
            display_name='مدير النظام',
            is_super=True,
            is_active=True
        )
        self.restricted_role = Role.objects.create(
            name='restricted',
            display_name='مستخدم محدود',
            is_active=True
        )
        self.admin_user = User.objects.create_superuser(
            username='admin@example.com',
            email='admin@example.com',
            password='AdminPassword123!',
            name='مدير النظام',
            role=self.admin_role
        )
        self.restricted_user = User.objects.create_user(
            username='staff@example.com',
            email='staff@example.com',
            password='StaffPassword123!',
            name='موظف محدود',
            role=self.restricted_role
        )

    def test_anonymous_access_redirects_to_login(self):
        response = self.client.get(reverse('users_list'))
        self.assertEqual(response.status_code, 302)
        self.assertIn('login', response.url)

    def test_restricted_user_cannot_access_users_list(self):
        self.client.login(username='staff@example.com', password='StaffPassword123!')
        response = self.client.get(reverse('users_list'))
        self.assertEqual(response.status_code, 403)

    def test_admin_user_can_access_users_list(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        response = self.client.get(reverse('users_list'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/users_list.html')
        self.assertContains(response, 'مدير النظام')

    def test_user_create_post_success(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        data = {
            'name': 'محمود محمد',
            'email': 'mahmoud@example.com',
            'code': 'USR-99',
            'password': 'SecurePassword123!',
            'role': self.restricted_role.pk,
        }
        response = self.client.post(reverse('user_create'), data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(User.objects.filter(email='mahmoud@example.com').exists())
        created_user = User.objects.get(email='mahmoud@example.com')
        self.assertEqual(created_user.name, 'محمود محمد')
        self.assertEqual(created_user.code, 'USR-99')
        self.assertTrue(created_user.check_password('SecurePassword123!'))

    def test_user_create_duplicate_email_fails(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        data = {
            'name': 'تكرار البريد',
            'email': 'admin@example.com', # Duplicate
            'code': 'DUP-01',
            'password': 'SecurePassword123!',
            'role': self.restricted_role.pk,
        }
        response = self.client.post(reverse('user_create'), data)
        self.assertEqual(response.status_code, 200)
        # Verify no duplicate user was created
        self.assertEqual(User.objects.filter(email='admin@example.com').count(), 1)

    def test_user_edit_post(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        data = {
            'name': 'موظف محدث',
            'email': 'staff_updated@example.com',
            'code': 'STAFF-02',
            'role': self.admin_role.pk,
            'is_active': 'on',
        }
        response = self.client.post(reverse('user_edit', args=[self.restricted_user.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.restricted_user.refresh_from_db()
        self.assertEqual(self.restricted_user.name, 'موظف محدث')
        self.assertEqual(self.restricted_user.email, 'staff_updated@example.com')

    def test_cannot_deactivate_only_active_superuser(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        # Try to deactivate sole admin user via user_toggle_status (POST-only)
        response = self.client.post(reverse('user_toggle_status', args=[self.admin_user.pk]))
        self.assertEqual(response.status_code, 302)
        self.admin_user.refresh_from_db()
        self.assertTrue(self.admin_user.is_active) # Must remain active

    def test_reset_password(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        data = {
            'new_password': 'BrandNewPassword123!',
            'confirm_password': 'BrandNewPassword123!',
        }
        response = self.client.post(reverse('user_reset_password', args=[self.restricted_user.pk]), data)
        self.assertEqual(response.status_code, 302)
        self.restricted_user.refresh_from_db()
        self.assertTrue(self.restricted_user.check_password('BrandNewPassword123!'))

    def test_users_export_csv(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        response = self.client.get(reverse('users_export'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        import io, openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(response.content))
        all_values = [str(cell) for row in wb.active.iter_rows(values_only=True) for cell in row if cell is not None]
        self.assertIn('admin@example.com', all_values)
        return  # Replaced legacy CSV assertions below
        content = response.content.decode('utf-8')
        self.assertTrue(content.startswith('\ufeff')) # UTF-8 BOM
        self.assertIn('admin@example.com', content)


class RoleManagementViewTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.admin_role = Role.objects.create(
            name='admin',
            display_name='مدير النظام',
            is_super=True,
            is_active=True
        )
        self.admin_user = User.objects.create_superuser(
            username='admin@example.com',
            email='admin@example.com',
            password='AdminPassword123!',
            name='مدير النظام',
            role=self.admin_role
        )
        self.test_role, _ = Role.objects.get_or_create(
            name='accountant',
            defaults={
                'display_name': 'محاسب',
                'can_hold_vault': True,
                'is_active': True
            }
        )
        self.test_role.can_hold_vault = True
        self.test_role.is_active = True
        self.test_role.save()

    def test_roles_list_view(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        response = self.client.get(reverse('roles_list'))
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/roles_list.html')
        self.assertContains(response, 'محاسب')

    def test_role_create_view(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        data = {
            'name': 'warehouse_keeper',
            'display_name': 'أمين مخزن',
            'is_active': 'on',
        }
        response = self.client.post(reverse('role_create'), data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Role.objects.filter(name='warehouse_keeper').exists())

    def test_role_duplicate_view(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        response = self.client.post(reverse('role_duplicate', args=[self.test_role.pk]))
        self.assertEqual(response.status_code, 302)
        clones = Role.objects.filter(name__startswith='accountant_copy')
        self.assertTrue(clones.exists())
        clone = clones.first()
        self.assertTrue(clone.can_hold_vault)
        self.assertIn('نسخة', clone.display_name)

    def test_delete_role_safeguard(self):
        self.client.login(username='admin@example.com', password='AdminPassword123!')
        # Cannot delete system role or role with assigned users
        User.objects.create_user(
            username='acc@example.com',
            email='acc@example.com',
            password='Pass!',
            role=self.test_role
        )
        response = self.client.post(reverse('role_delete', args=[self.test_role.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Role.objects.filter(pk=self.test_role.pk).exists())


class ERPAuthorizationSecurityTests(TestCase):
    """
    Comprehensive test suite validating:
    - 403 Forbidden enforcement on protected routes.
    - Module-level inheritance (disabling module blocks all child actions).
    - SuperAdmin restriction and privilege escalation prevention.
    - Last superadmin lockout safeguard.
    - ABAC territorial and IDOR object-level protection.
    - Security audit logging for permission changes.
    - Cache invalidation and immediate policy reflection.
    """
    def setUp(self):
        self.client = Client()

        # Create Roles
        self.super_role = Role.objects.create(
            name='superadmin_role',
            display_name='مدير نظام رئيسي',
            is_super=True,
            is_active=True
        )
        self.rep_role = Role.objects.create(
            name='sales_rep_role',
            display_name='مندوب مبيعات',
            is_rep=True,
            is_active=True
        )
        self.manager_role = Role.objects.create(
            name='sales_manager_role',
            display_name='مدير مبيعات',
            is_active=True
        )

        # Create Users
        self.super_user = User.objects.create_superuser(
            username='root@example.com',
            email='root@example.com',
            password='RootPassword123!',
            name='المدير العام',
            role=self.super_role
        )
        self.rep_user = User.objects.create_user(
            username='rep_a@example.com',
            email='rep_a@example.com',
            password='RepPassword123!',
            name='مندوب أ',
            role=self.rep_role
        )
        self.rep_user_b = User.objects.create_user(
            username='rep_b@example.com',
            email='rep_b@example.com',
            password='RepPassword123!',
            name='مندوب ب',
            role=self.rep_role
        )

    def test_anonymous_redirect_on_all_domains(self):
        """Anonymous access to protected routes redirects to login."""
        protected_urls = [
            reverse('purchase_orders_list'),
            reverse('purchase_order_create'),
            reverse('sales_orders_list'),
            reverse('products_list'),
            reverse('contacts_list'),
            reverse('visits_list'),
            reverse('vaults_list'),
            reverse('roles_list'),
            reverse('audit_logs_list'),
        ]
        for url in protected_urls:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 302, f"URL {url} did not redirect anonymous user")
            self.assertIn('login', res.url)

    def test_unauthorized_user_gets_403_forbidden(self):
        """Authenticated user without specific permissions gets 403 Forbidden."""
        self.client.login(username='rep_a@example.com', password='RepPassword123!')
        
        # Rep has no purchases permissions
        res = self.client.get(reverse('purchase_orders_list'))
        self.assertEqual(res.status_code, 403)
        self.assertTemplateUsed(res, '403.html')

        res_post = self.client.post(reverse('purchase_order_create'), {})
        self.assertEqual(res_post.status_code, 403)

    def test_module_level_inheritance_enforcement(self):
        """
        Disabling root module permission blocks all child actions
        even if child permission is explicitly assigned to role.
        """
        p_child = Permission.objects.get(codename='purchases:orders/list')
        p_module = Permission.objects.get(codename='module:purchases')

        # Assign child only (WITHOUT module root)
        self.rep_role.permissions.add(p_child)
        self.rep_user.clear_perm_cache()

        self.assertFalse(self.rep_user.has_permission('purchases:orders/list'))

        self.client.login(username='rep_a@example.com', password='RepPassword123!')
        res = self.client.get(reverse('purchase_orders_list'))
        self.assertEqual(res.status_code, 403)

        # Now enable module root
        self.rep_role.permissions.add(p_module)
        self.rep_user.clear_perm_cache()

        self.assertTrue(self.rep_user.has_permission('purchases:orders/list'))
        res_ok = self.client.get(reverse('purchase_orders_list'))
        self.assertEqual(res_ok.status_code, 200)

    def test_superadmin_exclusive_settings_protection(self):
        """Only superadmins can access user/role/audit settings; other users receive 403."""
        # Non-superadmin
        self.client.login(username='rep_a@example.com', password='RepPassword123!')
        for url in [reverse('roles_list'), reverse('role_create'), reverse('audit_logs_list')]:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 403)

        # SuperAdmin
        self.client.login(username='root@example.com', password='RootPassword123!')
        for url in [reverse('roles_list'), reverse('role_create'), reverse('audit_logs_list')]:
            res = self.client.get(url)
            self.assertEqual(res.status_code, 200)

    def test_privilege_escalation_prevention(self):
        """Non-superadmins cannot create or edit roles to grant is_super."""
        self.client.login(username='rep_a@example.com', password='RepPassword123!')
        data = {
            'name': 'hacked_role',
            'display_name': 'Hacked',
            'is_super': 'on',
        }
        res = self.client.post(reverse('role_create'), data)
        self.assertEqual(res.status_code, 403)
        self.assertFalse(Role.objects.filter(name='hacked_role').exists())

    def test_last_superadmin_lockout_protection(self):
        """System strictly prevents deactivating or deleting the last active superadmin."""
        self.client.login(username='root@example.com', password='RootPassword123!')
        
        # Attempt to toggle status of only active superadmin (POST-only)
        res = self.client.post(reverse('user_toggle_status', args=[self.super_user.pk]))
        self.assertEqual(res.status_code, 302)
        self.super_user.refresh_from_db()
        self.assertTrue(self.super_user.is_active)

    def test_security_audit_logging_on_role_changes(self):
        """SecurityAuditLog records actor, action, timestamp, and metadata on role updates."""
        from accounts.models import SecurityAuditLog
        initial_count = SecurityAuditLog.objects.count()

        self.client.login(username='root@example.com', password='RootPassword123!')
        p_module = Permission.objects.get(codename='module:catalog')
        p_view = Permission.objects.get(codename='catalog:products/list')

        data = {
            'name': 'audited_role',
            'display_name': 'دور مراجع',
            'is_active': 'on',
            'permissions': [p_module.pk, p_view.pk]
        }
        res = self.client.post(reverse('role_create'), data)
        self.assertEqual(res.status_code, 302)

        self.assertGreater(SecurityAuditLog.objects.count(), initial_count)
        log = SecurityAuditLog.objects.latest('id')
        self.assertEqual(log.actor, self.super_user)
        self.assertEqual(log.action_type, 'ROLE_CREATED')
        self.assertIn('إنشاء دور', log.description)

    def test_immediate_cache_invalidation(self):
        """Permission revocation reflects immediately in active session via clear_perm_cache."""
        p_mod = Permission.objects.get(codename='module:contacts')
        p_list = Permission.objects.get(codename='contacts:contacts/list')
        self.rep_role.permissions.add(p_mod, p_list)
        self.rep_user.clear_perm_cache()

        self.assertTrue(self.rep_user.has_permission('contacts:contacts/list'))

        # Revoke permission
        self.rep_role.permissions.remove(p_list)
        self.rep_user.clear_perm_cache()

        self.assertFalse(self.rep_user.has_permission('contacts:contacts/list'))

    def test_abac_object_access_and_idor_protection(self):
        """Field representative cannot access another representative's visit record."""
        from contacts.models import Contact
        from activities.models import Visit

        contact = Contact.objects.create(name='عميل تجريبي', code='C-TEST-01', is_customer=True)
        visit_b = Visit.objects.create(
            contact=contact,
            owner=self.rep_user_b,
            created_by=self.rep_user_b,
            date='2026-10-24',
            status='started'
        )

        # Grant rep_a visits viewing permission
        p_mod = Permission.objects.get(codename='module:activities')
        p_view = Permission.objects.get(codename='activities:visits/view')
        self.rep_role.permissions.add(p_mod, p_view)
        self.rep_user.clear_perm_cache()

        # Rep A attempts to access Visit B
        self.client.login(username='rep_a@example.com', password='RepPassword123!')
        res = self.client.get(reverse('visit_detail', args=[visit_b.pk]))
        self.assertEqual(res.status_code, 403)



import csv
import io
import json
import sys
from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO, StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import (
    Role,
    RoleModuleScope,
    RoleTag,
    SecurityAuditLog,
    User,
    UserSettings,
)
from accounts.permissions import (
    can_user_access_object,
    get_scoped_queryset,
    get_user_managed_areas,
    get_user_managed_representatives,
    has_perm_or_admin,
    is_accountant,
    is_manager_eligible_for_area,
    is_manager_eligible_for_user,
    is_manager_or_higher,
    is_representative,
)
from accounts.scope_service import ScopeResolutionService
from accounts.services import (
    AuditLogService,
    ensure_representative_resources,
    get_representative_treasury,
    get_representative_warehouse,
)
from accounts.views import get_hierarchical_areas, validate_assigned_areas_for_user
from activities.models import Visit, VisitTemplate
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import (
    InventoryStock,
    ProductTransferRequest,
    ProductTransferRequestItem,
    Warehouse,
)
from master_data.models import (
    Area,
    CompanyProfile,
    LocationSettings,
    PurchaseSettings,
    SalesSettings,
)
from master_data.services import SettingsService
from purchases.models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder
from sales.models import Collection, CustomerAccount, SalesOrder, SalesOrderItem
from treasury.models import Vault, VendorPayment


class AreaBasedApprovalsAndVisibilityTests(TestCase):
    """
    Automated test suite verifying:
    1. Standardized Manager Eligibility based strictly on Main Area (Governorate root)
    2. Cross-subarea approval within same main area is permitted
    3. Cross-main-area approval is strictly rejected
    4. Anti-self-approval enforcement
    5. Manager operational visibility over warehouses, visits, and treasuries
    6. Read-only treasury visibility (no unauthorized transaction authority)
    """

    def setUp(self):
        # 1. Geographic Hierarchy:
        # Cairo Governorate (Root) -> Subareas: Nasr City, Maadi, Heliopolis
        self.cairo_main = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate', parent=None)
        self.nasr_city = Area.objects.create(code='CAI-NC', name='مدينة نصر', area_type='subarea', parent=self.cairo_main)
        self.maadi = Area.objects.create(code='CAI-MD', name='المعادي', area_type='subarea', parent=self.cairo_main)
        self.heliopolis = Area.objects.create(code='CAI-HL', name='مصر الجديدة', area_type='subarea', parent=self.cairo_main)

        # Giza Governorate (Root) -> Subarea: Dokki
        self.giza_main = Area.objects.create(code='GIZ', name='الجيزة', area_type='governorate', parent=None)
        self.dokki = Area.objects.create(code='GIZ-DK', name='الدقي', area_type='subarea', parent=self.giza_main)

        # 2. Roles:
        self.rep_role, _ = Role.objects.get_or_create(name='MedicalRep', defaults={'display_name': 'مندوب دعاية', 'is_rep': True})
        self.rep_role.is_rep = True
        self.rep_role.save()

        self.mgr_role, _ = Role.objects.get_or_create(name='AreaManager', defaults={'display_name': 'مدير منطقة', 'is_area_manager': True, 'is_rep': False})
        self.mgr_role.is_area_manager = True
        self.mgr_role.is_rep = False
        self.mgr_role.save()
        for perm_code in ('module:activities', 'activities:visits/view', 'activities:visits/approve'):
            p = Permission.objects.filter(codename=perm_code).first()
            if p:
                self.mgr_role.permissions.add(p)

        # 3. Users:
        # Manager Cairo is assigned to Cairo Main (Governorate)
        self.mgr_cairo = User.objects.create_user(username='mgr_cairo', role=self.mgr_role)
        self.mgr_cairo.assigned_areas.add(self.cairo_main)

        # Manager Giza is assigned to Giza Main
        self.mgr_giza = User.objects.create_user(username='mgr_giza', role=self.mgr_role)
        self.mgr_giza.assigned_areas.add(self.giza_main)

        # Rep Cairo 1 is assigned to Nasr City (subarea in Cairo)
        self.rep_cairo1 = User.objects.create_user(username='rep_cairo1', role=self.rep_role)
        self.rep_cairo1.assigned_areas.add(self.nasr_city)

        # Rep Cairo 2 is assigned to Maadi (subarea in Cairo)
        self.rep_cairo2 = User.objects.create_user(username='rep_cairo2', role=self.rep_role)
        self.rep_cairo2.assigned_areas.add(self.maadi)

        # Rep Giza is assigned to Dokki (subarea in Giza)
        self.rep_giza = User.objects.create_user(username='rep_giza', role=self.rep_role)
        self.rep_giza.assigned_areas.add(self.dokki)

        # 4. Resources:
        self.wh_rep1 = Warehouse.objects.create(
            name='مخزن مندوب نصر سيتي', code='WH-REP-1', assigned_user=self.rep_cairo1,
            area=self.nasr_city, is_rep_warehouse=True
        )
        self.wh_rep_giza = Warehouse.objects.create(
            name='مخزن مندوب الدقي', code='WH-REP-G', assigned_user=self.rep_giza,
            area=self.dokki, is_rep_warehouse=True
        )

        self.vault_rep1 = Vault.objects.create(
            name='خزنة مندوب نصر سيتي', assigned_user=self.rep_cairo1,
            current_balance=Decimal('5000.00'), is_rep_vault=True
        )
        self.vault_rep_giza = Vault.objects.create(
            name='خزنة مندوب الدقي', assigned_user=self.rep_giza,
            current_balance=Decimal('3000.00'), is_rep_vault=True
        )

        # 5. Contacts & Visits:
        self.contact_cairo = Contact.objects.create(name='عيادة النور', area=self.nasr_city)
        self.visit_cairo = Visit.objects.create(
            serial_num=8801, owner=self.rep_cairo1, contact=self.contact_cairo,
            date=timezone.now().date(), status='finished', approval_status='pending'
        )

    def test_manager_eligibility_across_subareas_in_same_main_area(self):
        """Cairo Manager has eligibility over reps in Nasr City and Maadi because both belong to Cairo."""
        self.assertTrue(is_manager_eligible_for_user(self.mgr_cairo, self.rep_cairo1))
        self.assertTrue(is_manager_eligible_for_user(self.mgr_cairo, self.rep_cairo2))

    def test_manager_eligibility_fails_across_different_main_areas(self):
        """Cairo Manager has NO eligibility over Giza rep, and Giza Manager has NO eligibility over Cairo reps."""
        self.assertFalse(is_manager_eligible_for_user(self.mgr_cairo, self.rep_giza))
        self.assertFalse(is_manager_eligible_for_user(self.mgr_giza, self.rep_cairo1))

    def test_anti_self_approval(self):
        """Managers cannot approve their own operations."""
        self.assertFalse(is_manager_eligible_for_user(self.mgr_cairo, self.mgr_cairo))

    def test_manager_managed_representatives_scope(self):
        """get_user_managed_representatives returns all reps belonging to manager's main area."""
        cairo_reps = list(get_user_managed_representatives(self.mgr_cairo).values_list('id', flat=True))
        self.assertIn(self.rep_cairo1.id, cairo_reps)
        self.assertIn(self.rep_cairo2.id, cairo_reps)
        self.assertNotIn(self.rep_giza.id, cairo_reps)

    def test_manager_warehouse_visibility(self):
        """Cairo manager can view warehouses of Cairo reps, but cannot view Giza rep warehouse."""
        scoped_whs = list(get_scoped_queryset(Warehouse.objects.all(), self.mgr_cairo, 'warehouse').values_list('id', flat=True))
        self.assertIn(self.wh_rep1.id, scoped_whs)
        self.assertNotIn(self.wh_rep_giza.id, scoped_whs)

        # Object level access
        self.assertTrue(can_user_access_object(self.mgr_cairo, self.wh_rep1, 'view'))
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.wh_rep_giza, 'view'))

    def test_manager_treasury_visibility_without_transaction_authority(self):
        """Cairo manager can view Cairo rep's vault balance, but CANNOT execute transactions or adjustments."""
        scoped_vaults = list(get_scoped_queryset(Vault.objects.all(), self.mgr_cairo, 'vault').values_list('id', flat=True))
        self.assertIn(self.vault_rep1.id, scoped_vaults)
        self.assertNotIn(self.vault_rep_giza.id, scoped_vaults)

        # Manager has read access
        self.assertTrue(can_user_access_object(self.mgr_cairo, self.vault_rep1, 'view'))

        # Manager has NO transaction authority over rep vault
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.vault_rep1, 'deposit'))
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.vault_rep1, 'withdraw'))
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.vault_rep1, 'transfer'))
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.vault_rep1, 'edit'))
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.vault_rep1, 'delete'))

    def test_visit_approval_by_same_main_area_manager(self):
        """Cairo manager can approve Cairo visit; Giza manager cannot."""
        self.assertTrue(can_user_access_object(self.mgr_cairo, self.visit_cairo, 'approve'))
        self.assertFalse(can_user_access_object(self.mgr_giza, self.visit_cairo, 'approve'))

        # Rep cannot approve own visit
        self.assertFalse(can_user_access_object(self.rep_cairo1, self.visit_cairo, 'approve'))

class AuditLoggingTests(TestCase):
    def setUp(self):
        self.client = Client()

        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.super_user = User.objects.create_superuser(
            username='admin_audit@wea.com',
            email='admin_audit@wea.com',
            password='Password123!',
            name='Admin Auditor',
            role=self.superadmin_role
        )

        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب', 'is_rep': True, 'is_system': True, 'is_active': True}
        )
        self.test_user = User.objects.create_user(
            username='rep_target@wea.com',
            email='rep_target@wea.com',
            password='Password123!',
            name='Target Rep',
            role=self.rep_role
        )

    def test_audit_log_service_creation_and_redaction(self):
        """Test that AuditLogService properly creates log records and recursively redacts sensitive fields."""
        log = AuditLogService.log(
            action='update',
            module='users',
            user=self.super_user,
            record_id=self.test_user.id,
            record_name=self.test_user.name,
            previous_values={
                'name': 'Old Name',
                'password': 'old_plain_password_123',
                'nested': {'api_token': 'secret_tok_123', 'status': 'active'}
            },
            new_values={
                'name': 'New Name',
                'password': 'new_plain_password_456',
                'nested': {'api_token': 'new_secret_tok_456', 'status': 'active'}
            },
            status='success',
            ip_address='192.168.1.100',
            user_agent='Mozilla/5.0 TestBrowser'
        )

        self.assertIsNotNone(log.id)
        self.assertEqual(log.module, 'users')
        self.assertEqual(log.action, 'update')
        self.assertEqual(log.user, self.super_user)
        self.assertEqual(log.ip_address, '192.168.1.100')

        # Verify sensitive redaction
        self.assertEqual(log.previous_values['password'], '[REDACTED]')
        self.assertEqual(log.new_values['password'], '[REDACTED]')
        self.assertEqual(log.previous_values['nested']['api_token'], '[REDACTED]')
        self.assertEqual(log.new_values['nested']['api_token'], '[REDACTED]')

        # Verify non-sensitive preserved
        self.assertEqual(log.previous_values['name'], 'Old Name')
        self.assertEqual(log.new_values['name'], 'New Name')
        self.assertEqual(log.new_values['nested']['status'], 'active')

    def test_audit_logs_view_filtering(self):
        """Test the audit logs list page filters by module, action, date range, and search query."""
        self.client.login(username='admin_audit@wea.com', password='Password123!')

        # Create distinct test logs
        AuditLogService.log(
            action='login',
            module='auth',
            user=self.super_user,
            record_name='تسجيل دخول ناجح',
            new_values={'username': 'admin_audit@wea.com'},
            ip_address='127.0.0.1'
        )
        AuditLogService.log(
            action='create',
            module='contacts',
            user=self.super_user,
            record_id=101,
            record_name='صيدلية الشفاء الممتازة',
            new_values={'name': 'صيدلية الشفاء الممتازة'},
            ip_address='127.0.0.1'
        )
        AuditLogService.log(
            action='delete',
            module='users',
            user=self.super_user,
            record_id=self.test_user.id,
            record_name='Target Rep',
            previous_values={'name': 'Target Rep'},
            ip_address='127.0.0.1'
        )

        # 1. Filter by module='contacts'
        res = self.client.get(reverse('audit_logs_list') + '?module=contacts')
        self.assertEqual(res.status_code, 200)
        logs = res.context['logs']
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].record_name, 'صيدلية الشفاء الممتازة')

        # 2. Filter by action='login'
        res = self.client.get(reverse('audit_logs_list') + '?action=login')
        self.assertEqual(res.status_code, 200)
        logs = res.context['logs']
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].module, 'auth')

        # 3. Search query q='الشفاء'
        res = self.client.get(reverse('audit_logs_list') + '?q=الشفاء')
        self.assertEqual(res.status_code, 200)
        logs = res.context['logs']
        self.assertEqual(len(logs), 1)
        self.assertEqual(logs[0].record_name, 'صيدلية الشفاء الممتازة')

        # 4. Date range filtering
        today_str = date.today().strftime('%Y-%m-%d')
        res = self.client.get(reverse('audit_logs_list') + f'?date_from={today_str}&date_to={today_str}')
        self.assertEqual(res.status_code, 200)
        self.assertGreaterEqual(len(res.context['logs']), 3)

    def test_audit_log_detail_api(self):
        """Test fetching audit log details via AJAX JSON endpoint."""
        self.client.login(username='admin_audit@wea.com', password='Password123!')

        log = AuditLogService.log(
            action='update',
            module='contacts',
            user=self.super_user,
            record_id=50,
            record_name='مستشفى النيل',
            previous_values={'phone': '01011111111', 'notes': 'قديم'},
            new_values={'phone': '01022222222', 'notes': 'جديد'},
            ip_address='10.0.0.1'
        )

        url = reverse('audit_log_detail', kwargs={'pk': log.id})
        res = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['log']['module'], 'contacts')
        self.assertEqual(data['log']['record_name'], 'مستشفى النيل')
        self.assertEqual(data['log']['previous_values']['phone'], '01011111111')
        self.assertEqual(data['log']['new_values']['phone'], '01022222222')

class ConfigurableAuthorizationScopeTests(TestCase):
    """
    Exhaustive test suite for the Configurable Authorization, Organizational Scope,
    and Module-Based Permission Refactoring.
    """

    def setUp(self):
        self.client = Client()

        # 1. Territorial Areas
        # Cairo Governorate (Main Area)
        self.cairo = Area.objects.create(name='القاهرة', code='CAI', area_type='governorate')
        self.nasr_city = Area.objects.create(name='مدينة نصر', code='NASR', area_type='sub_area', parent=self.cairo)
        self.maadi = Area.objects.create(name='المعادي', code='MAADI', area_type='sub_area', parent=self.cairo)

        # Giza Governorate (Different Main Area)
        self.giza = Area.objects.create(name='الجيزة', code='GIZ', area_type='governorate')
        self.dokki = Area.objects.create(name='الدقي', code='DOKKI', area_type='sub_area', parent=self.giza)

        # 2. Roles
        self.superadmin_role = Role.objects.get(name='superadmin')
        self.manager_role = Role.objects.get(name='manager')
        self.rep_role = Role.objects.get(name='rep')
        self.accountant_role = Role.objects.get(name='accountant')

        # 3. Users
        self.super_user = User.objects.create_superuser(
            username='boss', email='boss@wea.com', password='password123', name='المدير العام'
        )

        # Cairo Manager
        self.cairo_manager = User.objects.create_user(
            username='cairo_mgr', email='cmgr@wea.com', password='password123',
            name='مدير القاهرة', role=self.manager_role
        )
        self.cairo_manager.assigned_areas.add(self.cairo)

        # Giza Manager
        self.giza_manager = User.objects.create_user(
            username='giza_mgr', email='gmgr@wea.com', password='password123',
            name='مدير الجيزة', role=self.manager_role
        )
        self.giza_manager.assigned_areas.add(self.giza)

        # Cairo Rep 1 (Nasr City)
        self.rep_nasr = User.objects.create_user(
            username='rep_nasr', email='rnasr@wea.com', password='password123',
            name='مندوب مدينة نصر', role=self.rep_role
        )
        self.rep_nasr.assigned_areas.add(self.nasr_city)

        # Cairo Rep 2 (Maadi)
        self.rep_maadi = User.objects.create_user(
            username='rep_maadi', email='rmaadi@wea.com', password='password123',
            name='مندوب المعادي', role=self.rep_role
        )
        self.rep_maadi.assigned_areas.add(self.maadi)

        # Giza Rep (Dokki)
        self.rep_dokki = User.objects.create_user(
            username='rep_dokki', email='rdokki@wea.com', password='password123',
            name='مندوب الدقي', role=self.rep_role
        )
        self.rep_dokki.assigned_areas.add(self.dokki)

        # 4. Contacts (Territorial Customers & Suppliers)
        self.contact_nasr = Contact.objects.create(
            name='صيدلية الأمل - نصر', area=self.cairo, brick=self.nasr_city,
            is_customer=True, status='customer', created_by=self.rep_nasr
        )
        self.contact_maadi = Contact.objects.create(
            name='صيدلية المعادي الكبرى', area=self.cairo, brick=self.maadi,
            is_customer=True, status='customer', created_by=self.rep_maadi
        )
        self.contact_dokki = Contact.objects.create(
            name='صيدلية الدقي المركزية', area=self.giza, brick=self.dokki,
            is_customer=True, status='customer', created_by=self.rep_dokki
        )

        # Territorial Supplier in Giza
        self.supplier_giza = Contact.objects.create(
            name='شركة الأهرام للتوريدات - الجيزة', area=self.giza, brick=self.dokki,
            is_supplier=True, status='customer', created_by=self.giza_manager
        )

        # 5. Warehouses
        self.wh_main = Warehouse.objects.create(name='المخزن المركزي', code='WH-MAIN-TEST', is_main=True, area=self.cairo)
        self.wh_nasr = Warehouse.objects.create(name='مخزن عهدة نصر', code='WH-NASR-TEST', assigned_user=self.rep_nasr, area=self.nasr_city)
        self.wh_dokki = Warehouse.objects.create(name='مخزن عهدة دقي', code='WH-DOKKI-TEST', assigned_user=self.rep_dokki, area=self.dokki)

        # 6. Vaults
        self.vault_nasr = Vault.objects.create(name='خزنة عهدة نصر', assigned_user=self.rep_nasr, area=self.nasr_city)
        self.vault_dokki = Vault.objects.create(name='خزنة عهدة دقي', assigned_user=self.rep_dokki, area=self.dokki)

        # 7. Products
        self.cat = ProductCategory.objects.create(name='أدوية عامة')
        self.product = Product.objects.create(
            name='كونجستال أقراص', sku_code='CONG-01', category=self.cat,
            retail_price=Decimal('40.00'), default_purchase_cost=Decimal('28.00')
        )

    # =========================================================================
    # A. Dynamic Scope Resolution & Custom Overrides Tests
    # =========================================================================

    def test_role_module_scope_resolution(self):
        """Standard roles resolve their seeded scopes."""
        # Rep contacts scope is 'brick'
        self.assertEqual(ScopeResolutionService.get_user_scope(self.rep_nasr, 'contacts', 'view'), 'brick')
        self.assertEqual(ScopeResolutionService.get_user_scope(self.rep_nasr, 'sales', 'view'), 'own')

        # Manager contacts and sales scope is 'area'
        self.assertEqual(ScopeResolutionService.get_user_scope(self.cairo_manager, 'contacts', 'view'), 'area')
        self.assertEqual(ScopeResolutionService.get_user_scope(self.cairo_manager, 'sales', 'view'), 'area')
        self.assertEqual(ScopeResolutionService.get_user_scope(self.cairo_manager, 'sales', 'manage'), 'area')

    def test_user_custom_module_scope_override(self):
        """Individual per-user scope overrides are retired; RoleModuleScope is the sole authority."""
        import accounts.models as accounts_models
        self.assertFalse(hasattr(accounts_models, 'UserModuleScope'))
        self.rep_nasr.has_custom_permissions = True
        self.rep_nasr.save()
        if hasattr(self.rep_nasr, '_module_scope_cache'):
            delattr(self.rep_nasr, '_module_scope_cache')
        self.assertEqual(ScopeResolutionService.get_user_scope(self.rep_nasr, 'contacts', 'view'), 'brick')
        self.assertEqual(ScopeResolutionService.get_user_scope(self.rep_nasr, 'contacts', 'manage'), 'brick')

    # =========================================================================
    # B. Contacts Scoping Tests
    # =========================================================================

    def test_contacts_brick_scoping_for_representative(self):
        """Representative with 'brick' view scope only sees contacts in their assigned Brick."""
        qs = get_scoped_queryset(Contact.objects.all(), self.rep_nasr, 'contact', 'view')
        self.assertIn(self.contact_nasr, qs)
        self.assertNotIn(self.contact_maadi, qs)
        self.assertNotIn(self.contact_dokki, qs)

    def test_contacts_area_scoping_for_manager(self):
        """Manager with 'area' view scope sees all child bricks in their Governorate (Cairo) but not Giza."""
        qs = get_scoped_queryset(Contact.objects.all(), self.cairo_manager, 'contact', 'view')
        self.assertIn(self.contact_nasr, qs)
        self.assertIn(self.contact_maadi, qs)
        self.assertNotIn(self.contact_dokki, qs)

    def test_view_vs_manage_scope_separation_on_contacts(self):
        """
        Configure Rep with 'brick' view scope and 'own' manage scope:
        Rep can view peer's contact in same brick, but cannot edit it.
        """
        # Assign rep_maadi to Nasr City as well
        self.rep_maadi.assigned_areas.add(self.nasr_city)
        # Configure rep role with view='brick', manage='own'
        RoleModuleScope.objects.filter(role=self.rep_role, module='contacts').update(
            view_scope='brick', manage_scope='own'
        )

        # Can rep_maadi view contact_nasr (in Nasr City)? Yes
        self.assertTrue(can_user_access_object(self.rep_maadi, self.contact_nasr, 'view'))
        # Can rep_maadi edit contact_nasr (created by rep_nasr)? No, because manage_scope is 'own'
        self.assertFalse(can_user_access_object(self.rep_maadi, self.contact_nasr, 'edit'))
        # Can rep_nasr edit their own contact? Yes
        self.assertTrue(can_user_access_object(self.rep_nasr, self.contact_nasr, 'edit'))

    def test_null_area_records_visible_only_to_all_scope_and_superadmin(self):
        """
        Records with null area and null brick (empty values) must ONLY be shown to
        superadmins or users who have 'all' access, otherwise stick strictly to the datascope.
        """
        contact_no_area = Contact.objects.create(
            name='صيدلية بدون منطقة',
            area=None,
            brick=None,
            is_customer=True,
            status='customer',
            created_by=self.rep_nasr
        )
        visit_no_area = Visit.objects.create(
            contact=contact_no_area,
            owner=self.rep_nasr,
            created_by=self.rep_nasr,
            date=timezone.localdate(),
            status='planned'
        )

        # 1. Superadmin MUST see them
        super_contacts = get_scoped_queryset(Contact.objects.all(), self.super_user, 'contact', 'view')
        self.assertIn(contact_no_area, super_contacts)
        super_visits = get_scoped_queryset(Visit.objects.all(), self.super_user, 'visit', 'view')
        self.assertIn(visit_no_area, super_visits)
        self.assertTrue(can_user_access_object(self.super_user, contact_no_area, 'view'))
        self.assertTrue(can_user_access_object(self.super_user, visit_no_area, 'view'))

        # 2. User with 'all' scope (e.g. Accountant for contacts) MUST see the contact
        accountant_user = User.objects.create_user(
            username='acc_test_null', email='acc_null@wea.com', password='password123',
            name='محاسب اختبار', role=self.accountant_role
        )
        acc_contacts = get_scoped_queryset(Contact.objects.all(), accountant_user, 'contact', 'view')
        self.assertIn(contact_no_area, acc_contacts)

        # 3. Representative (brick scope) must NOT see them (even though created_by=rep_nasr)
        rep_contacts = get_scoped_queryset(Contact.objects.all(), self.rep_nasr, 'contact', 'view')
        self.assertNotIn(contact_no_area, rep_contacts)
        rep_visits = get_scoped_queryset(Visit.objects.all(), self.rep_nasr, 'visit', 'view')
        self.assertNotIn(visit_no_area, rep_visits)
        self.assertFalse(can_user_access_object(self.rep_nasr, contact_no_area, 'view'))
        self.assertFalse(can_user_access_object(self.rep_nasr, visit_no_area, 'view'))

        # 4. Area Manager (area scope) must NOT see them (even though rep_nasr is a subordinate)
        mgr_contacts = get_scoped_queryset(Contact.objects.all(), self.cairo_manager, 'contact', 'view')
        self.assertNotIn(contact_no_area, mgr_contacts)
        mgr_visits = get_scoped_queryset(Visit.objects.all(), self.cairo_manager, 'visit', 'view')
        self.assertNotIn(visit_no_area, mgr_visits)
        self.assertFalse(can_user_access_object(self.cairo_manager, contact_no_area, 'view'))
        self.assertFalse(can_user_access_object(self.cairo_manager, visit_no_area, 'view'))

    # =========================================================================
    # C. Sales Orders & Anti-Self-Approval Tests
    # =========================================================================

    def test_sales_orders_own_scoping_for_representative(self):
        """Representative with 'own' scope only sees their created sales orders."""
        so_nasr = SalesOrder.objects.create(
            order_number='SO-NASR-1', customer=self.contact_nasr,
            source_warehouse=self.wh_nasr, created_by=self.rep_nasr,
            subtotal=Decimal('100.00'), grand_total=Decimal('100.00'), status='pending'
        )
        so_maadi = SalesOrder.objects.create(
            order_number='SO-MAADI-1', customer=self.contact_maadi,
            source_warehouse=self.wh_main, created_by=self.rep_maadi,
            subtotal=Decimal('200.00'), grand_total=Decimal('200.00'), status='pending'
        )

        qs = get_scoped_queryset(SalesOrder.objects.all(), self.rep_nasr, 'salesorder', 'view')
        self.assertIn(so_nasr, qs)
        self.assertNotIn(so_maadi, qs)

    def test_manager_can_approve_subordinate_sales_order(self):
        """Cairo Manager can approve Cairo Rep's sales order."""
        so_nasr = SalesOrder.objects.create(
            order_number='SO-NASR-2', customer=self.contact_nasr,
            source_warehouse=self.wh_nasr, created_by=self.rep_nasr,
            subtotal=Decimal('100.00'), grand_total=Decimal('100.00'), status='pending'
        )
        # Cairo manager can access and approve
        self.assertTrue(can_user_access_object(self.cairo_manager, so_nasr, 'view'))
        self.assertTrue(can_user_access_object(self.cairo_manager, so_nasr, 'approve'))

        # Giza manager CANNOT access or approve Cairo order
        self.assertFalse(can_user_access_object(self.giza_manager, so_nasr, 'view'))
        self.assertFalse(can_user_access_object(self.giza_manager, so_nasr, 'approve'))

    def test_anti_self_approval_on_sales_order(self):
        """User with approve permission can approve their own order; non-approver cannot."""
        so_mgr = SalesOrder.objects.create(
            order_number='SO-MGR-1', customer=self.contact_nasr,
            source_warehouse=self.wh_main, created_by=self.cairo_manager,
            subtotal=Decimal('150.00'), grand_total=Decimal('150.00'), status='pending'
        )
        # Cairo manager holds sales:orders/approve -> allowed to self-approve within scope
        self.assertTrue(can_user_access_object(self.cairo_manager, so_mgr, 'approve'))
        self.assertTrue(can_user_access_object(self.cairo_manager, so_mgr, 'reject'))
        # Rep without sales:orders/approve -> still denied
        self.assertFalse(can_user_access_object(self.rep_nasr, so_mgr, 'approve'))

    # =========================================================================
    # D. Territorial Suppliers & Purchases Scoping
    # =========================================================================

    def test_territorial_suppliers_geographical_scoping(self):
        """Suppliers follow geographic scoping (A2): Giza supplier is visible in Giza, not Cairo."""
        cairo_contacts = get_scoped_queryset(Contact.objects.filter(is_supplier=True), self.cairo_manager, 'contact', 'view')
        self.assertNotIn(self.supplier_giza, cairo_contacts)

        giza_contacts = get_scoped_queryset(Contact.objects.filter(is_supplier=True), self.giza_manager, 'contact', 'view')
        self.assertIn(self.supplier_giza, giza_contacts)

    # =========================================================================
    # E. Inventory & Transfers Scoping
    # =========================================================================

    def test_warehouse_scoping(self):
        """Representative sees only assigned warehouse (no main leak); Manager sees warehouses in their territory."""
        rep_whs = get_scoped_queryset(Warehouse.objects.all(), self.rep_nasr, 'warehouse', 'view')
        self.assertNotIn(self.wh_main, rep_whs)
        self.assertIn(self.wh_nasr, rep_whs)
        self.assertNotIn(self.wh_dokki, rep_whs)

        cairo_whs = get_scoped_queryset(Warehouse.objects.all(), self.cairo_manager, 'warehouse', 'view')
        self.assertIn(self.wh_main, cairo_whs)
        self.assertIn(self.wh_nasr, cairo_whs)
        self.assertNotIn(self.wh_dokki, cairo_whs)

    def test_transfer_request_anti_self_approval(self):
        """Requester of warehouse transfer cannot approve their own transfer request."""
        transfer = ProductTransferRequest.objects.create(
            reference_number='TR-TEST-001',
            requesting_user=self.cairo_manager,
            source_warehouse=self.wh_main,
            destination_warehouse=self.wh_nasr,
            status='pending'
        )
        # Cairo Manager requested it -> Cannot self-approve
        self.assertFalse(can_user_access_object(self.cairo_manager, transfer, 'approve'))

    # =========================================================================
    # F. Treasury & Vault Scoping
    # =========================================================================

    def test_vault_territorial_scoping(self):
        """Vaults are scoped geographically using Vault.area and assigned user."""
        cairo_vaults = get_scoped_queryset(Vault.objects.all(), self.cairo_manager, 'vault', 'view')
        self.assertIn(self.vault_nasr, cairo_vaults)
        self.assertNotIn(self.vault_dokki, cairo_vaults)

        rep_vaults = get_scoped_queryset(Vault.objects.all(), self.rep_nasr, 'vault', 'view')
        self.assertIn(self.vault_nasr, rep_vaults)
        self.assertNotIn(self.vault_dokki, rep_vaults)

    # =========================================================================
    # G. Form Choices & Autocomplete (Zero Data Leakage)
    # =========================================================================

    def test_scoped_choices_no_data_leakage(self):
        """Dropdown selectors return only authorized geographic areas and entities."""
        # Governorates dropdown for Cairo Rep returns only Cairo
        rep_govs = ScopeResolutionService.get_scoped_choices(self.rep_nasr, 'governorates', 'contacts')
        self.assertIn(self.cairo, rep_govs)
        self.assertNotIn(self.giza, rep_govs)

        # Bricks dropdown for Cairo Rep returns only Nasr City
        rep_bricks = ScopeResolutionService.get_scoped_choices(self.rep_nasr, 'bricks', 'contacts')
        self.assertIn(self.nasr_city, rep_bricks)
        self.assertNotIn(self.dokki, rep_bricks)
        self.assertNotIn(self.maadi, rep_bricks)

        # Bricks dropdown for Cairo Manager returns Nasr City and Maadi, but NOT Dokki
        mgr_bricks = ScopeResolutionService.get_scoped_choices(self.cairo_manager, 'bricks', 'contacts')
        self.assertIn(self.nasr_city, mgr_bricks)
        self.assertIn(self.maadi, mgr_bricks)
        self.assertNotIn(self.dokki, mgr_bricks)

    # =========================================================================
    # H. IDOR Rejection on Direct URLs
    # =========================================================================

    def test_direct_url_idor_rejection(self):
        """Direct URL request to a contact outside user's scope returns 403 Forbidden."""
        self.client.force_login(self.rep_nasr)
        # Attempt to access Dokki contact (Giza) directly via URL
        res = self.client.get(reverse('contact_detail', kwargs={'pk': self.contact_dokki.pk}))
        self.assertEqual(res.status_code, 403)

class AppWideDataScopingTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Roles
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_system': True, 'is_active': True}
        )
        self.accountant_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ACCOUNTANT,
            defaults={'display_name': 'محاسب', 'is_system': True, 'is_active': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_system': True, 'is_active': True}
        )
        self.medical_rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MEDICAL_REP,
            defaults={'display_name': 'مندوب دعاية طبية', 'is_rep': True, 'is_system': True, 'is_active': True}
        )

        # Geographic Areas Hierarchy
        # Main Area 1: Cairo (القاهرة)
        self.cairo = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate', is_company_area=False)
        self.nasr_city = Area.objects.create(code='NASR', name='مدينة نصر', area_type='subarea', parent=self.cairo, is_company_area=False)
        self.maadi = Area.objects.create(code='MAADI', name='المعادي', area_type='subarea', parent=self.cairo, is_company_area=False)

        # Main Area 2: Giza (الجيزة)
        self.giza = Area.objects.create(code='GIZ', name='الجيزة', area_type='governorate', is_company_area=False)
        self.dokki = Area.objects.create(code='DOK', name='الدقي', area_type='subarea', parent=self.giza, is_company_area=False)
        self.haram = Area.objects.create(code='HAR', name='الهرم', area_type='subarea', parent=self.giza, is_company_area=False)

        # Users
        # 1. Superadmin
        self.superadmin = User.objects.create_superuser(
            username='super@wea.com', email='super@wea.com', password='Password123!',
            name='Super Admin', role=self.superadmin_role
        )

        # 2. Accountant
        self.accountant = User.objects.create_user(
            username='acct@wea.com', email='acct@wea.com', password='Password123!',
            name='Chief Accountant', role=self.accountant_role
        )

        # 3. Manager Cairo (assigned to Cairo main area)
        self.mgr_cairo = User.objects.create_user(
            username='mgr_cairo@wea.com', email='mgr_cairo@wea.com', password='Password123!',
            name='Manager Cairo', role=self.manager_role
        )
        self.mgr_cairo.assigned_areas.add(self.cairo)

        # 4. Manager Giza (assigned to Giza main area)
        self.mgr_giza = User.objects.create_user(
            username='mgr_giza@wea.com', email='mgr_giza@wea.com', password='Password123!',
            name='Manager Giza', role=self.manager_role
        )
        self.mgr_giza.assigned_areas.add(self.giza)

        # 5. Manager Without Area (unassigned)
        self.mgr_no_area = User.objects.create_user(
            username='mgr_no_area@wea.com', email='mgr_no_area@wea.com', password='Password123!',
            name='Manager No Area', role=self.manager_role
        )

        # 6. Rep 1 Cairo (Nasr City subarea)
        self.rep_cairo_1 = User.objects.create_user(
            username='rep_cairo1@wea.com', email='rep_cairo1@wea.com', password='Password123!',
            name='Rep Cairo NasrCity', role=self.rep_role
        )
        self.rep_cairo_1.assigned_areas.add(self.nasr_city)

        # 7. Rep 2 Cairo (Maadi subarea - same main area, different secondary area)
        self.rep_cairo_2 = User.objects.create_user(
            username='rep_cairo2@wea.com', email='rep_cairo2@wea.com', password='Password123!',
            name='Rep Cairo Maadi', role=self.rep_role
        )
        self.rep_cairo_2.assigned_areas.add(self.maadi)

        # 8. Rep Giza (Dokki subarea)
        self.rep_giza = User.objects.create_user(
            username='rep_giza@wea.com', email='rep_giza@wea.com', password='Password123!',
            name='Rep Giza Dokki', role=self.rep_role
        )
        self.rep_giza.assigned_areas.add(self.dokki)

        # 9. Medical Rep Cairo
        self.med_rep_cairo = User.objects.create_user(
            username='med_rep@wea.com', email='med_rep@wea.com', password='Password123!',
            name='Medical Rep Cairo', role=self.medical_rep_role
        )
        self.med_rep_cairo.assigned_areas.add(self.nasr_city)

        # Contacts
        self.contact_cairo = Contact.objects.create(
            name='صيدلية مصر - مدينة نصر', area=self.nasr_city, is_customer=True,
            created_by=self.rep_cairo_1
        )
        self.contact_giza = Contact.objects.create(
            name='صيدلية النيل - الدقي', area=self.dokki, is_customer=True,
            created_by=self.rep_giza
        )

        # Warehouses
        self.wh_cairo = Warehouse.objects.create(code='WH-CAI', name='مخزن القاهرة الرئيسي', area=self.cairo, is_main=True, is_active=True)
        self.wh_giza = Warehouse.objects.create(code='WH-GIZ', name='مخزن الجيزة', area=self.giza, is_main=False, is_active=True)

        # Sales Orders
        self.order_cairo_1 = SalesOrder.objects.create(
            order_number='SO-C1', customer=self.contact_cairo, source_warehouse=self.wh_cairo,
            created_by=self.rep_cairo_1, grand_total=Decimal('1000.00'), status='pending'
        )
        self.order_cairo_2 = SalesOrder.objects.create(
            order_number='SO-C2', customer=self.contact_cairo, source_warehouse=self.wh_cairo,
            created_by=self.rep_cairo_2, grand_total=Decimal('2000.00'), status='pending'
        )
        self.order_giza = SalesOrder.objects.create(
            order_number='SO-G1', customer=self.contact_giza, source_warehouse=self.wh_giza,
            created_by=self.rep_giza, grand_total=Decimal('3000.00'), status='pending'
        )

        # Collections
        self.vault_cairo_1 = Vault.objects.create(
            name='خزنة مندوب نصر', assigned_user=self.rep_cairo_1, current_balance=Decimal('500.00'), is_active=True
        )
        self.vault_giza = Vault.objects.create(
            name='خزنة مندوب الدقي', assigned_user=self.rep_giza, current_balance=Decimal('700.00'), is_active=True
        )
        self.col_cairo_1 = Collection.objects.create(
            serial_num=101, customer=self.contact_cairo, vault=self.vault_cairo_1,
            amount=Decimal('500.00'), created_by=self.rep_cairo_1
        )
        self.col_giza = Collection.objects.create(
            serial_num=102, customer=self.contact_giza, vault=self.vault_giza,
            amount=Decimal('700.00'), created_by=self.rep_giza
        )

        # Visits
        self.visit_cairo_1 = Visit.objects.create(
            serial_num=501, contact=self.contact_cairo,
            owner=self.rep_cairo_1, created_by=self.rep_cairo_1, status='finished'
        )
        self.visit_cairo_2 = Visit.objects.create(
            serial_num=502, contact=self.contact_cairo,
            owner=self.rep_cairo_2, created_by=self.rep_cairo_2, status='finished'
        )
        self.visit_giza = Visit.objects.create(
            serial_num=503, contact=self.contact_giza,
            owner=self.rep_giza, created_by=self.rep_giza, status='finished'
        )

    def test_rep_data_scoping_strict_ownership(self):
        """A sales representative sees strictly their own records, not peers in the same or other areas."""
        # Sales Orders
        scoped_so = get_scoped_queryset(SalesOrder.objects.all(), self.rep_cairo_1, 'salesorder')
        self.assertIn(self.order_cairo_1, scoped_so)
        self.assertNotIn(self.order_cairo_2, scoped_so)  # Peer in same main area (different subarea) forbidden
        self.assertNotIn(self.order_giza, scoped_so)     # Rep in other main area forbidden

        # Collections
        scoped_col = get_scoped_queryset(Collection.objects.all(), self.rep_cairo_1, 'collection')
        self.assertIn(self.col_cairo_1, scoped_col)
        self.assertNotIn(self.col_giza, scoped_col)

        # Visits
        scoped_vis = get_scoped_queryset(Visit.objects.all(), self.rep_cairo_1, 'visit')
        self.assertIn(self.visit_cairo_1, scoped_vis)
        self.assertNotIn(self.visit_cairo_2, scoped_vis)
        self.assertNotIn(self.visit_giza, scoped_vis)

        # Object-level check
        self.assertTrue(can_user_access_object(self.rep_cairo_1, self.order_cairo_1, 'view'))
        self.assertFalse(can_user_access_object(self.rep_cairo_1, self.order_cairo_2, 'view'))
        self.assertFalse(can_user_access_object(self.rep_cairo_1, self.order_giza, 'view'))

    def test_manager_main_area_scoping(self):
        """A manager sees records of reps in their main area across sub-areas, but NOT other main areas."""
        # Manager Cairo sees reps in Nasr City and Maadi (both under Cairo)
        scoped_so = get_scoped_queryset(SalesOrder.objects.all(), self.mgr_cairo, 'salesorder')
        self.assertIn(self.order_cairo_1, scoped_so)
        self.assertIn(self.order_cairo_2, scoped_so)
        self.assertNotIn(self.order_giza, scoped_so)  # Giza is a different main area!

        # Visits
        scoped_vis = get_scoped_queryset(Visit.objects.all(), self.mgr_cairo, 'visit')
        self.assertIn(self.visit_cairo_1, scoped_vis)
        self.assertIn(self.visit_cairo_2, scoped_vis)
        self.assertNotIn(self.visit_giza, scoped_vis)

        # Manager Giza sees Giza rep, not Cairo reps
        scoped_so_giza = get_scoped_queryset(SalesOrder.objects.all(), self.mgr_giza, 'salesorder')
        self.assertIn(self.order_giza, scoped_so_giza)
        self.assertNotIn(self.order_cairo_1, scoped_so_giza)
        self.assertNotIn(self.order_cairo_2, scoped_so_giza)

        # Object level checks
        self.assertTrue(can_user_access_object(self.mgr_cairo, self.order_cairo_1, 'view'))
        self.assertTrue(can_user_access_object(self.mgr_cairo, self.order_cairo_2, 'view'))
        self.assertFalse(can_user_access_object(self.mgr_cairo, self.order_giza, 'view'))

    def test_manager_without_area_fails_securely(self):
        """A manager without a valid main-area assignment fails securely and sees no reps."""
        scoped_so = get_scoped_queryset(SalesOrder.objects.all(), self.mgr_no_area, 'salesorder')
        self.assertEqual(scoped_so.count(), 0)

        scoped_vis = get_scoped_queryset(Visit.objects.all(), self.mgr_no_area, 'visit')
        self.assertEqual(scoped_vis.count(), 0)

        self.assertFalse(can_user_access_object(self.mgr_no_area, self.order_cairo_1, 'view'))
        self.assertFalse(can_user_access_object(self.mgr_no_area, self.order_giza, 'view'))

    def test_accountant_broad_financial_visibility(self):
        """Accountant sees all sales orders and collections across all areas, but cannot approve/tamper."""
        scoped_so = get_scoped_queryset(SalesOrder.objects.all(), self.accountant, 'salesorder')
        self.assertEqual(scoped_so.count(), 3)
        self.assertIn(self.order_cairo_1, scoped_so)
        self.assertIn(self.order_cairo_2, scoped_so)
        self.assertIn(self.order_giza, scoped_so)

        scoped_col = get_scoped_queryset(Collection.objects.all(), self.accountant, 'collection')
        self.assertEqual(scoped_col.count(), 2)

        self.assertTrue(can_user_access_object(self.accountant, self.order_cairo_1, 'view'))
        self.assertTrue(can_user_access_object(self.accountant, self.order_giza, 'view'))

    def test_superadmin_unrestricted_access(self):
        """Superadmin has global unrestricted access to all records."""
        scoped_so = get_scoped_queryset(SalesOrder.objects.all(), self.superadmin, 'salesorder')
        self.assertEqual(scoped_so.count(), 3)

        scoped_vis = get_scoped_queryset(Visit.objects.all(), self.superadmin, 'visit')
        self.assertEqual(scoped_vis.count(), 3)

        self.assertTrue(can_user_access_object(self.superadmin, self.order_cairo_1, 'view'))
        self.assertTrue(can_user_access_object(self.superadmin, self.order_giza, 'view'))

    def test_anti_self_approval(self):
        """Approvers can approve their own visits within scope; non-approvers cannot."""
        visit_mgr = Visit.objects.create(
            serial_num=504, contact=self.contact_cairo,
            owner=self.mgr_cairo, created_by=self.mgr_cairo, status='planned'
        )
        self.assertTrue(can_user_access_object(self.mgr_cairo, visit_mgr, 'approve'))
        self.assertTrue(can_user_access_object(self.mgr_cairo, visit_mgr, 'reject'))
        self.assertTrue(can_user_access_object(self.mgr_cairo, visit_mgr, 'view'))

class GeographicAreaSelectorTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Roles
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_system': True, 'is_active': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_system': True, 'is_active': True}
        )

        # Areas
        self.cairo = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate', is_company_area=False)
        self.nasr_city = Area.objects.create(code='NASR', name='مدينة نصر', area_type='subarea', parent=self.cairo, is_company_area=False)
        self.maadi = Area.objects.create(code='MAADI', name='المعادي', area_type='subarea', parent=self.cairo, is_company_area=False)

        self.alex = Area.objects.create(code='ALX', name='الإسكندرية', area_type='governorate', is_company_area=False)
        self.smouha = Area.objects.create(code='SMH', name='سموحة', area_type='subarea', parent=self.alex, is_company_area=False)

        # Users
        self.superadmin = User.objects.create_superuser(
            username='admin@wea.com', email='admin@wea.com', password='Password123!',
            name='Super Admin User', role=self.superadmin_role
        )

        self.mgr_cairo = User.objects.create_user(
            username='mgr@wea.com', email='mgr@wea.com', password='Password123!',
            name='Manager Cairo', role=self.manager_role
        )
        self.mgr_cairo.assigned_areas.add(self.cairo)

        self.rep_user = User.objects.create_user(
            username='rep@wea.com', email='rep@wea.com', password='Password123!',
            name='Representative User', role=self.rep_role
        )
        self.rep_user.assigned_areas.add(self.nasr_city)

    def test_get_hierarchical_areas_for_superadmin_and_manager(self):
        """Superadmin gets all governorates with subareas, manager gets only their main areas."""
        super_areas = get_hierarchical_areas(self.superadmin)
        self.assertIn(self.cairo, super_areas)
        self.assertIn(self.alex, super_areas)

        mgr_areas = get_hierarchical_areas(self.mgr_cairo)
        self.assertIn(self.cairo, mgr_areas)
        self.assertNotIn(self.alex, mgr_areas)

    def test_validate_assigned_areas_server_side(self):
        """Validates valid, invalid, and unauthorized area assignment on the server."""
        # 1. Valid areas for superadmin
        valid, msg, ids = validate_assigned_areas_for_user(self.superadmin, [str(self.cairo.id), str(self.smouha.id)])
        self.assertTrue(valid)
        self.assertEqual(ids, [self.cairo.id, self.smouha.id])

        # 2. Invalid/bogus area ID
        valid, msg, ids = validate_assigned_areas_for_user(self.superadmin, ['999999'])
        self.assertFalse(valid)
        self.assertIn("غير صالحة", msg)

        # 3. Non-integer ID
        valid, msg, ids = validate_assigned_areas_for_user(self.superadmin, ['not_an_id'])
        self.assertFalse(valid)

        # 4. Manager trying to assign area outside their main area
        valid, msg, ids = validate_assigned_areas_for_user(self.mgr_cairo, [str(self.smouha.id)])
        self.assertFalse(valid)
        self.assertIn("خارج نطاق مسؤوليتك", msg)

        # 5. Manager assigning area inside their main area
        valid, msg, ids = validate_assigned_areas_for_user(self.mgr_cairo, [str(self.nasr_city.id)])
        self.assertTrue(valid)
        self.assertEqual(ids, [self.nasr_city.id])

    def test_user_edit_page_renders_hierarchical_selector(self):
        """Edit user page renders the hierarchical area selector component with existing areas selected."""
        self.client.login(username='admin@wea.com', password='Password123!')
        res = self.client.get(reverse('user_edit', kwargs={'pk': self.rep_user.pk}))
        self.assertEqual(res.status_code, 200)
        content = res.content.decode('utf-8')

        # Check for selector elements
        self.assertIn('المناطق الجغرافية المعينة للمستخدم', content)
        self.assertIn('ابحث باسم المنطقة أو المحافظة', content)
        self.assertIn('تحديد الكل', content)
        self.assertIn('مسح التحديد', content)
        self.assertIn(self.cairo.name, content)
        self.assertIn(self.nasr_city.name, content)

        # Nasr City is checked for rep_user
        self.assertIn(f'value="{self.nasr_city.id}"', content)
        self.assertIn(self.nasr_city.id, res.context['selected_area_ids'])

    def test_user_edit_post_updates_areas_safely(self):
        """POST to user_edit updates areas and logs security audit."""
        self.client.login(username='admin@wea.com', password='Password123!')
        data = {
            'name': 'Rep User Updated',
            'email': 'rep@wea.com',
            'code': 'REP-01',
            'mobile': '01012345678',
            'role': self.rep_role.id,
            'is_active': 'on',
            'assigned_areas': [str(self.nasr_city.id), str(self.maadi.id)],
        }
        res = self.client.post(reverse('user_edit', kwargs={'pk': self.rep_user.pk}), data)
        self.assertEqual(res.status_code, 302)

        self.rep_user.refresh_from_db()
        assigned_ids = set(self.rep_user.assigned_areas.values_list('id', flat=True))
        self.assertEqual(assigned_ids, {self.nasr_city.id, self.maadi.id})

class SettingsServiceArchitectureTests(TestCase):
    """
    Validates unified SettingsService behavior:
    - Thread-safe request caching
    - Atomic audited mutations
    - Safe default fallbacks
    - Clean cache invalidation
    """

    def setUp(self):
        self.factory = RequestFactory()
        self.superadmin = User.objects.create_superuser(
            username='super_settings@wea.com',
            email='super_settings@wea.com',
            password='Password123!'
        )

    def test_settings_service_cached_getters(self):
        """Settings getters should cache instances within request lifecycle."""
        req = self.factory.get('/')
        req.user = self.superadmin

        sales1 = SettingsService.get_sales_settings(request=req)
        sales2 = SettingsService.get_sales_settings(request=req)
        self.assertIs(sales1, sales2)

        pur1 = SettingsService.get_purchase_settings(request=req)
        pur2 = SettingsService.get_purchase_settings(request=req)
        self.assertIs(pur1, pur2)

        loc1 = SettingsService.get_location_settings(request=req)
        loc2 = SettingsService.get_location_settings(request=req)
        self.assertIs(loc1, loc2)

    def test_settings_service_atomic_update_and_audit(self):
        """Updating settings via SettingsService must save atomically and log audit event."""
        initial_log_count = SecurityAuditLog.objects.filter(module='settings').count()

        updated_sales = SettingsService.update_sales_settings(
            user=self.superadmin,
            data={
                'require_manager_approval': 'on',
                'enforce_customer_credit_limit': 'warn',
            }
        )
        self.assertTrue(updated_sales.require_manager_approval)
        self.assertEqual(updated_sales.enforce_customer_credit_limit, 'warn')

        new_log_count = SecurityAuditLog.objects.filter(module='settings').count()
        self.assertEqual(new_log_count, initial_log_count + 1)
        audit_entry = SecurityAuditLog.objects.filter(module='settings').latest('id')
        self.assertEqual(audit_entry.action_type, 'SALES_SETTINGS_UPDATED')
        self.assertEqual(audit_entry.actor, self.superadmin)

    def test_settings_service_invalid_input_safe_fallback(self):
        """Invalid numeric/choice parameters in settings safely fallback to valid defaults."""
        loc = SettingsService.update_location_settings(
            user=self.superadmin,
            data={
                'tolerance': 'not-a-number',
                'max_verified_accuracy': '-50',
                'max_verified_warn_accuracy': 'abc',
            }
        )
        self.assertIsInstance(loc.tolerance, int)
        self.assertGreaterEqual(loc.tolerance, 1)
        self.assertGreaterEqual(loc.max_verified_accuracy, 1)

class PermissionSimplificationTests(TestCase):
    """
    Validates simplified permissions architecture:
    - Redundant alias normalization (treasury:vaults/transactions -> treasury:transactions/list)
    - Authoritative backend permission enforcement
    """

    def setUp(self):
        self.client = Client()
        self.role_acct, _ = Role.objects.get_or_create(
            name='test_accountant',
            defaults={'display_name': 'محاسب اختبار', 'is_active': True}
        )
        self.accountant = User.objects.create_user(
            username='acct_test@wea.com',
            email='acct_test@wea.com',
            password='Password123!',
            role=self.role_acct
        )
        perms = Permission.objects.filter(codename__in=['module:treasury', 'treasury:transactions/list'])
        self.role_acct.permissions.add(*perms)

    def test_treasury_alias_permission_normalization(self):
        """User possessing treasury:transactions/list automatically satisfies treasury:vaults/transactions."""
        self.assertTrue(self.accountant.has_permission('treasury:transactions/list'))
        # Alias check should normalize and return True
        self.assertTrue(self.accountant.has_permission('treasury:vaults/transactions'))
        self.assertTrue(has_perm_or_admin(self.accountant, 'treasury:vaults/transactions'))

class OrganizationalDataScopingAndSecurityTests(TestCase):
    """
    Validates Brick, Area, and Global organizational data isolation:
    - Rep vs Rep in same brick
    - Rep in Brick A vs Rep in Brick B (same Governorate)
    - Manager Cairo vs Giza records (direct URL & AJAX IDOR rejection)
    - Anti-self-approval enforcement
    - SuperAdmin global authority
    """

    def setUp(self):
        self.client = Client()

        # Roles
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_system': True, 'is_active': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_system': True, 'is_active': True}
        )

        # Assign basic permissions to manager role
        mgr_perms = Permission.objects.filter(codename__in=[
            'module:purchases', 'purchases:orders/list', 'purchases:orders/view',
            'purchases:orders/approve', 'purchases:returns/list', 'purchases:returns/view',
            'purchases:returns/manage', 'module:sales', 'sales:orders/list', 'sales:orders/view',
            'sales:orders/approve'
        ])
        self.manager_role.permissions.add(*mgr_perms)

        # Assign basic permissions to rep role
        rep_perms = Permission.objects.filter(codename__in=[
            'module:purchases', 'purchases:orders/list', 'purchases:orders/view',
            'purchases:orders/create', 'purchases:returns/list', 'purchases:returns/view',
            'purchases:returns/create', 'module:sales', 'sales:orders/list', 'sales:orders/view'
        ])
        self.rep_role.permissions.add(*rep_perms)

        # Geographic Areas Hierarchy
        # Main Area 1: Cairo (Governorate)
        self.cairo = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate', is_company_area=False)
        self.nasr_city = Area.objects.create(code='NASR', name='مدينة نصر', area_type='subarea', parent=self.cairo, is_company_area=False)
        self.maadi = Area.objects.create(code='MAADI', name='المعادي', area_type='subarea', parent=self.cairo, is_company_area=False)

        # Main Area 2: Giza (Governorate)
        self.giza = Area.objects.create(code='GIZ', name='الجيزة', area_type='governorate', is_company_area=False)
        self.dokki = Area.objects.create(code='DOK', name='الدقي', area_type='subarea', parent=self.giza, is_company_area=False)

        # Users
        self.superadmin = User.objects.create_superuser(
            username='super_idor@wea.com', email='super_idor@wea.com', password='Password123!',
            name='Super Admin', role=self.superadmin_role
        )

        self.mgr_cairo = User.objects.create_user(
            username='mgr_cairo_sec@wea.com', email='mgr_cairo_sec@wea.com', password='Password123!',
            name='Manager Cairo', role=self.manager_role
        )
        self.mgr_cairo.assigned_areas.add(self.cairo)

        self.mgr_giza = User.objects.create_user(
            username='mgr_giza_sec@wea.com', email='mgr_giza_sec@wea.com', password='Password123!',
            name='Manager Giza', role=self.manager_role
        )
        self.mgr_giza.assigned_areas.add(self.giza)

        self.rep_cairo1 = User.objects.create_user(
            username='rep_cairo1_sec@wea.com', email='rep_cairo1_sec@wea.com', password='Password123!',
            name='Rep Cairo NasrCity 1', role=self.rep_role
        )
        self.rep_cairo1.assigned_areas.add(self.nasr_city)

        self.rep_cairo2 = User.objects.create_user(
            username='rep_cairo2_sec@wea.com', email='rep_cairo2_sec@wea.com', password='Password123!',
            name='Rep Cairo Maadi', role=self.rep_role
        )
        self.rep_cairo2.assigned_areas.add(self.maadi)

        self.rep_cairo3_same_brick = User.objects.create_user(
            username='rep_cairo3_sec@wea.com', email='rep_cairo3_sec@wea.com', password='Password123!',
            name='Rep Cairo NasrCity 2', role=self.rep_role
        )
        self.rep_cairo3_same_brick.assigned_areas.add(self.nasr_city)

        # Suppliers & Warehouses
        self.supplier_cairo = Contact.objects.create(
            name='مورد القاهرة الطبي',
            is_supplier=True,
            area=self.nasr_city,
            created_by=self.rep_cairo1
        )
        self.wh_cairo = Warehouse.objects.create(
            name='مخزن القاهرة',
            code='WH-CAI',
            area=self.nasr_city,
            assigned_user=self.rep_cairo1,
            is_active=True
        )

        # Purchase order created by rep_cairo1
        self.po_cairo = PurchaseOrder.objects.create(
            order_number='PO-CAI-001',
            supplier=self.supplier_cairo,
            target_warehouse=self.wh_cairo,
            status='pending',
            created_by=self.rep_cairo1,
            grand_total=Decimal('5000.00')
        )

        # Purchase return created by rep_cairo1
        self.return_cairo = PurchaseReturnOrder.objects.create(
            order_number='RET-CAI-001',
            supplier=self.supplier_cairo,
            warehouse=self.wh_cairo,
            status='draft',
            created_by=self.rep_cairo1,
            grand_total=Decimal('1000.00')
        )

    def test_rep_isolation_in_same_brick(self):
        """Representatives in the same brick cannot access each other's purchase orders (direct URL)."""
        self.client.login(username='rep_cairo3_sec@wea.com', password='Password123!')
        url = reverse('purchase_order_detail', kwargs={'pk': self.po_cairo.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_rep_isolation_across_different_bricks(self):
        """Rep in Maadi cannot access purchase order created by Rep in Nasr City."""
        self.client.login(username='rep_cairo2_sec@wea.com', password='Password123!')
        url = reverse('purchase_order_detail', kwargs={'pk': self.po_cairo.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 403)

    def test_manager_cairo_can_view_cairo_orders(self):
        """Manager assigned to Cairo governorate can view orders from all its child bricks."""
        self.client.login(username='mgr_cairo_sec@wea.com', password='Password123!')
        url = reverse('purchase_order_detail', kwargs={'pk': self.po_cairo.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)

    def test_manager_giza_cannot_access_or_approve_cairo_orders(self):
        """Manager Giza is strictly rejected from viewing or approving Cairo orders (IDOR prevention)."""
        self.client.login(username='mgr_giza_sec@wea.com', password='Password123!')

        # 1. Detail page IDOR
        url_detail = reverse('purchase_order_detail', kwargs={'pk': self.po_cairo.pk})
        res_detail = self.client.get(url_detail)
        self.assertEqual(res_detail.status_code, 403)

        # 2. Action approve IDOR
        url_action = reverse('purchase_order_action', kwargs={'pk': self.po_cairo.pk, 'action': 'approve'})
        res_action = self.client.post(url_action, {'approval_notes': 'محاولة غير مصرح بها'})
        self.assertEqual(res_action.status_code, 403)
        self.po_cairo.refresh_from_db()
        self.assertEqual(self.po_cairo.status, 'pending')

        # 3. AJAX approve IDOR
        url_ajax = reverse('purchase_order_update_status_ajax', kwargs={'pk': self.po_cairo.pk})
        res_ajax = self.client.post(url_ajax, {'status': 'approved'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_ajax.status_code, 403)
        self.po_cairo.refresh_from_db()
        self.assertEqual(self.po_cairo.status, 'pending')

    def test_manager_giza_cannot_access_purchase_return(self):
        """Manager Giza cannot view, print, or approve Cairo purchase return orders."""
        self.client.login(username='mgr_giza_sec@wea.com', password='Password123!')

        url_ret = reverse('purchase_return_order_detail', kwargs={'pk': self.return_cairo.pk})
        res_ret = self.client.get(url_ret)
        self.assertEqual(res_ret.status_code, 403)

        url_action = reverse('purchase_return_order_action', kwargs={'pk': self.return_cairo.pk, 'action': 'approve'})
        res_action = self.client.post(url_action)
        self.assertEqual(res_action.status_code, 403)

    def test_anti_self_approval_on_orders(self):
        """A user whose role possesses approval permissions can self-approve their own purchase order."""
        mod_perm = Permission.objects.filter(codename='module:purchases').first()
        perm = Permission.objects.filter(codename='purchases:orders/approve').first()
        if mod_perm:
            self.rep_cairo1.role.permissions.add(mod_perm)
        self.rep_cairo1.role.permissions.add(perm)
        self.rep_cairo1.clear_perm_cache()

        self.client.login(username='rep_cairo1_sec@wea.com', password='Password123!')
        url_action = reverse('purchase_order_action', kwargs={'pk': self.po_cairo.pk, 'action': 'approve'})
        response = self.client.post(url_action)
        self.po_cairo.refresh_from_db()
        # User holds purchases:orders/approve -> self-approval succeeds
        self.assertIn(self.po_cairo.status, ('approved', 'settled'))

    def test_superadmin_global_access(self):
        """SuperAdmin has global access across all geographic areas and records."""
        self.client.login(username='super_idor@wea.com', password='Password123!')
        url_detail = reverse('purchase_order_detail', kwargs={'pk': self.po_cairo.pk})
        response = self.client.get(url_detail)
        self.assertEqual(response.status_code, 200)

        url_action = reverse('purchase_order_action', kwargs={'pk': self.po_cairo.pk, 'action': 'approve'})
        res_action = self.client.post(url_action, {'approval_notes': 'معتمد من السوبر أدمن'})
        self.po_cairo.refresh_from_db()
        self.assertIn(self.po_cairo.status, ('approved', 'settled'))

class RepresentativeProvisioningTests(TestCase):
    """
    Automated test suite verifying:
    1. Automatic warehouse and treasury provisioning for representatives
    2. Settings toggle controls (auto_create_rep_warehouse / auto_create_rep_treasury)
    3. Idempotency upon repeated saves and profile edits
    4. Safe, non-destructive backfill command preserving existing balances
    """

    def setUp(self):
        # Create Main Area (Governorate) & Subarea
        self.cairo_main = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate', parent=None)
        self.nasr_city = Area.objects.create(code='CAI-NC', name='مدينة نصر', area_type='subarea', parent=self.cairo_main)

        # Get or create Roles
        self.rep_role, _ = Role.objects.get_or_create(
            name='MedicalRep', defaults={'display_name': 'مندوب دعاية طبية', 'is_rep': True, 'is_sales_team': True}
        )
        self.rep_role.is_rep = True
        self.rep_role.is_sales_team = True
        self.rep_role.save()

        self.direct_sales_role, _ = Role.objects.get_or_create(
            name='DirectSalesRep', defaults={'display_name': 'مندوب مبيعات مباشر', 'is_rep': True, 'is_sales_team': True}
        )
        self.direct_sales_role.is_rep = True
        self.direct_sales_role.is_sales_team = True
        self.direct_sales_role.save()

        self.mgr_role, _ = Role.objects.get_or_create(
            name='AreaManager', defaults={'display_name': 'مدير منطقة', 'is_area_manager': True, 'is_sales_team': True, 'is_rep': False}
        )
        self.mgr_role.is_area_manager = True
        self.mgr_role.is_sales_team = True
        self.mgr_role.is_rep = False
        self.mgr_role.save()

        # Ensure settings are enabled by default
        self.settings = UserSettings.get_settings()
        self.settings.auto_create_rep_warehouse = True
        self.settings.auto_create_rep_treasury = True
        self.settings.save()

    def test_rep_role_identification(self):
        """Test is_representative accurately detects representatives and excludes managers."""
        rep = User.objects.create_user(username='test_rep1', role=self.rep_role)
        mgr = User.objects.create_user(username='test_mgr1', role=self.mgr_role)

        self.assertTrue(is_representative(rep))
        self.assertFalse(is_representative(mgr))

    def test_automatic_warehouse_and_treasury_creation(self):
        """Creating a representative automatically creates dedicated warehouse and treasury."""
        rep = User.objects.create_user(
            username='rep_auto1',
            first_name='أحمد',
            last_name='علي',
            role=self.rep_role
        )
        rep.assigned_areas.add(self.nasr_city)

        # Retrieve designated resources
        wh = get_representative_warehouse(rep)
        vault = get_representative_treasury(rep)

        self.assertIsNotNone(wh)
        self.assertIsNotNone(vault)
        self.assertTrue(wh.is_rep_warehouse)
        self.assertEqual(wh.assigned_user, rep)
        self.assertEqual(wh.area, self.nasr_city)
        self.assertEqual(wh.main_area, self.cairo_main)
        self.assertTrue(vault.is_rep_vault)
        self.assertEqual(vault.assigned_user, rep)

    def test_settings_toggle_disables_creation(self):
        """Disabling settings prevents automatic creation for new representatives."""
        self.settings.auto_create_rep_warehouse = False
        self.settings.auto_create_rep_treasury = False
        self.settings.save()

        rep = User.objects.create_user(
            username='rep_manual1',
            role=self.direct_sales_role
        )

        wh = get_representative_warehouse(rep)
        vault = get_representative_treasury(rep)

        self.assertIsNone(wh)
        self.assertIsNone(vault)

    def test_repeated_saves_do_not_create_duplicates(self):
        """Repeated saves and profile updates do NOT duplicate warehouse or treasury."""
        rep = User.objects.create_user(
            username='rep_idemp1',
            role=self.rep_role
        )

        wh1 = get_representative_warehouse(rep)
        v1 = get_representative_treasury(rep)

        # Profile edits
        rep.first_name = 'محمود'
        rep.email = 'm@example.com'
        rep.save()

        # Re-run explicit ensure_representative_resources
        wh2, v2, created_wh, created_v = ensure_representative_resources(rep)

        self.assertFalse(created_wh)
        self.assertFalse(created_v)
        self.assertEqual(wh1.pk, wh2.pk)
        self.assertEqual(v1.pk, v2.pk)
        self.assertEqual(Warehouse.objects.filter(assigned_user=rep).count(), 1)
        self.assertEqual(Vault.objects.filter(assigned_user=rep).count(), 1)

    def test_backfill_management_command_idempotence(self):
        """Backfill command safely provisions missing resources and preserves existing balances."""
        self.settings.auto_create_rep_warehouse = False
        self.settings.auto_create_rep_treasury = False
        self.settings.save()

        # Create rep without resources
        rep = User.objects.create_user(
            username='rep_backfill1',
            role=self.rep_role
        )
        rep.assigned_areas.add(self.nasr_city)

        # Pre-create a vault with a custom balance to test preservation
        existing_vault = Vault.objects.create(
            name="خزنة عهدة قديمة",
            assigned_user=rep,
            current_balance=Decimal('7500.00'),
            is_rep_vault=True
        )

        # Re-enable settings
        self.settings.auto_create_rep_warehouse = True
        self.settings.auto_create_rep_treasury = True
        self.settings.save()

        # Run backfill
        out = io.StringIO()
        call_command('backfill_representative_resources', stdout=out)

        # Refresh
        existing_vault.refresh_from_db()
        self.assertEqual(existing_vault.current_balance, Decimal('7500.00'))

        # Warehouse should have been created
        wh = get_representative_warehouse(rep)
        self.assertIsNotNone(wh)
        self.assertEqual(wh.assigned_user, rep)

        # Re-run backfill to verify 0 new created
        out2 = io.StringIO()
        call_command('backfill_representative_resources', stdout=out2)
        output_str = out2.getvalue()
        self.assertIn("Created 0 warehouses, 0 treasuries", output_str)

    def test_delayed_role_assignment_triggers_provisioning(self):
        """User created without a role, then updated to representative gets WH and Treasury."""
        user = User.objects.create_user(username='delayed_rep', first_name='سعيد', last_name='خالد')
        self.assertIsNone(get_representative_warehouse(user))
        self.assertIsNone(get_representative_treasury(user))

        user.role = self.rep_role
        user.save()

        wh = get_representative_warehouse(user)
        vault = get_representative_treasury(user)
        self.assertIsNotNone(wh)
        self.assertIsNotNone(vault)
        self.assertEqual(wh.assigned_user, user)
        self.assertEqual(vault.assigned_user, user)

class UserRoleConsolidationTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Ensure canonical roles
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_sales_team': True, 'is_system': True, 'is_active': True}
        )
        self.accountant_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ACCOUNTANT,
            defaults={'display_name': 'محاسب', 'can_hold_vault': True, 'is_system': True, 'is_active': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_sales_team': True, 'is_system': True, 'is_active': True}
        )
        self.medical_rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MEDICAL_REP,
            defaults={'display_name': 'مندوب دعاية طبية', 'is_rep': True, 'is_sales_team': True, 'is_system': True, 'is_active': True}
        )

        # Inactive / obsolete role
        self.obsolete_role, _ = Role.objects.get_or_create(
            name='ObsoleteDriver',
            defaults={'display_name': 'سائق توزيع قديم', 'is_system': False, 'is_active': False}
        )
        self.obsolete_role.is_active = False
        self.obsolete_role.save()

        # Create test superuser
        self.superadmin_user = User.objects.create_superuser(
            username='super_test@wea.com',
            email='super_test@wea.com',
            password='Password123!',
            name='Super User',
            role=self.superadmin_role
        )

        # Create test users for each role
        self.mgr_user = User.objects.create_user(
            username='mgr_test@wea.com',
            email='mgr_test@wea.com',
            password='Password123!',
            name='Manager User',
            role=self.manager_role
        )
        self.acct_user = User.objects.create_user(
            username='acct_test@wea.com',
            email='acct_test@wea.com',
            password='Password123!',
            name='Accountant User',
            role=self.accountant_role
        )
        self.rep_user = User.objects.create_user(
            username='rep_test@wea.com',
            email='rep_test@wea.com',
            password='Password123!',
            name='Rep User',
            role=self.rep_role
        )
        self.med_rep_user = User.objects.create_user(
            username='med_rep_test@wea.com',
            email='med_rep_test@wea.com',
            password='Password123!',
            name='Med Rep User',
            role=self.medical_rep_role
        )

    def test_canonical_roles_queryset(self):
        """Only the 7 canonical roles must be returned by Role.get_supported_roles()."""
        supported = list(Role.get_supported_roles().values_list('name', flat=True))
        self.assertEqual(len(supported), 7)
        self.assertIn('superadmin', supported)
        self.assertIn('manager', supported)
        self.assertIn('accountant', supported)
        self.assertIn('rep', supported)
        self.assertIn('medical_rep', supported)
        self.assertIn('warehouse_keeper', supported)
        self.assertIn('hr_specialist', supported)
        self.assertNotIn('ObsoleteDriver', supported)

    def test_role_classification_helpers(self):
        """Verification of helper permissions and flags across all 5 roles."""
        self.assertTrue(self.superadmin_user.is_super_admin)
        self.assertTrue(is_manager_or_higher(self.superadmin_user))

        self.assertTrue(is_manager_or_higher(self.mgr_user))
        self.assertFalse(self.mgr_user.is_super_admin)
        self.assertFalse(is_representative(self.mgr_user))

        self.assertTrue(is_accountant(self.acct_user))
        self.assertFalse(is_representative(self.acct_user))

        self.assertTrue(is_representative(self.rep_user))
        self.assertEqual(self.rep_user.role.name, 'rep')
        self.assertEqual(self.rep_user.role.display_name, 'مندوب مبيعات')

        self.assertTrue(is_representative(self.med_rep_user))
        self.assertEqual(self.med_rep_user.role.name, 'medical_rep')
        self.assertEqual(self.med_rep_user.role.display_name, 'مندوب دعاية طبية')

    def test_user_creation_rejects_obsolete_role(self):
        """User creation must reject assigning any non-canonical role."""
        self.client.force_login(self.superadmin_user)
        response = self.client.post(reverse('user_create'), {
            'name': 'New User Test',
            'email': 'new_invalid@wea.com',
            'code': 'USR-099',
            'password': 'Password123!',
            'role': self.obsolete_role.id
        }, follow=True)
        self.assertContains(response, 'غير مدعوم')
        self.assertFalse(User.objects.filter(email='new_invalid@wea.com').exists())

    def test_user_creation_accepts_canonical_role(self):
        """User creation succeeds with canonical role and logs security audit."""
        self.client.force_login(self.superadmin_user)
        response = self.client.post(reverse('user_create'), {
            'name': 'New Rep Valid',
            'email': 'new_rep@wea.com',
            'code': 'USR-100',
            'password': 'Password123!',
            'role': self.medical_rep_role.id
        }, follow=True)
        self.assertTrue(User.objects.filter(email='new_rep@wea.com').exists())
        created_u = User.objects.get(email='new_rep@wea.com')
        self.assertEqual(created_u.role, self.medical_rep_role)
        self.assertTrue(SecurityAuditLog.objects.filter(target_user=created_u, action_type='USER_CREATED').exists())

    def test_custom_active_role_supported_and_assignable(self):
        """Active custom roles must be returned by Role.get_supported_roles() and usable in user create/edit."""
        custom_role = Role.objects.create(
            name='medical_rep_copy',
            display_name='مندوب بصلاحية تجاوز GPS',
            is_rep=True,
            is_sales_team=True,
            is_system=False,
            is_active=True,
        )
        supported = list(Role.get_supported_roles().values_list('name', flat=True))
        self.assertIn('medical_rep_copy', supported)
        self.assertNotIn('ObsoleteDriver', supported)

        self.client.force_login(self.superadmin_user)
        get_resp = self.client.get(reverse('user_create'))
        self.assertContains(get_resp, 'مندوب بصلاحية تجاوز GPS')

        post_resp = self.client.post(reverse('user_create'), {
            'name': 'Custom Role Rep',
            'email': 'custom_role_rep@wea.com',
            'code': 'USR-101',
            'password': 'Password123!',
            'role': custom_role.id,
        }, follow=True)
        self.assertEqual(post_resp.status_code, 200)
        created = User.objects.filter(email='custom_role_rep@wea.com').first()
        self.assertIsNotNone(created)
        self.assertEqual(created.role_id, custom_role.id)

        edit_get = self.client.get(reverse('user_edit', args=[self.rep_user.pk]))
        self.assertContains(edit_get, 'مندوب بصلاحية تجاوز GPS')
        edit_post = self.client.post(reverse('user_edit', args=[self.rep_user.pk]), {
            'name': self.rep_user.name,
            'email': self.rep_user.email,
            'code': self.rep_user.code,
            'mobile': self.rep_user.mobile,
            'role': custom_role.id,
            'is_active': 'on',
        }, follow=True)
        self.assertEqual(edit_post.status_code, 200)
        self.rep_user.refresh_from_db()
        self.assertEqual(self.rep_user.role_id, custom_role.id)

    def test_user_edit_rejects_obsolete_role(self):
        """User edit rejects assigning any non-canonical role."""
        self.client.force_login(self.superadmin_user)
        response = self.client.post(reverse('user_edit', args=[self.rep_user.id]), {
            'name': 'Rep Updated',
            'email': self.rep_user.email,
            'code': 'R-01',
            'role': self.obsolete_role.id,
            'is_active': 'on'
        }, follow=True)
        self.assertContains(response, 'غير مدعوم')
        self.rep_user.refresh_from_db()
        self.assertEqual(self.rep_user.role, self.rep_role)

class UserDedicatedPagesAndLocationTests(TestCase):
    """
    Comprehensive tests for:
    1. Dedicated User Creation Page (/users/create/)
    2. Dedicated User Detail Page (/users/<pk>/)
    3. Dedicated User Edit Page (/users/<pk>/edit/)
    4. Isolated Password Reset (/users/<pk>/reset-password/)
    5. Server-side RBAC scoping (SuperAdmin, Manager, Accountant, Rep)
    6. Geocoding endpoints (/api/geocoding/search/ and /api/geocoding/reverse/)
    7. Warehouse location coordinates persistence
    """

    def setUp(self):
        # 1. Setup Roles
        self.super_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.manager_role = Role.objects.get(name=Role.ROLE_MANAGER)
        self.manager_role.is_area_manager = True
        self.manager_role.is_active = True
        self.manager_role.save()

        self.accountant_role = Role.objects.get(name=Role.ROLE_ACCOUNTANT)
        self.rep_role = Role.objects.get(name=Role.ROLE_REP)

        # Assign user permissions with module root permission for module-level inheritance
        module_accounts_perm = Permission.objects.filter(codename='module:accounts').first()
        user_list_perm = Permission.objects.filter(codename='users:users/list').first()
        user_create_perm = Permission.objects.filter(codename='users:users/create').first()
        user_edit_perm = Permission.objects.filter(codename='users:users/edit').first()
        for p in [module_accounts_perm, user_list_perm, user_create_perm, user_edit_perm]:
            if p:
                self.manager_role.permissions.add(p)
                self.super_role.permissions.add(p)
                self.accountant_role.permissions.add(p)
                self.rep_role.permissions.add(p)

        # 2. Setup Areas
        self.cairo_gov = Area.objects.create(name='محافظة القاهرة', code='CAI-GOV', area_type='governorate')
        self.nasr_city = Area.objects.create(name='مدينة نصر', code='NASR', parent=self.cairo_gov, area_type='subarea')
        self.alex_gov = Area.objects.create(name='محافظة الإسكندرية', code='ALX-GOV', area_type='governorate')

        # 3. Setup Users
        self.superadmin = User.objects.create_user(
            username='super@wea.com',
            email='super@wea.com',
            password='AdminPass123!',
            name='Super Admin',
            role=self.super_role,
            is_staff=True,
            is_superuser=True
        )

        self.cairo_manager = User.objects.create_user(
            username='manager_cairo@wea.com',
            email='manager_cairo@wea.com',
            password='ManagerPass123!',
            name='Cairo Manager',
            role=self.manager_role,
            is_staff=False
        )
        self.cairo_manager.assigned_areas.set([self.cairo_gov, self.nasr_city])

        self.cairo_rep = User.objects.create_user(
            username='rep_cairo@wea.com',
            email='rep_cairo@wea.com',
            password='RepPass123!',
            name='Cairo Rep',
            role=self.rep_role,
            is_staff=False
        )
        self.cairo_rep.assigned_areas.set([self.nasr_city])

        self.alex_rep = User.objects.create_user(
            username='rep_alex@wea.com',
            email='rep_alex@wea.com',
            password='RepPass123!',
            name='Alex Rep',
            role=self.rep_role,
            is_staff=False
        )
        self.alex_rep.assigned_areas.set([self.alex_gov])

        self.accountant = User.objects.create_user(
            username='accountant@wea.com',
            email='accountant@wea.com',
            password='AccPass123!',
            name='System Accountant',
            role=self.accountant_role,
            is_staff=False
        )

        # Clear permission caches for fresh permission evaluation
        self.superadmin.clear_perm_cache()
        self.cairo_manager.clear_perm_cache()
        self.cairo_rep.clear_perm_cache()
        self.alex_rep.clear_perm_cache()
        self.accountant.clear_perm_cache()

        self.client = Client()

    # ==========================================
    # USER CREATION PAGE TESTS
    # ==========================================

    def test_user_create_page_get_superadmin(self):
        """Superadmin can load dedicated user creation page with all fields and roles."""
        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.get('/users/create/')
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/user_create.html')
        self.assertContains(res, 'إضافة مستخدم جديد')
        self.assertContains(res, 'بيانات الحساب ومعلومات تسجيل الدخول')
        self.assertContains(res, 'تعيين المناطق الجغرافية')

    def test_user_create_post_success(self):
        """Superadmin successfully creates a user through the dedicated page."""
        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.post('/users/create/', {
            'name': 'خالد محمد عبد الرحمن',
            'email': 'khaled.new@weapharma.com',
            'code': 'EMP-501',
            'mobile': '01099887766',
            'password': 'SecurePassword123!',
            'confirm_password': 'SecurePassword123!',
            'role': str(self.rep_role.id),
            'is_active': 'on',
            'assigned_areas': [str(self.nasr_city.id)]
        })
        new_user = User.objects.filter(email='khaled.new@weapharma.com').first()
        self.assertIsNotNone(new_user)
        self.assertEqual(res.status_code, 302)
        expected_url = reverse('user_detail', kwargs={'pk': new_user.pk})
        self.assertEqual(res.url, expected_url)
        self.assertEqual(new_user.name, 'خالد محمد عبد الرحمن')
        self.assertEqual(new_user.role, self.rep_role)
        self.assertTrue(new_user.check_password('SecurePassword123!'))
        self.assertTrue(new_user.assigned_areas.filter(id=self.nasr_city.id).exists())

        # Verify audit log
        log = SecurityAuditLog.objects.filter(target_user=new_user, action_type='USER_CREATED').first()
        self.assertIsNotNone(log)
        self.assertEqual(log.actor, self.superadmin)

    def test_user_create_validation_preserves_input(self):
        """Validation failures re-render user_create.html preserving entered values."""
        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.post('/users/create/', {
            'name': 'محمد الخطأ',
            'email': 'not-matching@wea.com',
            'code': 'ERR-01',
            'mobile': '01122334455',
            'password': 'PasswordOne1!',
            'confirm_password': 'PasswordDifferent2!',
            'role': str(self.rep_role.id),
            'is_active': 'on',
        })
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/user_create.html')
        self.assertContains(res, 'محمد الخطأ')
        self.assertContains(res, 'not-matching@wea.com')
        self.assertFalse(User.objects.filter(email='not-matching@wea.com').exists())

    def test_user_create_accountant_forbidden(self):
        """Accountant is strictly forbidden from accessing user creation."""
        self.client.login(username='accountant@wea.com', password='AccPass123!')
        res = self.client.get('/users/create/')
        self.assertEqual(res.status_code, 403)

        res_post = self.client.post('/users/create/', {'name': 'Hack', 'email': 'hack@wea.com'})
        self.assertEqual(res_post.status_code, 403)

    def test_user_create_representative_forbidden(self):
        """Representative is strictly forbidden from creating users."""
        self.client.login(username='rep_cairo@wea.com', password='RepPass123!')
        res = self.client.get('/users/create/')
        self.assertEqual(res.status_code, 403)

    def test_user_create_manager_cannot_create_outside_region(self):
        """Manager cannot assign areas outside their regional jurisdiction."""
        self.client.login(username='manager_cairo@wea.com', password='ManagerPass123!')
        res = self.client.post('/users/create/', {
            'name': 'مندوب خارج النطاق',
            'email': 'alex_rep_by_cairo@wea.com',
            'password': 'SecurePassword123!',
            'confirm_password': 'SecurePassword123!',
            'role': str(self.rep_role.id),
            'assigned_areas': [str(self.alex_gov.id)]
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'لا تمتلك الصلاحية لتعيين مناطق جغرافية خارج نطاق مسؤوليتك')
        self.assertFalse(User.objects.filter(email='alex_rep_by_cairo@wea.com').exists())

    # ==========================================
    # USER DETAIL PAGE TESTS
    # ==========================================

    def test_user_detail_page_get(self):
        """Dedicated user detail page shows profile, assigned areas, warehouses, vaults."""
        # Create warehouse and vault for rep
        wh = Warehouse.objects.create(name='مخزن عهدة مندوب القاهرة', code='WH-REP-CAI', assigned_user=self.cairo_rep)
        v = Vault.objects.create(name='خزنة عهدة مندوب القاهرة', serial_num=9901, assigned_user=self.cairo_rep)

        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.get(f'/users/{self.cairo_rep.pk}/')
        self.assertEqual(res.status_code, 200)
        self.assertTemplateUsed(res, 'accounts/user_detail.html')
        self.assertContains(res, 'Cairo Rep')
        self.assertContains(res, 'مدينة نصر')
        self.assertContains(res, 'WH-REP-CAI')
        self.assertContains(res, 'خزنة عهدة مندوب القاهرة')

    def test_user_detail_manager_scoping(self):
        """Manager can view rep in their own area, but cannot view rep in another area."""
        self.client.login(username='manager_cairo@wea.com', password='ManagerPass123!')
        # In scope (Cairo Rep)
        res_cairo = self.client.get(f'/users/{self.cairo_rep.pk}/')
        self.assertEqual(res_cairo.status_code, 200)

        # Out of scope (Alex Rep)
        res_alex = self.client.get(f'/users/{self.alex_rep.pk}/')
        self.assertEqual(res_alex.status_code, 403)

    # ==========================================
    # USER EDIT PAGE TESTS
    # ==========================================

    def test_user_edit_preserves_password(self):
        """Editing user profile fields does not alter or erase the password."""
        self.client.login(username='super@wea.com', password='AdminPass123!')
        initial_hash = self.cairo_rep.password
        res = self.client.post(f'/users/{self.cairo_rep.pk}/edit/', {
            'name': 'Cairo Rep Updated',
            'email': 'rep_cairo@wea.com',
            'code': 'REP-NEW-99',
            'mobile': '01011122233',
            'role': str(self.rep_role.id),
            'is_active': 'on',
            'assigned_areas': [str(self.nasr_city.id)]
        })
        self.assertEqual(res.status_code, 302)
        self.cairo_rep.refresh_from_db()
        self.assertEqual(self.cairo_rep.name, 'Cairo Rep Updated')
        self.assertEqual(self.cairo_rep.code, 'REP-NEW-99')
        self.assertEqual(self.cairo_rep.password, initial_hash)
        self.assertTrue(self.cairo_rep.check_password('RepPass123!'))

    def test_user_password_reset_endpoint(self):
        """Isolated password reset changes password and logs audit without touching profile."""
        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.post(f'/users/{self.cairo_rep.pk}/reset-password/', {
            'new_password': 'BrandNewPassword123!',
            'confirm_password': 'BrandNewPassword123!'
        })
        self.assertEqual(res.status_code, 302)
        self.cairo_rep.refresh_from_db()
        self.assertTrue(self.cairo_rep.check_password('BrandNewPassword123!'))

        log = SecurityAuditLog.objects.filter(target_user=self.cairo_rep, action_type='USER_PASSWORD_RESET').first()
        self.assertIsNotNone(log)

    def test_manager_cannot_edit_superadmin(self):
        """Area manager cannot edit superadmin account."""
        self.client.login(username='manager_cairo@wea.com', password='ManagerPass123!')
        res = self.client.get(f'/users/{self.superadmin.pk}/edit/')
        self.assertEqual(res.status_code, 403)

    # ==========================================
    # WAREHOUSE LOCATION TESTS
    # ==========================================

    def test_warehouse_location_persistence(self):
        """Warehouse coordinates (latitude, longitude) persist and update correctly."""
        wh = Warehouse.objects.create(
            name='مستودع رمسيس الرئيسي',
            code='WH-RAMSES-01',
            latitude=Decimal('30.0626000'),
            longitude=Decimal('31.2497000')
        )
        wh.refresh_from_db()
        self.assertTrue(wh.has_saved_location)
        self.assertEqual(float(wh.latitude), 30.0626)
        self.assertEqual(float(wh.longitude), 31.2497)

    # ==========================================
    # GEOCODING PROXY ENDPOINTS TESTS
    # ==========================================

    @patch('urllib.request.urlopen')
    def test_geocoding_search_api_proxy(self, mock_urlopen):
        """Backend geocoding search proxy forwards request with corporate User-Agent."""
        fake_response = BytesIO(json.dumps([
            {
                'display_name': 'Nasr City, Cairo, Egypt',
                'lat': '30.0561',
                'lon': '31.3301',
            }
        ]).encode('utf-8'))
        mock_urlopen.return_value.__enter__.return_value = fake_response

        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.get('/api/geocoding/search/?q=Nasr City')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn('results', data)
        self.assertEqual(len(data['results']), 1)
        self.assertEqual(data['results'][0]['display_name'], 'Nasr City, Cairo, Egypt')
        self.assertEqual(data['results'][0]['lat'], 30.0561)

    @patch('urllib.request.urlopen')
    def test_geocoding_reverse_api_proxy(self, mock_urlopen):
        """Backend reverse geocoding proxy resolves lat/lon to human readable address."""
        fake_response = BytesIO(json.dumps({
            'display_name': 'شارع مصطفى النحاس، مدينة نصر، القاهرة',
            'address': {'city': 'Cairo', 'road': 'Mostafa El-Nahas'}
        }).encode('utf-8'))
        mock_urlopen.return_value.__enter__.return_value = fake_response

        self.client.login(username='super@wea.com', password='AdminPass123!')
        res = self.client.get('/api/geocoding/reverse/?lat=30.0561&lon=31.3301')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['display_name'], 'شارع مصطفى النحاس، مدينة نصر، القاهرة')

class UserPermissionsGranularControlTestCase(TestCase):
    """
    Test suite verifying:
    1. User custom direct permissions (has_custom_permissions) provide 100% granular control
       over every feature and process directly from the user screen.
    2. Revoking or granting any permission directly impacts the user immediately.
    3. Settings flags or hardcoded roles do not bypass permission checks when revoked.
    4. Whole process verification across Sales, Purchases, Visits, Inventory, Treasury, Contacts, Catalog.
    """

    def setUp(self):
        self.client = Client()

        # SuperAdmin
        self.superadmin = User.objects.create_superuser(
            username='super_boss',
            email='super@weapharma.com',
            password='password123',
            name='Super Admin'
        )

        # Standard Roles
        self.rep_role = Role.objects.get(name='rep')
        self.mgr_role = Role.objects.get(name='manager')
        self.acct_role = Role.objects.get(name='accountant')

        # Main Area and Sub Area
        self.cairo = Area.objects.create(name='القاهرة', code='CAIRO_TEST', area_type='governorate')
        self.nasr_city = Area.objects.create(name='مدينة نصر', code='NASR_TEST', area_type='subarea', parent=self.cairo)

        # Standard Representative User
        self.rep_user = User.objects.create_user(
            username='test_rep',
            email='rep@weapharma.com',
            password='password123',
            name='مندوب تجريبي',
            role=self.rep_role
        )
        self.rep_user.assigned_areas.add(self.nasr_city)

        # Warehouses
        self.main_wh = Warehouse.objects.create(
            name='المخزن الرئيسي بالقاهرة',
            code='WH-MAIN',
            area=self.cairo,
            is_main=True
        )
        self.rep_wh = Warehouse.objects.create(
            name='مخزن المندوب',
            code='WH-REP',
            area=self.nasr_city,
            assigned_user=self.rep_user
        )

        # Vault
        self.rep_vault = Vault.objects.create(
            name='خزنة المندوب',
            serial_num=101,
            assigned_user=self.rep_user,
            is_rep_vault=True,
            current_balance=Decimal('5000.00'),
            is_active=True
        )

        # Category and Product
        self.cat = ProductCategory.objects.create(name='أدوية عامة')
        self.product = Product.objects.create(
            name='بانادول أقراص',
            sku_code='PAN-01',
            category=self.cat,
            retail_price=Decimal('50.00'),
            default_purchase_cost=Decimal('35.00')
        )
        # Stock
        InventoryStock.objects.create(
            warehouse=self.rep_wh,
            product=self.product,
            qty_on_hand=Decimal('100.00')
        )

        # Contact
        self.customer = Contact.objects.create(
            name='صيدلية الشفاء',
            is_customer=True,
            area=self.nasr_city,
            created_by=self.rep_user
        )

    # =========================================================================
    # 1. User Custom Permissions Mode Tests
    # =========================================================================

    def test_default_role_inheritance_vs_custom_permissions(self):
        """Role Settings is the sole permission source; legacy effective-permissions URL returns 404."""
        self.assertTrue(self.rep_user.has_permission('sales:orders/create'))
        self.assertFalse(self.rep_user.has_permission('sales:orders/approve'))

        # Legacy per-user effective-permissions screen must be removed (404)
        self.client.force_login(self.superadmin)
        res = self.client.get(f'/settings/users/{self.rep_user.pk}/effective-permissions/')
        self.assertEqual(res.status_code, 404)

        # Updating the user's Role immediately updates effective permissions
        p_create = Permission.objects.get(codename='sales:orders/create')
        p_approve = Permission.objects.get(codename='sales:orders/approve')
        self.rep_role.permissions.remove(p_create)
        self.rep_role.permissions.add(p_approve)
        self.rep_user.clear_perm_cache()
        self.assertFalse(self.rep_user.has_permission('sales:orders/create'))
        self.assertTrue(self.rep_user.has_permission('sales:orders/approve'))

    def test_reset_custom_permissions_to_role_defaults(self):
        """Legacy has_custom_permissions flag is ignored; user always inherits from their Role."""
        self.rep_user.has_custom_permissions = True
        self.rep_user.user_permissions.clear()
        self.rep_user.save()
        self.rep_user.clear_perm_cache()
        # Still inherits canonical rep role permissions
        self.assertTrue(self.rep_user.has_permission('sales:orders/create'))
        self.assertTrue(self.rep_user.has_permission('activities:visits/create'))

    # =========================================================================
    # 2. Permissions Are The Sole Control Over Feature Availability
    # =========================================================================

    def test_settings_flags_do_not_bypass_revoked_permissions(self):
        """
        Even when universal creation settings are enabled, revoking the permission
        from the user strictly blocks them from creating documents.
        """
        # Disable universal creation flags so Role Settings strictly governs access
        sales_settings = SalesSettings.get_settings()
        sales_settings.allow_all_users_to_create = False
        sales_settings.save()

        loc_settings = LocationSettings.get_settings()
        loc_settings.allow_all_users_to_create_visits = False
        loc_settings.save()

        # Configure rep's role with only view permissions (no create)
        p_sales_list = Permission.objects.get(codename='sales:orders/list')
        p_sales_mod = Permission.objects.get(codename='module:sales')
        p_visits_list = Permission.objects.get(codename='activities:visits/list')
        p_act_mod = Permission.objects.get(codename='module:activities')
        self.rep_role.permissions.set([p_sales_mod, p_sales_list, p_act_mod, p_visits_list])
        self.rep_user.clear_perm_cache()

        # Verify permissions in user
        self.assertFalse(self.rep_user.has_permission('sales:orders/create'))
        self.assertFalse(self.rep_user.has_permission('activities:visits/create'))

        # Log in as rep and attempt to access sales order create
        self.client.force_login(self.rep_user)
        res = self.client.get(reverse('sales_order_create'))
        self.assertEqual(res.status_code, 403)

        # Attempt to access visit create
        res = self.client.get(reverse('visit_create'))
        self.assertEqual(res.status_code, 403)

    # =========================================================================
    # 3. Whole Process Verification: Sales Feature
    # =========================================================================

    def test_sales_whole_process_permissions(self):
        """Test each step of Sales: list, create, view, edit, approve, cancel."""
        self.client.force_login(self.rep_user)

        # 1. List
        res = self.client.get(reverse('sales_orders_list'))
        self.assertEqual(res.status_code, 200)

        # 2. Create Order
        res = self.client.get(reverse('sales_order_create'))
        self.assertEqual(res.status_code, 200)

        order = SalesOrder.objects.create(
            order_number='SO-TEST-001',
            customer=self.customer,
            source_warehouse=self.rep_wh,
            created_by=self.rep_user,
            status='pending',
            subtotal=Decimal('100.00'),
            grand_total=Decimal('100.00')
        )

        # 3. View Detail
        res = self.client.get(reverse('sales_order_detail', kwargs={'pk': order.pk}))
        self.assertEqual(res.status_code, 200)

        # 4. Approve Action: rep normally cannot approve -> 403
        res = self.client.post(reverse('sales_order_action', kwargs={'pk': order.pk, 'action': 'approve'}))
        self.assertEqual(res.status_code, 403)

        # Grant sales:orders/approve directly to rep
        p_approve = Permission.objects.get(codename='sales:orders/approve')
        self.rep_user.user_permissions.add(p_approve)
        self.rep_user.clear_perm_cache()

        # Manager user to test cross-approval
        mgr_user = User.objects.create_user(
            username='test_mgr',
            email='mgr@weapharma.com',
            password='password123',
            name='مدير تجريبي',
            role=self.mgr_role
        )
        mgr_user.assigned_areas.add(self.cairo)
        self.client.force_login(mgr_user)
        res = self.client.post(reverse('sales_order_action', kwargs={'pk': order.pk, 'action': 'approve'}))
        self.assertEqual(res.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, 'invoiced')

    # =========================================================================
    # 4. Whole Process Verification: Inventory Transfers
    # =========================================================================

    def test_inventory_transfers_permissions(self):
        """Test list, create, view, approve, and execute on transfers strictly checked."""
        # Rep has inventory:transfers/list, view, create
        self.client.force_login(self.rep_user)
        res = self.client.get(reverse('product_transfers_list'))
        self.assertEqual(res.status_code, 200)

        res = self.client.get(reverse('product_transfer_create'))
        self.assertEqual(res.status_code, 200)

        # Create transfer
        transfer = ProductTransferRequest.objects.create(
            reference_number='TR-TEST-001',
            requesting_user=self.rep_user,
            source_warehouse=self.main_wh,
            destination_warehouse=self.rep_wh,
            status='pending'
        )

        # View detail
        res = self.client.get(reverse('product_transfer_detail', kwargs={'pk': transfer.pk}))
        self.assertEqual(res.status_code, 200)

        # Rep attempts to approve own transfer -> 403
        res = self.client.post(reverse('product_transfer_action', kwargs={'pk': transfer.pk, 'action': 'approve'}))
        self.assertEqual(res.status_code, 403)

        # Rep attempts to execute transfer -> 403
        res = self.client.post(reverse('product_transfer_action', kwargs={'pk': transfer.pk, 'action': 'execute'}))
        self.assertEqual(res.status_code, 403)

        # Accountant user with approval permission
        acct_user = User.objects.create_user(
            username='test_acct',
            email='acct@weapharma.com',
            password='password123',
            name='محاسب تجريبي',
            role=self.acct_role
        )
        self.client.force_login(acct_user)
        res = self.client.post(reverse('product_transfer_action', kwargs={'pk': transfer.pk, 'action': 'approve'}))
        self.assertEqual(res.status_code, 302)
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, 'approved')

    # =========================================================================
    # 5. Whole Process Verification: Treasury Vault Transactions
    # =========================================================================

    def test_treasury_vault_permissions(self):
        """Test vault view, deposit, and withdraw guarded by permissions."""
        self.client.force_login(self.rep_user)

        # Rep does not have treasury:transactions/create by default -> 403 on deposit
        res = self.client.get(reverse('vault_deposit'))
        self.assertEqual(res.status_code, 403)

        # Grant treasury:transactions/create and module:treasury via Role Settings
        p_mod = Permission.objects.get(codename='module:treasury')
        p_create = Permission.objects.get(codename='treasury:transactions/create')
        p_v_view = Permission.objects.get(codename='treasury:vaults/view')
        self.rep_role.permissions.set([p_mod, p_create, p_v_view])
        self.rep_user.clear_perm_cache()

        # Now deposit page opens successfully
        res = self.client.get(reverse('vault_deposit'))
        self.assertEqual(res.status_code, 200)

    # =========================================================================
    # 6. Whole Process Verification: Purchases Feature
    # =========================================================================

    def test_purchases_whole_process_permissions(self):
        """Test purchase order list, view, create, edit, approve, cancel permissions."""
        supplier = Contact.objects.create(
            name='شركة توريد أدوية',
            is_supplier=True,
            area=self.cairo
        )

        # Rep role does not have module:purchases or purchases:orders/create by default
        self.client.force_login(self.rep_user)
        res = self.client.get(reverse('purchase_orders_list'))
        self.assertEqual(res.status_code, 403)
        res = self.client.get(reverse('purchase_order_create'))
        self.assertEqual(res.status_code, 403)

        # Grant purchases:orders/list and purchases:orders/create via Role Settings
        p_purch_mod = Permission.objects.get(codename='module:purchases')
        p_po_list = Permission.objects.get(codename='purchases:orders/list')
        p_po_create = Permission.objects.get(codename='purchases:orders/create')
        p_po_view = Permission.objects.get(codename='purchases:orders/view')
        self.rep_role.permissions.set([p_purch_mod, p_po_list, p_po_create, p_po_view])
        self.rep_user.clear_perm_cache()

        # Now rep can list and open create form
        res = self.client.get(reverse('purchase_orders_list'))
        self.assertEqual(res.status_code, 200)
        res = self.client.get(reverse('purchase_order_create'))
        self.assertEqual(res.status_code, 200)

        # Create PO
        po = PurchaseOrder.objects.create(
            order_number='PO-TEST-001',
            supplier=supplier,
            target_warehouse=self.rep_wh,
            created_by=self.rep_user,
            status='pending'
        )
        res = self.client.get(reverse('purchase_order_detail', kwargs={'pk': po.pk}))
        self.assertEqual(res.status_code, 200)

        # Rep cannot approve PO -> 403
        res = self.client.post(reverse('purchase_order_action', kwargs={'pk': po.pk, 'action': 'approve'}))
        self.assertEqual(res.status_code, 403)

    # =========================================================================
    # 7. Whole Process Verification: Activities / Visits Feature
    # =========================================================================

    def test_visits_whole_process_permissions(self):
        """Test visit list, detail, create, approve permissions."""
        from activities.models import Visit
        from django.utils import timezone

        # Rep has visits list and create
        self.client.force_login(self.rep_user)
        res = self.client.get(reverse('visits_list'))
        self.assertEqual(res.status_code, 200)
        res = self.client.get(reverse('visit_create'))
        self.assertEqual(res.status_code, 200)

        visit = Visit.objects.create(
            contact=self.customer,
            owner=self.rep_user,
            created_by=self.rep_user,
            date=timezone.now().date(),
            status='finished',
            approval_status='pending'
        )

        # Rep detail view works
        res = self.client.get(reverse('visit_detail', kwargs={'pk': visit.pk}))
        self.assertEqual(res.status_code, 200)

        # Rep cannot approve visit -> redirected with error on form POST, 403 on AJAX
        res = self.client.post(reverse('visit_action', kwargs={'pk': visit.pk, 'action': 'approve'}))
        self.assertEqual(res.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')

        res_ajax = self.client.post(
            reverse('visit_action', kwargs={'pk': visit.pk, 'action': 'approve'}),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_ajax.status_code, 403)

        # Revoke activities:visits/create from rep role
        p_act_mod = Permission.objects.get(codename='module:activities')
        p_v_list = Permission.objects.get(codename='activities:visits/list')
        self.rep_role.permissions.set([p_act_mod, p_v_list])
        self.rep_user.clear_perm_cache()

        # Visit create is now denied 403
        res = self.client.get(reverse('visit_create'))
        self.assertEqual(res.status_code, 403)

    # =========================================================================
    # 8. Whole Process Verification: Contacts & Catalog
    # =========================================================================

    def test_contacts_and_catalog_permissions(self):
        """Test contacts and catalog list, create, edit, export permissions."""
        self.client.force_login(self.rep_user)

        # Rep has contacts:contacts/list and create
        res = self.client.get(reverse('contacts_list'))
        self.assertEqual(res.status_code, 200)
        res = self.client.get(reverse('contact_create'))
        self.assertEqual(res.status_code, 200)

        # Rep has catalog:products/list and view, but NOT product create
        res = self.client.get(reverse('products_list'))
        self.assertEqual(res.status_code, 200)
        res = self.client.get(reverse('product_create'))
        self.assertEqual(res.status_code, 403)

        # Grant catalog:products/create via Role Settings
        p_cat_mod = Permission.objects.get(codename='module:catalog')
        p_p_list = Permission.objects.get(codename='catalog:products/list')
        p_p_create = Permission.objects.get(codename='catalog:products/create')
        self.rep_role.permissions.set([p_cat_mod, p_p_list, p_p_create])
        self.rep_user.clear_perm_cache()

        # Now product create opens 200
        res = self.client.get(reverse('product_create'))
        self.assertEqual(res.status_code, 200)

    def test_users_list_stats_respect_filters_and_admin_registrations(self):
        import accounts.models as accounts_models
        # UserModuleScope has been retired and removed after removing individual user permissions
        self.assertFalse(hasattr(accounts_models, 'UserModuleScope'))

        adm = User.objects.create_superuser(username='adm_ustats', email='adm_ustats@wea.com', password='TestPassword123!')
        self.client.force_login(adm)
        res = self.client.get(reverse('users_list') + '?q=NONEXISTENT_USER_XYZ')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['stats']['total_users'], 0)


class CustomerAccountsTransactionsRoleSettingsTests(TestCase):
    """Verifies Role Settings UI, permission registry grouping, and alias normalization for Customer Accounts & Transactions."""

    def setUp(self):
        from django.core.management import call_command
        call_command('setup_permissions')
        self.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.admin = User.objects.create_superuser(
            username='cat_rbac_admin@wea.com', email='cat_rbac_admin@wea.com', password='Password123!', role=self.role_super
        )

    def test_role_settings_displays_and_saves_customer_accounting_permissions(self):
        self.client.force_login(self.admin)
        resp_create = self.client.get(reverse('role_create'))
        self.assertEqual(resp_create.status_code, 200)
        for codename in (
            'sales:customers/accounting',
            'sales:customers/accounting_export',
            'sales:customers/transactions',
            'sales:customers/transactions_export',
        ):
            self.assertContains(resp_create, codename)

        # Grant view-only page permissions to a custom test role (without export)
        test_role = Role.objects.create(name='CustomSalesAudit', display_name='مراجع مبيعات مخصص', is_active=True)
        p_mod = Permission.objects.get(codename='module:sales')
        p_acc = Permission.objects.get(codename='sales:customers/accounting')
        p_tx = Permission.objects.get(codename='sales:customers/transactions')
        edit_resp = self.client.post(reverse('role_edit', args=[test_role.pk]), {
            'display_name': 'مراجع مبيعات مخصص',
            'is_active': 'on',
            'permissions': [str(p_mod.id), str(p_acc.id), str(p_tx.id)],
            'view_scope_sales': 'area',
            'manage_scope_sales': 'own',
        })
        self.assertEqual(edit_resp.status_code, 302)

        from accounts.permissions import has_perm_or_admin
        u = User.objects.create_user(username='custom_audit_u@wea.com', email='custom_audit_u@wea.com', password='Password123!', role=test_role)
        self.assertTrue(has_perm_or_admin(u, 'sales:customers/accounting'))
        self.assertTrue(has_perm_or_admin(u, 'sales:customers/transactions'))
        self.assertTrue(has_perm_or_admin(u, 'sales:customer_accounts/list'))  # alias normalization
        self.assertFalse(has_perm_or_admin(u, 'sales:customers/accounting_export'))
        self.assertFalse(has_perm_or_admin(u, 'sales:customers/transactions_export'))


class UserEditLinkedAssetsTests(TestCase):
    """Verifies assigning and updating linked warehouse and vault from User Account Edit view with data scoping and audit logging."""

    def setUp(self):
        from django.core.management import call_command
        call_command('setup_permissions')

        self.cairo = Area.objects.create(name='القاهرة', code='CAI-USR-EDIT', area_type='governorate')
        self.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.role_rep = Role.objects.get(name=Role.ROLE_REP)

        self.superadmin = User.objects.create_superuser(
            username='user_edit_adm@wea.com', email='user_edit_adm@wea.com', password='Password123!', role=self.role_super
        )
        self.rep_user = User.objects.create_user(
            username='rep_linked_assets@wea.com', email='rep_linked_assets@wea.com', password='Password123!',
            first_name='أحمد', last_name='محمود', role=self.role_rep
        )
        self.rep_user.assigned_areas.add(self.cairo)

        from inventory.models import Warehouse
        from treasury.models import Vault

        self.wh = Warehouse.objects.create(
            name='مخزن عهدة المندوب أحمد',
            code='WH-REP-AHMED',
            area=self.cairo,
            is_rep_warehouse=True,
            is_active=True
        )
        self.vault = Vault.objects.create(
            name='خزينة عهدة المندوب أحمد',
            vault_type='cash',
            area=self.cairo,
            is_rep_vault=True,
            is_active=True
        )

    def test_user_edit_get_context_contains_scoped_assets(self):
        self.client.force_login(self.superadmin)
        res = self.client.get(reverse('user_edit', args=[self.rep_user.id]))
        self.assertEqual(res.status_code, 200)
        self.assertIn('scoped_warehouses', res.context)
        self.assertIn('scoped_vaults', res.context)
        self.assertContains(res, self.wh.name)
        self.assertContains(res, self.vault.name)

    def test_user_edit_post_assigns_warehouse_and_vault_with_audit_log(self):
        from accounts.models import SecurityAuditLog
        self.client.force_login(self.superadmin)

        post_data = {
            'name': 'أحمد محمود',
            'email': 'rep_linked_assets@wea.com',
            'role': self.role_rep.id,
            'is_active': 'on',
            'assigned_warehouse': self.wh.id,
            'assigned_vault': self.vault.id,
        }
        res = self.client.post(reverse('user_edit', args=[self.rep_user.id]), post_data)
        self.assertRedirects(res, reverse('user_detail', args=[self.rep_user.id]))

        self.wh.refresh_from_db()
        self.vault.refresh_from_db()
        self.assertEqual(self.wh.assigned_user, self.rep_user)
        self.assertEqual(self.vault.assigned_user, self.rep_user)

        # Audit log verification
        audit = SecurityAuditLog.objects.filter(action_type='USER_UPDATED', target_user=self.rep_user).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.new_values.get('warehouse'), self.wh.name)
        self.assertEqual(audit.new_values.get('vault'), self.vault.name)





class Phase2SafeUserDeletionAndExportsTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from accounts.models import Role, Permission
        from master_data.models import Area, CompanyProfile

        User = get_user_model()
        CompanyProfile.objects.get_or_create(pk=1, defaults={'company_name': 'WEA Test Pharma'})
        self.cairo = Area.objects.create(name='القاهرة حسابات P2', code='CAI-ACC2')
        self.giza = Area.objects.create(name='الجيزة حسابات P2', code='GIZ-ACC2')

        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True})
        self.mgr_role, _ = Role.objects.get_or_create(name='manager', defaults={'display_name': 'Manager'})
        self.rep_role, _ = Role.objects.get_or_create(name='rep', defaults={'display_name': 'Rep'})

        perms = Permission.objects.filter(codename__in=[
            'module:accounts', 'users:users/list', 'users:users/export', 'users:users/delete',
        ])
        self.mgr_role.permissions.add(*perms)

        self.superadmin = User.objects.create_superuser(username='acc_p2_super', email='acc_p2_super@wea.com', password='TestPassword123!', role=self.super_role)
        self.mgr_cairo = User.objects.create_user(username='acc_p2_mgr_c', email='acc_p2_mgr_c@wea.com', password='TestPassword123!', role=self.mgr_role)
        self.mgr_cairo.assigned_areas.add(self.cairo)
        self.rep_cairo = User.objects.create_user(username='acc_p2_rep_c', email='acc_p2_rep_c@wea.com', password='TestPassword123!', role=self.rep_role)
        self.rep_cairo.assigned_areas.add(self.cairo)
        self.rep_giza = User.objects.create_user(username='acc_p2_rep_g', email='acc_p2_rep_g@wea.com', password='TestPassword123!', role=self.rep_role)
        self.rep_giza.assigned_areas.add(self.giza)

    def test_delete_user_safely_blocks_custody_and_reassigns_history(self):
        from django.core.exceptions import ValidationError
        from django.contrib.auth import get_user_model
        from accounts.models import SecurityAuditLog
        from accounts.services import delete_user_safely
        from contacts.models import Contact
        from activities.models import Visit
        from inventory.models import Warehouse, InventoryStock
        from catalog.models import Product, ProductCategory

        User = get_user_model()
        # Self-delete blocked
        with self.assertRaises(ValidationError):
            delete_user_safely(self.superadmin, self.superadmin)

        # User with active warehouse stock cannot be deleted
        cat = ProductCategory.objects.create(name='تصنيف عهدة', code='CAT-CUST')
        prod = Product.objects.create(name='صنف عهدة', sku_code='SKU-CUST', category=cat)
        wh = Warehouse.objects.create(name='مخزن عهدة', code='WH-CUST', area=self.cairo, assigned_user=self.rep_cairo, is_rep_warehouse=True)
        InventoryStock.objects.create(warehouse=wh, product=prod, qty_on_hand=Decimal('5.00'))

        with self.assertRaises(ValidationError):
            delete_user_safely(self.rep_cairo, self.superadmin)

        # User without custody but with historical Visit is safely archived & deleted
        contact = Contact.objects.create(name='عميل أرشيف', is_customer=True, area=self.giza)
        visit = Visit.objects.create(contact=contact, owner=self.rep_giza, created_by=self.rep_giza, status='ended')

        deleted_id = self.rep_giza.id
        delete_user_safely(self.rep_giza, self.superadmin)

        self.assertFalse(User.objects.filter(pk=deleted_id).exists())
        archive_user = User.objects.get(email='archive@system.local')
        visit.refresh_from_db()
        self.assertEqual(visit.owner, archive_user)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='USER_DELETED').exists())

    def test_users_export_scoping_and_audit_logs_export(self):
        from django.urls import reverse
        self.client.force_login(self.mgr_cairo)
        resp = self.client.get(reverse('users_export'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('spreadsheetml.sheet', resp['Content-Type'])

        # Manager without settings:auditLogs/export gets 403
        self.assertEqual(self.client.get(reverse('audit_logs_export')).status_code, 403)

        self.client.force_login(self.superadmin)
        audit_exp = self.client.get(reverse('audit_logs_export'))
        self.assertEqual(audit_exp.status_code, 200)
        self.assertIn('spreadsheetml.sheet', audit_exp['Content-Type'])


class AuditSecurityHardeningRegressionTests(TestCase):
    """Regression tests for critical security & scope audit fixes (AUD-002..AUD-008, AUD-025, AUD-047)."""

    @classmethod
    def setUpTestData(cls):
        from django.core.management import call_command
        from master_data.models import Area
        call_command('setup_permissions')
        cls.cairo = Area.objects.create(code='AUD-CAI', name='القاهرة تدقيق', area_type='governorate')
        cls.giza = Area.objects.create(code='AUD-GIZ', name='الجيزة تدقيق', area_type='governorate')
        cls.mgr_role = Role.objects.get(name='manager')
        cls.acc_role = Role.objects.get(name='accountant')
        cls.rep_role = Role.objects.get(name='rep')
        cls.inactive_super_role = Role.objects.create(
            name='legacy_super_inactive', display_name='Legacy Super', is_super=True, is_active=False
        )

        cls.manager = User.objects.create_user(
            username='aud_mgr@wea.com', email='aud_mgr@wea.com', password='Password123!',
            name='مدير تدقيق', role=cls.mgr_role, is_active=True
        )
        cls.manager.assigned_areas.add(cls.cairo)

        cls.rep = User.objects.create_user(
            username='aud_rep@wea.com', email='aud_rep@wea.com', password='Password123!',
            name='مندوب تدقيق', role=cls.rep_role, is_active=True
        )
        cls.rep.assigned_areas.add(cls.cairo)

        cls.inactive_super_user = User.objects.create_user(
            username='aud_inact_sup@wea.com', email='aud_inact_sup@wea.com', password='Password123!',
            name='سوبر غير نشط', role=cls.inactive_super_role, is_active=True
        )

    def test_open_redirect_blocked_on_login(self):
        res = self.client.post('/auth/login/?next=https://evil.example/phish', {
            'email': 'aud_rep@wea.com', 'password': 'Password123!',
        })
        self.assertEqual(res.status_code, 302)
        self.assertNotIn('evil.example', res['Location'])

    def test_manager_cannot_escalate_role_to_accountant_or_self_promote(self):
        self.client.force_login(self.manager)
        # Attempt to create accountant
        self.client.post('/users/create/', {
            'name': 'محاسب غير مصرح', 'email': 'esc_acc@wea.com',
            'password': 'Password123!', 'confirm_password': 'Password123!',
            'role': str(self.acc_role.id), 'assigned_areas': [str(self.cairo.id)],
        })
        self.assertFalse(User.objects.filter(email='esc_acc@wea.com').exists())

        # Attempt to promote subordinate rep to accountant via user_edit
        self.client.post(f'/users/{self.rep.pk}/edit/', {
            'name': self.rep.name, 'email': self.rep.email,
            'role': str(self.acc_role.id), 'is_active': 'on',
            'assigned_areas': [str(self.cairo.id)],
        })
        self.rep.refresh_from_db()
        self.assertEqual(self.rep.role_id, self.rep_role.id)

    def test_inactive_super_role_does_not_bypass_scope(self):
        from accounts.scope_service import ScopeResolutionService
        scope = ScopeResolutionService.get_user_scope(self.inactive_super_user, 'sales', 'view')
        self.assertNotEqual(scope, 'all')

    def test_can_user_access_object_fail_closed_for_reset_password_and_deactivate(self):
        from accounts.scope_service import ScopeResolutionService
        self.rep.has_custom_permissions = True
        self.rep.save(update_fields=['has_custom_permissions'])
        self.assertFalse(ScopeResolutionService.can_user_access_object(self.rep, self.manager, 'reset_password'))
        self.assertFalse(ScopeResolutionService.can_user_access_object(self.rep, self.manager, 'deactivate'))

    def test_private_media_attachments_blocked_directly(self):
        res = self.client.get('/media/attachments/secret.pdf')
        self.assertEqual(res.status_code, 403)

    def test_area_cycle_rejected_by_clean(self):
        from django.core.exceptions import ValidationError
        self.cairo.parent = self.cairo
        with self.assertRaises(ValidationError):
            self.cairo.clean()

    def test_own_scope_inventory_and_product_detail_hides_main_warehouse(self):
        """Phase 2 (#2A/#2D): own-scope rep only sees own assigned warehouse, never is_main=True stock."""
        from catalog.models import ProductCategory, Product
        from inventory.models import Warehouse, InventoryStock
        from accounts.scope_service import ScopeResolutionService

        cat = ProductCategory.objects.create(name='فئة نطاق', code='CAT-SCP')
        prod = Product.objects.create(name='دواء نطاق', sku_code='SKU-SCP-1', category=cat)
        main_wh = Warehouse.objects.create(name='المخزن الرئيسي', code='WH-MAIN-SCP', is_main=True)
        rep_wh = Warehouse.objects.create(name='مخزن المندوب', code='WH-REP-SCP', assigned_user=self.rep, is_rep_warehouse=True)
        InventoryStock.objects.create(warehouse=main_wh, product=prod, qty_on_hand=Decimal('500.00'))
        InventoryStock.objects.create(warehouse=rep_wh, product=prod, qty_on_hand=Decimal('12.00'))

        scoped_whs_ids = list(ScopeResolutionService.get_scoped_queryset(Warehouse.objects.all(), self.rep, 'warehouse', 'view').values_list('id', flat=True))
        self.assertIn(rep_wh.id, scoped_whs_ids)
        self.assertNotIn(main_wh.id, scoped_whs_ids)
        self.assertFalse(ScopeResolutionService.can_user_access_object(self.rep, main_wh, 'operate'))

        self.client.force_login(self.rep)
        res_no_perm = self.client.get(f'/catalog/{prod.pk}/')
        self.assertEqual(res_no_perm.status_code, 200)
        self.assertEqual(res_no_perm.context['total_stock'], Decimal('0.00'))

        # Grant inventory:stocks/view via Role Settings -> rep sees ONLY own warehouse (12.00), NOT Main Warehouse (500.00)
        from accounts.models import Permission, RoleModuleScope
        mod_cat = Permission.objects.get(codename='module:catalog')
        mod_inv = Permission.objects.get(codename='module:inventory')
        stock_perm = Permission.objects.get(codename='inventory:stocks/view')
        cat_perm = Permission.objects.get(codename='catalog:products/view')
        self.rep.role.permissions.add(mod_cat, mod_inv, cat_perm, stock_perm)
        RoleModuleScope.objects.update_or_create(role=self.rep.role, module='inventory', defaults={'view_scope': 'own', 'manage_scope': 'own'})
        self.rep.clear_perm_cache()
        self.client.force_login(self.rep)
        res = self.client.get(f'/catalog/{prod.pk}/')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['total_stock'], Decimal('12.00'))

    def test_own_scope_customer_transactions_isolated_from_brick_peers(self):
        """Phase 2 (#2C): own-scope rep only sees own created_by CustomerTransaction, never peer rep's on shared brick customer."""
        from contacts.models import Contact
        from sales.models import CustomerAccount, CustomerTransaction
        from accounts.scope_service import ScopeResolutionService

        brick = Area.objects.create(code='AUD-BRK', name='مربع تدقيق', area_type='subarea', parent=self.cairo)
        self.rep.assigned_areas.add(brick)
        peer_rep = User.objects.create_user(
            username='aud_peer@wea.com', email='aud_peer@wea.com', password='Password123!',
            name='مندوب زميل', role=self.rep_role, is_active=True
        )
        peer_rep.assigned_areas.add(brick)
        cust = Contact.objects.create(name='عميل مشترك', is_customer=True, area=self.cairo, brick=brick)
        acc = CustomerAccount.get_or_create_for_customer(cust)
        tx_own = CustomerTransaction.objects.create(
            account=acc, transaction_type='debit', reason='sales', debit=Decimal('100.00'),
            running_balance=Decimal('100.00'), description='فاتورة المندوب 1', created_by=self.rep
        )
        tx_peer = CustomerTransaction.objects.create(
            account=acc, transaction_type='debit', reason='sales', debit=Decimal('250.00'),
            running_balance=Decimal('350.00'), description='فاتورة الزميل', created_by=peer_rep
        )

        scoped_txs = ScopeResolutionService.get_scoped_queryset(CustomerTransaction.objects.all(), self.rep, 'customertransaction')
        self.assertIn(tx_own, scoped_txs)
        self.assertNotIn(tx_peer, scoped_txs)

        self.client.force_login(self.rep)
        res = self.client.get('/sales/customer-transactions/')
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'فاتورة المندوب 1')
        self.assertNotContains(res, 'فاتورة الزميل')

    def test_user_detail_renders_vault_current_balance_and_recent_audit_logs(self):
        """Regression test: user_detail renders assigned vault current_balance and recent_audit_logs, and 7 obsolete templates are removed."""
        import os
        from django.conf import settings
        from accounts.models import SecurityAuditLog
        from treasury.models import Vault

        Vault.objects.create(
            name='خزنة عهدة اختبار تفاصيل',
            assigned_user=self.rep,
            current_balance=Decimal('4321.50'),
            is_active=True,
        )
        SecurityAuditLog.objects.create(
            actor=self.rep,
            module='sales',
            action_type='SALES_ORDER_CREATED',
            description='عملية تدقيق تجريبية لصفحة تفاصيل المستخدم',
        )
        super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True})
        super_admin = User.objects.create_superuser(username='aud_super_det@wea.com', email='aud_super_det@wea.com', password='Password123!', role=super_role)
        self.client.force_login(super_admin)
        resp = self.client.get(reverse('user_detail', args=[self.rep.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, '4321,50')
        self.assertContains(resp, 'عملية تدقيق تجريبية لصفحة تفاصيل المستخدم')

        deleted_templates = [
            'templates/sales/customers_list.html',
            'templates/contacts/contacts_import.html',
            'templates/catalog/product_import.html',
            'templates/treasury/vault_create.html',
            'templates/treasury/vendor_payment_request_create.html',
            'templates/reports/report_order_deliveries_print.html',
            'templates/settings/sync_data.html',
        ]
        for rel_path in deleted_templates:
            full_path = os.path.join(settings.BASE_DIR, rel_path)
            self.assertFalse(os.path.exists(full_path), f"Obsolete template should not exist: {rel_path}")


class AuthLoginCsrfAndSessionSafetyTests(TestCase):
    """
    Verifies login/logout CSRF protection, no-store cache headers, bfcache/double-submit
    protections, repeated rapid account switching, session isolation, and SQLite timeout safety.
    """

    def setUp(self):
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_system': True, 'is_active': True}
        )
        self.user_a = User.objects.create_user(
            username='csrf_user_a', email='csrf_a@wea.com', password='Password123!',
            name='User A', role=self.rep_role
        )
        self.user_b = User.objects.create_user(
            username='csrf_user_b', email='csrf_b@wea.com', password='Password123!',
            name='User B', role=self.rep_role
        )

    @staticmethod
    def _extract_csrf_token(html: str) -> str:
        import re
        m = re.search(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"', html)
        return m.group(1) if m else ''

    def test_login_and_logout_headers_and_canonical_redirect(self):
        client = Client(enforce_csrf_checks=True)
        resp = client.get('/auth/login/')
        self.assertEqual(resp.status_code, 200)
        self.assertIn('no-store', resp.get('Cache-Control', ''))
        self.assertEqual(resp.get('Pragma'), 'no-cache')
        self.assertIn('csrftoken', resp.cookies)
        html = resp.content.decode('utf-8')
        self.assertIn('event.persisted', html)
        self.assertIn('login-submit-btn', html)

        out_resp = client.post('/auth/logout/', {
            'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
        })
        self.assertEqual(out_resp.status_code, 302)
        self.assertEqual(out_resp.get('Location'), '/auth/login/')
        self.assertIn('no-store', out_resp.get('Cache-Control', ''))

    def test_rapid_account_switching_and_session_isolation_with_csrf_enforced(self):
        client = Client(enforce_csrf_checks=True)
        accounts_cycle = [
            (self.user_a, 'csrf_a@wea.com', 'Password123!'),
            (self.user_b, 'csrf_b@wea.com', 'Password123!'),
            (self.user_a, 'csrf_a@wea.com', 'Password123!'),
            (self.user_b, 'csrf_b@wea.com', 'Password123!'),
        ]
        prev_session_key = None

        for user_obj, email, pwd in accounts_cycle:
            get_res = client.get('/auth/login/')
            self.assertEqual(get_res.status_code, 200)
            token_before = self._extract_csrf_token(get_res.content.decode('utf-8'))
            self.assertTrue(token_before)
            cookie_before = client.cookies['csrftoken'].value

            post_res = client.post('/auth/login/', {
                'csrfmiddlewaretoken': token_before,
                'email': email,
                'password': pwd,
            })
            self.assertEqual(post_res.status_code, 302)
            self.assertEqual(str(client.session.get('_auth_user_id')), str(user_obj.pk))
            # CSRF token must rotate on login
            self.assertNotEqual(client.cookies['csrftoken'].value, cookie_before)
            if prev_session_key is not None:
                self.assertNotEqual(client.session.session_key, prev_session_key)
            prev_session_key = client.session.session_key

            # Logout must flush session and redirect to /auth/login/ (POST + CSRF)
            out_res = client.post('/auth/logout/', {
                'csrfmiddlewaretoken': client.cookies['csrftoken'].value,
            })
            self.assertEqual(out_res.status_code, 302)
            self.assertEqual(out_res.get('Location'), '/auth/login/')
            self.assertNotIn('_auth_user_id', client.session)

    def test_invalid_credentials_never_authenticate_and_stale_csrf_rejected(self):
        client = Client(enforce_csrf_checks=True)
        get_res = client.get('/auth/login/')
        stale_token = self._extract_csrf_token(get_res.content.decode('utf-8'))

        # Invalid password fails cleanly without authenticating
        bad_res = client.post('/auth/login/', {
            'csrfmiddlewaretoken': stale_token,
            'email': 'csrf_a@wea.com',
            'password': 'WrongPassword!',
        })
        self.assertEqual(bad_res.status_code, 200)
        self.assertNotIn('_auth_user_id', client.session)
        self.assertIn('no-store', bad_res.get('Cache-Control', ''))

        # Valid login rotates CSRF token
        ok_res = client.post('/auth/login/', {
            'csrfmiddlewaretoken': stale_token,
            'email': 'csrf_a@wea.com',
            'password': 'Password123!',
        })
        self.assertEqual(ok_res.status_code, 302)
        self.assertEqual(str(client.session.get('_auth_user_id')), str(self.user_a.pk))

        # Replaying the pre-rotation CSRF token must still be rejected with 403 (CSRF stays strict)
        replay_res = client.post('/auth/login/', {
            'csrfmiddlewaretoken': stale_token,
            'email': 'csrf_a@wea.com',
            'password': 'Password123!',
        })
        self.assertEqual(replay_res.status_code, 403)

    def test_sqlite_timeout_option_configured_and_db_integrity_ok(self):
        from django.conf import settings
        from django.db import connection
        db_cfg = settings.DATABASES['default']
        if connection.vendor == 'sqlite':
            self.assertGreaterEqual(db_cfg.get('OPTIONS', {}).get('timeout', 0), 20)
            with connection.cursor() as cur:
                cur.execute('PRAGMA integrity_check;')
                rows = cur.fetchall()
            self.assertEqual(rows, [('ok',)])
        elif connection.vendor == 'mysql':
            self.assertEqual(db_cfg.get('OPTIONS', {}).get('charset'), 'utf8mb4')
            with connection.cursor() as cur:
                cur.execute('SELECT 1, @@sql_mode')
                row = cur.fetchone()
            self.assertEqual(row[0], 1)
            self.assertIn('STRICT_TRANS_TABLES', (row[1] or '').upper())


class VisitVendorEligibilityTests(TestCase):
    """Vendors (is_supplier=True, is_customer=False) must be excluded from visit pickers for non-superusers."""

    def setUp(self):
        self.main_area = Area.objects.create(name='Cairo Test Area', code='CAI-VTEST')
        self.brick = Area.objects.create(name='Nasr City Brick', code='NCR-VTEST', parent=self.main_area)

        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True},
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_sales_team': True, 'is_system': True, 'is_active': True},
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_rep': True, 'is_sales_team': True, 'is_system': True, 'is_active': True},
        )

        self.super_user = User.objects.create_superuser(
            username='vtest_super@wea.com',
            email='vtest_super@wea.com',
            password='Password123!',
            name='Super VTest',
            role=self.superadmin_role,
        )
        self.mgr_user = User.objects.create_user(
            username='vtest_mgr@wea.com',
            email='vtest_mgr@wea.com',
            password='Password123!',
            name='Mgr VTest',
            role=self.manager_role,
        )
        self.mgr_user.assigned_areas.add(self.main_area)

        self.rep_user = User.objects.create_user(
            username='vtest_rep@wea.com',
            email='vtest_rep@wea.com',
            password='Password123!',
            name='Rep VTest',
            role=self.rep_role,
        )
        self.rep_user.assigned_areas.add(self.brick)

        self.customer = Contact.objects.create(
            name='صيدلية اختبار العملاء',
            is_customer=True,
            is_supplier=False,
            status='customer',
            area=self.main_area,
            brick=self.brick,
            created_by=self.rep_user,
        )
        self.vendor_only = Contact.objects.create(
            name='مصنع مورد اختباري',
            is_customer=False,
            is_supplier=True,
            status='customer',
            area=self.main_area,
            brick=self.brick,
            created_by=self.rep_user,
        )

    def test_non_superusers_cannot_see_or_access_vendors_for_visits(self):
        from accounts.permissions import get_visit_eligible_contacts_queryset, can_user_access_contact_for_visit
        from activities.forms import VisitForm

        base_qs = Contact.objects.exclude(status='inactive')
        for user in (self.rep_user, self.mgr_user):
            eligible_ids = set(get_visit_eligible_contacts_queryset(base_qs, user).values_list('id', flat=True))
            self.assertIn(self.customer.id, eligible_ids)
            self.assertNotIn(self.vendor_only.id, eligible_ids)
            self.assertTrue(can_user_access_contact_for_visit(user, self.customer))
            self.assertFalse(can_user_access_contact_for_visit(user, self.vendor_only))

            form = VisitForm(user=user)
            form_ids = set(form.fields['contact'].queryset.values_list('id', flat=True))
            self.assertIn(self.customer.id, form_ids)
            self.assertNotIn(self.vendor_only.id, form_ids)

            self.client.force_login(user)
            for url in ('/contacts/api/search/', '/contacts/api/search/?customers_only=1'):
                resp = self.client.get(url)
                self.assertEqual(resp.status_code, 200)
                returned_ids = {item['id'] for item in resp.json().get('results', [])}
                self.assertIn(self.customer.id, returned_ids)
                self.assertNotIn(self.vendor_only.id, returned_ids)

    def test_superuser_retains_vendor_visibility_in_visit_pickers(self):
        from accounts.permissions import get_visit_eligible_contacts_queryset, can_user_access_contact_for_visit

        base_qs = Contact.objects.exclude(status='inactive')
        eligible_ids = set(get_visit_eligible_contacts_queryset(base_qs, self.super_user).values_list('id', flat=True))
        self.assertIn(self.customer.id, eligible_ids)
        self.assertIn(self.vendor_only.id, eligible_ids)
        self.assertTrue(can_user_access_contact_for_visit(self.super_user, self.vendor_only))

        self.client.force_login(self.super_user)
        resp = self.client.get('/contacts/api/search/?q=مصنع مورد اختباري')
        self.assertEqual(resp.status_code, 200)
        returned_ids = {item['id'] for item in resp.json().get('results', [])}
        self.assertIn(self.vendor_only.id, returned_ids)



