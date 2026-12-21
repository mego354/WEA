from django.db import migrations, models

VALID_CATEGORIES = {'HH', 'HM', 'HL', 'MH', 'MM', 'ML', 'LH', 'LM', 'LL'}


def migrate_customer_categories(apps, schema_editor):
    Contact = apps.get_model('contacts', 'Contact')
    # Update customer contacts idempotently (preserving any already-migrated HH..LL values)
    customers = Contact.objects.filter(is_customer=True)
    # 1. 'A' / 'a' -> 'HL'
    customers.filter(customer_category__iregex=r'^\s*A\s*$').update(customer_category='HL')
    # 2. 'B' / 'b' -> 'ML'
    customers.filter(customer_category__iregex=r'^\s*B\s*$').update(customer_category='ML')
    # 3. 'C', 'D', 'E', blank, or anything else not in VALID_CATEGORIES -> 'LL'
    customers.exclude(customer_category__in=VALID_CATEGORIES).update(customer_category='LL')


class Migration(migrations.Migration):

    dependencies = [
        ('contacts', '0015_alter_contact_specialty'),
    ]

    operations = [
        migrations.AlterField(
            model_name='contact',
            name='customer_category',
            field=models.CharField(
                blank=True,
                choices=[
                    ('HH', 'HH'), ('HM', 'HM'), ('HL', 'HL'),
                    ('MH', 'MH'), ('MM', 'MM'), ('ML', 'ML'),
                    ('LH', 'LH'), ('LM', 'LM'), ('LL', 'LL'),
                ],
                max_length=10,
                verbose_name='تصنيف العميل',
            ),
        ),
        migrations.RunPython(migrate_customer_categories, reverse_code=migrations.RunPython.noop),
    ]
