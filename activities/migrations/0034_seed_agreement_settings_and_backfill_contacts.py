from django.db import migrations


DEFAULT_POSITIONS = [
    ('in_advance', 'In advance', 10),
    ('after_50_roi', 'After 50% ROI', 20),
    ('after_100_roi', 'After 100% ROI', 30),
]

DEFAULT_FIELD_SETTINGS = [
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


def seed_and_backfill(apps, schema_editor):
    AgreementPositionOption = apps.get_model('activities', 'AgreementPositionOption')
    AgreementFieldSetting = apps.get_model('activities', 'AgreementFieldSetting')
    Agreement = apps.get_model('activities', 'Agreement')

    for code, name, order in DEFAULT_POSITIONS:
        AgreementPositionOption.objects.get_or_create(
            code=code,
            defaults={'name': name, 'is_active': True, 'order': order},
        )

    for fkey, label_ar, help_text, is_enabled, is_required, is_core, order in DEFAULT_FIELD_SETTINGS:
        AgreementFieldSetting.objects.get_or_create(
            field_key=fkey,
            defaults={
                'label_ar': label_ar,
                'help_text': help_text,
                'is_enabled': is_enabled,
                'is_required': is_required,
                'is_core': is_core,
                'order': order,
            },
        )

    # Backfill related_contacts from legacy primary customer FK without touching existing links
    through_model = Agreement.related_contacts.through
    existing_pairs = set(
        through_model.objects.values_list('agreement_id', 'contact_id')
    )
    to_create = []
    for ag_id, cust_id in Agreement.objects.filter(customer_id__isnull=False).values_list('id', 'customer_id'):
        if (ag_id, cust_id) not in existing_pairs:
            to_create.append(through_model(agreement_id=ag_id, contact_id=cust_id))
    if to_create:
        through_model.objects.bulk_create(to_create, ignore_conflicts=True)


def noop_reverse(apps, schema_editor):
    # Preserve seeded/admin-customized settings and historical M2M links on reverse
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0033_agreement_enhancements_and_settings'),
    ]

    operations = [
        migrations.RunPython(seed_and_backfill, noop_reverse),
    ]
