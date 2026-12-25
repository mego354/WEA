from decimal import Decimal
from django.core.exceptions import ValidationError
from django.db import models
from django.conf import settings
from master_data.models import Area


class Contact(models.Model):
    CONTACT_TYPES = [
        ('organization', 'مؤسسة'),
        ('person', 'شخص'),
    ]

    STATUS_CHOICES = [
        ('customer', 'Customer'),
        ('lead', 'Lead'),
        ('inactive', 'Inactive'),
    ]

    serial_num = models.PositiveIntegerField(unique=True, db_index=True, verbose_name="رقم المسلسل")
    name = models.CharField(max_length=255, db_index=True, verbose_name="الاسم / اسم المنشأة")
    contact_type = models.CharField(max_length=20, choices=CONTACT_TYPES, default='organization', verbose_name="نوع الحساب")
    
    # Business Relations
    is_supplier = models.BooleanField(default=False, db_index=True, verbose_name="مورد")
    is_customer = models.BooleanField(default=True, db_index=True, verbose_name="عميل")
    is_other = models.BooleanField(default=False, verbose_name="أخرى")

    # Customer Specific Fields (when is_customer=True)
    customer_category = models.CharField(
        max_length=10,
        blank=True,
        choices=[
            ('HH', 'HH'), ('HM', 'HM'), ('HL', 'HL'),
            ('MH', 'MH'), ('MM', 'MM'), ('ML', 'ML'),
            ('LH', 'LH'), ('LM', 'LM'), ('LL', 'LL'),
        ],
        verbose_name="تصنيف العميل",
    )
    specialty = models.CharField(max_length=150, blank=True, db_index=True, verbose_name="التخصص")
    account_type = models.CharField(max_length=100, blank=True, verbose_name="نوع الاكونت")

    mobile = models.CharField(max_length=30, blank=True, verbose_name="رقم الموبايل")
    phone = models.CharField(max_length=30, blank=True, verbose_name="الهاتف الأرضي")
    email = models.EmailField(blank=True, verbose_name="البريد الإلكتروني")
    website = models.CharField(max_length=255, blank=True, verbose_name="الموقع الإلكتروني")

    area = models.ForeignKey(Area, on_delete=models.SET_NULL, null=True, blank=True, related_name="contacts", verbose_name="المنطقة الجغرافية / المحافظة")
    brick = models.ForeignKey(
        Area,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="contacts_in_brick",
        limit_choices_to={'parent__isnull': False},
        verbose_name="الخط الجغرافي / المنطقة الفرعية (Brick)"
    )
    tax_id = models.CharField(max_length=100, blank=True, verbose_name="المعرف الضريبي")
    tax_card = models.CharField(max_length=100, blank=True, verbose_name="البطاقة الضريبية")
    commercial_registry = models.CharField(max_length=100, blank=True, verbose_name="السجل التجاري")
    code = models.CharField(max_length=100, blank=True, verbose_name="الكود")

    # Other Information Fields
    contact_person = models.CharField(max_length=150, blank=True, verbose_name="اسم المسؤول")
    visit_timing = models.CharField(max_length=10, blank=True, choices=[('AM', 'AM'), ('PM', 'PM')], verbose_name="AM/PM")
    job_title = models.CharField(max_length=150, blank=True, verbose_name="المسمي الوظيفي")
    is_kol = models.BooleanField(default=False, verbose_name="KOL")
    is_gold = models.BooleanField(default=False, db_index=True, verbose_name="عميل ذهبي (Gold)")

    credit_limit = models.DecimalField(max_digits=14, decimal_places=2, default=0.00, verbose_name="حد الائتمان (ج.م)")
    credit_period_days = models.PositiveIntegerField(default=30, verbose_name="فترة الائتمان (أيام)")

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='customer', verbose_name="الحالة")
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    custom_values = models.JSONField(default=dict, blank=True, verbose_name="القيم المخصصة")

    parent_org = models.ForeignKey('self', on_delete=models.SET_NULL, null=True, blank=True, related_name='branches', verbose_name="المؤسسة التابعة لها")
    assigned_team = models.ManyToManyField(settings.AUTH_USER_MODEL, blank=True, related_name="assigned_contacts", verbose_name="المسئولين")

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="created_contacts", verbose_name="المنشئ")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="تاريخ التحديث")

    class Meta:
        verbose_name = "جهة اتصال"
        verbose_name_plural = "جهات الاتصال"
        ordering = ['-serial_num']
        indexes = [
            models.Index(fields=['is_customer', 'status', 'account_type'], name='contact_cust_stat_atype_idx'),
        ]

    def __str__(self):
        return self.name

    def __init__(self, *args, **kwargs):
        temp_lat = kwargs.pop('latitude', None)
        temp_lng = kwargs.pop('longitude', None)
        super().__init__(*args, **kwargs)
        if temp_lat is not None:
            self._temp_lat = temp_lat
        if temp_lng is not None:
            self._temp_lng = temp_lng

    def save(self, *args, **kwargs):
        if not self.serial_num:
            from master_data.sequence_service import DocumentSequenceService
            self.serial_num = DocumentSequenceService.next_serial(
                'contact',
                default_start=1001,
                description='تسلسل جهات الاتصال',
                existing_max_fn=lambda: Contact.objects.aggregate(models.Max('serial_num'))['serial_num__max'],
            )
        super().save(*args, **kwargs)
        if hasattr(self, '_temp_lat') or hasattr(self, '_temp_lng'):
            lat = getattr(self, '_temp_lat', None)
            lng = getattr(self, '_temp_lng', None)
            if lat is not None or lng is not None:
                self.set_location(lat, lng)
            if hasattr(self, '_temp_lat'):
                delattr(self, '_temp_lat')
            if hasattr(self, '_temp_lng'):
                delattr(self, '_temp_lng')

        if self.is_customer:
            try:
                from sales.models import CustomerAccount
                CustomerAccount.get_or_create_for_customer(self)
            except Exception:
                pass
        if self.is_supplier:
            try:
                from treasury.models import VendorAccount
                VendorAccount.get_or_create_for_supplier(self)
            except Exception:
                pass

    @property
    def formatted_number(self):
        return f"#{self.serial_num}"

    @property
    def display_tag(self):
        return self.name

    @property
    def initials(self):
        clean_name = self.name.strip().replace('(', '').replace(')', '').replace('[', '').replace(']', '')
        parts = clean_name.split()
        if len(parts) >= 2:
            return f"{parts[0][0]}{parts[1][0]}"
        elif parts:
            return parts[0][:2]
        return "–"

    @property
    def status_label(self):
        return {
            'customer': 'Customer',
            'lead': 'Lead',
            'inactive': 'Inactive',
        }.get(self.status, 'Customer')

    def clean(self):
        super().clean()
        errors = {}
        if self.status not in ('customer', 'lead', 'inactive'):
            errors['status'] = "Invalid contact status. Allowed values are: Customer, Lead, Inactive."

        from master_data.classification_service import validate_account_type, validate_specialty

        prev_specialty = None
        prev_account_type = None
        if self.pk:
            prev = Contact.objects.filter(pk=self.pk).values('specialty', 'account_type').first()
            if prev:
                prev_specialty = prev['specialty']
                prev_account_type = prev['account_type']

        try:
            self.specialty = validate_specialty(
                self.specialty,
                allow_blank=True,
                current_value=prev_specialty,
            )
        except ValidationError as ve:
            errors.update(ve.message_dict)

        try:
            self.account_type = validate_account_type(
                self.account_type,
                allow_blank=True,
                current_value=prev_account_type,
            )
        except ValidationError as ve:
            errors.update(ve.message_dict)

        if self.area_id and self.area and self.area.parent_id is not None:
            errors['area'] = "يجب اختيار محافظة / منطقة رئيسية صالحة."
        if self.brick_id and self.brick:
            if self.brick.parent_id is None:
                errors['brick'] = "يجب اختيار منطقة فرعية (Brick) صالحة تابعة لمحافظة."
            elif self.area_id and self.brick.parent_id != self.area_id:
                errors['brick'] = "المنطقة الفرعية المحددة لا تنتمي إلى المحافظة المختارة."

        if errors:
            raise ValidationError(errors)

    @property
    def relation_display(self):
        rels = []
        if self.is_customer:
            rels.append("عميل")
        if self.is_supplier:
            rels.append("مورد")
        if self.is_other:
            rels.append("أخرى")
        return " / ".join(rels) if rels else "غير محدد"

    @property
    def main_address(self):
        # Leverage prefetched addresses if available to prevent N+1 query explosion
        if hasattr(self, '_prefetched_objects_cache') and 'addresses' in self._prefetched_objects_cache:
            for a in self.addresses.all():
                if a.is_main:
                    return a
            addrs = list(self.addresses.all())
            return addrs[0] if addrs else None
        return self.addresses.filter(is_main=True).first() or self.addresses.first()

    @property
    def latitude(self):
        if hasattr(self, '_temp_lat'):
            return self._temp_lat
        addr = self.main_address
        return addr.latitude if addr else None

    @latitude.setter
    def latitude(self, value):
        if self.pk:
            self.set_location(value, self.longitude or 0)
        else:
            self._temp_lat = value

    @property
    def longitude(self):
        if hasattr(self, '_temp_lng'):
            return self._temp_lng
        addr = self.main_address
        return addr.longitude if addr else None

    @longitude.setter
    def longitude(self, value):
        if self.pk:
            self.set_location(self.latitude or 0, value)
        else:
            self._temp_lng = value

    @property
    def has_saved_location(self):
        return bool(self.latitude is not None and self.longitude is not None)

    def set_location(self, lat, lng):
        """Save or update the contact's GPS coordinates on its main address."""
        addr = self.main_address
        if not addr:
            addr = ContactAddress.objects.create(
                contact=self,
                title="العنوان الرئيسي",
                is_main=True,
                area=self.area,
                brick=self.brick,
                latitude=lat,
                longitude=lng
            )
        else:
            addr.latitude = lat
            addr.longitude = lng
            if not addr.brick and self.brick:
                addr.brick = self.brick
            if not addr.area and self.area:
                addr.area = self.area
            addr.save()
        return addr

    @property
    def total_outstanding_balance(self):
        """Authoritative customer balance from CustomerAccount (Single Source of Truth)."""
        if not self.is_customer or not self.pk:
            return Decimal('0.00')
        from sales.models import CustomerAccount
        acc = CustomerAccount.objects.filter(customer_id=self.pk).only('current_balance').first()
        return acc.current_balance if acc else Decimal('0.00')

    @property
    def is_credit_limit_exceeded(self):
        """Check if customer's outstanding balance exceeds their approved credit limit."""
        if not self.is_customer or not self.credit_limit:
            return False
        return self.total_outstanding_balance > self.credit_limit



class ContactAddress(models.Model):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="addresses", verbose_name="جهة الاتصال")
    title = models.CharField(max_length=150, blank=True, default="", verbose_name="اسم العنوان")
    is_main = models.BooleanField(default=True, verbose_name="العنوان الرئيسي")
    street_address = models.TextField(blank=True, verbose_name="العنوان")
    area = models.ForeignKey(Area, on_delete=models.SET_NULL, null=True, blank=True, related_name="addresses", verbose_name="المحافظة / المنطقة الرئيسية")
    brick = models.ForeignKey(
        Area,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="addresses_in_brick",
        limit_choices_to={'parent__isnull': False},
        verbose_name="الخط الجغرافي / المنطقة الفرعية (Brick)"
    )
    sub_area = models.CharField(max_length=150, blank=True, verbose_name="المنطقة الفرعية (نص)")
    latitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="خط العرض")
    longitude = models.DecimalField(max_digits=10, decimal_places=7, null=True, blank=True, verbose_name="خط الطول")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "عنوان جهة الاتصال"
        verbose_name_plural = "عناوين جهات الاتصال"

    def __str__(self):
        return f"{self.title} - {self.contact.name}"

    def clean(self):
        super().clean()
        errors = {}
        if self.area_id and self.area and self.area.parent_id is not None:
            errors['area'] = "يجب اختيار محافظة / منطقة رئيسية صالحة."
        if self.brick_id and self.brick:
            if self.brick.parent_id is None:
                errors['brick'] = "يجب اختيار منطقة فرعية (Brick) صالحة تابعة لمحافظة."
            elif self.area_id and self.brick.parent_id != self.area_id:
                errors['brick'] = "المنطقة الفرعية المحددة لا تنتمي إلى المحافظة المختارة."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_main and self.contact:
            updated = False
            fields_to_update = []
            if self.area and not self.contact.area:
                self.contact.area = self.area
                fields_to_update.append('area')
                updated = True
            if self.brick and not self.contact.brick:
                self.contact.brick = self.brick
                fields_to_update.append('brick')
                updated = True
            if updated:
                self.contact.save(update_fields=fields_to_update)


class ContactComment(models.Model):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="comments", verbose_name="جهة الاتصال")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="contact_comments", verbose_name="الكاتب")
    text = models.TextField(verbose_name="نص التعليق")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "تعليق جهة الاتصال"
        verbose_name_plural = "تعليقات جهات الاتصال"
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.contact.name} - {self.author} ({self.created_at})"


class ContactAttachment(models.Model):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="attachments", verbose_name="جهة الاتصال")
    file = models.FileField(upload_to="contacts/attachments/", verbose_name="الملف")
    filename = models.CharField(max_length=255, blank=True, verbose_name="اسم الملف")
    uploaded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="تم الرفع بواسطة")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الرفع")

    class Meta:
        verbose_name = "مرفق جهة الاتصال"
        verbose_name_plural = "مرفقات جهة الاتصال"
        ordering = ['-created_at']

    def save(self, *args, **kwargs):
        if not self.filename and self.file:
            self.filename = self.file.name.split('/')[-1]
        super().save(*args, **kwargs)


class ContactTodo(models.Model):
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="todos", verbose_name="جهة الاتصال")
    title = models.CharField(max_length=255, verbose_name="المهمة")
    is_completed = models.BooleanField(default=False, verbose_name="مكتملة")
    due_date = models.DateField(null=True, blank=True, verbose_name="تاريخ الاستحقاق")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="أنشئ بواسطة")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "Todo"
        verbose_name_plural = "Todos"
        ordering = ['is_completed', '-created_at']

    def __str__(self):
        return f"{self.title} ({'مكتمل' if self.is_completed else 'معلق'})"


class ContactActivity(models.Model):
    ACTIVITY_TYPES = [
        ('visit', 'زيارة'),
        ('call', 'مكالمة'),
        ('agreement', 'اتفاقية'),
        ('todo', 'مهمة'),
        ('update', 'تحديث بيانات'),
        ('order', 'طلب بيع'),
        ('collection', 'تحصيل'),
    ]
    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="activities", verbose_name="جهة الاتصال")
    activity_type = models.CharField(max_length=20, choices=ACTIVITY_TYPES, default='visit', verbose_name="نوع النشاط")
    title = models.CharField(max_length=255, verbose_name="العنوان")
    start_time = models.DateTimeField(null=True, blank=True, verbose_name="بدأ في")
    end_time = models.DateTimeField(null=True, blank=True, verbose_name="انتهى في")
    notes = models.TextField(blank=True, verbose_name="ملاحظات")
    performed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, verbose_name="المسؤول")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "نشاط"
        verbose_name_plural = "الأنشطة"
        ordering = ['-created_at']


class ContactCommunicationMethod(models.Model):
    COMMUNICATION_TYPES = [
        ('mobile', 'موبايل'),
        ('phone', 'هاتف أرضي'),
        ('whatsapp', 'واتساب'),
        ('email', 'بريد إلكتروني'),
        ('fax', 'فاكس'),
        ('website', 'موقع إلكتروني'),
        ('other', 'أخرى'),
    ]

    contact = models.ForeignKey(Contact, on_delete=models.CASCADE, related_name="communication_methods", verbose_name="جهة الاتصال")
    method_type = models.CharField(max_length=20, choices=COMMUNICATION_TYPES, default='mobile', verbose_name="نوع وسيلة الاتصال")
    value = models.CharField(max_length=150, verbose_name="القيمة / الرقم")
    label = models.CharField(max_length=100, blank=True, verbose_name="المسمى / الوصف (اختياري)")
    is_primary = models.BooleanField(default=False, verbose_name="وسيلة رئيسية")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="تاريخ الإنشاء")

    class Meta:
        verbose_name = "وسيلة اتصال"
        verbose_name_plural = "طرق الاتصال"
        ordering = ['-is_primary', 'id']

    def __str__(self):
        lbl = f" ({self.label})" if self.label else ""
        return f"{self.get_method_type_display()}: {self.value}{lbl}"

    def save(self, *args, **kwargs):
        if self.is_primary and self.contact_id:
            ContactCommunicationMethod.objects.filter(
                contact_id=self.contact_id,
                method_type=self.method_type,
                is_primary=True
            ).exclude(pk=self.pk).update(is_primary=False)
        super().save(*args, **kwargs)
        # Sync to Contact model scalar fields if primary
        if self.is_primary and self.contact_id:
            if self.method_type == 'mobile':
                Contact.objects.filter(pk=self.contact_id).update(mobile=self.value)
            elif self.method_type == 'phone':
                Contact.objects.filter(pk=self.contact_id).update(phone=self.value)
            elif self.method_type == 'email':
                Contact.objects.filter(pk=self.contact_id).update(email=self.value)
            elif self.method_type == 'website':
                Contact.objects.filter(pk=self.contact_id).update(website=self.value)

