import re
from master_data.formatting import get_currency_symbol as _curr
from datetime import date as _date, datetime as _datetime
from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.core.exceptions import ValidationError


def _coerce_local_date(val):
    if val is None or val == '':
        return timezone.localdate()
    if isinstance(val, _datetime):
        return timezone.localtime(val).date() if timezone.is_aware(val) else val.date()
    if isinstance(val, _date):
        return val
    if isinstance(val, str):
        parsed = parse_date(val.strip()[:10])
        if parsed is not None:
            return parsed
    return timezone.localdate()
from .models import PurchaseOrder, PurchaseOrderItem, PurchaseReturnOrder, PurchaseReturnOrderItem
from inventory.models import InventoryMemo, InventoryMemoItem, InventoryStock, InventoryLot
from treasury.models import VendorAccount, VendorTransaction, VendorInstallment
from accounts.services import AuditLogService
from master_data.validation_utils import parse_positive_integer_quantity, parse_decimal_input


def find_existing_purchase_order_transaction(order: PurchaseOrder, account: VendorAccount = None):
    """Finds an active (non-reversed) VendorTransaction(reason='purchase') for this PurchaseOrder."""
    tx = (
        VendorTransaction.objects.filter(
            purchase_order=order,
            reason='purchase',
            transaction_type='credit',
            is_reversed=False,
        )
        .order_by('id')
        .first()
    )
    if tx:
        return tx
    if account is None:
        account = VendorAccount.objects.filter(supplier=order.supplier).first()
    if not account or not order.order_number:
        return None
    raw_key = order.order_number.lstrip('#').strip()
    pat = re.compile(r'(^|[^\dA-Za-z])(#?' + re.escape(raw_key) + r')($|[^\dA-Za-z])')
    for cand in VendorTransaction.objects.filter(
        account=account,
        purchase_order__isnull=True,
        reason='purchase',
        transaction_type='credit',
        is_reversed=False,
        description__icontains=raw_key,
    ).order_by('id'):
        if pat.search(cand.description or ''):
            return cand
    return None


def find_existing_purchase_return_transaction(return_order: PurchaseReturnOrder, account: VendorAccount = None):
    """Finds an active (non-reversed) VendorTransaction(reason in purchase_return/purchase_returns) for this PurchaseReturnOrder."""
    tx = (
        VendorTransaction.objects.filter(
            purchase_return_order=return_order,
            reason__in=['purchase_returns', 'purchase_return'],
            transaction_type='debit',
            is_reversed=False,
        )
        .order_by('id')
        .first()
    )
    if tx:
        return tx
    if account is None:
        account = VendorAccount.objects.filter(supplier=return_order.supplier).first()
    if not account or not return_order.order_number:
        return None
    raw_key = return_order.order_number.lstrip('#').strip()
    pat = re.compile(r'(^|[^\dA-Za-z])(#?' + re.escape(raw_key) + r')($|[^\dA-Za-z])')
    for cand in VendorTransaction.objects.filter(
        account=account,
        purchase_return_order__isnull=True,
        reason__in=['purchase_returns', 'purchase_return'],
        transaction_type='debit',
        is_reversed=False,
        description__icontains=raw_key,
    ).order_by('id'):
        if pat.search(cand.description or ''):
            return cand
    return None


class PurchaseOrderService:

    @staticmethod
    def _effective_item_unit_costs(order: PurchaseOrder, items) -> dict:
        """
        Returns {item.id: effective_landed_unit_cost} per IAS 2 / EAS 2:
        - When no item discounts, custom discounts, or shipping fees exist, returns exact `item.unit_price`.
        - When discounts or shipping exist, allocates `(order.grand_total - order.tax_amount)` proportionally
          across items so `InventoryStock` subledger valuation reconciles 100% with GL 1300 Inventory.
        """
        items_list = list(items)
        if not items_list:
            return {}
        has_adjustments = bool(
            (order.items_discount_total or Decimal('0.00')) != Decimal('0.00')
            or (order.custom_discount_amount or Decimal('0.00')) != Decimal('0.00')
            or (order.shipping_fees or Decimal('0.00')) != Decimal('0.00')
        )
        if not has_adjustments:
            return {item.id: Decimal(str(item.unit_price)) for item in items_list}

        target_inv_total = max(
            Decimal('0.00'),
            Decimal(str(order.grand_total or '0')) - Decimal(str(order.tax_amount or '0')),
        )
        line_nets = []
        total_line_net = Decimal('0.00')
        for item in items_list:
            sub = (Decimal(str(item.quantity)) * Decimal(str(item.unit_price))).quantize(Decimal('0.01'))
            net = max(Decimal('0.00'), sub - Decimal(str(item.discount_amount or '0')))
            line_nets.append((item, net))
            total_line_net += net

        result = {}
        for item, net in line_nets:
            qty = Decimal(str(item.quantity))
            if qty <= Decimal('0.00'):
                result[item.id] = Decimal('0.00')
            elif total_line_net > Decimal('0.00'):
                line_landed = target_inv_total * (net / total_line_net)
                result[item.id] = (line_landed / qty).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            else:
                result[item.id] = Decimal('0.00')
        return result

    @staticmethod
    @transaction.atomic
    def create_order(supplier, target_warehouse, order_date, items_data, user, 
                     delivery_address=None, expected_delivery_date=None, due_date=None,
                     custom_discount_percentage=Decimal('0.00'), shipping_fees=Decimal('0.00'), notes="",
                     custom_discount_amount=None, custom_discount_mode='percentage'):
        """
        Creates a new purchase order with validated line items and audit log.
        """
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في أمر الشراء.")

        if not target_warehouse or not target_warehouse.is_active:
            raise ValidationError("مخزن الاستلام المحدد غير صالح أو معطل.")

        if not supplier:
            raise ValidationError("يجب تحديد المورد.")

        disc_mode = 'amount' if str(custom_discount_mode or '').strip().lower() == 'amount' else 'percentage'
        custom_discount_percentage = Decimal(str(custom_discount_percentage or 0))
        custom_discount_amount = Decimal(str(custom_discount_amount or 0)) if custom_discount_amount is not None else Decimal('0.00')
        if disc_mode == 'amount':
            if custom_discount_amount < 0:
                raise ValidationError("قيمة الخصم الإضافي على أمر الشراء يجب أن تكون قيمة موجبة أو صفر.")
            custom_discount_percentage = Decimal('0.00')
        else:
            if custom_discount_percentage < 0 or custom_discount_percentage > 100:
                raise ValidationError("نسبة الخصم الإضافي على أمر الشراء يجب أن تكون بين 0% و 100%.")
            custom_discount_amount = Decimal('0.00')

        shipping_fees = Decimal(str(shipping_fees or 0))
        if shipping_fees < 0:
            raise ValidationError("مصاريف الشحن لا يمكن أن تكون سالبة.")

        for idx, itm in enumerate(items_data, start=1):
            prod_obj = itm.get('product')
            prod_label = getattr(prod_obj, 'name', '') or f"البند #{idx}"
            qty = parse_positive_integer_quantity(itm.get('quantity'), item_label=prod_label)
            itm['quantity'] = qty
            price = Decimal(str(itm.get('unit_price', 0)))
            if price < 0:
                raise ValidationError(f"سعر الوحدة في البند #{idx} لا يمكن أن يكون سالباً.")
            disc = Decimal(str(itm.get('discount_percentage', 0)))
            if disc < 0 or disc > 100:
                raise ValidationError(f"نسبة الخصم في البند #{idx} يجب أن تكون بين 0% و 100%.")
            tax_pct = Decimal(str(itm.get('tax_percentage', 0)))
            if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                raise ValidationError(f"نسبة الضريبة في البند #{idx} يجب أن تكون بين 0% و 100%.")

        # Financial credit limit check on supplier (Requirement B5)
        account = VendorAccount.get_or_create_for_supplier(supplier)
        subtotal = Decimal('0.00')
        items_disc = Decimal('0.00')
        items_tax = Decimal('0.00')
        for itm in items_data:
            q = Decimal(str(itm['quantity']))
            p = Decimal(str(itm['unit_price']))
            sub = (q * p).quantize(Decimal('0.01'))
            dp = Decimal(str(itm.get('discount_percentage', 0)))
            da = (sub * (dp / Decimal('100.0'))).quantize(Decimal('0.01'))
            tp = Decimal(str(itm.get('tax_percentage', 0)))
            ta = ((sub - da) * (tp / Decimal('100.0'))).quantize(Decimal('0.01'))
            subtotal += sub
            items_disc += da
            items_tax += ta

        after_items_disc = max(Decimal('0.00'), subtotal - items_disc)
        if disc_mode == 'amount':
            if custom_discount_amount > after_items_disc:
                raise ValidationError(
                    f"قيمة الخصم الإضافي ({custom_discount_amount:,.2f} {_curr()}) لا يمكن أن تتجاوز صافي قيمة الأصناف ({after_items_disc:,.2f} {_curr()})."
                )
            custom_disc_amt = custom_discount_amount.quantize(Decimal('0.01'))
        else:
            custom_disc_amt = (after_items_disc * (custom_discount_percentage / Decimal('100.0'))).quantize(Decimal('0.01')) if custom_discount_percentage > 0 else Decimal('0.00')
        est_grand_total = max(Decimal('0.00'), after_items_disc - custom_disc_amt) + items_tax + shipping_fees

        if account.credit_limit and account.credit_limit > Decimal('0.00'):
            if (account.current_balance + est_grand_total) > account.credit_limit:
                raise ValidationError(
                    f"لا يمكن إنشاء أمر الشراء لتجاوز حد الائتمان المسموح للمورد ({account.credit_limit:,.2f} {_curr()}). "
                    f"الرصيد الحالي: {account.current_balance:,.2f} {_curr()}، وقيمة الطلب: {est_grand_total:,.2f} {_curr()}."
                )

        from master_data.models import PurchaseSettings
        from accounts.permissions import has_perm_or_admin
        pur_settings = PurchaseSettings.get_settings()
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        is_approver = is_super or has_perm_or_admin(user, 'purchases:orders/approve')
        require_approval = bool(getattr(pur_settings, 'require_manager_approval', False))
        apply_stock_on_sub = bool(getattr(pur_settings, 'apply_stock_on_submission', False))
        apply_fin_on_sub = bool(getattr(pur_settings, 'apply_financial_on_submission', False))
        needs_approval = require_approval and not is_approver
        policy_snapshot = {
            'apply_stock_on_submission': apply_stock_on_sub,
            'apply_financial_on_submission': apply_fin_on_sub,
            'require_manager_approval': require_approval,
        }

        now_dt = timezone.now()
        order = PurchaseOrder.objects.create(
            supplier=supplier,
            target_warehouse=target_warehouse,
            delivery_address=delivery_address,
            order_date=_coerce_local_date(order_date),
            expected_delivery_date=expected_delivery_date,
            due_date=due_date,
            custom_discount_percentage=Decimal(str(custom_discount_percentage or 0)),
            custom_discount_amount=custom_discount_amount,
            shipping_fees=Decimal(str(shipping_fees or 0)),
            notes=notes,
            created_by=user,
            updated_by=user,
            status='pending' if needs_approval else 'settled',
            payment_status='credit',
            approved_by=None if needs_approval else user,
            approved_at=None if needs_approval else now_dt,
            stocked_at=None,
            invoiced_at=None,
            stock_posted=False,
            financial_posted=False,
            posting_policy_snapshot=policy_snapshot,
        )

        for idx, itm in enumerate(items_data, start=1):
            PurchaseOrderItem.objects.create(
                order=order,
                item_order=idx,
                product=itm['product'],
                quantity=Decimal(str(itm['quantity'])),
                unit_price=Decimal(str(itm['unit_price'])),
                product_batch_number=itm.get('batch_number', ''),
                product_expiry_date=itm.get('expiry_date') or None,
                discount_percentage=Decimal(str(itm.get('discount_percentage', 0))),
                tax_percentage=Decimal(str(itm.get('tax_percentage', 0)))
            )

        order.recalculate_totals(prefer_amount=(disc_mode == 'amount'))

        if not needs_approval:
            PurchaseOrderService._post_stock(order, user)
            PurchaseOrderService._post_financials(order, user)
        else:
            if apply_stock_on_sub:
                PurchaseOrderService._post_stock(order, user)
            if apply_fin_on_sub:
                PurchaseOrderService._post_financials(order, user)

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_order',
            purchase_order=order,
            action='submitted',
            actor=user,
            status_before='',
            status_after=order.status,
            reason="إنشاء أمر شراء بانتظار اعتماد الإدارة" if needs_approval else "إنشاء وتنفيذ أمر الشراء تلقائياً في المخزن والحسابات"
        )

        # Audit Logging
        AuditLogService.log(
            action_type='PURCHASE_ORDER_CREATED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"إنشاء أمر مشتريات {order.order_number} للمورد {order.supplier.name} بإجمالي {order.grand_total:,.2f} {_curr()}",
            new_values={
                'order_number': order.order_number,
                'supplier': order.supplier.name,
                'target_warehouse': order.target_warehouse.name,
                'items_count': order.items_count,
                'items_quantity': str(order.items_quantity),
                'subtotal': str(order.subtotal),
                'grand_total': str(order.grand_total),
                'due_date': str(order.due_date) if order.due_date else None,
                'status': order.status,
            }
        )
        return order

    @staticmethod
    @transaction.atomic
    def update_order(order: PurchaseOrder, supplier, target_warehouse, order_date, items_data, user,
                     delivery_address=None, expected_delivery_date=None, due_date=None,
                     custom_discount_percentage=Decimal('0.00'), shipping_fees=Decimal('0.00'),
                     delivery_agent=None, delivery_time=None, notes="",
                     custom_discount_amount=None, custom_discount_mode='percentage'):
        """
        Updates a PurchaseOrder in ANY non-cancelled status with:
        - Net-delta stock & lot reconciliation (never fails just because part of received stock was sold)
        - Safe WAC update for positive net additions
        - Item ID preservation & returnable-qty protection
        - Linked vendor payment protection (supplier immutable; net payable >= total_paid)
        - Net-delta VendorAccount, VendorTransaction & VendorInstallment reconciliation
        - Structured ApprovalAuditLog & SecurityAuditLog diff recording
        """
        from inventory.services import InventoryMemoService

        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status == 'cancelled':
            raise ValidationError("لا يمكن تعديل أمر شراء ملغى.")

        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في أمر الشراء.")

        if not target_warehouse or not target_warehouse.is_active:
            raise ValidationError("مخزن الاستلام المحدد غير صالح أو معطل.")

        if not supplier:
            raise ValidationError("يجب تحديد المورد.")

        disc_mode = 'amount' if str(custom_discount_mode or '').strip().lower() == 'amount' else 'percentage'
        custom_discount_percentage = Decimal(str(custom_discount_percentage or 0))
        custom_discount_amount = Decimal(str(custom_discount_amount or 0)) if custom_discount_amount is not None else Decimal('0.00')
        if disc_mode == 'amount':
            if custom_discount_amount < 0:
                raise ValidationError("قيمة الخصم الإضافي على أمر الشراء يجب أن تكون قيمة موجبة أو صفر.")
            custom_discount_percentage = Decimal('0.00')
        else:
            if custom_discount_percentage < 0 or custom_discount_percentage > 100:
                raise ValidationError("نسبة الخصم الإضافي على أمر الشراء يجب أن تكون بين 0% و 100%.")
            custom_discount_amount = Decimal('0.00')

        shipping_fees = Decimal(str(shipping_fees or 0))
        if shipping_fees < 0:
            raise ValidationError("مصاريف الشحن لا يمكن أن تكون سالبة.")

        # Decision 1: Linked payments & returns guards
        active_payments_qs = order.vendor_payments.filter(status='cleared', is_reversed=False)
        has_payments = active_payments_qs.exists()
        active_returns_qs = order.return_orders.exclude(status__in=['cancelled', 'rejected'])
        has_returns = active_returns_qs.exists()

        if (has_payments or has_returns) and supplier.pk != order.supplier_id:
            raise ValidationError("لا يمكن تغيير المورد لأمر شراء مرتبط بسندات صرف أو مرتجعات مسجلة.")

        normalized_items = []
        new_qty_by_prod = {}
        new_cost_by_prod = {}
        new_lot_qty = {}  # (prod_id, batch, exp) -> qty
        product_map = {}
        est_after_items_disc = Decimal('0.00')
        for idx, itm in enumerate(items_data, start=1):
            prod_obj = itm.get('product')
            prod_label = getattr(prod_obj, 'name', '') or f"البند #{idx}"
            qty = parse_positive_integer_quantity(itm.get('quantity'), item_label=prod_label)
            price = Decimal(str(itm.get('unit_price', 0)))
            if price < 0:
                raise ValidationError(f"سعر الوحدة في البند #{idx} لا يمكن أن يكون سالباً.")
            disc = Decimal(str(itm.get('discount_percentage', 0)))
            if disc < 0 or disc > 100:
                raise ValidationError(f"نسبة الخصم في البند #{idx} يجب أن تكون بين 0% و 100%.")
            tax_pct = Decimal(str(itm.get('tax_percentage', 0)))
            if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                raise ValidationError(f"نسبة الضريبة في البند #{idx} يجب أن تكون بين 0% و 100%.")

            line_sub = (qty * price).quantize(Decimal('0.01'))
            line_disc = (line_sub * (disc / Decimal('100.0'))).quantize(Decimal('0.01')) if disc > Decimal('0.00') else Decimal('0.00')
            est_after_items_disc += max(Decimal('0.00'), line_sub - line_disc)

            batch = (itm.get('batch_number') or '').strip()
            exp = itm.get('expiry_date') or None
            product_map[prod_obj.id] = prod_obj
            new_qty_by_prod[prod_obj.id] = new_qty_by_prod.get(prod_obj.id, Decimal('0.00')) + qty
            new_cost_by_prod[prod_obj.id] = price
            if batch or exp:
                lk = (prod_obj.id, batch or "DEFAULT", exp)
                new_lot_qty[lk] = new_lot_qty.get(lk, Decimal('0.00')) + qty

            normalized_items.append({
                'product': prod_obj,
                'quantity': qty,
                'unit_price': price,
                'batch_number': batch,
                'expiry_date': exp,
                'discount_percentage': disc,
                'tax_percentage': tax_pct,
            })

        if disc_mode == 'amount' and custom_discount_amount > est_after_items_disc:
            raise ValidationError(
                f"قيمة الخصم الإضافي ({custom_discount_amount:,.2f} {_curr()}) لا يمكن أن تتجاوز صافي قيمة الأصناف ({est_after_items_disc:,.2f} {_curr()})."
            )

        # Validate new quantities >= already returned quantities
        if has_returns:
            returned_by_prod = {}
            for ri in PurchaseReturnOrderItem.objects.filter(
                return_order__in=active_returns_qs
            ).select_related('product'):
                returned_by_prod[ri.product_id] = returned_by_prod.get(ri.product_id, Decimal('0.00')) + ri.quantity
                product_map.setdefault(ri.product_id, ri.product)
            for pid, ret_qty in returned_by_prod.items():
                if new_qty_by_prod.get(pid, Decimal('0.00')) < ret_qty:
                    raise ValidationError(
                        f"لا يمكن تقليل كمية الصنف '{product_map[pid].name}' إلى أقل من الكمية المرتجعة بالفعل ({ret_qty:,.0f})."
                    )

        old_supplier = order.supplier
        old_wh = order.target_warehouse
        old_grand_total = order.grand_total
        old_tax_amount = order.tax_amount
        old_order_date = _coerce_local_date(order.order_date) if order.order_date else None
        old_custom_disc = order.custom_discount_percentage
        old_shipping = order.shipping_fees
        old_notes = order.notes or ''
        was_stocked = bool(order.stock_posted) or bool(order.memo_id) or order.status in ('picked', 'settled')
        active_credit_txs = list(
            order.vendor_transactions.filter(
                transaction_type='credit',
                reason='purchase',
                is_reversed=False,
            )
        )
        was_invoiced = bool(order.financial_posted) or bool(active_credit_txs) or order.status == 'settled'

        old_items = list(order.items.select_related('product'))
        old_qty_by_prod = {}
        old_price_by_prod = {}
        old_lot_qty = {}
        for oi in old_items:
            product_map.setdefault(oi.product_id, oi.product)
            old_qty_by_prod[oi.product_id] = old_qty_by_prod.get(oi.product_id, Decimal('0.00')) + oi.quantity
            old_price_by_prod[oi.product_id] = oi.unit_price
            if oi.product_batch_number or oi.product_expiry_date:
                lk = (oi.product_id, (oi.product_batch_number or '').strip() or "DEFAULT", oi.product_expiry_date)
                old_lot_qty[lk] = old_lot_qty.get(lk, Decimal('0.00')) + oi.quantity

        prev_values = {
            'supplier': old_supplier.name,
            'target_warehouse': old_wh.name if old_wh else '',
            'items_count': order.items_count,
            'items_quantity': str(order.items_quantity),
            'grand_total': str(old_grand_total),
            'due_date': str(order.due_date) if order.due_date else None,
        }

        # 1. Net-delta stock validation & canonical locking (if previously stocked)
        net_stock_deltas = {}
        stocks_map = {}
        if was_stocked and old_wh:
            for pid, q in old_qty_by_prod.items():
                net_stock_deltas[(old_wh.id, pid)] = net_stock_deltas.get((old_wh.id, pid), Decimal('0.00')) - q
            for pid, q in new_qty_by_prod.items():
                net_stock_deltas[(target_warehouse.id, pid)] = net_stock_deltas.get((target_warehouse.id, pid), Decimal('0.00')) + q

            stocks_map = InventoryMemoService.lock_stocks_canonical(
                net_stock_deltas.keys(), product_map=product_map
            )
            # Only negative deltas (reductions or warehouse move-outs) require checking qty_available!
            for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                if delta < Decimal('0.00'):
                    needed_deduct = abs(delta)
                    st = stocks_map[(wh_id, pid)]
                    if st.qty_available < needed_deduct:
                        raise ValidationError(
                            f"لا يمكن تقليل كمية الصنف '{product_map[pid].name}' لأن الرصيد المتاح بالمخزن "
                            f"({st.qty_available:,.0f}) أقل من الفرق المطلوب خصمه ({needed_deduct:,.0f}) بسبب صرف جزء منه مسبقاً."
                        )

        # Update order header (preserve delivery_address / delivery_agent / delivery_time when not passed)
        order.supplier = supplier
        order.target_warehouse = target_warehouse
        if delivery_address is not None:
            order.delivery_address = delivery_address
        order.order_date = _coerce_local_date(order_date) if order_date else order.order_date
        order.expected_delivery_date = expected_delivery_date
        order.due_date = due_date
        order.custom_discount_percentage = custom_discount_percentage
        order.custom_discount_amount = custom_discount_amount
        order.shipping_fees = shipping_fees
        if delivery_agent is not None:
            order.delivery_agent = delivery_agent
        if delivery_time is not None:
            order.delivery_time = delivery_time
        order.notes = notes
        order.updated_by = user
        order.save(update_fields=[
            'supplier', 'target_warehouse', 'delivery_address', 'order_date',
            'expected_delivery_date', 'due_date', 'custom_discount_percentage',
            'custom_discount_amount', 'shipping_fees', 'delivery_agent', 'delivery_time',
            'notes', 'updated_by', 'updated_at'
        ])

        # Preserve existing PurchaseOrderItem IDs by product where possible (protects return FKs)
        existing_by_prod = {}
        for oi in old_items:
            existing_by_prod.setdefault(oi.product_id, []).append(oi)

        kept_item_ids = []
        for idx, itm in enumerate(normalized_items, start=1):
            pid = itm['product'].id
            reuse_list = existing_by_prod.get(pid)
            if reuse_list:
                obj = reuse_list.pop(0)
                obj.item_order = idx
                obj.quantity = itm['quantity']
                obj.unit_price = itm['unit_price']
                obj.product_batch_number = itm['batch_number']
                obj.product_expiry_date = itm['expiry_date']
                obj.discount_percentage = itm['discount_percentage']
                obj.discount_amount = Decimal('0.00')
                obj.tax_percentage = itm['tax_percentage']
                obj.save()
                kept_item_ids.append(obj.id)
            else:
                obj = PurchaseOrderItem.objects.create(
                    order=order,
                    item_order=idx,
                    product=itm['product'],
                    quantity=itm['quantity'],
                    unit_price=itm['unit_price'],
                    product_batch_number=itm['batch_number'],
                    product_expiry_date=itm['expiry_date'],
                    discount_percentage=itm['discount_percentage'],
                    tax_percentage=itm['tax_percentage'],
                )
                kept_item_ids.append(obj.id)
        order.items.exclude(id__in=kept_item_ids).delete()

        order.recalculate_totals(prefer_amount=(disc_mode == 'amount'))

        # Decision 1: Validate new net payable >= already paid amount
        if has_payments:
            total_paid = active_payments_qs.aggregate(s=Sum('amount'))['s'] or Decimal('0.00')
            total_returned = active_returns_qs.filter(
                status__in=['settled', 'delivered', 'approved']
            ).aggregate(s=Sum('grand_total'))['s'] or Decimal('0.00')
            net_payable = max(Decimal('0.00'), order.grand_total - total_returned)
            if net_payable < total_paid:
                raise ValidationError(
                    f"لا يمكن تقليل صافي قيمة أمر الشراء ({net_payable:,.2f} {_curr()} بعد المرتجعات) "
                    f"عن إجمالي المدفوعات المسددة عليه بالفعل ({total_paid:,.2f} {_curr()})."
                )

        # 2. Apply net-delta stock & lot updates ONLY if previously stocked
        subledger_inv_delta = None
        if was_stocked and old_wh:
            subledger_val_before = sum(
                (Decimal(str(st.qty_on_hand or '0')) * Decimal(str(st.product_cost or '0')) for st in stocks_map.values()),
                Decimal('0.00'),
            )
            eff_cost_by_item = PurchaseOrderService._effective_item_unit_costs(order, order.items.all())
            eff_cost_by_prod = {}
            for cur_it in order.items.all():
                eff_cost_by_prod[cur_it.product_id] = eff_cost_by_item.get(cur_it.id, cur_it.unit_price)

            for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                st = stocks_map[(wh_id, pid)]
                old_q = Decimal(str(st.qty_on_hand or '0'))
                old_c = Decimal(str(st.product_cost or '0'))
                unit_p = eff_cost_by_prod.get(pid, new_cost_by_prod.get(pid, Decimal('0.00')))
                if delta > Decimal('0.00'):
                    new_q = old_q + delta
                    if new_q > Decimal('0.00') and unit_p > Decimal('0.00'):
                        st.product_cost = (((old_q * old_c) + (delta * unit_p)) / new_q).quantize(
                            Decimal('0.01'), rounding=ROUND_HALF_UP
                        )
                    st.qty_on_hand = new_q
                    st.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])
                elif delta < Decimal('0.00'):
                    st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand + delta)
                    st.save(update_fields=['qty_on_hand', 'updated_at'])
                elif wh_id == target_warehouse.id and old_q > Decimal('0.00'):
                    # Pure unit-price / discount edit (qty unchanged) on same warehouse: re-value on-hand portion
                    old_p = old_price_by_prod.get(pid)
                    po_q = new_qty_by_prod.get(pid, Decimal('0.00'))
                    if old_p is not None and unit_p != old_p and po_q > Decimal('0.00'):
                        adj_qty = min(old_q, po_q)
                        new_val = (old_q * old_c) + (adj_qty * (unit_p - old_p))
                        if new_val >= Decimal('0.00'):
                            st.product_cost = (new_val / old_q).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
                            st.save(update_fields=['product_cost', 'updated_at'])

            subledger_val_after = sum(
                (Decimal(str(st.qty_on_hand or '0')) * Decimal(str(st.product_cost or '0')) for st in stocks_map.values()),
                Decimal('0.00'),
            )
            subledger_inv_delta = (subledger_val_after - subledger_val_before).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP
            )

            # Net lot deltas
            lot_deltas = {}
            for (pid, b, exp), q in old_lot_qty.items():
                lot_deltas[(old_wh.id, pid, b, exp)] = lot_deltas.get((old_wh.id, pid, b, exp), Decimal('0.00')) - q
            for (pid, b, exp), q in new_lot_qty.items():
                lot_deltas[(target_warehouse.id, pid, b, exp)] = lot_deltas.get((target_warehouse.id, pid, b, exp), Decimal('0.00')) + q

            for (wh_id, pid, b, exp), ldelta in sorted(lot_deltas.items(), key=lambda x: (x[0][0], x[0][1], x[0][2])):
                if ldelta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                if ldelta > Decimal('0.00'):
                    lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                        stock=st, batch_number=b, expiry_date=exp,
                        defaults={'quantity': Decimal('0.00')}
                    )
                    lot.quantity += ldelta
                    lot.save(update_fields=['quantity'])
                else:
                    lot = InventoryLot.objects.select_for_update().filter(
                        stock=st, batch_number=b, expiry_date=exp
                    ).first() or InventoryLot.objects.select_for_update().filter(
                        stock=st, batch_number=b
                    ).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity + ldelta)
                        lot.save(update_fields=['quantity'])

        # 3. Sync InventoryMemo items
        if order.memo:
            order.memo.items.all().delete()
            order.memo.warehouse = target_warehouse
            order.memo.save(update_fields=['warehouse'])
            for itm in order.items.select_related('product'):
                InventoryMemoItem.objects.create(
                    memo=order.memo,
                    product=itm.product,
                    quantity=itm.quantity,
                    unit_cost=itm.unit_price,
                    batch_number=itm.product_batch_number,
                    expiry_date=itm.product_expiry_date
                )

        # 4. Reconcile VendorAccount, VendorTransaction & VendorInstallment ONLY if previously invoiced
        if was_invoiced:
            if old_supplier.id != order.supplier.id:
                old_acc = VendorAccount.get_or_create_for_supplier(old_supplier)
                new_acc = VendorAccount.get_or_create_for_supplier(order.supplier)
                acc_ids = sorted([old_acc.pk, new_acc.pk])
                locked_accs = {a.pk: a for a in VendorAccount.objects.select_for_update().filter(pk__in=acc_ids).order_by('pk')}
                old_acc = locked_accs[old_acc.pk]
                new_acc = locked_accs[new_acc.pk]

                old_acc.current_balance -= old_grand_total
                old_acc.save(update_fields=['current_balance', 'updated_at'])

                if new_acc.credit_limit > Decimal('0.00') and (new_acc.current_balance + order.grand_total) > new_acc.credit_limit:
                    raise ValidationError("تجاوز الحد الائتماني المسموح به للمورد الجديد.")
                new_acc.current_balance += order.grand_total
                new_acc.save(update_fields=['current_balance', 'updated_at'])
                account = new_acc
            else:
                account = VendorAccount.get_or_create_for_supplier(order.supplier)
                account = VendorAccount.objects.select_for_update().get(pk=account.pk)
                delta = order.grand_total - old_grand_total
                if delta > Decimal('0.00') and account.credit_limit > Decimal('0.00') and (account.current_balance + delta) > account.credit_limit:
                    raise ValidationError("تجاوز الحد الائتماني المسموح به لهذا المورد.")
                account.current_balance += delta
                account.save(update_fields=['current_balance', 'updated_at'])

            from django.db.models import Max as _Max
            old_lookup_acc = old_acc if old_supplier.id != order.supplier.id else account
            tx = order.get_posted_invoice_transaction() or find_existing_purchase_order_transaction(order, account=old_lookup_acc)
            if tx and tx.transaction_type == 'credit' and tx.reason == 'purchase' and not getattr(tx, 'is_reversed', False):
                tx.account = account
                tx.credit = order.grand_total
                if old_order_date != order.order_date and order.order_date:
                    tx.transaction_date = order.order_date
                tx.running_balance = account.current_balance
                tx.save(update_fields=['account', 'credit', 'transaction_date', 'running_balance'])
                inst = tx.installments.select_for_update().first()
                if inst:
                    inst.total_amount = order.grand_total
                    if order.due_date:
                        inst.due_date = order.due_date
                    inst.open_amount = max(Decimal('0.00'), order.grand_total - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['total_amount', 'due_date', 'open_amount', 'is_settled'])
            from treasury.services import TreasuryService
            if old_supplier.id != order.supplier.id:
                TreasuryService.recalculate_vendor_account_ledger(old_acc)
                old_acc.last_transaction_date = old_acc.transactions.aggregate(m=_Max('transaction_date'))['m']
                old_acc.save(update_fields=['last_transaction_date', 'updated_at'])
                TreasuryService.sync_vendor_due_balances(old_acc)
            TreasuryService.recalculate_vendor_account_ledger(account)
            max_vtx_date = account.transactions.aggregate(m=_Max('transaction_date'))['m']
            if max_vtx_date != account.last_transaction_date:
                account.last_transaction_date = max_vtx_date
                account.save(update_fields=['last_transaction_date', 'updated_at'])
            TreasuryService.sync_vendor_due_balances(account)

        # 5. Build structured change diff for timeline & audit
        changes = []
        if old_supplier.id != supplier.id:
            changes.append({'field': 'المورد', 'old': old_supplier.name, 'new': supplier.name})
        if old_wh and old_wh.id != target_warehouse.id:
            changes.append({'field': 'المخزن المستلم', 'old': old_wh.name, 'new': target_warehouse.name})
        if old_custom_disc != custom_discount_percentage:
            changes.append({'field': 'الخصم الإضافي %', 'old': f"{old_custom_disc}%", 'new': f"{custom_discount_percentage}%"})
        if old_shipping != shipping_fees:
            changes.append({'field': 'مصاريف الشحن', 'old': f"{old_shipping:,.2f}", 'new': f"{shipping_fees:,.2f}"})
        if old_grand_total != order.grand_total:
            changes.append({'field': 'الإجمالي النهائي', 'old': f"{old_grand_total:,.2f} {_curr()}", 'new': f"{order.grand_total:,.2f} {_curr()}"})
        if old_notes != (notes or ''):
            changes.append({'field': 'الملاحظات', 'old': old_notes or '—', 'new': notes or '—'})
        for pid in sorted(set(old_qty_by_prod.keys()) | set(new_qty_by_prod.keys())):
            oq = old_qty_by_prod.get(pid, Decimal('0.00'))
            nq = new_qty_by_prod.get(pid, Decimal('0.00'))
            op = old_price_by_prod.get(pid)
            np = new_cost_by_prod.get(pid)
            if oq != nq or (op is not None and np is not None and op != np):
                old_desc = f"كمية {oq:,.0f}" + (f" × {op:,.2f}" if op is not None else "")
                new_desc = f"كمية {nq:,.0f}" + (f" × {np:,.2f}" if np is not None else "")
                changes.append({'field': f"صنف: {product_map[pid].name}", 'old': old_desc, 'new': new_desc})

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_order',
            purchase_order=order,
            action='edited_by_manager',
            actor=user,
            status_before=order.status,
            status_after=order.status,
            reason=f"تعديل أمر الشراء ({len(changes)} تغيير)",
            changes=changes,
        )

        new_values = {
            'supplier': order.supplier.name,
            'target_warehouse': order.target_warehouse.name,
            'items_count': order.items_count,
            'items_quantity': str(order.items_quantity),
            'grand_total': str(order.grand_total),
            'due_date': str(order.due_date) if order.due_date else None,
            'changes': changes,
        }

        AuditLogService.log(
            action_type='PURCHASE_ORDER_UPDATED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"تعديل بيانات وبنود أمر المشتريات {order.order_number} (الإجمالي الجديد: {order.grand_total:,.2f} {_curr()})",
            previous_values=prev_values,
            new_values=new_values
        )
        if order.financial_posted or was_invoiced:
            from accounting.erp_integration import ERPAccountingBridge
            if old_supplier.id != order.supplier.id or old_order_date != order.order_date:
                reason_txt = (
                    f"إعادة تصنيف مورد أمر شراء {order.order_number}"
                    if old_supplier.id != order.supplier.id
                    else f"تحديث تاريخ أمر شراء {order.order_number} من {old_order_date} إلى {order.order_date}"
                )
                ERPAccountingBridge.reverse_source_journals(
                    'purchaseorder', order.pk, user,
                    reason=reason_txt,
                )
                ERPAccountingBridge.on_purchase_order_financial_posted(order, user)
            elif old_grand_total != order.grand_total or old_tax_amount != order.tax_amount:
                ERPAccountingBridge.on_purchase_order_financial_delta(
                    order,
                    order.grand_total - old_grand_total,
                    order.tax_amount - old_tax_amount,
                    user,
                    inventory_delta=subledger_inv_delta,
                )
        return order

    @classmethod
    @transaction.atomic
    def delete_order(cls, order: PurchaseOrder, user):
        """
        Deletes a purchase order safely with financial and inventory reversal (Requirement B7):
        1. Checks no payments or settlements exist.
        2. Checks no active return orders exist.
        3. Verifies warehouse stock availability and reverses added stock and lots.
        4. Reverses vendor ledger balance and deletes transactions/installments.
        5. Deletes inventory memo and purchase order.
        6. Logs deletion to SecurityAuditLog.
        """
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)

        if order.vendor_payments.filter(is_reversed=False).exists():
            raise ValidationError("لا يمكن حذف أمر شراء مرتبط بسندات صرف مسجلة. يرجى إلغاء سندات الصرف أولاً.")

        if VendorInstallment.objects.filter(transaction__purchase_order=order, closed_amount__gt=Decimal('0.00')).exists():
            raise ValidationError("لا يمكن حذف أمر شراء مرتبط بدفعات مسددة أو تسويات مالية.")

        if order.return_orders.exclude(status='cancelled').exists():
            raise ValidationError("لا يمكن حذف أمر الشراء لوجود أوامر إرجاع مسجلة عليه. يجب حذف أو إلغاء المرتجعات أولاً.")

        was_stocked = bool(order.stock_posted) or bool(order.memo_id) or order.status in ('picked', 'settled')
        active_credit_txs = list(
            order.vendor_transactions.filter(
                transaction_type='credit',
                reason='purchase',
                is_reversed=False,
            )
        )
        was_invoiced = bool(order.financial_posted) or bool(active_credit_txs) or order.status == 'settled'

        # 1. Verify warehouse stock (aggregated per product, using qty_available) and reverse ONLY if posted
        if was_stocked and order.target_warehouse:
            order_items = list(order.items.select_related('product'))
            qty_by_prod = {}
            prod_names = {}
            for item in order_items:
                qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + item.quantity
                prod_names[item.product_id] = item.product.name

            for prod_id, needed_qty in sorted(qty_by_prod.items()):
                stock = InventoryStock.objects.select_for_update().filter(
                    warehouse=order.target_warehouse,
                    product_id=prod_id
                ).first()
                if not stock or stock.qty_available < needed_qty:
                    avail = stock.qty_available if stock else Decimal('0.00')
                    raise ValidationError(
                        f"لا يمكن حذف أمر الشراء لأن الرصيد المتاح بالمخزن من الصنف '{prod_names[prod_id]}' ({avail:,.2f}) أقل من الكمية المضافة بالطلب ({needed_qty:,.2f})."
                    )

            for item in order_items:
                stock = InventoryStock.objects.select_for_update().get(
                    warehouse=order.target_warehouse,
                    product=item.product
                )
                stock.qty_on_hand = max(Decimal('0.00'), stock.qty_on_hand - item.quantity)
                stock.save(update_fields=['qty_on_hand', 'updated_at'])
                if item.product_batch_number or item.product_expiry_date:
                    lot = InventoryLot.objects.select_for_update().filter(
                        stock=stock,
                        batch_number=item.product_batch_number or "DEFAULT"
                    ).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity - item.quantity)
                        lot.save(update_fields=['quantity'])

        # 2. Reverse vendor financial balance ONLY if actively invoiced (unreversed)
        account_to_sync = None
        if was_invoiced:
            account = VendorAccount.get_or_create_for_supplier(order.supplier)
            account = VendorAccount.objects.select_for_update().get(pk=account.pk)
            if active_credit_txs:
                posted_amount = sum((t.credit for t in active_credit_txs), Decimal('0.00'))
            else:
                posted_amount = order.grand_total
            account.current_balance -= posted_amount
            account.save(update_fields=['current_balance', 'updated_at'])

            # 3. Delete installments & vendor transactions
            VendorInstallment.objects.filter(transaction__purchase_order=order).delete()
            order.vendor_transactions.all().delete()
            account_to_sync = account

        # 4. Reverse any posted GL journals & delete inventory memo
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('purchaseorder', order.pk, user, reason=f"حذف أمر شراء {order.order_number}")
        if order.memo:
            memo = order.memo
            order.memo = None
            order.save(update_fields=['memo'])
            memo.items.all().delete()
            memo.delete()

        # 5. Audit log
        AuditLogService.log(
            action_type='PURCHASE_ORDER_DELETED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"حذف أمر مشتريات رقم {order.order_number} للمورد {order.supplier.name} بقيمة {order.grand_total:,.2f} {_curr()} وعكس الحركات المخزنية والمالية",
            previous_values={'order_number': order.order_number, 'grand_total': str(order.grand_total)}
        )

        order.delete()
        if account_to_sync is not None:
            from treasury.services import TreasuryService
            TreasuryService.recalculate_vendor_account_ledger(account_to_sync)
            TreasuryService.sync_vendor_due_balances(account_to_sync)
        return True

    @classmethod
    @transaction.atomic
    def update_payment_status(cls, order: PurchaseOrder, new_status: str, user, notes=''):
        """
        Manually updates commercial payment status with validation and audit trail (Requirement B3).
        """
        valid_statuses = dict(PurchaseOrder.PAYMENT_STATUS_CHOICES)
        if new_status not in valid_statuses:
            raise ValidationError(f"حالة السداد غير صالحة: '{new_status}'.")

        old_status = order.payment_status
        order.payment_status = new_status
        order.save(update_fields=['payment_status', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_order',
            purchase_order=order,
            action='payment_status_updated',
            actor=user,
            status_before=old_status,
            status_after=new_status,
            reason=notes or f"تغيير حالة السداد التجارية إلى {order.payment_status_display_ar}"
        )

        AuditLogService.log(
            action_type='PURCHASE_ORDER_UPDATED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"تحديث حالة السداد التجارية لأمر الشراء {order.order_number} إلى '{order.payment_status_display_ar}'",
            previous_values={'payment_status': old_status},
            new_values={'payment_status': new_status, 'notes': notes}
        )
        return order

    @staticmethod
    def _next_unique_memo_number(base_number: str) -> str:
        candidate = base_number
        suffix = 2
        while InventoryMemo.objects.filter(memo_number=candidate).exists():
            candidate = f"{base_number}-R{suffix}"
            suffix += 1
        return candidate

    @staticmethod
    def _post_stock(order: PurchaseOrder, user):
        """
        Idempotent inward stock posting for PurchaseOrder:
        - Locks stocks canonically via InventoryMemoService.lock_stocks_canonical.
        - Creates inward InventoryMemo + InventoryMemoItems.
        - Increments qty_on_hand, updates WAC, and updates InventoryLot.
        - Sets order.memo, order.stocked_at, order.stock_posted=True, order.stock_posted_at.
        """
        from inventory.services import InventoryMemoService

        if order.stock_posted and order.memo_id:
            return order.memo

        now_dt = timezone.now()
        items = list(order.items.select_related('product'))
        if not items:
            return None

        product_map = {item.product_id: item.product for item in items}
        keys = [(order.target_warehouse_id, item.product_id) for item in items]
        stocks_map = InventoryMemoService.lock_stocks_canonical(keys, product_map=product_map)

        memo_number = PurchaseOrderService._next_unique_memo_number(f"MEMO-IN-{order.serial_num}")
        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type='inward',
            warehouse=order.target_warehouse,
            statement=f"إذن إضافة استلام أمر مشتريات #{order.order_number}",
            status='applied',
            applied_at=now_dt,
            created_by=user,
        )

        eff_costs = PurchaseOrderService._effective_item_unit_costs(order, items)
        for item in items:
            eff_unit_cost = eff_costs.get(item.id, Decimal(str(item.unit_price)))
            InventoryMemoItem.objects.create(
                memo=memo,
                product=item.product,
                quantity=item.quantity,
                unit_cost=eff_unit_cost,
                batch_number=item.product_batch_number,
                expiry_date=item.product_expiry_date,
            )
            stock = stocks_map[(order.target_warehouse_id, item.product_id)]
            stock_qty = Decimal(str(stock.qty_on_hand or '0'))
            stock_cost = Decimal(str(stock.product_cost or '0'))
            item_qty = Decimal(str(item.quantity))
            item_price = eff_unit_cost
            new_total_qty = stock_qty + item_qty
            if new_total_qty > 0:
                weighted_avg_cost = (stock_qty * stock_cost + item_qty * item_price) / new_total_qty
                stock.product_cost = weighted_avg_cost.quantize(Decimal('0.01'))
            stock.qty_on_hand = new_total_qty
            stock.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])
            if item.product_batch_number or item.product_expiry_date:
                lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                    stock=stock,
                    batch_number=item.product_batch_number or "DEFAULT",
                    expiry_date=item.product_expiry_date,
                    defaults={'quantity': Decimal('0.00')}
                )
                lot.quantity += item.quantity
                lot.save(update_fields=['quantity'])

        order.memo = memo
        order.stocked_at = order.stocked_at or now_dt
        order.stock_posted = True
        order.stock_posted_at = order.stock_posted_at or now_dt
        order.save(update_fields=['memo', 'stocked_at', 'stock_posted', 'stock_posted_at'])
        return memo

    @staticmethod
    def _post_financials(order: PurchaseOrder, user):
        """
        Idempotent financial posting for PurchaseOrder:
        - Locks VendorAccount via select_for_update().
        - Creates credit VendorTransaction(reason='purchase') + VendorInstallment if not already posted.
        - Sets order.invoiced_at, order.financial_posted=True, order.financial_posted_at.
        """
        now_dt = timezone.now()
        account = VendorAccount.get_or_create_for_supplier(order.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        existing_tx = find_existing_purchase_order_transaction(order, account=account)
        if not existing_tx:
            tx_date = _coerce_local_date(order.order_date)
            new_balance = account.current_balance + order.grand_total
            tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=order,
                transaction_type='credit',
                reason='purchase',
                transaction_date=tx_date,
                due_date=order.due_date or (tx_date + timezone.timedelta(days=account.credit_period_days)),
                credit=order.grand_total,
                debit=Decimal('0.00'),
                running_balance=new_balance,
                description=f"فاتورة مشتريات لأمر توريد #{order.order_number}",
                created_by=user,
            )
            VendorInstallment.objects.create(
                transaction=tx,
                total_amount=order.grand_total,
                closed_amount=Decimal('0.00'),
                open_amount=order.grand_total,
                due_date=tx.due_date,
                is_settled=False,
            )
            account.current_balance = new_balance
            account.last_transaction_date = tx.transaction_date
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        else:
            tx = existing_tx

        order.invoiced_at = order.invoiced_at or now_dt
        order.financial_posted = True
        order.financial_posted_at = order.financial_posted_at or now_dt
        order.save(update_fields=['invoiced_at', 'financial_posted', 'financial_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_purchase_order_financial_posted(order, user)
        from treasury.services import TreasuryService
        TreasuryService.sync_vendor_due_balances(account)
        return tx

    @staticmethod
    def _reverse_stock(order: PurchaseOrder, user):
        """
        Idempotent inward stock reversal for PurchaseOrder:
        - Verifies qty_available >= qty for every item before modifying stock (never creates negative stock).
        - Decrements qty_on_hand & InventoryLot, marks memo reversed, clears stock_posted flags.
        """
        from inventory.services import InventoryMemoService

        if not order.stock_posted and not order.memo_id:
            return False

        items = list(order.items.select_related('product'))
        qty_by_prod = {}
        lot_by_key = {}
        product_map = {}
        for item in items:
            product_map[item.product_id] = item.product
            qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + item.quantity
            if item.product_batch_number or item.product_expiry_date:
                lk = (item.product_id, (item.product_batch_number or '').strip() or "DEFAULT", item.product_expiry_date)
                lot_by_key[lk] = lot_by_key.get(lk, Decimal('0.00')) + item.quantity

        wh_id = order.memo.warehouse_id if order.memo_id else order.target_warehouse_id
        keys = [(wh_id, pid) for pid in qty_by_prod.keys()]
        stocks_map = InventoryMemoService.lock_stocks_canonical(keys, product_map=product_map)

        for pid, qty in sorted(qty_by_prod.items()):
            st = stocks_map[(wh_id, pid)]
            if st.qty_available < qty:
                raise ValidationError(
                    f"لا يمكن عكس استلام الصنف '{product_map[pid].name}' لأن الرصيد المتاح بالمخزن "
                    f"({st.qty_available:,.0f}) أقل من الكمية المطلوب خصمها ({qty:,.0f}) بسبب صرف جزء منه مسبقاً."
                )

        for pid, qty in sorted(qty_by_prod.items()):
            st = stocks_map[(wh_id, pid)]
            st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand - qty)
            st.save(update_fields=['qty_on_hand', 'updated_at'])

        for (pid, batch, exp), lqty in sorted(lot_by_key.items()):
            st = stocks_map[(wh_id, pid)]
            lot = InventoryLot.objects.select_for_update().filter(
                stock=st, batch_number=batch, expiry_date=exp
            ).first()
            if lot:
                lot.quantity = max(Decimal('0.00'), lot.quantity - lqty)
                lot.save(update_fields=['quantity'])

        if order.memo_id:
            memo = order.memo
            memo.status = 'reversed'
            memo.save(update_fields=['status'])

        order.memo = None
        order.stocked_at = None
        order.stock_posted = False
        order.stock_posted_at = None
        order.save(update_fields=['memo', 'stocked_at', 'stock_posted', 'stock_posted_at'])
        return True

    @staticmethod
    def _reverse_financials(order: PurchaseOrder, user, reason_text: str = ""):
        """
        Idempotent financial reversal for PurchaseOrder:
        - Blocks if active vendor payments or partially settled installments exist.
        - Marks original credit VendorTransaction as reversed, posts compensating debit transaction,
          closes open installments, updates VendorAccount.current_balance, and clears financial_posted flags.
        """
        if order.vendor_payments.filter(is_reversed=False).exists():
            raise ValidationError(
                "لا يمكن عكس الفاتورة لوجود سندات صرف فعالة مرتبطة بأمر الشراء. يرجى عكس سندات الصرف أولاً."
            )

        account = VendorAccount.get_or_create_for_supplier(order.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        tx = find_existing_purchase_order_transaction(order, account=account)
        if tx is None and not order.financial_posted and not order.invoiced_at:
            return False

        if tx:
            tx = VendorTransaction.objects.select_for_update().get(pk=tx.pk)
            if tx.installments.filter(closed_amount__gt=Decimal('0.00')).exists():
                raise ValidationError(
                    "لا يمكن عكس الفاتورة لوجود مدفوعات مسجلة ومخصصة لها. يرجى إلغاء تسوية المدفوعات أولاً."
                )

            reversal_amount = tx.credit
            reversal_balance = account.current_balance - reversal_amount
            reversal_tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=order,
                transaction_type='debit',
                reason='adjustment',
                transaction_date=timezone.now().date(),
                credit=Decimal('0.00'),
                debit=reversal_amount,
                running_balance=reversal_balance,
                description=reason_text or f"إلغاء فاتورة مشتريات {order.order_number}",
                created_by=user,
            )
            tx.is_reversed = True
            tx.reversal_transaction = reversal_tx
            tx.save(update_fields=['is_reversed', 'reversal_transaction'])

            tx.installments.filter(is_settled=False).update(
                open_amount=Decimal('0.00'),
                is_settled=True,
            )

            account.current_balance = reversal_balance
            account.save(update_fields=['current_balance', 'updated_at'])

        order.invoiced_at = None
        order.financial_posted = False
        order.financial_posted_at = None
        order.save(update_fields=['invoiced_at', 'financial_posted', 'financial_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('purchaseorder', order.pk, user, reason=reason_text or f"عكس أمر شراء {order.order_number}")
        from treasury.services import TreasuryService
        TreasuryService.sync_vendor_due_balances(account)
        return True

    @staticmethod
    def _post_order_stock_and_ledger(order: PurchaseOrder, user):
        """
        Centralized, idempotent automatic posting for PurchaseOrder:
        1. Receives stock & creates inward InventoryMemo ONLY if not already posted.
        2. Posts VendorTransaction(reason='purchase') + VendorInstallment ONLY if not already posted.
        """
        PurchaseOrderService._post_stock(order, user)
        return PurchaseOrderService._post_financials(order, user)

    @staticmethod
    @transaction.atomic
    def approve_order(order: PurchaseOrder, user, notes=""):
        """
        Approves purchase order and posts any unposted stock and/or financial effects idempotently.
        """
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status not in ['pending', 'rejected']:
            raise ValidationError(f"لا يمكن اعتماد طلب بحالة: {order.status_label_ar}")

        from accounts.permissions import has_perm_or_admin
        if not has_perm_or_admin(user, 'purchases:orders/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد أوامر الشراء.")

        status_before = order.status
        PurchaseOrderService._post_stock(order, user)
        tx = PurchaseOrderService._post_financials(order, user)
        order.status = 'settled'
        order.approved_by = user
        order.approved_at = timezone.now()
        order.rejection_reason = ""
        order.updated_by = user
        order.save(update_fields=['status', 'approved_by', 'approved_at', 'invoiced_at', 'rejection_reason', 'updated_by', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_order',
            purchase_order=order,
            action='approved',
            actor=user,
            status_before=status_before,
            status_after='settled',
            reason=notes or 'اعتماد واستلام وترحيل تلقائي لأمر الشراء'
        )

        AuditLogService.log(
            action_type='PURCHASE_ORDER_APPROVED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"اعتماد وترحيل تلقائي لأمر مشتريات {order.order_number} للمورد {order.supplier.name}",
            previous_values={'status': status_before},
            new_values={'status': 'settled', 'approved_by': user.username, 'transaction_serial': tx.serial if tx else None},
            reason=notes or ''
        )
        return order

    @staticmethod
    @transaction.atomic
    def reject_order(order: PurchaseOrder, user, reason=""):
        """Rejects pending purchase order, safely reversing any submission-posted stock/financials."""
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        from accounts.permissions import has_perm_or_admin
        if not has_perm_or_admin(user, 'purchases:orders/approve'):
            raise ValidationError("عذراً، لا تملك صلاحية رفض أوامر الشراء.")
        if order.status != 'pending':
            raise ValidationError(f"لا يمكن رفض أمر شراء بحالة: {order.status_label_ar}")
        reason = (reason or '').strip()
        if not reason:
            raise ValidationError("يرجى توضيح سبب رفض أمر الشراء لتوجيه مسؤول المشتريات.")

        if order.return_orders.exclude(status__in=['cancelled', 'rejected']).exists():
            raise ValidationError("لا يمكن رفض أمر شراء مرتبط بمرتجعات مشتريات فعالة.")

        status_before = order.status
        if order.financial_posted or order.invoiced_at:
            PurchaseOrderService._reverse_financials(
                order, user, reason_text=f"عكس فاتورة أمر مشتريات مرفوض {order.order_number}"
            )
        if order.stock_posted or order.memo_id:
            PurchaseOrderService._reverse_stock(order, user)

        order.status = 'rejected'
        order.rejection_reason = reason
        order.approved_by = user
        order.approved_at = timezone.now()
        order.updated_by = user
        order.save(update_fields=['status', 'rejection_reason', 'approved_by', 'approved_at', 'updated_by', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_order',
            purchase_order=order,
            action='rejected',
            actor=user,
            status_before=status_before,
            status_after='rejected',
            reason=reason
        )
        AuditLogService.log(
            action_type='PURCHASE_ORDER_REJECTED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"رفض أمر مشتريات {order.order_number} للمورد {order.supplier.name}: {reason}",
            previous_values={'status': status_before},
            new_values={'status': 'rejected', 'rejection_reason': reason},
            reason=reason
        )
        return order

    @staticmethod
    @transaction.atomic
    def resubmit_order(order: PurchaseOrder, user):
        """Allows purchaser to resubmit rejected order for approval with fresh policy snapshot."""
        from master_data.models import PurchaseSettings

        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != 'rejected':
            raise ValidationError("لا يمكن إعادة تقديم أمر الشراء إلا إذا كان في حالة مرفوض.")
        if order.stock_posted or order.financial_posted:
            raise ValidationError("تعذر إعادة التقديم لوجود ترحيل مخزني أو مالي غير معكوس على الطلب.")

        pur_settings = PurchaseSettings.get_settings()
        apply_stock_on_sub = bool(getattr(pur_settings, 'apply_stock_on_submission', False))
        apply_fin_on_sub = bool(getattr(pur_settings, 'apply_financial_on_submission', False))
        require_approval = bool(getattr(pur_settings, 'require_manager_approval', False))

        status_before = order.status
        order.status = 'pending'
        order.rejection_reason = ""
        order.posting_policy_snapshot = {
            'apply_stock_on_submission': apply_stock_on_sub,
            'apply_financial_on_submission': apply_fin_on_sub,
            'require_manager_approval': require_approval,
        }
        order.updated_by = user
        order.save(update_fields=['status', 'rejection_reason', 'posting_policy_snapshot', 'updated_by', 'updated_at'])

        if apply_stock_on_sub:
            PurchaseOrderService._post_stock(order, user)
        if apply_fin_on_sub:
            PurchaseOrderService._post_financials(order, user)

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_order',
            purchase_order=order,
            action='resubmitted',
            actor=user,
            status_before=status_before,
            status_after='pending',
            reason="إعادة تقديم أمر الشراء للاعتماد بعد المراجعة والتعديل"
        )

        AuditLogService.log(
            action_type='PURCHASE_ORDER_UPDATED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"إعادة تقديم أمر مشتريات {order.order_number} للاعتماد",
            previous_values={'status': status_before},
            new_values={'status': 'pending'}
        )
        return order

    @staticmethod
    @transaction.atomic
    def stock_order(order: PurchaseOrder, user):
        """
        Physical Goods Receipt:
        1. Strictly requires order to be approved (downstream enforcement).
        2. Idempotent if stock was already posted (never double-posts stock).
        3. Generates an inward Warehouse Memo (إذن إضافة مخزنية).
        4. Increments InventoryStock qty_on_hand and recalculates weighted average cost.
        5. Updates lot batch numbers and expiration dates.
        6. Transitions status from approved to picked.
        """
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.stock_posted or (order.memo_id and getattr(order.memo, 'status', '') == 'applied'):
            if order.status == 'approved':
                order.status = 'picked'
                order.stock_posted = True
                order.stock_posted_at = order.stock_posted_at or order.stocked_at or timezone.now()
                order.updated_by = user
                order.save(update_fields=['status', 'stock_posted', 'stock_posted_at', 'updated_by', 'updated_at'])
            return order
        if order.status != 'approved':
            raise ValidationError(f"لا يمكن استلام البضاعة في المخزن قبل اعتماد أمر الشراء من الإدارة (الحالة الحالية: {order.status_label_ar}).")

        memo_number = PurchaseOrderService._next_unique_memo_number(f"MEMO-IN-{order.serial_num}")
        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type='inward',
            warehouse=order.target_warehouse,
            statement=f"إذن إضافة استلام أمر مشتريات {order.order_number}",
            status='applied',
            applied_at=timezone.now(),
            created_by=user
        )

        for item in order.items.select_related('product'):
            # Record memo item
            InventoryMemoItem.objects.create(
                memo=memo,
                product=item.product,
                quantity=item.quantity,
                unit_cost=item.unit_price,
                batch_number=item.product_batch_number,
                expiry_date=item.product_expiry_date
            )

            # Update warehouse stock with row lock
            stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                warehouse=order.target_warehouse,
                product=item.product,
                defaults={'product_cost': item.unit_price, 'qty_on_hand': Decimal('0.00'), 'qty_reserved': Decimal('0.00')}
            )

            stock_qty = Decimal(str(stock.qty_on_hand or '0'))
            stock_cost = Decimal(str(stock.product_cost or '0'))
            item_qty = Decimal(str(item.quantity))
            item_price = Decimal(str(item.unit_price))

            old_total_cost = stock_qty * stock_cost
            new_item_cost = item_qty * item_price
            new_total_qty = stock_qty + item_qty

            if new_total_qty > 0:
                weighted_avg_cost = (old_total_cost + new_item_cost) / new_total_qty
                stock.product_cost = weighted_avg_cost.quantize(Decimal('0.01'))

            stock.qty_on_hand = new_total_qty
            stock.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])

            # Record batch/lot if provided
            if item.product_batch_number or item.product_expiry_date:
                lot, _ = InventoryLot.objects.get_or_create(
                    stock=stock,
                    batch_number=item.product_batch_number or "DEFAULT",
                    expiry_date=item.product_expiry_date,
                    defaults={'quantity': Decimal('0.00')}
                )
                lot.quantity += item.quantity
                lot.save(update_fields=['quantity'])

        order.memo = memo
        order.stocked_at = timezone.now()
        order.stock_posted = True
        order.stock_posted_at = order.stocked_at
        order.status = 'picked'
        order.updated_by = user
        order.save(update_fields=['memo', 'stocked_at', 'stock_posted', 'stock_posted_at', 'status', 'updated_by', 'updated_at'])

        AuditLogService.log(
            action_type='PURCHASE_ORDER_PICKED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"استلام بضاعة أمر مشتريات {order.order_number} بمخزن {order.target_warehouse.name} (إذن إضافة {memo.memo_number})",
            previous_values={'status': 'approved'},
            new_values={'status': 'picked', 'memo_number': memo.memo_number, 'warehouse': order.target_warehouse.name}
        )
        return order

    @staticmethod
    @transaction.atomic
    def invoice_order(order: PurchaseOrder, user):
        """
        Idempotent financial posting for PurchaseOrder (prevents duplicate posting).
        """
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status == 'settled':
            return order
        if order.status not in ['picked', 'approved']:
            raise ValidationError("يجب اعتماد أو استلام البضاعة في المخزن قبل الفوترة في الحسابات.")

        account = VendorAccount.get_or_create_for_supplier(order.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        existing_tx = find_existing_purchase_order_transaction(order, account=account)
        if not existing_tx:
            tx_date = _coerce_local_date(order.order_date)
            new_balance = account.current_balance + order.grand_total
            tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=order,
                transaction_type='credit',
                reason='purchase',
                transaction_date=tx_date,
                due_date=order.due_date or (tx_date + timezone.timedelta(days=account.credit_period_days)),
                credit=order.grand_total,
                debit=Decimal('0.00'),
                running_balance=new_balance,
                description=f"فاتورة مشتريات {order.order_number} ({order.supplier.name})",
                created_by=user
            )
            VendorInstallment.objects.create(
                transaction=tx,
                total_amount=order.grand_total,
                closed_amount=Decimal('0.00'),
                open_amount=order.grand_total,
                due_date=tx.due_date,
                is_settled=False
            )
            account.current_balance = new_balance
            account.last_transaction_date = tx.transaction_date
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])
        else:
            tx = existing_tx
            new_balance = account.current_balance

        order.invoiced_at = order.invoiced_at or timezone.now()
        order.financial_posted = True
        order.financial_posted_at = order.financial_posted_at or order.invoiced_at
        order.status = 'settled'
        order.updated_by = user
        order.save(update_fields=['invoiced_at', 'financial_posted', 'financial_posted_at', 'status', 'updated_by', 'updated_at'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_purchase_order_financial_posted(order, user)

        AuditLogService.log(
            action_type='PURCHASE_ORDER_SETTLED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"ترحيل أمر مشتريات {order.order_number} للحسابات (قيد رقم #{tx.serial} بمبلغ {order.grand_total:,.2f} {_curr()})",
            previous_values={'status': 'picked'},
            new_values={'status': 'settled', 'transaction_serial': tx.serial, 'supplier_balance': str(new_balance), 'reused_existing_tx': bool(existing_tx)}
        )
        return order

    @staticmethod
    @transaction.atomic
    def undo_invoice(order: PurchaseOrder, user):
        """
        Reverts settled invoice atomically with row-level locking:
        1. Locks PurchaseOrder and VendorAccount (select_for_update).
        2. Verifies order is settled and has no active order-linked payments or settled installments.
        3. Marks original active credit VendorTransaction as reversed & closes its open installments.
        4. Posts reversing debit VendorTransaction and reverts supplier balance.
        5. Reverts order status to picked.
        """
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status != 'settled':
            raise ValidationError("لا يمكن إلغاء فاتورة لطلب غير مكتمل الفوترة (Settled).")

        if order.vendor_payments.filter(is_reversed=False).exists():
            raise ValidationError(
                "لا يمكن إلغاء الفاتورة لوجود سندات صرف فعالة مرتبطة بأمر الشراء. يرجى عكس سندات الصرف أولاً."
            )

        account = VendorAccount.get_or_create_for_supplier(order.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)

        # Lock active unreversed credit transaction(s) for this purchase order
        tx = (
            VendorTransaction.objects.select_for_update()
            .filter(purchase_order=order, transaction_type='credit', is_reversed=False)
            .order_by('-id')
            .first()
        )
        if tx:
            if tx.installments.filter(closed_amount__gt=Decimal('0.00')).exists():
                raise ValidationError(
                    "لا يمكن إلغاء الفاتورة لوجود مدفوعات مسجلة ومخصصة لها. يرجى إلغاء تسوية المدفوعات أولاً."
                )

            reversal_amount = tx.credit
            reversal_balance = account.current_balance - reversal_amount
            reversal_tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=order,
                transaction_type='debit',
                reason='adjustment',
                transaction_date=timezone.now().date(),
                credit=Decimal('0.00'),
                debit=reversal_amount,
                running_balance=reversal_balance,
                description=f"إلغاء فاتورة مشتريات {order.order_number}",
                created_by=user,
            )

            tx.is_reversed = True
            tx.reversal_transaction = reversal_tx
            tx.save(update_fields=['is_reversed', 'reversal_transaction'])

            # Close open installments on the reversed invoice so FIFO payments never allocate to it
            tx.installments.filter(is_settled=False).update(
                open_amount=Decimal('0.00'),
                is_settled=True,
            )

            account.current_balance = reversal_balance
            account.save(update_fields=['current_balance', 'updated_at'])

        order.status = 'picked'
        order.invoiced_at = None
        order.financial_posted = False
        order.financial_posted_at = None
        order.updated_by = user
        order.save(update_fields=['status', 'invoiced_at', 'financial_posted', 'financial_posted_at', 'updated_by', 'updated_at'])

        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('purchaseorder', order.pk, user, reason=f"إلغاء فوترة أمر مشتريات {order.order_number}")

        AuditLogService.log(
            action_type='PURCHASE_ORDER_UPDATED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"إلغاء فوترة أمر مشتريات {order.order_number} وإعادة الحالة إلى استلام المخزن (Picked)",
            previous_values={'status': 'settled'},
            new_values={'status': 'picked'}
        )
        return order

    @staticmethod
    @transaction.atomic
    def cancel_order(order: PurchaseOrder, user):
        """Cancels a pending, rejected, or approved order, reversing any submission-posted stock/financials safely."""
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status == 'cancelled':
            raise ValidationError("أمر الشراء ملغي بالفعل.")
        if order.status in ['picked', 'settled']:
            raise ValidationError("لا يمكن إلغاء طلب تم استلامه أو فوترته. يجب استخدام أمر المرتجعات.")
        if order.return_orders.exclude(status__in=['cancelled', 'rejected']).exists():
            raise ValidationError("لا يمكن إلغاء أمر شراء مرتبط بمرتجعات مشتريات فعالة.")

        status_before = order.status
        if order.financial_posted or order.invoiced_at:
            PurchaseOrderService._reverse_financials(
                order, user, reason_text=f"إلغاء فاتورة أمر مشتريات {order.order_number}"
            )
        if order.stock_posted or order.memo_id:
            PurchaseOrderService._reverse_stock(order, user)

        order.status = 'cancelled'
        order.updated_by = user
        order.save(update_fields=['status', 'updated_by', 'updated_at'])

        AuditLogService.log(
            action_type='PURCHASE_ORDER_CANCELLED',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} ({order.supplier.name})",
            description=f"إلغاء أمر مشتريات {order.order_number}",
            previous_values={'status': status_before},
            new_values={'status': 'cancelled'}
        )
        return order

    @staticmethod
    @transaction.atomic
    def split_order(order: PurchaseOrder, split_item_ids_with_qty, user):
        """
        Splits selected items or quantities from an existing unstocked order into a new child order.
        split_item_ids_with_qty: dict of {item_id: split_qty}
        """
        order = PurchaseOrder.objects.select_for_update().get(pk=order.pk)
        if order.status in ['picked', 'settled', 'cancelled'] or order.memo_id is not None or order.financial_posted or order.stock_posted:
            raise ValidationError("لا يمكن فصل طلب تم استلامه بالمخزن أو ترحيله للحسابات أو ملغي.")

        if not split_item_ids_with_qty:
            raise ValidationError("يرجى تحديد الأصناف المراد فصلها.")

        # Create child order
        child_order = PurchaseOrder.objects.create(
            supplier=order.supplier,
            target_warehouse=order.target_warehouse,
            delivery_address=order.delivery_address,
            order_date=order.order_date,
            expected_delivery_date=order.expected_delivery_date,
            due_date=order.due_date,
            delivery_agent=order.delivery_agent,
            delivery_time=order.delivery_time,
            custom_discount_percentage=order.custom_discount_percentage,
            shipping_fees=Decimal('0.00'),
            notes=f"أمر مشتريات منفصل عن الطلب الأصلي {order.order_number}",
            status=order.status if order.status in ['pending', 'approved'] else 'pending',
            is_split=True,
            parent_order=order,
            created_by=user,
            updated_by=user
        )

        child_item_idx = 1
        for item_id, split_qty in split_item_ids_with_qty.items():
            split_qty = Decimal(str(split_qty))
            item = order.items.filter(id=item_id).first()
            if not item or split_qty <= Decimal('0.00'):
                continue

            if split_qty > item.quantity:
                raise ValidationError(f"الكمية المراد فصلها للصنف {item.product.name} أكبر من الكمية المسجلة.")

            # Create line in child order
            PurchaseOrderItem.objects.create(
                order=child_order,
                item_order=child_item_idx,
                product=item.product,
                quantity=split_qty,
                unit_price=item.unit_price,
                product_batch_number=item.product_batch_number,
                product_expiry_date=item.product_expiry_date,
                discount_percentage=item.discount_percentage,
                tax_percentage=item.tax_percentage
            )
            child_item_idx += 1

            # Adjust or remove from parent order
            remaining_qty = item.quantity - split_qty
            if remaining_qty <= Decimal('0.00'):
                item.delete()
            else:
                item.quantity = remaining_qty
                item.save()

        order.is_split = True
        order.save(update_fields=['is_split', 'updated_at'])
        order.recalculate_totals()
        child_order.recalculate_totals()

        AuditLogService.log(
            action_type='PURCHASE_ORDER_SPLIT',
            module='purchases',
            actor=user,
            record_id=order.id,
            record_name=f"{order.order_number} -> {child_order.order_number}",
            description=f"تقسيم أمر مشتريات {order.order_number} وإنشاء أمر مشتريات فرعي {child_order.order_number}",
            new_values={'child_order': child_order.order_number, 'child_grand_total': str(child_order.grand_total)}
        )
        return child_order


class PurchaseReturnOrderService:

    @staticmethod
    def _next_unique_memo_number(base_number: str) -> str:
        candidate = base_number
        suffix = 2
        while InventoryMemo.objects.filter(memo_number=candidate).exists():
            candidate = f"{base_number}-R{suffix}"
            suffix += 1
        return candidate

    @staticmethod
    def _post_stock(return_order: PurchaseReturnOrder, user):
        """
        Idempotent outward stock posting for PurchaseReturnOrder:
        - Locks stocks canonically via InventoryMemoService.lock_stocks_canonical.
        - Verifies qty_available >= qty for every item before deducting.
        - Creates outward InventoryMemo + InventoryMemoItems, decrements qty_on_hand & InventoryLot.
        - Sets return_order.memo, dispatched_at, stock_posted=True, stock_posted_at.
        """
        from inventory.services import InventoryMemoService

        if return_order.stock_posted and return_order.memo_id:
            return return_order.memo

        now_dt = timezone.now()
        items = list(return_order.items.select_related('product'))
        if not items:
            return None

        qty_by_prod = {}
        product_map = {}
        for item in items:
            product_map[item.product_id] = item.product
            qty_by_prod[item.product_id] = qty_by_prod.get(item.product_id, Decimal('0.00')) + item.quantity

        keys = [(return_order.warehouse_id, pid) for pid in qty_by_prod.keys()]
        stocks_map = InventoryMemoService.lock_stocks_canonical(keys, product_map=product_map)

        for pid, needed_qty in sorted(qty_by_prod.items()):
            st = stocks_map[(return_order.warehouse_id, pid)]
            if st.qty_available < needed_qty:
                raise ValidationError(
                    f"الرصيد المتاح من الصنف '{product_map[pid].name}' في مخزن '{return_order.warehouse.name}' غير كافٍ للإرجاع "
                    f"({st.qty_available:,.0f} متاح / {needed_qty:,.0f} مطلوب)."
                )

        memo_number = PurchaseReturnOrderService._next_unique_memo_number(f"MEMO-OUT-RO-{return_order.serial_num}")
        memo = InventoryMemo.objects.create(
            memo_number=memo_number,
            memo_type='outward',
            warehouse=return_order.warehouse,
            statement=f"إذن صرف إرجاع مشتريات #{return_order.order_number} للمورد {return_order.supplier.name}",
            status='applied',
            applied_at=now_dt,
            created_by=user,
        )

        from inventory.services import InventoryLotService

        for item in items:
            st = stocks_map[(return_order.warehouse_id, item.product_id)]
            wac = (st.product_cost if (st.product_cost and st.product_cost > 0) else item.unit_price) or Decimal('0.00')
            st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand - item.quantity)
            st.save(update_fields=['qty_on_hand', 'updated_at'])
            if item.product_batch_number:
                InventoryMemoItem.objects.create(
                    memo=memo,
                    product=item.product,
                    quantity=item.quantity,
                    unit_cost=wac,
                    batch_number=item.product_batch_number,
                    expiry_date=item.product_expiry_date,
                )
                lot = InventoryLot.objects.select_for_update().filter(
                    stock=st, batch_number=item.product_batch_number
                ).first()
                if lot:
                    lot.quantity = max(Decimal('0.00'), lot.quantity - item.quantity)
                    lot.save(update_fields=['quantity'])
            else:
                fefo_slices = InventoryLotService.allocate_fefo_lots(st, item.quantity)
                for sl in fefo_slices:
                    InventoryMemoItem.objects.create(
                        memo=memo,
                        product=item.product,
                        quantity=sl['quantity'],
                        unit_cost=wac,
                        batch_number=sl['batch_number'],
                        expiry_date=sl['expiry_date'],
                    )

        return_order.memo = memo
        return_order.dispatched_at = return_order.dispatched_at or now_dt
        return_order.stock_posted = True
        return_order.stock_posted_at = return_order.stock_posted_at or now_dt
        return_order.save(update_fields=['memo', 'dispatched_at', 'stock_posted', 'stock_posted_at'])
        return memo

    @staticmethod
    def _post_financials(return_order: PurchaseReturnOrder, user):
        """
        Idempotent financial posting for PurchaseReturnOrder:
        - Locks VendorAccount via select_for_update().
        - Creates debit VendorTransaction(purchase_return_order=return_order, reason='purchase_returns').
        - Decrements VendorAccount.current_balance and reconciles open VendorInstallments FIFO.
        - Sets return_order.settled_at, financial_posted=True, financial_posted_at.
        """
        now_dt = timezone.now()
        account = VendorAccount.get_or_create_for_supplier(return_order.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        existing_tx = find_existing_purchase_return_transaction(return_order, account=account)
        if not existing_tx:
            new_balance = account.current_balance - return_order.grand_total
            tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=return_order.purchase_order,
                purchase_return_order=return_order,
                transaction_type='debit',
                reason='purchase_returns',
                transaction_date=return_order.order_date or now_dt.date(),
                credit=Decimal('0.00'),
                debit=return_order.grand_total,
                running_balance=new_balance,
                description=f"إشعار خصم مرتجع مشتريات #{return_order.order_number} ({return_order.supplier.name})",
                created_by=user,
            )
            account.current_balance = new_balance
            account.last_transaction_date = tx.transaction_date
            account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

            if return_order.purchase_order_id:
                remaining_to_deduct = return_order.grand_total
                for inst in VendorInstallment.objects.select_for_update().filter(
                    transaction__purchase_order_id=return_order.purchase_order_id,
                    is_settled=False,
                ).order_by('due_date'):
                    if remaining_to_deduct <= Decimal('0.00'):
                        break
                    inst_rem = inst.open_amount
                    if remaining_to_deduct >= inst_rem:
                        inst.closed_amount = inst.total_amount
                        inst.open_amount = Decimal('0.00')
                        inst.is_settled = True
                        remaining_to_deduct -= inst_rem
                    else:
                        inst.closed_amount += remaining_to_deduct
                        inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                        remaining_to_deduct = Decimal('0.00')
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
        else:
            tx = existing_tx

        return_order.settled_at = return_order.settled_at or now_dt
        return_order.financial_posted = True
        return_order.financial_posted_at = return_order.financial_posted_at or now_dt
        return_order.save(update_fields=['settled_at', 'financial_posted', 'financial_posted_at'])
        stock_cost_val = None
        if return_order.memo_id:
            stock_cost_val = sum(
                (Decimal(str(mi.quantity)) * Decimal(str(mi.unit_cost or '0')) for mi in return_order.memo.items.all()),
                Decimal('0.00'),
            )
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.on_purchase_return_financial_posted(return_order, user, stock_cost_value=stock_cost_val)
        from treasury.services import TreasuryService
        TreasuryService.sync_vendor_due_balances(
            account,
            legacy_debit_delta=return_order.grand_total if not return_order.purchase_order_id else Decimal('0.00'),
        )
        return tx

    @staticmethod
    def _restore_memo_lots(return_order: PurchaseReturnOrder, items, stocks_map, wh_id):
        """
        Restore exact InventoryLot quantities previously deducted by a PurchaseReturnOrder.
        Uses `return_order.memo.items` as the authoritative record of explicit + FEFO slices
        (falling back to `item.product_batch_number` only when no memo exists).
        """
        from inventory.services import InventoryLotService

        if return_order.memo_id:
            memo_batched = list(
                return_order.memo.items.filter(batch_number__gt='').select_related('product')
            )
            if memo_batched:
                by_prod = {}
                for mi in memo_batched:
                    by_prod.setdefault(mi.product_id, []).append(mi)
                for pid, mi_list in sorted(by_prod.items()):
                    st = stocks_map.get((wh_id, pid))
                    if st is None:
                        st = InventoryStock.objects.select_for_update().filter(
                            warehouse_id=wh_id, product_id=pid
                        ).first()
                    if st is not None:
                        InventoryLotService.restore_fefo_lots(st, mi_list)
                return

        for item in items:
            if item.product_batch_number:
                st = stocks_map.get((wh_id, item.product_id))
                if st is not None:
                    InventoryLotService.restore_fefo_lots(
                        st,
                        [{
                            'batch_number': item.product_batch_number,
                            'expiry_date': item.product_expiry_date,
                            'quantity': item.quantity,
                        }],
                    )

    @staticmethod
    def _reverse_stock(return_order: PurchaseReturnOrder, user):
        """
        Idempotent outward stock reversal for PurchaseReturnOrder:
        - Restores qty_on_hand & exact InventoryLot slices (explicit + FEFO) to the warehouse.
        - Marks memo reversed and clears stock_posted flags.
        """
        from inventory.services import InventoryMemoService

        if not return_order.stock_posted and not return_order.memo_id:
            return False

        items = list(return_order.items.select_related('product'))
        wh_id = return_order.memo.warehouse_id if return_order.memo_id else return_order.warehouse_id
        product_map = {item.product_id: item.product for item in items}
        keys = {(wh_id, item.product_id) for item in items}
        if return_order.memo_id:
            for mi in return_order.memo.items.select_related('product'):
                product_map.setdefault(mi.product_id, mi.product)
                keys.add((wh_id, mi.product_id))
        stocks_map = InventoryMemoService.lock_stocks_canonical(keys, product_map=product_map)

        for item in items:
            st = stocks_map[(wh_id, item.product_id)]
            st.qty_on_hand += item.quantity
            st.save(update_fields=['qty_on_hand', 'updated_at'])

        PurchaseReturnOrderService._restore_memo_lots(return_order, items, stocks_map, wh_id)

        if return_order.memo_id:
            memo = return_order.memo
            memo.status = 'reversed'
            memo.save(update_fields=['status'])

        return_order.memo = None
        return_order.dispatched_at = None
        return_order.stock_posted = False
        return_order.stock_posted_at = None
        return_order.save(update_fields=['memo', 'dispatched_at', 'stock_posted', 'stock_posted_at'])
        return True

    @staticmethod
    def _reverse_financials(return_order: PurchaseReturnOrder, user, reason_text: str = ""):
        """
        Idempotent financial reversal for PurchaseReturnOrder:
        - Marks original debit VendorTransaction as reversed, posts compensating credit transaction.
        - Restores VendorAccount.current_balance and parent PO VendorInstallments.
        - Clears financial_posted flags.
        """
        account = VendorAccount.get_or_create_for_supplier(return_order.supplier)
        account = VendorAccount.objects.select_for_update().get(pk=account.pk)
        orig_tx = find_existing_purchase_return_transaction(return_order, account=account)
        if orig_tx is None and not return_order.financial_posted and not return_order.settled_at:
            return False

        rev_amount = orig_tx.debit if orig_tx else return_order.grand_total
        if rev_amount > Decimal('0.00'):
            new_balance = account.current_balance + rev_amount
            reversal_tx = VendorTransaction.objects.create(
                account=account,
                purchase_order=return_order.purchase_order,
                purchase_return_order=return_order,
                transaction_type='credit',
                reason='adjustment',
                transaction_date=timezone.now().date(),
                credit=rev_amount,
                debit=Decimal('0.00'),
                running_balance=new_balance,
                description=reason_text or f"عكس إشعار خصم مرتجع مشتريات #{return_order.order_number}",
                created_by=user,
            )
            if orig_tx:
                orig_tx = VendorTransaction.objects.select_for_update().get(pk=orig_tx.pk)
                orig_tx.is_reversed = True
                orig_tx.reversal_transaction = reversal_tx
                orig_tx.save(update_fields=['is_reversed', 'reversal_transaction'])

            account.current_balance = new_balance
            account.save(update_fields=['current_balance', 'updated_at'])

            if return_order.purchase_order_id:
                rem_restore = rev_amount
                for inst in VendorInstallment.objects.select_for_update().filter(
                    transaction__purchase_order_id=return_order.purchase_order_id,
                    closed_amount__gt=Decimal('0.00'),
                ).order_by('-due_date'):
                    if rem_restore <= Decimal('0.00'):
                        break
                    reducible = min(inst.closed_amount, rem_restore)
                    inst.closed_amount -= reducible
                    inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                    rem_restore -= reducible

        return_order.settled_at = None
        return_order.financial_posted = False
        return_order.financial_posted_at = None
        return_order.save(update_fields=['settled_at', 'financial_posted', 'financial_posted_at'])
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('purchasereturnorder', return_order.pk, user, reason=reason_text or f"عكس مرتجع مشتريات {return_order.order_number}")
        from treasury.services import TreasuryService
        TreasuryService.sync_vendor_due_balances(account)
        return True

    @staticmethod
    @transaction.atomic
    def create_return_order(supplier=None, warehouse=None, order_date=None, items_data=None, user=None,
                            purchase_order=None, delivery_agent="", delivery_time="", notes="", **kwargs):
        """
        Creates a new purchase return order with line items.
        Respects PurchaseSettings.require_manager_approval, purchases:returns/approve,
        apply_stock_on_submission, and apply_financial_on_submission.
        """
        from master_data.models import PurchaseSettings
        from accounts.permissions import has_perm_or_admin

        supplier = supplier or kwargs.get('vendor')
        warehouse = warehouse or kwargs.get('target_warehouse')
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في أمر إرجاع المشتريات.")

        if purchase_order:
            parent_order = PurchaseOrder.objects.select_for_update().get(pk=purchase_order.pk)
            if parent_order.status not in ['approved', 'picked', 'settled']:
                raise ValidationError(f"لا يمكن إنشاء مرتجع لأمر شراء بحالة '{parent_order.get_status_display()}'.")
            if supplier and supplier.pk != parent_order.supplier_id:
                raise ValidationError("المورد لا يطابق مورد أمر الشراء الأصلي.")
            supplier = parent_order.supplier
            if not warehouse:
                warehouse = parent_order.target_warehouse
        else:
            parent_order = None

        if not warehouse or not warehouse.is_active:
            raise ValidationError("مخزن الصرف للإرجاع المحدد غير صالح أو معطل.")

        for itm in items_data:
            p = itm['product']
            q = parse_positive_integer_quantity(itm.get('quantity'), item_label=p.name)
            itm['quantity'] = q

        pur_settings = PurchaseSettings.get_settings()
        is_super = bool(user and (user.is_superuser or getattr(user, 'is_super_admin', False)))
        is_approver = is_super or (bool(user) and has_perm_or_admin(user, 'purchases:returns/approve'))
        require_approval = bool(getattr(pur_settings, 'require_manager_approval', False))
        apply_stock_on_sub = bool(getattr(pur_settings, 'apply_stock_on_submission', False))
        apply_fin_on_sub = bool(getattr(pur_settings, 'apply_financial_on_submission', False))
        needs_approval = require_approval and not is_approver
        policy_snapshot = {
            'apply_stock_on_submission': apply_stock_on_sub,
            'apply_financial_on_submission': apply_fin_on_sub,
            'require_manager_approval': require_approval,
        }

        now_dt = timezone.now()
        return_order = PurchaseReturnOrder.objects.create(
            supplier=supplier,
            warehouse=warehouse,
            purchase_order=parent_order,
            order_date=order_date or now_dt.date(),
            delivery_agent=delivery_agent,
            delivery_time=delivery_time,
            notes=notes,
            created_by=user,
            updated_by=user,
            status='pending' if needs_approval else 'settled',
            approved_by=None if needs_approval else user,
            approved_at=None if needs_approval else now_dt,
            dispatched_at=None,
            settled_at=None,
            stock_posted=False,
            financial_posted=False,
            posting_policy_snapshot=policy_snapshot,
        )

        for idx, itm in enumerate(items_data, start=1):
            qty = Decimal(str(itm['quantity']))
            if qty <= Decimal('0.00'):
                raise ValidationError("الكمية المرتجعة يجب أن تكون أكبر من الصفر.")

            orig_item = None
            if parent_order:
                orig_item_id = itm.get('original_item_id') or getattr(itm.get('original_item'), 'id', None)
                if orig_item_id:
                    orig_item = parent_order.items.select_for_update().filter(id=orig_item_id).first()
                if not orig_item:
                    orig_item = parent_order.items.select_for_update().filter(product=itm['product']).first()

                if orig_item:
                    from django.db.models import Sum
                    returned_so_far = PurchaseReturnOrderItem.objects.filter(
                        return_order__purchase_order=parent_order,
                        original_item=orig_item
                    ).exclude(return_order__status__in=['cancelled', 'rejected']).aggregate(s=Sum('quantity'))['s'] or Decimal('0.00')

                    returnable_qty = orig_item.quantity - returned_so_far
                    if qty > returnable_qty:
                        raise ValidationError(
                            f"الكمية المرتجعة للصنف '{orig_item.product.name}' ({qty:,.0f}) تتجاوز الكمية المتاحة للإرجاع ({returnable_qty:,.0f}). "
                            f"(الكمية الأصلية: {orig_item.quantity:,.0f}، المرتجع سابقاً: {returned_so_far:,.0f})"
                        )

            disc_pct = Decimal(str(itm.get('discount_percentage', 0)))
            disc_amt = Decimal('0.00')
            if orig_item:
                disc_pct = orig_item.discount_percentage or Decimal('0.00')
                if disc_pct <= Decimal('0.00') and (orig_item.discount_amount or Decimal('0.00')) > Decimal('0.00') and orig_item.quantity > Decimal('0.00'):
                    disc_amt = ((orig_item.discount_amount * qty) / orig_item.quantity).quantize(Decimal('0.01'))

            tax_pct = Decimal(str(itm.get('tax_percentage', 0)))
            if tax_pct < Decimal('0.00') or tax_pct > Decimal('100.00'):
                raise ValidationError(f"نسبة الضريبة للصنف '{itm['product'].name}' يجب أن تكون بين 0% و 100%.")

            PurchaseReturnOrderItem.objects.create(
                return_order=return_order,
                original_item=orig_item,
                item_order=idx,
                product=itm['product'],
                quantity=qty,
                unit_price=orig_item.unit_price if orig_item else Decimal(str(itm['unit_price'])),
                product_batch_number=itm.get('batch_number', ''),
                product_expiry_date=itm.get('expiry_date') or None,
                discount_percentage=disc_pct,
                discount_amount=disc_amt,
                tax_percentage=tax_pct
            )

        return_order.recalculate_totals()

        if not needs_approval:
            PurchaseReturnOrderService._post_stock(return_order, user)
            PurchaseReturnOrderService._post_financials(return_order, user)
        else:
            if apply_stock_on_sub:
                PurchaseReturnOrderService._post_stock(return_order, user)
            if apply_fin_on_sub:
                PurchaseReturnOrderService._post_financials(return_order, user)

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=return_order,
            action='submitted',
            actor=user,
            status_before='',
            status_after=return_order.status,
            reason="إنشاء مرتجع مشتريات بانتظار اعتماد الإدارة" if needs_approval else "إنشاء وتنفيذ مرتجع المشتريات مباشرة في المخزن والحسابات"
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_CREATED',
            module='purchases',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.supplier.name})",
            description=f"إنشاء أمر إرجاع مشتريات {return_order.order_number} للمورد {return_order.supplier.name} بقيمة {return_order.grand_total:,.2f} {_curr()}",
            new_values={
                'order_number': return_order.order_number,
                'supplier': return_order.supplier.name,
                'warehouse': return_order.warehouse.name,
                'grand_total': str(return_order.grand_total),
                'status': return_order.status,
            }
        )
        return return_order

    @staticmethod
    @transaction.atomic
    def update_return_order(return_order: PurchaseReturnOrder, items_data, user, warehouse=None, order_date=None, delivery_agent=None, delivery_time=None, notes=None):
        """
        Net-delta editing for a PurchaseReturnOrder (non-cancelled, non-rejected):
        - Validates returnable quantities against parent PurchaseOrder excluding this return order
        - Reconciles outward stock & lots via net delta (canonical locking)
        - Syncs linked InventoryMemo, VendorAccount, VendorTransaction & VendorInstallments
        - Logs structured diff to ApprovalAuditLog & SecurityAuditLog
        """
        import re
        from django.db.models import Sum
        from inventory.services import InventoryMemoService

        return_order = PurchaseReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        if return_order.status in ('cancelled', 'rejected'):
            raise ValidationError("لا يمكن تعديل مرتجع مشتريات ملغى أو مرفوض.")
        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في مرتجع المشتريات.")

        parent_order = (
            PurchaseOrder.objects.select_for_update().get(pk=return_order.purchase_order_id)
            if return_order.purchase_order_id else None
        )
        new_wh = warehouse or return_order.warehouse
        if not new_wh or not new_wh.is_active:
            raise ValidationError("المخزن المحدد غير صالح أو معطل.")

        old_wh = return_order.warehouse
        old_grand_total = return_order.grand_total
        was_stocked = bool(return_order.stock_posted) or bool(return_order.memo_id) or return_order.status in ('delivered', 'settled')
        was_settled = bool(return_order.financial_posted) or (return_order.status == 'settled')

        old_items = list(return_order.items.select_related('product', 'original_item'))
        product_map = {oi.product_id: oi.product for oi in old_items}
        old_qty_by_prod = {}
        old_lot_qty = {}
        for oi in old_items:
            old_qty_by_prod[oi.product_id] = old_qty_by_prod.get(oi.product_id, Decimal('0.00')) + oi.quantity
            if oi.product_batch_number:
                lk = (oi.product_id, oi.product_batch_number.strip())
                old_lot_qty[lk] = old_lot_qty.get(lk, Decimal('0.00')) + oi.quantity

        normalized_items = []
        new_qty_by_prod = {}
        new_lot_qty = {}
        qty_by_orig_item = {}

        for idx, itm in enumerate(items_data, start=1):
            product = itm['product']
            product_map[product.id] = product
            qty = parse_positive_integer_quantity(itm.get('quantity'), item_label=product.name)
            unit_price = Decimal(str(itm.get('unit_price', 0)))
            if unit_price < Decimal('0.00'):
                raise ValidationError(f"سعر الوحدة للصنف '{product.name}' لا يمكن أن يكون سالباً.")
            tax_pct = Decimal(str(itm.get('tax_percentage', 0)))
            batch = (itm.get('batch_number') or '').strip()
            expiry = itm.get('expiry_date') or None

            orig_item = None
            if parent_order:
                orig_item_id = itm.get('original_item_id') or getattr(itm.get('original_item'), 'id', None)
                if orig_item_id:
                    orig_item = parent_order.items.select_for_update().filter(id=orig_item_id).first()
                if not orig_item:
                    orig_item = parent_order.items.select_for_update().filter(product=product).first()
                if orig_item:
                    # Decision 2: Linked Purchase Returns lock price & tax to the original Purchase Order item
                    unit_price = orig_item.unit_price
                    existing_ret_item = next((oi for oi in old_items if oi.original_item_id == orig_item.id), None)
                    if 'tax_percentage' in itm or existing_ret_item is None:
                        tax_pct = orig_item.tax_percentage
                    else:
                        tax_pct = existing_ret_item.tax_percentage
                    qty_by_orig_item[orig_item.id] = qty_by_orig_item.get(orig_item.id, Decimal('0.00')) + qty
                    other_returned = PurchaseReturnOrderItem.objects.filter(
                        return_order__purchase_order=parent_order,
                        original_item=orig_item,
                    ).exclude(return_order=return_order).exclude(
                        return_order__status__in=['cancelled', 'rejected']
                    ).aggregate(s=Sum('quantity'))['s'] or Decimal('0.00')
                    max_returnable = orig_item.quantity - other_returned
                    if qty_by_orig_item[orig_item.id] > max_returnable:
                        raise ValidationError(
                            f"الكمية المرتجعة للصنف '{product.name}' ({qty_by_orig_item[orig_item.id]:,.0f}) "
                            f"تتجاوز الكمية المتاحة للإرجاع ({max_returnable:,.0f})."
                        )

            new_qty_by_prod[product.id] = new_qty_by_prod.get(product.id, Decimal('0.00')) + qty
            if batch:
                lk = (product.id, batch)
                new_lot_qty[lk] = new_lot_qty.get(lk, Decimal('0.00')) + qty

            disc_pct = Decimal(str(itm.get('discount_percentage', 0)))
            disc_amt = Decimal('0.00')
            if orig_item:
                disc_pct = orig_item.discount_percentage or Decimal('0.00')
                if disc_pct <= Decimal('0.00') and (orig_item.discount_amount or Decimal('0.00')) > Decimal('0.00') and orig_item.quantity > Decimal('0.00'):
                    disc_amt = ((orig_item.discount_amount * qty) / orig_item.quantity).quantize(Decimal('0.01'))

            normalized_items.append({
                'original_item': orig_item,
                'item_order': idx,
                'product': product,
                'quantity': qty,
                'unit_price': unit_price,
                'batch_number': batch,
                'expiry_date': expiry,
                'discount_percentage': disc_pct,
                'discount_amount': disc_amt,
                'tax_percentage': tax_pct,
            })

        # Net-delta stock reconciliation (purchase return is outward: +old_qty on old_wh, -new_qty on new_wh)
        net_stock_deltas = {}
        stocks_map = {}
        if was_stocked and old_wh:
            for pid, q in old_qty_by_prod.items():
                net_stock_deltas[(old_wh.id, pid)] = net_stock_deltas.get((old_wh.id, pid), Decimal('0.00')) + q
            for pid, q in new_qty_by_prod.items():
                net_stock_deltas[(new_wh.id, pid)] = net_stock_deltas.get((new_wh.id, pid), Decimal('0.00')) - q

            if net_stock_deltas:
                stocks_map = InventoryMemoService.lock_stocks_canonical(
                    net_stock_deltas.keys(), product_map=product_map
                )
                for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                    if delta < Decimal('0.00'):
                        st = stocks_map[(wh_id, pid)]
                        if st.qty_available < abs(delta):
                            raise ValidationError(
                                f"الرصيد المتاح من الصنف '{product_map[pid].name}' بالمخزن ({st.qty_available:,.0f}) "
                                f"غير كافٍ لزيادة الكمية المرتجعة بمقدار ({abs(delta):,.0f})."
                            )

        # Update header & items
        return_order.warehouse = new_wh
        if order_date is not None:
            return_order.order_date = order_date
        if delivery_agent is not None:
            return_order.delivery_agent = delivery_agent
        if delivery_time is not None:
            return_order.delivery_time = delivery_time
        if notes is not None:
            return_order.notes = notes
        return_order.updated_by = user
        return_order.save(update_fields=[
            'warehouse', 'order_date', 'delivery_agent', 'delivery_time', 'notes', 'updated_by', 'updated_at'
        ])

        return_order.items.all().delete()
        for itm in normalized_items:
            PurchaseReturnOrderItem.objects.create(
                return_order=return_order,
                original_item=itm['original_item'],
                item_order=itm['item_order'],
                product=itm['product'],
                quantity=itm['quantity'],
                unit_price=itm['unit_price'],
                product_batch_number=itm['batch_number'],
                product_expiry_date=itm['expiry_date'],
                discount_percentage=itm.get('discount_percentage', Decimal('0.00')),
                discount_amount=itm.get('discount_amount', Decimal('0.00')),
                tax_percentage=itm['tax_percentage'],
            )
        return_order.recalculate_totals()

        # Apply net stock & lot deltas (restore exact prior explicit + FEFO slices, then re-allocate)
        if was_stocked and old_wh:
            from inventory.services import InventoryLotService

            # 1. Restore all previously deducted explicit & FEFO lots from existing memo before rebuilding
            old_memo_wh_id = return_order.memo.warehouse_id if return_order.memo_id else old_wh.id
            PurchaseReturnOrderService._restore_memo_lots(return_order, old_items, stocks_map, old_memo_wh_id)

            # 2. Apply net-delta qty_on_hand changes (WAC untouched)
            for (wh_id, pid), delta in sorted(net_stock_deltas.items()):
                if delta == Decimal('0.00'):
                    continue
                st = stocks_map[(wh_id, pid)]
                st.qty_on_hand = max(Decimal('0.00'), st.qty_on_hand + delta)
                st.save(update_fields=['qty_on_hand', 'updated_at'])

            # 3. Allocate explicit batches & FEFO slices for updated return items on new_wh
            new_memo_slices = []
            for itm in return_order.items.select_related('product'):
                st = stocks_map.get((new_wh.id, itm.product_id))
                if st is None:
                    st = InventoryStock.objects.select_for_update().get(
                        warehouse=new_wh, product=itm.product
                    )
                wac = (st.product_cost if (st.product_cost and st.product_cost > 0) else itm.unit_price) or Decimal('0.00')
                if itm.product_batch_number:
                    lot = InventoryLot.objects.select_for_update().filter(
                        stock=st, batch_number=itm.product_batch_number
                    ).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity - itm.quantity)
                        lot.save(update_fields=['quantity'])
                    new_memo_slices.append({
                        'product': itm.product,
                        'quantity': itm.quantity,
                        'unit_cost': wac,
                        'batch_number': itm.product_batch_number,
                        'expiry_date': itm.product_expiry_date,
                    })
                else:
                    fefo_slices = InventoryLotService.allocate_fefo_lots(st, itm.quantity)
                    for sl in fefo_slices:
                        new_memo_slices.append({
                            'product': itm.product,
                            'quantity': sl['quantity'],
                            'unit_cost': wac,
                            'batch_number': sl['batch_number'],
                            'expiry_date': sl['expiry_date'],
                        })

            if return_order.memo:
                return_order.memo.warehouse = new_wh
                return_order.memo.save(update_fields=['warehouse'])
                return_order.memo.items.all().delete()
                for sl in new_memo_slices:
                    InventoryMemoItem.objects.create(
                        memo=return_order.memo,
                        product=sl['product'],
                        quantity=sl['quantity'],
                        unit_cost=sl['unit_cost'],
                        batch_number=sl['batch_number'],
                        expiry_date=sl['expiry_date'],
                    )

        # Reconcile VendorAccount, VendorTransaction & VendorInstallments
        if was_settled:
            account = VendorAccount.get_or_create_for_supplier(return_order.supplier)
            account = VendorAccount.objects.select_for_update().get(pk=account.pk)
            balance_delta = old_grand_total - return_order.grand_total
            if balance_delta != Decimal('0.00'):
                account.current_balance += balance_delta
                account.last_transaction_date = timezone.now().date()
                account.save(update_fields=['current_balance', 'last_transaction_date', 'updated_at'])

            tx = find_existing_purchase_return_transaction(return_order, account=account)
            if tx:
                tx.debit = return_order.grand_total
                tx.running_balance = account.current_balance
                tx.save(update_fields=['debit', 'running_balance'])
                from treasury.services import TreasuryService
                TreasuryService.recalculate_vendor_account_ledger(account)

            if parent_order and balance_delta != Decimal('0.00'):
                if balance_delta < Decimal('0.00'):
                    rem = abs(balance_delta)
                    for inst in VendorInstallment.objects.select_for_update().filter(
                        transaction__purchase_order=parent_order, is_settled=False
                    ).order_by('due_date'):
                        if rem <= Decimal('0.00'):
                            break
                        take = min(inst.open_amount, rem)
                        inst.closed_amount += take
                        inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                        inst.is_settled = (inst.open_amount == Decimal('0.00'))
                        inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                        rem -= take
                else:
                    rem = balance_delta
                    for inst in VendorInstallment.objects.select_for_update().filter(
                        transaction__purchase_order=parent_order, closed_amount__gt=Decimal('0.00')
                    ).order_by('-due_date'):
                        if rem <= Decimal('0.00'):
                            break
                        reopen = min(inst.closed_amount, rem)
                        inst.closed_amount -= reopen
                        inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                        inst.is_settled = (inst.open_amount == Decimal('0.00'))
                        inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                        rem -= reopen

            from treasury.services import TreasuryService
            TreasuryService.sync_vendor_due_balances(
                account,
                legacy_debit_delta=max(Decimal('0.00'), return_order.grand_total - old_grand_total) if not return_order.purchase_order_id else Decimal('0.00'),
            )
            from accounting.erp_integration import ERPAccountingBridge
            ERPAccountingBridge.reverse_source_journals(
                'purchasereturnorder', return_order.pk, user, reason=f"تعديل مرتجع مشتريات {return_order.order_number}"
            )
            stock_cost_val = None
            if return_order.memo_id:
                stock_cost_val = sum(
                    (Decimal(str(mi.quantity)) * Decimal(str(mi.unit_cost or '0')) for mi in return_order.memo.items.all()),
                    Decimal('0.00'),
                )
            ERPAccountingBridge.on_purchase_return_financial_posted(return_order, user, stock_cost_value=stock_cost_val)

        changes = []
        if old_wh and old_wh.id != new_wh.id:
            changes.append({'field': 'المخزن', 'old': old_wh.name, 'new': new_wh.name})
        if old_grand_total != return_order.grand_total:
            changes.append({'field': 'إجمالي المرتجع', 'old': f"{old_grand_total:,.2f} {_curr()}", 'new': f"{return_order.grand_total:,.2f} {_curr()}"})
        for pid in sorted(set(old_qty_by_prod.keys()) | set(new_qty_by_prod.keys())):
            oq = old_qty_by_prod.get(pid, Decimal('0.00'))
            nq = new_qty_by_prod.get(pid, Decimal('0.00'))
            if oq != nq:
                changes.append({'field': f"صنف: {product_map[pid].name}", 'old': f"{oq:,.0f}", 'new': f"{nq:,.0f}"})

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=return_order,
            action='edited_by_manager',
            actor=user,
            status_before=return_order.status,
            status_after=return_order.status,
            reason=f"تعديل مرتجع المشتريات ({len(changes)} تغيير)",
            changes=changes,
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_UPDATED',
            module='purchases',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.supplier.name})",
            description=f"تعديل أمر إرجاع مشتريات {return_order.order_number} بإجمالي {return_order.grand_total:,.2f} {_curr()}",
            previous_values={'grand_total': str(old_grand_total)},
            new_values={'grand_total': str(return_order.grand_total), 'changes': changes},
        )
        return return_order

    @staticmethod
    @transaction.atomic
    def approve_return_order(return_order: PurchaseReturnOrder, user):
        """
        Approves a pending/rejected PurchaseReturnOrder and idempotently posts any unposted
        stock and financial effects ('settled').
        """
        from accounts.permissions import can_user_access_object, has_perm_or_admin
        from activities.models import ApprovalAuditLog

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status not in ('pending', 'rejected'):
            raise ValidationError(f"لا يمكن اعتماد مرتجع بحالة: {locked_order.get_status_display()}")

        if not has_perm_or_admin(user, 'purchases:returns/approve'):
            raise ValidationError("ليس لديك صلاحية اعتماد مرتجعات المشتريات.")

        if not can_user_access_object(user, locked_order, 'approve'):
            raise ValidationError("غير مصرح لك باعتماد أمر الإرجاع خارج نطاق صلاحياتك.")

        status_before = locked_order.status
        now_dt = timezone.now()

        PurchaseReturnOrderService._post_stock(locked_order, user)
        tx = PurchaseReturnOrderService._post_financials(locked_order, user)

        locked_order.status = 'settled'
        locked_order.approved_by = user
        locked_order.approved_at = now_dt
        locked_order.rejection_reason = ""
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'approved_by', 'approved_at', 'rejection_reason', 'updated_by', 'updated_at'])

        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=locked_order,
            action='approved',
            actor=user,
            status_before=status_before,
            status_after='settled',
            reason="اعتماد وصرف وترحيل تلقائي لمرتجع المشتريات",
            changes=[{'field': 'الحالة', 'old': 'قيد الانتظار', 'new': 'تم الترحيل للحسابات'}],
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_APPROVED',
            module='purchases',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.supplier.name})",
            description=f"اعتماد وترحيل تلقائي لأمر إرجاع مشتريات {locked_order.order_number}",
            previous_values={'status': status_before},
            new_values={'status': 'settled', 'transaction_serial': tx.serial if tx else None}
        )
        return locked_order

    @staticmethod
    @transaction.atomic
    def reject_return_order(return_order: PurchaseReturnOrder, user, rejection_reason=""):
        """Rejects a pending purchase return order and safely reverses any submission-posted effects."""
        from activities.models import ApprovalAuditLog

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status != 'pending':
            raise ValidationError(f"لا يمكن رفض مرتجع بحالة: {locked_order.get_status_display()}")

        status_before = locked_order.status
        if locked_order.financial_posted or locked_order.settled_at:
            PurchaseReturnOrderService._reverse_financials(
                locked_order, user, reason_text=f"عكس إشعار خصم مرتجع مشتريات مرفوض #{locked_order.order_number}"
            )
        if locked_order.stock_posted or locked_order.memo_id:
            PurchaseReturnOrderService._reverse_stock(locked_order, user)

        locked_order.status = 'rejected'
        locked_order.rejection_reason = rejection_reason
        locked_order.approved_by = user
        locked_order.approved_at = timezone.now()
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'rejection_reason', 'approved_by', 'approved_at', 'updated_by', 'updated_at'])

        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=locked_order,
            action='rejected',
            actor=user,
            status_before=status_before,
            status_after='rejected',
            reason=rejection_reason or "رفض أمر إرجاع المشتريات",
            changes=[{'field': 'الحالة', 'old': 'قيد الانتظار', 'new': 'مرفوض'}],
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_REJECTED',
            module='purchases',
            actor=user,
            record_id=locked_order.id,
            record_name=f"{locked_order.order_number} ({locked_order.supplier.name})",
            description=f"رفض أمر إرجاع مشتريات {locked_order.order_number}: {rejection_reason}",
            previous_values={'status': status_before},
            new_values={'status': 'rejected', 'rejection_reason': rejection_reason}
        )
        return locked_order

    @staticmethod
    @transaction.atomic
    def resubmit_return_order(return_order: PurchaseReturnOrder, user):
        """Resubmits a rejected purchase return order with fresh policy snapshot."""
        from master_data.models import PurchaseSettings
        from activities.models import ApprovalAuditLog

        locked_order = return_order.__class__.objects.select_for_update().get(pk=return_order.pk)
        if locked_order.status != 'rejected':
            raise ValidationError("لا يمكن إعادة تقديم أمر المرتجع إلا إذا كان في حالة مرفوض.")
        if locked_order.stock_posted or locked_order.financial_posted:
            raise ValidationError("تعذر إعادة التقديم لوجود ترحيل مخزني أو مالي غير معكوس على المرتجع.")

        pur_settings = PurchaseSettings.get_settings()
        apply_stock_on_sub = bool(getattr(pur_settings, 'apply_stock_on_submission', False))
        apply_fin_on_sub = bool(getattr(pur_settings, 'apply_financial_on_submission', False))
        require_approval = bool(getattr(pur_settings, 'require_manager_approval', False))

        status_before = locked_order.status
        locked_order.status = 'pending'
        locked_order.rejection_reason = ""
        locked_order.posting_policy_snapshot = {
            'apply_stock_on_submission': apply_stock_on_sub,
            'apply_financial_on_submission': apply_fin_on_sub,
            'require_manager_approval': require_approval,
        }
        locked_order.updated_by = user
        locked_order.save(update_fields=['status', 'rejection_reason', 'posting_policy_snapshot', 'updated_by', 'updated_at'])

        if apply_stock_on_sub:
            PurchaseReturnOrderService._post_stock(locked_order, user)
        if apply_fin_on_sub:
            PurchaseReturnOrderService._post_financials(locked_order, user)

        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=locked_order,
            action='resubmitted',
            actor=user,
            status_before=status_before,
            status_after='pending',
            reason="إعادة تقديم مرتجع المشتريات للاعتماد",
        )
        return locked_order

    @staticmethod
    @transaction.atomic
    def deliver_return_order(return_order: PurchaseReturnOrder, user):
        """
        Physical Dispatch / Unstocking from warehouse:
        1. Verifies that warehouse holds sufficient stock on hand.
        2. Generates an outward Warehouse Memo (إذن صرف مخزن).
        3. Decrements InventoryStock qty_on_hand.
        4. Decrements InventoryLot batch if tracked.
        5. Transitions status to delivered (خرج من المخزن).
        """
        return_order = PurchaseReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        if return_order.status not in ['approved', 'pending']:
            raise ValidationError(f"لا يمكن صرف بضاعة لمرتجع بحالة: {return_order.get_status_display()}")

        memo = PurchaseReturnOrderService._post_stock(return_order, user)
        return_order.status = 'delivered'
        return_order.updated_by = user
        return_order.save(update_fields=['status', 'updated_by', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=return_order,
            action='status_changed',
            actor=user,
            status_before='approved',
            status_after='delivered',
            reason=f"صرف بضاعة المرتجع من مخزن {return_order.warehouse.name} (إذن صرف {memo.memo_number})",
            changes=[{'field': 'الحالة', 'old': 'معتمد', 'new': 'خرج من المخزن'}],
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_DELIVERED',
            module='purchases',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.supplier.name})",
            description=f"صرف مرتجع مشتريات {return_order.order_number} من مخزن {return_order.warehouse.name} (إذن صرف {memo.memo_number})",
            previous_values={'status': 'approved'},
            new_values={'status': 'delivered', 'memo_number': memo.memo_number}
        )
        return return_order

    @staticmethod
    @transaction.atomic
    def settle_return_order(return_order: PurchaseReturnOrder, user):
        """
        Financial Settlement / Debit Note:
        1. Ensures goods were physically dispatched (status='delivered').
        2. Posts a double-entry Debit Note in VendorTransaction.
        3. Decrements supplier payable debt balance in VendorAccount.
        4. Reconciles open vendor installments if parent order is linked.
        5. Transitions status to settled.
        """
        return_order = PurchaseReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        if return_order.status == 'settled':
            return return_order
        if return_order.status != 'delivered':
            raise ValidationError("يجب صرف البضاعة من المخزن أولاً (Delivered) قبل الترحيل للحسابات.")

        tx = PurchaseReturnOrderService._post_financials(return_order, user)
        account = VendorAccount.get_or_create_for_supplier(return_order.supplier)
        new_balance = account.current_balance
        return_order.status = 'settled'
        return_order.updated_by = user
        return_order.save(update_fields=['status', 'updated_by', 'updated_at'])
        from treasury.services import TreasuryService
        TreasuryService.sync_vendor_due_balances(account)

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=return_order,
            action='status_changed',
            actor=user,
            status_before='delivered',
            status_after='settled',
            reason=f"ترحيل مرتجع المشتريات للحسابات (إشعار خصم #{tx.serial} بمبلغ {return_order.grand_total:,.2f} {_curr()})",
            changes=[{'field': 'الحالة', 'old': 'خرج من المخزن', 'new': 'تم الترحيل للحسابات'}],
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_SETTLED',
            module='purchases',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.supplier.name})",
            description=f"ترحيل مرتجع مشتريات {return_order.order_number} للحسابات (إشعار خصم #{tx.serial} بمبلغ {return_order.grand_total:,.2f} {_curr()})",
            previous_values={'status': 'delivered'},
            new_values={'status': 'settled', 'transaction_serial': tx.serial, 'supplier_balance': str(new_balance)}
        )
        return return_order

    @staticmethod
    @transaction.atomic
    def cancel_return_order(return_order: PurchaseReturnOrder, user):
        """Cancels a pending, rejected, or approved return order, reversing any submission-posted effects."""
        return_order = PurchaseReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        if return_order.status == 'cancelled':
            raise ValidationError("أمر المرتجع ملغي بالفعل.")
        if return_order.status in ['delivered', 'settled']:
            raise ValidationError("لا يمكن إلغاء أمر مرتجع بعد خروج البضاعة من المخزن أو ترحيله للحسابات.")
        status_before = return_order.status
        if return_order.financial_posted or return_order.settled_at:
            PurchaseReturnOrderService._reverse_financials(
                return_order, user, reason_text=f"إلغاء إشعار خصم مرتجع مشتريات #{return_order.order_number}"
            )
        if return_order.stock_posted or return_order.memo_id:
            PurchaseReturnOrderService._reverse_stock(return_order, user)
        return_order.status = 'cancelled'
        return_order.updated_by = user
        return_order.save(update_fields=['status', 'updated_by', 'updated_at'])

        from activities.models import ApprovalAuditLog
        ApprovalAuditLog.objects.create(
            record_type='purchase_return',
            purchase_return=return_order,
            action='cancelled',
            actor=user,
            status_before=status_before,
            status_after='cancelled',
            reason="إلغاء أمر إرجاع المشتريات",
            changes=[{'field': 'الحالة', 'old': status_before, 'new': 'ملغي'}],
        )

        AuditLogService.log(
            action_type='PURCHASE_RETURN_CANCELLED',
            module='purchases',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.supplier.name})",
            description=f"إلغاء أمر إرجاع مشتريات {return_order.order_number}",
            previous_values={'status': status_before},
            new_values={'status': 'cancelled'}
        )
        return return_order

    @classmethod
    @transaction.atomic
    def delete_return_order(cls, return_order: PurchaseReturnOrder, user):
        """
        Deletes a purchase return order safely with financial and inventory reversal (Requirement B7):
        1. Restores deducted stock to warehouse.
        2. Restores lots.
        3. Reverts vendor ledger debt balance.
        4. Deletes outward memo and return order.
        5. Logs deletion to SecurityAuditLog.
        """
        import re
        return_order = PurchaseReturnOrder.objects.select_for_update().get(pk=return_order.pk)
        was_stocked = return_order.stock_posted or bool(return_order.memo_id) or return_order.status in ('delivered', 'settled')
        was_settled = return_order.financial_posted or return_order.status == 'settled'

        # 1. Restore stock & exact explicit + FEFO lots to warehouse ONLY if stock was deducted
        if was_stocked and (return_order.memo_id or return_order.warehouse_id):
            from inventory.services import InventoryMemoService
            items_list = list(return_order.items.select_related('product'))
            wh_id = return_order.memo.warehouse_id if return_order.memo_id else return_order.warehouse_id
            product_map = {item.product_id: item.product for item in items_list}
            keys = {(wh_id, item.product_id) for item in items_list}
            if return_order.memo_id:
                for mi in return_order.memo.items.select_related('product'):
                    product_map.setdefault(mi.product_id, mi.product)
                    keys.add((wh_id, mi.product_id))
            stocks_map = InventoryMemoService.lock_stocks_canonical(keys, product_map=product_map)
            for item in items_list:
                stock = stocks_map[(wh_id, item.product_id)]
                stock.qty_on_hand += item.quantity
                stock.save(update_fields=['qty_on_hand', 'updated_at'])
            PurchaseReturnOrderService._restore_memo_lots(return_order, items_list, stocks_map, wh_id)

        # 2. Reverse vendor financial balance ONLY if settled/financially posted (FK lookup first, token regex fallback)
        account_to_sync = None
        if was_settled:
            account = VendorAccount.get_or_create_for_supplier(return_order.supplier)
            account = VendorAccount.objects.select_for_update().get(pk=account.pk)
            account.current_balance += return_order.grand_total
            account.save(update_fields=['current_balance', 'updated_at'])

            matched_ids = list(
                VendorTransaction.objects.filter(
                    account=account,
                    purchase_return_order=return_order,
                    reason__in=['purchase_return', 'purchase_returns'],
                ).values_list('id', flat=True)
            )
            if not matched_ids:
                token_pat = re.compile(r'(^|[^\dA-Za-z])' + re.escape(return_order.order_number) + r'($|[^\dA-Za-z])')
                candidate_txs = VendorTransaction.objects.filter(
                    account=account,
                    reason__in=['purchase_return', 'purchase_returns'],
                    description__contains=return_order.order_number
                )
                matched_ids = [t.id for t in candidate_txs if token_pat.search(t.description or '')]
            if matched_ids:
                VendorTransaction.objects.filter(id__in=matched_ids).delete()
                from treasury.services import TreasuryService
                TreasuryService.recalculate_vendor_account_ledger(account)
            account_to_sync = account

            # Restore VendorInstallment allocations on parent purchase_order if linked
            if return_order.purchase_order_id:
                rem_restore = return_order.grand_total
                for inst in VendorInstallment.objects.select_for_update().filter(
                    transaction__purchase_order_id=return_order.purchase_order_id,
                    closed_amount__gt=Decimal('0.00'),
                ).order_by('-due_date'):
                    if rem_restore <= Decimal('0.00'):
                        break
                    reducible = min(inst.closed_amount, rem_restore)
                    inst.closed_amount -= reducible
                    inst.open_amount = max(Decimal('0.00'), inst.total_amount - inst.closed_amount)
                    inst.is_settled = (inst.open_amount == Decimal('0.00'))
                    inst.save(update_fields=['closed_amount', 'open_amount', 'is_settled'])
                    rem_restore -= reducible

        # 4. Reverse any posted GL journals & delete outward inventory memo
        from accounting.erp_integration import ERPAccountingBridge
        ERPAccountingBridge.reverse_source_journals('purchasereturnorder', return_order.pk, user, reason=f"حذف مرتجع مشتريات {return_order.order_number}")
        if return_order.memo:
            memo = return_order.memo
            return_order.memo = None
            return_order.save(update_fields=['memo'])
            memo.items.all().delete()
            memo.delete()

        # 5. Audit log
        AuditLogService.log(
            action_type='PURCHASE_RETURN_DELETED',
            module='purchases',
            actor=user,
            record_id=return_order.id,
            record_name=f"{return_order.order_number} ({return_order.supplier.name})",
            description=f"حذف أمر إرجاع مشتريات رقم {return_order.order_number} للمورد {return_order.supplier.name} بقيمة {return_order.grand_total:,.2f} {_curr()} وعكس الحركات المخزنية والمالية",
            previous_values={'order_number': return_order.order_number, 'grand_total': str(return_order.grand_total)}
        )

        return_order.delete()
        if account_to_sync is not None:
            from treasury.services import TreasuryService
            TreasuryService.sync_vendor_due_balances(account_to_sync)
        return True


def build_purchase_order_timeline(order: PurchaseOrder):
    """Builds a unified chronological Arabic timeline for a PurchaseOrder including edits and approvals."""
    events = []
    if order.created_at:
        events.append({
            'timestamp': order.created_at,
            'title': 'إنشاء أمر الشراء',
            'actor': order.created_by,
            'icon': 'shopping_bag',
            'color': 'brand',
            'details': f"إجمالي الأمر: {order.grand_total:,.2f} {_curr()}",
            'changes': [],
        })

    action_meta = {
        'submitted': ('تقديم للاعتماد', 'send', 'amber'),
        'approved': ('اعتماد واستلام وترحيل أمر الشراء', 'verified', 'emerald'),
        'rejected': ('رفض أمر الشراء', 'cancel', 'rose'),
        'resubmitted': ('إعادة تقديم للاعتماد', 'refresh', 'blue'),
        'edited_by_manager': ('تعديل أمر الشراء', 'edit', 'amber'),
        'status_changed': ('تحديث حالة الدفع / التنفيذ', 'sync_alt', 'blue'),
        'cancelled': ('إلغاء أمر الشراء', 'block', 'rose'),
    }
    for log in order.approval_history.select_related('actor').order_by('created_at'):
        if log.action == 'created':
            continue
        title, icon, color = action_meta.get(log.action, (log.get_action_display(), 'history', 'slate'))
        events.append({
            'timestamp': log.created_at,
            'title': title,
            'actor': log.actor,
            'icon': icon,
            'color': color,
            'details': log.reason or '',
            'changes': log.changes if isinstance(log.changes, list) else [],
        })
    return events


def build_purchase_return_timeline(return_order):
    """Builds full chronological timeline for a purchase return order."""
    events = []
    creator_name = (return_order.created_by.get_full_name() or return_order.created_by.username) if return_order.created_by else "النظام"

    events.append({
        'timestamp': return_order.created_at,
        'title': f"إنشاء أمر إرجاع المشتريات {return_order.order_number}",
        'actor': creator_name,
        'icon': 'assignment_return',
        'color': 'teal',
        'details': f"تم تسجيل إرجاع مشتريات للمورد «{return_order.supplier.name}»" + (f" لأمر الشراء #{return_order.purchase_order.order_number}" if return_order.purchase_order else "") + f" بقيمة {return_order.grand_total:,.2f} {_curr()}.",
        'changes': None,
        'approval_required': False,
    })

    for log in return_order.approval_history.select_related('actor').order_by('created_at', 'id'):
        if log.action == 'created':
            continue
        actor_str = (log.actor.get_full_name() or log.actor.username) if log.actor else "النظام"
        icon = 'history'
        color = 'slate'
        title = log.get_action_display()

        if log.action == 'approved':
            icon = 'check_circle'
            color = 'emerald'
            title = 'اعتماد أمر الإرجاع'
        elif log.action == 'rejected':
            icon = 'cancel'
            color = 'rose'
            title = 'رفض أمر الإرجاع'
        elif log.action == 'status_changed':
            if log.status_after == 'delivered':
                icon = 'warehouse'
                color = 'sky'
                title = 'صرف البضاعة من المخزن'
            elif log.status_after == 'settled':
                icon = 'account_balance'
                color = 'emerald'
                title = 'الترحيل للحسابات'
            else:
                icon = 'tune'
                color = 'purple'
                title = 'تغيير الحالة'
        elif log.action == 'cancelled':
            icon = 'block'
            color = 'rose'
            title = 'إلغاء أمر الإرجاع'

        events.append({
            'timestamp': log.created_at,
            'title': title,
            'actor': actor_str,
            'icon': icon,
            'color': color,
            'details': log.reason or '',
            'changes': log.changes if log.changes else None,
            'approval_required': False,
        })

    events.sort(key=lambda x: x['timestamp'] or timezone.now())
    return events


