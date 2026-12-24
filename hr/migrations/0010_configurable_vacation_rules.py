from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('hr', '0009_attendance_leaves_penalties_working_period'),
    ]

    operations = [
        # HRSettings global vacation policy controls
        migrations.AddField(
            model_name='hrsettings',
            name='max_future_booking_days',
            field=models.PositiveIntegerField(
                blank=True, null=True,
                verbose_name='الحد الأقصى للتقديم المسبق للإجازة (أيام — فارغ = مفتوح)',
            ),
        ),
        migrations.AddField(
            model_name='hrsettings',
            name='allow_complementary_half_day_overlap',
            field=models.BooleanField(
                default=False,
                verbose_name='السماح بطلبين نصف يوم متكاملين (صباحي + مسائي) في نفس اليوم',
            ),
        ),
        migrations.AddField(
            model_name='hrsettings',
            name='lock_paid_leaves_in_finalized_payroll',
            field=models.BooleanField(
                default=False,
                verbose_name='قفل تعديل/إلغاء الإجازات المدفوعة ضمن فترة كشف مرتبات معتمد',
            ),
        ),
        migrations.AddField(
            model_name='hrsettings',
            name='require_rejection_reason',
            field=models.BooleanField(
                default=False,
                verbose_name='إلزام إدخال سبب عند رفض طلب الإجازة',
            ),
        ),
        migrations.AddField(
            model_name='hrsettings',
            name='require_cancellation_reason',
            field=models.BooleanField(
                default=False,
                verbose_name='إلزام إدخال سبب عند إلغاء طلب الإجازة',
            ),
        ),
        migrations.AddField(
            model_name='hrsettings',
            name='apply_rule_changes_to_pending_requests',
            field=models.BooleanField(
                default=False,
                verbose_name='إعادة تطبيق قيود الإجازات المحدثة على الطلبات المعلقة عند الاعتماد',
            ),
        ),
        # LeaveType per-type restriction controls
        migrations.AddField(
            model_name='leavetype',
            name='allow_half_day',
            field=models.BooleanField(default=True, verbose_name='السماح بإجازة نصف يوم'),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='min_days_per_request',
            field=models.DecimalField(
                blank=True, decimal_places=1, max_digits=4, null=True,
                verbose_name='الحد الأدنى لمدة الطلب (أيام)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='min_notice_days',
            field=models.PositiveSmallIntegerField(
                default=0, verbose_name='الحد الأدنى للإشعار المسبق قبل البداية (أيام)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='allow_backdated_requests',
            field=models.BooleanField(
                default=True, verbose_name='السماح بطلب إجازة بأثر رجعي (تاريخ سابق)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='max_backdate_days',
            field=models.PositiveSmallIntegerField(
                blank=True, null=True,
                verbose_name='الحد الأقصى للأثر الرجعي (أيام — فارغ = مفتوح)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='attachment_required_after_days',
            field=models.DecimalField(
                blank=True, decimal_places=1, max_digits=4, null=True,
                verbose_name='إلزام المرفق عند تجاوز المدة (أيام)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='requires_reason',
            field=models.BooleanField(default=False, verbose_name='إلزام إدخال سبب الإجازة'),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='allow_negative_balance',
            field=models.BooleanField(
                default=False, verbose_name='السماح بتجاوز الرصيد المتاح (رصيد سالب)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='max_negative_balance_days',
            field=models.DecimalField(
                blank=True, decimal_places=1, max_digits=5, null=True,
                verbose_name='الحد الأقصى للرصيد السالب المسموح (أيام)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='paid_percentage',
            field=models.DecimalField(
                decimal_places=2, default=Decimal('100.00'), max_digits=5,
                verbose_name='نسبة الأجر المدفوع (%)',
            ),
        ),
        migrations.AddField(
            model_name='leavetype',
            name='max_requests_per_year',
            field=models.PositiveSmallIntegerField(
                blank=True, null=True,
                verbose_name='الحد الأقصى لعدد الطلبات في السنة',
            ),
        ),
        # LeaveRequest policy snapshot + authorized override metadata
        migrations.AddField(
            model_name='leaverequest',
            name='policy_snapshot',
            field=models.JSONField(
                blank=True, default=dict,
                verbose_name='لقطة سياسات الإجازة وقت الطلب/الاعتماد',
            ),
        ),
        migrations.AddField(
            model_name='leaverequest',
            name='override_used',
            field=models.BooleanField(
                default=False, verbose_name='تم تجاوز قيود الإجازة بصلاحية',
            ),
        ),
        migrations.AddField(
            model_name='leaverequest',
            name='override_reason',
            field=models.TextField(
                blank=True, default='', verbose_name='سبب تجاوز قيود الإجازة',
            ),
        ),
    ]
