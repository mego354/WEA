from decimal import Decimal

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RoleModuleScope, User
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import Area
from sales.models import CustomerAccount, CustomerTransaction, SalesOrder
from sales.services import CustomerAccountService


class CustomerLedgerAndAccountsFixesTests(TestCase):
    def setUp(self):
        from accounts.management.commands.sync_permissions import sync_registered_permissions
        sync_registered_permissions()
        self.area = Area.objects.create(name="Cairo-CL", code="CAI-CL")
        self.brick = Area.objects.create(name="Nasr-CL", code="NASR-CL", parent=self.area)

        self.rep_role = Role.objects.create(name="rep_own_cl", is_super=False, is_active=True)
        self.rep_role.permissions.set(
            Permission.objects.filter(
                codename__in=[
                    "module:sales",
                    "sales:customers/accounting",
                    "sales:customers/transactions",
                    "sales:orders/view",
                ]
            )
        )
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role,
            module="sales",
            defaults={"view_scope": "own", "manage_scope": "own"},
        )

        self.rep = User.objects.create_user(username="rep_cl", password="Password123!", role=self.rep_role)
        self.rep.assigned_areas.add(self.brick)
        self.admin = User.objects.create_user(username="admin_cl", password="Password123!", is_superuser=True)

        self.customer = Contact.objects.create(
            name="Customer CL",
            is_customer=True,
            status="customer",
            account_type="Pharmacy",
            area=self.area,
            brick=self.brick,
            created_by=self.rep,
        )
        self.account = CustomerAccount.get_or_create_for_customer(self.customer)
        self.account.current_balance = Decimal("9999.00")  # Intentionally drifted cached balance
        self.account.save(update_fields=["current_balance"])
        self.wh = Warehouse.objects.create(name="WH-CL", assigned_user=self.admin, is_active=True)

        # Create 3 sales orders by rep to trigger potential reverse-FK join multiplication if not deduplicated
        for _ in range(3):
            SalesOrder.objects.create(
                customer=self.customer,
                source_warehouse=self.wh,
                status="invoiced",
                grand_total=Decimal("100.00"),
                created_by=self.rep,
            )

        today = timezone.localdate()
        # Transaction 1: imported (created_by=None), debit 500
        self.tx1 = CustomerTransaction.objects.create(
            account=self.account,
            transaction_type="debit",
            reason="sales",
            transaction_date=today,
            debit=Decimal("500.00"),
            credit=Decimal("0.00"),
            running_balance=Decimal("123.00"),  # Intentionally drifted cached running_balance
            description="Invoice 1",
            created_by=None,
        )
        # Transaction 2: collection by admin (created_by=self.admin), credit 200
        self.tx2 = CustomerTransaction.objects.create(
            account=self.account,
            transaction_type="credit",
            reason="collection",
            transaction_date=today,
            debit=Decimal("0.00"),
            credit=Decimal("200.00"),
            running_balance=Decimal("999.00"),  # Intentionally drifted cached running_balance
            description="Collection 1",
            created_by=self.admin,
        )
        # Transaction 3: invoice by rep (created_by=self.rep), debit 150 -> true final balance = 450.00
        self.tx3 = CustomerTransaction.objects.create(
            account=self.account,
            transaction_type="debit",
            reason="sales",
            transaction_date=today,
            debit=Decimal("150.00"),
            credit=Decimal("0.00"),
            running_balance=Decimal("888.00"),  # Intentionally drifted cached running_balance
            description="Invoice 2",
            created_by=self.rep,
        )

    def test_customer_transactions_shows_all_customer_rows_for_own_scope_with_continuous_balances(self):
        self.client.force_login(self.rep)
        resp = self.client.get(reverse("customer_transactions_list"), {"customer_id": self.customer.id})
        self.assertEqual(resp.status_code, 200)

        # All 3 transactions must be visible (including created_by=None and created_by=admin!)
        txs = list(resp.context["transactions"])
        self.assertEqual(len(txs), 3)
        self.assertEqual(resp.context["stats"]["total_count"], 3)
        self.assertEqual(resp.context["stats"]["total_debit"], Decimal("650.00"))
        self.assertEqual(resp.context["stats"]["total_credit"], Decimal("200.00"))
        self.assertEqual(resp.context["stats"]["net_balance"], Decimal("450.00"))

        # Ordered newest first (-serial, -id): tx3 (450) -> tx2 (300) -> tx1 (500)
        self.assertEqual([t.id for t in txs], [self.tx3.id, self.tx2.id, self.tx1.id])
        self.assertEqual(txs[0].display_running_balance, Decimal("450.00"))
        self.assertEqual(txs[1].display_running_balance, Decimal("300.00"))
        self.assertEqual(txs[2].display_running_balance, Decimal("500.00"))

    def test_customer_accounts_reflects_exact_ledger_balance_without_join_multiplication(self):
        self.client.force_login(self.rep)
        resp = self.client.get(reverse("accounting_customers_list"))
        self.assertEqual(resp.status_code, 200)

        # Must count 1 customer (not 3 from the 3 SalesOrders join!) and show exact 450.00 (not drifted 9999.00)
        stats = resp.context["stats"]
        self.assertEqual(stats["total_customers"], 1)
        self.assertEqual(stats["total_receivable"], Decimal("450.00"))
        self.assertEqual(stats["net_balance"], Decimal("450.00"))

        accounts = list(resp.context["accounts"])
        self.assertEqual(len(accounts), 1)
        self.assertEqual(accounts[0].effective_balance, Decimal("450.00"))

    def test_recalculate_account_ledger_repairs_drifted_balances(self):
        new_bal = CustomerAccountService.recalculate_account_ledger(self.account)
        self.assertEqual(new_bal, Decimal("450.00"))
        self.account.refresh_from_db()
        self.tx1.refresh_from_db()
        self.tx2.refresh_from_db()
        self.tx3.refresh_from_db()
        self.assertEqual(self.account.current_balance, Decimal("450.00"))
        self.assertEqual(self.tx1.running_balance, Decimal("500.00"))
        self.assertEqual(self.tx2.running_balance, Decimal("300.00"))
        self.assertEqual(self.tx3.running_balance, Decimal("450.00"))
