from django.db import migrations


NEW_PERMISSIONS = [
    ('treasury:vaults/settle', 'تصفير رصيد الخزنة (تسوية رصيد إلى صفر)', 'treasury', 'vault'),
    ('contacts:contacts/manage_gold', 'تعيين أو إلغاء تصنيف الحساب الذهبي (Gold)', 'contacts', 'contact'),
    ('activities:planned/copy', 'نسخ خطة زيارات مستخدم آخر ضمن النطاق المصرح به', 'activities', 'visit'),
]


def seed_phase2_new_permissions_forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    super_roles = list(Role.objects.filter(name__in=['superadmin', 'SuperAdmin']))

    for codename, label, app_label, model_name in NEW_PERMISSIONS:
        ct, _ = ContentType.objects.get_or_create(app_label=app_label, model=model_name)
        perm_obj, _ = Permission.objects.update_or_create(
            codename=codename,
            defaults={
                'name': label,
                'content_type': ct,
            },
        )
        # Confirmed Decision 3: Seed strictly to superadmin only; preserve all existing role configs.
        for role in super_roles:
            role.permissions.add(perm_obj)


def seed_phase2_new_permissions_backward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    codenames = [c for c, _, _, _ in NEW_PERMISSIONS]
    Permission.objects.filter(codename__in=codenames).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0015_seed_vault_balance_exceeding_permission'),
    ]

    operations = [
        migrations.RunPython(
            seed_phase2_new_permissions_forward,
            seed_phase2_new_permissions_backward,
        ),
    ]
