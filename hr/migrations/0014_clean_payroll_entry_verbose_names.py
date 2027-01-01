from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('hr', '0013_configurable_national_id_regex'),
    ]

    operations = [
        migrations.AlterField(
            model_name='payrollentry',
            name='advance_deduction',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='السلف'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='allowances',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='بدلات'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='basic_salary',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='الراتب الأساسي'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='collection_custody_deduction',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='عهدة تحصيلات'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='gross_earnings',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='إجمالي المستحقات'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='incentives_bonuses',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='حوافز / مكافآت'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='insurance_deduction',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=10, verbose_name='التأمين الطبي/الاجتماعي'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='mobile_deduction',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=10, verbose_name='خط الموبايل'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='net_salary',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='صافي الراتب'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='other_deductions',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='الخصومات / الغياب'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='overtime',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='إضافي'),
        ),
        migrations.AlterField(
            model_name='payrollentry',
            name='total_deductions',
            field=models.DecimalField(decimal_places=2, default=Decimal('0.00'), max_digits=12, verbose_name='إجمالي الخصومات'),
        ),
    ]
