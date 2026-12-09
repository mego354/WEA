from django.test import TestCase

from accounts.models import Role, RoleModuleScope, User
from accounts.scope_service import ScopeResolutionService
from master_data.models import Area


class ScopedChoicesManageScopeTests(TestCase):
    def setUp(self):
        self.gov_cairo = Area.objects.create(name='القاهرة', code='CAI-SC', area_type='governorate')
        self.brick_nasr = Area.objects.create(
            name='مدينة نصر', code='NSR-SC', area_type='subarea', parent=self.gov_cairo
        )
        self.gov_giza = Area.objects.create(name='الجيزة', code='GIZ-SC', area_type='governorate')
        self.brick_dokki = Area.objects.create(
            name='الدقي', code='DOK-SC', area_type='subarea', parent=self.gov_giza
        )

        # Asymmetric role: view_scope='all', manage_scope='brick' on contacts
        self.asym_role = Role.objects.create(
            name='asymmetric_tester',
            display_name='دور غير متماثل',
            is_active=True,
        )
        RoleModuleScope.objects.create(
            role=self.asym_role,
            module='contacts',
            view_scope='all',
            manage_scope='brick',
        )
        self.user = User.objects.create_user(
            username='asym@example.com',
            email='asym@example.com',
            password='Password123!',
            role=self.asym_role,
        )
        self.user.assigned_areas.add(self.brick_nasr)

    def test_default_view_scope_preserves_existing_behavior(self):
        view_areas = ScopeResolutionService.get_scoped_choices(self.user, 'governorates', 'contacts')
        view_bricks = ScopeResolutionService.get_scoped_choices(self.user, 'bricks', 'contacts')
        self.assertIn(self.gov_cairo, view_areas)
        self.assertIn(self.gov_giza, view_areas)
        self.assertIn(self.brick_nasr, view_bricks)
        self.assertIn(self.brick_dokki, view_bricks)

    def test_manage_scope_restricts_areas_and_bricks_to_assigned_brick(self):
        manage_areas = ScopeResolutionService.get_scoped_choices(
            self.user, 'governorates', 'contacts', scope_type='manage'
        )
        manage_bricks = ScopeResolutionService.get_scoped_choices(
            self.user, 'bricks', 'contacts', scope_type='manage'
        )
        self.assertEqual(list(manage_areas.values_list('id', flat=True)), [self.gov_cairo.id])
        self.assertEqual(list(manage_bricks.values_list('id', flat=True)), [self.brick_nasr.id])

    def test_invalid_scope_type_and_inactive_user_fail_closed(self):
        self.assertEqual(
            ScopeResolutionService.get_scoped_choices(
                self.user, 'governorates', 'contacts', scope_type='invalid'
            ).count(),
            0,
        )
        self.user.is_active = False
        self.user.save(update_fields=['is_active'])
        self.assertEqual(
            ScopeResolutionService.get_scoped_choices(
                self.user, 'governorates', 'contacts', scope_type='manage'
            ).count(),
            0,
        )
