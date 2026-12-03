from decimal import Decimal
import io
import openpyxl

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog
from master_data.models import Area
from treasury.models import Vault, VaultTransaction
from treasury.services import TreasuryService, reverse_vault_transaction

User = get_user_model()


class VaultZeroBalanceSettlementTests(TestCase):
    """Comprehensive tests for Requirement A: Vault Zero-Balance Settlement & عجز display."""

    def setUp(self):
        self.superadmin_role, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام', 'is_super': True},
        )
        self.accountant_role, _ = Role.objects.get_or_create(
            name='test_accountant_settle',
            defaults={'display_name': 'محاسب اختبار'},
        )
        self.settle_role, _ = Role.objects.get_or_create(
            name='test_settler_role',
            defaults={'display_name': 'مسوي خزائن'},
        )
        self.own_settle_role, _ = Role.objects.get_or_create(
            name='test_own_settler_role',
            defaults={'display_name': 'مسوي خزنته فقط'},
        )

        # Grant base treasury perms
        base_treasury_perms = list(Permission.objects.filter(codename__in=[
            'module:treasury',
            'treasury:vaults/list',
            'treasury:vaults/view',
            'treasury:vaults/edit',
            'treasury:transactions/list',
            'treasury:transactions/export',
            'treasury:transactions/reverse',
        ]))
        settle_perm = Permission.objects.get(codename='treasury:vaults/settle')

        self.superadmin_role.permissions.add(*base_treasury_perms, settle_perm)
        self.accountant_role.permissions.set(base_treasury_perms)
        self.settle_role.permissions.set(base_treasury_perms + [settle_perm])
        self.own_settle_role.permissions.set(base_treasury_perms + [settle_perm])

        RoleModuleScope.objects.update_or_create(
            role=self.accountant_role, module='treasury',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.settle_role, module='treasury',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.own_settle_role, module='treasury',
            defaults={'view_scope': 'own', 'manage_scope': 'own'},
        )

        self.superadmin = User.objects.create_superuser(
            username='sa_settle@wea.com',
            email='sa_settle@wea.com',
            password='Password123!',
            role=self.superadmin_role,
        )
        self.accountant = User.objects.create_user(
            username='acc_settle@wea.com',
            email='acc_settle@wea.com',
            password='Password123!',
            role=self.accountant_role,
        )
        self.settler = User.objects.create_user(
            username='settler@wea.com',
            email='settler@wea.com',
            password='Password123!',
            role=self.settle_role,
        )
        self.own_settler = User.objects.create_user(
            username='own_settler@wea.com',
            email='own_settler@wea.com',
            password='Password123!',
            role=self.own_settle_role,
        )

        self.vault_pos = Vault.objects.create(
            name='خزينة رصيد موجب',
            vault_type='cash',
            current_balance=Decimal('1500.50'),
            assigned_user=self.own_settler,
            is_active=True,
        )
        self.vault_neg = Vault.objects.create(
            name='خزينة عجز سالب',
            vault_type='cash',
            current_balance=Decimal('-9994.00'),
            assigned_user=self.settler,
            is_active=True,
        )
        self.vault_zero = Vault.objects.create(
            name='خزينة صفرية',
            vault_type='cash',
            current_balance=Decimal('0.00'),
            is_active=True,
        )

    def test_initial_permission_seeding_superadmin_only(self):
        """Decision 3: treasury:vaults/settle is seeded strictly to superadmin only."""
        for role_name in ('manager', 'accountant', 'rep', 'medical_rep'):
            role = Role.objects.filter(name=role_name).first()
            if role:
                self.assertFalse(
                    role.permissions.filter(codename='treasury:vaults/settle').exists(),
                    f"Role {role_name} must NOT have treasury:vaults/settle seeded by default.",
                )
        sa = Role.objects.filter(name='superadmin').first()
        self.assertIsNotNone(sa)
        self.assertTrue(sa.permissions.filter(codename='treasury:vaults/settle').exists())

    def test_settle_positive_balance_to_zero(self):
        tx, prev_bal = TreasuryService.settle_vault_to_zero(
            vault=self.vault_pos,
            reason_note='جرد نهاية الشهر وتسوية العهدة',
            user=self.settler,
        )
        self.assertEqual(prev_bal, Decimal('1500.50'))
        self.vault_pos.refresh_from_db()
        self.assertEqual(self.vault_pos.current_balance, Decimal('0.00'))
        self.assertEqual(tx.transaction_type, 'settlement')
        self.assertEqual(tx.previous_balance, Decimal('1500.50'))
        self.assertEqual(tx.amount, Decimal('1500.50'))
        self.assertEqual(tx.running_balance, Decimal('0.00'))
        self.assertEqual(tx.reference_type, 'vault_zero_balance')

        # Must NOT create artificial inflow/outflow transactions
        self.assertEqual(
            VaultTransaction.objects.filter(vault=self.vault_pos, transaction_type__in=['inflow', 'outflow']).count(),
            0,
        )
        # Audit log created
        log = SecurityAuditLog.objects.filter(action_type='VAULT_BALANCE_SETTLED', record_id=str(self.vault_pos.pk)).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.previous_values['current_balance'], '1500.50')
        self.assertEqual(log.new_values['current_balance'], '0.00')

    def test_settle_negative_balance_to_zero(self):
        tx, prev_bal = TreasuryService.settle_vault_to_zero(
            vault=self.vault_neg,
            reason_note='تسوية عجز قديم بعد اعتماد الإدارة',
            user=self.superadmin,
        )
        self.assertEqual(prev_bal, Decimal('-9994.00'))
        self.vault_neg.refresh_from_db()
        self.assertEqual(self.vault_neg.current_balance, Decimal('0.00'))
        self.assertEqual(tx.transaction_type, 'settlement')
        self.assertEqual(tx.previous_balance, Decimal('-9994.00'))
        self.assertEqual(tx.amount, Decimal('9994.00'))
        self.assertEqual(tx.running_balance, Decimal('0.00'))

    def test_settle_zero_balance_rejected(self):
        with self.assertRaises(ValidationError):
            TreasuryService.settle_vault_to_zero(
                vault=self.vault_zero,
                reason_note='محاولة تسوية رصيد صفري',
                user=self.superadmin,
            )

    def test_settle_missing_reason_rejected(self):
        with self.assertRaises(ValidationError):
            TreasuryService.settle_vault_to_zero(
                vault=self.vault_pos,
                reason_note='   ',
                user=self.superadmin,
            )
        self.vault_pos.refresh_from_db()
        self.assertEqual(self.vault_pos.current_balance, Decimal('1500.50'))

    def test_settle_permission_and_scope_enforced(self):
        # User without treasury:vaults/settle is rejected
        with self.assertRaises(ValidationError):
            TreasuryService.settle_vault_to_zero(
                vault=self.vault_pos,
                reason_note='محاولة بدون صلاحية',
                user=self.accountant,
            )

        # User with permission but OWN scope cannot settle another user's vault (IDOR)
        client = Client()
        client.force_login(self.own_settler)
        res_other = client.post(reverse('vault_settle', args=[self.vault_neg.pk]), {'reason': 'IDOR test'})
        self.assertEqual(res_other.status_code, 403)
        self.vault_neg.refresh_from_db()
        self.assertEqual(self.vault_neg.current_balance, Decimal('-9994.00'))

        # User with OWN scope CAN settle their own assigned vault
        res_own = client.post(reverse('vault_settle', args=[self.vault_pos.pk]), {'reason': 'تسوية عهدتي'})
        self.assertEqual(res_own.status_code, 302)
        self.vault_pos.refresh_from_db()
        self.assertEqual(self.vault_pos.current_balance, Decimal('0.00'))

    def test_arbitrary_target_balance_param_rejected(self):
        """Decision 1: Any attempt to pass an arbitrary target_balance must be rejected with 400 (AJAX) / rejected (HTML)."""
        client = Client()
        client.force_login(self.superadmin)
        res = client.post(
            reverse('vault_settle', args=[self.vault_pos.pk]),
            {'reason': 'تعديل رصيد', 'target_balance': '500.00'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res.status_code, 400)
        self.vault_pos.refresh_from_db()
        self.assertEqual(self.vault_pos.current_balance, Decimal('1500.50'))

    def test_reverse_settlement_restores_original_balance_without_inflow_outflow(self):
        # Settle negative vault (-9994.00 -> 0.00)
        tx, _ = TreasuryService.settle_vault_to_zero(
            vault=self.vault_neg,
            reason_note='تسوية أولية',
            user=self.settler,
        )
        self.vault_neg.refresh_from_db()
        self.assertEqual(self.vault_neg.current_balance, Decimal('0.00'))

        # User without treasury:vaults/settle cannot reverse a settlement
        with self.assertRaises(ValidationError):
            reverse_vault_transaction(tx, self.accountant, reason='عكس بدون صلاحية')

        # Authorized user reverses settlement -> restores exact -9994.00
        rev_tx = reverse_vault_transaction(tx, self.settler, reason='خطأ في الجرد')
        self.vault_neg.refresh_from_db()
        self.assertEqual(self.vault_neg.current_balance, Decimal('-9994.00'))
        self.assertEqual(rev_tx.transaction_type, 'settlement')
        self.assertEqual(rev_tx.reference_type, 'settlement_reversal')
        self.assertEqual(rev_tx.previous_balance, Decimal('0.00'))
        self.assertEqual(rev_tx.running_balance, Decimal('-9994.00'))
        self.assertEqual(
            VaultTransaction.objects.filter(vault=self.vault_neg, transaction_type__in=['inflow', 'outflow']).count(),
            0,
        )
        # Double reversal rejected
        with self.assertRaises(ValidationError):
            reverse_vault_transaction(tx, self.settler, reason='عكس مكرر')

        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='VAULT_SETTLEMENT_REVERSED', record_id=str(tx.pk)).exists()
        )

    def test_settlement_does_not_inflate_inflow_or_outflow_stats_and_exports_cleanly(self):
        TreasuryService.settle_vault_to_zero(
            vault=self.vault_neg,
            reason_note='تسوية عجز',
            user=self.superadmin,
        )
        client = Client()
        client.force_login(self.superadmin)

        res = client.get(reverse('vault_transactions_list'))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['stats']['total_inflow'], Decimal('0.00'))
        self.assertEqual(res.context['stats']['total_outflow'], Decimal('0.00'))
        self.assertEqual(res.context['stats']['net_flow'], Decimal('0.00'))
        self.assertContains(res, 'تسوية رصيد')

        # Filter by tx_type=settlement
        res_filtered = client.get(reverse('vault_transactions_list') + '?tx_type=settlement')
        self.assertEqual(res_filtered.status_code, 200)
        self.assertEqual(res_filtered.context['total_count'], 1)

        # Export Excel includes settlement label cleanly
        res_exp = client.get(reverse('vault_transactions_export') + '?tx_type=settlement')
        self.assertEqual(res_exp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(res_exp.content))
        ws = wb.active
        all_cells = [str(c.value) for row in ws.iter_rows() for c in row if c.value is not None]
        self.assertTrue(any('تسوية رصيد' in s for s in all_cells))

    def test_negative_balance_deficit_display_across_views(self):
        client = Client()
        client.force_login(self.superadmin)

        # 1. Vault edit page (/treasury/vaults/<pk>/edit/)
        res_edit = client.get(reverse('vault_edit', args=[self.vault_neg.pk]))
        self.assertEqual(res_edit.status_code, 200)
        self.assertContains(res_edit, 'عجز')
        self.assertContains(res_edit, 'dir="ltr"')
        self.assertContains(res_edit, 'bg-rose-50')

        # 2. Vault detail preserves both 'رصيد مكشوف (سالب)' and 'عجز'
        res_detail = client.get(reverse('vault_detail', args=[self.vault_neg.pk]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertContains(res_detail, 'عجز')
        self.assertContains(res_detail, 'رصيد مكشوف (سالب)')

        # 3. Vaults list shows 'عجز' and settle modal trigger
        res_list = client.get(reverse('vaults_list'))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, 'عجز')
        self.assertContains(res_list, 'openVaultZeroSettleModal')

        # 4. Vault.__str__ shows عجز
        self.assertIn('عجز', str(self.vault_neg))
        self.assertNotIn('عجز', str(self.vault_pos))
