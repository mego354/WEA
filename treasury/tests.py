import io
import openpyxl
from decimal import Decimal

from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.utils import timezone

from accounts.models import Role, Permission, SecurityAuditLog
from accounts.permission_registry import ERP_PERMISSIONS_CATALOG
from contacts.models import Contact
from master_data.models import Area
from treasury.models import Vault, VaultTransaction, VendorPayment, VendorAccount, VendorInstallment
from treasury.services import (
    TreasuryService, transfer_funds, reverse_vault_transaction, record_vault_manual_transaction
)
from purchases.models import PurchaseOrder, PurchaseOrderItem
from purchases.services import PurchaseOrderService
from catalog.models import Product, ProductCategory
from inventory.models import Warehouse, InventoryStock

User = get_user_model()


class TreasuryExcelExportTestCase(TestCase):
    """Verifies treasury Excel exports."""

    def setUp(self):
        self.user = User.objects.create_superuser(
            email='treasuryadmin@weapharma.com',
            username='treasuryadmin@weapharma.com',
            password='Password123!',
            first_name='Treasury',
            last_name='Admin'
        )
        self.client = Client()
        self.client.login(username='treasuryadmin@weapharma.com', password='Password123!')

        self.vault = Vault.objects.create(
            name='الخزينة الرئيسية - المقر',
            vault_type='cash',
            current_balance=Decimal('500000.00'),
            is_active=True
        )
        self.supplier = Contact.objects.create(
            serial_num=7701,
            name='شركة فارما للتوزيع الدوائي',
            is_supplier=True,
            phone='01122334455'
        )
        self.payment = VendorPayment.objects.create(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal('15000.00'),
            payment_method='cash',
            status='cleared',
            reference_number='REF-PAY-2026',
            created_by=self.user
        )

    def test_vendor_payments_export_excel(self):
        response = self.client.get(reverse('vendor_payments_export'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertIn('.xlsx', response['Content-Disposition'])

        wb = openpyxl.load_workbook(io.BytesIO(response.content))
        ws = wb.active
        self.assertTrue(ws.sheet_view.rightToLeft)
        found = any('شركة فارما للتوزيع' in str(cell.value) for row in ws.iter_rows() for cell in row)
        self.assertTrue(found)


class VaultDetailViewTestCase(TestCase):
    """Verifies vault detail view, permissions, and links."""

    def setUp(self):
        self.super_user = User.objects.create_superuser(
            email='vaultsuper@weapharma.com',
            username='vaultsuper@weapharma.com',
            password='Password123!',
            first_name='Super',
            last_name='User'
        )
        self.regular_user = User.objects.create_user(
            email='regular@weapharma.com',
            username='regular@weapharma.com',
            password='Password123!',
            first_name='Regular',
            last_name='User'
        )
        self.client = Client()
        self.vault = Vault.objects.create(
            name='خزينة فرع القاهرة الرئيسية',
            vault_type='cash',
            current_balance=Decimal('1250000.00'),
            is_active=True
        )

    def test_vault_detail_view_success(self):
        self.client.login(username='vaultsuper@weapharma.com', password='Password123!')
        url = reverse('vault_detail', kwargs={'pk': self.vault.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'خزينة فرع القاهرة الرئيسية')
        self.assertContains(response, str(self.vault.serial_num))
        self.assertContains(response, '1,250,000')

    def test_vault_detail_permission_denied_for_unauthorized_user(self):
        self.client.login(username='regular@weapharma.com', password='Password123!')
        url = reverse('vault_detail', kwargs={'pk': self.vault.pk})
        response = self.client.get(url)
        self.assertIn(response.status_code, [302, 403])

    def test_vaults_list_has_clickable_links_and_detail_button(self):
        self.client.login(username='vaultsuper@weapharma.com', password='Password123!')
        url = reverse('vaults_list')
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        detail_url = reverse('vault_detail', kwargs={'pk': self.vault.pk})
        self.assertContains(response, f'href="{detail_url}"')


class TreasuryRBACAndStatsTestCase(TestCase):
    """Verifies Treasury RBAC scoping, atomic fund transfers, reversals, deposits, withdrawals, and KPIs."""

    @classmethod
    def setUpTestData(cls):
        cls.superadmin_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.accountant_role = Role.objects.get(name=Role.ROLE_ACCOUNTANT)
        cls.manager_role = Role.objects.get(name=Role.ROLE_MANAGER)
        cls.rep_role = Role.objects.get(name=Role.ROLE_REP)

        cls.cairo_area = Area.objects.create(name='منطقة القاهرة الكبرى', code='CAI-01')
        cls.alex_area = Area.objects.create(name='منطقة الإسكندرية', code='ALX-01')

        cls.superadmin_user = User.objects.create_superuser(
            email='superadmin_tr@wea.com',
            username='superadmin_tr@wea.com',
            password='TestPassword123!',
            role=cls.superadmin_role
        )

        cls.accountant_user = User.objects.create_user(
            email='accountant_tr@wea.com',
            username='accountant_tr@wea.com',
            password='TestPassword123!',
            role=cls.accountant_role
        )

        cls.manager_cairo = User.objects.create_user(
            email='manager.cairo_tr@wea.com',
            username='manager.cairo_tr@wea.com',
            password='TestPassword123!',
            role=cls.manager_role
        )
        cls.manager_cairo.assigned_areas.add(cls.cairo_area)

        cls.rep_cairo = User.objects.create_user(
            email='rep.cairo_tr@wea.com',
            username='rep.cairo_tr@wea.com',
            password='TestPassword123!',
            role=cls.rep_role
        )
        cls.rep_cairo.assigned_areas.add(cls.cairo_area)

        cls.rep_alex = User.objects.create_user(
            email='rep.alex_tr@wea.com',
            username='rep.alex_tr@wea.com',
            password='TestPassword123!',
            role=cls.rep_role
        )
        cls.rep_alex.assigned_areas.add(cls.alex_area)

        cls.central_vault = Vault.objects.create(
            name='خزينة الإدارة العامة الرئيسية',
            vault_type='bank',
            current_balance=Decimal('1000000.00'),
            is_active=True
        )

        cls.cairo_rep_vault = Vault.objects.create(
            name='عهدة مندوب القاهرة',
            vault_type='cash',
            current_balance=Decimal('50000.00'),
            assigned_user=cls.rep_cairo,
            is_active=True
        )

        cls.alex_rep_vault = Vault.objects.create(
            name='عهدة مندوب الإسكندرية',
            vault_type='cash',
            current_balance=Decimal('25000.00'),
            assigned_user=cls.rep_alex,
            is_active=True
        )

    def setUp(self):
        self.client = Client()

    def test_treasury_permissions_in_catalog(self):
        treasury_cat = ERP_PERMISSIONS_CATALOG.get('treasury', {})
        self.assertTrue(treasury_cat, "Treasury module must exist in ERP_PERMISSIONS_CATALOG")

        pages = treasury_cat.get('pages', {})
        vault_actions = [a[0] for a in pages.get('vaults', {}).get('actions', [])]
        tx_actions = [a[0] for a in pages.get('transactions', {}).get('actions', [])]

        self.assertIn('treasury:vaults/view', vault_actions)
        self.assertIn('treasury:vaults/transfer', vault_actions)
        self.assertIn('treasury:vaults/manage', vault_actions)
        self.assertIn('treasury:transactions/list', tx_actions)
        self.assertIn('treasury:transactions/create', tx_actions)
        self.assertIn('treasury:transactions/reverse', tx_actions)

    def test_superadmin_full_treasury_access(self):
        self.client.login(username='superadmin_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'خزينة الإدارة العامة الرئيسية')
        self.assertContains(response, 'عهدة مندوب القاهرة')
        self.assertContains(response, 'عهدة مندوب الإسكندرية')

        response = self.client.get(reverse('vault_transactions_list'))
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse('vendor_payments_list'))
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse('accounting_vendors_list'))
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse('vault_transfer'))
        self.assertEqual(response.status_code, 200)

    def test_accountant_treasury_access_and_admin_restriction(self):
        perm_mod = Permission.objects.get_or_create(codename='module:treasury', defaults={'name': 'قسم الخزينة'})[0]
        perm_view = Permission.objects.get_or_create(codename='treasury:vaults/view', defaults={'name': 'عرض الخزن'})[0]
        perm_transfer = Permission.objects.get_or_create(codename='treasury:vaults/transfer', defaults={'name': 'تحويل أموال'})[0]
        self.accountant_role.permissions.add(perm_mod, perm_view, perm_transfer)
        self.accountant_user.clear_perm_cache()

        self.client.login(username='accountant_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 200)

        response = self.client.get(reverse('vault_transfer'))
        self.assertEqual(response.status_code, 200)

        user_create_resp = self.client.get(reverse('user_create'))
        self.assertEqual(user_create_resp.status_code, 403)

    def test_manager_without_permission_forbidden(self):
        self.client.login(username='manager.cairo_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 403)

        response = self.client.get(reverse('vault_transfer'))
        self.assertEqual(response.status_code, 403)

    def test_manager_with_permission_scoped_to_regional_area(self):
        perm_mod = Permission.objects.get_or_create(codename='module:treasury', defaults={'name': 'قسم الخزينة'})[0]
        perm_view = Permission.objects.get_or_create(codename='treasury:vaults/view', defaults={'name': 'عرض الخزن'})[0]
        self.manager_role.permissions.add(perm_mod, perm_view)
        self.manager_cairo.clear_perm_cache()

        self.client.login(username='manager.cairo_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 200)

        vault_ids = [v.id for v in response.context['vaults']]
        self.assertIn(self.cairo_rep_vault.id, vault_ids)
        self.assertNotIn(self.alex_rep_vault.id, vault_ids)

    def test_representative_default_no_treasury_access(self):
        self.client.login(username='rep.cairo_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 403)

        response = self.client.get(reverse('vault_transfer'))
        self.assertEqual(response.status_code, 403)

    def test_representative_with_permission_scoped_strictly_to_own_vault(self):
        perm_mod = Permission.objects.get_or_create(codename='module:treasury', defaults={'name': 'قسم الخزينة'})[0]
        perm_view = Permission.objects.get_or_create(codename='treasury:vaults/view', defaults={'name': 'عرض الخزن'})[0]
        self.rep_role.permissions.add(perm_mod, perm_view)
        self.rep_cairo.clear_perm_cache()

        self.client.login(username='rep.cairo_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 200)

        vault_ids = [v.id for v in response.context['vaults']]
        self.assertIn(self.cairo_rep_vault.id, vault_ids)
        self.assertNotIn(self.central_vault.id, vault_ids)
        self.assertNotIn(self.alex_rep_vault.id, vault_ids)

    def test_transfer_funds_atomic_success(self):
        initial_source = self.central_vault.current_balance
        initial_dest = self.cairo_rep_vault.current_balance
        transfer_amt = Decimal('10000.00')

        tx_out, tx_in = transfer_funds(
            source_vault=self.central_vault,
            destination_vault=self.cairo_rep_vault,
            amount=transfer_amt,
            user=self.superadmin_user,
            description="تحويل عهدة تشغيلية للمندوب"
        )

        self.central_vault.refresh_from_db()
        self.cairo_rep_vault.refresh_from_db()

        self.assertEqual(self.central_vault.current_balance, initial_source - transfer_amt)
        self.assertEqual(self.cairo_rep_vault.current_balance, initial_dest + transfer_amt)

        self.assertEqual(tx_out.transaction_type, 'outflow')
        self.assertEqual(tx_out.reference_type, 'vault_transfer_out')
        self.assertEqual(tx_out.amount, transfer_amt)
        self.assertEqual(tx_in.transaction_type, 'inflow')
        self.assertEqual(tx_in.reference_type, 'vault_transfer_in')
        self.assertEqual(tx_in.amount, transfer_amt)

        audit_entry = SecurityAuditLog.objects.filter(
            action_type='VAULT_TRANSFER',
            module='treasury'
        ).last()
        self.assertIsNotNone(audit_entry)

    def test_transfer_funds_validation_failures(self):
        with self.assertRaises(ValidationError):
            transfer_funds(self.central_vault, self.cairo_rep_vault, Decimal('0.00'), self.superadmin_user)

        with self.assertRaises(ValidationError):
            transfer_funds(self.central_vault, self.cairo_rep_vault, Decimal('-500.00'), self.superadmin_user)

        with self.assertRaises(ValidationError):
            transfer_funds(self.central_vault, self.central_vault, Decimal('1000.00'), self.superadmin_user)

        with self.assertRaises(ValidationError):
            transfer_funds(self.cairo_rep_vault, self.central_vault, Decimal('9999999.00'), self.superadmin_user)

        self.cairo_rep_vault.is_active = False
        self.cairo_rep_vault.save()

        with self.assertRaises(ValidationError):
            transfer_funds(self.central_vault, self.cairo_rep_vault, Decimal('1000.00'), self.superadmin_user)

        self.cairo_rep_vault.is_active = True
        self.cairo_rep_vault.save()

    def test_reverse_vault_transaction_success(self):
        tx = record_vault_manual_transaction(
            vault=self.cairo_rep_vault,
            tx_type='inflow',
            amount=Decimal('5000.00'),
            user=self.superadmin_user,
            description="إيداع نقدي إضافي"
        )
        self.cairo_rep_vault.refresh_from_db()
        balance_after_inflow = self.cairo_rep_vault.current_balance

        reversal_tx = reverse_vault_transaction(
            transaction=tx,
            user=self.superadmin_user,
            reason="إلغاء الإيداع بسبب خطأ محاسبي"
        )

        self.cairo_rep_vault.refresh_from_db()
        tx.refresh_from_db()

        self.assertEqual(self.cairo_rep_vault.current_balance, balance_after_inflow - Decimal('5000.00'))
        self.assertTrue(tx.is_reversed)
        self.assertEqual(tx.reversed_by, self.superadmin_user)
        self.assertEqual(tx.reversal_transaction, reversal_tx)
        self.assertEqual(reversal_tx.transaction_type, 'outflow')

    def test_reverse_vault_transaction_double_reversal_prevented(self):
        tx = record_vault_manual_transaction(
            vault=self.cairo_rep_vault,
            tx_type='inflow',
            amount=Decimal('2000.00'),
            user=self.superadmin_user,
            description="إيداع للاختبار"
        )

        reverse_vault_transaction(tx, self.superadmin_user, reason="عكس أولي")

        with self.assertRaises(ValidationError):
            reverse_vault_transaction(tx, self.superadmin_user, reason="عكس ثانوي مكرر")

    def test_treasury_statistics_calculations(self):
        self.client.login(username='superadmin_tr@wea.com', password='TestPassword123!')

        response = self.client.get(reverse('vaults_list'))
        self.assertEqual(response.status_code, 200)

        stats = response.context['stats']
        total_balance_db = sum(v.current_balance for v in Vault.objects.all())
        cash_balance_db = sum(v.current_balance for v in Vault.objects.filter(vault_type='cash'))
        bank_balance_db = sum(v.current_balance for v in Vault.objects.filter(vault_type='bank'))

        self.assertEqual(stats['total_vaults'], Vault.objects.count())
        self.assertEqual(stats['total_balance'], total_balance_db)
        self.assertEqual(stats['cash_balance'], cash_balance_db)
        self.assertEqual(stats['bank_balance'], bank_balance_db)

    def test_vault_deposit_service_and_view(self):
        self.client.login(username='accountant_tr@wea.com', password='TestPassword123!')
        init_balance = self.cairo_rep_vault.current_balance
        dep_amount = Decimal('1500.00')

        res = self.client.get(reverse('vault_deposit') + f'?vault={self.cairo_rep_vault.id}')
        self.assertEqual(res.status_code, 200)

        post_data = {
            'vault_id': self.cairo_rep_vault.id,
            'amount': str(dep_amount),
            'description': 'إيداع نقدي تجريبي',
            'reference_number': 'DEP-999',
            'notes': 'ملاحظات إيداع'
        }
        post_res = self.client.post(reverse('vault_deposit'), post_data)
        self.assertEqual(post_res.status_code, 302)

        self.cairo_rep_vault.refresh_from_db()
        self.assertEqual(self.cairo_rep_vault.current_balance, init_balance + dep_amount)

        tx = VaultTransaction.objects.filter(vault=self.cairo_rep_vault, reference_type='deposit').first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.amount, dep_amount)
        self.assertEqual(tx.transaction_type, 'inflow')

        audit = SecurityAuditLog.objects.filter(action_type='VAULT_DEPOSIT', record_id=str(tx.id)).first()
        self.assertIsNotNone(audit)

    def test_vault_withdrawal_service_and_view(self):
        self.client.login(username='accountant_tr@wea.com', password='TestPassword123!')
        init_balance = self.cairo_rep_vault.current_balance
        wth_amount = Decimal('1000.00')

        res = self.client.get(reverse('vault_withdraw') + f'?vault={self.cairo_rep_vault.id}')
        self.assertEqual(res.status_code, 200)

        post_data = {
            'vault_id': self.cairo_rep_vault.id,
            'amount': str(wth_amount),
            'description': 'صرف نثريات تجريبية',
            'reference_number': 'WTH-888',
        }
        post_res = self.client.post(reverse('vault_withdraw'), post_data)
        self.assertEqual(post_res.status_code, 302)

        self.cairo_rep_vault.refresh_from_db()
        self.assertEqual(self.cairo_rep_vault.current_balance, init_balance - wth_amount)

        tx = VaultTransaction.objects.filter(vault=self.cairo_rep_vault, reference_type='withdrawal').first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.amount, wth_amount)
        self.assertEqual(tx.transaction_type, 'outflow')

        audit = SecurityAuditLog.objects.filter(action_type='VAULT_WITHDRAWAL', record_id=str(tx.id)).first()
        self.assertIsNotNone(audit)

    def test_vault_withdrawal_insufficient_funds_rejected(self):
        self.client.login(username='accountant_tr@wea.com', password='TestPassword123!')
        huge_amount = self.cairo_rep_vault.current_balance + Decimal('999999.00')

        post_data = {
            'vault_id': self.cairo_rep_vault.id,
            'amount': str(huge_amount),
            'description': 'محاولة سحب أكبر من الرصيد',
        }
        post_res = self.client.post(reverse('vault_withdraw'), post_data)
        self.assertEqual(post_res.status_code, 200)
        self.assertContains(post_res, "غير كافٍ")

    def test_vault_deposit_and_withdrawal_unauthorized_user_forbidden(self):
        self.client.login(username='rep.cairo_tr@wea.com', password='TestPassword123!')
        res_dep = self.client.get(reverse('vault_deposit'))
        self.assertEqual(res_dep.status_code, 403)
        res_wth = self.client.get(reverse('vault_withdraw'))
        self.assertEqual(res_wth.status_code, 403)

    def test_treasury_list_stats_respect_filters(self):
        self.client.login(username='accountant_tr@wea.com', password='TestPassword123!')
        res_v = self.client.get(reverse('vaults_list') + '?search=NONEXISTENT_VAULT')
        self.assertEqual(res_v.status_code, 200)
        self.assertEqual(res_v.context['stats']['total_vaults'], 0)

        res_tx = self.client.get(reverse('vault_transactions_list') + '?search=NONEXISTENT_TX')
        self.assertEqual(res_tx.status_code, 200)
        self.assertEqual(res_tx.context['stats']['total_count'], 0)

        res_vp = self.client.get(reverse('vendor_payments_list') + '?search=NONEXISTENT_VP')
        self.assertEqual(res_vp.status_code, 200)
        self.assertEqual(res_vp.context['stats']['total_count'], 0)


class VaultEnhancementTests(TestCase):
    """
    Verifies Vault creation and transaction enhancements:
    1. Opening balance transaction with audit log on vault create
    2. Duplicate vault name validation
    3. Scoped destination vault in transfer
    4. Non-destructive transaction reversal
    """

    def setUp(self):
        self.client = Client()
        self.cairo = Area.objects.create(name='القاهرة', code='CAI-VH')
        self.superadmin = User.objects.create_superuser(
            username='admin_vh', email='admin_vh@wea.com', password='Password123!'
        )
        self.acc_role = Role.objects.get(name=Role.ROLE_ACCOUNTANT)
        self.accountant = User.objects.create_user(
            username='acc_vh', email='acc_vh@wea.com', password='Password123!', role=self.acc_role
        )
        self.accountant.assigned_areas.add(self.cairo)

        self.vault1 = Vault.objects.create(
            name='خزنة الفرع 1', vault_type='cash', current_balance=Decimal('20000.00'), is_active=True
        )
        self.vault2 = Vault.objects.create(
            name='خزنة الفرع 2', vault_type='cash', current_balance=Decimal('5000.00'), is_active=True
        )

    def test_vault_create_opening_balance_transaction_and_audit(self):
        """Creating a vault with initial balance generates opening transaction and audit log."""
        self.client.force_login(self.superadmin)
        post_data = {
            'name': 'خزنة المعادي الجديدة',
            'vault_type': 'cash',
            'current_balance': '15000.00',
            'description': 'خزنة فرع المعادي'
        }
        res = self.client.post(reverse('vault_create'), post_data)
        self.assertEqual(res.status_code, 302)

        new_vault = Vault.objects.filter(name='خزنة المعادي الجديدة').first()
        self.assertIsNotNone(new_vault)
        self.assertEqual(new_vault.current_balance, Decimal('15000.00'))

        opening_tx = VaultTransaction.objects.filter(vault=new_vault, reference_type='opening_balance').first()
        self.assertIsNotNone(opening_tx)
        self.assertEqual(opening_tx.amount, Decimal('15000.00'))
        self.assertEqual(opening_tx.transaction_type, 'inflow')

        audit = SecurityAuditLog.objects.filter(action_type='VAULT_OPENING_BALANCE', record_id=str(opening_tx.id)).first()
        self.assertIsNotNone(audit)

    def test_vault_create_duplicate_name_rejected(self):
        """Vault with duplicate name is rejected with error message."""
        self.client.force_login(self.superadmin)
        post_data = {
            'name': 'خزنة الفرع 1',  # Already exists
            'vault_type': 'cash',
            'current_balance': '1000.00'
        }
        res = self.client.post(reverse('vault_create'), post_data, follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "توجد خزنة مسجلة مسبقاً بنفس الاسم")

    def test_vault_transfer_scoped_and_balance_updated(self):
        """Funds transferred between vaults update balances and create audit log."""
        outflow, inflow = transfer_funds(
            source_vault=self.vault1,
            destination_vault=self.vault2,
            amount=Decimal('4000.00'),
            user=self.accountant
        )
        self.vault1.refresh_from_db()
        self.vault2.refresh_from_db()

        self.assertEqual(self.vault1.current_balance, Decimal('16000.00'))
        self.assertEqual(self.vault2.current_balance, Decimal('9000.00'))

        self.assertEqual(outflow.transaction_type, 'outflow')
        self.assertEqual(inflow.transaction_type, 'inflow')

    def test_reverse_vault_transaction_non_destructive(self):
        """Reversing a vault transaction posts an exact balancing entry without deleting original."""
        from treasury.services import deposit_funds
        tx = deposit_funds(
            vault=self.vault1,
            amount=Decimal('3000.00'),
            user=self.accountant,
            description='إيداع مؤقت'
        )
        self.vault1.refresh_from_db()
        self.assertEqual(self.vault1.current_balance, Decimal('23000.00'))

        # Reverse the deposit
        reversal_tx = reverse_vault_transaction(tx=tx, user=self.accountant, reason='خطأ في رقم الحساب')
        tx.refresh_from_db()
        self.vault1.refresh_from_db()

        self.assertTrue(tx.is_reversed)
        self.assertEqual(tx.reversal_transaction, reversal_tx)
        self.assertEqual(self.vault1.current_balance, Decimal('20000.00'))
        self.assertEqual(reversal_tx.reference_type, 'reversal')
        self.assertEqual(reversal_tx.amount, Decimal('3000.00'))
        # Original transaction record is preserved in database
        self.assertTrue(VaultTransaction.objects.filter(id=tx.id).exists())


class TreasurySmartSearchValidationTests(TestCase):
    """Verifies Treasury smart-search vault API scoping, template rendering, and IDOR checks."""

    def setUp(self):
        from django.core.management import call_command

        call_command('setup_permissions')
        self.role_manager = Role.objects.get(name='manager')
        perm_pay_create = Permission.objects.get(codename='treasury:payments/create')
        self.role_manager.permissions.add(perm_pay_create)
        self.role_accountant = Role.objects.get(name='accountant')

        self.cairo = Area.objects.create(code='TR-CAI', name='القاهرة', area_type='governorate', is_company_area=False)
        self.giza = Area.objects.create(code='TR-GIZ', name='الجيزة', area_type='governorate', is_company_area=False)
        self.corp = Area.objects.create(code='TR-CORP', name='موردين', area_type='governorate', is_company_area=True)

        self.mgr_cairo = User.objects.create_user(
            username='tr_mgr_cai@wea.com', email='tr_mgr_cai@wea.com', password='Password123!', role=self.role_manager
        )
        self.mgr_cairo.assigned_areas.add(self.cairo)
        self.accountant = User.objects.create_user(
            username='tr_acc@wea.com', email='tr_acc@wea.com', password='Password123!', role=self.role_accountant
        )

        self.corp_sup = Contact.objects.create(
            serial_num=16032, name='مصنع العز تيوب', is_supplier=True, status='customer', area=self.corp
        )
        self.non_sup = Contact.objects.create(
            serial_num=91001, name='عميل عادي', is_supplier=False, is_customer=True, status='customer', area=self.cairo
        )
        self.vault_cairo = Vault.objects.create(serial_num=9201, name='خزنة القاهرة النقدية', area=self.cairo, current_balance=Decimal('5000.00'))
        self.vault_giza = Vault.objects.create(serial_num=9202, name='خزنة الجيزة النقدية', area=self.giza, current_balance=Decimal('5000.00'))

    def test_payment_request_create_validates_preferred_vault_and_supplier(self):
        self.client.force_login(self.mgr_cairo)

        # Out-of-scope vault returns 403 Forbidden
        bad_vault = self.client.post(reverse('vendor_payment_create'), {
            'supplier': self.corp_sup.id,
            'vault': self.vault_giza.id,
            'amount': '250.00',
        })
        self.assertEqual(bad_vault.status_code, 403)

        # Non-supplier contact is rejected (returns 403 or redirects)
        bad_sup = self.client.post(reverse('vendor_payment_create'), {
            'supplier': self.non_sup.id,
            'vault': self.vault_cairo.id,
            'amount': '250.00',
        })
        self.assertIn(bad_sup.status_code, [302, 403])

        # Obsolete payment-requests routes removed -> 404
        resp_pr = self.client.get('/treasury/payment-requests/')
        self.assertEqual(resp_pr.status_code, 404)

        # Vault search API returns Cairo vault for Cairo manager, never Giza vault
        v_api = self.client.get(reverse('purchases_vaults_search_api') + '?q=النقديه')
        self.assertEqual(v_api.status_code, 200)
        ids = [r['id'] for r in v_api.json()['results']]
        self.assertIn(self.vault_cairo.id, ids)
        self.assertNotIn(self.vault_giza.id, ids)

    def test_treasury_views_render_smart_select_attributes(self):
        self.client.force_login(self.accountant)
        for url_name in ('vendor_payment_create', 'vault_transfer'):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200, f"Failed GET {url_name}")
            self.assertContains(resp, 'data-smart-select="true"')
        for url_name in ('vendor_payments_list', 'vendor_transactions_list', 'vault_transactions_list'):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200, f"Failed GET {url_name}")
            self.assertContains(resp, 'data-erp-choice-ms="1"')


class VaultCrudAndScopingTests(TestCase):
    """
    Verifies Vault CRUD operations, data scoping (SuperAdmin / Manager / Rep),
    safe deletion integrity validations (blocking delete when balance != 0 or transactions exist),
    opening balance recording, audit logging, and advanced filters in vaults_list.
    """

    def setUp(self):
        from django.core.management import call_command
        call_command('setup_permissions')

        self.cairo = Area.objects.create(name='القاهرة', code='CAI-VLT-CRUD', area_type='governorate')
        self.nasr_city = Area.objects.create(name='مدينة نصر', code='NC-VLT-CRUD', area_type='subarea', parent=self.cairo)
        self.giza = Area.objects.create(name='الجيزة', code='GIZ-VLT-CRUD', area_type='governorate')

        self.role_super = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        self.role_manager = Role.objects.get(name=Role.ROLE_MANAGER)
        self.role_rep = Role.objects.get(name=Role.ROLE_REP)

        from django.contrib.auth.models import Permission
        p_manage = Permission.objects.get(codename='treasury:vaults/manage')
        p_delete = Permission.objects.get(codename='treasury:vaults/delete')
        self.role_manager.permissions.add(p_manage, p_delete)

        self.superadmin = User.objects.create_superuser(
            username='vlt_crud_admin', email='vlt_crud_admin@wea.com', password='Password123!', role=self.role_super
        )
        self.manager_cairo = User.objects.create_user(
            username='vlt_crud_mgr_cai', email='vlt_crud_mgr_cai@wea.com', password='Password123!', role=self.role_manager
        )
        self.manager_cairo.assigned_areas.add(self.cairo)

        self.manager_giza = User.objects.create_user(
            username='vlt_crud_mgr_giz', email='vlt_crud_mgr_giz@wea.com', password='Password123!', role=self.role_manager
        )
        self.manager_giza.assigned_areas.add(self.giza)

        self.rep_cairo = User.objects.create_user(
            username='vlt_crud_rep_cai', email='vlt_crud_rep_cai@wea.com', password='Password123!', role=self.role_rep
        )
        self.rep_cairo.assigned_areas.add(self.nasr_city)

        self.vault_cairo = Vault.objects.create(
            name='الخزينة المركزية القاهرة',
            vault_type='cash',
            area=self.cairo,
            current_balance=Decimal('50000.00'),
            is_active=True
        )
        self.vault_rep_nasr = Vault.objects.create(
            name='عهدة مندوب مدينة نصر المالية',
            vault_type='cash',
            is_rep_vault=True,
            area=self.nasr_city,
            assigned_user=self.rep_cairo,
            current_balance=Decimal('0.00'),
            is_active=True
        )
        self.vault_bank_giza = Vault.objects.create(
            name='حساب البنك الأهلي الجيزة',
            vault_type='bank',
            area=self.giza,
            current_balance=Decimal('120000.00'),
            is_active=False
        )

    def test_vault_create_with_opening_balance_and_audit_log(self):
        """Creating a vault with opening balance records VaultTransaction and SecurityAuditLog."""
        self.client.force_login(self.superadmin)
        post_data = {
            'name': 'خزينة فرعية جديدة للاختبار',
            'vault_type': 'cash',
            'area': self.cairo.id,
            'initial_balance': '15000.00',
            'is_active': 'on'
        }
        res = self.client.post(reverse('vault_create'), post_data)
        v = Vault.objects.filter(name='خزينة فرعية جديدة للاختبار').first()
        self.assertIsNotNone(v)
        self.assertRedirects(res, reverse('vaults_list'))
        self.assertEqual(v.current_balance, Decimal('15000.00'))
        self.assertEqual(v.area, self.cairo)

        # Opening balance transaction created
        tx = VaultTransaction.objects.filter(vault=v, reference_type='opening_balance').first()
        self.assertIsNotNone(tx)
        self.assertEqual(tx.amount, Decimal('15000.00'))

        # SecurityAuditLog recorded
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VAULT_CREATED', record_id=v.id).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VAULT_OPENING_BALANCE', record_id=tx.id).exists())

    def test_vault_edit_scoping(self):
        """Managers can edit vaults within their assigned governorate/subareas, but are blocked outside it."""
        # Manager Cairo edits Nasr City vault -> Allowed
        self.client.force_login(self.manager_cairo)
        get_res = self.client.get(reverse('vault_edit', args=[self.vault_rep_nasr.id]))
        self.assertEqual(get_res.status_code, 200)

        post_res = self.client.post(reverse('vault_edit', args=[self.vault_rep_nasr.id]), {
            'name': 'عهدة مندوب مدينة نصر المعدلة',
            'vault_type': 'cash',
            'area': self.nasr_city.id,
            'assigned_user': self.rep_cairo.id,
            'is_rep_vault': 'on',
            'is_active': 'on'
        })
        self.assertRedirects(post_res, reverse('vault_detail', args=[self.vault_rep_nasr.id]))
        self.vault_rep_nasr.refresh_from_db()
        self.assertEqual(self.vault_rep_nasr.name, 'عهدة مندوب مدينة نصر المعدلة')

        # Manager Giza attempts to edit Nasr City vault -> Forbidden 403
        self.client.force_login(self.manager_giza)
        bad_get = self.client.get(reverse('vault_edit', args=[self.vault_rep_nasr.id]))
        self.assertEqual(bad_get.status_code, 403)

        bad_post = self.client.post(reverse('vault_edit', args=[self.vault_rep_nasr.id]), {
            'name': 'محاولة اختراق خزينة القاهرة',
        })
        self.assertEqual(bad_post.status_code, 403)

    def test_vault_delete_success(self):
        """Deleting an empty vault with zero balance and no transactions succeeds with audit log."""
        v_empty = Vault.objects.create(name='خزينة فارغة للحذف', vault_type='cash', area=self.cairo, current_balance=Decimal('0.00'))
        v_id = v_empty.id

        self.client.force_login(self.superadmin)
        res = self.client.post(reverse('vault_delete', args=[v_id]))
        self.assertRedirects(res, reverse('vaults_list'))
        self.assertFalse(Vault.objects.filter(id=v_id).exists())

        audit = SecurityAuditLog.objects.filter(action_type='VAULT_DELETED', record_id=v_id).first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.actor, self.superadmin)

    def test_vault_delete_blocked_when_balance_nonzero(self):
        """Vault with non-zero balance cannot be deleted."""
        self.client.force_login(self.superadmin)
        res = self.client.post(reverse('vault_delete', args=[self.vault_cairo.id]), follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(Vault.objects.filter(id=self.vault_cairo.id).exists())
        self.assertContains(res, "لا يمكن حذف الخزنة لوجود رصيد حالي بها")

    def test_vault_delete_blocked_when_transactions_exist(self):
        """Vault with zero balance cannot be deleted if transactions are linked to it."""
        v_tx = Vault.objects.create(name='خزينة بحركات سابقة', vault_type='cash', area=self.cairo, current_balance=Decimal('0.00'))
        VaultTransaction.objects.create(
            vault=v_tx,
            transaction_type='inflow',
            amount=Decimal('100.00'),
            running_balance=Decimal('100.00'),
            description='حركة اختبارية',
            created_by=self.superadmin
        )

        self.client.force_login(self.superadmin)
        res = self.client.post(reverse('vault_delete', args=[v_tx.id]), follow=True)
        self.assertEqual(res.status_code, 200)
        self.assertTrue(Vault.objects.filter(id=v_tx.id).exists())
        self.assertContains(res, "لا يمكن حذف الخزنة لوجود حركات مالية مسجلة عليها")

    def test_vault_delete_scoping(self):
        """Out-of-region managers cannot delete vaults in other regions."""
        self.client.force_login(self.manager_giza)
        res = self.client.post(reverse('vault_delete', args=[self.vault_rep_nasr.id]))
        self.assertEqual(res.status_code, 403)
        self.assertTrue(Vault.objects.filter(id=self.vault_rep_nasr.id).exists())

    def test_vaults_list_advanced_filters(self):
        """Advanced filters drawer defaults to active vaults and filters by vault_type, custody_type, status, area, and balance ranges."""
        self.client.force_login(self.superadmin)

        # Default (no status param): active vaults only (excludes inactive vault_bank_giza)
        res_default = self.client.get(reverse('vaults_list'))
        self.assertEqual(res_default.status_code, 200)
        self.assertEqual(res_default.context['selected_status'], 'active')
        self.assertContains(res_default, self.vault_cairo.name)
        self.assertContains(res_default, self.vault_rep_nasr.name)
        self.assertNotContains(res_default, self.vault_bank_giza.name)

        # Explicit status=all shows both active and inactive vaults
        res_all = self.client.get(reverse('vaults_list') + '?status=all')
        self.assertEqual(res_all.context['selected_status'], 'all')
        self.assertContains(res_all, self.vault_cairo.name)
        self.assertContains(res_all, self.vault_bank_giza.name)

        # Export parity: default export includes active only; ?status=all includes inactive too
        import io, openpyxl
        wb_def = openpyxl.load_workbook(io.BytesIO(self.client.get(reverse('vaults_export')).content))
        txt_def = ' '.join(str(c) for r in wb_def.active.iter_rows(values_only=True) for c in r if c is not None)
        self.assertIn(self.vault_cairo.name, txt_def)
        self.assertNotIn(self.vault_bank_giza.name, txt_def)
        wb_all = openpyxl.load_workbook(io.BytesIO(self.client.get(reverse('vaults_export') + '?status=all').content))
        txt_all = ' '.join(str(c) for r in wb_all.active.iter_rows(values_only=True) for c in r if c is not None)
        self.assertIn(self.vault_bank_giza.name, txt_all)

        # Filter by vault_type: bank (with status=all since vault_bank_giza is inactive)
        res_bank = self.client.get(reverse('vaults_list') + '?vault_type=bank&status=all')
        self.assertContains(res_bank, self.vault_bank_giza.name)
        self.assertNotContains(res_bank, self.vault_cairo.name)

        # Filter by custody_type: rep
        res_rep = self.client.get(reverse('vaults_list') + '?custody_type=rep')
        self.assertContains(res_rep, self.vault_rep_nasr.name)
        self.assertNotContains(res_rep, self.vault_cairo.name)

        # Filter by status: inactive
        res_inact = self.client.get(reverse('vaults_list') + '?status=inactive')
        self.assertContains(res_inact, self.vault_bank_giza.name)
        self.assertNotContains(res_inact, self.vault_cairo.name)

        # Filter by area: Cairo (includes child subarea Nasr City)
        res_area = self.client.get(reverse('vaults_list') + f'?area={self.cairo.id}')
        self.assertContains(res_area, self.vault_cairo.name)
        self.assertContains(res_area, self.vault_rep_nasr.name)
        self.assertNotContains(res_area, self.vault_bank_giza.name)

        # Filter by balance range: balance_min >= 100000 (with status=all since vault_bank_giza is inactive)
        res_bal = self.client.get(reverse('vaults_list') + '?balance_min=100000.00&status=all')
        self.assertContains(res_bal, self.vault_bank_giza.name)
        self.assertNotContains(res_bal, self.vault_cairo.name)
        self.assertNotContains(res_bal, self.vault_rep_nasr.name)

    def test_reverse_linked_transfer_blocked_for_double_entry_integrity(self):
        """AUD-010: Linked vault transfer transactions cannot be half-reversed independently."""
        from treasury.services import transfer_funds, reverse_vault_transaction
        from django.core.exceptions import ValidationError
        out_tx, in_tx = transfer_funds(
            source_vault=self.vault_cairo,
            destination_vault=self.vault_rep_nasr,
            amount=Decimal('100.00'),
            user=self.superadmin,
            description='تحويل اختبار'
        )
        with self.assertRaises(ValidationError):
            reverse_vault_transaction(tx=out_tx, user=self.superadmin, reason='اختبار')

    def test_vendor_payment_order_cap_free_payment_and_reversal(self):
        """Order-linked vendor payment is capped at PO remaining balance; free payment uncapped; reversal restores vault, account, installments & PO balance."""
        from catalog.models import Product, ProductCategory
        from inventory.models import Warehouse
        cat = ProductCategory.objects.create(name='مضادات')
        prod = Product.objects.create(name='أوجمنتين', sku_code='AUG-REV', retail_price=Decimal('100.00'), default_purchase_cost=Decimal('50.00'), category=cat)
        wh = Warehouse.objects.create(name='مخزن عكس السداد', code='WH-VPR-REV', area=self.cairo, is_active=True)
        sup = Contact.objects.create(name='مورد عكس السداد', is_supplier=True, area=self.cairo)
        vault = Vault.objects.create(name='خزنة عكس السداد', current_balance=Decimal('50000.00'), is_active=True)

        po = PurchaseOrderService.create_order(
            supplier=sup, target_warehouse=wh, order_date=timezone.now().date(),
            items_data=[{'product': prod, 'quantity': Decimal('10'), 'unit_price': Decimal('100.00')}],
            user=self.superadmin
        )
        self.assertEqual(po.grand_total, Decimal('1000.00'))
        self.assertEqual(po.outstanding_balance, Decimal('1000.00'))

        # Overpayment against PO rejected
        with self.assertRaises(ValidationError):
            TreasuryService.record_vendor_payment(
                supplier=sup, vault=vault, amount=Decimal('1200.00'), user=self.superadmin, purchase_order=po
            )

        # Partial payment succeeds
        p1 = TreasuryService.record_vendor_payment(
            supplier=sup, vault=vault, amount=Decimal('600.00'), user=self.superadmin, purchase_order=po
        )
        po.refresh_from_db()
        vault.refresh_from_db()
        acc = VendorAccount.objects.get(supplier=sup)
        self.assertEqual(po.outstanding_balance, Decimal('400.00'))
        self.assertEqual(vault.current_balance, Decimal('49400.00'))
        self.assertEqual(acc.current_balance, Decimal('400.00'))

        # Second payment exceeding remaining 400 rejected
        with self.assertRaises(ValidationError):
            TreasuryService.record_vendor_payment(
                supplier=sup, vault=vault, amount=Decimal('500.00'), user=self.superadmin, purchase_order=po
            )

        # Free payment (no PO) is uncapped
        p_free = TreasuryService.record_vendor_payment(
            supplier=sup, vault=vault, amount=Decimal('2000.00'), user=self.superadmin, purchase_order=None
        )
        self.assertIsNone(p_free.purchase_order)

        # Reverse p1 -> restores vault (+600), account (+600), installment, and PO outstanding_balance (1000)
        TreasuryService.reverse_vendor_payment(p1, self.superadmin, reason='خطأ في السند')
        p1.refresh_from_db()
        po.refresh_from_db()
        vault.refresh_from_db()
        self.assertTrue(p1.is_reversed)
        self.assertEqual(p1.status, 'reversed')
        self.assertEqual(po.outstanding_balance, Decimal('1000.00'))
        self.assertEqual(vault.current_balance, Decimal('48000.00'))

        # Double reversal rejected
        with self.assertRaises(ValidationError):
            TreasuryService.reverse_vendor_payment(p1, self.superadmin, reason='تكرار')

    def test_treasury_vendor_balance_api_and_payment_view_guard(self):
        """Vendor balance API returns direction-clear balance with scope enforcement; payment view rejects supplier/PO mismatch."""
        from contacts.models import Contact
        from purchases.models import PurchaseOrder
        from inventory.models import Warehouse

        sup_cairo = Contact.objects.create(
            serial_num=99811, name='مورد رصيد القاهرة', is_supplier=True, status='customer', area=self.cairo
        )
        sup_giza = Contact.objects.create(
            serial_num=99812, name='مورد رصيد الجيزة', is_supplier=True, status='customer', area=self.giza
        )
        acc = VendorAccount.get_or_create_for_supplier(sup_cairo)
        acc.current_balance = Decimal('1750.50')
        acc.save(update_fields=['current_balance'])

        self.client.force_login(self.superadmin)
        resp = self.client.get(reverse('treasury_vendor_balance_api', args=[sup_cairo.pk]))
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertEqual(payload['current_balance'], '1750.50')
        self.assertEqual(payload['balance_direction'], 'payable')

        # Negative balance -> credit in our favor
        acc.current_balance = Decimal('-250.00')
        acc.save(update_fields=['current_balance'])
        resp_cr = self.client.get(reverse('treasury_vendor_balance_api', args=[sup_cairo.pk]))
        self.assertEqual(resp_cr.json()['balance_direction'], 'credit')

        # Manager Giza cannot query Cairo supplier balance (403)
        self.client.force_login(self.manager_giza)
        resp_forb = self.client.get(reverse('treasury_vendor_balance_api', args=[sup_cairo.pk]))
        self.assertEqual(resp_forb.status_code, 403)

        # View rejects supplier/PO mismatch
        wh = Warehouse.objects.create(name='مخزن فحص تطابق', code='WH-VPM-1', area=self.cairo, is_main=True)
        po_giza = PurchaseOrder.objects.create(
            order_number='PO-MISMATCH-1', supplier=sup_giza, target_warehouse=wh,
            status='settled', order_date='2026-11-20', grand_total=Decimal('500.00'), created_by=self.superadmin
        )
        self.client.force_login(self.superadmin)
        resp_mis = self.client.post(reverse('vendor_payment_create'), {
            'supplier': sup_cairo.id,
            'purchase_order': po_giza.id,
            'vault': self.vault_cairo.id,
            'amount': '100.00',
            'payment_date': '2026-11-20',
            'payment_method': 'cash',
        })
        self.assertEqual(resp_mis.status_code, 302)
        self.assertFalse(VendorPayment.objects.filter(purchase_order=po_giza).exists())


class VaultBalanceExceedingPaymentTestCase(TestCase):
    """
    Comprehensive tests for controlled vault balance limit exceeding
    (`treasury:payments/allow_vault_balance_exceeding`) exclusively on
    `/treasury/payments/create/` and `/vendor-payments/create/`.
    """

    PERM_CODENAME = 'treasury:payments/allow_vault_balance_exceeding'

    def setUp(self):
        from django.contrib.contenttypes.models import ContentType
        from accounts.models import RoleModuleScope
        from accounts.permission_registry import get_all_registered_permissions

        self.cairo = Area.objects.create(name='القاهرة - تجاوز', code='CAIRO-EX')
        self.giza = Area.objects.create(name='الجيزة - تجاوز', code='GIZA-EX')

        # Ensure all registered permissions exist in test DB
        vault_ct = ContentType.objects.get_for_model(Vault)
        self.perm_map = {}
        for p in get_all_registered_permissions():
            obj, _ = Permission.objects.get_or_create(
                codename=p['codename'],
                defaults={'name': p['name'], 'content_type': vault_ct},
            )
            self.perm_map[p['codename']] = obj

        self.exceed_perm = self.perm_map[self.PERM_CODENAME]

        # Canonical roles
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_active': True, 'is_system': True},
        )
        self.superadmin_role.is_super = True
        self.superadmin_role.is_active = True
        self.superadmin_role.save()
        self.superadmin_role.permissions.add(
            self.perm_map['module:treasury'],
            self.perm_map['treasury:payments/create'],
            self.perm_map['treasury:payments/list'],
            self.perm_map['treasury:vaults/view'],
            self.exceed_perm,
        )

        self.accountant_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_ACCOUNTANT,
            defaults={'display_name': 'محاسب', 'is_active': True, 'is_system': True},
        )
        self.accountant_role.is_active = True
        self.accountant_role.save()
        self.accountant_role.permissions.set([
            self.perm_map['module:treasury'],
            self.perm_map['treasury:payments/list'],
            self.perm_map['treasury:payments/create'],
            self.perm_map['treasury:payments/reverse'],
            self.perm_map['treasury:payments/import'],
            self.perm_map['treasury:vaults/view'],
            self.perm_map['treasury:vaults/transfer'],
            self.perm_map['treasury:transactions/list'],
            self.perm_map['treasury:transactions/create'],
            self.perm_map['treasury:transactions/reverse'],
            self.perm_map['module:purchases'],
            self.perm_map['purchases:orders/list'],
            self.perm_map['module:sales'],
            self.perm_map['sales:collections/create'],
            self.perm_map['sales:collections/delete'],
            self.exceed_perm,
        ])
        for mod in ('treasury', 'contacts', 'purchases', 'sales'):
            RoleModuleScope.objects.update_or_create(
                role=self.accountant_role, module=mod,
                defaults={'view_scope': 'all', 'manage_scope': 'all'},
            )

        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_area_manager': True, 'is_active': True, 'is_system': True},
        )
        self.manager_role.is_area_manager = True
        self.manager_role.is_active = True
        self.manager_role.save()
        self.manager_role.permissions.set([
            self.perm_map['module:treasury'],
            self.perm_map['treasury:payments/list'],
            self.perm_map['treasury:payments/create'],
            self.perm_map['treasury:vaults/view'],
            self.perm_map['module:contacts'],
            self.perm_map['contacts:contacts/list'],
            self.perm_map['module:purchases'],
            self.perm_map['purchases:orders/list'],
        ])
        for mod in ('treasury', 'contacts', 'purchases'):
            RoleModuleScope.objects.update_or_create(
                role=self.manager_role, module=mod,
                defaults={'view_scope': 'area', 'manage_scope': 'area'},
            )

        self.only_exceed_role = Role.objects.create(
            name='only_exceed_test', display_name='تجاوز فقط', is_active=True
        )
        self.only_exceed_role.permissions.set([
            self.perm_map['module:treasury'],
            self.exceed_perm,
        ])
        RoleModuleScope.objects.update_or_create(
            role=self.only_exceed_role, module='treasury',
            defaults={'view_scope': 'all', 'manage_scope': 'all'},
        )

        # Users
        self.superadmin_user = User.objects.create_superuser(
            username='sa_exceed@wea.com', email='sa_exceed@wea.com',
            password='Password123!', name='سوبر أدمن', role=self.superadmin_role,
        )
        self.superuser_no_role = User.objects.create_superuser(
            username='su_norole@wea.com', email='su_norole@wea.com',
            password='Password123!', name='سوبر بدون دور', role=None,
        )
        self.accountant_user = User.objects.create_user(
            username='acc_exceed@wea.com', email='acc_exceed@wea.com',
            password='Password123!', name='محاسب معتمد', role=self.accountant_role,
        )
        self.manager_cairo = User.objects.create_user(
            username='mgr_cairo_ex@wea.com', email='mgr_cairo_ex@wea.com',
            password='Password123!', name='مدير القاهرة', role=self.manager_role,
        )
        self.manager_cairo.assigned_areas.add(self.cairo)

        self.only_exceed_user = User.objects.create_user(
            username='only_ex@wea.com', email='only_ex@wea.com',
            password='Password123!', name='تجاوز فقط', role=self.only_exceed_role,
        )

        # Master data
        self.supplier_cairo = Contact.objects.create(
            serial_num=88101, name='مورد القاهرة للتجاوز', is_supplier=True, status='customer', area=self.cairo
        )
        self.supplier_giza = Contact.objects.create(
            serial_num=88102, name='مورد الجيزة للتجاوز', is_supplier=True, status='customer', area=self.giza
        )
        self.vault_cairo = Vault.objects.create(
            serial_num=8811, name='خزنة القاهرة للتجاوز', vault_type='cash',
            area=self.cairo, current_balance=Decimal('1000.00'), is_active=True
        )
        self.vault_giza = Vault.objects.create(
            serial_num=8812, name='خزنة الجيزة للتجاوز', vault_type='cash',
            area=self.giza, current_balance=Decimal('1000.00'), is_active=True
        )
        self.client = Client()

    def _post_payment(self, user, url_name='vendor_payment_create', vault=None, supplier=None, amount='1500.00', po=None, token=None):
        self.client.force_login(user)
        payload = {
            'supplier': (supplier or self.supplier_cairo).id,
            'vault': (vault or self.vault_cairo).id,
            'amount': str(amount),
            'payment_date': '2026-12-02',
            'payment_method': 'cash',
            'reference_number': 'REF-EX-1',
            'notes': 'اختبار تجاوز',
        }
        if po:
            payload['purchase_order'] = po.id
        if token is not None:
            payload['idempotency_token'] = token
        return self.client.post(reverse(url_name), payload)

    # --- A. Unauthorized payment creation ---
    def test_unauthorized_user_cannot_exceed_vault_balance(self):
        from treasury.models import VendorTransaction
        resp = self._post_payment(self.manager_cairo, amount='1500.00')
        self.assertEqual(resp.status_code, 302)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('1000.00'))
        self.assertEqual(VendorPayment.objects.count(), 0)
        self.assertEqual(VaultTransaction.objects.count(), 0)
        self.assertEqual(VendorTransaction.objects.count(), 0)

    def test_only_exceed_permission_without_payments_create_returns_403(self):
        resp = self._post_payment(self.only_exceed_user, amount='500.00')
        self.assertEqual(resp.status_code, 403)
        self.assertEqual(VendorPayment.objects.count(), 0)

    # --- B. Authorized payment creation (Accountant & Superadmin, both URL aliases, consecutive negative) ---
    def test_accountant_can_exceed_balance_with_audit_and_consecutive_overdraft(self):
        resp = self._post_payment(self.accountant_user, url_name='vendor_payment_create', amount='1500.00')
        self.assertEqual(resp.status_code, 302)
        self.assertEqual(resp.url, reverse('vendor_payments_list'))

        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-500.00'))
        payment = VendorPayment.objects.get()
        self.assertEqual(payment.amount, Decimal('1500.00'))
        vtx = VaultTransaction.objects.get(vault=self.vault_cairo)
        self.assertEqual(vtx.running_balance, Decimal('-500.00'))
        self.assertEqual(vtx.transaction_type, 'outflow')

        acc = VendorAccount.objects.get(supplier=self.supplier_cairo)
        self.assertEqual(acc.current_balance, Decimal('-1500.00'))

        log = SecurityAuditLog.objects.filter(action_type='VENDOR_PAYMENT_CREATED', record_id=payment.serial_num).first()
        self.assertIsNotNone(log)
        self.assertEqual(log.actor_id, self.accountant_user.id)
        self.assertEqual(log.previous_values.get('vault_balance'), '1000.00')
        self.assertEqual(log.new_values.get('previous_vault_balance'), '1000.00')
        self.assertEqual(log.new_values.get('new_vault_balance'), '-500.00')
        self.assertTrue(log.new_values.get('vault_balance_exceeded'))
        self.assertEqual(log.new_values.get('overdraft_amount'), '500.00')
        self.assertEqual(log.new_values.get('override_permission_used'), self.PERM_CODENAME)

        # Second payment against already-negative vault (-500 -> -700) via alias URL
        resp2 = self._post_payment(self.accountant_user, url_name='vendor_payment_create_alias', amount='200.00')
        self.assertEqual(resp2.status_code, 302)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-700.00'))

    def test_superadmin_can_exceed_balance_when_enabled(self):
        resp = self._post_payment(self.superadmin_user, amount='1200.00')
        self.assertEqual(resp.status_code, 302)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-200.00'))

    # --- C. Normal payment with sufficient balance ---
    def test_normal_payment_works_for_unauthorized_and_authorized_users(self):
        resp = self._post_payment(self.manager_cairo, amount='400.00')
        self.assertEqual(resp.status_code, 302)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('600.00'))
        payment = VendorPayment.objects.get()
        log = SecurityAuditLog.objects.filter(action_type='VENDOR_PAYMENT_CREATED', record_id=payment.serial_num).first()
        self.assertFalse(log.new_values.get('vault_balance_exceeded'))
        self.assertEqual(log.new_values.get('overdraft_amount'), '0.00')
        self.assertIsNone(log.new_values.get('override_permission_used'))

    # --- D & E. Role Settings, Superuser non-bypass, role=None fallback, and regression ---
    def test_superadmin_disabling_permission_in_role_settings_blocks_superadmin_and_superuser_no_role(self):
        from accounts.permissions import has_perm_or_admin, has_explicit_role_permission
        from master_data.templatetags.erp_tags import has_permission_filter
        from accounts.permission_registry import get_preset_codenames

        # Presets must not accidentally grant it in readonly/default
        self.assertNotIn(self.PERM_CODENAME, get_preset_codenames('readonly'))
        self.assertNotIn(self.PERM_CODENAME, get_preset_codenames('default'))

        # Initially enabled for superadmin & superuser(role=None)
        self.assertTrue(has_explicit_role_permission(self.superadmin_user, self.PERM_CODENAME))
        self.assertTrue(has_explicit_role_permission(self.superuser_no_role, self.PERM_CODENAME))
        self.assertTrue(has_perm_or_admin(self.superadmin_user, self.PERM_CODENAME))
        self.assertTrue(self.superadmin_user.has_permission(self.PERM_CODENAME))
        self.assertTrue(has_permission_filter(self.superadmin_user, self.PERM_CODENAME))

        # Disable via Role Settings POST on superadmin role (keeping other perms)
        self.client.force_login(self.superadmin_user)
        remaining_perm_ids = list(
            self.superadmin_role.permissions.exclude(codename=self.PERM_CODENAME).values_list('id', flat=True)
        )
        post_data = {
            'display_name': self.superadmin_role.display_name,
            'description': self.superadmin_role.description,
            'permissions': [str(pid) for pid in remaining_perm_ids],
        }
        res_edit = self.client.post(reverse('role_edit', args=[self.superadmin_role.pk]), post_data)
        self.assertEqual(res_edit.status_code, 302)

        self.superadmin_user.clear_perm_cache()
        self.superuser_no_role.clear_perm_cache()

        # Both superadmin_user AND superuser_no_role are now denied!
        for u in (self.superadmin_user, self.superuser_no_role):
            self.assertFalse(has_explicit_role_permission(u, self.PERM_CODENAME))
            self.assertFalse(has_perm_or_admin(u, self.PERM_CODENAME))
            self.assertFalse(u.has_permission(self.PERM_CODENAME))
            self.assertNotIn(self.PERM_CODENAME, u.get_effective_permission_codenames())
            self.assertFalse(has_permission_filter(u, self.PERM_CODENAME))
            # Unrelated standard permissions STILL bypass for superuser/superadmin!
            self.assertTrue(has_perm_or_admin(u, 'sales:orders/create'))
            self.assertTrue(u.has_permission('sales:orders/create'))
            self.assertIn('sales:orders/create', u.get_effective_permission_codenames())
            self.assertTrue(has_permission_filter(u, 'sales:orders/create'))

        # Actual HTTP POST now fails to exceed balance for superadmin & superuser_no_role
        self._post_payment(self.superadmin_user, amount='1500.00')
        self._post_payment(self.superuser_no_role, amount='1500.00')
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('1000.00'))
        self.assertEqual(VendorPayment.objects.count(), 0)

        # Missing / inactive canonical superadmin role fails closed for role=None superuser
        self.superadmin_role.permissions.add(self.exceed_perm)
        Role.objects.filter(pk=self.superadmin_role.pk).update(is_active=False)
        self.superuser_no_role.clear_perm_cache()
        self.assertFalse(has_explicit_role_permission(self.superuser_no_role, self.PERM_CODENAME))

    def test_role_settings_renders_permission_label_and_superadmin_note(self):
        self.client.force_login(self.superadmin_user)
        resp = self.client.get(reverse('role_edit', args=[self.superadmin_role.pk]))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'السماح بتجاوز رصيد الخزنة عند إنشاء دفعة')
        self.assertContains(resp, self.PERM_CODENAME)

    def test_migration_0015_adds_permission_only_to_superadmin_and_accountant_preserving_existing(self):
        import importlib
        from django.apps import apps
        mig = importlib.import_module('accounts.migrations.0015_seed_vault_balance_exceeding_permission')

        # Remove permission from superadmin & accountant, add a sentinel perm on manager & accountant
        sentinel_perm = self.perm_map['contacts:contacts/list']
        self.superadmin_role.permissions.remove(self.exceed_perm)
        self.accountant_role.permissions.remove(self.exceed_perm)
        self.accountant_role.permissions.add(sentinel_perm)
        self.manager_role.permissions.remove(self.exceed_perm)
        self.manager_role.permissions.add(sentinel_perm)

        # Run forward migration function
        mig.seed_vault_balance_exceeding_permission_forward(apps, None)

        self.assertTrue(self.superadmin_role.permissions.filter(codename=self.PERM_CODENAME).exists())
        self.assertTrue(self.accountant_role.permissions.filter(codename=self.PERM_CODENAME).exists())
        # Existing unrelated permissions preserved
        self.assertTrue(self.accountant_role.permissions.filter(pk=sentinel_perm.pk).exists())
        self.assertTrue(self.manager_role.permissions.filter(pk=sentinel_perm.pk).exists())
        # Other roles untouched (do NOT receive exceed_perm)
        self.assertFalse(self.manager_role.permissions.filter(codename=self.PERM_CODENAME).exists())
        rep_role = Role.objects.filter(name=Role.ROLE_REP).first()
        if rep_role:
            self.assertFalse(rep_role.permissions.filter(codename=self.PERM_CODENAME).exists())

    # --- F. Strict workflow isolation ---
    def test_strict_workflow_isolation_blocks_negative_in_all_other_workflows(self):
        from master_data.excel_importers import VendorPaymentsExcelImporter
        from sales.services import CollectionService

        # 1. Direct record_vendor_payment with default allow_negative_vault_balance=False
        with self.assertRaises(ValidationError):
            TreasuryService.record_vendor_payment(
                supplier=self.supplier_cairo, vault=self.vault_cairo,
                amount=Decimal('1500.00'), user=self.accountant_user,
            )

        # 2. Direct record_vendor_payment with allow_negative_vault_balance=True for unauthorized user
        with self.assertRaises(ValidationError):
            TreasuryService.record_vendor_payment(
                supplier=self.supplier_cairo, vault=self.vault_cairo,
                amount=Decimal('1500.00'), user=self.manager_cairo,
                allow_negative_vault_balance=True,
            )

        # 3. Excel VendorPaymentsExcelImporter blocks overdraft even for authorized accountant
        importer = VendorPaymentsExcelImporter(self.accountant_user)
        importer.prepare_context()
        cleaned, status_tag, errors = importer.validate_row(2, {
            'supplier': self.supplier_cairo.name,
            'vault': self.vault_cairo.name,
            'amount': '1500.00',
        }, set())
        self.assertEqual(status_tag, 'error')
        self.assertTrue(any('غير كافٍ' in e for e in errors))

        # 4. Manual withdrawal
        with self.assertRaises(ValidationError):
            TreasuryService.withdraw_funds(
                vault=self.vault_cairo, amount=Decimal('1500.00'),
                user=self.accountant_user, description='سحب اختبار'
            )

        # 5. Manual outflow
        with self.assertRaises(ValidationError):
            TreasuryService.record_vault_manual_transaction(
                vault=self.vault_cairo, tx_type='outflow', amount=Decimal('1500.00'),
                user=self.accountant_user, description='مصروف اختبار'
            )

        # 6. Vault transfer
        with self.assertRaises(ValidationError):
            TreasuryService.transfer_funds(
                source_vault=self.vault_cairo, destination_vault=self.vault_giza,
                amount=Decimal('1500.00'), user=self.accountant_user,
            )

        # 7. Collection reversal blocked if vault lacks funds after overdraft payment
        cust = Contact.objects.create(
            serial_num=88109, name='عميل عكس تحصيل', is_customer=True, status='customer', area=self.cairo
        )
        col = CollectionService.record_collection(
            customer=cust, vault=self.vault_cairo, amount=Decimal('500.00'), user=self.accountant_user
        )
        # Vault now 1500; authorized payment of 2000 pushes vault to -500
        TreasuryService.record_vendor_payment(
            supplier=self.supplier_cairo, vault=self.vault_cairo, amount=Decimal('2000.00'),
            user=self.accountant_user, allow_negative_vault_balance=True,
        )
        with self.assertRaises(ValidationError):
            CollectionService.reverse_collection(col, self.accountant_user, reason='عكس اختبار')

    # --- G. Financial integrity: reversal, PO cap rollback, idempotency ---
    def test_overdraft_reversal_after_deposit_and_po_cap_rollback(self):
        cat = ProductCategory.objects.create(name='أدوية تجاوز')
        prod = Product.objects.create(
            name='دواء تجاوز', sku_code='EX-PROD-1', retail_price=Decimal('100.00'),
            default_purchase_cost=Decimal('50.00'), category=cat
        )
        wh = Warehouse.objects.create(name='مخزن تجاوز', code='WH-EX-1', area=self.cairo, is_active=True)
        po = PurchaseOrderService.create_order(
            supplier=self.supplier_cairo, target_warehouse=wh, order_date=timezone.now().date(),
            items_data=[{'product': prod, 'quantity': Decimal('15'), 'unit_price': Decimal('100.00')}],
            user=self.superadmin_user
        )
        # PO grand_total = 1500; overpayment of 1800 must fail and roll back vault completely
        resp_over = self._post_payment(self.accountant_user, amount='1800.00', po=po)
        self.assertEqual(resp_over.status_code, 302)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('1000.00'))
        self.assertEqual(VendorPayment.objects.count(), 0)

        # Valid PO payment of 1500 exceeds vault (1000 -> -500)
        self._post_payment(self.accountant_user, amount='1500.00', po=po)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-500.00'))
        payment = VendorPayment.objects.get()

        # Subsequent deposit of 200 (-500 -> -300)
        TreasuryService.deposit_funds(self.vault_cairo, Decimal('200.00'), self.accountant_user, 'إيداع تغطية')
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-300.00'))

        # Reverse the 1500 payment (-300 + 1500 = +1200)
        TreasuryService.reverse_vendor_payment(payment, self.accountant_user, reason='تصحيح سند')
        self.vault_cairo.refresh_from_db()
        po.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('1200.00'))
        self.assertEqual(po.outstanding_balance, Decimal('1500.00'))

    def test_idempotency_token_prevents_duplicate_payment_and_survives_validation_error(self):
        self.client.force_login(self.accountant_user)
        get_resp = self.client.get(reverse('vendor_payment_create'))
        token = get_resp.context['idempotency_token']
        self.assertTrue(token)

        # 1. Failed validation (negative amount) should NOT permanently consume token
        self._post_payment(self.accountant_user, amount='-10.00', token=token)
        self.assertEqual(VendorPayment.objects.count(), 0)

        # 2. Valid submission with same token succeeds
        self._post_payment(self.accountant_user, amount='1500.00', token=token)
        self.assertEqual(VendorPayment.objects.count(), 1)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-500.00'))

        # 3. Duplicate submission with same token is blocked
        self._post_payment(self.accountant_user, amount='1500.00', token=token)
        self.assertEqual(VendorPayment.objects.count(), 1)
        self.vault_cairo.refresh_from_db()
        self.assertEqual(self.vault_cairo.current_balance, Decimal('-500.00'))

    # --- H. Data scope enforcement ---
    def test_exceed_permission_does_not_bypass_vault_or_supplier_scope(self):
        # Grant exceed permission to manager_cairo (scoped to Cairo only)
        self.manager_role.permissions.add(self.exceed_perm)
        self.manager_cairo.clear_perm_cache()

        # Out-of-scope Giza vault -> 403
        resp_v = self._post_payment(self.manager_cairo, vault=self.vault_giza, amount='1500.00')
        self.assertEqual(resp_v.status_code, 403)
        self.assertEqual(VendorPayment.objects.count(), 0)

        # Out-of-scope Giza supplier -> 403
        resp_s = self._post_payment(self.manager_cairo, supplier=self.supplier_giza, amount='1500.00')
        self.assertEqual(resp_s.status_code, 403)
        self.assertEqual(VendorPayment.objects.count(), 0)

        # AJAX vault search excludes Giza vault for Cairo manager
        self.client.force_login(self.manager_cairo)
        api_resp = self.client.get(reverse('purchases_vaults_search_api'))
        self.assertEqual(api_resp.status_code, 200)
        returned_ids = [r['id'] for r in api_resp.json()['results']]
        self.assertIn(self.vault_cairo.id, returned_ids)
        self.assertNotIn(self.vault_giza.id, returned_ids)

    # --- I. UI, Negative Balance Display & Dashboard Formatting ---
    def test_ui_preview_modal_and_negative_balance_displays(self):
        from master_data.views import _format_metric_amount

        # Dashboard negative formatting
        self.assertEqual(_format_metric_amount(Decimal('1500000')), '1.5M جنيه')
        self.assertEqual(_format_metric_amount(Decimal('-1500000')), '-1.5M جنيه')
        self.assertEqual(_format_metric_amount(Decimal('-25000')), '-25k جنيه')
        self.assertEqual(_format_metric_amount(Decimal('-1500')), '-1.5k جنيه')
        self.assertEqual(_format_metric_amount(Decimal('-500')), '-500 جنيه')

        # Authorized user GET on both URL aliases sees overdraft modal & flag
        self.client.force_login(self.accountant_user)
        for url_name in ('vendor_payment_create', 'vendor_payment_create_alias'):
            r_auth = self.client.get(reverse(url_name))
            self.assertEqual(r_auth.status_code, 200)
            self.assertContains(r_auth, 'CAN_EXCEED_VAULT_BALANCE = true')
            self.assertContains(r_auth, 'id="vaultOverdraftConfirmModal"')
            self.assertContains(r_auth, 'data-balance="1000.00"')

        # Unauthorized user GET sees false flag, no modal, and no internal codename leak
        self.client.force_login(self.manager_cairo)
        r_unauth = self.client.get(reverse('vendor_payment_create'))
        self.assertEqual(r_unauth.status_code, 200)
        self.assertContains(r_unauth, 'CAN_EXCEED_VAULT_BALANCE = false')
        self.assertNotContains(r_unauth, 'id="vaultOverdraftConfirmModal"')
        self.assertNotContains(r_unauth, self.PERM_CODENAME)

        # Create negative balance and verify all treasury display pages render cleanly
        self._post_payment(self.accountant_user, amount='1500.00')
        self.client.force_login(self.accountant_user)

        r_list = self.client.get(reverse('vaults_list'))
        self.assertEqual(r_list.status_code, 200)
        self.assertContains(r_list, 'text-rose-700')
        self.assertContains(r_list, 'عجز')

        r_detail = self.client.get(reverse('vault_detail', args=[self.vault_cairo.pk]))
        self.assertEqual(r_detail.status_code, 200)
        self.assertContains(r_detail, 'رصيد مكشوف (سالب)')
        self.assertContains(r_detail, '-500')

        r_txs = self.client.get(reverse('vault_transactions_list'))
        self.assertEqual(r_txs.status_code, 200)
        self.assertContains(r_txs, 'text-rose-700')





