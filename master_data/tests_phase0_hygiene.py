from decimal import Decimal
from django.test import TestCase, RequestFactory
from django.utils import timezone
from django.contrib.admin.sites import AdminSite

from accounts.models import User, Role
from activities.models import Visit, VisitPlan, VisitPlanEditRequest, ApprovalAuditLog
from activities.admin import VisitAdmin, VisitPlanEditRequestAdmin
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import Warehouse, InventoryMemo
from master_data.models import Area
from purchases.models import PurchaseOrder
from purchases.services import PurchaseOrderService
from treasury.models import Vault
from treasury.services import TreasuryService


class Phase0PlatformHygieneTests(TestCase):
    def setUp(self):
        self.role_sa, _ = Role.objects.get_or_create(
            name='superadmin',
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_active': True},
        )
        self.admin_user = User.objects.create_user(
            username='phase0_admin',
            password='Password123!',
            name='Phase0 Admin',
            role=self.role_sa,
            is_superuser=True,
            is_staff=True,
        )
        self.area = Area.objects.create(name='القاهرة', code='P0-CAI', area_type='governorate')
        self.brick = Area.objects.create(name='مدينة نصر', code='P0-NSR', area_type='subarea', parent=self.area)
        self.supplier = Contact.objects.create(
            name='مورد اختبار',
            is_supplier=True,
            is_customer=False,
            status='customer',
            area=self.area,
            brick=self.brick,
            created_by=self.admin_user,
        )
        self.customer = Contact.objects.create(
            name='عميل اختبار',
            is_customer=True,
            status='customer',
            area=self.area,
            brick=self.brick,
            created_by=self.admin_user,
        )
        self.cat = ProductCategory.objects.create(name='مكملات', code='SUP-P0')
        self.product = Product.objects.create(
            name='منتج اختبار',
            sku_code='SKU-P0-1',
            category=self.cat,
            retail_price=Decimal('100.00'),
            default_purchase_cost=Decimal('50.00'),
        )
        self.warehouse = Warehouse.objects.create(
            name='مخزن رئيسي P0',
            code='WH-P0',
            is_main=True,
            area=self.area,
        )
        self.vault = Vault.objects.create(
            name='خزنة رئيسية P0',
            vault_type='cash',
            current_balance=Decimal('10000.00'),
            area=self.area,
        )

    def test_inventory_memo_reversed_in_status_choices(self):
        choice_keys = [k for k, _ in InventoryMemo.STATUS_CHOICES]
        self.assertIn('reversed', choice_keys)
        self.assertIn('cancelled', choice_keys)
        self.assertIn('applied', choice_keys)

    def test_purchase_order_deletable_after_all_vendor_payments_reversed(self):
        po = PurchaseOrderService.create_order(
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            order_date=timezone.localdate(),
            items_data=[{'product': self.product, 'quantity': 5, 'unit_price': Decimal('50.00')}],
            user=self.admin_user,
        )
        vp = TreasuryService.record_vendor_payment(
            supplier=self.supplier,
            vault=self.vault,
            amount=Decimal('100.00'),
            user=self.admin_user,
            purchase_order=po,
        )
        # Reversing the vendor payment should unblock safe PO deletion
        TreasuryService.reverse_vendor_payment(vp, self.admin_user, reason='إلغاء تجريبي')
        PurchaseOrderService.delete_order(po, self.admin_user)
        self.assertFalse(PurchaseOrder.objects.filter(pk=po.pk).exists())

    def test_activities_admin_visit_actions_and_edit_request_search_fields(self):
        visit = Visit.objects.create(
            contact=self.customer,
            owner=self.admin_user,
            created_by=self.admin_user,
            date=timezone.localdate(),
            status='finished',
            approval_status='pending',
        )
        site = AdminSite()
        va = VisitAdmin(Visit, site)
        rf = RequestFactory()
        req = rf.post('/admin/activities/visit/')
        req.user = self.admin_user
        # Attach dummy messages storage
        from django.contrib.messages.storage.fallback import FallbackStorage
        setattr(req, 'session', {})
        setattr(req, '_messages', FallbackStorage(req))

        va.approve_selected_visits(req, Visit.objects.filter(pk=visit.pk))
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='approved', status_after='approved').exists())

        va.disapprove_selected_visits(req, Visit.objects.filter(pk=visit.pk))
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'disapproved')
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='rejected', status_after='disapproved').exists())

        # Verify VisitPlanEditRequestAdmin search_fields exist on model
        vper_admin = VisitPlanEditRequestAdmin(VisitPlanEditRequest, site)
        for sf in vper_admin.search_fields:
            root_field = sf.split('__')[0]
            VisitPlanEditRequest._meta.get_field(root_field)
