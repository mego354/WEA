from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('treasury', '0008_vendorpayment_is_reversed_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='vaulttransaction',
            name='previous_balance',
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=14,
                null=True,
                verbose_name='الرصيد قبل التسوية (ج.م)',
            ),
        ),
        migrations.AlterField(
            model_name='vaulttransaction',
            name='transaction_type',
            field=models.CharField(
                choices=[
                    ('inflow', 'إيداع نقدي (Inflow)'),
                    ('outflow', 'صرف نقدي (Outflow)'),
                    ('settlement', 'تسوية رصيد (Settlement)'),
                ],
                max_length=15,
                verbose_name='نوع الحركة',
            ),
        ),
    ]
