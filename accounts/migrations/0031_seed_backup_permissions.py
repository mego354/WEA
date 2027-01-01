from django.db import migrations


def seed_backup_permissions(apps, schema_editor):
    """
    Safely register settings:backups/{view,create,download} and grant them
    strictly to `superadmin` ONLY (never touching other roles).
    """
    from accounts.management.commands.sync_permissions import sync_registered_permissions

    db_alias = schema_editor.connection.alias
    perm_map, _, _ = sync_registered_permissions(apps=apps, db_alias=db_alias)

    Role = apps.get_model('accounts', 'Role')
    super_roles = list(Role.objects.using(db_alias).filter(name__in=('superadmin', 'SuperAdmin')))
    target_perms = [
        perm_map[c]
        for c in ('settings:backups/view', 'settings:backups/create', 'settings:backups/download')
        if c in perm_map
    ]
    for r in super_roles:
        if target_perms:
            r.permissions.add(*target_perms)


def noop_reverse(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0030_seed_warehouse_and_hr_roles'),
    ]

    operations = [
        migrations.RunPython(seed_backup_permissions, noop_reverse),
    ]
