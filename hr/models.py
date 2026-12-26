import re
from datetime import time
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


EGYPT_NID_RE = re.compile(r'^[23]\d{13}$')


def default_weekend_days():
    """Approved Q4.1: Friday (4) and Saturday (5) as weekly holidays (Python weekday: Mon=0..Sun=6)."""
    return [4, 5]


class Administration(models.Model):
    name = models.CharField(max_length=150, unique=True, verbose_name="اسم الإدارة")
    code = models.CharField(max_length=30, unique=True, verbose_name="كود الإدارة")
    is_active = models.BooleanField(default=True, verbose_name="مفعلة")
    display_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "إدارة"
        verbose_name_plural = "الإدارات"
        ordering = ['display_order', 'name']

    def __str__(self):
        return self.name


class Department(models.Model):
    name = models.CharField(max_length=150, verbose_name="اسم القسم")
    code = models.CharField(max_length=30, unique=True, verbose_name="كود القسم")
    administration = models.ForeignKey(
        Administration, on_delete=models.PROTECT, related_name='departments', verbose_name="الإدارة"
    )
    manager = models.ForeignKey(
        'Employee', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='managed_departments', verbose_name="مدير القسم"
    )
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    display_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "قسم"
        verbose_name_plural = "الأقسام"
        unique_together = ('administration', 'name')
        ordering = ['administration__display_order', 'display_order', 'name']

    def __str__(self):
        return f"{self.name} ({self.administration.name})"


class JobTitle(models.Model):
    job_family = models.CharField(max_length=120, blank=True, default='', verbose_name="الوظيفة / التخصص الوظيفي")
    title = models.CharField(max_length=150, unique=True, verbose_name="المسمى الوظيفي")
    title_en = models.CharField(max_length=150, blank=True, default='', verbose_name="المسمى بالإنجليزية")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "مسمى وظيفي"
        verbose_name_plural = "الوظائف والمسميات الوظيفية"
        ordering = ['title']

    def __str__(self):
        return self.title


def default_working_days():
    """Egyptian default working days: Sun(6), Mon(0), Tue(1), Wed(2), Thu(3)."""
    return [6, 0, 1, 2, 3]


class WorkSchedule(models.Model):
    """Configurable workday schedule for office and field employees (Blocker 2 configurable policy)."""
    name = models.CharField(max_length=120, unique=True, verbose_name="اسم جدول العمل")
    start_time = models.TimeField(default=time(9, 0), verbose_name="وقت بداية العمل")
    end_time = models.TimeField(default=time(17, 0), verbose_name="وقت نهاية العمل")
    working_days = models.JSONField(
        default=default_working_days,
        verbose_name="أيام العمل الأسبوعية (0=الإثنين..6=الأحد)",
    )
    break_minutes = models.PositiveSmallIntegerField(default=0, verbose_name="مدة الراحة (دقائق)")
    is_overnight = models.BooleanField(default=False, verbose_name="وردية ليلية (تمتد لليوم التالي)")
    grace_minutes = models.PositiveSmallIntegerField(default=15, verbose_name="فترة السماح للتأخير (دقائق)")
    early_departure_grace_minutes = models.PositiveSmallIntegerField(default=15, verbose_name="سماح الانصراف المبكر (دقائق)")
    min_half_day_hours = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('4.00'), verbose_name="الحد الأدنى لنصف يوم (ساعات)")
    standard_work_hours = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('8.00'), verbose_name="ساعات العمل القياسية")
    require_gps = models.BooleanField(default=False, verbose_name="يتطلب إحداثيات GPS عند التسجيل")
    is_default = models.BooleanField(default=False, verbose_name="الجدول الافتراضي")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")

    class Meta:
        verbose_name = "جدول عمل"
        verbose_name_plural = "جداول ومواعيد العمل"
        ordering = ['-is_default', 'name']

    def is_working_day(self, w_date) -> bool:
        days = self.working_days if isinstance(self.working_days, list) and self.working_days else default_working_days()
        return w_date.weekday() in days

    def working_days_display_ar(self) -> str:
        day_names = {6: 'الأحد', 0: 'الإثنين', 1: 'الثلاثاء', 2: 'الأربعاء', 3: 'الخميس', 4: 'الجمعة', 5: 'السبت'}
        days = self.working_days if isinstance(self.working_days, list) and self.working_days else default_working_days()
        order = [6, 0, 1, 2, 3, 4, 5]
        return '، '.join(day_names[d] for d in order if d in days)

    def __str__(self):
        overnight_tag = ' (ليلي)' if self.is_overnight else ''
        return f"{self.name} ({self.start_time.strftime('%H:%M')} - {self.end_time.strftime('%H:%M')}){overnight_tag}"


class HRSettings(models.Model):
    """Singleton HR, Leave & Attendance configuration (provisional quotas clearly configurable)."""
    employee_code_prefix = models.CharField(max_length=15, default='EMP-', verbose_name="بادئة كود الموظف")
    employee_code_seq = models.PositiveIntegerField(default=0, verbose_name="آخر رقم تسلسلي للموظفين")
    weekend_days = models.JSONField(default=default_weekend_days, verbose_name="أيام العطلة الأسبوعية (0=الإثنين..6=الأحد)")

    # Provisional leave quotas (Blocker 1 — configurable without code changes)
    default_annual_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('21.0'), verbose_name="الرصيد السنوي الافتراضي (اعتيادي - مبدئي)")
    default_casual_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('6.0'), verbose_name="الرصيد السنوي الافتراضي (عارضة - مبدئي)")
    default_sick_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('180.0'), verbose_name="الرصيد الافتراضي (مرضي - مبدئي)")
    quotas_confirmed = models.BooleanField(default=False, verbose_name="تم اعتماد أرصدة الإجازات رسمياً من الإدارة")

    # Approved Q4.3 & Q4.4 & Q5
    allow_self_leave_approval = models.BooleanField(default=True, verbose_name="السماح بالاعتماد الذاتي للإجازة (لمن يملك صلاحية الاعتماد)")
    manual_carryover_only = models.BooleanField(default=True, verbose_name="ترحيل رصيد الإجازات الاعتيادية يدوياً بموافقة HR فقط")
    auto_sync_on_leave_status = models.BooleanField(default=False, verbose_name="تغيير حالة الموظف تلقائياً أثناء الإجازة القصيرة (معطّل حسب Q5)")

    # Configurable Global Vacation Restrictions (all defaults preserve existing behavior)
    max_future_booking_days = models.PositiveIntegerField(
        null=True, blank=True, verbose_name="الحد الأقصى للتقديم المسبق للإجازة (أيام — فارغ = مفتوح)"
    )
    allow_complementary_half_day_overlap = models.BooleanField(
        default=False, verbose_name="السماح بطلبين نصف يوم متكاملين (صباحي + مسائي) في نفس اليوم"
    )
    lock_paid_leaves_in_finalized_payroll = models.BooleanField(
        default=False, verbose_name="قفل تعديل/إلغاء الإجازات المدفوعة ضمن فترة كشف مرتبات معتمد"
    )
    require_rejection_reason = models.BooleanField(
        default=False, verbose_name="إلزام إدخال سبب عند رفض طلب الإجازة"
    )
    require_cancellation_reason = models.BooleanField(
        default=False, verbose_name="إلزام إدخال سبب عند إلغاء طلب الإجازة"
    )
    apply_rule_changes_to_pending_requests = models.BooleanField(
        default=False, verbose_name="إعادة تطبيق قيود الإجازات المحدثة على الطلبات المعلقة عند الاعتماد"
    )

    # Attendance policy flags (Blocker 2 — configurable)
    attendance_policy_confirmed = models.BooleanField(default=False, verbose_name="تم اعتماد سياسة الحضور والانصراف رسمياً")
    overtime_hourly_multiplier = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.35'), verbose_name="معامل احتساب الإضافي")
    # DEPRECATED (no-op): retained for existing DB schema compatibility
    allow_visit_attendance_sync = models.BooleanField(
        default=False,
        verbose_name="ربط اختياري بين الزيارات الميدانية والحضور (معطّل افتراضياً)"
    )
    document_expiry_alert_days = models.PositiveSmallIntegerField(default=30, verbose_name="التنبيه قبل انتهاء المستندات (أيام)")

    # Configurable Vacation Entitlement & Mid-Year Bracket Policies
    BRACKET_CHANGE_POLICIES = [
        ('prorated_mid_year', 'احتساب نسبي عند تاريخ الذكرى السنوية للخدمة (موصى به)'),
        ('next_year', 'تطبيق الشريحة الجديدة اعتباراً من السنة الميلادية التالية'),
        ('immediate_full_upgrade', 'إضافة كامل الفرق فور الوصول للذكري السنوية'),
    ]
    PRORATION_ROUNDING_CHOICES = [
        ('0.5', 'أقرب نصف يوم (0.5)'),
        ('1.0', 'أقرب يوم كامل (1.0)'),
        ('0.1', 'أقرب عشر يوم (0.1)'),
    ]
    MEETING_LOCATION_MODES = [
        ('branch', 'تحقق GPS حسب فرع الشركة'),
        ('custom_gps', 'تحقق GPS حسب موقع مخصص'),
        ('no_gps', 'بدون تحقق GPS (اجتماع عن بُعد / مرن)'),
    ]
    bracket_change_policy = models.CharField(
        max_length=30, choices=BRACKET_CHANGE_POLICIES, default='prorated_mid_year',
        verbose_name="سياسة تغير شريحة سنوات الخبرة خلال السنة"
    )
    proration_rounding = models.CharField(
        max_length=10, choices=PRORATION_ROUNDING_CHOICES, default='0.5',
        verbose_name="تقريب الرصيد النسبي للإجازات"
    )

    # Configurable National ID / Identity validation regex (blank = accept any non-empty ID for international staff)
    national_id_regex = models.CharField(
        max_length=120,
        blank=True,
        default=r'^[23]\d{13}$',
        verbose_name="نمط التحقق من الرقم القومي / الهوية (Regex)",
    )
    # Attendance GPS & Exception Defaults
    attendance_gps_verification_enabled = models.BooleanField(
        default=False, verbose_name="تفعيل التحقق الجغرافي GPS للحضور والانصراف"
    )
    ATTENDANCE_BRANCH_POLICIES = [
        ('assigned_branch_only', 'الفرع المخصص للموظف فقط'),
        ('any_company_branch', 'أي فرع مسجل ونشط للشركة'),
    ]
    attendance_branch_validation_policy = models.CharField(
        max_length=30, choices=ATTENDANCE_BRANCH_POLICIES, default='assigned_branch_only',
        verbose_name="سياسة مطابقة فرع الحضور والانصراف"
    )
    default_attendance_gps_tolerance_m = models.PositiveIntegerField(
        default=150, verbose_name="نطاق السماح الافتراضي لحضور الفروع (متر)"
    )
    attendance_gps_bypass_reason_mandatory = models.BooleanField(
        default=True, verbose_name="إلزام إدخال سبب عند تجاوز GPS للحضور"
    )

    # Sick Leave & Borrow / Salary Advance Defaults
    sick_leave_default_paid_pct = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('100.00'),
        verbose_name="نسبة أجر الإجازة المرضية المعتمدة افتراضياً (%)"
    )
    max_advance_percentage_of_salary = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('100.00'),
        verbose_name="الحد الأقصى للسلفة كنسبة من الراتب الشهري % (0 = بدون حد)"
    )
    allow_multiple_active_advances = models.BooleanField(
        default=True, verbose_name="السماح بتعدد السلف النشطة للموظف"
    )

    # Meeting Attendance Defaults
    default_meeting_grace_minutes = models.PositiveSmallIntegerField(
        default=10, verbose_name="فترة السماح الافتراضية للاجتماعات (دقيقة)"
    )
    default_meeting_checkin_open_before_minutes = models.PositiveSmallIntegerField(
        default=15, verbose_name="فتح تسجيل حضور الاجتماع قبل الموعد بـ (دقيقة)"
    )
    meeting_allow_checkin_full_duration = models.BooleanField(
        default=True, verbose_name="إتاحة تسجيل حضور الاجتماع طوال مدة الاجتماع (حتى وقت النهاية)"
    )
    default_meeting_checkin_close_after_minutes = models.PositiveSmallIntegerField(
        null=True, blank=True,
        verbose_name="إغلاق تسجيل حضور الاجتماع افتراضياً بعد البداية بـ (دقيقة — عند إلغاء الإتاحة الكاملة)"
    )
    default_meeting_location_mode = models.CharField(
        max_length=20, choices=MEETING_LOCATION_MODES, default='branch',
        verbose_name="وضع التحقق الجغرافي الافتراضي للاجتماعات"
    )
    default_meeting_reminder_minutes = models.PositiveSmallIntegerField(
        default=15, verbose_name="التذكير قبل موعد الاجتماع بـ (دقيقة)"
    )

    # Shift Attendance Window & Shared Grace/Lateness Policy
    LATE_MINUTES_CALC_MODES = [
        ('from_start', 'من وقت بداية الوردية/الاجتماع (عند تجاوز فترة السماح)'),
        ('after_grace', 'الدقائق الزائدة بعد انتهاء فترة السماح فقط'),
    ]
    shift_enforce_checkin_window = models.BooleanField(
        default=False,
        verbose_name="تقييد تسجيل حضور الوردية بنافذة الوردية فقط (من الفتح المسبق حتى نهاية الوردية)"
    )
    shift_checkin_open_before_minutes = models.PositiveSmallIntegerField(
        default=0,
        verbose_name="فتح تسجيل حضور الوردية قبل بدايتها بـ (دقيقة — 0 = متاح قبل البداية)"
    )
    late_minutes_calculation_mode = models.CharField(
        max_length=20, choices=LATE_MINUTES_CALC_MODES, default='from_start',
        verbose_name="طريقة احتساب دقائق التأخير بعد تجاوز فترة السماح"
    )

    # Configurable Working Period / Payroll Cycle (defaults preserve calendar-month behavior)
    WORKING_PERIOD_LABEL_MODES = [
        ('end_month', 'تسمية الدورة بشهر النهاية (مثال: 15 ديسمبر ← 14 يناير = مرتب يناير)'),
        ('start_month', 'تسمية الدورة بشهر البداية (مثال: 15 ديسمبر ← 14 يناير = مرتب ديسمبر)'),
    ]
    use_custom_working_period = models.BooleanField(
        default=False, verbose_name="تفعيل دورة عمل / مرتبات شهرية مخصصة"
    )
    working_period_start_day = models.PositiveSmallIntegerField(
        default=1, verbose_name="يوم بداية دورة العمل الشهرية (1 إلى 28)"
    )
    working_period_label_mode = models.CharField(
        max_length=20, choices=WORKING_PERIOD_LABEL_MODES, default='end_month',
        verbose_name="نظام تسمية دورة المرتبات"
    )

    # Automatic Absence Detection Defaults (disabled by default for production safety)
    auto_absence_detection_enabled = models.BooleanField(
        default=False, verbose_name="تفعيل رصد الغياب التلقائي اليومي"
    )
    auto_absence_skip_pending_leave = models.BooleanField(
        default=True, verbose_name="تخطي رصد الغياب عند وجود طلب إجازة معلق لنفس اليوم"
    )
    auto_absence_grace_hours_after_shift = models.PositiveSmallIntegerField(
        default=2, verbose_name="ساعات الانتظار بعد نهاية الوردية قبل رصد الغياب"
    )

    # Configurable Automatic Penalties Engine (disabled by default for production safety)
    AUTO_PENALTY_DEFAULT_STATUS_CHOICES = [
        ('pending', 'قيد المراجعة (يتطلب اعتماد الإدارة قبل المرتب — موصى به)'),
        ('approved', 'معتمد تلقائياً (يدخل في مسودة المرتب مباشرة)'),
    ]
    AUTO_PENALTY_SALARY_BASIS_CHOICES = [
        ('basic_only', 'الراتب الأساسي فقط (الأساسي ÷ 30)'),
        ('basic_plus_allowances', 'الراتب الأساسي + البدلات الثابتة ((الأساسي + البدلات) ÷ 30)'),
    ]
    auto_penalties_enabled = models.BooleanField(
        default=False, verbose_name="تفعيل محرك الجزاءات التلقائية (الحضور والاجتماعات)"
    )
    auto_penalty_default_status = models.CharField(
        max_length=15, choices=AUTO_PENALTY_DEFAULT_STATUS_CHOICES, default='pending',
        verbose_name="الحالة الافتراضية للجزاءات التلقائية"
    )
    auto_penalty_salary_basis = models.CharField(
        max_length=25, choices=AUTO_PENALTY_SALARY_BASIS_CHOICES, default='basic_only',
        verbose_name="وعاء حساب أجر اليوم للجزاءات التلقائية"
    )
    auto_penalty_daily_cap_amount = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        verbose_name="الحد الأقصى للجزاء التلقائي في اليوم (ج.م - اختياري)"
    )
    auto_penalty_monthly_cap_days = models.DecimalField(
        max_digits=5, decimal_places=2, null=True, blank=True,
        verbose_name="الحد الأقصى للجزاءات التلقائية في الدورة (بالأيام - اختياري)"
    )
    auto_penalty_replace_base_absence_deduction = models.BooleanField(
        default=True,
        verbose_name="استبدال خصم الغياب الأساسي في المرتب عند وجود جزاء غياب تلقائي معتمد (لمنع ازدواج الخصم)"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "إعدادات الموارد البشرية"
        verbose_name_plural = "إعدادات الموارد البشرية"

    def __str__(self):
        return "إعدادات الموارد البشرية"

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class CompanyBranch(models.Model):
    """Configurable company offices / branches with GPS geofences for Employee & Meeting Attendance."""
    code = models.CharField(max_length=30, unique=True, verbose_name="كود الفرع")
    name = models.CharField(max_length=150, verbose_name="اسم الفرع / المقر")
    area = models.ForeignKey(
        'master_data.Area', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='hr_branches', verbose_name="المحافظة / المنطقة"
    )
    brick = models.ForeignKey(
        'master_data.Area', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='hr_brick_branches', verbose_name="الخط الجغرافي / Brick"
    )
    address = models.TextField(blank=True, default='', verbose_name="العنوان التفصيلي")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, verbose_name="خط العرض (Latitude)")
    longitude = models.DecimalField(max_digits=9, decimal_places=6, verbose_name="خط الطول (Longitude)")
    gps_tolerance_meters = models.PositiveIntegerField(
        null=True, blank=True,
        verbose_name="نطاق السماح GPS للفرع (متر — يترك فارغاً لاستخدام الافتراضي)"
    )
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="نشط")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "فرع / مقر شركة"
        verbose_name_plural = "فروع ومقرات الشركة"
        ordering = ['name']

    def __str__(self):
        return f"{self.code} - {self.name}"

    def get_effective_tolerance(self, hr_settings=None) -> int:
        if self.gps_tolerance_meters is not None:
            return int(self.gps_tolerance_meters)
        if hr_settings is None:
            hr_settings = HRSettings.get_settings()
        return int(hr_settings.default_attendance_gps_tolerance_m or 150)


class Employee(models.Model):
    ATTENDANCE_GPS_MODES = [
        ('branch_required', 'إلزامي داخل نطاق الفرع المخصص'),
        ('gps_capture_only', 'تسجيل إحداثيات GPS فقط (للمناديب الميدانيين)'),
        ('exempt', 'معفى من تحقق GPS'),
    ]
    MARITAL_CHOICES = [
        ('single', 'أعزب / عزباء'),
        ('married', 'متزوج / متزوجة'),
        ('divorced', 'مطلق / مطلقة'),
        ('widowed', 'أرمل / أرملة'),
    ]

    STATUS_CHOICES = [
        ('active', 'نشط'),
        ('on_leave', 'إجازة ممتدة'),
        ('dismissed', 'مرفود'),
        ('resigned', 'مستقيل'),
    ]

    PAYOUT_METHODS = [
        ('bank_transfer', 'تحويل بنكي'),
        ('instapay', 'إنستاباي (InstaPay)'),
        ('wallet', 'محفظة إلكترونية'),
        ('cash', 'نقدي (كاش)'),
    ]

    employee_code = models.CharField(max_length=30, unique=True, db_index=True, verbose_name="كود الموظف")
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='employee_profile', verbose_name="حساب المستخدم بالنظام (اختياري)"
    )

    # Basic Information
    full_name = models.CharField(max_length=200, verbose_name="الاسم الكامل")
    full_name_en = models.CharField(max_length=200, blank=True, default='', verbose_name="الاسم بالإنجليزية")
    national_id = models.CharField(max_length=32, blank=True, default='', db_index=True, verbose_name="الرقم القومي / الهوية")
    mobile = models.CharField(max_length=30, blank=True, default='', verbose_name="رقم الموبايل")
    address = models.TextField(blank=True, default='', verbose_name="العنوان")
    date_of_birth = models.DateField(null=True, blank=True, verbose_name="تاريخ الميلاد")
    marital_status = models.CharField(max_length=20, choices=MARITAL_CHOICES, default='single', verbose_name="الحالة الاجتماعية")
    educational_qualification = models.CharField(max_length=200, blank=True, default='', verbose_name="المؤهل الدراسي")
    photo = models.ImageField(upload_to='hr/photos/', null=True, blank=True, verbose_name="صورة الموظف")

    # Employment Information
    administration = models.ForeignKey(Administration, on_delete=models.PROTECT, null=True, blank=True, related_name='employees', verbose_name="الإدارة")
    department = models.ForeignKey(Department, on_delete=models.PROTECT, null=True, blank=True, related_name='employees', verbose_name="القسم")
    job_title = models.ForeignKey(JobTitle, on_delete=models.PROTECT, null=True, blank=True, related_name='employees', verbose_name="الوظيفة / المسمى الوظيفي")
    region = models.ForeignKey(
        'master_data.Area', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='hr_region_employees', verbose_name="المنطقة / المحافظة"
    )
    brick = models.ForeignKey(
        'master_data.Area', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='hr_brick_employees', verbose_name="الخط / المنطقة الفرعية"
    )
    direct_manager = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='direct_reports', verbose_name="المدير المباشر"
    )
    work_schedule = models.ForeignKey(
        WorkSchedule, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='employees', verbose_name="جدول العمل"
    )
    hiring_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ التعيين")
    prior_experience_years = models.DecimalField(
        max_digits=4, decimal_places=2, default=Decimal('0.00'),
        verbose_name="سنوات الخبرة السابقة المعتمدة (لحساب استحقاق الإجازات)"
    )
    role = models.ForeignKey(
        'accounts.Role', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='hr_employees', verbose_name="الدور الوظيفي"
    )
    assigned_branch = models.ForeignKey(
        CompanyBranch, on_delete=models.PROTECT, null=True, blank=True,
        related_name='assigned_employees', verbose_name="الفرع المخصص"
    )

    # Compensation & Recurring Payroll Defaults (matching مرتبات 2027)
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="الراتب الأساسي (ج.م)")
    default_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="البدلات الثابتة (ج.م)")
    default_mobile_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="استقطاع خط الموبايل الشهري")
    default_insurance_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="استقطاع التأمين الطبي/الاجتماعي")
    payout_method = models.CharField(max_length=20, choices=PAYOUT_METHODS, default='instapay', verbose_name="طريقة صرف الراتب")
    payout_bank_name = models.CharField(max_length=100, blank=True, default='', verbose_name="اسم البنك")
    payout_account_ref = models.CharField(max_length=120, blank=True, default='', verbose_name="رقم الحساب / المحفظة / إنستاباي")

    # Employment Status & Eligibility
    employment_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active', db_index=True, verbose_name="حالة الموظف")
    leaving_date = models.DateField(null=True, blank=True, verbose_name="تاريخ ترك العمل")
    leaving_reason = models.TextField(blank=True, default='', verbose_name="سبب ترك العمل / الفصل")
    is_person_with_disability = models.BooleanField(
        default=False, verbose_name="من ذوي الإعاقة (لأغراض استحقاق الإجازات القانونية)"
    )
    attendance_gps_mode = models.CharField(
        max_length=25, choices=ATTENDANCE_GPS_MODES, default='branch_required',
        verbose_name="وضع تحقق GPS للحضور والانصراف"
    )
    branches = models.ManyToManyField(
        CompanyBranch, through='EmployeeBranchAssignment', related_name='employees', blank=True,
        verbose_name="الفروع المصرح بالحضور فيها"
    )

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_employees', verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "موظف"
        verbose_name_plural = "دليل الموظفين"
        ordering = ['employee_code']
        indexes = [
            models.Index(fields=['employment_status', 'department'], name='emp_status_dept_idx'),
            models.Index(fields=['region', 'employment_status'], name='emp_region_status_idx'),
            models.Index(fields=['direct_manager'], name='emp_direct_mgr_idx'),
        ]

    def __str__(self):
        return f"{self.employee_code} - {self.full_name}"

    @property
    def masked_national_id(self):
        if not self.national_id:
            return '—'
        if len(self.national_id) <= 4:
            return '****'
        return ('*' * (len(self.national_id) - 4)) + self.national_id[-4:]

    @property
    def active_leave_today(self):
        """Approved Q5: derived current-leave badge without mutating employment_status for short leaves."""
        today = timezone.localdate()
        return self.leave_requests.filter(
            status='approved',
            start_date__lte=today,
            end_date__gte=today,
        ).select_related('leave_type').first()

    def clean(self):
        super().clean()
        nid = (self.national_id or '').strip()
        if nid:
            try:
                hr_cfg = HRSettings.objects.filter(id=1).first()
                nid_pattern = (hr_cfg.national_id_regex if hr_cfg is not None else r'^[23]\d{13}$') or ''
            except Exception:
                nid_pattern = r'^[23]\d{13}$'
            nid_pattern = nid_pattern.strip()
            if nid_pattern:
                try:
                    compiled_re = re.compile(nid_pattern)
                except re.error:
                    compiled_re = EGYPT_NID_RE
                if not compiled_re.match(nid):
                    if nid_pattern in (r'^[23]\d{13}$', r'^\d{14}$'):
                        raise ValidationError({'national_id': "الرقم القومي المصري يجب أن يتكون من 14 رقماً ويبدأ بـ 2 أو 3."})
                    raise ValidationError({'national_id': "صيغة رقم الهوية / الرقم القومي غير مطابقة للنمط المعتمد في إعدادات الموارد البشرية."})
            dup_qs = Employee.objects.filter(national_id=nid)
            if self.pk:
                dup_qs = dup_qs.exclude(pk=self.pk)
            if dup_qs.exists():
                raise ValidationError({'national_id': "الرقم القومي مسجل بالفعل لموظف آخر."})
            self.national_id = nid

        if self.department_id and self.administration_id and self.department.administration_id != self.administration_id:
            raise ValidationError({'department': "القسم المختار لا ينتمي إلى الإدارة المحددة."})

        if self.brick_id and self.region_id and self.brick.parent_id != self.region_id:
            raise ValidationError({'brick': "المنطقة الفرعية المختارة لا تنتمي إلى المحافظة المحددة."})

        if self.employment_status in ('dismissed', 'resigned') and not (self.leaving_reason or '').strip():
            raise ValidationError({'leaving_reason': "يجب تسجيل سبب الاستقالة أو الفصل."})

        if self.direct_manager_id:
            if self.pk and self.direct_manager_id == self.pk:
                raise ValidationError({'direct_manager': "لا يمكن أن يكون الموظف مديراً مباشراً لنفسه."})
            curr = self.direct_manager
            visited = {self.pk} if self.pk else set()
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'direct_manager': "توجد دورة غير صالحة في التسلسل الإداري للمدير المباشر."})
                visited.add(curr.pk)
                curr = curr.direct_manager


class EmployeeBranchAssignment(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name='branch_assignments', verbose_name="الموظف")
    branch = models.ForeignKey(CompanyBranch, on_delete=models.PROTECT, related_name='employee_assignments', verbose_name="الفرع")
    is_primary = models.BooleanField(default=False, verbose_name="فرع رئيسي")
    assigned_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    assigned_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "تخصيص فرع لموظف"
        verbose_name_plural = "تخصيصات فروع الموظفين"
        unique_together = ('employee', 'branch')
        ordering = ['-is_primary', 'branch__name']

    def __str__(self):
        return f"{self.employee.employee_code} -> {self.branch.name}"


class EmployeeBranchHistory(models.Model):
    """Immutable audit trail of every employee branch assignment/transfer."""
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='branch_history', verbose_name="الموظف")
    previous_branch = models.ForeignKey(
        CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name="الفرع السابق"
    )
    new_branch = models.ForeignKey(
        CompanyBranch, on_delete=models.PROTECT, related_name='+', verbose_name="الفرع الجديد"
    )
    effective_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ السريان")
    reason = models.CharField(max_length=255, blank=True, default='', verbose_name="السبب / الملاحظات")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="تم التغيير بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تغيير فرع موظف"
        verbose_name_plural = "سجلات تغييرات فروع الموظفين"
        ordering = ['-effective_date', '-created_at']

    def __str__(self):
        return f"{self.employee.employee_code} -> {self.new_branch.name} ({self.effective_date})"


class RoleSalaryDefault(models.Model):
    """Configurable default salary package per ERP Role (pre-fills new employees without overwriting custom overrides)."""
    role = models.OneToOneField('accounts.Role', on_delete=models.CASCADE, related_name='salary_default', verbose_name="الدور الوظيفي")
    default_basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="الراتب الأساسي الافتراضي (ج.م)")
    default_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="البدلات الثابتة الافتراضية (ج.م)")
    default_mobile_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="استقطاع الموبايل الافتراضي")
    default_insurance_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="استقطاع التأمين الافتراضي")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "الراتب الافتراضي للدور"
        verbose_name_plural = "الرواتب الافتراضية حسب الأدوار"
        ordering = ['role__display_name']

    def __str__(self):
        return f"{self.role.display_name}: {self.default_basic_salary:,.2f} ج.م"


class EmployeeWorkScheduleHistory(models.Model):
    """Effective-dated work schedule assignment history per employee (never rewrites historical attendance)."""
    employee = models.ForeignKey(
        Employee, on_delete=models.CASCADE, related_name='schedule_history', verbose_name="الموظف"
    )
    schedule = models.ForeignKey(
        WorkSchedule, on_delete=models.PROTECT, related_name='employee_assignments', verbose_name="جدول العمل"
    )
    effective_from = models.DateField(db_index=True, verbose_name="تاريخ بدء السريان")
    effective_to = models.DateField(null=True, blank=True, db_index=True, verbose_name="تاريخ انتهاء السريان")
    assigned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="تم التعيين بواسطة"
    )
    reason = models.CharField(max_length=255, blank=True, default='', verbose_name="السبب / ملاحظات")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تعيين جدول عمل"
        verbose_name_plural = "سجلات تعيين جداول العمل"
        ordering = ['-effective_from', '-id']
        indexes = [
            models.Index(fields=['employee', 'effective_from', 'effective_to'], name='empsched_emp_dates_idx'),
        ]

    def __str__(self):
        end_lbl = str(self.effective_to) if self.effective_to else 'مستمر'
        return f"{self.employee.employee_code} → {self.schedule.name} ({self.effective_from} : {end_lbl})"


class EmployeeDocument(models.Model):
    DOCUMENT_TYPES = [
        ('national_id', 'بطاقة الرقم القومي'),
        ('education_cert', 'شهادة المؤهل الدراسي'),
        ('employment_contract', 'عقد العمل'),
        ('professional_cert', 'شهادة مهنية / ترخيص مزاولة'),
        ('military_status', 'الموقف من التجنيد'),
        ('medical_fitness', 'شهادة طبية / كشف طبي'),
        ('criminal_record', 'فيش وتشبيه'),
        ('other', 'مستندات أخرى'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='documents', verbose_name="الموظف")
    document_type = models.CharField(max_length=30, choices=DOCUMENT_TYPES, db_index=True, verbose_name="نوع المستند")
    title = models.CharField(max_length=200, blank=True, default='', verbose_name="عنوان المستند")
    file = models.FileField(upload_to='hr/documents/%Y/%m/', verbose_name="الملف")
    storage_key = models.CharField(max_length=500, blank=True, default='', db_index=True)
    file_hash = models.CharField(max_length=64, blank=True, default='')
    original_filename = models.CharField(max_length=255, blank=True, default='')
    mime_type = models.CharField(max_length=100, blank=True, default='')
    file_size_bytes = models.PositiveBigIntegerField(default=0)
    issue_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الإصدار")
    expiry_date = models.DateField(null=True, blank=True, db_index=True, verbose_name="تاريخ الانتهاء")
    is_current = models.BooleanField(default=True, db_index=True, verbose_name="الإصدار الحالي")
    is_archived = models.BooleanField(default=False, verbose_name="مؤرشف")
    replaced_by = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='replaces', verbose_name="تم استبداله بـ")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="رُفع بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "مستند موظف"
        verbose_name_plural = "مستندات الموظفين"
        ordering = ['-is_current', '-created_at']
        indexes = [
            models.Index(fields=['employee', 'document_type', 'is_current'], name='empdoc_emp_type_cur_idx'),
            models.Index(fields=['expiry_date', 'is_current'], name='empdoc_expiry_cur_idx'),
        ]

    def __str__(self):
        label = self.title or self.original_filename or 'مستند'
        return f"{self.employee.employee_code} - {self.get_document_type_display()} ({label})"


class EmployeeStatusHistory(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='status_history', verbose_name="الموظف")
    previous_status = models.CharField(max_length=20, choices=Employee.STATUS_CHOICES, verbose_name="الحالة السابقة")
    new_status = models.CharField(max_length=20, choices=Employee.STATUS_CHOICES, verbose_name="الحالة الجديدة")
    effective_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ السريان")
    reason = models.TextField(blank=True, default='', verbose_name="السبب")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="تم التغيير بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تغيير حالة موظف"
        verbose_name_plural = "سجلات تغييرات حالات الموظفين"
        ordering = ['-effective_date', '-created_at']


class EmployeeSalaryHistory(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='salary_history', verbose_name="الموظف")
    previous_basic_salary = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="الراتب الأساسي السابق")
    new_basic_salary = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="الراتب الأساسي الجديد")
    previous_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="البدلات السابقة")
    new_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="البدلات الجديدة")
    effective_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ السريان")
    reason = models.TextField(blank=True, default='', verbose_name="السبب")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="تم التعديل بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تعديل راتب"
        verbose_name_plural = "سجلات تعديلات الرواتب"
        ordering = ['-effective_date', '-created_at']


class PublicHoliday(models.Model):
    name = models.CharField(max_length=150, verbose_name="اسم الإجازة الرسمية")
    date = models.DateField(unique=True, verbose_name="التاريخ")
    year = models.PositiveIntegerField(db_index=True, verbose_name="السنة")

    class Meta:
        verbose_name = "إجازة رسمية"
        verbose_name_plural = "الإجازات الرسمية"
        ordering = ['date']

    def save(self, *args, **kwargs):
        if self.date:
            self.year = self.date.year
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.name} ({self.date})"


class LeaveType(models.Model):
    ACCRUAL_MODES = [
        ('annual_grant', 'منح سنوي كامل'),
        ('monthly_prorated', 'استحقاق شهري نسبي'),
    ]
    code = models.CharField(max_length=30, unique=True, verbose_name="الكود")
    name = models.CharField(max_length=100, verbose_name="اسم نوع الإجازة")
    is_paid = models.BooleanField(default=True, verbose_name="مدفوعة الأجر")
    default_annual_quota = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="الرصيد السنوي الافتراضي (مبدئي)")
    requires_attachment = models.BooleanField(default=False, verbose_name="يتطلب مرفق طبي/مستند")
    allow_carry_over = models.BooleanField(default=False, verbose_name="يقبل الترحيل اليدوي بموافقة HR")
    max_carryover_days = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="الحد الأقصى للترحيل (أيام)")
    max_consecutive_days = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="الحد الأقصى للأيام المتصلة")
    counts_weekends_and_holidays = models.BooleanField(
        default=False, verbose_name="تحتسب أيام العطلات الأسبوعية والرسمية ضمن المدة"
    )
    deducts_from_parent_type = models.ForeignKey(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='child_leave_types',
        verbose_name="يُخصم من رصيد نوع إجازة آخر (مثل خصم العارضة من الاعتيادية)"
    )
    min_service_months_to_use = models.PositiveSmallIntegerField(
        default=0, verbose_name="الحد الأدنى لأشهر الخدمة قبل الاستحقاق"
    )
    max_occurrences_career = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="الحد الأقصى لمرات الاستخدام طوال الخدمة"
    )
    accrual_mode = models.CharField(
        max_length=25, choices=ACCRUAL_MODES, default='annual_grant', verbose_name="طريقة الاستحقاق"
    )
    # Per-Leave-Type Configurable Restrictions (all defaults preserve existing production behavior)
    allow_half_day = models.BooleanField(default=True, verbose_name="السماح بإجازة نصف يوم")
    min_days_per_request = models.DecimalField(
        max_digits=4, decimal_places=1, null=True, blank=True, verbose_name="الحد الأدنى لمدة الطلب (أيام)"
    )
    min_notice_days = models.PositiveSmallIntegerField(
        default=0, verbose_name="الحد الأدنى للإشعار المسبق قبل البداية (أيام)"
    )
    allow_backdated_requests = models.BooleanField(
        default=True, verbose_name="السماح بطلب إجازة بأثر رجعي (تاريخ سابق)"
    )
    max_backdate_days = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="الحد الأقصى للأثر الرجعي (أيام — فارغ = مفتوح)"
    )
    attachment_required_after_days = models.DecimalField(
        max_digits=4, decimal_places=1, null=True, blank=True, verbose_name="إلزام المرفق عند تجاوز المدة (أيام)"
    )
    requires_reason = models.BooleanField(default=False, verbose_name="إلزام إدخال سبب الإجازة")
    allow_negative_balance = models.BooleanField(default=False, verbose_name="السماح بتجاوز الرصيد المتاح (رصيد سالب)")
    max_negative_balance_days = models.DecimalField(
        max_digits=5, decimal_places=1, null=True, blank=True, verbose_name="الحد الأقصى للرصيد السالب المسموح (أيام)"
    )
    paid_percentage = models.DecimalField(
        max_digits=5, decimal_places=2, default=Decimal('100.00'), verbose_name="نسبة الأجر المدفوع (%)"
    )
    max_requests_per_year = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="الحد الأقصى لعدد الطلبات في السنة"
    )
    is_active = models.BooleanField(default=True, verbose_name="مفعل")

    class Meta:
        verbose_name = "نوع إجازة"
        verbose_name_plural = "أنواع الإجازات"
        ordering = ['id']

    def __str__(self):
        return self.name


class LeaveEntitlementRule(models.Model):
    """Effective-dated, experience/age/disability-based leave entitlement tier."""
    leave_type = models.ForeignKey(LeaveType, on_delete=models.CASCADE, related_name='entitlement_rules', verbose_name="نوع الإجازة")
    name = models.CharField(max_length=150, verbose_name="اسم القاعدة / الشريحة")
    min_service_years = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('0.00'), verbose_name="الحد الأدنى لسنوات الخبرة")
    max_service_years = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name="الحد الأقصى لسنوات الخبرة (حصري — فارغ = مفتوح)")
    min_age_years = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="الحد الأدنى للعمر (اختياري — مثل 50 سنة)")
    requires_disability_flag = models.BooleanField(default=False, verbose_name="خاص بذوي الإعاقة")
    annual_days = models.DecimalField(max_digits=5, decimal_places=1, verbose_name="الرصيد السنوي المستحق (أيام)")
    prorate_on_join = models.BooleanField(default=True, verbose_name="احتساب نسبي للمعينين خلال السنة")
    effective_from = models.DateField(default=timezone.localdate, verbose_name="ساري من تاريخ")
    effective_to = models.DateField(null=True, blank=True, verbose_name="ساري حتى تاريخ (فارغ = مفتوح)")
    priority = models.PositiveSmallIntegerField(default=10, verbose_name="الأولوية (الأعلى أولاً عند التطابق)")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعلة")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "قاعدة استحقاق إجازة"
        verbose_name_plural = "قواعد استحقاق الإجازات"
        ordering = ['leave_type_id', '-priority', 'min_service_years']
        indexes = [
            models.Index(fields=['leave_type', 'is_active', 'effective_from'], name='lrule_type_act_eff_idx'),
        ]

    def __str__(self):
        return f"{self.leave_type.name}: {self.name} ({self.annual_days} يوم)"


class LeaveBalance(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='leave_balances', verbose_name="الموظف")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name='balances', verbose_name="نوع الإجازة")
    year = models.PositiveIntegerField(db_index=True, verbose_name="السنة")
    entitled_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="الرصيد المستحق")
    carried_over_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="الرصيد المرحّل (بموافقة HR)")
    adjustment_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="تسويات يدوية")
    used_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="المستهلك")
    pending_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="قيد الانتظار")
    applied_rule = models.ForeignKey(
        LeaveEntitlementRule, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name="القاعدة المطبقة عند الاحتساب"
    )
    last_recalculated_at = models.DateTimeField(null=True, blank=True)
    carryover_approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    carryover_approved_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "رصيد إجازات"
        verbose_name_plural = "أرصدة الإجازات"
        unique_together = ('employee', 'leave_type', 'year')
        ordering = ['-year', 'employee__employee_code', 'leave_type_id']

    @property
    def total_available(self) -> Decimal:
        return self.entitled_days + self.carried_over_days + self.adjustment_days

    @property
    def remaining_days(self) -> Decimal:
        return self.total_available - self.used_days - self.pending_days

    def __str__(self):
        return f"{self.employee.employee_code} - {self.leave_type.name} ({self.year}): متبقي {self.remaining_days}"


class LeaveRequest(models.Model):
    STATUS_CHOICES = [
        ('pending', 'قيد المراجعة'),
        ('approved', 'معتمدة'),
        ('rejected', 'مرفوضة'),
        ('cancelled', 'ملغاة'),
    ]
    HALF_DAY_PERIOD_CHOICES = [
        ('', 'يوم كامل'),
        ('first_half', 'النصف الأول من اليوم (صباحي)'),
        ('second_half', 'النصف الثاني من اليوم (مسائي)'),
    ]

    request_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الطلب")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='leave_requests', verbose_name="الموظف")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name='requests', verbose_name="نوع الإجازة")
    start_date = models.DateField(verbose_name="من تاريخ")
    end_date = models.DateField(verbose_name="إلى تاريخ")
    is_half_day = models.BooleanField(default=False, verbose_name="إجازة نصف يوم")
    half_day_period = models.CharField(
        max_length=15, choices=HALF_DAY_PERIOD_CHOICES, blank=True, default='', verbose_name="فترة نصف اليوم"
    )
    days_count = models.DecimalField(max_digits=5, decimal_places=1, verbose_name="عدد أيام العمل")
    reason = models.TextField(blank=True, default='', verbose_name="السبب / الملاحظات")
    attachment = models.FileField(upload_to='hr/documents/leaves/%Y/%m/', null=True, blank=True, verbose_name="مرفق طبي / مستند")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_leaves', verbose_name="اعتمد / رفض بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ القرار")
    decision_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات القرار")
    policy_snapshot = models.JSONField(default=dict, blank=True, verbose_name="لقطة سياسات الإجازة وقت الطلب/الاعتماد")
    override_used = models.BooleanField(default=False, verbose_name="تم تجاوز قيود الإجازة بصلاحية")
    override_reason = models.TextField(blank=True, default='', verbose_name="سبب تجاوز قيود الإجازة")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_leaves', verbose_name="مقدم الطلب")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "طلب إجازة"
        verbose_name_plural = "طلبات الإجازات"
        ordering = ['-start_date', '-id']
        constraints = [
            models.CheckConstraint(check=Q(end_date__gte=models.F('start_date')), name='leave_end_gte_start'),
        ]
        indexes = [
            models.Index(fields=['employee', 'status', 'start_date'], name='leave_emp_status_start_idx'),
            models.Index(fields=['start_date', 'end_date'], name='leave_dates_idx'),
        ]

    def __str__(self):
        return f"{self.request_number} - {self.employee.full_name} ({self.leave_type.name})"


class LeaveApprovalLog(models.Model):
    ACTION_CHOICES = [
        ('submitted', 'تقديم الطلب'),
        ('edited', 'تعديل الطلب'),
        ('approved', 'اعتماد'),
        ('rejected', 'رفض'),
        ('cancelled', 'إلغاء'),
    ]

    leave_request = models.ForeignKey(LeaveRequest, on_delete=models.CASCADE, related_name='approval_logs', verbose_name="طلب الإجازة")
    action = models.CharField(max_length=20, choices=ACTION_CHOICES, verbose_name="الإجراء")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="المنفذ")
    status_before = models.CharField(max_length=20, blank=True, default='')
    status_after = models.CharField(max_length=20)
    is_self_approval = models.BooleanField(default=False, verbose_name="اعتماد ذاتي")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل اعتماد إجازة"
        verbose_name_plural = "سجلات اعتماد الإجازات"
        ordering = ['created_at']


class LeaveBalanceLedger(models.Model):
    """Immutable audit ledger for every entitlement grant, bracket upgrade, carryover, adjustment, or usage."""
    ENTRY_TYPES = [
        ('opening_snapshot', 'لقطة رصيد افتتاحي'),
        ('initial_grant', 'استحقاق سنوي أولي'),
        ('bracket_upgrade', 'ترقية شريحة سنوات خبرة'),
        ('proration', 'تسوية نسبية'),
        ('carryover_in', 'ترحيل وارد'),
        ('carryover_out', 'ترحيل صادر'),
        ('manual_adjustment', 'تسوية يدوية'),
        ('leave_approved', 'خصم إجازة معتمدة'),
        ('leave_cancelled', 'استرداد إجازة ملغاة'),
    ]
    balance = models.ForeignKey(LeaveBalance, on_delete=models.CASCADE, related_name='ledger_entries', verbose_name="الرصيد")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='leave_ledger_entries', verbose_name="الموظف")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name='+', verbose_name="نوع الإجازة")
    year = models.PositiveIntegerField(db_index=True, verbose_name="السنة")
    entry_type = models.CharField(max_length=30, choices=ENTRY_TYPES, verbose_name="نوع الحركة")
    delta_days = models.DecimalField(max_digits=6, decimal_places=1, verbose_name="التغير (أيام)")
    balance_after = models.DecimalField(max_digits=6, decimal_places=1, verbose_name="الرصيد المتبقي بعد الحركة")
    rule_snapshot = models.JSONField(default=dict, blank=True)
    leave_request = models.ForeignKey(LeaveRequest, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reason = models.TextField(blank=True, default='', verbose_name="البيان / السبب")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "حركة دفتر أرصدة الإجازات"
        verbose_name_plural = "دفتر حركات أرصدة الإجازات"
        ordering = ['-created_at', '-id']
        indexes = [
            models.Index(fields=['employee', 'year'], name='lledger_emp_year_idx'),
        ]


class AttendanceRecord(models.Model):
    """Approved Q6: Full daily check-in/check-out attendance for both office and field employees."""
    STATUS_CHOICES = [
        ('present', 'حضور'),
        ('late', 'تأخير'),
        ('partial', 'حضور جزئي / نصف يوم'),
        ('absent', 'غياب'),
        ('on_leave', 'إجازة معتمدة'),
        ('holiday', 'عطلة أسبوعية / رسمية'),
    ]
    GPS_VERIFICATION_CHOICES = [
        ('verified', 'تم التحقق داخل نطاق الفرع'),
        ('capture_only', 'تم تسجيل الإحداثيات (ميداني)'),
        ('bypassed', 'تم التجاوز بصلاحية'),
        ('exception_approved', 'تم الاعتماد عبر طلب استثناء'),
        ('exempt', 'معفى من GPS'),
        ('unverified', 'غير متحقق'),
    ]
    GPS_INTEGRITY_CHOICES = [
        ('normal', 'طبيعي'),
        ('suspicious', 'مشتبه به'),
        ('confirmed_manipulation', 'تلاعب مؤكد'),
        ('undetermined', 'غير محدد'),
    ]

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='attendance_records', verbose_name="الموظف")
    work_date = models.DateField(db_index=True, verbose_name="تاريخ العمل")
    schedule = models.ForeignKey(WorkSchedule, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="جدول العمل")
    schedule_name_snapshot = models.CharField(max_length=120, blank=True, default='', verbose_name="اسم جدول العمل وقت التسجيل")
    schedule_start_time_snapshot = models.TimeField(null=True, blank=True, verbose_name="وقت بداية الوردية وقت التسجيل")
    schedule_end_time_snapshot = models.TimeField(null=True, blank=True, verbose_name="وقت نهاية الوردية وقت التسجيل")
    schedule_break_minutes_snapshot = models.PositiveSmallIntegerField(default=0, verbose_name="دقائق الراحة وقت التسجيل")
    schedule_standard_hours_snapshot = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name="الساعات القياسية وقت التسجيل")
    schedule_grace_minutes_snapshot = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="سماح التأخير وقت التسجيل")
    schedule_early_grace_minutes_snapshot = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="سماح الانصراف المبكر وقت التسجيل")
    schedule_min_half_day_hours_snapshot = models.DecimalField(max_digits=4, decimal_places=2, null=True, blank=True, verbose_name="حد نصف اليوم وقت التسجيل")
    schedule_is_overnight_snapshot = models.BooleanField(default=False, verbose_name="وردية ليلية وقت التسجيل")
    schedule_working_days_snapshot = models.JSONField(default=list, blank=True, verbose_name="أيام العمل وقت التسجيل")
    check_in_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت الحضور الفعلي")
    check_out_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت الانصراف الفعلي")
    check_in_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_in_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_out_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_out_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_in_branch = models.ForeignKey(CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="فرع الحضور")
    check_out_branch = models.ForeignKey(CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="فرع الانصراف")
    assigned_branch_snapshot = models.ForeignKey(
        CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='+', verbose_name="الفرع المخصص للموظف وقت التسجيل"
    )
    check_in_distance_m = models.FloatField(null=True, blank=True, verbose_name="المسافة عند الحضور (م)")
    check_out_distance_m = models.FloatField(null=True, blank=True, verbose_name="المسافة عند الانصراف (م)")
    check_in_accuracy_m = models.FloatField(null=True, blank=True, verbose_name="دقة GPS عند الحضور (م)")
    check_out_accuracy_m = models.FloatField(null=True, blank=True, verbose_name="دقة GPS عند الانصراف (م)")
    # Immutable reference branch snapshots captured at punch time
    check_in_branch_name_snapshot = models.CharField(max_length=150, blank=True, default='', verbose_name="اسم فرع الحضور وقت التسجيل")
    check_in_branch_lat_snapshot = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    check_in_branch_lng_snapshot = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    check_in_tolerance_m_snapshot = models.PositiveIntegerField(null=True, blank=True, verbose_name="نطاق السماح وقت الحضور (م)")
    check_out_branch_name_snapshot = models.CharField(max_length=150, blank=True, default='', verbose_name="اسم فرع الانصراف وقت التسجيل")
    check_out_branch_lat_snapshot = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    check_out_branch_lng_snapshot = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    check_out_tolerance_m_snapshot = models.PositiveIntegerField(null=True, blank=True, verbose_name="نطاق السماح وقت الانصراف (م)")
    gps_verification_status = models.CharField(
        max_length=25, choices=GPS_VERIFICATION_CHOICES, default='unverified', verbose_name="حالة تحقق GPS (الحضور)"
    )
    gps_bypass_reason = models.TextField(blank=True, default='', verbose_name="سبب تجاوز GPS (الحضور)")
    check_out_gps_verification_status = models.CharField(
        max_length=25, choices=GPS_VERIFICATION_CHOICES, blank=True, default='', verbose_name="حالة تحقق GPS (الانصراف)"
    )
    check_out_gps_bypass_reason = models.TextField(blank=True, default='', verbose_name="سبب تجاوز GPS (الانصراف)")
    gps_integrity_status = models.CharField(
        max_length=25, choices=GPS_INTEGRITY_CHOICES, default='undetermined', verbose_name="حالة نزاهة GPS"
    )
    gps_suspicion_signals = models.JSONField(default=list, blank=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='present', db_index=True, verbose_name="الحالة")
    worked_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق العمل الفعلية")
    late_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق التأخير")
    early_departure_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق الانصراف المبكر")
    overtime_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق الإضافي")
    is_manual_correction = models.BooleanField(default=False, verbose_name="تم التصحيح يدوياً")
    is_auto_detected = models.BooleanField(default=False, verbose_name="تم الرصد تلقائياً (غياب)")
    is_approved = models.BooleanField(default=True, verbose_name="معتمد")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="اعتمد بواسطة")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "سجل حضور وانصراف"
        verbose_name_plural = "سجلات الحضور والانصراف"
        unique_together = ('employee', 'work_date')
        ordering = ['-work_date', 'employee__employee_code']
        indexes = [
            models.Index(fields=['work_date', 'status'], name='att_date_status_idx'),
            models.Index(fields=['employee', 'work_date', 'status'], name='att_emp_date_status_idx'),
        ]

    @staticmethod
    def _format_distance(dist_m) -> str:
        if dist_m is None:
            return ''
        val = float(dist_m)
        if val >= 1000.0:
            return f"{val / 1000.0:.1f} كم"
        return f"{val:.0f} م"

    @property
    def check_in_distance_display(self) -> str:
        return self._format_distance(self.check_in_distance_m)

    @property
    def check_out_distance_display(self) -> str:
        return self._format_distance(self.check_out_distance_m)

    @property
    def effective_check_in_branch_name(self) -> str:
        if self.check_in_branch_name_snapshot:
            return self.check_in_branch_name_snapshot
        if self.check_in_branch_id and self.check_in_branch:
            return self.check_in_branch.name
        return ''

    @property
    def effective_check_out_branch_name(self) -> str:
        if self.check_out_branch_name_snapshot:
            return self.check_out_branch_name_snapshot
        if self.check_out_branch_id and self.check_out_branch:
            return self.check_out_branch.name
        return ''

    @property
    def effective_check_in_branch_lat(self):
        if self.check_in_branch_lat_snapshot is not None:
            return self.check_in_branch_lat_snapshot
        if self.check_in_branch_id and self.check_in_branch:
            return self.check_in_branch.latitude
        return None

    @property
    def effective_check_in_branch_lng(self):
        if self.check_in_branch_lng_snapshot is not None:
            return self.check_in_branch_lng_snapshot
        if self.check_in_branch_id and self.check_in_branch:
            return self.check_in_branch.longitude
        return None

    def __str__(self):
        return f"{self.employee.employee_code} - {self.work_date} ({self.get_status_display()})"


class AttendanceCorrectionLog(models.Model):
    attendance = models.ForeignKey(AttendanceRecord, on_delete=models.CASCADE, related_name='correction_logs', verbose_name="سجل الحضور")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="المنفذ")
    previous_values = models.JSONField(default=dict)
    new_values = models.JSONField(default=dict)
    reason = models.TextField(verbose_name="سبب التصحيح")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تصحيح حضور"
        verbose_name_plural = "سجلات تصحيحات الحضور"
        ordering = ['-created_at']


class AttendanceExceptionRequest(models.Model):
    """Exception request submitted when GPS attendance validation fails; requires manager approval."""
    ACTION_TYPES = [
        ('check_in', 'تسجيل حضور'),
        ('check_out', 'تسجيل انصراف'),
    ]
    FAILURE_CODES = [
        ('outside_radius', 'خارج النطاق الجغرافي للفرع'),
        ('poor_accuracy', 'دقة GPS غير كافية'),
        ('gps_denied', 'رفض أو عدم توفر إذن الموقع GPS'),
        ('no_branch_assigned', 'لا يوجد فرع مخصص للموظف'),
        ('gps_error', 'خطأ في قراءة الموقع الجغرافي'),
        ('other', 'سبب استثنائي آخر'),
    ]
    STATUS_CHOICES = [
        ('pending', 'قيد المراجعة'),
        ('approved', 'معتمد'),
        ('rejected', 'مرفوض'),
        ('deleted', 'محذوف بواسطة الموظف'),
    ]

    request_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الطلب")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='attendance_exceptions', verbose_name="الموظف")
    work_date = models.DateField(db_index=True, verbose_name="تاريخ العمل")
    action_type = models.CharField(max_length=20, choices=ACTION_TYPES, verbose_name="نوع الحركة")
    attempted_at = models.DateTimeField(verbose_name="وقت المحاولة الأصلي")
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    accuracy_m = models.FloatField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True)
    nearest_branch = models.ForeignKey(CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    failure_code = models.CharField(max_length=30, choices=FAILURE_CODES, default='other', verbose_name="سبب تعذر التحقق")
    failure_message = models.TextField(blank=True, default='', verbose_name="تفاصيل الخطأ")
    gps_integrity_status = models.CharField(max_length=25, default='undetermined')
    gps_suspicion_signals = models.JSONField(default=list, blank=True)
    employee_reason = models.TextField(verbose_name="مبرر الموظف")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reviewed_attendance_exceptions')
    reviewed_at = models.DateTimeField(null=True, blank=True)
    manager_reason = models.TextField(blank=True, default='', verbose_name="ملاحظات / سبب قرار المدير")
    attendance_record = models.ForeignKey(AttendanceRecord, on_delete=models.SET_NULL, null=True, blank=True, related_name='exception_requests')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "طلب استثناء حضور وانصراف"
        verbose_name_plural = "طلبات استثناء الحضور والانصراف"
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['employee', 'work_date', 'action_type', 'status'], name='attex_emp_date_act_st_idx'),
        ]

    def __str__(self):
        return f"{self.request_number} - {self.employee.full_name} ({self.get_action_type_display()})"


class Meeting(models.Model):
    """Scheduled company/team meeting with independent participant attendance tracking."""
    LOCATION_MODES = HRSettings.MEETING_LOCATION_MODES
    STATUS_CHOICES = [
        ('scheduled', 'مجدول'),
        ('in_progress', 'جارٍ الآن'),
        ('completed', 'مكتمل'),
        ('cancelled', 'ملغى'),
    ]

    meeting_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الاجتماع")
    title = models.CharField(max_length=200, verbose_name="عنوان الاجتماع")
    description = models.TextField(blank=True, default='', verbose_name="جدول الأعمال / التفاصيل")
    meeting_date = models.DateField(db_index=True, verbose_name="تاريخ الاجتماع")
    start_time = models.TimeField(verbose_name="وقت البداية")
    end_time = models.TimeField(verbose_name="وقت النهاية")
    grace_minutes = models.PositiveSmallIntegerField(default=10, verbose_name="فترة السماح (دقيقة)")
    checkin_open_before_minutes = models.PositiveSmallIntegerField(default=15, verbose_name="فتح التسجيل قبل البداية بـ (دقيقة)")
    checkin_close_after_minutes = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="إغلاق التسجيل بعد البداية بـ (دقيقة — فارغ = حتى وقت النهاية)")
    location_mode = models.CharField(max_length=20, choices=LOCATION_MODES, default='branch', verbose_name="وضع التحقق الجغرافي")
    branch = models.ForeignKey(CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True, related_name='meetings', verbose_name="الفرع")
    location_name = models.CharField(max_length=200, blank=True, default='', verbose_name="اسم المكان / رابط الاجتماع")
    latitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True, verbose_name="خط العرض")
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True, verbose_name="خط الطول")
    gps_tolerance_meters = models.PositiveIntegerField(null=True, blank=True, verbose_name="نطاق السماح GPS (متر)")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='scheduled', db_index=True, verbose_name="الحالة")
    organizer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='organized_meetings', verbose_name="منظم الاجتماع")
    area = models.ForeignKey('master_data.Area', on_delete=models.SET_NULL, null=True, blank=True, related_name='hr_meetings', verbose_name="المحافظة / المنطقة")
    cancelled_reason = models.TextField(blank=True, default='', verbose_name="سبب الإلغاء")
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    absences_finalized_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_meetings')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "اجتماع"
        verbose_name_plural = "الاجتماعات"
        ordering = ['-meeting_date', '-start_time']
        constraints = [
            models.CheckConstraint(check=Q(end_time__gt=models.F('start_time')), name='meeting_end_gt_start'),
        ]
        indexes = [
            models.Index(fields=['meeting_date', 'status'], name='mtg_date_status_idx'),
        ]

    def __str__(self):
        return f"{self.meeting_number} - {self.title} ({self.meeting_date})"


class MeetingAttendance(models.Model):
    STATUS_CHOICES = [
        ('invited', 'مدعو'),
        ('present', 'حاضر'),
        ('late', 'متأخر'),
        ('absent', 'غائب'),
        ('excused', 'غائب بعذر'),
    ]

    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name='attendances', verbose_name="الاجتماع")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='meeting_attendances', verbose_name="الموظف")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='invited', db_index=True, verbose_name="حالة الحضور")
    checked_in_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت تسجيل الحضور")
    late_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق التأخير")
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    accuracy_m = models.FloatField(null=True, blank=True)
    distance_m = models.FloatField(null=True, blank=True)
    gps_verification_status = models.CharField(
        max_length=25,
        choices=AttendanceRecord.GPS_VERIFICATION_CHOICES,
        default='unverified',
        verbose_name="حالة تحقق GPS",
    )
    gps_integrity_status = models.CharField(max_length=25, default='undetermined')
    gps_suspicion_signals = models.JSONField(default=list, blank=True)
    is_manual_override = models.BooleanField(default=False, verbose_name="تعديل يدوي")
    override_reason = models.TextField(blank=True, default='', verbose_name="سبب التعديل اليدوي")
    override_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "حضور اجتماع"
        verbose_name_plural = "سجلات حضور الاجتماعات"
        unique_together = ('meeting', 'employee')
        ordering = ['employee__employee_code']
        indexes = [
            models.Index(fields=['employee', 'status'], name='mtgatt_emp_status_idx'),
        ]

    def __str__(self):
        return f"{self.meeting.meeting_number} - {self.employee.full_name} ({self.get_status_display()})"


class MeetingAttendanceLog(models.Model):
    meeting_attendance = models.ForeignKey(MeetingAttendance, on_delete=models.CASCADE, related_name='logs', verbose_name="سجل حضور الاجتماع")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    previous_status = models.CharField(max_length=20)
    new_status = models.CharField(max_length=20)
    reason = models.TextField(verbose_name="السبب")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تعديل حضور اجتماع"
        verbose_name_plural = "سجلات تعديل حضور الاجتماعات"
        ordering = ['-created_at']


class EmployeeAdvance(models.Model):
    STATUS_CHOICES = [
        ('pending', 'قيد المراجعة'),
        ('approved', 'معتمدة'),
        ('disbursed', 'تم الصرف'),
        ('partially_repaid', 'مسددة جزئياً'),
        ('repaid', 'مسددة بالكامل'),
        ('rejected', 'مرفوضة'),
        ('cancelled', 'ملغاة'),
    ]

    PAYOUT_MODE_CHOICES = [
        ('vault_disbursement', 'صرف من الخزنة (نقدي / بنكي)'),
        ('payroll_only', 'سلفة على الراتب القادم (بدون حركة خزنة)'),
    ]

    advance_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم السلفة")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='advances', verbose_name="الموظف")
    advance_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ السلفة")
    payout_mode = models.CharField(
        max_length=25, choices=PAYOUT_MODE_CHOICES, default='vault_disbursement',
        verbose_name="نوع / طريقة صرف السلفة"
    )
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="قيمة السلفة (ج.م)")
    installments_count = models.PositiveSmallIntegerField(default=1, verbose_name="عدد الأقساط الشهرية")
    monthly_installment = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="القسط الشهري (ج.م)")
    start_year = models.PositiveIntegerField(verbose_name="سنة بدء الاستقطاع")
    start_month = models.PositiveSmallIntegerField(verbose_name="شهر بدء الاستقطاع")
    repaid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="المسدد")
    remaining_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="المتبقي")
    reason = models.TextField(blank=True, default='', verbose_name="السبب / الملاحظات")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    vault = models.ForeignKey('treasury.Vault', on_delete=models.PROTECT, null=True, blank=True, related_name='employee_advances', verbose_name="خزنة الصرف")
    vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='employee_advance')
    journal_entry = models.OneToOneField('accounting.JournalEntry', on_delete=models.SET_NULL, null=True, blank=True, related_name='employee_advance')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    rejected_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    decision_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات الاعتماد / الرفض")
    disbursed_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سلفة / قرض موظف"
        verbose_name_plural = "السلف والقروض"
        ordering = ['-advance_date', '-id']
        indexes = [
            models.Index(fields=['employee', 'status'], name='adv_emp_status_idx'),
        ]

    def __str__(self):
        return f"{self.advance_number} - {self.employee.full_name} ({self.amount:,.2f} ج.م)"


class PayrollRun(models.Model):
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('submitted', 'مقدم للاعتماد'),
        ('approved', 'معتمد ومرحّل'),
        ('partially_paid', 'مصروف جزئياً'),
        ('paid', 'مصروف بالكامل'),
        ('reversed', 'معكوس'),
    ]

    run_code = models.CharField(max_length=30, unique=True, db_index=True, verbose_name="كود كشف المرتبات")
    year = models.PositiveIntegerField(verbose_name="السنة")
    month = models.PositiveSmallIntegerField(verbose_name="الشهر")
    period_start = models.DateField(verbose_name="بداية الفترة")
    period_end = models.DateField(verbose_name="نهاية الفترة")
    fiscal_period = models.ForeignKey('accounting.FiscalPeriod', on_delete=models.PROTECT, null=True, blank=True, related_name='payroll_runs', verbose_name="الفترة المحاسبية")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft', db_index=True, verbose_name="الحالة")
    total_basic = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_gross = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_deductions = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_net = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    total_paid = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    accrual_journal_entry = models.OneToOneField('accounting.JournalEntry', on_delete=models.SET_NULL, null=True, blank=True, related_name='payroll_run')
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    approved_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversal_reason = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "كشف مرتبات شهري"
        verbose_name_plural = "كشوف المرتبات الشهرية"
        ordering = ['-year', '-month', '-id']

    def __str__(self):
        return f"{self.run_code} ({self.year}-{self.month:02d})"


class PayrollEntry(models.Model):
    """Per-employee monthly payslip matching every column (D..Q) of مرتبات 2027."""
    PAYMENT_STATUS_CHOICES = [
        ('unpaid', 'غير مصروف'),
        ('partial', 'مصروف جزئياً'),
        ('paid', 'مصروف بالكامل'),
    ]

    payroll_run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name='entries', verbose_name="كشف المرتبات")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='payroll_entries', verbose_name="الموظف")

    # Earnings (Cols D, E, F, G -> H)
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="الراتب الأساسي (D)")
    allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="بدلات (E)")
    overtime = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="إضافي (F)")
    incentives_bonuses = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="حوافز / مكافآت (G)")
    gross_earnings = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي المستحقات (H)")

    # Deductions (Cols I, J, K, L, M -> N)
    mobile_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="خط الموبايل (I)")
    insurance_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="التأمين الطبي/الاجتماعي (J)")
    other_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="الخصومات / الغياب (K)")
    collection_custody_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="عهدة تحصيلات (L)")
    advance_deduction = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="السلف (M)")
    total_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الخصومات (N)")

    # Net Payable (Col O) & Payout Metadata (Col P, Q)
    net_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="صافي الراتب (O)")
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="المبلغ المصروف")
    payment_status = models.CharField(max_length=15, choices=PAYMENT_STATUS_CHOICES, default='unpaid', verbose_name="حالة الصرف")
    payout_method = models.CharField(max_length=20, choices=Employee.PAYOUT_METHODS, default='instapay', verbose_name="طريقة الصرف")
    payout_reference = models.CharField(max_length=150, blank=True, default='', verbose_name="حساب الصرف / المحفظة")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")

    # Audit links to custody vault settlement
    custody_vault = models.ForeignKey('treasury.Vault', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    manual_advance_override = models.BooleanField(default=False, verbose_name="تعديل يدوي لخصم السلفة")
    custody_vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='payroll_custody_entry')

    # Transparent attendance/leave/breakdown snapshot metadata
    fixed_allowances_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="البدلات الثابتة / اليدوية")
    allowance_adjustments_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="بدلات معتمدة")
    rewards_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="مكافآت معتمدة")
    target_incentives_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="حوافز تحقيق الأهداف")
    manual_bonuses_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="حوافز / مكافآت يدوية")
    penalties_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="جزاءات معتمدة")
    absence_unpaid_deduction_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="خصم غياب وإجازة بدون أجر")
    manual_deductions_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="خصومات يدوية")
    branch_snapshot = models.ForeignKey(CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="الفرع وقت الكشف")
    role_snapshot = models.ForeignKey('accounts.Role', on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="الدور الوظيفي وقت الكشف")
    unpaid_leave_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'))
    absent_days = models.PositiveSmallIntegerField(default=0)
    overtime_minutes = models.PositiveIntegerField(default=0)

    class Meta:
        verbose_name = "قسيمة راتب شهرية"
        verbose_name_plural = "قسائم الرواتب الشهرية"
        unique_together = ('payroll_run', 'employee')
        ordering = ['employee__employee_code']

    @property
    def remaining_to_pay(self) -> Decimal:
        return max(Decimal('0.00'), self.net_salary - self.paid_amount)

    def recalculate_totals(self):
        self.gross_earnings = self.basic_salary + self.allowances + self.overtime + self.incentives_bonuses
        self.total_deductions = (
            self.mobile_deduction
            + self.insurance_deduction
            + self.other_deductions
            + self.collection_custody_deduction
            + self.advance_deduction
        )
        self.net_salary = self.gross_earnings - self.total_deductions

    def __str__(self):
        return f"{self.payroll_run.run_code} - {self.employee.full_name} ({self.net_salary:,.2f} ج.م)"


class EmployeeAdvanceInstallment(models.Model):
    STATUS_CHOICES = [
        ('pending', 'مستحق'),
        ('deducted', 'تم الاستقطاع من الراتب'),
        ('paid_cash', 'تم السداد نقداً'),
        ('waived', 'معفى / ملغي'),
    ]

    advance = models.ForeignKey(EmployeeAdvance, on_delete=models.CASCADE, related_name='installments', verbose_name="السلفة")
    year = models.PositiveIntegerField(verbose_name="السنة")
    month = models.PositiveSmallIntegerField(verbose_name="الشهر")
    scheduled_amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="القسط المجدول")
    paid_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="المبلغ المسدد")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    payroll_entry = models.ForeignKey(PayrollEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name='advance_installments')

    class Meta:
        verbose_name = "قسط سلفة موظف"
        verbose_name_plural = "أقساط سلف الموظفين"
        ordering = ['year', 'month', 'id']
        indexes = [
            models.Index(fields=['year', 'month', 'status'], name='advinst_ym_status_idx'),
        ]


class PayrollDisbursement(models.Model):
    payroll_entry = models.ForeignKey(PayrollEntry, on_delete=models.PROTECT, related_name='disbursements', verbose_name="قسيمة الراتب")
    vault = models.ForeignKey('treasury.Vault', on_delete=models.PROTECT, related_name='payroll_disbursements', verbose_name="الخزنة / البنك")
    payment_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ الصرف")
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="المبلغ المصروف (ج.م)")
    payment_method = models.CharField(max_length=20, choices=Employee.PAYOUT_METHODS, default='instapay', verbose_name="طريقة الصرف")
    reference_number = models.CharField(max_length=120, blank=True, default='', verbose_name="رقم التحويل / المرجع")
    notes = models.TextField(blank=True, default='')
    vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='payroll_disbursement')
    journal_entry = models.ForeignKey('accounting.JournalEntry', on_delete=models.SET_NULL, null=True, blank=True, related_name='payroll_disbursements')
    is_reversed = models.BooleanField(default=False)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversal_reason = models.TextField(blank=True, default='')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سند صرف راتب"
        verbose_name_plural = "سندات صرف الرواتب"
        ordering = ['-payment_date', '-id']


class EndOfServiceSettlement(models.Model):
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('approved', 'معتمدة'),
        ('paid', 'مصروفة'),
        ('reversed', 'معكوسة'),
    ]

    settlement_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم التسوية")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='eos_settlements', verbose_name="الموظف")
    settlement_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ التسوية")
    prorated_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="الراتب المستحق عن أيام العمل")
    leave_encashment = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="بدل رصيد إجازات")
    other_entitlements = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="مستحقات أخرى")
    advance_recovery = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="استرداد سلف متبقية")
    custody_recovery = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="تسوية عهدة تحصيلات")
    other_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="خصومات أخرى")
    net_settlement = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="صافي التسوية")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft', verbose_name="الحالة")
    vault = models.ForeignKey('treasury.Vault', on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='eos_settlement')
    journal_entry = models.OneToOneField('accounting.JournalEntry', on_delete=models.SET_NULL, null=True, blank=True, related_name='eos_settlement')
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "تسوية نهاية خدمة"
        verbose_name_plural = "تسويات نهاية الخدمة"
        ordering = ['-settlement_date', '-id']

    def recalculate_net(self):
        self.net_settlement = (
            self.prorated_salary + self.leave_encashment + self.other_entitlements
            - self.advance_recovery - self.custody_recovery - self.other_deductions
        )


class AttendancePenaltyRule(models.Model):
    """Configurable automatic penalty rule for daily attendance and meeting attendance violations."""
    CATEGORY_CHOICES = [
        ('attendance_absence', 'غياب عن يوم عمل'),
        ('attendance_late', 'تأخير عن موعد الحضور'),
        ('meeting_absence', 'غياب عن اجتماع'),
        ('meeting_late', 'تأخير عن موعد اجتماع'),
    ]
    CALC_TYPE_CHOICES = [
        ('fixed_amount', 'مبلغ ثابت (ج.م)'),
        ('fraction_of_day', 'نسبة من أجر اليوم (مثال: 0.25 = ربع يوم، 1 = يوم كامل)'),
        ('per_minute', 'مبلغ لكل دقيقة تأخير (ج.م/دقيقة)'),
        ('per_hour', 'مبلغ لكل ساعة تأخير (ج.م/ساعة)'),
        ('warning_only', 'إنذار فقط (بدون خصم مالي)'),
    ]

    name = models.CharField(max_length=150, verbose_name="اسم القاعدة")
    category = models.CharField(max_length=25, choices=CATEGORY_CHOICES, db_index=True, verbose_name="التصنيف")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعلة")
    min_late_minutes = models.PositiveIntegerField(default=0, verbose_name="الحد الأدنى لدقائق التأخير")
    max_late_minutes = models.PositiveIntegerField(null=True, blank=True, verbose_name="الحد الأقصى لدقائق التأخير (فارغ = مفتوح)")
    occurrence_from = models.PositiveSmallIntegerField(default=1, verbose_name="من المرة رقم (في نفس الدورة)")
    occurrence_to = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="إلى المرة رقم (فارغ = مفتوح)")
    calc_type = models.CharField(max_length=20, choices=CALC_TYPE_CHOICES, default='fraction_of_day', verbose_name="طريقة الحساب")
    value = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="القيمة / المعامل")
    max_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True, verbose_name="الحد الأقصى للخصم في الواقعة (ج.م)")
    applies_to_roles = models.ManyToManyField(
        'accounts.Role', blank=True, related_name='attendance_penalty_rules',
        verbose_name="الأدوار المشمولة (فارغ = جميع الأدوار)"
    )
    priority = models.PositiveSmallIntegerField(default=10, verbose_name="الأولوية")
    effective_from = models.DateField(default=timezone.localdate, verbose_name="ساري من تاريخ")
    effective_to = models.DateField(null=True, blank=True, verbose_name="ساري حتى تاريخ")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "قاعدة جزاء تلقائي"
        verbose_name_plural = "قواعد الجزاءات التلقائية"
        ordering = ['category', '-priority', 'min_late_minutes', 'occurrence_from', 'id']
        indexes = [
            models.Index(fields=['category', 'is_active', 'effective_from'], name='attpen_cat_act_eff_idx'),
        ]

    def __str__(self):
        return f"{self.get_category_display()} — {self.name}"


class EmployeeAdjustment(models.Model):
    """Unified Penalty, Reward & Allowance ledger integrated with draft/approved PayrollRun."""
    TYPE_CHOICES = [
        ('penalty', 'جزاء / خصم'),
        ('reward', 'مكافأة'),
        ('allowance', 'بدل'),
    ]
    POSITIVE_TYPES = ('reward', 'allowance')
    STATUS_CHOICES = [
        ('pending', 'قيد المراجعة'),
        ('approved', 'معتمد (جاهز للراتب)'),
        ('applied', 'مدرج في كشف مرتبات معتمد'),
        ('rejected', 'مرفوض'),
        ('cancelled', 'ملغى'),
    ]

    adjustment_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الحركة")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='adjustments', verbose_name="الموظف")
    adjustment_type = models.CharField(max_length=15, choices=TYPE_CHOICES, db_index=True, verbose_name="النوع")
    amount = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="المبلغ (ج.م)")
    effective_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name="التاريخ الفعلي (يحدد شهر الراتب)")
    target_payroll_year = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="سنة كشف المرتب المستهدف")
    target_payroll_month = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="شهر كشف المرتب المستهدف")
    reason = models.TextField(verbose_name="السبب / البيان")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    payroll_entry = models.ForeignKey(
        PayrollEntry, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='adjustments', verbose_name="قسيمة الراتب المرتبطة"
    )
    # Automatic Penalty Engine traceability & cross-DB idempotency (NULL allowed on cancelled/rejected)
    is_auto_generated = models.BooleanField(default=False, db_index=True, verbose_name="مولّد تلقائياً")
    source_category = models.CharField(
        max_length=25, choices=AttendancePenaltyRule.CATEGORY_CHOICES, blank=True, default='',
        verbose_name="تصنيف المصدر التلقائي"
    )
    source_attendance = models.ForeignKey(
        AttendanceRecord, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='auto_penalties', verbose_name="سجل الحضور المصدر"
    )
    source_meeting_attendance = models.ForeignKey(
        MeetingAttendance, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='auto_penalties', verbose_name="سجل حضور الاجتماع المصدر"
    )
    source_penalty_rule = models.ForeignKey(
        AttendancePenaltyRule, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='generated_adjustments', verbose_name="قاعدة الجزاء التلقائي"
    )
    rule_snapshot = models.JSONField(default=dict, blank=True, verbose_name="لقطة القاعدة والحساب وقت التوليد")
    source_event_key = models.CharField(
        max_length=120, unique=True, null=True, blank=True,
        verbose_name="مفتاح منع التكرار للمصدر التلقائي"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_hr_adjustments', verbose_name="أنشئ بواسطة")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_hr_adjustments', verbose_name="اعتمد بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True)
    decision_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات الاعتماد / الرفض")
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "حركة راتب (جزاء / مكافأة / بدل)"
        verbose_name_plural = "الجزاءات والمكافآت والبدلات"
        ordering = ['-effective_date', '-id']
        constraints = [
            models.CheckConstraint(check=Q(amount__gt=Decimal('0.00')), name='hr_adj_amount_gt_zero'),
        ]
        indexes = [
            models.Index(fields=['employee', 'status', 'effective_date'], name='hradj_emp_st_dt_idx'),
            models.Index(fields=['status', 'effective_date'], name='hradj_st_dt_idx'),
            models.Index(fields=['employee', 'status', 'target_payroll_year', 'target_payroll_month'], name='hr_adj_target_pr_idx'),
        ]

    @property
    def is_positive(self) -> bool:
        return self.adjustment_type in self.POSITIVE_TYPES

    def save(self, *args, **kwargs):
        # Coerce empty string to NULL so cross-DB UNIQUE(source_event_key) allows multiple manual/cancelled rows
        if self.source_event_key is not None and not str(self.source_event_key).strip():
            self.source_event_key = None
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.adjustment_number} - {self.get_adjustment_type_display()} ({self.employee.full_name}: {self.amount:,.2f})"


class RoleSalesTargetRule(models.Model):
    """Configurable Role-Based Sales Target & Incentive rule evaluated against live SalesOrder/SalesReturnOrder data."""
    PERIOD_TYPES = [
        ('monthly', 'شهري'),
        ('quarterly', 'ربع سنوي'),
        ('custom', 'فترة مخصصة'),
    ]
    METRIC_MODES = [
        ('order_count', 'عدد أوامر البيع فقط'),
        ('order_value', 'إجمالي قيمة المبيعات فقط'),
        ('both_required', 'تحقيق العدد والقيمة معاً'),
        ('either', 'تحقيق العدد أو القيمة (أيهما)'),
    ]
    INCENTIVE_CALC_TYPES = [
        ('fixed_amount', 'مبلغ حافز ثابت (ج.م)'),
        ('percent_of_sales', 'نسبة % من صافي المبيعات المحققة'),
        ('percent_of_excess', 'نسبة % مما يتجاوز التارجت'),
    ]

    name = models.CharField(max_length=150, verbose_name="اسم قاعدة الهدف")
    role = models.ForeignKey('accounts.Role', on_delete=models.PROTECT, related_name='sales_target_rules', verbose_name="الدور الوظيفي")
    period_type = models.CharField(max_length=20, choices=PERIOD_TYPES, default='monthly', verbose_name="دورة القياس")
    metric_mode = models.CharField(max_length=20, choices=METRIC_MODES, default='order_value', verbose_name="معيار التحقيق")
    target_orders_count = models.PositiveIntegerField(default=0, verbose_name="عدد أوامر البيع المستهدف")
    target_orders_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة أوامر البيع المستهدفة (ج.م)")
    deduct_returns = models.BooleanField(default=True, verbose_name="خصم مرتجعات المبيعات المعتمدة من الصافي")
    incentive_calc_type = models.CharField(max_length=25, choices=INCENTIVE_CALC_TYPES, default='fixed_amount', verbose_name="طريقة حساب الحافز")
    incentive_value = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة / نسبة الحافز")
    max_incentive_cap = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, verbose_name="الحد الأقصى للحافز (ج.م - اختياري)")
    effective_from = models.DateField(default=timezone.localdate, verbose_name="ساري من تاريخ")
    effective_to = models.DateField(null=True, blank=True, verbose_name="ساري حتى تاريخ")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعل")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "قاعدة هدف مبيعات لدور"
        verbose_name_plural = "قواعد أهداف المبيعات والحوافز"
        ordering = ['role__display_name', '-effective_from', '-id']

    def __str__(self):
        return f"{self.role.display_name} — {self.name}"


class EmployeeIncentiveAward(models.Model):
    """Immutable confirmed target-incentive payout record linked to PayrollEntry with duplicate-period guard."""
    STATUS_CHOICES = [
        ('confirmed', 'معتمد للإدراج في المرتبات'),
        ('applied', 'مدرج في كشف مرتبات معتمد'),
        ('cancelled', 'ملغى'),
    ]

    award_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الحافز")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='incentive_awards', verbose_name="الموظف")
    target_rule = models.ForeignKey(RoleSalesTargetRule, on_delete=models.PROTECT, related_name='awards', verbose_name="قاعدة الهدف")
    period_start = models.DateField(verbose_name="بداية فترة القياس")
    period_end = models.DateField(verbose_name="نهاية فترة القياس")
    payroll_year = models.PositiveIntegerField(verbose_name="سنة الراتب")
    payroll_month = models.PositiveSmallIntegerField(verbose_name="شهر الراتب")

    role_snapshot = models.ForeignKey('accounts.Role', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    branch_snapshot = models.ForeignKey(CompanyBranch, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    target_orders_count_snapshot = models.PositiveIntegerField(default=0)
    actual_orders_count = models.PositiveIntegerField(default=0)
    target_orders_value_snapshot = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    actual_gross_sales = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    actual_returns_value = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    actual_net_sales = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))
    achievement_pct = models.DecimalField(max_digits=6, decimal_places=2, default=Decimal('0.00'))
    incentive_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة الحافز (ج.م)")
    rule_snapshot = models.JSONField(default=dict, blank=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='confirmed', db_index=True, verbose_name="الحالة")
    payroll_entry = models.ForeignKey(
        PayrollEntry, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='incentive_awards', verbose_name="قسيمة الراتب المرتبطة"
    )
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    confirmed_at = models.DateTimeField(default=timezone.now)
    notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "حافز تحقيق هدف مبيعات"
        verbose_name_plural = "حوافز تحقيق أهداف المبيعات"
        ordering = ['-payroll_year', '-payroll_month', '-id']
        indexes = [
            models.Index(fields=['payroll_year', 'payroll_month', 'status'], name='incawd_ym_st_idx'),
            models.Index(fields=['employee', 'target_rule', 'period_start', 'period_end'], name='incawd_emp_rule_per_idx'),
        ]

    def __str__(self):
        return f"{self.award_number} - {self.employee.full_name} ({self.incentive_amount:,.2f} ج.م)"


class CompanyPolicyCategory(models.Model):
    """Lightweight category for Company Lists (internal rules & policies)."""
    title = models.CharField(max_length=150, unique=True, verbose_name="اسم التصنيف")
    icon = models.CharField(max_length=50, default='policy', verbose_name="الأيقونة")
    display_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "تصنيف لوائح الشركة"
        verbose_name_plural = "تصنيفات لوائح الشركة"
        ordering = ['display_order', 'title']

    def __str__(self):
        return self.title


class CompanyPolicyItem(models.Model):
    """Editable internal company rule / policy entry with version history."""
    category = models.ForeignKey(CompanyPolicyCategory, on_delete=models.PROTECT, related_name='items', verbose_name="التصنيف")
    code = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="كود البند")
    title = models.CharField(max_length=200, verbose_name="عنوان اللائحة / القاعدة")
    content = models.TextField(verbose_name="نص اللائحة والتفاصيل")
    visible_to_roles = models.ManyToManyField(
        'accounts.Role', blank=True, related_name='visible_company_policies',
        verbose_name="الأدوار المصرح لها بالعرض (فارغ = جميع الموظفين)"
    )
    display_order = models.PositiveIntegerField(default=0, verbose_name="الترتيب")
    version = models.PositiveIntegerField(default=1, verbose_name="الإصدار")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعل")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "بند لائحة شركة"
        verbose_name_plural = "لوائح وسياسات الشركة"
        ordering = ['category__display_order', 'display_order', 'code']

    def __str__(self):
        return f"{self.code} - {self.title}"


class CompanyPolicyRevision(models.Model):
    """Immutable edit history for CompanyPolicyItem."""
    ACTIONS = [
        ('created', 'إنشاء'),
        ('updated', 'تحديث'),
        ('archived', 'أرشفة / تعطيل'),
        ('restored', 'إعادة تفعيل'),
    ]
    policy_item = models.ForeignKey(CompanyPolicyItem, on_delete=models.CASCADE, related_name='revisions', verbose_name="البند")
    version = models.PositiveIntegerField(verbose_name="الإصدار")
    action = models.CharField(max_length=20, choices=ACTIONS, verbose_name="الإجراء")
    previous_title = models.CharField(max_length=200, blank=True, default='')
    new_title = models.CharField(max_length=200, blank=True, default='')
    previous_content = models.TextField(blank=True, default='')
    new_content = models.TextField(blank=True, default='')
    change_reason = models.CharField(max_length=255, blank=True, default='', verbose_name="سبب التعديل")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سجل تعديل لائحة"
        verbose_name_plural = "سجلات تعديل لوائح الشركة"
        ordering = ['-created_at', '-id']
