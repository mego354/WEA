from django.db import migrations


def normalize_options_forward(apps, schema_editor):
    """
    Normalize VisitTemplateQuestion.options across existing choice questions
    from bare strings or {'label': ...} dicts into canonical
    [{'value': str, 'text_ar': str, 'text_en': str}] dictionaries.
    """
    from activities.models import normalize_question_options

    db_alias = schema_editor.connection.alias
    VisitTemplateQuestion = apps.get_model('activities', 'VisitTemplateQuestion')
    qs = VisitTemplateQuestion.objects.using(db_alias).filter(
        question_type__in=('single_choice', 'multiple_choice')
    )
    for q in qs.iterator():
        raw = q.options
        normalized = normalize_question_options(raw)
        if normalized != raw:
            VisitTemplateQuestion.objects.using(db_alias).filter(pk=q.pk).update(options=normalized)


def normalize_options_reverse(apps, schema_editor):
    # Additive, lossless canonicalization — safe no-op on reverse.
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0034_stage1c_mysql_concurrency_and_sequences'),
    ]

    operations = [
        migrations.RunPython(normalize_options_forward, normalize_options_reverse),
    ]
