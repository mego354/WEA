from django.db import migrations


NEW_GPS_PERMS = [
    ('activities:visits/bypass_gps_start_unplanned', 'تجاوز قيد المسافة عند بدء زيارة غير مخططة'),
    ('activities:visits/bypass_gps_start_planned', 'تجاوز قيد المسافة عند بدء زيارة مخططة'),
    ('activities:visits/bypass_gps_end', 'تجاوز قيد المسافة عند إنهاء الزيارة'),
]

OLD_GPS_PERMS = [
    'activities:visits/bypass_gps',
    'activities:visits/gps_request_exception',
]

REP_SCOPES = {
    'contacts': ('brick', 'brick'),
    'activities': ('own', 'own'),
    'sales': ('own', 'own'),
    'purchases': ('own', 'own'),
    'inventory': ('own', 'own'),
    'treasury': ('own', 'own'),
    'accounts': ('own', 'own'),
}


def migrate_gps_permissions_forward(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')
    RoleModuleScope = apps.get_model('accounts', 'RoleModuleScope')

    ct = ContentType.objects.filter(app_label='activities', model='visit').first()
    if not ct:
        ct, _ = ContentType.objects.get_or_create(app_label='activities', model='visit')

    new_perm_objs = {}
    for codename, name in NEW_GPS_PERMS:
        perm, created = Permission.objects.get_or_create(
            codename=codename,
            content_type=ct,
            defaults={'name': name},
        )
        if not created and perm.name != name:
            perm.name = name
            perm.save(update_fields=['name'])
        new_perm_objs[codename] = perm

    all_three = list(new_perm_objs.values())
    old_bypass_perm = Permission.objects.filter(codename='activities:visits/bypass_gps').first()

    # 1. Migrate existing roles that legitimately held bypass_gps (or superadmin/manager)
    #    Do NOT grant any GPS bypass to roles that only held legacy gps_request_exception (rep, medical_rep).
    for role in Role.objects.all():
        had_bypass = (
            role.name in ('superadmin', 'manager')
            or (old_bypass_perm is not None and role.permissions.filter(pk=old_bypass_perm.pk).exists())
        )
        if had_bypass:
            role.permissions.add(*all_three)

    # 2. Harden custom role `rep_bypass_gps` if present:
    #    - is_super = False (no SuperAdmin bypass)
    #    - match medical_rep permissions + all 3 GPS bypass permissions
    #    - match medical_rep module scopes (brick/own)
    rep_bypass_role = Role.objects.filter(name='rep_bypass_gps').first()
    if rep_bypass_role is not None:
        rep_bypass_role.is_super = False
        rep_bypass_role.is_area_manager = False
        rep_bypass_role.is_rep = True
        rep_bypass_role.is_sales_team = True
        rep_bypass_role.is_sub_area_bound = True
        rep_bypass_role.is_main_area_bound = False
        rep_bypass_role.can_hold_vault = True
        rep_bypass_role.has_sales_targets = True
        rep_bypass_role.save(update_fields=[
            'is_super', 'is_area_manager', 'is_rep', 'is_sales_team',
            'is_sub_area_bound', 'is_main_area_bound', 'can_hold_vault', 'has_sales_targets',
        ])

        med_rep_role = Role.objects.filter(name='medical_rep').first()
        if med_rep_role is not None:
            med_perms = list(
                med_rep_role.permissions.exclude(codename__in=OLD_GPS_PERMS)
            )
            rep_bypass_role.permissions.set(med_perms + all_three)
            # Copy medical_rep module scopes if present, else use canonical REP_SCOPES
            med_scopes = list(RoleModuleScope.objects.filter(role=med_rep_role))
            if med_scopes:
                for ms in med_scopes:
                    RoleModuleScope.objects.update_or_create(
                        role=rep_bypass_role,
                        module=ms.module,
                        defaults={'view_scope': ms.view_scope, 'manage_scope': ms.manage_scope},
                    )
            else:
                for mod, (vs, ms_val) in REP_SCOPES.items():
                    RoleModuleScope.objects.update_or_create(
                        role=rep_bypass_role,
                        module=mod,
                        defaults={'view_scope': vs, 'manage_scope': ms_val},
                    )
        else:
            rep_bypass_role.permissions.add(*all_three)
            for mod, (vs, ms_val) in REP_SCOPES.items():
                RoleModuleScope.objects.update_or_create(
                    role=rep_bypass_role,
                    module=mod,
                    defaults={'view_scope': vs, 'manage_scope': ms_val},
                )

    # 3. Cleanly remove obsolete legacy GPS permissions
    Permission.objects.filter(codename__in=OLD_GPS_PERMS).delete()


def migrate_gps_permissions_reverse(apps, schema_editor):
    Permission = apps.get_model('auth', 'Permission')
    ContentType = apps.get_model('contenttypes', 'ContentType')
    Role = apps.get_model('accounts', 'Role')

    ct, _ = ContentType.objects.get_or_create(app_label='activities', model='visit')
    old_bypass, _ = Permission.objects.get_or_create(
        codename='activities:visits/bypass_gps',
        content_type=ct,
        defaults={'name': 'تجاوز قيد المسافة (صلاحية مدير / مشرف)'},
    )
    Permission.objects.get_or_create(
        codename='activities:visits/gps_request_exception',
        content_type=ct,
        defaults={'name': 'طلب استثناء تجاوز المسافة الجغرافية (GBS)'},
    )
    new_codenames = [c for c, _ in NEW_GPS_PERMS]
    for role in Role.objects.filter(permissions__codename__in=new_codenames).distinct():
        role.permissions.add(old_bypass)
    Permission.objects.filter(codename__in=new_codenames).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0016_seed_phase2_new_permissions'),
        ('activities', '0030_visitplan_editing_copy_and_visit_ordering'),
    ]

    operations = [
        migrations.RunPython(
            migrate_gps_permissions_forward,
            migrate_gps_permissions_reverse,
        ),
    ]
