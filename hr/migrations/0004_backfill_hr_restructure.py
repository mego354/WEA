from django.db import migrations


def backfill_hr_restructure(apps, schema_editor):
    Employee = apps.get_model('hr', 'Employee')
    EmployeeBranchAssignment = apps.get_model('hr', 'EmployeeBranchAssignment')
    EmployeeBranchHistory = apps.get_model('hr', 'EmployeeBranchHistory')
    AttendanceRecord = apps.get_model('hr', 'AttendanceRecord')
    PayrollEntry = apps.get_model('hr', 'PayrollEntry')

    # 1. Backfill Employee.role from linked user.role and Employee.assigned_branch from EmployeeBranchAssignment
    for emp in Employee.objects.select_related('user').all():
        updated = []
        if emp.role_id is None and emp.user_id and getattr(emp.user, 'role_id', None):
            emp.role_id = emp.user.role_id
            updated.append('role_id')

        if emp.assigned_branch_id is None:
            primary_ba = (
                EmployeeBranchAssignment.objects.filter(employee_id=emp.pk)
                .order_by('-is_primary', 'id')
                .first()
            )
            if primary_ba:
                emp.assigned_branch_id = primary_ba.branch_id
                updated.append('assigned_branch_id')
                if not EmployeeBranchHistory.objects.filter(employee_id=emp.pk).exists():
                    EmployeeBranchHistory.objects.create(
                        employee_id=emp.pk,
                        previous_branch_id=None,
                        new_branch_id=primary_ba.branch_id,
                        reason='ترحيل الفرع المخصص الحالي تلقائياً',
                        changed_by_id=primary_ba.assigned_by_id,
                    )

        if updated:
            emp.save(update_fields=updated)

    # 2. Backfill AttendanceRecord.assigned_branch_snapshot
    for att in AttendanceRecord.objects.select_related('employee').filter(assigned_branch_snapshot__isnull=True):
        snap_id = att.check_in_branch_id or (att.employee.assigned_branch_id if att.employee else None)
        if snap_id:
            att.assigned_branch_snapshot_id = snap_id
            att.save(update_fields=['assigned_branch_snapshot_id'])

    # 3. Backfill PayrollEntry structured breakdown fields (preserving gross/deductions/net untouched)
    for pe in PayrollEntry.objects.select_related('employee').all():
        changed = []
        if pe.incentives_bonuses and pe.rewards_amount == 0 and pe.target_incentives_amount == 0 and pe.manual_bonuses_amount == 0:
            pe.manual_bonuses_amount = pe.incentives_bonuses
            changed.append('manual_bonuses_amount')
        if pe.other_deductions and pe.penalties_amount == 0 and pe.absence_unpaid_deduction_amount == 0 and pe.manual_deductions_amount == 0:
            pe.absence_unpaid_deduction_amount = pe.other_deductions
            changed.append('absence_unpaid_deduction_amount')
        if pe.branch_snapshot_id is None and pe.employee and pe.employee.assigned_branch_id:
            pe.branch_snapshot_id = pe.employee.assigned_branch_id
            changed.append('branch_snapshot_id')
        if pe.role_snapshot_id is None and pe.employee and pe.employee.role_id:
            pe.role_snapshot_id = pe.employee.role_id
            changed.append('role_snapshot_id')
        if changed:
            pe.save(update_fields=changed)


class Migration(migrations.Migration):
    dependencies = [
        ('hr', '0003_hr_financials_restructure'),
    ]

    operations = [
        migrations.RunPython(backfill_hr_restructure, migrations.RunPython.noop),
    ]
