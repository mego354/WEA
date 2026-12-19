"""
Repair posted SalesOrders that have no customer-ledger debit row.

Detection reuses ``sales.services.find_existing_sales_order_transaction`` (FK first, then the
bounded legacy description-token fallback), so it matches exactly how the app itself decides
whether an order is already on the ledger.

Defaults to dry-run (zero writes). Use ``--apply`` to create the missing debit
``CustomerTransaction`` rows. Each repair is atomic per order, idempotent (re-running finds
nothing), recalculates the account ledger/balance via ``CustomerAccountService`` and writes a
``SecurityAuditLog`` entry. Cash/vault/stock/GL are NOT touched.

    python manage.py repair_missing_sales_ledger                      # dry run
    python manage.py repair_missing_sales_ledger --customer-id 88981  # dry run, one customer
    python manage.py repair_missing_sales_ledger --apply
"""
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from sales.models import CustomerAccount, CustomerTransaction, SalesOrder
from sales.services import CustomerAccountService, find_existing_sales_order_transaction

EXCLUDED_STATUSES = ('cancelled', 'rejected', 'pending', 'draft')


def find_orders_missing_ledger(customer_id=None):
    qs = (
        SalesOrder.objects.filter(financial_posted=True, grand_total__gt=0)
        .exclude(status__in=EXCLUDED_STATUSES)
        .select_related('customer')
        .order_by('order_date', 'id')
    )
    if customer_id:
        qs = qs.filter(customer_id=customer_id)
    missing = []
    for order in qs.iterator(chunk_size=500):
        if not find_existing_sales_order_transaction(order):
            missing.append(order)
    return missing


def repair_order(order, user=None):
    """Create the missing debit row for one order. Returns the new tx, or None if already present."""
    with transaction.atomic():
        account = CustomerAccount.get_or_create_for_customer(order.customer)
        account = CustomerAccount.objects.select_for_update().get(pk=account.pk)
        if find_existing_sales_order_transaction(order, account=account):
            return None
        previous = account.current_balance
        tx = CustomerTransaction.objects.create(
            account=account,
            sales_order=order,
            transaction_type='debit',
            reason='sales',
            transaction_date=order.order_date,
            due_date=order.due_date,
            debit=order.grand_total,
            credit=Decimal('0.00'),
            running_balance=Decimal('0.00'),  # recomputed below
            description=f"sales #{(order.order_number or '').lstrip('#')}",
            created_by=user,
        )
        new_balance = CustomerAccountService.recalculate_account_ledger(account)
        account.refresh_from_db()
        CustomerAccountService.sync_account_due_balances(account)

        from accounts.services import AuditLogService
        AuditLogService.log(
            action='create',
            action_type='CUSTOMER_LEDGER_BACKFILLED',
            module='sales',
            actor=user,
            record_id=order.pk,
            record_name=f"أمر بيع {order.order_number}",
            description=(
                f"إضافة قيد مدين مفقود لأمر البيع {order.order_number} ({order.grand_total:,.2f} ج.م) "
                f"على حساب العميل {order.customer.name} (حركة #{tx.serial}) - بدون تأثير على الخزن/المخزون"
            ),
            previous_values={'current_balance': str(previous)},
            new_values={'current_balance': str(new_balance), 'transaction_serial': tx.serial},
            reason='repair_missing_sales_ledger',
        )
        return tx


class Command(BaseCommand):
    help = 'Create missing customer-ledger debit rows for posted sales orders (dry-run by default).'

    def add_arguments(self, parser):
        parser.add_argument('--apply', action='store_true', help='Write changes (default is dry-run).')
        parser.add_argument('--customer-id', type=int, default=None)

    def handle(self, *args, **opts):
        apply = opts['apply']
        missing = find_orders_missing_ledger(opts['customer_id'])
        total = sum((o.grand_total for o in missing), Decimal('0.00'))
        self.stdout.write(f"Orders missing ledger rows: {len(missing)} | total {total:,.2f} EGP")
        for o in missing:
            self.stdout.write(
                f"  {o.order_number:>10}  customer={o.customer_id}  {o.order_date}  {o.grand_total:>12,.2f}"
            )
        if not apply:
            self.stdout.write(self.style.WARNING('DRY RUN - nothing written. Re-run with --apply.'))
            return
        created = 0
        for o in missing:
            if repair_order(o):
                created += 1
        remaining = len(find_orders_missing_ledger(opts['customer_id']))
        self.stdout.write(self.style.SUCCESS(f"Created {created} ledger rows. Still missing: {remaining}"))
