from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('hr', '0007_allowance_adjustment_and_payroll_breakdown'),
    ]

    operations = [
        migrations.AddField(
            model_name='employeeadjustment',
            name='target_payroll_month',
            field=models.PositiveSmallIntegerField(blank=True, null=True, verbose_name='شهر كشف المرتب المستهدف'),
        ),
        migrations.AddField(
            model_name='employeeadjustment',
            name='target_payroll_year',
            field=models.PositiveSmallIntegerField(blank=True, null=True, verbose_name='سنة كشف المرتب المستهدف'),
        ),
        migrations.AddField(
            model_name='payrollentry',
            name='manual_advance_override',
            field=models.BooleanField(default=False, verbose_name='تعديل يدوي لخصم السلفة'),
        ),
        migrations.AddIndex(
            model_name='employeeadjustment',
            index=models.Index(
                fields=['employee', 'status', 'target_payroll_year', 'target_payroll_month'],
                name='hr_adj_target_pr_idx',
            ),
        ),
    ]
