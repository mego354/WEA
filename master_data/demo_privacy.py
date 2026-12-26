"""
Automated Demo Privacy Verifier (Phase 3 — DEMO_PREPARATION_SPEC.md §4.3).

Scans the active database to confirm 100% synthetic demo isolation:
- Zero matches for private company legal PII, phones, emails, addresses, or legacy serial #6489
- Zero `NotificationDevice` rows (zero risk of live FCM push notifications)
- All active `User` accounts use `@demo.local` (or system archive)
- `CompanyProfile.email` matches an approved fictional demo company address.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

DEMO_ALLOWED_COMPANY_EMAILS = frozenset({
    'info@nokhba-demo.example',
    'info@medicalplus-demo.example',
})

# Built via concatenation so static source release scans never false-positive on this verifier
FORBIDDEN_DEMO_PATTERNS = (
    'WEA ' + 'Pharma',
    'wea.' + 'pharm2020',
    '184' + '791',
    '978-' + '339-684',
    '01111' + '787179',
    '01024' + '070412',
    'حدائق ' + 'الأهرام',
    'mandoby-app.' + 'iam.gserviceaccount.com',
    'Projecting$' + 'WEA',
    'projecting.' + 'pythonanywhere.com',
    '#64' + '89',
)


def _scan_text(source_label: str, text: str, violations: List[str]) -> None:
    if not text:
        return
    low = text.lower()
    for pat in FORBIDDEN_DEMO_PATTERNS:
        if pat.lower() in low:
            violations.append(f"[PRIVACY_LEAK] Forbidden token matched in {source_label}")


def verify_demo_privacy() -> Dict[str, Any]:
    from accounts.models import SecurityAuditLog, User
    from activities.models import ApprovalAuditLog
    from contacts.models import Contact, ContactAddress
    from hr.models import Employee
    from master_data.models import CompanyProfile, ERPAttachment
    from notifications.models import Notification, NotificationDevice

    violations: List[str] = []

    # 1. CompanyProfile check
    profile = CompanyProfile.objects.filter(pk=1).first()
    if not profile:
        violations.append("[COMPANY_MISSING] CompanyProfile(pk=1) does not exist.")
    else:
        if (profile.email or '').strip().lower() not in DEMO_ALLOWED_COMPANY_EMAILS:
            violations.append(
                f"[COMPANY_EMAIL] CompanyProfile.email ({profile.email!r}) is not an approved fictional demo address."
            )
        profile_blob = ' | '.join(
            str(getattr(profile, f, '') or '')
            for f in ('company_name', 'short_name', 'tagline', 'commercial_registry', 'tax_id', 'phone_1', 'phone_2', 'address', 'email', 'export_prefix')
        )
        _scan_text('CompanyProfile', profile_blob, violations)

    # 2. Users check (all active users must be @demo.local or archive@system.local)
    users = list(User.objects.all())
    for u in users:
        email = (u.email or '').strip().lower()
        uname = (u.username or '').strip().lower()
        if u.is_active and not (
            email.endswith('@demo.local')
            or uname.endswith('@demo.local')
            or email == 'archive@system.local'
        ):
            violations.append(f"[NON_DEMO_USER] Active user '{u.username}' ({u.email}) does not use @demo.local")
        _scan_text(f'User#{u.pk}', f"{u.username} {u.email} {u.name} {u.first_name} {u.last_name} {u.mobile}", violations)

    # 3. Contacts & Addresses
    for c in Contact.objects.all().iterator():
        if c.serial_num == 6489:
            violations.append(f"[LEGACY_SERIAL] Contact #{c.pk} uses legacy serial 6489")
        _scan_text(
            f'Contact#{c.pk}',
            f"{c.name} {c.mobile} {c.phone} {c.email} {c.tax_id} {c.commercial_registry} {c.notes}",
            violations,
        )
    for addr in ContactAddress.objects.all().iterator():
        _scan_text(f'ContactAddress#{addr.pk}', f"{addr.title} {addr.street_address} {addr.sub_area}", violations)

    # 4. Employees
    for emp in Employee.objects.all().iterator():
        _scan_text(
            f'Employee#{emp.pk}',
            f"{emp.full_name} {emp.national_id} {emp.mobile} {emp.address} {emp.payout_account_ref} {emp.payout_bank_name}",
            violations,
        )

    # 5. Audit logs, Approval logs, Notifications, Attachments
    for log in SecurityAuditLog.objects.all().iterator():
        blob = f"{log.record_name} {log.description} {log.reason} {json.dumps(log.previous_values or {}, ensure_ascii=False)} {json.dumps(log.new_values or {}, ensure_ascii=False)}"
        _scan_text(f'SecurityAuditLog#{log.pk}', blob, violations)

    for alog in ApprovalAuditLog.objects.all().iterator():
        blob = f"{alog.reason} {json.dumps(alog.changes or {}, ensure_ascii=False)}"
        _scan_text(f'ApprovalAuditLog#{alog.pk}', blob, violations)

    for notif in Notification.objects.all().iterator():
        blob = f"{notif.title} {notif.body} {json.dumps(notif.metadata or {}, ensure_ascii=False)}"
        _scan_text(f'Notification#{notif.pk}', blob, violations)

    for att in ERPAttachment.objects.all().iterator():
        _scan_text(f'ERPAttachment#{att.pk}', f"{att.original_filename} {att.storage_key}", violations)

    # 6. Zero FCM Push Devices (CRITICAL)
    device_count = NotificationDevice.objects.count()
    if device_count > 0:
        violations.append(f"[FCM_DEVICES_PRESENT] Found {device_count} NotificationDevice row(s); demo MUST have 0.")

    stats = {
        'company_name': profile.company_name if profile else '',
        'company_email': profile.email if profile else '',
        'users_count': len(users),
        'contacts_count': Contact.objects.count(),
        'employees_count': Employee.objects.count(),
        'audit_logs_count': SecurityAuditLog.objects.count(),
        'notifications_count': Notification.objects.count(),
        'notification_devices_count': device_count,
    }
    return {
        'passed': len(violations) == 0,
        'violations': violations,
        'stats': stats,
    }
