from django.db import migrations


TARGET_SLUGS = ('user-performance', 'customer-field-activity')


def add_unsuccessful_visits_section(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    for rd in ReportDefinition.objects.filter(slug__in=TARGET_SLUGS, is_builtin=True):
        sections = list(rd.enabled_sections or [])
        if 'unsuccessful_visits' not in sections:
            if 'visit_history' in sections:
                idx = sections.index('visit_history') + 1
                sections.insert(idx, 'unsuccessful_visits')
            elif 'coverage_list' in sections:
                idx = sections.index('coverage_list') + 1
                sections.insert(idx, 'unsuccessful_visits')
            else:
                sections.append('unsuccessful_visits')
            rd.enabled_sections = sections
            rd.save(update_fields=['enabled_sections'])


def remove_unsuccessful_visits_section(apps, schema_editor):
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')
    for rd in ReportDefinition.objects.filter(slug__in=TARGET_SLUGS, is_builtin=True):
        sections = [s for s in (rd.enabled_sections or []) if s != 'unsuccessful_visits']
        rd.enabled_sections = sections
        rd.save(update_fields=['enabled_sections'])


class Migration(migrations.Migration):

    dependencies = [
        ('reports', '0005_default_account_status_customer'),
    ]

    operations = [
        migrations.RunPython(add_unsuccessful_visits_section, remove_unsuccessful_visits_section),
    ]
