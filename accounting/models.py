from decimal import Decimal
from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone


class Account(models.Model):
    ACCOUNT_TYPES = [
        ('asset', 'أصول (Asset)'),
        ('liability', 'التزامات (Liability)'),
        ('equity', 'حقوق ملكية (Equity)'),
        ('revenue', 'إيرادات (Revenue)'),
        ('expense', 'مصروفات وتكاليف (Expense)'),
    ]

    NORMAL_BALANCES = [
        ('debit', 'مدين (Debit)'),
        ('credit', 'دائن (Credit)'),
    ]

    code = models.CharField(max_length=20, unique=True, db_index=True, verbose_name="كود الحساب")
    name = models.CharField(max_length=150, verbose_name="اسم الحساب بالعربية")
    name_en = models.CharField(max_length=150, blank=True, default='', verbose_name="اسم الحساب بالإنجليزية")
    parent = models.ForeignKey(
        'self', on_delete=models.PROTECT, null=True, blank=True,
        related_name='children', verbose_name="الحساب الرئيسي"
    )
    account_type = models.CharField(max_length=20, choices=ACCOUNT_TYPES, db_index=True, verbose_name="نوع الحساب")
    normal_balance = models.CharField(max_length=10, choices=NORMAL_BALANCES, verbose_name="الطبيعة المحاسبية")
    is_control_account = models.BooleanField(
        default=False,
        verbose_name="حساب مراقبة (Control Account)",
        help_text="حسابات المراقبة (العملاء، الموردون، المخزون، الخزن) تُرحّل تلقائياً عبر النظام لحماية المطابقة."
    )
    is_system = models.BooleanField(default=False, verbose_name="حساب نظامي محمي")
    allow_manual_posting = models.BooleanField(default=True, verbose_name="السماح بالترحيل اليدوي")
    is_active = models.BooleanField(default=True, db_index=True, verbose_name="مفعل")
    description = models.TextField(blank=True, default='', verbose_name="الوصف")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "حساب محاسبي"
        verbose_name_plural = "شجرة الحسابات"
        ordering = ['code']
        indexes = [
            models.Index(fields=['account_type', 'is_active'], name='acc_type_active_idx'),
        ]

    def __str__(self):
        return f"{self.code} - {self.name}"

    def clean(self):
        super().clean()
        if not self.normal_balance:
            self.normal_balance = 'debit' if self.account_type in ('asset', 'expense') else 'credit'
        if self.is_control_account:
            self.allow_manual_posting = False
        if self.parent_id:
            if self.pk and self.parent_id == self.pk:
                raise ValidationError({'parent': "لا يمكن أن يكون الحساب أباً لنفسه."})
            curr = self.parent
            visited = {self.pk} if self.pk else set()
            while curr is not None:
                if curr.pk in visited:
                    raise ValidationError({'parent': "توجد دورة غير صالحة في شجرة الحسابات."})
                visited.add(curr.pk)
                curr = curr.parent

    def save(self, *args, **kwargs):
        if not self.normal_balance:
            self.normal_balance = 'debit' if self.account_type in ('asset', 'expense') else 'credit'
        if self.is_control_account:
            self.allow_manual_posting = False
        super().save(*args, **kwargs)


class AccountingSettings(models.Model):
    PAYROLL_PRESENTATION_CHOICES = [
        ('gross', 'استحقاق إجمالي مع فصل التأمينات واسترداد الموبايل (معتمد Q3)'),
        ('net_of_recoveries', 'صافي بعد خصم الموبايل والتأمينات (نمط الإكسل)'),
    ]

    ar_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب العملاء (AR)")
    ap_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب الموردين (AP)")
    inventory_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب المخزون")
    sales_revenue_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب إيرادات المبيعات")
    sales_returns_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب مرتجعات المبيعات")
    cogs_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب تكلفة البضاعة المباعة (COGS)")
    inventory_adjustment_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب فروق وتسويات المخزون")
    default_cash_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب الخزن النقدية الافتراضي")
    default_bank_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب البنوك والمحافظ الافتراضي")
    rep_custody_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب عهدة تحصيلات المناديب")
    salaries_expense_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب مصروف المرتبات والحوافز")
    salaries_payable_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب مرتبات مستحقة")
    employee_advances_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب سلف العاملين")
    insurance_payable_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب التأمينات المستحقة")
    mobile_recovery_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب استرداد خطوط الموبايل")
    tax_payable_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب الضرائب المستحقة")
    accrued_expenses_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب المصروفات المستحقة")
    settlement_expense_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب تسويات الحسابات والديون المعدومة")
    opening_balance_equity_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب الأرصدة الافتتاحية")
    other_revenue_account = models.ForeignKey(Account, on_delete=models.PROTECT, null=True, blank=True, related_name='+', verbose_name="حساب الإيرادات الأخرى")

    auto_post_operational_entries = models.BooleanField(default=True, verbose_name="ترحيل القيود المحاسبية تلقائياً من العمليات")
    payroll_expense_presentation = models.CharField(
        max_length=30, choices=PAYROLL_PRESENTATION_CHOICES, default='gross',
        verbose_name="معالجة خصومات المرتبات (الموبايل والتأمينات)"
    )
    require_expense_approval_above = models.DecimalField(
        max_digits=12, decimal_places=2, default=Decimal('0.00'),
        verbose_name="حد اعتماد المصروفات (0 = بدون اعتماد إضافي)"
    )
    cutover_date = models.DateField(default='2027-01-01', verbose_name="تاريخ القطع المحاسبي (الأرصدة الافتتاحية)")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "إعدادات الحسابات العامة"
        verbose_name_plural = "إعدادات الحسابات العامة"

    def __str__(self):
        return "إعدادات الحسابات العامة"

    @classmethod
    def get_settings(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj


class FiscalYear(models.Model):
    name = models.CharField(max_length=50, unique=True, verbose_name="اسم السنة المالية")
    start_date = models.DateField(verbose_name="تاريخ البداية")
    end_date = models.DateField(verbose_name="تاريخ النهاية")
    is_closed = models.BooleanField(default=False, verbose_name="مغلقة")
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="أُغلقت بواسطة")
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الإغلاق")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "سنة مالية"
        verbose_name_plural = "السنوات المالية"
        ordering = ['-start_date']
        constraints = [
            models.CheckConstraint(check=Q(end_date__gt=models.F('start_date')), name='fy_end_after_start'),
        ]

    def __str__(self):
        return f"السنة المالية {self.name}"


class FiscalPeriod(models.Model):
    STATUS_CHOICES = [
        ('open', 'مفتوحة'),
        ('closed', 'مغلقة'),
    ]

    fiscal_year = models.ForeignKey(FiscalYear, on_delete=models.PROTECT, related_name='periods', verbose_name="السنة المالية")
    year = models.PositiveIntegerField(verbose_name="السنة")
    month = models.PositiveSmallIntegerField(verbose_name="الشهر")
    start_date = models.DateField(verbose_name="بداية الفترة")
    end_date = models.DateField(verbose_name="نهاية الفترة")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='open', db_index=True, verbose_name="الحالة")
    closed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="أُغلقت بواسطة")
    closed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الإغلاق")

    class Meta:
        verbose_name = "فترة محاسبية"
        verbose_name_plural = "الفترات المحاسبية"
        unique_together = ('year', 'month')
        ordering = ['-year', '-month']

    def __str__(self):
        return f"{self.year}-{self.month:02d} ({self.get_status_display()})"


class JournalEntry(models.Model):
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('posted', 'مرحّل'),
        ('reversed', 'معكوس'),
    ]

    SOURCE_TYPES = [
        ('manual', 'قيد يدوي'),
        ('sales_order', 'أمر بيع'),
        ('sales_return', 'مرتجع مبيعات'),
        ('collection', 'تحصيل عميل'),
        ('purchase_order', 'أمر شراء'),
        ('purchase_return', 'مرتجع مشتريات'),
        ('vendor_payment', 'سند صرف مورد'),
        ('vendor_bill', 'فاتورة خدمات مورد'),
        ('vault_transfer', 'تحويل بين خزن'),
        ('vault_manual', 'حركة خزنة يدوية'),
        ('vault_settlement', 'تسوية تصفير خزنة'),
        ('inventory_memo', 'إذن مخزني يدوي'),
        ('expense_voucher', 'سند مصروف'),
        ('revenue_voucher', 'سند إيراد آخر'),
        ('payroll_accrual', 'استحقاق مرتبات'),
        ('payroll_payment', 'صرف مرتبات'),
        ('employee_advance', 'سلفة موظف'),
        ('eos_settlement', 'تسوية نهاية خدمة'),
        ('customer_settlement', 'تسوية حساب عميل'),
        ('vendor_settlement', 'تسوية حساب مورد'),
        ('opening_balance', 'قيد أرصدة افتتاحية'),
        ('reconciliation', 'تسوية مطابقة خزنة/بنك'),
        ('reversal', 'قيد عكسي'),
    ]

    entry_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم القيد")
    entry_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name="تاريخ القيد")
    fiscal_period = models.ForeignKey(FiscalPeriod, on_delete=models.PROTECT, related_name='journal_entries', verbose_name="الفترة المحاسبية")
    source_type = models.CharField(max_length=30, choices=SOURCE_TYPES, default='manual', db_index=True, verbose_name="المصدر")
    source_model = models.CharField(max_length=60, blank=True, default='', verbose_name="نموذج المصدر")
    source_id = models.PositiveBigIntegerField(null=True, blank=True, verbose_name="معرف المصدر")
    source_event_key = models.CharField(max_length=150, null=True, blank=True, unique=True, verbose_name="مفتاح عدم التكرار")
    description = models.TextField(verbose_name="البيان")
    reference = models.CharField(max_length=100, blank=True, default='', verbose_name="المرجع")
    status = models.CharField(max_length=15, choices=STATUS_CHOICES, default='draft', db_index=True, verbose_name="الحالة")
    total_debit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي المدين")
    total_credit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الدائن")
    reversed_entry = models.OneToOneField(
        'self', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='reversing_entry', verbose_name="القيد الأصلي المعكوس"
    )
    posted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='posted_journals', verbose_name="رُحّل بواسطة")
    posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل")
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reversed_journals', verbose_name="عُكس بواسطة")
    reversed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ العكس")
    reversal_reason = models.TextField(blank=True, default='', verbose_name="سبب العكس")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_journals', verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "قيد يومية"
        verbose_name_plural = "قيود اليومية"
        ordering = ['-entry_date', '-id']
        indexes = [
            models.Index(fields=['entry_date', 'status'], name='je_date_status_idx'),
            models.Index(fields=['source_model', 'source_id'], name='je_source_ref_idx'),
        ]
        constraints = [
            models.CheckConstraint(check=Q(total_debit=models.F('total_credit')), name='je_balanced_totals'),
        ]

    def __str__(self):
        return f"{self.entry_number} ({self.entry_date}) - {self.total_debit:,.2f} ج.م"


class JournalEntryLine(models.Model):
    journal_entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name='lines', verbose_name="القيد")
    line_order = models.PositiveSmallIntegerField(default=1, verbose_name="الترتيب")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='journal_lines', verbose_name="الحساب")
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="مدين")
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="دائن")
    description = models.CharField(max_length=255, blank=True, default='', verbose_name="البيان")
    area = models.ForeignKey('master_data.Area', on_delete=models.SET_NULL, null=True, blank=True, related_name='journal_lines', verbose_name="المنطقة")
    contact = models.ForeignKey('contacts.Contact', on_delete=models.SET_NULL, null=True, blank=True, related_name='journal_lines', verbose_name="العميل / المورد")
    vault = models.ForeignKey('treasury.Vault', on_delete=models.SET_NULL, null=True, blank=True, related_name='journal_lines', verbose_name="الخزنة / البنك")
    employee = models.ForeignKey('hr.Employee', on_delete=models.SET_NULL, null=True, blank=True, related_name='journal_lines', verbose_name="الموظف")
    department = models.ForeignKey('hr.Department', on_delete=models.SET_NULL, null=True, blank=True, related_name='journal_lines', verbose_name="القسم")

    class Meta:
        verbose_name = "سطر قيد يومية"
        verbose_name_plural = "سطور قيود اليومية"
        ordering = ['journal_entry_id', 'line_order', 'id']
        indexes = [
            models.Index(fields=['account', 'journal_entry'], name='jel_acc_je_idx'),
        ]
        constraints = [
            models.CheckConstraint(
                check=(Q(debit__gt=0, credit=0) | Q(credit__gt=0, debit=0)),
                name='jel_either_debit_or_credit',
            ),
        ]

    def __str__(self):
        amt = self.debit if self.debit > 0 else self.credit
        side = 'مدين' if self.debit > 0 else 'دائن'
        return f"{self.account.code} ({side}: {amt:,.2f})"


class ExpenseVoucher(models.Model):
    PAYMENT_MODES = [
        ('paid_vault', 'مدفوع من خزنة / بنك'),
        ('accrued', 'مستحق (آجل / غير مسدد بعد)'),
    ]

    PAYMENT_METHODS = [
        ('cash', 'نقدي (كاش)'),
        ('bank_transfer', 'تحويل بنكي'),
        ('instapay', 'إنستاباي (InstaPay)'),
        ('wallet', 'محفظة إلكترونية'),
        ('cheque', 'شيك'),
    ]

    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('pending_approval', 'بانتظار الاعتماد'),
        ('posted', 'مرحّل'),
        ('reversed', 'معكوس'),
    ]

    voucher_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم السند")
    expense_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name="تاريخ المصروف")
    expense_type = models.ForeignKey('master_data.ExpenseType', on_delete=models.PROTECT, related_name='expense_vouchers', verbose_name="بند المصروف")
    gl_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='expense_vouchers', verbose_name="الحساب المحاسبي")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="القيمة (ج.م)")
    description = models.TextField(verbose_name="بيان المصروف")
    payment_mode = models.CharField(max_length=20, choices=PAYMENT_MODES, default='paid_vault', verbose_name="حالة السداد")
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHODS, default='cash', verbose_name="طريقة الدفع")
    vault = models.ForeignKey('treasury.Vault', on_delete=models.PROTECT, null=True, blank=True, related_name='expense_vouchers', verbose_name="الخزنة / البنك")
    vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='expense_voucher', verbose_name="حركة الخزنة")
    supplier = models.ForeignKey('contacts.Contact', on_delete=models.SET_NULL, null=True, blank=True, related_name='expense_vouchers', verbose_name="المورد / الجهة")
    area = models.ForeignKey('master_data.Area', on_delete=models.SET_NULL, null=True, blank=True, related_name='expense_vouchers', verbose_name="المنطقة")
    employee = models.ForeignKey('hr.Employee', on_delete=models.SET_NULL, null=True, blank=True, related_name='expense_vouchers', verbose_name="الموظف")
    department = models.ForeignKey('hr.Department', on_delete=models.SET_NULL, null=True, blank=True, related_name='expense_vouchers', verbose_name="القسم")
    reference_number = models.CharField(max_length=100, blank=True, default='', verbose_name="رقم المرجع / الفاتورة")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='posted', db_index=True, verbose_name="الحالة")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='approved_expenses', verbose_name="اعتمد بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    journal_entry = models.OneToOneField(JournalEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name='expense_voucher', verbose_name="القيد المحاسبي")
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reversed_expenses', verbose_name="عُكس بواسطة")
    reversed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ العكس")
    reversal_reason = models.TextField(blank=True, default='', verbose_name="سبب العكس")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_expenses', verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "سند مصروف تشغيلي"
        verbose_name_plural = "المصروفات التشغيلية"
        ordering = ['-expense_date', '-id']
        indexes = [
            models.Index(fields=['expense_date', 'status'], name='exp_date_status_idx'),
            models.Index(fields=['expense_type', 'expense_date'], name='exp_type_date_idx'),
        ]

    def __str__(self):
        return f"{self.voucher_number} - {self.expense_type.name} ({self.amount:,.2f} ج.م)"


class RevenueVoucher(models.Model):
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('posted', 'مرحّل'),
        ('reversed', 'معكوس'),
    ]

    voucher_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم سند الإيراد")
    revenue_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name="تاريخ الإيراد")
    gl_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='revenue_vouchers', verbose_name="حساب الإيراد")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="القيمة (ج.م)")
    description = models.TextField(verbose_name="البيان")
    payment_method = models.CharField(max_length=20, choices=ExpenseVoucher.PAYMENT_METHODS, default='cash', verbose_name="طريقة التحصيل")
    vault = models.ForeignKey('treasury.Vault', on_delete=models.PROTECT, related_name='revenue_vouchers', verbose_name="الخزنة / البنك")
    vault_transaction = models.OneToOneField('treasury.VaultTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='revenue_voucher', verbose_name="حركة الخزنة")
    area = models.ForeignKey('master_data.Area', on_delete=models.SET_NULL, null=True, blank=True, related_name='revenue_vouchers', verbose_name="المنطقة")
    reference_number = models.CharField(max_length=100, blank=True, default='', verbose_name="المرجع")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='posted', db_index=True, verbose_name="الحالة")
    journal_entry = models.OneToOneField(JournalEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name='revenue_voucher', verbose_name="القيد المحاسبي")
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reversed_revenues', verbose_name="عُكس بواسطة")
    reversed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ العكس")
    reversal_reason = models.TextField(blank=True, default='', verbose_name="سبب العكس")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_revenues', verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "سند إيراد آخر"
        verbose_name_plural = "الإيرادات الأخرى"
        ordering = ['-revenue_date', '-id']

    def __str__(self):
        return f"{self.voucher_number} ({self.amount:,.2f} ج.م)"


class VendorBill(models.Model):
    """Non-inventory supplier invoice (toll manufacturing, packaging, plates, setup, freight, registration)."""
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('posted', 'مرحّل'),
        ('reversed', 'معكوس'),
    ]

    bill_number = models.CharField(max_length=40, unique=True, db_index=True, verbose_name="رقم الفاتورة")
    supplier_invoice_ref = models.CharField(max_length=100, blank=True, default='', verbose_name="مرجع فاتورة المورد")
    bill_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name="تاريخ الفاتورة")
    due_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الاستحقاق")
    supplier = models.ForeignKey('contacts.Contact', on_delete=models.PROTECT, related_name='vendor_bills', verbose_name="المورد")
    expense_type = models.ForeignKey('master_data.ExpenseType', on_delete=models.PROTECT, related_name='vendor_bills', verbose_name="بند التكلفة / المصروف")
    gl_account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name='vendor_bills', verbose_name="الحساب المحاسبي")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="القيمة (ج.م)")
    description = models.TextField(verbose_name="بيان الخدمات / التصنيع")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='posted', db_index=True, verbose_name="الحالة")
    vendor_transaction = models.OneToOneField('treasury.VendorTransaction', on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_bill', verbose_name="حركة حساب المورد")
    journal_entry = models.OneToOneField(JournalEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name='vendor_bill', verbose_name="القيد المحاسبي")
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='reversed_vendor_bills', verbose_name="عُكست بواسطة")
    reversed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ العكس")
    reversal_reason = models.TextField(blank=True, default='', verbose_name="سبب العكس")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='created_vendor_bills', verbose_name="أنشئت بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "فاتورة خدمات مورد"
        verbose_name_plural = "فواتير خدمات ومصروفات الموردين"
        ordering = ['-bill_date', '-id']
        indexes = [
            models.Index(fields=['bill_date', 'status'], name='vbill_date_status_idx'),
        ]

    def __str__(self):
        return f"{self.bill_number} - {self.supplier.name} ({self.amount:,.2f} ج.م)"


class VaultReconciliation(models.Model):
    STATUS_CHOICES = [
        ('draft', 'مسودة'),
        ('reconciled', 'مطابقة معتمدة'),
    ]

    vault = models.ForeignKey('treasury.Vault', on_delete=models.PROTECT, related_name='reconciliations', verbose_name="الخزنة / الحساب البنكي")
    reconciliation_date = models.DateField(default=timezone.localdate, db_index=True, verbose_name="تاريخ المطابقة")
    system_balance = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="رصيد النظام (ج.م)")
    statement_balance = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="رصيد الكشف / الجرد الفعلي (ج.م)")
    difference = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="الفرق (ج.م)")
    notes = models.TextField(blank=True, default='', verbose_name="ملاحظات المطابقة")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='draft', verbose_name="الحالة")
    adjustment_journal_entry = models.OneToOneField(JournalEntry, on_delete=models.SET_NULL, null=True, blank=True, related_name='vault_reconciliation', verbose_name="قيد التسوية")
    reconciled_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="اعتمدت بواسطة")
    reconciled_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name='+', verbose_name="أنشئت بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "مطابقة خزنة / بنك"
        verbose_name_plural = "مطابقات الخزن والبنوك"
        ordering = ['-reconciliation_date', '-id']
        indexes = [
            models.Index(fields=['vault', 'reconciliation_date'], name='vrecon_vault_date_idx'),
        ]

    def __str__(self):
        return f"مطابقة {self.vault.name} - {self.reconciliation_date}"
