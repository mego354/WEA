from django.db import migrations


def grant_hr_specialist_settings_perm(apps, schema_editor):
    """
    Additively grants `module:settings` + `settings:hr/manage` to the canonical
    `hr_specialist` role (when active & system-provisioned) so HR specialists can
    manage HR settings on `/home/settings/hr/` without receiving unrelated system
    settings permissions and without overwriting any other role's permissions.
    """
    from accounts.management.commands.sync_permissions import sync_registered_permissions

    db_alias = schema_editor.connection.alias
    perm_map, _, _ = sync_registered_permissions(apps=apps, db_alias=db_alias)

    Role = apps.get_model('accounts', 'Role')
    hr_role = Role.objects.using(db_alias).filter(name='hr_specialist', is_system=True).first()
    if not hr_role:
        return
    perms_to_add = [
        perm_map[c]
        for c in ('module:settings', 'settings:hr/manage')
        if c in perm_map
    ]
    if perms_to_add:
        hr_role.permissions.add(*perms_to_add)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0031_seed_backup_permissions'),
    ]

    operations = [
        migrations.RunPython(grant_hr_specialist_settings_perm, noop_reverse),
    ]
