from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('master_data', '0024_sales_credit_limit_enforcement'),
    ]

    operations = [
        migrations.CreateModel(
            name='BackupRunLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('trigger_type', models.CharField(choices=[('manual', 'يدوي من لوحة التحكم'), ('scheduled', 'مجدول تلقائياً'), ('cli', 'أمر سطر الأوامر (CLI)')], db_index=True, default='cli', max_length=20, verbose_name='مصدر التشغيل')),
                ('status', models.CharField(choices=[('running', 'قيد التنفيذ'), ('success', 'مكتمل وموثّق'), ('failed', 'فشل التنفيذ')], db_index=True, default='running', max_length=20, verbose_name='الحالة')),
                ('engine', models.CharField(blank=True, default='', max_length=20, verbose_name='محرك قاعدة البيانات')),
                ('label', models.CharField(blank=True, default='manual', max_length=60, verbose_name='التصنيف')),
                ('artifact_filename', models.CharField(blank=True, default='', max_length=255, verbose_name='اسم ملف النسخة')),
                ('size_bytes', models.BigIntegerField(default=0, verbose_name='الحجم (بايت)')),
                ('sha256', models.CharField(blank=True, default='', max_length=64, verbose_name='بصمة التحقق SHA-256')),
                ('verified', models.BooleanField(default=False, verbose_name='تم التحقق من السلامة')),
                ('error_message', models.TextField(blank=True, default='', verbose_name='رسالة الخطأ (آمنة)')),
                ('started_at', models.DateTimeField(db_index=True, default=django.utils.timezone.now, verbose_name='وقت البدء')),
                ('finished_at', models.DateTimeField(blank=True, null=True, verbose_name='وقت الانتهاء')),
                ('triggered_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='backup_runs', to=settings.AUTH_USER_MODEL, verbose_name='نُفّذ بواسطة')),
            ],
            options={
                'verbose_name': 'سجل عملية نسخ احتياطي',
                'verbose_name_plural': 'سجل عمليات النسخ الاحتياطي',
                'ordering': ['-started_at', '-id'],
            },
        ),
    ]
