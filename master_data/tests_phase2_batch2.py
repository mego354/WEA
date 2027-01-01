"""
Phase 2 — Batch 2 Verification Suite:
- SYS-04 Phase A: Sales VAT UI (`tax_percentage[]`, auto-fill `Product.tax_percentage`, bounds validation 0..100,
  PO `data-tax` auto-fill, zero changes to frozen Tax-After-Order-Discount or COA VAT split)
- SYS-06: Independent yearly fiscal invoice (`INV-YYYY-00001`) & credit note (`CN-YYYY-00001`) numbering,
  no allocation on draft/pending/rejected, year rollover, immutability on edit/reprint, legacy fallback,
  labeled legal headers (CR/Tax ID/phone/email), party tax_id/CR on PDF & print, PNG demo logo
- SYS-16 / BONUS-05: `scripts/backup.sh` `--confirm CLEAN`, `docker-compose.yml` daily backup loop,
  `BackupRunLog` model & ImmutableAdminMixin, `/settings/backups/` RBAC (`settings:backups/{view,create,download}`),
  `EXPLICIT_ROLE_ONLY_PERMISSIONS` enforcement on download, strict path-traversal rejection, `system.backup_failed` notification
"""

import os
import tempfile
import threading
import time
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.db import close_old_connections, connection
from django.test import TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounts.permission_registry import EXPLICIT_ROLE_ONLY_PERMISSIONS
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import InventoryStock, Warehouse
from master_data.db_ops.backup import (
    BackupInProgressError,
    _acquire_backup_lock,
    resolve_safe_backup_path,
    run_logged_backup,
    sanitize_backup_error_message,
)
from master_data.invoice_context import build_order_invoice_context
from master_data.models import Area, BackupRunLog, CompanyProfile, SalesSettings
from master_data.pdf_service import generate_order_pdf
from master_data.sequence_service import DocumentSequenceService
from notifications.models import Notification
from purchases.services import PurchaseOrderService, PurchaseReturnOrderService
from sales.models import CustomerTransaction, SalesOrder, SalesOrderItem, SalesReturnOrder
from sales.services import SalesOrderService, SalesReturnOrderService

User = get_user_model()


class Batch2SalesVATAndFiscalNumberingTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b2_admin', email='b2_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )
        self.rep_role = Role.objects.get(name='rep')
        self.rep = User.objects.create_user(
            username='b2_rep', email='b2_rep@example.com', password='Password123!',
            role=self.rep_role,
        )
        self.gov = Area.objects.create(name='القاهرة', code='B2-CAI')
        self.brick = Area.objects.create(name='التجمع', code='B2-TAG', parent=self.gov)
        self.rep.assigned_areas.add(self.brick)

        self.customer = Contact.objects.create(
            name='عميل ضريبي B2',
            is_customer=True,
            status='customer',
            area=self.gov,
            brick=self.brick,
            tax_id='456-789-123',
            commercial_registry='987654',
            mobile='01099887766',
        )
        self.cat = ProductCategory.objects.create(name='عام', code='B2-CAT')
        self.prod = Product.objects.create(
            name='منتج خاضع للضريبة',
            sku_code='B2-VAT-01',
            category=self.cat,
            retail_price=Decimal('200.00'),
            default_purchase_cost=Decimal('120.00'),
            tax_percentage=Decimal('14.00'),
            is_active=True,
            sellable=True,
        )
        self.wh = Warehouse.objects.create(name='مخزن B2', code='WH-B2', is_main=True, is_active=True, area=self.gov)
        InventoryStock.objects.create(warehouse=self.wh, product=self.prod, qty_on_hand=Decimal('100.00'), product_cost=Decimal('120.00'))

    def test_sales_vat_ui_renders_product_tax_and_rejects_out_of_bounds_tax(self):
        self.client.force_login(self.admin)

        # Create & Edit forms render VAT column, tax_percentage[] inputs, and Product.tax_percentage (14.00)
        res_create = self.client.get(reverse('sales_order_create'))
        self.assertEqual(res_create.status_code, 200)
        self.assertContains(res_create, 'tax_percentage[]')
        self.assertContains(res_create, 'ض.ق.م %')
        self.assertContains(res_create, 'tax: 14.00')
        self.assertContains(res_create, 'taxTotalDisplay')

        # PO create form includes data-tax attribute
        res_po = self.client.get(reverse('purchase_order_create'))
        self.assertEqual(res_po.status_code, 200)
        self.assertContains(res_po, 'data-tax="14.00"')

        # Service rejects negative or >100 tax percentage on create_order
        with self.assertRaises(ValidationError):
            SalesOrderService.create_order(
                customer=self.customer,
                source_warehouse=self.wh,
                order_date=timezone.localdate(),
                items_data=[{'product': self.prod, 'quantity': Decimal('2'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('150.00')}],
                user=self.admin,
            )
        with self.assertRaises(ValidationError):
            SalesOrderService.create_order(
                customer=self.customer,
                source_warehouse=self.wh,
                order_date=timezone.localdate(),
                items_data=[{'product': self.prod, 'quantity': Decimal('2'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('-5.00')}],
                user=self.admin,
            )

        # Valid 14% VAT persisted accurately through POST
        res_post = self.client.post(reverse('sales_order_create'), {
            'customer': str(self.customer.id),
            'warehouse': str(self.wh.id),
            'order_date': date(2026, 6, 15).isoformat(),
            'product_id[]': [str(self.prod.id)],
            'quantity[]': ['5'],
            'unit_price[]': ['200.00'],
            'discount_percentage[]': ['0'],
            'tax_percentage[]': ['14.00'],
            'custom_discount_percentage': '0',
            'custom_discount_amount': '0',
            'shipping_fees': '0',
        })
        self.assertEqual(res_post.status_code, 302)
        so = SalesOrder.objects.order_by('-id').first()
        self.assertEqual(so.subtotal, Decimal('1000.00'))
        self.assertEqual(so.tax_amount, Decimal('140.00'))
        self.assertEqual(so.grand_total, Decimal('1140.00'))

        # Edit form also shows VAT column & preserves 14.00
        res_edit = self.client.get(reverse('sales_order_edit', args=[so.pk]))
        self.assertEqual(res_edit.status_code, 200)
        self.assertContains(res_edit, 'tax_percentage[]')
        self.assertContains(res_edit, 'taxPercentage: "14.00"')

    def test_fiscal_invoice_and_credit_note_numbering_lifecycle_and_legal_pdf(self):
        # Configure SalesSettings so rep orders sit in pending without financial posting
        scfg = SalesSettings.get_settings()
        scfg.require_manager_approval = True
        scfg.apply_stock_on_submission = False
        scfg.apply_financial_on_submission = False
        scfg.save()

        # 1. Pending rep order gets NO invoice_number yet
        rep_wh = self.rep.get_default_warehouse() or self.wh
        if rep_wh.pk != self.wh.pk:
            InventoryStock.objects.get_or_create(
                warehouse=rep_wh, product=self.prod,
                defaults={'qty_on_hand': Decimal('20.00'), 'product_cost': Decimal('120.00')},
            )
        pending_so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=rep_wh,
            order_date=date(2026, 5, 10),
            items_data=[{'product': self.prod, 'quantity': Decimal('2'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.rep,
        )
        self.assertEqual(pending_so.status, 'pending')
        self.assertIsNone(pending_so.invoice_number)

        # 2. Approved/invoiced order receives sequential INV-2026-00001
        so_2026_1 = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 5, 11),
            items_data=[{'product': self.prod, 'quantity': Decimal('3'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.admin,
        )
        self.assertEqual(so_2026_1.invoice_number, 'INV-2026-00001')
        self.assertEqual(so_2026_1.invoice_date, date(2026, 5, 11))

        # 3. Year rollover resets independently for 2027 -> INV-2027-00001
        so_2027_1 = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2027, 1, 2),
            items_data=[{'product': self.prod, 'quantity': Decimal('1'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.admin,
        )
        self.assertEqual(so_2027_1.invoice_number, 'INV-2027-00001')

        # 4. Re-invoking invoice_order or editing does NOT overwrite invoice_number
        SalesOrderService.invoice_order(so_2026_1, self.admin)
        so_2026_1.refresh_from_db()
        self.assertEqual(so_2026_1.invoice_number, 'INV-2026-00001')

        # 5. Settled SalesReturnOrder receives CN-2026-00001
        orig_item = so_2026_1.items.first()
        sr = SalesReturnOrderService.create_return_order(
            sales_order=so_2026_1,
            customer=self.customer,
            target_warehouse=self.wh,
            order_date=date(2026, 5, 12),
            items_data=[{'original_item': orig_item, 'product': self.prod, 'quantity': Decimal('1'), 'condition': 'resalable'}],
            user=self.admin,
        )
        self.assertEqual(sr.credit_note_number, 'CN-2026-00001')
        self.assertEqual(sr.credit_note_date, date(2026, 5, 12))

        # 6. Legacy row without invoice_number honestly falls back to order_number in invoice_context
        legacy_so = SalesOrder.objects.create(
            customer=self.customer, source_warehouse=self.wh,
            order_date=date(2025, 12, 1), status='invoiced',
            subtotal=Decimal('100.00'), grand_total=Decimal('100.00'),
            created_by=self.admin,
        )
        ctx_legacy = build_order_invoice_context(legacy_so, user=self.admin)
        self.assertEqual(ctx_legacy['fiscal_number'], '')
        self.assertEqual(ctx_legacy['display_number'], legacy_so.order_number)

        # 7. Legal headers + PNG logo render cleanly in print view & PDF
        prof = CompanyProfile.get_settings()
        prof.company_name = 'شركة اختبار قانوني'
        prof.commercial_registry = '112233'
        prof.tax_id = '999-888-777'
        prof.phone = '01001122334'
        prof.email = 'legal@test.example'
        prof.save()

        self.client.force_login(self.admin)
        res_print = self.client.get(reverse('sales_order_print', args=[so_2026_1.pk]))
        self.assertEqual(res_print.status_code, 200)
        self.assertContains(res_print, 'INV-2026-00001')
        self.assertContains(res_print, 'س.ت:')
        self.assertContains(res_print, '112233')
        self.assertContains(res_print, 'ب.ض:')
        self.assertContains(res_print, '999-888-777')
        self.assertContains(res_print, '456-789-123')
        self.assertContains(res_print, '987654')

        pdf_bytes, _ = generate_order_pdf('salesorder', so_2026_1, user=self.admin)
        self.assertTrue(pdf_bytes.startswith(b'%PDF'))

        # 8. REV-P3-01: Invoice context uses uniform dd/mm/yyyy date format
        ctx_2026 = build_order_invoice_context(so_2026_1, user=self.admin)
        self.assertEqual(ctx_2026['order_date_str'], '11/05/2026')
        self.assertEqual(ctx_2026['fiscal_date_str'], '11/05/2026')

    def test_service_vat_bounds_on_purchases_and_returns_and_rejected_invoice_traceability(self):
        """REV-P2-05: PurchaseOrder/PurchaseReturn/SalesReturn enforce 0..100 VAT; rejected fiscal invoice never reused."""
        supplier = Contact.objects.create(name='مورد ضريبي B2', is_supplier=True, status='customer', area=self.gov)
        base_so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 6, 1),
            items_data=[{'product': self.prod, 'quantity': Decimal('3'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.admin,
        )
        SalesOrderService.deliver_order(base_so, self.admin)
        base_orig_item = base_so.items.first()

        # PurchaseOrderService, PurchaseReturnOrderService & SalesReturnOrderService reject <0 and >100 VAT
        for bad_tax in (Decimal('-1.00'), Decimal('101.00')):
            with self.assertRaisesMessage(ValidationError, 'نسبة الضريبة'):
                PurchaseOrderService.create_order(
                    supplier=supplier,
                    target_warehouse=self.wh,
                    order_date=date(2026, 6, 1),
                    items_data=[{'product': self.prod, 'quantity': Decimal('2'), 'unit_price': Decimal('100.00'), 'tax_percentage': bad_tax}],
                    user=self.admin,
                )
            with self.assertRaisesMessage(ValidationError, 'نسبة الضريبة'):
                PurchaseReturnOrderService.create_return_order(
                    supplier=supplier,
                    warehouse=self.wh,
                    order_date=date(2026, 6, 1),
                    items_data=[{'product': self.prod, 'quantity': Decimal('1'), 'unit_price': Decimal('100.00'), 'tax_percentage': bad_tax}],
                    user=self.admin,
                )
            with self.assertRaisesMessage(ValidationError, 'نسبة الضريبة'):
                SalesReturnOrderService.create_return_order(
                    sales_order=base_so,
                    customer=self.customer,
                    target_warehouse=self.wh,
                    order_date=date(2026, 6, 1),
                    items_data=[{'original_item': base_orig_item, 'product': self.prod, 'quantity': Decimal('1'), 'unit_price': Decimal('100.00'), 'tax_percentage': bad_tax, 'condition': 'resalable'}],
                    user=self.admin,
                )

        # Rejected pending order that posted financials on submission preserves invoice_number & never reuses it
        scfg = SalesSettings.get_settings()
        scfg.require_manager_approval = True
        scfg.apply_stock_on_submission = False
        scfg.apply_financial_on_submission = True
        scfg.save()

        rep_wh = self.rep.get_default_warehouse() or self.wh
        if rep_wh.pk != self.wh.pk:
            InventoryStock.objects.get_or_create(
                warehouse=rep_wh, product=self.prod,
                defaults={'qty_on_hand': Decimal('20.00'), 'product_cost': Decimal('120.00')},
            )
        pending_posted = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=rep_wh,
            order_date=date(2026, 7, 1),
            items_data=[{'product': self.prod, 'quantity': Decimal('1'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.rep,
        )
        allocated_inv = pending_posted.invoice_number
        self.assertIsNotNone(allocated_inv)
        self.assertTrue(allocated_inv.startswith('INV-2026-'))

        SalesOrderService.reject_order(pending_posted, self.admin, reason='رفض إداري')
        pending_posted.refresh_from_db()
        self.assertEqual(pending_posted.status, 'rejected')
        self.assertEqual(pending_posted.invoice_number, allocated_inv)

        rev_tx = CustomerTransaction.objects.filter(sales_order=pending_posted, reason='adjustment', transaction_type='credit').order_by('-id').first()
        self.assertIsNotNone(rev_tx)
        self.assertIn(allocated_inv, rev_tx.description)

        # Subsequent order receives the NEXT invoice number (allocated_inv is never reused)
        next_so = SalesOrderService.create_order(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=date(2026, 7, 2),
            items_data=[{'product': self.prod, 'quantity': Decimal('1'), 'unit_price': Decimal('200.00'), 'tax_percentage': Decimal('14.00')}],
            user=self.admin,
        )
        self.assertNotEqual(next_so.invoice_number, allocated_inv)


class Batch2BackupManagementAndSecurityTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b2_bk_admin', email='b2_bk_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )
        self.viewer_role = Role.objects.create(name='b2_backup_viewer', is_super=False)
        for code in ('module:settings', 'settings:backups/view'):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                self.viewer_role.permissions.add(p)
        self.viewer = User.objects.create_user(
            username='b2_bk_viewer', email='b2_bk_viewer@example.com', password='Password123!',
            role=self.viewer_role,
        )
        self.no_perm_role = Role.objects.create(name='b2_no_backup', is_super=False)
        self.no_perm_user = User.objects.create_user(
            username='b2_bk_none', email='b2_bk_none@example.com', password='Password123!',
            role=self.no_perm_role,
        )

    def test_scripts_and_compose_include_backup_fixes(self):
        backup_sh = (Path(settings.BASE_DIR) / 'scripts' / 'backup.sh').read_text(encoding='utf-8')
        self.assertIn('db_backup_clean --apply --confirm CLEAN', backup_sh)
        self.assertNotIn('db_backup_clean --apply\n', backup_sh)

        compose_yml = (Path(settings.BASE_DIR) / 'docker-compose.yml').read_text(encoding='utf-8')
        self.assertIn('python manage.py db_backup --label daily', compose_yml)
        self.assertIn('db_backup_clean --apply --confirm CLEAN', compose_yml)

    def test_backup_download_permission_is_explicit_role_only_and_blocks_path_traversal(self):
        self.assertIn('settings:backups/download', EXPLICIT_ROLE_ONLY_PERMISSIONS)

        with tempfile.TemporaryDirectory(prefix='b2_bk_test_') as tmpdir:
            bdir = Path(tmpdir)
            sample = bdir / 'sqlite_web_20261231_120000.sqlite3'
            sample.write_bytes(b'SQLite format 3\x00' + b'0' * 256)
            outside = bdir.parent / 'secret_outside.sqlite3'
            outside.write_bytes(b'SECRET')

            # Path traversal strictly blocked
            self.assertIsNone(resolve_safe_backup_path('../secret_outside.sqlite3', backup_dir=bdir))
            self.assertIsNone(resolve_safe_backup_path('..\\secret_outside.sqlite3', backup_dir=bdir))
            self.assertIsNone(resolve_safe_backup_path('arbitrary.txt', backup_dir=bdir))
            self.assertEqual(resolve_safe_backup_path(sample.name, backup_dir=bdir), sample.resolve())

            with override_settings(DB_BACKUP_DIR=bdir):
                # Unauthorized user gets 403
                self.client.force_login(self.no_perm_user)
                self.assertEqual(self.client.get(reverse('backups_settings')).status_code, 403)
                self.assertEqual(self.client.post(reverse('backup_create_now')).status_code, 403)
                self.assertEqual(self.client.get(reverse('backup_download', args=[sample.name])).status_code, 403)

                # Viewer can see page (no create/download)
                self.client.force_login(self.viewer)
                res_v = self.client.get(reverse('backups_settings'))
                self.assertEqual(res_v.status_code, 200)
                self.assertContains(res_v, sample.name)
                self.assertContains(res_v, 'التخزين محلي على خادم التركيب فقط')
                self.assertEqual(self.client.post(reverse('backup_create_now')).status_code, 403)
                self.assertEqual(self.client.get(reverse('backup_download', args=[sample.name])).status_code, 403)

                # Superadmin WITH settings:backups/download downloads cleanly & writes SecurityAuditLog
                from django.core.signals import request_finished
                from django.db import close_old_connections

                self.client.force_login(self.admin)
                res_dl = self.client.get(reverse('backup_download', args=[sample.name]))
                self.assertEqual(res_dl.status_code, 200)
                # Close FileResponse without triggering close_old_connections inside TestCase's
                # class-level atomic transaction (which aborts MySQL/MariaDB connections).
                request_finished.disconnect(close_old_connections)
                try:
                    res_dl.close()
                finally:
                    request_finished.connect(close_old_connections)
                self.assertTrue(
                    SecurityAuditLog.objects.filter(action_type='DB_BACKUP_DOWNLOADED', record_name=sample.name).exists()
                )

                # Revoking settings:backups/download from superadmin role blocks EVEN is_superuser!
                dl_perm = Permission.objects.filter(codename='settings:backups/download').order_by('id').first()
                self.super_role.permissions.remove(dl_perm)
                self.assertEqual(self.client.get(reverse('backup_download', args=[sample.name])).status_code, 403)
                self.super_role.permissions.add(dl_perm)

            outside.unlink(missing_ok=True)

    def test_run_logged_backup_records_success_and_emits_notification_on_failure(self):
        with tempfile.TemporaryDirectory(prefix='b2_bk_run_') as tmpdir:
            bdir = Path(tmpdir)
            fake_path = bdir / 'sqlite_web_20261231_120500.sqlite3'
            fake_path.write_bytes(b'x' * 512)

            with patch(
                'master_data.db_ops.backup.create_backup',
                return_value={
                    'path': str(fake_path),
                    'vendor': 'sqlite',
                    'label': 'web',
                    'size_bytes': 512,
                    'sha256': 'a' * 64,
                    'verified': True,
                },
            ):
                res = run_logged_backup(label='web', trigger_type='manual', user=self.admin, output_dir=bdir)
                log = BackupRunLog.objects.get(pk=res['run_log_id'])
                self.assertEqual(log.status, 'success')
                self.assertEqual(log.artifact_filename, fake_path.name)
                self.assertTrue(log.verified)

            # Failure path sanitizes password, logs failed BackupRunLog, and emits system.backup_failed
            with patch(
                'master_data.db_ops.backup.create_backup',
                side_effect=RuntimeError('mysqldump failed password=TopSecret123 mysql://root:MyPass@db/erp'),
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    with self.assertRaises(RuntimeError):
                        run_logged_backup(label='daily', trigger_type='scheduled', user=None, output_dir=bdir)

            fail_log = BackupRunLog.objects.filter(status='failed').order_by('-id').first()
            self.assertIsNotNone(fail_log)
            self.assertNotIn('TopSecret123', fail_log.error_message)
            self.assertNotIn('MyPass', fail_log.error_message)
            self.assertIn('[REDACTED]', fail_log.error_message)
            self.assertTrue(
                Notification.objects.filter(recipient=self.admin, event_code='system.backup_failed').exists()
            )

            # REV-P2-03: Repeated scheduled failure on the same day is deduplicated (no notification storm)
            before_notif_cnt = Notification.objects.filter(recipient=self.admin, event_code='system.backup_failed').count()
            with patch(
                'master_data.db_ops.backup.create_backup',
                side_effect=RuntimeError('second scheduled failure'),
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    with self.assertRaises(RuntimeError):
                        run_logged_backup(label='daily', trigger_type='scheduled', user=None, output_dir=bdir)
            after_notif_cnt = Notification.objects.filter(recipient=self.admin, event_code='system.backup_failed').count()
            self.assertEqual(after_notif_cnt, before_notif_cnt)

    def test_backup_lock_sanitization_symlink_escape_and_manual_post_workflow(self):
        """REV-P2-03 & P3-05: concurrency lock, stale recovery, path sanitization, symlink containment & POST /create/."""
        # 1. Error sanitization strips both secrets and absolute filesystem paths
        raw = r'Error opening C:\Users\secret\db.sqlite3 and /var/backups/secret.sql password=MySecret!'
        sanitized = sanitize_backup_error_message(raw)
        self.assertNotIn('MySecret!', sanitized)
        self.assertNotIn(r'C:\Users\secret', sanitized)
        self.assertNotIn('/var/backups/secret.sql', sanitized)

        with tempfile.TemporaryDirectory(prefix='b2_bk_lock_') as tmpdir:
            bdir = Path(tmpdir)
            # 2. Overlapping lock rejected with BackupInProgressError and cleaned up after exit
            with _acquire_backup_lock(bdir):
                with self.assertRaises(BackupInProgressError):
                    with _acquire_backup_lock(bdir):
                        pass
            self.assertFalse((bdir / '.backup.lock').exists())

            # 3. Stale lock (>1800s old) is safely recovered
            stale_lock = bdir / '.backup.lock'
            stale_lock.write_text('pid=99999 token=stale', encoding='utf-8')
            old_ts = time.time() - 3600
            os.utime(stale_lock, (old_ts, old_ts))
            with _acquire_backup_lock(bdir):
                self.assertTrue(stale_lock.exists())
                self.assertNotIn('token=stale', stale_lock.read_text(encoding='utf-8'))
            self.assertFalse(stale_lock.exists())

            # 4. Symlink / resolved-outside containment rejection (real OS symlink where supported)
            escape_candidate = bdir / 'sqlite_escape_20261231_120000.sqlite3'
            outside_target = bdir.parent / 'outside_db.sqlite3'
            outside_target.write_bytes(b'SECRET')
            try:
                try:
                    escape_candidate.symlink_to(outside_target)
                    self.assertIsNone(resolve_safe_backup_path(escape_candidate.name, backup_dir=bdir))
                except (OSError, NotImplementedError):
                    escape_candidate.write_bytes(b'x')
                    orig_resolve = Path.resolve

                    def _fake_resolve(self_path, *args, **kwargs):
                        if self_path.name == escape_candidate.name:
                            return orig_resolve(outside_target, *args, **kwargs)
                        return orig_resolve(self_path, *args, **kwargs)

                    with patch.object(Path, 'resolve', _fake_resolve):
                        self.assertIsNone(resolve_safe_backup_path(escape_candidate.name, backup_dir=bdir))
            finally:
                outside_target.unlink(missing_ok=True)

            # 5. Manual POST /settings/backups/create/ sanitizes failures and handles BackupInProgressError
            self.client.force_login(self.admin)
            with override_settings(DB_BACKUP_DIR=bdir):
                with patch(
                    'master_data.backup_views.run_logged_backup',
                    side_effect=RuntimeError(r'failed at C:\secret\path\db.sql password=LeakMe99'),
                ):
                    res_fail = self.client.post(reverse('backup_create_now'), follow=True)
                    self.assertEqual(res_fail.status_code, 200)
                    body = res_fail.content.decode('utf-8')
                    self.assertNotIn('LeakMe99', body)
                    self.assertNotIn(r'C:\secret\path', body)

                with patch(
                    'master_data.backup_views.run_logged_backup',
                    side_effect=BackupInProgressError('عملية نسخ احتياطي أخرى قيد التنفيذ حالياً.'),
                ):
                    res_busy = self.client.post(reverse('backup_create_now'), follow=True)
                    self.assertEqual(res_busy.status_code, 200)
                    self.assertContains(res_busy, 'قيد التنفيذ')


class Batch2FiscalSequenceConcurrencyTests(TransactionTestCase):
    """REV-P3-05: Concurrent allocation of INV-YYYY-00001 and CN-YYYY-00001 produces unique strictly sequential numbers."""

    def test_concurrent_fiscal_invoice_and_credit_note_sequences_unique(self):
        inv_results = []
        cn_results = []
        errors = []

        if connection.vendor == 'sqlite':
            for _ in range(4):
                inv_results.append(
                    DocumentSequenceService.next_yearly_code('sales_fiscal_invoice', year=2028, base_prefix='INV', padding=5)
                )
                cn_results.append(
                    DocumentSequenceService.next_yearly_code('sales_credit_note', year=2028, base_prefix='CN', padding=5)
                )
        else:
            barrier = threading.Barrier(4)
            lock = threading.Lock()

            def _worker(_idx):
                close_old_connections()
                try:
                    barrier.wait(timeout=5)
                    inv_code = DocumentSequenceService.next_yearly_code(
                        'sales_fiscal_invoice', year=2028, base_prefix='INV', padding=5
                    )
                    cn_code = DocumentSequenceService.next_yearly_code(
                        'sales_credit_note', year=2028, base_prefix='CN', padding=5
                    )
                    with lock:
                        inv_results.append(inv_code)
                        cn_results.append(cn_code)
                except Exception as exc:
                    with lock:
                        errors.append(exc)
                finally:
                    close_old_connections()

            threads = [threading.Thread(target=_worker, args=(i,)) for i in range(4)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=15)

        self.assertEqual(errors, [])
        self.assertEqual(sorted(inv_results), ['INV-2028-00001', 'INV-2028-00002', 'INV-2028-00003', 'INV-2028-00004'])
        self.assertEqual(sorted(cn_results), ['CN-2028-00001', 'CN-2028-00002', 'CN-2028-00003', 'CN-2028-00004'])
