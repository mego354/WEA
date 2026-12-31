from decimal import Decimal
from django.db import models
from django.conf import settings
from django.utils import timezone
from contacts.models import Contact, ContactAddress
from catalog.models import Product
from inventory.models import Warehouse, InventoryMemo


class PurchaseOrder(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending / قيد الانتظار'),
        ('approved', 'Approved / معتمد'),
        ('picked', 'Picked / دخل المخزن'),
        ('settled', 'Settled / تم الترحيل للحسابات'),
        ('rejected', 'Rejected / مرفوض'),
        ('split', 'Split / مقسم'),
        ('cancelled', 'Cancelled / ملغي'),
    ]

    PAYMENT_STATUS_CHOICES = [
        ('credit', 'آجل (Credit)'),
        ('cash', 'نقدي (Cash)'),
        ('partial', 'سداد جزئي (Partial)'),
        ('paid', 'مسدد بالكامل (Paid)'),
        ('overdue', 'متأخر (Overdue)'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم المسلسل")
    order_number = models.CharField(max_length=50, unique=True, verbose_name="رقم الأمر")
    
    supplier = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="purchase_orders", verbose_name="المورد")
    delivery_address = models.ForeignKey(ContactAddress, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="عنوان التوصيل / الاستلام")
    target_warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="purchase_orders", verbose_name="مخزن الاستلام")
    
    order_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ الطلب")
    expected_delivery_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الاستلام المتوقع")
    due_date = models.DateField(null=True, blank=True, db_index=True, verbose_name="تاريخ الاستحقاق")
    
    delivery_agent = models.CharField(max_length=150, blank=True, verbose_name="مسئول التوصيل")
    delivery_time = models.CharField(max_length=100, blank=True, verbose_name="وقت التوصيل")

    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='settled', db_index=True, verbose_name="حالة الطلب")
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default='credit', db_index=True, verbose_name="حالة السداد التجارية")
    is_hold = models.BooleanField(default=False, verbose_name="معلق مؤقتاً (Hold)")
    is_canceled = models.BooleanField(default=False, verbose_name="ملغي")
    is_split = models.BooleanField(default=False, verbose_name="مقسم")
    parent_order = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name="split_orders", verbose_name="الطلب الأصلي المنفصل عنه")
    
    # Inventory & Accounting Linkage
    memo = models.OneToOneField(InventoryMemo, on_delete=models.SET_NULL, null=True, blank=True, related_name="purchase_order", verbose_name="إذن إضافة المخزن")

    stocked_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ استلام البضاعة في المخزن")
    invoiced_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل للحسابات (الفوترة)")
    
    # Financial Totals & Calculations
    items_count = models.PositiveIntegerField(default=0, verbose_name="عدد الأصناف")
    items_quantity = models.DecimalField(max_digits=12, decimal_places=2, default=0.00, verbose_name="إجمالي الكميات")
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="إجمالي الأصناف قبل الخصم (ج.م)")
    items_discount_total = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="إجمالي خصومات الأصناف (ج.م)")
    custom_discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, verbose_name="خصم إضافي %")
    custom_discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="خصم إضافي (ج.م)")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="إجمالي الضريبة (ج.م)")
    shipping_fees = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="مصاريف الشحن / التوصيل (ج.م)")
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="المبلغ الإجمالي النهائي (ج.م)")

    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_purchase_orders", verbose_name="المنشئ")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="updated_purchase_orders", verbose_name="آخر تعديل بواسطة")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_purchase_orders", verbose_name="المعتمد")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    rejection_reason = models.TextField(blank=True, default="", verbose_name="سبب الرفض")
    stock_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم ترحيل المخزون")
    stock_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ ترحيل المخزون")
    financial_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم الترحيل المالي")
    financial_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل المالي")
    posting_policy_snapshot = models.JSONField(default=dict, blank=True, verbose_name="سياسة الترحيل عند التقديم")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "أمر مشتريات"
        verbose_name_plural = "أوامر المشتريات"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['-order_date', '-id'], name='po_date_id_idx'),
        ]

    def __str__(self):
        return f"{self.order_number} - {self.supplier.name}"

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            serial_val, order_code = DocumentSequenceService.next_serial_and_code(
                'purchase_order',
                default_prefix='#',
                default_start=1,
                description='تسلسل أوامر الشراء',
                existing_max_fn=lambda: PurchaseOrder.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
            self.serial_num = serial_val
            if not self.order_number:
                self.order_number = order_code
        super().save(*args, **kwargs)

    def recalculate_totals(self, prefer_amount=False):
        """Calculates accurate financial breakdown from line items and discounts.

        When ``prefer_amount=True``, ``self.custom_discount_amount`` is treated as authoritative
        (clamped to ``[0, after_items_disc]``) and ``self.custom_discount_percentage`` is derived
        from it so exact money discounts never suffer 0.01 rounding drift.
        """
        items = self.items.all()
        self.items_count = items.count()
        self.items_quantity = sum((item.quantity for item in items), Decimal('0.00'))

        raw_subtotal = sum((item.subtotal for item in items), Decimal('0.00'))
        items_disc = sum((item.discount_amount for item in items), Decimal('0.00'))
        items_tax = sum((item.tax_amount for item in items), Decimal('0.00'))

        self.subtotal = raw_subtotal
        self.items_discount_total = items_disc

        # After line item discounts
        after_items_disc = max(Decimal('0.00'), raw_subtotal - items_disc)

        custom_disc_pct = Decimal(str(self.custom_discount_percentage or '0'))
        custom_disc_amt = Decimal(str(self.custom_discount_amount or '0'))
        shipping = Decimal(str(self.shipping_fees or '0'))

        # Order-level custom discount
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
            'items_count', 'items_quantity', 'subtotal', 'items_discount_total',
            'custom_discount_percentage', 'custom_discount_amount',
            'tax_amount', 'shipping_fees', 'grand_total',
        ])

    @property
    def effective_items_quantity(self):
        """Authoritative piece count with live fallback when cached items_quantity is 0."""
        if self.items_quantity and self.items_quantity > Decimal('0.00'):
            return self.items_quantity
        if hasattr(self, '_prefetched_objects_cache') and 'items' in self._prefetched_objects_cache:
            return sum((it.quantity for it in self.items.all()), Decimal('0.00'))
        return self.items.aggregate(q=models.Sum('quantity'))['q'] or Decimal('0.00')

    @property
    def status_label_en(self):
        labels = {
            'pending': 'Pending',
            'approved': 'Approved',
            'picked': 'Picked',
            'settled': 'Settled',
            'rejected': 'Rejected',
            'split': 'Split',
            'cancelled': 'Cancelled'
        }
        return labels.get(self.status, self.status.capitalize())

    @property
    def status_label_ar(self):
        labels = {
            'pending': 'قيد الانتظار',
            'approved': 'معتمد',
            'picked': 'دخل المخزن',
            'settled': 'تم الترحيل للحسابات',
            'rejected': 'مرفوض',
            'split': 'مقسم',
            'cancelled': 'ملغي'
        }
        return labels.get(self.status, self.status)

    @property
    def status_badge_class(self):
        mapping = {
            'settled': 'bg-emerald-50 text-emerald-700 border border-emerald-200',
            'picked': 'bg-blue-50 text-blue-700 border border-blue-200',
            'approved': 'bg-green-50 text-green-700 border border-green-200',
            'pending': 'bg-amber-50 text-amber-700 border border-amber-200',
            'rejected': 'bg-red-50 text-red-700 border border-red-200',
            'cancelled': 'bg-slate-100 text-slate-700 border border-slate-300',
            'split': 'bg-purple-50 text-purple-700 border border-purple-200',
        }
        return mapping.get(self.status, 'bg-slate-50 text-slate-600 border border-slate-200')

    @property
    def payment_status_display_ar(self):
        mapping = {
            'credit': 'آجل',
            'cash': 'نقدي',
            'partial': 'جزئي',
            'paid': 'مدفوع بالكامل',
            'overdue': 'متأخر',
        }
        return mapping.get(self.payment_status, self.get_payment_status_display())

    @property
    def payment_status_badge_class(self):
        mapping = {
            'paid': 'bg-emerald-50 text-emerald-700 border-emerald-200',
            'cash': 'bg-teal-50 text-teal-700 border-teal-200',
            'partial': 'bg-amber-50 text-amber-700 border-amber-200',
            'overdue': 'bg-rose-50 text-rose-700 border-rose-200',
            'credit': 'bg-slate-100 text-slate-700 border-slate-300',
        }
        return mapping.get(self.payment_status, 'bg-slate-100 text-slate-700 border-slate-300')

    @staticmethod
    def eligible_return_q():
        """Q filter for PurchaseReturnOrders that financially reduce a PurchaseOrder's remaining balance."""
        from django.db.models import Q
        return Q(status__in=['settled', 'delivered', 'approved']) | Q(status='pending', financial_posted=True)

    @classmethod
    def hydrate_payment_totals(cls, orders):
        """Attach payment/return/remaining totals onto a bounded list of PurchaseOrders in 2 grouped queries."""
        orders_list = list(orders)
        if not orders_list:
            return orders_list
        from django.db.models import Sum
        from treasury.models import VendorPayment
        order_ids = [o.id for o in orders_list]
        paid_map = dict(
            VendorPayment.objects.filter(purchase_order_id__in=order_ids, status='cleared', is_reversed=False)
            .values('purchase_order_id')
            .annotate(total=Sum('amount'))
            .values_list('purchase_order_id', 'total')
        )
        ret_map = dict(
            PurchaseReturnOrder.objects.filter(
                cls.eligible_return_q(),
                purchase_order_id__in=order_ids,
            )
            .values('purchase_order_id')
            .annotate(total=Sum('grand_total'))
            .values_list('purchase_order_id', 'total')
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
        """Set-based KPI stats calculation with 100% parity with `with_payment_totals().aggregate(...)`."""
        from django.db.models import Count, Q, Sum, Value, DecimalField
        from django.db.models.functions import Coalesce
        from treasury.models import VendorPayment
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
                'total_paid': zero,
                'total_returned': zero,
                'total_remaining': zero,
            }

        order_ids_subq = clean_qs.values('id')
        paid_by_order = dict(
            VendorPayment.objects.filter(purchase_order_id__in=order_ids_subq, status='cleared', is_reversed=False)
            .values('purchase_order_id')
            .annotate(total=Sum('amount'))
            .values_list('purchase_order_id', 'total')
        )
        ret_by_order = dict(
            PurchaseReturnOrder.objects.filter(
                cls.eligible_return_q(),
                purchase_order_id__in=order_ids_subq,
            )
            .values('purchase_order_id')
            .annotate(total=Sum('grand_total'))
            .values_list('purchase_order_id', 'total')
        )

        total_paid = sum((v or zero for v in paid_by_order.values()), zero)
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
            'total_paid': total_paid,
            'total_returned': total_returned,
            'total_remaining': total_remaining,
        }

    @classmethod
    def with_payment_totals(cls, queryset=None):
        """Annotate PurchaseOrders with SQL payment, eligible-return, and remaining payable totals using independent Subqueries."""
        from django.db.models import Case, DecimalField, ExpressionWrapper, F, OuterRef, Subquery, Sum, Value, When
        from django.db.models.functions import Coalesce, Greatest
        from treasury.models import VendorPayment
        qs = queryset if queryset is not None else cls.objects.all()

        paid_subq = (
            VendorPayment.objects.filter(purchase_order=OuterRef('pk'), status='cleared', is_reversed=False)
            .values('purchase_order')
            .annotate(total=Sum('amount'))
            .values('total')[:1]
        )
        returned_subq = (
            PurchaseReturnOrder.objects.filter(
                cls.eligible_return_q(),
                purchase_order=OuterRef('pk'),
            )
            .values('purchase_order')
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
        """Total active (cleared, non-reversed) vendor payments explicitly linked to this purchase order."""
        annotated = getattr(self, '_annotated_total_paid', None)
        if annotated is not None:
            return annotated
        res = self.vendor_payments.filter(status='cleared', is_reversed=False).aggregate(total=models.Sum('amount'))['total']
        return res or Decimal('0.00')

    @property
    def total_returned(self):
        """Total value of approved/delivered/settled or financially-posted purchase returns linked to this order."""
        annotated = getattr(self, '_annotated_total_returned', None)
        if annotated is not None:
            return annotated
        res = self.return_orders.filter(self.eligible_return_q()).aggregate(
            total=models.Sum('grand_total')
        )['total']
        return res or Decimal('0.00')

    @property
    def outstanding_balance(self):
        """Authoritative remaining payable balance: max(0, grand_total - active_payments - eligible_returns). Never overridden by manual payment_status."""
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

    def get_posted_invoice_transaction(self):
        """Returns the active VendorTransaction(reason='purchase') backing this order, if any."""
        from treasury.models import VendorTransaction
        return VendorTransaction.objects.filter(
            purchase_order=self,
            reason='purchase',
            transaction_type='credit',
            is_reversed=False,
        ).order_by('id').first()

    @property
    def is_invoice_posted(self):
        """Authoritative accounting posting state: True only when backed by invoiced_at or an active linked ledger transaction."""
        if self.status in ('cancelled', 'rejected'):
            return False
        if self.invoiced_at is not None:
            return True
        return self.get_posted_invoice_transaction() is not None

    @property
    def is_paid(self):
        return self.grand_total > Decimal('0.00') and self.outstanding_balance <= Decimal('0.00')

    @property
    def is_overdue(self):
        if not self.due_date:
            return False
        return self.due_date < timezone.localdate() and self.outstanding_balance > Decimal('0.00')


class PurchaseOrderItem(models.Model):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="items", verbose_name="أمر الشراء")
    item_order = models.PositiveSmallIntegerField(default=1, verbose_name="ترتيب البند")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="purchase_order_items", verbose_name="المنتج")
    
    quantity = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="الكمية")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="سعر تكلفة الوحدة (ج.م)")
    
    product_batch_number = models.CharField(max_length=100, blank=True, verbose_name="رقم التشغيل (Batch No)")
    product_expiry_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الصلاحية")
    
    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, verbose_name="خصم الصنف %")
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="قيمة خصم الصنف")
    
    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, verbose_name="الضريبة %")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="قيمة الضريبة")
    
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="المجموع قبل الخصم")
    total_price = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الصافي الإجمالي")

    class Meta:
        verbose_name = "بند أمر شراء"
        verbose_name_plural = "بنود أوامر الشراء"
        ordering = ['item_order']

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

        self.total_price = after_disc + self.tax_amount
        super().save(*args, **kwargs)


class PurchaseOrderAttachment(models.Model):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="attachments", verbose_name="أمر الشراء")
    title = models.CharField(max_length=200, verbose_name="عنوان المرفق")
    file = models.FileField(upload_to="purchase_orders/attachments/%Y/%m/", verbose_name="الملف")
    file_type = models.CharField(max_length=50, blank=True, verbose_name="نوع الملف")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "مرفق أمر شراء"
        verbose_name_plural = "مرفقات أوامر الشراء"


class PurchaseOrderComment(models.Model):
    order = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="comments", verbose_name="أمر الشراء")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="po_comments", verbose_name="الكاتب")
    text = models.TextField(verbose_name="نص التعليق")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "تعليق أمر شراء"
        verbose_name_plural = "تعليقات أوامر الشراء"
        ordering = ['-created_at']


class PurchaseReturnOrder(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending / قيد الانتظار'),
        ('approved', 'Approved / معتمد'),
        ('delivered', 'Delivered / خرج من المخزن'),
        ('settled', 'Settled / تم الترحيل للحسابات'),
        ('rejected', 'Rejected / مرفوض'),
        ('cancelled', 'Cancelled / ملغي'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم المسلسل")
    order_number = models.CharField(max_length=50, unique=True, verbose_name="رقم أمر الإرجاع")

    purchase_order = models.ForeignKey(PurchaseOrder, on_delete=models.SET_NULL, null=True, blank=True, related_name="return_orders", verbose_name="أمر الشراء الأصلي")
    supplier = models.ForeignKey(Contact, on_delete=models.PROTECT, related_name="purchase_return_orders", verbose_name="المورد")
    warehouse = models.ForeignKey(Warehouse, on_delete=models.PROTECT, related_name="purchase_return_orders", verbose_name="مخزن الإرجاع")

    order_date = models.DateField(default=timezone.now, db_index=True, verbose_name="تاريخ الإرجاع")
    delivery_agent = models.CharField(max_length=150, blank=True, verbose_name="مسئول الاستلام / الشحن")
    delivery_time = models.CharField(max_length=100, blank=True, verbose_name="وقت الاستلام")

    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='pending', db_index=True, verbose_name="حالة المرتجع")

    memo = models.OneToOneField(InventoryMemo, on_delete=models.SET_NULL, null=True, blank=True, related_name="purchase_return_order", verbose_name="إذن صرف المخزن")
    dispatched_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ خروج البضاعة من المخزن")
    settled_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل للحسابات (إثبات إشعار الخصم)")
    stock_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم ترحيل المخزون")
    stock_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ ترحيل المخزون")
    financial_posted = models.BooleanField(default=False, db_index=True, verbose_name="تم الترحيل المالي")
    financial_posted_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الترحيل المالي")
    posting_policy_snapshot = models.JSONField(default=dict, blank=True, verbose_name="سياسة الترحيل عند التقديم")

    items_count = models.PositiveIntegerField(default=0, verbose_name="عدد الأصناف")
    items_quantity = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الكميات المرتجعة")
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="المجموع قبل الخصم والضريبة (ج.م)")
    discount_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي الخصم (ج.م)")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة الضريبة (ج.م)")
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="إجمالي قيمة المرتجع (ج.م)")

    notes = models.TextField(blank=True, verbose_name="ملاحظات وأسباب الإرجاع")
    rejection_reason = models.TextField(blank=True, default="", verbose_name="سبب الرفض")
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="approved_purchase_returns", verbose_name="المعتمد")
    approved_at = models.DateTimeField(null=True, blank=True, verbose_name="تاريخ الاعتماد")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_purchase_returns", verbose_name="المنشئ")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="updated_purchase_returns", verbose_name="آخر تعديل بواسطة")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "أمر إرجاع مشتريات"
        verbose_name_plural = "أوامر إرجاع المشتريات"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['purchase_order', 'status'], name='pret_po_status_idx'),
        ]

    def __str__(self):
        return f"{self.order_number} - {self.supplier.name}"

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            serial_val, order_code = DocumentSequenceService.next_serial_and_code(
                'purchase_return',
                default_prefix='#RO-',
                default_start=1,
                description='تسلسل مرتجعات المشتريات',
                existing_max_fn=lambda: PurchaseReturnOrder.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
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
        if self.purchase_order_id and self.purchase_order:
            po = self.purchase_order
            po_custom_pct = Decimal(str(po.custom_discount_percentage or '0'))
            po_custom_amt = Decimal(str(po.custom_discount_amount or '0'))
            po_after_items = max(
                Decimal('0.00'),
                (po.subtotal or Decimal('0.00')) - (po.items_discount_total or Decimal('0.00')),
            )
            if po_custom_amt > Decimal('0.00') and po_after_items > Decimal('0.00'):
                prorated_custom_disc = min(
                    after_items_disc,
                    (after_items_disc * po_custom_amt / po_after_items).quantize(Decimal('0.01')),
                )
            elif po_custom_pct > Decimal('0.00'):
                prorated_custom_disc = (after_items_disc * (po_custom_pct / Decimal('100.0'))).quantize(Decimal('0.01'))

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
    def status_label_en(self):
        labels = {
            'pending': 'Pending',
            'approved': 'Approved',
            'delivered': 'Delivered',
            'settled': 'Settled',
            'rejected': 'Rejected',
            'cancelled': 'Cancelled'
        }
        return labels.get(self.status, self.status.capitalize())

    @property
    def status_label_ar(self):
        labels = {
            'pending': 'قيد الانتظار',
            'approved': 'معتمد',
            'delivered': 'خرج من المخزن',
            'settled': 'تم الترحيل للحسابات',
            'rejected': 'مرفوض',
            'cancelled': 'ملغي'
        }
        return labels.get(self.status, self.status)

    @property
    def status_badge_class(self):
        mapping = {
            'settled': 'bg-emerald-50 text-emerald-700 border border-emerald-200',
            'delivered': 'bg-blue-50 text-blue-700 border border-blue-200',
            'approved': 'bg-green-50 text-green-700 border border-green-200',
            'pending': 'bg-amber-50 text-amber-700 border border-amber-200',
            'rejected': 'bg-rose-50 text-rose-700 border border-rose-200',
            'cancelled': 'bg-slate-100 text-slate-700 border border-slate-300',
        }
        return mapping.get(self.status, 'bg-slate-50 text-slate-600 border border-slate-200')

    @property
    def payment_status_display_ar(self):
        return self.status_label_ar

    @property
    def payment_status_badge_class(self):
        return self.status_badge_class


class PurchaseReturnOrderItem(models.Model):
    return_order = models.ForeignKey(PurchaseReturnOrder, on_delete=models.CASCADE, related_name="items", verbose_name="أمر الإرجاع")
    original_item = models.ForeignKey('purchases.PurchaseOrderItem', on_delete=models.SET_NULL, null=True, blank=True, related_name="return_items", verbose_name="بند أمر الشراء الأصلي")
    item_order = models.PositiveSmallIntegerField(default=1, verbose_name="ترتيب البند")
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="purchase_return_items", verbose_name="المنتج")

    quantity = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="الكمية المرتجعة")
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, verbose_name="سعر التكلفة المرتجع (ج.م)")

    product_batch_number = models.CharField(max_length=100, blank=True, verbose_name="رقم التشغيل (Batch No)")
    product_expiry_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الصلاحية")

    discount_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal('0.00'), verbose_name="خصم الصنف %")
    discount_amount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'), verbose_name="قيمة خصم الصنف")

    tax_percentage = models.DecimalField(max_digits=5, decimal_places=2, default=0.00, verbose_name="الضريبة %")
    tax_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="قيمة الضريبة")

    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="المجموع قبل الخصم")
    total_price = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="الصافي الإجمالي")

    class Meta:
        verbose_name = "بند أمر إرجاع مشتريات"
        verbose_name_plural = "بنود أوامر إرجاع المشتريات"
        ordering = ['item_order']

    def save(self, *args, **kwargs):
        self.subtotal = (Decimal(str(self.quantity)) * Decimal(str(self.unit_price))).quantize(Decimal('0.01'))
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
        self.total_price = after_disc + self.tax_amount
        super().save(*args, **kwargs)

