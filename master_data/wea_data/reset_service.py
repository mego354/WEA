"""
Declarative, dependency-aware data reset service for WEA Pharma ERP.

Enforces:
- Local SQLite development only (blocks production & non-SQLite databases).
- Dry-run by default; requires `--apply` + exact typed confirmation phrase.
- Automatic verified SQLite backup before any destructive execution.
- Strict preservation of Contact #6489 and all unrelated master data
  (Users, Roles, Areas, Products, Warehouses, Vaults, Settings, SecurityAuditLog).
- Safe dependency-ordered deletion inside a single atomic transaction.
- Dangling notification cleanup & SecurityAuditLog auditing.
"""
from decimal import Decimal

from django.contrib.contenttypes.models import ContentType
from django.core.management.base import CommandError
from django.db import transaction

from accounts.models import Role, RoleModuleScope, SecurityAuditLog, User
from accounts.services import AuditLogService
from activities.models import (
    AgendaTodo,
    Agreement,
    AgreementType,
    ApprovalAuditLog,
    PlannedVisitDay,
    PlannedVisitItem,
    Visit,
    VisitExpense,
    VisitPlan,
    VisitSampleItem,
    VisitTemplate,
)
from catalog.models import Product, ProductCategory
from contacts.models import (
    Contact,
    ContactActivity,
    ContactAddress,
    ContactAttachment,
    ContactComment,
    ContactCommunicationMethod,
    ContactTodo,
)
from inventory.models import (
    InventoryLot,
    InventoryMemo,
    InventoryMemoItem,
    InventoryStock,
    ProductTransferRequest,
    ProductTransferRequestItem,
    Warehouse,
)
from master_data.models import (
    Area,
    CompanyProfile,
    ERPAttachment,
    LocationSettings,
    PurchaseSettings,
    SalesSettings,
)
from master_data.wea_data.constants import (
    PRESERVED_CONTACT_SERIALS,
    RESET_SECTION_ORDER,
)
from master_data.wea_data.utils import (
    chunked,
    create_pre_reset_snapshot,
    create_verified_sqlite_backup,
    suppress_notification_signals,
    verify_local_sqlite_db,
)
from notifications.models import Notification, PushDeliveryAttempt
from purchases.models import (
    PurchaseOrder,
    PurchaseOrderAttachment,
    PurchaseOrderComment,
    PurchaseOrderItem,
    PurchaseReturnOrder,
    PurchaseReturnOrderItem,
)
from reports.models import CoachingEvaluation, CustomerCall
from sales.models import (
    Collection,
    CustomerAccount,
    CustomerTransaction,
    SalesOrder,
    SalesOrderItem,
    SalesReturnOrder,
    SalesReturnOrderItem,
)
from treasury.models import (
    Settlement,
    Vault,
    VaultTransaction,
    VendorAccount,
    VendorInstallment,
    VendorPayment,
    VendorTransaction,
)

# Master tables that MUST NEVER decrease during a reset
PROTECTED_MASTER_MODELS = (
    ('accounts.User', User),
    ('accounts.Role', Role),
    ('accounts.RoleModuleScope', RoleModuleScope),
    ('master_data.Area', Area),
    ('catalog.ProductCategory', ProductCategory),
    ('catalog.Product', Product),
    ('inventory.Warehouse', Warehouse),
    ('treasury.Vault', Vault),
    ('master_data.CompanyProfile', CompanyProfile),
    ('master_data.LocationSettings', LocationSettings),
    ('master_data.SalesSettings', SalesSettings),
    ('master_data.PurchaseSettings', PurchaseSettings),
    ('activities.VisitTemplate', VisitTemplate),
    ('activities.AgreementType', AgreementType),
)

# Declarative section registry
RESET_SECTION_REGISTRY = {
    'visits': {
        'label': 'Visits & Planned Visits',
        'dependent_sections': (),
        'notification_target_models': ('visit', 'visitplan', 'plannedvisititem', 'plannedvisitday'),
        'attachment_models': (Visit,),
        'audit_record_types': ('visit',),
    },
    'agreements': {
        'label': 'Agreements',
        'dependent_sections': (),
        'notification_target_models': ('agreement',),
        'attachment_models': (Agreement,),
        'audit_record_types': ('agreement',),
    },
    'sales': {
        'label': 'Sales Orders & Sales Returns',
        'dependent_sections': (),
        'notification_target_models': ('salesorder', 'salesreturnorder'),
        'attachment_models': (SalesOrder, SalesReturnOrder),
        'audit_record_types': ('sales_order', 'sales_return'),
    },
    'customer_accounting': {
        'label': 'Customer Accounts, Transactions & Collections',
        'dependent_sections': (),
        'notification_target_models': ('customeraccount', 'customertransaction', 'collection'),
        'attachment_models': (Collection,),
        'audit_record_types': (),
    },
    'purchases': {
        'label': 'Purchase Orders & Purchase Returns',
        'dependent_sections': (),
        'notification_target_models': ('purchaseorder', 'purchasereturnorder'),
        'attachment_models': (PurchaseOrder, PurchaseReturnOrder),
        'audit_record_types': ('purchase_order', 'purchase_return'),
    },
    'vendor_accounting': {
        'label': 'Vendor Accounts, Transactions & Vendor Payments',
        'dependent_sections': (),
        'notification_target_models': ('vendoraccount', 'vendortransaction', 'vendorpayment'),
        'attachment_models': (VendorPayment,),
        'audit_record_types': (),
    },
    'stock': {
        'label': 'Warehouse Stock, Lots, Memos & Transfers',
        'dependent_sections': (),
        'notification_target_models': ('inventorystock', 'inventorymemo', 'producttransferrequest'),
        'attachment_models': (InventoryMemo, ProductTransferRequest),
        'audit_record_types': (),
    },
    'vaults': {
        'label': 'Vault Balances & Vault Transactions',
        'dependent_sections': (),
        'notification_target_models': ('vault', 'vaulttransaction'),
        'attachment_models': (VaultTransaction,),
        'audit_record_types': (),
    },
    'contacts': {
        'label': 'Contacts & Addresses (Preserving Contact #6489)',
        'dependent_sections': (
            'visits',
            'agreements',
            'sales',
            'customer_accounting',
            'purchases',
            'vendor_accounting',
        ),
        'notification_target_models': ('contact', 'contactaddress', 'contacttodo'),
        'attachment_models': (Contact,),
        'audit_record_types': (),
    },
}


class WeaResetService:
    """Orchestrates safe, auditable, dependency-checked resets of WEA business sections."""

    @staticmethod
    def parse_sections(raw_sections, with_dependents: bool = False) -> tuple:
        """
        Parse and validate requested sections.
        Returns `(ordered_sections, canonical_confirmation_token)`.
        """
        if isinstance(raw_sections, str):
            tokens = [s.strip().lower() for s in raw_sections.split(',') if s.strip()]
        else:
            tokens = [str(s).strip().lower() for s in raw_sections if str(s).strip()]

        if not tokens:
            raise CommandError(
                f"No sections specified. Valid sections: {', '.join(RESET_SECTION_ORDER)}, or 'all'."
            )

        is_all = 'all' in tokens
        if is_all:
            selected = set(RESET_SECTION_ORDER)
        else:
            invalid = [t for t in tokens if t not in RESET_SECTION_REGISTRY]
            if invalid:
                raise CommandError(
                    f"Unknown reset section(s): {', '.join(invalid)}. "
                    f"Valid sections: {', '.join(RESET_SECTION_ORDER)}, or 'all'."
                )
            selected = set(tokens)

        if with_dependents:
            changed = True
            while changed:
                changed = False
                for sec in list(selected):
                    for dep in RESET_SECTION_REGISTRY[sec]['dependent_sections']:
                        if dep not in selected:
                            selected.add(dep)
                            changed = True

        ordered = [s for s in RESET_SECTION_ORDER if s in selected]
        if is_all:
            confirm_phrase = 'RESET all'
        else:
            confirm_phrase = f"RESET {','.join(ordered)}"
        return ordered, confirm_phrase

    @staticmethod
    def _master_counts() -> dict:
        counts = {label: model.objects.count() for label, model in PROTECTED_MASTER_MODELS}
        counts['accounts.SecurityAuditLog'] = SecurityAuditLog.objects.count()
        return counts

    @staticmethod
    def _section_counts(section: str) -> dict:
        if section == 'visits':
            return {
                'activities.ApprovalAuditLog(visit)': ApprovalAuditLog.objects.filter(record_type='visit').count(),
                'activities.VisitSampleItem': VisitSampleItem.objects.count(),
                'activities.VisitExpense': VisitExpense.objects.count(),
                'activities.PlannedVisitItem': PlannedVisitItem.objects.count(),
                'activities.Visit': Visit.objects.count(),
                'activities.VisitPlan': VisitPlan.objects.count(),
                'activities.PlannedVisitDay': PlannedVisitDay.objects.count(),
                'activities.AgendaTodo': AgendaTodo.objects.count(),
            }
        if section == 'agreements':
            return {
                'activities.ApprovalAuditLog(agreement)': ApprovalAuditLog.objects.filter(record_type='agreement').count(),
                'activities.Agreement': Agreement.objects.count(),
            }
        if section == 'sales':
            return {
                'activities.ApprovalAuditLog(sales)': ApprovalAuditLog.objects.filter(
                    record_type__in=['sales_order', 'sales_return']
                ).count(),
                'sales.SalesReturnOrderItem': SalesReturnOrderItem.objects.count(),
                'sales.SalesReturnOrder': SalesReturnOrder.objects.count(),
                'sales.SalesOrderItem': SalesOrderItem.objects.count(),
                'sales.SalesOrder': SalesOrder.objects.count(),
            }
        if section == 'customer_accounting':
            return {
                'sales.Collection': Collection.objects.count(),
                'sales.CustomerTransaction': CustomerTransaction.objects.count(),
                'sales.CustomerAccount': CustomerAccount.objects.count(),
            }
        if section == 'purchases':
            return {
                'activities.ApprovalAuditLog(purchases)': ApprovalAuditLog.objects.filter(
                    record_type__in=['purchase_order', 'purchase_return']
                ).count(),
                'purchases.PurchaseReturnOrderItem': PurchaseReturnOrderItem.objects.count(),
                'purchases.PurchaseReturnOrder': PurchaseReturnOrder.objects.count(),
                'purchases.PurchaseOrderItem': PurchaseOrderItem.objects.count(),
                'purchases.PurchaseOrderAttachment': PurchaseOrderAttachment.objects.count(),
                'purchases.PurchaseOrderComment': PurchaseOrderComment.objects.count(),
                'purchases.PurchaseOrder': PurchaseOrder.objects.count(),
            }
        if section == 'vendor_accounting':
            return {
                'treasury.Settlement': Settlement.objects.count(),
                'treasury.VendorInstallment': VendorInstallment.objects.count(),
                'treasury.VendorPayment': VendorPayment.objects.count(),
                'treasury.VendorTransaction': VendorTransaction.objects.count(),
                'treasury.VendorAccount': VendorAccount.objects.count(),
            }
        if section == 'stock':
            return {
                'inventory.InventoryLot': InventoryLot.objects.count(),
                'inventory.InventoryStock': InventoryStock.objects.count(),
                'inventory.InventoryMemoItem': InventoryMemoItem.objects.count(),
                'inventory.InventoryMemo': InventoryMemo.objects.count(),
                'inventory.ProductTransferRequestItem': ProductTransferRequestItem.objects.count(),
                'inventory.ProductTransferRequest': ProductTransferRequest.objects.count(),
            }
        if section == 'vaults':
            return {
                'treasury.VaultTransaction': VaultTransaction.objects.count(),
                'treasury.Vault(non_zero_balance)': Vault.objects.exclude(current_balance=Decimal('0.00')).count(),
            }
        if section == 'contacts':
            non_preserved = Contact.objects.exclude(serial_num__in=PRESERVED_CONTACT_SERIALS)
            return {
                'contacts.Contact(to_delete)': non_preserved.count(),
                'contacts.Contact(preserved_#6489)': Contact.objects.filter(
                    serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
                'contacts.ContactAddress(to_delete)': ContactAddress.objects.exclude(
                    contact__serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
                'contacts.ContactCommunicationMethod(to_delete)': ContactCommunicationMethod.objects.exclude(
                    contact__serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
                'contacts.ContactComment(to_delete)': ContactComment.objects.exclude(
                    contact__serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
                'contacts.ContactAttachment(to_delete)': ContactAttachment.objects.exclude(
                    contact__serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
                'contacts.ContactTodo(to_delete)': ContactTodo.objects.exclude(
                    contact__serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
                'contacts.ContactActivity(to_delete)': ContactActivity.objects.exclude(
                    contact__serial_num__in=PRESERVED_CONTACT_SERIALS
                ).count(),
            }
        return {}

    def analyze(self, sections: list) -> dict:
        """
        Inspect current database state for the selected sections without mutating anything.
        Identifies row counts, PROTECT blockers, cascade effects, consistency warnings,
        and Contact #6489 preservation metadata.
        """
        db_info = verify_local_sqlite_db()
        section_set = set(sections)

        counts_by_section = {sec: self._section_counts(sec) for sec in sections}
        protected_blockers = []
        cascade_warnings = []
        consistency_warnings = []

        # 1. PROTECT blockers when resetting `contacts`
        if 'contacts' in section_set:
            protect_checks = [
                ('sales', 'sales.SalesOrder', SalesOrder.objects.exclude(customer__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('sales', 'sales.SalesReturnOrder', SalesReturnOrder.objects.exclude(customer__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('customer_accounting', 'sales.Collection', Collection.objects.exclude(customer__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('purchases', 'purchases.PurchaseOrder', PurchaseOrder.objects.exclude(supplier__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('purchases', 'purchases.PurchaseReturnOrder', PurchaseReturnOrder.objects.exclude(supplier__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('vendor_accounting', 'treasury.VendorPayment', VendorPayment.objects.exclude(supplier__serial_num__in=PRESERVED_CONTACT_SERIALS)),
            ]
            for req_section, model_label, qs in protect_checks:
                if req_section not in section_set:
                    cnt = qs.count()
                    if cnt > 0:
                        protected_blockers.append({
                            'section': 'contacts',
                            'blocking_model': model_label,
                            'blocking_count': cnt,
                            'required_section': req_section,
                            'message': (
                                f"Cannot reset 'contacts': {cnt:,} {model_label} record(s) PROTECT contacts. "
                                f"Include '{req_section}' or pass --with-dependents."
                            ),
                        })

            # Implicit cascade checks for contacts
            cascade_checks = [
                ('visits', 'activities.Visit', Visit.objects.exclude(contact__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('agreements', 'activities.Agreement', Agreement.objects.exclude(customer__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('customer_accounting', 'sales.CustomerAccount', CustomerAccount.objects.exclude(customer__serial_num__in=PRESERVED_CONTACT_SERIALS)),
                ('vendor_accounting', 'treasury.VendorAccount', VendorAccount.objects.exclude(supplier__serial_num__in=PRESERVED_CONTACT_SERIALS)),
            ]
            for dep_sec, model_label, qs in cascade_checks:
                if dep_sec not in section_set:
                    cnt = qs.count()
                    if cnt > 0:
                        cascade_warnings.append(
                            f"Resetting 'contacts' will CASCADE-delete {cnt:,} {model_label} record(s) "
                            f"(section '{dep_sec}' not explicitly selected)."
                        )

        # 2. Cross-section financial / inventory consistency warnings
        if 'sales' in section_set and 'customer_accounting' not in section_set:
            tx_cnt = CustomerTransaction.objects.filter(reason__in=['sales', 'sales_return']).count()
            if tx_cnt > 0:
                consistency_warnings.append(
                    f"'sales' selected without 'customer_accounting': {tx_cnt:,} sales/return "
                    f"CustomerTransaction record(s) would remain without matching orders."
                )

        if 'customer_accounting' in section_set and 'sales' not in section_set:
            so_cnt = SalesOrder.objects.count()
            if so_cnt > 0:
                consistency_warnings.append(
                    f"'customer_accounting' selected without 'sales': {so_cnt:,} SalesOrder record(s) "
                    f"would remain with zero customer accounts/collections."
                )

        if 'purchases' in section_set and 'vendor_accounting' not in section_set:
            vtx_cnt = VendorTransaction.objects.filter(reason__in=['purchase', 'purchase_returns']).count()
            if vtx_cnt > 0:
                consistency_warnings.append(
                    f"'purchases' selected without 'vendor_accounting': {vtx_cnt:,} purchase/return "
                    f"VendorTransaction record(s) would remain without matching purchase orders."
                )

        if 'vendor_accounting' in section_set and 'purchases' not in section_set:
            po_cnt = PurchaseOrder.objects.count()
            if po_cnt > 0:
                consistency_warnings.append(
                    f"'vendor_accounting' selected without 'purchases': {po_cnt:,} PurchaseOrder record(s) "
                    f"would remain without vendor accounts/payments."
                )

        if 'vaults' in section_set:
            if 'customer_accounting' not in section_set and Collection.objects.exists():
                consistency_warnings.append(
                    f"'vaults' selected without 'customer_accounting': {Collection.objects.count():,} Collection "
                    f"record(s) remain while vault transactions and balances are cleared."
                )
            if 'vendor_accounting' not in section_set and VendorPayment.objects.exists():
                consistency_warnings.append(
                    f"'vaults' selected without 'vendor_accounting': {VendorPayment.objects.count():,} VendorPayment "
                    f"record(s) remain while vault transactions and balances are cleared."
                )

        if 'stock' in section_set:
            if 'sales' not in section_set and SalesOrder.objects.exists():
                consistency_warnings.append(
                    f"'stock' selected without 'sales': {SalesOrder.objects.count():,} SalesOrder record(s) "
                    f"remain while stock balances and inventory memos are cleared."
                )
            if 'purchases' not in section_set and PurchaseOrder.objects.exists():
                consistency_warnings.append(
                    f"'stock' selected without 'purchases': {PurchaseOrder.objects.count():,} PurchaseOrder record(s) "
                    f"remain while stock balances and inventory memos are cleared."
                )

        # 3. Dangling notifications count
        notif_models = set()
        for sec in sections:
            notif_models.update(RESET_SECTION_REGISTRY[sec]['notification_target_models'])
        dangling_notifications = Notification.objects.filter(target_model__in=notif_models).count() if notif_models else 0

        # 4. Preserved Contact #6489 info
        preserved_contacts = list(
            Contact.objects.filter(serial_num__in=PRESERVED_CONTACT_SERIALS).values(
                'id', 'serial_num', 'name', 'code', 'status'
            )
        )

        return {
            'db_info': db_info,
            'sections': sections,
            'counts_by_section': counts_by_section,
            'protected_blockers': protected_blockers,
            'cascade_warnings': cascade_warnings,
            'consistency_warnings': consistency_warnings,
            'dangling_notifications_count': dangling_notifications,
            'preserved_contacts': preserved_contacts,
            'preserved_master_counts': self._master_counts(),
        }

    @staticmethod
    def _chunked_delete(qs, chunk_size: int = 400) -> int:
        """Delete a QuerySet in PK chunks so SQLite never hits its 999 SQL variable limit."""
        pks = list(qs.values_list('pk', flat=True))
        if not pks:
            return 0
        model_cls = qs.model
        for pk_chunk in chunked(pks, size=chunk_size):
            model_cls.objects.filter(pk__in=pk_chunk).delete()
        return len(pks)

    def _delete_section(self, section: str) -> dict:
        """Execute dependency-safe deletion for a single section inside an active atomic block."""
        deleted = {}
        spec = RESET_SECTION_REGISTRY[section]

        # Clean generic ERPAttachments for this section's models
        for m_cls in spec['attachment_models']:
            ct = ContentType.objects.get_for_model(m_cls, for_concrete_model=False)
            att_qs = ERPAttachment.objects.filter(content_type=ct)
            if section == 'contacts':
                preserved_ids = list(
                    Contact.objects.filter(serial_num__in=PRESERVED_CONTACT_SERIALS).values_list('id', flat=True)
                )
                att_qs = att_qs.exclude(object_id__in=preserved_ids)
            att_cnt = att_qs.count()
            if att_cnt:
                att_qs.delete()
                deleted[f'master_data.ERPAttachment({m_cls._meta.model_name})'] = att_cnt

        if spec['audit_record_types']:
            cnt = ApprovalAuditLog.objects.filter(record_type__in=spec['audit_record_types']).count()
            if cnt:
                ApprovalAuditLog.objects.filter(record_type__in=spec['audit_record_types'])._raw_delete('default')
            deleted[f"activities.ApprovalAuditLog({','.join(spec['audit_record_types'])})"] = cnt

        if section == 'visits':
            for label, qs in (
                ('activities.VisitSampleItem', VisitSampleItem.objects.all()),
                ('activities.VisitExpense', VisitExpense.objects.all()),
                ('activities.PlannedVisitItem', PlannedVisitItem.objects.all()),
                ('activities.Visit', Visit.objects.all()),
                ('activities.VisitPlan', VisitPlan.objects.all()),
                ('activities.PlannedVisitDay', PlannedVisitDay.objects.all()),
                ('activities.AgendaTodo', AgendaTodo.objects.all()),
            ):
                cnt = self._chunked_delete(qs)
                deleted[label] = cnt

        elif section == 'agreements':
            cnt = Agreement.objects.count()
            if cnt:
                Agreement.objects.all().delete()
            deleted['activities.Agreement'] = cnt

        elif section == 'sales':
            # Delete return items -> returns -> order items -> orders (respects SalesReturnOrder.sales_order PROTECT)
            sri_cnt = SalesReturnOrderItem.objects.count()
            if sri_cnt:
                SalesReturnOrderItem.objects.all()._raw_delete('default')
            deleted['sales.SalesReturnOrderItem'] = sri_cnt

            sro_cnt = self._chunked_delete(SalesReturnOrder.objects.all())
            deleted['sales.SalesReturnOrder'] = sro_cnt

            soi_cnt = SalesOrderItem.objects.count()
            if soi_cnt:
                SalesOrderItem.objects.all()._raw_delete('default')
            deleted['sales.SalesOrderItem'] = soi_cnt

            so_cnt = self._chunked_delete(SalesOrder.objects.all())
            deleted['sales.SalesOrder'] = so_cnt

        elif section == 'customer_accounting':
            col_cnt = Collection.objects.count()
            if col_cnt:
                Collection.objects.all()._raw_delete('default')
            deleted['sales.Collection'] = col_cnt

            ctx_cnt = CustomerTransaction.objects.count()
            if ctx_cnt:
                # Clear self-FK before raw delete
                CustomerTransaction.objects.filter(reversal_transaction__isnull=False).update(reversal_transaction=None)
                CustomerTransaction.objects.all()._raw_delete('default')
            deleted['sales.CustomerTransaction'] = ctx_cnt

            ca_cnt = CustomerAccount.objects.count()
            if ca_cnt:
                CustomerAccount.objects.all()._raw_delete('default')
            deleted['sales.CustomerAccount'] = ca_cnt

        elif section == 'purchases':
            pri_cnt = PurchaseReturnOrderItem.objects.count()
            if pri_cnt:
                PurchaseReturnOrderItem.objects.all()._raw_delete('default')
            deleted['purchases.PurchaseReturnOrderItem'] = pri_cnt

            pro_cnt = PurchaseReturnOrder.objects.count()
            if pro_cnt:
                PurchaseReturnOrder.objects.all().delete()
            deleted['purchases.PurchaseReturnOrder'] = pro_cnt

            poi_cnt = PurchaseOrderItem.objects.count()
            if poi_cnt:
                PurchaseOrderItem.objects.all()._raw_delete('default')
            deleted['purchases.PurchaseOrderItem'] = poi_cnt

            poa_cnt = PurchaseOrderAttachment.objects.count()
            if poa_cnt:
                PurchaseOrderAttachment.objects.all().delete()
            deleted['purchases.PurchaseOrderAttachment'] = poa_cnt

            poc_cnt = PurchaseOrderComment.objects.count()
            if poc_cnt:
                PurchaseOrderComment.objects.all().delete()
            deleted['purchases.PurchaseOrderComment'] = poc_cnt

            po_cnt = PurchaseOrder.objects.count()
            if po_cnt:
                PurchaseOrder.objects.filter(parent_order__isnull=False).update(parent_order=None)
                PurchaseOrder.objects.all().delete()
            deleted['purchases.PurchaseOrder'] = po_cnt

        elif section == 'vendor_accounting':
            st_cnt = Settlement.objects.count()
            if st_cnt:
                Settlement.objects.all()._raw_delete('default')
            deleted['treasury.Settlement'] = st_cnt

            vi_cnt = VendorInstallment.objects.count()
            if vi_cnt:
                VendorInstallment.objects.all()._raw_delete('default')
            deleted['treasury.VendorInstallment'] = vi_cnt

            vp_cnt = VendorPayment.objects.count()
            if vp_cnt:
                VendorPayment.objects.all()._raw_delete('default')
            deleted['treasury.VendorPayment'] = vp_cnt

            vtx_cnt = VendorTransaction.objects.count()
            if vtx_cnt:
                VendorTransaction.objects.filter(reversal_transaction__isnull=False).update(reversal_transaction=None)
                VendorTransaction.objects.all()._raw_delete('default')
            deleted['treasury.VendorTransaction'] = vtx_cnt

            va_cnt = VendorAccount.objects.count()
            if va_cnt:
                VendorAccount.objects.all()._raw_delete('default')
            deleted['treasury.VendorAccount'] = va_cnt

        elif section == 'stock':
            # Unlink memo references on any remaining orders before deleting memos
            SalesOrder.objects.filter(memo__isnull=False).update(memo=None)
            SalesReturnOrder.objects.filter(memo__isnull=False).update(memo=None)
            PurchaseOrder.objects.filter(memo__isnull=False).update(memo=None)
            PurchaseReturnOrder.objects.filter(memo__isnull=False).update(memo=None)

            for label, model_cls, use_raw in (
                ('inventory.ProductTransferRequestItem', ProductTransferRequestItem, True),
                ('inventory.ProductTransferRequest', ProductTransferRequest, False),
                ('inventory.InventoryLot', InventoryLot, True),
                ('inventory.InventoryStock', InventoryStock, True),
                ('inventory.InventoryMemoItem', InventoryMemoItem, True),
                ('inventory.InventoryMemo', InventoryMemo, False),
            ):
                cnt = model_cls.objects.count()
                if cnt:
                    if use_raw:
                        model_cls.objects.all()._raw_delete('default')
                    else:
                        model_cls.objects.all().delete()
                deleted[label] = cnt

        elif section == 'vaults':
            vtx_cnt = VaultTransaction.objects.count()
            if vtx_cnt:
                VaultTransaction.objects.filter(reversal_transaction__isnull=False).update(reversal_transaction=None)
                VaultTransaction.objects.filter(paired_transaction__isnull=False).update(paired_transaction=None)
                VaultTransaction.objects.all()._raw_delete('default')
            deleted['treasury.VaultTransaction'] = vtx_cnt

            reset_vaults = Vault.objects.exclude(current_balance=Decimal('0.00')).update(
                current_balance=Decimal('0.00')
            )
            deleted['treasury.Vault(balances_zeroed)'] = reset_vaults

        elif section == 'contacts':
            # Preserve Contact #6489 and its own children (addresses, comm methods, etc.)
            preserved_ids = list(
                Contact.objects.filter(serial_num__in=PRESERVED_CONTACT_SERIALS).values_list('id', flat=True)
            )
            # Clear parent_org references to contacts being deleted
            Contact.objects.filter(parent_org__isnull=False).exclude(
                parent_org_id__in=preserved_ids
            ).update(parent_org=None)

            # Clear ContactAddress references on any remaining orders/visits for addresses being deleted
            del_addr_qs = ContactAddress.objects.exclude(contact_id__in=preserved_ids)
            del_addr_ids_sub = del_addr_qs.values('id')
            Visit.objects.filter(contact_address_id__in=del_addr_ids_sub).update(contact_address=None)
            SalesOrder.objects.filter(delivery_address_id__in=del_addr_ids_sub).update(delivery_address=None)
            PurchaseOrder.objects.filter(delivery_address_id__in=del_addr_ids_sub).update(delivery_address=None)

            # Delete contact children for non-preserved contacts
            for label, qs in (
                ('reports.CustomerCall', CustomerCall.objects.exclude(contact_id__in=preserved_ids)),
                ('reports.CoachingEvaluation', CoachingEvaluation.objects.exclude(customer_id__in=preserved_ids)),
                ('contacts.ContactComment', ContactComment.objects.exclude(contact_id__in=preserved_ids)),
                ('contacts.ContactAttachment', ContactAttachment.objects.exclude(contact_id__in=preserved_ids)),
                ('contacts.ContactTodo', ContactTodo.objects.exclude(contact_id__in=preserved_ids)),
                ('contacts.ContactActivity', ContactActivity.objects.exclude(contact_id__in=preserved_ids)),
                ('contacts.ContactCommunicationMethod', ContactCommunicationMethod.objects.exclude(contact_id__in=preserved_ids)),
                ('contacts.ContactAddress', del_addr_qs),
            ):
                cnt = self._chunked_delete(qs)
                deleted[label] = cnt

            # Clear M2M assigned_team for non-preserved contacts, then delete non-preserved contacts
            del_contacts = Contact.objects.exclude(id__in=preserved_ids)
            c_cnt = del_contacts.count()
            if c_cnt:
                Contact.assigned_team.through.objects.exclude(contact_id__in=preserved_ids)._raw_delete('default')
                self._chunked_delete(del_contacts)
            deleted['contacts.Contact(deleted)'] = c_cnt
            deleted['contacts.Contact(preserved)'] = len(preserved_ids)

        return deleted

    def execute(
        self,
        raw_sections,
        *,
        apply: bool = False,
        confirm: str = '',
        with_dependents: bool = False,
        allow_inconsistent: bool = False,
        snapshot_dir: str = None,
        backup_dir: str = None,
    ) -> dict:
        """
        Run dry-run or destructive reset with full safety gates, backup, transaction,
        post-verification, dangling notification cleanup, and SecurityAuditLog entry.
        """
        sections, expected_confirm = self.parse_sections(raw_sections, with_dependents=with_dependents)
        plan = self.analyze(sections)
        plan['expected_confirm'] = expected_confirm
        plan['mode'] = 'APPLY' if apply else 'DRY-RUN'

        if not apply:
            return plan

        # Safety Gate 1: Typed confirmation MUST match selected sections exactly
        if (confirm or '').strip() != expected_confirm:
            raise CommandError(
                f"SAFETY GATE: Confirmation mismatch. You must pass --confirm \"{expected_confirm}\" "
                f"to execute this destructive reset."
            )

        # Safety Gate 2: PROTECT blockers
        if plan['protected_blockers']:
            lines = '\n'.join(f"  - {b['message']}" for b in plan['protected_blockers'])
            raise CommandError(
                f"SAFETY GATE: Reset blocked by PROTECT foreign keys:\n{lines}"
            )

        # Safety Gate 3: Cross-section consistency warnings
        if plan['consistency_warnings'] and not allow_inconsistent:
            lines = '\n'.join(f"  - {w}" for w in plan['consistency_warnings'])
            raise CommandError(
                f"SAFETY GATE: Cross-section consistency warnings detected:\n{lines}\n"
                f"Include the companion section(s) or explicitly pass --allow-inconsistent."
            )

        # Safety Gate 4: Automatic verified backup
        pre_master_counts = plan['preserved_master_counts']
        backup_info = create_verified_sqlite_backup(backup_dir=backup_dir, prefix='db_pre_wea_reset')

        # Optional pre-reset JSON snapshot
        snapshot_info = {}
        if snapshot_dir:
            snapshot_info = create_pre_reset_snapshot(snapshot_dir, sections)

        deleted_by_section = {}
        notif_models = set()
        for sec in sections:
            notif_models.update(RESET_SECTION_REGISTRY[sec]['notification_target_models'])

        with suppress_notification_signals():
            with transaction.atomic():
                for sec in sections:
                    deleted_by_section[sec] = self._delete_section(sec)

                # Clean up dangling notifications pointing at deleted records
                deleted_notifs = 0
                if notif_models:
                    notif_qs = Notification.objects.filter(target_model__in=notif_models)
                    deleted_notifs = notif_qs.count()
                    if deleted_notifs:
                        PushDeliveryAttempt.objects.filter(
                            notification_id__in=notif_qs.values('id')
                        ).update(notification=None)
                        self._chunked_delete(notif_qs)

                # Verify unrelated master data was untouched
                post_master_counts = self._master_counts()
                for label, pre_val in pre_master_counts.items():
                    post_val = post_master_counts[label]
                    if label == 'accounts.SecurityAuditLog':
                        if post_val < pre_val:
                            raise RuntimeError(
                                f"Master integrity violation: {label} decreased ({pre_val} -> {post_val})."
                            )
                    elif post_val != pre_val:
                        raise RuntimeError(
                            f"Master integrity violation: {label} changed ({pre_val} -> {post_val})."
                        )

                # Verify Contact #6489 was preserved if it existed before reset
                if 'contacts' in sections and plan['preserved_contacts']:
                    for pc in plan['preserved_contacts']:
                        if not Contact.objects.filter(serial_num=pc['serial_num']).exists():
                            raise RuntimeError(
                                f"Preserved contact #{pc['serial_num']} was unexpectedly deleted!"
                            )

                # Write audit log inside the atomic transaction
                AuditLogService.log(
                    action='delete',
                    action_type='WEA_DATA_RESET_APPLIED',
                    module='master_data',
                    actor=None,
                    record_name=f"WEA Data Reset ({','.join(sections)})",
                    description=(
                        f"Executed WEA local SQLite reset for sections={sections} on DB "
                        f"'{plan['db_info']['name']}'. Backup={backup_info.get('backup_path')}. "
                        f"Dangling notifications removed={deleted_notifs}."
                    ),
                    new_values={
                        'sections': sections,
                        'db_path': plan['db_info']['name'],
                        'backup_path': backup_info.get('backup_path'),
                        'deleted_by_section': deleted_by_section,
                        'dangling_notifications_deleted': deleted_notifs,
                        'preserved_contacts': plan['preserved_contacts'],
                    },
                )

        # Post-reset verification counts
        post_section_counts = {sec: self._section_counts(sec) for sec in sections}

        plan.update({
            'backup_info': backup_info,
            'snapshot_info': snapshot_info,
            'deleted_by_section': deleted_by_section,
            'dangling_notifications_deleted': deleted_notifs,
            'post_section_counts': post_section_counts,
            'post_master_counts': self._master_counts(),
        })
        return plan
