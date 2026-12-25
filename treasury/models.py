from decimal import Decimal
from django.db import models
from django.conf import settings
from django.utils import timezone
from contacts.models import Contact
from purchases.models import PurchaseOrder


class Vault(models.Model):
    VAULT_TYPES = [
        ('cash', 'خزينة نقدية (Cash Safe)'),
        ('bank', 'حساب بنكي (Bank Account)'),
        ('wallet', 'محفظة إلكترونية / إنستاباي (Wallet / InstaPay)'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, verbose_name="رقم الخزنة")
    name = models.CharField(max_length=150, unique=True, verbose_name="اسم الخزنة / الحساب")
    vault_type = models.CharField(max_length=20, choices=VAULT_TYPES, default='cash', verbose_name="نوع الخزنة")
    bank_name = models.CharField(max_length=100, blank=True, default='', verbose_name="اسم البنك / المزود")
    account_number = models.CharField(max_length=80, blank=True, default='', verbose_name="رقم الحساب / المحفظة")
    iban = models.CharField(max_length=50, blank=True, default='', verbose_name="رقم الآيبان (IBAN)")
    gl_account = models.ForeignKey(
        'accounting.Account', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='vaults', verbose_name="الحساب المحاسبي المرتبط"
    )
    assigned_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="assigned_vaults", verbose_name="المسئول / المندوب الحائز للعهدة")
    is_rep_vault = models.BooleanField(default=False, verbose_name="خزنة عهدة مندوب")
    area = models.ForeignKey('master_data.Area', on_delete=models.SET_NULL, null=True, blank=True, related_name="vaults", verbose_name="المنطقة الجغرافية / الفرع")
    is_active = models.BooleanField(default=True, verbose_name="مفعلة")
    current_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الرصيد الحالي (ج.م)")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "خزنة نقدية"
        verbose_name_plural = "الخزن والحسابات النقدية"
        ordering = ['serial_num']

    def __str__(self):
        bal = self.current_balance or Decimal('0.00')
        suffix = " عجز" if bal < Decimal('0.00') else ""
        return f"{self.name} (رصيد: {bal:,.2f} ج.م{suffix})"

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            self.serial_num = DocumentSequenceService.next_serial(
                'vault',
                default_start=1001,
                description='تسلسل الخزن النقدية',
                existing_max_fn=lambda: Vault.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
        super().save(*args, **kwargs)


class VendorAccount(models.Model):
    supplier = models.OneToOneField(Contact, on_delete=models.PROTECT, related_name="vendor_account", verbose_name="المورد")
    credit_limit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="حد الائتمان (ج.م)")
    credit_period_days = models.PositiveIntegerField(default=30, verbose_name="فترة الائتمان (أيام)")
    current_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الرصيد الحالي المستحق (ج.م)")
    last_transaction_date = models.DateField(null=True, blank=True, verbose_name="تاريخ آخر معاملة")
    overdue_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="المديونية المتأخرة (ج.م)")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "حساب مورد"
        verbose_name_plural = "حسابات الموردين"
        ordering = ['-current_balance']

    def __str__(self):
        return f"حساب: {self.supplier.name} - مستحق: {self.current_balance:,.2f} ج.م"

    @classmethod
    def get_or_create_for_supplier(cls, supplier):
        obj, _ = cls.objects.get_or_create(supplier=supplier, defaults={
            'credit_limit': supplier.credit_limit,
            'credit_period_days': supplier.credit_period_days,
        })
        return obj


class VendorTransaction(models.Model):
    TX_TYPES = [
        ('credit', 'دائن / Credit (فاتورة استحقاق للمورد)'),
        ('debit', 'مدين / Debit (سداد أو مردودات من المورد)'),
    ]

    REASONS = [
        ('purchase', 'فاتورة مشتريات'),
        ('expense_bill', 'فاتورة مصروفات/خدمات مورد'),
        ('purchase_payments', 'سداد نقدي للمورد'),
        ('purchase_returns', 'مردودات مشتريات'),
        ('settlement', 'تسوية حساب'),
        ('adjustment', 'تسوية رصيد'),
        ('opening', 'رصيد افتتاحي'),
    ]

    serial = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم الحركة")
    account = models.ForeignKey(VendorAccount, on_delete=models.PROTECT, related_name="transactions", verbose_name="حساب المورد")
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name="vendor_transactions", verbose_name="أمر الشراء المرتبط")
    purchase_return_order = models.ForeignKey('purchases.PurchaseReturnOrder', on_delete=models.SET_NULL, null=True, blank=True, related_name="vendor_transactions", verbose_name="أمر إرجاع المشتريات المرتبط")
    
    transaction_type = models.CharField(max_length=10, choices=TX_TYPES, verbose_name="نوع القيد")
    reason = models.CharField(max_length=30, choices=REASONS, default='purchase', verbose_name="البيان")
    transaction_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ القيد")
    due_date = models.DateField(null=True, blank=True, db_index=True, verbose_name="تاريخ الاستحقاق")
    
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="دائن (ج.م)")
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="مدين (ج.م)")
    running_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الرصيد بعد الحركة (ج.م)")
    
    description = models.CharField(max_length=255, verbose_name="التوصيف")
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    is_reversed = models.BooleanField(default=False, verbose_name="حركة معكوسة")
    reversal_transaction = models.OneToOneField('self', on_delete=models.SET_NULL, null=True, blank=True, related_name="original_transaction", verbose_name="حركة العكس المرتبطة")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="المسئول")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "حركة حساب مورد"
        verbose_name_plural = "عمليات وحركات الموردين"
        ordering = ['-serial']
        indexes = [
            models.Index(fields=['account', 'is_reversed', 'transaction_date'], name='vendtx_acc_rev_dt_idx'),
            models.Index(fields=['purchase_order', 'reason', 'transaction_type', 'is_reversed'], name='vendtx_po_reason_idx'),
        ]

    def __str__(self):
        return f"حركة #{self.serial} - {self.description} ({self.account.supplier.name})"

    def save(self, *args, **kwargs):
        if not self.serial:
            from master_data.sequence_service import DocumentSequenceService
            self.serial = DocumentSequenceService.next_serial(
                'vendor_transaction',
                default_start=50001,
                description='تسلسل حركات حسابات الموردين',
                existing_max_fn=lambda: VendorTransaction.objects.aggregate(models.Max('serial'))['serial__max'],
            )
        super().save(*args, **kwargs)


class VendorInstallment(models.Model):
    transaction = models.ForeignKey(VendorTransaction, on_delete=models.PROTECT, related_name="installments", verbose_name="حركة الفاتورة")
    total_amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="إجمالي قيمة الفاتورة")
    closed_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="المسدد")
    open_amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="المتبقي المفتوح")
    due_date = models.DateField(verbose_name="تاريخ الاستحقاق")
    is_settled = models.BooleanField(default=False, db_index=True, verbose_name="مسددة بالكامل")

    class Meta:
        verbose_name = "مستحق فاتورة مورد"
        verbose_name_plural = "مستحقات فواتير الموردين"
        ordering = ['due_date']

    def __str__(self):
        return f"فاتورة #{self.transaction.serial} - متبقي: {self.open_amount:,.2f} ج.م"


class VendorPayment(models.Model):
    PAYMENT_METHODS = [
        ('cash', 'نقدي (Cash)'),
        ('cheque', 'شيك بنكي (Cheque)'),
        ('bank_transfer', 'تحويل بنكي (Bank Transfer)'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم سند الصرف")
    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name="vendor_payments", verbose_name="أمر الشراء المرتبط")
    supplier = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="vendor_payments", verbose_name="المورد")
    vault = models.ForeignKey(Vault, on_delete=models.PROTECT, related_name="vendor_payments", verbose_name="خزنة الصرف")
    payment_date = models.DateField(default=timezone.now, verbose_name="تاريخ الصرف")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="المبلغ المسدد (ج.م)")
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHODS, default='cash', verbose_name="طريقة السداد")
    reference_number = models.CharField(max_length=100, blank=True, verbose_name="رقم الشيك / التحويل / المرجع")
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    status = models.CharField(
        max_length=20,
        choices=[('pending', 'قيد التنفيذ'), ('cleared', 'معتمد / منفّذ'), ('reversed', 'معكوس / ملغى')],
        default='cleared',
        verbose_name="الحالة"
    )
    is_reversed = models.BooleanField(default=False, db_index=True, verbose_name="تم عكسه / إلغاؤه")
    reversed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ العكس")
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reversed_vendor_payments", verbose_name="المسئول عن العكس"
    )
    reversal_reason = models.TextField(blank=True, default='', verbose_name="سبب العكس")
    debit_transaction = models.OneToOneField(VendorTransaction, on_delete=models.SET_NULL, null=True, blank=True, related_name="vendor_payment", verbose_name="قيد المدين بالحسابات")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="المسئول")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="updated_vendor_payments", verbose_name="آخر تعديل بواسطة"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ آخر تعديل")

    class Meta:
        verbose_name = "سند صرف مورد"
        verbose_name_plural = "مدفوعات وسندات صرف الموردين"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['purchase_order', 'status', 'is_reversed'], name='vpay_po_st_rev_idx'),
            models.Index(fields=['supplier', 'is_reversed', 'payment_date'], name='vpay_sup_rev_dt_idx'),
        ]

    def __str__(self):
        return f"سند صرف #{self.serial_num} - {self.supplier.name} ({self.amount:,.2f} ج.م)"

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            self.serial_num = DocumentSequenceService.next_serial(
                'vendor_payment',
                default_start=10001,
                description='تسلسل سندات صرف الموردين',
                existing_max_fn=lambda: VendorPayment.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
        super().save(*args, **kwargs)


class Settlement(models.Model):
    payment_transaction = models.ForeignKey(VendorTransaction, on_delete=models.CASCADE, related_name="outward_settlements", verbose_name="حركة السداد")
    target_installment = models.ForeignKey(VendorInstallment, on_delete=models.CASCADE, related_name="settlements", verbose_name="فاتورة المورد المسددة")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="المبلغ المخصص (ج.م)")
    settled_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ التسوية")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)

    class Meta:
        verbose_name = "تسوية سداد فاتورة"
        verbose_name_plural = "تسويات سداد الفواتير"


class VaultTransaction(models.Model):
    TX_TYPES = [
        ('inflow', 'إيداع نقدي (Inflow)'),
        ('outflow', 'صرف نقدي (Outflow)'),
        ('settlement', 'تسوية رصيد (Settlement)'),
    ]

    vault = models.ForeignKey(Vault, on_delete=models.CASCADE, related_name="transactions", verbose_name="الخزنة")
    transaction_type = models.CharField(max_length=15, choices=TX_TYPES, verbose_name="نوع الحركة")
    previous_balance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True, verbose_name="الرصيد قبل التسوية (ج.م)")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="المبلغ (ج.م)")
    running_balance = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="الرصيد بعد الحركة (ج.م)")
    reference_type = models.CharField(max_length=50, verbose_name="نوع العملية المرجعية")
    reference_id = models.PositiveIntegerField(null=True, blank=True, verbose_name="معرف العملية المرجعية")
    description = models.CharField(max_length=255, verbose_name="البيان")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="المسئول")
    is_reversed = models.BooleanField(default=False, verbose_name="حركة معكوسة")
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="reversed_vault_transactions", verbose_name="المسئول عن العكس")
    reversal_transaction = models.OneToOneField('self', on_delete=models.SET_NULL, null=True, blank=True, related_name="original_transaction", verbose_name="حركة العكس المرتبطة")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الحركة")

    class Meta:
        verbose_name = "حركة خزينة"
        verbose_name_plural = "حركات الخزن والنقدية"
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['vault', '-created_at'], name='vtx_vault_created_idx'),
            models.Index(fields=['vault', 'is_reversed', 'transaction_type'], name='vtx_vault_rev_type_idx'),
            models.Index(fields=['reference_type', 'reference_id'], name='vtx_ref_type_id_idx'),
        ]

    def __str__(self):
        return f"{self.vault.name} - {self.get_transaction_type_display()} {self.amount:,.2f} ج.م"

