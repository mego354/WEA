from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator, RegexValidator
from django.utils import timezone


def default_duplicate_visit_account_types():
    return ["Clinic", "Polyclinic"]


class Area(models.Model):
    AREA_TYPES = [
        ('governorate', 'محافظة'),
        ('subarea', 'منطقة / مركز'),
    ]

    code = models.CharField(max_length=20, unique=True, verbose_name="كود المنطقة")
    name = models.CharField(max_length=150, verbose_name="اسم المنطقة")
    name_en = models.CharField(max_length=150, blank=True, verbose_name="اسم المنطقة (en)")
    area_type = models.CharField(max_length=20, choices=AREA_TYPES, default='subarea', verbose_name="نوع المنطقة")
    is_company_area = models.BooleanField(default=False, verbose_name="منطقة إدارية داخلية للشركة")
    parent = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='subareas', verbose_name="المنطقة الأب / المحافظة")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "منطقة جغرافية"
        verbose_name_plural = "المناطق الجغرافية"
        ordering = ['code']

    def clean(self):
        from django.core.exceptions import ValidationError
        if self.parent_id:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({'parent': "لا يمكن تعيين المنطقة كأب لنفسها."})
            visited = {self.pk} if self.pk else set()
            curr = self.parent
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'parent': "تم اكتشاف حلقة دائرية في تسلسل المناطق الجغرافية."})
                visited.add(curr.pk)
                curr = curr.parent

    def __str__(self):
        if self.parent:
            return f"{self.name} ({self.parent.name})"
        return self.name


class CompanyProfile(models.Model):
    company_name = models.CharField(max_length=200, default="اسم الشركة", verbose_name="اسم الشركة")
    short_name = models.CharField(max_length=60, blank=True, default="", verbose_name="الاسم المختصر")
    tagline = models.CharField(max_length=200, blank=True, default="", verbose_name="الشعار الوصفي للنظام")
    logo = models.ImageField(upload_to="branding/", null=True, blank=True, verbose_name="شعار الشركة")
    commercial_registry = models.CharField(max_length=100, blank=True, default="", verbose_name="السجل التجاري")
    tax_id = models.CharField(max_length=100, blank=True, default="", verbose_name="البطاقة الضريبية")
    phone = models.CharField(max_length=100, blank=True, default="", verbose_name="أرقام الهاتف")
    address = models.TextField(blank=True, default="", verbose_name="العنوان الرئيسي")
    email = models.EmailField(blank=True, default="", verbose_name="البريد الإلكتروني الرسمي")
    currency = models.CharField(max_length=10, default="EGP", verbose_name="العملة الرسمية")
    currency_symbol = models.CharField(max_length=16, default="ج.م", verbose_name="رمز العملة")
    primary_color = models.CharField(
        max_length=7,
        default="#0d9488",
        validators=[RegexValidator(r'^#[0-9A-Fa-f]{6}$', message="يرجى إدخال لون صالح بصيغة #RRGGBB.")],
        verbose_name="اللون الرئيسي للنظام",
    )
    export_prefix = models.CharField(max_length=30, default="ERP", verbose_name="بادئة ملفات التصدير")
    country_code = models.CharField(max_length=4, default="EG", verbose_name="كود الدولة")
    phone_country_code = models.CharField(max_length=8, default="+20", verbose_name="مفتاح الهاتف الدولي")
    login_domain_suffix = models.CharField(max_length=100, blank=True, default="", verbose_name="نطاق البريد التلقائي لتسجيل الدخول")
    week_start_day = models.PositiveSmallIntegerField(
        default=5,
        validators=[MinValueValidator(0), MaxValueValidator(6)],
        verbose_name="يوم بداية الأسبوع",
    )
    default_timezone = models.CharField(max_length=64, default="Africa/Cairo", verbose_name="المنطقة الزمنية الافتراضية")
    enable_pharma_fields = models.BooleanField(
        default=True,
        verbose_name="تفعيل حقول القطاع الدوائي والطبي (التخصص، KOL، تصنيف العملاء)",
    )
    default_branch = models.ForeignKey(
        'hr.CompanyBranch',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='+',
        verbose_name="الفرع الافتراضي للشركة",
    )
    
    # Global Inventory & FEFO Policies (active — wired into InventoryLotService & InventoryMemoService)
    use_batch_number = models.BooleanField(default=True, verbose_name="تفعيل أرقام التشغيل (Batches / FEFO)")
    use_expiry_date = models.BooleanField(default=True, verbose_name="تفعيل تواريخ الصلاحية ومنع صرف المنتهي (FEFO)")
    is_batch_mandatory = models.BooleanField(default=False, verbose_name="رقم التشغيل إلزامي")
    is_expiry_mandatory = models.BooleanField(default=False, verbose_name="تاريخ الصلاحية إلزامي")
    unclassified_report_group_default_selected = models.BooleanField(
        default=True,
        verbose_name="تحديد مجموعة (أنواع أخرى غير مصنفة) افتراضياً في التقارير",
    )

    # DEPRECATED (no-op): Warehouse operational permissions are governed exclusively by Role Settings
    roles_can_stock_in = models.ManyToManyField(
        'accounts.Role',
        blank=True,
        related_name='roles_stock_in',
        verbose_name="الأدوار المصرح لها بإذن إضافة مخزني"
    )
    roles_can_stock_out = models.ManyToManyField(
        'accounts.Role',
        blank=True,
        related_name='roles_stock_out',
        verbose_name="الأدوار المصرح لها بإذن صرف مخزني"
    )
    roles_can_transfer = models.ManyToManyField(
        'accounts.Role',
        blank=True,
        related_name='roles_transfer',
        verbose_name="الأدوار المصرح لها بالتحويل بين المخازن"
    )

    class Meta:
        verbose_name = "بيانات وإعدادات الشركة"
        verbose_name_plural = "بيانات وإعدادات الشركة"

    def __str__(self):
        return self.company_name

    def get_brand_initials(self) -> str:
        """Return a short neutral monogram derived from short_name or company_name."""
        short = (self.short_name or "").strip()
        if short:
            return short[:3].upper() if short.isascii() else short[:2]
        name = (self.company_name or "").strip()
        if not name:
            return "ERP"
        words = [w for w in name.split() if w]
        if len(words) >= 2 and all(w[0].isascii() for w in words[:2]):
            return (words[0][0] + words[1][0]).upper()
        return name[:2].upper() if name[0].isascii() else name[:1]

    def get_brand_palette(self) -> dict:
        from .formatting import build_brand_palette
        return build_brand_palette(self.primary_color)

    @classmethod
    def get_settings(cls):
        from .services import SettingsService
        return SettingsService.get_company_profile()


class LocationSettings(models.Model):
    tolerance = models.PositiveIntegerField(default=300, verbose_name="سماحية الموقع (متر)")
    # DEPRECATED (no-op): retained for existing DB schema compatibility
    max_verified_accuracy = models.PositiveIntegerField(default=50, verbose_name="الحد الأقصى للدقة المحققة (متر)")
    max_verified_warn_accuracy = models.PositiveIntegerField(default=100, verbose_name="الحد الأقصى للدقة المحققة مع التحذير (متر)")
    auto_start_location_tracking_service = models.BooleanField(default=True, verbose_name="تشغيل تلقائي لمتابعة الموقع")
    auto_set_customer_location_in_visit = models.BooleanField(default=True, verbose_name="حفظ موقع العميل بشكل تلقائي مع أول زيارة")
    
    # Active visit verification toggle (other verify_* flags below are DEPRECATED no-ops)
    verify_visits = models.BooleanField(default=True, verbose_name="التحقق من موقع الزيارات")
    verify_sales_orders = models.BooleanField(default=False, verbose_name="التحقق من موقع أوامر البيع")
    verify_sales_returns = models.BooleanField(default=False, verbose_name="التحقق من موقع المرتجعات")
    verify_collections = models.BooleanField(default=False, verbose_name="التحقق من موقع التحصيلات")
    verify_purchase_orders = models.BooleanField(default=False, verbose_name="التحقق من موقع أوامر الشراء")
    verify_purchase_returns = models.BooleanField(default=False, verbose_name="التحقق من موقع أوامر إرجاع الشراء")

    # DEPRECATED (no-op) legacy flags except require_manager_approval_for_agreements (active)
    allow_all_users_to_create_visits = models.BooleanField(
        default=False,
        verbose_name="السماح لجميع المستخدمين بإنشاء الزيارات (مخططة أو غير مخططة)"
    )
    require_manager_approval_for_visits = models.BooleanField(
        default=True,
        verbose_name="طلب موافقة المدير للزيارات لغير المدراء"
    )
    allow_visit_deletion_before_end = models.BooleanField(
        default=True,
        verbose_name="السماح بحذف الزيارات غير المنتهية للمصرح لهم"
    )
    allow_all_users_to_create_agreements = models.BooleanField(
        default=False,
        verbose_name="السماح لجميع المستخدمين بإنشاء الاتفاقيات"
    )
    require_manager_approval_for_agreements = models.BooleanField(
        default=True,
        verbose_name="طلب موافقة المدير للاتفاقيات لغير المدراء"
    )

    # Configurable Product Suggestions (Requirement)
    enable_product_suggestions = models.BooleanField(
        default=True,
        verbose_name="تفعيل اقتراح المنتجات في الزيارات"
    )
    suggested_products = models.ManyToManyField(
        'catalog.Product',
        blank=True,
        related_name='location_suggested_products',
        limit_choices_to={'is_active': True, 'sellable': True},
        verbose_name="المنتجات المقترحة للزيارات"
    )

    # Distance Validation & Bypass Governance Settings
    allow_template_distance_override = models.BooleanField(
        default=True,
        verbose_name="السماح لقوالب الزيارات بتجاوز سماحية المسافة الافتراضية"
    )
    verify_unplanned_visit_distance = models.BooleanField(
        default=True,
        verbose_name="التحقق من مسافة الزيارات غير المخططة عند الإنشاء"
    )
    verify_end_visit_distance = models.BooleanField(
        default=True,
        verbose_name="التحقق من المسافة عند إنهاء الزيارة"
    )
    bypass_reason_mandatory = models.BooleanField(
        default=False,
        verbose_name="إلزامية ذكر السبب عند تجاوز المسافة للمصرح لهم"
    )
    distance_bypass_requires_approval = models.BooleanField(
        default=True,
        verbose_name="تجاوز المسافة لغير المصرح لهم يتطلب اعتماد المدير"
    )
    roles_can_bypass_distance_creation = models.ManyToManyField(
        'accounts.Role',
        blank=True,
        related_name='location_settings_bypass_creation',
        verbose_name="الأدوار المصرح لها بتجاوز المسافة عند الإنشاء بدون اعتماد"
    )
    roles_can_bypass_distance_ending = models.ManyToManyField(
        'accounts.Role',
        blank=True,
        related_name='location_settings_bypass_ending',
        verbose_name="الأدوار المصرح لها بتجاوز المسافة عند الإنهاء بدون اعتماد"
    )

    # GPS Bypass Leadership Notification Toggles (only End Visit enabled by default)
    notify_on_gps_bypass_start_unplanned = models.BooleanField(
        default=False,
        verbose_name="إشعار القادة عند تجاوز GPS لبدء زيارة غير مخططة",
    )
    notify_on_gps_bypass_start_planned = models.BooleanField(
        default=False,
        verbose_name="إشعار القادة عند تجاوز GPS لبدء زيارة مخططة",
    )
    notify_on_gps_bypass_end = models.BooleanField(
        default=True,
        verbose_name="إشعار القادة عند تجاوز GPS لإنهاء الزيارة",
    )

    # Duplicate Visit Confirmation Settings
    duplicate_visit_window_days = models.PositiveIntegerField(
        default=7,
        validators=[MinValueValidator(1), MaxValueValidator(365)],
        verbose_name="فترة كشف الزيارة المكررة (أيام)",
        help_text="عدد الأيام (نظرة خلفية شاملة يوم الزيارة، افتراضياً 7 أيام = [D-6, D]).",
    )
    duplicate_visit_account_types = models.JSONField(
        default=default_duplicate_visit_account_types,
        blank=True,
        verbose_name="أنواع الحسابات الخاضعة لتأكيد الزيارة المكررة",
        help_text="قائمة بأنواع الحسابات (مثل Clinic, Polyclinic). القائمة الفارغة تعطل تنبيه التكرار.",
    )
    notify_on_duplicate_visit_confirmed = models.BooleanField(
        default=True,
        verbose_name="إشعار القادة عند تأكيد إنشاء زيارة مكررة",
    )

    def get_effective_tolerance(self, template=None) -> int:
        """
        Determine the allowed distance threshold dynamically:
        - Uses template's special_tolerance if allow_template_distance_override is True
          and the template has custom distance settings configured.
        - Otherwise falls back to default tolerance configured in LocationSettings.
        """
        default_tol = int(self.tolerance or 300)
        if self.allow_template_distance_override and template is not None:
            special = getattr(template, 'special_tolerance', None)
            has_special = getattr(template, 'has_special_location_settings', False) or (
                special is not None and int(special) > 0 and int(special) != 300
            )
            if has_special and special is not None and int(special) > 0:
                return int(special)
        return default_tol

    GPS_VALIDATION_PERMISSION_MAP = {
        'start_unplanned': 'activities:visits/bypass_gps_start_unplanned',
        'create': 'activities:visits/bypass_gps_start_unplanned',
        'start_planned': 'activities:visits/bypass_gps_start_planned',
        'start': 'activities:visits/bypass_gps_start_planned',
        'end': 'activities:visits/bypass_gps_end',
    }

    def can_user_bypass_gps(self, user, validation_point: str) -> bool:
        """
        Check if user is authorized to bypass GPS distance validation for one specific
        validation point: 'start_unplanned', 'start_planned', or 'end'.
        Fails closed on unknown validation points.
        """
        if not user or not getattr(user, 'is_authenticated', False) or not getattr(user, 'is_active', True):
            return False
        perm_codename = self.GPS_VALIDATION_PERMISSION_MAP.get(validation_point)
        if not perm_codename:
            return False
        if getattr(user, 'is_superuser', False) or getattr(user, 'is_super_admin', False):
            return True
        from accounts.permissions import has_perm_or_admin
        return has_perm_or_admin(user, perm_codename)

    def can_user_bypass_without_approval(self, user, stage: str = 'end', is_planned: bool = True) -> bool:
        """
        Backward-compatible wrapper around can_user_bypass_gps().
        Maps (stage, is_planned) strictly to one of the 3 independent GPS bypass permissions.
        """
        if stage in ('start_unplanned', 'create') or (stage == 'start' and not is_planned):
            return self.can_user_bypass_gps(user, 'start_unplanned')
        if stage in ('start_planned', 'start'):
            return self.can_user_bypass_gps(user, 'start_planned')
        if stage == 'end':
            return self.can_user_bypass_gps(user, 'end')
        return False

    def can_user_delete_visit(self, user) -> bool:
        """
        Check if user is permitted to delete an unended visit strictly via RBAC
        permissions (`activities:visits/delete`). Decoupled from LocationSettings.
        """
        if not user or not getattr(user, 'is_authenticated', False):
            return False
        from accounts.permissions import has_perm_or_admin
        return has_perm_or_admin(user, 'activities:visits/delete')

    def get_eligible_suggested_products(self):
        """Returns suggested products strictly filtered to active, sellable products."""
        if not self.enable_product_suggestions:
            from catalog.models import Product
            return Product.objects.none()
        return self.suggested_products.filter(is_active=True, sellable=True).order_by('name')

    class Meta:
        verbose_name = "إعدادات الموقع والزيارات"
        verbose_name_plural = "إعدادات الموقع والزيارات"

    def __str__(self):
        return f"Location Settings (Tolerance: {self.tolerance}m)"

    @classmethod
    def get_settings(cls):
        from .services import SettingsService
        return SettingsService.get_location_settings()


class ExpenseType(models.Model):
    EXPENSE_CATEGORIES = [
        ('general', 'مصروفات عامة'),
        ('visit', 'مصروفات للزيارات فقط'),
    ]

    name = models.CharField(max_length=150, verbose_name="الاسم بالعربية")
    name_en = models.CharField(max_length=150, blank=True, verbose_name="الاسم بالإنجليزية")
    category = models.CharField(max_length=20, choices=EXPENSE_CATEGORIES, default='general', verbose_name="نوع المصروف")
    unit = models.CharField(max_length=50, blank=True, default='الوحدة', verbose_name="الوحدة")
    gl_account = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='expense_types', verbose_name="الحساب المحاسبي المرتبط"
    )
    display_order = models.PositiveIntegerField(default=0, verbose_name="ترتيب العرض")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "نوع مصروف"
        verbose_name_plural = "انواع المصروفات"
        ordering = ['id']

    def __str__(self):
        if self.name_en:
            return f"{self.name} {self.name_en}"
        return self.name


class TicketType(models.Model):
    name = models.CharField(max_length=100, verbose_name="نوع المهمة")
    is_default = models.BooleanField(default=False, verbose_name="افتراضي")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "نوع مهمة"
        verbose_name_plural = "انواع المهام"
        ordering = ['-is_default', 'id']

    def __str__(self):
        return self.name


class ApprovalRequestType(models.Model):
    name = models.CharField(max_length=100, verbose_name="نوع الموافقة")
    is_default = models.BooleanField(default=False, verbose_name="افتراضي")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "نوع موافقة"
        verbose_name_plural = "انواع الموافقات"
        ordering = ['-is_default', 'id']

    def __str__(self):
        return self.name


class AgreementType(models.Model):
    name = models.CharField(max_length=100, verbose_name="نوع الاتفاقية")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "نوع اتفاقية"
        verbose_name_plural = "انواع الاتفاقيات"
        ordering = ['id']

    def __str__(self):
        return self.name


class SalesSettings(models.Model):
    TAX_MODES = [
        ('optional', 'اختياري'),
        ('mandatory', 'إلزامي'),
        ('exempt', 'معفى'),
    ]

    PACKAGING_UNITS = [
        ('box', 'علبة'),
        ('strip', 'شريط'),
        ('piece', 'قطعة'),
        ('carton', 'كرتونة'),
    ]

    CREDIT_LIMIT_MODES = [
        ('off', 'معطّل (لا يتم التحقق)'),
        ('warn', 'تحذير فقط دون منع'),
        ('block', 'منع إنشاء وتعديل الأمر عند التجاوز'),
    ]

    # DEPRECATED (no-op): retained for existing DB schema compatibility
    require_verification_manager = models.BooleanField(default=False, verbose_name="مسؤول التحقيق مطلوب في أمر البيع")
    auto_invoice_on_dispatch = models.BooleanField(default=True, verbose_name="عمل فاتورة بشكل تلقائي عند الاخراج من المخزن")
    auto_invoice_on_return = models.BooleanField(default=True, verbose_name="عمل فاتورة بشكل تلقائي عند الارجاع الى المخزن")
    collect_payment_on_invoicing = models.BooleanField(default=True, verbose_name="تحصيل الدفعة عند فوترة الطلب")
    auto_link_accounting_on_collection = models.BooleanField(default=True, verbose_name="ربط بالحسابات تلقائي عند إنشاء التحصيل")
    use_receipt_books = models.BooleanField(default=False, verbose_name="استخدم دفاتر إيصالات التحصيلات")
    auto_close_cash_collection = models.BooleanField(default=True, verbose_name="غلق تلقائي لطلب التحصيل النقدي")
    auto_close_collection_on_full_payment = models.BooleanField(default=True, verbose_name="غلق تلقائي لطلب التحصيل عند السداد كاملا")

    tax_mode = models.CharField(max_length=20, choices=TAX_MODES, default='optional', verbose_name="نمط الضريبة")
    default_packaging_unit = models.CharField(max_length=20, choices=PACKAGING_UNITS, default='box', verbose_name="حجم التعبئة الافتراضي")
    print_template = models.CharField(max_length=100, default='standard', verbose_name="قالب الطباعة")

    # Active sales workflow & credit controls
    enforce_customer_credit_limit = models.CharField(
        max_length=10,
        choices=CREDIT_LIMIT_MODES,
        default='off',
        verbose_name="سياسة التحقق من الحد الائتماني للعميل",
    )
    # DEPRECATED (no-op): governed by Role Settings permissions
    allow_all_users_to_create = models.BooleanField(
        default=False,
        verbose_name="السماح لجميع المستخدمين بإنشاء أوامر البيع"
    )
    require_manager_approval = models.BooleanField(
        default=True,
        verbose_name="طلب موافقة المدير إذا لم يكن المنشئ مديراً أو أعلى"
    )
    apply_stock_on_submission = models.BooleanField(
        default=False,
        verbose_name="تطبيق أثر المخزون فور تقديم الطلب (قبل الاعتماد)",
    )
    apply_financial_on_submission = models.BooleanField(
        default=False,
        verbose_name="تطبيق الأثر المالي فور تقديم الطلب (قبل الاعتماد)",
    )

    class Meta:
        verbose_name = "إعدادات المبيعات"
        verbose_name_plural = "إعدادات المبيعات"

    def __str__(self):
        return "إعدادات المبيعات"

    @classmethod
    def get_settings(cls):
        from .services import SettingsService
        return SettingsService.get_sales_settings()


class PurchaseSettings(models.Model):
    TAX_MODES = [
        ('optional', 'اختياري'),
        ('mandatory', 'إلزامي'),
        ('exempt', 'معفى'),
    ]

    PACKAGING_UNITS = [
        ('piece', 'قطعة'),
        ('box', 'علبة'),
        ('carton', 'كرتونة'),
    ]

    # DEPRECATED (no-op): retained for existing DB schema compatibility
    auto_invoice_on_dispatch = models.BooleanField(default=True, verbose_name="عمل فاتورة بشكل تلقائى عند الاخراج من المخزن")
    auto_invoice_on_return = models.BooleanField(default=True, verbose_name="عمل فاتورة بشكل تلقائى عند الارجاع الى المخزن")
    collect_payment_on_invoicing = models.BooleanField(default=False, verbose_name="تحصيل الدفعة عند فوترة الطلب")
    auto_link_accounting_on_payment = models.BooleanField(default=True, verbose_name="ربط بالحسابات تلقائى عند إنشاء المدفوعات")
    auto_close_cash_payment = models.BooleanField(default=True, verbose_name="إغلاق تلقائي لطلبات الدفع النقدي")
    auto_close_payment_on_full_settlement = models.BooleanField(default=True, verbose_name="إغلاق تلقائي لطلبات الدفع عند السداد كاملا")

    tax_mode = models.CharField(max_length=20, choices=TAX_MODES, default='optional', verbose_name="نمط الضريبة")
    default_packaging_unit = models.CharField(max_length=20, choices=PACKAGING_UNITS, default='piece', verbose_name="حجم التعبئة الافتراضي")

    # DEPRECATED (no-op): governed by Role Settings permissions
    allow_all_users_to_create = models.BooleanField(
        default=False,
        verbose_name="السماح لجميع المستخدمين بإنشاء أوامر الشراء"
    )
    require_manager_approval = models.BooleanField(
        default=True,
        verbose_name="طلب موافقة المدير إذا لم يكن المنشئ مديراً أو أعلى"
    )
    apply_stock_on_submission = models.BooleanField(
        default=False,
        verbose_name="تطبيق أثر المخزون فور تقديم الطلب (قبل الاعتماد)",
    )
    apply_financial_on_submission = models.BooleanField(
        default=False,
        verbose_name="تطبيق الأثر المالي فور تقديم الطلب (قبل الاعتماد)",
    )

    class Meta:
        verbose_name = "إعدادات المشتريات"
        verbose_name_plural = "إعدادات المشتريات"

    def __str__(self):
        return "إعدادات المشتريات"

    @classmethod
    def get_settings(cls):
        from .services import SettingsService
        return SettingsService.get_purchase_settings()


class ContactFieldSetting(models.Model):
    SECTIONS = [
        ('header', 'Info card header'),
        ('subheader', 'Info card subheader'),
        ('basic', 'المعلومات الأساسية'),
    ]

    FIELD_TYPES = [
        ('text', 'نص قصير (Text)'),
        ('textarea', 'نص متعدد الأسطر (Textarea)'),
        ('number', 'رقم (Number)'),
        ('date', 'تاريخ (Date)'),
        ('boolean', 'نعم / لا (Boolean)'),
        ('single_choice', 'اختيار مفرد (Single Choice)'),
        ('multi_choice', 'اختيار متعدد (Multi Choice)'),
    ]

    field_key = models.CharField(max_length=50, unique=True, verbose_name="مفتاح الحقل")
    display_name = models.CharField(max_length=100, verbose_name="اسم الحقل")
    display_name_en = models.CharField(max_length=100, blank=True, verbose_name="اسم الحقل (en)")
    section = models.CharField(max_length=50, choices=SECTIONS, verbose_name="القسم")
    field_type = models.CharField(max_length=30, choices=FIELD_TYPES, default='text', verbose_name="نوع الحقل")
    choices = models.JSONField(default=list, blank=True, help_text="قائمة الخيارات للاختيار المفرد والمتعدد", verbose_name="الخيارات")
    help_text = models.CharField(max_length=255, blank=True, verbose_name="نص المساعدة")
    is_locked = models.BooleanField(default=False, verbose_name="مغلق")
    is_required = models.BooleanField(default=False, verbose_name="مطلوب")
    is_builtin = models.BooleanField(default=True, verbose_name="مدمج")
    is_core = models.BooleanField(default=False, verbose_name="اساسي")
    is_filterable = models.BooleanField(default=False, verbose_name="قابلة للتصفية")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")

    class Meta:
        verbose_name = "تخصيص حقل جهات الاتصال"
        verbose_name_plural = "تخصيص حقول جهات الاتصال"
        ordering = ['section', 'order']

    def __str__(self):
        return f"{self.display_name} ({self.field_key})"


class DataSyncConfig(models.Model):
    SYNC_TYPES = [
        ('contacts', 'إستيراد جهات الاتصال'),
        ('products', 'إستيراد المنتجات'),
        ('areas', 'مزامنة المناطق'),
    ]

    sync_type = models.CharField(max_length=50, unique=True, choices=SYNC_TYPES, verbose_name="نوع المزامنة")
    title = models.CharField(max_length=100, verbose_name="العنوان")
    google_sheet_url = models.URLField(blank=True, verbose_name="رابط جدول جوجل")
    service_account_email = models.CharField(max_length=200, blank=True, default='', verbose_name="البريد الإلكتروني للخدمة")
    last_synced_at = models.DateTimeField(null=True, blank=True, verbose_name="آخر مزامنة")
    status = models.CharField(max_length=50, default='idle', verbose_name="الحالة")

    class Meta:
        verbose_name = "إعداد مزامنة بيانات"
        verbose_name_plural = "إعدادات مزامنة البيانات"

    def __str__(self):
        return self.title


def erp_attachment_upload_to(instance, filename):
    from django.utils import timezone
    import os
    import uuid
    _, ext = os.path.splitext(str(filename or ''))
    now = timezone.now()
    return f"attachments/{now:%Y/%m}/{uuid.uuid4().hex[:12]}{ext.lower()}"


class ERPAttachment(models.Model):
    """Unified media attachment (Image / PDF) linked via ContentType to any ERP transaction."""
    from django.contrib.contenttypes.fields import GenericForeignKey
    from django.contrib.contenttypes.models import ContentType

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE, verbose_name="نوع السجل")
    object_id = models.PositiveBigIntegerField(verbose_name="معرف السجل")
    content_object = GenericForeignKey('content_type', 'object_id')

    file = models.FileField(upload_to=erp_attachment_upload_to, max_length=500, verbose_name="الملف")
    storage_key = models.CharField(max_length=500, blank=True, db_index=True, verbose_name="مفتاح التخزين")
    file_hash = models.CharField(max_length=64, blank=True, db_index=True, verbose_name="بصمة الملف (SHA-256)")
    original_filename = models.CharField(max_length=255, verbose_name="اسم الملف الأصلي")
    mime_type = models.CharField(max_length=100, blank=True, verbose_name="نوع MIME")
    file_size_bytes = models.PositiveBigIntegerField(default=0, verbose_name="الحجم بالبايت")
    title = models.CharField(max_length=200, blank=True, verbose_name="العنوان")
    is_public = models.BooleanField(default=False, verbose_name="ملف عام")

    uploaded_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='uploaded_attachments',
        verbose_name="رفع بواسطة",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الرفع")

    class Meta:
        verbose_name = "مرفق معاملة"
        verbose_name_plural = "مرفقات المعاملات"
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['content_type', 'object_id']),
        ]

    def __str__(self):
        return f"{self.original_filename} ({self.content_type.model} #{self.object_id})"

    @property
    def is_image(self):
        return (self.mime_type or '').startswith('image/')

    @property
    def is_pdf(self):
        return self.mime_type == 'application/pdf' or self.original_filename.lower().endswith('.pdf')

    @property
    def size_display(self):
        b = self.file_size_bytes or 0
        if b < 1024:
            return f"{b} B"
        if b < 1024 * 1024:
            return f"{b / 1024:.1f} KB"
        return f"{b / (1024 * 1024):.2f} MB"


class R2StorageConfig(models.Model):
    """Singleton Cloudflare R2 pricing assumptions and local usage metrics."""
    from decimal import Decimal

    free_storage_gb = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('10.00'), verbose_name="الحد المجاني للتخزين (GB)")
    free_class_a_ops = models.PositiveBigIntegerField(default=1000000, verbose_name="الحد المجاني لعمليات Class A شهرياً")
    free_class_b_ops = models.PositiveBigIntegerField(default=10000000, verbose_name="الحد المجاني لعمليات Class B شهرياً")

    price_per_gb_month_usd = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('0.0150'), verbose_name="سعر التخزين ($ / GB-شهر)")
    price_per_million_class_a_usd = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('4.5000'), verbose_name="سعر مليون عملية Class A ($)")
    price_per_million_class_b_usd = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('0.3600'), verbose_name="سعر مليون عملية Class B ($)")
    egress_price_per_gb_usd = models.DecimalField(max_digits=10, decimal_places=4, default=Decimal('0.0000'), verbose_name="سعر نقل البيانات Egress ($ / GB)")
    usd_to_egp_rate = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('50.00'), verbose_name="سعر صرف الدولار (ج.م)")

    # Tracked metrics (updated on ERP media operations; not live Cloudflare billing)
    tracked_storage_bytes = models.PositiveBigIntegerField(default=0, verbose_name="إجمالي المساحة المسجلة (بايت)")
    tracked_objects_count = models.PositiveIntegerField(default=0, verbose_name="عدد الكائنات المسجلة")
    current_month_class_a_ops = models.PositiveBigIntegerField(default=0, verbose_name="عمليات Class A الشهر الحالي")
    current_month_class_b_ops = models.PositiveBigIntegerField(default=0, verbose_name="عمليات Class B الشهر الحالي")
    metrics_month = models.CharField(max_length=7, blank=True, verbose_name="شهر الإحصاء")

    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخر تحديث")
    updated_by = models.ForeignKey(
        'accounts.User',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        verbose_name="حدث بواسطة",
    )

    class Meta:
        verbose_name = "إعدادات وتكلفة Cloudflare R2"
        verbose_name_plural = "إعدادات وتكلفة Cloudflare R2"

    def __str__(self):
        return "إعدادات وحاسبة تكلفة Cloudflare R2"

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def calculate_cost_estimate(self, *, storage_gb=None, class_a_ops=None, class_b_ops=None, egress_gb=None):
        """
        Calculates estimated monthly R2 cost based on current pricing assumptions and free-tier allowances.
        Clearly represents an estimate, not live Cloudflare billing.
        """
        from decimal import Decimal
        s_gb = Decimal(str(storage_gb)) if storage_gb is not None else (Decimal(self.tracked_storage_bytes) / Decimal(1024 ** 3))
        a_ops = int(class_a_ops) if class_a_ops is not None else int(self.current_month_class_a_ops)
        b_ops = int(class_b_ops) if class_b_ops is not None else int(self.current_month_class_b_ops)
        e_gb = Decimal(str(egress_gb)) if egress_gb is not None else Decimal('0.00')

        billable_storage_gb = max(Decimal('0.00'), s_gb - self.free_storage_gb)
        billable_a_ops = max(0, a_ops - int(self.free_class_a_ops))
        billable_b_ops = max(0, b_ops - int(self.free_class_b_ops))

        storage_cost_usd = (billable_storage_gb * self.price_per_gb_month_usd).quantize(Decimal('0.0001'))
        class_a_cost_usd = ((Decimal(billable_a_ops) / Decimal('1000000')) * self.price_per_million_class_a_usd).quantize(Decimal('0.0001'))
        class_b_cost_usd = ((Decimal(billable_b_ops) / Decimal('1000000')) * self.price_per_million_class_b_usd).quantize(Decimal('0.0001'))
        egress_cost_usd = (e_gb * self.egress_price_per_gb_usd).quantize(Decimal('0.0001'))

        total_usd = (storage_cost_usd + class_a_cost_usd + class_b_cost_usd + egress_cost_usd).quantize(Decimal('0.01'))
        total_egp = (total_usd * self.usd_to_egp_rate).quantize(Decimal('0.01'))

        storage_pct = float((s_gb / self.free_storage_gb) * 100) if self.free_storage_gb > 0 else 0.0
        class_a_pct = (a_ops / int(self.free_class_a_ops) * 100.0) if self.free_class_a_ops > 0 else 0.0
        class_b_pct = (b_ops / int(self.free_class_b_ops) * 100.0) if self.free_class_b_ops > 0 else 0.0

        warnings = []
        if storage_pct >= 100:
            warnings.append('تم تجاوز الحد المجاني لمساحة التخزين (10 GB) — تطبق رسوم إضافية.')
        elif storage_pct >= 80:
            warnings.append('استهلاك مساحة التخزين اقترب من الحد المجاني (أكثر من 80%).')
        if class_a_pct >= 80:
            warnings.append('عمليات الكتابة (Class A) اقتربت من أو تجاوزت الحد المجاني.')
        if class_b_pct >= 80:
            warnings.append('عمليات القراءة (Class B) اقتربت من أو تجاوزت الحد المجاني.')

        return {
            'storage_gb': float(round(s_gb, 4)),
            'billable_storage_gb': float(round(billable_storage_gb, 4)),
            'storage_pct': round(storage_pct, 1),
            'class_a_ops': a_ops,
            'billable_class_a_ops': billable_a_ops,
            'class_a_pct': round(class_a_pct, 2),
            'class_b_ops': b_ops,
            'billable_class_b_ops': billable_b_ops,
            'class_b_pct': round(class_b_pct, 2),
            'egress_gb': float(round(e_gb, 2)),
            'storage_cost_usd': float(storage_cost_usd),
            'class_a_cost_usd': float(class_a_cost_usd),
            'class_b_cost_usd': float(class_b_cost_usd),
            'egress_cost_usd': float(egress_cost_usd),
            'total_usd': float(total_usd),
            'total_egp': float(total_egp),
            'warnings': warnings,
        }


class PendingStorageDeletion(models.Model):
    """Retry queue for failed physical object deletions in R2 / local storage."""
    storage_key = models.CharField(max_length=500, unique=True, verbose_name="مفتاح التخزين")
    attempts = models.PositiveIntegerField(default=0, verbose_name="عدد المحاولات")
    last_error = models.TextField(blank=True, verbose_name="آخر خطأ")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    last_attempt_at = models.DateTimeField(null=True, blank=True, verbose_name="آخر محاولة")

    class Meta:
        verbose_name = "حذف تخزين معلق"
        verbose_name_plural = "طابور حذف التخزين المعلق"
        ordering = ['created_at']

    def __str__(self):
        return f"{self.storage_key} ({self.attempts} attempts)"


class AccountTypeReportGroup(models.Model):
    """
    Configurable reporting groups organizing Contact.account_type values for
    Performance Analytics and Visit Reports.
    Enforces strict exclusivity: each account type may belong to at most one active group.
    """
    ICON_CHOICES = [
        ('local_pharmacy', 'صيدلية (local_pharmacy)'),
        ('stethoscope', 'منشآت طبية (stethoscope)'),
        ('local_hospital', 'مستشفى / مركز (local_hospital)'),
        ('medical_services', 'خدمات طبية (medical_services)'),
        ('storefront', 'متجر / مخزن أدوية (storefront)'),
        ('business', 'شركة / مؤسسة (business)'),
        ('category', 'تصنيف عام (category)'),
        ('groups', 'مجموعة (groups)'),
    ]

    name = models.CharField(max_length=100, unique=True, verbose_name="اسم المجموعة")
    code = models.SlugField(max_length=60, unique=True, blank=True, verbose_name="الكود")
    account_types = models.JSONField(
        default=list,
        verbose_name="أنواع الحسابات المشمولة",
        help_text="قائمة بأنواع الحسابات (Contact.account_type) التابعة لهذه المجموعة",
    )
    display_order = models.PositiveIntegerField(default=10, db_index=True, verbose_name="ترتيب العرض")
    icon = models.CharField(max_length=50, default='category', blank=True, verbose_name="الأيقونة")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعلة")
    default_selected = models.BooleanField(
        default=True,
        db_index=True,
        verbose_name="محددة افتراضياً في التقارير",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "مجموعة أنواع حسابات للتقارير"
        verbose_name_plural = "مجموعات أنواع الحسابات للتقارير"
        ordering = ['display_order', 'id']

    def __str__(self):
        return self.name

    @staticmethod
    def normalize_account_types(raw_types):
        """Return deduplicated, stripped list of valid non-empty account type strings."""
        if not raw_types:
            return []
        if isinstance(raw_types, str):
            raw_types = [p.strip() for p in raw_types.split(',')]
        cleaned = []
        seen_lower = set()
        for item in raw_types:
            if not isinstance(item, str):
                item = str(item)
            val = item.strip()
            if not val or val.lower() in ('nan', 'none', 'null'):
                continue
            low = val.lower()
            if low not in seen_lower:
                seen_lower.add(low)
                cleaned.append(val)
        return cleaned

    @classmethod
    def get_available_account_types(cls, active_only: bool = True):
        """
        Return ordered canonical account type names from the centralized
        ContactAccountType lookup registry (Single Source of Truth).
        """
        from master_data.services import SettingsService
        return SettingsService.get_account_type_names(active_only=active_only)

    def clean(self):
        from django.core.exceptions import ValidationError
        from master_data.classification_service import validate_account_types_list

        super().clean()
        self.name = (self.name or '').strip()
        if not self.name:
            raise ValidationError({'name': "اسم المجموعة حقل إلزامي."})

        self.account_types = self.normalize_account_types(self.account_types)

        if not self.account_types:
            raise ValidationError({'account_types': "يجب اختيار نوع حساب واحد على الأقل للمجموعة."})

        # Validate every account type strictly against the centralized ContactAccountType registry
        existing_types = None
        if self.pk:
            prev = AccountTypeReportGroup.objects.filter(pk=self.pk).values_list('account_types', flat=True).first()
            if prev:
                existing_types = list(prev)
        self.account_types = validate_account_types_list(
            self.account_types,
            allow_empty=False,
            existing_values=existing_types,
        )

        if not self.icon:
            self.icon = 'category'

        # Enforce exclusivity across active groups so no account type is double-counted
        if self.is_active:
            my_lower = {t.lower(): t for t in self.account_types}
            other_active = AccountTypeReportGroup.objects.filter(is_active=True)
            if self.pk:
                other_active = other_active.exclude(pk=self.pk)
            conflicts = []
            for grp in other_active:
                for t in (grp.account_types or []):
                    t_low = str(t).strip().lower()
                    if t_low in my_lower:
                        conflicts.append(f"'{my_lower[t_low]}' (مستخدمة بالفعل في مجموعة: {grp.name})")
            if conflicts:
                raise ValidationError({
                    'account_types': "لا يمكن تعيين نوع حساب واحد لأكثر من مجموعة مفعلة: " + "، ".join(conflicts)
                })

    def save(self, *args, **kwargs):
        from django.utils.text import slugify

        self.name = (self.name or '').strip()
        self.account_types = self.normalize_account_types(self.account_types)
        if not self.icon:
            self.icon = 'category'
        if not self.code:
            base_slug = slugify(self.name, allow_unicode=False) or 'report-group'
            candidate = base_slug[:50]
            counter = 1
            qs = AccountTypeReportGroup.objects.all()
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            while qs.filter(code=candidate).exists():
                counter += 1
                candidate = f"{base_slug[:45]}-{counter}"
            self.code = candidate
        super().save(*args, **kwargs)


class ContactSpecialty(models.Model):
    """
    Centralized Single Source of Truth for approved Contact.specialty values.
    Enforces case-insensitive uniqueness via `name_normalized`.
    """
    name = models.CharField(max_length=150, unique=True, verbose_name="الاسم المعتمد (التخصص)")
    name_normalized = models.CharField(max_length=150, unique=True, editable=False, db_index=True)
    display_name_ar = models.CharField(max_length=150, blank=True, default='', verbose_name="الاسم بالعربية (اختياري)")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعل")
    display_order = models.PositiveIntegerField(default=10, db_index=True, verbose_name="ترتيب العرض")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "تخصص جهة اتصال"
        verbose_name_plural = "تخصصات جهات الاتصال"
        ordering = ['display_order', 'name', 'id']

    def __str__(self):
        return self.name

    @staticmethod
    def normalize_key(value: str) -> str:
        return " ".join(str(value or '').strip().split()).casefold()

    def clean(self):
        from django.core.exceptions import ValidationError

        super().clean()
        self.name = " ".join(str(self.name or '').strip().split())
        self.display_name_ar = " ".join(str(self.display_name_ar or '').strip().split())
        if not self.name or self.name.casefold() in ('nan', 'none', 'null'):
            raise ValidationError({'name': "اسم التخصص حقل إلزامي ولا يمكن أن يكون فارغاً."})
        self.name_normalized = self.normalize_key(self.name)
        dup_qs = ContactSpecialty.objects.filter(name_normalized=self.name_normalized)
        if self.pk:
            dup_qs = dup_qs.exclude(pk=self.pk)
        if dup_qs.exists():
            raise ValidationError({'name': f"التخصص '{self.name}' موجود بالفعل (مطابقة غير حساسة لحالة الأحرف)."})

    def save(self, *args, **kwargs):
        self.name = " ".join(str(self.name or '').strip().split())
        self.display_name_ar = " ".join(str(self.display_name_ar or '').strip().split())
        self.name_normalized = self.normalize_key(self.name)
        super().save(*args, **kwargs)


class ContactAccountType(models.Model):
    """
    Centralized Single Source of Truth for approved Contact.account_type values.
    Enforces case-insensitive uniqueness via `name_normalized`.
    """
    name = models.CharField(max_length=100, unique=True, verbose_name="الاسم المعتمد (نوع الحساب)")
    name_normalized = models.CharField(max_length=100, unique=True, editable=False, db_index=True)
    display_name_ar = models.CharField(max_length=150, blank=True, default='', verbose_name="الاسم بالعربية (اختياري)")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعل")
    display_order = models.PositiveIntegerField(default=10, db_index=True, verbose_name="ترتيب العرض")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "نوع حساب جهة اتصال"
        verbose_name_plural = "أنواع حسابات جهات الاتصال"
        ordering = ['display_order', 'name', 'id']

    def __str__(self):
        return self.name

    @property
    def label_with_ar(self) -> str:
        if self.display_name_ar:
            return f"{self.display_name_ar} ({self.name})"
        return self.name

    @staticmethod
    def normalize_key(value: str) -> str:
        return " ".join(str(value or '').strip().split()).casefold()

    def clean(self):
        from django.core.exceptions import ValidationError

        super().clean()
        self.name = " ".join(str(self.name or '').strip().split())
        self.display_name_ar = " ".join(str(self.display_name_ar or '').strip().split())
        if not self.name or self.name.casefold() in ('nan', 'none', 'null'):
            raise ValidationError({'name': "اسم نوع الحساب حقل إلزامي ولا يمكن أن يكون فارغاً."})
        self.name_normalized = self.normalize_key(self.name)
        dup_qs = ContactAccountType.objects.filter(name_normalized=self.name_normalized)
        if self.pk:
            dup_qs = dup_qs.exclude(pk=self.pk)
        if dup_qs.exists():
            raise ValidationError({'name': f"نوع الحساب '{self.name}' موجود بالفعل (مطابقة غير حساسة لحالة الأحرف)."})

    def save(self, *args, **kwargs):
        self.name = " ".join(str(self.name or '').strip().split())
        self.display_name_ar = " ".join(str(self.display_name_ar or '').strip().split())
        self.name_normalized = self.normalize_key(self.name)
        super().save(*args, **kwargs)


class ClassificationMigrationBackup(models.Model):
    """
    Preserves original pre-standardization values for every Contact, AccountTypeReportGroup,
    and VisitTemplate modified during classification standardization migrations so recovery
    can safely inspect or restore unchanged records without clobbering later user edits.
    """
    ENTITY_TYPES = [
        ('contact', 'Contact'),
        ('report_group', 'AccountTypeReportGroup'),
        ('visit_template', 'VisitTemplate'),
    ]

    batch_id = models.CharField(max_length=64, db_index=True, verbose_name="معرف الدفعة")
    entity_type = models.CharField(max_length=30, choices=ENTITY_TYPES, db_index=True, verbose_name="نوع الكيان")
    record_id = models.PositiveIntegerField(db_index=True, verbose_name="معرف السجل")
    field_name = models.CharField(max_length=64, verbose_name="اسم الحقل")
    old_value = models.TextField(blank=True, default='', verbose_name="القيمة الأصلية")
    new_value = models.TextField(blank=True, default='', verbose_name="القيمة بعد التوحيد")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ النسخ الاحتياطي")

    class Meta:
        verbose_name = "نسخة احتياطية لتوحيد التصنيفات"
        verbose_name_plural = "النسخ الاحتياطية لتوحيد التصنيفات"
        ordering = ['-created_at', 'id']
        indexes = [
            models.Index(fields=['batch_id', 'entity_type', 'field_name'], name='cls_bak_batch_ent_fld_idx'),
        ]

    def __str__(self):
        return f"[{self.batch_id}] {self.entity_type}#{self.record_id}.{self.field_name}"


class DocumentSequence(models.Model):
    """
    Centralized, MySQL/InnoDB concurrency-safe document & serial number sequence counter.
    Eliminates MAX()+1 race conditions using row-level select_for_update() locking on a
    unique (doc_type, scope_key) counter row. Supports both global counters (scope_key='')
    and yearly/scoped counters (scope_key='2026'), plus configurable prefixes and zero-padding.
    """
    doc_type = models.CharField(max_length=64, db_index=True, verbose_name="نوع المستند")
    scope_key = models.CharField(max_length=32, default='', blank=True, db_index=True, verbose_name="نطاق التسلسل")
    prefix = models.CharField(max_length=32, default='', blank=True, verbose_name="البادئة")
    padding = models.PositiveSmallIntegerField(default=0, verbose_name="عدد الخانات (Zero Padding)")
    next_number = models.PositiveBigIntegerField(default=1, verbose_name="الرقم التالي")
    description = models.CharField(max_length=150, blank=True, default='', verbose_name="الوصف")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخر تحديث")

    class Meta:
        verbose_name = "تسلسل ترقيم مستندات"
        verbose_name_plural = "تسلسلات ترقيم المستندات"
        ordering = ['doc_type', 'scope_key']
        constraints = [
            models.UniqueConstraint(
                fields=['doc_type', 'scope_key'],
                name='uniq_doc_seq_type_scope',
            ),
        ]

    def __str__(self):
        scope_label = f" [{self.scope_key}]" if self.scope_key else ""
        return f"{self.doc_type}{scope_label}: prefix={self.prefix!r}, next={self.next_number}"


class ModuleEntitlement(models.Model):
    """
    Singleton (`id=1`) server-side Commercial Module Entitlement configuration (`P1-02`).
    Defaults all 12 canonical modules to True so existing installations remain 100%
    unaffected on upgrade; new installations set exact purchased modules via
    `bootstrap_company --package=...` or env lock `ENABLED_MODULES`.
    """
    PACKAGE_CHOICES = [
        ('crm_field_force', 'حزمة إدارة العملاء والعمل الميداني (CRM & Field Force)'),
        ('commercial_trading', 'حزمة التجارة والمبيعات والمخازن (Commercial Trading ERP)'),
        ('complete_distribution', 'حزمة التوزيع المتكاملة (Complete Distribution ERP)'),
        ('hr_finance', 'حزمة الموارد البشرية والإدارة المالية (HR & Financial Management)'),
        ('complete_erp', 'النظام المتكامل الشامل (Complete ERP + CRM)'),
        ('custom', 'باقة مخصصة'),
    ]

    active_package = models.CharField(
        max_length=40,
        choices=PACKAGE_CHOICES,
        default='complete_erp',
        verbose_name="الباقة المفعلة",
    )
    contacts = models.BooleanField(default=True, verbose_name="وحدة جهات الاتصال (CRM)")
    activities = models.BooleanField(default=True, verbose_name="وحدة الزيارات والعمل الميداني")
    catalog = models.BooleanField(default=True, verbose_name="وحدة كتالوج المنتجات")
    inventory = models.BooleanField(default=True, verbose_name="وحدة المخازن والمخزون")
    treasury = models.BooleanField(default=True, verbose_name="وحدة الخزينة والمدفوعات")
    sales = models.BooleanField(default=True, verbose_name="وحدة المبيعات والتحصيلات")
    purchases = models.BooleanField(default=True, verbose_name="وحدة المشتريات والموردين")
    accounting = models.BooleanField(default=True, verbose_name="وحدة المحاسبة العامة والمالية")
    hr = models.BooleanField(default=True, verbose_name="وحدة الموارد البشرية والرواتب")
    reports = models.BooleanField(default=True, verbose_name="وحدة التقارير والتحليلات")
    push_notifications = models.BooleanField(default=True, verbose_name="وحدة إشعارات الدفع (Push / FCM)")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="آخر تحديث")

    class Meta:
        verbose_name = "ترخيص وتفعيل وحدات النظام"
        verbose_name_plural = "ترخيص وتفعيل وحدات النظام"

    def __str__(self):
        return f"ModuleEntitlement ({self.active_package})"

    def apply_module_set(self, module_keys, package_key: str = 'custom', save: bool = True):
        from master_data.module_registry import (
            OPTIONAL_MODULE_KEYS,
            clear_module_entitlement_cache,
            resolve_enabled_modules_with_dependencies,
        )
        resolved = resolve_enabled_modules_with_dependencies(module_keys)
        for key in OPTIONAL_MODULE_KEYS:
            setattr(self, key, key in resolved)
        if package_key:
            self.active_package = package_key
        if save:
            self.save()
            clear_module_entitlement_cache()
        return resolved

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(id=1)
        return obj


class BackupRunLog(models.Model):
    """
    Operational log of local database backup executions (CLI, scheduled cron, or Web UI).
    Stores strictly sanitized metadata (basename only — never server paths or credentials).
    """
    TRIGGER_CHOICES = [
        ('manual', 'يدوي من لوحة التحكم'),
        ('scheduled', 'مجدول تلقائياً'),
        ('cli', 'أمر سطر الأوامر (CLI)'),
    ]
    STATUS_CHOICES = [
        ('running', 'قيد التنفيذ'),
        ('success', 'مكتمل وموثّق'),
        ('failed', 'فشل التنفيذ'),
    ]

    trigger_type = models.CharField(
        max_length=20, choices=TRIGGER_CHOICES, default='cli', db_index=True,
        verbose_name="مصدر التشغيل",
    )
    status = models.CharField(
        max_length=20, choices=STATUS_CHOICES, default='running', db_index=True,
        verbose_name="الحالة",
    )
    engine = models.CharField(max_length=20, blank=True, default='', verbose_name="محرك قاعدة البيانات")
    label = models.CharField(max_length=60, blank=True, default='manual', verbose_name="التصنيف")
    artifact_filename = models.CharField(max_length=255, blank=True, default='', verbose_name="اسم ملف النسخة")
    size_bytes = models.BigIntegerField(default=0, verbose_name="الحجم (بايت)")
    sha256 = models.CharField(max_length=64, blank=True, default='', verbose_name="بصمة التحقق SHA-256")
    verified = models.BooleanField(default=False, verbose_name="تم التحقق من السلامة")
    error_message = models.TextField(blank=True, default='', verbose_name="رسالة الخطأ (آمنة)")
    triggered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='backup_runs',
        verbose_name="نُفّذ بواسطة",
    )
    started_at = models.DateTimeField(default=timezone.now, db_index=True, verbose_name="وقت البدء")
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت الانتهاء")

    class Meta:
        verbose_name = "سجل عملية نسخ احتياطي"
        verbose_name_plural = "سجل عمليات النسخ الاحتياطي"
        ordering = ['-started_at', '-id']

    def __str__(self):
        return f"[{self.get_status_display()}] {self.artifact_filename or self.label} ({self.started_at:%Y-%m-%d %H:%M})"

    @property
    def size_human(self) -> str:
        size = float(self.size_bytes or 0)
        if size >= 1024 * 1024 * 1024:
            return f"{size / (1024 * 1024 * 1024):.2f} GB"
        if size >= 1024 * 1024:
            return f"{size / (1024 * 1024):.2f} MB"
        if size >= 1024:
            return f"{size / 1024:.1f} KB"
        return f"{int(size)} B"






