"""
Centralized Settings Architecture and Service Layer for WEA Pharma ERP.
Provides unified, cached, secure, and audited access to all singleton configuration models:
- CompanyProfile (Branding, Legal, Currency, Inventory batch/expiry policies, Warehouse operational roles)
- LocationSettings (GPS Geofence, Distance thresholds, Visit verification, Distance bypass roles)
- SalesSettings (Manager approval requirement, Tax mode, Default packaging unit)
- PurchaseSettings (Manager approval requirement, Tax mode, Default packaging unit)
- UserSettings (Representative warehouse & cash treasury auto-provisioning)
"""

import threading
from decimal import Decimal
from django.db import transaction
from django.core.exceptions import ValidationError
from django.core.signals import request_started, request_finished
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver

from master_data.models import (
    CompanyProfile,
    LocationSettings,
    SalesSettings,
    PurchaseSettings,
    AccountTypeReportGroup,
    ContactSpecialty,
    ContactAccountType,
)
from accounts.models import UserSettings, Role
from accounts.services import AuditLogService

# Thread-local storage for request-level caching
_thread_locals = threading.local()


@receiver(request_started)
def _on_request_started(sender, **kwargs):
    _thread_locals.in_request = True
    if hasattr(_thread_locals, 'settings_cache'):
        _thread_locals.settings_cache.clear()
    else:
        _thread_locals.settings_cache = {}


@receiver(request_finished)
def _on_request_finished(sender, **kwargs):
    _thread_locals.in_request = False
    if hasattr(_thread_locals, 'settings_cache'):
        _thread_locals.settings_cache.clear()


class SettingsService:
    """
    Centralized, high-performance service for accessing and updating ERP settings.
    Implements in-memory caching to eliminate repeated database queries across the request lifecycle.
    """

    @classmethod
    def _get_cache(cls, request=None):
        if request is not None:
            if not hasattr(request, '_settings_cache'):
                request._settings_cache = {}
            return request._settings_cache
        if getattr(_thread_locals, 'in_request', False):
            if not hasattr(_thread_locals, 'settings_cache'):
                _thread_locals.settings_cache = {}
            return _thread_locals.settings_cache
        return None

    @classmethod
    def clear_cache(cls, key: str = None):
        """Invalidates the in-memory settings cache."""
        if hasattr(_thread_locals, 'settings_cache') and _thread_locals.settings_cache:
            if key:
                _thread_locals.settings_cache.pop(key, None)
            else:
                _thread_locals.settings_cache.clear()
        if key == 'module_entitlement':
            from master_data.module_registry import clear_module_entitlement_cache
            clear_module_entitlement_cache()

    # --------------------------------------------------------------------------
    # 1. READ / ACCESS METHODS
    # --------------------------------------------------------------------------

    @classmethod
    def get_company_profile(cls, force_refresh: bool = False, request=None) -> CompanyProfile:
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and 'company_profile' in cache:
            return cache['company_profile']
        profile = CompanyProfile.objects.select_related('default_branch').filter(id=1).first()
        if profile is None:
            profile, _ = CompanyProfile.objects.get_or_create(id=1)
        if cache is not None:
            cache['company_profile'] = profile
        return profile

    @classmethod
    def get_location_settings(cls, force_refresh: bool = False, request=None) -> LocationSettings:
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and 'location_settings' in cache:
            return cache['location_settings']
        loc_settings, _ = LocationSettings.objects.get_or_create(id=1)
        if cache is not None:
            cache['location_settings'] = loc_settings
        return loc_settings

    @classmethod
    def get_sales_settings(cls, force_refresh: bool = False, request=None) -> SalesSettings:
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and 'sales_settings' in cache:
            return cache['sales_settings']
        sales_settings, _ = SalesSettings.objects.get_or_create(id=1)
        if cache is not None:
            cache['sales_settings'] = sales_settings
        return sales_settings

    @classmethod
    def get_purchase_settings(cls, force_refresh: bool = False, request=None) -> PurchaseSettings:
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and 'purchase_settings' in cache:
            return cache['purchase_settings']
        pur_settings, _ = PurchaseSettings.objects.get_or_create(id=1)
        if cache is not None:
            cache['purchase_settings'] = pur_settings
        return pur_settings

    @classmethod
    def get_user_settings(cls, force_refresh: bool = False, request=None) -> UserSettings:
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and 'user_settings' in cache:
            return cache['user_settings']
        u_settings, _ = UserSettings.objects.get_or_create(id=1)
        if cache is not None:
            cache['user_settings'] = u_settings
        return u_settings

    # --------------------------------------------------------------------------
    # 2. AUDITED MUTATION METHODS
    # --------------------------------------------------------------------------

    @classmethod
    @transaction.atomic
    def update_company_profile(cls, user, data, files=None, request=None) -> CompanyProfile:
        """Updates company branding, legal details, and optional Default Branch Location atomically."""
        from django.core.exceptions import ValidationError
        from django.core.validators import validate_email
        from hr.models import CompanyBranch
        from master_data.gps_utils import extract_coords_from_google_maps_url, validate_gps_coordinates

        profile = cls.get_company_profile(force_refresh=True)
        prev_branch = profile.default_branch
        old_values = {
            'company_name': profile.company_name,
            'short_name': profile.short_name,
            'tagline': profile.tagline,
            'commercial_registry': profile.commercial_registry,
            'tax_id': profile.tax_id,
            'phone': profile.phone,
            'address': profile.address,
            'email': profile.email,
            'currency': profile.currency,
            'currency_symbol': profile.currency_symbol,
            'primary_color': profile.primary_color,
            'export_prefix': profile.export_prefix,
            'login_domain_suffix': profile.login_domain_suffix,
            'country_code': profile.country_code,
            'phone_country_code': profile.phone_country_code,
            'week_start_day': profile.week_start_day,
            'default_timezone': profile.default_timezone,
            'default_branch_id': profile.default_branch_id,
            'default_branch_name': prev_branch.name if prev_branch else None,
        }

        company_name = data.get('company_name', profile.company_name).strip()
        if not company_name:
            raise ValidationError("اسم الشركة حقل إلزامي.")

        email_val = data.get('email', profile.email).strip()
        if email_val:
            try:
                validate_email(email_val)
            except ValidationError:
                raise ValidationError("صيغة البريد الإلكتروني غير صحيحة. يرجى إدخال بريد إلكتروني صالح.")

        # Handle Default Branch selection & inline location editing (Decision C & D)
        branch_changed_fields = False
        branch_old_vals = {}
        branch_new_vals = {}
        selected_branch = profile.default_branch

        if 'default_branch_id' in data:
            raw_branch_id = (data.get('default_branch_id') or '').strip()
            if not raw_branch_id:
                selected_branch = None
                profile.default_branch = None
            else:
                if not raw_branch_id.isdigit():
                    raise ValidationError("الفرع الافتراضي المحدد غير صالح.")
                selected_branch = CompanyBranch.objects.select_for_update().filter(pk=int(raw_branch_id)).first()
                if not selected_branch:
                    raise ValidationError("الفرع الافتراضي المحدد غير موجود.")
                if not selected_branch.is_active:
                    raise ValidationError("لا يمكن تعيين فرع غير نشط كفرع افتراضي للشركة.")
                profile.default_branch = selected_branch

            if selected_branch is not None:
                branch_old_vals = {
                    'address': selected_branch.address,
                    'latitude': str(selected_branch.latitude),
                    'longitude': str(selected_branch.longitude),
                    'gps_tolerance_meters': selected_branch.gps_tolerance_meters,
                }
                new_br_addr = (
                    data.get('default_branch_address', selected_branch.address) or ''
                ).strip()

                raw_maps_url = (data.get('default_branch_maps_url') or '').strip()
                raw_lat = (data.get('default_branch_lat') or '').strip()
                raw_lng = (data.get('default_branch_lng') or '').strip()
                if raw_maps_url and not (raw_lat and raw_lng):
                    lat_d, lng_d = extract_coords_from_google_maps_url(raw_maps_url)
                elif raw_lat or raw_lng:
                    lat_d, lng_d = validate_gps_coordinates(raw_lat, raw_lng)
                elif raw_maps_url:
                    lat_d, lng_d = extract_coords_from_google_maps_url(raw_maps_url)
                else:
                    lat_d, lng_d = selected_branch.latitude, selected_branch.longitude

                tol_raw = (data.get('default_branch_tolerance_m') or '').strip()
                if 'default_branch_tolerance_m' in data:
                    if tol_raw == '':
                        new_tol = None
                    else:
                        try:
                            new_tol = int(tol_raw)
                        except (ValueError, TypeError):
                            raise ValidationError("نطاق السماح الجغرافي (GPS) يجب أن يكون رقماً صحيحاً بالمتر.")
                        if new_tol < 10 or new_tol > 50000:
                            raise ValidationError("نطاق السماح الجغرافي للفرع يجب أن يكون بين 10 و 50000 متر.")
                else:
                    new_tol = selected_branch.gps_tolerance_meters

                branch_new_vals = {
                    'address': new_br_addr,
                    'latitude': str(lat_d),
                    'longitude': str(lng_d),
                    'gps_tolerance_meters': new_tol,
                }
                if branch_new_vals != branch_old_vals:
                    selected_branch.address = new_br_addr
                    selected_branch.latitude = lat_d
                    selected_branch.longitude = lng_d
                    selected_branch.gps_tolerance_meters = new_tol
                    selected_branch.save(update_fields=['address', 'latitude', 'longitude', 'gps_tolerance_meters', 'updated_at'])
                    branch_changed_fields = True

        import re as _re
        profile.company_name = company_name
        profile.short_name = (data.get('short_name', profile.short_name) or '').strip()[:60]
        profile.tagline = (data.get('tagline', profile.tagline) or '').strip()[:200]
        profile.commercial_registry = data.get('commercial_registry', profile.commercial_registry).strip()
        profile.tax_id = data.get('tax_id', profile.tax_id).strip()
        profile.phone = data.get('phone', profile.phone).strip()
        profile.address = data.get('address', profile.address).strip()
        profile.email = email_val
        profile.currency = (data.get('currency', profile.currency) or '').strip().upper()[:10] or 'EGP'
        profile.currency_symbol = (data.get('currency_symbol', profile.currency_symbol) or '').strip()[:16] or 'ج.م'

        raw_color = (data.get('primary_color', profile.primary_color) or '').strip()
        if raw_color:
            if not _re.match(r'^#[0-9A-Fa-f]{6}$', raw_color):
                raise ValidationError("صيغة اللون الرئيسي غير صحيحة. يرجى استخدام صيغة سداسية مثل #0d9488.")
            profile.primary_color = raw_color.lower()

        raw_prefix = (data.get('export_prefix', profile.export_prefix) or '').strip()
        if 'export_prefix' in data:
            cleaned_prefix = _re.sub(r'[^A-Za-z0-9_-]+', '_', raw_prefix).strip('_-')[:30]
            profile.export_prefix = cleaned_prefix or 'ERP'

        if 'login_domain_suffix' in data:
            raw_dom = (data.get('login_domain_suffix') or '').strip().lstrip('@').lower()[:100]
            if raw_dom and not _re.match(r'^[a-z0-9.-]+\.[a-z]{2,}$', raw_dom):
                raise ValidationError("صيغة نطاق البريد التلقائي غير صحيحة (مثال: company.com).")
            profile.login_domain_suffix = raw_dom

        if 'country_code' in data:
            profile.country_code = ((data.get('country_code') or '').strip().upper()[:4]) or 'EG'
        if 'phone_country_code' in data:
            profile.phone_country_code = ((data.get('phone_country_code') or '').strip()[:8]) or '+20'
        if 'week_start_day' in data and str(data.get('week_start_day', '')).strip() != '':
            try:
                wsd = int(str(data.get('week_start_day')).strip())
                if wsd < 0 or wsd > 6:
                    raise ValueError
                profile.week_start_day = wsd
            except (ValueError, TypeError):
                raise ValidationError("يوم بداية الأسبوع يجب أن يكون قيمة صحيحة بين 0 و 6.")
        if 'default_timezone' in data:
            tz_val = (data.get('default_timezone') or '').strip()[:64] or 'Africa/Cairo'
            profile.default_timezone = tz_val
        if 'enable_pharma_fields_present' in data or 'enable_pharma_fields' in data:
            raw_pharma = data.get('enable_pharma_fields', '')
            if isinstance(raw_pharma, bool):
                profile.enable_pharma_fields = raw_pharma
            else:
                profile.enable_pharma_fields = str(raw_pharma).strip().lower() in ('1', 'true', 'on', 'yes')

        if files and 'logo' in files:
            from master_data.media_service import replace_model_file
            replace_model_file(profile, 'logo', files['logo'])

        profile.save()
        cls.clear_cache('company_profile')

        new_values = {
            'company_name': profile.company_name,
            'short_name': profile.short_name,
            'tagline': profile.tagline,
            'commercial_registry': profile.commercial_registry,
            'tax_id': profile.tax_id,
            'phone': profile.phone,
            'address': profile.address,
            'email': profile.email,
            'currency': profile.currency,
            'currency_symbol': profile.currency_symbol,
            'primary_color': profile.primary_color,
            'export_prefix': profile.export_prefix,
            'login_domain_suffix': profile.login_domain_suffix,
            'country_code': profile.country_code,
            'phone_country_code': profile.phone_country_code,
            'week_start_day': profile.week_start_day,
            'default_timezone': profile.default_timezone,
            'default_branch_id': profile.default_branch_id,
            'default_branch_name': selected_branch.name if selected_branch else None,
        }

        AuditLogService.log(
            action_type='SETTINGS_UPDATED',
            module='settings',
            actor=user,
            record_id=profile.id,
            record_name="بيانات وهوية الشركة",
            description="تحديث بيانات وهوية الشركة وإعدادات الفرع الافتراضي",
            previous_values=old_values,
            new_values=new_values,
            status='SUCCESS',
            request=request,
        )
        if branch_changed_fields and selected_branch is not None:
            AuditLogService.log(
                action_type='BRANCH_UPDATED',
                module='hr',
                actor=user,
                record_id=selected_branch.pk,
                record_name=selected_branch.code,
                previous_values=branch_old_vals,
                new_values=branch_new_vals,
                description=f"تحديث موقع وإحداثيات الفرع الافتراضي ({selected_branch.name}) من إعدادات بيانات الشركة",
                status='SUCCESS',
                request=request,
            )
        return profile

    @classmethod
    @transaction.atomic
    def update_location_settings(cls, user, data, request=None) -> LocationSettings:
        """Updates location and distance governance settings with audit logging.

        Role-level GPS bypass permissions are managed exclusively via Role Settings
        (`activities:visits/bypass_gps`); legacy M2M fields are intentionally untouched.
        """
        loc = cls.get_location_settings(force_refresh=True)
        old_values = {
            'tolerance': loc.tolerance,
            'verify_visits': loc.verify_visits,
            'allow_template_distance_override': loc.allow_template_distance_override,
            'verify_unplanned_visit_distance': loc.verify_unplanned_visit_distance,
            'verify_end_visit_distance': loc.verify_end_visit_distance,
            'bypass_reason_mandatory': loc.bypass_reason_mandatory,
            'require_manager_approval_for_agreements': loc.require_manager_approval_for_agreements,
            'notify_on_gps_bypass_start_unplanned': loc.notify_on_gps_bypass_start_unplanned,
            'notify_on_gps_bypass_start_planned': loc.notify_on_gps_bypass_start_planned,
            'notify_on_gps_bypass_end': loc.notify_on_gps_bypass_end,
            'duplicate_visit_window_days': loc.duplicate_visit_window_days,
            'duplicate_visit_account_types': list(loc.duplicate_visit_account_types or []),
            'notify_on_duplicate_visit_confirmed': loc.notify_on_duplicate_visit_confirmed,
        }

        try:
            if 'tolerance' in data:
                loc.tolerance = max(10, int(data.get('tolerance', loc.tolerance)))
            if 'max_verified_accuracy' in data:
                loc.max_verified_accuracy = max(5, int(data.get('max_verified_accuracy', loc.max_verified_accuracy)))
            if 'max_verified_warn_accuracy' in data:
                loc.max_verified_warn_accuracy = max(10, int(data.get('max_verified_warn_accuracy', loc.max_verified_warn_accuracy)))
        except (ValueError, TypeError):
            pass

        # Active controls
        loc.verify_visits = data.get('verify_visits') in ('on', '1', 'true', True)
        loc.allow_template_distance_override = data.get('allow_template_distance_override') in ('on', '1', 'true', True)
        loc.verify_unplanned_visit_distance = data.get('verify_unplanned_visit_distance') in ('on', '1', 'true', True)
        loc.verify_end_visit_distance = data.get('verify_end_visit_distance') in ('on', '1', 'true', True)
        loc.bypass_reason_mandatory = data.get('bypass_reason_mandatory') in ('on', '1', 'true', True)
        if 'require_manager_approval_for_agreements' in data or 'distance_governance_submitted' in data:
            loc.require_manager_approval_for_agreements = data.get('require_manager_approval_for_agreements') in ('on', '1', 'true', True)

        if 'distance_governance_submitted' in data or any(
            k in data for k in (
                'notify_on_gps_bypass_start_unplanned',
                'notify_on_gps_bypass_start_planned',
                'notify_on_gps_bypass_end',
            )
        ):
            loc.notify_on_gps_bypass_start_unplanned = data.get('notify_on_gps_bypass_start_unplanned') in ('on', '1', 'true', True)
            loc.notify_on_gps_bypass_start_planned = data.get('notify_on_gps_bypass_start_planned') in ('on', '1', 'true', True)
            loc.notify_on_gps_bypass_end = data.get('notify_on_gps_bypass_end') in ('on', '1', 'true', True)

        if 'duplicate_visit_window_days' in data:
            try:
                loc.duplicate_visit_window_days = max(1, min(365, int(data.get('duplicate_visit_window_days', loc.duplicate_visit_window_days))))
            except (ValueError, TypeError):
                pass

        if 'duplicate_visit_settings_submitted' in data or 'duplicate_visit_account_types' in data:
            raw_types = data.getlist('duplicate_visit_account_types') if hasattr(data, 'getlist') else (data.get('duplicate_visit_account_types') or [])
            if isinstance(raw_types, str):
                raw_types = [p.strip() for p in raw_types.split(',') if p.strip()]
            from master_data.classification_service import validate_account_types_list
            loc.duplicate_visit_account_types = validate_account_types_list(
                raw_types,
                allow_empty=True,
                existing_values=loc.duplicate_visit_account_types or [],
                field_name='duplicate_visit_account_types',
                request=request,
            )

        if 'duplicate_visit_settings_submitted' in data or 'notify_on_duplicate_visit_confirmed' in data:
            loc.notify_on_duplicate_visit_confirmed = data.get('notify_on_duplicate_visit_confirmed') in ('on', '1', 'true', True)

        # Preserve legacy fields unless explicitly supplied in request payload
        for legacy_bool in (
            'auto_start_location_tracking_service',
            'auto_set_customer_location_in_visit',
            'distance_bypass_requires_approval',
            'require_manager_approval_for_visits',
        ):
            if legacy_bool in data:
                setattr(loc, legacy_bool, data.get(legacy_bool) in ('on', '1', 'true', True))

        loc.save()
        cls.clear_cache('location_settings')

        new_values = {
            'tolerance': loc.tolerance,
            'verify_visits': loc.verify_visits,
            'allow_template_distance_override': loc.allow_template_distance_override,
            'verify_unplanned_visit_distance': loc.verify_unplanned_visit_distance,
            'verify_end_visit_distance': loc.verify_end_visit_distance,
            'bypass_reason_mandatory': loc.bypass_reason_mandatory,
            'require_manager_approval_for_agreements': loc.require_manager_approval_for_agreements,
            'notify_on_gps_bypass_start_unplanned': loc.notify_on_gps_bypass_start_unplanned,
            'notify_on_gps_bypass_start_planned': loc.notify_on_gps_bypass_start_planned,
            'notify_on_gps_bypass_end': loc.notify_on_gps_bypass_end,
            'duplicate_visit_window_days': loc.duplicate_visit_window_days,
            'duplicate_visit_account_types': list(loc.duplicate_visit_account_types or []),
            'notify_on_duplicate_visit_confirmed': loc.notify_on_duplicate_visit_confirmed,
        }

        AuditLogService.log(
            action_type='LOCATION_SETTINGS_UPDATED',
            module='settings',
            actor=user,
            record_id=loc.id,
            record_name="إعدادات الموقع الجغرافي والزيارات",
            description="تحديث إعدادات التحقق من الموقع الجغرافي وسماحية الزيارات وسياسات التجاوز",
            previous_values=old_values,
            new_values=new_values,
            status='SUCCESS',
            request=request,
        )
        return loc

    @classmethod
    @transaction.atomic
    def update_sales_settings(cls, user, data, request=None) -> SalesSettings:
        """Updates sales policies and approval controls with audit logging."""
        sales = cls.get_sales_settings(force_refresh=True)
        old_values = {
            'require_manager_approval': sales.require_manager_approval,
            'apply_stock_on_submission': sales.apply_stock_on_submission,
            'apply_financial_on_submission': sales.apply_financial_on_submission,
        }

        # Active configuration fields
        sales.require_manager_approval = data.get('require_manager_approval') in ('on', '1', 'true', True)
        if 'apply_stock_on_submission' in data or 'submission_posting_submitted' in data:
            sales.apply_stock_on_submission = data.get('apply_stock_on_submission') in ('on', '1', 'true', True)
        if 'apply_financial_on_submission' in data or 'submission_posting_submitted' in data:
            sales.apply_financial_on_submission = data.get('apply_financial_on_submission') in ('on', '1', 'true', True)
        if data.get('tax_mode'):
            sales.tax_mode = data.get('tax_mode')
        if data.get('default_packaging_unit'):
            sales.default_packaging_unit = data.get('default_packaging_unit')

        # Model field backward-compatibility for legacy toggles if present in data
        for bool_field in [
            'require_verification_manager', 'auto_invoice_on_dispatch', 'auto_invoice_on_return',
            'collect_payment_on_invoicing', 'auto_link_accounting_on_collection',
            'auto_close_cash_collection', 'auto_close_collection_on_full_payment', 'use_receipt_books',
            'allow_all_users_to_create'
        ]:
            if bool_field in data:
                setattr(sales, bool_field, data.get(bool_field) in ('on', '1', 'true', True))

        sales.save()
        cls.clear_cache('sales_settings')

        new_values = {
            'require_manager_approval': sales.require_manager_approval,
            'apply_stock_on_submission': sales.apply_stock_on_submission,
            'apply_financial_on_submission': sales.apply_financial_on_submission,
        }

        AuditLogService.log(
            action_type='SALES_SETTINGS_UPDATED',
            module='settings',
            actor=user,
            record_id=sales.id,
            record_name="إعدادات المبيعات",
            description="تحديث إعدادات وسياسات المبيعات والاعتماد",
            previous_values=old_values,
            new_values=new_values,
            status='SUCCESS',
            request=request,
        )
        return sales

    @classmethod
    @transaction.atomic
    def update_purchase_settings(cls, user, data, request=None) -> PurchaseSettings:
        """Updates purchase policies and approval controls with audit logging."""
        purch = cls.get_purchase_settings(force_refresh=True)
        old_values = {
            'require_manager_approval': purch.require_manager_approval,
            'apply_stock_on_submission': purch.apply_stock_on_submission,
            'apply_financial_on_submission': purch.apply_financial_on_submission,
        }

        # Active configuration fields
        purch.require_manager_approval = data.get('require_manager_approval') in ('on', '1', 'true', True)
        if 'apply_stock_on_submission' in data or 'submission_posting_submitted' in data:
            purch.apply_stock_on_submission = data.get('apply_stock_on_submission') in ('on', '1', 'true', True)
        if 'apply_financial_on_submission' in data or 'submission_posting_submitted' in data:
            purch.apply_financial_on_submission = data.get('apply_financial_on_submission') in ('on', '1', 'true', True)
        if data.get('tax_mode'):
            purch.tax_mode = data.get('tax_mode')
        if data.get('default_packaging_unit'):
            purch.default_packaging_unit = data.get('default_packaging_unit')

        # Model field backward-compatibility for legacy toggles if present in data
        for bool_field in [
            'auto_invoice_on_dispatch', 'auto_invoice_on_return', 'auto_close_cash_payment',
            'auto_link_accounting_on_payment', 'auto_close_payment_on_full_settlement',
            'allow_all_users_to_create'
        ]:
            if bool_field in data:
                setattr(purch, bool_field, data.get(bool_field) in ('on', '1', 'true', True))

        purch.save()
        cls.clear_cache('purchase_settings')

        new_values = {
            'require_manager_approval': purch.require_manager_approval,
            'apply_stock_on_submission': purch.apply_stock_on_submission,
            'apply_financial_on_submission': purch.apply_financial_on_submission,
        }

        AuditLogService.log(
            action_type='PURCHASE_SETTINGS_UPDATED',
            module='settings',
            actor=user,
            record_id=purch.id,
            record_name="إعدادات المشتريات",
            description="تحديث إعدادات وسياسات المشتريات والاعتماد",
            previous_values=old_values,
            new_values=new_values,
            status='SUCCESS',
            request=request,
        )
        return purch

    @classmethod
    @transaction.atomic
    def update_inventory_settings(cls, user, data, request=None) -> CompanyProfile:
        """Updates inventory batch/expiry policies with audit logging.

        Warehouse operational permissions (`inventory:memos/manage`, `inventory:transfers/create`,
        `inventory:transfers/approve`) are governed exclusively by Role Settings; legacy M2M
        role fields on CompanyProfile are intentionally untouched.
        """
        profile = cls.get_company_profile(force_refresh=True)
        old_values = {
            'is_batch_mandatory': profile.is_batch_mandatory,
            'is_expiry_mandatory': profile.is_expiry_mandatory,
        }

        if 'use_batch_number' in data:
            profile.use_batch_number = data.get('use_batch_number') in ('on', '1', 'true', True)
        if 'use_expiry_date' in data:
            profile.use_expiry_date = data.get('use_expiry_date') in ('on', '1', 'true', True)
        profile.is_batch_mandatory = data.get('is_batch_mandatory') in ('on', '1', 'true', True)
        profile.is_expiry_mandatory = data.get('is_expiry_mandatory') in ('on', '1', 'true', True)
        profile.save()
        cls.clear_cache('company_profile')

        new_values = {
            'is_batch_mandatory': profile.is_batch_mandatory,
            'is_expiry_mandatory': profile.is_expiry_mandatory,
        }

        AuditLogService.log(
            action_type='INVENTORY_SETTINGS_UPDATED',
            module='settings',
            actor=user,
            record_id=profile.id,
            record_name="إعدادات وسياسات المخازن",
            description="تحديث سياسات التشغيلات وتواريخ الصلاحية بالمخازن",
            previous_values=old_values,
            new_values=new_values,
            status='SUCCESS',
            request=request,
        )
        return profile

    @classmethod
    @transaction.atomic
    def update_user_settings(cls, user, data, request=None) -> UserSettings:
        """Updates representative resource auto-provisioning settings with audit logging."""
        u_settings = cls.get_user_settings(force_refresh=True)
        old_values = {
            'auto_create_rep_warehouse': u_settings.auto_create_rep_warehouse,
            'auto_create_rep_treasury': u_settings.auto_create_rep_treasury,
        }

        u_settings.auto_create_rep_warehouse = data.get('auto_create_rep_warehouse') in ('on', '1', 'true', True)
        u_settings.auto_create_rep_treasury = data.get('auto_create_rep_treasury') in ('on', '1', 'true', True)
        u_settings.save()
        cls.clear_cache('user_settings')

        new_values = {
            'auto_create_rep_warehouse': u_settings.auto_create_rep_warehouse,
            'auto_create_rep_treasury': u_settings.auto_create_rep_treasury,
        }

        AuditLogService.log(
            action_type='SETTINGS_UPDATED',
            module='settings',
            actor=user,
            record_id=u_settings.id,
            record_name="إعدادات موارد المستخدمين",
            description="تحديث إعدادات التخصيص التلقائي لمخازن وخزن المناديب",
            previous_values=old_values,
            new_values=new_values,
            status='SUCCESS',
            request=request,
        )
        return u_settings


    @classmethod
    def get_account_type_report_groups(
        cls,
        active_only: bool = True,
        force_refresh: bool = False,
        request=None,
    ):
        """Return ordered list of configurable AccountTypeReportGroup objects (request-cached)."""
        cache_key = 'account_type_report_groups_active' if active_only else 'account_type_report_groups_all'
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and cache_key in cache:
            return cache[cache_key]
        qs = AccountTypeReportGroup.objects.all().order_by('display_order', 'id')
        if active_only:
            qs = qs.filter(is_active=True)
        groups = list(qs)
        if cache is not None:
            cache[cache_key] = groups
        return groups

    @classmethod
    def get_contact_specialties(
        cls,
        active_only: bool = True,
        force_refresh: bool = False,
        request=None,
    ):
        """Return ordered list of ContactSpecialty lookup objects (request-cached)."""
        cache_key = 'contact_specialties_active' if active_only else 'contact_specialties_all'
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and cache_key in cache:
            return cache[cache_key]
        qs = ContactSpecialty.objects.all().order_by('display_order', 'name', 'id')
        if active_only:
            qs = qs.filter(is_active=True)
        items = list(qs)
        if cache is not None:
            cache[cache_key] = items
        return items

    @classmethod
    def get_contact_account_types(
        cls,
        active_only: bool = True,
        force_refresh: bool = False,
        request=None,
    ):
        """Return ordered list of ContactAccountType lookup objects (request-cached)."""
        cache_key = 'contact_account_types_active' if active_only else 'contact_account_types_all'
        cache = cls._get_cache(request=request)
        if cache is not None and not force_refresh and cache_key in cache:
            return cache[cache_key]
        qs = ContactAccountType.objects.all().order_by('display_order', 'name', 'id')
        if active_only:
            qs = qs.filter(is_active=True)
        items = list(qs)
        if cache is not None:
            cache[cache_key] = items
        return items

    @classmethod
    def get_specialty_names(
        cls,
        active_only: bool = True,
        force_refresh: bool = False,
        request=None,
    ):
        """Return ordered list of canonical ContactSpecialty names."""
        return [
            obj.name
            for obj in cls.get_contact_specialties(
                active_only=active_only,
                force_refresh=force_refresh,
                request=request,
            )
        ]

    @classmethod
    def get_account_type_names(
        cls,
        active_only: bool = True,
        force_refresh: bool = False,
        request=None,
    ):
        """Return ordered list of canonical ContactAccountType names."""
        return [
            obj.name
            for obj in cls.get_contact_account_types(
                active_only=active_only,
                force_refresh=force_refresh,
                request=request,
            )
        ]


def _on_settings_model_changed(sender, **kwargs):
    SettingsService.clear_cache()


from master_data.models import ModuleEntitlement as _ModuleEntitlementModel
for _model_cls in (
    CompanyProfile,
    LocationSettings,
    SalesSettings,
    PurchaseSettings,
    UserSettings,
    AccountTypeReportGroup,
    ContactSpecialty,
    ContactAccountType,
    _ModuleEntitlementModel,
):
    post_save.connect(_on_settings_model_changed, sender=_model_cls)
    post_delete.connect(_on_settings_model_changed, sender=_model_cls)

