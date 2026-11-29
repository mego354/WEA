from decimal import Decimal
from django.db import transaction
from django.utils import timezone
from django.core.exceptions import ValidationError
from django.db.models import Max, Q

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
    - Strict role permissions and audit logging
    """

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

        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في الإذن المخزني.")

        # Acquire row-level lock on warehouse before generating sequential memo_number
        # and mutating stock to prevent concurrent numbering collisions and race conditions.
        warehouse = Warehouse.objects.select_for_update().get(pk=warehouse.pk)
        if not warehouse.is_active:
            raise ValidationError("المخزن المحدد غير صالح أو معطل حالياً.")

        # Pre-validate all products before creating the memo header so invalid input
        # never creates partial records.
        resolved_items = []
        for item_entry in items_data:
            product = item_entry['product']
            if isinstance(product, (int, str)):
                try:
                    product = Product.objects.get(id=int(product), is_active=True)
                except (Product.DoesNotExist, ValueError, TypeError):
                    raise ValidationError("أحد الأصناف المحددة غير موجود أو معطل.")
            elif not getattr(product, 'is_active', True):
                raise ValidationError(f"الصنف '{product.name}' معطل ولا يمكن تنفيذ حركة مخزنية عليه.")
            resolved_items.append((product, item_entry))

        from master_data.models import CompanyProfile
        profile = CompanyProfile.get_settings()
        now = timezone.now()

        prefix = "MEMO-IN" if memo_type == 'inward' else "MEMO-OUT"
        max_id = InventoryMemo.objects.filter(memo_type=memo_type).aggregate(Max('id'))['id__max'] or 0
        seq = max_id + 1
        memo_number = f"{prefix}-{now.strftime('%y%m%d')}-{seq:04d}"
        while InventoryMemo.objects.filter(memo_number=memo_number).exists():
            seq += 1
            memo_number = f"{prefix}-{now.strftime('%y%m%d')}-{seq:04d}"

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

        for product, item_entry in resolved_items:

            qty = parse_positive_integer_quantity(
                item_entry.get('quantity'),
                item_label=product.name
            )

            batch = (item_entry.get('batch_number') or '').strip()
            expiry = item_entry.get('expiry_date') or None

            if profile.is_batch_mandatory and not batch:
                raise ValidationError(f"رقم التشغيل إلزامي للصنف '{product.name}'.")
            if profile.is_expiry_mandatory and not expiry:
                raise ValidationError(f"تاريخ الصلاحية إلزامي للصنف '{product.name}'.")

            # Acquire row-level lock on inventory stock record
            stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                warehouse=warehouse,
                product=product,
                defaults={
                    'qty_on_hand': Decimal('0.00'),
                    'qty_reserved': Decimal('0.00'),
                    'product_cost': product.default_purchase_cost or Decimal('0.00'),
                }
            )

            if memo_type == 'inward':
                unit_cost = Decimal(str(item_entry.get('unit_cost', stock.product_cost or 0)))
                if unit_cost < 0:
                    raise ValidationError(f"سعر التكلفة للصنف '{product.name}' لا يمكن أن يكون سالباً.")

                old_qty = stock.qty_on_hand
                new_qty = old_qty + qty
                if new_qty > 0 and unit_cost > 0:
                    old_cost = stock.product_cost or Decimal('0.00')
                    stock.product_cost = ((old_qty * old_cost) + (qty * unit_cost)) / new_qty

                stock.qty_on_hand += qty
                stock.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])

                if batch or expiry:
                    lot, _ = InventoryLot.objects.get_or_create(
                        stock=stock,
                        batch_number=batch or 'DEFAULT',
                        defaults={'expiry_date': expiry, 'quantity': Decimal('0.00')}
                    )
                    lot.quantity += qty
                    if expiry:
                        lot.expiry_date = expiry
                    lot.save()

            else:  # outward
                unit_cost = stock.product_cost
                # Available stock validation (strictly excludes reserved stock)
                if stock.qty_available < qty:
                    raise ValidationError(
                        f"الرصيد المتاح من الصنف '{product.name}' في المخزن ({stock.qty_available:,.0f}) "
                        f"غير كافٍ لصرف الكمية المطلوبة ({qty:,.0f})."
                    )

                stock.qty_on_hand = max(Decimal('0.00'), stock.qty_on_hand - qty)
                stock.save(update_fields=['qty_on_hand', 'updated_at'])

                if batch:
                    lot = InventoryLot.objects.filter(stock=stock, batch_number=batch).first()
                    if lot:
                        lot.quantity = max(Decimal('0.00'), lot.quantity - qty)
                        lot.save()

            InventoryMemoItem.objects.create(
                memo=memo,
                product=product,
                quantity=qty,
                unit_cost=unit_cost,
                batch_number=batch,
                expiry_date=expiry
            )

        AuditLogService.log(
            user=user,
            action='STOCK_IN' if memo_type == 'inward' else 'STOCK_OUT',
            resource_type='InventoryMemo',
            resource_id=str(memo.id),
            resource_name=memo.memo_number,
            details={
                'warehouse': warehouse.name,
                'memo_type': memo_type,
                'items_count': len(items_data),
                'statement': memo.statement
            }
        )

        return memo


class ProductTransferService:
    """
    Enterprise service managing the complete lifecycle of inter-warehouse product requests:
    1. Same main area validation (canonical root area traversal)
    2. Stock verification before request creation
    3. Mandatory SuperAdmin / Accountant approval before any stock movement
    4. Atomic transfer execution with concurrency locks and linked InventoryMemos
    5. Anti-tampering, duplicate execution prevention, and audit history
    """

    @classmethod
    @transaction.atomic
    def create_request(cls, requesting_user, destination_warehouse, source_warehouse, items_data, notes=''):
        if not requesting_user or not requesting_user.is_authenticated:
            raise ValidationError("يجب تسجيل الدخول لإنشاء طلب تحويل مخزني.")

        if not destination_warehouse or not source_warehouse:
            raise ValidationError("يرجى تحديد مخزن الاستلام والمخزن المحول منه.")

        if destination_warehouse.pk == source_warehouse.pk:
            raise ValidationError("لا يمكن إنشاء طلب تحويل بين نفس المخزن.")

        if not destination_warehouse.is_active or not source_warehouse.is_active:
            raise ValidationError("أحد المخازن المحددة معطل حالياً في النظام.")

        dest_main = destination_warehouse.main_area
        src_main = source_warehouse.main_area

        is_super = requesting_user.is_superuser or getattr(requesting_user, 'is_super_admin', False)

        same_main = bool(dest_main and src_main and dest_main.id == src_main.id)
        is_central = bool(source_warehouse.is_main or destination_warehouse.is_main)
        from accounts.permissions import can_user_access_object
        manager_access = bool(
            can_user_access_object(requesting_user, source_warehouse, 'view') and
            can_user_access_object(requesting_user, destination_warehouse, 'view')
        )

        if not (same_main or is_central or manager_access or is_super):
            dest_name = dest_main.name if dest_main else 'غير محدد'
            src_name = src_main.name if src_main else 'غير محدد'
            raise ValidationError(
                f"غير مصرح بالتحويل المخزني عبر مناطق رئيسية مختلفة ({src_name} -> {dest_name}) دون صلاحية إشرافية أو مخزن رئيسي."
            )

        if not is_super:
            rep = destination_warehouse.assigned_user
            if rep and rep.id != requesting_user.id:
                if not is_manager_eligible_for_user(requesting_user, rep):
                    raise ValidationError("غير مصرح لك بطلب تحويل لمخزن يتبع مندوباً آخر خارج نطاق إشرافك.")

        # Check configurable transfer permissions
        if not can_user_perform_transfer(requesting_user, source_warehouse, destination_warehouse):
            raise ValidationError("غير مصرح لك بإجراء تحويل بين هذه المخازن.")

        if not items_data:
            raise ValidationError("يجب إضافة صنف واحد على الأقل في طلب التحويل.")

        can_auto_approve = is_super or has_perm_or_admin(requesting_user, 'inventory:transfers/approve')
        now_dt = timezone.now()

        transfer_request = ProductTransferRequest.objects.create(
            requesting_user=requesting_user,
            destination_warehouse=destination_warehouse,
            source_warehouse=source_warehouse,
            status='approved' if can_auto_approve else 'pending',
            approved_by=requesting_user if can_auto_approve else None,
            approved_at=now_dt if can_auto_approve else None,
            notes=notes
        )

        for item_entry in items_data:
            product = item_entry['product']
            if isinstance(product, (int, str)):
                product = Product.objects.get(id=int(product))

            qty = parse_positive_integer_quantity(
                item_entry.get('quantity'),
                item_label=product.name
            )

            stock = InventoryStock.objects.filter(
                warehouse=source_warehouse,
                product=product
            ).first()
            qty_avail = stock.qty_available if stock else Decimal('0.00')

            if qty_avail < qty:
                raise ValidationError(
                    f"الرصيد المتاح من الصنف '{product.name}' في المخزن المحول منه ({qty_avail}) "
                    f"غير كافٍ للكمية المطلوبة ({qty}). (الكميات المحجوزة مستثناة من الرصيد المتاح)"
                )

            ProductTransferRequestItem.objects.create(
                request=transfer_request,
                product=product,
                requested_quantity=qty,
                approved_quantity=qty if can_auto_approve else None,
                batch_number=item_entry.get('batch_number', ''),
                expiry_date=item_entry.get('expiry_date')
            )

        AuditLogService.log(
            user=requesting_user,
            action='TRANSFER_REQUEST_CREATED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={
                'source_warehouse': source_warehouse.name,
                'destination_warehouse': destination_warehouse.name,
                'items_count': len(items_data)
            }
        )

        return transfer_request

    @classmethod
    @transaction.atomic
    def approve_request(cls, transfer_request, user, approved_quantities=None, notes=''):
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
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        is_requester = (transfer_request.requesting_user_id == user.id)

        if not (is_super or is_requester):
            raise ValidationError("يمكن لمقدم الطلب أو مدير النظام فقط إلغاء هذا الطلب.")

        if transfer_request.status not in ['pending', 'approved']:
            raise ValidationError(f"لا يمكن إلغاء الطلب في حالته الحالية: {transfer_request.get_status_display()}.")

        transfer_request.status = 'cancelled'
        if reason:
            transfer_request.notes = f"{transfer_request.notes}\n[سبب الإلغاء: {reason}]".strip()
        transfer_request.save(update_fields=['status', 'notes', 'updated_at'])

        AuditLogService.log(
            user=user,
            module='inventory',
            action='TRANSFER_REQUEST_CANCELLED',
            resource_type='ProductTransferRequest',
            resource_id=str(transfer_request.id),
            resource_name=transfer_request.reference_number,
            details={'reason': reason}
        )

        return transfer_request

    @classmethod
    @transaction.atomic
    def execute_transfer(cls, transfer_request, user):
        transfer_request = ProductTransferRequest.objects.select_for_update().get(pk=transfer_request.pk)
        is_super = user.is_superuser or getattr(user, 'is_super_admin', False)
        can_execute = (
            is_super
            or has_perm_or_admin(user, ['inventory:transfers/execute', 'inventory:transfers/approve'])
        )

        if not can_execute:
            raise ValidationError("صلاحية تنفيذ التحويل المخزني مقصورة على مدراء النظام الأعلى (SuperAdmin) والمحاسبين المعتمدين.")

        if transfer_request.status == 'transferred':
            raise ValidationError("تم تنفيذ هذا التحويل مسبقاً بالفعل. لا يمكن تكرار تنفيذ التحويل.")

        if transfer_request.status != 'approved':
            raise ValidationError(f"يجب اعتماد طلب التحويل أولاً قبل التنفيذ. الحالة الحالية: {transfer_request.get_status_display()}.")

        items = list(transfer_request.items.select_related('product'))
        if not items:
            raise ValidationError("طلب التحويل لا يحتوي على أي بنود.")

        now = timezone.now()

        memo_out = InventoryMemo.objects.create(
            memo_number=f"MEMO-OUT-{transfer_request.reference_number}",
            memo_type='outward',
            warehouse=transfer_request.source_warehouse,
            statement=f"تحويل مخزني صادر إلى {transfer_request.destination_warehouse.name} بموجب الطلب {transfer_request.reference_number}",
            status='applied',
            applied_at=now,
            notes=f"Inter-warehouse transfer {transfer_request.reference_number}",
            created_by=user
        )

        memo_in = InventoryMemo.objects.create(
            memo_number=f"MEMO-IN-{transfer_request.reference_number}",
            memo_type='inward',
            warehouse=transfer_request.destination_warehouse,
            statement=f"تحويل مخزني وارد من {transfer_request.source_warehouse.name} بموجب الطلب {transfer_request.reference_number}",
            status='applied',
            applied_at=now,
            notes=f"Inter-warehouse transfer {transfer_request.reference_number}",
            created_by=user
        )

        for item in items:
            qty_to_move = item.approved_quantity or item.requested_quantity
            if qty_to_move <= 0:
                continue

            # Lock source stock record
            source_stock = InventoryStock.objects.select_for_update().filter(
                warehouse=transfer_request.source_warehouse,
                product=item.product
            ).first()

            # Strictly validate qty_available (excludes reserved stock)
            if not source_stock or source_stock.qty_available < qty_to_move:
                avail = source_stock.qty_available if source_stock else 0
                raise ValidationError(
                    f"الرصيد المتاح الحالي من الصنف '{item.product.name}' في المخزن المحول منه ({avail}) "
                    f"غير كافٍ لإتمام التحويل للكمية ({qty_to_move}). (الرصيد المحجوز مستثنى من المتاح)"
                )

            # Deduct from source warehouse
            source_stock.qty_on_hand = max(Decimal('0.00'), source_stock.qty_on_hand - qty_to_move)
            source_stock.save(update_fields=['qty_on_hand', 'updated_at'])

            # Add to destination warehouse with weighted average cost recalculation
            dest_stock, _ = InventoryStock.objects.select_for_update().get_or_create(
                warehouse=transfer_request.destination_warehouse,
                product=item.product,
                defaults={
                    'qty_on_hand': Decimal('0.00'),
                    'qty_reserved': Decimal('0.00'),
                    'product_cost': source_stock.product_cost or Decimal('0.00')
                }
            )
            dest_old_qty = dest_stock.qty_on_hand
            dest_old_cost = dest_stock.product_cost or Decimal('0.00')
            incoming_cost = source_stock.product_cost or Decimal('0.00')
            new_dest_qty = dest_old_qty + qty_to_move
            if new_dest_qty > Decimal('0.00'):
                dest_stock.product_cost = ((dest_old_qty * dest_old_cost) + (qty_to_move * incoming_cost)) / new_dest_qty

            dest_stock.qty_on_hand = new_dest_qty
            dest_stock.save(update_fields=['qty_on_hand', 'product_cost', 'updated_at'])

            # Batch / Lot Transfer
            if item.batch_number:
                source_lot = InventoryLot.objects.select_for_update().filter(
                    stock=source_stock,
                    batch_number=item.batch_number
                ).first()
                if source_lot:
                    source_lot.quantity = max(Decimal('0.00'), source_lot.quantity - qty_to_move)
                    source_lot.save(update_fields=['quantity'])

                dest_lot, _ = InventoryLot.objects.select_for_update().get_or_create(
                    stock=dest_stock,
                    batch_number=item.batch_number,
                    defaults={
                        'expiry_date': item.expiry_date or (source_lot.expiry_date if source_lot else None),
                        'quantity': Decimal('0.00')
                    }
                )
                dest_lot.quantity += qty_to_move
                if item.expiry_date and not dest_lot.expiry_date:
                    dest_lot.expiry_date = item.expiry_date
                elif source_lot and source_lot.expiry_date and not dest_lot.expiry_date:
                    dest_lot.expiry_date = source_lot.expiry_date
                dest_lot.save(update_fields=['quantity', 'expiry_date'])

            InventoryMemoItem.objects.create(
                memo=memo_out,
                product=item.product,
                quantity=qty_to_move,
                unit_cost=source_stock.product_cost,
                batch_number=item.batch_number or '',
                expiry_date=item.expiry_date
            )

            InventoryMemoItem.objects.create(
                memo=memo_in,
                product=item.product,
                quantity=qty_to_move,
                unit_cost=dest_stock.product_cost,
                batch_number=item.batch_number or '',
                expiry_date=item.expiry_date
            )

            item.transferred_quantity = qty_to_move
            item.save(update_fields=['transferred_quantity'])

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
            action='TRANSFER_EXECUTED',
            module='inventory',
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