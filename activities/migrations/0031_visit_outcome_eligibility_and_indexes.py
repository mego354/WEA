from django.db import migrations, models
from django.db.models import F, Q


def backfill_outcome_keys_and_eligibility(apps, schema_editor):
    from activities.visit_outcome import (
        ELIGIBILITY_COUNTED,
        ELIGIBILITY_UNKNOWN,
        ELIGIBILITY_UNSUCCESSFUL,
        OUTCOME_SYSTEM_KEY,
        STATE_SUCCESSFUL,
        STATE_UNSUCCESSFUL,
        evaluate_visit_outcome_answer,
        question_has_outcome_options,
    )

    VisitTemplate = apps.get_model('activities', 'VisitTemplate')
    VisitTemplateQuestion = apps.get_model('activities', 'VisitTemplateQuestion')
    Visit = apps.get_model('activities', 'Visit')

    # 1. Tag outcome question per template with stable system_key='visit_outcome'
    outcome_q_by_template = {}
    for tpl in VisitTemplate.objects.all().order_by('id'):
        questions = list(VisitTemplateQuestion.objects.filter(template_id=tpl.id).order_by('order', 'id'))
        chosen = None
        for q in questions:
            if q.system_key == OUTCOME_SYSTEM_KEY:
                chosen = q
                break
        if chosen is None:
            for q in questions:
                if q.question_type == 'single_choice' and question_has_outcome_options(q.options):
                    chosen = q
                    break
        if chosen is None:
            for q in questions:
                if q.question_type == 'single_choice' and (
                    'نتيجة الزيارة' in (q.text_ar or '')
                    or 'visit outcome' in (q.text_en or '').lower()
                ):
                    chosen = q
                    break
        if chosen is not None:
            if chosen.system_key != OUTCOME_SYSTEM_KEY:
                chosen.system_key = OUTCOME_SYSTEM_KEY
                chosen.save(update_fields=['system_key'])
            outcome_q_by_template[tpl.id] = chosen

    # 2. Mark historical finished visits with empty questionnaire_answers & is_successful=False
    #    as outcome_eligibility='unsuccessful' WITHOUT fabricating or modifying questionnaire_answers.
    Visit.objects.filter(
        status='finished',
        is_successful=False,
    ).filter(
        Q(questionnaire_answers={}) | Q(questionnaire_answers__isnull=True)
    ).update(outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL)

    # 3. Evaluate all visits that have non-empty questionnaire_answers
    answered_qs = Visit.objects.exclude(
        Q(questionnaire_answers={}) | Q(questionnaire_answers__isnull=True)
    ).only('id', 'template_id', 'questionnaire_answers', 'outcome_eligibility')

    to_counted = []
    to_unsuccessful = []
    to_unknown = []

    for v in answered_qs.iterator(chunk_size=1000):
        ans = v.questionnaire_answers
        if not isinstance(ans, dict) or not ans:
            continue
        q = outcome_q_by_template.get(v.template_id)
        if q is None or str(q.id) not in ans:
            to_unknown.append(v.id)
            continue
        state = evaluate_visit_outcome_answer(ans.get(str(q.id)), question_options=q.options)
        if state == STATE_SUCCESSFUL:
            to_counted.append(v.id)
        elif state == STATE_UNSUCCESSFUL:
            to_unsuccessful.append(v.id)
        else:
            to_unknown.append(v.id)

    if to_counted:
        Visit.objects.filter(id__in=to_counted).update(outcome_eligibility=ELIGIBILITY_COUNTED)
    if to_unsuccessful:
        Visit.objects.filter(id__in=to_unsuccessful).update(outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL)
    if to_unknown:
        Visit.objects.filter(id__in=to_unknown).update(outcome_eligibility=ELIGIBILITY_UNKNOWN)


def reverse_backfill_outcome(apps, schema_editor):
    VisitTemplateQuestion = apps.get_model('activities', 'VisitTemplateQuestion')
    Visit = apps.get_model('activities', 'Visit')
    VisitTemplateQuestion.objects.filter(system_key='visit_outcome').update(system_key='')
    Visit.objects.exclude(outcome_eligibility='unknown').update(outcome_eligibility='unknown')


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0030_visitplan_editing_copy_and_visit_ordering'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='visit',
            options={
                'ordering': [
                    '-date',
                    F('ended_at').desc(nulls_last=True),
                    F('started_at').desc(nulls_last=True),
                    '-id',
                ],
                'verbose_name': 'زيارة',
                'verbose_name_plural': 'الزيارات',
            },
        ),
        migrations.AddField(
            model_name='visittemplatequestion',
            name='system_key',
            field=models.CharField(
                blank=True,
                db_index=True,
                default='',
                help_text='معرّف ثابت للسؤال (مثل visit_outcome) لربط التحليلات بغض النظر عن تعديل النص أو الترتيب.',
                max_length=50,
                verbose_name='المفتاح النظامي للسؤال',
            ),
        ),
        migrations.AddConstraint(
            model_name='visittemplatequestion',
            constraint=models.UniqueConstraint(
                condition=Q(('system_key', ''), _negated=True),
                fields=('template', 'system_key'),
                name='unique_template_question_system_key',
            ),
        ),
        migrations.AddField(
            model_name='visit',
            name='outcome_eligibility',
            field=models.CharField(
                choices=[
                    ('counted', 'محتسبة (زيارة ناجحة)'),
                    ('unsuccessful', 'غير محتسبة (زيارة غير ناجحة)'),
                    ('unknown', 'غير محددة (محتسبة افتراضياً)'),
                ],
                db_index=True,
                default='unknown',
                max_length=16,
                verbose_name='أهلية الاحتساب التحليلي',
            ),
        ),
        migrations.AddIndex(
            model_name='visit',
            index=models.Index(
                fields=['date', 'status', 'approval_status', 'outcome_eligibility'],
                name='visit_analytics_period_idx',
            ),
        ),
        migrations.AddIndex(
            model_name='visit',
            index=models.Index(
                fields=['contact', 'status', 'approval_status', 'outcome_eligibility', '-date'],
                name='visit_contact_last_qual_idx',
            ),
        ),
        migrations.RunPython(
            backfill_outcome_keys_and_eligibility,
            reverse_backfill_outcome,
        ),
    ]
