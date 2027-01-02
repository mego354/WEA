from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.conf import settings
from django.utils import timezone


class AgreementType(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name="نوع الاتفاقية")
    display_name_ar = models.CharField(max_length=150, blank=True, verbose_name="الاسم بالعربية")
    is_active = models.BooleanField(default=True, verbose_name="نشط")

    class Meta:
        verbose_name = "نوع اتفاقية"
        verbose_name_plural = "أنواع الاتفاقيات"
        ordering = ['name']

    def __str__(self):
        return self.display_name_ar or self.name


class AgreementPositionOption(models.Model):
    """
    Configurable lookup options for `موقف الاتفاقية` managed via `/settings/agreements/`.
    Protected against hard deletion when referenced by existing agreements (`on_delete=PROTECT`);
    soft deactivation (`is_active=False`) preserves historical records cleanly.
    """
    code = models.SlugField(max_length=60, unique=True, verbose_name="الكود الداخلي")
    name = models.CharField(max_length=150, unique=True, verbose_name="موقف الاتفاقية")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="نشط")
    order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "خيار موقف اتفاقية"
        verbose_name_plural = "خيارات موقف الاتفاقيات"
        ordering = ['order', 'id']

    def __str__(self):
        return self.name


class AgreementFieldSetting(models.Model):
    """
    Settings-driven configuration for Agreement form/detail/PDF fields (`/settings/agreements/`).
    Follows the same pattern as `master_data.ContactFieldSetting`.
    Core structural fields (`title`, `type`, `date`) have `is_core=True` and cannot be disabled.
    """
    DEFAULT_DEFINITIONS = [
        # (field_key, label_ar, help_text, is_enabled, is_required, is_core, order)
        ('related_contacts', 'العملاء المرتبطون', 'اختر عميلاً واحداً أو أكثر ضمن نطاقك الجغرافي', True, True, False, 10),
        ('title', 'العنوان', 'عنوان مختصر وواضح للاتفاقية', True, True, True, 20),
        ('type', 'نوع الاتفاقية', '', True, True, True, 30),
        ('position', 'موقف الاتفاقية', 'تحديد آلية أو توقيت تنفيذ الاتفاقية', True, True, False, 40),
        ('amount', 'المبلغ (ج.م)', '', True, True, False, 50),
        ('date', 'التاريخ', '', True, True, True, 60),
        ('products', 'المنتجات والكميات', 'اختر المنتجات وحدد الكمية المطلوبة لكل منتج', True, True, False, 70),
        ('description', 'المدة والتفاصيل', 'اذكر مدة الاتفاقية، الشروط، والتفاصيل الكاملة', True, True, False, 80),
    ]

    field_key = models.CharField(max_length=50, unique=True, verbose_name="مفتاح الحقل")
    label_ar = models.CharField(max_length=120, verbose_name="التسمية الظاهرة")
    help_text = models.CharField(max_length=255, blank=True, default='', verbose_name="نص المساعدة")
    is_enabled = models.BooleanField(default=True, verbose_name="مفعل")
    is_required = models.BooleanField(default=True, verbose_name="إلزامي")
    is_core = models.BooleanField(default=False, verbose_name="حقل أساسي (لا يمكن تعطيله)")
    order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='agreement_field_settings_updated', verbose_name="آخر تحديث بواسطة"
    )
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "إعداد حقل اتفاقية"
        verbose_name_plural = "إعدادات حقول الاتفاقيات"
        ordering = ['order', 'id']

    def __str__(self):
        return f"{self.label_ar} ({self.field_key})"

    def clean(self):
        if self.is_core and not self.is_enabled:
            raise ValidationError("لا يمكن تعطيل الحقل الأساسي.")
        if not self.is_enabled:
            self.is_required = False

    def save(self, *args, **kwargs):
        if self.is_core:
            self.is_enabled = True
            self.is_required = True
        elif not self.is_enabled:
            self.is_required = False
        super().save(*args, **kwargs)


class Agreement(models.Model):
    STATUS_CHOICES = [
        ('new', 'جديدة'),
        ('done', 'منجزة'),
    ]

    serial_num = models.IntegerField(unique=True, db_index=True, verbose_name="الرقم التعريفي")
    title = models.CharField(max_length=255, verbose_name="العنوان")
    description = models.TextField(blank=True, default='', verbose_name="المدة والتفاصيل")
    type = models.ForeignKey(AgreementType, on_delete=models.PROTECT, related_name='agreements', verbose_name="النوع")
    position = models.ForeignKey(
        AgreementPositionOption,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name='agreements',
        verbose_name="موقف الاتفاقية",
    )
    position_label_snapshot = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name="لقطة موقف الاتفاقية",
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="المبلغ")
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='new', db_index=True, verbose_name="الحالة")
    customer = models.ForeignKey(
        'contacts.Contact',
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name='agreements',
        verbose_name="العميل الرئيسي",
    )
    related_contacts = models.ManyToManyField(
        'contacts.Contact',
        blank=True,
        related_name='linked_agreements',
        verbose_name="العملاء المرتبطون",
    )
    products = models.ManyToManyField(
        'catalog.Product',
        through='AgreementProductItem',
        blank=True,
        related_name='agreements',
        verbose_name="المنتجات",
    )
    date = models.DateField(default=timezone.now, db_index=True, verbose_name="التاريخ")
    
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='agreements_created', verbose_name="المنشئ")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='agreements_updated', verbose_name="محدث بواسطة")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='agreements_approved', verbose_name="معتمد بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    approval_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات الاعتماد / الرفض")
    waiting_for_reapproval = models.BooleanField(default=False, verbose_name="بانتظار إعادة الاعتماد")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "اتفاقية"
        verbose_name_plural = "الاتفاقيات"
        ordering = ['-serial_num']

    def __str__(self):
        return f"#{self.serial_num} - {self.title}"

    def save(self, *args, **kwargs):
        if not self.serial_num:
            max_serial = Agreement.objects.aggregate(models.Max('serial_num'))['serial_num__max']
            self.serial_num = (max_serial or 222) + 1
        if self.position_id and not self.position_label_snapshot:
            try:
                self.position_label_snapshot = self.position.name
            except Exception:
                pass
        super().save(*args, **kwargs)

    @property
    def all_contacts(self):
        """
        Return ordered list of all linked contacts (using prefetched `related_contacts`
        when available, falling back to legacy primary `customer`).
        """
        if not self.pk:
            return [self.customer] if self.customer_id else []
        cache = getattr(self, '_prefetched_objects_cache', None) or {}
        if 'related_contacts' in cache:
            rel = list(cache['related_contacts'])
        else:
            rel = list(self.related_contacts.select_related('area', 'brick').order_by('name'))
        if rel:
            if self.customer_id and all(c.pk != self.customer_id for c in rel):
                try:
                    if self.customer:
                        rel.insert(0, self.customer)
                except Exception:
                    pass
            return rel
        return [self.customer] if self.customer_id and self.customer else []

    @property
    def position_display_label(self):
        if self.position_label_snapshot:
            return self.position_label_snapshot
        if self.position_id:
            try:
                return self.position.name
            except Exception:
                pass
        return ''

    @property
    def status_display_ar(self):
        mapping = {
            'new': 'جديدة',
            'done': 'منجزة',
            'approved': 'منجزة',
            'disapproved': 'جديدة',
        }
        return mapping.get(self.status, self.status)

    @property
    def status_badge_class(self):
        mapping = {
            'new': 'bg-amber-100 text-amber-800 border-amber-300',
            'done': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'approved': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'disapproved': 'bg-amber-100 text-amber-800 border-amber-300',
        }
        return mapping.get(self.status, 'bg-gray-100 text-gray-800 border-gray-300')


class AgreementProductItem(models.Model):
    """
    Through-model linking `Agreement` to multiple `catalog.Product` rows with
    per-product positive integer quantities (stored as Decimal(12,2)) and
    historical product snapshots for audit/PDF fidelity.
    """
    agreement = models.ForeignKey(
        Agreement,
        on_delete=models.CASCADE,
        related_name='product_items',
        verbose_name="الاتفاقية",
    )
    product = models.ForeignKey(
        'catalog.Product',
        on_delete=models.PROTECT,
        related_name='agreement_items',
        verbose_name="المنتج",
    )
    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        verbose_name="الكمية",
    )
    product_name_snapshot = models.CharField(max_length=255, blank=True, default='', verbose_name="اسم المنتج (لقطة)")
    product_sku_snapshot = models.CharField(max_length=60, blank=True, default='', verbose_name="كود المنتج (لقطة)")
    product_unit_snapshot = models.CharField(max_length=30, blank=True, default='', verbose_name="الوحدة (لقطة)")
    order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")

    class Meta:
        verbose_name = "صنف اتفاقية"
        verbose_name_plural = "أصناف الاتفاقيات"
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(fields=['agreement', 'product'], name='uniq_agreement_product_item'),
            models.CheckConstraint(check=Q(quantity__gt=0), name='agreement_item_qty_positive'),
        ]

    def __str__(self):
        return f"{self.display_product_name} × {int(self.quantity)}"

    def clean(self):
        super().clean()
        if self.quantity is None or self.quantity <= Decimal('0'):
            raise ValidationError({'quantity': 'يجب إدخال كمية صحيحة موجبة (1 فأكثر).'})
        if self.quantity != self.quantity.to_integral_value():
            raise ValidationError({'quantity': 'الكمية يجب أن تكون رقماً صحيحاً بدون كسور عشرية.'})

    @property
    def display_product_name(self):
        if self.product_name_snapshot:
            return self.product_name_snapshot
        return self.product.name if self.product_id else ''

    @property
    def display_product_sku(self):
        if self.product_sku_snapshot:
            return self.product_sku_snapshot
        return self.product.sku_code if self.product_id else ''

    @property
    def display_product_unit(self):
        if self.product_unit_snapshot:
            return self.product_unit_snapshot
        return self.product.unit if self.product_id else ''

    def save(self, *args, **kwargs):
        if self.product_id:
            if not self.product_name_snapshot:
                self.product_name_snapshot = self.product.name
            if not self.product_sku_snapshot:
                self.product_sku_snapshot = self.product.sku_code or ''
            if not self.product_unit_snapshot:
                self.product_unit_snapshot = self.product.unit or ''
        super().save(*args, **kwargs)


class VisitTemplate(models.Model):
    name = models.CharField(max_length=100, unique=True, verbose_name="اسم القالب الداخلي")
    display_name_ar = models.CharField(max_length=150, verbose_name="الاسم بالعربية")
    display_name_en = models.CharField(max_length=150, blank=True, verbose_name="الاسم بالإنجليزية")
    active = models.BooleanField(default=True, verbose_name="نشط")

    # Settings
    allow_unplanned = models.BooleanField(default=True, verbose_name="تفعيل تسجيل زيارات خارج خطة الزيارات")
    enable_product_detailing = models.BooleanField(default=True, verbose_name="تفعيل شرح المنتجات")
    enable_double_visit_assessment_only = models.BooleanField(default=False, verbose_name="تفعيل التقييمات للزيارات المزدوجة فقط")

    # Location
    has_special_location_settings = models.BooleanField(default=False, verbose_name="اعدادات خاصة للتحقق من الموقع")
    special_tolerance = models.PositiveIntegerField(default=300, verbose_name="سماحية الموقع الخاصة (متر)")

    # Constraints
    restricted_roles = models.ManyToManyField('accounts.Role', blank=True, related_name='visit_templates', verbose_name="تقييد على أدوار المستخدمين")
    business_relationship = models.CharField(max_length=50, blank=True, default='', verbose_name="علاقة العمل")
    contact_type = models.CharField(max_length=50, blank=True, default='', verbose_name="نوع جهة الاتصال")
    restrict_account_types = models.JSONField(default=list, blank=True, verbose_name="نوع الحساب المستهدف")
    customer_classifications = models.JSONField(default=list, blank=True, verbose_name="تصنيفات العملاء")
    specialties = models.JSONField(default=list, blank=True, verbose_name="التخصصات المستهدفة")
    customer_status = models.CharField(max_length=50, blank=True, default='', verbose_name="حالة العميل")

    questionnaire = models.JSONField(default=dict, blank=True, verbose_name="أسئلة الاستبيان (نسخة احتياطية)")
    suggested_products = models.ManyToManyField(
        'catalog.Product',
        blank=True,
        related_name='template_suggested_products',
        limit_choices_to={'is_active': True, 'sellable': True},
        verbose_name="المنتجات المقترحة لهذا القالب"
    )
    created_at = models.DateTimeField(auto_now_add=True, null=True, blank=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, null=True, blank=True, verbose_name="تاريخ التحديث")

    def get_eligible_suggested_products(self):
        """Returns suggested products for this template filtered strictly to active sellable products."""
        return self.suggested_products.filter(is_active=True, sellable=True).order_by('name')

    def get_suggested_products_pool(self):
        """
        Authoritative active, sellable product pool for `suggested_products` template questions:
        1. Template-configured `suggested_products` (filtered to active & sellable) if non-empty.
        2. Otherwise global `LocationSettings.get_eligible_suggested_products()` if enabled & non-empty.
        3. Otherwise `Product.get_eligible_for_visits()` (all active, sellable products).
        """
        from catalog.models import Product
        from master_data.models import LocationSettings

        tmpl_qs = self.get_eligible_suggested_products()
        if tmpl_qs.exists():
            return tmpl_qs
        loc_settings = LocationSettings.get_settings()
        if getattr(loc_settings, 'enable_product_suggestions', False):
            global_qs = loc_settings.get_eligible_suggested_products()
            if global_qs.exists():
                return global_qs
        return Product.get_eligible_for_visits()

    def has_suggested_products_question(self):
        return any(q.question_type == 'suggested_products' for q in self.get_active_questions())

    class Meta:
        verbose_name = "قالب زيارة"
        verbose_name_plural = "قوالب الزيارات"
        ordering = ['id']

    def __str__(self):
        return self.display_name_ar or self.name

    @property
    def questions_count(self):
        return self.questions.filter(is_active=True).count()

    def is_user_eligible(self, user):
        """
        Check if a given user is eligible to use this template based on role restrictions.
        Superusers / SuperAdmins are always eligible.
        If restricted_roles is empty, all active roles are eligible.
        """
        if not user or not user.is_authenticated:
            return False
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return True
        roles = list(self.restricted_roles.all())
        if not roles:
            return True
        if not getattr(user, 'role', None) or not user.role.is_active:
            return False
        user_role_id = user.role.id
        user_role_name = (user.role.name or '').strip().lower()
        return any(
            r.is_active and (r.id == user_role_id or (r.name and r.name.strip().lower() == user_role_name))
            for r in roles
        )

    def is_contact_eligible(self, contact, user=None):
        """
        Business Rule (Requirement 1 & 2):
        Checks if a contact is eligible for this template based on:
        1. Contact type ('person' vs 'organization') if configured on template.
        2. Account type / customer category (Pharmacy, Clinic, Hospital, Store, etc.).
        3. Customer classifications (if configured).
        4. User role permissions (if user provided).
        Comparison is case-insensitive, trimmed, and supports canonical names and aliases.
        """
        if user and not self.is_user_eligible(user):
            return False

        if not contact:
            return False

        # 1. Contact type restriction ('person' vs 'organization')
        if self.contact_type:
            tmpl_c_type = str(self.contact_type).strip().lower()
            cont_c_type = str(getattr(contact, 'contact_type', '') or '').strip().lower()
            if cont_c_type and tmpl_c_type != cont_c_type:
                return False

        # 2. Customer classifications restriction
        if self.customer_classifications:
            allowed_classes = {str(c).strip().lower() for c in self.customer_classifications if c}
            if allowed_classes:
                cont_cat = str(getattr(contact, 'customer_category', '') or '').strip().lower()
                if cont_cat and cont_cat not in allowed_classes:
                    return False

        # 3. Account type restriction
        if not self.restrict_account_types:
            return True

        from master_data.classification_service import (
            LEGACY_ACCOUNT_TYPE_MAP,
            normalize_classification_key,
        )

        def _canon_key(raw):
            k = normalize_classification_key(raw)
            if not k:
                return ''
            mapped = LEGACY_ACCOUNT_TYPE_MAP.get(k)
            return normalize_classification_key(mapped) if mapped else k

        allowed = {_canon_key(t) for t in self.restrict_account_types if t}
        allowed.discard('')
        if not allowed:
            return True

        contact_type = _canon_key(getattr(contact, 'account_type', ''))
        if not contact_type:
            name_l = (getattr(contact, 'name', '') or '').lower()
            if getattr(contact, 'specialty', None) or any(d in name_l for d in ['د.', 'دكتور', 'طبيب', 'dr.', 'dr ']):
                contact_type = 'clinic'
            elif any(p in name_l for p in ['صيدلية', 'صيدليه', 'pharmacy']):
                contact_type = 'pharmacy'
            elif any(h in name_l for h in ['مستشفى', 'hospital']):
                contact_type = 'hospital'
            elif any(s in name_l for s in ['مخزن', 'store']):
                contact_type = 'drug store'
            elif any(c in name_l for c in ['مركز', 'عيادة', 'clinic']):
                contact_type = 'clinic'
            else:
                return True

        if contact_type in allowed:
            return True

        cust_cat = _canon_key(getattr(contact, 'customer_category', ''))
        if cust_cat and cust_cat in allowed:
            return True

        return False

    def is_account_type_eligible(self, account_type):
        """Check whether an account type string is eligible against canonical restrict_account_types."""
        if not self.restrict_account_types:
            return True
        from master_data.classification_service import (
            LEGACY_ACCOUNT_TYPE_MAP,
            normalize_classification_key,
        )

        def _canon_key(raw):
            k = normalize_classification_key(raw)
            if not k:
                return ''
            mapped = LEGACY_ACCOUNT_TYPE_MAP.get(k)
            return normalize_classification_key(mapped) if mapped else k

        allowed = {_canon_key(t) for t in self.restrict_account_types if t}
        allowed.discard('')
        if not allowed or not account_type:
            return True
        return _canon_key(account_type) in allowed

    def is_product_detailing_supported(self):
        """
        Business Rule (Requirement 8):
        The 'المنتجات المشروحة' field or section must appear only in these visit templates:
        1. single visit — doctor/DR visit
        2. single visit — pharmacy visit
        3. healthy day
        """
        norm_name = (self.name or '').strip().lower()
        norm_ar = (self.display_name_ar or '').strip().lower()
        norm_en = (self.display_name_en or '').strip().lower()

        # Doctor / DR single visit
        is_dr_single = (
            ('single' in norm_name or 'فردية' in norm_ar) and 
            ('dr' in norm_name or 'dr' in norm_en or 'doctor' in norm_name or 'طبيب' in norm_ar)
        ) or norm_name in ['single_visit_dr', 'single visit (dr)', 'single_visit_doctor']

        # Pharmacy single visit
        is_pharm_single = (
            ('single' in norm_name or 'فردية' in norm_ar) and 
            ('pharmacy' in norm_name or 'pharmacy' in norm_en or 'صيدلية' in norm_ar)
        ) or norm_name in ['single_visit_pharmacy', 'single visit (pharmacy)']

        # Healthy day
        is_healthy_day = (
            'healthy' in norm_name or 'healthy' in norm_en or 'صحي' in norm_ar
        ) or norm_name in ['healthy_day', 'healthy day']

        # Explicit exclusion: Coaching visits are NOT single visits
        if 'coach' in norm_name or 'تدريب' in norm_ar or 'مزدوج' in norm_ar or 'مرافقة' in norm_ar or 'coaching' in norm_en:
            return False

        # Explicit exclusion: Store & Distributor visits
        if 'store' in norm_name or 'distributor' in norm_name or 'مخزن' in norm_ar or 'موزع' in norm_ar:
            return False

        return bool(is_dr_single or is_pharm_single or is_healthy_day)

    @property
    def supports_product_detailing(self):
        return self.is_product_detailing_supported()

    def get_active_questions(self):
        """
        Returns active questions for the template, excluding any duplicate outcome questions
        (e.g. 'هل كان يوم ناجح ؟') from active workflows while preserving historical audit data.
        """
        return self.questions.filter(is_active=True).exclude(
            models.Q(text_ar__icontains='هل كان يوم ناجح') | models.Q(text_en__icontains='Was it a successful day')
        ).order_by('order', 'id')


class VisitTemplateQuestion(models.Model):
    QUESTION_TYPES = [
        ('single_choice', 'اختيار واحد من متعدد'),
        ('multiple_choice', 'اختيار متعدد'),
        ('suggested_products', 'المنتجات المقترحة (Suggested Products)'),
        ('text', 'نص قصير'),
        ('textarea', 'نص طويل'),
        ('number', 'رقم'),
        ('date', 'تاريخ'),
        ('rating', 'تقييم'),
    ]

    STAGES = [
        ('all', 'كامل الزيارة'),
        ('start_only', 'البدء فقط ▶'),
        ('end_only', 'الإنهاء فقط ■'),
    ]

    template = models.ForeignKey(VisitTemplate, on_delete=models.CASCADE, related_name='questions', verbose_name="القالب")
    text_ar = models.CharField(max_length=255, verbose_name="العنوان (ar)")
    text_en = models.CharField(max_length=255, blank=True, default='', verbose_name="العنوان (en)")
    question_type = models.CharField(max_length=50, choices=QUESTION_TYPES, default='single_choice', verbose_name="نوع السؤال")
    options = models.JSONField(default=list, blank=True, help_text="قائمة الخيارات: [{'text_ar': ..., 'text_en': ..., 'value': ...}]", verbose_name="الخيارات")
    is_required = models.BooleanField(default=True, verbose_name="مطلوب")
    is_conditional = models.BooleanField(default=False, verbose_name="مشروط")
    conditional_parent = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='conditional_dependents', verbose_name="السؤال الشرطي الأب")
    conditional_trigger_value = models.CharField(max_length=255, blank=True, default='', verbose_name="قيمة الإجابة المشروطة")
    stage = models.CharField(max_length=50, choices=STAGES, default='end_only', verbose_name="مرحلة السؤال")
    order = models.PositiveIntegerField(default=1, verbose_name="الترتيب")
    system_key = models.CharField(
        max_length=50,
        blank=True,
        default='',
        db_index=True,
        verbose_name="المفتاح النظامي للسؤال",
        help_text="معرّف ثابت للسؤال (مثل visit_outcome) لربط التحليلات بغض النظر عن تعديل النص أو الترتيب.",
    )
    is_active = models.BooleanField(default=True, verbose_name="نشط")
    restrict_products = models.BooleanField(
        default=False,
        verbose_name="تقييد المنتجات لهذا السؤال",
        help_text="عند التفعيل، يقتصر سؤال المنتجات المقترحة على المنتجات المحددة لهذا السؤال فقط.",
    )
    allowed_products = models.ManyToManyField(
        'catalog.Product',
        blank=True,
        related_name='restricted_template_questions',
        limit_choices_to={'is_active': True, 'sellable': True},
        verbose_name="المنتجات المسموح بها لهذا السؤال",
    )

    class Meta:
        verbose_name = "سؤال استبيان الزيارة"
        verbose_name_plural = "أسئلة استبيانات الزيارات"
        ordering = ['order', 'id']
        constraints = [
            models.UniqueConstraint(
                fields=['template', 'system_key'],
                condition=~models.Q(system_key=''),
                name='unique_template_question_system_key',
            ),
        ]

    def clean(self):
        super().clean()
        if self.system_key and self.template_id:
            dup = VisitTemplateQuestion.objects.filter(
                template_id=self.template_id,
                system_key=self.system_key,
            ).exclude(pk=self.pk).exists()
            if dup:
                raise ValidationError({
                    'system_key': f"يوجد بالفعل سؤال آخر بالمفتاح النظامي '{self.system_key}' في هذا النموذج."
                })

    def save(self, *args, **kwargs):
        from django.db import transaction
        if self.system_key and self.template_id:
            with transaction.atomic():
                VisitTemplate.objects.select_for_update().filter(pk=self.template_id).first()
                dup = VisitTemplateQuestion.objects.filter(
                    template_id=self.template_id,
                    system_key=self.system_key,
                ).exclude(pk=self.pk).exists()
                if dup:
                    raise ValidationError({
                        'system_key': f"يوجد بالفعل سؤال آخر بالمفتاح النظامي '{self.system_key}' في هذا النموذج."
                    })
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.template.display_name_ar} - {self.text_ar}"

    @property
    def is_product_restricted(self):
        """True when this suggested_products question explicitly restricts its allowed products."""
        if self.question_type != 'suggested_products':
            return False
        if self.restrict_products:
            return True
        if not self.pk:
            return False
        prefetched = getattr(self, '_prefetched_objects_cache', {})
        if 'allowed_products' in prefetched:
            return len(prefetched['allowed_products']) > 0
        return self.allowed_products.exists()

    def get_eligible_allowed_products(self):
        """Returns active, sellable products explicitly assigned to this question."""
        return self.allowed_products.filter(is_active=True, sellable=True).order_by('name')

    def get_effective_products_pool(self):
        """
        Authoritative active+sellable product pool for a `suggested_products` question:
        1. If this question is restricted (`restrict_products=True` or has `allowed_products`),
           return ONLY its eligible active+sellable `allowed_products`.
        2. Otherwise (unrestricted), fall back to `template.get_suggested_products_pool()`
           so existing templates preserve 100% of their legacy behavior.
        """
        if self.is_product_restricted:
            return self.get_eligible_allowed_products()
        if self.template_id:
            return self.template.get_suggested_products_pool()
        from catalog.models import Product
        return Product.get_eligible_for_visits()


class PlannedVisitDay(models.Model):
    STATUS_CHOICES = [
        ('new', 'New'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]

    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='planned_visit_days', verbose_name="المسئول")
    date = models.DateField(db_index=True, verbose_name="تاريخ اليوم")
    status = models.CharField(max_length=30, default='new', choices=STATUS_CHOICES, verbose_name="حالة اليوم")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "خطة يوم زيارات"
        verbose_name_plural = "خطط أيام الزيارات"
        unique_together = ('assignee', 'date')
        ordering = ['date']

    def __str__(self):
        return f"{self.assignee} - {self.date}"


class VisitPlan(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending Approval'),
        ('approved', 'Approved'),
        ('disapproved', 'Disapproved'),
    ]
    EDIT_STATUS_CHOICES = [
        ('none', 'عادي'),
        ('edit_requested', 'بانتظار موافقة التعديل'),
        ('editing', 'قيد التعديل — الخطة غير نشطة'),
    ]

    plan_id = models.CharField(max_length=50, unique=True, db_index=True, verbose_name="رقم الخطة")
    assignee = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='visit_plans', verbose_name="المسؤول")
    date = models.DateField(db_index=True, verbose_name="تاريخ الخطة")
    comment = models.TextField(blank=True, default='', verbose_name="ملاحظات الخطة")
    
    approval_status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="حالة الاعتماد")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_visit_plans', verbose_name="معتمد بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    approval_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات الاعتماد / الرفض")

    edit_status = models.CharField(max_length=25, choices=EDIT_STATUS_CHOICES, default='none', db_index=True, verbose_name="حالة التعديل")
    editing_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='active_editing_plans', verbose_name="المستخدم القائم بالتعديل")
    editing_started_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ بدء التعديل")
    revision = models.PositiveIntegerField(default=1, verbose_name="رقم الإصدار")
    filter_snapshot = models.JSONField(default=dict, blank=True, verbose_name="فلاتر إنشاء الخطة")
    templates_snapshot = models.JSONField(default=dict, blank=True, verbose_name="قوالب إنشاء الخطة")
    copied_from = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='copied_plans', verbose_name="منسوخة من الخطة")

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_visit_plans', verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "خطة زيارات"
        verbose_name_plural = "خطط الزيارات"
        ordering = ['-date', '-id']

    def __str__(self):
        return f"{self.plan_id} ({self.assignee} - {self.date})"

    def save(self, *args, **kwargs):
        if not self.plan_id:
            import uuid
            new_id = self.generate_plan_id(self.date)
            while VisitPlan.objects.filter(plan_id=new_id).exists():
                seq_part = new_id.split('-')[-1]
                try:
                    next_seq = int(seq_part) + 1
                    prefix = '-'.join(new_id.split('-')[:-1])
                    new_id = f"{prefix}-{next_seq:04d}"
                except Exception:
                    new_id = f"PLAN-{uuid.uuid4().hex[:8].upper()}"
            self.plan_id = new_id
        super().save(*args, **kwargs)

    @classmethod
    def generate_plan_id(cls, date=None):
        from django.utils import timezone
        d = date or timezone.localdate()
        date_str = d.strftime('%Y%m%d')
        prefix = f"PLAN-{date_str}-"
        latest = cls.objects.filter(plan_id__startswith=prefix).order_by('-plan_id').first()
        if latest:
            try:
                seq = int(latest.plan_id.split('-')[-1]) + 1
            except Exception:
                seq = cls.objects.filter(date=d).count() + 1
        else:
            seq = 1
        return f"{prefix}{seq:04d}"

    @property
    def is_approved(self):
        return self.approval_status == 'approved'

    @property
    def is_pending(self):
        return self.approval_status == 'pending'

    @property
    def is_disapproved(self):
        return self.approval_status == 'disapproved'

    @property
    def approval_display_ar(self):
        mapping = {
            'pending': 'قيد الاعتماد',
            'approved': 'معتمدة',
            'disapproved': 'مرفوضة',
        }
        return mapping.get(self.approval_status, self.approval_status)

    @property
    def approval_badge_class(self):
        mapping = {
            'pending': 'bg-amber-100 text-amber-800 border-amber-300',
            'approved': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'disapproved': 'bg-rose-100 text-rose-800 border-rose-300',
        }
        return mapping.get(self.approval_status, 'bg-slate-100 text-slate-700')

    @property
    def is_editing(self):
        return self.edit_status == 'editing'

    @property
    def is_edit_requested(self):
        return self.edit_status == 'edit_requested'

    @property
    def is_editable_date(self):
        return self.date >= timezone.localdate()

    @property
    def edit_status_display_ar(self):
        return dict(self.EDIT_STATUS_CHOICES).get(self.edit_status, '')


class VisitPlanEditRequest(models.Model):
    STATUS_CHOICES = [
        ('pending', 'بانتظار موافقة التعديل'),
        ('approved', 'تمت الموافقة (قيد التعديل)'),
        ('rejected', 'مرفوض'),
        ('completed', 'مكتمل'),
        ('cancelled', 'ملغى'),
    ]

    plan = models.ForeignKey(VisitPlan, on_delete=models.CASCADE, related_name='edit_requests', verbose_name="خطة الزيارات")
    requested_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='visit_plan_edit_requests', verbose_name="مقدم الطلب")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="حالة الطلب")
    request_reason = models.TextField(blank=True, default='', verbose_name="سبب طلب التعديل")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_visit_plan_edit_requests', verbose_name="تمت المراجعة بواسطة")
    reviewed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ المراجعة")
    decision_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات الموافقة / الرفض")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الطلب")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ إنهاء التعديل")

    class Meta:
        verbose_name = "طلب تعديل خطة زيارات"
        verbose_name_plural = "طلبات تعديل خطط الزيارات"
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['plan'],
                condition=models.Q(status='pending'),
                name='unique_pending_edit_req_per_plan',
            ),
        ]

    def clean(self):
        super().clean()
        if self.status == 'pending' and self.plan_id:
            dup = VisitPlanEditRequest.objects.filter(
                plan_id=self.plan_id,
                status='pending',
            ).exclude(pk=self.pk).exists()
            if dup:
                raise ValidationError({
                    'plan': "يوجد بالفعل طلب تعديل معلق لهذه الخطة."
                })

    def save(self, *args, **kwargs):
        from django.db import transaction
        if self.status == 'pending' and self.plan_id:
            with transaction.atomic():
                VisitPlan.objects.select_for_update().filter(pk=self.plan_id).first()
                dup = VisitPlanEditRequest.objects.filter(
                    plan_id=self.plan_id,
                    status='pending',
                ).exclude(pk=self.pk).exists()
                if dup:
                    raise ValidationError({
                        'plan': "يوجد بالفعل طلب تعديل معلق لهذه الخطة."
                    })
                return super().save(*args, **kwargs)
        return super().save(*args, **kwargs)

    def __str__(self):
        return f"طلب تعديل #{self.pk} - {self.plan.plan_id} ({self.get_status_display()})"


class Visit(models.Model):
    STATUS_CHOICES = [
        ('planned', 'Planned'),
        ('started', 'Started'),
        ('finished', 'Finished'),
        ('cancelled', 'Cancelled'),
    ]

    APPROVAL_CHOICES = [
        ('pending', 'Pending'),
        ('approved', 'Approved'),
        ('disapproved', 'Disapproved'),
    ]

    serial_num = models.IntegerField(unique=True, db_index=True, verbose_name="رقم الزيارة")
    contact = models.ForeignKey('contacts.Contact', on_delete=models.CASCADE, related_name='visits', verbose_name="جهة الاتصال")
    contact_address = models.ForeignKey(
        'contacts.ContactAddress',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='visits',
        verbose_name="عنوان الزيارة",
    )
    contact_address_title = models.CharField(
        max_length=150,
        blank=True,
        default='',
        verbose_name="اسم العنوان (لقطة)",
    )
    contact_address_text = models.CharField(
        max_length=500,
        blank=True,
        default='',
        verbose_name="تفاصيل العنوان (لقطة)",
    )
    template = models.ForeignKey(VisitTemplate, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits', verbose_name="قالب الزيارة")
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='visits_conducted', verbose_name="المسؤول")
    plan = models.ForeignKey(VisitPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits', verbose_name="خطة الزيارات")
    is_planned = models.BooleanField(default=False, db_index=True, verbose_name="مخططة")
    
    date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ الزيارة")
    time = models.TimeField(null=True, blank=True, db_index=True, verbose_name="وقت الزيارة المحدد")
    visit_time = models.DateTimeField(default=timezone.now, verbose_name="وقت الزيارة")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="بدأ في")
    ended_at = models.DateTimeField(null=True, blank=True, verbose_name="انتهى في")
    duration = models.IntegerField(default=0, help_text="المدة بالثواني أو ميلي ثانية", verbose_name="المدة")
    
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='finished', db_index=True, verbose_name="الحالة")
    approval_status = models.CharField(max_length=30, choices=APPROVAL_CHOICES, default='pending', db_index=True, verbose_name="حالة الاعتماد")
    
    OUTCOME_ELIGIBILITY_CHOICES = [
        ('counted', 'محتسبة (زيارة ناجحة)'),
        ('unsuccessful', 'غير محتسبة (زيارة غير ناجحة)'),
        ('unknown', 'غير محددة (محتسبة افتراضياً)'),
    ]

    is_successful = models.BooleanField(default=True, verbose_name="زيارة ناجحة")
    outcome_eligibility = models.CharField(
        max_length=16,
        choices=OUTCOME_ELIGIBILITY_CHOICES,
        default='unknown',
        db_index=True,
        verbose_name="أهلية الاحتساب التحليلي",
    )
    doubled = models.BooleanField(default=False, verbose_name="زيارة مزدوجة")
    mode = models.CharField(max_length=50, default='checkin_checkout', verbose_name="الوضع")
    
    questionnaire_answers = models.JSONField(default=dict, blank=True, verbose_name="إجابات الاستبيان")
    detailed_products = models.ManyToManyField('catalog.Product', blank=True, related_name='detailed_in_visits', verbose_name="المنتجات المشروحة")
    
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="خط العرض المسجل")
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="خط الطول المسجل")
    device_accuracy = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="دقة الجهاز (متر)")
    distance = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="المسافة المحسوبة (متر)")
    allowed_distance = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="المسافة المسموح بها (متر)")
    distance_discrepancy = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="فارق المسافة عن النطاق (متر)")
    requires_approval_due_to_distance = models.BooleanField(default=False, verbose_name="يتطلب اعتماد المدير بسبب تجاوز المسافة")
    waiting_for_reapproval = models.BooleanField(default=False, verbose_name="بانتظار إعادة الاعتماد بعد التعديل")
    location_verified = models.BooleanField(default=True, verbose_name="الموقع محقق")
    location_status = models.CharField(max_length=150, blank=True, default='', verbose_name="حالة الموقع")
    verification_status = models.CharField(max_length=50, default='verified', verbose_name="حالة الاستكمال")
    customer_latitude_snapshot = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="خط عرض العميل")
    customer_longitude_snapshot = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="خط طول العميل")
    
    # Distinguishable GPS Bypass Fields (Start vs End)
    gps_forced_start = models.BooleanField(default=False, verbose_name="تجاوز GPS عند البدء")
    gps_forced_end = models.BooleanField(default=False, verbose_name="تجاوز GPS عند الإنهاء")
    gps_forced_start_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits_gps_forced_start', verbose_name="تجاوز GPS البدء بواسطة")
    gps_forced_start_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت تجاوز GPS البدء")
    gps_forced_end_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits_gps_forced_end', verbose_name="تجاوز GPS الإنهاء بواسطة")
    gps_forced_end_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت تجاوز GPS الإنهاء")

    # Server-Side GPS Integrity / Suspicious Location Detection (Read-only to non-authorized roles)
    GPS_INTEGRITY_STATUS_CHOICES = [
        ('normal', 'طبيعي'),
        ('suspicious', 'مشبوه'),
        ('confirmed_manipulation', 'تلاعب مؤكد'),
        ('undetermined', 'غير محدد'),
    ]
    gps_integrity_status = models.CharField(
        max_length=32,
        choices=GPS_INTEGRITY_STATUS_CHOICES,
        default='normal',
        db_index=True,
        verbose_name="حالة نزاهة الموقع (GBS)"
    )
    gps_integrity_checked_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت فحص نزاهة الموقع")
    gps_suspicion_signals = models.JSONField(default=list, blank=True, verbose_name="إشارات الاشتباه في الموقع")
    gps_suspicion_reason = models.TextField(blank=True, default='', verbose_name="سبب تصنيف الموقع")
    gps_integrity_context = models.JSONField(default=dict, blank=True, verbose_name="سياق فحص نزاهة الموقع")
    gps_detector_version = models.CharField(max_length=20, blank=True, default='v1', verbose_name="إصدار محرك فحص الموقع")

    bypassed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits_bypassed', verbose_name="تم التجاوز بواسطة")
    bypassed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ ووقت التجاوز")
    bypass_reason = models.CharField(max_length=255, blank=True, default='', verbose_name="سبب التجاوز")
    duplicate_confirmed = models.BooleanField(default=False, db_index=True, verbose_name="تأكيد إنشاء زيارة مكررة")

    approval_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات الاعتماد / الرفض")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits_approved', verbose_name="معتمد بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ ووقت الاعتماد / الرفض")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='visits_created', verbose_name="أنشئ بواسطة")
    edited_by_creator = models.BooleanField(default=False, db_index=True, verbose_name="تم التعديل بواسطة المنشئ")
    last_edited_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='visits_last_edited',
        verbose_name="آخر تعديل بواسطة",
    )
    last_edited_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ آخر تعديل")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


    class Meta:
        verbose_name = "زيارة"
        verbose_name_plural = "الزيارات"
        ordering = [
            '-date',
            models.F('ended_at').desc(nulls_last=True),
            models.F('started_at').desc(nulls_last=True),
            '-id',
        ]
        indexes = [
            models.Index(fields=['date', 'status', 'is_planned'], name='visit_date_stat_plan_idx'),
            models.Index(fields=['owner', 'date', 'status'], name='visit_owner_date_stat_idx'),
            models.Index(fields=['contact', 'date', 'status'], name='visit_cont_date_stat_idx'),
            models.Index(fields=['-date', '-ended_at'], name='visit_date_ended_idx'),
            models.Index(
                fields=['date', 'status', 'approval_status', 'outcome_eligibility'],
                name='visit_analytics_period_idx',
            ),
            models.Index(
                fields=['contact', 'status', 'approval_status', 'outcome_eligibility', '-date'],
                name='visit_contact_last_qual_idx',
            ),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=['owner'],
                condition=models.Q(status='started', ended_at__isnull=True),
                name='unique_open_visit_per_owner',
            ),
        ]

    def clean(self):
        super().clean()
        if self.contact_address_id and self.contact_id:
            if self.contact_address.contact_id != self.contact_id:
                raise ValidationError({
                    'contact_address': "العنوان المحدد لا ينتمي لجهة الاتصال المختارة."
                })
        if self.status == 'started' and self.ended_at is None and self.owner_id:
            qs = Visit.objects.filter(owner_id=self.owner_id, status='started', ended_at__isnull=True)
            if self.pk:
                qs = qs.exclude(pk=self.pk)
            conflict = qs.first()
            if conflict:
                raise ValidationError({
                    'status': f"لا يمكن فتح أكثر من زيارة نشطة للمسؤول في نفس الوقت (الزيارة المفتوحة حالياً #{conflict.serial_num})."
                })

    @property
    def resolved_address_title(self):
        if self.contact_address_title:
            return self.contact_address_title
        if self.contact_address_id and self.contact_address:
            return self.contact_address.title or ('العنوان الرئيسي' if self.contact_address.is_main else f'عنوان #{self.contact_address_id}')
        return ''

    @property
    def resolved_address_text(self):
        if self.contact_address_text:
            return self.contact_address_text
        if self.contact_address_id and self.contact_address:
            parts = []
            if self.contact_address.area:
                parts.append(self.contact_address.area.name)
            if self.contact_address.brick:
                parts.append(self.contact_address.brick.name)
            if self.contact_address.sub_area:
                parts.append(self.contact_address.sub_area)
            if self.contact_address.street_address:
                parts.append(self.contact_address.street_address)
            return ' - '.join(parts)
        return ''

    def __str__(self):
        return f"Visit #{self.serial_num} - {self.contact.name}"

    def save(self, *args, **kwargs):
        from django.contrib.auth import get_user_model
        from django.db import transaction

        if self.status == 'started' and self.ended_at is None and self.owner_id:
            with transaction.atomic():
                get_user_model().objects.select_for_update().filter(pk=self.owner_id).first()
                qs = Visit.objects.filter(owner_id=self.owner_id, status='started', ended_at__isnull=True)
                if self.pk:
                    qs = qs.exclude(pk=self.pk)
                conflict = qs.first()
                if conflict:
                    raise ValidationError({
                        'status': f"لا يمكن فتح أكثر من زيارة نشطة للمسؤول في نفس الوقت (الزيارة المفتوحة حالياً #{conflict.serial_num})."
                    })
                if not self.serial_num:
                    max_serial = Visit.objects.aggregate(models.Max('serial_num'))['serial_num__max']
                    self.serial_num = (max_serial or 1000) + 1
                return super().save(*args, **kwargs)

        if not self.serial_num:
            max_serial = Visit.objects.aggregate(models.Max('serial_num'))['serial_num__max']
            self.serial_num = (max_serial or 1000) + 1
        return super().save(*args, **kwargs)

    @property
    def formatted_time(self):
        if self.time:
            hour_12 = self.time.hour % 12
            if hour_12 == 0:
                hour_12 = 12
            period = 'م' if self.time.hour >= 12 else 'ص'
            return f"{hour_12:02d}:{self.time.minute:02d} {period}"
        return None

    @property
    def plan_type_display_ar(self):
        return "زيارة مخططة" if self.is_planned else "زيارة خارج الخطة"

    @property
    def plan_type_badge_class(self):
        if self.is_planned:
            return "bg-blue-50 text-blue-700 border-blue-200"
        return "bg-purple-50 text-purple-700 border-purple-200"

    @property
    def outcome_display(self):
        """Reads outcome from questionnaire_answers (Question 1)."""
        ans = self.questionnaire_answers or {}
        if self.template:
            q1 = self.template.questions.filter(order=1).first()
            if q1 and str(q1.id) in ans:
                val = ans[str(q1.id)]
                if val == 'successful' or val == 'زيارة ناجحة' or 'ناجحة' in str(val):
                    return 'زيارة ناجحة'
                elif val == 'unsuccessful' or val == 'غير ناجحة' or 'غير' in str(val):
                    return 'زيارة غير ناجحة'
                return str(val)
            for q in self.template.questions.all():
                if 'نتيجة' in q.text_ar or 'outcome' in q.text_en.lower():
                    if str(q.id) in ans:
                        val = ans[str(q.id)]
                        if val == 'successful':
                            return 'زيارة ناجحة'
                        elif val == 'unsuccessful':
                            return 'زيارة غير ناجحة'
                        return str(val)
        if hasattr(self, 'is_successful') and self.is_successful:
            return 'زيارة ناجحة'
        return 'زيارة غير ناجحة' if self.status == 'finished' else '–'

    @staticmethod
    def translate_answer_value(raw_v, q_lookup=None):
        s = str(raw_v).strip()
        s_low = s.lower()
        if q_lookup and s_low in q_lookup:
            return q_lookup[s_low]
        global_label_map = {
            'successful': 'زيارة ناجحة',
            'unsuccessful': 'زيارة غير ناجحة',
            'yes': 'نعم',
            'no': 'لا',
            'true': 'نعم',
            'false': 'لا',
        }
        if s_low in global_label_map:
            return global_label_map[s_low]
        return s

    def get_qa_display_list(self, product_map=None):
        """
        Returns a list of dicts with {'question_text': str, 'answer': str, 'order': int, 'question_type': str}
        mapping option keys ('successful', 'yes', etc.) and `suggested_products` IDs to their Arabic labels
        using the prefetched template.questions cache (zero N+1 when prefetched/preloaded).
        """
        res = []
        q_map = {}
        opt_map = {}
        q_order_map = {}
        q_type_map = {}
        has_sp_question = False
        if self.template_id:
            # Iterate prefetched cache in Python without triggering extra .order_by() SQL
            questions = sorted(self.template.questions.all(), key=lambda x: (x.order, x.id))
            for q in questions:
                qid_str = str(q.id)
                q_map[qid_str] = q.text_ar or q.text_en or f"سؤال #{q.order}"
                q_order_map[qid_str] = q.order
                q_type_map[qid_str] = q.question_type
                if q.question_type == 'suggested_products' and q.is_active:
                    has_sp_question = True
                if isinstance(q.options, list):
                    lookup = {}
                    for opt in q.options:
                        if isinstance(opt, dict):
                            val_k = str(opt.get('value', '')).strip()
                            lbl = opt.get('text_ar') or opt.get('text_en') or val_k
                            if val_k:
                                lookup[val_k.lower()] = lbl
                    opt_map[qid_str] = lookup

        answers = self.questionnaire_answers or {}
        effective_pmap = product_map if product_map is not None else getattr(self, '_qa_product_map', None)
        if effective_pmap is None:
            effective_pmap = {}

        # Collect any missing product IDs for suggested_products questions in a single query
        needed_pids = set()
        for q_id, val in answers.items():
            qid_str = str(q_id)
            if q_type_map.get(qid_str) == 'suggested_products' and val not in (None, '', []):
                items = val if isinstance(val, (list, tuple)) else [val]
                for item in items:
                    if str(item).isdigit():
                        pid = int(item)
                        if pid not in effective_pmap:
                            needed_pids.add(pid)
        if needed_pids:
            from catalog.models import Product
            fetched = dict(Product.objects.filter(id__in=needed_pids).values_list('id', 'name'))
            effective_pmap = {**effective_pmap, **fetched}

        for q_id, val in answers.items():
            qid_str = str(q_id)
            q_text = q_map.get(qid_str, f"سؤال #{q_id}")
            q_type = q_type_map.get(qid_str, '')
            q_lookup = opt_map.get(qid_str)
            if q_type == 'suggested_products':
                items = val if isinstance(val, (list, tuple)) else ([val] if val not in (None, '') else [])
                prod_names = []
                for item in items:
                    if str(item).isdigit():
                        pid = int(item)
                        prod_names.append(effective_pmap.get(pid, f"منتج #{pid}"))
                    elif item not in (None, ''):
                        prod_names.append(str(item))
                val_str = '، '.join(prod_names) if prod_names else '—'
            elif isinstance(val, list):
                cleaned = [self.translate_answer_value(item, q_lookup) for item in val if item not in (None, '')]
                val_str = '، '.join(cleaned) if cleaned else '—'
            elif val is None or val == '':
                val_str = '—'
            else:
                val_str = self.translate_answer_value(val, q_lookup)
            res.append({
                'question_text': q_text,
                'answer': val_str,
                'order': q_order_map.get(qid_str, 999),
                'question_type': q_type,
            })
        res.sort(key=lambda item: item['order'])

        if self.pk and not has_sp_question:
            det_prods = list(self.detailed_products.all())
            if det_prods:
                res.append({
                    'question_text': 'المنتجات المشروحة (Product Detailing)',
                    'answer': '، '.join(p.name for p in det_prods),
                    'order': 10000,
                    'question_type': 'detailed_products',
                })
        return res

    @property
    def status_display_ar(self):
        mapping = {
            'planned': 'مخططة',
            'started': 'جارية',
            'finished': 'منتهية',
            'cancelled': 'ملغاة',
        }
        return mapping.get(self.status, self.status)

    @property
    def status_badge_class(self):
        mapping = {
            'started': 'bg-amber-100 text-amber-800 border-amber-300',
            'finished': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'planned': 'bg-sky-100 text-sky-800 border-sky-300',
            'cancelled': 'bg-rose-100 text-rose-800 border-rose-300',
        }
        return mapping.get(self.status, 'bg-gray-100 text-gray-800 border-gray-300')

    @property
    def approval_display_ar(self):
        mapping = {
            'pending': 'قيد الاعتماد',
            'approved': 'معتمدة',
            'disapproved': 'مرفوضة',
        }
        return mapping.get(self.approval_status, self.approval_status)

    @property
    def approval_badge_class(self):
        mapping = {
            'pending': 'bg-amber-100 text-amber-800 border-amber-300',
            'approved': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'disapproved': 'bg-rose-100 text-rose-800 border-rose-300',
        }
        return mapping.get(self.approval_status, 'bg-gray-100 text-gray-800 border-gray-300')

    @property
    def verification_badge_icon(self):
        if self.verification_status == 'verified' and self.location_verified:
            return 'gpp_good'
        elif self.verification_status == 'force_bypassed':
            return 'gpp_maybe'
        return 'gpp_maybe' if not self.location_verified else 'gpp_good'

    @property
    def verification_badge_color(self):
        if self.verification_status == 'verified' and self.location_verified:
            return 'text-emerald-600 bg-emerald-50 border-emerald-200'
        elif self.verification_status == 'force_bypassed':
            return 'text-amber-600 bg-amber-50 border-amber-200'
        return 'text-rose-600 bg-rose-50 border-rose-200'

    @property
    def distance_formatted(self):
        if self.distance is not None:
            return f"{float(self.distance):.2f} m"
        return "غير محدد"

    @property
    def effective_allowed_distance(self):
        if self.allowed_distance is not None:
            return float(self.allowed_distance)
        from master_data.models import LocationSettings
        return float(LocationSettings.get_settings().get_effective_tolerance(self.template))

    @property
    def duration_formatted(self):
        """
        Calculates and formats visit duration nicely in Arabic.
        If duration is 0 but started_at and ended_at exist, computes duration dynamically.
        """
        secs = self.duration
        if (not secs or secs == 0) and self.started_at and self.ended_at:
            secs = max(1, int((self.ended_at - self.started_at).total_seconds()))

        if not secs or secs <= 0:
            return "0 دقيقة"

        if secs < 60:
            return f"{secs} ثانية"

        mins = secs // 60
        remaining_secs = secs % 60
        if mins < 60:
            if remaining_secs > 0:
                return f"{mins} دقيقة و {remaining_secs} ثانية"
            return f"{mins} دقيقة"

        hours = mins // 60
        rem_mins = mins % 60
        if rem_mins > 0:
            return f"{hours} ساعة و {rem_mins} دقيقة"
        return f"{hours} ساعة"

    @property
    def verification_status_display_ar(self):
        mapping = {
            'verified': 'تم التحقق بنجاح',
            'force_bypassed': 'تم تجاهل التحقق بالقوة',
            'unverified': 'غير محقق',
        }
        return mapping.get(self.verification_status, self.verification_status)

    @property
    def gps_integrity_status_display_ar(self):
        mapping = {
            'normal': 'طبيعي',
            'suspicious': 'مشبوه',
            'confirmed_manipulation': 'تلاعب مؤكد',
            'undetermined': 'غير محدد',
        }
        return mapping.get(self.gps_integrity_status, self.gps_integrity_status)

    @property
    def gps_integrity_badge_class(self):
        mapping = {
            'normal': 'bg-emerald-50 text-emerald-700 border-emerald-200',
            'suspicious': 'bg-amber-50 text-amber-800 border-amber-300',
            'confirmed_manipulation': 'bg-rose-50 text-rose-800 border-rose-300',
            'undetermined': 'bg-slate-100 text-slate-600 border-slate-200',
        }
        return mapping.get(self.gps_integrity_status, 'bg-slate-100 text-slate-600 border-slate-200')


class PlannedVisitItem(models.Model):
    plan_day = models.ForeignKey(PlannedVisitDay, on_delete=models.CASCADE, related_name='items', verbose_name="خطة اليوم")
    plan = models.ForeignKey(VisitPlan, on_delete=models.SET_NULL, null=True, blank=True, related_name='planned_items', verbose_name="خطة الزيارات")
    order = models.PositiveIntegerField(default=1, verbose_name="الترتيب")
    contact = models.ForeignKey('contacts.Contact', on_delete=models.CASCADE, related_name='planned_visit_items', verbose_name="العميل")
    template = models.ForeignKey(VisitTemplate, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="القالب")
    is_executed = models.BooleanField(default=False, verbose_name="تم التنفيذ")
    visit = models.OneToOneField(Visit, on_delete=models.SET_NULL, null=True, blank=True, related_name='planned_source_item', verbose_name="الزيارة المنفذة")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات التخطيط")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "عنصر زيارة مخططة"
        verbose_name_plural = "عناصر الزيارات المخططة"
        ordering = ['order', 'id']

    def __str__(self):
        return f"{self.plan_day.date} - #{self.order} {self.contact.name}"


class VisitSampleItem(models.Model):
    visit = models.ForeignKey(Visit, on_delete=models.CASCADE, related_name='samples', verbose_name="الزيارة")
    product = models.ForeignKey('catalog.Product', on_delete=models.CASCADE, related_name='visit_samples', verbose_name="المنتج/العينة")
    quantity = models.PositiveIntegerField(default=1, verbose_name="الكمية الموزعة")
    notes = models.CharField(max_length=255, blank=True, default='', verbose_name="ملاحظات")

    class Meta:
        verbose_name = "عينة زيارة"
        verbose_name_plural = "عينات الزيارات"

    def __str__(self):
        return f"{self.product.name} ({self.quantity})"


class VisitExpense(models.Model):
    visit = models.ForeignKey(Visit, on_delete=models.CASCADE, related_name='expenses', verbose_name="الزيارة")
    expense_type = models.CharField(max_length=100, verbose_name="نوع المصروف")
    amount = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, verbose_name="المبلغ")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")

    class Meta:
        verbose_name = "مصروف زيارة"
        verbose_name_plural = "مصروفات الزيارات"

    def __str__(self):
        return f"{self.expense_type} - {self.amount}"


class ApprovalAuditLog(models.Model):
    RECORD_TYPES = [
        ('visit', 'زيارة ميدانية'),
        ('agreement', 'اتفاقية'),
        ('sales_order', 'أمر بيع'),
        ('purchase_order', 'أمر شراء'),
        ('sales_return', 'مرتجع بيع'),
        ('purchase_return', 'مرتجع شراء'),
    ]
    ACTION_CHOICES = [
        ('created', 'إنشاء السجل / الزيارة'),
        ('submitted', 'تقديم للاعتماد'),
        ('approved', 'اعتماد'),
        ('rejected', 'رفض'),
        ('resubmitted', 'إعادة تقديم بعد التعديل'),
        ('edited_reapproval_required', 'تعديل السجل (يتطلب اعتماد المدير)'),
        ('edited_by_manager', 'تعديل بيانات السجل'),
        ('distance_bypass', 'تجاوز شرط المسافة'),
        ('distance_exception_requested', 'طلب استثناء مسافة واعتماد المدير'),
        ('status_changed', 'تغيير الحالة'),
        ('sent_to_agenda', 'إرسال لجدول الأعمال'),
        ('cancelled', 'إلغاء السجل'),
        ('answers_updated', 'تعديل إجابات الاستبيان'),
        ('visit_deleted', 'حذف الزيارة غير المنتهية'),
        ('deleted', 'حذف'),
    ]

    record_type = models.CharField(max_length=20, choices=RECORD_TYPES, db_index=True, verbose_name="نوع السجل")
    visit = models.ForeignKey(Visit, on_delete=models.CASCADE, null=True, blank=True, related_name='approval_history', verbose_name="الزيارة")
    agreement = models.ForeignKey(Agreement, on_delete=models.CASCADE, null=True, blank=True, related_name='approval_history', verbose_name="الاتفاقية")
    sales_order = models.ForeignKey('sales.SalesOrder', on_delete=models.CASCADE, null=True, blank=True, related_name='approval_history', verbose_name="أمر البيع")
    purchase_order = models.ForeignKey('purchases.PurchaseOrder', on_delete=models.CASCADE, null=True, blank=True, related_name='approval_history', verbose_name="أمر الشراء")
    sales_return = models.ForeignKey('sales.SalesReturnOrder', on_delete=models.CASCADE, null=True, blank=True, related_name='approval_history', verbose_name="مرتجع البيع")
    purchase_return = models.ForeignKey('purchases.PurchaseReturnOrder', on_delete=models.CASCADE, null=True, blank=True, related_name='approval_history', verbose_name="مرتجع الشراء")
    action = models.CharField(max_length=30, choices=ACTION_CHOICES, db_index=True, verbose_name="نوع الإجراء")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approval_actions_logged', verbose_name="المستخدم المنفذ")
    status_before = models.CharField(max_length=50, blank=True, verbose_name="الحالة السابقة")
    status_after = models.CharField(max_length=50, blank=True, verbose_name="الحالة الجديدة")
    reason = models.TextField(blank=True, default='', verbose_name="السبب / الملاحظات")
    changes = models.JSONField(default=list, blank=True, verbose_name="تفاصيل التغييرات")
    approval_required = models.BooleanField(default=False, verbose_name="يتطلب اعتماد")
    context_data = models.JSONField(default=dict, blank=True, verbose_name="بيانات السياق")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="عنوان IP")
    created_at = models.DateTimeField(auto_now_add=True, db_index=True, verbose_name="تاريخ ووقت الإجراء")

    class Meta:
        verbose_name = "سجل تدقيق الاعتماد"
        verbose_name_plural = "سجلات تدقيق الاعتمادات"
        ordering = ['-created_at']

    def __str__(self):
        if self.visit:
            target = f"Visit #{self.visit.serial_num}"
        elif self.agreement:
            target = f"Agreement #{self.agreement.serial_num}"
        elif self.sales_order:
            target = f"Sales Order #{self.sales_order.order_number}"
        elif self.purchase_order:
            target = f"Purchase Order #{self.purchase_order.order_number}"
        elif self.sales_return:
            target = f"Sales Return #{self.sales_return.order_number}"
        elif self.purchase_return:
            target = f"Purchase Return #{self.purchase_return.order_number}"
        else:
            target = "Record"
        return f"[{self.get_action_display()}] {target} by {self.actor} at {self.created_at.strftime('%Y-%m-%d %H:%M')}"


class AgendaTodo(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='agenda_todos', verbose_name="المستخدم")
    date = models.DateField(db_index=True, verbose_name="تاريخ المهمة")
    title = models.CharField(max_length=255, verbose_name="العنوان")
    is_completed = models.BooleanField(default=False, verbose_name="مكتمل")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "مهمة جدول الأعمال"
        verbose_name_plural = "مهام جدول الأعمال"
        ordering = ['is_completed', '-created_at']

    def __str__(self):
        return f"{self.user} - {self.date}: {self.title}"

