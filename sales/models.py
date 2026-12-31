from decimal import Decimal
from django.db import models
from django.conf import settings
from django.utils import timezone
from contacts.models import Contact, ContactAddress
from catalog.models import Product
from inventory.models import Warehouse, InventoryMemo
from treasury.models import Vault


class CustomerAccount(models.Model):
    customer = models.OneToOneField(Contact, on_delete=models.PROTECT, related_name="customer_account", verbose_name="العميل")
    credit_limit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="حد الائتمان (ج.م)")
    credit_period_days = models.PositiveIntegerField(default=30, verbose_name="فترة الائتمان (أيام)")
    current_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الرصيد المدين المستحق (ج.م)")
    last_transaction_date = models.DateField(null=True, blank=True, verbose_name="تاريخ آخر معاملة")
    overdue_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="المديونية المتأخرة (ج.م)")
    due_this_month_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="واجب السداد الشهر الحالي (ج.م)")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "حساب عميل"
        verbose_name_plural = "حسابات العملاء"
        ordering = ['-current_balance']

    def __str__(self):
        return f"{self.customer.name} (مديونية: {self.current_balance:,.2f} ج.م)"

    @classmethod
    def get_or_create_for_customer(cls, customer):
        obj, _ = cls.objects.get_or_create(customer=customer, defaults={
            'credit_limit': customer.credit_limit,
            'credit_period_days': customer.credit_period_days,
        })
        return obj


class CustomerTransaction(models.Model):
    TX_TYPES = [
        ('debit', 'مدين / Debit (فاتورة مبيعات)'),
        ('credit', 'دائن / Credit (تحصيل نقدية أو مردودات)'),
    ]

    REASONS = [
        ('sales', 'فاتورة بيع'),
        ('collection', 'تحصيل نقدية'),
        ('sales_return', 'مرتجع مبيعات'),
        ('settlement', 'تسوية حساب'),
        ('adjustment', 'تسوية / تصفير رصيد'),
        ('opening', 'رصيد افتتاحي'),
    ]

    serial = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم الحركة")
    account = models.ForeignKey(CustomerAccount, on_delete=models.PROTECT, related_name="transactions", verbose_name="حساب العميل")
    sales_order = models.ForeignKey('SalesOrder', on_delete=models.SET_NULL, null=True, blank=True, related_name="customer_transactions", verbose_name="أمر البيع المرتبط")
    sales_return_order = models.ForeignKey('SalesReturnOrder', on_delete=models.SET_NULL, null=True, blank=True, related_name="customer_transactions", verbose_name="مرتجع المبيعات المرتبط")
    transaction_type = models.CharField(max_length=10, choices=TX_TYPES, verbose_name="نوع القيد")
    reason = models.CharField(max_length=30, choices=REASONS, default='sales')
    transaction_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ القيد")
    due_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الاستحقاق")
    
    debit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="مدين (ج.م)")
    credit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="دائن (ج.م)")
    running_balance = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الرصيد بعد الحركة (ج.م)")
    
    description = models.CharField(max_length=255, verbose_name="التوصيف")
    is_reversed = models.BooleanField(default=False, verbose_name="حركة معكوسة")
    reversal_transaction = models.OneToOneField('self', on_delete=models.SET_NULL, null=True, blank=True, related_name="original_transaction", verbose_name="حركة العكس المرتبطة")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "حركة حساب عميل"
        verbose_name_plural = "عمليات وحركات العملاء"
        ordering = ['-serial']
        indexes = [
            models.Index(fields=['account', 'is_reversed', 'transaction_date'], name='custtx_acc_rev_dt_idx'),
        ]

    def save(self, *args, **kwargs):
        if not self.serial:
            from master_data.sequence_service import DocumentSequenceService
            self.serial = DocumentSequenceService.next_serial(
                'customer_transaction',
                default_start=20001,
                description='تسلسل حركات حسابات العملاء',
                existing_max_fn=lambda: CustomerTransaction.objects.aggregate(models.Max('serial'))['serial__max'],
            )
        super().save(*args, **kwargs)

    @property
    def reason_display_ar(self):
        mapping = {
            'sales': 'فاتورة بيع',
            'collection': 'تحصيل نقدية',
            'sales_return': 'مرتجع مبيعات',
            'settlement': 'تسوية حساب',
            'adjustment': 'تسوية / تصفير رصيد',
            'opening': 'رصيد افتتاحي',
        }
        return mapping.get(self.reason, self.get_reason_display())


class SalesOrder(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending / قيد المراجعة'),
        ('manager_approval', 'Manager Approval / معتمد من الإدارة'),
        ('rejected', 'Rejected / مرفوض'),
        ('preparing', 'Preparing / جاري التجهيز بالمخزن'),
        ('delivered', 'Delivered / تم التسليم'),
        ('invoiced', 'Invoiced / تمت الفوترة'),
        ('cancelled', 'Cancelled / ملغي'),
    ]

    PAYMENT_STATUS_CHOICES = [
        ('credit', 'آجل'),
        ('partial', 'جزئي'),
        ('paid', 'مدفوع بالكامل'),
        ('returned', 'مرتجع'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم المسلسل")
    order_number = models.CharField(max_length=50, unique=True, verbose_name="رقم أمر البيع")
    invoice_number = models.CharField(max_length=50, unique=True, null=True, blank=True, db_index=True, verbose_name="رقم الفاتورة الضريبية")
    invoice_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الفاتورة")
    customer = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="sales_orders", verbose_name="العميل")
    delivery_address = models.ForeignKey(ContactAddress, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="عنوان التوصيل")
    source_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="sales_orders", verbose_name="مخزن الصرف")
    
    order_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ الطلب")
    delivery_date = models.DateField(null=True, blank=True, verbose_name="تاريخ التسليم")
    due_date = models.DateField(null=True, blank=True, db_index=True, verbose_name="تاريخ الاستحقاق")
    
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default='credit', db_index=True, verbose_name="حالة السداد التجارية")
    memo = models.OneToOneField(InventoryMemo, on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_order", verbose_name="إذن صرف المخزن")
    
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الأصناف قبل الخصم (ج.م)")
    items_discount_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي خصومات الأصناف (ج.م)")
    custom_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), verbose_name="خصم إضافي %")
    custom_discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="خصم إضافي (ج.م)")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الضريبة (ج.م)")
    shipping_fees = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="مصاريف الشحن / التوصيل (ج.م)")
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي القيمة (ج.م)")
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    rejection_reason = models.TextField(blank=True, default='', verbose_name="سبب الرفض")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_sales_orders", verbose_name="معتمد بواسطة")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    stock_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم ترحيل المخزون")
    stock_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ ترحيل المخزون")
    financial_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم الترحيل المالي")
    financial_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل المالي")
    posting_policy_snapshot = models.JSONField(default=dict, blank=True, verbose_name="سياسة الترحيل عند التقديم")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_sales_orders", verbose_name="المندوب / المنشئ")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "أمر بيع"
        verbose_name_plural = "أوامر البيع"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['-order_date', '-id'], name='so_date_id_idx'),
        ]

    @property
    def status_display_ar(self):
        mapping = {
            'pending': 'قيد المراجعة والاعتماد',
            'manager_approval': 'معتمد من الإدارة',
            'rejected': 'مرفوض',
            'preparing': 'جاري التجهيز بالمخزن',
            'delivered': 'تم التسليم',
            'invoiced': 'تمت الفوترة',
            'cancelled': 'ملغي',
        }
        return mapping.get(self.status, self.get_status_display())

    @property
    def status_badge_class(self):
        mapping = {
            'pending': 'bg-amber-100 text-amber-800 border-amber-300',
            'manager_approval': 'bg-teal-100 text-teal-800 border-teal-300',
            'rejected': 'bg-rose-100 text-rose-800 border-rose-300',
            'preparing': 'bg-sky-100 text-sky-800 border-sky-300',
            'delivered': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'invoiced': 'bg-purple-100 text-purple-800 border-purple-300',
            'cancelled': 'bg-slate-100 text-slate-800 border-slate-300',
        }
        return mapping.get(self.status, 'bg-gray-100 text-gray-800 border-gray-300')

    @property
    def payment_status_display_ar(self):
        mapping = {
            'credit': 'آجل',
            'partial': 'جزئي',
            'paid': 'مدفوع بالكامل',
            'returned': 'مرتجع',
        }
        return mapping.get(self.payment_status, self.get_payment_status_display())

    @property
    def payment_status_badge_class(self):
        mapping = {
            'credit': 'bg-slate-100 text-slate-700 border-slate-300',
            'partial': 'bg-amber-100 text-amber-800 border-amber-300',
            'paid': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'returned': 'bg-rose-100 text-rose-800 border-rose-300',
        }
        return mapping.get(self.payment_status, 'bg-slate-100 text-slate-700 border-slate-300')

    @staticmethod
    def eligible_return_q():
        """Q filter for SalesReturnOrders that financially reduce a SalesOrder's remaining balance."""
        from django.db.models import Q
        return Q(status__in=['settled', 'delivered', 'approved']) | Q(status='pending', financial_posted=True)

    @classmethod
    def hydrate_payment_totals(cls, orders):
        """
        Efficiently attach `_annotated_total_paid`, `_annotated_total_returned`, and
        `_annotated_remaining` onto a small bounded list of SalesOrder instances (e.g. one page)
        using 2 tiny grouped IN-queries instead of per-row correlated subqueries.
        """
        orders_list = list(orders)
        if not orders_list:
            return orders_list
        from django.db.models import Sum
        order_ids = [o.id for o in orders_list]
        paid_map = dict(
            Collection.objects.filter(sales_order_id__in=order_ids, is_reversed=False)
            .values('sales_order_id')
            .annotate(total=Sum('amount'))
            .values_list('sales_order_id', 'total')
        )
        ret_map = dict(
            SalesReturnOrder.objects.filter(
                cls.eligible_return_q(),
                sales_order_id__in=order_ids,
            )
            .values('sales_order_id')
            .annotate(total=Sum('grand_total'))
            .values_list('sales_order_id', 'total')
        )
        zero = Decimal('0.00')
        for o in orders_list:
            paid = paid_map.get(o.id) or zero
            ret = ret_map.get(o.id) or zero
            o._annotated_total_paid = paid
            o._annotated_total_returned = ret
            if o.status in ('cancelled', 'rejected'):
                o._annotated_remaining = zero
            else:
                o._annotated_remaining = max(zero, (o.grand_total or zero) - paid - ret)
        return orders_list

    @classmethod
    def compute_list_stats(cls, base_qs):
        """
        Compute list KPI totals (`total_orders`, `total_value`, `total_collected`,
        `total_returned`, `total_remaining`) with 100% mathematical parity with
        `with_payment_totals().aggregate(...)`, using set-based grouped queries instead of
        4 correlated subqueries per row.
        """
        from django.db.models import Count, Q, Sum, Value, DecimalField
        from django.db.models.functions import Coalesce
        zero = Decimal('0.00')
        clean_qs = base_qs.order_by()
        base_agg = clean_qs.aggregate(
            total_orders=Count('id'),
            total_value=Coalesce(Sum('grand_total'), Value(zero, output_field=DecimalField(max_digits=14, decimal_places=2))),
            active_positive_value=Coalesce(
                Sum('grand_total', filter=~Q(status__in=['cancelled', 'rejected']) & Q(grand_total__gt=zero)),
                Value(zero, output_field=DecimalField(max_digits=14, decimal_places=2)),
            ),
        )
        total_orders = base_agg['total_orders'] or 0
        total_value = base_agg['total_value'] or zero
        active_pos_val = base_agg['active_positive_value'] or zero
        if total_orders == 0:
            return {
                'total_orders': 0,
                'total_value': zero,
                'total_collected': zero,
                'total_returned': zero,
                'total_remaining': zero,
                'invoiced_value': zero,
                'pending_count': 0,
            }

        order_ids_subq = clean_qs.values('id')
        paid_by_order = dict(
            Collection.objects.filter(sales_order_id__in=order_ids_subq, is_reversed=False)
            .values('sales_order_id')
            .annotate(total=Sum('amount'))
            .values_list('sales_order_id', 'total')
        )
        ret_by_order = dict(
            SalesReturnOrder.objects.filter(
                cls.eligible_return_q(),
                sales_order_id__in=order_ids_subq,
            )
            .values('sales_order_id')
            .annotate(total=Sum('grand_total'))
            .values_list('sales_order_id', 'total')
        )

        total_collected = sum((v or zero for v in paid_by_order.values()), zero)
        total_returned = sum((v or zero for v in ret_by_order.values()), zero)

        touched_ids = set(paid_by_order.keys()) | set(ret_by_order.keys())
        total_remaining = active_pos_val
        if touched_ids:
            touched_rows = cls.objects.filter(id__in=touched_ids).values_list('id', 'status', 'grand_total')
            for oid, status_val, gt in touched_rows:
                if status_val in ('cancelled', 'rejected'):
                    continue
                gt_dec = gt or zero
                if gt_dec > zero:
                    total_remaining -= gt_dec
                paid = paid_by_order.get(oid) or zero
                ret = ret_by_order.get(oid) or zero
                total_remaining += max(zero, gt_dec - paid - ret)

        return {
            'total_orders': total_orders,
            'total_value': total_value,
            'total_collected': total_collected,
            'total_returned': total_returned,
            'total_remaining': total_remaining,
            'invoiced_value': total_value,
            'pending_count': 0,
        }

    @classmethod
    def with_payment_totals(cls, queryset=None):
        """
        Annotate SalesOrders with SQL payment, eligible-return, and remaining totals using independent Subqueries
        (avoiding SQL Cartesian join multiplication when an order has multiple collections AND multiple returns).
        """
        from django.db.models import Case, DecimalField, ExpressionWrapper, F, OuterRef, Subquery, Sum, Value, When
        from django.db.models.functions import Coalesce, Greatest
        qs = queryset if queryset is not None else cls.objects.all()

        paid_subq = (
            Collection.objects.filter(sales_order=OuterRef('pk'), is_reversed=False)
            .values('sales_order')
            .annotate(total=Sum('amount'))
            .values('total')[:1]
        )
        returned_subq = (
            SalesReturnOrder.objects.filter(
                cls.eligible_return_q(),
                sales_order=OuterRef('pk'),
            )
            .values('sales_order')
            .annotate(total=Sum('grand_total'))
            .values('total')[:1]
        )
        qs = qs.annotate(
            _annotated_total_paid=Coalesce(
                Subquery(paid_subq, output_field=DecimalField(max_digits=14, decimal_places=2)),
                Value(Decimal('0.00')),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
            _annotated_total_returned=Coalesce(
                Subquery(returned_subq, output_field=DecimalField(max_digits=14, decimal_places=2)),
                Value(Decimal('0.00')),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            ),
        )
        return qs.annotate(
            _annotated_remaining=Case(
                When(status__in=['cancelled', 'rejected'], then=Value(Decimal('0.00'))),
                default=Greatest(
                    Value(Decimal('0.00')),
                    ExpressionWrapper(
                        F('grand_total') - F('_annotated_total_paid') - F('_annotated_total_returned'),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    ),
                ),
                output_field=DecimalField(max_digits=14, decimal_places=2),
            )
        )

    @property
    def total_paid(self):
        """Total active (non-reversed) payments collected and linked to this sales order."""
        annotated = getattr(self, '_annotated_total_paid', None)
        if annotated is not None:
            return annotated
        if hasattr(self, '_prefetched_objects_cache') and 'collections' in self._prefetched_objects_cache:
            return sum((c.amount for c in self.collections.all() if not c.is_reversed), Decimal('0.00'))
        res = self.collections.filter(is_reversed=False).aggregate(total=models.Sum('amount'))['total']
        return res or Decimal('0.00')

    @property
    def total_returned(self):
        """Total value of approved/delivered/settled or financially-posted sales returns linked to this order."""
        annotated = getattr(self, '_annotated_total_returned', None)
        if annotated is not None:
            return annotated
        res = self.return_orders.filter(self.eligible_return_q()).aggregate(
            total=models.Sum('grand_total')
        )['total']
        return res or Decimal('0.00')

    @property
    def outstanding_balance(self):
        """Authoritative remaining balance: max(0, grand_total - active_collections - eligible_returns). Never overridden by manual payment_status."""
        annotated = getattr(self, '_annotated_remaining', None)
        if annotated is not None:
            return annotated
        if self.status in ('cancelled', 'rejected'):
            return Decimal('0.00')
        return max(Decimal('0.00'), (self.grand_total or Decimal('0.00')) - self.total_paid - self.total_returned)

    @property
    def derived_payment_status(self):
        """Derived financial settlement state: cancelled | settled | partial | unpaid."""
        if self.status in ('cancelled', 'rejected'):
            return 'cancelled'
        rem = self.outstanding_balance
        if rem <= Decimal('0.00'):
            return 'settled'
        if self.total_paid > Decimal('0.00'):
            return 'partial'
        return 'unpaid'

    @property
    def has_linked_payments(self):
        return self.total_paid > Decimal('0.00') or self.total_returned > Decimal('0.00')

    @property
    def is_paid(self):
        return self.grand_total > Decimal('0.00') and self.outstanding_balance <= Decimal('0.00')

    @property
    def is_overdue(self):
        if not self.due_date:
            return False
        return self.due_date < timezone.localdate() and self.outstanding_balance > Decimal('0.00')

    def recalculate_totals(self, prefer_amount=False):
        """Calculates accurate financial breakdown from line items and discounts matching Purchases.

        When ``prefer_amount=True``, ``self.custom_discount_amount`` is treated as authoritative
        (clamped to ``[0, after_items_disc]``) and ``self.custom_discount_percentage`` is derived
        from it so exact money discounts (e.g. 100.00 off 300.00) never suffer 0.01 rounding drift.
        """
        items = self.items.all()
        raw_subtotal = sum((item.subtotal for item in items), Decimal('0.00'))
        items_disc = sum((item.discount_amount for item in items), Decimal('0.00'))
        items_tax = sum((item.tax_amount for item in items), Decimal('0.00'))

        self.subtotal = raw_subtotal
        self.items_discount_total = items_disc

        after_items_disc = max(Decimal('0.00'), raw_subtotal - items_disc)

        custom_disc_pct = Decimal(str(self.custom_discount_percentage or '0'))
        custom_disc_amt = Decimal(str(self.custom_discount_amount or '0'))
        shipping = Decimal(str(self.shipping_fees or '0'))

        if prefer_amount:
            custom_disc_amt = min(after_items_disc, max(Decimal('0.00'), custom_disc_amt)).quantize(Decimal('0.01'))
            if after_items_disc > Decimal('0.00') and custom_disc_amt > Decimal('0.00'):
                custom_disc_pct = min(
                    Decimal('100.00'),
                    ((custom_disc_amt / after_items_disc) * Decimal('100.0')).quantize(Decimal('0.01')),
                )
            else:
                custom_disc_pct = Decimal('0.00')
        elif custom_disc_pct > Decimal('0.00'):
            custom_disc_amt = (after_items_disc * (custom_disc_pct / Decimal('100.0'))).quantize(Decimal('0.01'))
        else:
            custom_disc_amt = min(after_items_disc, max(Decimal('0.00'), custom_disc_amt)).quantize(Decimal('0.01'))

        self.custom_discount_percentage = custom_disc_pct
        self.custom_discount_amount = custom_disc_amt
        after_all_disc = max(Decimal('0.00'), after_items_disc - custom_disc_amt)
        self.tax_amount = items_tax
        self.grand_total = after_all_disc + self.tax_amount + shipping
        self.save(update_fields=[
            'subtotal', 'items_discount_total',
            'custom_discount_percentage', 'custom_discount_amount',
            'tax_amount', 'shipping_fees', 'grand_total',
        ])

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            serial_val, order_code = DocumentSequenceService.next_serial_and_code(
                'sales_order',
                default_prefix='SO-',
                default_start=501,
                description='تسلسل أوامر البيع',
                existing_max_fn=lambda: SalesOrder.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
            self.serial_num = serial_val
            if not self.order_number:
                self.order_number = order_code
        super().save(*args, **kwargs)


class SalesOrderItem(models.Model):
    order = models.ForeignKey(SalesOrder, on_delete=models.CASCADE, related_name="items", verbose_name="أمر البيع")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, verbose_name="المنتج")
    quantity = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="الكمية")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="سعر البيع للوحدة")
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), verbose_name="خصم الصنف %")
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة خصم الصنف")
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), verbose_name="الضريبة %")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة الضريبة")
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="المجموع قبل الخصم")

    class Meta:
        verbose_name = "بند أمر بيع"
        verbose_name_plural = "بنود أمر البيع"

    def save(self, *args, **kwargs):
        self.subtotal = (Decimal(str(self.quantity)) * Decimal(str(self.unit_price))).quantize(Decimal('0.01'))
        disc_pct = Decimal(str(self.discount_percentage or '0'))
        disc_amt = Decimal(str(self.discount_amount or '0'))
        tax_pct = Decimal(str(self.tax_percentage or '0'))

        if disc_pct > 0:
            disc_amt = (self.subtotal * (disc_pct / Decimal('100.0'))).quantize(Decimal('0.01'))
        else:
            disc_amt = Decimal('0.00') if disc_amt == Decimal('0.00') else disc_amt

        self.discount_amount = disc_amt
        after_disc = max(Decimal('0.00'), self.subtotal - disc_amt)

        if tax_pct > 0:
            self.tax_amount = (after_disc * (tax_pct / Decimal('100.0'))).quantize(Decimal('0.01'))
        else:
            self.tax_amount = Decimal('0.00')

        super().save(*args, **kwargs)

    @property
    def subtotal_after_discount(self):
        return max(Decimal('0.00'), self.subtotal - self.discount_amount)

    @property
    def net_total(self):
        return self.subtotal_after_discount + self.tax_amount


class Collection(models.Model):
    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم التحصيل")
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name="collections", verbose_name="أمر البيع المرتبط")
    customer = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="collections", verbose_name="العميل")
    vault = models.ForeignKey(Vault, on_delete=models.PROTECT, related_name="collections", verbose_name="الخزنة المودع بها")
    amount = models.DecimalField(max_digits=14, decimal_places=2, verbose_name="المبلغ المحصل (ج.م)")
    collection_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ التحصيل")
    due_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الاستحقاق")
    payment_method = models.CharField(max_length=20, default='cash', choices=[('cash', 'نقدي'), ('cheque', 'شيك'), ('bank_transfer', 'تحويل بنكي')])
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    is_reversed = models.BooleanField(default=False, db_index=True, verbose_name="تم عكسه / إلغاؤه")
    reversed_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ العكس")
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="reversed_collections", verbose_name="المسئول عن العكس"
    )
    reversal_reason = models.TextField(blank=True, default='', verbose_name="سبب العكس")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="المحصل")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="updated_collections", verbose_name="آخر تعديل بواسطة"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "سند تحصيل"
        verbose_name_plural = "التحصيلات"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['sales_order', 'is_reversed'], name='coll_so_rev_idx'),
            models.Index(fields=['customer', 'is_reversed', 'collection_date'], name='coll_cust_rev_dt_idx'),
            models.Index(fields=['vault', 'is_reversed', 'collection_date'], name='coll_vault_rev_dt_idx'),
        ]

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            self.serial_num = DocumentSequenceService.next_serial(
                'collection',
                default_start=3001,
                description='تسلسل سندات التحصيل',
                existing_max_fn=lambda: Collection.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
        super().save(*args, **kwargs)


class SalesReturnOrder(models.Model):
    STATUS_CHOICES = [
        ('pending', 'قيد الانتظار والمراجعة'),
        ('approved', 'معتمد من الإدارة'),
        ('delivered', 'مستلم بالمخزن'),
        ('settled', 'مرحل بالحسابات'),
        ('rejected', 'مرفوض'),
        ('cancelled', 'ملغي'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم المسلسل")
    order_number = models.CharField(max_length=50, unique=True, verbose_name="رقم إشعار المرتجع")
    credit_note_number = models.CharField(max_length=50, unique=True, null=True, blank=True, db_index=True, verbose_name="رقم الإشعار الدائن")
    credit_note_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الإشعار الدائن")
    sales_order = models.ForeignKey(SalesOrder, on_delete=models.PROTECT, null=True, blank=True, related_name="return_orders", verbose_name="أمر البيع الأصلي")
    customer = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="sales_return_orders", verbose_name="العميل")
    target_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, null=True, blank=True, related_name="sales_return_orders", verbose_name="مخزن الاستلام")
    order_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ المرتجع")
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="الحالة")
    
    memo = models.OneToOneField(InventoryMemo, on_delete=models.SET_NULL, null=True, blank=True, related_name="sales_return_order", verbose_name="إذن إضافة المخزن")
    stocked_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ استلام البضاعة في المخزن")
    settled_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل للحسابات (إشعار الدائن)")
    stock_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم ترحيل المخزون")
    stock_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ ترحيل المخزون")
    financial_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم الترحيل المالي")
    financial_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل المالي")
    posting_policy_snapshot = models.JSONField(default=dict, blank=True, verbose_name="سياسة الترحيل عند التقديم")

    items_count = models.PositiveIntegerField(default=0, verbose_name="عدد الأصناف")
    items_quantity = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الكميات المرتجعة")
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="المجموع قبل الخصم والضريبة (ج.م)")
    discount_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الخصم (ج.م)")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الضريبة (ج.م)")
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي القيمة النهائية (ج.م)")
    
    notes = models.TextField(blank=True, verbose_name="ملاحظات وأسباب الإرجاع")
    rejection_reason = models.TextField(blank=True, default="", verbose_name="سبب الرفض")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_sales_returns", verbose_name="المعتمد")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_sales_returns", verbose_name="المنشئ")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="updated_sales_returns", verbose_name="آخر تعديل بواسطة")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "مرتجع مبيعات"
        verbose_name_plural = "مرتجعات المبيعات"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['sales_order', 'status'], name='sret_so_status_idx'),
        ]

    def __str__(self):
        return f"{self.order_number} ({self.customer.name})"

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            serial_val, order_code = DocumentSequenceService.next_serial_and_code(
                'sales_return',
                default_prefix='SRET-',
                default_start=101,
                description='تسلسل مرتجعات المبيعات',
                existing_max_fn=lambda: SalesReturnOrder.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
            self.serial_num = serial_val
            if not self.order_number:
                self.order_number = order_code
        super().save(*args, **kwargs)

    def recalculate_totals(self):
        items = list(self.items.all())
        self.items_count = len(items)
        self.items_quantity = sum((item.quantity for item in items), Decimal('0.00'))
        self.subtotal = sum((item.subtotal for item in items), Decimal('0.00'))
        items_disc = sum((item.discount_amount for item in items), Decimal('0.00'))
        items_tax = sum((item.tax_amount for item in items), Decimal('0.00'))

        after_items_disc = max(Decimal('0.00'), self.subtotal - items_disc)
        prorated_custom_disc = Decimal('0.00')
        if self.sales_order_id and self.sales_order:
            so = self.sales_order
            so_custom_pct = Decimal(str(so.custom_discount_percentage or '0'))
            so_custom_amt = Decimal(str(so.custom_discount_amount or '0'))
            so_after_items = max(
                Decimal('0.00'),
                (so.subtotal or Decimal('0.00')) - (so.items_discount_total or Decimal('0.00')),
            )
            if so_custom_amt > Decimal('0.00') and so_after_items > Decimal('0.00'):
                prorated_custom_disc = min(
                    after_items_disc,
                    (after_items_disc * so_custom_amt / so_after_items).quantize(Decimal('0.01')),
                )
            elif so_custom_pct > Decimal('0.00'):
                prorated_custom_disc = (after_items_disc * (so_custom_pct / Decimal('100.0'))).quantize(Decimal('0.01'))

        self.discount_total = items_disc + prorated_custom_disc
        after_all_disc = max(Decimal('0.00'), after_items_disc - prorated_custom_disc)
        self.tax_amount = items_tax
        self.grand_total = after_all_disc + self.tax_amount
        self.save(update_fields=['items_count', 'items_quantity', 'subtotal', 'discount_total', 'tax_amount', 'grand_total'])

    @property
    def effective_items_quantity(self):
        """Authoritative returned piece count with live fallback when cached items_quantity is 0."""
        if self.items_quantity and self.items_quantity > Decimal('0.00'):
            return self.items_quantity
        if hasattr(self, '_prefetched_objects_cache') and 'items' in self._prefetched_objects_cache:
            return sum((it.quantity for it in self.items.all()), Decimal('0.00'))
        return self.items.aggregate(q=models.Sum('quantity'))['q'] or Decimal('0.00')

    @property
    def status_display_ar(self):
        mapping = {
            'pending': 'قيد المراجعة والاعتماد',
            'approved': 'معتمد من الإدارة',
            'delivered': 'مستلم بالمخزن',
            'settled': 'تم الترحيل للحسابات',
            'rejected': 'مرفوض',
            'cancelled': 'ملغي',
        }
        return mapping.get(self.status, self.get_status_display())

    @property
    def status_badge_class(self):
        mapping = {
            'pending': 'bg-amber-100 text-amber-800 border-amber-300',
            'approved': 'bg-teal-100 text-teal-800 border-teal-300',
            'delivered': 'bg-sky-100 text-sky-800 border-sky-300',
            'settled': 'bg-emerald-100 text-emerald-800 border-emerald-300',
            'rejected': 'bg-rose-100 text-rose-800 border-rose-300',
            'cancelled': 'bg-slate-100 text-slate-800 border-slate-300',
        }
        return mapping.get(self.status, 'bg-gray-100 text-gray-800 border-gray-300')


class SalesReturnOrderItem(models.Model):
    CONDITION_CHOICES = [
        ('resalable', 'سليم وقابل للبيع'),
        ('damaged', 'تالف / معيب (لا يضاف للمخزون الصالح)'),
    ]

    order = models.ForeignKey(SalesReturnOrder, on_delete=models.CASCADE, related_name="items", verbose_name="مرتجع المبيعات")
    original_item = models.ForeignKey(SalesOrderItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="return_items", verbose_name="بند أمر البيع الأصلي")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, verbose_name="المنتج")
    condition = models.CharField(max_length=20, choices=CONDITION_CHOICES, default='resalable', verbose_name="حالة الصنف")
    
    quantity = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="الكمية المرتجعة")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="سعر البيع للوحدة")
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), verbose_name="خصم %")
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة الخصم")
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), verbose_name="الضريبة %")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة الضريبة")
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="المجموع قبل الخصم")
    total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="الصافي الإجمالي")
    
    batch_number = models.CharField(max_length=100, blank=True, verbose_name="رقم التشغيل")
    expiry_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الصلاحية")

    class Meta:
        verbose_name = "بند مرتجع مبيعات"
        verbose_name_plural = "بنود مرتجع المبيعات"

    def save(self, *args, **kwargs):
        qty = Decimal(str(self.quantity or '0'))
        price = Decimal(str(self.unit_price or '0'))
        self.subtotal = (qty * price).quantize(Decimal('0.01'))
        
        disc_pct = Decimal(str(self.discount_percentage or '0'))
        disc_amt = Decimal(str(self.discount_amount or '0'))
        if disc_pct > 0:
            disc_amt = (self.subtotal * (disc_pct / Decimal('100.0'))).quantize(Decimal('0.01'))
        else:
            disc_amt = Decimal('0.00') if disc_amt == Decimal('0.00') else disc_amt
        self.discount_amount = disc_amt

        after_disc = max(Decimal('0.00'), self.subtotal - disc_amt)
        tax_pct = Decimal(str(self.tax_percentage or '0'))
        if tax_pct > 0:
            self.tax_amount = (after_disc * (tax_pct / Decimal('100.0'))).quantize(Decimal('0.01'))
        else:
            self.tax_amount = Decimal('0.00')

        self.total = after_disc + self.tax_amount
        super().save(*args, **kwargs)

