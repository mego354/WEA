from django.db.models import Q
from django.contrib.auth import get_user_model


class ScopeResolutionService:
    """
    Centralized Scope Resolution Service for Commercial ERP/CRM.
    Resolves organizational data access scopes (OWN, BRICK, AREA, ALL) dynamically
    based on role and user custom configuration rather than hardcoded role names.
    """

    MODEL_MODULE_MAP = {
        'contact': 'contacts',
        'contactaddress': 'contacts',
        'contactactivity': 'contacts',
        'visit': 'activities',
        'visitplan': 'activities',
        'visitplaneditrequest': 'activities',
        'plannedvisitday': 'activities',
        'plannedvisititem': 'activities',
        'agreement': 'activities',
        'visittemplate': 'activities',
        'visitsampleitem': 'activities',
        'visitexpense': 'activities',
        'salestarget': 'activities',
        'customercall': 'activities',
        'coachingevaluation': 'activities',
        'salesorder': 'sales',
        'salesorderitem': 'sales',
        'salesreturnorder': 'sales',
        'salesreturnorderitem': 'sales',
        'collection': 'sales',
        'customeraccount': 'sales',
        'customertransaction': 'sales',
        'purchaseorder': 'purchases',
        'purchaseorderitem': 'purchases',
        'purchasereturnorder': 'purchases',
        'purchasereturnorderitem': 'purchases',
        'warehouse': 'inventory',
        'inventorystock': 'inventory',
        'inventorymemo': 'inventory',
        'producttransferrequest': 'inventory',
        'vault': 'treasury',
        'vaulttransaction': 'treasury',
        'vendorpayment': 'treasury',
        'vendortransaction': 'treasury',
        'vendoraccount': 'treasury',
        'stocklot': 'inventory',
        'productlot': 'inventory',
        'inventorylot': 'inventory',
        'user': 'accounts',
        'area': 'contacts',
        # Accounting
        'account': 'accounting',
        'fiscalyear': 'accounting',
        'fiscalperiod': 'accounting',
        'journalentry': 'accounting',
        'journalentryline': 'accounting',
        'expensevoucher': 'accounting',
        'revenuevoucher': 'accounting',
        'vendorbill': 'accounting',
        # HR
        'hrsettings': 'hr',
        'administration': 'hr',
        'department': 'hr',
        'jobtitle': 'hr',
        'companybranch': 'hr',
        'workschedule': 'hr',
        'leavetype': 'hr',
        'leaveentitlementrule': 'hr',
        'publicholiday': 'hr',
        'attendancepenaltyrule': 'hr',
        'employee': 'hr',
        'employeebranchassignment': 'hr',
        'employeebranchhistory': 'hr',
        'employeeworkschedulehistory': 'hr',
        'rolesalarydefault': 'hr',
        'employeedocument': 'hr',
        'employeestatushistory': 'hr',
        'employeesalaryhistory': 'hr',
        'leavebalance': 'hr',
        'leavebalanceledger': 'hr',
        'leaverequest': 'hr',
        'leaveapprovallog': 'hr',
        'attendancerecord': 'hr',
        'attendancecorrectionlog': 'hr',
        'attendanceexceptionrequest': 'hr',
        'meeting': 'hr',
        'meetingattendance': 'hr',
        'meetingattendancelog': 'hr',
        'employeeadvance': 'hr',
        'employeeadvanceinstallment': 'hr',
        'employeeadjustment': 'hr',
        'rolesalestargetrule': 'hr',
        'employeeincentiveaward': 'hr',
        'companypolicycategory': 'hr',
        'companypolicyitem': 'hr',
        'companypolicyrevision': 'hr',
        'payrollrun': 'hr',
        'payrollentry': 'hr',
        'payrolldisbursement': 'hr',
        'endofservicesettlement': 'hr',
    }

    @classmethod
    def get_user_scope(cls, user, module: str, scope_type: str = 'view') -> str:
        """
        Determines the effective scope ('own', 'brick', 'area', 'all') for a user and module.
        scope_type is either 'view' or 'manage'.
        """
        if not user or not user.is_authenticated or not user.is_active:
            return 'none'

        # SuperAdmin and Superuser global bypass
        if user.is_superuser or getattr(user, 'is_super_admin', False):
            return 'all'

        role = getattr(user, 'role', None)

        # Per-request cache on user instance
        cache_attr = '_module_scope_cache'
        if not hasattr(user, cache_attr):
            setattr(user, cache_attr, {})
        cache = getattr(user, cache_attr)
        cache_key = f"{module}:{scope_type}"
        if cache_key in cache:
            return cache[cache_key]

        scope = None

        # 1. Role-Level Configuration (single source of truth — preloaded in 1 query per request)
        if role and getattr(role, 'is_active', True):
            rms_map_attr = '_role_module_scopes_map'
            if not hasattr(user, rms_map_attr):
                from accounts.models import RoleModuleScope
                rms_map = {
                    row['module']: (row['view_scope'], row['manage_scope'])
                    for row in RoleModuleScope.objects.filter(role=role).values('module', 'view_scope', 'manage_scope')
                }
                setattr(user, rms_map_attr, rms_map)
            rms_pair = getattr(user, rms_map_attr).get(module)
            if rms_pair:
                scope = rms_pair[0] if scope_type == 'view' else rms_pair[1]

        # 3. Fallbacks if unseeded/unconfigured
        if not scope:
            if role:
                if getattr(role, 'is_area_manager', False) or getattr(role, 'is_sub_area_manager', False) or getattr(role, 'is_manager_role', False):
                    scope = 'own' if module == 'accounting' else 'area'
                elif getattr(role, 'is_rep', False):
                    scope = 'brick' if module == 'contacts' else 'own'
                elif role.name in ['accountant', 'Accountant']:
                    if scope_type == 'view':
                        scope = 'all' if module in ['sales', 'purchases', 'treasury', 'inventory', 'contacts', 'accounting', 'hr'] else 'own'
                    else:
                        scope = 'all' if module in ['sales', 'purchases', 'treasury', 'inventory', 'contacts', 'accounting'] else 'own'
                else:
                    scope = 'own'
            else:
                scope = 'own'

        cache[cache_key] = scope
        return scope

    @classmethod
    def get_main_area(cls, area):
        """
        Returns the canonical root main area (e.g. Governorate) for an Area.
        Traverses parent relationships up to the top-level parent (parent is None).
        """
        if not area:
            return None
        curr = area
        visited = set()
        while getattr(curr, 'parent_id', None):
            if curr.pk in visited or len(visited) > 50:
                break
            visited.add(curr.pk)
            curr = curr.parent
        return curr

    @classmethod
    def _get_user_cache(cls, user):
        """Per-User-instance request-scoped cache (never shared across requests or users)."""
        cache = getattr(user, '_scope_data_cache', None)
        if cache is None:
            cache = {}
            try:
                user._scope_data_cache = cache
            except Exception:
                pass
        return cache

    @classmethod
    def get_user_main_area_ids(cls, user):
        cache = cls._get_user_cache(user)
        if 'main_area_ids' in cache:
            return cache['main_area_ids']
        if not user or not user.is_authenticated or not user.is_active:
            cache['main_area_ids'] = []
            return []
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            from master_data.models import Area
            ids = list(Area.objects.filter(parent__isnull=True).values_list('id', flat=True))
            cache['main_area_ids'] = ids
            return ids

        assigned_areas = list(user.assigned_areas.select_related('parent', 'parent__parent').all())
        if not assigned_areas:
            cache['main_area_ids'] = []
            return []

        main_area_ids = []
        seen = set()
        for a in assigned_areas:
            root = cls.get_main_area(a)
            if root and root.id not in seen:
                seen.add(root.id)
                main_area_ids.append(root.id)
        cache['main_area_ids'] = main_area_ids
        return main_area_ids

    @classmethod
    def get_user_main_areas(cls, user):
        """
        Returns a distinct QuerySet of canonical root Area objects (Main Areas / Governorates)
        assigned to this user.
        """
        from master_data.models import Area
        if not user or not user.is_authenticated or not user.is_active:
            return Area.objects.none()
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return Area.objects.filter(parent__isnull=True)
        main_area_ids = cls.get_user_main_area_ids(user)
        if not main_area_ids:
            return Area.objects.none()
        return Area.objects.filter(id__in=main_area_ids)

    @classmethod
    def get_user_brick_ids(cls, user):
        cache = cls._get_user_cache(user)
        if 'brick_ids' in cache:
            return cache['brick_ids']
        from master_data.models import Area
        if not user or not user.is_authenticated or not user.is_active:
            cache['brick_ids'] = []
            return []
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            ids = list(Area.objects.filter(parent__isnull=False).values_list('id', flat=True))
            cache['brick_ids'] = ids
            return ids

        assigned = list(user.assigned_areas.values_list('id', 'parent_id'))
        if not assigned:
            cache['brick_ids'] = []
            return []
        brick_ids = [aid for aid, pid in assigned if pid is not None]
        if brick_ids:
            cache['brick_ids'] = brick_ids
            return brick_ids
        assigned_ids = [aid for aid, _ in assigned]
        ids = list(
            Area.objects.filter(Q(id__in=assigned_ids) | Q(parent_id__in=assigned_ids))
            .distinct()
            .values_list('id', flat=True)
        )
        cache['brick_ids'] = ids
        return ids

    @classmethod
    def get_user_bricks(cls, user):
        """
        Returns a QuerySet of all assigned Bricks (subareas, parent__isnull=False).
        If user is assigned directly to main area(s) without specific bricks, includes
        those areas and their child bricks.
        """
        from master_data.models import Area
        if not user or not user.is_authenticated or not user.is_active:
            return Area.objects.none()
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return Area.objects.filter(parent__isnull=False)
        brick_ids = cls.get_user_brick_ids(user)
        if not brick_ids:
            return Area.objects.none()
        return Area.objects.filter(id__in=brick_ids)

    @classmethod
    def get_user_managed_area_ids(cls, user, scope: str = 'area'):
        cache = cls._get_user_cache(user)
        cache_key = f'managed_area_ids:{scope}'
        if cache_key in cache:
            return cache[cache_key]
        from master_data.models import Area
        if not user or not user.is_authenticated or not user.is_active:
            cache[cache_key] = []
            return []
        if getattr(user, 'is_super_admin', False) or user.is_superuser or scope == 'all':
            ids = list(Area.objects.values_list('id', flat=True))
            cache[cache_key] = ids
            return ids

        if scope == 'area':
            main_area_ids = cls.get_user_main_area_ids(user)
            if not main_area_ids:
                cache[cache_key] = []
                return []
            ids = list(
                Area.objects.filter(
                    Q(id__in=main_area_ids)
                    | Q(parent_id__in=main_area_ids)
                    | Q(parent__parent_id__in=main_area_ids)
                ).distinct().values_list('id', flat=True)
            )
            cache[cache_key] = ids
            return ids

        assigned_ids = list(user.assigned_areas.values_list('id', flat=True))
        if not assigned_ids:
            cache[cache_key] = []
            return []
        ids = list(
            Area.objects.filter(
                Q(id__in=assigned_ids) | Q(parent_id__in=assigned_ids)
            ).distinct().values_list('id', flat=True)
        )
        cache[cache_key] = ids
        return ids

    @classmethod
    def get_user_managed_areas(cls, user, scope: str = 'area'):
        """
        Returns a QuerySet of Area objects under the user's regional responsibility:
        - 'all': All Area objects.
        - 'area': All root main areas assigned to user, PLUS all their child subareas/bricks.
        - 'brick' / 'own': Strictly user's assigned areas/bricks.
        """
        from master_data.models import Area
        if not user or not user.is_authenticated or not user.is_active:
            return Area.objects.none()
        if getattr(user, 'is_super_admin', False) or user.is_superuser or scope == 'all':
            return Area.objects.all()
        ids = cls.get_user_managed_area_ids(user, scope)
        if not ids:
            return Area.objects.none()
        return Area.objects.filter(id__in=ids)

    @classmethod
    def get_user_managed_subordinate_ids(cls, user, module: str = 'accounts', scope_type: str = 'view'):
        if scope_type not in ('view', 'manage'):
            return []
        cache = cls._get_user_cache(user)
        cache_key = f'sub_ids:{module}:{scope_type}'
        if cache_key in cache:
            return cache[cache_key]
        UserModel = get_user_model()
        if not user or not user.is_authenticated or not user.is_active:
            cache[cache_key] = []
            return []
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            ids = list(UserModel.objects.filter(is_active=True).values_list('id', flat=True))
            cache[cache_key] = ids
            return ids

        scope = cls.get_user_scope(user, module, scope_type)
        if scope == 'own' and module == 'accounts':
            act_scope = cls.get_user_scope(user, 'activities', scope_type)
            if act_scope in ('area', 'all', 'brick'):
                scope = act_scope
        if scope == 'all':
            ids = list(UserModel.objects.filter(is_active=True).values_list('id', flat=True))
            cache[cache_key] = ids
            return ids

        if scope == 'area':
            area_ids = cls.get_user_managed_area_ids(user, 'area')
            if not area_ids:
                ids = [user.pk]
            else:
                ids = list(
                    UserModel.objects.filter(
                        Q(assigned_areas__id__in=area_ids) | Q(id=user.id)
                    ).filter(is_active=True).distinct().values_list('id', flat=True)
                )
            cache[cache_key] = ids
            return ids

        if scope == 'brick':
            brick_ids = cls.get_user_brick_ids(user)
            if not brick_ids:
                ids = [user.pk]
            else:
                ids = list(
                    UserModel.objects.filter(
                        Q(assigned_areas__id__in=brick_ids) | Q(id=user.id)
                    ).filter(is_active=True).distinct().values_list('id', flat=True)
                )
            cache[cache_key] = ids
            return ids

        ids = [user.pk]
        cache[cache_key] = ids
        return ids

    @classmethod
    def get_user_managed_subordinates(cls, user, module: str = 'accounts', scope_type: str = 'view'):
        """
        Returns a QuerySet of active User objects under the user's scope ('view' or 'manage'):
        - SuperAdmin / Executive: all active users.
        - 'all': all active users.
        - 'area': users whose assigned areas intersect the user's root main areas, plus self.
        - 'brick': users whose assigned areas intersect the user's assigned bricks, plus self.
        - 'own': only the user themselves.
        """
        UserModel = get_user_model()
        if scope_type not in ('view', 'manage'):
            return UserModel.objects.none()
        if not user or not user.is_authenticated or not user.is_active:
            return UserModel.objects.none()
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return UserModel.objects.filter(is_active=True)
        sub_ids = cls.get_user_managed_subordinate_ids(user, module, scope_type=scope_type)
        if not sub_ids:
            return UserModel.objects.none()
        return UserModel.objects.filter(id__in=sub_ids)

    @classmethod
    def is_manager_eligible_for_user(cls, manager, target_user) -> bool:
        """
        Standardized organizational check:
        Can manager supervise target_user?
        - Anti-self-approval: manager cannot manage or approve their own operations.
        - SuperAdmin / Executive has system-wide eligibility.
        - Evaluates intersection of root main areas.
        """
        if not manager or not manager.is_authenticated or not manager.is_active:
            return False
        if not target_user or not target_user.is_authenticated:
            return False

        # Anti-self-approval
        if manager.id == target_user.id:
            return False

        if getattr(manager, 'is_super_admin', False) or manager.is_superuser:
            return True

        mgr_main_area_ids = set(cls.get_user_main_areas(manager).values_list('id', flat=True))
        if not mgr_main_area_ids:
            return False

        target_main_area_ids = set(cls.get_user_main_areas(target_user).values_list('id', flat=True))
        if not target_main_area_ids:
            return False

        return bool(mgr_main_area_ids & target_main_area_ids)

    @classmethod
    def is_manager_eligible_for_area(cls, manager, area) -> bool:
        """
        Checks if a manager is eligible for a given Area (governorate or subarea).
        Matches based on canonical root main area.
        """
        if not manager or not manager.is_authenticated or not manager.is_active:
            return False
        if not area:
            return False

        if getattr(manager, 'is_super_admin', False) or manager.is_superuser:
            return True

        root = cls.get_main_area(area)
        if not root:
            return False

        mgr_main_area_ids = set(cls.get_user_main_areas(manager).values_list('id', flat=True))
        return root.id in mgr_main_area_ids

    @classmethod
    def get_scoped_queryset(cls, queryset, user, model_name: str = None, scope_type: str = 'view'):
        """
        Centralized query filtering engine enforcing configurable module scopes:
        'own', 'brick', 'area', 'all'.
        Replaces hardcoded role-name checks with settings-driven data scopes.
        """
        if not user or not user.is_authenticated or not user.is_active:
            return queryset.none()

        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return queryset

        model = queryset.model
        m_name = (model_name or model.__name__).lower()
        if m_name not in cls.MODEL_MODULE_MAP:
            # Unknown model fails closed for non-superusers
            return queryset.none()
        module = cls.MODEL_MODULE_MAP[m_name]

        scope = cls.get_user_scope(user, module, scope_type)

        # HR config & salary default models enforce explicit permission guards even when scope == 'all'
        if m_name in (
            'hrsettings', 'administration', 'department', 'jobtitle',
            'workschedule', 'leavetype', 'leaveentitlementrule', 'publicholiday',
            'attendancepenaltyrule', 'rolesalarydefault', 'rolesalestargetrule',
            'companypolicycategory', 'companypolicyitem', 'companypolicyrevision',
        ):
            if scope_type == 'view':
                if m_name == 'rolesalarydefault':
                    if not (
                        user.has_permission('settings:hr/manage')
                        or user.has_permission('hr:employees/view_salary')
                        or user.has_permission('hr:employees/edit_salary')
                    ):
                        return queryset.none()
                return queryset
            if m_name == 'rolesalestargetrule':
                return queryset if user.has_permission('hr:targets/manage') else queryset.none()
            if m_name in ('companypolicycategory', 'companypolicyitem', 'companypolicyrevision'):
                return queryset if user.has_permission('hr:company_lists/manage') else queryset.none()
            return queryset if user.has_permission('settings:hr/manage') else queryset.none()

        if scope == 'all':
            return queryset

        # 1. Activities: Visit (fast path using cached materialized IDs — zero redundant nested subqueries)
        if m_name == 'visit':
            if scope == 'own':
                qs = queryset.filter(Q(owner=user) | Q(created_by=user))
                brick_ids = cls.get_user_brick_ids(user)
                if brick_ids:
                    return qs.filter(
                        Q(contact__brick_id__in=brick_ids) |
                        Q(contact__area_id__in=brick_ids)
                    ).distinct()
                return qs.distinct()

            elif scope == 'brick':
                brick_ids = cls.get_user_brick_ids(user)
                if not brick_ids:
                    return queryset.none()
                return queryset.filter(
                    Q(contact__brick_id__in=brick_ids) |
                    Q(contact__area_id__in=brick_ids)
                ).distinct()

            elif scope == 'area':
                area_ids = cls.get_user_managed_area_ids(user, 'area')
                if not area_ids:
                    return queryset.none()
                return queryset.filter(
                    Q(contact__brick_id__in=area_ids) |
                    Q(contact__area_id__in=area_ids)
                ).distinct()

        from master_data.models import Area
        UserModel = get_user_model()
        managed_areas = cls.get_user_managed_areas(user, 'area') if scope == 'area' else Area.objects.none()
        user_bricks = cls.get_user_bricks(user) if scope in ('brick', 'own') else Area.objects.none()
        managed_subordinates = cls.get_user_managed_subordinates(user, module) if scope in ('area', 'brick') else UserModel.objects.none()

        # 2. Activities: VisitPlan, VisitPlanEditRequest, PlannedVisitDay & PlannedVisitItem
        if m_name == 'visitplan':
            if scope == 'own':
                return queryset.filter(Q(assignee=user) | Q(created_by=user)).distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(assignee=user) | Q(created_by=user) |
                    Q(planned_items__contact__brick__in=user_bricks) |
                    Q(planned_items__contact__area__in=user_bricks) |
                    Q(visits__contact__brick__in=user_bricks) |
                    Q(visits__contact__area__in=user_bricks) |
                    (Q(planned_items__isnull=True, visits__isnull=True) & Q(assignee__assigned_areas__in=user_bricks))
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(assignee=user) | Q(created_by=user) |
                    Q(planned_items__contact__brick__in=managed_areas) |
                    Q(planned_items__contact__area__in=managed_areas) |
                    Q(visits__contact__brick__in=managed_areas) |
                    Q(visits__contact__area__in=managed_areas) |
                    (
                        Q(planned_items__isnull=True, visits__isnull=True) &
                        (Q(assignee__in=managed_subordinates) | Q(created_by__in=managed_subordinates))
                    )
                ).distinct()
            return queryset.filter(
                Q(assignee__in=managed_subordinates) |
                Q(created_by__in=managed_subordinates)
            ).distinct()

        elif m_name == 'visitplaneditrequest':
            from activities.models import VisitPlan
            scoped_plans = cls.get_scoped_queryset(VisitPlan.objects.all(), user, 'visitplan', scope_type)
            return queryset.filter(plan__in=scoped_plans)

        elif m_name == 'plannedvisitday':
            if scope == 'own':
                return queryset.filter(assignee=user)
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(assignee=user) | Q(assignee__assigned_areas__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(assignee__in=managed_subordinates).distinct()
            return queryset.filter(assignee__in=managed_subordinates).distinct()

        elif m_name == 'plannedvisititem':
            if scope == 'own':
                qs = queryset.filter(plan_day__assignee=user)
                if user_bricks.exists():
                    return qs.filter(
                        Q(contact__brick__in=user_bricks) |
                        Q(contact__area__in=user_bricks)
                    ).distinct()
                return qs.distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(plan_day__assignee=user) |
                    Q(plan_day__assignee__assigned_areas__in=user_bricks)
                ).filter(
                    Q(contact__brick__in=user_bricks) |
                    Q(contact__area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(plan_day__assignee__in=managed_subordinates)
                ).filter(
                    Q(contact__brick__in=managed_areas) |
                    Q(contact__area__in=managed_areas)
                ).distinct()

        # 3. Activities: Agreement
        elif m_name == 'agreement':
            if scope == 'own':
                return queryset.filter(created_by=user).distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(created_by=user) |
                    Q(customer__brick__in=user_bricks) |
                    Q(customer__area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(created_by__in=managed_subordinates) |
                    Q(created_by=user) |
                    Q(customer__brick__in=managed_areas) |
                    Q(customer__area__in=managed_areas)
                ).distinct()
            return queryset.filter(created_by__in=managed_subordinates).distinct()

        # 4. Contacts: Contact
        elif m_name == 'contact':
            if scope == 'own':
                qs = queryset.filter(
                    Q(created_by=user) | Q(assigned_team=user)
                )
                if user_bricks.exists():
                    return qs.filter(
                        Q(brick__in=user_bricks) | Q(area__in=user_bricks)
                    ).distinct()
                return qs.distinct()

            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(brick__in=user_bricks) |
                    Q(area__in=user_bricks) |
                    Q(addresses__brick__in=user_bricks) |
                    Q(addresses__area__in=user_bricks)
                ).exclude(
                    brick__isnull=False,
                    pk__in=queryset.exclude(brick__in=user_bricks).values('pk')
                ).exclude(
                    brick__isnull=True,
                    area__isnull=False,
                    pk__in=queryset.exclude(area__in=user_bricks).values('pk')
                ).distinct()

            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(brick__in=managed_areas) |
                    Q(area__in=managed_areas) |
                    Q(addresses__area__in=managed_areas) |
                    Q(addresses__brick__in=managed_areas)
                ).distinct()

        # 5. Sales: SalesOrder & SalesReturnOrder
        elif m_name in ['salesorder', 'salesreturnorder']:
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                brick_ids = cls.get_user_brick_ids(user)
                if not brick_ids:
                    return queryset.none()
                return queryset.filter(
                    Q(customer__brick_id__in=brick_ids) |
                    Q(customer__area_id__in=brick_ids)
                )
            elif scope == 'area':
                area_ids = cls.get_user_managed_area_ids(user, 'area')
                if not area_ids:
                    return queryset.none()
                return queryset.filter(
                    Q(customer__brick_id__in=area_ids) |
                    Q(customer__area_id__in=area_ids)
                )

        # 6. Sales: Collection
        elif m_name == 'collection':
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                brick_ids = cls.get_user_brick_ids(user)
                if not brick_ids:
                    return queryset.none()
                return queryset.filter(
                    Q(customer__brick_id__in=brick_ids) |
                    Q(customer__area_id__in=brick_ids)
                )
            elif scope == 'area':
                area_ids = cls.get_user_managed_area_ids(user, 'area')
                if not area_ids:
                    return queryset.none()
                return queryset.filter(
                    Q(customer__brick_id__in=area_ids) |
                    Q(customer__area_id__in=area_ids)
                )

        # 7. Sales: CustomerAccount
        elif m_name == 'customeraccount':
            if scope == 'own':
                return queryset.filter(
                    Q(customer__created_by=user) |
                    Q(customer__assigned_team=user) |
                    Q(customer__sales_orders__created_by=user) |
                    Q(customer__sales_return_orders__created_by=user) |
                    Q(customer__collections__created_by=user)
                ).distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(customer__brick__in=user_bricks) |
                    Q(customer__area__in=user_bricks)
                ).exclude(
                    customer__brick__isnull=False,
                    pk__in=queryset.exclude(
                        Q(customer__brick__in=user_bricks)
                    ).values('pk')
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(customer__brick__in=managed_areas) |
                    Q(customer__area__in=managed_areas)
                ).distinct()

        # 7b. Sales: CustomerTransaction
        elif m_name == 'customertransaction':
            if scope == 'own':
                return queryset.filter(
                    Q(created_by=user) |
                    Q(account__customer__created_by=user) |
                    Q(account__customer__assigned_team=user) |
                    Q(account__customer__sales_orders__created_by=user) |
                    Q(account__customer__sales_return_orders__created_by=user) |
                    Q(account__customer__collections__created_by=user)
                ).distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(account__customer__brick__in=user_bricks) |
                    Q(account__customer__area__in=user_bricks)
                ).exclude(
                    account__customer__brick__isnull=False,
                    pk__in=queryset.exclude(
                        Q(account__customer__brick__in=user_bricks)
                    ).values('pk')
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(account__customer__brick__in=managed_areas) |
                    Q(account__customer__area__in=managed_areas)
                ).distinct()

        # 8. Purchases: PurchaseOrder & PurchaseReturnOrder
        elif m_name in ['purchaseorder', 'purchasereturnorder']:
            wh_field = 'warehouse' if m_name == 'purchasereturnorder' else 'target_warehouse'
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                return queryset.filter(
                    Q(created_by=user) |
                    Q(**{f"{wh_field}__assigned_user": user}) |
                    Q(**{f"{wh_field}__area__in": user_bricks}) |
                    Q(supplier__brick__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                return queryset.filter(
                    Q(created_by__in=managed_subordinates) |
                    Q(**{f"{wh_field}__assigned_user__in": managed_subordinates}) |
                    Q(**{f"{wh_field}__area__in": managed_areas}) |
                    Q(supplier__area__in=managed_areas) |
                    Q(supplier__brick__in=managed_areas)
                ).distinct()

        # 9. Inventory: Warehouse
        elif m_name == 'warehouse':
            if scope == 'own':
                return queryset.filter(Q(assigned_user=user)).distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.filter(Q(assigned_user=user)).distinct()
                return queryset.filter(
                    Q(assigned_user=user) |
                    Q(area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.filter(Q(assigned_user=user)).distinct()
                return queryset.filter(
                    Q(assigned_user=user) |
                    Q(assigned_user__in=managed_subordinates) |
                    Q(area__in=managed_areas) |
                    Q(area__parent__in=managed_areas)
                ).distinct()

        # 10. Inventory: InventoryStock
        elif m_name == 'inventorystock':
            from inventory.models import Warehouse
            scoped_warehouses = cls.get_scoped_queryset(Warehouse.objects.all(), user, 'warehouse', scope_type)
            return queryset.filter(warehouse__in=scoped_warehouses)

        # 11. Inventory: InventoryMemo
        elif m_name == 'inventorymemo':
            from inventory.models import Warehouse
            scoped_warehouses = cls.get_scoped_queryset(Warehouse.objects.all(), user, 'warehouse', scope_type)
            return queryset.filter(warehouse__in=scoped_warehouses)

        # 11b. Inventory: InventoryLot / StockLot / ProductLot
        elif m_name in ('inventorylot', 'stocklot', 'productlot'):
            from inventory.models import Warehouse
            scoped_warehouses = cls.get_scoped_queryset(Warehouse.objects.all(), user, 'warehouse', scope_type)
            return queryset.filter(stock__warehouse__in=scoped_warehouses)

        # 12. Inventory: ProductTransferRequest
        elif m_name == 'producttransferrequest':
            if scope == 'own':
                return queryset.filter(
                    Q(requesting_user=user) |
                    Q(source_warehouse__assigned_user=user) |
                    Q(destination_warehouse__assigned_user=user)
                ).distinct()
            elif scope == 'brick':
                return queryset.filter(
                    Q(requesting_user__in=managed_subordinates) |
                    Q(source_warehouse__assigned_user=user) |
                    Q(destination_warehouse__assigned_user=user) |
                    Q(source_warehouse__area__in=user_bricks) |
                    Q(destination_warehouse__area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                return queryset.filter(
                    Q(requesting_user__in=managed_subordinates) |
                    Q(source_warehouse__assigned_user__in=managed_subordinates) |
                    Q(destination_warehouse__assigned_user__in=managed_subordinates) |
                    Q(source_warehouse__area__in=managed_areas) |
                    Q(destination_warehouse__area__in=managed_areas)
                ).distinct()

        # 13. Treasury: Vault
        elif m_name == 'vault':
            if scope == 'own':
                return queryset.filter(assigned_user=user)
            elif scope == 'brick':
                return queryset.filter(
                    Q(assigned_user=user) |
                    Q(area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                return queryset.filter(
                    Q(assigned_user=user) |
                    Q(assigned_user__in=managed_subordinates) |
                    Q(area__in=managed_areas) |
                    Q(area__parent__in=managed_areas)
                ).distinct()

        # 14. Treasury: VaultTransaction
        elif m_name == 'vaulttransaction':
            from treasury.models import Vault
            scoped_vaults = cls.get_scoped_queryset(Vault.objects.all(), user, 'vault', scope_type)
            return queryset.filter(vault__in=scoped_vaults)

        # 15. Treasury: VendorPayment & VendorTransaction
        elif m_name == 'vendorpayment':
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.filter(created_by=user)
                return queryset.filter(
                    Q(created_by=user) |
                    Q(supplier__brick__in=user_bricks) |
                    Q(supplier__area__in=user_bricks) |
                    Q(supplier__area__is_company_area=True)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(created_by__in=managed_subordinates) |
                    Q(supplier__brick__in=managed_areas) |
                    Q(supplier__area__in=managed_areas) |
                    Q(supplier__area__is_company_area=True)
                ).distinct()
            return queryset.filter(created_by__in=managed_subordinates).distinct()

        elif m_name == 'vendortransaction':
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.filter(created_by=user)
                return queryset.filter(
                    Q(created_by=user) |
                    Q(account__supplier__brick__in=user_bricks) |
                    Q(account__supplier__area__in=user_bricks) |
                    Q(account__supplier__area__is_company_area=True)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(created_by__in=managed_subordinates) |
                    Q(account__supplier__brick__in=managed_areas) |
                    Q(account__supplier__area__in=managed_areas) |
                    Q(account__supplier__area__is_company_area=True)
                ).distinct()
            return queryset.filter(created_by__in=managed_subordinates).distinct()

        # 16. Accounts: User
        elif m_name == 'user':
            if scope == 'own':
                return queryset.filter(pk=user.pk)
            elif scope == 'brick':
                return queryset.filter(
                    Q(pk=user.pk) | Q(assigned_areas__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                return queryset.filter(
                    Q(pk=user.pk) | Q(assigned_areas__in=managed_areas)
                ).distinct()

        # 17. Treasury: VendorAccount
        elif m_name == 'vendoraccount':
            if scope == 'own':
                return queryset.filter(Q(supplier__created_by=user) | Q(supplier__assigned_team=user)).distinct()
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(supplier__brick__in=user_bricks) |
                    Q(supplier__area__in=user_bricks) |
                    Q(supplier__area__is_company_area=True)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(supplier__brick__in=managed_areas) |
                    Q(supplier__area__in=managed_areas) |
                    Q(supplier__area__is_company_area=True)
                ).distinct()

        # 17b. Contacts: ContactAddress & ContactActivity
        elif m_name in ('contactaddress', 'contactactivity'):
            from contacts.models import Contact
            scoped_contacts = cls.get_scoped_queryset(Contact.objects.all(), user, 'contact', scope_type)
            return queryset.filter(contact__in=scoped_contacts)

        # 18. Activities: VisitTemplate
        elif m_name == 'visittemplate':
            qs = queryset.filter(active=True)
            user_role = getattr(user, 'role', None)
            if user_role and getattr(user_role, 'is_active', True):
                return qs.filter(Q(restricted_roles__isnull=True) | Q(restricted_roles=user_role)).distinct()
            return qs.filter(restricted_roles__isnull=True)

        # 19. Activities: VisitSampleItem & VisitExpense
        elif m_name in ['visitsampleitem', 'visitexpense']:
            from activities.models import Visit
            scoped_visits = cls.get_scoped_queryset(Visit.objects.all(), user, 'visit', scope_type)
            return queryset.filter(visit__in=scoped_visits)

        # 20. Reports: SalesTarget, CustomerCall, CoachingEvaluation
        elif m_name == 'salestarget':
            if scope == 'own':
                return queryset.filter(user=user)
            elif scope == 'brick':
                return queryset.filter(
                    Q(user=user) | Q(user__in=managed_subordinates) | Q(area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                return queryset.filter(
                    Q(user__in=managed_subordinates) | Q(area__in=managed_areas)
                ).distinct()

        elif m_name == 'customercall':
            if scope == 'own':
                return queryset.filter(performed_by=user)
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(performed_by=user) | Q(contact__brick__in=user_bricks) | Q(contact__area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(performed_by__in=managed_subordinates) | Q(contact__brick__in=managed_areas) | Q(contact__area__in=managed_areas)
                ).distinct()

        elif m_name == 'coachingevaluation':
            if scope == 'own':
                return queryset.filter(Q(rep=user) | Q(manager=user)).distinct()
            elif scope == 'brick':
                return queryset.filter(
                    Q(rep=user) | Q(manager=user) | Q(rep__in=managed_subordinates) | Q(customer__brick__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                return queryset.filter(
                    Q(rep__in=managed_subordinates) | Q(manager__in=managed_subordinates) |
                    Q(customer__brick__in=managed_areas) | Q(customer__area__in=managed_areas)
                ).distinct()

        # 21. Sales & Purchases Line Items
        elif m_name == 'salesorderitem':
            from sales.models import SalesOrder
            scoped_orders = cls.get_scoped_queryset(SalesOrder.objects.all(), user, 'salesorder', scope_type)
            return queryset.filter(order__in=scoped_orders)

        elif m_name == 'salesreturnorderitem':
            from sales.models import SalesReturnOrder
            scoped_returns = cls.get_scoped_queryset(SalesReturnOrder.objects.all(), user, 'salesreturnorder', scope_type)
            return queryset.filter(order__in=scoped_returns)

        elif m_name == 'purchaseorderitem':
            from purchases.models import PurchaseOrder
            scoped_orders = cls.get_scoped_queryset(PurchaseOrder.objects.all(), user, 'purchaseorder', scope_type)
            return queryset.filter(order__in=scoped_orders)

        elif m_name == 'purchasereturnorderitem':
            from purchases.models import PurchaseReturnOrder
            scoped_returns = cls.get_scoped_queryset(PurchaseReturnOrder.objects.all(), user, 'purchasereturnorder', scope_type)
            return queryset.filter(order__in=scoped_returns)

        # 22. Master Data: Area
        elif m_name == 'area':
            managed = cls.get_user_managed_areas(user, scope)
            return queryset.filter(pk__in=managed.values('pk'))

        # 23. Accounting Models
        elif m_name in ('account', 'fiscalyear', 'fiscalperiod'):
            return queryset if scope == 'all' else queryset.none()

        elif m_name == 'journalentry':
            if scope in ('own', 'brick', 'area'):
                return queryset.filter(created_by=user)
            return queryset.none()

        elif m_name == 'journalentryline':
            from accounting.models import JournalEntry
            scoped_jes = cls.get_scoped_queryset(JournalEntry.objects.all(), user, 'journalentry', scope_type)
            return queryset.filter(journal_entry__in=scoped_jes)

        elif m_name == 'expensevoucher':
            if scope == 'own':
                return queryset.filter(Q(created_by=user) | Q(responsible_user=user)).distinct()
            elif scope == 'brick':
                return queryset.filter(
                    Q(created_by=user)
                    | Q(responsible_user=user)
                    | Q(brick__in=user_bricks)
                    | Q(area__in=user_bricks)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.filter(Q(created_by=user) | Q(responsible_user=user)).distinct()
                return queryset.filter(
                    Q(created_by=user)
                    | Q(responsible_user=user)
                    | Q(created_by__in=managed_subordinates)
                    | Q(responsible_user__in=managed_subordinates)
                    | Q(area__in=managed_areas)
                    | Q(brick__in=managed_areas)
                ).distinct()

        elif m_name == 'revenuevoucher':
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                return queryset.filter(Q(created_by=user) | Q(area__in=user_bricks)).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(created_by__in=managed_subordinates) | Q(area__in=managed_areas)
                ).distinct()

        elif m_name == 'vendorbill':
            if scope == 'own':
                return queryset.filter(created_by=user)
            elif scope == 'brick':
                if not user_bricks.exists():
                    return queryset.filter(created_by=user)
                return queryset.filter(
                    Q(created_by=user)
                    | Q(supplier__brick__in=user_bricks)
                    | Q(supplier__area__in=user_bricks)
                    | Q(supplier__area__is_company_area=True)
                ).distinct()
            elif scope == 'area':
                if not managed_areas.exists():
                    return queryset.none()
                return queryset.filter(
                    Q(created_by__in=managed_subordinates)
                    | Q(supplier__area__in=managed_areas)
                    | Q(supplier__brick__in=managed_areas)
                    | Q(supplier__area__is_company_area=True)
                ).distinct()
            return queryset.filter(created_by=user)

        # 24. HR Models (OWN / BRICK / AREA + direct_manager hierarchy / ALL)
        elif m_name == 'companybranch':
            if scope_type == 'manage':
                if not user.has_permission('settings:hr/manage'):
                    return queryset.none()
                if scope == 'area':
                    area_ids = cls.get_user_managed_area_ids(user, 'area')
                    if not area_ids:
                        return queryset.none()
                    return queryset.filter(Q(area_id__in=area_ids) | Q(brick_id__in=area_ids)).distinct()
                if scope == 'brick':
                    brick_ids = cls.get_user_brick_ids(user)
                    if not brick_ids:
                        return queryset.none()
                    return queryset.filter(Q(brick_id__in=brick_ids) | Q(area_id__in=brick_ids)).distinct()
                return queryset.none()
            # View scope: own assigned branches are always visible for attendance check-in,
            # plus area/brick branches within user's geographic scope.
            from hr.models import Employee
            own_branch_q = (
                Q(employees__user=user)
                | Q(pk__in=Employee.objects.filter(user=user, assigned_branch__isnull=False).values('assigned_branch_id'))
            )
            if scope == 'own':
                return queryset.filter(own_branch_q).distinct()
            elif scope == 'brick':
                brick_ids = cls.get_user_brick_ids(user)
                q = own_branch_q
                if brick_ids:
                    q |= Q(brick_id__in=brick_ids) | Q(area_id__in=brick_ids)
                return queryset.filter(q).distinct()
            elif scope == 'area':
                area_ids = cls.get_user_managed_area_ids(user, 'area')
                q = own_branch_q
                if area_ids:
                    q |= Q(area_id__in=area_ids) | Q(brick_id__in=area_ids)
                return queryset.filter(q).distinct()
            return queryset.none()

        elif m_name == 'employee':
            non_global_user_q = (
                Q(region__isnull=True, brick__isnull=True, user__is_superuser=False)
                & ~Q(user__role__is_super=True)
                & ~Q(user__role__module_scopes__module='hr', user__role__module_scopes__view_scope='all')
            )
            if scope == 'own':
                return queryset.filter(user=user)
            elif scope == 'brick':
                q = Q(user=user) | Q(direct_manager__user=user)
                brick_ids = cls.get_user_brick_ids(user)
                if brick_ids:
                    q |= (
                        Q(brick_id__in=brick_ids)
                        | Q(assigned_branch__brick_id__in=brick_ids)
                        | Q(branches__brick_id__in=brick_ids)
                        | (non_global_user_q & Q(user__assigned_areas__id__in=brick_ids))
                    )
                return queryset.filter(q).distinct()
            elif scope == 'area':
                q = Q(user=user) | Q(direct_manager__user=user)
                area_ids = cls.get_user_managed_area_ids(user, 'area')
                if area_ids:
                    q |= (
                        Q(region_id__in=area_ids)
                        | Q(brick_id__in=area_ids)
                        | Q(assigned_branch__area_id__in=area_ids)
                        | Q(branches__area_id__in=area_ids)
                        | (non_global_user_q & Q(user__assigned_areas__id__in=area_ids))
                    )
                return queryset.filter(q).distinct()

        elif m_name in (
            'employeedocument', 'employeestatushistory', 'employeesalaryhistory',
            'employeebranchassignment', 'employeebranchhistory', 'employeeworkschedulehistory',
            'leavebalance', 'leavebalanceledger', 'leaverequest',
            'attendancerecord', 'attendanceexceptionrequest',
            'meetingattendance',
            'employeeadjustment', 'employeeincentiveaward',
        ):
            from hr.models import Employee
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', scope_type)
            return queryset.filter(employee__in=scoped_emps)

        elif m_name == 'leaveapprovallog':
            from hr.models import Employee
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', scope_type)
            return queryset.filter(leave_request__employee__in=scoped_emps)

        elif m_name == 'attendancecorrectionlog':
            from hr.models import Employee
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', scope_type)
            return queryset.filter(attendance__employee__in=scoped_emps)

        elif m_name == 'employeeadvanceinstallment':
            from hr.models import EmployeeAdvance
            scoped_advs = cls.get_scoped_queryset(EmployeeAdvance.objects.all(), user, 'employeeadvance', scope_type)
            return queryset.filter(advance__in=scoped_advs)

        elif m_name in ('employeeadvance', 'payrollentry', 'endofservicesettlement'):
            # Decision 2.3: Financial HR operations may be managed company-wide by roles holding
            # accounting manage_scope='all' + the corresponding HR financial permission, without
            # granting broad hr manage_scope='all' over employee profiles/leaves/attendance/meetings.
            if scope_type == 'manage' and cls.get_user_scope(user, 'accounting', 'manage') == 'all':
                if m_name == 'employeeadvance' and (
                    user.has_permission('hr:advances/approve')
                    or user.has_permission('hr:advances/disburse')
                    or user.has_permission('hr:advances/edit')
                    or user.has_permission('hr:advances/delete')
                ):
                    return queryset
                if m_name in ('payrollentry', 'endofservicesettlement') and (
                    user.has_permission('hr:payroll/prepare')
                    or user.has_permission('hr:payroll/approve')
                    or user.has_permission('hr:payroll/pay')
                    or user.has_permission('hr:payroll/reverse')
                    or user.has_permission('hr:payroll/delete')
                ):
                    return queryset
            from hr.models import Employee
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', scope_type)
            return queryset.filter(employee__in=scoped_emps)

        elif m_name == 'meeting':
            from hr.models import Employee
            if scope == 'all':
                return queryset
            if scope_type == 'manage':
                # Never grant meeting manage/override access merely by being an invited attendee
                if scope == 'own':
                    return queryset.filter(Q(organizer=user) | Q(created_by=user)).distinct()
                q = Q(organizer=user) | Q(created_by=user)
                if scope == 'area':
                    area_ids = cls.get_user_managed_area_ids(user, 'area')
                    if area_ids:
                        q |= Q(organizer__in=managed_subordinates) | Q(created_by__in=managed_subordinates) | Q(area_id__in=area_ids) | Q(branch__area_id__in=area_ids)
                elif scope == 'brick':
                    brick_ids = cls.get_user_brick_ids(user)
                    if brick_ids:
                        q |= Q(area_id__in=brick_ids) | Q(branch__area_id__in=brick_ids)
                return queryset.filter(q).distinct()
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', 'view')
            q = Q(organizer=user) | Q(created_by=user) | Q(attendances__employee__in=scoped_emps)
            if scope == 'area':
                area_ids = cls.get_user_managed_area_ids(user, 'area')
                if area_ids:
                    q |= Q(area_id__in=area_ids) | Q(branch__area_id__in=area_ids)
            elif scope == 'brick':
                brick_ids = cls.get_user_brick_ids(user)
                if brick_ids:
                    q |= Q(area_id__in=brick_ids) | Q(branch__area_id__in=brick_ids)
            return queryset.filter(q).distinct()

        elif m_name == 'meetingattendancelog':
            from hr.models import Employee
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', scope_type)
            return queryset.filter(meeting_attendance__employee__in=scoped_emps)

        elif m_name == 'payrolldisbursement':
            if scope_type == 'manage' and cls.get_user_scope(user, 'accounting', 'manage') == 'all':
                if (
                    user.has_permission('hr:payroll/pay')
                    or user.has_permission('hr:payroll/reverse')
                    or user.has_permission('hr:payroll/delete')
                ):
                    return queryset
            from hr.models import Employee
            scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', scope_type)
            return queryset.filter(payroll_entry__employee__in=scoped_emps)

        elif m_name == 'payrollrun':
            if scope == 'all':
                return queryset
            if scope_type == 'manage' and cls.get_user_scope(user, 'accounting', 'manage') == 'all':
                if (
                    user.has_permission('hr:payroll/prepare')
                    or user.has_permission('hr:payroll/approve')
                    or user.has_permission('hr:payroll/pay')
                    or user.has_permission('hr:payroll/reverse')
                    or user.has_permission('hr:payroll/delete')
                ):
                    return queryset
            if scope_type == 'view':
                from hr.models import Employee
                scoped_emps = cls.get_scoped_queryset(Employee.objects.all(), user, 'employee', 'view')
                return queryset.filter(entries__employee__in=scoped_emps).distinct()
            return queryset.none()

        # Fail closed for any unhandled model
        return queryset.none()

    @classmethod
    def can_user_access_object(cls, user, obj, action: str = 'view') -> bool:
        """
        Object-level security checker protecting against IDOR, BOLA, and privilege escalation.
        Enforces:
        1. SuperAdmin / Superuser company-wide access.
        2. Configurable scope resolution (View scope for 'view', Manage scope for mutations).
        (Self-approval is permitted whenever the user holds the required approval permission & scope.)
        """
        if not user or not user.is_authenticated or not user.is_active:
            return False

        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return True

        model_class = obj.__class__
        m_name = model_class.__name__.lower()

        # Approval actions require the model's corresponding approve permission (self-approval allowed when permitted)
        if action in ('approve', 'reject', 'disapprove'):
            approve_perm_map = {
                'visit': 'activities:visits/approve',
                'visitplan': 'activities:visits/approve',
                'plannedvisitday': 'activities:visits/approve',
                'plannedvisititem': 'activities:visits/approve',
                'agreement': 'activities:agreements/approve',
                'salesorder': 'sales:orders/approve',
                'salesreturnorder': 'sales:returns/approve',
                'purchaseorder': 'purchases:orders/approve',
                'purchasereturnorder': 'purchases:returns/approve',
                'producttransferrequest': 'inventory:transfers/approve',
                'vaulttransaction': 'treasury:transactions/approve',
                'leaverequest': 'hr:leaves/approve',
                'attendanceexceptionrequest': 'hr:attendance/approve_exception',
                'employeeadvance': 'hr:advances/approve',
                'employeeadjustment': 'hr:adjustments/approve',
                'payrollrun': 'hr:payroll/approve',
                'expensevoucher': 'accounting:expenses/approve',
            }
            req_perm = approve_perm_map.get(m_name)
            if req_perm:
                from accounts.permissions import has_perm_or_admin
                if not has_perm_or_admin(user, req_perm):
                    return False

        # Fail-closed scope type: 'view' strictly for read-only 'view', 'manage' for all mutations/operations
        scope_type = 'view' if action == 'view' else 'manage'

        # Handle specific model rules:
        # 1. Warehouse: editing/deleting reserved for superadmin or inventory:warehouses/manage
        if m_name == 'warehouse':
            if action in ['edit', 'manage']:
                from accounts.permissions import has_perm_or_admin
                if not has_perm_or_admin(user, 'inventory:warehouses/manage'):
                    return False
            elif action == 'delete':
                from accounts.permissions import has_perm_or_admin
                if not (has_perm_or_admin(user, 'inventory:warehouses/manage') or has_perm_or_admin(user, 'inventory:warehouses/delete')):
                    return False
            elif action == 'operate':
                if cls.get_user_scope(user, 'inventory', 'manage') == 'all':
                    return True
                if obj.assigned_user_id == user.id:
                    return True
                if obj.is_main:
                    inv_manage_scope = cls.get_user_scope(user, 'inventory', 'manage')
                    if inv_manage_scope == 'all':
                        return True
                    if inv_manage_scope == 'area':
                        # Company-wide main warehouse (no area or company area) is operable;
                        # region-specific main warehouses require intersection with user's managed areas.
                        if not obj.area_id or getattr(obj.area, 'is_company_area', False):
                            return True
                        managed_area_ids = cls.get_user_managed_area_ids(user, 'area')
                        return obj.area_id in managed_area_ids
                    return False
                if obj.assigned_user_id is not None and obj.assigned_user_id != user.id:
                    from accounts.permissions import is_manager_eligible_for_user
                    if not is_manager_eligible_for_user(user, obj.assigned_user):
                        return False

        # 2. Vault: transacting requires treasury/collection permissions and ownership/manage scope
        elif m_name == 'vault':
            from accounts.permissions import has_perm_or_admin, has_explicit_role_permission
            if action == 'settle':
                if not has_explicit_role_permission(user, 'treasury:vaults/settle'):
                    return False
            elif action in ['edit', 'manage']:
                if not has_perm_or_admin(user, 'treasury:vaults/manage'):
                    return False
            elif action == 'delete':
                if not (has_perm_or_admin(user, 'treasury:vaults/manage') or has_perm_or_admin(user, 'treasury:vaults/delete')):
                    return False
            elif action == 'transfer':
                if not has_perm_or_admin(user, 'treasury:vaults/transfer'):
                    return False
                if obj.assigned_user_id == user.id:
                    return True
            elif action == 'deposit':
                if not (
                    has_perm_or_admin(user, 'treasury:vaults/transfer')
                    or has_perm_or_admin(user, 'treasury:transactions/create')
                    or has_perm_or_admin(user, 'sales:collections/create')
                ):
                    return False
                if obj.assigned_user_id == user.id:
                    return True
            elif action == 'withdraw':
                if not (
                    has_perm_or_admin(user, 'treasury:vaults/transfer')
                    or has_perm_or_admin(user, 'treasury:transactions/create')
                    or has_perm_or_admin(user, 'treasury:payments/create')
                ):
                    return False
                if obj.assigned_user_id == user.id:
                    return True

        # 3. ProductTransferRequest: rep cannot approve or execute transfer
        elif m_name == 'producttransferrequest':
            from accounts.permissions import has_perm_or_admin
            if action in ['approve', 'reject']:
                if not has_perm_or_admin(user, 'inventory:transfers/approve'):
                    return False
            elif action == 'execute':
                if not (has_perm_or_admin(user, 'inventory:transfers/execute') or has_perm_or_admin(user, 'inventory:transfers/approve')):
                    return False

        # 4. Agreement editing/deleting when status is approved/done
        elif m_name == 'agreement':
            if action in ['edit', 'delete'] and obj.status in ['approved', 'done']:
                return False

        # General check against scoped queryset
        scoped_qs = cls.get_scoped_queryset(
            model_class.objects.filter(pk=obj.pk),
            user,
            model_name=m_name,
            scope_type=scope_type
        )
        return scoped_qs.exists()

    @classmethod
    def get_scoped_choices(cls, user, target_choice_type: str, context_module: str = None, scope_type: str = 'view'):
        """
        Scoping helper for form dropdowns, autocomplete selectors, and write-path choice validation:
        - 'governorates': Governorates/Main Areas authorized for user
        - 'bricks': Bricks authorized for user
        - 'customers': Scoped Contact list
        - 'suppliers': Scoped Supplier list
        - 'warehouses': Scoped Warehouse list
        - 'vaults': Scoped Vault list
        - 'subordinates': Subordinate Users list

        `scope_type` defaults to 'view' for backward compatibility and accepts 'manage'
        for write/mutation validation. Invalid `scope_type` or unauthenticated/inactive
        users fail closed with an empty QuerySet of the corresponding model.
        """
        from master_data.models import Area
        from contacts.models import Contact
        from inventory.models import Warehouse
        from treasury.models import Vault
        UserModel = get_user_model()

        empty_by_type = {
            'governorates': Area.objects.none,
            'bricks': Area.objects.none,
            'customers': Contact.objects.none,
            'suppliers': Contact.objects.none,
            'warehouses': Warehouse.objects.none,
            'vaults': Vault.objects.none,
            'subordinates': UserModel.objects.none,
            'users': UserModel.objects.none,
        }
        empty_fn = empty_by_type.get(target_choice_type, Area.objects.none)

        if scope_type not in ('view', 'manage'):
            return empty_fn()
        if not user or not user.is_authenticated or not user.is_active:
            return empty_fn()

        module = context_module or 'contacts'
        scope = cls.get_user_scope(user, module, scope_type)
        if scope not in ('own', 'brick', 'area', 'all'):
            return empty_fn()

        if target_choice_type == 'governorates':
            if scope == 'all':
                govs = Area.objects.filter(parent__isnull=True, is_company_area=False).order_by('name')
                return govs if govs.exists() else Area.objects.filter(is_company_area=False).order_by('name')
            return cls.get_user_main_areas(user).filter(is_company_area=False).order_by('name')

        elif target_choice_type == 'bricks':
            if scope == 'all':
                return Area.objects.filter(parent__isnull=False, is_company_area=False).select_related('parent').order_by('name')
            elif scope == 'area':
                main_areas = cls.get_user_main_areas(user)
                if not main_areas.exists():
                    return Area.objects.none()
                return Area.objects.filter(parent__in=main_areas, is_company_area=False).select_related('parent').order_by('name')
            else:
                return cls.get_user_bricks(user).filter(parent__isnull=False, is_company_area=False).select_related('parent').order_by('name')

        elif target_choice_type == 'customers':
            return cls.get_scoped_queryset(
                Contact.objects.filter(is_customer=True, status='customer').select_related('area', 'brick'),
                user,
                'contact',
                scope_type
            ).order_by('name')

        elif target_choice_type == 'suppliers':
            base_sup = Contact.objects.filter(is_supplier=True).exclude(status='inactive').select_related('area', 'brick', 'vendor_account')
            scoped_sup = cls.get_scoped_queryset(base_sup, user, 'contact', scope_type)
            contacts_scope = cls.get_user_scope(user, 'contacts', scope_type)
            if getattr(user, 'is_super_admin', False) or user.is_superuser or contacts_scope == 'all':
                return scoped_sup.order_by('name')
            if contacts_scope == 'area':
                if not cls.get_user_managed_areas(user).exists():
                    return Contact.objects.none()
                return base_sup.filter(
                    Q(pk__in=scoped_sup.values('pk')) | Q(area__is_company_area=True)
                ).distinct().order_by('name')
            if contacts_scope == 'brick':
                return base_sup.filter(
                    Q(pk__in=scoped_sup.values('pk')) | Q(area__is_company_area=True)
                ).distinct().order_by('name')
            return scoped_sup.order_by('name')

        elif target_choice_type == 'warehouses':
            return cls.get_scoped_queryset(
                Warehouse.objects.filter(is_active=True).select_related('area', 'assigned_user'),
                user,
                'warehouse',
                scope_type
            ).order_by('name')

        elif target_choice_type == 'vaults':
            return cls.get_scoped_queryset(
                Vault.objects.filter(is_active=True).select_related('area', 'assigned_user'),
                user,
                'vault',
                scope_type
            ).order_by('name')

        elif target_choice_type in ('subordinates', 'users'):
            return cls.get_user_managed_subordinates(user, module, scope_type=scope_type).select_related('role').order_by('name', 'username')

        return Area.objects.none()

    @classmethod
    def can_user_access_supplier(cls, user, supplier) -> bool:
        """
        Verify access to a Supplier contact: grants territorial access via `can_user_access_object`
        plus shared access to corporate company-area suppliers (`area.is_company_area=True`)
        for authorized area/brick/all scoped users without leaking them into Sales customer lists.
        """
        if not user or not user.is_authenticated or not user.is_active:
            return False
        if getattr(user, 'is_super_admin', False) or user.is_superuser:
            return True
        if cls.can_user_access_object(user, supplier, 'view'):
            return True
        if getattr(supplier, 'is_supplier', False) and supplier.area_id and getattr(supplier.area, 'is_company_area', False):
            scope = cls.get_user_scope(user, 'contacts', 'view')
            if scope == 'all':
                return True
            if scope == 'area':
                return cls.get_user_managed_areas(user).exists()
            if scope == 'brick':
                return True
        return False
