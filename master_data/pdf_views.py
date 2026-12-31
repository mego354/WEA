from datetime import date, timedelta

from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.utils.dateparse import parse_date
from django.utils import timezone

from accounts.permissions import can_user_access_object, get_scoped_queryset, require_permission
from accounts.services import AuditLogService
from contacts.models import Contact
from master_data.pdf_builder import render_report_payload_to_pdf
from master_data.pdf_core import pdf_http_response
from master_data.pdf_service import (
    build_collections_list_pdf_payload,
    generate_account_statement_pdf,
    generate_collection_pdf,
    generate_order_pdf,
)
from purchases.models import PurchaseOrder, PurchaseReturnOrder
from sales.models import Collection, SalesOrder, SalesReturnOrder


def _parse_bool(val, default=True):
    if val is None:
        return default
    return str(val).strip().lower() in ("1", "true", "on", "yes")


def _extract_order_pdf_options(request):
    return {
        "include_company_info": _parse_bool(request.GET.get("include_company_info"), True),
        "include_party_info": _parse_bool(request.GET.get("include_party_info"), True),
        "include_items": _parse_bool(request.GET.get("include_items"), True),
        "include_totals": _parse_bool(request.GET.get("include_totals"), True),
        "include_payments": _parse_bool(request.GET.get("include_payments"), True),
        "include_returns": _parse_bool(request.GET.get("include_returns"), True),
        "include_notes": _parse_bool(request.GET.get("include_notes"), True),
        "include_signatures": _parse_bool(request.GET.get("include_signatures"), False),
    }


def _pdf_response(request, pdf_bytes, filename):
    return pdf_http_response(request, pdf_bytes, filename)


@require_permission("sales:orders/pdf")
def sales_order_pdf(request, pk):
    order = get_object_or_404(
        SalesOrder.objects.select_related("customer", "customer__area", "source_warehouse"),
        pk=pk,
    )
    if not can_user_access_object(request.user, order):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى هذا الطلب.")
    opts = _extract_order_pdf_options(request)
    pdf_bytes, filename = generate_order_pdf("salesorder", order, options=opts, user=request.user)
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="sales",
        record_id=str(order.pk),
        record_name=order.order_number,
        description=f"تصدير PDF لأمر البيع {order.order_number}",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


@require_permission("sales:returns/pdf")
def sales_return_order_pdf(request, pk):
    order = get_object_or_404(
        SalesReturnOrder.objects.select_related("customer", "customer__area", "target_warehouse"),
        pk=pk,
    )
    if not can_user_access_object(request.user, order):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى هذا المرتجع.")
    opts = _extract_order_pdf_options(request)
    pdf_bytes, filename = generate_order_pdf("salesreturnorder", order, options=opts, user=request.user)
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="sales",
        record_id=str(order.pk),
        record_name=order.order_number,
        description=f"تصدير PDF لمرتجع المبيعات {order.order_number}",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


@require_permission("purchases:orders/pdf")
def purchase_order_pdf(request, pk):
    order = get_object_or_404(
        PurchaseOrder.objects.select_related("supplier", "supplier__area", "target_warehouse"),
        pk=pk,
    )
    if not can_user_access_object(request.user, order):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى أمر الشراء.")
    opts = _extract_order_pdf_options(request)
    pdf_bytes, filename = generate_order_pdf("purchaseorder", order, options=opts, user=request.user)
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="purchases",
        record_id=str(order.pk),
        record_name=order.order_number,
        description=f"تصدير PDF لأمر الشراء {order.order_number}",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


@require_permission("purchases:returns/pdf")
def purchase_return_order_pdf(request, pk):
    order = get_object_or_404(
        PurchaseReturnOrder.objects.select_related("supplier", "supplier__area", "warehouse"),
        pk=pk,
    )
    if not can_user_access_object(request.user, order):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى مرتجع المشتريات.")
    opts = _extract_order_pdf_options(request)
    pdf_bytes, filename = generate_order_pdf("purchasereturnorder", order, options=opts, user=request.user)
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="purchases",
        record_id=str(order.pk),
        record_name=order.order_number,
        description=f"تصدير PDF لمرتجع المشتريات {order.order_number}",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


def _resolve_statement_dates(request):
    today = timezone.localdate()
    default_start = today.replace(day=1)
    start_date = parse_date(request.GET.get("start_date") or "") or default_start
    end_date = parse_date(request.GET.get("end_date") or "") or today
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


@require_permission("sales:statements/pdf")
def customer_statement_pdf(request, pk):
    contact = get_object_or_404(Contact.objects.select_related("area"), pk=pk)
    from sales.models import CustomerAccount
    acct = getattr(contact, "customer_account", None) or CustomerAccount.objects.filter(customer=contact).first()
    if acct is not None:
        if not can_user_access_object(request.user, acct, "view"):
            raise PermissionDenied("ليس لديك صلاحية للوصول إلى كشف حساب هذا العميل.")
    elif not can_user_access_object(request.user, contact):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى كشف حساب هذا العميل.")
    start_date, end_date = _resolve_statement_dates(request)
    category = (request.GET.get("category") or "all").strip()
    include_line_details = _parse_bool(request.GET.get("include_line_details"), False)

    pdf_bytes, filename = generate_account_statement_pdf(
        party_type="customer",
        contact=contact,
        start_date=start_date,
        end_date=end_date,
        category=category,
        include_line_details=include_line_details,
        user=request.user,
    )
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="sales",
        record_id=str(contact.pk),
        record_name=contact.name,
        description=f"تصدير كشف حساب عميل PDF ({contact.name}) من {start_date} إلى {end_date}",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


@require_permission("purchases:statements/pdf")
def vendor_statement_pdf(request, pk):
    from accounts.scope_service import ScopeResolutionService

    contact = get_object_or_404(Contact.objects.select_related("area"), pk=pk)
    if not ScopeResolutionService.can_user_access_supplier(request.user, contact):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى كشف حساب هذا المورد.")
    start_date, end_date = _resolve_statement_dates(request)
    category = (request.GET.get("category") or "all").strip()
    include_line_details = _parse_bool(request.GET.get("include_line_details"), False)

    pdf_bytes, filename = generate_account_statement_pdf(
        party_type="vendor",
        contact=contact,
        start_date=start_date,
        end_date=end_date,
        category=category,
        include_line_details=include_line_details,
        user=request.user,
    )
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="purchases",
        record_id=str(contact.pk),
        record_name=contact.name,
        description=f"تصدير كشف حساب مورد PDF ({contact.name}) من {start_date} إلى {end_date}",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


@require_permission("sales:collections/pdf")
def collection_pdf(request, pk):
    """Print/export a single Collection statement PDF in simplified or detailed format."""
    scoped_qs = get_scoped_queryset(
        Collection.objects.select_related(
            "customer",
            "customer__area",
            "customer__brick",
            "vault",
            "sales_order",
            "sales_order__source_warehouse",
            "created_by",
            "updated_by",
            "reversed_by",
        ),
        request.user,
        "collection",
        "view",
    )
    collection = get_object_or_404(scoped_qs, pk=pk)
    if not can_user_access_object(request.user, collection, "view"):
        raise PermissionDenied("ليس لديك صلاحية للوصول إلى سند التحصيل هذا.")

    fmt = (request.GET.get("format") or "simple").strip().lower()
    if fmt not in ("simple", "detailed"):
        fmt = "simple"
    opts = {
        "include_company_info": _parse_bool(request.GET.get("include_company_info"), True),
        "include_signatures": _parse_bool(request.GET.get("include_signatures"), False),
        "include_customer_balance": _parse_bool(request.GET.get("include_customer_balance"), False),
    }
    pdf_bytes, filename = generate_collection_pdf(
        collection,
        fmt=fmt,
        options=opts,
        user=request.user,
    )
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="sales",
        record_id=str(collection.pk),
        record_name=f"Collection #{collection.serial_num}",
        new_values={"format": fmt, "download": _parse_bool(request.GET.get("download"), False)},
        description=f"تصدير بيان تحصيل PDF (#{collection.serial_num} — {'مفصل' if fmt == 'detailed' else 'مختصر'})",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)


@require_permission("sales:collections/pdf")
def collections_list_pdf(request):
    """Print/export filtered Collections list statement PDF reusing `_apply_collections_list_filters`."""
    from sales.views import _apply_collections_list_filters

    qs = get_scoped_queryset(Collection.objects.all(), request.user, "collection", "view")
    qs, f_state = _apply_collections_list_filters(request, qs)

    fmt = (request.GET.get("format") or "simple").strip().lower()
    if fmt not in ("simple", "detailed"):
        fmt = "simple"

    payload = build_collections_list_pdf_payload(qs, f_state, fmt=fmt, user=request.user)
    orientation = "landscape" if fmt == "detailed" else "portrait"
    pdf_bytes, filename = render_report_payload_to_pdf(
        payload,
        user=request.user,
        orientation=orientation,
        include_company_legal_info=True,
    )
    AuditLogService.log(
        actor=request.user,
        action_type="PDF_GENERATED",
        module="sales",
        record_name="collections_list",
        new_values={
            "format": fmt,
            "filters_count": len(f_state.get("active_filters") or []),
            "download": _parse_bool(request.GET.get("download"), False),
        },
        description=f"تصدير كشف سندات التحصيل PDF ({'مفصل' if fmt == 'detailed' else 'مختصر'})",
        request=request,
    )
    return _pdf_response(request, pdf_bytes, filename)
