import csv
from django.shortcuts import render, redirect, get_object_or_404
from django.db import models
from django.db.models import Q, Count
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import ensure_csrf_cookie
from django.conf import settings as django_settings
from django.contrib.auth.models import Permission
from django.contrib.contenttypes.models import ContentType
from django.contrib import messages
from django.http import HttpResponse, JsonResponse
from .models import User, Role, RoleTag, SecurityAuditLog, RoleModuleScope
from django.db import transaction

MODULE_INFO = [
    {'key': 'contacts', 'name': 'جهات الاتصال (العملاء والموردين)', 'icon': 'contacts'},
    {'key': 'activities', 'name': 'الأنشطة الميدانية والزيارات والاتفاقيات', 'icon': 'explore'},
    {'key': 'sales', 'name': 'المبيعات والطلبات والتحصيلات', 'icon': 'point_of_sale'},
    {'key': 'purchases', 'name': 'المشتريات وأوامر التوريد', 'icon': 'shopping_cart'},
    {'key': 'inventory', 'name': 'المخازن والمخزون والتحويلات', 'icon': 'inventory_2'},
    {'key': 'treasury', 'name': 'الخزينة والمالية والمدفوعات', 'icon': 'payments'},
    {'key': 'catalog', 'name': 'دليل المنتجات والكتالوج', 'icon': 'category'},
    {'key': 'accounts', 'name': 'المستخدمين وإدارة الأدوار', 'icon': 'manage_accounts'},
    {'key': 'accounting', 'name': 'الحسابات العامة والمصروفات', 'icon': 'account_balance'},
    {'key': 'hr', 'name': 'الموارد البشرية والرواتب', 'icon': 'badge'},
]

SCOPE_OPTIONS = [
    ('own', 'سجلات المستخدم فقط (Own)'),
    ('brick', 'الخط الجغرافي المعين (Brick)'),
    ('area', 'المنطقة الرئيسية والمحافظة (Area)'),
    ('all', 'كافة سجلات النظام (All)'),
]
from .services import AuditLogService
from master_data.models import Area
from .permissions import (
    require_permission, require_super_admin, has_perm_or_admin,
    can_user_access_object, get_scoped_queryset, is_accountant,
    is_representative, render_forbidden_response
)
from master_data.pagination_utils import paginate_queryset
from .permission_registry import ERP_PERMISSIONS_CATALOG


def _get_client_ip(request):
    """Utility to extract client IP address for security audit logs."""
    x_forwarded_for = request.META.get('HTTP_X_FORWARDED_FOR')
    if x_forwarded_for:
        ip = x_forwarded_for.split(',')[0].strip()
    else:
        ip = request.META.get('REMOTE_ADDR')
    return ip


def _apply_no_store_headers(response):
    """Prevent browser, proxy, and WebView bfcache from serving stale auth/CSRF pages."""
    response['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
    response['Pragma'] = 'no-cache'
    response['Expires'] = '0'
    return response


@never_cache
@ensure_csrf_cookie
def login_view(request):
    if request.user.is_authenticated:
        return _apply_no_store_headers(redirect('home'))

    if request.method == 'POST':
        from django.core.cache import cache
        from django.utils.http import url_has_allowed_host_and_scheme

        login_input = request.POST.get('email', '').strip()
        password = request.POST.get('password', '')

        client_ip = AuditLogService.get_client_ip(request) or 'unknown'
        throttle_key = f"login_fail:{client_ip}:{login_input.lower()}"
        fail_count = cache.get(throttle_key, 0)
        if fail_count >= 10:
            AuditLogService.log(
                action_type='LOGIN_FAILED',
                module='auth',
                description=f"حظر مؤقت لتكرار محاولات الدخول الفاشلة: {login_input}",
                status='FAILURE',
                request=request
            )
            messages.error(request, "تم تجاوز الحد المسموح لمحاولات تسجيل الدخول. يرجى المحاولة بعد 5 دقائق.")
            return _apply_no_store_headers(render(request, 'accounts/login.html', {'login_input': login_input}, status=429))

        # 1. Try direct authenticate by username or exact email
        user = authenticate(request, username=login_input, password=password)
        if not user:
            # 2. Comprehensive flexible resolution by email, username, or normalized variations
            variants = [
                login_input,
                login_input.replace('_', '.'),
                login_input.replace('.', '_'),
            ]
            if '@' in login_input:
                variants.append(login_input.split('@')[0])
            else:
                try:
                    from master_data.models import CompanyProfile
                    domain_suffix = (getattr(CompanyProfile.get_settings(), 'login_domain_suffix', '') or '').strip().lstrip('@')
                except Exception:
                    domain_suffix = ''
                if domain_suffix:
                    variants.append(f"{login_input}@{domain_suffix}")

            user_obj = User.objects.filter(
                Q(email__in=variants) | Q(username__in=variants)
            ).order_by('id').first()

            if user_obj:
                user = authenticate(request, username=user_obj.username, password=password)

        if user:
            if not user.is_active:
                AuditLogService.log(
                    action_type='LOGIN_FAILED',
                    module='auth',
                    description=f"محاولة تسجيل دخول لحساب معطل: {login_input}",
                    status='FAILURE',
                    request=request
                )
                messages.error(request, "هذا الحساب معطل حالياً. يرجى التواصل مع إدارة النظام.")
                return _apply_no_store_headers(render(request, 'accounts/login.html', {'login_input': login_input}))
            cache.delete(throttle_key)
            login(request, user)
            AuditLogService.log(
                action_type='LOGIN',
                module='auth',
                actor=user,
                target_user=user,
                description=f"تسجيل دخول ناجح للمستخدم: {user.name or user.username} ({user.email})",
                status='SUCCESS',
                request=request
            )
            messages.success(request, f"مرحباً بك مجدداً {user.name or user.username}")
            raw_next = request.GET.get('next') or request.POST.get('next') or ''
            if raw_next and url_has_allowed_host_and_scheme(
                raw_next, allowed_hosts={request.get_host()}, require_https=request.is_secure()
            ):
                return _apply_no_store_headers(redirect(raw_next))
            return _apply_no_store_headers(redirect('home'))
        else:
            cache.set(throttle_key, fail_count + 1, timeout=300)
            AuditLogService.log(
                action_type='LOGIN_FAILED',
                module='auth',
                description=f"محاولة تسجيل دخول فاشلة بالبريد/المعرف: {login_input}",
                status='FAILURE',
                request=request
            )
            messages.error(request, "البريد الإلكتروني أو كلمة المرور غير صحيحة.")
            return _apply_no_store_headers(render(request, 'accounts/login.html', {'login_input': login_input}))

    return _apply_no_store_headers(render(request, 'accounts/login.html'))


@require_POST
@never_cache
def logout_view(request):
    if request.user.is_authenticated:
        device_token = (
            request.POST.get('device_token')
            or request.GET.get('device_token')
            or ''
        ).strip()
        device_uid = (
            request.POST.get('device_uid')
            or request.GET.get('device_uid')
            or ''
        ).strip()
        if device_token or device_uid:
            try:
                from notifications.services import NotificationService
                NotificationService.unregister_device(
                    request.user,
                    device_token=device_token,
                    device_uid=device_uid,
                )
            except Exception:
                pass
        AuditLogService.log(
            action_type='LOGOUT',
            module='auth',
            actor=request.user,
            target_user=request.user,
            description=f"تسجيل خروج للمستخدم: {request.user.name or request.user.username} ({request.user.email})",
            status='SUCCESS',
            request=request
        )
    logout(request)
    messages.info(request, "تم تسجيل الخروج بنجاح.")
    return _apply_no_store_headers(redirect(getattr(django_settings, 'LOGIN_URL', '/auth/login/')))


# ==========================================
# USERS MANAGEMENT
# ==========================================

def get_hierarchical_areas(user=None):
    """
    Returns main root areas with their subareas prefetched,
    scoped if the requesting user is a manager.
    """
    from master_data.models import Area
    from accounts.permissions import get_user_main_areas
    from accounts.scope_service import ScopeResolutionService

    if user and not user.is_superuser and not getattr(user, 'is_super_admin', False):
        acc_scope = ScopeResolutionService.get_user_scope(user, 'accounts', 'manage')
        if acc_scope == 'all':
            main_areas_qs = Area.objects.filter(parent__isnull=True)
        elif acc_scope in ('area', 'brick'):
            main_areas_qs = get_user_main_areas(user)
        else:
            main_areas_qs = Area.objects.none()
    else:
        main_areas_qs = Area.objects.filter(parent__isnull=True)

    return main_areas_qs.prefetch_related('subareas').order_by('name')


def validate_assigned_areas_for_user(request_user, area_ids):
    """
    Validates submitted area IDs:
    - Verifies all IDs exist in the database (rejects invalid/bogus IDs).
    - If request_user is a manager (not superadmin), ensures all submitted IDs belong to the manager's authorized main areas.
    """
    from master_data.models import Area
    from accounts.permissions import get_user_managed_areas

    if not area_ids:
        return True, "", []

    cleaned_ids = []
    for aid in area_ids:
        try:
            cleaned_ids.append(int(aid))
        except (ValueError, TypeError):
            return False, "توجد معرفات مناطق غير صالحة.", []

    valid_count = Area.objects.filter(id__in=cleaned_ids).count()
    if valid_count != len(set(cleaned_ids)):
        return False, "توجد مناطق جغرافية غير صالحة أو غير موجودة بالنظام.", []

    if not request_user.is_superuser and not getattr(request_user, 'is_super_admin', False):
        managed_area_ids = set(get_user_managed_areas(request_user).values_list('id', flat=True))
        if not set(cleaned_ids).issubset(managed_area_ids):
            return False, "لا تمتلك الصلاحية لتعيين مناطق جغرافية خارج نطاق مسؤوليتك الإدارية المعتمدة.", []

    return True, "", cleaned_ids


def _get_filtered_users_queryset(request):
    from master_data.search_utils import filter_by_arabic_search
    from master_data.filter_utils import parse_multi_int, parse_single_int, resolve_scoped_area_brick_filters
    query = request.GET.get('q', '').strip()
    role_ids = parse_multi_int(request.GET, 'role')
    role_filter = str(role_ids[0]) if len(role_ids) == 1 else ''
    status_filter = request.GET.get('status', '').strip()
    main_area_ids, brick_ids, selected_main_areas_chips, selected_bricks_chips = resolve_scoped_area_brick_filters(
        request, 'accounts',
        area_params=('main_area', 'area', 'area_id', 'governorate'),
        brick_params=('brick', 'brick_id'),
    )
    area_filter = str(main_area_ids[0]) if len(main_area_ids) == 1 else ''

    users_qs = (
        User.objects.select_related('role')
        .prefetch_related('assigned_areas', 'assigned_warehouses', 'assigned_vaults')
        .order_by('-created_at')
    )
    users_qs = get_scoped_queryset(users_qs, request.user, 'user')

    if query:
        users_qs = filter_by_arabic_search(
            users_qs,
            ['name', 'username', 'email', 'code', 'mobile'],
            query,
            raw_fields=['username', 'code', 'mobile'],
        )
    if role_ids:
        users_qs = users_qs.filter(role__id__in=role_ids)
    if status_filter == 'active':
        users_qs = users_qs.filter(is_active=True)
    elif status_filter == 'inactive':
        users_qs = users_qs.filter(is_active=False)
    if main_area_ids:
        users_qs = users_qs.filter(
            Q(assigned_areas__id__in=main_area_ids) | Q(assigned_areas__parent_id__in=main_area_ids)
        ).distinct()
    if brick_ids:
        users_qs = users_qs.filter(assigned_areas__id__in=brick_ids).distinct()

    return users_qs, query, role_filter, status_filter, area_filter


@login_required
@require_permission('users:users/list')
def users_list(request):
    """
    User accounts list matching reference ERP:
    Enforces strict RBAC via Role Settings + ScopeResolutionService.
    """
    users_qs, query, role_filter, status_filter, area_filter = _get_filtered_users_queryset(request)

    from master_data.filter_utils import parse_multi_int, resolve_scoped_area_brick_filters
    selected_role_ids = parse_multi_int(request.GET, 'role')
    _, _, selected_main_areas_chips, selected_bricks_chips = resolve_scoped_area_brick_filters(
        request, 'accounts',
        area_params=('main_area', 'area', 'area_id', 'governorate'),
        brick_params=('brick', 'brick_id'),
    )

    active_filters = []
    if query:
        active_filters.append({'label': 'بحث', 'value': query, 'param': 'q'})
    if selected_role_ids:
        for r_obj in Role.objects.filter(pk__in=selected_role_ids):
            active_filters.append({'label': 'الدور', 'value': r_obj.display_name, 'param': 'role', 'remove_value': str(r_obj.id)})
    if status_filter:
        active_filters.append({'label': 'الحالة', 'value': 'مفعل' if status_filter == 'active' else 'معطل', 'param': 'status'})
    for a_chip in selected_main_areas_chips:
        active_filters.append({'label': 'المنطقة', 'value': a_chip['name'], 'param': 'main_area', 'remove_value': str(a_chip['id'])})
    for b_chip in selected_bricks_chips:
        active_filters.append({'label': 'الخط الجغرافي', 'value': b_chip['name'], 'param': 'brick', 'remove_value': str(b_chip['id'])})

    paginator, page_obj = paginate_queryset(request, users_qs, default_per_page=25)

    roles = Role.get_supported_roles()
    if not (getattr(request.user, 'is_super_admin', False) or request.user.is_superuser):
        roles = roles.exclude(name__iexact='superadmin').exclude(is_super=True)

    hierarchical_areas = get_hierarchical_areas(request.user)
    from accounts.scope_service import ScopeResolutionService
    areas = ScopeResolutionService.get_user_managed_areas(
        request.user,
        ScopeResolutionService.get_user_scope(request.user, 'accounts', 'view')
    ).order_by('name')

    users_agg = users_qs.aggregate(
        total_users=Count('id', distinct=True),
        active_users=Count('id', filter=Q(is_active=True), distinct=True),
        inactive_users=Count('id', filter=Q(is_active=False), distinct=True),
    )
    stats = {
        'total_users': users_agg['total_users'] or 0,
        'active_users': users_agg['active_users'] or 0,
        'inactive_users': users_agg['inactive_users'] or 0,
        'roles_count': roles.count(),
    }

    role_options = [{'value': str(r.id), 'label': r.display_name} for r in roles]
    selected_role_str = [str(x) for x in selected_role_ids]
    selected_role_items = [o for o in role_options if o['value'] in selected_role_str]

    context = {
        'users': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'roles': roles,
        'role_options': role_options,
        'selected_role_items': selected_role_items,
        'selected_roles': selected_role_str,
        'selected_main_areas_chips': selected_main_areas_chips,
        'selected_bricks_chips': selected_bricks_chips,
        'areas': areas,
        'hierarchical_areas': hierarchical_areas,
        'query': query,
        'role_filter': role_filter,
        'status_filter': status_filter,
        'active_filters': active_filters,
        'stats': stats,
    }
    return render(request, 'accounts/users_list.html', context)


@login_required
@require_permission('users:users/create')
def user_create(request):
    """
    Dedicated full HTML page for user creation.
    Enforces Role Settings permission + configurable `accounts` manage scope (no hardcoded role names).
    """
    is_super_actor = bool(getattr(request.user, 'is_super_admin', False) or request.user.is_superuser)
    if not is_super_actor:
        from accounts.scope_service import ScopeResolutionService
        if ScopeResolutionService.get_user_scope(request.user, 'accounts', 'manage') not in ('area', 'all'):
            return render_forbidden_response(
                request,
                message='عذراً، لا تمتلك نطاق الصلاحية الإداري الكافي لإنشاء مستخدمين.',
                perm_codename='users:users/create',
            )
    roles = Role.get_supported_roles()
    if not (getattr(request.user, 'is_super_admin', False) or request.user.is_superuser):
        # Manager can only create Representatives in their area
        roles = roles.exclude(name__iexact='superadmin').exclude(is_super=True)

    hierarchical_areas = get_hierarchical_areas(request.user)

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        code = request.POST.get('code', '').strip()
        mobile = request.POST.get('mobile', '').strip()
        password = request.POST.get('password', '')
        confirm_password = request.POST.get('confirm_password', '')
        role_id = request.POST.get('role', '')
        is_active = request.POST.get('is_active') in ('on', 'true', '1', 'True')
        area_ids = request.POST.getlist('assigned_areas')

        form_data = {
            'name': name,
            'email': email,
            'code': code,
            'mobile': mobile,
            'role': role_id,
            'assigned_areas': [int(a) for a in area_ids if a.isdigit()],
        }

        # Server validations
        errors = []
        if not name or not email or not password or not role_id:
            errors.append("يرجى ملء جميع الحقول الإلزامية المطلوبة (الاسم، البريد الإلكتروني، كلمة المرور، الدور).")

        if password and len(password) < 6:
            errors.append("يجب أن تكون كلمة المرور مكونة من 6 أحرف أو أرقام على الأقل.")

        if confirm_password and password != confirm_password:
            errors.append("كلمة المرور وتأكيد كلمة المرور غير متطابقين.")

        if email and (User.objects.filter(email__iexact=email).exists() or User.objects.filter(username__iexact=email).exists()):
            errors.append(f"البريد الإلكتروني '{email}' مسجل بالفعل لمستخدم آخر.")

        role = Role.get_supported_roles().filter(pk=role_id).first()
        if not role:
            errors.append("الدور الوظيفي المحدد غير مدعوم أو غير مفعل في النظام.")
        elif role.is_super and not getattr(request.user, 'is_super_admin', False):
            errors.append("عذراً، لا يمكنك تعيين دور مدير النظام الأعلى (SuperAdmin). هذا الإجراء مقصور على مدراء النظام الأعلى.")
        elif not (getattr(request.user, 'is_super_admin', False) or request.user.is_superuser):
            if not role.is_rep or role.is_manager_role or role.is_super:
                errors.append("مدير المنطقة يمكنه فقط إنشاء حسابات للمندوبين التابعين لمنطقته.")

        is_valid_areas, err_msg_areas, cleaned_area_ids = validate_assigned_areas_for_user(request.user, area_ids)
        if not is_valid_areas:
            errors.append(err_msg_areas)

        if errors:
            for err in errors:
                messages.error(request, err)
            return render(request, 'accounts/user_create.html', {
                'roles': roles,
                'hierarchical_areas': hierarchical_areas,
                'form_data': form_data,
            })

        # Create user
        user = User.objects.create_user(
            username=email,
            email=email,
            password=password,
            name=name,
            code=code,
            mobile=mobile,
            role=role,
            is_active=is_active,
            locale='ar'
        )

        if cleaned_area_ids:
            user.assigned_areas.set(cleaned_area_ids)

        from accounts.services import is_representative, ensure_representative_resources
        if is_representative(user):
            ensure_representative_resources(user)

        # Record Security Audit Log
        AuditLogService.log(
            action_type='USER_CREATED',
            module='accounts',
            actor=request.user,
            target_user=user,
            target_role=role,
            record_id=user.id,
            record_name=user.name,
            new_values={'name': user.name, 'email': user.email, 'role': role.display_name, 'code': user.code, 'mobile': user.mobile},
            description=f"إنشاء حساب مستخدم جديد: {user.name} ({user.email}) وتعيين الدور: {role.display_name}",
            status='SUCCESS',
            request=request,
        )

        messages.success(request, f"تم إنشاء حساب المستخدم '{user.name}' بنجاح.")
        return redirect('user_detail', pk=user.pk)

    return render(request, 'accounts/user_create.html', {
        'roles': roles,
        'hierarchical_areas': hierarchical_areas,
        'form_data': {},
    })


@login_required
@require_permission(['users:users/view', 'users:users/list'])
def user_detail(request, pk):
    """
    Dedicated full HTML page for viewing a user profile, roles, assigned areas,
    warehouses, vaults, and recent audit logs.
    """
    target_user = get_object_or_404(User, pk=pk)

    if not can_user_access_object(request.user, target_user, 'view'):
        return render_forbidden_response(request, message='عذراً، لا تمتلك الصلاحية لعرض بيانات هذا المستخدم.', perm_codename='users:users/list')

    from inventory.models import Warehouse
    from treasury.models import Vault
    from hr.models import Employee

    assigned_areas = target_user.assigned_areas.select_related('parent').all().order_by('name')
    assigned_warehouses = Warehouse.objects.filter(assigned_user=target_user)
    assigned_vaults = Vault.objects.filter(assigned_user=target_user)
    recent_audit_logs = SecurityAuditLog.objects.filter(
        Q(actor=target_user) | Q(target_user=target_user)
    ).order_by('-created_at')[:20]

    can_edit = can_user_access_object(request.user, target_user, 'edit')

    # HR Employee Profile integration (strict permission + object-level DataScope, non-sensitive summary only)
    linked_employee_raw = (
        Employee.objects.select_related('department', 'job_title', 'assigned_branch')
        .filter(user=target_user)
        .first()
    )
    is_self_profile = bool(request.user.pk == target_user.pk)
    is_super_actor = bool(getattr(request.user, 'is_super_admin', False) or request.user.is_superuser)
    has_emp_view_perm = has_perm_or_admin(request.user, 'hr:employees/view')
    has_self_hr_perm = is_self_profile and has_perm_or_admin(request.user, 'hr:self_service/view')
    has_emp_create_perm = has_perm_or_admin(request.user, 'hr:employees/create')

    can_view_linked_employee = False
    if linked_employee_raw is not None:
        if has_self_hr_perm:
            can_view_linked_employee = True
        elif has_emp_view_perm and can_user_access_object(request.user, linked_employee_raw, 'view'):
            can_view_linked_employee = True

    can_create_linked_employee = bool(
        linked_employee_raw is None
        and target_user.is_active
        and has_emp_create_perm
        and (is_super_actor or not (target_user.is_superuser or getattr(target_user, 'is_super_admin', False)))
    )
    show_hr_profile_card = bool(
        can_view_linked_employee
        or has_emp_view_perm
        or has_emp_create_perm
        or has_self_hr_perm
    )

    context = {
        'target_user': target_user,
        'assigned_areas': assigned_areas,
        'assigned_warehouses': assigned_warehouses,
        'warehouses': assigned_warehouses,
        'assigned_vaults': assigned_vaults,
        'vaults': assigned_vaults,
        'recent_audit_logs': recent_audit_logs,
        'can_edit': can_edit,
        'show_hr_profile_card': show_hr_profile_card,
        'has_linked_employee': linked_employee_raw is not None,
        'linked_employee': linked_employee_raw if can_view_linked_employee else None,
        'can_view_linked_employee': can_view_linked_employee,
        'can_create_linked_employee': can_create_linked_employee,
    }
    return render(request, 'accounts/user_detail.html', context)


@login_required
@require_permission('users:users/edit')
def user_edit(request, pk):
    """
    Dedicated full HTML page to edit user profile, role, status, code, and assigned areas with privilege escalation protection.
    """
    target_user = get_object_or_404(User, pk=pk)

    if not can_user_access_object(request.user, target_user, 'edit'):
        return render_forbidden_response(request, message='عذراً، لا تمتلك الصلاحية لتعديل بيانات هذا المستخدم.', perm_codename='users:users/edit')

    # Protect target superadmin: only superadmin can edit another superadmin
    if target_user.is_super_admin and not getattr(request.user, 'is_super_admin', False):
        messages.error(request, "عذراً، لا تمتلك الصلاحية الكافية لتعديل حساب مدير النظام الأعلى.")
        return redirect('users_list')

    roles = Role.get_supported_roles()
    if not (getattr(request.user, 'is_super_admin', False) or request.user.is_superuser):
        roles = roles.exclude(name__iexact='superadmin').exclude(is_super=True)

    hierarchical_areas = get_hierarchical_areas(request.user)

    from inventory.models import Warehouse
    from treasury.models import Vault

    scoped_area_ids = []
    for gov in hierarchical_areas:
        scoped_area_ids.append(gov.id)
        for brick in gov.subareas.all():
            scoped_area_ids.append(brick.id)

    def _get_user_edit_context(user_areas_ids=None):
        return {
            'target_user': target_user,
            'roles': roles,
            'areas': Area.objects.filter(id__in=scoped_area_ids).order_by('name') if scoped_area_ids else Area.objects.none(),
            'hierarchical_areas': hierarchical_areas,
            'selected_area_ids': user_areas_ids if user_areas_ids is not None else list(target_user.assigned_areas.values_list('id', flat=True)),
            'scoped_warehouses': get_scoped_queryset(Warehouse.objects.filter(is_active=True).select_related('area'), request.user, 'warehouse'),
            'scoped_vaults': get_scoped_queryset(Vault.objects.filter(is_active=True).select_related('area'), request.user, 'vault'),
            'current_warehouse': Warehouse.objects.filter(assigned_user=target_user, is_active=True).first(),
            'current_vault': Vault.objects.filter(assigned_user=target_user, is_active=True).first(),
        }

    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        email = request.POST.get('email', '').strip().lower()
        code = request.POST.get('code', '').strip()
        role_id = request.POST.get('role', '')
        mobile = request.POST.get('mobile', '').strip()
        is_active = request.POST.get('is_active') == 'on'

        if not name or not email:
            messages.error(request, "الاسم والبريد الإلكتروني حقول إلزامية.")
            return render(request, 'accounts/user_edit.html', _get_user_edit_context())

        # Check unique email against others
        if User.objects.filter(email__iexact=email).exclude(pk=target_user.pk).exists():
            messages.error(request, f"البريد الإلكتروني '{email}' مسجل لمستخدم آخر.")
            return render(request, 'accounts/user_edit.html', _get_user_edit_context())

        # Safeguard: cannot deactivate last superadmin
        if target_user.is_superuser and not is_active:
            active_superusers = User.objects.filter(is_superuser=True, is_active=True).exclude(pk=target_user.pk).count()
            if active_superusers == 0:
                messages.error(request, "لا يمكن تعطيل مدير النظام الأعلى الأخير للنظام لمنع قفل النظام!")
                return render(request, 'accounts/user_edit.html', _get_user_edit_context())

        old_values = {
            'name': target_user.name,
            'email': target_user.email,
            'role': target_user.role.display_name if target_user.role else 'بدون دور',
            'is_active': target_user.is_active,
            'code': target_user.code,
            'mobile': target_user.mobile,
        }

        old_role = target_user.role
        prev_is_active = target_user.is_active
        target_user.name = name
        target_user.email = email
        target_user.username = email
        target_user.code = code
        target_user.mobile = mobile
        target_user.is_active = is_active

        actor_is_super = getattr(request.user, 'is_super_admin', False) or request.user.is_superuser
        if role_id:
            new_role = Role.get_supported_roles().filter(pk=role_id).first()
            if not new_role:
                messages.error(request, "الدور الوظيفي المحدد غير مدعوم أو غير مفعل في النظام.")
                return render(request, 'accounts/user_edit.html', _get_user_edit_context())
            # Privilege escalation guard: non-superadmin cannot assign SuperAdmin/Manager/Accountant or change own role
            if not actor_is_super:
                if target_user.pk == request.user.pk and new_role.pk != target_user.role_id:
                    messages.error(request, "عذراً، لا يمكنك تعديل دورك الوظيفي بنفسك.")
                    return render(request, 'accounts/user_edit.html', _get_user_edit_context())
                if new_role.is_super or new_role.is_manager_role or not new_role.is_rep:
                    messages.error(request, "عذراً، لا تمتلك الصلاحية لتعيين هذا الدور الوظيفي.")
                    return render(request, 'accounts/user_edit.html', _get_user_edit_context())
            target_user.role = new_role
        else:
            if not actor_is_super:
                messages.error(request, "عذراً، لا يمكنك إزالة الدور الوظيفي للمستخدم.")
                return render(request, 'accounts/user_edit.html', _get_user_edit_context())
            if not target_user.is_superuser:
                target_user.role = None

        # Validate assigned areas BEFORE persisting any user changes (atomic all-or-nothing)
        area_ids = request.POST.getlist('assigned_areas')
        is_valid, err_msg, cleaned_ids = validate_assigned_areas_for_user(request.user, area_ids)
        if not is_valid:
            messages.error(request, err_msg)
            return render(request, 'accounts/user_edit.html', _get_user_edit_context(cleaned_ids))

        from django.db import transaction as _db_transaction
        with _db_transaction.atomic():
            target_user.save()
            target_user.clear_perm_cache()
            target_user.assigned_areas.set(cleaned_ids)

            # Update linked Warehouse and Vault (enforcing object edit scope)
            assigned_warehouse_id = request.POST.get('assigned_warehouse', '').strip()
            assigned_vault_id = request.POST.get('assigned_vault', '').strip()

            if assigned_warehouse_id:
                new_wh = Warehouse.objects.filter(pk=assigned_warehouse_id).first()
                if new_wh and can_user_access_object(request.user, new_wh, 'edit'):
                    for old_wh in Warehouse.objects.filter(assigned_user=target_user).exclude(pk=new_wh.pk):
                        if can_user_access_object(request.user, old_wh, 'edit'):
                            old_wh.assigned_user = None
                            old_wh.save(update_fields=['assigned_user'])
                    new_wh.assigned_user = target_user
                    new_wh.save(update_fields=['assigned_user'])
            elif 'assigned_warehouse' in request.POST:
                for old_wh in Warehouse.objects.filter(assigned_user=target_user):
                    if can_user_access_object(request.user, old_wh, 'edit'):
                        old_wh.assigned_user = None
                        old_wh.save(update_fields=['assigned_user'])

            if assigned_vault_id:
                new_v = Vault.objects.filter(pk=assigned_vault_id).first()
                if new_v and can_user_access_object(request.user, new_v, 'edit'):
                    for old_v in Vault.objects.filter(assigned_user=target_user).exclude(pk=new_v.pk):
                        if can_user_access_object(request.user, old_v, 'edit'):
                            old_v.assigned_user = None
                            old_v.save(update_fields=['assigned_user'])
                    new_v.assigned_user = target_user
                    new_v.save(update_fields=['assigned_user'])
            elif 'assigned_vault' in request.POST:
                for old_v in Vault.objects.filter(assigned_user=target_user):
                    if can_user_access_object(request.user, old_v, 'edit'):
                        old_v.assigned_user = None
                        old_v.save(update_fields=['assigned_user'])

            from accounts.services import is_representative, ensure_representative_resources
            if is_representative(target_user):
                ensure_representative_resources(target_user)

        if prev_is_active and not target_user.is_active:
            from accounts.services import revoke_user_sessions
            revoke_user_sessions(target_user.pk)

        new_values = {
            'name': target_user.name,
            'email': target_user.email,
            'role': target_user.role.display_name if target_user.role else 'بدون دور',
            'is_active': target_user.is_active,
            'code': target_user.code,
            'mobile': target_user.mobile,
            'warehouse': target_user.get_default_warehouse().name if target_user.get_default_warehouse() else None,
            'vault': target_user.get_default_treasury().name if target_user.get_default_treasury() else None,
        }

        # Record Security Audit Log with previous and new values
        AuditLogService.log(
            action_type='USER_UPDATED',
            module='accounts',
            actor=request.user,
            target_user=target_user,
            target_role=target_user.role,
            record_id=target_user.id,
            record_name=target_user.name,
            previous_values=old_values,
            new_values=new_values,
            description=f"تحديث بيانات المستخدم: {target_user.name} (الدور السابق: {old_role}, الدور الجديد: {target_user.role}, الحالة: {'مفعل' if is_active else 'معطل'})",
            status='SUCCESS',
            request=request,
        )

        messages.success(request, f"تم تحديث بيانات المستخدم '{target_user.name}' بنجاح.")
        return redirect('user_detail', pk=target_user.pk)

    return render(request, 'accounts/user_edit.html', _get_user_edit_context())


@login_required
@require_POST
@require_permission('users:users/edit')
def user_reset_password(request, pk):
    """
    Reset user password with server-side validation and audit logging.
    """
    target_user = get_object_or_404(User, pk=pk)

    if not can_user_access_object(request.user, target_user, 'reset_password'):
        return render_forbidden_response(request, message='عذراً، لا تمتلك الصلاحية لتغيير كلمة مرور هذا المستخدم.', perm_codename='users:users/edit')

    if target_user.is_super_admin and not getattr(request.user, 'is_super_admin', False):
        messages.error(request, "عذراً، لا تمتلك الصلاحية لتغيير كلمة مرور مدير النظام الأعلى.")
        return redirect('users_list')

    if request.method == 'POST':
        new_password = request.POST.get('new_password', '').strip()
        confirm_password = request.POST.get('confirm_password', '').strip()

        if len(new_password) < 6:
            messages.error(request, "يجب ألا تقل كلمة المرور عن 6 أحرف.")
            return redirect('user_edit', pk=pk)

        if new_password != confirm_password:
            messages.error(request, "كلمتا المرور غير متطابقتين.")
            return redirect('user_edit', pk=pk)

        target_user.set_password(new_password)
        target_user.save()

        # Invalidate all active sessions for the target user (without revoking admin's own session)
        if target_user.pk != request.user.pk:
            from accounts.services import revoke_user_sessions
            revoke_user_sessions(target_user.pk)

        # Record Security Audit Log
        AuditLogService.log(
            action_type='USER_PASSWORD_RESET',
            module='accounts',
            actor=request.user,
            target_user=target_user,
            record_id=target_user.id,
            record_name=target_user.name,
            description=f"إعادة تعيين كلمة المرور للمستخدم: {target_user.name} ({target_user.email})",
            status='SUCCESS',
            request=request,
        )

        messages.success(request, f"تم تغيير كلمة المرور للمستخدم '{target_user.name}' بنجاح.")
        return redirect('user_detail', pk=pk)

    return redirect('user_detail', pk=pk)


@login_required
@require_POST
@require_permission('users:users/edit')
def user_toggle_status(request, pk):
    """
    Toggles is_active on user with superuser lockout safeguard and audit logging.
    """
    target_user = get_object_or_404(User, pk=pk)

    if not can_user_access_object(request.user, target_user, 'deactivate'):
        return render_forbidden_response(request, message='عذراً، لا تمتلك الصلاحية لتعديل حالة هذا المستخدم.', perm_codename='users:users/edit')

    if target_user.is_super_admin and not (getattr(request.user, 'is_super_admin', False) or request.user.is_superuser):
        return render_forbidden_response(request, message='عذراً، لا تمتلك الصلاحية لتعديل حالة مدير النظام الأعلى.', perm_codename='users:users/edit')

    if target_user.is_active:
        if target_user.is_superuser or target_user.is_super_admin:
            active_supers = User.objects.filter(is_active=True).filter(
                Q(is_superuser=True) | Q(role__is_super=True, role__is_active=True)
            ).exclude(pk=target_user.pk).distinct().count()
            if active_supers == 0:
                messages.error(request, "لا يمكن تعطيل حساب مدير النظام الأعلى الوحيد في النظام!")
                return redirect('users_list')

    prev_status = target_user.is_active
    target_user.is_active = not target_user.is_active
    target_user.save()
    target_user.clear_perm_cache()
    if prev_status and not target_user.is_active:
        from accounts.services import revoke_user_sessions
        revoke_user_sessions(target_user.pk)

    status_str = "تفعيل" if target_user.is_active else "تعطيل"

    # Record Security Audit Log
    AuditLogService.log(
        action_type='USER_STATUS_TOGGLED',
        module='accounts',
        actor=request.user,
        target_user=target_user,
        record_id=target_user.id,
        record_name=target_user.name,
        previous_values={'is_active': prev_status},
        new_values={'is_active': target_user.is_active},
        description=f"{status_str} حساب المستخدم: {target_user.name} ({target_user.email})",
        status='SUCCESS',
        request=request,
    )

    messages.success(request, f"تم {status_str} حساب المستخدم '{target_user.name}' بنجاح.")
    return redirect('users_list')


@login_required
@require_super_admin(redirect_url='users_list')
def user_toggle_bypass_location(request, pk):
    """
    Deprecated per-user toggle endpoint: GPS bypass permission is now configured
    strictly through Role Settings (`activities:visits/bypass_gps`).
    Does not mutate per-user flags and redirects to Roles Settings.
    """
    get_object_or_404(User, pk=pk)
    messages.info(
        request,
        "تم نقل إدارة صلاحية تجاوز قيد المسافة الجغرافية (GPS) إلى شاشة إعدادات الأدوار والصلاحيات (تجاوز قيد المسافة)."
    )
    return redirect('roles_list')


@login_required
@require_permission('users:users/export')
def users_export(request):
    """
    Exports scoped and filtered users list to styled Excel (.xlsx).
    """
    users_qs, _, _, _, _ = _get_filtered_users_queryset(request)
    from master_data.excel_utils import export_to_excel_response

    columns = [
        {'header': 'المعرف', 'key': 'id', 'width': 10, 'align': 'center'},
        {'header': 'الاسم الكامل', 'key': lambda u: u.name or u.username, 'width': 28, 'align': 'right'},
        {'header': 'اسم المستخدم', 'key': 'username', 'width': 22, 'align': 'center'},
        {'header': 'البريد الإلكتروني', 'key': 'email', 'width': 26, 'align': 'center'},
        {'header': 'الكود', 'key': 'code', 'width': 14, 'align': 'center'},
        {'header': 'الدور الوظيفي', 'key': lambda u: u.role.display_name if u.role else ('مدير نظام' if u.is_superuser else '-'), 'width': 20, 'align': 'center'},
        {'header': 'المناطق', 'key': lambda u: '، '.join(a.name for a in u.assigned_areas.all()) or '-', 'width': 28, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda u: 'مفعل' if u.is_active else 'معطل', 'width': 12, 'align': 'center'},
        {'header': 'الهاتف', 'key': 'mobile', 'width': 16, 'align': 'center'},
        {'header': 'تاريخ الإنشاء', 'key': lambda u: u.created_at.strftime('%Y-%m-%d %H:%M') if u.created_at else '', 'width': 18, 'align': 'center'},
    ]
    return export_to_excel_response(
        users_qs,
        columns,
        filename="users_export",
        sheet_title="دليل المستخدمين",
        report_title="تقرير حسابات المستخدمين والصلاحيات",
        user=request.user,
    )


@login_required
@require_permission('users:users/delete')
def user_delete(request, pk):
    """
    Safely delete a user account while preserving financial, inventory, and audit history.
    """
    if request.method != 'POST':
        return render_forbidden_response(request, message='طريقة الطلب غير مسموح بها.', perm_codename='users:users/delete')

    target_user = get_object_or_404(User.objects.select_related('role'), pk=pk)
    if not can_user_access_object(request.user, target_user, 'manage'):
        return render_forbidden_response(request, message='غير مصرح لك بحذف هذا المستخدم خارج نطاق صلاحيتك.', perm_codename='users:users/delete')

    from django.core.exceptions import ValidationError
    from .services import delete_user_safely

    try:
        delete_user_safely(target_user, request.user, request=request)
        messages.success(request, f"تم حذف حساب المستخدم '{target_user.name or target_user.username}' بنجاح مع الحفاظ على سلامة السجلات التاريخية.")
    except ValidationError as e:
        messages.error(request, str(e.message if hasattr(e, 'message') else e))
    except Exception as e:
        messages.error(request, f"تعذر حذف المستخدم: {e}")

    return redirect('users_list')


# ==========================================
# ROLES & PERMISSIONS MANAGEMENT (SUPERADMIN ONLY)
# ==========================================

def get_grouped_permissions():
    """
    Helper returning the hierarchical permission matrix structured by Module -> Pages -> Actions,
    hydrated with database Permission objects (auto-creating any newly registered codenames).
    """
    from .permission_registry import get_all_registered_permissions

    db_perms = {p.codename: p for p in Permission.objects.all()}
    role_ct = None
    for reg in get_all_registered_permissions():
        c = reg['codename']
        if c not in db_perms:
            if role_ct is None:
                role_ct = ContentType.objects.get_for_model(Role)
            p_obj, _ = Permission.objects.get_or_create(
                codename=c,
                defaults={'name': reg['name'][:255], 'content_type': role_ct},
            )
            db_perms[c] = p_obj
        elif db_perms[c].name != reg['name'][:255]:
            db_perms[c].name = reg['name'][:255]
            db_perms[c].save(update_fields=['name'])

    from master_data.module_registry import is_module_enabled
    modules_tree = []
    for mod_key, mod_info in ERP_PERMISSIONS_CATALOG.items():
        if not is_module_enabled(mod_key):
            continue
        root_perm = db_perms.get(mod_info['root_perm'])

        pages_list = []
        for page_key, page_info in mod_info['pages'].items():
            actions_list = []
            for codename, name_ar, action_type in page_info['actions']:
                p_obj = db_perms.get(codename)
                if p_obj:
                    actions_list.append({
                        'perm': p_obj,
                        'codename': codename,
                        'name': name_ar,
                        'action_type': action_type,
                    })
            if actions_list:
                pages_list.append({
                    'code': page_key,
                    'name_ar': page_info['name_ar'],
                    'actions': actions_list,
                })

        modules_tree.append({
            'code': mod_key,
            'name_ar': mod_info['name_ar'],
            'name_en': mod_info['name_en'],
            'icon': mod_info['icon'],
            'root_perm': root_perm,
            'pages': pages_list,
            'total_perms': sum(len(p['actions']) for p in pages_list) + (1 if root_perm else 0),
        })

    return modules_tree


@login_required
@require_super_admin()
def roles_list(request):
    """
    Roles list matching reference ERP (SuperAdmin only):
    Columns: المعرف, الاسم, مفعل, إجراءات (Edit pencil, Duplicate copy, Delete)
    """
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '').strip()

    roles = Role.objects.annotate(users_count=models.Count('users')).prefetch_related('tags').order_by('id')

    if query:
        roles = roles.filter(
            Q(name__icontains=query) |
            Q(display_name__icontains=query) |
            Q(description__icontains=query)
        )

    if status_filter == 'active':
        roles = roles.filter(is_active=True)
    elif status_filter == 'inactive':
        roles = roles.filter(is_active=False)

    active_filters = []
    if query:
        active_filters.append({'label': 'بحث', 'value': query, 'param': 'q'})
    if status_filter:
        active_filters.append({'label': 'الحالة', 'value': 'مفعل' if status_filter == 'active' else 'معطل', 'param': 'status'})

    paginator, page_obj = paginate_queryset(request, roles, default_per_page=25)

    return render(request, 'accounts/roles_list.html', {
        'roles': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'query': query,
        'status_filter': status_filter,
        'active_filters': active_filters,
    })


@login_required
@require_super_admin()
def roles_export(request):
    """Export roles & permission counts to Excel (SuperAdmin only)."""
    from master_data.excel_utils import export_to_excel_response
    query = request.GET.get('q', '').strip()
    status_filter = request.GET.get('status', '').strip()

    roles = Role.objects.annotate(
        users_count=models.Count('users', distinct=True),
        perms_count=models.Count('permissions', distinct=True),
    ).order_by('id')
    if query:
        roles = roles.filter(
            Q(name__icontains=query) |
            Q(display_name__icontains=query) |
            Q(description__icontains=query)
        )
    if status_filter == 'active':
        roles = roles.filter(is_active=True)
    elif status_filter == 'inactive':
        roles = roles.filter(is_active=False)

    columns = [
        {'header': 'المعرف', 'key': 'id', 'width': 10, 'align': 'center'},
        {'header': 'الاسم البرمجي', 'key': 'name', 'width': 20, 'align': 'center'},
        {'header': 'الاسم المعروض', 'key': 'display_name', 'width': 28, 'align': 'right'},
        {'header': 'الوصف', 'key': 'description', 'width': 35, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda r: 'مفعل' if r.is_active else 'معطل', 'width': 14, 'align': 'center'},
        {'header': 'عدد المستخدمين', 'key': 'users_count', 'width': 16, 'align': 'center'},
        {'header': 'عدد الصلاحيات', 'key': 'perms_count', 'width': 16, 'align': 'center'},
    ]
    return export_to_excel_response(
        roles,
        columns,
        filename='roles_export',
        sheet_title='الأدوار والصلاحيات',
        report_title='تقرير الأدوار والصلاحيات',
        user=request.user,
    )


@login_required
@require_super_admin()
def role_create(request):
    """
    Create a new role with attributes, tags, and hierarchical permissions (SuperAdmin only).
    """
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        display_name = request.POST.get('display_name', '').strip() or name
        description = request.POST.get('description', '').strip()

        if not name:
            messages.error(request, "اسم الدور البرمجي حقل إلزامي.")
            return redirect('role_create')

        if Role.objects.filter(name__iexact=name).exists():
            messages.error(request, f"الدور '{name}' موجود بالفعل.")
            return redirect('role_create')

        is_super = request.POST.get('is_super') == 'on'
        if is_super and not getattr(request.user, 'is_super_admin', False):
            messages.error(request, "لا يمكن إنشاء دور سوبر إلا بواسطة مدير النظام الأعلى.")
            return redirect('roles_list')

        valid_scopes = {k for k, _ in RoleModuleScope.SCOPE_CHOICES}
        parsed_scopes = []
        for m_info in MODULE_INFO:
            m = m_info['key']
            v_scope = (request.POST.get(f"view_scope_{m}", 'own') or 'own').strip()
            m_scope = (request.POST.get(f"manage_scope_{m}", 'own') or 'own').strip()
            if v_scope not in valid_scopes or m_scope not in valid_scopes:
                messages.error(request, f"قيمة نطاق الصلاحية غير صالحة للقسم '{m}'.")
                return redirect('role_create')
            parsed_scopes.append((m, v_scope, m_scope))

        from django.db import transaction
        with transaction.atomic():
            role = Role.objects.create(
                name=name,
                display_name=display_name,
                description=description,
                is_active=request.POST.get('is_active') == 'on',
                is_super=is_super,
                is_sales_team=request.POST.get('is_sales_team') == 'on',
                is_area_manager=request.POST.get('is_area_manager') == 'on',
                is_sub_area_manager=request.POST.get('is_sub_area_manager') == 'on',
                is_rep=request.POST.get('is_rep') == 'on',
                can_hold_vault=request.POST.get('can_hold_vault') == 'on',
                has_sales_targets=request.POST.get('has_sales_targets') == 'on',
                is_contact_manager=request.POST.get('is_contact_manager') == 'on',
                is_main_area_bound=request.POST.get('is_main_area_bound') == 'on',
                is_sub_area_bound=request.POST.get('is_sub_area_bound') == 'on',
            )

            # Tags
            tag_ids = request.POST.getlist('tags')
            if tag_ids:
                role.tags.set(tag_ids)

            # Permissions
            perm_ids = request.POST.getlist('permissions')
            if perm_ids:
                role.permissions.set(perm_ids)

            # Module Scopes
            for m, v_scope, m_scope in parsed_scopes:
                RoleModuleScope.objects.update_or_create(
                    role=role,
                    module=m,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope}
                )

            # Notification Rules (if submitted from Role Settings Tab 3)
            _save_role_notification_rules(role, request)

            # Record Security Audit Log
            SecurityAuditLog.objects.create(
                actor=request.user,
                action_type='ROLE_CREATED',
                target_role=role,
                description=f"إنشاء دور صلاحيات جديد: {role.display_name} ({role.name}) وتعيين {role.permissions.count()} صلاحية.",
                ip_address=_get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', ''),
            )

        messages.success(request, f"تم إنشاء الدور '{role.display_name}' بنجاح.")
        return redirect('roles_list')

    all_tags = RoleTag.objects.all().order_by('tag')
    modules_tree = get_grouped_permissions()
    scopes_map = {m['key']: ('own', 'own') for m in MODULE_INFO}
    module_scopes_display = [
        {
            'key': m['key'],
            'name': m['name'],
            'icon': m['icon'],
            'view_scope': 'own',
            'manage_scope': 'own',
        }
        for m in MODULE_INFO
    ]
    return render(request, 'accounts/role_form.html', {
        'role': None,
        'all_tags': all_tags,
        'modules_tree': modules_tree,
        'module_scopes': module_scopes_display,
        'scope_options': SCOPE_OPTIONS,
        'notification_groups': _build_role_notification_context(None),
        'notification_total_events': _get_notif_total_events(),
        'delivery_mode_choices': _get_notif_delivery_choices(),
        'active_users_for_rules': User.objects.filter(is_active=True).order_by('name'),
        'is_create': True,
    })


def _get_notif_delivery_choices():
    from notifications.models import RoleNotificationRule
    return RoleNotificationRule.DELIVERY_MODE_CHOICES


def _get_notif_total_events():
    from notifications.registry import NOTIFICATION_EVENTS_CATALOG
    return len(NOTIFICATION_EVENTS_CATALOG)


def _build_role_notification_context(role):
    from notifications.registry import get_grouped_notification_events
    from notifications.models import RoleNotificationRule

    existing = {}
    if role:
        for r in RoleNotificationRule.objects.filter(role=role).prefetch_related('specific_users'):
            existing[r.event_code] = r

    from master_data.module_registry import is_module_enabled
    groups = []
    for grp in get_grouped_notification_events():
        if not is_module_enabled(grp['code']):
            continue
        rows = []
        for ev in grp['events']:
            rule = existing.get(ev['code'])
            rows.append({
                'code': ev['code'],
                'name_ar': ev['name_ar'],
                'severity': ev.get('default_severity', 'info'),
                'is_enabled': rule.is_enabled if rule else False,
                'delivery_mode': rule.delivery_mode if rule else ev.get('default_delivery_mode', 'all_in_scope'),
                'same_area_only': rule.same_area_only if rule else True,
                'include_record_owner': rule.include_record_owner if rule else (ev.get('default_delivery_mode') == 'record_owner_only'),
                'include_actor': rule.include_actor if rule else False,
                'specific_user_ids': set(rule.specific_users.values_list('id', flat=True)) if rule else set(),
            })
        groups.append({
            'code': grp['code'],
            'name_ar': grp['name_ar'],
            'icon': grp['icon'],
            'events': rows,
        })
    return groups


def _save_role_notification_rules(role, request):
    if request.POST.get('notification_rules_submitted') != '1':
        return
    from notifications.registry import NOTIFICATION_EVENTS_CATALOG
    from notifications.models import RoleNotificationRule

    valid_modes = {c[0] for c in RoleNotificationRule.DELIVERY_MODE_CHOICES}
    for ev in NOTIFICATION_EVENTS_CATALOG:
        code = ev['code']
        enabled = request.POST.get(f"notif_enabled__{code}") in ('on', '1', 'true')
        mode = request.POST.get(f"notif_mode__{code}", ev.get('default_delivery_mode', 'all_in_scope'))
        if mode not in valid_modes:
            mode = 'all_in_scope'
        same_area = request.POST.get(f"notif_same_area__{code}") in ('on', '1', 'true')
        inc_owner = request.POST.get(f"notif_inc_owner__{code}") in ('on', '1', 'true')
        inc_actor = request.POST.get(f"notif_inc_actor__{code}") in ('on', '1', 'true')
        rule, _ = RoleNotificationRule.objects.update_or_create(
            role=role,
            event_code=code,
            defaults={
                'is_enabled': enabled,
                'delivery_mode': mode,
                'same_area_only': same_area,
                'include_record_owner': inc_owner,
                'include_actor': inc_actor,
            },
        )
        if mode == 'specific_users':
            raw_uids = [int(x) for x in request.POST.getlist(f"notif_users__{code}") if str(x).isdigit()]
            rule.specific_users.set(raw_uids)
        else:
            rule.specific_users.clear()


@login_required
@require_super_admin()
def role_edit(request, pk):
    """
    Role edit dossier matching reference ERP (/settings/roles/edit/<id>):
    Attributes switches, Tags dropdown, Granular Permissions Matrix.
    """
    role = get_object_or_404(Role, pk=pk)

    if request.method == 'POST':
        valid_scopes = {k for k, _ in RoleModuleScope.SCOPE_CHOICES}
        parsed_scopes = []
        for m_info in MODULE_INFO:
            m = m_info['key']
            v_scope = (request.POST.get(f"view_scope_{m}", 'own') or 'own').strip()
            m_scope = (request.POST.get(f"manage_scope_{m}", 'own') or 'own').strip()
            if v_scope not in valid_scopes or m_scope not in valid_scopes:
                messages.error(request, f"قيمة نطاق الصلاحية غير صالحة للقسم '{m}'.")
                return redirect('role_edit', pk=pk)
            parsed_scopes.append((m, v_scope, m_scope))

        from django.db import transaction
        prev_snapshot = {
            'display_name': role.display_name,
            'is_active': role.is_active,
            'is_super': role.is_super,
            'is_area_manager': role.is_area_manager,
            'is_sub_area_manager': role.is_sub_area_manager,
            'is_rep': role.is_rep,
            'can_hold_vault': role.can_hold_vault,
        }
        with transaction.atomic():
            # Protect system SuperAdmin role (case-insensitive)
            if role.name.lower() == 'superadmin' or role.is_super:
                # Cannot rename or de-escalate SuperAdmin
                role.is_active = True
                role.is_super = True
            else:
                role.is_active = request.POST.get('is_active') == 'on'
                role.is_super = request.POST.get('is_super') == 'on'

            submitted_display_name = request.POST.get('display_name', role.display_name).strip()
            role.display_name = submitted_display_name or role.display_name
            role.description = request.POST.get('description', '').strip()

            # Update attributes switches
            role.is_area_manager = request.POST.get('is_area_manager') == 'on'
            role.is_sub_area_manager = request.POST.get('is_sub_area_manager') == 'on'
            role.is_rep = request.POST.get('is_rep') == 'on'
            role.can_hold_vault = request.POST.get('can_hold_vault') == 'on'
            if 'is_sales_team' in request.POST:
                role.is_sales_team = request.POST.get('is_sales_team') == 'on'
            if 'has_sales_targets' in request.POST:
                role.has_sales_targets = request.POST.get('has_sales_targets') == 'on'
            if 'is_contact_manager' in request.POST:
                role.is_contact_manager = request.POST.get('is_contact_manager') == 'on'
            if 'is_main_area_bound' in request.POST:
                role.is_main_area_bound = request.POST.get('is_main_area_bound') == 'on'
            if 'is_sub_area_bound' in request.POST:
                role.is_sub_area_bound = request.POST.get('is_sub_area_bound') == 'on'
            role.save()

            # Update Tags if provided
            if 'tags' in request.POST:
                tag_ids = request.POST.getlist('tags')
                role.tags.set(tag_ids)

            # Update Permissions
            perm_ids = request.POST.getlist('permissions')
            role.permissions.set(perm_ids)

            # Update Module Scopes (pre-validated above)
            for m, v_scope, m_scope in parsed_scopes:
                RoleModuleScope.objects.update_or_create(
                    role=role,
                    module=m,
                    defaults={'view_scope': v_scope, 'manage_scope': m_scope}
                )

            # Update Notification Rules (Tab 3)
            _save_role_notification_rules(role, request)

            # Record Security Audit Log inside the same atomic transaction
            new_snapshot = {
                'display_name': role.display_name,
                'is_active': role.is_active,
                'is_super': role.is_super,
                'is_area_manager': role.is_area_manager,
                'is_sub_area_manager': role.is_sub_area_manager,
                'is_rep': role.is_rep,
                'can_hold_vault': role.can_hold_vault,
            }
            SecurityAuditLog.objects.create(
                actor=request.user,
                action_type='ROLE_UPDATED',
                module='accounts',
                record_id=str(role.pk),
                record_name=role.display_name,
                target_role=role,
                previous_values=prev_snapshot,
                new_values=new_snapshot,
                description=f"تعديل دور الصلاحيات: {role.display_name} ({role.name}) - تم حفظ {role.permissions.count()} صلاحية.",
                ip_address=_get_client_ip(request),
                user_agent=request.META.get('HTTP_USER_AGENT', ''),
            )

        # Invalidate cached permissions on current request user if applicable
        if request.user.role_id == role.pk:
            request.user.clear_perm_cache()

        messages.success(request, f"تم حفظ تعديلات الدور '{role.display_name}' بنجاح.")
        return redirect('roles_list')

    all_tags = RoleTag.objects.all().order_by('tag')
    role_tag_ids = set(role.tags.values_list('id', flat=True))
    role_perm_ids = set(role.permissions.values_list('id', flat=True))
    modules_tree = get_grouped_permissions()

    scopes_map = {rms.module: (rms.view_scope, rms.manage_scope) for rms in role.module_scopes.all()}
    module_scopes_display = []
    for m in MODULE_INFO:
        v_s, m_s = scopes_map.get(m['key'], ('own', 'own'))
        module_scopes_display.append({
            'key': m['key'],
            'name': m['name'],
            'icon': m['icon'],
            'view_scope': v_s,
            'manage_scope': m_s,
        })

    return render(request, 'accounts/role_form.html', {
        'role': role,
        'all_tags': all_tags,
        'role_tag_ids': role_tag_ids,
        'role_perm_ids': role_perm_ids,
        'modules_tree': modules_tree,
        'module_scopes': module_scopes_display,
        'scope_options': SCOPE_OPTIONS,
        'notification_groups': _build_role_notification_context(role),
        'notification_total_events': _get_notif_total_events(),
        'delivery_mode_choices': _get_notif_delivery_choices(),
        'active_users_for_rules': User.objects.filter(is_active=True).order_by('name'),
        'is_create': False,
    })


@login_required
@require_POST
@require_super_admin()
def role_duplicate(request, pk):
    """
    Duplicates an existing role deeply with all attributes, tags, and permissions.
    """
    original = get_object_or_404(Role, pk=pk)

    base_name = f"{original.name}_copy"
    counter = 1
    new_name = base_name
    while Role.objects.filter(name=new_name).exists():
        counter += 1
        new_name = f"{base_name}_{counter}"

    new_display = f"{original.display_name} (نسخة)"

    clone = Role.objects.create(
        name=new_name,
        display_name=new_display,
        description=original.description,
        is_system=False,
        is_active=original.is_active,
        is_super=False, # Clones are never super by default
        is_sales_team=original.is_sales_team,
        is_area_manager=original.is_area_manager,
        is_sub_area_manager=original.is_sub_area_manager,
        is_rep=original.is_rep,
        can_hold_vault=original.can_hold_vault,
        has_sales_targets=original.has_sales_targets,
        is_contact_manager=original.is_contact_manager,
        is_main_area_bound=original.is_main_area_bound,
        is_sub_area_bound=original.is_sub_area_bound,
    )

    clone.tags.set(original.tags.all())
    clone.permissions.set(original.permissions.all())
    for scope_row in original.module_scopes.all():
        RoleModuleScope.objects.create(
            role=clone,
            module=scope_row.module,
            view_scope=scope_row.view_scope,
            manage_scope=scope_row.manage_scope,
        )

    from notifications.models import RoleNotificationRule
    for rule in RoleNotificationRule.objects.filter(role=original).prefetch_related('specific_users'):
        cloned_rule = RoleNotificationRule.objects.create(
            role=clone,
            event_code=rule.event_code,
            is_enabled=rule.is_enabled,
            delivery_mode=rule.delivery_mode,
            same_area_only=rule.same_area_only,
            include_record_owner=rule.include_record_owner,
            include_actor=rule.include_actor,
        )
        cloned_rule.specific_users.set(rule.specific_users.all())

    SecurityAuditLog.objects.create(
        actor=request.user,
        action_type='ROLE_DUPLICATED',
        target_role=clone,
        description=f"استنساخ دور صلاحيات من '{original.display_name}' إلى '{clone.display_name}' ({clone.name})",
        ip_address=_get_client_ip(request),
        user_agent=request.META.get('HTTP_USER_AGENT', ''),
    )

    messages.success(request, f"تم استنساخ الدور بنجاح: '{clone.display_name}'.")
    return redirect('role_edit', pk=clone.pk)


@login_required
@require_POST
@require_super_admin()
def role_delete(request, pk):
    """
    Delete custom role (safeguarded against deleting system roles or roles with assigned users).
    """
    role = get_object_or_404(Role, pk=pk)
    if role.is_system or role.is_super or role.name.lower() == 'superadmin':
        messages.error(request, "لا يمكن حذف الأدوار النظامية الأساسية.")
        return redirect('roles_list')

    if role.users.exists():
        messages.error(request, f"لا يمكن حذف الدور '{role.display_name}' لأنه مرتبط بـ {role.users.count()} مستخدم.")
        return redirect('roles_list')

    name = role.display_name
    role_id = role.id
    role.delete()

    SecurityAuditLog.objects.create(
        actor=request.user,
        action_type='ROLE_DELETED',
        description=f"حذف دور الصلاحيات: {name} (ID: {role_id})",
        ip_address=_get_client_ip(request),
        user_agent=request.META.get('HTTP_USER_AGENT', ''),
    )

    messages.success(request, f"تم حذف الدور '{name}' بنجاح.")
    return redirect('roles_list')


# ==========================================
# SECURITY AUDIT LOGS (SUPERADMIN ONLY)
# ==========================================
# AUDIT LOGS MANAGEMENT
# ==========================================

@login_required
@require_permission('users:users/list')
def accounts_search_areas_api(request):
    """Scoped governorates autocomplete for Accounts Users list (decoupled from Contacts permission)."""
    from accounts.scope_service import ScopeResolutionService
    from master_data.search_utils import filter_by_arabic_search
    q = (request.GET.get('q') or '').strip()
    is_super = bool(request.user.is_superuser or getattr(request.user, 'is_super_admin', False))
    qs = Area.objects.filter(parent__isnull=True, is_company_area=False).order_by('name') if is_super else ScopeResolutionService.get_scoped_choices(request.user, 'governorates', 'accounts').order_by('name')
    if q:
        qs = filter_by_arabic_search(qs, q, ['name', 'code'])
    results = [{'id': a.id, 'name': a.name, 'code': a.code or ''} for a in qs[:60]]
    return JsonResponse({'results': results})


@login_required
@require_permission('users:users/list')
def accounts_search_bricks_api(request):
    """Scoped bricks autocomplete for Accounts Users list (decoupled from Contacts permission)."""
    from accounts.scope_service import ScopeResolutionService
    from master_data.filter_utils import parse_multi_int
    from master_data.search_utils import filter_by_arabic_search
    q = (request.GET.get('q') or '').strip()
    parent_ids = parse_multi_int(request.GET, 'main_area', 'parent_id', 'area_id')
    is_super = bool(request.user.is_superuser or getattr(request.user, 'is_super_admin', False))
    qs = Area.objects.filter(parent__isnull=False, is_company_area=False).select_related('parent').order_by('parent__name', 'name') if is_super else ScopeResolutionService.get_scoped_choices(request.user, 'bricks', 'accounts').select_related('parent').order_by('parent__name', 'name')
    if parent_ids:
        qs = qs.filter(parent_id__in=parent_ids)
    if q:
        qs = filter_by_arabic_search(qs, q, ['name', 'code', 'parent__name'])
    results = [
        {'id': b.id, 'name': b.name, 'code': b.code or '', 'parent_id': b.parent_id, 'parent_name': b.parent.name if b.parent else ''}
        for b in qs[:80]
    ]
    return JsonResponse({'results': results})


@login_required
@require_super_admin()
@require_permission('settings:auditLogs/view')
def audit_logs_list(request):
    """
    Comprehensive Audit history for all ERP operations:
    Filterable by module, action_type, actor/user, search query (records, IDs, names), and date range.
    Includes previous and new value tracking with server-side pagination.
    """
    from datetime import datetime, time
    from django.utils import timezone
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from master_data.date_filter_utils import resolve_date_range

    mod_dict = dict(SecurityAuditLog.MODULE_CHOICES)
    act_dict = dict(SecurityAuditLog.ACTION_CHOICES)
    selected_modules = parse_multi_str(request.GET, 'module')
    selected_actions = parse_multi_str(request.GET, 'action')
    module_filter = selected_modules[0] if len(selected_modules) == 1 else ''
    action_filter = selected_actions[0] if len(selected_actions) == 1 else ''
    selected_user_ids = parse_multi_int(request.GET, 'user')
    user_filter = str(selected_user_ids[0]) if len(selected_user_ids) == 1 else ''
    parsed_from, parsed_to, active_preset, date_from, date_to = resolve_date_range(request, default_preset='all_time')
    query = request.GET.get('q', '').strip()

    logs_qs = SecurityAuditLog.objects.select_related('actor', 'target_user', 'target_role').order_by('-created_at')

    if selected_modules:
        logs_qs = logs_qs.filter(module__in=selected_modules)

    if selected_actions:
        logs_qs = logs_qs.filter(action_type__in=selected_actions)

    if selected_user_ids:
        logs_qs = logs_qs.filter(actor_id__in=selected_user_ids)

    if parsed_from:
        df_aware = timezone.make_aware(datetime.combine(parsed_from, time.min))
        logs_qs = logs_qs.filter(created_at__gte=df_aware)

    if parsed_to:
        dt_aware = timezone.make_aware(datetime.combine(parsed_to, time.max))
        logs_qs = logs_qs.filter(created_at__lte=dt_aware)

    if query:
        logs_qs = logs_qs.filter(
            Q(description__icontains=query) |
            Q(record_id__icontains=query) |
            Q(record_name__icontains=query) |
            Q(actor__name__icontains=query) |
            Q(actor__username__icontains=query) |
            Q(target_user__name__icontains=query) |
            Q(ip_address__icontains=query)
        )

    active_filters = []
    for m in selected_modules:
        active_filters.append({'label': 'الموديول', 'value': mod_dict.get(m, m), 'param': 'module', 'remove_value': m})
    for a in selected_actions:
        action_lbl = SecurityAuditLog.get_label_for_action(a)
        active_filters.append({'label': 'نوع العملية', 'value': action_lbl, 'param': 'action', 'remove_value': a})
    if selected_user_ids:
        for u_obj in User.objects.filter(pk__in=selected_user_ids):
            active_filters.append({'label': 'المستخدم', 'value': u_obj.name or u_obj.username, 'param': 'user', 'remove_value': str(u_obj.id)})
    if active_preset and active_preset not in ('all_time', 'custom'):
        preset_labels = {
            'today': 'اليوم', 'yesterday': 'أمس', 'last_7_days': 'آخر 7 أيام',
            'last_30_days': 'آخر 30 يوم', 'this_month': 'هذا الشهر',
            'last_month': 'الشهر الماضي', 'this_year': 'هذه السنة',
        }
        active_filters.append({'label': 'الفترة', 'value': preset_labels.get(active_preset, active_preset), 'param': 'preset'})
    else:
        if date_from:
            active_filters.append({'label': 'من تاريخ', 'value': date_from, 'param': 'date_from'})
        if date_to:
            active_filters.append({'label': 'إلى تاريخ', 'value': date_to, 'param': 'date_to'})
    if query:
        active_filters.append({'label': 'بحث', 'value': query, 'param': 'q'})

    paginator, page_obj = paginate_queryset(request, logs_qs, default_per_page=25)

    all_users = User.objects.filter(is_active=True).order_by('name')
    user_options = [{'value': str(u.id), 'label': u.name or u.username} for u in all_users]
    selected_user_str = [str(x) for x in selected_user_ids]
    selected_user_items = [o for o in user_options if o['value'] in selected_user_str]

    module_options = [{'value': k, 'label': v} for k, v in SecurityAuditLog.MODULE_CHOICES]
    selected_module_items = [o for o in module_options if o['value'] in selected_modules]
    action_options = [{'value': k, 'label': v} for k, v in SecurityAuditLog.ACTION_CHOICES]
    selected_action_items = [o for o in action_options if o['value'] in selected_actions]

    return render(request, 'accounts/audit_logs.html', {
        'logs': page_obj.object_list,
        'page_obj': page_obj,
        'paginator': paginator,
        'module_choices': SecurityAuditLog.MODULE_CHOICES,
        'action_choices': SecurityAuditLog.ACTION_CHOICES,
        'module_options': module_options,
        'selected_module_items': selected_module_items,
        'selected_modules': selected_modules,
        'action_options': action_options,
        'selected_action_items': selected_action_items,
        'selected_actions': selected_actions,
        'user_options': user_options,
        'selected_user_items': selected_user_items,
        'selected_user_ids': selected_user_str,
        'module_filter': module_filter,
        'action_filter': action_filter,
        'user_filter': user_filter,
        'active_preset': active_preset,
        'date_from': date_from,
        'date_to': date_to,
        'query': query,
        'active_filters': active_filters,
        'users': all_users,
    })


@login_required
@require_super_admin()
@require_permission('settings:auditLogs/export')
def audit_logs_export(request):
    """Export filtered SecurityAuditLog records to Excel."""
    from datetime import datetime, time
    from django.utils import timezone
    from master_data.excel_utils import export_to_excel_response
    from master_data.filter_utils import parse_multi_int, parse_multi_str
    from master_data.date_filter_utils import resolve_date_range

    selected_modules = parse_multi_str(request.GET, 'module')
    selected_actions = parse_multi_str(request.GET, 'action')
    selected_user_ids = parse_multi_int(request.GET, 'user')
    parsed_from, parsed_to, _, _, _ = resolve_date_range(request, default_preset='all_time')
    query = request.GET.get('q', '').strip()

    logs_qs = SecurityAuditLog.objects.select_related('actor', 'target_user', 'target_role').order_by('-created_at')
    if selected_modules:
        logs_qs = logs_qs.filter(module__in=selected_modules)
    if selected_actions:
        logs_qs = logs_qs.filter(action_type__in=selected_actions)
    if selected_user_ids:
        logs_qs = logs_qs.filter(actor_id__in=selected_user_ids)
    if parsed_from:
        logs_qs = logs_qs.filter(created_at__gte=timezone.make_aware(datetime.combine(parsed_from, time.min)))
    if parsed_to:
        logs_qs = logs_qs.filter(created_at__lte=timezone.make_aware(datetime.combine(parsed_to, time.max)))
    if query:
        logs_qs = logs_qs.filter(
            Q(description__icontains=query) |
            Q(record_id__icontains=query) |
            Q(record_name__icontains=query) |
            Q(actor__name__icontains=query) |
            Q(actor__username__icontains=query) |
            Q(target_user__name__icontains=query) |
            Q(ip_address__icontains=query)
        )

    columns = [
        {'header': 'التاريخ والوقت', 'key': lambda l: l.created_at.strftime('%Y-%m-%d %H:%M:%S') if l.created_at else '', 'width': 20, 'align': 'center'},
        {'header': 'الموديول', 'key': lambda l: l.get_module_display(), 'width': 18, 'align': 'center'},
        {'header': 'نوع العملية', 'key': lambda l: l.get_action_type_display(), 'width': 24, 'align': 'center'},
        {'header': 'المنفذ', 'key': lambda l: (l.actor.name or l.actor.username) if l.actor else 'النظام تلقائياً', 'width': 22, 'align': 'right'},
        {'header': 'السجل المستهدف', 'key': lambda l: l.record_name or l.record_id or '', 'width': 26, 'align': 'right'},
        {'header': 'الحالة', 'key': lambda l: l.status or '', 'width': 14, 'align': 'center'},
        {'header': 'عنوان IP', 'key': lambda l: l.ip_address or '', 'width': 16, 'align': 'center'},
        {'header': 'الوصف', 'key': lambda l: l.description or '', 'width': 42, 'align': 'right'},
    ]
    return export_to_excel_response(
        logs_qs,
        columns,
        filename="audit_logs_export",
        sheet_title="سجل التدقيق",
        report_title="سجل التدقيق الأمني الشامل",
        user=request.user,
    )


@login_required
@require_super_admin()
@require_permission('settings:auditLogs/view')
def audit_log_detail(request, pk):
    """JSON API endpoint returning comprehensive details and diffs for an audit entry."""
    log = get_object_or_404(SecurityAuditLog.objects.select_related('actor', 'target_user', 'target_role'), pk=pk)
    log_data = {
        'id': log.id,
        'created_at': log.created_at.strftime('%Y-%m-%d %H:%M:%S'),
        'module': log.module,
        'module_display': log.get_module_display(),
        'action_type': log.action_type,
        'action_type_display': log.get_action_type_display(),
        'action_type_display_en': log.get_action_type_display(lang='en'),
        'actor': log.actor.name or log.actor.username if log.actor else 'النظام تلقائياً',
        'record_id': log.record_id,
        'record_name': log.record_name,
        'description': log.description,
        'status': log.status,
        'reason': log.reason,
        'ip_address': log.ip_address or '–',
        'user_agent': log.user_agent or '–',
        'previous_values': log.previous_values,
        'new_values': log.new_values,
    }
    return JsonResponse({
        'success': True,
        'log': log_data,
        **log_data,
    })


# ==========================================
# USERS SETTINGS (SUPERADMIN ONLY)
# ==========================================

@login_required
@require_super_admin()
def users_settings_view(request):
    """
    Users Settings view:
    Controls automated provisioning of representative warehouses and treasuries.
    Includes toggle controls, explicit business rules documentation, and interactive backfill execution.
    Restricted strictly to authorized SuperAdmins.
    """
    from master_data.services import SettingsService
    from accounts.services import is_representative
    from django.core.management import call_command
    import io

    settings_obj = SettingsService.get_user_settings()

    if request.method == 'POST':
        action = request.POST.get('action', 'save_settings')

        if action == 'save_settings':
            settings_obj = SettingsService.update_user_settings(
                user=request.user,
                data={
                    'auto_create_rep_warehouse': request.POST.get('auto_create_rep_warehouse') == '1',
                    'auto_create_rep_treasury': request.POST.get('auto_create_rep_treasury') == '1',
                },
                request=request
            )
            messages.success(request, "تم حفظ إعدادات إنشاء المخازن والخزائن للمندوبين بنجاح.")
            return redirect('users_settings')

        elif action == 'run_backfill':
            out = io.StringIO()
            call_command('backfill_representative_resources', stdout=out)
            messages.success(request, "تم تشغيل المعالجة الاسترجاعية (Backfill) وتحديث موارد المندوبين بنجاح.")
            return redirect('users_settings')

    # Status summary
    active_users = User.objects.filter(is_active=True).select_related('role').prefetch_related('assigned_areas')
    reps = [u for u in active_users if is_representative(u)]
    reps_with_wh = [u for u in reps if u.get_default_warehouse() is not None]
    reps_with_vault = [u for u in reps if u.get_default_treasury() is not None]

    context = {
        'settings': settings_obj,
        'total_reps_count': len(reps),
        'reps_with_wh_count': len(reps_with_wh),
        'reps_missing_wh_count': len(reps) - len(reps_with_wh),
        'reps_with_vault_count': len(reps_with_vault),
        'reps_missing_vault_count': len(reps) - len(reps_with_vault),
        'reps': reps,
    }
    return render(request, 'accounts/users_settings.html', context)
