from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('activities', '0029_remove_approvalauditlog_payment_request_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='visitplan',
            name='copied_from',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='copied_plans',
                to='activities.visitplan',
                verbose_name='منسوخة من الخطة',
            ),
        ),
        migrations.AddField(
            model_name='visitplan',
            name='edit_status',
            field=models.CharField(
                choices=[
                    ('none', 'عادي'),
                    ('edit_requested', 'بانتظار موافقة التعديل'),
                    ('editing', 'قيد التعديل — الخطة غير نشطة'),
                ],
                db_index=True,
                default='none',
                max_length=25,
                verbose_name='حالة التعديل',
            ),
        ),
        migrations.AddField(
            model_name='visitplan',
            name='editing_by',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name='active_editing_plans',
                to=settings.AUTH_USER_MODEL,
                verbose_name='المستخدم القائم بالتعديل',
            ),
        ),
        migrations.AddField(
            model_name='visitplan',
            name='editing_started_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='تاريخ بدء التعديل'),
        ),
        migrations.AddField(
            model_name='visitplan',
            name='filter_snapshot',
            field=models.JSONField(blank=True, default=dict, verbose_name='فلاتر إنشاء الخطة'),
        ),
        migrations.AddField(
            model_name='visitplan',
            name='revision',
            field=models.PositiveIntegerField(default=1, verbose_name='رقم الإصدار'),
        ),
        migrations.AddField(
            model_name='visitplan',
            name='templates_snapshot',
            field=models.JSONField(blank=True, default=dict, verbose_name='قوالب إنشاء الخطة'),
        ),
        migrations.CreateModel(
            name='VisitPlanEditRequest',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('status', models.CharField(
                    choices=[
                        ('pending', 'بانتظار موافقة التعديل'),
                        ('approved', 'تمت الموافقة (قيد التعديل)'),
                        ('rejected', 'مرفوض'),
                        ('completed', 'مكتمل'),
                        ('cancelled', 'ملغى'),
                    ],
                    db_index=True,
                    default='pending',
                    max_length=20,
                    verbose_name='حالة الطلب',
                )),
                ('request_reason', models.TextField(blank=True, default='', verbose_name='سبب طلب التعديل')),
                ('reviewed_at', models.DateTimeField(blank=True, null=True, verbose_name='تاريخ المراجعة')),
                ('decision_notes', models.TextField(blank=True, default='', verbose_name='ملاحظات الموافقة / الرفض')),
                ('created_at', models.DateTimeField(auto_now_add=True, verbose_name='تاريخ الطلب')),
                ('completed_at', models.DateTimeField(blank=True, null=True, verbose_name='تاريخ إنهاء التعديل')),
                ('plan', models.ForeignKey(
                    on_delete=django.db.models.deletion.CASCADE,
                    related_name='edit_requests',
                    to='activities.visitplan',
                    verbose_name='خطة الزيارات',
                )),
                ('requested_by', models.ForeignKey(
                    on_delete=django.db.models.deletion.PROTECT,
                    related_name='visit_plan_edit_requests',
                    to=settings.AUTH_USER_MODEL,
                    verbose_name='مقدم الطلب',
                )),
                ('reviewed_by', models.ForeignKey(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='reviewed_visit_plan_edit_requests',
                    to=settings.AUTH_USER_MODEL,
                    verbose_name='تمت المراجعة بواسطة',
                )),
            ],
            options={
                'verbose_name': 'طلب تعديل خطة زيارات',
                'verbose_name_plural': 'طلبات تعديل خطط الزيارات',
                'ordering': ['-created_at', '-id'],
            },
        ),
        migrations.AddConstraint(
            model_name='visitplaneditrequest',
            constraint=models.UniqueConstraint(
                condition=models.Q(('status', 'pending')),
                fields=('plan',),
                name='unique_pending_edit_req_per_plan',
            ),
        ),
        migrations.AlterModelOptions(
            name='visit',
            options={
                'ordering': ['-date', models.OrderBy(models.F('ended_at'), descending=True, nulls_last=True), '-serial_num'],
                'verbose_name': 'زيارة',
                'verbose_name_plural': 'الزيارات',
            },
        ),
        migrations.AddIndex(
            model_name='visit',
            index=models.Index(fields=['-date', '-ended_at'], name='visit_date_ended_idx'),
        ),
    ]
