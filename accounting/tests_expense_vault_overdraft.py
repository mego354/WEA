from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse

from accounting.models import AccountingSettings, ExpenseVoucher
from accounting.posting_service import AccountingSeedService
from accounting.services import ExpenseService
from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from master_data.models import Area, ExpenseType
from treasury.models import Vault

User = get_user_model()


class ExpenseVaultBalanceExceedingTests(TestCase):
    """
    Verifies controlled vault overdraft on operating expenses (create / edit / approve)
    governed strictly by explicit Role Settings permission
    'treasury:payments/allow_vault_balance_exceeding' (no SuperAdmin auto-bypass).
    """

    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts()
        self.area = Area.objects.create(name='القاهرة مصروف', code='CAI_EXP_OVD')
        self.vault = Vault.objects.create(
            name='خزنة مصروفات اختبار',
            vault_type='cash',
            area=self.area,
            current_balance=Decimal('100.00'),
            is_active=True,
        )
        self.exp_type = ExpenseType.objects.create(name='مصروف اختبار تجاوز رصيد', is_active=True)

        base_codenames = [
            'module:accounting', 'module:treasury', 'module:contacts',
            'accounting:expenses/list', 'accounting:expenses/create', 'accounting:expenses/edit',
            'accounting:expenses/approve', 'accounting:expenses/reverse',
            'treasury:vaults/list', 'treasury:vaults/view',
        ]
        self.role_with_overdraft = Role.objects.create(
            name='exp_overdraft_allowed', display_name='محاسب بتجاوز خزنة', is_active=True
        )
        self.role_with_overdraft.permissions.set(
            Permission.objects.filter(codename__in=base_codenames + ['treasury:payments/allow_vault_balance_exceeding'])
        )
        for mod in ('accounting', 'treasury', 'contacts'):
            RoleModuleScope.objects.update_or_create(
                role=self.role_with_overdraft, module=mod,
                defaults={'view_scope': 'all', 'manage_scope': 'all'},
            )

        self.role_without_overdraft = Role.objects.create(
            name='exp_overdraft_denied', display_name='مستخدم بدون تجاوز خزنة', is_active=True
        )
        self.role_without_overdraft.permissions.set(
            Permission.objects.filter(codename__in=base_codenames)
        )
        for mod in ('accounting', 'treasury', 'contacts'):
            RoleModuleScope.objects.update_or_create(
                role=self.role_without_overdraft, module=mod,
                defaults={'view_scope': 'all', 'manage_scope': 'all'},
            )

        self.role_pending_creator_with_overdraft = Role.objects.create(
            name='exp_pending_creator_ovd', display_name='منشئ مصروف بتجاوز خزنة', is_active=True
        )
        self.role_pending_creator_with_overdraft.permissions.set(
            Permission.objects.filter(codename__in=[
                'module:accounting', 'module:treasury', 'module:contacts',
                'accounting:expenses/list', 'accounting:expenses/create',
                'treasury:vaults/list', 'treasury:vaults/view',
                'treasury:payments/allow_vault_balance_exceeding',
            ])
        )
        for mod in ('accounting', 'treasury', 'contacts'):
            RoleModuleScope.objects.update_or_create(
                role=self.role_pending_creator_with_overdraft, module=mod,
                defaults={'view_scope': 'all', 'manage_scope': 'all'},
            )

        self.allowed_user = User.objects.create_user(
            username='exp_ovd_ok', email='exp_ovd_ok@wea.test', password='Password123!',
            role=self.role_with_overdraft,
        )
        self.denied_user = User.objects.create_user(
            username='exp_ovd_no', email='exp_ovd_no@wea.test', password='Password123!',
            role=self.role_without_overdraft,
        )
        # Superuser explicitly assigned a role WITHOUT allow_vault_balance_exceeding -> must NOT auto-bypass!
        self.super_without_perm = User.objects.create_superuser(
            username='exp_ovd_super_no', email='exp_ovd_super_no@wea.test', password='Password123!',
            role=self.role_without_overdraft,
        )
        self.pending_creator = User.objects.create_user(
            username='exp_ovd_creator', email='exp_ovd_creator@wea.test', password='Password123!',
            role=self.role_pending_creator_with_overdraft,
        )

    def test_authorized_user_can_create_posted_expense_exceeding_vault_with_audit_and_reversal(self):
        self.client.force_login(self.allowed_user)
        resp_get = self.client.get(reverse('accounting_expense_create'))
        self.assertEqual(resp_get.status_code, 200)
        self.assertTrue(resp_get.context['can_exceed_vault_balance'])

        resp = self.client.post(reverse('accounting_expense_create'), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '250.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'مصروف طارئ يتجاوز رصيد الخزنة',
        })
        self.assertEqual(resp.status_code, 302)

        voucher = ExpenseVoucher.objects.order_by('-id').first()
        self.assertIsNotNone(voucher)
        self.assertEqual(voucher.status, 'posted')
        self.assertEqual(voucher.amount, Decimal('250.00'))

        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('-150.00'))

        audit = SecurityAuditLog.objects.filter(
            action_type='EXPENSE_POSTED', record_id=voucher.pk
        ).order_by('-id').first()
        self.assertIsNotNone(audit)
        self.assertTrue(audit.new_values.get('vault_balance_exceeded'))
        self.assertEqual(audit.new_values.get('previous_vault_balance'), '100.00')
        self.assertEqual(audit.new_values.get('new_vault_balance'), '-150.00')
        self.assertEqual(audit.new_values.get('overdraft_amount'), '150.00')
        self.assertEqual(audit.new_values.get('override_permission_used'), 'treasury:payments/allow_vault_balance_exceeding')

        # Reversing restores vault balance back to 100.00
        ExpenseService.reverse_expense(voucher, self.allowed_user, reason='عكس اختبار')
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('100.00'))

    def test_unauthorized_user_and_superuser_without_explicit_role_perm_are_blocked(self):
        for actor in (self.denied_user, self.super_without_perm):
            self.client.force_login(actor)
            resp_get = self.client.get(reverse('accounting_expense_create'))
            self.assertFalse(resp_get.context['can_exceed_vault_balance'])

            resp = self.client.post(reverse('accounting_expense_create'), {
                'expense_date': '2026-12-18',
                'expense_type': str(self.exp_type.pk),
                'amount': '250.00',
                'payment_mode': 'paid_vault',
                'payment_method': 'cash',
                'vault': str(self.vault.pk),
                'description': 'محاولة تجاوز بدون صلاحية',
            })
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(ExpenseVoucher.objects.count(), 0)
            self.vault.refresh_from_db()
            self.assertEqual(self.vault.current_balance, Decimal('100.00'))

        # Service defense-in-depth: default allow_negative_vault_balance=False blocks even authorized user
        with self.assertRaises(ValidationError):
            ExpenseService.create_expense(
                expense_date=date(2026, 12, 18),
                expense_type=self.exp_type,
                amount=Decimal('250.00'),
                description='استدعاء مباشر بدون opt-in',
                user=self.allowed_user,
                payment_mode='paid_vault',
                vault=self.vault,
            )

        # Service defense-in-depth: allow_negative_vault_balance=True with unauthorized user still raises
        with self.assertRaises(ValidationError):
            ExpenseService.create_expense(
                expense_date=date(2026, 12, 18),
                expense_type=self.exp_type,
                amount=Decimal('250.00'),
                description='استدعاء مباشر بدون صلاحية دور',
                user=self.super_without_perm,
                payment_mode='paid_vault',
                vault=self.vault,
                allow_negative_vault_balance=True,
            )

    def test_create_edit_and_approve_pending_expense_with_exceeded_balance(self):
        cfg = AccountingSettings.get_settings()
        cfg.require_expense_approval_above = Decimal('50.00')
        cfg.save(update_fields=['require_expense_approval_above'])

        # 1. Pending creator WITH overdraft perm can create pending expense exceeding vault (150 > 100)
        self.client.force_login(self.pending_creator)
        res_create = self.client.post(reverse('accounting_expense_create'), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '150.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'مصروف معلق بتجاوز خزنة',
        })
        self.assertEqual(res_create.status_code, 302)
        voucher = ExpenseVoucher.objects.order_by('-id').first()
        self.assertEqual(voucher.status, 'pending_approval')
        self.assertEqual(voucher.amount, Decimal('150.00'))

        # 2. Denied user CANNOT edit the pending expense to an exceeded amount (220 > 100)
        self.client.force_login(self.denied_user)
        res_edit_denied = self.client.post(reverse('accounting_expense_edit', args=[voucher.pk]), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '220.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'تعديل غير مصرح به',
        })
        self.assertEqual(res_edit_denied.status_code, 200)
        voucher.refresh_from_db()
        self.assertEqual(voucher.amount, Decimal('150.00'))

        # 3. Authorized user CAN edit the pending expense to 220.00 (> 100.00)
        self.client.force_login(self.allowed_user)
        res_edit_ok = self.client.post(reverse('accounting_expense_edit', args=[voucher.pk]), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '220.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'تعديل مصرح به بتجاوز الرصيد',
        })
        self.assertEqual(res_edit_ok.status_code, 302)
        voucher.refresh_from_db()
        self.assertEqual(voucher.amount, Decimal('220.00'))

        # 4. Approver WITHOUT overdraft perm CANNOT approve/post the exceeded expense
        self.client.force_login(self.denied_user)
        self.client.post(reverse('accounting_expense_approve', args=[voucher.pk]))
        voucher.refresh_from_db()
        self.assertEqual(voucher.status, 'pending_approval')

        # 5. Approver WITH overdraft perm CAN approve/post -> vault becomes -120.00
        self.client.force_login(self.allowed_user)
        res_approve = self.client.post(reverse('accounting_expense_approve', args=[voucher.pk]))
        self.assertEqual(res_approve.status_code, 302)
        voucher.refresh_from_db()
        self.assertEqual(voucher.status, 'posted')
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('-120.00'))

    def test_edit_posted_expense_same_vault_cross_vault_overdraft_gl_and_reversal(self):
        vault2 = Vault.objects.create(
            name='خزنة مصروفات ثانية',
            vault_type='cash',
            area=self.area,
            current_balance=Decimal('50.00'),
            is_active=True,
        )
        # 1. Create posted expense of 80.00 on vault (100 -> 20)
        self.client.force_login(self.denied_user)
        res_create = self.client.post(reverse('accounting_expense_create'), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '80.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'مصروف مرحل أصلي',
        })
        self.assertEqual(res_create.status_code, 302)
        voucher = ExpenseVoucher.objects.order_by('-id').first()
        self.assertEqual(voucher.status, 'posted')
        orig_je = voucher.journal_entry
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('20.00'))

        # List page shows Edit button for posted expense
        list_resp = self.client.get(reverse('accounting_expenses_list'))
        self.assertContains(list_resp, reverse('accounting_expense_edit', args=[voucher.pk]))

        # 2. Same vault increase within available balance (80 -> 95, delta=+15 <= 20) succeeds even without overdraft perm
        res_inc_ok = self.client.post(reverse('accounting_expense_edit', args=[voucher.pk]), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '95.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'مصروف مرحل معدل ضمن الرصيد',
        })
        self.assertEqual(res_inc_ok.status_code, 302)
        voucher.refresh_from_db()
        self.vault.refresh_from_db()
        orig_je.refresh_from_db()
        self.assertEqual(voucher.amount, Decimal('95.00'))
        self.assertEqual(self.vault.current_balance, Decimal('5.00'))
        self.assertEqual(orig_je.status, 'reversed')
        self.assertEqual(voucher.journal_entry.status, 'posted')
        self.assertEqual(voucher.journal_entry.total_debit, Decimal('95.00'))

        # 3. Same vault increase exceeding balance (95 -> 150, delta=+55 > 5) blocked for denied_user
        res_inc_denied = self.client.post(reverse('accounting_expense_edit', args=[voucher.pk]), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '150.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'تجاوز بدون صلاحية',
        })
        self.assertEqual(res_inc_denied.status_code, 200)
        self.vault.refresh_from_db()
        self.assertEqual(self.vault.current_balance, Decimal('5.00'))

        # 4. Authorized user CAN edit posted expense to exceed vault (95 -> 150 -> vault=-50)
        self.client.force_login(self.allowed_user)
        res_inc_ovd = self.client.post(reverse('accounting_expense_edit', args=[voucher.pk]), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '150.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(self.vault.pk),
            'description': 'تعديل مصروف مرحل بتجاوز الرصيد',
        })
        self.assertEqual(res_inc_ovd.status_code, 302)
        voucher.refresh_from_db()
        self.vault.refresh_from_db()
        self.assertEqual(voucher.amount, Decimal('150.00'))
        self.assertEqual(self.vault.current_balance, Decimal('-50.00'))

        # 5. Cross-vault switch to vault2 (50) with amount=120: refunds 150 to vault1 (-> +100), deducts 120 from vault2 (-> -70)
        res_switch = self.client.post(reverse('accounting_expense_edit', args=[voucher.pk]), {
            'expense_date': '2026-12-18',
            'expense_type': str(self.exp_type.pk),
            'amount': '120.00',
            'payment_mode': 'paid_vault',
            'payment_method': 'cash',
            'vault': str(vault2.pk),
            'description': 'نقل المصروف إلى خزنة أخرى',
        })
        self.assertEqual(res_switch.status_code, 302)
        voucher.refresh_from_db()
        self.vault.refresh_from_db()
        vault2.refresh_from_db()
        self.assertEqual(voucher.vault_id, vault2.pk)
        self.assertEqual(voucher.amount, Decimal('120.00'))
        self.assertEqual(self.vault.current_balance, Decimal('100.00'))
        self.assertEqual(vault2.current_balance, Decimal('-70.00'))

        # 6. Reversing the edited posted expense restores vault2 back to 50.00 and blocks further edits
        ExpenseService.reverse_expense(voucher, self.allowed_user, reason='عكس نهائي')
        vault2.refresh_from_db()
        self.assertEqual(vault2.current_balance, Decimal('50.00'))
        res_edit_rev = self.client.get(reverse('accounting_expense_edit', args=[voucher.pk]))
        self.assertEqual(res_edit_rev.status_code, 302)

