from django.db import models
from django.conf import settings
from django.contrib.auth.models import AbstractUser, Permission


class RoleTag(models.Model):
    tag = models.CharField(max_length=150, unique=True, verbose_name="مفتاح العلامة")
    display_name = models.CharField(max_length=200, verbose_name="اسم العلامة")

    class Meta:
        verbose_name = "علامة وظيفية للدور"
        verbose_name_plural = "العلامات الوظيفية للأدوار"
        ordering = ['tag']

    def __str__(self):
        return self.display_name or self.tag


class Role(models.Model):
    # The 7 Canonical Supported Business Roles
    ROLE_SUPERADMIN = 'superadmin'
    ROLE_MANAGER = 'manager'
    ROLE_ACCOUNTANT = 'accountant'
    ROLE_REP = 'rep'
    ROLE_MEDICAL_REP = 'medical_rep'
    ROLE_WAREHOUSE_KEEPER = 'warehouse_keeper'
    ROLE_HR_SPECIALIST = 'hr_specialist'

    CANONICAL_ROLE_KEYS = [
        ROLE_SUPERADMIN,
        ROLE_MANAGER,
        ROLE_ACCOUNTANT,
        ROLE_REP,
        ROLE_MEDICAL_REP,
        ROLE_WAREHOUSE_KEEPER,
        ROLE_HR_SPECIALIST,
    ]

    CANONICAL_ROLES = [
        (ROLE_SUPERADMIN, 'مدير النظام الأعلى'),
        (ROLE_MANAGER, 'مدير'),
        (ROLE_ACCOUNTANT, 'محاسب'),
        (ROLE_REP, 'مندوب مبيعات'),
        (ROLE_MEDICAL_REP, 'مندوب دعاية طبية'),
        (ROLE_WAREHOUSE_KEEPER, 'أمين مخزن'),
        (ROLE_HR_SPECIALIST, 'أخصائي موارد بشرية'),
    ]

    name = models.CharField(max_length=100, unique=True, verbose_name="اسم الدور البرمجي")
    display_name = models.CharField(max_length=150, verbose_name="المسمى الوظيفي")
    description = models.TextField(blank=True, verbose_name="الوصف")
    is_system = models.BooleanField(default=False, verbose_name="دور نظامي ثابت")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")

    # Reference ERP Attributes / Switches
    is_super = models.BooleanField(default=False, verbose_name="سوبر")
    is_sales_team = models.BooleanField(default=False, verbose_name="فريق مبيعات")
    is_area_manager = models.BooleanField(default=False, verbose_name="مدير لمنطقة رئيسية")
    is_sub_area_manager = models.BooleanField(default=False, verbose_name="مدير منطقة فرعية")
    is_rep = models.BooleanField(default=False, verbose_name="مندوب")
    can_hold_vault = models.BooleanField(default=False, verbose_name="مخوّل بعهدة نقدية / خزنة")
    has_sales_targets = models.BooleanField(default=False, verbose_name="له أهداف مبيعات")
    is_contact_manager = models.BooleanField(default=False, verbose_name="مسئول جهات الاتصال")
    is_main_area_bound = models.BooleanField(default=False, verbose_name="تابع لمنطقة رئيسية")
    is_sub_area_bound = models.BooleanField(default=False, verbose_name="تابع لمنطقة فرعية")

    tags = models.ManyToManyField(RoleTag, blank=True, related_name="roles", verbose_name="العلامات")
    permissions = models.ManyToManyField(Permission, blank=True, related_name="custom_roles", verbose_name="الصلاحيات")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "دور صلاحيات"
        verbose_name_plural = "الأدوار والصلاحيات"
        ordering = ['id']

    def __str__(self):
        return self.display_name or self.name

    @classmethod
    def get_supported_roles(cls):
        """Returns queryset of all active roles (canonical and custom)."""
        return cls.objects.filter(is_active=True).order_by('id')

    @property
    def is_manager_role(self):
        name_l = (self.name or '').lower()
        return bool(
            self.is_super or
            self.is_area_manager or
            self.is_sub_area_manager or
            name_l in ['superadmin', 'admin', 'ceo', 'manager', 'areamanager', 'area_manager', 'sub_area_manager', 'purchasingmanager']
        )


class User(AbstractUser):
    name = models.CharField(max_length=200, verbose_name="الاسم الكامل")
    code = models.CharField(max_length=50, blank=True, verbose_name="الكود")
    mobile = models.CharField(max_length=30, blank=True, verbose_name="رقم الهاتف")
    role = models.ForeignKey(Role, on_delete=models.SET_NULL, null=True, blank=True, related_name="users", verbose_name="الدور الوظيفي")
    assigned_areas = models.ManyToManyField('master_data.Area', blank=True, related_name="assigned_users", verbose_name="المناطق المعينة")
    avatar = models.ImageField(upload_to="avatars/", null=True, blank=True, verbose_name="الصورة الشخصية")
    locale = models.CharField(max_length=10, default="ar", verbose_name="لغة الواجهة")
    bypass_location_verification = models.BooleanField(default=False, verbose_name="تجاوز التحقق من الموقع (خاص بالمدراء)")
    has_custom_permissions = models.BooleanField(
        default=False,
        verbose_name="تخصيص صلاحيات مستقلة للمستخدم",
        help_text="عند التفعيل، تُطبق الصلاحيات المحددة مباشرة للمستخدم بدلاً من وراثة صلاحيات الدور الوظيفي."
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ التسجيل")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "مستخدم"
        verbose_name_plural = "المستخدمون"
        ordering = ['-created_at']

    def __str__(self):
        return self.name or self.username

    def get_full_name(self):
        return (self.name or super().get_full_name()).strip()

    @property
    def role_name(self):
        return self.role.display_name if self.role else ("مدير نظام" if self.is_superuser else "مستخدم")

    @property
    def is_super_admin(self):
        """
        Explicit SuperAdmin verification.
        Authorized if user is a true superuser or assigned an active canonical 'superadmin' / 'SuperAdmin' role.
        """
        if not self.is_active:
            return False
        if self.is_superuser:
            return True
        if self.role and self.role.is_active:
            if self.role.is_super or (self.role.name and self.role.name.lower() == 'superadmin'):
                return True
        return False

    @property
    def can_bypass_location(self):
        if not self.is_active:
            return False
        if self.is_superuser or self.is_super_admin:
            return True
        if (
            self.has_permission('activities:visits/bypass_gps_start_unplanned')
            or self.has_permission('activities:visits/bypass_gps_start_planned')
            or self.has_permission('activities:visits/bypass_gps_end')
        ):
            return True
        return False

    def get_default_warehouse(self):
        """
        Returns the designated default warehouse for this representative.
        Prefers an active rep warehouse assigned to this user, then any assigned warehouse,
        then any warehouse where user is manager.
        """
        from inventory.models import Warehouse
        wh = Warehouse.objects.filter(assigned_user=self, is_rep_warehouse=True, is_active=True).first()
        if not wh:
            wh = Warehouse.objects.filter(assigned_user=self, is_active=True).first()
        if not wh:
            wh = Warehouse.objects.filter(manager=self, is_active=True).first()
        if wh and not wh.area_id and self.assigned_areas.exists():
            wh.area = self.assigned_areas.first()
            wh.save(update_fields=['area'])
        return wh

    def get_default_treasury(self):
        """
        Returns the designated default cash treasury / vault for this representative.
        """
        from treasury.models import Vault
        v = Vault.objects.filter(assigned_user=self, is_rep_vault=True, is_active=True).first()
        if v:
            return v
        v = Vault.objects.filter(assigned_user=self, is_active=True, vault_type='cash').first()
        if v:
            return v
        return Vault.objects.filter(assigned_user=self, is_active=True).first()

    def get_main_areas(self):
        """
        Returns QuerySet of root/main areas (governorates) for this user.
        """
        from master_data.models import Area
        from accounts.permissions import get_user_main_areas
        return get_user_main_areas(self)

    def clear_perm_cache(self):
        """Clears in-memory permission cache for this user instance."""
        if hasattr(self, '_cached_perm_codenames'):
            del self._cached_perm_codenames
        if hasattr(self, '_cached_explicit_role_info'):
            del self._cached_explicit_role_info

    def _has_explicit_role_permission(self, perm_codename: str) -> bool:
        """
        Evaluates an explicit-role-only permission strictly from Role Settings,
        never auto-granting via is_superuser or is_super_admin.
        Cached per User instance (cleared by clear_perm_cache()).
        """
        if not self.is_authenticated or not self.is_active:
            return False

        if not hasattr(self, '_cached_explicit_role_info'):
            target_role = None
            if self.role_id:
                if self.role and self.role.is_active:
                    target_role = self.role
            elif self.is_superuser:
                target_role = Role.objects.filter(
                    name__iexact=Role.ROLE_SUPERADMIN,
                    is_active=True,
                ).order_by('id').first()
            if target_role is None:
                self._cached_explicit_role_info = (False, set())
            else:
                is_super_role = bool(target_role.is_super or (target_role.name or '').lower() == Role.ROLE_SUPERADMIN)
                role_codenames = set(target_role.permissions.values_list('codename', flat=True))
                self._cached_explicit_role_info = (is_super_role, role_codenames)

        is_super_role, role_codenames = self._cached_explicit_role_info
        if perm_codename not in role_codenames:
            return False

        # For non-super roles, enforce module-level inheritance (parent module:* must be enabled).
        if not is_super_role:
            from .permission_registry import get_module_for_permission
            mod_key = get_module_for_permission(perm_codename)
            if mod_key and f"module:{mod_key}" not in role_codenames:
                return False

        return True

    def get_effective_permission_codenames(self):
        """
        Returns a set of all effective permission codenames for this user.
        Permissions are governed by Role Settings with module-level inheritance.
        Explicit-role-only permissions are never auto-granted via SuperAdmin bypass.
        Cached per user instance for high-performance requests.
        """
        if hasattr(self, '_cached_perm_codenames'):
            return self._cached_perm_codenames

        if not self.is_authenticated or not self.is_active:
            self._cached_perm_codenames = set()
            return self._cached_perm_codenames

        from .permission_registry import (
            EXPLICIT_ROLE_ONLY_PERMISSIONS,
            get_all_registered_permissions,
            get_module_for_permission,
        )

        if self.is_super_admin:
            all_codenames = {
                p['codename']
                for p in get_all_registered_permissions()
                if p['codename'] not in EXPLICIT_ROLE_ONLY_PERMISSIONS
            }
            for explicit_perm in EXPLICIT_ROLE_ONLY_PERMISSIONS:
                if self._has_explicit_role_permission(explicit_perm):
                    all_codenames.add(explicit_perm)
            self._cached_perm_codenames = all_codenames
            return self._cached_perm_codenames

        # Permissions are governed exclusively by the user's active Role (Role Settings)
        all_assigned = (
            set(self.role.permissions.values_list('codename', flat=True))
            if (self.role and self.role.is_active)
            else set()
        )

        # Enforce Module-Level Inheritance:
        # A child permission is effective IF AND ONLY IF its parent module root permission is enabled!
        effective = set()
        for codename in all_assigned:
            if codename.startswith('module:'):
                effective.add(codename)
            else:
                mod_key = get_module_for_permission(codename)
                if mod_key:
                    mod_root = f"module:{mod_key}"
                    if mod_root in all_assigned:
                        effective.add(codename)
                else:
                    # Non-module or ad-hoc custom permissions
                    effective.add(codename)

        self._cached_perm_codenames = effective
        return self._cached_perm_codenames

    def has_permission(self, perm_codename):
        """
        Backend authorization method enforcing:
        1. Explicit-role-only permissions (never bypassed by SuperAdmin/superuser).
        2. SuperAdmin override for standard permissions.
        3. Module-level permission inheritance (disabling a module disables child actions).
        4. Request-level caching for high performance.
        """
        if not self.is_authenticated or not self.is_active:
            return False

        if isinstance(perm_codename, (list, tuple, set)):
            return any(self.has_permission(p) for p in perm_codename)

        from master_data.module_registry import is_module_enabled, resolve_module_for_permission
        if not is_module_enabled(resolve_module_for_permission(perm_codename)):
            return False

        # Normalize redundant alias codenames via single authoritative helper
        from .permission_registry import EXPLICIT_ROLE_ONLY_PERMISSIONS, normalize_permission_codename
        perm_codename = normalize_permission_codename(perm_codename)
        if perm_codename in EXPLICIT_ROLE_ONLY_PERMISSIONS:
            return self._has_explicit_role_permission(perm_codename)

        if self.is_super_admin:
            return True

        effective_perms = self.get_effective_permission_codenames()
        return perm_codename in effective_perms


class RoleModuleScope(models.Model):
    SCOPE_OWN = 'own'
    SCOPE_BRICK = 'brick'
    SCOPE_AREA = 'area'
    SCOPE_ALL = 'all'

    SCOPE_CHOICES = [
        (SCOPE_OWN, 'سجلات المستخدم فقط (Own)'),
        (SCOPE_BRICK, 'سجلات الخط الجغرافي المعين (Brick)'),
        (SCOPE_AREA, 'سجلات المنطقة الرئيسية والمحافظة (Area)'),
        (SCOPE_ALL, 'كافة سجلات النظام (All)'),
    ]

    MODULE_CONTACTS = 'contacts'
    MODULE_ACTIVITIES = 'activities'
    MODULE_SALES = 'sales'
    MODULE_PURCHASES = 'purchases'
    MODULE_INVENTORY = 'inventory'
    MODULE_TREASURY = 'treasury'
    MODULE_CATALOG = 'catalog'
    MODULE_ACCOUNTS = 'accounts'
    MODULE_ACCOUNTING = 'accounting'
    MODULE_HR = 'hr'

    MODULE_CHOICES = [
        (MODULE_CONTACTS, 'جهات الاتصال (العملاء والموردين)'),
        (MODULE_ACTIVITIES, 'الأنشطة الميدانية والزيارات والاتفاقيات'),
        (MODULE_SALES, 'المبيعات والطلبات والتحصيلات'),
        (MODULE_PURCHASES, 'المشتريات وأوامر التوريد'),
        (MODULE_INVENTORY, 'المخازن والمخزون والتحويلات'),
        (MODULE_TREASURY, 'الخزينة والمالية والمدفوعات'),
        (MODULE_CATALOG, 'دليل المنتجات والكتالوج'),
        (MODULE_ACCOUNTS, 'المستخدمين وإدارة الأدوار'),
        (MODULE_ACCOUNTING, 'الحسابات العامة والمصروفات'),
        (MODULE_HR, 'الموارد البشرية والرواتب'),
    ]

    MODULE_KEYS = [
        MODULE_CONTACTS,
        MODULE_ACTIVITIES,
        MODULE_SALES,
        MODULE_PURCHASES,
        MODULE_INVENTORY,
        MODULE_TREASURY,
        MODULE_CATALOG,
        MODULE_ACCOUNTS,
        MODULE_ACCOUNTING,
        MODULE_HR,
    ]

    role = models.ForeignKey(Role, on_delete=models.CASCADE, related_name='module_scopes', verbose_name="الدور الوظيفي")
    module = models.CharField(max_length=50, choices=MODULE_CHOICES, verbose_name="الموديول")
    view_scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default=SCOPE_OWN, verbose_name="نطاق العرض والاستعراض")
    manage_scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, default=SCOPE_OWN, verbose_name="نطاق التعديل والإدارة")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "نطاق بيانات الموديول للدور"
        verbose_name_plural = "نطاقات بيانات الموديولات للأدوار"
        unique_together = ('role', 'module')
        ordering = ['role', 'module']

    def __str__(self):
        return f"{self.role.display_name} - {self.get_module_display()} [عرض: {self.view_scope} / إدارة: {self.manage_scope}]"


class SecurityAuditLog(models.Model):
    """
    Comprehensive Audit log tracking all security, operational, and financial events across the ERP:
    User/Role/Perm operations, Contacts, UDF, Todos, Activities/Visits, Visit Templates,
    Catalog, Inventory/Warehouses, Transfers, Sales Orders/Approvals, Purchases,
    Treasury, Areas, Settings, Imports/Exports.
    """
    MODULE_CHOICES = [
        ('auth', 'المصادقة والأمان'),
        ('accounts', 'المستخدمين والأدوار'),
        ('contacts', 'جهات الاتصال'),
        ('custom_fields', 'الحقول المخصصة (UDF)'),
        ('todos', 'المهام (Todos)'),
        ('timeline', 'الأنشطة والجدول الزمني'),
        ('visits', 'الزيارات الميدانية'),
        ('templates', 'قوالب الزيارات'),
        ('catalog', 'المنتجات والكتالوج'),
        ('inventory', 'المخازن والمخزون'),
        ('sales', 'المبيعات والطلبات'),
        ('purchases', 'المشتريات والتوريدات'),
        ('treasury', 'الخزينة والمالية'),
        ('accounting', 'الحسابات العامة والمصروفات'),
        ('hr', 'الموارد البشرية والرواتب'),
        ('areas', 'المناطق الجغرافية'),
        ('settings', 'الإعدادات العامة'),
    ]

    STATUS_CHOICES = [
        ('SUCCESS', 'ناجح'),
        ('FAILURE', 'فاشل'),
        ('WARNING', 'تحذير'),
    ]

    ACTION_LABELS = {
        # Auth & Security
        'LOGIN': {'ar': 'تسجيل دخول ناجح', 'en': 'Successful Login'},
        'LOGOUT': {'ar': 'تسجيل خروج', 'en': 'Logout'},
        'LOGIN_FAILED': {'ar': 'فشل تسجيل الدخول', 'en': 'Failed Login'},
        'login': {'ar': 'تسجيل دخول ناجح', 'en': 'Successful Login'},
        'logout': {'ar': 'تسجيل خروج', 'en': 'Logout'},
        'login_failed': {'ar': 'فشل تسجيل الدخول', 'en': 'Failed Login'},

        # Roles & Permissions
        'ROLE_CREATED': {'ar': 'إنشاء دور صلاحيات', 'en': 'Role Created'},
        'ROLE_UPDATED': {'ar': 'تعديل دور وصلاحيات', 'en': 'Role Updated'},
        'ROLE_DELETED': {'ar': 'حذف دور صلاحيات', 'en': 'Role Deleted'},
        'ROLE_DUPLICATED': {'ar': 'استنساخ دور صلاحيات', 'en': 'Role Duplicated'},
        'PERMISSIONS_SEEDED': {'ar': 'تهيئة وتحديث الصلاحيات', 'en': 'Permissions Seeded'},

        # Users
        'USER_CREATED': {'ar': 'إنشاء حساب مستخدم', 'en': 'User Created'},
        'USER_UPDATED': {'ar': 'تعديل بيانات المستخدم', 'en': 'User Updated'},
        'USER_DELETED': {'ar': 'حذف حساب مستخدم', 'en': 'User Deleted'},
        'USER_ROLE_CHANGED': {'ar': 'تغيير الدور الوظيفي', 'en': 'User Role Changed'},
        'USER_STATUS_TOGGLED': {'ar': 'تفعيل/تعطيل حساب مستخدم', 'en': 'User Status Toggled'},
        'USER_PASSWORD_RESET': {'ar': 'إعادة تعيين كلمة المرور', 'en': 'Password Reset'},
        'USER_BYPASS_LOCATION_TOGGLED': {'ar': 'تعديل تجاوز التحقق من الموقع', 'en': 'Location Bypass Toggled'},

        # Contacts
        'CONTACT_CREATED': {'ar': 'إنشاء جهة اتصال', 'en': 'Contact Created'},
        'CONTACT_UPDATED': {'ar': 'تعديل بيانات جهة الاتصال', 'en': 'Contact Updated'},
        'CONTACT_DELETED': {'ar': 'حذف جهة اتصال', 'en': 'Contact Deleted'},
        'CONTACT_ADDRESS_DELETED': {'ar': 'حذف عنوان جهة اتصال', 'en': 'Contact Address Deleted'},
        'CONTACT_UDF_UPDATED': {'ar': 'تعديل الحقول المخصصة', 'en': 'Custom Fields Updated'},
        'CONTACT_GOLD_UPDATED': {'ar': 'تحديث تصنيف الحساب الذهبي (Gold)', 'en': 'Contact Gold Status Updated'},

        # Todos
        'TODO_CREATED': {'ar': 'إنشاء مهمة (Todo)', 'en': 'Todo Created'},
        'TODO_TOGGLED': {'ar': 'تغيير حالة مهمة (Todo)', 'en': 'Todo Toggled'},
        'TODO_DELETED': {'ar': 'حذف مهمة (Todo)', 'en': 'Todo Deleted'},

        # Timeline & Activities
        'ACTIVITY_LOGGED': {'ar': 'تسجيل نشاط جديد', 'en': 'Activity Logged'},

        # Visits & Templates
        'VISIT_CREATED': {'ar': 'إنشاء زيارة ميدانية', 'en': 'Visit Created'},
        'VISIT_APPROVED': {'ar': 'اعتماد زيارة ميدانية', 'en': 'Visit Approved'},
        'VISIT_REJECTED': {'ar': 'رفض زيارة ميدانية', 'en': 'Visit Rejected'},
        'VISIT_STARTED': {'ar': 'بدء الزيارة (Check-in)', 'en': 'Visit Started'},
        'VISIT_COMPLETED': {'ar': 'إنهاء الزيارة (Check-out)', 'en': 'Visit Completed'},
        'VISIT_DELETED': {'ar': 'حذف زيارة غير منتهية', 'en': 'Visit Deleted'},
        'VISIT_ANSWERS_SAVED': {'ar': 'حفظ استبيان الزيارة', 'en': 'Visit Answers Saved'},
        'VISIT_ANSWERS_UPDATED': {'ar': 'تعديل إجابات استبيان الزيارة', 'en': 'Visit Answers Updated'},
        'TEMPLATE_CREATED': {'ar': 'إنشاء قالب زيارة', 'en': 'Visit Template Created'},
        'TEMPLATE_UPDATED': {'ar': 'تعديل قالب زيارة', 'en': 'Visit Template Updated'},
        'TEMPLATE_DELETED': {'ar': 'حذف قالب زيارة', 'en': 'Visit Template Deleted'},
        'VISIT_PLAN_CREATED': {'ar': 'إنشاء خطة زيارات', 'en': 'Visit Plan Created'},
        'VISIT_PLAN_APPROVED': {'ar': 'اعتماد خطة زيارات', 'en': 'Visit Plan Approved'},
        'VISIT_PLAN_DISAPPROVED': {'ar': 'رفض خطة زيارات', 'en': 'Visit Plan Rejected'},
        'VISIT_PLAN_UPDATED': {'ar': 'تعديل خطة زيارات', 'en': 'Visit Plan Updated'},
        'VISIT_PLAN_EDIT_REQUESTED': {'ar': 'طلب تعديل خطة زيارات', 'en': 'Plan Edit Requested'},
        'VISIT_PLAN_EDIT_APPROVED': {'ar': 'الموافقة على طلب تعديل خطة زيارات', 'en': 'Plan Edit Request Approved'},
        'VISIT_PLAN_EDIT_REJECTED': {'ar': 'رفض طلب تعديل خطة زيارات', 'en': 'Plan Edit Request Rejected'},
        'VISIT_PLAN_EDIT_FINISHED': {'ar': 'إنهاء تعديل خطة زيارات وإرسالها للاعتماد', 'en': 'Plan Editing Finished'},
        'VISIT_PLAN_EDIT_CANCELLED': {'ar': 'إلغاء جلسة تعديل خطة زيارات', 'en': 'Plan Editing Cancelled'},
        'VISIT_PLAN_COPIED': {'ar': 'نسخ خطة زيارات', 'en': 'Visit Plan Copied'},
        'VISIT_PLAN_DELETED': {'ar': 'حذف خطة زيارات', 'en': 'Visit Plan Deleted'},
        'VISIT_PLAN_ITEMS_BULK_DELETED': {'ar': 'حذف جماعي لزيارات خطة', 'en': 'Bulk Plan Visits Deleted'},

        # Products & Catalog
        'PRODUCT_CREATED': {'ar': 'إنشاء منتج جديد', 'en': 'Product Created'},
        'PRODUCT_UPDATED': {'ar': 'تعديل بيانات منتج', 'en': 'Product Updated'},

        # Inventory & Transfers
        'STOCK_ADJUSTMENT': {'ar': 'تسوية مخزنية', 'en': 'Stock Adjustment'},
        'MEMO_UPDATED': {'ar': 'تعديل إذن مخزني يدوي', 'en': 'Inventory Memo Updated'},
        'MEMO_REVERSED': {'ar': 'عكس وإلغاء إذن مخزني يدوي', 'en': 'Inventory Memo Reversed'},
        'MEMO_DELETED': {'ar': 'حذف إذن مخزني يدوي', 'en': 'Inventory Memo Deleted'},
        'STOCK_TRANSFER_REQUEST': {'ar': 'طلب تحويل مخزني', 'en': 'Stock Transfer Requested'},
        'STOCK_TRANSFER_APPROVED': {'ar': 'اعتماد تحويل مخزني', 'en': 'Stock Transfer Approved'},
        'STOCK_TRANSFER_REJECTED': {'ar': 'رفض تحويل مخزني', 'en': 'Stock Transfer Rejected'},

        # Sales
        'SALES_ORDER_CREATED': {'ar': 'إنشاء أمر بيع', 'en': 'Sales Order Created'},
        'SALES_ORDER_UPDATED': {'ar': 'تعديل أمر بيع', 'en': 'Sales Order Updated'},
        'SALES_ORDER_APPROVED': {'ar': 'اعتماد أمر بيع', 'en': 'Sales Order Approved'},
        'SALES_ORDER_REJECTED': {'ar': 'رفض أمر بيع', 'en': 'Sales Order Rejected'},
        'SALES_ORDER_INVOICED': {'ar': 'إصدار فاتورة أمر بيع', 'en': 'Sales Order Invoiced'},
        'SALES_ORDER_CANCELLED': {'ar': 'إلغاء أمر بيع', 'en': 'Sales Order Cancelled'},
        'SALES_ORDER_DELETED': {'ar': 'حذف أمر بيع', 'en': 'Sales Order Deleted'},
        'SALES_RETURN_CREATED': {'ar': 'إنشاء مرتجع مبيعات', 'en': 'Sales Return Created'},
        'SALES_RETURN_UPDATED': {'ar': 'تعديل مرتجع مبيعات', 'en': 'Sales Return Updated'},
        'SALES_RETURN_APPROVED': {'ar': 'اعتماد مرتجع مبيعات', 'en': 'Sales Return Approved'},
        'SALES_RETURN_SETTLED': {'ar': 'تسوية وترحيل مرتجع مبيعات', 'en': 'Sales Return Settled'},
        'SALES_RETURN_CANCELLED': {'ar': 'إلغاء مرتجع مبيعات', 'en': 'Sales Return Cancelled'},
        'SALES_RETURN_DELETED': {'ar': 'حذف مرتجع مبيعات', 'en': 'Sales Return Deleted'},

        # Purchases
        'PURCHASE_ORDER_CREATED': {'ar': 'إنشاء أمر مشتريات', 'en': 'Purchase Order Created'},
        'PURCHASE_ORDER_UPDATED': {'ar': 'تعديل أمر مشتريات', 'en': 'Purchase Order Updated'},
        'PURCHASE_ORDER_APPROVED': {'ar': 'اعتماد أمر مشتريات', 'en': 'Purchase Order Approved'},
        'PURCHASE_ORDER_REJECTED': {'ar': 'رفض أمر مشتريات', 'en': 'Purchase Order Rejected'},
        'PURCHASE_ORDER_PICKED': {'ar': 'استلام بضاعة أمر مشتريات بالمخزن', 'en': 'Purchase Goods Received'},
        'PURCHASE_ORDER_SETTLED': {'ar': 'ترحيل أمر مشتريات للحسابات (الفوترة)', 'en': 'Purchase Order Invoiced'},
        'PURCHASE_ORDER_CANCELLED': {'ar': 'إلغاء أمر مشتريات', 'en': 'Purchase Order Cancelled'},
        'PURCHASE_ORDER_SPLIT': {'ar': 'تقسيم أمر مشتريات', 'en': 'Purchase Order Split'},
        'PURCHASE_ORDER_DELETED': {'ar': 'حذف أمر مشتريات', 'en': 'Purchase Order Deleted'},
        'PURCHASE_RETURN_CREATED': {'ar': 'إنشاء مرتجع مشتريات', 'en': 'Purchase Return Created'},
        'PURCHASE_RETURN_UPDATED': {'ar': 'تعديل مرتجع مشتريات', 'en': 'Purchase Return Updated'},
        'PURCHASE_RETURN_APPROVED': {'ar': 'اعتماد مرتجع مشتريات', 'en': 'Purchase Return Approved'},
        'PURCHASE_RETURN_DELIVERED': {'ar': 'صرف مرتجع مشتريات من المخزن', 'en': 'Purchase Return Dispatched'},
        'PURCHASE_RETURN_SETTLED': {'ar': 'ترحيل مرتجع مشتريات للحسابات', 'en': 'Purchase Return Settled'},
        'PURCHASE_RETURN_CANCELLED': {'ar': 'إلغاء مرتجع مشتريات', 'en': 'Purchase Return Cancelled'},
        'PURCHASE_RETURN_DELETED': {'ar': 'حذف مرتجع مشتريات', 'en': 'Purchase Return Deleted'},

        # Treasury & Finance
        'TREASURY_RECEIPT': {'ar': 'سند قبض / تحصيل نقدية', 'en': 'Treasury Receipt'},
        'TREASURY_PAYMENT': {'ar': 'سند صرف نقدية', 'en': 'Treasury Payment'},
        'VENDOR_PAYMENT_CREATED': {'ar': 'تسجيل سند صرف لمورد', 'en': 'Vendor Payment Created'},
        'VENDOR_PAYMENT_UPDATED': {'ar': 'تعديل سند صرف لمورد', 'en': 'Vendor Payment Updated'},
        'VENDOR_PAYMENT_REVERSED': {'ar': 'عكس وإلغاء سند صرف لمورد', 'en': 'Vendor Payment Reversed'},
        'COLLECTION_CREATED': {'ar': 'تسجيل سند تحصيل من عميل', 'en': 'Customer Collection Created'},
        'COLLECTION_UPDATED': {'ar': 'تعديل سند تحصيل عميل', 'en': 'Customer Collection Updated'},
        'COLLECTION_REVERSED': {'ar': 'عكس وإلغاء سند تحصيل عميل', 'en': 'Customer Collection Reversed'},
        'COLLECTION_DELETED': {'ar': 'حذف سند تحصيل عميل', 'en': 'Customer Collection Deleted'},
        'TREASURY_TRANSFER': {'ar': 'تحويل بين الخزن', 'en': 'Treasury Transfer'},
        'VAULT_BALANCE_SETTLED': {'ar': 'تصفير رصيد خزنة (تسوية رصيد)', 'en': 'Vault Balance Zeroed'},
        'VAULT_SETTLEMENT_REVERSED': {'ar': 'عكس تسوية تصفير رصيد خزنة', 'en': 'Vault Settlement Reversed'},

        # Accounting & General Ledger
        'JOURNAL_DRAFT_CREATED': {'ar': 'إنشاء مسودة قيد يومية', 'en': 'Journal Draft Created'},
        'JOURNAL_POSTED': {'ar': 'ترحيل قيد يومية', 'en': 'Journal Posted'},
        'JOURNAL_REVERSED': {'ar': 'عكس قيد يومية', 'en': 'Journal Reversed'},
        'EXPENSE_PENDING_APPROVAL': {'ar': 'سند مصروف بانتظار الاعتماد', 'en': 'Expense Pending Approval'},
        'EXPENSE_POSTED': {'ar': 'ترحيل سند مصروف تشغيلي', 'en': 'Expense Posted'},
        'EXPENSE_UPDATED': {'ar': 'تعديل سند مصروف تشغيلي', 'en': 'Expense Updated'},
        'EXPENSE_REVERSED': {'ar': 'عكس سند مصروف تشغيلي', 'en': 'Expense Reversed'},
        'VENDOR_BILL_POSTED': {'ar': 'ترحيل فاتورة خدمات مورد', 'en': 'Vendor Bill Posted'},
        'VENDOR_BILL_REVERSED': {'ar': 'عكس فاتورة خدمات مورد', 'en': 'Vendor Bill Reversed'},
        'FISCAL_PERIOD_CLOSED': {'ar': 'إغلاق فترة محاسبية', 'en': 'Fiscal Period Closed'},
        'FISCAL_PERIOD_REOPENED': {'ar': 'إعادة فتح فترة محاسبية', 'en': 'Fiscal Period Reopened'},
        'VAULT_RECONCILED': {'ar': 'مطابقة خزنة / حساب بنكي', 'en': 'Vault Reconciled'},
        'OPENING_BALANCE_POSTED': {'ar': 'ترحيل قيد الأرصدة الافتتاحية', 'en': 'Opening Balance Posted'},

        # HR, Leaves, Attendance & Payroll
        'EMPLOYEE_CREATED': {'ar': 'إنشاء ملف موظف', 'en': 'Employee Created'},
        'EMPLOYEE_UPDATED': {'ar': 'تعديل بيانات موظف', 'en': 'Employee Updated'},
        'EMPLOYEE_STATUS_CHANGED': {'ar': 'تغيير حالة موظف', 'en': 'Employee Status Changed'},
        'EMPLOYEE_STATUS_HISTORY_UPDATED': {'ar': 'تعديل سجل حالة وظيفية لموظف', 'en': 'Employee Status History Updated'},
        'EMPLOYEE_SALARY_CHANGED': {'ar': 'تعديل راتب موظف', 'en': 'Employee Salary Changed'},
        'EMPLOYEE_DOCUMENT_UPLOADED': {'ar': 'رفع مستند موظف', 'en': 'Employee Document Uploaded'},
        'EMPLOYEE_DOCUMENT_UPDATED': {'ar': 'تحديث مستند موظف', 'en': 'Employee Document Updated'},
        'EMPLOYEE_DOCUMENT_ARCHIVED': {'ar': 'أرشفة مستند موظف', 'en': 'Employee Document Archived'},
        'LEAVE_REQUESTED': {'ar': 'تقديم طلب إجازة', 'en': 'Leave Requested'},
        'LEAVE_UPDATED': {'ar': 'تعديل طلب إجازة معلق', 'en': 'Leave Request Updated'},
        'LEAVE_APPROVED': {'ar': 'اعتماد طلب إجازة', 'en': 'Leave Approved'},
        'LEAVE_REJECTED': {'ar': 'رفض طلب إجازة', 'en': 'Leave Rejected'},
        'LEAVE_CANCELLED': {'ar': 'إلغاء طلب إجازة', 'en': 'Leave Cancelled'},
        'LEAVE_RULE_UPDATED': {'ar': 'تحديث قواعد استحقاق الإجازات', 'en': 'Leave Entitlement Rule Updated'},
        'BRANCH_CREATED': {'ar': 'إنشاء فرع شركة', 'en': 'Company Branch Created'},
        'BRANCH_UPDATED': {'ar': 'تحديث فرع شركة', 'en': 'Company Branch Updated'},
        'ATTENDANCE_CORRECTED': {'ar': 'تصحيح سجل حضور وانصراف', 'en': 'Attendance Corrected'},
        'ATTENDANCE_MARKED_ABSENT': {'ar': 'تسجيل غياب موظف', 'en': 'Attendance Marked Absent'},
        'ATTENDANCE_DELETED': {'ar': 'حذف سجل حضور يدوي', 'en': 'Manual Attendance Deleted'},
        'ATTENDANCE_GPS_BYPASSED': {'ar': 'تجاوز تحقق GPS للحضور والانصراف', 'en': 'Attendance GPS Bypassed'},
        'ATTENDANCE_EXCEPTION_SUBMITTED': {'ar': 'تقديم طلب استثناء حضور وانصراف', 'en': 'Attendance Exception Submitted'},
        'ATTENDANCE_EXCEPTION_APPROVED': {'ar': 'اعتماد طلب استثناء حضور وانصراف', 'en': 'Attendance Exception Approved'},
        'ATTENDANCE_EXCEPTION_REJECTED': {'ar': 'رفض طلب استثناء حضور وانصراف', 'en': 'Attendance Exception Rejected'},
        'ATTENDANCE_EXCEPTION_DELETED': {'ar': 'حذف طلب استثناء حضور معلق', 'en': 'Attendance Exception Deleted'},
        'MEETING_CREATED': {'ar': 'جدولة اجتماع جديد', 'en': 'Meeting Scheduled'},
        'MEETING_UPDATED': {'ar': 'تعديل بيانات اجتماع', 'en': 'Meeting Updated'},
        'MEETING_CANCELLED': {'ar': 'إلغاء اجتماع', 'en': 'Meeting Cancelled'},
        'MEETING_DELETED': {'ar': 'حذف اجتماع غير مستخدم', 'en': 'Unused Meeting Deleted'},
        'MEETING_CHECKIN': {'ar': 'تسجيل حضور اجتماع', 'en': 'Meeting Check-In'},
        'MEETING_ATTENDANCE_OVERRIDDEN': {'ar': 'تصحيح حالة حضور اجتماع', 'en': 'Meeting Attendance Overridden'},
        'ADVANCE_REQUESTED': {'ar': 'تقديم طلب سلفة موظف', 'en': 'Advance Requested'},
        'ADVANCE_UPDATED': {'ar': 'تعديل سلفة موظف', 'en': 'Employee Advance Updated'},
        'ADVANCE_APPROVED': {'ar': 'اعتماد طلب سلفة موظف', 'en': 'Advance Approved'},
        'ADVANCE_REJECTED': {'ar': 'رفض طلب سلفة موظف', 'en': 'Advance Rejected'},
        'ADVANCE_CANCELLED': {'ar': 'إلغاء طلب سلفة موظف', 'en': 'Advance Cancelled'},
        'ADVANCE_DISBURSED': {'ar': 'صرف سلفة موظف', 'en': 'Advance Disbursed'},
        'ADVANCE_REVERSED': {'ar': 'عكس صرف سلفة موظف', 'en': 'Advance Disbursement Reversed'},
        'ADVANCE_REPAID': {'ar': 'سداد نقدي لسلفة موظف', 'en': 'Advance Cash Repaid'},
        'ADVANCE_REPAYMENT_REVERSED': {'ar': 'عكس سداد نقدي لسلفة موظف', 'en': 'Advance Cash Repayment Reversed'},
        'ADVANCE_DELETED': {'ar': 'حذف سلفة موظف وعكس آثارها', 'en': 'Employee Advance Deleted'},
        'BRANCH_DELETED': {'ar': 'حذف فرع شركة', 'en': 'Company Branch Deleted'},
        'EMPLOYEE_BRANCH_CHANGED': {'ar': 'تغيير فرع موظف', 'en': 'Employee Branch Changed'},
        'EMPLOYEE_BRANCH_HISTORY_UPDATED': {'ar': 'تعديل سجل تنقل فرع موظف', 'en': 'Employee Branch History Updated'},
        'EMPLOYEE_SCHEDULE_ASSIGNED': {'ar': 'تعيين جدول عمل لموظف', 'en': 'Employee Schedule Assigned'},
        'EMPLOYEE_SCHEDULE_BULK_ASSIGNED': {'ar': 'تعيين جماعي لجدول عمل', 'en': 'Bulk Schedule Assigned'},
        'LEAVE_BALANCE_ADJUSTED': {'ar': 'تعديل رصيد إجازات موظف', 'en': 'Leave Balance Adjusted'},
        'LEAVE_RULE_OVERRIDDEN': {'ar': 'تجاوز قيد سياسة إجازة بصلاحية إدارية', 'en': 'Leave Policy Rule Overridden'},
        'HR_ADJUSTMENT_CREATED': {'ar': 'تسجيل جزاء أو مكافأة أو بدل', 'en': 'HR Adjustment Created'},
        'HR_ADJUSTMENT_UPDATED': {'ar': 'تعديل جزاء أو مكافأة أو بدل', 'en': 'HR Adjustment Updated'},
        'HR_ADJUSTMENT_APPROVED': {'ar': 'اعتماد جزاء أو مكافأة أو بدل', 'en': 'HR Adjustment Approved'},
        'HR_ADJUSTMENT_REJECTED': {'ar': 'رفض جزاء أو مكافأة أو بدل', 'en': 'HR Adjustment Rejected'},
        'HR_ADJUSTMENT_CANCELLED': {'ar': 'إلغاء جزاء أو مكافأة أو بدل', 'en': 'HR Adjustment Cancelled'},
        'HR_TARGET_RULE_SAVED': {'ar': 'حفظ قاعدة أهداف مبيعات', 'en': 'HR Target Rule Saved'},
        'HR_INCENTIVE_APPLIED': {'ar': 'إدراج حافز أهداف بالمرتبات', 'en': 'HR Incentive Applied'},
        'HR_INCENTIVE_CANCELLED': {'ar': 'إلغاء حافز أهداف', 'en': 'HR Incentive Cancelled'},
        'HR_SETTINGS_UPDATED': {'ar': 'تحديث إعدادات الموارد البشرية', 'en': 'HR Settings Updated'},
        'ORG_STRUCTURE_UPDATED': {'ar': 'تحديث الهيكل التنظيمي للموارد البشرية', 'en': 'HR Org Structure Updated'},
        'ROLE_SALARY_DEFAULT_UPDATED': {'ar': 'تحديث الراتب الافتراضي للدور', 'en': 'Role Salary Default Updated'},
        'COMPANY_POLICY_CATEGORY_CREATED': {'ar': 'إنشاء تصنيف لائحة شركة', 'en': 'Policy Category Created'},
        'COMPANY_POLICY_CATEGORY_UPDATED': {'ar': 'تعديل تصنيف لائحة شركة', 'en': 'Policy Category Updated'},
        'COMPANY_POLICY_CATEGORY_DELETED': {'ar': 'حذف تصنيف لائحة شركة', 'en': 'Policy Category Deleted'},
        'COMPANY_POLICY_CREATED': {'ar': 'إنشاء بند لائحة شركة', 'en': 'Policy Item Created'},
        'COMPANY_POLICY_UPDATED': {'ar': 'تعديل بند لائحة شركة', 'en': 'Policy Item Updated'},
        'REPORT_EXPORTED': {'ar': 'تصدير تقرير', 'en': 'Report Exported'},
        'PAYROLL_DRAFT_GENERATED': {'ar': 'إنشاء مسودة كشف مرتبات', 'en': 'Payroll Draft Generated'},
        'PAYROLL_DRAFT_SYNCED': {'ar': 'مزامنة مسودة كشف مرتبات', 'en': 'Payroll Draft Synced'},
        'PAYROLL_ENTRY_UPDATED': {'ar': 'تعديل مسودة قسيمة راتب', 'en': 'Payroll Draft Entry Updated'},
        'PAYROLL_DRAFT_DELETED': {'ar': 'حذف مسودة كشف مرتبات', 'en': 'Payroll Draft Deleted'},
        'PAYROLL_SUBMITTED': {'ar': 'تقديم كشف مرتبات للاعتماد', 'en': 'Payroll Submitted'},
        'PAYROLL_APPROVED': {'ar': 'اعتماد وترحيل كشف المرتبات', 'en': 'Payroll Approved'},
        'PAYROLL_PAID': {'ar': 'صرف مرتبات العاملين', 'en': 'Payroll Paid'},
        'PAYROLL_REVERSED': {'ar': 'عكس كشف مرتبات', 'en': 'Payroll Reversed'},
        'PAYROLL_DELETED': {'ar': 'حذف كشف مرتبات وعكس آثاره', 'en': 'Payroll Run Deleted'},
        'EOS_SETTLEMENT_POSTED': {'ar': 'تسوية نهاية خدمة موظف', 'en': 'End of Service Settlement Posted'},

        # Areas
        'AREA_CREATED': {'ar': 'إنشاء منطقة جغرافية', 'en': 'Area Created'},
        'AREA_UPDATED': {'ar': 'تعديل منطقة جغرافية', 'en': 'Area Updated'},
        'AREA_DELETED': {'ar': 'حذف منطقة جغرافية', 'en': 'Area Deleted'},

        # Settings & Data Operations
        'SETTINGS_UPDATED': {'ar': 'تحديث إعدادات النظام', 'en': 'Settings Updated'},
        'BULK_IMPORT': {'ar': 'عملية استيراد جماعي', 'en': 'Bulk Import'},
        'BULK_EXPORT': {'ar': 'عملية تصدير بيانات', 'en': 'Bulk Export'},

        # Generic & Legacy Action Codes
        'create': {'ar': 'إنشاء سجل', 'en': 'Create'},
        'CREATE': {'ar': 'إنشاء سجل', 'en': 'Create'},
        'update': {'ar': 'تعديل سجل', 'en': 'Update'},
        'UPDATE': {'ar': 'تعديل سجل', 'en': 'Update'},
        'edit': {'ar': 'تعديل سجل', 'en': 'Edit'},
        'EDIT': {'ar': 'تعديل سجل', 'en': 'Edit'},
        'delete': {'ar': 'حذف سجل', 'en': 'Delete'},
        'DELETE': {'ar': 'حذف سجل', 'en': 'Delete'},
        'toggle': {'ar': 'تغيير حالة', 'en': 'Toggle Status'},
        'TOGGLE': {'ar': 'تغيير حالة', 'en': 'Toggle Status'},
        'approve': {'ar': 'اعتماد وموافقة', 'en': 'Approve'},
        'APPROVE': {'ar': 'اعتماد وموافقة', 'en': 'Approve'},
        'reject': {'ar': 'رفض', 'en': 'Reject'},
        'REJECT': {'ar': 'رفض', 'en': 'Reject'},
    }

    ACTION_CHOICES = [
        ('LOGIN', 'تسجيل دخول ناجح'),
        ('LOGOUT', 'تسجيل خروج'),
        ('LOGIN_FAILED', 'فشل تسجيل الدخول'),
        ('ROLE_CREATED', 'إنشاء دور صلاحيات'),
        ('ROLE_UPDATED', 'تعديل دور وصلاحيات'),
        ('ROLE_DELETED', 'حذف دور صلاحيات'),
        ('ROLE_DUPLICATED', 'استنساخ دور صلاحيات'),
        ('USER_CREATED', 'إنشاء حساب مستخدم جديد'),
        ('USER_UPDATED', 'تعديل بيانات أو دور المستخدم'),
        ('USER_ROLE_CHANGED', 'تغيير الدور الوظيفي للمستخدم'),
        ('USER_STATUS_TOGGLED', 'تفعيل/تعطيل حساب مستخدم'),
        ('USER_PASSWORD_RESET', 'إعادة تعيين كلمة المرور'),
        ('USER_BYPASS_LOCATION_TOGGLED', 'تعديل صلاحية تجاوز التحقق من الموقع'),
        ('PERMISSIONS_SEEDED', 'تهيئة وتحديث مصفوفة الصلاحيات'),
        ('CONTACT_CREATED', 'إنشاء جهة اتصال جديدة'),
        ('CONTACT_UPDATED', 'تعديل بيانات جهة الاتصال'),
        ('CONTACT_DELETED', 'حذف جهة اتصال'),
        ('CONTACT_UDF_UPDATED', 'تعديل الحقول المخصصة (UDF)'),
        ('TODO_CREATED', 'إنشاء مهمة (Todo)'),
        ('TODO_TOGGLED', 'تغيير حالة مهمة (Todo)'),
        ('TODO_DELETED', 'حذف مهمة (Todo)'),
        ('ACTIVITY_LOGGED', 'تسجيل نشاط جهة اتصال'),
        ('VISIT_CREATED', 'إنشاء زيارة ميدانية'),
        ('VISIT_APPROVED', 'اعتماد زيارة ميدانية'),
        ('VISIT_REJECTED', 'رفض زيارة ميدانية'),
        ('VISIT_STARTED', 'بدء الزيارة (Check-in)'),
        ('VISIT_COMPLETED', 'إنهاء الزيارة (Check-out)'),
        ('VISIT_DELETED', 'حذف زيارة غير منتهية'),
        ('VISIT_ANSWERS_SAVED', 'حفظ إجابات استبيان الزيارة'),
        ('VISIT_ANSWERS_UPDATED', 'تعديل إجابات استبيان الزيارة'),
        ('TEMPLATE_CREATED', 'إنشاء قالب زيارة'),
        ('TEMPLATE_UPDATED', 'تعديل قالب زيارة'),
        ('TEMPLATE_DELETED', 'حذف قالب زيارة'),
        ('PRODUCT_CREATED', 'إنشاء منتج جديد'),
        ('PRODUCT_UPDATED', 'تعديل بيانات المنتج'),
        ('STOCK_ADJUSTMENT', 'تسوية مخزنية'),
        ('STOCK_TRANSFER_REQUEST', 'طلب تحويل مخزني'),
        ('STOCK_TRANSFER_APPROVED', 'اعتماد تحويل مخزني'),
        ('SALES_ORDER_CREATED', 'إنشاء أمر بيع'),
        ('SALES_ORDER_UPDATED', 'تعديل أمر بيع'),
        ('SALES_ORDER_APPROVED', 'اعتماد أمر بيع'),
        ('SALES_ORDER_REJECTED', 'رفض أمر بيع'),
        ('SALES_ORDER_INVOICED', 'إصدار فاتورة أمر بيع'),
        ('SALES_ORDER_CANCELLED', 'إلغاء أمر بيع'),
        ('SALES_ORDER_DELETED', 'حذف أمر بيع'),
        ('SALES_RETURN_CREATED', 'إنشاء مرتجع مبيعات'),
        ('SALES_RETURN_UPDATED', 'تعديل مرتجع مبيعات'),
        ('SALES_RETURN_APPROVED', 'اعتماد مرتجع مبيعات'),
        ('SALES_RETURN_SETTLED', 'تسوية وترحيل مرتجع مبيعات'),
        ('SALES_RETURN_CANCELLED', 'إلغاء مرتجع مبيعات'),
        ('SALES_RETURN_DELETED', 'حذف مرتجع مبيعات'),
        ('PURCHASE_ORDER_CREATED', 'إنشاء أمر مشتريات'),
        ('PURCHASE_ORDER_UPDATED', 'تعديل أمر مشتريات'),
        ('PURCHASE_ORDER_APPROVED', 'اعتماد أمر مشتريات'),
        ('PURCHASE_ORDER_REJECTED', 'رفض أمر مشتريات'),
        ('PURCHASE_ORDER_PICKED', 'استلام بضاعة أمر مشتريات بالمخزن'),
        ('PURCHASE_ORDER_SETTLED', 'ترحيل أمر مشتريات للحسابات (الفوترة)'),
        ('PURCHASE_ORDER_CANCELLED', 'إلغاء أمر مشتريات'),
        ('PURCHASE_ORDER_SPLIT', 'تقسيم أمر مشتريات'),
        ('PURCHASE_ORDER_DELETED', 'حذف أمر مشتريات'),
        ('PURCHASE_RETURN_CREATED', 'إنشاء مرتجع مشتريات'),
        ('PURCHASE_RETURN_UPDATED', 'تعديل مرتجع مشتريات'),
        ('PURCHASE_RETURN_APPROVED', 'اعتماد مرتجع مشتريات'),
        ('PURCHASE_RETURN_DELIVERED', 'صرف مرتجع مشتريات من المخزن'),
        ('PURCHASE_RETURN_SETTLED', 'ترحيل مرتجع مشتريات للحسابات'),
        ('PURCHASE_RETURN_CANCELLED', 'إلغاء مرتجع مشتريات'),
        ('PURCHASE_RETURN_DELETED', 'حذف مرتجع مشتريات'),
        ('TREASURY_RECEIPT', 'سند قبض / تحصيل نقدية'),
        ('TREASURY_PAYMENT', 'سند صرف نقدية'),
        ('VENDOR_PAYMENT_CREATED', 'تسجيل سند صرف لمورد'),
        ('COLLECTION_CREATED', 'تسجيل سند تحصيل من عميل'),
        ('TREASURY_TRANSFER', 'تحويل بين الخزن'),
        ('AREA_CREATED', 'إنشاء منطقة جغرافية'),
        ('AREA_UPDATED', 'تعديل منطقة جغرافية'),
        ('AREA_DELETED', 'حذف منطقة جغرافية'),
        ('SETTINGS_UPDATED', 'تحديث إعدادات النظام'),
        ('STORAGE_SETTINGS_UPDATED', 'تحديث إعدادات وحاسبة التخزين السحابي (R2)'),
        ('ATTACHMENT_UPLOADED', 'رفع مرفق معاملة'),
        ('ATTACHMENT_DELETED', 'حذف مرفق معاملة'),
        ('PDF_GENERATED', 'إصدار مستند / كشف حساب PDF'),
        ('BULK_IMPORT', 'عملية استيراد جماعي'),
        ('BULK_EXPORT', 'عملية تصدير بيانات'),
    ]

    actor = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='security_actions_performed', verbose_name="المسؤول المنفذ"
    )
    module = models.CharField(max_length=50, default='accounts', choices=MODULE_CHOICES, db_index=True, verbose_name="الموديول / النظام")
    action_type = models.CharField(max_length=100, db_index=True, verbose_name="نوع العملية")
    record_id = models.CharField(max_length=100, blank=True, db_index=True, verbose_name="معرف السجل")
    record_name = models.CharField(max_length=255, blank=True, verbose_name="اسم السجل / المرجع")
    target_user = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='security_events_targeted', verbose_name="المستخدم المستهدف"
    )
    target_role = models.ForeignKey(
        Role, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='audit_logs', verbose_name="الدور المستهدف"
    )
    description = models.TextField(verbose_name="تفاصيل العملية")
    previous_values = models.JSONField(null=True, blank=True, verbose_name="القيم السابقة")
    new_values = models.JSONField(null=True, blank=True, verbose_name="القيم الجديدة")
    status = models.CharField(max_length=20, default='SUCCESS', choices=STATUS_CHOICES, db_index=True, verbose_name="الحالة")
    reason = models.TextField(blank=True, verbose_name="السبب / الملاحظات")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="عنوان IP")
    user_agent = models.TextField(blank=True, verbose_name="متصفح العميل")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="تاريخ ووقت العملية")

    class Meta:
        verbose_name = "سجل تدقيق أمني وعملياتي"
        verbose_name_plural = "سجلات التدقيق الشامل"
        ordering = ['-created_at']

    def __str__(self):
        actor_name = self.actor.name or self.actor.username if self.actor else "النظام"
        return f"[{self.get_module_display()} - {self.action_type}] بواسطة {actor_name} في {self.created_at.strftime('%Y-%m-%d %H:%M')}"

    @property
    def action(self):
        return self.action_type

    @property
    def user(self):
        return self.actor

    @classmethod
    def get_label_for_action(cls, code, lang='ar'):
        """Classmethod returning human-readable label for any action code with clean fallback."""
        if not code:
            return 'عملية غير محددة' if lang == 'ar' else 'Unspecified Operation'
        c = str(code).strip()
        match = cls.ACTION_LABELS.get(c) or cls.ACTION_LABELS.get(c.upper()) or cls.ACTION_LABELS.get(c.lower())
        if match:
            return match.get(lang, match.get('ar', c))
        # Formatted fallback for unknown codes
        clean = c.replace('_', ' ').strip().title()
        return f"عملية ({clean})" if lang == 'ar' else clean

    def get_action_type_display(self, lang='ar'):
        """
        Instance method returning localized human-readable label.
        Ensures template tags {{ log.get_action_type_display }} always produce clear text.
        """
        return self.get_label_for_action(self.action_type, lang=lang)

    @property
    def action_type_display(self):
        return self.get_action_type_display('ar')

    @property
    def action_type_display_en(self):
        return self.get_action_type_display('en')


class UserSettings(models.Model):
    """
    Global configuration for user provisioning and representative resources.
    Controls automatic creation of default warehouses and treasuries for representatives.
    """
    auto_create_rep_warehouse = models.BooleanField(
        default=True,
        verbose_name="إنشاء مخزن تلقائياً لكل مندوب عند التسجيل"
    )
    auto_create_rep_treasury = models.BooleanField(
        default=True,
        verbose_name="إنشاء خزنة / عهدة نقدية تلقائياً لكل مندوب عند التسجيل"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "إعدادات المستخدمين"
        verbose_name_plural = "إعدادات المستخدمين"

    def __str__(self):
        return "إعدادات المستخدمين"

    @classmethod
    def get_settings(cls):
        from master_data.services import SettingsService
        return SettingsService.get_user_settings()




