from datetime import date, datetime, time, timedelta
from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.db.models import Max, Q, Count, Sum, F, Case, When, Value, ExpressionWrapper, DecimalField
from django.db.models.functions import Coalesce

from .models import (
    Warehouse, InventoryStock, InventoryLot, InventoryMemo, InventoryMemoItem,
    ProductTransferRequest, ProductTransferRequestItem
)
from catalog.models import Product
from accounts.permissions import (
    is_accountant, is_manager_eligible_for_user, has_perm_or_admin,
    can_user_perform_stock_in, can_user_perform_stock_out, can_user_perform_transfer
)
from accounts.services import AuditLogService
from master_data.validation_utils import parse_positive_integer_quantity


class InventoryMemoService:
    """
    Enterprise service for Warehouse Stock Operations:
    - Stock In (إذن إضافة): Adds stock, updates lots, recalculates weighted average cost
    - Stock Out (إذن صرف): Validates real available stock (excluding reserved stock), deducts stock
    - Reusable atomic stock-movement core with deterministic (warehouse_id, product_id) locking
    - Strict role permissions and audit logging
    """

    @staticmethod
    def lock_stocks_canonical(wh_product_pairs, product_map=None):
        """
        Deterministically lock InventoryStock rows in ascending (warehouse_id, product_id) order
        to prevent deadlocks across concurrent memos, transfers, and order edits.
        Returns dict[(warehouse_id, product_id)] -> InventoryStock.
        """
        unique_pairs = sorted({(int(wh_id), int(prod_id)) for wh_id, prod_id in wh_product_pairs})
        stocks_map = {}
        for wh_id, prod_id in unique_pairs:
            default_cost = Decimal('0.00')
            if product_map and prod_id in product_map:
                default_cost = getattr(product_map[prod_id], 'default_purchase_cost', None) or Decimal('0.00')
            stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                warehouse_id=wh_id,
                product_id=prod_id,
                defaults={
                    'qty_on_hand': Decimal('0.00'),
                    'qty_reserved': Decimal('0.00'),
                    'product_cost': default_cost,
                }
            )
            stocks_map[(wh_id, prod_id)] = stock
        return stocks_map

    @classmethod
    def _apply_memo_core(
        cls,
        warehouse,
        memo_type,
        statement,
        items_data,
        user,
        notes='',
        memo_number=None,
        enforce_profile_batch=True,
        emit_audit=True,
        prelocked_stocks=None,
    ):
        """
        Internal atomic stock movement core shared by InventoryMemoService.create_memo
        and ProductTransferService. Caller must wrap in @transaction.atomic.
        """
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في الإذن المخزني.")

        from master_data.models import CompanyProfile
        profile = CompanyProfile.get_settings() if enforce_profile_batch else None
        now = timezone.now()

        # 1. Pre-validate all products, quantities, and mandatory batch/expiry rules
        resolved_items = []
        product_map = {}
        agg_qty_by_prod = {}
        for item_entry in items_data:
            product = item_entry['product']
            if isinstance(product, (int, str)):
                try:
                    product = Product.objects.get(id=int(product), is_active=True)
                except (Product.DoesNotExist, ValueError, TypeError):
                    raise ValidationError("أحد الأصناف المحددة غير موجود أو معطل.")
            elif not getattr(product, 'is_active', True):
                raise ValidationError(f"الصنف '{product.name}' معطل ولا يمكن تنفيذ حركة مخزنية عليه.")

            qty = parse_positive_integer_quantity(
                item_entry.get('quantity'),
                item_label=product.name
            )
            batch = (item_entry.get('batch_number') or '').strip()
            expiry = item_entry.get('expiry_date') or None

            if profile and profile.is_batch_mandatory and not batch:
                raise ValidationError(f"رقم التشغيل إلزامي للصنف '{product.name}'.")
            if profile and profile.is_expiry_mandatory and not expiry:
                raise ValidationError(f"تاريخ الصلاحية إلزامي للصنف '{product.name}'.")

            product_map[product.id] = product
            agg_qty_by_prod[product.id] = agg_qty_by_prod.get(product.id, Decimal('0.00')) + qty
            resolved_items.append((product, qty, batch, expiry, item_entry))

        # 2. Deterministic lock on all affected (warehouse_id, product_id) rows
        if prelocked_stocks is not None:
            stocks_map = prelocked_stocks
        else:
            stocks_map = cls.lock_stocks_canonical(
                [(warehouse.id, pid) for pid in agg_qty_by_prod.keys()],
                product_map=product_map,
            )

        # 3. Pre-validate aggregated outward availability before mutating anything
        if memo_type == 'outward':
            for pid, total_qty in sorted(agg_qty_by_prod.items()):
                stock = stocks_map[(warehouse.id, pid)]
                if stock.qty_available < total_qty:
                    prod_name = product_map[pid].name
                    raise ValidationError(
                        f"الرصيد المتاح من الصنف '{prod_name}' في المخزن ({stock.qty_available:,.0f}) "
                        f"غير كافٍ لصرف الكمية المطلوبة ({total_qty:,.0f})."
                    )

        # 4. Generate unique memo number if not explicitly supplied
        if not memo_number:
            prefix = "MEMO-IN" if memo_type == 'inward' else "MEMO-OUT"
            max_id = InventoryMemo.objects.filter(memo_type=memo_type).aggregate(Max('id'))['id__max'] or 0
            seq = max_id + 1
            memo_number = f"{prefix}-{now.strftime('%y%m%d')}-{seq:04d}"
            while InventoryMemo.objects.filter(memo_number=memo_number).exists():
                seq += 1
                memo_number = f"{prefix}-{now.strftime('%y%m%d')}-{seq:04d}"
        else:
            base_num = memo_number
            suffix = 1
            while InventoryMemo.objects.filter(memo_number=memo_number).exists():
                suffix += 1
                memo_number = f"{base_num}-{suffix}"

        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type=memo_type,
            warehouse=warehouse,
            statement=statement or ("إذن إضافة مخزنية" if memo_type == 'inward' else "إذن صرف مخزني"),
            status='applied',
            applied_at=now,
            notes=notes,
            created_by=user
        )

        # 5. Apply stock, WAC, lot, and memo item writes
        for product, qty, batch, expiry, item_entry in resolved_items:
            stock = stocks_map[(warehouse.id, product.id)]

            if memo_type == 'inward':
                raw_cost = item_entry.get('unit_cost')
                unit_cost = Decimal(str(raw_cost)) if raw_cost is not None else (stock.product_cost or Decimal('0.00'))
                if unit_cost < 0:
                    raise ValidationError(f"سعر التكلفة للصنف '{product.name}' لا يمكن أن يكون سالباً.")

                old_qty = stock.qty_on_hand
                new_qty = old_qty + qty
                # Positive incoming cost updates WAC; zero-cost movements never dilute WAC
                if new_qty > Decimal('0.00') and unit_cost > Decimal('0.00'):
                    old_cost = stock.product_cost or Decimal('0.00')
                    stock.product_cost = ((old_qty * old_cost) + (qty * unit_cost)) / new_qty

                stock.qty_on_hand = new_qty
                stock.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])

                if batch or expiry:
                    lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=stock,
                        batch_number=batch or 'DEFAULT',
                        defaults={'expiry_date': expiry, 'quantity': Decimal('0.00')}
                    )
                    lot.quantity += qty
                    if expiry and not lot.expiry_date:
                        lot.expiry_date = expiry
                    lot.save(update_fields=['quantity', 'expiry_date'])

            else:  # outward
                unit_cost = stock.product_cost or Decimal('0.00')
                stock.qty_on_hand = max(Decimal('0.00'), stock.qty_on_hand - qty)
                stock.save(update_fields=['qty_on_hand', 'updated_at'])

                if batch:
                    lot = InventoryLot.objects.select_for_update().filter(
                        stock=stock, batch_number=batch
                    ).first()
                    if lot:
                        if lot.quantity < qty:
                            raise ValidationError(
                                f"رصيد التشغيلة '{batch}' للصنف '{product.name}' ({lot.quantity:,.0f}) "
                                f"غير كافٍ لصرف الكمية المطلوبة ({qty:,.0f})."
                            )
                        lot.quantity = lot.quantity - qty
                        lot.save(update_fields=['quantity'])

            InventoryMemoItem.objects.create(
                memo=memo,
                product=product,
                quantity=qty,
                unit_cost=unit_cost,
                batch_number=batch,
                expiry_date=expiry
            )

        if emit_audit:
            AuditLogService.log(
                user=user,
                module='inventory',
                action='STOCK_IN' if memo_type == 'inward' else 'STOCK_OUT',
                resource_type='InventoryMemo',
                resource_id=str(memo.id),
                resource_name=memo.memo_number,
                details={
                    'warehouse': warehouse.name,
                    'memo_type': memo_type,
                    'items_count': len(resolved_items),
                    'statement': memo.statement
                }
            )

        return memo

    @classmethod
    @transaction.atomic
    def create_memo(cls, warehouse, memo_type, statement, items_data, user, notes=''):
        if not user or not user.is_authenticated:
            raise ValidationError("يجب تسجيل الدخول لإجراء حركة مخزنية.")

        if not warehouse or not warehouse.is_active:
            raise ValidationError("المخزن المحدد غير صالح أو معطل حالياً.")

        if memo_type == 'inward':
            if not can_user_perform_stock_in(user, warehouse):
                raise ValidationError("غير مصرح لك بإنشاء إذن إضافة لهذا المخزن.")
        elif memo_type == 'outward':
            if not can_user_perform_stock_out(user, warehouse):
                raise ValidationError("غير مصرح لك بإنشاء إذن صرف من هذا المخزن.")
        else:
            raise ValidationError(f"نوع إذن غير معروف: {memo_type}")

        # Acquire row-level lock on warehouse before generating sequential memo_number
        warehouse = Warehouse.objects.select_for_update().get(pk=warehouse.pk)
        if not warehouse.is_active:
            raise ValidationError("المخزن المحدد غير صالح أو معطل حالياً.")

        memo = cls._apply_memo_core(
            warehouse=warehouse,
            memo_type=memo_type,
            statement=statement,
            items_data=items_data,
            user=user,
            notes=notes,
            enforce_profile_batch=True,
            emit_audit=True,
        )
        total_val = sum((it.quantity * (it.unit_cost or Decimal('0.00')) for it in memo.items.all()), Decimal('0.00'))
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_manual_inventory_memo(memo, total_val, user)
        return memo

    @staticmethod
    def assert_manual_memo(memo: InventoryMemo):
        """
        Blocks direct edit, reversal, or deletion of ANY system-generated memo linked
        to a SalesOrder, SalesReturnOrder, PurchaseOrder, PurchaseReturnOrder, or
        ProductTransferRequest (inward or outward).
        """
        linked = memo.get_linked_source()
        if linked is not None:
            _, label, _ = linked
            raise ValidationError(
                f"لا يمكن تعديل أو عكس أو حذف الإذن المخزني {memo.memo_number} مباشرةً لأنه مرتبط بـ {label}. "
                f"يرجى تعديل أو إلغاء المستند الأصلي بدلاً من ذلك."
            )

    @classmethod
    @transaction.atomic
    def update_memo(
        cls,
        memo: InventoryMemo,
        *,
        warehouse=None,
        statement=None,
        items_data=None,
        notes=None,
        user=None,
        reason: str = '',
        enforce_profile_batch: bool = True,
        request=None,
    ):
        """
        Atomically edits a standalone MANUAL InventoryMemo using net-delta stock & lot reconciliation:
        - Strictly rejects system-generated memos (all 6 parent document links) and cancelled memos.
        - Deterministically locks all affected (warehouse_id, product_id) rows in canonical ascending order.
        - Validates reserved stock & lot balances before applying any negative net delta.
        - Updates WAC forward-only on positive net inward deltas without corrupting WAC on decreases.
        - Writes SecurityAuditLog (MEMO_UPDATED) and emits `inventory.memo_updated`.
        """
        if not user or not user.is_authenticated:
            raise ValidationError("يجب تسجيل الدخول لتعديل الإذن المخزني.")

        memo = InventoryMemo.objects.select_for_update().select_related('warehouse').get(pk=memo.pk)
        cls.assert_manual_memo(memo)

        if memo.status == 'cancelled':
            raise ValidationError(f"لا يمكن تعديل الإذن المخزني {memo.memo_number} لأنه ملغي / معكوس بالفعل.")

        old_wh = memo.warehouse
        new_wh = warehouse or old_wh
        if isinstance(new_wh, (int, str)):
            new_wh = Warehouse.objects.filter(pk=int(new_wh)).first()
        if not new_wh or not new_wh.is_active:
            raise ValidationError("المخزن المحدد غير صالح أو معطل حالياً.")

        if memo.memo_type == 'inward':
            if not can_user_perform_stock_in(user, new_wh):
                raise ValidationError("غير مصرح لك بتعديل إذن إضافة لهذا المخزن.")
        else:
            if not can_user_perform_stock_out(user, new_wh):
                raise ValidationError("غير مصرح لك بتعديل إذن صرف لهذا المخزن.")

        new_statement = (statement if statement is not None else memo.statement or '').strip()
        if not new_statement:
            raise ValidationError("يرجى إدخال البيان / سبب الإذن المخزني.")
        new_notes = memo.notes if notes is None else str(notes).strip()

        old_items = list(memo.items.select_related('product').all())
        if items_data is None:
            items_data = [
                {
                    'product': it.product,
                    'quantity': it.quantity,
                    'unit_cost': it.unit_cost,
                    'batch_number': it.batch_number,
                    'expiry_date': it.expiry_date,
                }
                for it in old_items
            ]
        if not items_data:
            raise ValidationError("يجب أن يحتوي الإذن المخزني على صنف واحد على الأقل.")

        from master_data.models import CompanyProfile
        profile = CompanyProfile.get_settings() if enforce_profile_batch else None

        # Pre-validate all new line items
        resolved_new = []
        product_map = {it.product_id: it.product for it in old_items}
        for entry in items_data:
            prod = entry['product']
            if isinstance(prod, (int, str)):
                try:
                    prod = Product.objects.get(pk=int(prod))
                except (Product.DoesNotExist, ValueError, TypeError):
                    raise ValidationError("أحد الأصناف المحددة غير موجود.")
            if not getattr(prod, 'is_active', True) and prod.id not in product_map:
                raise ValidationError(f"الصنف '{prod.name}' معطل ولا يمكن إضافته للإذن المخزني.")

            qty = parse_positive_integer_quantity(entry.get('quantity'), item_label=prod.name)
            batch = (entry.get('batch_number') or '').strip()
            expiry = entry.get('expiry_date') or None
            if isinstance(expiry, str):
                from django.utils.dateparse import parse_date
                expiry = parse_date(expiry.strip()) if expiry.strip() else None

            if profile and profile.is_batch_mandatory and not batch:
                raise ValidationError(f"رقم التشغيل إلزامي للصنف '{prod.name}'.")
            if profile and profile.is_expiry_mandatory and not expiry:
                raise ValidationError(f"تاريخ الصلاحية إلزامي للصنف '{prod.name}'.")

            raw_cost = entry.get('unit_cost')
            unit_cost = Decimal(str(raw_cost)) if raw_cost not in (None, '') else None
            if unit_cost is not None and unit_cost < Decimal('0.00'):
                raise ValidationError(f"سعر التكلفة للصنف '{prod.name}' لا يمكن أن يكون سالباً.")

            product_map[prod.id] = prod
            resolved_new.append({
                'product': prod,
                'quantity': qty,
                'unit_cost': unit_cost,
                'batch_number': batch,
                'expiry_date': expiry,
            })

        # Compute net stock & lot deltas (only if memo was already applied)
        sign = Decimal('1') if memo.memo_type == 'inward' else Decimal('-1')
        net_stock_deltas = {}
        lot_deltas = {}
        lot_expiry_hints = {}
        inward_cost_weighted = {}

        if memo.status == 'applied':
            for it in old_items:
                k = (old_wh.id, it.product_id)
                net_stock_deltas[k] = net_stock_deltas.get(k, Decimal('0.00')) - (sign * it.quantity)
                if it.batch_number or (memo.memo_type == 'inward' and it.expiry_date):
                    b_key = (old_wh.id, it.product_id, it.batch_number or 'DEFAULT')
                    lot_deltas[b_key] = lot_deltas.get(b_key, Decimal('0.00')) - (sign * it.quantity)

            for it in resolved_new:
                pid = it['product'].id
                k = (new_wh.id, pid)
                net_stock_deltas[k] = net_stock_deltas.get(k, Decimal('0.00')) + (sign * it['quantity'])
                if it['batch_number'] or (memo.memo_type == 'inward' and it['expiry_date']):
                    b_key = (new_wh.id, pid, it['batch_number'] or 'DEFAULT')
                    lot_deltas[b_key] = lot_deltas.get(b_key, Decimal('0.00')) + (sign * it['quantity'])
                    if it['expiry_date']:
                        lot_expiry_hints[b_key] = it['expiry_date']
                if memo.memo_type == 'inward' and it['unit_cost'] is not None and it['unit_cost'] > Decimal('0.00'):
                    prev_val, prev_q = inward_cost_weighted.get(k, (Decimal('0.00'), Decimal('0.00')))
                    inward_cost_weighted[k] = (prev_val + it['quantity'] * it['unit_cost'], prev_q + it['quantity'])

        # Lock all affected warehouses & (warehouse_id, product_id) rows canonically
        wh_ids = sorted({old_wh.id, new_wh.id})
        Warehouse.objects.select_for_update().filter(pk__in=wh_ids).order_by('pk')
        stocks_map = cls.lock_stocks_canonical(net_stock_deltas.keys(), product_map=product_map) if net_stock_deltas else {}

        # Pre-validate ALL negative net stock deltas (enforcing qty_available >= abs(delta), protecting reserved stock)
        for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
            if delta < Decimal('0.00'):
                st = stocks_map[(wh_id, pid)]
                if st.qty_available < abs(delta):
                    prod_name = product_map[pid].name
                    raise ValidationError(
                        f"لا يمكن تعديل الإذن المخزني لأن الرصيد المتاح من الصنف '{prod_name}' ({st.qty_available:,.0f}) "
                        f"أقل من الفرق المطلوب خصمه ({abs(delta):,.0f}). (الكميات المحجوزة مستثناة من الرصيد المتاح)"
                    )

        # Pre-validate ALL negative lot deltas
        locked_lots = {}
        for (wh_id, pid, batch), ldelta in sorted(lot_deltas.items()):
            if ldelta == Decimal('0.00'):
                continue
            st = stocks_map[(wh_id, pid)]
            lot = InventoryLot.objects.select_for_update().filter(stock=st, batch_number=batch).first()
            locked_lots[(wh_id, pid, batch)] = lot
            if ldelta < Decimal('0.00') and lot is not None and lot.quantity < abs(ldelta):
                prod_name = product_map[pid].name
                raise ValidationError(
                    f"رصيد التشغيلة '{batch}' للصنف '{prod_name}' ({lot.quantity:,.0f}) "
                    f"أقل من الفرق المطلوب خصمه ({abs(ldelta):,.0f})."
                )

        old_snapshot = {
            'warehouse': old_wh.name,
            'statement': memo.statement,
            'notes': memo.notes,
            'items': [
                {'product': it.product.name, 'quantity': str(it.quantity), 'unit_cost': str(it.unit_cost), 'batch': it.batch_number}
                for it in old_items
            ],
        }

        # Apply net stock deltas & forward-only WAC blending
        for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
            if delta == Decimal('0.00'):
                continue
            st = stocks_map[(wh_id, pid)]
            old_on_hand = st.qty_on_hand
            new_on_hand = old_on_hand + delta
            if memo.memo_type == 'inward' and delta > Decimal('0.00') and new_on_hand > Decimal('0.00'):
                w_val, w_qty = inward_cost_weighted.get((wh_id, pid), (Decimal('0.00'), Decimal('0.00')))
                if w_qty > Decimal('0.00'):
                    eff_cost = w_val / w_qty
                    if eff_cost > Decimal('0.00'):
                        old_cost = st.product_cost or Decimal('0.00')
                        st.product_cost = ((old_on_hand * old_cost) + (delta * eff_cost)) / new_on_hand
            st.qty_on_hand = new_on_hand
            st.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])

        # Apply net lot deltas
        for (wh_id, pid, batch), ldelta in sorted(lot_deltas.items()):
            if ldelta == Decimal('0.00'):
                continue
            st = stocks_map[(wh_id, pid)]
            lot = locked_lots.get((wh_id, pid, batch))
            if ldelta > Decimal('0.00'):
                if lot is None:
                    lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=st,
                        batch_number=batch,
                        defaults={'expiry_date': lot_expiry_hints.get((wh_id, pid, batch)), 'quantity': Decimal('0.00')},
                    )
                lot.quantity += ldelta
                hint_exp = lot_expiry_hints.get((wh_id, pid, batch))
                if hint_exp and not lot.expiry_date:
                    lot.expiry_date = hint_exp
                lot.save(update_fields=['quantity', 'expiry_date'])
            elif lot is not None:
                lot.quantity = max(Decimal('0.00'), lot.quantity + ldelta)
                lot.save(update_fields=['quantity'])

        # Persist updated memo header & items
        memo.warehouse = new_wh
        memo.statement = new_statement
        memo.notes = new_notes
        memo.updated_by = user
        memo.save(update_fields=['warehouse', 'statement', 'notes', 'updated_by', 'updated_at'])

        memo.items.all().delete()
        for it in resolved_new:
            st = stocks_map.get((new_wh.id, it['product'].id))
            resolved_cost = it['unit_cost']
            if resolved_cost is None:
                resolved_cost = (st.product_cost if st else None) or it['product'].default_purchase_cost or Decimal('0.00')
            InventoryMemoItem.objects.create(
                memo=memo,
                product=it['product'],
                quantity=it['quantity'],
                unit_cost=resolved_cost,
                batch_number=it['batch_number'],
                expiry_date=it['expiry_date'],
            )

        new_total_val = sum((it.quantity * (it.unit_cost or Decimal('0.00')) for it in memo.items.all()), Decimal('0.00'))
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_manual_inventory_memo_updated(memo, new_total_val, user)

        clean_reason = (reason or '').strip()
        AuditLogService.log(
            action='update',
            action_type='MEMO_UPDATED',
            module='inventory',
            actor=user,
            record_id=memo.id,
            record_name=memo.memo_number,
            description=f"تعديل الإذن المخزني اليدوي {memo.memo_number} ({new_wh.name})" + (f" — {clean_reason}" if clean_reason else ""),
            previous_values=old_snapshot,
            new_values={
                'warehouse': new_wh.name,
                'statement': new_statement,
                'notes': new_notes,
                'items': [
                    {'product': it['product'].name, 'quantity': str(it['quantity']), 'batch': it['batch_number']}
                    for it in resolved_new
                ],
            },
            reason=clean_reason,
            request=request,
        )

        try:
            from notifications.hooks import notify_memo_updated
            notify_memo_updated(memo, user)
        except Exception:
            pass

        return memo

    @classmethod
    @transaction.atomic
    def reverse_memo(cls, memo: InventoryMemo, user, reason: str = '', *, request=None):
        """
        Atomically reverses a standalone MANUAL InventoryMemo and marks it `cancelled`:
        - Blocks all 6 system-generated parent links and prevents double reversal.
        - Validates available stock & lot quantities before reversing an inward memo.
        - Preserves WAC (never corrupts historical product cost).
        - Writes SecurityAuditLog (MEMO_REVERSED) and emits `inventory.memo_reversed`.
        """
        if not user or not user.is_authenticated:
            raise ValidationError("يجب تسجيل الدخول لعكس الإذن المخزني.")

        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى توضيح سبب عكس وإلغاء الإذن المخزني.")

        memo = InventoryMemo.objects.select_for_update().select_related('warehouse').get(pk=memo.pk)
        cls.assert_manual_memo(memo)

        if memo.status == 'cancelled':
            raise ValidationError(f"الإذن المخزني {memo.memo_number} ملغي / معكوس بالفعل.")

        items = list(memo.items.select_related('product').all())
        if memo.status == 'applied' and items:
            cls._reverse_applied_memo_stock(memo, items)

        now_dt = timezone.now()
        memo.status = 'cancelled'
        memo.reversed_at = now_dt
        memo.reversed_by = user
        memo.reversal_reason = clean_reason
        memo.updated_by = user
        memo.save(update_fields=['status', 'reversed_at', 'reversed_by', 'reversal_reason', 'updated_by', 'updated_at'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('inventorymemo', memo.pk, user, reason=clean_reason)

        AuditLogService.log(
            action='update',
            action_type='MEMO_REVERSED',
            module='inventory',
            actor=user,
            record_id=memo.id,
            record_name=memo.memo_number,
            description=f"عكس وإلغاء الإذن المخزني اليدوي {memo.memo_number} ({memo.warehouse.name}): {clean_reason}",
            previous_values={'status': 'applied'},
            new_values={'status': 'cancelled', 'reversal_reason': clean_reason},
            reason=clean_reason,
            request=request,
        )

        try:
            from notifications.hooks import notify_memo_reversed
            notify_memo_reversed(memo, user, reason=clean_reason)
        except Exception:
            pass

        return memo

    @classmethod
    @transaction.atomic
    def delete_memo(cls, memo: InventoryMemo, user, reason: str = '', *, request=None):
        """
        Atomically deletes a standalone MANUAL InventoryMemo:
        - Blocks all 6 system-generated parent links.
        - If `status == 'applied'`, safely reverses stock & lots first (validating available stock & lots).
        - If already `status == 'cancelled'` or `'draft'`, NEVER double-reverses stock!
        - Preserves full pre-deletion snapshot in SecurityAuditLog (MEMO_DELETED) and emits `inventory.memo_deleted`.
        """
        if not user or not user.is_authenticated:
            raise ValidationError("يجب تسجيل الدخول لحذف الإذن المخزني.")

        memo = InventoryMemo.objects.select_for_update().select_related('warehouse').get(pk=memo.pk)
        cls.assert_manual_memo(memo)

        items = list(memo.items.select_related('product').all())
        snapshot = {
            'memo_number': memo.memo_number,
            'memo_type': memo.memo_type,
            'status': memo.status,
            'warehouse': memo.warehouse.name if memo.warehouse else '',
            'statement': memo.statement,
            'notes': memo.notes,
            'items': [
                {
                    'product_id': it.product_id,
                    'product': it.product.name,
                    'quantity': str(it.quantity),
                    'unit_cost': str(it.unit_cost),
                    'batch_number': it.batch_number,
                    'expiry_date': str(it.expiry_date) if it.expiry_date else None,
                }
                for it in items
            ],
        }

        if memo.status == 'applied' and items:
            cls._reverse_applied_memo_stock(memo, items)

        memo_id = memo.id
        memo_number = memo.memo_number
        wh_name = memo.warehouse.name if memo.warehouse else ''
        clean_reason = (reason or '').strip() or 'حذف إذن مخزني يدوي'

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('inventorymemo', memo_id, user, reason=clean_reason)

        try:
            from notifications.hooks import notify_memo_deleted
            notify_memo_deleted(memo, user, reason=clean_reason)
        except Exception:
            pass

        AuditLogService.log(
            action='delete',
            action_type='MEMO_DELETED',
            module='inventory',
            actor=user,
            record_id=memo_id,
            record_name=memo_number,
            description=f"حذف الإذن المخزني اليدوي {memo_number} ({wh_name}) وعكس أثره المخزني — {clean_reason}",
            previous_values=snapshot,
            reason=clean_reason,
            request=request,
        )

        memo.items.all().delete()
        memo.delete()

    @classmethod
    def _reverse_applied_memo_stock(cls, memo: InventoryMemo, items):
        """Internal atomic helper reversing stock & lot impact of an applied manual memo."""
        rev_sign = Decimal('-1') if memo.memo_type == 'inward' else Decimal('1')
        product_map = {it.product_id: it.product for it in items}
        qty_by_prod = {}
        lot_by_key = {}
        lot_expiry = {}

        for it in items:
            qty_by_prod[it.product_id] = qty_by_prod.get(it.product_id, Decimal('0.00')) + it.quantity
            if it.batch_number or (memo.memo_type == 'inward' and it.expiry_date):
                b_key = (it.product_id, it.batch_number or 'DEFAULT')
                lot_by_key[b_key] = lot_by_key.get(b_key, Decimal('0.00')) + it.quantity
                if it.expiry_date:
                    lot_expiry[b_key] = it.expiry_date

        stocks_map = cls.lock_stocks_canonical(
            [(memo.warehouse_id, pid) for pid in qty_by_prod.keys()],
            product_map=product_map,
        )

        # Pre-validate negative reversal (inward memo reversal deducts from stock & lots)
        if rev_sign < Decimal('0.00'):
            for pid, q in sorted(qty_by_prod.items()):
                st = stocks_map[(memo.warehouse_id, pid)]
                if st.qty_available < q:
                    raise ValidationError(
                        f"لا يمكن عكس/حذف إذن الإضافة {memo.memo_number} لأن الرصيد المتاح من الصنف "
                        f"'{product_map[pid].name}' ({st.qty_available:,.0f}) أقل من كمية الإذن ({q:,.0f})."
                    )

        locked_lots = {}
        for (pid, batch), q in sorted(lot_by_key.items()):
            st = stocks_map[(memo.warehouse_id, pid)]
            lot = InventoryLot.objects.select_for_update().filter(stock=st, batch_number=batch).first()
            locked_lots[(pid, batch)] = lot
            if rev_sign < Decimal('0.00') and lot is not None and lot.quantity < q:
                raise ValidationError(
                    f"رصيد التشغيلة '{batch}' للصنف '{product_map[pid].name}' ({lot.quantity:,.0f}) "
                    f"أقل من الكمية المطلوب عكسها ({q:,.0f})."
                )

        for pid, q in sorted(qty_by_prod.items()):
            st = stocks_map[(memo.warehouse_id, pid)]
            st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand + (rev_sign * q))
            st.save(update_fields=['qty_on_hand', 'updated_at'])

        for (pid, batch), q in sorted(lot_by_key.items()):
            st = stocks_map[(memo.warehouse_id, pid)]
            lot = locked_lots.get((pid, batch))
            if rev_sign > Decimal('0.00'):
                if lot is None:
                    lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=st,
                        batch_number=batch,
                        defaults={'expiry_date': lot_expiry.get((pid, batch)), 'quantity': Decimal('0.00')},
                    )
                lot.quantity += q
                lot.save(update_fields=['quantity'])
            elif lot is not None:
                lot.quantity = max(Decimal('0.00'), lot.quantity - q)
                lot.save(update_fields=['quantity'])


class ProductTransferService:
    """
    Enterprise service managing the complete lifecycle of inter-warehouse product transfers:
    1. Same main area / central warehouse / manager scope validation
    2. Immediate atomic execution on creation (consistent with InventoryMemo in/out)
    3. Canonical (warehouse_id, product_id) row locking to prevent deadlocks
    4. Net-delta editing (update_transfer) without destructive full-reversal failures
    5. Safe cancellation/reversal (reverse_transfer / cancel_request) validating destination stock
    6. Complete audit trail and timeline history
    """

    @staticmethod
    def _validate_transfer_warehouses_and_access(user, source_warehouse, destination_warehouse):
        if not user or not user.is_authenticated:
            raise ValidationError("يجب تسجيل الدخول لتنفيذ التحويل المخزني.")
        if not destination_warehouse or not source_warehouse:
            raise ValidationError("يرجى تحديد مخزن الاستلام والمخزن المحول منه.")
        if destination_warehouse.pk == source_warehouse.pk:
            raise ValidationError("لا يمكن إجراء تحويل مخزني بين نفس المخزن.")
        if not destination_warehouse.is_active or not source_warehouse.is_active:
            raise ValidationError("أحد المخازن المحددة معطل حالياً في النظام.")

        dest_main = destination_warehouse.main_area
        src_main = source_warehouse.main_area
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        same_main = bool(dest_main and src_main and dest_main.id == src_main.id)
        is_central = bool(source_warehouse.is_main or destination_warehouse.is_main)

        from accounts.permissions import can_user_access_object
        manager_access = bool(
            can_user_access_object(user, source_warehouse, 'view') and
            can_user_access_object(user, destination_warehouse, 'view')
        )
        if not (same_main or is_central or manager_access or is_super):
            dest_name = dest_main.name if dest_main else 'غير محدد'
            src_name = src_main.name if src_main else 'غير محدد'
            raise ValidationError(
                f"غير مصرح بالتحويل المخزني عبر مناطق رئيسية مختلفة ({src_name} -> {dest_name}) دون صلاحية إشرافية أو مخزن رئيسي."
            )

        if not is_super:
            rep = destination_warehouse.assigned_user
            if rep and rep.id != user.id:
                if not is_manager_eligible_for_user(user, rep):
                    raise ValidationError("غير مصرح لك بالتحويل لمخزن يتبع مندوباً آخر خارج نطاق إشرافك.")

        if not can_user_perform_transfer(user, source_warehouse, destination_warehouse):
            raise ValidationError("غير مصرح لك بإجراء تحويل بين هذه المخازن.")

    @staticmethod
    def _resolve_transfer_items(items_data):
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في التحويل المخزني.")
        resolved = []
        product_map = {}
        agg_qty = {}
        for item_entry in items_data:
            product = item_entry['product']
            if isinstance(product, (int, str)):
                try:
                    product = Product.objects.get(id=int(product), is_active=True)
                except (Product.DoesNotExist, ValueError, TypeError):
                    raise ValidationError("أحد الأصناف المحددة غير موجود أو معطل.")
            elif not getattr(product, 'is_active', True):
                raise ValidationError(f"الصنف '{product.name}' معطل ولا يمكن تحويله.")
            qty = parse_positive_integer_quantity(item_entry.get('quantity'), item_label=product.name)
            batch = (item_entry.get('batch_number') or '').strip()
            expiry = item_entry.get('expiry_date') or None
            product_map[product.id] = product
            agg_qty[product.id] = agg_qty.get(product.id, Decimal('0.00')) + qty
            resolved.append({
                'product': product,
                'quantity': qty,
                'batch_number': batch,
                'expiry_date': expiry,
            })
        return resolved, product_map, agg_qty

    @classmethod
    @transaction.atomic
    def create_request(cls, requesting_user, destination_warehouse, source_warehouse, items_data, notes=''):
        """
        Creates and immediately executes an inter-warehouse transfer atomically,
        reusing InventoryMemoService._apply_memo_core with deterministic locking.
        """
        cls._validate_transfer_warehouses_and_access(requesting_user, source_warehouse, destination_warehouse)
        resolved_items, product_map, agg_qty = cls._resolve_transfer_items(items_data)

        # Deterministic lock on warehouses first, then all affected (warehouse_id, product_id) stock rows
        wh_ids = sorted([source_warehouse.pk, destination_warehouse.pk])
        locked_whs = {w.pk: w for w in Warehouse.objects.select_for_update().filter(pk__in=wh_ids).order_by('pk')}
        source_warehouse = locked_whs[source_warehouse.pk]
        destination_warehouse = locked_whs[destination_warehouse.pk]
        if not source_warehouse.is_active or not destination_warehouse.is_active:
            raise ValidationError("أحد المخازن المحددة معطل حالياً في النظام.")

        stock_pairs = []
        for pid in agg_qty.keys():
            stock_pairs.append((source_warehouse.id, pid))
            stock_pairs.append((destination_warehouse.id, pid))
        stocks_map = InventoryMemoService.lock_stocks_canonical(stock_pairs, product_map=product_map)

        # Pre-check aggregated availability in source warehouse
        for pid, total_qty in sorted(agg_qty.items()):
            src_stock = stocks_map[(source_warehouse.id, pid)]
            if src_stock.qty_available < total_qty:
                raise ValidationError(
                    f"الرصيد المتاح من الصنف '{product_map[pid].name}' في المخزن المحول منه ({src_stock.qty_available:,.0f}) "
                    f"غير كافٍ للكمية المطلوبة ({total_qty:,.0f}). (الكميات المحجوزة مستثناة من الرصيد المتاح)"
                )

        now_dt = timezone.now()
        # Generate unique reference_number under warehouse lock
        max_id = ProductTransferRequest.objects.aggregate(Max('id'))['id__max'] or 0
        seq = max_id + 1
        ref_num = f"TR-REQ-{seq:04d}"
        while ProductTransferRequest.objects.filter(reference_number=ref_num).exists():
            seq += 1
            ref_num = f"TR-REQ-{seq:04d}"

        # Snapshot incoming source costs & source lot expiry dates before outward deduction
        outward_entries = []
        inward_entries = []
        for it in resolved_items:
            src_stock = stocks_map[(source_warehouse.id, it['product'].id)]
            src_cost = src_stock.product_cost or Decimal('0.00')
            expiry = it['expiry_date']
            if it['batch_number'] and not expiry:
                src_lot = InventoryLot.objects.filter(stock=src_stock, batch_number=it['batch_number']).first()
                if src_lot and src_lot.expiry_date:
                    expiry = src_lot.expiry_date
            outward_entries.append({
                'product': it['product'],
                'quantity': it['quantity'],
                'batch_number': it['batch_number'],
                'expiry_date': expiry,
            })
            inward_entries.append({
                'product': it['product'],
                'quantity': it['quantity'],
                'unit_cost': src_cost,
                'batch_number': it['batch_number'],
                'expiry_date': expiry,
            })

        memo_out = InventoryMemoService._apply_memo_core(
            warehouse=source_warehouse,
            memo_type='outward',
            statement=f"تحويل مخزني صادر إلى {destination_warehouse.name} بموجب التحويل {ref_num}",
            items_data=outward_entries,
            user=requesting_user,
            notes=f"Inter-warehouse transfer {ref_num}",
            memo_number=f"MEMO-OUT-{ref_num}",
            enforce_profile_batch=False,
            emit_audit=False,
            prelocked_stocks=stocks_map,
        )

        memo_in = InventoryMemoService._apply_memo_core(
            warehouse=destination_warehouse,
            memo_type='inward',
            statement=f"تحويل مخزني وارد من {source_warehouse.name} بموجب التحويل {ref_num}",
            items_data=inward_entries,
            user=requesting_user,
            notes=f"Inter-warehouse transfer {ref_num}",
            memo_number=f"MEMO-IN-{ref_num}",
            enforce_profile_batch=False,
            emit_audit=False,
            prelocked_stocks=stocks_map,
        )

        transfer_request = ProductTransferRequest.objects.create(
            reference_number=ref_num,
            requesting_user=requesting_user,
            destination_warehouse=destination_warehouse,
            source_warehouse=source_warehouse,
            status='transferred',
            approved_by=requesting_user,
            approved_at=now_dt,
            executed_by=requesting_user,
            executed_at=now_dt,
            outward_memo=memo_out,
            inward_memo=memo_in,
            notes=notes
        )

        for it in resolved_items:
            ProductTransferRequestItem.objects.create(
                request=transfer_request,
                product=it['product'],
                requested_quantity=it['quantity'],
                approved_quantity=it['quantity'],
                transferred_quantity=it['quantity'],
                batch_number=it['batch_number'],
                expiry_date=it['expiry_date']
            )

        AuditLogService.log(
            user=requesting_user,
            module='inventory',
            action='TRANSFER_REQUEST_EXECUTED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={
                'source_warehouse': source_warehouse.name,
                'destination_warehouse': destination_warehouse.name,
                'items_count': len(resolved_items),
                'outward_memo': memo_out.memo_number,
                'inward_memo': memo_in.memo_number,
            }
        )

        return transfer_request

    @classmethod
    @transaction.atomic
    def update_transfer(cls, transfer_request, user, source_warehouse, destination_warehouse, items_data, notes=''):
        """
        Net-delta editing for a transferred (or pending/approved) inter-warehouse transfer.
        Reconciles only net differences per (warehouse_id, product_id) without failing when
        unrelated destination stock was subsequently consumed.
        """
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        if transfer_request.status in ('cancelled', 'rejected'):
            raise ValidationError("لا يمكن تعديل تحويل مخزني ملغى أو مرفوض.")

        cls._validate_transfer_warehouses_and_access(user, source_warehouse, destination_warehouse)
        resolved_items, product_map, new_agg = cls._resolve_transfer_items(items_data)

        old_src_id = transfer_request.source_warehouse_id
        old_dest_id = transfer_request.destination_warehouse_id
        new_src_id = source_warehouse.pk
        new_dest_id = destination_warehouse.pk
        was_transferred = (transfer_request.status == 'transferred')

        old_items = list(transfer_request.items.select_related('product'))
        old_agg = {}
        old_lot_qty = {}  # (prod_id, batch) -> qty
        for oi in old_items:
            product_map.setdefault(oi.product_id, oi.product)
            q = oi.transferred_quantity if was_transferred else oi.requested_quantity
            old_agg[oi.product_id] = old_agg.get(oi.product_id, Decimal('0.00')) + (q or Decimal('0.00'))
            if oi.batch_number:
                key = (oi.product_id, oi.batch_number.strip())
                old_lot_qty[key] = old_lot_qty.get(key, Decimal('0.00')) + (q or Decimal('0.00'))

        new_lot_qty = {}
        for it in resolved_items:
            if it['batch_number']:
                key = (it['product'].id, it['batch_number'])
                new_lot_qty[key] = new_lot_qty.get(key, Decimal('0.00')) + it['quantity']

        # Lock all affected warehouses and (warehouse_id, product_id) stock rows in canonical order
        wh_ids = sorted({old_src_id, old_dest_id, new_src_id, new_dest_id})
        locked_whs = {w.pk: w for w in Warehouse.objects.select_for_update().filter(pk__in=wh_ids).order_by('pk')}
        source_warehouse = locked_whs[new_src_id]
        destination_warehouse = locked_whs[new_dest_id]

        # Build net stock deltas per (warehouse_id, product_id):
        # Reversing old movement: +old_qty on old_src, -old_qty on old_dest
        # Applying new movement: -new_qty on new_src, +new_qty on new_dest
        net_deltas = {}
        if was_transferred:
            for pid, q in old_agg.items():
                net_deltas[(old_src_id, pid)] = net_deltas.get((old_src_id, pid), Decimal('0.00')) + q
                net_deltas[(old_dest_id, pid)] = net_deltas.get((old_dest_id, pid), Decimal('0.00')) - q
            for pid, q in new_agg.items():
                net_deltas[(new_src_id, pid)] = net_deltas.get((new_src_id, pid), Decimal('0.00')) - q
                net_deltas[(new_dest_id, pid)] = net_deltas.get((new_dest_id, pid), Decimal('0.00')) + q
        else:
            # Non-transferred legacy request: just check source availability for new_agg
            for pid, q in new_agg.items():
                net_deltas[(new_src_id, pid)] = -q

        all_pairs = set(net_deltas.keys())
        for pid in new_agg.keys():
            all_pairs.add((new_src_id, pid))
            all_pairs.add((new_dest_id, pid))
        stocks_map = InventoryMemoService.lock_stocks_canonical(all_pairs, product_map=product_map)

        # Validate every negative net delta against qty_available BEFORE mutating
        for (wh_id, pid), delta in sorted(net_deltas.items()):
            if delta < Decimal('0.00'):
                needed = abs(delta)
                st = stocks_map[(wh_id, pid)]
                if st.qty_available < needed:
                    wh_name = locked_whs[wh_id].name
                    prod_name = product_map[pid].name
                    raise ValidationError(
                        f"الرصيد المتاح من الصنف '{prod_name}' في المخزن '{wh_name}' ({st.qty_available:,.0f}) "
                        f"غير كافٍ لتطبيق التعديل (المطلوب خصمه: {needed:,.0f})."
                    )

        # Build structured change summary for timeline & audit
        changes = []
        if old_src_id != new_src_id:
            changes.append({'field': 'المخزن المصدر', 'old': locked_whs[old_src_id].name, 'new': source_warehouse.name})
        if old_dest_id != new_dest_id:
            changes.append({'field': 'مخزن الاستلام', 'old': locked_whs[old_dest_id].name, 'new': destination_warehouse.name})
        if (transfer_request.notes or '') != (notes or ''):
            changes.append({'field': 'الملاحظات', 'old': transfer_request.notes or '—', 'new': notes or '—'})
        all_pids = sorted(set(old_agg.keys()) | set(new_agg.keys()))
        for pid in all_pids:
            oq = old_agg.get(pid, Decimal('0.00'))
            nq = new_agg.get(pid, Decimal('0.00'))
            if oq != nq:
                changes.append({
                    'field': f"صنف: {product_map[pid].name}",
                    'old': f"{oq:,.0f}",
                    'new': f"{nq:,.0f}",
                })

        if was_transferred:
            # Apply net stock deltas (positive deltas recalculate WAC only on destination increases)
            for (wh_id, pid), delta in sorted(net_deltas.items()):
                if delta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                if delta > Decimal('0.00'):
                    if wh_id == new_dest_id:
                        src_cost = stocks_map[(new_src_id, pid)].product_cost or Decimal('0.00')
                        old_q = st.qty_on_hand
                        new_q = old_q + delta
                        if new_q > Decimal('0.00') and src_cost > Decimal('0.00'):
                            old_c = st.product_cost or Decimal('0.00')
                            st.product_cost = ((old_q * old_c) + (delta * src_cost)) / new_q
                        st.qty_on_hand = new_q
                        st.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])
                    else:
                        st.qty_on_hand = st.qty_on_hand + delta
                        st.save(update_fields=['qty_on_hand', 'updated_at'])
                else:
                    st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand + delta)
                    st.save(update_fields=['qty_on_hand', 'updated_at'])

            # Apply net lot deltas per (warehouse_id, product_id, batch)
            lot_deltas = {}
            for (pid, batch), q in old_lot_qty.items():
                lot_deltas[(old_src_id, pid, batch)] = lot_deltas.get((old_src_id, pid, batch), Decimal('0.00')) + q
                lot_deltas[(old_dest_id, pid, batch)] = lot_deltas.get((old_dest_id, pid, batch), Decimal('0.00')) - q
            for (pid, batch), q in new_lot_qty.items():
                lot_deltas[(new_src_id, pid, batch)] = lot_deltas.get((new_src_id, pid, batch), Decimal('0.00')) - q
                lot_deltas[(new_dest_id, pid, batch)] = lot_deltas.get((new_dest_id, pid, batch), Decimal('0.00')) + q

            for (wh_id, pid, batch), ldelta in sorted(lot_deltas.items()):
                if ldelta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                if ldelta < Decimal('0.00'):
                    lot = InventoryLot.objects.select_for_update().filter(stock=st, batch_number=batch).first()
                    if lot:
                        if lot.quantity < abs(ldelta):
                            raise ValidationError(
                                f"رصيد التشغيلة '{batch}' للصنف '{product_map[pid].name}' غير كافٍ لتطبيق التعديل."
                            )
                        lot.quantity = lot.quantity + ldelta
                        lot.save(update_fields=['quantity'])
                else:
                    lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=st, batch_number=batch, defaults={'quantity': Decimal('0.00')}
                    )
                    lot.quantity = lot.quantity + ldelta
                    lot.save(update_fields=['quantity'])

            # Sync linked outward_memo & inward_memo headers and items
            if transfer_request.outward_memo:
                m_out = transfer_request.outward_memo
                m_out.warehouse = source_warehouse
                m_out.statement = f"تحويل مخزني صادر إلى {destination_warehouse.name} بموجب التحويل {transfer_request.reference_number}"
                m_out.save(update_fields=['warehouse', 'statement'])
                m_out.items.all().delete()
                for it in resolved_items:
                    InventoryMemoItem.objects.create(
                        memo=m_out,
                        product=it['product'],
                        quantity=it['quantity'],
                        unit_cost=stocks_map[(new_src_id, it['product'].id)].product_cost or Decimal('0.00'),
                        batch_number=it['batch_number'],
                        expiry_date=it['expiry_date'],
                    )
            if transfer_request.inward_memo:
                m_in = transfer_request.inward_memo
                m_in.warehouse = destination_warehouse
                m_in.statement = f"تحويل مخزني وارد من {source_warehouse.name} بموجب التحويل {transfer_request.reference_number}"
                m_in.save(update_fields=['warehouse', 'statement'])
                m_in.items.all().delete()
                for it in resolved_items:
                    InventoryMemoItem.objects.create(
                        memo=m_in,
                        product=it['product'],
                        quantity=it['quantity'],
                        unit_cost=stocks_map[(new_src_id, it['product'].id)].product_cost or Decimal('0.00'),
                        batch_number=it['batch_number'],
                        expiry_date=it['expiry_date'],
                    )

        # Update transfer header and items
        transfer_request.source_warehouse = source_warehouse
        transfer_request.destination_warehouse = destination_warehouse
        transfer_request.notes = notes
        transfer_request.save(update_fields=['source_warehouse', 'destination_warehouse', 'notes', 'updated_at'])

        transfer_request.items.all().delete()
        for it in resolved_items:
            ProductTransferRequestItem.objects.create(
                request=transfer_request,
                product=it['product'],
                requested_quantity=it['quantity'],
                approved_quantity=it['quantity'] if transfer_request.status in ('approved', 'transferred') else None,
                transferred_quantity=it['quantity'] if was_transferred else Decimal('0.00'),
                batch_number=it['batch_number'],
                expiry_date=it['expiry_date'],
            )

        AuditLogService.log(
            user=user,
            module='inventory',
            action='TRANSFER_REQUEST_UPDATED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={
                'source_warehouse': source_warehouse.name,
                'destination_warehouse': destination_warehouse.name,
                'items_count': len(resolved_items),
                'changes': changes,
            }
        )

        return transfer_request

    @classmethod
    @transaction.atomic
    def approve_request(cls, transfer_request, user, approved_quantities=None, notes=''):
        """Legacy compatibility for any pre-existing pending transfer requests."""
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        can_approve = is_super or has_perm_or_admin(user, 'inventory:transfers/approve')

        if not can_approve:
            raise ValidationError("صلاحية اعتماد طلبات التحويل المخزني مقصورة على المستخدمين ذوي صلاحية الاعتماد.")

        if transfer_request.status != 'pending':
            raise ValidationError(f"لا يمكن اعتماد الطلب في حالته الحالية: {transfer_request.get_status_display()}.")

        items_list = list(transfer_request.items.select_related('product'))
        qty_by_prod = {}
        item_appr_map = {}
        for item in items_list:
            if approved_quantities and item.id in approved_quantities:
                qty_appr = parse_positive_integer_quantity(
                    approved_quantities[item.id],
                    item_label=item.product.name
                )
            else:
                qty_appr = parse_positive_integer_quantity(
                    item.requested_quantity,
                    item_label=item.product.name
                )
            if qty_appr > item.requested_quantity:
                raise ValidationError(f"الكمية المعتمدة للصنف '{item.product.name}' ({qty_appr}) لا يمكن أن تتجاوز الكمية المطلوبة ({item.requested_quantity}).")
            qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + qty_appr
            item_appr_map[item.id] = qty_appr

        for prod_id, total_appr in sorted(qty_by_prod.items()):
            stock = InventoryStock.objects.select_for_update().filter(
                warehouse=transfer_request.source_warehouse,
                product_id=prod_id
            ).first()
            qty_avail = stock.qty_available if stock else Decimal('0.00')
            if qty_avail < total_appr:
                prod_name = next((i.product.name for i in items_list if i.product_id == prod_id), str(prod_id))
                raise ValidationError(
                    f"الرصيد المتاح حالياً من الصنف '{prod_name}' في المخزن المحول منه ({qty_avail}) "
                    f"غير كافٍ لاعتماد كمية {total_appr}."
                )

        for item in items_list:
            item.approved_quantity = item_appr_map[item.id]
            item.save(update_fields=['approved_quantity'])

        transfer_request.status = 'approved'
        transfer_request.approved_by = user
        transfer_request.approved_at = timezone.now()
        transfer_request.approval_notes = notes
        transfer_request.save(update_fields=['status', 'approved_by', 'approved_at', 'approval_notes', 'updated_at'])

        AuditLogService.log(
            user=user,
            module='inventory',
            action='TRANSFER_REQUEST_APPROVED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={'notes': notes}
        )

        return transfer_request

    @classmethod
    @transaction.atomic
    def reject_request(cls, transfer_request, user, reason=''):
        """Legacy compatibility for any pre-existing pending/approved transfer requests."""
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        can_reject = is_super or has_perm_or_admin(user, 'inventory:transfers/approve')

        if not can_reject:
            raise ValidationError("صلاحية رفض طلبات التحويل المخزني مقصورة على المستخدمين ذوي صلاحية الاعتماد.")

        if transfer_request.status not in ['pending', 'approved']:
            raise ValidationError(f"لا يمكن رفض الطلب في حالته الحالية: {transfer_request.get_status_display()}.")

        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError("يرجى توضيح سبب رفض طلب التحويل المخزني.")

        transfer_request.status = 'rejected'
        transfer_request.approved_by = user
        transfer_request.approved_at = timezone.now()
        transfer_request.approval_notes = clean_reason
        transfer_request.save(update_fields=['status', 'approved_by', 'approved_at', 'approval_notes', 'updated_at'])

        AuditLogService.log(
            user=user,
            module='inventory',
            action='TRANSFER_REQUEST_REJECTED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={'reason': clean_reason}
        )

        return transfer_request

    @classmethod
    @transaction.atomic
    def cancel_request(cls, transfer_request, user, reason=''):
        """
        Cancels a pending/approved transfer OR safely reverses an already-transferred movement
        (validating destination warehouse available stock & lots before reversing).
        """
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        is_requester = (transfer_request.requesting_user_id == user.id)
        has_cancel_perm = has_perm_or_admin(user, 'inventory:transfers/cancel')

        if not (is_super or has_cancel_perm or (is_requester and transfer_request.status in ('pending', 'approved'))):
            raise ValidationError("عذراً، لا تملك صلاحية إلغاء أو عكس هذا التحويل المخزني.")

        if transfer_request.status == 'cancelled':
            raise ValidationError("تم إلغاء وعكس هذا التحويل المخزني مسبقاً بالفعل.")
        if transfer_request.status == 'rejected':
            raise ValidationError("لا يمكن إلغاء طلب تحويل مرفوض.")

        clean_reason = (reason or '').strip()
        was_transferred = (transfer_request.status == 'transferred')

        if was_transferred:
            if not clean_reason:
                raise ValidationError("يرجى توضيح سبب إلغاء وعكس التحويل المخزني.")

            items = list(transfer_request.items.select_related('product'))
            product_map = {it.product_id: it.product for it in items}
            agg_qty = {}
            for it in items:
                q = it.transferred_quantity or it.approved_quantity or it.requested_quantity
                if q > Decimal('0.00'):
                    agg_qty[it.product_id] = agg_qty.get(it.product_id, Decimal('0.00')) + q

            stock_pairs = []
            for pid in agg_qty.keys():
                stock_pairs.append((transfer_request.source_warehouse_id, pid))
                stock_pairs.append((transfer_request.destination_warehouse_id, pid))
            stocks_map = InventoryMemoService.lock_stocks_canonical(stock_pairs, product_map=product_map)

            # Validate destination warehouse still has sufficient available stock to reverse
            for pid, qty_to_reverse in sorted(agg_qty.items()):
                dest_stock = stocks_map[(transfer_request.destination_warehouse_id, pid)]
                if dest_stock.qty_available < qty_to_reverse:
                    raise ValidationError(
                        f"لا يمكن إلغاء وعكس التحويل لأن الرصيد المتاح من الصنف '{product_map[pid].name}' "
                        f"في مخزن الاستلام '{transfer_request.destination_warehouse.name}' ({dest_stock.qty_available:,.0f}) "
                        f"أقل من الكمية المحولة ({qty_to_reverse:,.0f}) بسبب استهلاك أو صرف جزء منها."
                    )

            # Validate destination lots before mutating
            for it in items:
                q = it.transferred_quantity or it.approved_quantity or it.requested_quantity
                if q > Decimal('0.00') and it.batch_number:
                    dest_stock = stocks_map[(transfer_request.destination_warehouse_id, it.product_id)]
                    dest_lot = InventoryLot.objects.select_for_update().filter(
                        stock=dest_stock, batch_number=it.batch_number
                    ).first()
                    if dest_lot and dest_lot.quantity < q:
                        raise ValidationError(
                            f"لا يمكن عكس التحويل لأن رصيد التشغيلة '{it.batch_number}' للصنف '{it.product.name}' "
                            f"في مخزن الاستلام ({dest_lot.quantity:,.0f}) أقل من الكمية المحولة ({q:,.0f})."
                        )

            # Apply atomic stock & lot reversal (preserves historical WAC without distorting later txns)
            for pid, qty_to_reverse in sorted(agg_qty.items()):
                dest_stock = stocks_map[(transfer_request.destination_warehouse_id, pid)]
                src_stock = stocks_map[(transfer_request.source_warehouse_id, pid)]
                dest_stock.qty_on_hand = max(Decimal('0.00'), dest_stock.qty_on_hand - qty_to_reverse)
                dest_stock.save(update_fields=['qty_on_hand', 'updated_at'])
                src_stock.qty_on_hand = src_stock.qty_on_hand + qty_to_reverse
                src_stock.save(update_fields=['qty_on_hand', 'updated_at'])

            for it in items:
                q = it.transferred_quantity or it.approved_quantity or it.requested_quantity
                if q > Decimal('0.00') and it.batch_number:
                    dest_stock = stocks_map[(transfer_request.destination_warehouse_id, it.product_id)]
                    src_stock = stocks_map[(transfer_request.source_warehouse_id, it.product_id)]
                    dest_lot = InventoryLot.objects.select_for_update().filter(
                        stock=dest_stock, batch_number=it.batch_number
                    ).first()
                    if dest_lot:
                        dest_lot.quantity = max(Decimal('0.00'), dest_lot.quantity - q)
                        dest_lot.save(update_fields=['quantity'])
                    src_lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=src_stock,
                        batch_number=it.batch_number,
                        defaults={'expiry_date': it.expiry_date, 'quantity': Decimal('0.00')}
                    )
                    src_lot.quantity += q
                    src_lot.save(update_fields=['quantity'])

            # Mark linked memos as cancelled (preserving immutable audit trace & accurate reversal timestamp)
            now_rev_dt = timezone.now()
            if transfer_request.outward_memo:
                transfer_request.outward_memo.status = 'cancelled'
                transfer_request.outward_memo.reversed_at = now_rev_dt
                transfer_request.outward_memo.reversed_by = user
                transfer_request.outward_memo.reversal_reason = clean_reason
                transfer_request.outward_memo.notes = f"{transfer_request.outward_memo.notes}\n[تم عكس التحويل: {clean_reason}]".strip()
                transfer_request.outward_memo.save(update_fields=['status', 'reversed_at', 'reversed_by', 'reversal_reason', 'notes', 'updated_at'])
            if transfer_request.inward_memo:
                transfer_request.inward_memo.status = 'cancelled'
                transfer_request.inward_memo.reversed_at = now_rev_dt
                transfer_request.inward_memo.reversed_by = user
                transfer_request.inward_memo.reversal_reason = clean_reason
                transfer_request.inward_memo.notes = f"{transfer_request.inward_memo.notes}\n[تم عكس التحويل: {clean_reason}]".strip()
                transfer_request.inward_memo.save(update_fields=['status', 'reversed_at', 'reversed_by', 'reversal_reason', 'notes', 'updated_at'])

        transfer_request.status = 'cancelled'
        if clean_reason:
            transfer_request.notes = f"{transfer_request.notes}\n[سبب الإلغاء/العكس: {clean_reason}]".strip()
        transfer_request.save(update_fields=['status', 'notes', 'updated_at'])

        AuditLogService.log(
            user=user,
            module='inventory',
            action='TRANSFER_REQUEST_CANCELLED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={
                'reason': clean_reason,
                'was_transferred': was_transferred,
                'source_warehouse': transfer_request.source_warehouse.name,
                'destination_warehouse': transfer_request.destination_warehouse.name,
            }
        )

        return transfer_request

    @classmethod
    def reverse_transfer(cls, transfer_request, user, reason=''):
        """Alias for cancelling/reversing a transferred inter-warehouse movement."""
        return cls.cancel_request(transfer_request, user, reason=reason)

    @classmethod
    @transaction.atomic
    def execute_transfer(cls, transfer_request, user):
        """Legacy compatibility for any pre-existing approved transfer requests."""
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        can_execute = (
            is_super
            or has_perm_or_admin(user, ['inventory:transfers/execute', 'inventory:transfers/approve', 'inventory:transfers/create'])
        )

        if not can_execute:
            raise ValidationError("صلاحية تنفيذ التحويل المخزني غير متوفرة لحسابك.")

        if transfer_request.status == 'transferred':
            raise ValidationError("تم تنفيذ هذا التحويل مسبقاً بالفعل. لا يمكن تكرار تنفيذ التحويل.")

        if transfer_request.status != 'approved':
            raise ValidationError(f"يجب اعتماد طلب التحويل أولاً قبل التنفيذ. الحالة الحالية: {transfer_request.get_status_display()}.")

        items = list(transfer_request.items.select_related('product'))
        if not items:
            raise ValidationError("طلب التحويل لا يحتوي على أي بنود.")

        product_map = {it.product_id: it.product for it in items}
        stock_pairs = []
        for it in items:
            stock_pairs.append((transfer_request.source_warehouse_id, it.product_id))
            stock_pairs.append((transfer_request.destination_warehouse_id, it.product_id))
        stocks_map = InventoryMemoService.lock_stocks_canonical(stock_pairs, product_map=product_map)

        outward_entries = []
        inward_entries = []
        for it in items:
            qty_to_move = it.approved_quantity or it.requested_quantity
            if qty_to_move <= Decimal('0.00'):
                continue
            src_stock = stocks_map[(transfer_request.source_warehouse_id, it.product_id)]
            src_cost = src_stock.product_cost or Decimal('0.00')
            outward_entries.append({
                'product': it.product,
                'quantity': qty_to_move,
                'batch_number': it.batch_number or '',
                'expiry_date': it.expiry_date,
            })
            inward_entries.append({
                'product': it.product,
                'quantity': qty_to_move,
                'unit_cost': src_cost,
                'batch_number': it.batch_number or '',
                'expiry_date': it.expiry_date,
            })

        now = timezone.now()
        memo_out = InventoryMemoService._apply_memo_core(
            warehouse=transfer_request.source_warehouse,
            memo_type='outward',
            statement=f"تحويل مخزني صادر إلى {transfer_request.destination_warehouse.name} بموجب الطلب {transfer_request.reference_number}",
            items_data=outward_entries,
            user=user,
            notes=f"Inter-warehouse transfer {transfer_request.reference_number}",
            memo_number=f"MEMO-OUT-{transfer_request.reference_number}",
            enforce_profile_batch=False,
            emit_audit=False,
            prelocked_stocks=stocks_map,
        )
        memo_in = InventoryMemoService._apply_memo_core(
            warehouse=transfer_request.destination_warehouse,
            memo_type='inward',
            statement=f"تحويل مخزني وارد من {transfer_request.source_warehouse.name} بموجب الطلب {transfer_request.reference_number}",
            items_data=inward_entries,
            user=user,
            notes=f"Inter-warehouse transfer {transfer_request.reference_number}",
            memo_number=f"MEMO-IN-{transfer_request.reference_number}",
            enforce_profile_batch=False,
            emit_audit=False,
            prelocked_stocks=stocks_map,
        )

        for it in items:
            qty_to_move = it.approved_quantity or it.requested_quantity
            if qty_to_move > Decimal('0.00'):
                it.transferred_quantity = qty_to_move
                it.save(update_fields=['transferred_quantity'])

        transfer_request.outward_memo = memo_out
        transfer_request.inward_memo = memo_in
        transfer_request.executed_by = user
        transfer_request.executed_at = now
        transfer_request.status = 'transferred'
        transfer_request.save(update_fields=[
            'outward_memo', 'inward_memo', 'executed_by', 'executed_at', 'status', 'updated_at'
        ])

        AuditLogService.log(
            user=user,
            module='inventory',
            action='TRANSFER_REQUEST_EXECUTED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={
                'source_warehouse': transfer_request.source_warehouse.name,
                'destination_warehouse': transfer_request.destination_warehouse.name,
                'items_count': len(items)
            }
        )

        return transfer_request


def build_transfer_timeline(transfer_request):
    """Builds a unified chronological Arabic timeline for a ProductTransferRequest."""
    from accounts.models import SecurityAuditLog
    events = []
    logs = SecurityAuditLog.objects.filter(
        record_id=str(transfer_request.id),
        action_type__in=[
            'TRANSFER_REQUEST_CREATED',
            'TRANSFER_REQUEST_APPROVED',
            'TRANSFER_REQUEST_REJECTED',
            'TRANSFER_REQUEST_EXECUTED',
            'TRANSFER_REQUEST_UPDATED',
            'TRANSFER_REQUEST_CANCELLED',
        ]
    ).select_related('actor').order_by('created_at')

    meta_map = {
        'TRANSFER_REQUEST_CREATED': ('إنشاء طلب التحويل', 'add_circle', 'slate'),
        'TRANSFER_REQUEST_APPROVED': ('اعتماد طلب التحويل', 'verified', 'blue'),
        'TRANSFER_REQUEST_REJECTED': ('رفض طلب التحويل', 'cancel', 'rose'),
        'TRANSFER_REQUEST_EXECUTED': ('تنفيذ التحويل المخزني', 'local_shipping', 'emerald'),
        'TRANSFER_REQUEST_UPDATED': ('تعديل التحويل المخزني', 'edit', 'amber'),
        'TRANSFER_REQUEST_CANCELLED': ('إلغاء وعكس التحويل المخزني', 'undo', 'rose'),
    }
    for log in logs:
        title, icon, color = meta_map.get(log.action_type, (log.action_type, 'history', 'slate'))
        details_dict = log.new_values if isinstance(log.new_values, dict) else {}
        reason_txt = details_dict.get('reason') or log.reason or log.description or ''
        changes = details_dict.get('changes') or []
        events.append({
            'timestamp': log.created_at,
            'title': title,
            'actor': log.actor,
            'icon': icon,
            'color': color,
            'details': reason_txt,
            'changes': changes,
        })

    if not events:
        events.append({
            'timestamp': transfer_request.created_at,
            'title': 'تنفيذ التحويل المخزني' if transfer_request.status == 'transferred' else 'إنشاء طلب التحويل',
            'actor': transfer_request.requesting_user,
            'icon': 'local_shipping' if transfer_request.status == 'transferred' else 'add_circle',
            'color': 'emerald' if transfer_request.status == 'transferred' else 'slate',
            'details': f"{transfer_request.source_warehouse.name} ← {transfer_request.destination_warehouse.name}",
            'changes': [],
        })
    return events


class WarehouseService:
    """
    Service layer for Warehouse CRUD operations with atomic data integrity,
    spatial coordinate handling, foreign key protection, and security audit logging.
    """

    @classmethod
    @transaction.atomic
    def create_warehouse(cls, data: dict, user, request=None):
        from master_data.models import Area
        from accounts.models import User

        name = data.get('name', '').strip()
        code = data.get('code', '').strip()
        address = data.get('address', '').strip()
        is_main = data.get('is_main') in [True, 'on', 'true', 'True', '1', 1]
        is_rep_warehouse = data.get('is_rep_warehouse') in [True, 'on', 'true', 'True', '1', 1]
        is_active = data.get('is_active') in [True, 'on', 'true', 'True', '1', 1] if 'is_active' in data else True

        if not name or not code:
            raise ValidationError("اسم المخزن وكود المخزن حقول إلزامية.")

        if Warehouse.objects.filter(Q(name__iexact=name) | Q(code__iexact=code)).exists():
            raise ValidationError(f"يوجد مخزن مسجل مسبقاً بنفس الاسم أو الكود ({name} / {code}).")

        area = None
        area_id = data.get('area')
        if area_id:
            area = Area.objects.filter(id=area_id).first()

        assigned_user = None
        assigned_user_id = data.get('assigned_user')
        if assigned_user_id:
            assigned_user = User.objects.filter(id=assigned_user_id, is_active=True).first()

        manager = None
        manager_id = data.get('manager')
        if manager_id:
            manager = User.objects.filter(id=manager_id, is_active=True).first()

        lat = None
        lng = None
        lat_raw = str(data.get('latitude', '') or '').strip().replace(',', '.')
        lng_raw = str(data.get('longitude', '') or '').strip().replace(',', '.')
        if lat_raw and lng_raw:
            try:
                lat = Decimal(lat_raw)
                lng = Decimal(lng_raw)
            except Exception:
                pass

        wh = Warehouse.objects.create(
            name=name,
            code=code,
            address=address,
            is_main=is_main,
            is_rep_warehouse=is_rep_warehouse,
            is_active=is_active,
            area=area,
            assigned_user=assigned_user,
            manager=manager,
            latitude=lat,
            longitude=lng
        )

        AuditLogService.log(
            action_type='WAREHOUSE_CREATED',
            module='inventory',
            actor=user,
            record_id=wh.id,
            record_name=wh.name,
            description=f"إنشاء مخزن جديد: {wh.name} ({wh.code})",
            new_values={
                'name': wh.name,
                'code': wh.code,
                'is_main': wh.is_main,
                'is_rep_warehouse': wh.is_rep_warehouse,
                'is_active': wh.is_active,
                'area': wh.area.name if wh.area else None,
                'assigned_user': wh.assigned_user.username if wh.assigned_user else None,
            },
            request=request
        )
        return wh

    @classmethod
    @transaction.atomic
    def update_warehouse(cls, warehouse: Warehouse, data: dict, user, request=None):
        from master_data.models import Area
        from accounts.models import User

        name = data.get('name', '').strip()
        code = data.get('code', '').strip()
        address = data.get('address', '').strip()
        is_main = data.get('is_main') in [True, 'on', 'true', 'True', '1', 1]
        is_rep_warehouse = data.get('is_rep_warehouse') in [True, 'on', 'true', 'True', '1', 1]
        is_active = data.get('is_active') in [True, 'on', 'true', 'True', '1', 1] if 'is_active' in data else True

        if not name or not code:
            raise ValidationError("اسم المخزن وكود المخزن حقول إلزامية.")

        if Warehouse.objects.filter(Q(name__iexact=name) | Q(code__iexact=code)).exclude(id=warehouse.id).exists():
            raise ValidationError(f"يوجد مخزن مسجل مسبقاً بنفس الاسم أو الكود ({name} / {code}).")

        area = None
        area_id = data.get('area')
        if area_id:
            area = Area.objects.filter(id=area_id).first()

        assigned_user = None
        assigned_user_id = data.get('assigned_user')
        if assigned_user_id:
            assigned_user = User.objects.filter(id=assigned_user_id, is_active=True).first()

        manager = None
        manager_id = data.get('manager')
        if manager_id:
            manager = User.objects.filter(id=manager_id, is_active=True).first()

        lat = None
        lng = None
        lat_raw = str(data.get('latitude', '') or '').strip().replace(',', '.')
        lng_raw = str(data.get('longitude', '') or '').strip().replace(',', '.')
        if lat_raw and lng_raw:
            try:
                lat = Decimal(lat_raw)
                lng = Decimal(lng_raw)
            except Exception:
                pass

        prev_values = {
            'name': warehouse.name,
            'code': warehouse.code,
            'is_main': warehouse.is_main,
            'is_rep_warehouse': warehouse.is_rep_warehouse,
            'is_active': warehouse.is_active,
            'area': warehouse.area.name if warehouse.area else None,
            'assigned_user': warehouse.assigned_user.username if warehouse.assigned_user else None,
        }

        warehouse.name = name
        warehouse.code = code
        warehouse.address = address
        warehouse.is_main = is_main
        warehouse.is_rep_warehouse = is_rep_warehouse
        warehouse.is_active = is_active
        warehouse.area = area
        warehouse.assigned_user = assigned_user
        warehouse.manager = manager
        warehouse.latitude = lat
        warehouse.longitude = lng
        warehouse.save()

        new_values = {
            'name': warehouse.name,
            'code': warehouse.code,
            'is_main': warehouse.is_main,
            'is_rep_warehouse': warehouse.is_rep_warehouse,
            'is_active': warehouse.is_active,
            'area': warehouse.area.name if warehouse.area else None,
            'assigned_user': warehouse.assigned_user.username if warehouse.assigned_user else None,
        }

        AuditLogService.log(
            action_type='WAREHOUSE_UPDATED',
            module='inventory',
            actor=user,
            record_id=warehouse.id,
            record_name=warehouse.name,
            description=f"تحديث بيانات المخزن: {warehouse.name} ({warehouse.code})",
            previous_values=prev_values,
            new_values=new_values,
            request=request
        )
        return warehouse

    @classmethod
    @transaction.atomic
    def delete_warehouse(cls, warehouse: Warehouse, user, request=None):
        # 1. Check stock with quantity > 0 or reserved > 0
        if InventoryStock.objects.filter(warehouse=warehouse, qty_on_hand__gt=0).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود أرصدة مخزنية حالية به. يرجى تصفية أو نقل المخزون أولاً.")
        if InventoryStock.objects.filter(warehouse=warehouse, qty_reserved__gt=0).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود كميات محجوزة حالية به. يرجى تحرير الحجوزات أولاً.")

        # 2. Check inventory memos and return orders
        if InventoryMemo.objects.filter(warehouse=warehouse).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود أذونات مخزنية مسجلة عليه.")
        from sales.models import SalesReturnOrder
        from purchases.models import PurchaseReturnOrder
        if SalesReturnOrder.objects.filter(target_warehouse=warehouse).exists() or PurchaseReturnOrder.objects.filter(warehouse=warehouse).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود أوامر مرتجعات مرتبطة به.")

        # 3. Check transfer requests
        if ProductTransferRequest.objects.filter(Q(source_warehouse=warehouse) | Q(destination_warehouse=warehouse)).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود طلبات تحويل مرتبطة به.")

        # 4. Check sales orders or purchase orders
        from sales.models import SalesOrder
        from purchases.models import PurchaseOrder
        if SalesOrder.objects.filter(source_warehouse=warehouse).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود أوامر بيع مسجلة عليه.")
        if PurchaseOrder.objects.filter(target_warehouse=warehouse).exists():
            raise ValidationError("لا يمكن حذف المخزن لوجود أوامر شراء مسجلة عليه.")

        wh_id = warehouse.id
        wh_name = warehouse.name
        wh_code = warehouse.code

        warehouse.delete()

        AuditLogService.log(
            action_type='WAREHOUSE_DELETED',
            module='inventory',
            actor=user,
            record_id=wh_id,
            record_name=wh_name,
            description=f"حذف المخزن: {wh_name} ({wh_code})",
            request=request
        )
        return True


class InventoryStockQueryService:
    """
    Single source of truth for querying and summarizing warehouse stock balances,
    supporting both live stock and historical end-of-day snapshots (`as_of_date`)
    in `Africa/Cairo` timezone. Used identically by `/inventory/` and `/inventory/export/`.
    """

    STOCK_STATUS_LABELS = {
        'low_stock': 'مخزون منخفض (≤ 5)',
        'out_of_stock': 'نفد المخزون',
        'in_stock': 'متوفر بالمخزن',
    }

    @staticmethod
    def parse_as_of_date(raw_value):
        """
        Parse `as_of_date` query param (YYYY-MM-DD).
        Returns `(parsed_date, invalid_flag)`.
        """
        cleaned = (raw_value or '').strip()
        if not cleaned:
            return None, False
        try:
            return date.fromisoformat(cleaned), False
        except (ValueError, TypeError):
            return None, True

    @staticmethod
    def hydrate_live_display_fields(stocks):
        """Attach uniform `display_*` attributes onto live `InventoryStock` objects."""
        for stock in stocks:
            stock.current_qty_on_hand = stock.qty_on_hand
            stock.display_qty_on_hand = stock.qty_on_hand
            stock.display_qty_reserved = stock.qty_reserved
            stock.display_qty_available = stock.qty_available
            stock.display_total_cost = stock.total_cost
            stock.is_historical_snapshot = False
        return stocks

    @classmethod
    def build_stock_snapshot(cls, params, user, compute_stats=True):
        """
        Resolve scoped `InventoryStock` records, active filter chips, and full-set KPI stats
        for live mode or historical end-of-day mode (`as_of_date < today`).

        Historical end-of-day backward-roll formula (1 bounded SQL aggregation query on
        `InventoryMemoItem` scoped to visible warehouses/products):
            cutoff_dt = aware start of (as_of_date + 1 day) in Africa/Cairo
            hist_qty = max(
                0,
                current_qty_on_hand
                - applied_inward_after_cutoff
                + applied_outward_after_cutoff
                + reversed_inward_active_on_day
                - reversed_outward_active_on_day
            )
        Preserves opening balances that were seeded without an InventoryMemo and accurately
        accounts for memos reversed/cancelled after `as_of_date`.
        """
        from accounts.permissions import get_scoped_queryset
        from catalog.models import ProductCategory
        from master_data.filter_utils import parse_multi_int, parse_multi_str
        from master_data.search_utils import filter_by_arabic_search

        selected_warehouse_ids = parse_multi_int(params, 'warehouse')
        selected_category_ids = parse_multi_int(params, 'category')
        selected_stock_statuses = [
            s for s in parse_multi_str(params, 'stock_status')
            if s in cls.STOCK_STATUS_LABELS
        ]
        search = (params.get('search') or '').strip()
        as_of_date, invalid_date = cls.parse_as_of_date(params.get('as_of_date'))

        today = timezone.localdate()
        is_historical = bool(as_of_date and as_of_date < today)
        as_of_date_str = as_of_date.isoformat() if as_of_date else ''

        qs = InventoryStock.objects.select_related(
            'warehouse', 'product', 'product__category'
        ).order_by('warehouse__name', 'product__name')
        qs = get_scoped_queryset(qs, user, 'inventorystock')

        active_filters = []

        if selected_warehouse_ids:
            qs = qs.filter(warehouse_id__in=selected_warehouse_ids)
            scoped_whs_for_chips = get_scoped_queryset(
                Warehouse.objects.filter(id__in=selected_warehouse_ids), user, 'warehouse'
            )
            for wh in scoped_whs_for_chips:
                active_filters.append({
                    'label': 'المخزن',
                    'value': wh.name,
                    'param': 'warehouse',
                    'remove_value': str(wh.id),
                })

        if as_of_date:
            active_filters.append({
                'label': 'بتاريخ',
                'value': as_of_date_str,
                'param': 'as_of_date',
            })

        if selected_category_ids:
            qs = qs.filter(product__category_id__in=selected_category_ids)
            for cat in ProductCategory.objects.filter(id__in=selected_category_ids):
                active_filters.append({
                    'label': 'التصنيف',
                    'value': cat.name,
                    'param': 'category',
                    'remove_value': str(cat.id),
                })

        if selected_stock_statuses:
            for ss in selected_stock_statuses:
                active_filters.append({
                    'label': 'الحالة',
                    'value': cls.STOCK_STATUS_LABELS.get(ss, ss),
                    'param': 'stock_status',
                    'remove_value': ss,
                })

        if search:
            qs = filter_by_arabic_search(qs, search, ['product__name', 'product__sku_code'])
            active_filters.append({'label': f'بحث: {search}', 'param': 'search'})

        if not is_historical:
            if selected_stock_statuses:
                qs = qs.annotate(
                    avail=ExpressionWrapper(
                        F('qty_on_hand') - F('qty_reserved'),
                        output_field=DecimalField(max_digits=12, decimal_places=2),
                    )
                )
                stock_q = Q()
                if 'low_stock' in selected_stock_statuses:
                    stock_q |= Q(avail__gt=0, avail__lte=5)
                if 'out_of_stock' in selected_stock_statuses:
                    stock_q |= Q(avail__lte=0)
                if 'in_stock' in selected_stock_statuses:
                    stock_q |= Q(avail__gt=0)
                qs = qs.filter(stock_q)

            stats = None
            if compute_stats:
                stock_aggregates = qs.aggregate(
                    total_items=Count('id'),
                    total_qty_on_hand=Sum('qty_on_hand'),
                    total_qty_reserved=Sum('qty_reserved'),
                )
                tot_on_hand = stock_aggregates['total_qty_on_hand'] or Decimal('0.00')
                tot_reserved = stock_aggregates['total_qty_reserved'] or Decimal('0.00')
                tot_available = max(Decimal('0.00'), tot_on_hand - tot_reserved)

                total_cost_val = qs.annotate(
                    val=ExpressionWrapper(
                        F('qty_on_hand') * F('product_cost'),
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )
                ).aggregate(tot=Sum('val'))['tot'] or Decimal('0.00')

                low_stock_count = qs.annotate(
                    avail=ExpressionWrapper(
                        F('qty_on_hand') - F('qty_reserved'),
                        output_field=DecimalField(max_digits=12, decimal_places=2),
                    )
                ).filter(avail__lte=5).count()

                stats = {
                    'total_items': stock_aggregates['total_items'] or 0,
                    'total_qty_on_hand': tot_on_hand,
                    'total_qty_available': tot_available,
                    'total_cost_value': total_cost_val,
                    'low_stock_count': low_stock_count,
                }

            return {
                'records': qs,
                'is_queryset': True,
                'stats': stats,
                'active_filters': active_filters,
                'selected_warehouse_ids': selected_warehouse_ids,
                'selected_category_ids': selected_category_ids,
                'selected_stock_statuses': selected_stock_statuses,
                'search': search,
                'as_of_date': as_of_date,
                'as_of_date_str': as_of_date_str,
                'is_historical_snapshot': False,
                'invalid_date': invalid_date,
                'today_str': today.isoformat(),
            }

        # Historical end-of-day snapshot mode (as_of_date < today)
        base_stocks = list(qs)
        deltas = {}
        if base_stocks:
            wh_ids = {s.warehouse_id for s in base_stocks}
            prod_ids = {s.product_id for s in base_stocks}
            cutoff_dt = timezone.make_aware(
                datetime.combine(as_of_date + timedelta(days=1), time.min)
            )
            zero_dec = Value(Decimal('0.00'), output_field=DecimalField(max_digits=14, decimal_places=2))
            was_applied_q = Q(memo__applied_at__isnull=False) | Q(memo__status='reversed')

            movement_rows = (
                InventoryMemoItem.objects
                .filter(
                    memo__warehouse_id__in=wh_ids,
                    product_id__in=prod_ids,
                )
                .annotate(
                    eff_ts=Coalesce('memo__applied_at', 'memo__created_at'),
                    rev_ts=Coalesce('memo__reversed_at', 'memo__updated_at'),
                )
                .values('memo__warehouse_id', 'product_id')
                .annotate(
                    applied_in_after=Coalesce(Sum(Case(
                        When(
                            memo__status='applied',
                            memo__memo_type='inward',
                            eff_ts__gte=cutoff_dt,
                            then=F('quantity'),
                        ),
                        default=zero_dec,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )), zero_dec),
                    applied_out_after=Coalesce(Sum(Case(
                        When(
                            memo__status='applied',
                            memo__memo_type='outward',
                            eff_ts__gte=cutoff_dt,
                            then=F('quantity'),
                        ),
                        default=zero_dec,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )), zero_dec),
                    rev_in_active=Coalesce(Sum(Case(
                        When(
                            Q(memo__status__in=('reversed', 'cancelled'))
                            & was_applied_q
                            & Q(memo__memo_type='inward', eff_ts__lt=cutoff_dt, rev_ts__gte=cutoff_dt),
                            then=F('quantity'),
                        ),
                        default=zero_dec,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )), zero_dec),
                    rev_out_active=Coalesce(Sum(Case(
                        When(
                            Q(memo__status__in=('reversed', 'cancelled'))
                            & was_applied_q
                            & Q(memo__memo_type='outward', eff_ts__lt=cutoff_dt, rev_ts__gte=cutoff_dt),
                            then=F('quantity'),
                        ),
                        default=zero_dec,
                        output_field=DecimalField(max_digits=14, decimal_places=2),
                    )), zero_dec),
                )
            )
            deltas = {
                (r['memo__warehouse_id'], r['product_id']): r
                for r in movement_rows
            }

        filtered_stocks = []
        tot_on_hand = Decimal('0.00')
        tot_available = Decimal('0.00')
        tot_cost_val = Decimal('0.00')
        low_stock_count = 0

        for stock in base_stocks:
            d = deltas.get((stock.warehouse_id, stock.product_id))
            hist_qty = stock.qty_on_hand
            if d:
                hist_qty = (
                    hist_qty
                    - (d['applied_in_after'] or Decimal('0.00'))
                    + (d['applied_out_after'] or Decimal('0.00'))
                    + (d['rev_in_active'] or Decimal('0.00'))
                    - (d['rev_out_active'] or Decimal('0.00'))
                )
            if hist_qty < Decimal('0.00'):
                hist_qty = Decimal('0.00')

            stock.current_qty_on_hand = stock.qty_on_hand
            stock.display_qty_on_hand = hist_qty
            stock.display_qty_reserved = Decimal('0.00')
            stock.display_qty_available = hist_qty
            stock.display_total_cost = (
                hist_qty * (stock.product_cost or Decimal('0.00'))
            ).quantize(Decimal('0.01'))
            stock.is_historical_snapshot = True

            if selected_stock_statuses:
                avail = stock.display_qty_available
                matched = False
                if 'low_stock' in selected_stock_statuses and Decimal('0.00') < avail <= Decimal('5.00'):
                    matched = True
                if 'out_of_stock' in selected_stock_statuses and avail <= Decimal('0.00'):
                    matched = True
                if 'in_stock' in selected_stock_statuses and avail > Decimal('0.00'):
                    matched = True
                if not matched:
                    continue

            filtered_stocks.append(stock)
            if compute_stats:
                tot_on_hand += stock.display_qty_on_hand
                tot_available += stock.display_qty_available
                tot_cost_val += stock.display_total_cost
                if stock.display_qty_available <= Decimal('5.00'):
                    low_stock_count += 1

        stats = None
        if compute_stats:
            stats = {
                'total_items': len(filtered_stocks),
                'total_qty_on_hand': tot_on_hand,
                'total_qty_available': tot_available,
                'total_cost_value': tot_cost_val,
                'low_stock_count': low_stock_count,
            }

        return {
            'records': filtered_stocks,
            'is_queryset': False,
            'stats': stats,
            'active_filters': active_filters,
            'selected_warehouse_ids': selected_warehouse_ids,
            'selected_category_ids': selected_category_ids,
            'selected_stock_statuses': selected_stock_statuses,
            'search': search,
            'as_of_date': as_of_date,
            'as_of_date_str': as_of_date_str,
            'is_historical_snapshot': True,
            'invalid_date': invalid_date,
            'today_str': today.isoformat(),
        }
