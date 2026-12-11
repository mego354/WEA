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


class WorkSchedule(models.Model):
    """Configurable workday schedule for office and field employees (Blocker 2 configurable policy)."""
    name = models.CharField(max_length=120, unique=True, verbose_name="اسم جدول العمل")
    start_time = models.TimeField(default=time(9, 0), verbose_name="وقت بداية العمل")
    end_time = models.TimeField(default=time(17, 0), verbose_name="وقت نهاية العمل")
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

    def __str__(self):
        return f"{self.name} ({self.start_time.strftime('%H:%M')} - {self.end_time.strftime('%H:%M')})"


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

    # Attendance policy flags (Blocker 2 — configurable)
    attendance_policy_confirmed = models.BooleanField(default=False, verbose_name="تم اعتماد سياسة الحضور والانصراف رسمياً")
    overtime_hourly_multiplier = models.DecimalField(max_digits=4, decimal_places=2, default=Decimal('1.35'), verbose_name="معامل احتساب الإضافي")
    allow_visit_attendance_sync = models.BooleanField(
        default=False,
        verbose_name="ربط اختياري بين الزيارات الميدانية والحضور (معطّل افتراضياً)"
    )
    document_expiry_alert_days = models.PositiveSmallIntegerField(default=30, verbose_name="التنبيه قبل انتهاء المستندات (أيام)")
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


class Employee(models.Model):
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
    national_id = models.CharField(max_length=14, blank=True, default='', db_index=True, verbose_name="الرقم القومي")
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

    # Compensation & Recurring Payroll Defaults (matching مرتبات 2027)
    basic_salary = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="الراتب الأساسي (ج.م)")
    default_allowances = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="البدلات الثابتة (ج.م)")
    default_mobile_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="استقطاع خط الموبايل الشهري")
    default_insurance_deduction = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0.00'), verbose_name="استقطاع التأمين الطبي/الاجتماعي")
    payout_method = models.CharField(max_length=20, choices=PAYOUT_METHODS, default='instapay', verbose_name="طريقة صرف الراتب")
    payout_bank_name = models.CharField(max_length=100, blank=True, default='', verbose_name="اسم البنك")
    payout_account_ref = models.CharField(max_length=120, blank=True, default='', verbose_name="رقم الحساب / المحفظة / إنستاباي")

    # Employment Status
    employment_status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active', db_index=True, verbose_name="حالة الموظف")
    leaving_date = models.DateField(null=True, blank=True, verbose_name="تاريخ ترك العمل")
    leaving_reason = models.TextField(blank=True, default='', verbose_name="سبب ترك العمل / الفصل")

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
            if not EGYPT_NID_RE.match(nid):
                raise ValidationError({'national_id': "الرقم القومي المصري يجب أن يتكون من 14 رقماً ويبدأ بـ 2 أو 3."})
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
    title = models.CharField(max_length=200, verbose_name="عنوان المستند")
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
        return f"{self.employee.employee_code} - {self.get_document_type_display()} ({self.title})"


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
        ordering = ['-created_at']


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
    code = models.CharField(max_length=30, unique=True, verbose_name="الكود")
    name = models.CharField(max_length=100, verbose_name="اسم نوع الإجازة")
    is_paid = models.BooleanField(default=True, verbose_name="مدفوعة الأجر")
    default_annual_quota = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="الرصيد السنوي الافتراضي (مبدئي)")
    requires_attachment = models.BooleanField(default=False, verbose_name="يتطلب مرفق طبي/مستند")
    allow_carry_over = models.BooleanField(default=False, verbose_name="يقبل الترحيل اليدوي بموافقة HR")
    max_consecutive_days = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="الحد الأقصى للأيام المتصلة")
    is_active = models.BooleanField(default=True, verbose_name="مفعل")

    class Meta:
        verbose_name = "نوع إجازة"
        verbose_name_plural = "أنواع الإجازات"
        ordering = ['id']

    def __str__(self):
        return self.name


class LeaveBalance(models.Model):
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='leave_balances', verbose_name="الموظف")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name='balances', verbose_name="نوع الإجازة")
    year = models.PositiveIntegerField(db_index=True, verbose_name="السنة")
    entitled_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="الرصيد المستحق")
    carried_over_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="الرصيد المرحّل (بموافقة HR)")
    adjustment_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="تسويات يدوية")
    used_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="المستهلك")
    pending_days = models.DecimalField(max_digits=5, decimal_places=1, default=Decimal('0.0'), verbose_name="قيد الانتظار")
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

    request_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الطلب")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='leave_requests', verbose_name="الموظف")
    leave_type = models.ForeignKey(LeaveType, on_delete=models.PROTECT, related_name='requests', verbose_name="نوع الإجازة")
    start_date = models.DateField(verbose_name="من تاريخ")
    end_date = models.DateField(verbose_name="إلى تاريخ")
    days_count = models.DecimalField(max_digits=5, decimal_places=1, verbose_name="عدد أيام العمل")
    reason = models.TextField(blank=True, default='', verbose_name="السبب / الملاحظات")
    attachment = models.FileField(upload_to='hr/documents/leaves/%Y/%m/', null=True, blank=True, verbose_name="مرفق طبي / مستند")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_leaves', verbose_name="اعتمد / رفض بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ القرار")
    decision_notes = models.TextField(blank=True, default='', verbose_name="ملاحظات القرار")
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

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='attendance_records', verbose_name="الموظف")
    work_date = models.DateField(db_index=True, verbose_name="تاريخ العمل")
    schedule = models.ForeignKey(WorkSchedule, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="جدول العمل")
    check_in_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت الحضور الفعلي")
    check_out_at = models.DateTimeField(null=True, blank=True, verbose_name="وقت الانصراف الفعلي")
    check_in_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_in_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_out_lat = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)
    check_out_lng = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True)

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='present', db_index=True, verbose_name="الحالة")
    worked_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق العمل الفعلية")
    late_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق التأخير")
    early_departure_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق الانصراف المبكر")
    overtime_minutes = models.PositiveIntegerField(default=0, verbose_name="دقائق الإضافي")
    is_manual_correction = models.BooleanField(default=False, verbose_name="تم التصحيح يدوياً")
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
        ]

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

    advance_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم السلفة")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name='advances', verbose_name="الموظف")
    advance_date = models.DateField(default=timezone.localdate, verbose_name="تاريخ السلفة")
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
    custody_vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='payroll_custody_entry')

    # Transparent attendance/leave snapshot metadata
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
