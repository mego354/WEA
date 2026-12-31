from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sales', '0017_backfill_return_items_quantity'),
    ]

    operations = [
        migrations.AddField(
            model_name='salesorder',
            name='invoice_date',
            field=models.DateField(blank=True, null=True, verbose_name='تاريخ الفاتورة'),
        ),
        migrations.AddField(
            model_name='salesorder',
            name='invoice_number',
            field=models.CharField(blank=True, db_index=True, max_length=50, null=True, unique=True, verbose_name='رقم الفاتورة الضريبية'),
        ),
        migrations.AddField(
            model_name='salesreturnorder',
            name='credit_note_date',
            field=models.DateField(blank=True, null=True, verbose_name='تاريخ الإشعار الدائن'),
        ),
        migrations.AddField(
            model_name='salesreturnorder',
            name='credit_note_number',
            field=models.CharField(blank=True, db_index=True, max_length=50, null=True, unique=True, verbose_name='رقم الإشعار الدائن'),
        ),
    ]
