"""
Reusable, dataset-specific Excel import service for WEA Pharma ERP.

Design guarantees:
- Streams Excel workbooks via `openpyxl(read_only=True, data_only=True)` without evaluating formulas.
- Never creates missing master data (Areas, Users, Products, Warehouses, Vaults, Contacts, AgreementTypes).
- Preserves Contact #6489 (never duplicated or overwritten).
- Enforces strict non-empty-table refusal on transactional/financial sections (Approved Decision #4)
  so financial records can never be accidentally duplicated.
- Historical imports use `bulk_create` with notification signals suppressed: never deducts/adds stock,
  never posts duplicate ledger/vault movements, never triggers approvals or notification spam.
- Supports `--validate-only`, `--dry-run` (full atomic rollback), and `--apply` (atomic commit).
- Writes structured JSON + formula-sanitized CSV reports for skipped, invalid, and unmatched rows.
"""
import datetime
import json
import os
import re
from collections import Counter, defaultdict
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import CommandError
from django.db import transaction
from django.utils import timezone

from accounts.services import AuditLogService
from activities.models import Agreement, AgreementType, Visit, VisitTemplate
from catalog.models import Product
from contacts.models import Contact, ContactAddress
from contacts.services import merge_missing_addresses
from inventory.models import Warehouse
from master_data.models import Area
from master_data.wea_data.constants import (
    AGREEMENT_STATUS_MAP,
    APPROVED_CUSTOMER_BALANCE_OVERRIDES,
    CONTACT_STATUS_MAP,
    CUST_TX_REASON_MAP,
    IMPORT_SECTION_ORDER,
    PRESERVED_CONTACT_SERIALS,
    PURCHASE_RETURN_STATUS_MAP,
    PURCHASE_STATUS_MAP,
    SALES_RETURN_STATUS_MAP,
    SALES_STATUS_MAP,
    STRICT_NON_EMPTY_IMPORT_SECTIONS,
    VENDOR_TX_REASON_MAP,
    VISIT_STATUS_MAP,
)
from master_data.wea_data.utils import (
    VAULT_NAME_MAP,
    chunked,
    clean_str,
    discover_matching_files,
    extract_status_code,
    find_latest_return_items_snapshot,
    iter_xlsx_all_sheets,
    iter_xlsx_rows,
    norm_text,
    parse_date,
    parse_dec,
    parse_dt,
    parse_gps_pair,
    parse_ref_int,
    resolve_data_file,
    suppress_notification_signals,
    verify_local_sqlite_db,
    write_csv_report,
    write_json_report,
)
from purchases.models import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseReturnOrder,
    PurchaseReturnOrderItem,
)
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
    Vault,
    VendorAccount,
    VendorPayment,
    VendorTransaction,
)

User = get_user_model()

# Role columns in Contacts.xlsx that may hold user display names
CONTACT_ASSIGNEE_ROLE_COLUMNS = (
    'AreaManager',
    'Direct Sales Rep',
    'DirectSuperSalesRep',
    'DistrictManager',
    'KeyAccountRep',
    'KeyAccountSupervisor',
    'Line Admin',
    'Line Sales Manager',
    'Marketing Manager',
    'MedicalRep',
    'SalesManager',
    'SalesRep',
    'SeniorMedicalRep',
    'SuperMedicalRep',
    'SuperSalesRep',
    'Technician',
    'Technician Supervisor',
    'Telesales',
)


class _DryRunRollback(Exception):
    """Sentinel exception used to roll back a `--dry-run` transaction cleanly."""


class WeaImportService:
    """Orchestrates dependency-ordered, validated, non-empty-guarded Excel imports."""

    def __init__(
        self,
        data_dir: str = None,
        *,
        on_existing: str = 'skip',
        batch_size: int = 500,
        return_items_snapshot: str = None,
        apply_approved_overrides: bool = True,
    ):
        self.data_dir = data_dir or os.path.join(settings.BASE_DIR, 'wea data')
        if on_existing not in ('skip', 'update', 'fail'):
            raise CommandError("Invalid --on-existing value. Allowed: skip, update, fail.")
        self.on_existing = on_existing
        self.batch_size = max(50, int(batch_size or 500))
        self.return_items_snapshot = return_items_snapshot
        self.apply_approved_overrides = apply_approved_overrides

    @staticmethod
    def parse_sections(raw_sections) -> list:
        if isinstance(raw_sections, str):
            tokens = [s.strip().lower() for s in raw_sections.split(',') if s.strip()]
        else:
            tokens = [str(s).strip().lower() for s in raw_sections if str(s).strip()]

        if not tokens:
            raise CommandError(
                f"No import sections specified. Valid: {', '.join(IMPORT_SECTION_ORDER)}, or 'all'."
            )
        if 'all' in tokens:
            return list(IMPORT_SECTION_ORDER)

        invalid = [t for t in tokens if t not in IMPORT_SECTION_ORDER]
        if invalid:
            raise CommandError(
                f"Unknown import section(s): {', '.join(invalid)}. "
                f"Valid: {', '.join(IMPORT_SECTION_ORDER)}, or 'all'."
            )
        selected = set(tokens)
        return [s for s in IMPORT_SECTION_ORDER if s in selected]

    @staticmethod
    def check_non_empty_targets(sections: list) -> list:
        """
        Enforce Approved Decision #4: return list of non-empty target errors for any
        financial/transactional section that already contains records.
        """
        checks = {
            'visits': [('activities.Visit', Visit), ('activities.PlannedVisitItem', None)],
            'agreements': [('activities.Agreement', Agreement)],
            'sales': [
                ('sales.SalesOrder', SalesOrder),
                ('sales.SalesReturnOrder', SalesReturnOrder),
            ],
            'customer_accounting': [
                ('sales.CustomerAccount', CustomerAccount),
                ('sales.CustomerTransaction', CustomerTransaction),
                ('sales.Collection', Collection),
            ],
            'purchases': [
                ('purchases.PurchaseOrder', PurchaseOrder),
                ('purchases.PurchaseReturnOrder', PurchaseReturnOrder),
            ],
            'vendor_accounting': [
                ('treasury.VendorAccount', VendorAccount),
                ('treasury.VendorTransaction', VendorTransaction),
                ('treasury.VendorPayment', VendorPayment),
            ],
        }
        blockers = []
        for sec in sections:
            if sec not in STRICT_NON_EMPTY_IMPORT_SECTIONS:
                continue
            non_empty_models = []
            for label, model_cls in checks.get(sec, ()):
                if model_cls is None:
                    continue
                cnt = model_cls.objects.count()
                if cnt > 0:
                    non_empty_models.append(f"{label}={cnt:,}")
            if non_empty_models:
                blockers.append({
                    'section': sec,
                    'non_empty': non_empty_models,
                    'reset_hint': f'python manage.py wea_reset --sections {sec} --apply --confirm "RESET {sec}"',
                })
        return blockers

    def _build_lookups(self) -> dict:
        areas_by_code = {}
        areas_by_name = {}
        for a in Area.objects.select_related('parent').all():
            if a.code:
                areas_by_code[clean_str(a.code)] = a
            if a.name:
                areas_by_name[norm_text(a.name)] = a

        contacts_by_serial = {}
        contacts_by_code = {}
        contacts_by_name = {}
        for c in Contact.objects.all().only('id', 'serial_num', 'code', 'name', 'is_customer', 'is_supplier'):
            if c.serial_num is not None:
                contacts_by_serial[int(c.serial_num)] = c
            if c.code:
                contacts_by_code[clean_str(c.code).upper()] = c
            if c.name:
                contacts_by_name[norm_text(c.name)] = c

        products_by_sku = {}
        products_by_name = {}
        for p in Product.objects.all().only('id', 'sku_code', 'name'):
            if p.sku_code:
                products_by_sku[clean_str(p.sku_code).upper()] = p
            if p.name:
                products_by_name[norm_text(p.name)] = p

        warehouses_by_name = {}
        warehouses_by_user = {}
        for w in Warehouse.objects.all().only('id', 'name', 'code', 'is_active', 'assigned_user_id'):
            warehouses_by_name[norm_text(w.name)] = w
            if w.assigned_user_id:
                warehouses_by_user[w.assigned_user_id] = w

        vaults_by_name = {}
        vaults_by_user = {}
        for v in Vault.objects.all().only('id', 'name', 'serial_num', 'is_active', 'assigned_user_id'):
            vaults_by_name[norm_text(v.name)] = v
            if v.assigned_user_id:
                vaults_by_user[v.assigned_user_id] = v

        users_by_key = {}
        for u in User.objects.all().only('id', 'username', 'first_name', 'last_name', 'email'):
            users_by_key[norm_text(u.username)] = u
            if u.email:
                users_by_key[norm_text(u.email)] = u
            fn = u.get_full_name().strip()
            if fn:
                n_fn = norm_text(fn)
                users_by_key[n_fn] = u
                # Also index base name without trailing parenthetical area/role e.g. "Dina Mohamed (Dar elslam&Maadi)" -> "dina mohamed"
                base_fn = re.sub(r'\s*\([^)]*\)?\s*$', '', n_fn).strip()
                if base_fn and base_fn not in users_by_key:
                    users_by_key[base_fn] = u

        agreement_types_by_name = {
            norm_text(at.name): at for at in AgreementType.objects.all()
        }

        visit_templates_by_name = {}
        active_visit_templates = []
        for vt in VisitTemplate.objects.all().order_by('id'):
            if vt.name:
                visit_templates_by_name[norm_text(vt.name)] = vt
            if vt.display_name_ar:
                visit_templates_by_name[norm_text(vt.display_name_ar)] = vt
            if vt.active:
                active_visit_templates.append(vt)

        default_single_template = (
            visit_templates_by_name.get('single visit')
            or next((t for t in active_visit_templates if not t.enable_double_visit_assessment_only), None)
            or (active_visit_templates[0] if active_visit_templates else VisitTemplate.objects.order_by('id').first())
        )
        default_coaching_template = (
            visit_templates_by_name.get('coaching visit')
            or next((t for t in active_visit_templates if t.enable_double_visit_assessment_only), None)
            or default_single_template
        )
        default_healthy_day_template = (
            visit_templates_by_name.get('healthy day')
            or default_single_template
        )

        default_warehouse = (
            Warehouse.objects.filter(is_active=True).order_by('id').first()
            or Warehouse.objects.order_by('id').first()
        )
        default_vault = (
            vaults_by_name.get(norm_text('الخزينة الرئيسية - المقر الرئيسي'))
            or Vault.objects.filter(is_active=True).order_by('id').first()
            or Vault.objects.order_by('id').first()
        )

        return {
            'areas_by_code': areas_by_code,
            'areas_by_name': areas_by_name,
            'contacts_by_serial': contacts_by_serial,
            'contacts_by_code': contacts_by_code,
            'contacts_by_name': contacts_by_name,
            'products_by_sku': products_by_sku,
            'products_by_name': products_by_name,
            'warehouses_by_name': warehouses_by_name,
            'warehouses_by_user': warehouses_by_user,
            'vaults_by_name': vaults_by_name,
            'vaults_by_user': vaults_by_user,
            'users_by_key': users_by_key,
            'agreement_types_by_name': agreement_types_by_name,
            'visit_templates_by_name': visit_templates_by_name,
            'default_single_template': default_single_template,
            'default_coaching_template': default_coaching_template,
            'default_healthy_day_template': default_healthy_day_template,
            'default_warehouse': default_warehouse,
            'default_vault': default_vault,
        }

    @staticmethod
    def _match_contact(lookups: dict, serial=None, code=None, name=None):
        s_int = parse_ref_int(serial)
        if s_int is not None and s_int in lookups['contacts_by_serial']:
            return lookups['contacts_by_serial'][s_int]
        c_key = clean_str(code).upper()
        if c_key and c_key in lookups['contacts_by_code']:
            return lookups['contacts_by_code'][c_key]
        raw_s = clean_str(serial).upper()
        if raw_s and raw_s in lookups['contacts_by_code']:
            return lookups['contacts_by_code'][raw_s]
        n_key = norm_text(name)
        if n_key and n_key in lookups['contacts_by_name']:
            return lookups['contacts_by_name'][n_key]
        return None

    @classmethod
    def _match_contact_from_account_label(cls, lookups: dict, label: str):
        raw = clean_str(label)
        if not raw:
            return None
        m = re.match(r'^\[([^\]]+)\]\s*(.*)$', raw)
        if m:
            token = m.group(1).strip()
            rest = m.group(2).strip()
            c = cls._match_contact(lookups, serial=token, code=token, name=rest)
            if c:
                return c
        return cls._match_contact(lookups, name=raw)

    @staticmethod
    def _match_product(lookups: dict, sku=None, name=None):
        s_key = clean_str(sku).upper()
        if s_key and s_key in lookups['products_by_sku']:
            return lookups['products_by_sku'][s_key]
        n_key = norm_text(name)
        if n_key and n_key in lookups['products_by_name']:
            return lookups['products_by_name'][n_key]
        return None

    USER_NAME_ALIASES = {
        'mohamed albadry ( imbaba )': 'mohamed elbadry ( imbaba )',
        'mohamed albadry': 'mohamed elbadry',
        '(helwan)': 'historical_archive@wea.com',
        '(mrg)': 'historical_archive@wea.com',
        '(shobra alkema)': 'historical_archive@wea.com',
    }

    @classmethod
    def _match_user(cls, lookups: dict, raw_name=None):
        n = norm_text(raw_name)
        if not n:
            return None
        n = cls.USER_NAME_ALIASES.get(n, n)
        if n in lookups['users_by_key']:
            return lookups['users_by_key'][n]
        # Strip trailing parenthetical role/area e.g. "Mohamed Essam (District Manager)"
        base = re.sub(r'\s*\([^)]*\)\s*$', '', n).strip()
        base = cls.USER_NAME_ALIASES.get(base, base)
        if base and base in lookups['users_by_key']:
            return lookups['users_by_key'][base]
        return None

    @staticmethod
    def _match_vault(lookups: dict, raw_name=None):
        cleaned = clean_str(raw_name)
        if not cleaned:
            return None
        mapped = VAULT_NAME_MAP.get(cleaned, cleaned)
        return lookups['vaults_by_name'].get(norm_text(mapped))

    @staticmethod
    def _match_warehouse(lookups: dict, raw_name=None):
        return lookups['warehouses_by_name'].get(norm_text(raw_name))

    def _load_memo_warehouse_map(self, lookups: dict) -> dict:
        """Read memos.xlsx (if present) to map Source ID -> Warehouse without writing memos."""
        memo_path = resolve_data_file(self.data_dir, 'memos.xlsx')
        if not memo_path:
            return {}
        wh_by_source_id = {}
        for _, row in iter_xlsx_rows(memo_path):
            src_id = clean_str(row.get('Source ID'))
            wh_name = clean_str(row.get('Warehouse Name'))
            if src_id and wh_name and src_id not in wh_by_source_id:
                wh = self._match_warehouse(lookups, wh_name)
                if wh:
                    wh_by_source_id[src_id] = wh
        return wh_by_source_id

    def _load_vault_by_source_ref(self, lookups: dict) -> dict:
        """Read vaults transactions.xlsx (if present) to map payment/collection serial -> Vault."""
        vt_path = resolve_data_file(self.data_dir, 'vaults transactions.xlsx')
        if not vt_path:
            return {}
        vault_by_ref = {}
        for _, row in iter_xlsx_rows(vt_path):
            ref_ser = parse_ref_int(row.get('السبب - الرقم'))
            acct_name = clean_str(row.get('الحساب - الاسم'))
            if ref_ser is not None and acct_name and ref_ser not in vault_by_ref:
                v = self._match_vault(lookups, acct_name)
                if v:
                    vault_by_ref[ref_ser] = v
        return vault_by_ref

    def _detect_supplier_serials(self) -> set:
        """Collect supplier serial numbers from vendor-accounts.xlsx & purchase-orders.xlsx."""
        serials = set()
        va_path = resolve_data_file(self.data_dir, 'vendor-accounts.xlsx', 'vendors accounts.xlsx')
        if va_path:
            for _, row in iter_xlsx_rows(va_path):
                s = parse_ref_int(row.get('Contact_SerialNum'))
                if s is not None:
                    serials.add(s)
        po_path = resolve_data_file(self.data_dir, 'purchase-orders.xlsx', 'purchases orders.xlsx')
        if po_path:
            for _, row in iter_xlsx_rows(po_path):
                s = parse_ref_int(row.get('العميل - مسلسل'))
                if s is not None:
                    serials.add(s)
        return serials

    # ------------------------------------------------------------------
    # 1. CONTACTS
    # ------------------------------------------------------------------
    def _import_contacts(self, lookups: dict, validate_only: bool) -> dict:
        fpath = resolve_data_file(self.data_dir, 'Contacts.xlsx', 'contacts.xlsx')
        if not fpath:
            raise CommandError(f"Missing required source file 'Contacts.xlsx' in '{self.data_dir}'.")

        supplier_serials = self._detect_supplier_serials()
        seen_serials = set()
        to_create = []
        to_update = []
        address_specs = defaultdict(list)  # serial_num -> list[dict]
        assignee_specs = {}  # serial_num -> set(user_ids)

        invalid_rows = []
        skipped_rows = []
        unmatched_rows = []
        preserved_treated = []

        def _extract_row_address(row_obj, row_idx, ser_num):
            area_code = clean_str(row_obj.get('المنطقة - الكود'))
            gov_code = clean_str(row_obj.get('المنطقة - المنطقة الرئيسية - الكود'))
            a_obj = None
            b_obj = None
            if area_code:
                matched = lookups['areas_by_code'].get(area_code)
                if matched:
                    if matched.parent_id:
                        b_obj = matched
                        a_obj = matched.parent
                    else:
                        a_obj = matched
                else:
                    unmatched_rows.append({
                        'section': 'contacts', 'row': row_idx, 'serial': ser_num,
                        'field': 'area_code', 'value': area_code,
                        'reason': 'Area code not found in existing Area master data (no new area created)',
                    })
            if a_obj is None and gov_code:
                gov_matched = lookups['areas_by_code'].get(gov_code)
                if gov_matched and gov_matched.parent_id is None:
                    a_obj = gov_matched

            lat_v, lng_v, g_err = parse_gps_pair(row_obj.get('العنوان الرئيسي - الموقع - الإحداثيات'))
            if g_err:
                invalid_rows.append({
                    'section': 'contacts', 'row': row_idx, 'serial': ser_num, 'reason': g_err,
                })
                lat_v, lng_v = None, None

            addr_title = clean_str(row_obj.get('العنوان الرئيسي - الاسم'))[:150]
            addr_street = clean_str(row_obj.get('العنوان الرئيسي - العنوان'))
            spec = None
            if addr_title or addr_street or a_obj or b_obj or lat_v is not None:
                spec = {
                    'title': addr_title or 'العنوان الرئيسي',
                    'street_address': addr_street,
                    'area': a_obj,
                    'brick': b_obj,
                    'sub_area': b_obj.name if b_obj else '',
                    'latitude': lat_v,
                    'longitude': lng_v,
                }
            return a_obj, b_obj, spec

        for row_num, row in iter_xlsx_rows(fpath):
            serial = parse_ref_int(row.get('مسلسل'))
            name = clean_str(row.get('الاسم'))
            if serial is None:
                invalid_rows.append({'section': 'contacts', 'row': row_num, 'reason': 'Missing/invalid serial_num'})
                continue
            if not name:
                invalid_rows.append({'section': 'contacts', 'row': row_num, 'serial': serial, 'reason': 'Missing name'})
                continue

            # Approved Decision #5: Contact #6489 MUST remain completely frozen (no scalar or address changes)
            if serial in PRESERVED_CONTACT_SERIALS:
                if serial not in seen_serials:
                    preserved_treated.append({'serial': serial, 'action': 'preserved_untouched'})
                    seen_serials.add(serial)
                skipped_rows.append({'section': 'contacts', 'row': row_num, 'serial': serial, 'reason': 'Preserved contact #6489'})
                continue

            area_obj, brick_obj, row_addr_spec = _extract_row_address(row, row_num, serial)

            # Duplicate row within the same Excel file: keep collecting its address for merging!
            if serial in seen_serials:
                if row_addr_spec:
                    address_specs[serial].append(row_addr_spec)
                skipped_rows.append({'section': 'contacts', 'row': row_num, 'serial': serial, 'reason': 'Duplicate serial in file (addresses merged)'})
                continue
            seen_serials.add(serial)

            raw_status = clean_str(row.get('حالة العميل - الاسم')).lower()
            if raw_status not in CONTACT_STATUS_MAP:
                invalid_rows.append({
                    'section': 'contacts', 'row': row_num, 'serial': serial,
                    'reason': f"Invalid contact status: '{raw_status}'",
                })
                continue
            status_val = CONTACT_STATUS_MAP[raw_status]

            # Resolve assigned_team users (never create users)
            user_ids = set()
            for rcol in CONTACT_ASSIGNEE_ROLE_COLUMNS:
                raw_u = clean_str(row.get(rcol))
                if not raw_u:
                    continue
                u = self._match_user(lookups, raw_u)
                if u:
                    user_ids.add(u.id)
                else:
                    unmatched_rows.append({
                        'section': 'contacts', 'row': row_num, 'serial': serial,
                        'field': f'assignee:{rcol}', 'value': raw_u,
                        'reason': 'User not found in existing accounts.User',
                    })

            is_supplier = serial in supplier_serials
            is_customer = not is_supplier

            existing = lookups['contacts_by_serial'].get(serial)
            if existing:
                if self.on_existing == 'fail':
                    raise CommandError(
                        f"Contact serial #{serial} already exists and --on-existing=fail was specified."
                    )
                if self.on_existing == 'skip':
                    # Keep contact scalar fields untouched, but still collect incoming address for merge
                    if row_addr_spec:
                        address_specs[serial].append(row_addr_spec)
                    skipped_rows.append({'section': 'contacts', 'row': row_num, 'serial': serial, 'reason': 'Already exists (skip scalar; merge missing addresses)'})
                    continue
                from master_data.classification_service import (
                    canonicalize_account_type_for_import,
                    canonicalize_specialty_for_import,
                )
                raw_spec = clean_str(row.get('التخصص'))[:150]
                raw_at = clean_str(row.get('نوع الاكونت'))[:100]
                canon_spec, spec_err = canonicalize_specialty_for_import(raw_spec, allow_blank=True)
                canon_at, at_err = canonicalize_account_type_for_import(raw_at, allow_blank=True)
                if spec_err or at_err:
                    skipped_rows.append({
                        'section': 'contacts',
                        'row': row_num,
                        'serial': serial,
                        'reason': "; ".join(e for e in (spec_err, at_err) if e),
                    })
                    continue
                existing.name = name[:255]
                existing.code = clean_str(row.get('الكود'))[:100]
                existing.status = status_val
                existing.mobile = clean_str(row.get('الموبايل'))[:30]
                existing.customer_category = clean_str(row.get('تصنيف العميل'))[:10]
                existing.specialty = canon_spec
                existing.account_type = canon_at
                existing.area = area_obj
                existing.brick = brick_obj
                existing.is_supplier = is_supplier
                existing.is_customer = is_customer
                to_update.append(existing)
            else:
                from master_data.classification_service import (
                    canonicalize_account_type_for_import,
                    canonicalize_specialty_for_import,
                )
                raw_spec = clean_str(row.get('التخصص'))[:150]
                raw_at = clean_str(row.get('نوع الاكونت'))[:100]
                canon_spec, spec_err = canonicalize_specialty_for_import(raw_spec, allow_blank=True)
                canon_at, at_err = canonicalize_account_type_for_import(raw_at, allow_blank=True)
                if spec_err or at_err:
                    skipped_rows.append({
                        'section': 'contacts',
                        'row': row_num,
                        'serial': serial,
                        'reason': "; ".join(e for e in (spec_err, at_err) if e),
                    })
                    continue
                to_create.append(Contact(
                    serial_num=serial,
                    name=name[:255],
                    code=clean_str(row.get('الكود'))[:100],
                    contact_type='organization',
                    status=status_val,
                    mobile=clean_str(row.get('الموبايل'))[:30],
                    customer_category=clean_str(row.get('تصنيف العميل'))[:10],
                    specialty=canon_spec,
                    account_type=canon_at,
                    area=area_obj,
                    brick=brick_obj,
                    is_supplier=is_supplier,
                    is_customer=is_customer,
                ))

            if row_addr_spec:
                address_specs[serial].append(row_addr_spec)
            if user_ids:
                assignee_specs[serial] = user_ids

        # Note Contact #6489 preservation if it exists in DB even though absent from Contacts.xlsx
        for p_ser in PRESERVED_CONTACT_SERIALS:
            if p_ser in lookups['contacts_by_serial'] and p_ser not in seen_serials:
                preserved_treated.append({'serial': p_ser, 'action': 'preserved_in_db_absent_from_file'})

        created_count = len(to_create)
        updated_count = len(to_update)
        addresses_created = 0
        addresses_gps_enriched = 0
        addresses_duplicates_skipped = 0

        if not validate_only:
            # Use bulk_create so Contact.save() NEVER auto-creates CustomerAccount/VendorAccount
            if to_create:
                Contact.objects.bulk_create(to_create, batch_size=self.batch_size)
            if to_update:
                Contact.objects.bulk_update(
                    to_update,
                    fields=[
                        'name', 'code', 'status', 'mobile', 'customer_category',
                        'specialty', 'account_type', 'area', 'brick', 'is_supplier', 'is_customer',
                    ],
                    batch_size=self.batch_size,
                )

            # Refresh contact lookup map for downstream sections & addresses (chunked for SQLite)
            serial_to_contact = {}
            for ser_chunk in chunked(seen_serials, size=500):
                for c in Contact.objects.filter(serial_num__in=ser_chunk).only('id', 'serial_num', 'code', 'name'):
                    serial_to_contact[c.serial_num] = c
            for ser, c in serial_to_contact.items():
                lookups['contacts_by_serial'][ser] = c
                if c.code:
                    lookups['contacts_by_code'][clean_str(c.code).upper()] = c
                lookups['contacts_by_name'][norm_text(c.name)] = c

            contact_ids = [c.id for c in serial_to_contact.values()]
            existing_any_addr_contact_ids = set()
            for cid_chunk in chunked(contact_ids, size=500):
                existing_any_addr_contact_ids.update(
                    ContactAddress.objects.filter(
                        contact_id__in=cid_chunk,
                    ).values_list('contact_id', flat=True).distinct()
                )
            bulk_addr_objs = []
            merge_targets = []
            for ser, specs in address_specs.items():
                if ser in PRESERVED_CONTACT_SERIALS:
                    continue
                c_obj = serial_to_contact.get(ser)
                if not c_obj or not specs:
                    continue
                if c_obj.id not in existing_any_addr_contact_ids and len(specs) == 1:
                    spec = specs[0]
                    bulk_addr_objs.append(ContactAddress(
                        contact=c_obj,
                        title=spec['title'],
                        is_main=True,
                        street_address=spec['street_address'],
                        area=spec['area'],
                        brick=spec['brick'],
                        sub_area=spec['sub_area'],
                        latitude=spec['latitude'],
                        longitude=spec['longitude'],
                    ))
                else:
                    merge_targets.append((c_obj, specs))

            if bulk_addr_objs:
                ContactAddress.objects.bulk_create(bulk_addr_objs, batch_size=self.batch_size)
                addresses_created += len(bulk_addr_objs)

            for c_obj, specs in merge_targets:
                m_res = merge_missing_addresses(c_obj, specs, enrich_missing_gps=True, actor=None)
                addresses_created += len(m_res['added_ids'])
                addresses_gps_enriched += len(m_res['enriched_ids'])
                addresses_duplicates_skipped += m_res['skipped_count']

            # Bulk-insert M2M assigned_team links (chunked for SQLite)
            through_model = Contact.assigned_team.through
            existing_pairs = set()
            for cid_chunk in chunked(contact_ids, size=500):
                existing_pairs.update(
                    through_model.objects.filter(
                        contact_id__in=cid_chunk
                    ).values_list('contact_id', 'user_id')
                )
            m2m_objs = []
            for ser, uids in assignee_specs.items():
                c_obj = serial_to_contact.get(ser)
                if not c_obj:
                    continue
                for uid in uids:
                    if (c_obj.id, uid) not in existing_pairs:
                        m2m_objs.append(through_model(contact_id=c_obj.id, user_id=uid))
            if m2m_objs:
                through_model.objects.bulk_create(m2m_objs, batch_size=self.batch_size, ignore_conflicts=True)

        return {
            'source_files': [os.path.basename(fpath)],
            'created': created_count,
            'updated': updated_count,
            'addresses_created': addresses_created,
            'addresses_gps_enriched': addresses_gps_enriched,
            'addresses_duplicates_skipped': addresses_duplicates_skipped,
            'preserved_contacts': preserved_treated,
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # 2. AGREEMENTS (from agreements.xlsx when provided)
    # ------------------------------------------------------------------
    def _import_agreements(self, lookups: dict, validate_only: bool) -> dict:
        files = discover_matching_files(self.data_dir, ('agreements*.xlsx', 'agreement*.xlsx'))
        if not files:
            raise CommandError(
                f"MISSING SOURCE DATA: No 'agreements.xlsx' file found in '{self.data_dir}'. "
                f"Export agreements from Bricks-Rep into '{self.data_dir}' before importing this section."
            )

        default_type = AgreementType.objects.order_by('id').first()
        seen_serials = set()
        to_create = []
        skipped_rows, invalid_rows, unmatched_rows = [], [], []
        next_serial = 1000

        for fpath in files:
            for sheet_title, row_num, row in iter_xlsx_all_sheets(fpath):
                serial = parse_ref_int(
                    row.get('#') or row.get('مسلسل') or row.get('رقم التسلسل') or row.get('serial_num') or row.get('Serial')
                )
                if serial is None:
                    serial = next_serial
                    next_serial += 1
                if serial in seen_serials:
                    skipped_rows.append({'section': 'agreements', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'reason': f'Duplicate serial {serial}'})
                    continue

                customer = self._match_contact(
                    lookups,
                    serial=row.get('Customer serial num') or row.get('العميل - مسلسل') or row.get('رقم تسلسل العميل') or row.get('contact_serial'),
                    code=row.get('Customer code') or row.get('العميل - الكود') or row.get('كود العميل'),
                    name=row.get('Customer name') or row.get('العميل - الاسم') or row.get('اسم العميل') or row.get('customer'),
                )
                if not customer:
                    unmatched_rows.append({'section': 'agreements', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'field': 'customer', 'reason': 'Contact not found'})
                    continue

                type_name = clean_str(row.get('Type') or row.get('النوع') or row.get('نوع الاتفاقية') or row.get('type'))
                agr_type = lookups['agreement_types_by_name'].get(norm_text(type_name)) if type_name else default_type
                if not agr_type:
                    unmatched_rows.append({'section': 'agreements', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'field': 'agreement_type', 'value': type_name, 'reason': 'AgreementType not found (no new type created)'})
                    continue

                title = clean_str(row.get('العنوان') or row.get('title') or row.get('الاسم')) or f"اتفاقية #{serial}"
                desc = clean_str(row.get('الوصف') or row.get('الشروط') or row.get('description'))
                amount = parse_dec(row.get('المبلغ') or row.get('amount'))
                raw_status = clean_str(row.get('Status') or row.get('الحالة - الكود') or row.get('الحالة - الاسم') or row.get('الحالة') or row.get('status'))
                status_val = extract_status_code(raw_status, AGREEMENT_STATUS_MAP, 'done')
                agr_date = parse_date(row.get('التاريخ') or row.get('تاريخ الإنشاء') or row.get('date')) or timezone.localdate()
                creator = self._match_user(lookups, row.get('Creator name') or row.get('المنشء - الاسم') or row.get('created_by'))

                seen_serials.add(serial)
                to_create.append(Agreement(
                    serial_num=serial,
                    title=title[:255],
                    description=desc,
                    type=agr_type,
                    amount=amount,
                    status=status_val,
                    customer=customer,
                    date=agr_date,
                    created_by=creator,
                ))

        if not validate_only and to_create:
            Agreement.objects.bulk_create(to_create, batch_size=self.batch_size)

        return {
            'source_files': [os.path.basename(f) for f in files],
            'created': len(to_create),
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # 3. VISITS (from visits1.xlsx, visits2.xlsx, ... when provided)
    # ------------------------------------------------------------------
    def _import_visits(self, lookups: dict, validate_only: bool) -> dict:
        files = discover_matching_files(self.data_dir, ('visits*.xlsx', 'visit*.xlsx'))
        if not files:
            raise CommandError(
                f"MISSING SOURCE DATA: No 'visits*.xlsx' files found in '{self.data_dir}'. "
                f"Export visits (e.g. visits1.xlsx, visits2.xlsx, visits3.xlsx) from Bricks-Rep "
                f"into '{self.data_dir}' before importing this section."
            )

        seen_keys = set()
        to_create = []
        detailed_products_by_serial = {}
        skipped_rows, invalid_rows, unmatched_rows = [], [], []
        next_serial = 1

        for fpath in files:
            for sheet_title, row_num, row in iter_xlsx_all_sheets(fpath):
                src_id = clean_str(row.get('المعرف') or row.get('ID') or row.get('id'))
                serial = parse_ref_int(row.get('مسلسل') or row.get('رقم التسلسل') or row.get('serial_num'))
                dedupe_key = src_id or (f"serial:{serial}" if serial is not None else None)
                if dedupe_key and dedupe_key in seen_keys:
                    skipped_rows.append({'section': 'visits', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'reason': f'Duplicate visit ({dedupe_key})'})
                    continue

                contact = self._match_contact(
                    lookups,
                    serial=row.get('جهة الاتصال - مسلسل') or row.get('العميل - مسلسل') or row.get('رقم تسلسل العميل') or row.get('contact_serial'),
                    code=row.get('جهة الاتصال - الكود') or row.get('العميل - الكود') or row.get('كود العميل'),
                    name=row.get('جهة الاتصال - الاسم') or row.get('العميل - الاسم') or row.get('اسم العميل') or row.get('contact'),
                )
                if not contact:
                    unmatched_rows.append({'section': 'visits', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'field': 'contact', 'reason': 'Contact not found'})
                    continue

                owner = self._match_user(
                    lookups,
                    row.get('المسؤول - الاسم') or row.get('المندوب') or row.get('المنشء - الاسم') or row.get('اسم المنشء') or row.get('owner'),
                )
                if not owner:
                    unmatched_rows.append({'section': 'visits', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'field': 'owner', 'value': clean_str(row.get('المسؤول - الاسم') or row.get('المندوب')), 'reason': 'User/representative not found'})
                    continue

                v_dt = parse_dt(row.get('التاريخ') or row.get('تاريخ الزيارة') or row.get('تاريخ الإنشاء') or row.get('date'))
                if not v_dt:
                    invalid_rows.append({'section': 'visits', 'file': os.path.basename(fpath), 'sheet': sheet_title, 'row': row_num, 'reason': 'Missing/invalid visit date'})
                    continue
                v_date = v_dt.date()

                raw_status = clean_str(row.get('الحالة - الكود') or row.get('الحالة - الاسم') or row.get('الحالة') or row.get('status'))
                status_val = extract_status_code(raw_status, VISIT_STATUS_MAP, 'finished')
                if status_val == 'started':
                    status_val = 'finished'

                # Planned if 'تارخ الخطة' is present OR explicit planned flag is truthy
                plan_date_raw = clean_str(row.get('تارخ الخطة') or row.get('تاريخ الخطة'))
                raw_planned = clean_str(row.get('مخططة') or row.get('النوع') or row.get('visit_type') or row.get('planned')).lower()
                is_planned = bool(plan_date_raw) or raw_planned in ('planned', 'نعم', 'yes', 'true', '1', 'مخططة')

                raw_succ = clean_str(row.get('زيارة ناجحة')).lower()
                is_successful = raw_succ not in ('لا', 'no', 'false', '0')
                raw_doubled = clean_str(row.get('مزدوجة')).lower()
                doubled = raw_doubled in ('نعم', 'yes', 'true', '1')

                # Select an existing VisitTemplate from our configured templates (never creates new templates)
                def _has_real_qa(val):
                    s = clean_str(val)
                    return bool(s and s.replace('<nil>', '').replace('-', '').strip())

                explicit_tpl_name = clean_str(row.get('النموذج') or row.get('قالب الزيارة') or row.get('template'))
                if explicit_tpl_name and norm_text(explicit_tpl_name) in lookups['visit_templates_by_name']:
                    visit_template = lookups['visit_templates_by_name'][norm_text(explicit_tpl_name)]
                elif doubled or _has_real_qa(row.get('Coaching Visit Evaluation')):
                    visit_template = lookups['default_coaching_template']
                elif _has_real_qa(row.get('هل كان يوم ناجح ؟')) or _has_real_qa(row.get('ما هي نتائج اليوم ( روشتات & بيع ) ؟')):
                    visit_template = lookups['default_healthy_day_template']
                else:
                    visit_template = lookups['default_single_template']

                lat, lng, gps_err = parse_gps_pair(
                    row.get('التحقق من موقع الإنهاء - موقع المستخدم')
                    or row.get('الإحداثيات')
                    or row.get('الموقع - الإحداثيات')
                    or row.get('gps')
                )
                if gps_err:
                    lat, lng = None, None

                cust_lat, cust_lng, c_gps_err = parse_gps_pair(
                    row.get('التحقق من موقع الإنهاء - موقع العميل')
                    or row.get('جهة الاتصال - العنوان الرئيسي - الموقع - الإحداثيات')
                )
                if c_gps_err:
                    cust_lat, cust_lng = None, None

                dist_raw = clean_str(row.get('التحقق من موقع الإنهاء - المسافة'))
                dist_val = None
                if dist_raw:
                    try:
                        dist_val = float(dist_raw)
                    except ValueError:
                        dist_val = None

                started_at = parse_dt(row.get('بدأ في') or row.get('تاريخ البدء') or row.get('started_at'))
                ended_at = parse_dt(row.get('تاريخ الانتهاء') or row.get('ended_at')) or (v_dt if status_val == 'finished' else None)
                duration_raw = clean_str(row.get('المدة'))
                duration_mins = 0
                if duration_raw:
                    if duration_raw.isdigit():
                        duration_mins = int(duration_raw)
                    elif ':' in duration_raw:
                        parts = duration_raw.split(':')
                        try:
                            if len(parts) == 3:
                                duration_mins = int(parts[0]) * 60 + int(parts[1]) + (1 if int(parts[2]) >= 30 else 0)
                            elif len(parts) == 2:
                                duration_mins = int(parts[0]) * 60 + int(parts[1])
                        except ValueError:
                            duration_mins = 0
                notes = clean_str(row.get('ملاحظات') or row.get('ملاحظة') or row.get('notes'))

                if serial is None:
                    serial = next_serial
                    next_serial += 1
                if dedupe_key:
                    seen_keys.add(dedupe_key)

                # Resolve detailed products (e.g. "Geron - Steps - Ultrahumudin Cream")
                raw_prods = clean_str(row.get('المنتجات المشروحة'))
                if raw_prods:
                    prod_ids = []
                    for p_part in raw_prods.split(' - '):
                        p_obj = self._match_product(lookups, sku=p_part, name=p_part)
                        if p_obj:
                            prod_ids.append(p_obj.id)
                    if prod_ids:
                        detailed_products_by_serial[serial] = prod_ids

                to_create.append(Visit(
                    serial_num=serial,
                    contact=contact,
                    template=visit_template,
                    owner=owner,
                    created_by=owner,
                    date=v_date,
                    status=status_val,
                    is_planned=is_planned,
                    is_successful=is_successful,
                    doubled=doubled,
                    approval_status='approved',
                    started_at=started_at,
                    ended_at=ended_at,
                    duration=duration_mins,
                    latitude=lat,
                    longitude=lng,
                    customer_latitude_snapshot=cust_lat,
                    customer_longitude_snapshot=cust_lng,
                    distance=dist_val,
                    approval_notes=notes,
                ))

        if not validate_only and to_create:
            Visit.objects.bulk_create(to_create, batch_size=self.batch_size)
            if detailed_products_by_serial:
                visit_by_serial = {}
                for ser_chunk in chunked(detailed_products_by_serial.keys(), size=500):
                    for v in Visit.objects.filter(serial_num__in=ser_chunk).only('id', 'serial_num'):
                        visit_by_serial[v.serial_num] = v.id
                through_m = Visit.detailed_products.through
                m2m_rows = []
                for ser, pids in detailed_products_by_serial.items():
                    vid = visit_by_serial.get(ser)
                    if not vid:
                        continue
                    for pid in set(pids):
                        m2m_rows.append(through_m(visit_id=vid, product_id=pid))
                if m2m_rows:
                    through_m.objects.bulk_create(m2m_rows, batch_size=self.batch_size, ignore_conflicts=True)

        return {
            'source_files': [os.path.basename(f) for f in files],
            'created': len(to_create),
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # 4. PURCHASES (Purchase Orders + Purchase Returns + Items)
    # ------------------------------------------------------------------
    def _import_purchases(self, lookups: dict, validate_only: bool) -> dict:
        po_path = resolve_data_file(self.data_dir, 'purchase-orders.xlsx', 'purchases orders.xlsx')
        pr_path = resolve_data_file(self.data_dir, 'purchase-orders-return.xlsx', 'purchses return.xlsx', 'purchases return.xlsx')
        if not po_path:
            raise CommandError(f"Missing required source file 'purchase-orders.xlsx' in '{self.data_dir}'.")

        memo_wh = self._load_memo_warehouse_map(lookups)
        skipped_rows, invalid_rows, unmatched_rows = [], [], []
        po_groups = {}

        for row_num, row in iter_xlsx_rows(po_path):
            serial = parse_ref_int(row.get('مسلسل'))
            if serial is None:
                invalid_rows.append({'section': 'purchases', 'row': row_num, 'reason': 'Missing PO serial'})
                continue
            supplier = self._match_contact(
                lookups,
                serial=row.get('العميل - مسلسل'),
                code=row.get('العميل - الكود'),
                name=row.get('العميل - الاسم'),
            )
            if not supplier:
                unmatched_rows.append({'section': 'purchases', 'row': row_num, 'serial': serial, 'field': 'supplier', 'reason': 'Supplier not found'})
                continue

            if serial not in po_groups:
                src_id = clean_str(row.get('المعرف'))
                wh = memo_wh.get(src_id) or lookups['default_warehouse']
                po_groups[serial] = {
                    'serial_num': serial,
                    'order_number': clean_str(row.get('الرقم')) or f"PO-{serial}",
                    'supplier': supplier,
                    'target_warehouse': wh,
                    'order_date': parse_date(row.get('تاريخ الإنشاء')) or timezone.localdate(),
                    'accounting_date': parse_date(row.get('تاريخ الحسابات')),
                    'invoiced_at': parse_dt(row.get('تاريخ إصدار الفاتورة')),
                    'due_date': parse_date(row.get('تاريخ الاستحقاق')),
                    'status': extract_status_code(row.get('الحالة - الكود') or row.get('الحالة - الاسم'), PURCHASE_STATUS_MAP, 'settled'),
                    'subtotal': parse_dec(row.get('السعر قبل كل الخصومات') or row.get('الإجمالي')),
                    'grand_total': parse_dec(row.get('الإجمالي النهائي')),
                    'notes': clean_str(row.get('ملاحظة')),
                    'created_by': self._match_user(lookups, row.get('المنشء - الاسم')),
                    'items': [],
                }

            prod = self._match_product(
                lookups,
                sku=row.get('العناصر - المنتج - الكود'),
                name=row.get('العناصر - المنتج - الاسم'),
            )
            if prod:
                qty = parse_dec(row.get('العناصر - الكمية'))
                unit_price = parse_dec(row.get('العناصر - سعر القطعة'))
                disc_pct = parse_dec(row.get('العناصر - خصم القطعة %'))
                line_total = parse_dec(row.get('العناصر - الكلي'))
                po_groups[serial]['items'].append({
                    'product': prod,
                    'quantity': qty,
                    'unit_price': unit_price,
                    'discount_percentage': disc_pct,
                    'subtotal': (qty * unit_price).quantize(Decimal('0.01')),
                    'total_price': line_total if line_total else (qty * unit_price).quantize(Decimal('0.01')),
                })
            elif clean_str(row.get('العناصر - المنتج - الكود')) or clean_str(row.get('العناصر - المنتج - الاسم')):
                unmatched_rows.append({'section': 'purchases', 'row': row_num, 'serial': serial, 'field': 'product', 'reason': 'Product SKU/name not found'})

        # Parse Purchase Returns (with items!)
        pr_groups = {}
        unlinked_pr = []
        if pr_path:
            for row_num, row in iter_xlsx_rows(pr_path):
                serial = parse_ref_int(row.get('مسلسل'))
                if serial is None:
                    invalid_rows.append({'section': 'purchases', 'file': os.path.basename(pr_path), 'row': row_num, 'reason': 'Missing PR serial'})
                    continue
                supplier = self._match_contact(
                    lookups,
                    serial=row.get('العميل - مسلسل'),
                    code=row.get('العميل - الكود'),
                    name=row.get('العميل - الاسم'),
                )
                if not supplier:
                    unmatched_rows.append({'section': 'purchases', 'file': os.path.basename(pr_path), 'row': row_num, 'serial': serial, 'field': 'supplier', 'reason': 'Supplier not found'})
                    continue

                if serial not in pr_groups:
                    src_id = clean_str(row.get('المعرف'))
                    wh = memo_wh.get(src_id) or lookups['default_warehouse']
                    pr_groups[serial] = {
                        'serial_num': serial,
                        'order_number': clean_str(row.get('الرقم')) or f"PR-{serial}",
                        'supplier': supplier,
                        'warehouse': wh,
                        'order_date': parse_date(row.get('تاريخ الإنشاء')) or timezone.localdate(),
                        'status': extract_status_code(row.get('الحالة - الكود') or row.get('الحالة - الاسم'), PURCHASE_RETURN_STATUS_MAP, 'settled'),
                        'subtotal': parse_dec(row.get('الإجمالي')),
                        'grand_total': parse_dec(row.get('الإجمالي النهائي')),
                        'notes': clean_str(row.get('ملاحظة')),
                        'created_by': self._match_user(lookups, row.get('المنشء - الاسم')),
                        'original_po_serial': parse_ref_int(row.get('أمر الشراء - مسلسل') or row.get('original_purchase_order')),
                        'items': [],
                    }
                    if pr_groups[serial]['original_po_serial'] is None:
                        unlinked_pr.append({
                            'serial_num': serial,
                            'supplier': supplier.name,
                            'grand_total': str(pr_groups[serial]['grand_total']),
                            'reason': 'No original purchase order reference column in purchses return.xlsx (never guessed)',
                        })

                prod = self._match_product(
                    lookups,
                    sku=row.get('العناصر - المنتج - الكود'),
                    name=row.get('العناصر - المنتج - الاسم'),
                )
                if prod:
                    qty = parse_dec(row.get('العناصر - الكمية'))
                    unit_price = parse_dec(row.get('العناصر - سعر القطعة'))
                    line_total = parse_dec(row.get('العناصر - الكلي'))
                    pr_groups[serial]['items'].append({
                        'product': prod,
                        'quantity': qty,
                        'unit_price': unit_price,
                        'total_price': line_total if line_total else (qty * unit_price).quantize(Decimal('0.01')),
                    })

        po_items_count = sum(len(p['items']) for p in po_groups.values())
        pr_items_count = sum(len(p['items']) for p in pr_groups.values())

        if not validate_only:
            PurchaseOrder.objects.bulk_create([
                PurchaseOrder(
                    serial_num=p['serial_num'],
                    order_number=p['order_number'],
                    supplier=p['supplier'],
                    target_warehouse=p['target_warehouse'],
                    order_date=p['order_date'],
                    invoiced_at=p['invoiced_at'],
                    due_date=p['due_date'],
                    status=p['status'],
                    subtotal=p['subtotal'],
                    grand_total=p['grand_total'],
                    notes=p['notes'],
                    created_by=p['created_by'],
                )
                for p in po_groups.values()
            ], batch_size=self.batch_size)
            po_by_serial = {p.serial_num: p for p in PurchaseOrder.objects.all().only('id', 'serial_num')}

            po_item_objs = []
            for p in po_groups.values():
                po_obj = po_by_serial.get(p['serial_num'])
                if not po_obj:
                    continue
                for idx, it in enumerate(p['items'], 1):
                    po_item_objs.append(PurchaseOrderItem(
                        order=po_obj,
                        item_order=idx,
                        product=it['product'],
                        quantity=it['quantity'],
                        unit_price=it['unit_price'],
                        discount_percentage=it['discount_percentage'],
                        subtotal=it['subtotal'],
                        total_price=it['total_price'],
                    ))
            if po_item_objs:
                PurchaseOrderItem.objects.bulk_create(po_item_objs, batch_size=self.batch_size)

            PurchaseReturnOrder.objects.bulk_create([
                PurchaseReturnOrder(
                    serial_num=pr['serial_num'],
                    order_number=pr['order_number'],
                    purchase_order=po_by_serial.get(pr['original_po_serial']) if pr['original_po_serial'] else None,
                    supplier=pr['supplier'],
                    warehouse=pr['warehouse'],
                    order_date=pr['order_date'],
                    status=pr['status'],
                    subtotal=pr['subtotal'],
                    grand_total=pr['grand_total'],
                    notes=pr['notes'],
                    created_by=pr['created_by'],
                )
                for pr in pr_groups.values()
            ], batch_size=self.batch_size)
            pr_by_serial = {r.serial_num: r for r in PurchaseReturnOrder.objects.all().only('id', 'serial_num')}

            pr_item_objs = []
            for pr in pr_groups.values():
                pr_obj = pr_by_serial.get(pr['serial_num'])
                if not pr_obj:
                    continue
                for it in pr['items']:
                    pr_item_objs.append(PurchaseReturnOrderItem(
                        return_order=pr_obj,
                        product=it['product'],
                        quantity=it['quantity'],
                        unit_price=it['unit_price'],
                        total_price=it['total_price'],
                    ))
            if pr_item_objs:
                PurchaseReturnOrderItem.objects.bulk_create(pr_item_objs, batch_size=self.batch_size)

        return {
            'source_files': [os.path.basename(f) for f in (po_path, pr_path) if f],
            'purchase_orders_created': len(po_groups),
            'purchase_order_items_created': po_items_count,
            'purchase_returns_created': len(pr_groups),
            'purchase_return_items_created': pr_items_count,
            'unlinked_purchase_returns': unlinked_pr,
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # 5. VENDOR ACCOUNTING (Accounts + Transactions + Payments)
    # ------------------------------------------------------------------
    def _import_vendor_accounting(self, lookups: dict, validate_only: bool) -> dict:
        va_path = resolve_data_file(self.data_dir, 'vendor-accounts.xlsx', 'vendors accounts.xlsx')
        vt_path = resolve_data_file(self.data_dir, 'vendor-transactions.xlsx', 'vendor transactions.xlsx')
        vp_path = resolve_data_file(self.data_dir, 'vendor-payments.xlsx', 'vendor payments.xlsx')
        if not vt_path:
            raise CommandError(f"Missing required source file 'vendor-transactions.xlsx' in '{self.data_dir}'.")

        vault_by_ref = self._load_vault_by_source_ref(lookups)
        skipped_rows, invalid_rows, unmatched_rows = [], [], []
        orphan_payments = []

        # Vendor accounts metadata (overdue_balance)
        vendor_overdue = {}
        seen_va_ids = set()
        if va_path:
            for row_num, row in iter_xlsx_rows(va_path):
                aid = clean_str(row.get('AccountID') or row.get('Account_ID'))
                if aid and aid in seen_va_ids:
                    skipped_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(va_path), 'row': row_num, 'reason': 'Duplicate AccountID'})
                    continue
                if aid:
                    seen_va_ids.add(aid)
                sup = self._match_contact(lookups, serial=row.get('Contact_SerialNum'), name=row.get('Contact_Name'))
                if sup:
                    vendor_overdue[sup.id] = parse_dec(row.get('Account_AccountStats_OverdueAmount'))

        # Vendor transactions (deduplicated by UUID)
        seen_tx_ids = set()
        raw_txs = []
        for row_num, row in iter_xlsx_rows(vt_path):
            tx_uuid = clean_str(row.get('المعرف'))
            if tx_uuid and tx_uuid in seen_tx_ids:
                skipped_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vt_path), 'row': row_num, 'reason': 'Duplicate tx UUID'})
                continue
            if tx_uuid:
                seen_tx_ids.add(tx_uuid)

            sup = self._match_contact_from_account_label(lookups, row.get('الحساب - الاسم'))
            if not sup:
                unmatched_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vt_path), 'row': row_num, 'field': 'supplier', 'value': clean_str(row.get('الحساب - الاسم')), 'reason': 'Supplier not found'})
                continue

            tx_date = parse_date(row.get('التاريخ'))
            if not tx_date:
                invalid_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vt_path), 'row': row_num, 'reason': 'Invalid transaction date'})
                continue

            exec_dt = parse_dt(row.get('نفذ فى')) or timezone.make_aware(datetime.datetime.combine(tx_date, datetime.time.min))
            reason = VENDOR_TX_REASON_MAP.get(clean_str(row.get('السبب')).lower(), 'purchase')
            tx_type = clean_str(row.get('نوع الحركة')).lower()
            if tx_type not in ('credit', 'debit'):
                tx_type = 'credit' if parse_dec(row.get('دائن')) >= parse_dec(row.get('مدين')) else 'debit'
            credit = parse_dec(row.get('دائن'))
            debit = parse_dec(row.get('مدين'))
            ref_num = clean_str(row.get('السبب - الرقم'))
            note = clean_str(row.get('ملاحظة'))
            desc = f"{reason} {ref_num} {note}".strip()[:255] or reason

            raw_txs.append({
                'supplier': sup,
                'tx_date': tx_date,
                'exec_dt': exec_dt,
                'row_num': row_num,
                'due_date': parse_date(row.get('تاريخ الاستحقاق')),
                'transaction_type': tx_type,
                'reason': reason,
                'credit': credit,
                'debit': debit,
                'ref_serial': parse_ref_int(ref_num),
                'description': desc,
                'created_by': self._match_user(lookups, row.get('نفذ بواسطة - الاسم')),
            })

        # Order chronologically by (tx_date, exec_dt, row_num) and compute authoritative credit-positive balances
        raw_txs.sort(key=lambda x: (x['tx_date'], x['exec_dt'], x['row_num']))
        running_by_sup = defaultdict(lambda: Decimal('0.00'))
        last_date_by_sup = {}
        payment_ledger_serials = set()

        for idx, tx in enumerate(raw_txs, start=50001):
            sid = tx['supplier'].id
            running_by_sup[sid] = (running_by_sup[sid] + tx['credit'] - tx['debit']).quantize(Decimal('0.01'))
            tx['serial'] = idx
            tx['running_balance'] = running_by_sup[sid]
            last_date_by_sup[sid] = tx['tx_date']
            if tx['reason'] == 'purchase_payments' and tx['ref_serial'] is not None:
                payment_ledger_serials.add(tx['ref_serial'])

        # Vendor payments (preserve source status! Do NOT silently force Pending -> cleared)
        vp_records = []
        seen_vp_serials = set()
        if vp_path:
            for row_num, row in iter_xlsx_rows(vp_path):
                serial = parse_ref_int(row.get('رقم التسلسل'))
                if serial is None:
                    invalid_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vp_path), 'row': row_num, 'reason': 'Missing payment serial'})
                    continue
                if serial in seen_vp_serials:
                    skipped_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vp_path), 'row': row_num, 'serial': serial, 'reason': 'Duplicate payment serial'})
                    continue
                seen_vp_serials.add(serial)

                sup = self._match_contact(
                    lookups,
                    serial=row.get('رقم تسلسل جهة الإتصال'),
                    code=row.get('كود جهة الإتصال'),
                    name=row.get('اسم جهة الإتصال'),
                )
                if not sup:
                    unmatched_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vp_path), 'row': row_num, 'serial': serial, 'field': 'supplier', 'reason': 'Supplier not found'})
                    continue

                raw_status = clean_str(row.get('اسم حالة التحصيل') or row.get('حال التحصيل')).lower()
                if 'pending' in raw_status:
                    status_val = 'pending'
                elif 'revers' in raw_status or 'cancel' in raw_status:
                    status_val = 'reversed'
                else:
                    status_val = 'cleared'

                raw_method = clean_str(row.get('طريقة الدفع')).lower()
                method = raw_method if raw_method in ('cash', 'cheque', 'bank_transfer') else 'cash'
                vault = vault_by_ref.get(serial) or lookups['default_vault']
                if not vault:
                    unmatched_rows.append({'section': 'vendor_accounting', 'file': os.path.basename(vp_path), 'row': row_num, 'serial': serial, 'field': 'vault', 'reason': 'No active Vault found'})
                    continue

                amount = parse_dec(row.get('الكمية'))
                pay_date = parse_date(row.get('تاريخ الإنشاء')) or timezone.localdate()
                if serial not in payment_ledger_serials:
                    orphan_payments.append({
                        'serial_num': serial,
                        'supplier': sup.name,
                        'amount': str(amount),
                        'status': status_val,
                        'reason': 'No matching row in vendor transactions.xlsx (imported with debit_transaction=None)',
                    })

                vp_records.append({
                    'serial_num': serial,
                    'supplier': sup,
                    'vault': vault,
                    'payment_date': pay_date,
                    'amount': amount,
                    'payment_method': method,
                    'reference_number': clean_str(row.get('رقم الشيك'))[:100],
                    'status': status_val,
                    'notes': clean_str(row.get('ملاحظة التلف')),
                    'created_by': self._match_user(lookups, row.get('اسم المنشء')),
                })

        all_sup_ids = set(running_by_sup.keys()) | set(vendor_overdue.keys())

        if not validate_only:
            VendorAccount.objects.bulk_create([
                VendorAccount(
                    supplier_id=sid,
                    current_balance=running_by_sup.get(sid, Decimal('0.00')),
                    overdue_balance=vendor_overdue.get(sid, Decimal('0.00')),
                    last_transaction_date=last_date_by_sup.get(sid),
                )
                for sid in all_sup_ids
            ], batch_size=self.batch_size)
            va_by_sup = {va.supplier_id: va for va in VendorAccount.objects.all().only('id', 'supplier_id')}

            po_by_serial = {p.serial_num: p for p in PurchaseOrder.objects.all().only('id', 'serial_num')}

            VendorTransaction.objects.bulk_create([
                VendorTransaction(
                    serial=tx['serial'],
                    account=va_by_sup[tx['supplier'].id],
                    purchase_order=po_by_serial.get(tx['ref_serial']) if tx['reason'] == 'purchase' and tx['ref_serial'] else None,
                    transaction_type=tx['transaction_type'],
                    reason=tx['reason'],
                    transaction_date=tx['tx_date'],
                    due_date=tx['due_date'],
                    credit=tx['credit'],
                    debit=tx['debit'],
                    running_balance=tx['running_balance'],
                    description=tx['description'],
                    created_by=tx['created_by'],
                )
                for tx in raw_txs
                if tx['supplier'].id in va_by_sup
            ], batch_size=self.batch_size)

            # Deterministically map imported VendorTransactions (reason='purchase_payments')
            # to their corresponding VendorPayment by (supplier_id, exact '#<serial>' token, debit amount).
            # Ambiguous keys (multiple VTs for the same tuple) are marked None and never guessed.
            vt_candidates_by_key = defaultdict(list)
            for vt_obj in VendorTransaction.objects.filter(
                reason='purchase_payments',
                transaction_type='debit',
                is_reversed=False,
                vendor_payment__isnull=True,
            ).select_related('account').only('id', 'account__supplier_id', 'debit', 'description'):
                for tok in re.findall(r'(?<!\d)#(\d+)(?!\d)', vt_obj.description or ''):
                    vt_candidates_by_key[(vt_obj.account.supplier_id, int(tok), vt_obj.debit)].append(vt_obj)

            used_vt_ids = set()
            vp_objs_to_create = []
            for vp in vp_records:
                match_key = (vp['supplier'].id, int(vp['serial_num']), vp['amount'])
                cands = [t for t in vt_candidates_by_key.get(match_key, []) if t.id not in used_vt_ids]
                matched_vt = cands[0] if len(cands) == 1 else None
                if matched_vt is not None:
                    used_vt_ids.add(matched_vt.id)
                vp_objs_to_create.append(
                    VendorPayment(
                        serial_num=vp['serial_num'],
                        supplier=vp['supplier'],
                        vault=vp['vault'],
                        payment_date=vp['payment_date'],
                        amount=vp['amount'],
                        payment_method=vp['payment_method'],
                        reference_number=vp['reference_number'],
                        status=vp['status'],
                        notes=vp['notes'],
                        debit_transaction=matched_vt,
                        created_by=vp['created_by'],
                    )
                )

            VendorPayment.objects.bulk_create(vp_objs_to_create, batch_size=self.batch_size)

        return {
            'source_files': [os.path.basename(f) for f in (va_path, vt_path, vp_path) if f],
            'vendor_accounts_created': len(all_sup_ids),
            'vendor_transactions_created': len(raw_txs),
            'vendor_payments_created': len(vp_records),
            'orphan_payments': orphan_payments,
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # 6. SALES (Sales Orders + Sales Returns + Snapshot Return Items)
    # ------------------------------------------------------------------
    def _load_return_items_snapshot(self) -> tuple:
        snap_path = self.return_items_snapshot or find_latest_return_items_snapshot()
        if not snap_path or not os.path.exists(snap_path):
            return None, {}
        with open(snap_path, 'r', encoding='utf-8') as f:
            return snap_path, json.load(f)

    def _import_sales(self, lookups: dict, validate_only: bool) -> dict:
        so_path = resolve_data_file(self.data_dir, 'sales-orders.xlsx', 'sales orders.xlsx')
        sr_path = resolve_data_file(self.data_dir, 'sales-orders-return.xlsx', 'sales return orders.xlsx')
        if not so_path:
            raise CommandError(f"Missing required source file 'sales-orders.xlsx' in '{self.data_dir}'.")

        memo_wh = self._load_memo_warehouse_map(lookups)
        skipped_rows, invalid_rows, unmatched_rows = [], [], []
        so_groups = {}

        for row_num, row in iter_xlsx_rows(so_path):
            serial = parse_ref_int(row.get('مسلسل'))
            if serial is None:
                invalid_rows.append({'section': 'sales', 'row': row_num, 'reason': 'Missing SO serial'})
                continue
            customer = self._match_contact(
                lookups,
                serial=row.get('العميل - مسلسل'),
                code=row.get('العميل - الكود'),
                name=row.get('العميل - الاسم'),
            )
            if not customer:
                unmatched_rows.append({'section': 'sales', 'row': row_num, 'serial': serial, 'field': 'customer', 'reason': 'Customer not found'})
                continue

            if serial not in so_groups:
                src_id = clean_str(row.get('المعرف'))
                creator = self._match_user(lookups, row.get('المنشء - الاسم'))
                wh = (
                    memo_wh.get(src_id)
                    or (lookups['warehouses_by_user'].get(creator.id) if creator else None)
                    or lookups['default_warehouse']
                )
                so_groups[serial] = {
                    'serial_num': serial,
                    'order_number': clean_str(row.get('الرقم')) or f"#{serial}",
                    'customer': customer,
                    'source_warehouse': wh,
                    'order_date': parse_date(row.get('تاريخ الإنشاء')) or timezone.localdate(),
                    'delivery_date': parse_date(row.get('تاريخ التوصيل')),
                    'due_date': parse_date(row.get('تاريخ الاستحقاق')),
                    'status': extract_status_code(row.get('الحالة - الكود') or row.get('الحالة - الاسم'), SALES_STATUS_MAP, 'invoiced'),
                    'subtotal': parse_dec(row.get('السعر قبل كل الخصومات') or row.get('الإجمالي')),
                    'grand_total': parse_dec(row.get('الإجمالي النهائي')),
                    'notes': clean_str(row.get('ملاحظة')),
                    'created_by': creator,
                    'items': [],
                }

            prod = self._match_product(
                lookups,
                sku=row.get('العناصر - المنتج - الكود'),
                name=row.get('العناصر - المنتج - الاسم'),
            )
            if prod:
                qty = parse_dec(row.get('العناصر - الكمية'))
                unit_price = parse_dec(row.get('العناصر - سعر القطعة'))
                disc_pct = parse_dec(row.get('العناصر - خصم القطعة %'))
                gross = (qty * unit_price).quantize(Decimal('0.01'))
                line_after = parse_dec(row.get('العناصر - السعر بعد كل الخصومات') or row.get('العناصر - الكلي'))
                disc_amt = max(Decimal('0.00'), (gross - line_after).quantize(Decimal('0.01'))) if line_after else Decimal('0.00')
                so_groups[serial]['items'].append({
                    'product': prod,
                    'quantity': qty,
                    'unit_price': unit_price,
                    'discount_percentage': disc_pct,
                    'discount_amount': disc_amt,
                    'subtotal': gross,
                })
            elif clean_str(row.get('العناصر - المنتج - الكود')) or clean_str(row.get('العناصر - المنتج - الاسم')):
                unmatched_rows.append({'section': 'sales', 'row': row_num, 'serial': serial, 'field': 'product', 'reason': 'Product SKU/name not found'})

        # Parse Sales Returns (groups multi-line Excel items directly, with optional snapshot fallback)
        snap_path, snap_items_by_serial = self._load_return_items_snapshot()
        sr_groups = {}
        incomplete_returns = []

        if sr_path:
            for row_num, row in iter_xlsx_rows(sr_path):
                serial = parse_ref_int(row.get('مسلسل'))
                if serial is None:
                    invalid_rows.append({'section': 'sales', 'file': os.path.basename(sr_path), 'row': row_num, 'reason': 'Missing return serial'})
                    continue

                customer = self._match_contact(
                    lookups,
                    serial=row.get('العميل - مسلسل'),
                    code=row.get('العميل - الكود'),
                    name=row.get('العميل - الاسم'),
                )
                if not customer:
                    unmatched_rows.append({'section': 'sales', 'file': os.path.basename(sr_path), 'row': row_num, 'serial': serial, 'field': 'customer', 'reason': 'Customer not found'})
                    continue

                if serial not in sr_groups:
                    src_id = clean_str(row.get('المعرف'))
                    creator = self._match_user(lookups, row.get('المنشء - الاسم'))
                    wh = (
                        memo_wh.get(src_id)
                        or (lookups['warehouses_by_user'].get(creator.id) if creator else None)
                        or lookups['default_warehouse']
                    )
                    orig_so_serial = parse_ref_int(row.get('أمر البيع - مسلسل') or row.get('original_sales_order'))
                    sr_groups[serial] = {
                        'serial_num': serial,
                        'order_number': clean_str(row.get('الرقم')) or f"SR-{serial}",
                        'customer': customer,
                        'target_warehouse': wh,
                        'original_so_serial': orig_so_serial,
                        'order_date': parse_date(row.get('تاريخ الإنشاء')) or timezone.localdate(),
                        'status': extract_status_code(row.get('الحالة - الكود') or row.get('الحالة - الاسم'), SALES_RETURN_STATUS_MAP, 'settled'),
                        'settled_at': parse_dt(row.get('تاريخ إصدار الفاتورة')),
                        'stocked_at': parse_dt(row.get('تاريخ التخزين')),
                        'items_count': int(parse_dec(row.get('عدد الأسطر'))),
                        'items_quantity': parse_dec(row.get('عدد القطع')),
                        'subtotal': parse_dec(row.get('الإجمالي')),
                        'grand_total': parse_dec(row.get('الإجمالي النهائي')),
                        'created_by': creator,
                        'excel_items': [],
                        'snap_items': snap_items_by_serial.get(str(serial), []),
                    }

                # Parse inline Excel return item columns when present (new sales-orders-return.xlsx)
                prod_sku = clean_str(row.get('العناصر - المنتج - الكود'))
                prod_name = clean_str(row.get('العناصر - المنتج - الاسم'))
                if prod_sku or prod_name:
                    prod = self._match_product(lookups, sku=prod_sku, name=prod_name)
                    if prod:
                        qty = parse_dec(row.get('العناصر - الكمية'))
                        unit_price = parse_dec(row.get('العناصر - سعر القطعة'))
                        line_total = parse_dec(row.get('العناصر - الكلي'))
                        gross = (qty * unit_price).quantize(Decimal('0.01'))
                        sr_groups[serial]['excel_items'].append({
                            'product': prod,
                            'quantity': qty,
                            'unit_price': unit_price,
                            'subtotal': gross,
                            'total': line_total if line_total else gross,
                            'batch_number': clean_str(row.get('العناصر - رقم تشغيل المنتج'))[:100],
                            'expiry_date': parse_date(row.get('العناصر - تاريخ صلاحية المنتج')),
                        })
                    else:
                        unmatched_rows.append({'section': 'sales', 'file': os.path.basename(sr_path), 'row': row_num, 'serial': serial, 'field': 'product', 'value': prod_sku or prod_name, 'reason': 'Return product SKU/name not found'})

        sr_records = list(sr_groups.values())
        for r in sr_records:
            has_items = bool(r['excel_items']) or bool(r['snap_items'])
            if not has_items or r['original_so_serial'] is None:
                incomplete_returns.append({
                    'serial_num': r['serial_num'],
                    'customer': r['customer'].name,
                    'grand_total': str(r['grand_total']),
                    'items_from_excel': len(r['excel_items']),
                    'items_from_snapshot': len(r['snap_items']) if not r['excel_items'] else 0,
                    'has_original_order_link': r['original_so_serial'] is not None,
                })

        so_items_count = sum(len(o['items']) for o in so_groups.values())
        sr_items_count = sum(len(r['excel_items']) if r['excel_items'] else len(r['snap_items']) for r in sr_records)

        if not validate_only:
            SalesOrder.objects.bulk_create([
                SalesOrder(
                    serial_num=o['serial_num'],
                    order_number=o['order_number'],
                    customer=o['customer'],
                    source_warehouse=o['source_warehouse'],
                    order_date=o['order_date'],
                    delivery_date=o['delivery_date'],
                    due_date=o['due_date'],
                    status=o['status'],
                    subtotal=o['subtotal'],
                    grand_total=o['grand_total'],
                    notes=o['notes'],
                    created_by=o['created_by'],
                )
                for o in so_groups.values()
            ], batch_size=self.batch_size)
            so_by_serial = {o.serial_num: o for o in SalesOrder.objects.all().only('id', 'serial_num')}

            so_item_objs = []
            for o in so_groups.values():
                so_obj = so_by_serial.get(o['serial_num'])
                if not so_obj:
                    continue
                for it in o['items']:
                    so_item_objs.append(SalesOrderItem(
                        order=so_obj,
                        product=it['product'],
                        quantity=it['quantity'],
                        unit_price=it['unit_price'],
                        discount_percentage=it['discount_percentage'],
                        discount_amount=it['discount_amount'],
                        subtotal=it['subtotal'],
                    ))
            if so_item_objs:
                SalesOrderItem.objects.bulk_create(so_item_objs, batch_size=self.batch_size)

            SalesReturnOrder.objects.bulk_create([
                SalesReturnOrder(
                    serial_num=r['serial_num'],
                    order_number=r['order_number'],
                    sales_order=so_by_serial.get(r['original_so_serial']) if r['original_so_serial'] else None,
                    customer=r['customer'],
                    target_warehouse=r['target_warehouse'],
                    order_date=r['order_date'],
                    status=r['status'],
                    settled_at=r['settled_at'],
                    stocked_at=r['stocked_at'],
                    items_count=r['items_count'],
                    items_quantity=r['items_quantity'],
                    subtotal=r['subtotal'],
                    grand_total=r['grand_total'],
                    created_by=r['created_by'],
                )
                for r in sr_records
            ], batch_size=self.batch_size)
            sr_by_serial = {r.serial_num: r for r in SalesReturnOrder.objects.all().only('id', 'serial_num')}

            sr_item_objs = []
            for r in sr_records:
                sr_obj = sr_by_serial.get(r['serial_num'])
                if not sr_obj:
                    continue
                if r['excel_items']:
                    for it in r['excel_items']:
                        sr_item_objs.append(SalesReturnOrderItem(
                            order=sr_obj,
                            product=it['product'],
                            condition='resellable',
                            quantity=it['quantity'],
                            unit_price=it['unit_price'],
                            subtotal=it['subtotal'],
                            total=it['total'],
                            batch_number=it['batch_number'],
                            expiry_date=it['expiry_date'],
                        ))
                else:
                    for it in r['snap_items']:
                        prod = lookups['products_by_sku'].get(clean_str(it.get('product_sku')).upper())
                        if not prod:
                            continue
                        sr_item_objs.append(SalesReturnOrderItem(
                            order=sr_obj,
                            product=prod,
                            condition=it.get('condition') or 'resellable',
                            quantity=Decimal(str(it.get('quantity', '0'))),
                            unit_price=Decimal(str(it.get('unit_price', '0'))),
                            discount_percentage=Decimal(str(it.get('discount_percentage', '0'))),
                            discount_amount=Decimal(str(it.get('discount_amount', '0'))),
                            tax_percentage=Decimal(str(it.get('tax_percentage', '0'))),
                            tax_amount=Decimal(str(it.get('tax_amount', '0'))),
                            subtotal=Decimal(str(it.get('subtotal', '0'))),
                            total=Decimal(str(it.get('total', '0'))),
                            batch_number=it.get('batch_number') or '',
                            expiry_date=datetime.date.fromisoformat(it['expiry_date']) if it.get('expiry_date') else None,
                        ))
            if sr_item_objs:
                SalesReturnOrderItem.objects.bulk_create(sr_item_objs, batch_size=self.batch_size)

        return {
            'source_files': [os.path.basename(f) for f in (so_path, sr_path) if f],
            'return_items_snapshot_used': snap_path,
            'sales_orders_created': len(so_groups),
            'sales_order_items_created': so_items_count,
            'sales_returns_created': len(sr_records),
            'sales_return_items_recovered': sr_items_count,
            'incomplete_returns_count': len(incomplete_returns),
            'incomplete_returns_sample': incomplete_returns[:25],
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # 7. CUSTOMER ACCOUNTING (Accounts + Transactions + Collections)
    # ------------------------------------------------------------------
    def _import_customer_accounting(self, lookups: dict, validate_only: bool) -> dict:
        ca_path = resolve_data_file(self.data_dir, 'customers-accounts.xlsx', 'customers accounts.xlsx')
        ct1_path = resolve_data_file(self.data_dir, 'customers-transactions1.xlsx', 'customer transactions 1.xlsx')
        ct2_path = resolve_data_file(self.data_dir, 'customers-transactions2.xlsx', 'customer transactions 2.xlsx')
        col_path = resolve_data_file(self.data_dir, 'collections.xlsx')
        if not ct1_path and not ct2_path:
            raise CommandError(f"Missing customer transactions Excel files in '{self.data_dir}'.")

        vault_by_ref = self._load_vault_by_source_ref(lookups)
        skipped_rows, invalid_rows, unmatched_rows = [], [], []

        # 1. Deduplicate customers accounts.xlsx by AccountID
        overdue_by_cust = {}
        due_month_by_cust = {}
        seen_ca_ids = set()
        ca_duplicates_skipped = 0
        if ca_path:
            for row_num, row in iter_xlsx_rows(ca_path):
                aid = clean_str(row.get('AccountID') or row.get('Account_ID'))
                if aid and aid in seen_ca_ids:
                    ca_duplicates_skipped += 1
                    skipped_rows.append({'section': 'customer_accounting', 'file': os.path.basename(ca_path), 'row': row_num, 'reason': 'Pagination duplicate AccountID'})
                    continue
                if aid:
                    seen_ca_ids.add(aid)
                cust = self._match_contact(
                    lookups,
                    serial=row.get('Contact_SerialNum'),
                    code=row.get('Contact_Code'),
                    name=row.get('Contact_Name'),
                )
                if cust:
                    overdue_by_cust[cust.id] = parse_dec(row.get('Account_AccountStats_OverdueAmount'))
                    due_month_by_cust[cust.id] = parse_dec(row.get('Account_AccountStats_FutureOverdueAmountThisMonth'))

        # 2. Stream customer transactions 1 & 2, deduplicating by UUID
        seen_tx_ids = set()
        raw_txs = []
        for fpath in (ct1_path, ct2_path):
            if not fpath:
                continue
            fname = os.path.basename(fpath)
            for row_num, row in iter_xlsx_rows(fpath):
                tx_uuid = clean_str(row.get('المعرف'))
                if tx_uuid and tx_uuid in seen_tx_ids:
                    skipped_rows.append({'section': 'customer_accounting', 'file': fname, 'row': row_num, 'reason': 'Duplicate tx UUID'})
                    continue
                if tx_uuid:
                    seen_tx_ids.add(tx_uuid)

                cust = self._match_contact_from_account_label(lookups, row.get('الحساب - الاسم'))
                if not cust:
                    unmatched_rows.append({'section': 'customer_accounting', 'file': fname, 'row': row_num, 'field': 'customer', 'value': clean_str(row.get('الحساب - الاسم')), 'reason': 'Customer not found'})
                    continue

                tx_date = parse_date(row.get('التاريخ'))
                if not tx_date:
                    invalid_rows.append({'section': 'customer_accounting', 'file': fname, 'row': row_num, 'reason': 'Invalid transaction date'})
                    continue

                exec_dt = parse_dt(row.get('نفذ فى')) or timezone.make_aware(datetime.datetime.combine(tx_date, datetime.time.min))
                reason = CUST_TX_REASON_MAP.get(clean_str(row.get('السبب')).lower(), 'sales')
                tx_type = clean_str(row.get('نوع الحركة')).lower()
                if tx_type not in ('debit', 'credit'):
                    tx_type = 'debit' if parse_dec(row.get('مدين')) >= parse_dec(row.get('دائن')) else 'credit'
                debit = parse_dec(row.get('مدين'))
                credit = parse_dec(row.get('دائن'))
                ref_num = clean_str(row.get('السبب - الرقم'))
                note = clean_str(row.get('ملاحظة'))
                desc = f"{reason} {ref_num} {note}".strip()[:255] or reason

                raw_txs.append({
                    'customer': cust,
                    'tx_date': tx_date,
                    'exec_dt': exec_dt,
                    'row_num': row_num,
                    'due_date': parse_date(row.get('تاريخ الاستحقاق')),
                    'transaction_type': tx_type,
                    'reason': reason,
                    'debit': debit,
                    'credit': credit,
                    'description': desc,
                    'created_by': self._match_user(lookups, row.get('نفذ بواسطة - الاسم')),
                })

        # Order chronologically and compute debit-positive running balances & net balances
        raw_txs.sort(key=lambda x: (x['tx_date'], x['exec_dt'], x['row_num']))
        running_by_cust = defaultdict(lambda: Decimal('0.00'))
        last_date_by_cust = {}
        for idx, tx in enumerate(raw_txs, start=20001):
            cid = tx['customer'].id
            running_by_cust[cid] = (running_by_cust[cid] + tx['debit'] - tx['credit']).quantize(Decimal('0.01'))
            tx['serial'] = idx
            tx['running_balance'] = running_by_cust[cid]
            last_date_by_cust[cid] = tx['tx_date']

        # Apply documented approved overrides (W0047) when enabled
        overrides_applied = []
        if self.apply_approved_overrides:
            for code, approved_bal in APPROVED_CUSTOMER_BALANCE_OVERRIDES.items():
                c_obj = lookups['contacts_by_code'].get(code.upper())
                if c_obj and c_obj.id in running_by_cust:
                    prev_bal = running_by_cust[c_obj.id]
                    running_by_cust[c_obj.id] = approved_bal
                    overrides_applied.append({
                        'code': code,
                        'ledger_net': str(prev_bal),
                        'approved_balance': str(approved_bal),
                        'delta': str((approved_bal - prev_bal).quantize(Decimal('0.01'))),
                    })

        # 3. Collections (preserving source status & cheque metadata in notes; zero vault impact)
        col_records = []
        seen_col_serials = set()
        if col_path:
            for row_num, row in iter_xlsx_rows(col_path):
                serial = parse_ref_int(row.get('رقم التسلسل'))
                if serial is None:
                    invalid_rows.append({'section': 'customer_accounting', 'file': os.path.basename(col_path), 'row': row_num, 'reason': 'Missing collection serial'})
                    continue
                if serial in seen_col_serials:
                    skipped_rows.append({'section': 'customer_accounting', 'file': os.path.basename(col_path), 'row': row_num, 'serial': serial, 'reason': 'Duplicate collection serial'})
                    continue
                seen_col_serials.add(serial)

                cust = self._match_contact(
                    lookups,
                    serial=row.get('رقم تسلسل العميل'),
                    code=row.get('كود العميل'),
                    name=row.get('اسم العميل'),
                )
                if not cust:
                    unmatched_rows.append({'section': 'customer_accounting', 'file': os.path.basename(col_path), 'row': row_num, 'serial': serial, 'field': 'customer', 'reason': 'Customer not found'})
                    continue

                creator = self._match_user(lookups, row.get('اسم المنشء'))
                vault = (
                    vault_by_ref.get(serial)
                    or (lookups['vaults_by_user'].get(creator.id) if creator else None)
                    or lookups['default_vault']
                )
                if not vault:
                    unmatched_rows.append({'section': 'customer_accounting', 'file': os.path.basename(col_path), 'row': row_num, 'serial': serial, 'field': 'vault', 'reason': 'No active Vault found'})
                    continue

                raw_method = clean_str(row.get('طريقة الدفع')).lower()
                method = raw_method if raw_method in ('cash', 'cheque', 'bank_transfer') else 'cash'
                src_status = clean_str(row.get('اسم حالة التحصيل'))
                cheque_no = clean_str(row.get('رقم الشيك'))
                cheque_due = clean_str(row.get('تاريخ استحقاق الشيك'))
                meta_parts = []
                if src_status:
                    meta_parts.append(f"Status: {src_status}")
                if cheque_no:
                    meta_parts.append(f"Cheque: {cheque_no}")
                if cheque_due:
                    meta_parts.append(f"Due: {cheque_due}")

                col_records.append({
                    'serial_num': serial,
                    'customer': cust,
                    'vault': vault,
                    'amount': parse_dec(row.get('الكمية')),
                    'collection_date': parse_date(row.get('تاريخ الإنشاء')) or timezone.localdate(),
                    'payment_method': method,
                    'notes': ' | '.join(meta_parts),
                    'created_by': creator,
                })

        all_cust_ids = set(running_by_cust.keys()) | set(overdue_by_cust.keys())

        if not validate_only:
            CustomerAccount.objects.bulk_create([
                CustomerAccount(
                    customer_id=cid,
                    current_balance=running_by_cust.get(cid, Decimal('0.00')),
                    overdue_balance=overdue_by_cust.get(cid, Decimal('0.00')),
                    due_this_month_balance=due_month_by_cust.get(cid, Decimal('0.00')),
                    last_transaction_date=last_date_by_cust.get(cid),
                )
                for cid in all_cust_ids
            ], batch_size=self.batch_size)
            ca_by_cust = {ca.customer_id: ca for ca in CustomerAccount.objects.all().only('id', 'customer_id')}

            CustomerTransaction.objects.bulk_create([
                CustomerTransaction(
                    serial=tx['serial'],
                    account=ca_by_cust[tx['customer'].id],
                    transaction_type=tx['transaction_type'],
                    reason=tx['reason'],
                    transaction_date=tx['tx_date'],
                    due_date=tx['due_date'],
                    debit=tx['debit'],
                    credit=tx['credit'],
                    running_balance=tx['running_balance'],
                    description=tx['description'],
                    created_by=tx['created_by'],
                )
                for tx in raw_txs
                if tx['customer'].id in ca_by_cust
            ], batch_size=self.batch_size)

            Collection.objects.bulk_create([
                Collection(
                    serial_num=c['serial_num'],
                    customer=c['customer'],
                    vault=c['vault'],
                    amount=c['amount'],
                    collection_date=c['collection_date'],
                    payment_method=c['payment_method'],
                    notes=c['notes'],
                    created_by=c['created_by'],
                )
                for c in col_records
            ], batch_size=self.batch_size)

        return {
            'source_files': [os.path.basename(f) for f in (ca_path, ct1_path, ct2_path, col_path) if f],
            'customer_accounts_created': len(all_cust_ids),
            'customer_accounts_duplicates_skipped': ca_duplicates_skipped,
            'customer_transactions_created': len(raw_txs),
            'collections_created': len(col_records),
            'approved_overrides_applied': overrides_applied,
            'skipped': skipped_rows,
            'invalid': invalid_rows,
            'unmatched': unmatched_rows,
        }

    # ------------------------------------------------------------------
    # PUBLIC ORCHESTRATOR
    # ------------------------------------------------------------------
    def execute(
        self,
        raw_sections,
        *,
        mode: str = 'dry-run',
        report_dir: str = None,
    ) -> dict:
        """
        Execute import in one of three modes:
        - `validate-only`: streams & validates Excel files with zero DB writes.
        - `dry-run`: runs full DB writes inside an atomic transaction and rolls back.
        - `apply`: verifies local SQLite + non-empty target guards and commits atomically.
        """
        if mode not in ('validate-only', 'dry-run', 'apply'):
            raise CommandError(f"Invalid mode '{mode}'. Allowed: validate-only, dry-run, apply.")

        sections = self.parse_sections(raw_sections)
        db_info = verify_local_sqlite_db() if mode == 'apply' else {
            'engine': settings.DATABASES['default']['ENGINE'],
            'name': str(settings.DATABASES['default']['NAME']),
        }

        if not os.path.isdir(self.data_dir):
            raise CommandError(f"Source data directory does not exist: '{self.data_dir}'.")

        # Approved Decision #4: Strict refusal on non-empty financial/transactional targets
        blockers = self.check_non_empty_targets(sections)
        if blockers and mode in ('apply', 'dry-run'):
            lines = []
            for b in blockers:
                lines.append(
                    f"  - Section '{b['section']}' is NOT empty ({', '.join(b['non_empty'])}).\n"
                    f"    Reset it safely first: {b['reset_hint']}"
                )
            raise CommandError(
                "SAFETY BLOCK (Non-Empty Target Protection):\n"
                + '\n'.join(lines)
            )

        handlers = {
            'contacts': self._import_contacts,
            'agreements': self._import_agreements,
            'visits': self._import_visits,
            'purchases': self._import_purchases,
            'vendor_accounting': self._import_vendor_accounting,
            'sales': self._import_sales,
            'customer_accounting': self._import_customer_accounting,
        }

        validate_only = (mode == 'validate-only')
        section_results = {}
        all_skipped, all_invalid, all_unmatched = [], [], []

        def _run_all():
            lookups = self._build_lookups()
            for sec in sections:
                res = handlers[sec](lookups, validate_only=validate_only)
                section_results[sec] = res
                all_skipped.extend(res.get('skipped', []))
                all_invalid.extend(res.get('invalid', []))
                all_unmatched.extend(res.get('unmatched', []))

        if validate_only:
            _run_all()
        elif mode == 'dry-run':
            try:
                with suppress_notification_signals():
                    with transaction.atomic():
                        _run_all()
                        raise _DryRunRollback()
            except _DryRunRollback:
                pass
        else:
            with suppress_notification_signals():
                with transaction.atomic():
                    _run_all()
                    AuditLogService.log(
                        action='create',
                        action_type='WEA_DATA_IMPORT_APPLIED',
                        module='master_data',
                        actor=None,
                        record_name=f"WEA Data Import ({','.join(sections)})",
                        description=(
                            f"Imported WEA Excel sections={sections} from '{self.data_dir}'. "
                            f"Skipped={len(all_skipped)}, Invalid={len(all_invalid)}, Unmatched={len(all_unmatched)}."
                        ),
                        new_values={
                            'sections': sections,
                            'data_dir': self.data_dir,
                            'skipped_count': len(all_skipped),
                            'invalid_count': len(all_invalid),
                            'unmatched_count': len(all_unmatched),
                        },
                    )

        report_files = {}
        if report_dir:
            ts = timezone.localtime().strftime('%Y%m%d_%H%M%S')
            out_dir = os.path.join(report_dir, f'import_{mode}_{ts}')
            summary_payload = {
                'mode': mode,
                'db_info': db_info,
                'data_dir': self.data_dir,
                'sections': sections,
                'non_empty_blockers': blockers,
                'totals': {
                    'skipped': len(all_skipped),
                    'invalid': len(all_invalid),
                    'unmatched': len(all_unmatched),
                },
                'sections_summary': {
                    sec: {
                        k: v for k, v in res.items()
                        if k not in ('skipped', 'invalid', 'unmatched')
                    }
                    for sec, res in section_results.items()
                },
            }
            report_files['summary'] = write_json_report(os.path.join(out_dir, 'summary.json'), summary_payload)
            if all_skipped:
                report_files['skipped'] = write_csv_report(
                    os.path.join(out_dir, 'skipped.csv'),
                    ['section', 'file', 'sheet', 'row', 'serial', 'reason'],
                    all_skipped,
                )
            if all_invalid:
                report_files['invalid'] = write_csv_report(
                    os.path.join(out_dir, 'invalid.csv'),
                    ['section', 'file', 'sheet', 'row', 'serial', 'reason'],
                    all_invalid,
                )
            if all_unmatched:
                report_files['unmatched'] = write_csv_report(
                    os.path.join(out_dir, 'unmatched.csv'),
                    ['section', 'file', 'sheet', 'row', 'serial', 'field', 'value', 'reason'],
                    all_unmatched,
                )

        return {
            'mode': mode,
            'db_info': db_info,
            'data_dir': self.data_dir,
            'sections': sections,
            'non_empty_blockers': blockers,
            'section_results': section_results,
            'totals': {
                'skipped': len(all_skipped),
                'invalid': len(all_invalid),
                'unmatched': len(all_unmatched),
            },
            'report_files': report_files,
        }
