"""
Safe, audited, idempotent management command to activate inactive supplier contacts.

Usage:
    python manage.py activate_suppliers                 # Dry-run (default)
    python manage.py activate_suppliers --apply         # Apply to all inactive suppliers
    python manage.py activate_suppliers --ids 35835,36029 --apply
"""
from django.core.management.base import BaseCommand
from django.db import transaction
from accounts.services import AuditLogService
from contacts.models import Contact


class Command(BaseCommand):
    help = "Activate inactive supplier contacts (status='customer') safely with audit logging. Dry-run by default."

    def add_arguments(self, parser):
        parser.add_argument(
            '--apply',
            action='store_true',
            help='Persist changes to the database (without this flag, runs in dry-run mode).',
        )
        parser.add_argument(
            '--ids',
            type=str,
            default='',
            help='Optional comma-separated list of specific supplier Contact IDs to activate.',
        )

    def handle(self, *args, **options):
        apply_changes = options['apply']
        raw_ids = (options.get('ids') or '').strip()

        qs = Contact.objects.filter(is_supplier=True).order_by('id')
        if raw_ids:
            target_ids = [int(x.strip()) for x in raw_ids.split(',') if x.strip().isdigit()]
            qs = qs.filter(id__in=target_ids)

        to_activate = []
        already_active = []
        for supplier in qs:
            if supplier.status == 'inactive':
                to_activate.append(supplier)
            else:
                already_active.append(supplier)

        mode_label = "APPLY" if apply_changes else "DRY-RUN"
        self.stdout.write(f"[{mode_label}] Suppliers evaluated: {len(to_activate) + len(already_active)}")
        self.stdout.write(f"[{mode_label}] Already active (skipped): {len(already_active)}")
        self.stdout.write(f"[{mode_label}] Inactive to activate: {len(to_activate)}")

        for s in to_activate:
            self.stdout.write(
                f"  - ID={s.id} | name={s.name} | is_supplier={s.is_supplier} | is_customer={s.is_customer} | status={s.status} -> customer"
            )

        if not apply_changes or not to_activate:
            if not apply_changes:
                self.stdout.write(self.style.WARNING("Dry-run complete. Re-run with --apply to persist changes."))
            else:
                self.stdout.write(self.style.SUCCESS("No inactive suppliers found. Nothing to update."))
            return

        activated_ids = []
        with transaction.atomic():
            for s in Contact.objects.select_for_update().filter(id__in=[x.id for x in to_activate]).order_by('id'):
                if s.status != 'inactive' or not s.is_supplier:
                    continue
                s.status = 'customer'
                s.save(update_fields=['status', 'updated_at'])
                activated_ids.append(s.id)

            AuditLogService.log(
                action_type='CONTACT_UPDATED',
                module='contacts',
                actor=None,
                record_type='Contact',
                record_name='Bulk Supplier Activation',
                description=f"تفعيل {len(activated_ids)} مورد غير نشط (IDs: {', '.join(map(str, activated_ids))})",
                old_values={'status': 'inactive', 'count': len(activated_ids)},
                new_values={'status': 'customer', 'activated_ids': activated_ids},
            )

        self.stdout.write(
            self.style.SUCCESS(f"Activated {len(activated_ids)} supplier(s) safely: {activated_ids}")
        )
