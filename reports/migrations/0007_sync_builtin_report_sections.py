from django.db import migrations


def sync_builtin_report_sections(apps, schema_editor):
    """
    Ensure built-in Performance / Coverage / Customer Card reports consistently include
    unsuccessful completed visits (`unsuccessful_visits`) and full visit history
    (`visit_history`) across all environments (local & production).
    """
    ReportDefinition = apps.get_model('reports', 'ReportDefinition')

    required_by_slug = {
        'user-performance': ('visit_history', 'unsuccessful_visits'),
        'account-status': ('unsuccessful_visits',),
        'customer-field-activity': ('visit_history', 'unsuccessful_visits'),
    }

    for slug, needed_keys in required_by_slug.items():
        rd = ReportDefinition.objects.filter(slug=slug, is_builtin=True).first()
        if not rd:
            continue
        sections = list(rd.enabled_sections or [])
        changed = False
        for key in needed_keys:
            if key in sections:
                continue
            if key == 'visit_history':
                if 'coverage_list' in sections:
                    sections.insert(sections.index('coverage_list') + 1, key)
                elif 'unsuccessful_visits' in sections:
                    sections.insert(sections.index('unsuccessful_visits'), key)
                else:
                    sections.append(key)
            elif key == 'unsuccessful_visits':
                if 'visit_history' in sections:
                    sections.insert(sections.index('visit_history') + 1, key)
                elif 'coverage_list' in sections:
                    sections.insert(sections.index('coverage_list') + 1, key)
                else:
                    sections.append(key)
            changed = True
        if changed:
            rd.enabled_sections = sections
            rd.save(update_fields=['enabled_sections'])


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('reports', '0006_add_unsuccessful_visits_section'),
    ]

    operations = [
        migrations.RunPython(sync_builtin_report_sections, noop_reverse),
    ]
