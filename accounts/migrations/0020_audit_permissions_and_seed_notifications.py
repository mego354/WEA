from django.db import migrations


NEW_SUPERADMIN_PERMISSIONS = [
    ('sales:collections/edit', 'تعديل سند تحصيل عميل'),
    ('sales:collections/delete', 'حذف سند تحصيل عميل وعكس أثره'),
    ('inventory:memos/edit', 'تعديل إذن مخزني يدوي'),
    ('inventory:memos/reverse', 'عكس وإلغاء إذن مخزني يدوي'),
    ('inventory:memos/delete', 'حذف إذن مخزني يدوي وعكس أثره'),
]

NOTIFICATION_BASE_PERMS = [
    ('module:notifications', 'الوصول إلى موديول الإشعارات والتنبيهات المركزية'),
    ('notifications:notifications/view', 'عرض وقراءة الإشعارات الواردة'),
]

OBSOLETE_ERP_PERMISSIONS = [
    # 7 orphaned legacy rows previously left in DB
    'settings:syncData/manage',
    'treasury:payment_requests/approve',
    'treasury:payment_requests/create',
    'treasury:payment_requests/execute',
    'treasury:payment_requests/export',
    'treasury:payments/requests',
    'treasury:vaults/transactions',
    # 7 pruned misleading/unused ERP permissions from Role Settings audit
    'system:rbac/manage',
    'settings:rbac/view',
    'settings:rbac/export',
    'notifications:rules/manage',
    'notifications:devices/manage',
    'settings:contactsUdf/manage',
    'treasury:reports/view',
]


def apply_permission_audit(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    role_ct, _ = ContentType.objects.get_or_create(app_label='accounts', model='role')

    # 1. Create the 5 new permissions and assign strictly to superadmin only
    new_perm_objs = []
    for codename, name in NEW_SUPERADMIN_PERMISSIONS:
        perm, _ = Permission.objects.get_or_create(
            codename=codename,
            defaults={'name': name[:255], 'content_type': role_ct},
        )
        if perm.name != name[:255]:
            perm.name = name[:255]
            perm.save(update_fields=['name'])
        new_perm_objs.append(perm)

    superadmin_roles = Role.objects.filter(name__iexact='superadmin')
    for sr in superadmin_roles:
        sr.permissions.add(*new_perm_objs)

    # 2. Ensure notifications base permissions exist and are seeded to active canonical roles
    notif_perm_objs = []
    for codename, name in NOTIFICATION_BASE_PERMS:
        perm, _ = Permission.objects.get_or_create(
            codename=codename,
            defaults={'name': name[:255], 'content_type': role_ct},
        )
        notif_perm_objs.append(perm)

    canonical_roles = Role.objects.filter(
        name__in=['superadmin', 'manager', 'accountant', 'rep', 'medical_rep']
    )
    for role in canonical_roles:
        role.permissions.add(*notif_perm_objs)

    # 3. Safely remove obsolete ERP-only permissions (never touching Django built-in permissions)
    obsolete_qs = Permission.objects.filter(codename__in=OBSOLETE_ERP_PERMISSIONS)
    for perm in obsolete_qs:
        for role in Role.objects.filter(permissions=perm):
            role.permissions.remove(perm)
    obsolete_qs.delete()


def reverse_permission_audit(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    Role = apps.get_model('accounts', 'Role')
    new_codes = [c for c, _ in NEW_SUPERADMIN_PERMISSIONS]
    qs = Permission.objects.filter(codename__in=new_codes)
    for perm in qs:
        for role in Role.objects.filter(permissions=perm):
            role.permissions.remove(perm)
    qs.delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0019_delete_usermodulescope'),
    ]

    operations = [
        migrations.RunPython(apply_permission_audit, reverse_permission_audit),
    ]
