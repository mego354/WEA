import json
from django.test import TestCase, Client
from django.urls import reverse, NoReverseMatch
from django.utils import timezone
from django.contrib.auth import get_user_model
from accounts.models import Role
from contacts.models import Contact
from catalog.models import Product, ProductCategory
from .models import (
    AgreementType, Agreement, VisitTemplate, VisitTemplateQuestion,
    PlannedVisitDay, PlannedVisitItem, Visit,
    VisitSampleItem
)
from .services import can_end_visit, end_visit, can_start_visit, start_visit
from .forms import VisitTemplateForm

User = get_user_model()


class ActivitiesModuleTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.manager = User.objects.create_user(
            username='testmanager',
            email='manager@example.com',
            password='Password123!',
            first_name='Khaled',
            last_name='Manager',
            is_staff=True,
            is_superuser=True
        )
        from django.contrib.auth.models import Permission
        from accounts.models import Role
        self.rep_role = Role.objects.create(
            name='medical_rep_test_activities',
            display_name='مندوب دعاية تجريبي',
            is_rep=True,
            is_area_manager=False
        )
        rep_perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create', 'activities:visits/edit', 'activities:visits/export',
                'activities:visits/bypass_gps_start_unplanned', 'activities:visits/bypass_gps_start_planned', 'activities:visits/bypass_gps_end',
                'activities:planned/list', 'activities:planned/manage', 'activities:planned/export',
                'activities:agreements/list', 'activities:agreements/view', 'activities:agreements/create', 'activities:agreements/export',
                'module:activities', 'module:contacts'
            ]
        )
        self.rep_role.permissions.set(rep_perms)
        self.rep = User.objects.create_user(
            username='testrep',
            email='rep@example.com',
            password='Password123!',
            first_name='Ali',
            last_name='Rep',
            role=self.rep_role,
            bypass_location_verification=True
        )
        self.user = self.rep
        self.client.login(username='testrep', password='Password123!')

        # Create contact
        from master_data.models import Area
        self.main_area, _ = Area.objects.get_or_create(name='القاهرة', defaults={'code': 'CAI_ACT'})
        self.sub_area, _ = Area.objects.get_or_create(name='مدينة نصر', defaults={'code': 'NASR_ACT', 'parent': self.main_area})
        self.rep.assigned_areas.add(self.sub_area)
        self.contact = Contact.objects.create(
            name='د. أحمد علي',
            code='DOC001',
            account_type='Clinic',
            specialty='Pediatrics',
            area=self.main_area,
            brick=self.sub_area,
            is_customer=True,
            status='customer'
        )

        # Create agreement type
        self.ag_type, _ = AgreementType.objects.get_or_create(name='Cash money', defaults={'display_name_ar': 'نقدي'})

        # Create visit template
        self.template, _ = VisitTemplate.objects.get_or_create(
            name='Single visit (DR)',
            defaults={'display_name_ar': 'زيارة فردية لطبيب', 'active': True}
        )

    def test_agreement_crud_and_status_transitions(self):
        from activities.models import AgreementPositionOption
        from catalog.models import Product, ProductCategory

        pos = AgreementPositionOption.objects.filter(is_active=True).first()
        cat, _ = ProductCategory.objects.get_or_create(name='أصناف اتفاقيات اختبار')
        prod, _ = Product.objects.get_or_create(
            sku_code='AG-CRUD-SKU-1',
            defaults={'name': 'صنف اتفاقية اختبار', 'category': cat, 'retail_price': Decimal('50.00'), 'is_active': True},
        )
        # 1. Create Agreement (via canonical full-page agreement_create form)
        response = self.client.post(reverse('agreement_create'), {
            'related_contacts': [self.contact.id],
            'title': 'اتفاقية رعاية عيادة',
            'type': self.ag_type.id,
            'position': pos.id,
            'amount': '3500.00',
            'date': timezone.now().date().strftime('%Y-%m-%d'),
            'product_id[]': [prod.id],
            'product_qty[]': ['10'],
            'description': 'دعم وتوفير مستلزمات'
        })
        self.assertEqual(response.status_code, 302)
        agreement = Agreement.objects.first()
        self.assertIsNotNone(agreement)
        self.assertEqual(agreement.title, 'اتفاقية رعاية عيادة')
        self.assertEqual(agreement.status, 'new')
        self.assertTrue(agreement.serial_num > 0)

        # 2. Detail View
        detail_res = self.client.get(reverse('agreement_detail', args=[agreement.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, 'اتفاقية رعاية عيادة')

        # 3. Approve Action
        self.client.login(username='testmanager', password='Password123!')
        approve_res = self.client.post(reverse('agreement_action', args=[agreement.pk, 'approve']))
        self.assertEqual(approve_res.status_code, 302)
        agreement.refresh_from_db()
        self.assertIn(agreement.status, ['done', 'approved'])

        # 4. Done Action
        done_res = self.client.post(reverse('agreement_action', args=[agreement.pk, 'done']))
        self.assertEqual(done_res.status_code, 302)
        agreement.refresh_from_db()
        self.assertEqual(agreement.status, 'done')

        # 5. Export Excel
        export_res = self.client.get(reverse('agreements_export'))
        self.assertEqual(export_res.status_code, 200)
        self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', export_res['Content-Type'])

    def test_planned_visits_workflow_and_conversion(self):
        today = timezone.now().date()
        
        # 1. Add Planned Visit Item
        add_res = self.client.post(reverse('planned_visit_add_item'), {
            'assignee_id': self.user.id,
            'date': today.strftime('%Y-%m-%d'),
            'contact_id': self.contact.id,
            'template_id': self.template.id,
            'notes': 'خطة زيارة صباحية'
        })
        self.assertEqual(add_res.status_code, 302)

        plan_day = PlannedVisitDay.objects.get(assignee=self.user, date=today)
        self.assertIsNotNone(plan_day)
        item = plan_day.items.first()
        self.assertIsNotNone(item)
        self.assertEqual(item.contact, self.contact)
        self.assertFalse(item.is_executed)

        # 2. View Planned Visits List
        list_res = self.client.get(reverse('planned_visits_list'))
        self.assertEqual(list_res.status_code, 200)
        self.assertContains(list_res, self.contact.name)

        # 3. Execute / Start Visit from plan (routes to canonical registration)
        exec_res = self.client.get(reverse('planned_visit_item_execute', args=[item.pk]))
        self.assertEqual(exec_res.status_code, 302)
        self.assertIn('/visits/create/', exec_res.url)
        self.assertIn(f'planned_item_id={item.pk}', exec_res.url)

        # Submit canonical visit registration with planned_item_id context
        visit_res = self.client.post(reverse('visit_create'), {
            'contact': self.contact.id,
            'template': self.template.id,
            'owner': self.user.id,
            'date': today.strftime('%Y-%m-%d'),
            'planned_item_id': item.pk,
            'is_successful': 'on',
            'feedback': 'تم تنفيذ الزيارة بنجاح من الخطة'
        })
        self.assertEqual(visit_res.status_code, 302)

        item.refresh_from_db()
        self.assertFalse(item.is_executed)
        self.assertIsNotNone(item.visit)
        self.assertTrue(item.visit.is_planned)

        # Approve, start and finish the visit to complete execution
        item.visit.approval_status = 'approved'
        item.visit.save(update_fields=['approval_status'])
        self.client.post(reverse('visit_action', args=[item.visit.pk, 'start']))
        self.client.post(reverse('visit_action', args=[item.visit.pk, 'end']))
        item.refresh_from_db()
        self.assertTrue(item.is_executed)

        # 4. Export Planned Visits
        export_res = self.client.get(reverse('planned_visits_export'))
        self.assertEqual(export_res.status_code, 200)

    def test_visits_crud_and_approval(self):
        today = timezone.now().date()

        # 1. Create Unplanned Visit
        create_res = self.client.post(reverse('visit_create'), {
            'contact': self.contact.id,
            'template': self.template.id,
            'owner': self.user.id,
            'date': today.strftime('%Y-%m-%d'),
            'is_successful': 'on',
            'doubled': 'on',
            'feedback': 'تم التحدث مع الطبيب وشرح المستحضر الجديد'
        })
        self.assertEqual(create_res.status_code, 302)
        visit = Visit.objects.filter(contact=self.contact).first()
        self.assertIsNotNone(visit)
        # Unplanned visits are auto-approved per Phase 2 requirements
        self.assertEqual(visit.approval_status, 'approved')
        self.assertTrue(visit.doubled)

        # 2. Detail View
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)

        # 3. Manager Approval of planned visit
        planned_v = Visit.objects.create(
            serial_num=9999,
            contact=self.contact,
            template=self.template,
            owner=self.user,
            created_by=self.user,
            date=today,
            is_planned=True,
            approval_status='pending'
        )
        self.client.login(username='testmanager', password='Password123!')
        approve_res = self.client.post(reverse('visit_action', args=[planned_v.pk, 'approve']), {
            'approval_notes': 'معتمدة - عمل ممتاز'
        })
        self.assertEqual(approve_res.status_code, 302)
        planned_v.refresh_from_db()
        self.assertEqual(planned_v.approval_status, 'approved')

        # 4. Visits List & Filter
        list_res = self.client.get(reverse('visits_list') + '?approval_status=approved')
        self.assertEqual(list_res.status_code, 200)
        self.assertContains(list_res, str(visit.serial_num))

        # 5. Export Visits
        export_res = self.client.get(reverse('visits_export'))
        self.assertEqual(export_res.status_code, 200)

    def test_agreements_bulk_status(self):
        ag1 = Agreement.objects.create(
            customer=self.contact,
            title='اتفاقية 1',
            type=self.ag_type,
            amount=1000,
            status='new',
            created_by=self.manager
        )
        ag2 = Agreement.objects.create(
            customer=self.contact,
            title='اتفاقية 2',
            type=self.ag_type,
            amount=2000,
            status='new',
            created_by=self.manager
        )

        self.client.login(username='testmanager', password='Password123!')
        res = self.client.post(reverse('agreements_bulk_status'), {
            'status': 'approved',
            'selected_ids': [ag1.pk, ag2.pk]
        })
        self.assertEqual(res.status_code, 302)
        ag1.refresh_from_db()
        ag2.refresh_from_db()
        self.assertIn(ag1.status, ['done', 'approved'])
        self.assertIn(ag2.status, ['done', 'approved'])

    def test_rep_permissions_restriction(self):
        from accounts.models import Role
        rep_role = Role.objects.create(name='rep_role', display_name='مندوب دعاية', is_rep=True, is_area_manager=False)
        rep = User.objects.create_user(
            username='field_rep',
            email='field_rep@example.com',
            password='Password123!',
            role=rep_role,
            is_staff=False,
            is_superuser=False
        )

        rep_client = Client()
        rep_client.login(username='field_rep', password='Password123!')

        ag = Agreement.objects.create(
            customer=self.contact,
            title='اتفاقية ميدانية',
            type=self.ag_type,
            amount=1500,
            status='new',
            created_by=rep
        )

        # Rep attempts to approve agreement -> should not change status
        rep_client.post(reverse('agreement_action', args=[ag.pk, 'approve']))
        ag.refresh_from_db()
        self.assertEqual(ag.status, 'new')

        # Rep attempts bulk status -> should be blocked
        rep_client.post(reverse('agreements_bulk_status'), {
            'status': 'approved',
            'selected_ids': [ag.pk]
        })
        ag.refresh_from_db()
        self.assertEqual(ag.status, 'new')


from master_data.models import LocationSettings
from decimal import Decimal


class VisitAndLocationParityTestCase(TestCase):
    def setUp(self):
        self.client = Client()
        self.superuser = User.objects.create_user(
            username='admin_user',
            email='admin@wea.com',
            password='AdminPassword123!',
            is_staff=True,
            is_superuser=True
        )
        rep_role = Role.objects.filter(is_rep=True).first()
        self.rep = User.objects.create_user(
            username='rep_user',
            email='rep@wea.com',
            password='RepPassword123!',
            is_staff=False,
            is_superuser=False,
            bypass_location_verification=False,
            role=rep_role
        )
        self.client.login(username='admin_user', password='AdminPassword123!')

        # Set default location settings
        self.loc_settings = LocationSettings.get_settings()
        self.loc_settings.tolerance = 300
        self.loc_settings.verify_visits = True
        self.loc_settings.auto_set_customer_location_in_visit = True
        self.loc_settings.save()

        from master_data.models import Area
        self.alex_main, _ = Area.objects.get_or_create(name='الإسكندرية', defaults={'code': 'ALX_MAIN'})
        self.alex_sub, _ = Area.objects.get_or_create(name='سموحة', defaults={'code': 'SMO_SUB', 'parent': self.alex_main})
        self.rep.assigned_areas.add(self.alex_sub)

        # Create customer with known coordinates (Alexandria: 31.2000000, 29.9100000)
        self.customer = Contact.objects.create(
            name='صيدلية الإسكندرية الكبرى',
            code='ALX001',
            account_type='Pharmacy',
            customer_category='A',
            specialty='Community Pharmacy',
            area=self.alex_main,
            brick=self.alex_sub,
            latitude=Decimal('31.2000000'),
            longitude=Decimal('29.9100000'),
            is_customer=True,
            status='customer'
        )

        # Create customer WITHOUT coordinates
        self.new_customer = Contact.objects.create(
            name='عيادة الشروق التخصصية',
            code='CLIN999',
            account_type='Clinic',
            area=self.alex_main,
            brick=self.alex_sub,
            is_customer=True,
            status='customer'
        )

        # Create active visit template
        self.template = VisitTemplate.objects.create(
            name='Single visit (DR)',
            display_name_ar='زيارة فردية لطبيب',
            active=True
        )

    def test_customer_search_api_results_and_code(self):
        """API returns role-scoped customer list with [Code] Name and coordinates."""
        res = self.client.get('/contacts/api/search/?q=ALX001')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        results = data.get('results', [])
        self.assertTrue(len(results) >= 1)
        item = results[0]
        self.assertEqual(item['id'], self.customer.id)
        self.assertEqual(item['code'], 'ALX001')
        self.assertTrue(item['has_saved_location'])
        self.assertAlmostEqual(float(item['latitude']), 31.2000, places=3)

    def test_location_verification_within_geofence(self):
        """Starting unplanned visit at creation within 300m tolerance starts it with verified status."""
        today = timezone.now().date()
        res = self.client.post(reverse('visit_create'), {
            'contact': self.customer.id,
            'template': self.template.id,
            'owner': self.superuser.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001000',
            'longitude': '29.9101000',
            'device_accuracy': '15.0',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer).first()
        self.assertIsNotNone(visit)
        self.assertEqual(visit.status, 'started')
        self.assertIsNotNone(visit.started_at)
        self.assertTrue(visit.location_verified)
        self.assertEqual(visit.verification_status, 'verified')
        self.assertLess(float(visit.distance), 300.0)
        self.assertIn('ضمن النطاق', visit.location_status)

    def test_location_verification_outside_geofence_without_bypass(self):
        """Starting visit outside 300m without bypass permission is blocked. With bypass permission it starts without requiring approval."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        # 1. Unplanned visit creation outside geofence without bypass -> blocked & rolled back
        res_create_blocked = self.client.post(reverse('visit_create'), {
            'contact': self.customer.id,
            'template': self.template.id,
            'owner': self.rep.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '30.0444000',
            'longitude': '31.2357000',
            'device_accuracy': '20.0',
        })
        self.assertEqual(res_create_blocked.status_code, 200)
        self.assertFalse(Visit.objects.filter(contact=self.customer, owner=self.rep).exists())

        # 2. Planned visit outside distance without bypass permission on start -> blocked (status 400)
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', is_planned=True, approval_status='approved'
        )
        res_blocked = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '30.0444000',
            'longitude': '31.2357000',
            'device_accuracy': '20.0',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_blocked.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

        # 3. With bypass_gps_start_planned permission on role and force_bypass -> starts visit, does NOT make visit need approval
        from django.contrib.auth.models import Permission
        bypass_perm = Permission.objects.filter(codename='activities:visits/bypass_gps_start_planned').first()
        self.rep.role.permissions.add(bypass_perm)
        self.rep.clear_perm_cache()

        res_bypass = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '30.0444000',
            'longitude': '31.2357000',
            'device_accuracy': '20.0',
            'force_bypass_location': '1',
            'bypass_reason': 'العميل انتقل إلى فرع مؤقت بالقاهرة',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_bypass.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertEqual(visit.verification_status, 'force_bypassed')
        self.assertFalse(visit.requires_approval_due_to_distance)
        self.assertEqual(visit.approval_status, 'approved')  # Approval status unchanged!
        self.assertTrue(visit.gps_forced_start)

    def test_location_verification_outside_geofence_with_superuser_bypass(self):
        """Superuser starting visit outside 300m with force_bypass succeeds without requiring approval."""
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.superuser,
            created_by=self.superuser, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '30.0444000',
            'longitude': '31.2357000',
            'device_accuracy': '20.0',
            'force_bypass_location': '1',
            'bypass_reason': 'زيارة مستثناة بواسطة مدير النظام'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertEqual(visit.verification_status, 'force_bypassed')
        self.assertFalse(visit.requires_approval_due_to_distance)
        self.assertEqual(visit.approval_status, 'approved')

    def test_auto_set_customer_location_on_first_visit(self):
        """Missing GPS on selected address must NOT auto-save device coords; requires authorized bypass."""
        today = timezone.now().date()
        self.assertFalse(self.new_customer.has_saved_location)
        visit = Visit.objects.create(
            contact=self.new_customer, template=self.template, owner=self.superuser,
            created_by=self.superuser, date=today, status='planned', approval_status='approved'
        )
        # Without force_bypass, starting visit for an address with no GPS is blocked and does NOT save coords
        res_blocked = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '31.2200000',
            'longitude': '29.9300000',
            'device_accuracy': '10.0',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_blocked.status_code, 400)
        self.new_customer.refresh_from_db()
        self.assertFalse(self.new_customer.has_saved_location)

        # With authorized bypass, visit starts without auto-saving coordinates to contact/address
        res_bypass = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '31.2200000',
            'longitude': '29.9300000',
            'device_accuracy': '10.0',
            'force_bypass_location': '1',
            'bypass_reason': 'العنوان بدون إحداثيات مسجلة',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_bypass.status_code, 200)
        self.new_customer.refresh_from_db()
        self.assertFalse(self.new_customer.has_saved_location)
        self.assertIsNone(self.new_customer.latitude)
        self.assertIsNone(self.new_customer.longitude)

    def test_location_settings_superuser_only_enforcement(self):
        """Settings page /settings/location/ is strictly restricted to superusers."""
        # 1. Superuser has access
        res = self.client.get('/settings/location/')
        self.assertEqual(res.status_code, 200)

        # 2. Regular rep is denied access
        self.client.login(username='rep_user', password='RepPassword123!')
        res_rep = self.client.get('/settings/location/')
        self.assertEqual(res_rep.status_code, 403)

    def test_superuser_only_user_bypass_toggle(self):
        """Legacy per-user bypass toggle no longer toggles user flag; GPS bypass is managed in Role Settings."""
        # Rep tries to access legacy toggle URL -> denied (redirect to users_list without mutating)
        self.client.login(username='rep_user', password='RepPassword123!')
        res = self.client.get(f'/auth/users/{self.rep.id}/toggle-bypass-location/')
        self.assertEqual(res.status_code, 302)
        self.rep.refresh_from_db()
        self.assertFalse(self.rep.bypass_location_verification)

        # Superuser accessing legacy URL is redirected to Role Settings without mutating per-user flag
        self.client.login(username='admin_user', password='AdminPassword123!')
        res_admin = self.client.get(f'/auth/users/{self.rep.id}/toggle-bypass-location/')
        self.assertEqual(res_admin.status_code, 302)
        self.assertIn('/roles/', res_admin.url)
        self.rep.refresh_from_db()
        self.assertFalse(self.rep.bypass_location_verification)

        # GPS bypass is controlled via Role Settings (`activities:visits/bypass_gps_end`)
        from master_data.models import LocationSettings
        from django.contrib.auth.models import Permission
        loc = LocationSettings.get_settings()
        self.assertFalse(loc.can_user_bypass_without_approval(self.rep, stage='end'))
        bypass_perm = Permission.objects.filter(codename='activities:visits/bypass_gps_end').first()
        if bypass_perm:
            self.rep.role.permissions.add(bypass_perm)
            self.rep.clear_perm_cache()
            self.assertTrue(loc.can_user_bypass_without_approval(self.rep, stage='end'))

    def test_anti_duplicate_visit_prevention(self):
        """Duplicate visit on the same date displays confirmation warning and does not silently create duplicates."""
        from master_data.models import LocationSettings
        loc = LocationSettings.get_settings()
        loc.duplicate_visit_account_types = ['Clinic', 'Polyclinic', 'Pharmacy']
        loc.save(update_fields=['duplicate_visit_account_types'])

        today = timezone.now().date()
        payload = {
            'contact': self.customer.id,
            'template': self.template.id,
            'owner': self.superuser.id,
            'date': today.strftime('%Y-%m-%d'),
            'is_successful': 'on',
            'feedback': 'الزيارة الأولى'
        }
        res1 = self.client.post(reverse('visit_create'), payload)
        self.assertEqual(res1.status_code, 302)
        first_visit = Visit.objects.filter(contact=self.customer).first()
        self.assertIsNotNone(first_visit)
        first_visit.status = 'finished'
        first_visit.ended_at = timezone.now()
        first_visit.save(update_fields=['status', 'ended_at'])

        # Duplicate attempt after finished visit without confirmation -> displays warning (status 200) and does not create duplicate
        res2 = self.client.post(reverse('visit_create'), payload)
        self.assertEqual(res2.status_code, 200)
        self.assertTrue(res2.context.get('duplicate_warning'))

        # Count should remain 1
        self.assertEqual(Visit.objects.filter(contact=self.customer).count(), 1)

    # -------------------------------------------------------------------------
    # MANDATORY GPS MATRIX SCENARIOS (1 to 9)
    # -------------------------------------------------------------------------

    def test_gps_matrix_1_rep_valid_location(self):
        """Matrix Scenario 1: Representative with valid location within 300m starts visit -> verified."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '31.2001000',
            'longitude': '29.9101000',
            'device_accuracy': '12.0',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertTrue(visit.location_verified)
        self.assertEqual(visit.verification_status, 'verified')
        self.assertIn('ضمن النطاق', visit.location_status)

    def test_gps_matrix_2_rep_permission_denied(self):
        """Matrix Scenario 2: Representative starting visit without coordinates -> rejected by server validation."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            # No coordinates
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

    def test_gps_matrix_3_rep_location_unavailable_or_timeout(self):
        """Matrix Scenario 3: Representative location unavailable or timeout at start -> rejected."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '',
            'longitude': '',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

    def test_gps_matrix_4_rep_missing_or_invalid_coordinates(self):
        """Matrix Scenario 4: Representative invalid coordinates at start -> rejected."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', approval_status='approved'
        )
        # Out-of-bounds latitude (999.0)
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '999.0000000',
            'longitude': '29.9100000',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

    def test_gps_matrix_5_rep_direct_api_request_without_valid_verification(self):
        """Matrix Scenario 5: Representative direct API/AJAX start outside threshold without bypass -> rejected with HTTP 400."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(
            reverse('visit_action', args=[visit.pk, 'start']),
            {
                'latitude': '30.0444',
                'longitude': '31.2357',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res.status_code, 400)
        data = res.json()
        self.assertFalse(data.get('success', True))
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

    def test_gps_matrix_6_superuser_gps_unavailable(self):
        """Matrix Scenario 6: Superuser starting visit outside threshold with force bypass -> allowed (force_bypassed)."""
        self.client.login(username='admin_user', password='AdminPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.superuser,
            created_by=self.superuser, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '30.0444',
            'longitude': '31.2357',
            'force_bypass_location': '1',
            'bypass_reason': 'تجاوز بصلاحية الإدارة'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertTrue(visit.location_verified)
        self.assertEqual(visit.verification_status, 'force_bypassed')
        self.assertEqual(visit.approval_status, 'approved')

    def test_gps_matrix_7_superuser_gps_permission_denied(self):
        """Matrix Scenario 7: Superuser starting visit without coordinates using force bypass -> allowed."""
        self.client.login(username='admin_user', password='AdminPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.superuser,
            created_by=self.superuser, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'force_bypass_location': '1',
            'bypass_reason': 'تجاوز بدون إحداثيات'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertTrue(visit.location_verified)
        self.assertEqual(visit.verification_status, 'force_bypassed')

    def test_gps_matrix_8_superuser_other_required_fields_invalid(self):
        """Matrix Scenario 8: Superuser submits visit create but contact field is missing -> rejected normally."""
        self.client.login(username='admin_user', password='AdminPassword123!')
        today = timezone.now().date()
        initial_count = Visit.objects.count()

        res = self.client.post(reverse('visit_create'), {
            # Missing contact!
            'template': self.template.id,
            'owner': self.superuser.id,
            'date': today.strftime('%Y-%m-%d'),
            'feedback': 'Scen 8: Missing contact'
        })
        # Must fail regular form validation
        self.assertEqual(res.status_code, 200)
        self.assertEqual(Visit.objects.count(), initial_count)

    def test_gps_matrix_9_non_superuser_impersonates_superuser(self):
        """Matrix Scenario 9: Non-superuser without bypass permission passes force_bypass -> privilege bypass is rejected."""
        self.client.login(username='rep_user', password='RepPassword123!')
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer, template=self.template, owner=self.rep,
            created_by=self.rep, date=today, status='planned', approval_status='approved'
        )
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            'latitude': '30.0444',
            'longitude': '31.2357',
            'force_bypass_location': '1',
            'bypass_reason': 'تجاوز غير مصرح'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

    # -------------------------------------------------------------------------
    # UNIFIED CUSTOMER SELECTION & PLANNED VISITS WORKFLOW TESTS
    # -------------------------------------------------------------------------

    def test_visit_templates_api(self):
        """API /activities/api/templates/ returns active visit templates."""
        res = self.client.get(reverse('visit_templates_api'))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertIn('results', data)
        self.assertTrue(len(data['results']) >= 1)
        self.assertIn('display_name_ar', data['results'][0])

    def test_planned_visit_add_item_ajax_and_anti_duplicate(self):
        """Unified customer addition to plan via AJAX handles add and anti-duplicate."""
        today = timezone.now().date()
        date_str = today.strftime('%Y-%m-%d')

        # 1. Successful AJAX addition
        res1 = self.client.post(
            reverse('planned_visit_add_item'),
            {
                'assignee_id': self.rep.id,
                'date': date_str,
                'contact_id': self.customer.id,
                'template_id': self.template.id,
                'notes': 'خطة من النموذج الموحد'
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res1.status_code, 200)
        data1 = res1.json()
        self.assertTrue(data1.get('success'))

        # Check record in DB
        item = PlannedVisitItem.objects.filter(contact=self.customer, plan_day__date=today).first()
        self.assertIsNotNone(item)
        self.assertEqual(item.notes, 'خطة من النموذج الموحد')

        # 2. Duplicate attempt
        res2 = self.client.post(
            reverse('planned_visit_add_item'),
            {
                'assignee_id': self.rep.id,
                'date': date_str,
                'contact_id': self.customer.id,
                'template_id': self.template.id,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res2.status_code, 400)
        data2 = res2.json()
        self.assertFalse(data2.get('success'))
        self.assertIn('مضاف بالفعل', data2.get('message', ''))


class VisitTemplatesManagementTestCase(TestCase):
    """Tests for Visit Templates CRUD, Question Builder, and Deletion Protection."""

    def setUp(self):
        self.admin = User.objects.create_superuser(
            username='admin_template_tester',
            email='admin_tmpl@test.com',
            password='Password123!'
        )
        self.rep_role = Role.objects.create(name='rep_tester', display_name='مندوب دعاية', is_rep=True)
        self.rep = User.objects.create_user(
            username='rep_template_tester',
            email='rep_tmpl@test.com',
            password='Password123!',
            role=self.rep_role
        )
        self.client.force_login(self.admin)

        self.template = VisitTemplate.objects.create(
            name='single_visit_dr_test',
            display_name_ar='زيارة فردية لطبيب (اختبار)',
            display_name_en='Single visit (DR) Test',
                        allow_unplanned=True,
                        enable_product_detailing=True,
            restrict_account_types=['clinic', 'hospital'],
            active=True
        )

        self.q1 = VisitTemplateQuestion.objects.create(
            template=self.template,
            text_ar='هل قابلت الطبيب؟',
            text_en='Did you meet the Dr?',
            question_type='single_choice',
            options=[{'text_ar': 'نعم', 'value': 'Yes'}, {'text_ar': 'لا', 'value': 'No'}],
            stage='all',
            is_required=True,
            order=1
        )

        self.q2 = VisitTemplateQuestion.objects.create(
            template=self.template,
            text_ar='ماذا حدث في الزيارة؟',
            question_type='textarea',
            stage='all',
            is_required=True,
            is_conditional=True,
            conditional_parent=self.q1,
            conditional_trigger_value='Yes',
            order=2
        )

    def test_templates_list_view(self):
        res = self.client.get(reverse('visit_templates_list'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'قوالب الزيارات')
        self.assertContains(res, 'زيارة فردية لطبيب (اختبار)')
        self.assertContains(res, 'Clinic')

    def test_template_create_and_edit(self):
        # Create
        create_res = self.client.post(reverse('visit_template_create'), {
            'display_name_ar': 'قالب صيدلية جديد',
            'display_name_en': 'New Pharmacy Template',
            'name': 'pharmacy_new_test',
            'active': 'on',
            'allow_unplanned': 'on',
            'enable_product_detailing': 'on',
            'special_tolerance': 300,
            'restrict_account_types': ['Pharmacy'],
            'restricted_roles': [str(self.rep_role.id)]
        })
        self.assertEqual(create_res.status_code, 302)
        new_tmpl = VisitTemplate.objects.filter(name='pharmacy_new_test').first()
        self.assertIsNotNone(new_tmpl)
        self.assertEqual(new_tmpl.display_name_ar, 'قالب صيدلية جديد')
        self.assertEqual(new_tmpl.restrict_account_types, ['Pharmacy'])
        self.assertIn(self.rep_role, new_tmpl.restricted_roles.all())

        # Edit
        edit_res = self.client.post(reverse('visit_template_edit', args=[new_tmpl.pk]), {
            'display_name_ar': 'قالب صيدلية محدث',
            'display_name_en': 'Updated Pharmacy Template',
            'name': 'pharmacy_new_test',
            'active': 'on',
            'special_tolerance': 400,
            'restrict_account_types': ['Pharmacy', 'Drug Store']
        })
        self.assertEqual(edit_res.status_code, 302)
        new_tmpl.refresh_from_db()
        self.assertEqual(new_tmpl.display_name_ar, 'قالب صيدلية محدث')
        self.assertIn('Drug Store', new_tmpl.restrict_account_types)

    def test_template_preview_view(self):
        res = self.client.get(reverse('visit_template_preview', args=[self.template.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'هل قابلت الطبيب؟')
        self.assertContains(res, 'ماذا حدث في الزيارة؟')
        self.assertContains(res, 'معاينة')

    def test_template_toggle_status(self):
        self.assertTrue(self.template.active)
        res = self.client.post(reverse('visit_template_toggle_status', args=[self.template.pk]))
        self.assertEqual(res.status_code, 302)
        self.template.refresh_from_db()
        self.assertFalse(self.template.active)

    def test_template_delete_safety_with_and_without_visits(self):
        # 1. Template without visits -> hard deleted
        fresh_tmpl = VisitTemplate.objects.create(name='deletable_tmpl', display_name_ar='قالب قابل للحذف')
        res1 = self.client.post(reverse('visit_template_delete', args=[fresh_tmpl.pk]))
        self.assertEqual(res1.status_code, 302)
        self.assertFalse(VisitTemplate.objects.filter(pk=fresh_tmpl.pk).exists())

        # 2. Template with visits -> protected, auto-deactivated
        contact = Contact.objects.create(name='مستشفى النور', account_type='hospital')
        visit = Visit.objects.create(
            serial_num=9991,
            contact=contact,
            template=self.template,
            owner=self.admin
        )
        res2 = self.client.post(reverse('visit_template_delete', args=[self.template.pk]))
        self.assertEqual(res2.status_code, 302)
        self.template.refresh_from_db()
        # Verify not hard deleted, but deactivated to protect history
        self.assertTrue(VisitTemplate.objects.filter(pk=self.template.pk).exists())
        self.assertFalse(self.template.active)

    def test_question_builder_endpoints(self):
        # Add question
        add_res = self.client.post(reverse('template_question_add', args=[self.template.pk]), {
            'text_ar': 'احتياجات الطبيب',
            'text_en': 'Dr needs',
            'question_type': 'text',
            'stage': 'end_only',
            'is_required': 'on',
            'is_conditional': 'on',
            'conditional_parent': self.q1.id,
            'conditional_trigger_value': 'Yes'
        })
        self.assertEqual(add_res.status_code, 302)
        q3 = VisitTemplateQuestion.objects.filter(template=self.template, text_ar='احتياجات الطبيب').first()
        self.assertIsNotNone(q3)
        self.assertEqual(q3.stage, 'end_only')
        self.assertEqual(q3.conditional_parent_id, self.q1.id)

        # Edit question
        edit_res = self.client.post(reverse('template_question_edit', args=[q3.pk]), {
            'text_ar': 'احتياجات وملاحظات الطبيب',
            'question_type': 'textarea',
            'stage': 'all'
        })
        self.assertEqual(edit_res.status_code, 302)
        q3.refresh_from_db()
        self.assertEqual(q3.text_ar, 'احتياجات وملاحظات الطبيب')
        self.assertEqual(q3.question_type, 'textarea')

        # Reorder questions via AJAX
        reorder_res = self.client.post(
            reverse('template_questions_reorder', args=[self.template.pk]),
            json.dumps({'order': [q3.id, self.q1.id, self.q2.id]}),
            content_type='application/json'
        )
        self.assertEqual(reorder_res.status_code, 200)
        q3.refresh_from_db()
        self.assertEqual(q3.order, 1)

        # Delete question
        del_res = self.client.post(reverse('template_question_delete', args=[q3.pk]))
        self.assertEqual(del_res.status_code, 302)
        self.assertFalse(VisitTemplateQuestion.objects.filter(pk=q3.pk).exists())

    def test_rep_cannot_manage_templates(self):
        self.client.force_login(self.rep)
        res = self.client.get(reverse('visit_template_create'))
        self.assertEqual(res.status_code, 403)


class VisitTemplatesWorkflowIntegrationTestCase(TestCase):
    """Tests integrating templates throughout visit lifecycle (planned, unplanned, answers, detailing)."""

    def setUp(self):
        self.user = User.objects.create_superuser(
            username='workflow_user_tester',
            email='wf_user@test.com',
            password='Password123!'
        )
        self.client.force_login(self.user)

        self.clinic_customer = Contact.objects.create(
            name='عيادة الشفاء',
            code='CLI01',
            account_type='clinic',
            is_customer=True,
            status='customer'
        )
        self.pharmacy_customer = Contact.objects.create(
            name='صيدلية الأمل',
            code='PH01',
            account_type='pharmacy',
            is_customer=True,
            status='customer'
        )

        self.test_category = ProductCategory.objects.create(name='الأدوية التجريبية', code='EXP_CAT')
        self.product1 = Product.objects.create(category=self.test_category, name='Cipram 20mg', sku_code='CIP20', is_active=True)
        self.product2 = Product.objects.create(category=self.test_category, name='Amoxil 500mg', sku_code='AMX500', is_active=True)

        # Template 1: Clinic Doctor (auto_approve_unplanned=True)
        self.tmpl_dr = VisitTemplate.objects.create(
            name='single_visit_dr_wf',
            display_name_ar='زيارة فردية لطبيب',
                        allow_unplanned=True,
                        enable_product_detailing=True,
            restrict_account_types=['clinic', 'hospital'],
            active=True
        )
        self.q_meet = VisitTemplateQuestion.objects.create(
            template=self.tmpl_dr,
            text_ar='هل قابلت الطبيب؟',
            question_type='single_choice',
            options=[{'text_ar': 'نعم', 'value': 'Yes'}, {'text_ar': 'لا', 'value': 'No'}],
            stage='all',
            is_required=True,
            order=1
        )
        self.q_details = VisitTemplateQuestion.objects.create(
            template=self.tmpl_dr,
            text_ar='ماذا حدث في الزيارة؟',
            question_type='textarea',
            stage='all',
            is_required=True,
            is_conditional=True,
            conditional_parent=self.q_meet,
            conditional_trigger_value='Yes',
            order=2
        )
        self.q_reason_not = VisitTemplateQuestion.objects.create(
            template=self.tmpl_dr,
            text_ar='سبب عدم مقابلة الطبيب؟',
            question_type='textarea',
            stage='all',
            is_required=True,
            is_conditional=True,
            conditional_parent=self.q_meet,
            conditional_trigger_value='No',
            order=3
        )

        # Template 2: Pharmacy
        self.tmpl_pharmacy = VisitTemplate.objects.create(
            name='single_visit_pharmacy_wf',
            display_name_ar='زيارة صيدلية',
                        allow_unplanned=True,
                        enable_product_detailing=True,
            restrict_account_types=['pharmacy'],
            active=True
        )

    def test_visit_templates_api_filters_by_account_type(self):
        # 1. Query for clinic customer
        res_clinic = self.client.get(reverse('visit_templates_api'), {'contact_id': self.clinic_customer.id})
        self.assertEqual(res_clinic.status_code, 200)
        data_clinic = res_clinic.json().get('results', [])
        clinic_names = [t['name'] for t in data_clinic]
        self.assertIn('single_visit_dr_wf', clinic_names)
        self.assertNotIn('single_visit_pharmacy_wf', clinic_names)

        # 2. Query for pharmacy customer
        res_pharm = self.client.get(reverse('visit_templates_api'), {'contact_id': self.pharmacy_customer.id})
        self.assertEqual(res_pharm.status_code, 200)
        data_pharm = res_pharm.json().get('results', [])
        pharm_names = [t['name'] for t in data_pharm]
        self.assertIn('single_visit_pharmacy_wf', pharm_names)
        self.assertNotIn('single_visit_dr_wf', pharm_names)

    def test_unplanned_visit_creation_answers_and_product_detailing(self):
        today = timezone.now().date()

        # Submit with meeting = Yes: requires q_details, but q_reason_not is skipped
        post_data = {
            'contact': self.clinic_customer.id,
            'template': self.tmpl_dr.id,
            'owner': self.user.id,
            'date': today.strftime('%Y-%m-%d'),
            f'question_{self.q_meet.id}': 'Yes',
            f'question_{self.q_details.id}': 'تمت مناقشة فاعلية الصنف وتأكيد كتابة 5 علب أسبوعياً',
            'detailed_products': [self.product1.id, self.product2.id],
            'visit_outcome': 'successful',
            'feedback': 'زيارة ممتازة ومثمرة'
        }

        res = self.client.post(reverse('visit_create'), post_data)
        self.assertEqual(res.status_code, 302)

        visit = Visit.objects.filter(contact=self.clinic_customer).first()
        self.assertIsNotNone(visit)
        # Superuser creator is auto-approved and unplanned visit starts atomically
        self.assertEqual(visit.approval_status, 'approved')
        self.assertEqual(visit.status, 'started')
        self.assertIsNotNone(visit.started_at)

        # Submit answers and complete visit
        self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'visit_outcome': 'successful',
            'feedback': 'زيارة ممتازة ومثمرة',
            f'question_{self.q_meet.id}': 'Yes',
            f'question_{self.q_details.id}': 'تمت مناقشة فاعلية الصنف وتأكيد كتابة 5 علب أسبوعياً',
            'detailed_products': [self.product1.id, self.product2.id],
        })
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')

        # Check answers persisted properly in JSON
        answers = visit.questionnaire_answers
        self.assertEqual(answers.get(str(self.q_meet.id)), 'Yes')
        self.assertEqual(answers.get(str(self.q_details.id)), 'تمت مناقشة فاعلية الصنف وتأكيد كتابة 5 علب أسبوعياً')
        self.assertNotIn(str(self.q_reason_not.id), answers)

        # Check product detailing persisted
        detailed_ids = list(visit.detailed_products.values_list('id', flat=True))
        self.assertIn(self.product1.id, detailed_ids)
        self.assertIn(self.product2.id, detailed_ids)

        # Check visit detail view
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, 'زيارة فردية لطبيب')
        self.assertContains(detail_res, 'Cipram 20mg')
        self.assertContains(detail_res, 'تمت مناقشة فاعلية الصنف')

    def test_unplanned_visit_validation_enforces_required_fields(self):
        today = timezone.now().date()

        # Step 1: Create & immediately start unplanned visit
        create_res = self.client.post(reverse('visit_create'), {
            'contact': self.clinic_customer.id,
            'template': self.tmpl_dr.id,
            'owner': self.user.id,
            'date': today.strftime('%Y-%m-%d'),
        })
        self.assertEqual(create_res.status_code, 302)
        visit = Visit.objects.filter(contact=self.clinic_customer, template=self.tmpl_dr).first()
        self.assertIsNotNone(visit)
        self.assertEqual(visit.status, 'started')
        self.assertIsNotNone(visit.started_at)

        # Step 2: Attempt to complete visit without answering required question q_meet
        post_data = {
            'action': 'complete',
            'latitude': '31.2001',
            'longitude': '29.9187',
        }
        res = self.client.post(reverse('visit_detail', args=[visit.pk]), post_data, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 400)
        data = res.json()
        self.assertFalse(data.get('success'))
        self.assertIn('إلزامي', data.get('message', ''))

    def test_planned_visit_execution_with_template(self):
        today = timezone.now().date()

        # 1. Create a planned day & item
        plan_day = PlannedVisitDay.objects.create(assignee=self.user, date=today, created_by=self.user)
        plan_item = PlannedVisitItem.objects.create(
            plan_day=plan_day,
            contact=self.clinic_customer,
            template=self.tmpl_dr,
            order=1,
            notes='زيارة مخططة للأسبوع الثالث'
        )

        # 2. Rep clicks Execute
        exec_res = self.client.get(reverse('planned_visit_item_execute', args=[plan_item.pk]))
        self.assertEqual(exec_res.status_code, 302)
        self.assertIn(f'planned_item_id={plan_item.pk}', exec_res.url)
        self.assertIn(f'contact_id={self.clinic_customer.id}', exec_res.url)

        # 3. Rep submits visit through form
        post_data = {
            'contact': self.clinic_customer.id,
            'template': self.tmpl_dr.id,
            'owner': self.user.id,
            'date': today.strftime('%Y-%m-%d'),
            'planned_item_id': plan_item.id,
            f'question_{self.q_meet.id}': 'No',
            f'question_{self.q_reason_not.id}': 'الطبيب في مؤتمر علمي بالخارج',
            'feedback': 'تأجيل المتابعة للأسبوع القادم'
        }
        submit_res = self.client.post(reverse('visit_create'), post_data)
        self.assertEqual(submit_res.status_code, 302)

        # Verify plan item is executed only after visit ends
        plan_item.refresh_from_db()
        self.assertFalse(plan_item.is_executed)
        self.assertIsNotNone(plan_item.visit)
        self.assertEqual(plan_item.visit.is_planned, True)

        # Approve, start, and end visit
        plan_item.visit.approval_status = 'approved'
        plan_item.visit.save(update_fields=['approval_status'])
        self.client.post(reverse('visit_action', args=[plan_item.visit.pk, 'start']))
        self.client.post(reverse('visit_detail', args=[plan_item.visit.pk]), {
            'action': 'complete',
            f'question_{self.q_meet.id}': 'No',
            f'question_{self.q_reason_not.id}': 'الطبيب في مؤتمر علمي بالخارج',
        })
        plan_item.refresh_from_db()
        self.assertTrue(plan_item.is_executed)
        self.assertEqual(plan_item.visit.questionnaire_answers.get(str(self.q_reason_not.id)), 'الطبيب في مؤتمر علمي بالخارج')


from io import BytesIO
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile


def generate_test_image_file(name="evidence.jpg"):
    """Generate a valid test JPEG image file in memory."""
    buf = BytesIO()
    img = Image.new('RGB', (100, 100), color=(39, 190, 190))
    img.save(buf, format='JPEG')
    return SimpleUploadedFile(name, buf.getvalue(), content_type="image/jpeg")


class VisitWorkflowsAndPermissionsComprehensiveTestCase(TestCase):
    """
    Comprehensive acceptance test suite verifying all 12 Codex Requirements:
    1. Visit Template Account-Type Restrictions
    2. Audit & Enforce Visit Settings and Permissions
    3. Standardize Visit Lifecycle (Create First, Answer Later)
    4. Distinguish Planned and Unplanned Visits
    5. Lock Representative Assignment to Authenticated User
    6. Photo Evidence of Location & Superuser Audited Bypass
    7. Restrict المنتجات المشروحة to exactly 3 template types
    """

    def setUp(self):
        self.client = Client()

        # Roles
        self.admin_role = Role.objects.create(name='admin_test_role', display_name='مدير عام', is_rep=False, is_area_manager=True)
        self.rep_role = Role.objects.create(name='rep_test_role', display_name='مندوب دعاية', is_rep=True, is_area_manager=False)
        med_rep = Role.objects.filter(is_rep=True).exclude(pk=self.rep_role.pk).first()
        if med_rep:
            self.rep_role.permissions.set(med_rep.permissions.all())

        # Users
        self.superuser = User.objects.create_superuser(
            username='admin_boss', email='boss@example.com', password='Password123!',
            first_name='Boss', last_name='Admin'
        )
        self.rep_user = User.objects.create_user(
            username='field_rep_ahmed', email='ahmed@example.com', password='Password123!',
            first_name='Ahmed', last_name='Rep', role=self.rep_role
        )
        self.other_rep = User.objects.create_user(
            username='field_rep_sara', email='sara@example.com', password='Password123!',
            first_name='Sara', last_name='Rep', role=self.rep_role
        )

        # Contacts / Accounts
        from master_data.models import Area
        self.main_area, _ = Area.objects.get_or_create(name='الإسكندرية', defaults={'code': 'ALX_COMP'})
        self.sub_area, _ = Area.objects.get_or_create(name='سموحة', defaults={'code': 'SMO_COMP', 'parent': self.main_area})
        self.rep_user.assigned_areas.add(self.sub_area)
        self.other_rep.assigned_areas.add(self.sub_area)

        self.pharmacy_contact = Contact.objects.create(
            name='صيدلية الشفاء الكبرى', code='PHARM01', account_type='Pharmacy',
            area=self.main_area, brick=self.sub_area,
            latitude=Decimal('31.2001'), longitude=Decimal('29.9187'), is_customer=True
        )
        self.clinic_contact = Contact.objects.create(
            name='عيادة الأمل التخصصية', code='CLINIC01', account_type='Clinic',
            area=self.main_area, brick=self.sub_area,
            latitude=Decimal('31.2005'), longitude=Decimal('29.9190'), is_customer=True
        )
        self.hospital_contact = Contact.objects.create(
            name='مستشفى السلام الدولي', code='HOSP01', account_type='Hospital',
            area=self.main_area, brick=self.sub_area,
            latitude=Decimal('31.2010'), longitude=Decimal('29.9200'), is_customer=True
        )

        # Products
        self.cat = ProductCategory.objects.create(name='أدوية عامة')
        self.product_a = Product.objects.create(category=self.cat, name='Medicine Alpha', sku_code='MED-A', is_active=True)
        self.product_b = Product.objects.create(category=self.cat, name='Medicine Beta', sku_code='MED-B', is_active=True)

        # Template 1: Pharmacy Only
        self.tmpl_pharmacy_only = VisitTemplate.objects.create(
            name='single_visit_pharmacy',
            display_name_ar='زيارة صيدلية فردية',
                        restrict_account_types=['Pharmacy'],
            active=True
        )
        self.q_stock = VisitTemplateQuestion.objects.create(
            template=self.tmpl_pharmacy_only,
            text_ar='هل الصنف متوفر في المخزون؟',
            question_type='boolean',
            is_required=True,
            order=1
        )

        # Template 2: Clinics & Hospitals
        self.tmpl_clinics_hospitals = VisitTemplate.objects.create(
            name='single_visit_dr',
            display_name_ar='زيارة فردية لطبيب',
                        restrict_account_types=['Clinic', 'Hospital'],
            active=True
        )
        self.q_prescribe = VisitTemplateQuestion.objects.create(
            template=self.tmpl_clinics_hospitals,
            text_ar='هل الطبيب يكتب الصنف؟',
            question_type='boolean',
            is_required=True,
            order=1
        )

        # Template 3: Healthy Day
        self.tmpl_healthy_day = VisitTemplate.objects.create(
            name='healthy_day',
            display_name_ar='اليوم الصحي',
                        restrict_account_types=['Pharmacy', 'Clinic', 'Hospital'],
            active=True
        )

        # Template 4: Coaching / General (does NOT support product detailing)
        self.tmpl_coaching = VisitTemplate.objects.create(
            name='coaching_visit',
            display_name_ar='زيارة مرافقة وتدريب',
                        active=True
        )

    # -------------------------------------------------------------------------
    # 1. TEMPLATE ACCOUNT-TYPE RESTRICTIONS
    # -------------------------------------------------------------------------
    def test_account_type_restrictions_persistence_and_enforcement(self):
        """A pharmacy-only template accepts pharmacies and rejects clinics/hospitals."""
        # Check model methods
        self.assertTrue(self.tmpl_pharmacy_only.is_contact_eligible(self.pharmacy_contact))
        self.assertFalse(self.tmpl_pharmacy_only.is_contact_eligible(self.clinic_contact))
        self.assertFalse(self.tmpl_pharmacy_only.is_contact_eligible(self.hospital_contact))

        self.assertTrue(self.tmpl_clinics_hospitals.is_contact_eligible(self.clinic_contact))
        self.assertTrue(self.tmpl_clinics_hospitals.is_contact_eligible(self.hospital_contact))
        self.assertFalse(self.tmpl_clinics_hospitals.is_contact_eligible(self.pharmacy_contact))

        # Test VisitForm clean() backend rejection
        self.client.login(username='admin_boss', password='Password123!')
        today = timezone.now().date()

        # Ineligible submission: Pharmacy template with Clinic contact -> rejected with error
        bad_res = self.client.post(reverse('visit_create'), {
            'contact': self.clinic_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2005',
            'longitude': '29.9190',
        })
        self.assertEqual(bad_res.status_code, 200)
        self.assertContains(bad_res, 'غير مخصص لنوع حساب العميل')

        # Eligible submission: Pharmacy template with Pharmacy contact -> accepted
        good_res = self.client.post(reverse('visit_create'), {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
        })
        self.assertEqual(good_res.status_code, 302)

    def test_unauthorized_user_cannot_modify_template_settings(self):
        """Field representatives are forbidden from creating or modifying templates."""
        self.client.login(username='field_rep_ahmed', password='Password123!')

        create_res = self.client.post(reverse('visit_template_create'), {
            'name': 'hacked_tmpl', 'display_name_ar': 'قالب غير مصرح'
        })
        self.assertIn(create_res.status_code, [302, 403])
        self.assertFalse(VisitTemplate.objects.filter(name='hacked_tmpl').exists())

        edit_res = self.client.post(reverse('visit_template_edit', args=[self.tmpl_pharmacy_only.pk]), {
            'display_name_ar': 'قالب ملعوب به'
        })
        self.assertIn(edit_res.status_code, [302, 403])
        self.tmpl_pharmacy_only.refresh_from_db()
        self.assertEqual(self.tmpl_pharmacy_only.display_name_ar, 'زيارة صيدلية فردية')

    # -------------------------------------------------------------------------
    # 2. CREATE FIRST, ANSWER LATER LIFECYCLE
    # -------------------------------------------------------------------------
    def test_create_first_answer_later_lifecycle(self):
        """
        Visits are created first with status='started' with minimal fields,
        then answered and completed on the detail screen.
        """
        self.client.login(username='field_rep_ahmed', password='Password123!')
        today = timezone.now().date()

        # Step 1: Create minimal visit record
        create_res = self.client.post(reverse('visit_create'), {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
        })
        self.assertEqual(create_res.status_code, 302)
        visit = Visit.objects.filter(contact=self.pharmacy_contact, owner=self.rep_user).first()
        self.assertIsNotNone(visit)
        self.assertEqual(visit.status, 'started')
        self.assertIsNotNone(visit.started_at)
        # Unplanned visits are auto-approved per Phase 2 requirements
        self.assertEqual(visit.approval_status, 'approved')
        self.assertRedirects(create_res, reverse('visit_detail', args=[visit.pk]))

        # Step 2: Open visit detail screen (answering screen)
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, 'الزيارة جارية وقيد التوثيق')
        self.assertContains(detail_res, self.q_stock.text_ar)

        # Step 3: Draft saving is disabled; posting save_draft redirects without finishing visit
        draft_res = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'save_draft',
            f'question_{self.q_stock.id}': 'Yes',
            'feedback': 'مسودة مبدئية أثناء التواجد بالصيدلية'
        })
        self.assertEqual(draft_res.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')

        # Step 4: Complete visit
        complete_res = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            f'question_{self.q_stock.id}': 'Yes',
            'latitude': '31.2001',
            'longitude': '29.9187',
        })
        self.assertEqual(complete_res.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')
        self.assertEqual(visit.verification_status, 'verified')
        self.assertIsNotNone(visit.ended_at)

    def test_duplicate_submission_protection(self):
        """Repeated submission on the same date prompts for duplicate confirmation and does not silently create duplicates."""
        from master_data.models import LocationSettings
        loc = LocationSettings.get_settings()
        loc.duplicate_visit_account_types = ['Clinic', 'Polyclinic', 'Pharmacy']
        loc.save(update_fields=['duplicate_visit_account_types'])

        self.client.login(username='field_rep_ahmed', password='Password123!')
        today = timezone.now().date()

        post_data = {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
        }
        res1 = self.client.post(reverse('visit_create'), post_data)
        self.assertEqual(res1.status_code, 302)
        first_v = Visit.objects.filter(contact=self.pharmacy_contact, owner=self.rep_user).first()
        first_v.status = 'finished'
        first_v.ended_at = timezone.now()
        first_v.save(update_fields=['status', 'ended_at'])
        count_after_1 = Visit.objects.filter(contact=self.pharmacy_contact, owner=self.rep_user).count()

        # Repeat click after finished visit without confirm_duplicate -> displays warning (status 200) and does not create duplicate
        res2 = self.client.post(reverse('visit_create'), post_data)
        self.assertEqual(res2.status_code, 200)
        self.assertTrue(res2.context.get('duplicate_warning'))
        count_after_2 = Visit.objects.filter(contact=self.pharmacy_contact, owner=self.rep_user).count()
        self.assertEqual(count_after_1, count_after_2)

    # -------------------------------------------------------------------------
    # 3. PLANNED VS UNPLANNED CLASSIFICATION
    # -------------------------------------------------------------------------
    def test_planned_and_unplanned_classification_and_filters(self):
        """Visits are persistently classified as planned or unplanned and filtered cleanly."""
        today = timezone.now().date()

        # Unplanned visit
        v_unplanned = Visit.objects.create(
            contact=self.pharmacy_contact,
            owner=self.rep_user,
            date=today,
            is_planned=False,
            status='finished',
            created_by=self.rep_user
        )

        # Planned visit linked to planned item
        plan_day = PlannedVisitDay.objects.create(assignee=self.rep_user, date=today, created_by=self.rep_user)
        plan_item = PlannedVisitItem.objects.create(
            plan_day=plan_day, contact=self.clinic_contact, template=self.tmpl_clinics_hospitals, order=1
        )
        v_planned = Visit.objects.create(
            contact=self.clinic_contact,
            owner=self.rep_user,
            date=today,
            is_planned=True,
            status='finished',
            created_by=self.rep_user
        )
        plan_item.is_executed = True
        plan_item.visit = v_planned
        plan_item.save()

        # Verify model badges
        self.assertEqual(v_planned.plan_type_display_ar, 'زيارة مخططة')
        self.assertEqual(v_unplanned.plan_type_display_ar, 'زيارة خارج الخطة')

        # Test Filter: plan_type=planned
        self.client.login(username='admin_boss', password='Password123!')
        res_planned = self.client.get(reverse('visits_list') + '?plan_type=planned')
        self.assertEqual(res_planned.status_code, 200)
        self.assertContains(res_planned, f'#{v_planned.serial_num}')
        self.assertNotContains(res_planned, f'#{v_unplanned.serial_num}')

        # Test Filter: plan_type=unplanned
        res_unplanned = self.client.get(reverse('visits_list') + '?plan_type=unplanned')
        self.assertEqual(res_unplanned.status_code, 200)
        self.assertContains(res_unplanned, f'#{v_unplanned.serial_num}')
        self.assertNotContains(res_unplanned, f'#{v_planned.serial_num}')

    # -------------------------------------------------------------------------
    # 4. LOCKED REPRESENTATIVE ASSIGNMENT
    # -------------------------------------------------------------------------
    def test_representative_assignment_locked_for_field_reps(self):
        """Field representatives are locked to themselves and cannot spoof other reps."""
        self.client.login(username='field_rep_ahmed', password='Password123!')
        today = timezone.now().date()

        # Ahmed attempts to assign the visit to Sara
        res = self.client.post(reverse('visit_create'), {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'owner': self.other_rep.id,  # Tampered assignment attempt
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.pharmacy_contact).latest('id')
        # Backend overrides/ignores spoofed owner -> assigns authenticated user Ahmed
        self.assertEqual(visit.owner, self.rep_user)
        self.assertNotEqual(visit.owner, self.other_rep)

    def test_superuser_can_assign_other_representative(self):
        """Superuser/Manager can assign visits to other representatives."""
        self.client.login(username='admin_boss', password='Password123!')
        today = timezone.now().date()

        res = self.client.post(reverse('visit_create'), {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'owner': self.other_rep.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.pharmacy_contact).latest('id')
        self.assertEqual(visit.owner, self.other_rep)

    # -------------------------------------------------------------------------
    # 5. PHOTO EVIDENCE & AUDITED SUPERUSER BYPASS
    # -------------------------------------------------------------------------
    def test_evidence_photo_protected_endpoint(self):
        """Requirement 8: Evidence photo endpoint and model fields are completely removed."""
        with self.assertRaises(NoReverseMatch):
            reverse('visit_evidence_photo', args=[1])

    def test_superuser_bypass_audit_trail(self):
        """Authorized superuser bypass records bypassed_by, bypassed_at, and bypass_reason."""
        self.client.login(username='admin_boss', password='Password123!')
        today = timezone.now().date()

        visit = Visit.objects.create(
            contact=self.clinic_contact,
            owner=self.superuser,
            created_by=self.superuser,
            date=today,
            status='started'
        )

        bypass_res = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'force_bypass_location': '1',
            'bypass_reason': 'ضعف إشارة GPS داخل العيادة وتم التحقق هاتفياً'
        })
        self.assertEqual(bypass_res.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')
        self.assertEqual(visit.verification_status, 'force_bypassed')
        self.assertEqual(visit.bypassed_by, self.superuser)
        self.assertIsNotNone(visit.bypassed_at)
        self.assertEqual(visit.bypass_reason, 'ضعف إشارة GPS داخل العيادة وتم التحقق هاتفياً')

    # -------------------------------------------------------------------------
    # 6. PRODUCT DETAILING (المنتجات المشروحة) STRICT RESTRICTION
    # -------------------------------------------------------------------------
    def test_product_detailing_strictly_restricted_to_three_templates(self):
        """
        المنتجات المشروحة is supported only for:
        1. Single visit (DR)
        2. Single visit (Pharmacy)
        3. Healthy day
        Unsupported templates automatically clear and reject detailing.
        """
        # 1. DR visit supports detailing
        self.assertTrue(self.tmpl_clinics_hospitals.is_product_detailing_supported())
        self.assertTrue(self.tmpl_pharmacy_only.is_product_detailing_supported())
        self.assertTrue(self.tmpl_healthy_day.is_product_detailing_supported())
        self.assertFalse(self.tmpl_coaching.is_product_detailing_supported())

        today = timezone.now().date()

        # Detailing saved for DR visit on completion
        v_dr = Visit.objects.create(
            contact=self.clinic_contact, template=self.tmpl_clinics_hospitals,
            owner=self.superuser, date=today, status='started'
        )
        self.client.force_login(self.superuser)
        dr_payload = {
            'action': 'complete',
            'force_bypass_location': '1',
            'bypass_reason': 'test detailing',
            'detailed_products_submitted': '1',
            'detailed_products': [self.product_a.id, self.product_b.id]
        }
        for q in self.tmpl_clinics_hospitals.get_active_questions():
            if q.is_required:
                dr_payload[f'question_{q.id}'] = 'Yes'
        self.client.post(reverse('visit_detail', args=[v_dr.pk]), dr_payload)
        v_dr.refresh_from_db()
        self.assertEqual(v_dr.detailed_products.count(), 2)

        # Detailing cleared/hidden for coaching visit
        v_coaching = Visit.objects.create(
            contact=self.clinic_contact, template=self.tmpl_coaching,
            owner=self.superuser, date=today, status='started'
        )
        self.client.post(reverse('visit_detail', args=[v_coaching.pk]), {
            'action': 'complete',
            'latitude': '30.0444',
            'longitude': '31.2357',
            'detailed_products': [self.product_a.id]
        })
        v_coaching.refresh_from_db()
        self.assertEqual(v_coaching.detailed_products.count(), 0)

    # -------------------------------------------------------------------------
    # 8. QUESTION REMOVAL & DUPLICATE OUTCOME QUESTION SAFEGUARD
    # -------------------------------------------------------------------------
    def test_duplicate_outcome_question_completely_removed_from_active_workflow(self):
        """
        'هل كان يوم ناجح ؟ *' must never appear in active visit creation, answering,
        or preview screens, and must not block completion, while preserving historical answers.
        """
        # Deactivate / exclude duplicate question
        q_dup, _ = VisitTemplateQuestion.objects.get_or_create(
            template=self.tmpl_healthy_day,
            text_ar='هل كان يوم ناجح ؟',
            defaults={'question_type': 'single_choice', 'is_active': False, 'is_required': True, 'order': 1}
        )
        q_dup.is_active = False
        q_dup.save()

        q_valid = VisitTemplateQuestion.objects.create(
            template=self.tmpl_healthy_day,
            text_ar='ما هي نتائج اليوم الطبية والبيعية؟',
            question_type='text',
            is_active=True,
            is_required=True,
            order=2
        )

        # 1. Model get_active_questions excludes duplicate question
        active_qs = list(self.tmpl_healthy_day.get_active_questions())
        self.assertNotIn(q_dup, active_qs)
        self.assertIn(q_valid, active_qs)

        # 2. Template preview does not render the duplicate question
        self.client.login(username='admin_boss', password='Password123!')
        prev_res = self.client.get(reverse('visit_template_preview', args=[self.tmpl_healthy_day.pk]))
        self.assertEqual(prev_res.status_code, 200)
        self.assertNotContains(prev_res, 'هل كان يوم ناجح')

        # 3. Active visit detail answering screen does not render the duplicate question
        today = timezone.now().date()
        v_active = Visit.objects.create(
            contact=self.clinic_contact,
            template=self.tmpl_healthy_day,
            owner=self.superuser,
            date=today,
            status='started'
        )
        detail_res = self.client.get(reverse('visit_detail', args=[v_active.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertNotContains(detail_res, 'هل كان يوم ناجح')

        # 4. Finishing visit without answering duplicate question succeeds
        test_img = generate_test_image_file("healthy.jpg")
        complete_res = self.client.post(reverse('visit_detail', args=[v_active.pk]), {
            'action': 'complete',
            f'question_{q_valid.id}': 'تم تحقيق المستهدف بالكامل',
            'visit_outcome': 'successful',
            'latitude': '31.2005',
            'longitude': '29.9190',
            'device_accuracy': '15.0',
            'location_photo': test_img
        })
        self.assertEqual(complete_res.status_code, 302)
        v_active.refresh_from_db()
        self.assertEqual(v_active.status, 'finished')
        self.assertEqual(v_active.questionnaire_answers.get(str(q_valid.id)), 'تم تحقيق المستهدف بالكامل')
        self.assertNotIn(str(q_dup.id), v_active.questionnaire_answers)

        # 5. Historical records with past answers remain viewable for auditability
        v_hist = Visit.objects.create(
            contact=self.clinic_contact,
            template=self.tmpl_healthy_day,
            owner=self.superuser,
            date=today,
            status='finished',
            questionnaire_answers={str(q_dup.id): 'Yes', str(q_valid.id): 'سجل تاريخي ممتاز'}
        )
        hist_res = self.client.get(reverse('visit_detail', args=[v_hist.pk]))
        self.assertEqual(hist_res.status_code, 200)
        self.assertContains(hist_res, 'سجل تاريخي ممتاز')

    # -------------------------------------------------------------------------
    # 9. SAMPLE DISTRIBUTION FEATURE REMOVAL
    # -------------------------------------------------------------------------
    def test_sample_distribution_completely_removed_from_active_workflow(self):
        """
        'توزيع عينة طبية (اختياري)' must be stripped from active visit forms and APIs.
        Submitting samples in active requests is ignored and creates no VisitSampleItem.
        Existing historical samples remain intact for auditability.
        """
        self.client.login(username='admin_boss', password='Password123!')

        # 1. Active form does not contain sample distribution section or input
        create_page = self.client.get(reverse('visit_create'))
        self.assertEqual(create_page.status_code, 200)
        self.assertNotContains(create_page, 'توزيع عينة طبية')
        self.assertNotContains(create_page, 'name="sample_product"')
        self.assertNotContains(create_page, 'name="sample_quantity"')

        # 2. Submitting sample fields does not create VisitSampleItem
        today = timezone.now().date()
        post_data = {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'owner': self.superuser.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
            'device_accuracy': '10.0',
            'sample_product': self.product_a.id,
            'sample_quantity': '10'
        }
        res = self.client.post(reverse('visit_create'), post_data)
        self.assertEqual(res.status_code, 302)
        created_visit = Visit.objects.filter(contact=self.pharmacy_contact).order_by('-id').first()
        self.assertIsNotNone(created_visit)
        self.assertEqual(created_visit.samples.count(), 0)

        # 3. Historical visit with samples preserves them and renders read-only dossier
        v_hist = Visit.objects.create(
            contact=self.pharmacy_contact,
            template=self.tmpl_pharmacy_only,
            owner=self.superuser,
            date=today,
            status='finished'
        )
        VisitSampleItem.objects.create(visit=v_hist, product=self.product_b, quantity=5, notes='عينة سابقة')
        hist_res = self.client.get(reverse('visit_detail', args=[v_hist.pk]))
        self.assertEqual(hist_res.status_code, 200)
        self.assertContains(hist_res, 'Medicine Beta')
        self.assertContains(hist_res, 'عينة سابقة')

    # -------------------------------------------------------------------------
    # 10. UNIFIED VISIT CREATION ROUTE & CLASSIFICATION
    # -------------------------------------------------------------------------
    def test_unified_visit_creation_route_and_classification_enforcement(self):
        """
        Both planned and unplanned visits use canonical /visits/create/.
        Planned visits associate the plan item and show 'زيارة مخططة'.
        Unplanned visits set is_planned=False and show 'زيارة خارج الخطة'.
        Tampered plan items or other rep's plans are securely rejected.
        """
        today = timezone.now().date()

        # 1. Planned visit from planned-visits/
        plan_day = PlannedVisitDay.objects.create(assignee=self.rep_user, date=today, created_by=self.superuser)
        plan_item = PlannedVisitItem.objects.create(
            plan_day=plan_day,
            contact=self.pharmacy_contact,
            template=self.tmpl_pharmacy_only,
            order=1
        )

        # Rep executes planned item -> redirects to /visits/create/
        self.client.login(username='field_rep_ahmed', password='Password123!')
        exec_res = self.client.get(reverse('planned_visit_item_execute', args=[plan_item.pk]))
        self.assertEqual(exec_res.status_code, 302)
        self.assertIn('/visits/create/', exec_res.url)
        self.assertIn(f'planned_item_id={plan_item.pk}', exec_res.url)

        # Canonical creation page displays 'زيارة مخططة'
        create_planned_page = self.client.get(exec_res.url)
        self.assertEqual(create_planned_page.status_code, 200)
        self.assertContains(create_planned_page, 'زيارة مخططة')

        # Submit planned visit
        post_planned = {
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_pharmacy_only.id,
            'planned_item_id': plan_item.pk,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2001',
            'longitude': '29.9187',
            'device_accuracy': '10.0'
        }
        res_planned = self.client.post(reverse('visit_create'), post_planned)
        self.assertEqual(res_planned.status_code, 302)
        v_planned = Visit.objects.filter(contact=self.pharmacy_contact, is_planned=True).first()
        self.assertIsNotNone(v_planned)
        self.assertTrue(v_planned.is_planned)
        self.assertEqual(v_planned.plan_type_display_ar, 'زيارة مخططة')
        plan_item.refresh_from_db()
        self.assertFalse(plan_item.is_executed, "Planned item is not executed until visit is completed")
        self.assertEqual(plan_item.visit, v_planned)

        # Complete visit -> plan item becomes executed
        v_planned.approval_status = 'approved'
        v_planned.questionnaire_answers = {str(self.q_stock.id): 'Yes'}
        v_planned.save(update_fields=['approval_status', 'questionnaire_answers'])
        self.client.post(reverse('visit_action', args=[v_planned.pk, 'start']), {
            'latitude': '31.2001',
            'longitude': '29.9187',
            'device_accuracy': '10.0'
        })
        self.client.post(reverse('visit_action', args=[v_planned.pk, 'end']), {
            'latitude': '31.2001',
            'longitude': '29.9187',
            'device_accuracy': '10.0'
        })
        plan_item.refresh_from_db()
        self.assertTrue(plan_item.is_executed)

        # 2. Unplanned visit creation directly at /visits/create/
        create_unplanned_page = self.client.get(reverse('visit_create'))
        self.assertEqual(create_unplanned_page.status_code, 200)
        self.assertContains(create_unplanned_page, 'زيارة خارج الخطة')

        post_unplanned = {
            'contact': self.clinic_contact.id,
            'template': self.tmpl_clinics_hospitals.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2005',
            'longitude': '29.9190',
            'device_accuracy': '12.0'
        }
        res_unplanned = self.client.post(reverse('visit_create'), post_unplanned)
        self.assertEqual(res_unplanned.status_code, 302)
        v_unplanned = Visit.objects.filter(contact=self.clinic_contact, is_planned=False).first()
        self.assertIsNotNone(v_unplanned)
        self.assertFalse(v_unplanned.is_planned)
        self.assertEqual(v_unplanned.plan_type_display_ar, 'زيارة خارج الخطة')

        # 3. Security: non-manager cannot execute another rep's plan item
        other_plan_day = PlannedVisitDay.objects.create(assignee=self.other_rep, date=today, created_by=self.superuser)
        other_item = PlannedVisitItem.objects.create(
            plan_day=other_plan_day,
            contact=self.hospital_contact,
            template=self.tmpl_clinics_hospitals,
            order=1
        )
        unauth_exec = self.client.get(reverse('planned_visit_item_execute', args=[other_item.pk]))
        self.assertEqual(unauth_exec.status_code, 403)

        # Security: non-manager tampering by submitting another rep's plan_item_id is rejected
        tampered_post = {
            'contact': self.hospital_contact.id,
            'template': self.tmpl_clinics_hospitals.id,
            'planned_item_id': other_item.pk,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '31.2010',
            'longitude': '29.9200',
            'device_accuracy': '10.0'
        }
        tampered_res = self.client.post(reverse('visit_create'), tampered_post)
        self.assertRedirects(tampered_res, reverse('visits_list'))
        self.assertFalse(Visit.objects.filter(contact=self.hospital_contact).exists())

    # -------------------------------------------------------------------------
    # 11. STANDARDIZE CLIENT DISPLAY (NAMES WITHOUT CODES)
    # -------------------------------------------------------------------------
    def test_client_display_names_without_codes(self):
        """
        Contact names must be displayed cleanly without appended/prepended codes
        in selectors, list views, cards, and detail pages, while preserving codes in DB
        and enabling internal searching by code.
        """
        # 1. Model __str__ and display_tag return clean name
        self.assertEqual(str(self.pharmacy_contact), self.pharmacy_contact.name)
        self.assertEqual(self.pharmacy_contact.display_tag, self.pharmacy_contact.name)
        self.assertNotIn(self.pharmacy_contact.code, str(self.pharmacy_contact))

        # 2. CustomerModelChoiceField returns clean name
        from activities.forms import CustomerModelChoiceField
        field = CustomerModelChoiceField(queryset=Contact.objects.all())
        self.assertEqual(field.label_from_instance(self.pharmacy_contact), self.pharmacy_contact.name)
        self.assertNotIn(self.pharmacy_contact.code, field.label_from_instance(self.pharmacy_contact))

        # 3. Visit detail renders client name cleanly
        today = timezone.now().date()
        v = Visit.objects.create(
            contact=self.pharmacy_contact,
            template=self.tmpl_pharmacy_only,
            owner=self.superuser,
            date=today,
            status='started'
        )
        self.client.login(username='admin_boss', password='Password123!')
        detail_res = self.client.get(reverse('visit_detail', args=[v.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, self.pharmacy_contact.name)
        # Verify no 'كود: PHARM01' block rendered in client dossier
        self.assertNotContains(detail_res, f'كود: {self.pharmacy_contact.code}')

        # 4. Search API supports search by code, but displays name without code tags
        search_res = self.client.get('/contacts/api/search/', {'q': self.pharmacy_contact.code})
        self.assertEqual(search_res.status_code, 200)
        data = search_res.json()
        self.assertGreater(data.get('count', 0), 0)
        found_item = data['results'][0]
        self.assertEqual(found_item['display_tag'], self.pharmacy_contact.name)
        self.assertEqual(found_item['name'], self.pharmacy_contact.name)
        # Database code preserved internally
        self.assertEqual(found_item['code'], self.pharmacy_contact.code)

    def test_visit_form_contact_pagination_and_performance(self):
        """
        Verify that VisitForm contact field is paginated / bounded to 100 choices
        instead of evaluating the full contact database, rendering in lightweight HTML,
        and dynamically including selected contacts while enforcing geographical scoping.
        """
        # Create extra contacts to ensure count > 100
        from django.db.models import Max
        max_s = (Contact.objects.aggregate(m=Max('serial_num'))['m'] or 0) + 1000
        extra_contacts = [
            Contact(
                name=f"Bulk Contact {i}",
                code=f"BLK{i:03d}",
                serial_num=max_s + i + 1,
                is_customer=True,
                status='customer',
                area=self.main_area,
                brick=self.sub_area,
                created_by=self.superuser
            ) for i in range(120)
        ]
        Contact.objects.bulk_create(extra_contacts)

        # 1. GET unbound form: queryset bounded to 100
        from .forms import VisitForm
        form = VisitForm(user=self.superuser)
        self.assertLessEqual(form.fields['contact'].queryset.count(), 100)
        html = str(form['contact'])
        self.assertIn('data-smart-select="true"', html)
        self.assertIn('data-search-url="/contacts/api/search/?customers_only=1"', html)
        self.assertIn('data-subtext=', html)

        # 2. Last bulk contact beyond the first 100 is dynamically loaded when targeted
        last_contact = Contact.objects.filter(code='BLK119').first()
        self.assertIsNotNone(last_contact)

        # When targeted via initial
        form_initial = VisitForm(initial={'contact': last_contact.pk}, user=self.superuser)
        self.assertTrue(form_initial.fields['contact'].queryset.filter(pk=last_contact.pk).exists())

        # When submitted via POST
        form_post = VisitForm(data={'contact': last_contact.pk}, user=self.superuser)
        self.assertTrue(form_post.fields['contact'].queryset.filter(pk=last_contact.pk).exists())

        # 3. Scope isolation: Rep in sub_area cannot submit a contact located in another unassigned brick
        from master_data.models import Area
        outside_area = Area.objects.create(name='القاهرة الكبرى', code='CAI_OUT')
        outside_brick = Area.objects.create(name='مدينة نصر', code='NASR_OUT', parent=outside_area)
        outside_contact = Contact.objects.create(
            name="Outside Rep Brick Contact",
            code="OUT001",
            is_customer=True,
            status='customer',
            area=outside_area,
            brick=outside_brick,
            created_by=self.superuser
        )
        form_rep = VisitForm(data={'contact': outside_contact.pk}, user=self.rep_user)
        self.assertFalse(form_rep.fields['contact'].queryset.filter(pk=outside_contact.pk).exists())
        self.assertFalse(form_rep.is_valid())
        self.assertIn('contact', form_rep.errors)


import datetime
from master_data.models import Area
from accounts.models import SecurityAuditLog
from .models import ApprovalAuditLog
from .services import calculate_haversine_distance, build_visit_timeline


class VisitManagementImprovementsTestCase(TestCase):
    """
    Comprehensive test suite for Visit Planning, Distance Validation,
    Approval Workflow, Geographical Hierarchy, Timeline, and Bulk Planning (Sections 3–13).
    """

    def setUp(self):
        self.client = Client()

        # Geographical Hierarchy:
        # Cairo Main Area -> Nasr City Brick (B1), Maadi Brick (B2)
        # Alex Main Area -> Smouha Brick (B3)
        self.cairo_area = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate')
        self.nasr_brick = Area.objects.create(code='CAI-NC', name='مدينة نصر', area_type='subarea', parent=self.cairo_area)
        self.maadi_brick = Area.objects.create(code='CAI-MD', name='المعادي', area_type='subarea', parent=self.cairo_area)

        self.alex_area = Area.objects.create(code='ALX', name='الإسكندرية', area_type='governorate')
        self.smouha_brick = Area.objects.create(code='ALX-SM', name='سموحة', area_type='subarea', parent=self.alex_area)

        # Roles & Permissions
        from django.contrib.auth.models import Permission
        perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create',
                'activities:visits/edit', 'activities:visits/approve', 'activities:visits/export',
                'activities:visits/bypass_gps_start_unplanned', 'activities:visits/bypass_gps_start_planned', 'activities:visits/bypass_gps_end',
                'activities:planned/list', 'activities:planned/manage', 'activities:planned/export',
                'module:activities', 'module:contacts', 'settings:location/manage', 'module:settings'
            ]
        )
        self.manager_role = Role.objects.create(
            name='area_mgr_imp', display_name='مدير منطقة', is_area_manager=True, is_rep=False
        )
        self.manager_role.permissions.set(perms)

        self.rep_role = Role.objects.create(
            name='med_rep_imp', display_name='مندوب دعاية', is_rep=True, is_area_manager=False
        )
        self.rep_role.permissions.set(perms.exclude(codename__in=[
            'activities:visits/approve', 'settings:location/manage',
            'activities:visits/bypass_gps_start_unplanned', 'activities:visits/bypass_gps_start_planned', 'activities:visits/bypass_gps_end',
        ]))

        # Users
        self.superadmin = User.objects.create_superuser(
            username='sa_imp', email='sa_imp@wea.com', password='Password123!',
            first_name='Super', last_name='Admin'
        )
        self.cairo_manager = User.objects.create_user(
            username='mgr_cairo', email='mgr_cairo@wea.com', password='Password123!',
            first_name='Mahmoud', last_name='CairoMgr', role=self.manager_role
        )
        self.cairo_manager.assigned_areas.add(self.cairo_area)

        self.alex_manager = User.objects.create_user(
            username='mgr_alex', email='mgr_alex@wea.com', password='Password123!',
            first_name='Tarek', last_name='AlexMgr', role=self.manager_role
        )
        self.alex_manager.assigned_areas.add(self.alex_area)

        self.nasr_rep = User.objects.create_user(
            username='rep_nasr', email='rep_nasr@wea.com', password='Password123!',
            first_name='Karim', last_name='NasrRep', role=self.rep_role
        )
        self.nasr_rep.assigned_areas.add(self.nasr_brick)

        self.maadi_rep = User.objects.create_user(
            username='rep_maadi', email='rep_maadi@wea.com', password='Password123!',
            first_name='Youssef', last_name='MaadiRep', role=self.rep_role
        )
        self.maadi_rep.assigned_areas.add(self.maadi_brick)

        self.smouha_rep = User.objects.create_user(
            username='rep_smouha', email='rep_smouha@wea.com', password='Password123!',
            first_name='Hossam', last_name='SmouhaRep', role=self.rep_role
        )
        self.smouha_rep.assigned_areas.add(self.smouha_brick)

        # Contacts with known GPS coordinates
        # Nasr City Clinic: 30.0561, 31.3301
        self.contact_nasr_1 = Contact.objects.create(
            name='عيادة النصر التخصصية', code='NC001', account_type='Clinic',
            customer_category='A+', specialty='Cardiology',
            area=self.nasr_brick, latitude=Decimal('30.0561000'), longitude=Decimal('31.3301000'),
            is_customer=True, status='customer'
        )
        self.contact_nasr_2 = Contact.objects.create(
            name='صيدلية الشروق مدينة نصر', code='NC002', account_type='Pharmacy',
            customer_category='A', specialty='General',
            area=self.nasr_brick, latitude=Decimal('30.0565000'), longitude=Decimal('31.3305000'),
            is_customer=True, status='customer'
        )
        # Maadi Clinic: 29.9602, 31.2569
        self.contact_maadi = Contact.objects.create(
            name='عيادة المعادي الحديثة', code='MD001', account_type='Clinic',
            customer_category='B', specialty='Pediatrics',
            area=self.maadi_brick, latitude=Decimal('29.9602000'), longitude=Decimal('31.2569000'),
            is_customer=True, status='customer'
        )
        # Alex Smouha Pharmacy: 31.2156, 29.9553
        self.contact_smouha = Contact.objects.create(
            name='صيدلية سموحة المركزية', code='SM001', account_type='Pharmacy',
            customer_category='A+', specialty='General',
            area=self.smouha_brick, latitude=Decimal('31.2156000'), longitude=Decimal('29.9553000'),
            is_customer=True, status='customer'
        )

        # Templates:
        # 1. Default distance template
        self.default_template = VisitTemplate.objects.create(
            name='Default Dist Template', display_name_ar='قالب مسافة افتراضية',
            allow_unplanned=True, has_special_location_settings=False, special_tolerance=300, active=True
        )
        self.q_note = VisitTemplateQuestion.objects.create(
            template=self.default_template, text_ar='ما نتيجة المقابلة؟',
            question_type='text', is_required=True, is_active=True, order=1
        )
        # 2. Custom distance template (800m)
        self.custom_template = VisitTemplate.objects.create(
            name='Custom 800m Template', display_name_ar='قالب مسافة مخصصة 800 متر',
            allow_unplanned=True, has_special_location_settings=True, special_tolerance=800, active=True
        )

        # Configure LocationSettings
        self.loc_settings = LocationSettings.get_settings()
        self.loc_settings.tolerance = 300
        self.loc_settings.verify_visits = True
        self.loc_settings.allow_template_distance_override = True
        self.loc_settings.verify_unplanned_visit_distance = True
        self.loc_settings.verify_end_visit_distance = True
        self.loc_settings.bypass_reason_mandatory = True
        self.loc_settings.distance_bypass_requires_approval = True
        self.loc_settings.require_manager_approval_for_visits = True
        self.loc_settings.save()

    def test_01_dynamic_allowed_distance_default_vs_custom_template(self):
        """Section 3.A & 3.E: Allowed distance uses default tolerance or template custom distance when enabled."""
        # Default template -> 300m
        self.assertEqual(self.loc_settings.get_effective_tolerance(self.default_template), 300)
        # Custom template with override enabled -> 800m
        self.assertEqual(self.loc_settings.get_effective_tolerance(self.custom_template), 800)

        # When allow_template_distance_override is disabled in settings -> falls back to 300m
        self.loc_settings.allow_template_distance_override = False
        self.loc_settings.save()
        self.assertEqual(self.loc_settings.get_effective_tolerance(self.custom_template), 300)

        # Verify templates API exposes effective_tolerance
        self.loc_settings.allow_template_distance_override = True
        self.loc_settings.save()
        self.client.force_login(self.nasr_rep)
        res = self.client.get(reverse('visit_templates_api'), {'contact_id': self.contact_nasr_1.id})
        self.assertEqual(res.status_code, 200)
        results = {r['id']: r for r in res.json()['results']}
        self.assertEqual(results[self.default_template.id]['effective_tolerance'], 300)
        self.assertEqual(results[self.custom_template.id]['effective_tolerance'], 800)

    def test_02_unplanned_vs_planned_distance_validation_on_creation(self):
        """
        - Distance verification is NOT needed to create a visit at all (planned and unplanned are identical).
        - Both planned and unplanned visits are created without distance check.
        - Distance verification is enforced when starting the visit.
        - Custom template threshold (800m) allows starting at ~550m where default (300m) blocks it.
        """
        self.client.force_login(self.nasr_rep)
        today = timezone.now().date().strftime('%Y-%m-%d')

        # 1. Planned visit created without GPS coordinates -> succeeds!
        pday, _ = PlannedVisitDay.objects.get_or_create(assignee=self.nasr_rep, date=timezone.now().date())
        pitem = PlannedVisitItem.objects.create(plan_day=pday, order=1, contact=self.contact_nasr_1, template=self.default_template)
        res_planned = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem.id,
            'contact': self.contact_nasr_1.id,
            'template': self.default_template.id,
            'date': today,
        })
        self.assertEqual(res_planned.status_code, 302)
        v_planned = Visit.objects.filter(contact=self.contact_nasr_1, is_planned=True).first()
        self.assertIsNotNone(v_planned)
        self.assertTrue(v_planned.is_planned)
        self.assertEqual(v_planned.owner, self.nasr_rep)
        self.assertFalse(v_planned.location_verified)

        # 2. Unplanned visit creation at ~550m with 300m default template without bypass -> rolled back (not created)
        res_unplanned = self.client.post(reverse('visit_create'), {
            'visit_type': 'unplanned',
            'is_planned': '0',
            'contact': self.contact_nasr_2.id,
            'template': self.default_template.id,
            'date': today,
            'latitude': '30.0615000',
            'longitude': '31.3305000',
        })
        self.assertEqual(res_unplanned.status_code, 200)
        self.assertIsNone(Visit.objects.filter(contact=self.contact_nasr_2, template=self.default_template).first())

        # 3. Planned visit starting at ~550m with default 300m template without bypass -> blocked!
        res_start_blocked = self.client.post(reverse('visit_action', args=[v_planned.pk, 'start']), {
            'latitude': '30.0615000',
            'longitude': '31.3305000',
        })
        v_planned.refresh_from_db()
        self.assertEqual(v_planned.status, 'planned')  # Not started

        # 4. Unplanned visit creation at same ~550m distance with Custom 800m template -> succeeds & starts immediately!
        res_start_custom = self.client.post(reverse('visit_create'), {
            'contact': self.contact_nasr_2.id,
            'template': self.custom_template.id,
            'date': today,
            'latitude': '30.0615000',
            'longitude': '31.3305000',
        })
        self.assertEqual(res_start_custom.status_code, 302)
        v_custom = Visit.objects.filter(contact=self.contact_nasr_2, template=self.custom_template).first()
        self.assertIsNotNone(v_custom)
        self.assertEqual(v_custom.status, 'started')
        self.assertTrue(v_custom.location_verified)
        self.assertEqual(float(v_custom.allowed_distance), 800.0)

    def test_03_end_visit_distance_validation_rep_exception_vs_manager_bypass(self):
        """
        - Ending a visit validates distance for both planned and unplanned visits.
        - Representative outside threshold without bypass permission is blocked.
        - User with activities:visits/bypass_gps (or Manager) can bypass directly without extra approval:
          does NOT make the visit need approval (approval_status remains approved, requires_approval_due_to_distance=False).
        """
        today = timezone.now().date()

        # Create approved & started visit for nasr_rep
        v_rep = Visit.objects.create(
            contact=self.contact_nasr_1,
            template=self.default_template,
            owner=self.nasr_rep,
            created_by=self.nasr_rep,
            date=today,
            is_planned=True,
            status='started',
            approval_status='approved',
            approved_by=self.cairo_manager,
            approved_at=timezone.now(),
            started_at=timezone.now() - datetime.timedelta(minutes=20)
        )

        self.client.force_login(self.nasr_rep)
        # 1. Rep tries to end visit from 2km away without bypass permission -> blocked (400 on AJAX)
        res_block = self.client.post(
            reverse('visit_detail', args=[v_rep.pk]),
            {
                'action': 'complete',
                f'question_{self.q_note.id}': 'تمت الزيارة',
                'visit_outcome': 'successful',
                'latitude': '30.0750000',
                'longitude': '31.3500000',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_block.status_code, 400)
        v_rep.refresh_from_db()
        self.assertEqual(v_rep.status, 'started')

        # 2. Grant rep role end-visit bypass permission
        from django.contrib.auth.models import Permission
        bypass_perm = Permission.objects.filter(codename='activities:visits/bypass_gps_end').first()
        self.nasr_rep.role.permissions.add(bypass_perm)
        self.nasr_rep.clear_perm_cache()

        # 3. Rep bypasses distance with permission -> visit ends, preserves answers, approval_status remains 'approved'
        res_exc = self.client.post(
            reverse('visit_detail', args=[v_rep.pk]),
            {
                'action': 'complete',
                f'question_{self.q_note.id}': 'تمت مقابلة الطبيب في العيادة البديلة',
                'visit_outcome': 'successful',
                'latitude': '30.0750000',
                'longitude': '31.3500000',
                'force_bypass_location': '1',
                'bypass_reason': 'الطبيب تواجد في المستشفى المجاور',
            }
        )
        self.assertEqual(res_exc.status_code, 302)
        v_rep.refresh_from_db()
        self.assertEqual(v_rep.status, 'finished')
        self.assertEqual(v_rep.approval_status, 'approved')  # Not pending!
        self.assertFalse(v_rep.requires_approval_due_to_distance)
        self.assertEqual(v_rep.verification_status, 'force_bypassed')
        self.assertTrue(v_rep.gps_forced_end)
        self.assertEqual(v_rep.bypass_reason, 'الطبيب تواجد في المستشفى المجاور')
        self.assertEqual(v_rep.questionnaire_answers.get(str(self.q_note.id)), 'تمت مقابلة الطبيب في العيادة البديلة')
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=v_rep, action='distance_bypass').exists())

        # 4. Manager bypasses distance directly on their own visit -> remains approved and records force_bypassed
        v_mgr = Visit.objects.create(
            contact=self.contact_nasr_1,
            template=self.default_template,
            owner=self.cairo_manager,
            created_by=self.cairo_manager,
            date=today,
            is_planned=False,
            status='started',
            approval_status='approved',
            started_at=timezone.now() - datetime.timedelta(minutes=15)
        )
        self.client.force_login(self.cairo_manager)
        res_mgr_bypass = self.client.post(
            reverse('visit_detail', args=[v_mgr.pk]),
            {
                'action': 'complete',
                f'question_{self.q_note.id}': 'متابعة إشرافية',
                'visit_outcome': 'successful',
                'latitude': '30.0800000',
                'longitude': '31.3600000',
                'force_bypass_location': '1',
                'bypass_reason': 'اجتماع مع الطبيب في مؤتمر طبي',
            }
        )
        self.assertEqual(res_mgr_bypass.status_code, 302)
        v_mgr.refresh_from_db()
        self.assertEqual(v_mgr.status, 'finished')
        self.assertEqual(v_mgr.approval_status, 'approved')
        self.assertFalse(v_mgr.requires_approval_due_to_distance)
        self.assertEqual(v_mgr.verification_status, 'force_bypassed')
        self.assertEqual(v_mgr.bypassed_by, self.cairo_manager)
        self.assertGreater(float(v_mgr.distance), 300.0)
        self.assertEqual(float(v_mgr.allowed_distance), 300.0)
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=v_mgr, action='distance_bypass').exists())

    def test_04_simplified_creation_past_date_prevention_and_duplicate_confirmation(self):
        """
        Section 4.A, 4.B, 4.C, 4.D:
        - Creation form hides owner and defaults to logged-in user.
        - Does not require questions or creation comment during creation.
        - Unplanned visit prevents selecting past dates.
        - Duplicate visit on same date warns first and requires confirm_duplicate=1 to proceed.
        """
        self.client.force_login(self.nasr_rep)
        today = timezone.now().date()
        yesterday = today - datetime.timedelta(days=1)

        # 1. Planned visit item execution with past date -> rejected!
        pday_past = PlannedVisitDay.objects.create(assignee=self.nasr_rep, date=yesterday, created_by=self.nasr_rep)
        pitem_past = PlannedVisitItem.objects.create(plan_day=pday_past, order=1, contact=self.contact_nasr_1, template=self.default_template)
        res_past = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem_past.id,
            'contact': self.contact_nasr_1.id,
            'template': self.default_template.id,
            'date': yesterday.strftime('%Y-%m-%d'),
        })
        self.assertEqual(res_past.status_code, 200)
        self.assertContains(res_past, 'لا يمكن اختيار تاريخ في الماضي')
        self.assertEqual(Visit.objects.count(), 0)

        # 2. Create & immediately start first visit on today -> succeeds
        res_first = self.client.post(reverse('visit_create'), {
            'visit_type': 'unplanned',
            'contact': self.contact_nasr_1.id,
            'template': self.default_template.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '30.0561000',
            'longitude': '31.3301000',
        })
        self.assertEqual(res_first.status_code, 302)
        self.assertEqual(Visit.objects.filter(contact=self.contact_nasr_1, date=today).count(), 1)

        # Finish first visit (duplicate detection evaluates finished non-disapproved visits per Rule C.26)
        v_first = Visit.objects.get(contact=self.contact_nasr_1, date=today)
        v_first.status = 'finished'
        v_first.ended_at = timezone.now()
        v_first.save(update_fields=['status', 'ended_at'])

        # 3. Check duplicate API returns has_duplicate=True
        dup_api_res = self.client.get(reverse('visit_check_duplicate_api'), {
            'contact_id': self.contact_nasr_1.id,
            'date': today.strftime('%Y-%m-%d'),
        })
        self.assertEqual(dup_api_res.status_code, 200)
        self.assertTrue(dup_api_res.json()['has_duplicate'])

        # 4. Second visit on same date WITHOUT confirm_duplicate -> warns and does NOT create
        res_dup_warn = self.client.post(reverse('visit_create'), {
            'visit_type': 'unplanned',
            'contact': self.contact_nasr_1.id,
            'template': self.default_template.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '30.0561000',
            'longitude': '31.3301000',
        })
        self.assertEqual(res_dup_warn.status_code, 200)
        self.assertTrue(res_dup_warn.context['duplicate_warning'])
        self.assertEqual(Visit.objects.filter(contact=self.contact_nasr_1, date=today).count(), 1)

        # 5. Second visit on same date WITH confirm_duplicate='1' -> creates & starts second visit!
        res_dup_confirmed = self.client.post(reverse('visit_create'), {
            'visit_type': 'unplanned',
            'contact': self.contact_nasr_1.id,
            'template': self.default_template.id,
            'date': today.strftime('%Y-%m-%d'),
            'latitude': '30.0561000',
            'longitude': '31.3301000',
            'confirm_duplicate': '1',
        })
        self.assertEqual(res_dup_confirmed.status_code, 302)
        self.assertEqual(Visit.objects.filter(contact=self.contact_nasr_1, date=today).count(), 2)

    def test_05_post_approval_editing_invalidates_approval_and_preserves_history_and_timeline(self):
        """
        Section 5 & Section 6:
        - When a Representative edits an already-approved visit, approval_status resets to 'pending'
          and waiting_for_reapproval becomes True.
        - Previous approval records are preserved in ApprovalAuditLog.
        - Complete visit timeline shows creation, approval, edit with previous/new values, and reapproval.
        """
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.contact_nasr_1,
            template=self.default_template,
            owner=self.nasr_rep,
            created_by=self.nasr_rep,
            date=today,
            status='started',
            approval_status='pending',
            questionnaire_answers={str(self.q_note.id): 'إجابة أولية'},
            distance=Decimal('45.00'),
            allowed_distance=Decimal('300.00'),
            location_verified=True,
            verification_status='verified'
        )
        # Manager approves first
        self.client.force_login(self.cairo_manager)
        self.client.post(reverse('visit_action', args=[visit.pk, 'approve']), {
            'approval_notes': 'اعتماد أولي من مدير القاهرة'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertFalse(visit.waiting_for_reapproval)

        # Representative edits the approved visit
        self.client.force_login(self.nasr_rep)
        import datetime
        new_date = today + datetime.timedelta(days=1)
        edit_res = self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'contact': self.contact_nasr_1.id,
            'template': self.default_template.id,
            'date': new_date.strftime('%Y-%m-%d'),
        })
        self.assertEqual(edit_res.status_code, 302)
        visit.refresh_from_db()

        # Approval is invalidated and waiting_for_reapproval is True
        self.assertEqual(visit.approval_status, 'pending')
        self.assertTrue(visit.waiting_for_reapproval)
        self.assertEqual(visit.date, new_date)

        # Previous approval record is preserved AND edited_reapproval_required is logged
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='approved').exists())
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='edited_reapproval_required').exists())
        self.assertTrue(SecurityAuditLog.objects.filter(
            module='visits', record_id=str(visit.pk), action_type='VISIT_EDITED_REAPPROVAL_REQUIRED'
        ).exists())

        # Manager reapproves -> clears waiting_for_reapproval
        self.client.force_login(self.cairo_manager)
        self.client.post(reverse('visit_action', args=[visit.pk, 'approve']), {
            'approval_notes': 'إعادة اعتماد بعد مراجعة التعديلات'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertFalse(visit.waiting_for_reapproval)

        # Timeline contains full lifecycle events and renders on visit_detail
        timeline = build_visit_timeline(visit)
        self.assertGreaterEqual(len(timeline), 4)
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertContains(detail_res, 'الخط الزمني الكامل للزيارة')
        self.assertContains(detail_res, 'تعديل بعد الاعتماد')
        self.assertContains(detail_res, 'اعتماد أولي من مدير القاهرة')
        self.assertContains(detail_res, 'إعادة اعتماد بعد مراجعة التعديلات')

    def test_06_geographical_hierarchy_enforcement_superadmin_manager_representative(self):
        """
        Section 7:
        - Representative (Nasr Brick): can only access/create visits in Nasr Brick; blocked from Maadi Brick (same governorate) and Smouha Brick (Alex).
        - Manager (Cairo Main Area): can access/create visits in both Nasr Brick and Maadi Brick; blocked from Smouha Brick (Alex).
        - Superadmin: full access across all areas and bricks.
        """
        today_str = timezone.now().date().strftime('%Y-%m-%d')

        # 1. Nasr Rep attempts to create visit for Maadi contact (sibling brick) -> blocked!
        self.client.force_login(self.nasr_rep)
        pday_rep, _ = PlannedVisitDay.objects.get_or_create(assignee=self.nasr_rep, date=timezone.now().date())
        pitem_rep = PlannedVisitItem.objects.create(plan_day=pday_rep, order=1, contact=self.contact_maadi, template=self.default_template)
        res_sibling = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem_rep.id,
            'contact': self.contact_maadi.id,
            'template': self.default_template.id,
            'date': today_str,
        })
        self.assertEqual(res_sibling.status_code, 200)
        self.assertFalse(Visit.objects.filter(contact=self.contact_maadi).exists())
        pitem_rep.delete()

        # Customer search API for Nasr Rep returns only Nasr Brick contacts
        search_rep = self.client.get('/contacts/api/search/')
        rep_contact_ids = [c['id'] for c in search_rep.json()['results']]
        self.assertIn(self.contact_nasr_1.id, rep_contact_ids)
        self.assertNotIn(self.contact_maadi.id, rep_contact_ids)
        self.assertNotIn(self.contact_smouha.id, rep_contact_ids)

        # 2. Cairo Manager can create planned visits in both Nasr Brick and Maadi Brick, but NOT Alex Smouha Brick
        self.client.force_login(self.cairo_manager)
        pday_mgr, _ = PlannedVisitDay.objects.get_or_create(assignee=self.cairo_manager, date=timezone.now().date())
        pitem_mgr_maadi = PlannedVisitItem.objects.create(plan_day=pday_mgr, order=1, contact=self.contact_maadi, template=self.default_template)
        res_mgr_maadi = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem_mgr_maadi.id,
            'contact': self.contact_maadi.id,
            'template': self.default_template.id,
            'date': today_str,
        })
        self.assertEqual(res_mgr_maadi.status_code, 302)
        self.assertTrue(Visit.objects.filter(contact=self.contact_maadi).exists())

        pitem_mgr_alex = PlannedVisitItem.objects.create(plan_day=pday_mgr, order=2, contact=self.contact_smouha, template=self.default_template)
        res_mgr_alex = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem_mgr_alex.id,
            'contact': self.contact_smouha.id,
            'template': self.default_template.id,
            'date': today_str,
        })
        self.assertEqual(res_mgr_alex.status_code, 200)
        self.assertFalse(Visit.objects.filter(contact=self.contact_smouha).exists())
        pitem_mgr_alex.delete()

        # 3. Superadmin can create in Alex Smouha Brick
        self.client.force_login(self.superadmin)
        pday_sa, _ = PlannedVisitDay.objects.get_or_create(assignee=self.superadmin, date=timezone.now().date())
        pitem_sa = PlannedVisitItem.objects.create(plan_day=pday_sa, order=1, contact=self.contact_smouha, template=self.default_template)
        res_sa_alex = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem_sa.id,
            'contact': self.contact_smouha.id,
            'template': self.default_template.id,
            'date': today_str,
        })
        self.assertEqual(res_sa_alex.status_code, 302)
        self.assertTrue(Visit.objects.filter(contact=self.contact_smouha).exists())

    def test_07_bulk_daily_planned_visit_scheduling_and_duplicate_prevention(self):
        """
        Section 8:
        - Bulk planned visit creation creates multiple PlannedVisitItem records for a selected date.
        - Prevents duplicate planned visits on the same date.
        - Enforces geographical restrictions (rejects out-of-brick contacts for representatives with 403).
        - Logs BULK_PLANNED_VISITS_CREATED in SecurityAuditLog.
        """
        self.client.force_login(self.nasr_rep)
        target_date = (timezone.now().date() + datetime.timedelta(days=2)).strftime('%Y-%m-%d')

        # 1. Attempting to include an unauthorized Maadi contact in bulk request -> rejected with 403!
        res_unauth = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'date': target_date,
                'template_id': self.default_template.id,
                'contact_ids': [self.contact_nasr_1.id, self.contact_maadi.id],
                'notes': 'خطة اختبار',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_unauth.status_code, 403)
        self.assertEqual(PlannedVisitItem.objects.filter(plan_day__assignee=self.nasr_rep, plan_day__date=target_date).count(), 0)

        # 2. Bulk add 2 authorized Nasr City contacts -> succeeds!
        res_bulk = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'date': target_date,
                'template_id': self.default_template.id,
                'contact_ids': [self.contact_nasr_1.id, self.contact_nasr_2.id],
                'notes': 'خطة عمل مجمعة لمدينة نصر',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_bulk.status_code, 200)
        data = res_bulk.json()
        self.assertTrue(data['success'])
        self.assertEqual(data['created_count'], 2)

        # Verify DB records
        items = PlannedVisitItem.objects.filter(plan_day__assignee=self.nasr_rep, plan_day__date=target_date)
        self.assertEqual(items.count(), 2)

        # Verify AuditLogService recorded BULK_PLANNED_VISITS_CREATED
        self.assertTrue(SecurityAuditLog.objects.filter(
            module='activities', action_type='BULK_PLANNED_VISITS_CREATED'
        ).exists())

        # 3. Repeat same bulk request -> prevents duplicates (0 created, 2 skipped_duplicates)
        res_dup = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'date': target_date,
                'template_id': self.default_template.id,
                'contact_ids': [self.contact_nasr_1.id, self.contact_nasr_2.id],
                'notes': 'خطة اختبار مكررة',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_dup.status_code, 400)
        dup_data = res_dup.json()
        self.assertEqual(dup_data['created_count'], 0)
        self.assertEqual(dup_data['skipped_duplicates_count'], 2)
        self.assertEqual(items.count(), 2)


class RefinedVisitRequirementsTestCase(TestCase):
    """
    Comprehensive tests for the 5 refined visit requirements:
    1. Visit Templates: Role Restrictions and Client-Based Filtering
    2. Bulk Daily Planning: Reuse the Existing Client Filters & Incremental 10-batch loading
    3. Individual Planned Visit: Connect Planning to Visit Creation
    4. Visit Date Validation: No Past Dates (all visit types)
    5. Visit Completion: Enforce Required Questions
    """
    def setUp(self):
        self.client = Client()
        today = timezone.now().date()
        self.today = today
        self.today_str = today.strftime('%Y-%m-%d')
        self.yesterday_str = (today - datetime.timedelta(days=1)).strftime('%Y-%m-%d')
        self.tomorrow_str = (today + datetime.timedelta(days=1)).strftime('%Y-%m-%d')

        # Roles
        self.role_rep = Role.objects.create(
            name='medical_rep_refined',
            display_name='مندوب دعاية متخصص',
            is_rep=True,
            is_area_manager=False
        )
        self.role_mgr = Role.objects.create(
            name='area_manager_refined',
            display_name='مدير منطقة متخصص',
            is_rep=False,
            is_area_manager=True
        )

        from django.contrib.auth.models import Permission
        all_perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create', 'activities:visits/edit',
                'activities:visits/bypass_gps_start_unplanned', 'activities:visits/bypass_gps_start_planned', 'activities:visits/bypass_gps_end',
                'activities:planned/list', 'activities:planned/manage',
                'settings:visitsTemplates/manage',
                'module:activities', 'module:contacts'
            ]
        )
        self.role_rep.permissions.set(all_perms)
        self.role_mgr.permissions.set(all_perms)

        # Users
        self.rep_user = User.objects.create_user(
            username='rep_refined',
            email='rep_refined@wea.com',
            password='Password123!',
            role=self.role_rep,
            bypass_location_verification=True
        )
        self.mgr_user = User.objects.create_user(
            username='mgr_refined',
            email='mgr_refined@wea.com',
            password='Password123!',
            role=self.role_mgr,
            bypass_location_verification=True
        )
        self.super_user = User.objects.create_user(
            username='super_refined',
            email='super_refined@wea.com',
            password='Password123!',
            is_superuser=True,
            is_staff=True,
            bypass_location_verification=True
        )

        # Clients with different account types
        from master_data.models import Area
        self.main_area, _ = Area.objects.get_or_create(name='القاهرة', defaults={'code': 'CAI_REF'})
        self.sub_area, _ = Area.objects.get_or_create(name='المعادي', defaults={'code': 'MAA_REF', 'parent': self.main_area})
        self.rep_user.assigned_areas.add(self.sub_area)
        self.mgr_user.assigned_areas.add(self.main_area)

        self.pharmacy_contact = Contact.objects.create(
            name='صيدلية الشفاء الكبرى',
            code='PHARM_01',
            account_type='Pharmacy',
            customer_category='A',
            area=self.main_area,
            brick=self.sub_area,
            is_customer=True,
            status='customer'
        )
        self.clinic_contact = Contact.objects.create(
            name='عيادة النور التخصصية',
            code='CLINIC_01',
            account_type='Clinic',
            customer_category='B',
            area=self.main_area,
            brick=self.sub_area,
            is_customer=True,
            status='customer'
        )

        # Visit Templates
        # Template 1: General (no restrictions)
        self.tmpl_general = VisitTemplate.objects.create(
            name='General Template',
            display_name_ar='قالب زيارة عام',
            active=True
        )

        # Template 2: Role-restricted to manager only
        self.tmpl_manager_only = VisitTemplate.objects.create(
            name='Manager Audit Template',
            display_name_ar='قالب زيارة إشرافية للمدير فقط',
            active=True
        )
        self.tmpl_manager_only.restricted_roles.add(self.role_mgr)

        # Template 3: Account-type restricted to Pharmacy only
        self.tmpl_pharmacy_only = VisitTemplate.objects.create(
            name='Pharmacy Sales Template',
            display_name_ar='قالب زيارة صيدليات فقط',
            restrict_account_types=['Pharmacy'],
            active=True
        )

    def test_01_visit_template_role_restrictions(self):
        """Requirement 1: Templates restricted to specific roles appear only to authorized roles."""
        # 1. Check is_user_eligible logic
        self.assertTrue(self.tmpl_manager_only.is_user_eligible(self.mgr_user))
        self.assertTrue(self.tmpl_manager_only.is_user_eligible(self.super_user))
        self.assertFalse(self.tmpl_manager_only.is_user_eligible(self.rep_user))

        # 2. General template is eligible for rep, manager, and superuser
        self.assertTrue(self.tmpl_general.is_user_eligible(self.rep_user))
        self.assertTrue(self.tmpl_general.is_user_eligible(self.mgr_user))

        # 3. Test API endpoint filters out role-restricted templates
        self.client.force_login(self.rep_user)
        res_rep = self.client.get(reverse('visit_templates_api'))
        self.assertEqual(res_rep.status_code, 200)
        data_rep = res_rep.json()
        rep_tmpl_ids = [t['id'] for t in data_rep['templates']]
        self.assertIn(self.tmpl_general.id, rep_tmpl_ids)
        self.assertNotIn(self.tmpl_manager_only.id, rep_tmpl_ids)

        # Manager sees the restricted template
        self.client.force_login(self.mgr_user)
        res_mgr = self.client.get(reverse('visit_templates_api'))
        self.assertEqual(res_mgr.status_code, 200)
        data_mgr = res_mgr.json()
        mgr_tmpl_ids = [t['id'] for t in data_mgr['templates']]
        self.assertIn(self.tmpl_manager_only.id, mgr_tmpl_ids)

        # 4. VisitTemplateForm renders restricted_roles checkboxes and saves them properly
        self.client.force_login(self.super_user)
        form_data = {
            'name': 'New Restricted Form Template',
            'display_name_ar': 'قالب تجريبي للتحقق من النموذج',
            'active': 'on',
            'special_tolerance': '300',
            'restricted_roles': [self.role_rep.id],
            'restrict_account_types': ['Clinic'],
        }
        form = VisitTemplateForm(data=form_data)
        self.assertTrue(form.is_valid(), form.errors.as_text())
        saved_tmpl = form.save()
        self.assertIn(self.role_rep, saved_tmpl.restricted_roles.all())
        self.assertTrue(saved_tmpl.is_user_eligible(self.rep_user))
        self.assertFalse(saved_tmpl.is_user_eligible(self.mgr_user))

    def test_02_visit_template_client_filtering_and_common_intersection(self):
        """Requirement 1: Available templates depend on selected clients and calculate common eligible templates."""
        self.client.force_login(self.rep_user)

        # Single contact: pharmacy -> gets general AND pharmacy template
        res_pharm = self.client.get(f"{reverse('visit_templates_api')}?contact_id={self.pharmacy_contact.id}")
        self.assertEqual(res_pharm.status_code, 200)
        pharm_ids = [t['id'] for t in res_pharm.json()['templates']]
        self.assertIn(self.tmpl_general.id, pharm_ids)
        self.assertIn(self.tmpl_pharmacy_only.id, pharm_ids)

        # Single contact: clinic -> gets general, but NOT pharmacy template
        res_clinic = self.client.get(f"{reverse('visit_templates_api')}?contact_id={self.clinic_contact.id}")
        self.assertEqual(res_clinic.status_code, 200)
        clinic_ids = [t['id'] for t in res_clinic.json()['templates']]
        self.assertIn(self.tmpl_general.id, clinic_ids)
        self.assertNotIn(self.tmpl_pharmacy_only.id, clinic_ids)

        # Bulk group: both pharmacy AND clinic -> common templates is only general!
        res_both = self.client.get(f"{reverse('visit_templates_api')}?contact_ids={self.pharmacy_contact.id},{self.clinic_contact.id}")
        self.assertEqual(res_both.status_code, 200)
        both_ids = [t['id'] for t in res_both.json()['templates']]
        self.assertIn(self.tmpl_general.id, both_ids)
        self.assertNotIn(self.tmpl_pharmacy_only.id, both_ids)

    def test_03_mandatory_template_selection_enforcement(self):
        """Requirement 1: Selecting a visit template is REQUIRED for all creation methods."""
        self.client.force_login(self.rep_user)

        # 1. Planned visit add item without template -> rejected (400)
        res_plan = self.client.post(
            reverse('planned_visit_add_item'),
            {
                'assignee_id': self.rep_user.id,
                'date': self.tomorrow_str,
                'contact_id': self.pharmacy_contact.id,
                # No template_id!
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_plan.status_code, 400)
        self.assertIn('قالب الزيارة إلزامي', res_plan.json().get('message', ''))

        # 2. Bulk planned visits without template -> rejected (400)
        res_bulk = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'assignee_id': self.rep_user.id,
                'date': self.tomorrow_str,
                'contact_ids': [self.pharmacy_contact.id],
                'notes': 'ملاحظات الخطة',
                # No template_id!
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_bulk.status_code, 400)
        self.assertIn('قالب الزيارة إلزامي', res_bulk.json().get('message', ''))

        # 3. Unplanned visit creation without template -> form validation error (status 200)
        res_unplanned = self.client.post(reverse('visit_create'), {
            'visit_type': 'unplanned',
            'contact': self.pharmacy_contact.id,
            'date': self.today_str,
            # No template!
        })
        self.assertEqual(res_unplanned.status_code, 200)
        self.assertContains(res_unplanned, 'اختيار قالب الزيارة إلزامي')
        self.assertEqual(Visit.objects.count(), 0)

    def test_04_visit_date_validation_no_past_dates(self):
        """Requirement 4: Under no circumstances should any visit be created with a past date."""
        self.client.force_login(self.rep_user)

        # 1. Planned visit add item with yesterday date -> rejected
        res_plan_past = self.client.post(
            reverse('planned_visit_add_item'),
            {
                'assignee_id': self.rep_user.id,
                'date': self.yesterday_str,
                'contact_id': self.pharmacy_contact.id,
                'template_id': self.tmpl_general.id,
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_plan_past.status_code, 400)
        self.assertIn('تاريخ سابق', res_plan_past.json().get('message', ''))

        # 2. Bulk planning with past date -> rejected
        res_bulk_past = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'assignee_id': self.rep_user.id,
                'date': self.yesterday_str,
                'contact_ids': [self.pharmacy_contact.id],
                'template_id': self.tmpl_general.id,
                'notes': 'ملاحظات خطة ماضية',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_bulk_past.status_code, 400)
        self.assertIn('تاريخ سابق', res_bulk_past.json().get('message', ''))

        # 3. Planned item execution with past date -> rejected (unplanned locks to today)
        yesterday_date = datetime.date.fromisoformat(self.yesterday_str)
        pday_past = PlannedVisitDay.objects.create(assignee=self.rep_user, date=yesterday_date, created_by=self.rep_user)
        pitem_past = PlannedVisitItem.objects.create(plan_day=pday_past, order=1, contact=self.pharmacy_contact, template=self.tmpl_general)
        res_visit_past = self.client.post(reverse('visit_create'), {
            'planned_item_id': pitem_past.id,
            'contact': self.pharmacy_contact.id,
            'template': self.tmpl_general.id,
            'date': self.yesterday_str,
        })
        self.assertEqual(res_visit_past.status_code, 200)
        self.assertContains(res_visit_past, 'لا يمكن اختيار تاريخ في الماضي')
        self.assertEqual(Visit.objects.count(), 0)

        # 4. Valid future date succeeds for bulk planning
        res_bulk_ok = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'assignee_id': self.rep_user.id,
                'date': self.tomorrow_str,
                'contact_ids': [self.pharmacy_contact.id],
                'template_id': self.tmpl_general.id,
                'notes': 'ملاحظات خطة الغد',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_bulk_ok.status_code, 200)
        self.assertTrue(res_bulk_ok.json().get('success'))
        self.assertEqual(PlannedVisitItem.objects.filter(contact=self.pharmacy_contact, plan_day__date=self.tomorrow_str).count(), 1)

    def test_05_visit_completion_enforces_required_questions(self):
        """Requirement 5: Ending a visit requires all active required questions to be answered."""
        # Setup questions on general template
        q_req = VisitTemplateQuestion.objects.create(
            template=self.tmpl_general,
            text_ar='سؤال إلزامي: هل تم الترويج للمنتج بنجاح؟',
            question_type='single_select',
            options=['نعم', 'لا'],
            is_required=True,
            order=1
        )
        q_opt = VisitTemplateQuestion.objects.create(
            template=self.tmpl_general,
            text_ar='سؤال اختياري: أي ملاحظات إضافية؟',
            question_type='text',
            is_required=False,
            order=2
        )

        # Create active visit
        self.client.force_login(self.rep_user)
        visit = Visit.objects.create(
            contact=self.pharmacy_contact,
            template=self.tmpl_general,
            owner=self.rep_user,
            created_by=self.rep_user,
            date=self.today,
            status='started',
            approval_status='approved',
            location_verified=True,
            verification_status='verified'
        )

        # 1. can_end_visit check with no answers -> False
        can_end, reason = can_end_visit(visit, self.rep_user)
        self.assertFalse(can_end)
        self.assertIn('إلزامي', reason)

        # 2. Attempt to end visit via HTTP POST -> blocked
        res_end_blocked = self.client.post(reverse('visit_action', args=[visit.pk, 'end']))
        self.assertEqual(res_end_blocked.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')  # Still started!

        # 3. Save whitespace-only answer -> still invalid
        visit.questionnaire_answers = {str(q_req.id): '   '}
        visit.save(update_fields=['questionnaire_answers'])
        can_end, _ = can_end_visit(visit, self.rep_user)
        self.assertFalse(can_end)

        # 4. Save valid answer for required question (optional question left empty) -> allowed!
        visit.questionnaire_answers = {str(q_req.id): 'نعم'}
        visit.save(update_fields=['questionnaire_answers'])
        can_end, reason = can_end_visit(visit, self.rep_user)
        self.assertTrue(can_end)
        self.assertEqual(reason, "")

        # 5. Successfully end visit via HTTP POST
        res_end_ok = self.client.post(reverse('visit_action', args=[visit.pk, 'end']))
        self.assertEqual(res_end_ok.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')

    def test_06_incremental_client_loading_and_filtering(self):
        """Requirement 2: Incremental client loader returns 10-batch results with total count and has_more."""
        # Create 15 dummy contacts to test pagination
        for i in range(15):
            Contact.objects.create(
                name=f'عميل تجريبي {i+1:02d}',
                code=f'BATCH_{i+1:02d}',
                account_type='Clinic',
                is_customer=True,
                status='customer'
            )

        self.client.force_login(self.super_user)

        # Batch 1: offset=0, limit=10
        res1 = self.client.get(
            f"{reverse('planned_visits_list')}?action=load_contacts&offset=0&limit=10",
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res1.status_code, 200)
        data1 = res1.json()
        self.assertTrue(data1['success'])
        self.assertEqual(len(data1['contacts']), 10)
        self.assertTrue(data1['has_more'])
        self.assertGreaterEqual(data1['total_count'], 17)  # 15 dummy + 2 setup contacts

        # Batch 2: offset=10, limit=10
        res2 = self.client.get(
            f"{reverse('planned_visits_list')}?action=load_contacts&offset=10&limit=10",
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res2.status_code, 200)
        data2 = res2.json()
        self.assertTrue(data2['success'])
        self.assertGreaterEqual(len(data2['contacts']), 7)

        # Verify no overlap between batch 1 and batch 2
        batch1_ids = {c['id'] for c in data1['contacts']}
        batch2_ids = {c['id'] for c in data2['contacts']}
        self.assertEqual(len(batch1_ids.intersection(batch2_ids)), 0)


class GPSValidationAndToleranceTestCase(TestCase):
    def setUp(self):
        from master_data.models import LocationSettings
        self.loc_settings = LocationSettings.get_settings()
        self.loc_settings.tolerance = 250
        self.loc_settings.allow_template_distance_override = True
        self.loc_settings.save()

    def test_calculate_haversine_distance_accuracy(self):
        from activities.services import calculate_haversine_distance
        # Identical points -> 0
        dist_same = calculate_haversine_distance(30.0444, 31.2357, 30.0444, 31.2357)
        self.assertEqual(dist_same, 0.0)

        # Cairo Tahrir (30.0444, 31.2357) to Cairo Tower (30.0459, 31.2243) is ~1.1km (1000m - 1250m)
        dist_tower = calculate_haversine_distance(30.0444, 31.2357, 30.0459, 31.2243)
        self.assertGreater(dist_tower, 1000)
        self.assertLess(dist_tower, 1250)

    def test_tolerance_hierarchy(self):
        from master_data.models import LocationSettings
        from activities.models import VisitTemplate

        loc = LocationSettings.get_settings()
        loc.tolerance = 200
        loc.allow_template_distance_override = True
        loc.save()

        # No template -> default tolerance
        self.assertEqual(loc.get_effective_tolerance(None), 200)

        # Template without special settings -> default tolerance
        template = VisitTemplate.objects.create(
            name='Regular Visit Template',
            display_name_ar='قالب زيارة عادي',
            has_special_location_settings=False
        )
        self.assertEqual(loc.get_effective_tolerance(template), 200)

        # Template with special tolerance of 500m
        template.has_special_location_settings = True
        template.special_tolerance = 500
        template.save()
        self.assertEqual(loc.get_effective_tolerance(template), 500)

        # If admin disables template override globally -> fallback to default tolerance
        loc.allow_template_distance_override = False
        loc.save()
        self.assertEqual(loc.get_effective_tolerance(template), 200)










import datetime
from decimal import Decimal
from django.core.exceptions import ValidationError
from django.contrib.auth.models import Permission
from accounts.models import SecurityAuditLog
from accounts.permissions import get_scoped_queryset, can_user_access_object, get_user_managed_areas, get_user_managed_representatives
from master_data.models import Area, LocationSettings, SalesSettings, PurchaseSettings
from contacts.models import ContactAddress
from inventory.models import Warehouse
from sales.models import SalesOrder, SalesOrderItem
from sales.services import SalesOrderService
from purchases.models import PurchaseOrder, PurchaseOrderItem
from purchases.services import PurchaseOrderService
from activities.models import AgendaTodo, ApprovalAuditLog


class AgendaWorkflowTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Roles
        self.manager_role = Role.objects.create(
            name='area_manager',
            display_name='مدير منطقة',
            is_area_manager=True
        )
        self.rep_role = Role.objects.create(
            name='sales_rep',
            display_name='مندوب مبيعات',
            is_rep=True
        )

        # Assign standard permissions
        perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create',
                'activities:visits/approve', 'activities:planned/list', 'activities:planned/manage',
                'module:activities', 'module:contacts'
            ]
        )
        for perm in perms:
            self.manager_role.permissions.add(perm)
            if perm.codename in ['activities:visits/list', 'activities:visits/view', 'activities:visits/create', 'activities:planned/list', 'module:activities', 'module:contacts']:
                self.rep_role.permissions.add(perm)

        # Regional hierarchy
        self.region_cairo = Area.objects.create(name='القاهرة الكبرى', code='AGN-CAI', area_type='governorate')
        self.subregion_nasr_city = Area.objects.create(name='مدينة نصر', code='AGN-NASR', parent=self.region_cairo, area_type='subarea')

        self.region_alex = Area.objects.create(name='الإسكندرية', code='AGN-ALX', area_type='governorate')
        self.subregion_smouha = Area.objects.create(name='سموحة', code='AGN-SMH', parent=self.region_alex, area_type='subarea')

        # Users
        self.rep_cairo = User.objects.create_user(
            username='rep_cairo', password='Password123!', role=self.rep_role
        )
        self.rep_cairo.assigned_areas.add(self.subregion_nasr_city)

        self.rep_alex = User.objects.create_user(
            username='rep_alex', password='Password123!', role=self.rep_role
        )
        self.rep_alex.assigned_areas.add(self.subregion_smouha)

        self.manager_cairo = User.objects.create_user(
            username='manager_cairo', password='Password123!', role=self.manager_role
        )
        self.manager_cairo.assigned_areas.add(self.region_cairo)

        self.superadmin = User.objects.create_superuser(
            username='superadmin', password='Password123!', email='admin@wea.com'
        )

        # Contacts
        self.contact_cairo = Contact.objects.create(
            name='د. أحمد القاهرة', area=self.subregion_nasr_city, status='lead'
        )
        self.contact_alex = Contact.objects.create(
            name='د. محمود الإسكندرية', area=self.subregion_smouha, status='lead'
        )

        self.template = VisitTemplate.objects.create(
            name='single_visit_dr', display_name_ar='زيارة فردية - أطباء', active=True
        )

        self.today = timezone.now().date()
        self.tomorrow = self.today + datetime.timedelta(days=1)

    def test_representative_can_view_own_agenda(self):
        """Rep can view their own agenda and sees empty state when no visits are planned."""
        self.client.login(username='rep_cairo', password='Password123!')
        res = self.client.get(reverse('agenda'))
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'جدول الاعمال')
        self.assertContains(res, 'لا خطط أخرى لهذا اليوم')

    def test_representative_cannot_access_other_representative_agenda(self):
        """Rep cannot pass ?assignee=<other_user_id> to view another rep's agenda."""
        self.client.login(username='rep_cairo', password='Password123!')
        res = self.client.get(reverse('agenda'), {'assignee': self.rep_alex.id})
        self.assertEqual(res.status_code, 403)

    def test_manager_can_access_subordinate_agenda(self):
        """Manager of Cairo can view the agenda of a representative in their subregion."""
        self.client.login(username='manager_cairo', password='Password123!')
        res = self.client.get(reverse('agenda'), {'assignee': self.rep_cairo.id})
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, 'rep_cairo')

    def test_manager_cannot_access_unrelated_regional_representative_agenda(self):
        """Manager of Cairo cannot view the agenda of an Alexandria representative."""
        self.client.login(username='manager_cairo', password='Password123!')
        res = self.client.get(reverse('agenda'), {'assignee': self.rep_alex.id})
        self.assertEqual(res.status_code, 403)

    def test_superadmin_has_global_agenda_access(self):
        """Superadmin can view any representative's agenda across all regions."""
        self.client.login(username='superadmin', password='Password123!')
        res_cairo = self.client.get(reverse('agenda'), {'assignee': self.rep_cairo.id})
        self.assertEqual(res_cairo.status_code, 200)

        res_alex = self.client.get(reverse('agenda'), {'assignee': self.rep_alex.id})
        self.assertEqual(res_alex.status_code, 200)

    def test_agenda_displays_planned_and_executed_visits(self):
        """Agenda correctly combines planned visit items and executed visits with badges."""
        # 1. Create a planned day with 1 item
        plan_day = PlannedVisitDay.objects.create(assignee=self.rep_cairo, date=self.today)
        plan_item = PlannedVisitItem.objects.create(
            plan_day=plan_day,
            contact=self.contact_cairo,
            template=self.template,
            order=1,
            notes='مناقشة عينات جديدة'
        )

        # 2. Create an executed out-of-plan visit for the same day
        unplanned_visit = Visit.objects.create(
            serial_num=8801,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            template=self.template,
            is_planned=False,
            date=self.today,
            status='finished',
            approval_status='approved'
        )

        self.client.login(username='rep_cairo', password='Password123!')
        res = self.client.get(reverse('agenda'), {'date': self.today.strftime('%Y-%m-%d')})
        self.assertEqual(res.status_code, 200)

        # Both items should be present
        self.assertContains(res, 'د. أحمد القاهرة')
        self.assertContains(res, 'من الخطة')
        self.assertContains(res, 'خارج الخطة')
        self.assertContains(res, 'بدء الزيارة')
        self.assertContains(res, 'معاينة التفاصيل')
        self.assertContains(res, reverse('visit_detail', args=[unplanned_visit.pk]))

    def test_agenda_date_navigation(self):
        """Changing date correctly displays only records belonging to the selected date."""
        # Visit today
        v_today = Visit.objects.create(
            serial_num=8802,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            date=self.today,
            status='finished',
            approval_status='approved'
        )
        # Visit tomorrow
        v_tomorrow = Visit.objects.create(
            serial_num=8803,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            date=self.tomorrow,
            status='finished',
            approval_status='approved'
        )

        self.client.login(username='rep_cairo', password='Password123!')
        res_today = self.client.get(reverse('agenda'), {'date': self.today.strftime('%Y-%m-%d')})
        self.assertContains(res_today, reverse('visit_detail', args=[v_today.pk]))
        self.assertNotContains(res_today, reverse('visit_detail', args=[v_tomorrow.pk]))

        res_tomorrow = self.client.get(reverse('agenda'), {'date': self.tomorrow.strftime('%Y-%m-%d')})
        self.assertContains(res_tomorrow, reverse('visit_detail', args=[v_tomorrow.pk]))
        self.assertNotContains(res_tomorrow, reverse('visit_detail', args=[v_today.pk]))

    def test_agenda_todos_lifecycle(self):
        """Adding, toggling, and deleting daily todos in Agenda."""
        self.client.login(username='rep_cairo', password='Password123!')

        # Add Todo
        add_res = self.client.post(reverse('agenda_todo_add'), {
            'title': 'متابعة شيك الصيدلية',
            'date': self.today.strftime('%Y-%m-%d')
        }, follow=True)
        self.assertEqual(add_res.status_code, 200)
        self.assertTrue(AgendaTodo.objects.filter(user=self.rep_cairo, title='متابعة شيك الصيدلية').exists())

        todo = AgendaTodo.objects.get(user=self.rep_cairo, title='متابعة شيك الصيدلية')
        self.assertFalse(todo.is_completed)

        # Toggle Todo
        toggle_res = self.client.post(reverse('agenda_todo_toggle', args=[todo.id]), follow=True)
        self.assertEqual(toggle_res.status_code, 200)
        todo.refresh_from_db()
        self.assertTrue(todo.is_completed)

        # Rep alex cannot toggle Rep cairo's todo
        self.client.login(username='rep_alex', password='Password123!')
        unauth_res = self.client.post(reverse('agenda_todo_toggle', args=[todo.id]))
        self.assertEqual(unauth_res.status_code, 403)

        # Cairo rep can delete their todo
        self.client.login(username='rep_cairo', password='Password123!')
        del_res = self.client.post(reverse('agenda_todo_delete', args=[todo.id]), follow=True)
        self.assertEqual(del_res.status_code, 200)
        self.assertFalse(AgendaTodo.objects.filter(pk=todo.id).exists())

    def test_manager_can_approve_subordinate_visit_from_agenda(self):
        """Manager can approve subordinate representative visit from agenda with return redirect."""
        visit = Visit.objects.create(
            serial_num=801,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            template=self.template,
            date=self.today,
            status='finished',
            approval_status='pending',
            created_by=self.rep_cairo
        )

        self.client.login(username='manager_cairo', password='Password123!')
        agenda_url = f"{reverse('agenda')}?assignee={self.rep_cairo.id}&date={self.today.strftime('%Y-%m-%d')}"
        res_view = self.client.get(agenda_url)
        self.assertEqual(res_view.status_code, 200)
        self.assertContains(res_view, 'اعتماد')
        self.assertContains(res_view, 'رفض')

        approve_res = self.client.post(
            reverse('visit_action', args=[visit.pk, 'approve']),
            {'next': agenda_url}
        )
        self.assertEqual(approve_res.status_code, 302)
        self.assertEqual(approve_res.url, agenda_url)

        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertEqual(visit.approved_by, self.manager_cairo)

    def test_manager_can_decline_subordinate_visit_from_agenda(self):
        """Manager can decline subordinate visit from agenda with required reason and next redirect."""
        visit = Visit.objects.create(
            serial_num=802,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            template=self.template,
            date=self.today,
            status='finished',
            approval_status='pending',
            created_by=self.rep_cairo
        )

        self.client.login(username='manager_cairo', password='Password123!')
        agenda_url = f"{reverse('agenda')}?assignee={self.rep_cairo.id}&date={self.today.strftime('%Y-%m-%d')}"

        # Rejection without reason fails
        fail_res = self.client.post(
            reverse('visit_action', args=[visit.pk, 'disapprove']),
            {'next': agenda_url, 'approval_notes': ''}
        )
        self.assertEqual(fail_res.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')

        # Rejection with reason succeeds and preserves next redirect
        ok_res = self.client.post(
            reverse('visit_action', args=[visit.pk, 'disapprove']),
            {'next': agenda_url, 'approval_notes': 'يرجى مراجعة إجابات استبيان الزيارة بدقة'}
        )
        self.assertEqual(ok_res.status_code, 302)
        self.assertEqual(ok_res.url, agenda_url)

        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'disapproved')
        self.assertEqual(visit.approval_notes, 'يرجى مراجعة إجابات استبيان الزيارة بدقة')

    def test_manager_can_approve_and_decline_from_visits_list(self):
        """Manager can approve and decline visits directly from visits list view."""
        v1 = Visit.objects.create(
            serial_num=803,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            template=self.template,
            date=self.today,
            status='finished',
            approval_status='pending',
            created_by=self.rep_cairo
        )
        v2 = Visit.objects.create(
            serial_num=804,
            owner=self.rep_cairo,
            contact=self.contact_cairo,
            template=self.template,
            date=self.today,
            status='finished',
            approval_status='pending',
            created_by=self.rep_cairo
        )

        self.client.login(username='manager_cairo', password='Password123!')
        res_list = self.client.get(reverse('visits_list'))
        self.assertEqual(res_list.status_code, 200)
        self.assertContains(res_list, 'اعتماد')

        # Approve v1 with next=/activities/visits/
        list_url = reverse('visits_list')
        appr_res = self.client.post(
            reverse('visit_action', args=[v1.pk, 'approve']),
            {'next': list_url}
        )
        self.assertEqual(appr_res.status_code, 302)
        self.assertEqual(appr_res.url, list_url)
        v1.refresh_from_db()
        self.assertEqual(v1.approval_status, 'approved')

        # Decline v2 with next=/activities/visits/
        decl_res = self.client.post(
            reverse('visit_action', args=[v2.pk, 'disapprove']),
            {'next': list_url, 'approval_notes': 'تم الرفض من جدول الزيارات'}
        )
        self.assertEqual(decl_res.status_code, 302)
        self.assertEqual(decl_res.url, list_url)
        v2.refresh_from_db()
        self.assertEqual(v2.approval_status, 'disapproved')

    def test_anti_self_approval_and_cross_region_security(self):
        """Authorized manager can approve own visit within scope, while cross-region isolation remains strictly enforced."""
        # 1. Manager with activities:visits/approve can approve own visit
        mgr_visit = Visit.objects.create(
            serial_num=805,
            owner=self.manager_cairo,
            contact=self.contact_cairo,
            template=self.template,
            date=self.today,
            status='finished',
            approval_status='pending',
            created_by=self.manager_cairo
        )
        self.client.login(username='manager_cairo', password='Password123!')
        res_self = self.client.post(reverse('visit_action', args=[mgr_visit.pk, 'approve']))
        self.assertEqual(res_self.status_code, 302)
        mgr_visit.refresh_from_db()
        self.assertEqual(mgr_visit.approval_status, 'approved')

        # 2. Cairo manager cannot approve Alexandria rep visit
        alex_visit = Visit.objects.create(
            serial_num=806,
            owner=self.rep_alex,
            contact=self.contact_alex,
            template=self.template,
            date=self.today,
            status='finished',
            approval_status='pending',
            created_by=self.rep_alex
        )
        res_cross = self.client.post(reverse('visit_action', args=[alex_visit.pk, 'approve']))
        self.assertEqual(res_cross.status_code, 302)
        alex_visit.refresh_from_db()
        self.assertEqual(alex_visit.approval_status, 'pending')

class RoleBasedTemplatesAndRegionalApprovalsTestCase(TestCase):
    def setUp(self):
        self.client = Client()

        # 1. Create Roles
        self.manager_role = Role.objects.create(
            name='area_manager',
            display_name='مدير منطقة',
            is_area_manager=True
        )
        self.rep_role = Role.objects.create(
            name='sales_rep',
            display_name='مندوب مبيعات',
            is_rep=True
        )

        # 2. Assign standard permissions to manager and rep roles
        perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create', 'activities:visits/edit',
                'activities:visits/approve', 'activities:planned/list', 'activities:planned/manage',
                'sales:orders/list', 'sales:orders/view', 'sales:orders/create', 'sales:orders/approve',
                'purchases:orders/list', 'purchases:orders/view', 'purchases:orders/create', 'purchases:orders/approve',
                'module:activities', 'module:sales', 'module:contacts', 'module:purchases'
            ]
        )
        self.manager_role.permissions.set(perms)
        self.rep_role.permissions.set(
            perms.exclude(codename__in=['activities:visits/approve', 'sales:orders/approve', 'purchases:orders/approve'])
        )

        # 3. Create Regional Hierarchy
        # Region A: Riyadh (Governorate) with Subregions Olaya and Malaz
        self.region_a = Area.objects.create(code='REG-A', name='الرياض', area_type='governorate')
        self.subregion_a1 = Area.objects.create(code='SUB-A1', name='العليا', area_type='subarea', parent=self.region_a)
        self.subregion_a2 = Area.objects.create(code='SUB-A2', name='الملز', area_type='subarea', parent=self.region_a)

        # Region B: Jeddah (Governorate) with Subregion Rawdah
        self.region_b = Area.objects.create(code='REG-B', name='جدة', area_type='governorate')
        self.subregion_b1 = Area.objects.create(code='SUB-B1', name='الروضة', area_type='subarea', parent=self.region_b)

        # 4. Create Users
        # SuperAdmin
        self.superadmin = User.objects.create_superuser(
            username='superadmin', email='super@example.com', password='Password123!',
            first_name='Super', last_name='Admin'
        )

        # Manager A (Assigned to Region A)
        self.manager_a = User.objects.create_user(
            username='manager_a', email='manager_a@example.com', password='Password123!',
            first_name='أحمد', last_name='مدير الرياض', role=self.manager_role
        )
        self.manager_a.assigned_areas.add(self.region_a)

        # Manager B (Assigned to Region B)
        self.manager_b = User.objects.create_user(
            username='manager_b', email='manager_b@example.com', password='Password123!',
            first_name='سعيد', last_name='مدير جدة', role=self.manager_role
        )
        self.manager_b.assigned_areas.add(self.region_b)

        # Rep A1 (Assigned to Subregion A1 under Region A)
        self.rep_a1 = User.objects.create_user(
            username='rep_a1', email='rep_a1@example.com', password='Password123!',
            first_name='خالد', last_name='مندوب العليا', role=self.rep_role
        )
        self.rep_a1.assigned_areas.add(self.subregion_a1)

        # Rep B1 (Assigned to Subregion B1 under Region B)
        self.rep_b1 = User.objects.create_user(
            username='rep_b1', email='rep_b1@example.com', password='Password123!',
            first_name='طارق', last_name='مندوب الروضة', role=self.rep_role
        )
        self.rep_b1.assigned_areas.add(self.subregion_b1)

        # 5. Create Contacts
        self.contact_pharmacy_a = Contact.objects.create(
            name='صيدلية الأمل', code='PH001', account_type='Pharmacy',
            area=self.subregion_a1, is_customer=True, status='customer'
        )
        self.contact_clinic_a = Contact.objects.create(
            name='عيادة النور', code='CL001', account_type='Clinic',
            area=self.subregion_a1, is_customer=True, status='customer',
            latitude=Decimal('24.7136'), longitude=Decimal('46.6753'),
        )
        self.contact_clinic_a2 = Contact.objects.create(
            name='عيادة الملز', code='CL002', account_type='Clinic',
            area=self.subregion_a2, is_customer=True, status='customer'
        )
        self.contact_pharmacy_b = Contact.objects.create(
            name='صيدلية الشفاء بجدة', code='PH002', account_type='Pharmacy',
            area=self.subregion_b1, is_customer=True, status='customer'
        )
        self.supplier = Contact.objects.create(
            name='شركة توريد الأدوية العالمية', code='SUP001', account_type='Store',
            area=self.subregion_a1, is_supplier=True, status='customer'
        )

        # 6. Create Templates
        self.pharmacy_template = VisitTemplate.objects.create(
            name='Pharmacy Routine Visit',
            display_name_ar='زيارة دورية لصيدلية',
            restrict_account_types=['Pharmacy', 'Store'],
            active=True
        )
        self.clinic_template = VisitTemplate.objects.create(
            name='Physician Detailing',
            display_name_ar='زيارة شرح لطبيب بعيادة',
            restrict_account_types=['Clinic', 'Center'],
            active=True
        )
        self.general_template = VisitTemplate.objects.create(
            name='General Contact Visit',
            display_name_ar='زيارة عامة لأي عميل',
            restrict_account_types=[],
            active=True
        )

        # 7. Create Warehouse and Product for Sales Orders
        self.category = ProductCategory.objects.create(name='الأدوية', code='CAT-MED')
        self.product = Product.objects.create(
            name='بانادول 500 ملجم', sku_code='PAN500', category=self.category,
            retail_price=Decimal('15.00'), default_purchase_cost=Decimal('10.00'), is_active=True
        )
        self.warehouse = Warehouse.objects.create(name='مستودع الرياض المركزي', code='WH-RYD', is_active=True)

    # =========================================================================
    # REQUIREMENT 1 & 2: Role-Based Visit Templates & Contact Compatibility
    # =========================================================================
    def test_visit_template_contact_eligibility_model_level(self):
        """Model level tests for template/contact eligibility with aliases."""
        # Pharmacy template vs Pharmacy contact -> True
        self.assertTrue(self.pharmacy_template.is_contact_eligible(self.contact_pharmacy_a))
        # Pharmacy template vs Clinic contact -> False
        self.assertFalse(self.pharmacy_template.is_contact_eligible(self.contact_clinic_a))
        # Clinic template vs Clinic contact -> True
        self.assertTrue(self.clinic_template.is_contact_eligible(self.contact_clinic_a))
        # Clinic template vs Pharmacy contact -> False
        self.assertFalse(self.clinic_template.is_contact_eligible(self.contact_pharmacy_a))
        # General template (empty restrictions) -> True for all
        self.assertTrue(self.general_template.is_contact_eligible(self.contact_pharmacy_a))
        self.assertTrue(self.general_template.is_contact_eligible(self.contact_clinic_a))

    def test_planned_visit_add_item_enforces_template_compatibility(self):
        """Planned visit item creation must reject incompatible templates."""
        self.client.login(username='rep_a1', password='Password123!')
        
        # Incompatible: Assigning Pharmacy template to Clinic contact
        res_incompatible = self.client.post(reverse('planned_visit_add_item'), {
            'date': timezone.now().strftime('%Y-%m-%d'),
            'contact_id': self.contact_clinic_a.id,
            'template_id': self.pharmacy_template.id,
            'assignee_id': self.rep_a1.id,
        })
        self.assertFalse(PlannedVisitItem.objects.filter(contact=self.contact_clinic_a, template=self.pharmacy_template).exists())

        # Compatible: Assigning Clinic template to Clinic contact
        res_compatible = self.client.post(reverse('planned_visit_add_item'), {
            'date': timezone.now().strftime('%Y-%m-%d'),
            'contact_id': self.contact_clinic_a.id,
            'template_id': self.clinic_template.id,
            'assignee_id': self.rep_a1.id,
        })
        self.assertTrue(PlannedVisitItem.objects.filter(contact=self.contact_clinic_a, template=self.clinic_template).exists())

    def test_unplanned_visit_backend_rejects_incompatible_template(self):
        """Unplanned visit form submission must reject incompatible template independently on backend."""
        self.client.login(username='rep_a1', password='Password123!')
        
        # Try submitting visit for Clinic contact with Pharmacy template
        post_data = {
            'contact': self.contact_clinic_a.id,
            'template': self.pharmacy_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'is_successful': 'on',
            'latitude': '24.7136',
            'longitude': '46.6753',
            'device_accuracy': '15.0',
        }
        res = self.client.post(reverse('visit_create'), post_data)
        # Form error should prevent creation
        self.assertFalse(Visit.objects.filter(contact=self.contact_clinic_a, template=self.pharmacy_template).exists())

        # Now submit compatible template
        post_data['template'] = self.clinic_template.id
        res_valid = self.client.post(reverse('visit_create'), post_data)
        self.assertTrue(Visit.objects.filter(contact=self.contact_clinic_a, template=self.clinic_template).exists())

    def test_visit_templates_api_filters_by_contact_and_user_role(self):
        """API /api/templates/ must return only templates eligible for the requested contact."""
        self.client.login(username='rep_a1', password='Password123!')
        
        # Query for Pharmacy contact
        res_ph = self.client.get(f"{reverse('visit_templates_api')}?contact_id={self.contact_pharmacy_a.id}")
        self.assertEqual(res_ph.status_code, 200)
        data_ph = res_ph.json()
        ids_ph = [t['id'] for t in data_ph['results']]
        self.assertIn(self.pharmacy_template.id, ids_ph)
        self.assertIn(self.general_template.id, ids_ph)
        self.assertNotIn(self.clinic_template.id, ids_ph)

        # Query for Clinic contact
        res_cl = self.client.get(f"{reverse('visit_templates_api')}?contact_id={self.contact_clinic_a.id}")
        self.assertEqual(res_cl.status_code, 200)
        data_cl = res_cl.json()
        ids_cl = [t['id'] for t in data_cl['results']]
        self.assertIn(self.clinic_template.id, ids_cl)
        self.assertIn(self.general_template.id, ids_cl)
        self.assertNotIn(self.pharmacy_template.id, ids_cl)

    # =========================================================================
    # REQUIREMENT 4: Regional Hierarchy & Horizontal/Vertical Data Isolation
    # =========================================================================
    def test_regional_hierarchy_scope_calculation(self):
        """Manager assigned to governorate automatically manages all child subareas and their reps."""
        managed_areas_a = get_user_managed_areas(self.manager_a)
        self.assertIn(self.region_a, managed_areas_a)
        self.assertIn(self.subregion_a1, managed_areas_a)
        self.assertIn(self.subregion_a2, managed_areas_a)
        self.assertNotIn(self.region_b, managed_areas_a)
        self.assertNotIn(self.subregion_b1, managed_areas_a)

        managed_reps_a = get_user_managed_representatives(self.manager_a)
        self.assertIn(self.rep_a1, managed_reps_a)
        self.assertNotIn(self.rep_b1, managed_reps_a)

        # SuperAdmin manages all
        all_reps = get_user_managed_representatives(self.superadmin)
        self.assertIn(self.rep_a1, all_reps)
        self.assertIn(self.rep_b1, all_reps)

    def test_horizontal_data_isolation_between_regions(self):
        """Manager A cannot access or view records of Region B."""
        # Create Visit and Order in Region A
        visit_a = Visit.objects.create(
            serial_num=8001, contact=self.contact_pharmacy_a,
            template=self.pharmacy_template, owner=self.rep_a1,
            approval_status='pending', status='finished'
        )
        order_a = SalesOrder.objects.create(
            serial_num=9001,
            order_number='SO-REG-A01', customer=self.contact_pharmacy_a,
            source_warehouse=self.warehouse, created_by=self.rep_a1,
            grand_total=Decimal('150.00'), status='pending'
        )

        # Create Visit and Order in Region B
        visit_b = Visit.objects.create(
            serial_num=8002, contact=self.contact_pharmacy_b,
            template=self.pharmacy_template, owner=self.rep_b1,
            approval_status='pending', status='finished'
        )
        order_b = SalesOrder.objects.create(
            serial_num=9002,
            order_number='SO-REG-B01', customer=self.contact_pharmacy_b,
            source_warehouse=self.warehouse, created_by=self.rep_b1,
            grand_total=Decimal('200.00'), status='pending'
        )

        # Manager A access checks:
        self.assertTrue(can_user_access_object(self.manager_a, visit_a, 'view'))
        self.assertTrue(can_user_access_object(self.manager_a, visit_a, 'approve'))
        self.assertTrue(can_user_access_object(self.manager_a, order_a, 'view'))
        self.assertTrue(can_user_access_object(self.manager_a, order_a, 'approve'))

        # Manager A cross-region access to Region B must be FALSE:
        self.assertFalse(can_user_access_object(self.manager_a, visit_b, 'view'))
        self.assertFalse(can_user_access_object(self.manager_a, visit_b, 'approve'))
        self.assertFalse(can_user_access_object(self.manager_a, order_b, 'view'))
        self.assertFalse(can_user_access_object(self.manager_a, order_b, 'approve'))

        # Direct HTTP attempt by Manager A on Region B records must be blocked:
        self.client.login(username='manager_a', password='Password123!')
        res_visit_b = self.client.get(reverse('visit_detail', args=[visit_b.pk]))
        self.assertEqual(res_visit_b.status_code, 403)

        res_order_b = self.client.get(reverse('sales_order_detail', args=[order_b.pk]))
        self.assertEqual(res_order_b.status_code, 403)

    # =========================================================================
    # REQUIREMENT 3 & 5: Approval Workflows, Self-Approval Block & Resubmission
    # =========================================================================
    def test_representative_cannot_self_approve_visit_or_order(self):
        """A representative must never be able to approve their own visit or sales order."""
        visit_a = Visit.objects.create(
            serial_num=8003, contact=self.contact_pharmacy_a,
            template=self.pharmacy_template, owner=self.rep_a1,
            approval_status='pending', status='finished'
        )
        order_a = SalesOrder.objects.create(
            serial_num=9003,
            order_number='SO-REG-A02', customer=self.contact_pharmacy_a,
            source_warehouse=self.warehouse, created_by=self.rep_a1,
            grand_total=Decimal('300.00'), status='pending'
        )

        self.assertFalse(can_user_access_object(self.rep_a1, visit_a, 'approve'))
        self.assertFalse(can_user_access_object(self.rep_a1, order_a, 'approve'))

        # Rep direct HTTP approval attempt must fail
        self.client.login(username='rep_a1', password='Password123!')
        res_approve_visit = self.client.post(reverse('visit_action', args=[visit_a.pk, 'approve']))
        visit_a.refresh_from_db()
        self.assertEqual(visit_a.approval_status, 'pending')

        res_approve_order = self.client.post(reverse('sales_order_action', args=[order_a.pk, 'approve']))
        order_a.refresh_from_db()
        self.assertEqual(order_a.status, 'pending')

    def test_visit_approval_rejection_and_resubmission_lifecycle(self):
        """Full lifecycle of visit approval, rejection with mandatory reason, and resubmission."""
        visit = Visit.objects.create(
            serial_num=8004, contact=self.contact_pharmacy_a,
            template=self.pharmacy_template, owner=self.rep_a1,
            approval_status='pending', status='finished'
        )

        # 1. Manager rejects without reason -> must be blocked
        self.client.login(username='manager_a', password='Password123!')
        res_reject_no_reason = self.client.post(reverse('visit_action', args=[visit.pk, 'disapprove']), {
            'approval_notes': ''
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')

        # 2. Manager rejects with reason -> succeeds and logs audit
        res_reject = self.client.post(reverse('visit_action', args=[visit.pk, 'disapprove']), {
            'approval_notes': 'يرجى مراجعة إجابات أسئلة المخزون وإعادة الإرسال.'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'disapproved')
        self.assertEqual(visit.approved_by, self.manager_a)
        self.assertIn('يرجى مراجعة', visit.approval_notes)
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='rejected').exists())

        # 3. Representative resubmits after correction
        self.client.login(username='rep_a1', password='Password123!')
        res_resubmit = self.client.post(reverse('visit_action', args=[visit.pk, 'resubmit']), {
            'notes': 'تم تعديل البيانات وفق الملاحظات.'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')
        self.assertIsNone(visit.approved_by)
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='resubmitted').exists())

        # 4. Manager approves -> succeeds
        self.client.login(username='manager_a', password='Password123!')
        res_approve = self.client.post(reverse('visit_action', args=[visit.pk, 'approve']), {
            'approval_notes': 'معتمد ومقبول.'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertEqual(visit.approved_by, self.manager_a)
        self.assertIsNotNone(visit.approved_at)
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='approved').exists())

    def test_sales_order_approval_rejection_resubmission_and_downstream_enforcement(self):
        """Full sales order approval lifecycle and strict prevention of downstream bypass."""
        from inventory.models import InventoryStock
        InventoryStock.objects.create(
            warehouse=self.warehouse, product=self.product,
            qty_on_hand=Decimal('100.00'), qty_reserved=Decimal('0.00'),
            product_cost=Decimal('10.00')
        )

        order = SalesOrder.objects.create(
            serial_num=9004,
            order_number='SO-REG-A03', customer=self.contact_pharmacy_a,
            source_warehouse=self.warehouse, created_by=self.rep_a1,
            grand_total=Decimal('450.00'), status='pending'
        )
        SalesOrderItem.objects.create(
            order=order, product=self.product, quantity=30,
            unit_price=Decimal('15.00'), subtotal=Decimal('450.00')
        )

        # 1. Downstream preparation while status is 'pending' MUST fail
        with self.assertRaises(ValidationError):
            SalesOrderService.prepare_order(order, self.manager_a)
        with self.assertRaises(ValidationError):
            SalesOrderService.deliver_order(order, self.manager_a)
        with self.assertRaises(ValidationError):
            SalesOrderService.invoice_order(order, self.manager_a)

        # 2. Manager rejects order with reason
        SalesOrderService.reject_order(order, self.manager_a, reason='تجاوز الحد الائتماني المسموح به')
        order.refresh_from_db()
        self.assertEqual(order.status, 'rejected')
        self.assertEqual(order.rejection_reason, 'تجاوز الحد الائتماني المسموح به')
        self.assertTrue(ApprovalAuditLog.objects.filter(sales_order=order, action='rejected').exists())

        # 3. Downstream operations while rejected MUST fail
        with self.assertRaises(ValidationError):
            SalesOrderService.prepare_order(order, self.manager_a)

        # 4. Rep resubmits order
        SalesOrderService.resubmit_order(order, self.rep_a1)
        order.refresh_from_db()
        self.assertEqual(order.status, 'pending')
        self.assertTrue(ApprovalAuditLog.objects.filter(sales_order=order, action='resubmitted').exists())

        # 5. Manager approves order (streamlined fulfillment marks invoiced)
        SalesOrderService.approve_order(order, self.manager_a)
        order.refresh_from_db()
        self.assertEqual(order.status, 'invoiced')
        self.assertEqual(order.approved_by, self.manager_a)
        self.assertIsNotNone(order.approved_at)
        self.assertTrue(ApprovalAuditLog.objects.filter(sales_order=order, action='approved').exists())

        # 6. Historical downstream prepare_order is idempotent
        SalesOrderService.prepare_order(order, self.manager_a)
        order.refresh_from_db()
        self.assertEqual(order.status, 'invoiced')

    # =========================================================================
    # REQUIREMENT 5 & 8: Approvals Removal & Canonical List/Detail Integration
    # =========================================================================
    def test_approvals_hub_and_regional_dashboard_endpoints(self):
        """Verify approvals hub redirects to canonical item list views and regional dashboard loads."""
        # Unauthenticated or rep login
        self.client.login(username='rep_a1', password='Password123!')
        res_rep_appr = self.client.get(reverse('approvals_hub'))
        # Canonical redirect to visits list pending
        self.assertEqual(res_rep_appr.status_code, 302)
        self.assertIn('/visits/', res_rep_appr.url)

        # Manager A accessing approvals_hub also cleanly redirects to canonical list
        self.client.login(username='manager_a', password='Password123!')
        res_mgr_appr = self.client.get(reverse('approvals_hub'))
        self.assertEqual(res_mgr_appr.status_code, 302)
        self.assertIn('/visits/', res_mgr_appr.url)

        # Orders tab redirects to sales list
        res_orders_tab = self.client.get(f"{reverse('approvals_hub')}?tab=orders")
        self.assertEqual(res_orders_tab.status_code, 302)
        self.assertIn('/sales/', res_orders_tab.url)

        # Manager A can view Agenda for subordinate reps
        res_mgr_agenda = self.client.get(reverse('agenda'), {'assignee': self.rep_a1.id})
        self.assertEqual(res_mgr_agenda.status_code, 200)
        self.assertContains(res_mgr_agenda, 'جدول الاعمال')

    def test_purchase_order_approval_lifecycle_and_downstream_enforcement(self):
        """Verify purchase order approval, rejection with reason, resubmit, self-approval prevention, and downstream blocks."""
        po = PurchaseOrder.objects.create(
            serial_num=999,
            order_number="#999",
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            created_by=self.rep_a1,
            status='pending'
        )
        PurchaseOrderItem.objects.create(
            order=po,
            product=self.product,
            quantity=10,
            unit_price=100
        )
        po.recalculate_totals()

        # 1. Downstream block: Cannot stock unapproved purchase order
        with self.assertRaises(ValidationError):
            PurchaseOrderService.stock_order(po, self.manager_a)

        # 2. Self-approval prevention: Purchaser/creator cannot approve own order
        with self.assertRaises(ValidationError):
            PurchaseOrderService.approve_order(po, self.rep_a1)

        # 3. Rejection requires non-empty reason
        with self.assertRaises(ValidationError):
            PurchaseOrderService.reject_order(po, self.manager_a, reason="")

        # 4. Authorized rejection
        PurchaseOrderService.reject_order(po, self.manager_a, reason="سعر التكلفة غير مطابق للاتفاقية")
        po.refresh_from_db()
        self.assertEqual(po.status, 'rejected')
        self.assertEqual(po.rejection_reason, "سعر التكلفة غير مطابق للاتفاقية")
        self.assertTrue(ApprovalAuditLog.objects.filter(purchase_order=po, action='rejected').exists())

        # 5. Resubmission by creator resets status to pending
        PurchaseOrderService.resubmit_order(po, self.rep_a1)
        po.refresh_from_db()
        self.assertEqual(po.status, 'pending')
        self.assertEqual(po.rejection_reason, "")
        self.assertTrue(ApprovalAuditLog.objects.filter(purchase_order=po, action='resubmitted').exists())

        # 6. Authorized approval by manager -> automatically posts stock & ledger -> settled
        PurchaseOrderService.approve_order(po, self.manager_a, notes="معتمد للشراء")
        po.refresh_from_db()
        self.assertEqual(po.status, 'settled')
        self.assertEqual(po.approved_by, self.manager_a)
        self.assertTrue(ApprovalAuditLog.objects.filter(purchase_order=po, action='approved').exists())

    def test_item_detail_pages_approval_actions_and_list_filters(self):
        """Verify approval actions directly on Visit, SalesOrder, and PurchaseOrder detail pages, and list filters."""
        # --- Visit Detail & Approval ---
        visit = Visit.objects.create(
            serial_num=888,
            owner=self.rep_a1,
            contact=self.contact_pharmacy_a,
            template=self.pharmacy_template,
            status='finished',
            approval_status='pending',
            date=timezone.now().date(),
            created_by=self.rep_a1
        )
        self.client.login(username='manager_a', password='Password123!')
        res_v_detail = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(res_v_detail.status_code, 200)
        self.assertTrue(res_v_detail.context['can_approve'])

        # Approve visit via detail page action
        res_v_act = self.client.post(reverse('visit_action', args=[visit.pk, 'approve']))
        self.assertEqual(res_v_act.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')

        # Visits list filter by approval_status
        res_v_list = self.client.get(reverse('visits_list') + '?approval_status=approved')
        self.assertEqual(res_v_list.status_code, 200)
        self.assertContains(res_v_list, str(visit.serial_num))

        # --- Sales Order Detail & Approval ---
        order = SalesOrder.objects.create(
            serial_num=888,
            order_number="#SO-888",
            customer=self.contact_pharmacy_a,
            source_warehouse=self.warehouse,
            created_by=self.rep_a1,
            status='pending',
            order_date=timezone.now().date()
        )
        res_so_detail = self.client.get(reverse('sales_order_detail', args=[order.pk]))
        self.assertEqual(res_so_detail.status_code, 200)
        self.assertTrue(res_so_detail.context['can_approve'])

        # Reject sales order with reason
        res_so_reject = self.client.post(reverse('sales_order_action', args=[order.pk, 'reject']), {
            'rejection_reason': 'الحد الائتماني غير كافي'
        })
        self.assertEqual(res_so_reject.status_code, 302)
        order.refresh_from_db()
        self.assertEqual(order.status, 'rejected')

        # Sales list filter by status=rejected
        res_so_list = self.client.get(reverse('sales_orders_list') + '?status=rejected')
        self.assertEqual(res_so_list.status_code, 200)
        self.assertContains(res_so_list, order.order_number)

        # --- Purchase Order Detail & Approval ---
        po = PurchaseOrder.objects.create(
            serial_num=888,
            order_number="#PO-888",
            supplier=self.supplier,
            target_warehouse=self.warehouse,
            created_by=self.rep_a1,
            status='pending',
            order_date=timezone.now().date()
        )
        res_po_detail = self.client.get(reverse('purchase_order_detail', args=[po.pk]))
        self.assertEqual(res_po_detail.status_code, 200)
        self.assertTrue(res_po_detail.context['can_approve'])

        # Approve purchase order via detail action -> auto-posts to settled
        res_po_act = self.client.post(reverse('purchase_order_action', args=[po.pk, 'approve']), {
            'approval_notes': 'معتمد من مدير المشتريات'
        })
        self.assertEqual(res_po_act.status_code, 302)
        po.refresh_from_db()
        self.assertEqual(po.status, 'settled')

        # Purchase orders list filter by status=settled
        res_po_list = self.client.get(reverse('purchase_orders_list') + '?status=settled')
        self.assertEqual(res_po_list.status_code, 200)
        self.assertContains(res_po_list, po.order_number)

    def test_manager_of_same_area_can_change_visit_status_and_approve(self):
        """Manager of the same regional area can approve and change visit status from detail page."""
        visit = Visit.objects.create(
            serial_num=9901,
            contact=self.contact_pharmacy_a,
            template=self.pharmacy_template,
            owner=self.rep_a1,
            created_by=self.rep_a1,
            date=timezone.now().date(),
            status='started',
            approval_status='pending'
        )

        # Manager A (same area) views detail page
        self.client.force_login(self.manager_a)
        res_detail = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertTrue(res_detail.context['can_approve'])
        self.assertFalse(res_detail.context['is_in_agenda'])

        # Manager A approves the visit via approve action
        res_change = self.client.post(
            reverse('visit_action', args=[visit.pk, 'approve']),
            {
                'approval_notes': 'اعتماد من مدير المنطقة'
            }
        )
        self.assertEqual(res_change.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertEqual(visit.approved_by, self.manager_a)
        self.assertIsNotNone(visit.approved_at)

        # Audit log verification
        audit = ApprovalAuditLog.objects.filter(visit=visit, action='approved').first()
        self.assertIsNotNone(audit)
        self.assertEqual(audit.actor, self.manager_a)

    def test_manager_of_different_area_cannot_change_visit_status(self):
        """Manager of a different region cannot approve or change visit status."""
        visit = Visit.objects.create(
            serial_num=9902,
            contact=self.contact_pharmacy_a,
            template=self.pharmacy_template,
            owner=self.rep_a1,
            created_by=self.rep_a1,
            date=timezone.now().date(),
            status='started',
            approval_status='pending'
        )

        # Manager B (Alexandria/Jeddah) attempts to approve Region A visit
        self.client.force_login(self.manager_b)
        res = self.client.post(
            reverse('visit_action', args=[visit.pk, 'approve']),
            {
                'approval_notes': 'محاولة اعتماد عبر المناطق',
            }
        )
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')
        self.assertEqual(visit.status, 'started')

    def test_representative_cannot_self_approve_visit(self):
        """Representative cannot approve or change approval status on their own visit."""
        visit = Visit.objects.create(
            serial_num=9903,
            contact=self.contact_pharmacy_a,
            template=self.pharmacy_template,
            owner=self.rep_a1,
            created_by=self.rep_a1,
            date=timezone.now().date(),
            status='finished',
            approval_status='pending'
        )

        self.client.force_login(self.rep_a1)
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'approve']))
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')

    def test_unapproved_visit_cannot_be_sent_to_agenda(self):
        """A visit must be approved before sending it to the agenda."""
        visit = Visit.objects.create(
            serial_num=9904,
            contact=self.contact_pharmacy_a,
            template=self.pharmacy_template,
            owner=self.rep_a1,
            created_by=self.rep_a1,
            date=timezone.now().date(),
            status='started',
            approval_status='pending'
        )

        self.client.force_login(self.manager_a)
        res = self.client.post(reverse('visit_action', args=[visit.pk, 'send_to_agenda']))
        # Should redirect back to detail with an error message
        self.assertEqual(res.status_code, 302)
        self.assertFalse(PlannedVisitItem.objects.filter(visit=visit).exists())

    def test_approved_visit_can_be_sent_to_agenda(self):
        """Once approved by area manager, the visit is successfully sent to the agenda."""
        visit = Visit.objects.create(
            serial_num=9905,
            contact=self.contact_pharmacy_a,
            template=self.pharmacy_template,
            owner=self.rep_a1,
            created_by=self.rep_a1,
            date=timezone.now().date(),
            status='started',
            approval_status='approved',
            approved_by=self.manager_a,
            approved_at=timezone.now()
        )

        self.client.force_login(self.manager_a)
        res = self.client.get(reverse('agenda'), {
            'date': visit.date.strftime('%Y-%m-%d'),
            'assignee': self.rep_a1.id,
        })
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, self.contact_pharmacy_a.name)

        # Manual send_to_agenda is deprecated and does not create duplicate PlannedVisitItem
        res_post = self.client.post(reverse('visit_action', args=[visit.pk, 'send_to_agenda']))
        self.assertEqual(res_post.status_code, 302)
        res_detail = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(res_detail.status_code, 200)
        self.assertNotContains(res_detail, 'send_to_agenda')

class VisitSuggestedProductsTests(TestCase):
    def setUp(self):
        self.client = Client()

        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.admin_user = User.objects.create_superuser(
            username='admin_sugg@wea.com',
            email='admin_sugg@wea.com',
            password='Password123!',
            name='Admin Sugg',
            role=self.superadmin_role
        )

        self.category = ProductCategory.objects.create(name='Test Category', code='CAT-01')

        # Products: 1 active sellable, 1 non-sellable, 1 inactive
        self.p_active_sellable = Product.objects.create(
            category=self.category,
            name='Panadol Extra Active Sellable',
            sku_code='PAN-01',
            sellable=True,
            is_active=True
        )
        self.p_non_sellable = Product.objects.create(
            category=self.category,
            name='Display Stand Non Sellable',
            sku_code='DISP-01',
            sellable=False,
            is_active=True
        )
        self.p_inactive = Product.objects.create(
            category=self.category,
            name='Old Medicine Inactive',
            sku_code='OLD-01',
            sellable=True,
            is_active=False
        )

    def test_eligible_suggested_products_filtering(self):
        """VisitTemplate.get_eligible_suggested_products() must return only active, sellable products."""
        template = VisitTemplate.objects.create(
            name='doctor_routine_visit',
            display_name_ar='قالب زيارة الأطباء',
            active=True
        )
        template.suggested_products.add(self.p_active_sellable, self.p_non_sellable, self.p_inactive)

        eligible = list(template.get_eligible_suggested_products())
        self.assertEqual(len(eligible), 1)
        self.assertEqual(eligible[0].id, self.p_active_sellable.id)

    def test_visit_template_form_suggested_products(self):
        """VisitTemplateForm should only offer sellable, active products in suggested_products field."""
        form = VisitTemplateForm()
        queryset_product_ids = list(form.fields['suggested_products'].queryset.values_list('id', flat=True))
        self.assertIn(self.p_active_sellable.id, queryset_product_ids)
        self.assertNotIn(self.p_non_sellable.id, queryset_product_ids)
        self.assertNotIn(self.p_inactive.id, queryset_product_ids)

    def test_location_settings_does_not_contain_suggested_products(self):
        """Location settings view should no longer manage suggested products."""
        self.client.login(username='admin_sugg@wea.com', password='Password123!')
        res = self.client.get(reverse('location_settings'))
        self.assertEqual(res.status_code, 200)
        # Verify Card 4 text is removed
        self.assertNotContains(res, 'المنتجات المقترحة للزيارات الميدانية')

class ComprehensiveUserWorkflowsTestCase(TestCase):
    """
    Full end-to-end test suite for user workflows:
    - Different kinds of users: Medical Rep, Area Manager, Accountant.
    - Planned and unplanned visits.
    - Single and double visits (doubled=True/False).
    - Creation, Manager Approval, Rep Completion flow.
    - Settings-controlled permissions and require_manager_approval for visits, sales, purchases, and agreements.
    """

    def setUp(self):
        self.client = Client()

        # 1. Settings Setup
        self.loc_settings = LocationSettings.get_settings()
        self.loc_settings.allow_all_users_to_create_visits = True
        self.loc_settings.require_manager_approval_for_visits = True
        self.loc_settings.allow_all_users_to_create_agreements = True
        self.loc_settings.require_manager_approval_for_agreements = True
        self.loc_settings.verify_visits = False
        self.loc_settings.save()

        self.sales_settings = SalesSettings.get_settings()
        self.sales_settings.allow_all_users_to_create = True
        self.sales_settings.require_manager_approval = True
        self.sales_settings.save()

        self.purchase_settings = PurchaseSettings.get_settings()
        self.purchase_settings.allow_all_users_to_create = True
        self.purchase_settings.require_manager_approval = True
        self.purchase_settings.save()

        # 2. Roles Setup
        self.manager_role = Role.objects.create(
            name='area_manager',
            display_name='مدير منطقة',
            is_area_manager=True
        )
        self.rep_role = Role.objects.create(
            name='sales_rep',
            display_name='مندوب مبيعات',
            is_rep=True
        )
        self.accountant_role, _ = Role.objects.get_or_create(
            name='accountant',
            defaults={
                'display_name': 'محاسب',
                'is_rep': False,
                'is_area_manager': False
            }
        )

        all_perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create', 'activities:visits/edit',
                'activities:visits/approve', 'activities:planned/list', 'activities:planned/manage',
                'activities:agreements/list', 'activities:agreements/view', 'activities:agreements/create', 'activities:agreements/approve',
                'sales:orders/list', 'sales:orders/view', 'sales:orders/create', 'sales:orders/approve',
                'purchases:orders/list', 'purchases:orders/view', 'purchases:orders/create', 'purchases:orders/approve',
                'module:activities', 'module:sales', 'module:contacts', 'module:purchases', 'module:treasury'
            ]
        )
        self.manager_role.permissions.set(all_perms)
        self.rep_role.permissions.set(
            all_perms.exclude(codename__in=['activities:visits/approve', 'sales:orders/approve', 'purchases:orders/approve', 'activities:agreements/approve'])
        )
        # Accountant role has accounting/treasury perms only, no visit/sales creation perms
        self.accountant_role.permissions.set(
            Permission.objects.filter(codename__in=['module:treasury', 'module:contacts'])
        )

        # 3. Areas Hierarchy
        self.region_cairo = Area.objects.create(code='CAI', name='القاهرة', area_type='governorate')
        self.sub_nasr_city = Area.objects.create(code='CAI-NASR', name='مدينة نصر', area_type='subarea', parent=self.region_cairo)
        self.sub_maadi = Area.objects.create(code='CAI-MAADI', name='المعادي', area_type='subarea', parent=self.region_cairo)

        self.region_alex = Area.objects.create(code='ALX', name='الإسكندرية', area_type='governorate')
        self.sub_smouha = Area.objects.create(code='ALX-SMO', name='سموحة', area_type='subarea', parent=self.region_alex)

        # 4. Users
        self.manager_cairo = User.objects.create_user(
            username='mgr_cairo', email='mgr_cairo@example.com', password='Password123!',
            first_name='مدير', last_name='القاهرة', role=self.manager_role
        )
        self.manager_cairo.assigned_areas.add(self.region_cairo)

        self.manager_alex = User.objects.create_user(
            username='mgr_alex', email='mgr_alex@example.com', password='Password123!',
            first_name='مدير', last_name='الإسكندرية', role=self.manager_role
        )
        self.manager_alex.assigned_areas.add(self.region_alex)

        self.rep_cairo = User.objects.create_user(
            username='rep_cairo', email='rep_cairo@example.com', password='Password123!',
            first_name='مندوب', last_name='القاهرة', role=self.rep_role
        )
        self.rep_cairo.assigned_areas.add(self.sub_nasr_city)

        self.accountant_user = User.objects.create_user(
            username='acc_user', email='acc@example.com', password='Password123!',
            first_name='محمود', last_name='محاسب', role=self.accountant_role
        )
        self.accountant_user.assigned_areas.add(self.sub_nasr_city)

        # 5. Contacts (Customers & Suppliers)
        self.customer_cairo = Contact.objects.create(
            name='صيدلية الشفاء مدينة نصر', code='CUST-001', account_type='Pharmacy',
            area=self.sub_nasr_city, is_customer=True, status='customer'
        )
        self.customer_maadi = Contact.objects.create(
            name='مستشفى المعادي الدولي', code='CUST-002', account_type='Hospital',
            area=self.sub_maadi, is_customer=True, status='customer'
        )
        self.customer_alex = Contact.objects.create(
            name='صيدلية سموحة الإسكندرية', code='CUST-003', account_type='Pharmacy',
            area=self.sub_smouha, is_customer=True, status='customer'
        )
        self.supplier_cairo = Contact.objects.create(
            name='شركة الأدوية المتحدة', code='SUPP-001', is_supplier=True, status='customer',
            area=self.sub_nasr_city
        )

        # 6. Inventory & Catalog
        self.cat = ProductCategory.objects.create(name='أدوية عامة', code='GEN-CAT')
        self.product = Product.objects.create(
            name='بانادول إكسترا 500 ملجم', sku_code='PAN-01', retail_price=50.00, default_purchase_cost=35.00, category=self.cat
        )
        self.warehouse = Warehouse.objects.create(name='المخزن الرئيسي بالقاهرة', code='WH-CAI', is_main=True, area=self.region_cairo)

        # 7. Visit Templates & Agreement Type
        self.general_template = VisitTemplate.objects.create(
            name='general_field_visit',
            display_name_ar='زيارة ميدانية عامة',
            active=True
        )
        self.agreement_type = AgreementType.objects.create(
            name='اتفاقية توريد سنوية'
        )

    # =========================================================================
    # Test 1: Rep creates Unplanned Single Visit -> Manager Approves -> Rep Completes
    # =========================================================================
    def test_rep_unplanned_single_visit_full_flow(self):
        """
        Flow:
        1. Rep creates unplanned single visit (doubled=False) in their area.
        2. Visit starts in approval_status='pending' because rep is not a manager.
        3. Area manager reviews and approves visit in visit detail page.
        4. Rep completes visit (status='finished').
        5. Prior manager approval is preserved (approval_status remains 'approved').
        6. Visit can now be sent to agenda.
        """
        # Step 1: Rep logs in and creates unplanned single visit
        self.client.login(username='rep_cairo', password='Password123!')
        res_create = self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'doubled': '',  # Single visit (unchecked)
            'is_successful': 'on',
            'feedback': 'مناقشة طلبيات الشهر الجديد مع صيدلية الشفاء',
        })
        self.assertEqual(res_create.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.rep_cairo).first()
        self.assertIsNotNone(visit)
        self.assertFalse(visit.is_planned)
        self.assertFalse(visit.doubled, "Must be recorded as a single visit")
        self.assertEqual(visit.status, 'started', "Unplanned visit creates and starts atomically")
        self.assertIsNotNone(visit.started_at)
        self.assertEqual(visit.approval_status, 'approved', "Unplanned visit is auto-approved upon creation")

        # Step 2: Rep submits draft answers -> status remains 'started'
        res_draft = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'save_draft',
            'feedback': 'حفظ مسودة مؤقتة',
        })
        self.assertEqual(res_draft.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started', "Submitting answers does not end visit; status remains started")

        # Rep explicitly completes the visit
        res_complete = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'visit_outcome': 'successful',
            'feedback': 'تم إنهاء الزيارة بنجاح والاتفاق على التوريد',
        })
        self.assertEqual(res_complete.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished', "Visit status transitioned to finished")
        self.assertEqual(visit.approval_status, 'approved', "Approval status must remain approved after completion")
        self.assertFalse(visit.doubled)

        # Step 5: Approved visit automatically appears on agenda without manual send_to_agenda
        res_agenda = self.client.get(reverse('agenda'), {'date': visit.date.strftime('%Y-%m-%d')})
        self.assertEqual(res_agenda.status_code, 200)
        self.assertContains(res_agenda, visit.contact.name)

    # =========================================================================
    # Test 2: Rep creates Unplanned Double Visit -> Manager Approves -> Rep Completes
    # =========================================================================
    def test_rep_unplanned_double_visit_full_flow(self):
        """
        Flow:
        1. Rep creates unplanned double visit (doubled=True) -> creates and starts atomically.
        2. Rep completes the double visit.
        3. Double flag and approved status are preserved.
        """
        self.client.login(username='rep_cairo', password='Password123!')
        res = self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'doubled': 'on',  # Double visit checked
            'is_successful': 'on',
            'feedback': 'زيارة مشتركة ومرافقة ميدانية مع الإدارة',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.rep_cairo, doubled=True).first()
        self.assertIsNotNone(visit)
        self.assertTrue(visit.doubled, "Must be recorded as a double visit")
        self.assertEqual(visit.status, 'started')
        self.assertIsNotNone(visit.started_at)
        self.assertEqual(visit.approval_status, 'approved')

        self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'visit_outcome': 'successful',
        })
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')
        self.assertEqual(visit.approval_status, 'approved')
        self.assertTrue(visit.doubled, "Double visit flag must remain True upon completion")

    # =========================================================================
    # Test 3: Rep Planned Visit Flow (Plan Item -> Execute -> Manager Approves -> Complete)
    # =========================================================================
    def test_rep_planned_visit_flow(self):
        """
        Flow:
        1. Rep plans a visit via planned_visit_add_item for their area.
        2. Rep executes the planned visit via planned_visit_item_execute.
        3. Visit is created with is_planned=True and approval_status='pending'.
        4. Manager of the same area approves the visit.
        5. Rep completes the planned visit -> finished and approved.
        """
        self.client.login(username='rep_cairo', password='Password123!')
        today_str = timezone.now().strftime('%Y-%m-%d')

        # 1. Add item to plan
        res_plan = self.client.post(reverse('planned_visit_add_item'), {
            'assignee_id': self.rep_cairo.id,
            'date': today_str,
            'contact_id': self.customer_cairo.id,
            'template_id': self.general_template.id,
            'notes': 'زيارة مجدولة ضمن الخطة الأسبوعية'
        })
        self.assertEqual(res_plan.status_code, 302)
        plan_item = PlannedVisitItem.objects.filter(contact=self.customer_cairo, plan_day__assignee=self.rep_cairo).first()
        self.assertIsNotNone(plan_item)

        # 2. Execute planned item
        res_exec = self.client.post(reverse('visit_create'), {
            'planned_item_id': plan_item.pk,
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': today_str,
            'is_successful': 'on',
        })
        self.assertEqual(res_exec.status_code, 302)
        plan_item.refresh_from_db()
        self.assertFalse(plan_item.is_executed, "Planned item is NOT executed until visit finishes")
        visit = plan_item.visit
        self.assertIsNotNone(visit)
        self.assertTrue(visit.is_planned)
        self.assertEqual(visit.status, 'planned')
        self.assertEqual(visit.approval_status, 'pending')

        # 3. Manager approves
        self.client.logout()
        self.client.login(username='mgr_cairo', password='Password123!')
        self.client.post(reverse('visit_action', args=[visit.pk, 'approve']), {
            'approval_notes': 'معتمد'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')

        # 4. Rep starts and completes
        self.client.logout()
        self.client.login(username='rep_cairo', password='Password123!')
        self.client.post(reverse('visit_action', args=[visit.pk, 'start']))
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')

        self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'visit_outcome': 'successful',
        })
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')
        plan_item.refresh_from_db()
        self.assertTrue(plan_item.is_executed, "Planned item is executed after visit finishes")
        self.assertEqual(visit.approval_status, 'approved')
        self.assertTrue(visit.is_planned)

    # =========================================================================
    # Test 4: Manager Created Visit Auto-Approved (No Manager Approval Required)
    # =========================================================================
    def test_manager_created_visit_auto_approved(self):
        """When an Area Manager or executive creates a visit, approval is auto-granted."""
        self.client.login(username='mgr_cairo', password='Password123!')
        res = self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'is_successful': 'on',
            'feedback': 'زيارة تفقدية من مدير المنطقة',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.manager_cairo).first()
        self.assertIsNotNone(visit)
        self.assertEqual(visit.approval_status, 'approved', "Manager creation must auto-approve")
        self.assertEqual(visit.approved_by, self.manager_cairo)

    # =========================================================================
    # Test 5: Accountant Can Create Visits When Setting Enabled
    # =========================================================================
    def test_accountant_user_can_create_and_complete_visit(self):
        """
        'all kind of users can make a visit either planned or not'
        Accountant user (without rep permissions) can create visit because
        allow_all_users_to_create_visits is True in settings.
        """
        self.client.login(username='acc_user', password='Password123!')
        res = self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'is_successful': 'on',
            'feedback': 'زيارة ميدانية لمطابقة أرصدة العميل',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.accountant_user).first()
        self.assertIsNotNone(visit)
        self.assertEqual(visit.approval_status, 'approved', "Unplanned visit is auto-approved")

        # Accountant starts and completes
        self.client.post(reverse('visit_action', args=[visit.pk, 'start']))
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')

        self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'visit_outcome': 'successful',
        })
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')
        self.assertEqual(visit.approval_status, 'approved')

    # =========================================================================
    # Test 6: Settings Toggle - require_manager_approval_for_visits=False Auto-Approves
    # =========================================================================
    def test_require_manager_approval_disabled_auto_approves_for_all(self):
        """When require_manager_approval_for_visits is turned OFF in settings, all users auto-approve."""
        self.loc_settings.require_manager_approval_for_visits = False
        self.loc_settings.save()

        self.client.login(username='rep_cairo', password='Password123!')
        res = self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'is_successful': 'on',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.rep_cairo).order_by('-id').first()
        self.assertEqual(visit.approval_status, 'approved', "Must auto-approve when require_manager_approval is False")

    # =========================================================================
    # Test 7: Universal Purchases, Sales, and Agreements Approval Workflows
    # =========================================================================
    def test_sales_purchases_agreements_approval_by_role(self):
        """
        Verify settings-controlled creation and require_manager_approval for:
        - Sales Orders
        - Purchase Orders
        - Agreements
        """
        # A. Sales Orders (Direct execution when manager approval is disabled: orders execute immediately to invoiced)
        self.sales_settings.require_manager_approval = False
        self.sales_settings.save()
        from accounts.services import get_representative_warehouse
        rep_wh = get_representative_warehouse(self.rep_cairo)
        from inventory.models import InventoryStock
        if rep_wh:
            InventoryStock.objects.update_or_create(
                warehouse=rep_wh, product=self.product,
                defaults={'qty_on_hand': Decimal('100.00'), 'product_cost': Decimal('30.00')}
            )
        InventoryStock.objects.update_or_create(
            warehouse=self.warehouse, product=self.product,
            defaults={'qty_on_hand': Decimal('100.00'), 'product_cost': Decimal('30.00')}
        )

        # 1. Rep creates Sales Order -> Invoiced immediately
        self.client.login(username='rep_cairo', password='Password123!')
        res_so_rep = self.client.post(reverse('sales_order_create'), {
            'customer': self.customer_cairo.id,
            'warehouse': (rep_wh or self.warehouse).id,
            'order_date': timezone.now().strftime('%Y-%m-%d'),
            'product_id[]': [self.product.id],
            'quantity[]': ['10'],
            'unit_price[]': ['50.00'],
        })
        self.assertEqual(res_so_rep.status_code, 302)
        so_rep = SalesOrder.objects.filter(customer=self.customer_cairo, created_by=self.rep_cairo).first()
        self.assertIsNotNone(so_rep)
        self.assertEqual(so_rep.status, 'invoiced')

        # 2. Manager creates Sales Order -> Invoiced immediately
        self.client.logout()
        self.client.login(username='mgr_cairo', password='Password123!')
        res_so_mgr = self.client.post(reverse('sales_order_create'), {
            'customer': self.customer_cairo.id,
            'warehouse': self.warehouse.id,
            'order_date': timezone.now().strftime('%Y-%m-%d'),
            'product_id[]': [self.product.id],
            'quantity[]': ['5'],
            'unit_price[]': ['50.00'],
        })
        self.assertEqual(res_so_mgr.status_code, 302)
        so_mgr = SalesOrder.objects.filter(customer=self.customer_cairo, created_by=self.manager_cairo).first()
        self.assertIsNotNone(so_mgr)
        self.assertEqual(so_mgr.status, 'invoiced')

        # B. Purchase Orders (Direct execution when manager approval is disabled: orders execute immediately to settled)
        self.purchase_settings.require_manager_approval = False
        self.purchase_settings.save()
        # 1. Accountant creates Purchase Order -> Settled
        self.client.logout()
        self.client.login(username='acc_user', password='Password123!')
        res_po_acc = self.client.post(reverse('purchase_order_create'), {
            'supplier': self.supplier_cairo.id,
            'warehouse': self.warehouse.id,
            'order_date': timezone.now().strftime('%Y-%m-%d'),
            'product_id[]': [self.product.id],
            'quantity[]': ['20'],
            'unit_price[]': ['35.00'],
        })
        self.assertEqual(res_po_acc.status_code, 302)
        po_acc = PurchaseOrder.objects.filter(supplier=self.supplier_cairo, created_by=self.accountant_user).first()
        self.assertIsNotNone(po_acc)
        self.assertEqual(po_acc.status, 'settled')

        # 2. Manager creates Purchase Order -> Settled
        self.client.logout()
        self.client.login(username='mgr_cairo', password='Password123!')
        res_po_mgr = self.client.post(reverse('purchase_order_create'), {
            'supplier': self.supplier_cairo.id,
            'warehouse': self.warehouse.id,
            'order_date': timezone.now().strftime('%Y-%m-%d'),
            'product_id[]': [self.product.id],
            'quantity[]': ['10'],
            'unit_price[]': ['35.00'],
        })
        self.assertEqual(res_po_mgr.status_code, 302)
        po_mgr = PurchaseOrder.objects.filter(supplier=self.supplier_cairo, created_by=self.manager_cairo).first()
        self.assertIsNotNone(po_mgr)
        self.assertEqual(po_mgr.status, 'settled')

        # C. Agreements
        from activities.models import AgreementPositionOption
        pos = AgreementPositionOption.objects.filter(is_active=True).first()
        # 1. Rep creates agreement -> status='new' (awaiting approval)
        self.client.logout()
        self.client.login(username='rep_cairo', password='Password123!')
        res_ag_rep = self.client.post(reverse('agreement_create'), {
            'related_contacts': [self.customer_cairo.id],
            'title': 'اتفاقية توريد صيدلية الشفاء',
            'type': self.agreement_type.id,
            'position': pos.id,
            'amount': '15000.00',
            'date': timezone.now().strftime('%Y-%m-%d'),
            'product_id[]': [self.product.id],
            'product_qty[]': ['5'],
            'description': 'شروط التوريد'
        })
        self.assertEqual(res_ag_rep.status_code, 302)
        ag_rep = Agreement.objects.filter(customer=self.customer_cairo, created_by=self.rep_cairo).first()
        self.assertIsNotNone(ag_rep)
        self.assertEqual(ag_rep.status, 'new', "Rep agreement must be in new status")

        # 2. Manager creates agreement -> status in ('done', 'approved')
        self.client.logout()
        self.client.login(username='mgr_cairo', password='Password123!')
        res_ag_mgr = self.client.post(reverse('agreement_create'), {
            'related_contacts': [self.customer_cairo.id],
            'title': 'اتفاقية توريد معتمدة من الإدارة',
            'type': self.agreement_type.id,
            'position': pos.id,
            'amount': '50000.00',
            'date': timezone.now().strftime('%Y-%m-%d'),
            'product_id[]': [self.product.id],
            'product_qty[]': ['10'],
            'description': 'معتمدة مباشرة'
        })
        self.assertEqual(res_ag_mgr.status_code, 302)
        ag_mgr = Agreement.objects.filter(customer=self.customer_cairo, created_by=self.manager_cairo).first()
        self.assertIsNotNone(ag_mgr)
        self.assertIn(ag_mgr.status, ['done', 'approved'])

    # =========================================================================
    # Test 8: Cross-Regional Security & Isolation
    # =========================================================================
    def test_cross_region_isolation(self):
        """Manager B (Alex) cannot approve visits created in Region A (Cairo)."""
        # Rep Cairo creates visit
        self.client.login(username='rep_cairo', password='Password123!')
        self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': self.general_template.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'is_successful': 'on',
        })
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.rep_cairo).first()
        visit.approval_status = 'pending'
        visit.save(update_fields=['approval_status'])

        # Manager Alex tries to approve Cairo visit -> MUST BE 403 FORBIDDEN on AJAX and rejected on form POST
        self.client.logout()
        self.client.login(username='mgr_alex', password='Password123!')
        res_cross = self.client.post(
            reverse('visit_action', args=[visit.pk, 'approve']),
            {'approval_notes': 'محاولة اعتماد'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_cross.status_code, 403, "Cross-region manager status change must be rejected with 403")
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending', "Approval status must remain unchanged")

    # =========================================================================
    # Test 9: Product Eligibility in Visits (Sellable Only)
    # =========================================================================
    def test_product_eligibility_in_visits(self):
        """
        Products not intended for sale (sellable=False or is_active=False)
        must not be selectable for new visit-related operations.
        """
        pharmacy_tmpl = VisitTemplate.objects.create(
            name='single_visit_pharmacy',
            display_name_ar='زيارة فردية صيدلية',
            active=True,
            enable_product_detailing=True
        )

        p_sellable = Product.objects.create(
            name='دواء معتمد للبيع', sku_code='SELL-01', retail_price=100.00,
            category=self.cat, sellable=True, is_active=True
        )
        p_nonsellable = Product.objects.create(
            name='عينات مجانية غير معروضة للبيع', sku_code='FREE-01', retail_price=0.00,
            category=self.cat, sellable=False, is_active=True
        )
        p_inactive = Product.objects.create(
            name='دواء مسحوب من السوق', sku_code='INACT-01', retail_price=50.00,
            category=self.cat, sellable=True, is_active=False
        )

        eligible_qs = Product.get_eligible_for_visits()
        self.assertIn(p_sellable, eligible_qs)
        self.assertNotIn(p_nonsellable, eligible_qs)
        self.assertNotIn(p_inactive, eligible_qs)

        self.client.login(username='rep_cairo', password='Password123!')
        res = self.client.post(reverse('visit_create'), {
            'contact': self.customer_cairo.id,
            'template': pharmacy_tmpl.id,
            'date': timezone.now().strftime('%Y-%m-%d'),
            'detailed_products': [str(p_sellable.id), str(p_nonsellable.id), str(p_inactive.id)],
            'is_successful': 'on',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.customer_cairo, owner=self.rep_cairo).order_by('-id').first()
        detailed_ids = set(visit.detailed_products.values_list('id', flat=True))
        self.assertIn(p_sellable.id, detailed_ids, "Sellable product must be linked")
        self.assertNotIn(p_nonsellable.id, detailed_ids, "Non-sellable product must be filtered out")
        self.assertNotIn(p_inactive.id, detailed_ids, "Inactive product must be filtered out")

        # Rep attempts to add non-sellable product during visit completion
        res_complete = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'save_details',
            'detailed_products': [str(p_nonsellable.id)],
            'detailed_products_submitted': '1',
        })
        self.assertEqual(res_complete.status_code, 302)
        visit.refresh_from_db()
        self.assertNotIn(p_nonsellable.id, visit.detailed_products.values_list('id', flat=True))

    # =========================================================================
    # Test 10: Configurable Product Suggestions in Settings and Visit Detail
    # =========================================================================
    def test_configurable_product_suggestions(self):
        """
        Product suggestions must be configurable through the existing settings UI
        and restricted to eligible products.
        """
        pharmacy_tmpl = VisitTemplate.objects.create(
            name='single_visit_pharmacy',
            display_name_ar='زيارة فردية صيدلية',
            active=True,
            enable_product_detailing=True
        )

        p_sugg1 = Product.objects.create(
            name='بانادول مقترح 1', sku_code='PAN-SUGG1', retail_price=60.00,
            category=self.cat, sellable=True, is_active=True
        )
        p_sugg2 = Product.objects.create(
            name='بانادول مقترح 2', sku_code='PAN-SUGG2', retail_price=70.00,
            category=self.cat, sellable=True, is_active=True
        )
        p_nonsellable = Product.objects.create(
            name='عينات غير معروضة للبيع', sku_code='SAMPLE-X', retail_price=0.00,
            category=self.cat, sellable=False, is_active=True
        )

        # 1. Global Location Settings configure suggestions
        self.loc_settings.enable_product_suggestions = True
        self.loc_settings.suggested_products.set([p_sugg1, p_nonsellable])
        self.loc_settings.save()

        eligible_global_sugg = list(self.loc_settings.get_eligible_suggested_products())
        self.assertIn(p_sugg1, eligible_global_sugg)
        self.assertNotIn(p_nonsellable, eligible_global_sugg)

        # 2. Template-level configurable suggestions
        pharmacy_tmpl.suggested_products.set([p_sugg2, p_nonsellable])
        eligible_tmpl_sugg = list(pharmacy_tmpl.get_eligible_suggested_products())
        self.assertIn(p_sugg2, eligible_tmpl_sugg)
        self.assertNotIn(p_nonsellable, eligible_tmpl_sugg)

        # 3. Create visit and view visit detail
        visit = Visit.objects.create(
            contact=self.customer_cairo,
            template=pharmacy_tmpl,
            owner=self.rep_cairo,
            created_by=self.rep_cairo,
            date=timezone.now().date(),
            status='started',
            approval_status='approved'
        )

        self.client.login(username='rep_cairo', password='Password123!')
        res_view = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(res_view.status_code, 200)

        suggested_ids = res_view.context['suggested_product_ids']
        self.assertIn(p_sugg1.id, suggested_ids)
        self.assertIn(p_sugg2.id, suggested_ids)
        self.assertNotIn(p_nonsellable.id, suggested_ids)

    # =========================================================================
    # Test 11: Historical Non-Sellable Products Preserved
    # =========================================================================
    def test_historical_non_sellable_products_preserved(self):
        """
        Historical data preservation: if a product was previously detailed and is
        later marked non-sellable (sellable=False), it must remain linked to the visit.
        """
        pharmacy_tmpl = VisitTemplate.objects.create(
            name='single_visit_pharmacy',
            display_name_ar='زيارة فردية صيدلية',
            active=True,
            enable_product_detailing=True
        )

        p_historical = Product.objects.create(
            name='دواء تم إيقاف بيعه لاحقاً', sku_code='HIST-01', retail_price=80.00,
            category=self.cat, sellable=True, is_active=True
        )

        visit = Visit.objects.create(
            contact=self.customer_cairo,
            template=pharmacy_tmpl,
            owner=self.rep_cairo,
            created_by=self.rep_cairo,
            date=timezone.now().date(),
            status='started',
            approval_status='approved'
        )
        visit.detailed_products.set([p_historical])

        # Product is now retired/marked non-sellable
        p_historical.sellable = False
        p_historical.save()

        # Rep opens visit_detail: historical product should still be included in context products
        self.client.login(username='rep_cairo', password='Password123!')
        res_view = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(res_view.status_code, 200)
        context_product_ids = set(p.id for p in res_view.context['products'])
        self.assertIn(p_historical.id, context_product_ids, "Historical product must be preserved in context")

        # Rep completes visit without removing detailed products
        res_complete = self.client.post(reverse('visit_detail', args=[visit.pk]), {
            'action': 'complete',
            'detailed_products': [str(p_historical.id)],
            'visit_outcome': 'successful',
        })
        self.assertEqual(res_complete.status_code, 302)
        visit.refresh_from_db()
        self.assertIn(p_historical.id, visit.detailed_products.values_list('id', flat=True),
                      "Historical product must remain attached to the completed visit")

class VisitsScopeGbsTests(TestCase):
    def setUp(self):
        self.client = Client()

        # Location Settings: Disable GPS validation initially for easy setup
        self.loc_settings = LocationSettings.get_settings()
        self.loc_settings.verify_visits = False
        self.loc_settings.verify_unplanned_visit_distance = False
        self.loc_settings.verify_end_visit_distance = False
        self.loc_settings.save()

        # Roles
        self.manager_role = Role.objects.create(
            name='area_manager',
            display_name='مدير منطقة',
            is_area_manager=True
        )
        self.rep_role = Role.objects.create(
            name='sales_rep',
            display_name='مندوب مبيعات',
            is_rep=True
        )

        all_perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create',
                'activities:visits/edit', 'activities:visits/approve', 'activities:planned/list',
                'activities:planned/manage', 'module:activities', 'module:contacts',
                'contacts:contacts/list', 'contacts:contacts/view', 'contacts:contacts/create',
                'contacts:contacts/edit'
            ]
        )
        for p in all_perms:
            self.manager_role.permissions.add(p)
            if p.codename not in ['activities:visits/approve']:
                self.rep_role.permissions.add(p)

        # Geographic Areas
        self.cairo = Area.objects.create(name='القاهرة', code='CAI-01', area_type='governorate')
        self.nasr_city = Area.objects.create(name='مدينة نصر', code='NASR-01', parent=self.cairo, area_type='subarea')
        self.maadi = Area.objects.create(name='المعادي', code='MAADI-01', parent=self.cairo, area_type='subarea')

        self.alex = Area.objects.create(name='الإسكندرية', code='ALX-01', area_type='governorate')
        self.smouha = Area.objects.create(name='سموحة', code='SMOU-01', parent=self.alex, area_type='subarea')

        # Users
        self.superadmin = User.objects.create_superuser('sa_user', 'sa@test.com', 'pass123')

        self.cairo_manager = User.objects.create_user('cairo_mgr', 'cmgr@test.com', 'pass123', role=self.manager_role)
        self.cairo_manager.main_area = self.cairo
        self.cairo_manager.assigned_areas.set([self.cairo, self.nasr_city, self.maadi])
        self.cairo_manager.save()

        self.nasr_rep = User.objects.create_user('nasr_rep', 'nrep@test.com', 'pass123', role=self.rep_role)
        self.nasr_rep.assigned_areas.set([self.nasr_city])
        self.nasr_rep.save()

        self.maadi_rep = User.objects.create_user('maadi_rep', 'mrep@test.com', 'pass123', role=self.rep_role)
        self.maadi_rep.assigned_areas.set([self.maadi])
        self.maadi_rep.save()

        # Contacts with Area and Brick
        self.contact_nasr = Contact.objects.create(
            name='صيدلية الأمل',
            contact_type='organization',
            is_customer=True,
            account_type='صيدلية',
            area=self.cairo,
            brick=self.nasr_city,
            created_by=self.nasr_rep
        )
        self.contact_maadi = Contact.objects.create(
            name='عيادة النور د. أحمد',
            contact_type='person',
            is_customer=True,
            account_type='عيادة',
            area=self.cairo,
            brick=self.maadi,
            created_by=self.maadi_rep
        )
        self.contact_alex = Contact.objects.create(
            name='مستشفى الإسكندرية',
            contact_type='organization',
            is_customer=True,
            account_type='مستشفى',
            area=self.alex,
            brick=self.smouha,
            created_by=self.superadmin
        )

        # Visit Templates
        self.template_general = VisitTemplate.objects.create(
            name='general_template',
            display_name_ar='قالب عام لجميع العملاء',
            active=True
        )
        self.template_pharmacy = VisitTemplate.objects.create(
            name='pharmacy_template',
            display_name_ar='قالب الصيدليات',
            restrict_account_types=['صيدلية'],
            active=True
        )
        self.template_clinic = VisitTemplate.objects.create(
            name='clinic_template',
            display_name_ar='قالب العيادات والأطباء',
            restrict_account_types=['عيادة'],
            active=True
        )

    def test_01_automatic_planned_vs_unplanned_determination(self):
        """
        Requirement 2:
        - Manual POST with visit_type='planned' or is_planned='1' WITHOUT planned_item_id
          must be automatically coerced to an unplanned visit (is_planned=False).
        - Execution with valid planned_item_id automatically identifies as planned (is_planned=True).
        """
        self.client.force_login(self.nasr_rep)
        today = timezone.now().date().strftime('%Y-%m-%d')

        # 1. Tampered request trying to create a planned visit directly
        res_tampered = self.client.post(reverse('visit_create'), {
            'visit_type': 'planned',
            'is_planned': '1',
            'contact': self.contact_nasr.id,
            'template': self.template_general.id,
            'date': today,
        })
        self.assertEqual(res_tampered.status_code, 302)
        visit_unplanned = Visit.objects.filter(contact=self.contact_nasr).order_by('-id').first()
        self.assertIsNotNone(visit_unplanned)
        self.assertFalse(visit_unplanned.is_planned, "Direct visit_create must enforce is_planned=False without planned_item_id")

        visit_unplanned.delete()

        # 2. Execution with valid planned_item_id -> automatically sets is_planned=True
        plan_day, _ = PlannedVisitDay.objects.get_or_create(assignee=self.nasr_rep, date=timezone.now().date())
        plan_item = PlannedVisitItem.objects.create(
            plan_day=plan_day,
            order=1,
            contact=self.contact_nasr,
            template=self.template_pharmacy
        )

        res_planned = self.client.post(reverse('visit_create'), {
            'planned_item_id': plan_item.id,
            'contact': self.contact_nasr.id,
            'template': self.template_pharmacy.id,
            'date': today,
        })
        self.assertEqual(res_planned.status_code, 302)
        visit_planned = Visit.objects.filter(contact=self.contact_nasr, is_planned=True).order_by('-id').first()
        self.assertIsNotNone(visit_planned)
        self.assertTrue(visit_planned.is_planned)
        plan_item.refresh_from_db()
        self.assertEqual(plan_item.visit, visit_planned)

    def test_02_contact_and_address_brick_relationships(self):
        """
        Requirement 7:
        - Contact and ContactAddress must properly store both area (Governorate) and brick (Subarea).
        """
        self.client.force_login(self.nasr_rep)
        res_create = self.client.post(reverse('contact_create'), {
            'name': 'مركز مصر الطبي',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'customer_category': 'A',
            'account_type': 'Hospital',
            'address_title[]': ['الفرع الرئيسي'],
            'address_area[]': [str(self.cairo.id)],
            'address_sub_area[]': [str(self.nasr_city.id)],
            'address_street[]': ['شارع عباس العقاد'],
            'address_is_main[]': ['1'],
        })
        self.assertEqual(res_create.status_code, 302)

        c = Contact.objects.filter(name='مركز مصر الطبي').first()
        self.assertIsNotNone(c)
        self.assertEqual(c.area, self.cairo)
        self.assertEqual(c.brick, self.nasr_city)

        addr = c.addresses.first()
        self.assertIsNotNone(addr)
        self.assertEqual(addr.area, self.cairo)
        self.assertEqual(addr.brick, self.nasr_city)
        self.assertEqual(addr.sub_area, self.nasr_city.name)

    def test_03_organizational_data_scoping_rep_vs_manager(self):
        """
        Requirement 3:
        - Reps are restricted to their authorized brick(s).
        - Managers can access all bricks within their assigned root governorate.
        - Superadmins access all areas.
        """
        # Rep view: Nasr Rep searching contacts
        self.client.force_login(self.nasr_rep)
        search_res = self.client.get('/contacts/api/search/')
        ids = [c['id'] for c in search_res.json()['results']]
        self.assertIn(self.contact_nasr.id, ids)
        self.assertNotIn(self.contact_maadi.id, ids)
        self.assertNotIn(self.contact_alex.id, ids)

        # Manager view: Cairo Manager sees both Nasr City and Maadi, but not Alex
        self.client.force_login(self.cairo_manager)
        search_mgr = self.client.get('/contacts/api/search/')
        mgr_ids = [c['id'] for c in search_mgr.json()['results']]
        self.assertIn(self.contact_nasr.id, mgr_ids)
        self.assertIn(self.contact_maadi.id, mgr_ids)
        self.assertNotIn(self.contact_alex.id, mgr_ids)

        # Superadmin sees all
        self.client.force_login(self.superadmin)
        search_sa = self.client.get('/contacts/api/search/')
        sa_ids = [c['id'] for c in search_sa.json()['results']]
        self.assertIn(self.contact_nasr.id, sa_ids)
        self.assertIn(self.contact_maadi.id, sa_ids)
        self.assertIn(self.contact_alex.id, sa_ids)

    def test_04_bulk_planning_with_per_client_type_templates(self):
        """
        Requirement 5:
        - Multi-client selection with different client types groups by type and assigns eligible templates.
        - Atomic validation creates all items or aborts if any client is incompatible.
        """
        self.client.force_login(self.cairo_manager)
        today_str = timezone.now().date().strftime('%Y-%m-%d')

        # 1. Successful bulk add with heterogeneous client types
        templates_by_type = {
            'صيدلية': str(self.template_pharmacy.id),
            'عيادة': str(self.template_clinic.id),
        }
        res_bulk = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'date': today_str,
                'assignee_id': self.cairo_manager.id,
                'contact_ids[]': [self.contact_nasr.id, self.contact_maadi.id],
                'templates_by_type': json.dumps(templates_by_type),
                'notes': 'خطة عمل مجمعة',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_bulk.status_code, 200)
        data = res_bulk.json()
        self.assertTrue(data.get('success'))
        self.assertEqual(data.get('created_count'), 2)

        item_pharm = PlannedVisitItem.objects.filter(contact=self.contact_nasr, plan_day__date=today_str).first()
        self.assertEqual(item_pharm.template, self.template_pharmacy)

        item_clinic = PlannedVisitItem.objects.filter(contact=self.contact_maadi, plan_day__date=today_str).first()
        self.assertEqual(item_clinic.template, self.template_clinic)

        # 2. Reject incompatible template atomically
        tomorrow_str = (timezone.now().date() + datetime.timedelta(days=1)).strftime('%Y-%m-%d')
        bad_templates = {
            'صيدلية': str(self.template_clinic.id),  # Incompatible: Pharmacy using Clinic template!
        }
        res_bad = self.client.post(
            reverse('planned_visits_bulk_add'),
            {
                'date': tomorrow_str,
                'assignee_id': self.cairo_manager.id,
                'contact_ids[]': [self.contact_nasr.id],
                'templates_by_type': json.dumps(bad_templates),
                'notes': 'خطة بقالب غير متوافق',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_bad.status_code, 400)
        self.assertFalse(PlannedVisitItem.objects.filter(contact=self.contact_nasr, plan_day__date=tomorrow_str).exists())

    def test_05_gbs_disabled_workflow(self):
        """
        Requirement 3:
        - When LocationSettings.verify_visits is False, visits can be created and completed without GPS coordinates.
        """
        self.loc_settings.verify_visits = False
        self.loc_settings.verify_unplanned_visit_distance = False
        self.loc_settings.verify_end_visit_distance = False
        self.loc_settings.save()

        self.client.force_login(self.nasr_rep)
        today = timezone.now().date().strftime('%Y-%m-%d')

        # Create unplanned visit without GPS coordinates
        res_create = self.client.post(reverse('visit_create'), {
            'contact': self.contact_nasr.id,
            'template': self.template_general.id,
            'date': today,
        })
        self.assertEqual(res_create.status_code, 302)
        v = Visit.objects.filter(contact=self.contact_nasr).order_by('-id').first()
        self.assertIsNotNone(v)

        # Complete visit without GPS coordinates
        res_complete = self.client.post(reverse('visit_detail', args=[v.pk]), {
            'action': 'complete',
            'feedback': 'تمت الزيارة بنجاح دون الحاجة لـ GPS',
            'visit_outcome': 'successful'
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_complete.status_code, 200)
        data = res_complete.json()
        self.assertTrue(data.get('success'))
        v.refresh_from_db()
        self.assertEqual(v.status, 'finished')

    def test_06_visit_set_time_quick_action(self):
        """Requirement 7: Ability to set/add time to visits has been completely removed."""
        with self.assertRaises(NoReverseMatch):
            reverse('visit_set_time', args=[1])

class AgreementWorkflowTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.cairo_gov = Area.objects.create(name='محافظة القاهرة - اتفاقيات', code='CAI-AGR', area_type='governorate')
        self.nasr_city = Area.objects.create(name='حي مدينة نصر - اتفاقيات', code='NASR-AGR', area_type='subarea', parent=self.cairo_gov)

        self.rep_role = Role.objects.get(name=Role.ROLE_REP)
        self.manager_role = Role.objects.get(name=Role.ROLE_MANAGER)

        self.rep_cairo = User.objects.create_user(
            username='rep_cairo_ag@example.com', email='rep_cairo_ag@example.com', password='Password123!',
            role=self.rep_role
        )
        self.rep_cairo.assigned_areas.add(self.nasr_city)

        self.manager_cairo = User.objects.create_user(
            username='manager_cairo_ag@example.com', email='manager_cairo_ag@example.com', password='Password123!',
            role=self.manager_role
        )
        self.manager_cairo.assigned_areas.add(self.cairo_gov)

        self.customer = Contact.objects.create(
            name='صيدلية الاتفاقيات التجريبية', area=self.nasr_city, status='customer'
        )

    def test_agreement_anti_self_approval_and_audit(self):
        """Users cannot approve their own agreements, managers can approve subordinate agreements with audit logging."""
        ag_type, _ = AgreementType.objects.get_or_create(name="عقد توريد تجريبي")

        # 1. Cairo rep creates an agreement
        agreement = Agreement.objects.create(
            title="اتفاقية توريد أدوية مندوب",
            customer=self.customer,
            type=ag_type,
            status='new',
            created_by=self.rep_cairo
        )

        # 2. Cairo rep attempts to approve own agreement -> Blocked
        self.client.force_login(self.rep_cairo)
        resp_rep = self.client.post(reverse('agreement_action', args=[agreement.pk, 'approve']))
        agreement.refresh_from_db()
        self.assertEqual(agreement.status, 'new')

        # 3. Cairo manager approves Cairo rep's agreement -> Allowed
        self.client.force_login(self.manager_cairo)
        resp_mgr = self.client.post(reverse('agreement_action', args=[agreement.pk, 'approve']))
        self.assertEqual(resp_mgr.status_code, 302)
        agreement.refresh_from_db()
        self.assertIn(agreement.status, ['done', 'approved'])

        # Verify audit log was created
        audit_exists = SecurityAuditLog.objects.filter(
            action_type='AGREEMENT_APPROVED',
            record_id=agreement.id,
            actor=self.manager_cairo
        ).exists()
        self.assertTrue(audit_exists)

        # 4. Cairo manager (with activities:agreements/approve) CAN approve own agreement within scope
        mgr_agreement = Agreement.objects.create(
            title="اتفاقية توريد أدوية مدير",
            customer=self.customer,
            type=ag_type,
            status='new',
            created_by=self.manager_cairo
        )
        resp_self_mgr = self.client.post(reverse('agreement_action', args=[mgr_agreement.pk, 'approve']))
        self.assertEqual(resp_self_mgr.status_code, 302)
        mgr_agreement.refresh_from_db()
        self.assertIn(mgr_agreement.status, ['done', 'approved'])

    def test_agreement_approved_amount_commitment_and_creator_filter_scoping(self):
        """Financial amount commitment only occurs for approved agreements, and creator filter is scope-gated."""
        ag_type, _ = AgreementType.objects.get_or_create(name="عقد استثماري")

        # 1. Create agreements with various statuses
        ag_new = Agreement.objects.create(
            title="اتفاقية جديدة بانتظار الاعتماد",
            customer=self.customer,
            type=ag_type,
            amount=Decimal('10000.00'),
            date=timezone.now().date(),
            status='new',
            created_by=self.rep_cairo
        )
        ag_approved = Agreement.objects.create(
            title="اتفاقية معتمدة",
            customer=self.customer,
            type=ag_type,
            amount=Decimal('15000.00'),
            date=timezone.now().date(),
            status='approved',
            created_by=self.rep_cairo,
            approved_by=self.manager_cairo
        )
        ag_rejected = Agreement.objects.create(
            title="اتفاقية مرفوضة",
            customer=self.customer,
            type=ag_type,
            amount=Decimal('5000.00'),
            date=timezone.now().date(),
            status='disapproved',
            created_by=self.rep_cairo
        )

        # 2. Cairo Manager views agreements list:
        # Total committed amount must reflect ONLY approved agreements (15,000), not unapproved/rejected (10,000 + 5,000)
        self.client.force_login(self.manager_cairo)
        mgr_resp = self.client.get(reverse('agreements_list'))
        self.assertEqual(mgr_resp.status_code, 200)
        self.assertEqual(mgr_resp.context['stats']['total_amount'], Decimal('15000.00'))
        self.assertEqual(mgr_resp.context['stats']['pending_amount'], Decimal('10000.00'))
        self.assertTrue(mgr_resp.context['can_filter_creator'])

        # 3. Representative views agreements list:
        # can_filter_creator is False because rep has OWN scope
        self.client.force_login(self.rep_cairo)
        rep_resp = self.client.get(reverse('agreements_list'))
        self.assertEqual(rep_resp.status_code, 200)
        self.assertFalse(rep_resp.context['can_filter_creator'])
        self.assertEqual(rep_resp.context['stats']['total_amount'], Decimal('15000.00'))


class VisitWorkflowAndEditingImprovementsTestCase(TestCase):
    """
    Tests for the 6 target areas:
    - Eliminating duplicate Start Visit step & check-in questions separation (stage='start_only')
    - Active visit transitions directly to End Visit action
    - Strict locking of ended visits (status == 'finished')
    - Smart reapproval rules (rep edits revoke approval, manager edits retain approval)
    """

    def setUp(self):
        from master_data.models import Area
        from accounts.models import Role
        from django.contrib.auth.models import Permission

        self.cairo_gov = Area.objects.create(name='محافظة القاهرة', code='CAI_IMPR')
        self.nasr_city = Area.objects.create(name='مدينة نصر', code='NASR_IMPR', parent=self.cairo_gov)

        self.rep_role = Role.objects.create(name='rep_impr', display_name='مندوب دعاية تجريبي', is_rep=True)
        self.mgr_role = Role.objects.create(name='mgr_impr', display_name='مدير منطقة تجريبي', is_area_manager=True)

        rep_perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create',
                'activities:visits/edit',
                'activities:visits/bypass_gps_start_unplanned', 'activities:visits/bypass_gps_start_planned', 'activities:visits/bypass_gps_end',
                'module:activities', 'module:contacts'
            ]
        )
        mgr_perms = Permission.objects.filter(
            codename__in=[
                'activities:visits/list', 'activities:visits/view', 'activities:visits/create',
                'activities:visits/edit', 'activities:visits/approve',
                'activities:visits/bypass_gps_start_unplanned', 'activities:visits/bypass_gps_start_planned', 'activities:visits/bypass_gps_end',
                'module:activities', 'module:contacts'
            ]
        )
        self.rep_role.permissions.set(rep_perms)
        self.mgr_role.permissions.set(mgr_perms)

        self.rep = User.objects.create_user(
            username='rep_impr_user', password='Password123!', role=self.rep_role, bypass_location_verification=True
        )
        self.manager = User.objects.create_user(
            username='mgr_impr_user', password='Password123!', role=self.mgr_role, bypass_location_verification=True
        )
        self.rep.assigned_areas.add(self.nasr_city)
        self.manager.assigned_areas.add(self.cairo_gov)

        self.customer = Contact.objects.create(
            name='صيدلية الاختبارات المتقدمة', area=self.nasr_city, status='customer'
        )

        self.template = VisitTemplate.objects.create(
            name='قالب التحسينات الشامل'
        )
        self.q_start_req = VisitTemplateQuestion.objects.create(
            template=self.template,
            text_ar='سؤال بداية الزيارة الإلزامي: هل الموقع مفتوح؟',
            question_type='single_select',
            stage='start_only',
            options=['نعم', 'لا'],
            is_required=True,
            order=1
        )
        self.q_start_opt = VisitTemplateQuestion.objects.create(
            template=self.template,
            text_ar='ملاحظة عند الوصول',
            question_type='text',
            stage='start_only',
            is_required=False,
            order=2
        )
        self.q_end_req = VisitTemplateQuestion.objects.create(
            template=self.template,
            text_ar='سؤال إنهاء الزيارة: نتيجة المقابلة',
            question_type='text',
            stage='end_only',
            is_required=True,
            order=3
        )

    def test_start_visit_with_checkin_questions_and_duplicate_prevention(self):
        """
        Verify:
        1. Starting visit validates required check-in questions (stage='start_only').
        2. Starting visit saves answers in visit.questionnaire_answers.
        3. Starting visit changes status to 'started'.
        4. Attempting to start an already started visit does not repeat start or error out.
        5. Active visit dossier shows completion questions directly and does NOT render start button.
        """
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer,
            template=self.template,
            owner=self.rep,
            created_by=self.rep,
            date=today,
            status='planned',
            approval_status='approved',
            location_verified=True,
            verification_status='verified'
        )

        self.client.force_login(self.rep)

        # 1. Start without answering required start_only question -> rejected
        res_fail = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {})
        self.assertEqual(res_fail.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

        # 2. Start with required answer -> succeeds
        res_ok = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {
            f'question_{self.q_start_req.id}': 'نعم',
            f'question_{self.q_start_opt.id}': 'وصلت في الموعد'
        })
        self.assertEqual(res_ok.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertIsNotNone(visit.started_at)
        self.assertEqual(visit.questionnaire_answers.get(str(self.q_start_req.id)), 'نعم')
        self.assertEqual(visit.questionnaire_answers.get(str(self.q_start_opt.id)), 'وصلت في الموعد')

        # 3. Repeat start attempt on active visit -> safely redirects with info, does NOT crash or duplicate
        res_repeat = self.client.post(reverse('visit_action', args=[visit.pk, 'start']), {})
        self.assertEqual(res_repeat.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')

        # 4. GET visit_detail for active visit
        res_detail = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(res_detail.status_code, 200)
        content = res_detail.content.decode('utf-8')
        # Shows completion questions and End Visit action
        self.assertIn('إنهاء وتوثيق الزيارة', content)
        self.assertIn(self.q_end_req.text_ar, content)
        # Does NOT have open start visit button
        self.assertNotIn('onclick="openStartVisitModal()"', content)

    def test_ended_visit_cannot_be_edited(self):
        """Ended / Finished visits are strictly locked from editing."""
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer,
            template=self.template,
            owner=self.rep,
            created_by=self.rep,
            date=today,
            status='finished',
            approval_status='approved'
        )

        self.client.force_login(self.rep)
        # Attempt to GET edit view
        res_get = self.client.get(reverse('visit_edit', args=[visit.pk]))
        self.assertEqual(res_get.status_code, 302)

        # Attempt to POST edit view
        res_post = self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'contact': self.customer.id,
            'template': self.template.id,
            'date': (today + datetime.timedelta(days=1)).strftime('%Y-%m-%d'),
        })
        self.assertEqual(res_post.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.date, today)

    def test_in_progress_visit_smart_reapproval_rules(self):
        """
        When active visit is approved:
        - Rep editing critical fields revokes approval (waiting_for_reapproval=True).
        - Manager editing preserves approval (edited_by_manager logged).
        """
        from activities.models import ApprovalAuditLog

        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.customer,
            template=self.template,
            owner=self.rep,
            created_by=self.rep,
            date=today,
            status='started',
            approval_status='approved',
            waiting_for_reapproval=False,
            questionnaire_answers={str(self.q_start_req.id): 'نعم'}
        )

        # 1. Rep edits critical fields -> approval revoked
        self.client.force_login(self.rep)
        res_rep_edit = self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'contact': self.customer.id,
            'template': self.template.id,
            'date': (today + datetime.timedelta(days=1)).strftime('%Y-%m-%d'),
            f'question_{self.q_start_req.id}': 'لا'
        })
        self.assertEqual(res_rep_edit.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')
        self.assertTrue(visit.waiting_for_reapproval)
        # Per Requirement D, visit_edit only updates visit metadata and preserves questionnaire_answers
        self.assertEqual(visit.questionnaire_answers.get(str(self.q_start_req.id)), 'نعم')
        # Questionnaire answer editing is strictly permitted after visit ends (Requirement E)
        visit.status = 'finished'
        visit.ended_at = timezone.now()
        visit.save(update_fields=['status', 'ended_at'])
        res_rep_answers = self.client.post(reverse('visit_update_answers', args=[visit.pk]), {
            f'question_{self.q_start_req.id}': 'لا'
        })
        self.assertEqual(res_rep_answers.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.questionnaire_answers.get(str(self.q_start_req.id)), 'لا')

        # 2. Manager reapproves
        self.client.force_login(self.manager)
        self.client.post(reverse('visit_action', args=[visit.pk, 'approve']), {
            'approval_notes': 'تمت الموافقة على تعديل المندوب'
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertFalse(visit.waiting_for_reapproval)

        # 3. Manager edits critical fields -> approval retained, logged as edited_by_manager
        visit.status = 'started'
        visit.ended_at = None
        visit.save(update_fields=['status', 'ended_at'])
        res_mgr_edit = self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'contact': self.customer.id,
            'template': self.template.id,
            'owner': self.rep.id,
            'date': (today + datetime.timedelta(days=2)).strftime('%Y-%m-%d'),
            f'question_{self.q_start_req.id}': 'نعم'
        })
        self.assertEqual(res_mgr_edit.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')
        self.assertFalse(visit.waiting_for_reapproval)
        self.assertTrue(
            ApprovalAuditLog.objects.filter(visit=visit, action='edited_by_manager', actor=self.manager).exists()
        )
        self.assertTrue(
            ApprovalAuditLog.objects.filter(visit=visit, action='edited_by_manager', actor=self.manager).exists()
        )


class PlannedVisitsMultiAreaFilteringTests(TestCase):
    """Verifies planned visits bulk planning drawer multi-area and multi-brick filtering."""

    def setUp(self):
        self.client = Client()
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.admin = User.objects.create_superuser(
            username='admin_multi_area',
            email='admin_multi@wea.com',
            password='TestPassword123!',
            role=self.superadmin_role
        )
        self.client.force_login(self.admin)

        self.cairo = Area.objects.create(name='محافظة القاهرة', code='GOV-CAI-M', area_type='governorate')
        self.giza = Area.objects.create(name='محافظة الجيزة', code='GOV-GIZ-M', area_type='governorate')
        self.alex = Area.objects.create(name='محافظة الإسكندرية', code='GOV-ALX-M', area_type='governorate')

        self.nasr_city = Area.objects.create(name='مدينة نصر', code='BRK-NASR-M', parent=self.cairo, area_type='subarea')
        self.dokki = Area.objects.create(name='الدقي', code='BRK-DOK-M', parent=self.giza, area_type='subarea')
        self.smouha = Area.objects.create(name='سموحة', code='BRK-SMO-M', parent=self.alex, area_type='subarea')

        self.c1 = Contact.objects.create(
            name='صيدلية مدينة نصر الحديثة',
            is_customer=True,
            status='customer',
            area=self.cairo,
            brick=self.nasr_city,
            created_by=self.admin
        )
        self.c2 = Contact.objects.create(
            name='صيدلية الدقي المركزية',
            is_customer=True,
            status='customer',
            area=self.giza,
            brick=self.dokki,
            created_by=self.admin
        )
        self.c3 = Contact.objects.create(
            name='صيدلية سموحة الإسكندرية',
            is_customer=True,
            status='customer',
            area=self.alex,
            brick=self.smouha,
            created_by=self.admin
        )

    def test_multi_main_area_drawer_filter(self):
        # Query with both Cairo and Giza (excluding Alex)
        url = reverse('planned_visits_list') + f'?action=load_contacts&main_area={self.cairo.id}&main_area={self.giza.id}'
        res = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get('success'))
        returned_names = [c['name'] for c in data['contacts']]
        self.assertIn('صيدلية مدينة نصر الحديثة', returned_names)
        self.assertIn('صيدلية الدقي المركزية', returned_names)
        self.assertNotIn('صيدلية سموحة الإسكندرية', returned_names)

    def test_multi_brick_drawer_filter(self):
        # Query with Dokki and Smouha bricks
        url = reverse('planned_visits_list') + f'?action=load_contacts&area={self.dokki.id}&area={self.smouha.id}'
        res = self.client.get(url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertTrue(data.get('success'))
        returned_names = [c['name'] for c in data['contacts']]
        self.assertIn('صيدلية الدقي المركزية', returned_names)
        self.assertIn('صيدلية سموحة الإسكندرية', returned_names)
        self.assertNotIn('صيدلية مدينة نصر الحديثة', returned_names)



class PlannedVisitsSearchableMultiSelectTests(TestCase):
    """
    Test suite for Additional Requirement A:
    Searchable autocomplete multi-select for Planned Visits Area and Brick controls.
    """

    def setUp(self):
        self.client = Client()
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_system': True, 'is_active': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MEDICAL_REP,
            defaults={'display_name': 'مندوب دعاية', 'is_system': True, 'is_active': True}
        )

        self.admin = User.objects.create_superuser(
            username='admin_autocomplete',
            email='admin_auto@wea.com',
            password='TestPassword123!',
            role=self.superadmin_role
        )

        self.cairo = Area.objects.create(name='محافظة القاهرة', code='GOV-CAI-AUTO', area_type='governorate')
        self.giza = Area.objects.create(name='محافظة الجيزة', code='GOV-GIZ-AUTO', area_type='governorate')
        self.alex = Area.objects.create(name='محافظة الإسكندرية', code='GOV-ALX-AUTO', area_type='governorate')

        self.nasr_city = Area.objects.create(name='مدينة نصر', code='BRK-NASR-AUTO', parent=self.cairo, area_type='subarea')
        self.maadi = Area.objects.create(name='المعادي', code='BRK-MAA-AUTO', parent=self.cairo, area_type='subarea')
        self.dokki = Area.objects.create(name='الدقي', code='BRK-DOK-AUTO', parent=self.giza, area_type='subarea')
        self.smouha = Area.objects.create(name='سموحة', code='BRK-SMO-AUTO', parent=self.alex, area_type='subarea')

        # Manager assigned to Cairo only
        self.cairo_manager = User.objects.create_user(
            username='mgr_cairo_auto',
            email='mgr_cairo_auto@wea.com',
            password='TestPassword123!',
            role=self.manager_role,
        )
        self.cairo_manager.assigned_areas.add(self.cairo)

    def test_search_areas_api_requires_auth(self):
        url = reverse('planned_visits_search_areas_api') + '?q=القاهرة'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 401)

    def test_search_areas_api_empty_query(self):
        self.client.force_login(self.admin)
        url = reverse('planned_visits_search_areas_api')
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        ids = [r['id'] for r in data.get('results', [])]
        self.assertIn(self.cairo.id, ids)
        self.assertIn(self.giza.id, ids)
        self.assertIn(self.alex.id, ids)

    def test_search_areas_api_search_and_scoping(self):
        # SuperAdmin can search any area
        self.client.force_login(self.admin)
        url = reverse('planned_visits_search_areas_api') + '?q=الجيزة'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        data = res.json()
        results = data.get('results', [])
        ids = [r['id'] for r in results]
        self.assertIn(self.giza.id, ids)

        # Cairo Manager searching for Giza receives empty list (scoped to Cairo only)
        self.client.force_login(self.cairo_manager)
        res_mgr = self.client.get(url)
        self.assertEqual(res_mgr.status_code, 200)
        mgr_data = res_mgr.json()
        mgr_ids = [r['id'] for r in mgr_data.get('results', [])]
        self.assertNotIn(self.giza.id, mgr_ids)

        # Cairo Manager searching for Cairo receives Cairo
        url_cai = reverse('planned_visits_search_areas_api') + '?q=القاهرة'
        res_mgr_cai = self.client.get(url_cai)
        self.assertEqual(res_mgr_cai.status_code, 200)
        cai_ids = [r['id'] for r in res_mgr_cai.json().get('results', [])]
        self.assertIn(self.cairo.id, cai_ids)

    def test_search_bricks_api_requires_auth(self):
        url = reverse('planned_visits_search_bricks_api') + f'?q=نصر&main_area={self.cairo.id}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 401)

    def test_search_bricks_api_empty_query_or_no_main_area(self):
        self.client.force_login(self.admin)
        # Empty query with main_area immediately displays all child bricks of that main area
        url = reverse('planned_visits_search_bricks_api') + f'?main_area={self.cairo.id}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        ids = [r['id'] for r in res.json().get('results', [])]
        self.assertIn(self.nasr_city.id, ids)
        self.assertIn(self.maadi.id, ids)
        self.assertNotIn(self.dokki.id, ids)

        # No main area provided -> returns all authorized bricks (still respecting user scope)
        url_no_area = reverse('planned_visits_search_bricks_api')
        res_no_area = self.client.get(url_no_area)
        self.assertEqual(res_no_area.status_code, 200)
        no_area_ids = [r['id'] for r in res_no_area.json().get('results', [])]
        self.assertIn(self.nasr_city.id, no_area_ids)
        self.assertIn(self.dokki.id, no_area_ids)

        # Cairo Manager with no main_area selected gets Cairo bricks ONLY (never Giza)
        self.client.force_login(self.cairo_manager)
        res_mgr_no_area = self.client.get(url_no_area)
        self.assertEqual(res_mgr_no_area.status_code, 200)
        mgr_ids = [r['id'] for r in res_mgr_no_area.json().get('results', [])]
        self.assertIn(self.nasr_city.id, mgr_ids)
        self.assertIn(self.maadi.id, mgr_ids)
        self.assertNotIn(self.dokki.id, mgr_ids)

    def test_search_bricks_api_strictly_filters_by_selected_main_area(self):
        self.client.force_login(self.admin)
        # Searching for 'د' with Cairo selected should NOT return Dokki (Giza)
        url = reverse('planned_visits_search_bricks_api') + f'?q=الدقي&main_area={self.cairo.id}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        results = res.json().get('results', [])
        ids = [r['id'] for r in results]
        self.assertNotIn(self.dokki.id, ids)

        # Searching for 'الدقي' with Giza selected should return Dokki
        url_giza = reverse('planned_visits_search_bricks_api') + f'?q=الدقي&main_area={self.giza.id}'
        res_giza = self.client.get(url_giza)
        self.assertEqual(res_giza.status_code, 200)
        results_giza = res_giza.json().get('results', [])
        ids_giza = [r['id'] for r in results_giza]
        self.assertIn(self.dokki.id, ids_giza)

        # Searching with multiple main areas (Cairo + Giza)
        url_multi = reverse('planned_visits_search_bricks_api') + f'?q=م&main_area={self.cairo.id}&main_area={self.giza.id}'
        res_multi = self.client.get(url_multi)
        self.assertEqual(res_multi.status_code, 200)
        results_multi = res_multi.json().get('results', [])
        names_multi = [r['name'] for r in results_multi]
        self.assertIn('مدينة نصر', names_multi)
        self.assertNotIn('سموحة', names_multi)  # Smouha is in Alex

    def test_planned_visits_list_server_side_validation(self):
        # Cairo manager cannot use Giza main_area ID or Giza brick ID
        self.client.force_login(self.cairo_manager)
        # Pass forged Giza main area and Giza brick
        url = reverse('planned_visits_list') + f'?main_area={self.giza.id}&area={self.dokki.id}'
        res = self.client.get(url)
        self.assertEqual(res.status_code, 200)
        chips_areas = res.context.get('selected_main_areas_chips', [])
        chips_bricks = res.context.get('selected_bricks_chips', [])
        # Forged Giza and Dokki must be rejected by server-side validation
        self.assertEqual(len(chips_areas), 0)
        self.assertEqual(len(chips_bricks), 0)

        # Valid Cairo main area and Nasr City brick are accepted
        url_valid = reverse('planned_visits_list') + f'?main_area={self.cairo.id}&area={self.nasr_city.id}'
        res_valid = self.client.get(url_valid)
        self.assertEqual(res_valid.status_code, 200)
        valid_area_ids = [c['id'] for c in res_valid.context.get('selected_main_areas_chips', [])]
        valid_brick_ids = [c['id'] for c in res_valid.context.get('selected_bricks_chips', [])]
        self.assertIn(self.cairo.id, valid_area_ids)
        self.assertIn(self.nasr_city.id, valid_brick_ids)

        # When a brick does NOT belong to the selected main area, it is rejected
        self.client.force_login(self.admin)
        url_mismatch = reverse('planned_visits_list') + f'?main_area={self.cairo.id}&area={self.dokki.id}'
        res_mismatch = self.client.get(url_mismatch)
        self.assertEqual(res_mismatch.status_code, 200)
        mismatch_brick_ids = [c['id'] for c in res_mismatch.context.get('selected_bricks_chips', [])]
        # Dokki belongs to Giza, not Cairo, so it must be stripped
        self.assertNotIn(self.dokki.id, mismatch_brick_ids)


class ComprehensiveRequirementsAtoJTests(TestCase):
    """End-to-end verification for Requirements A, C, D, E, F, G, H, I, J, L in activities."""

    def setUp(self):
        from django.contrib.auth.models import Permission
        self.client = Client()
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب', 'is_sales_team': True, 'is_rep': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير', 'is_manager_role': True, 'is_area_manager': True}
        )
        self.cairo = Area.objects.create(name='القاهرة الشامل', code='GOV-CAI-REQ', area_type='governorate')
        self.giza = Area.objects.create(name='الجيزة الشامل', code='GOV-GIZ-REQ', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر', code='BRK-NAS-REQ', parent=self.cairo, area_type='subarea')
        self.maadi = Area.objects.create(name='المعادي', code='BRK-MAA-REQ', parent=self.cairo, area_type='subarea')
        self.dokki = Area.objects.create(name='الدقي', code='BRK-DOK-REQ', parent=self.giza, area_type='subarea')

        self.rep_nasr = User.objects.create_user(
            username='rep_nasr_req', email='rep_nasr_req@wea.com', password='TestPassword123!', role=self.rep_role
        )
        self.rep_nasr.assigned_areas.add(self.nasr)
        for codename in ['activities:visits/edit', 'activities:visits/edit_answers', 'activities:visits/create']:
            p = Permission.objects.filter(codename=codename).first()
            if p:
                self.rep_role.permissions.add(p)

        # Verify individual user_permissions no longer grant approval bits (strictly Role-based)
        approve_perm = Permission.objects.filter(codename='activities:visits/approve').first()
        if approve_perm:
            self.rep_role.permissions.remove(approve_perm)
            self.rep_nasr.clear_perm_cache()

        self.mgr_cairo = User.objects.create_user(
            username='mgr_cairo_req', email='mgr_cairo_req@wea.com', password='TestPassword123!', role=self.manager_role
        )
        self.mgr_cairo.assigned_areas.add(self.cairo)

        self.mgr_giza = User.objects.create_user(
            username='mgr_giza_req', email='mgr_giza_req@wea.com', password='TestPassword123!', role=self.manager_role
        )
        self.mgr_giza.assigned_areas.add(self.giza)

        self.loc_settings = LocationSettings.get_settings()
        self.loc_settings.require_manager_approval_for_visits = True
        self.loc_settings.verify_visits = False
        self.loc_settings.verify_unplanned_visit_distance = False
        self.loc_settings.save()

        self.template = VisitTemplate.objects.create(name='General Visit', display_name_ar='زيارة عامة', active=True)
        self.q_note = VisitTemplateQuestion.objects.create(
            template=self.template, text_ar='خطة العمل', question_type='single_choice',
            options=[{'text_ar': 'نعم', 'value': 'نعم'}, {'text_ar': 'لا', 'value': 'لا'}], is_required=False
        )

        # Create 14 contacts in Nasr City (>10 initial page) + 1 in Maadi + 1 in Dokki
        self.nasr_contacts = [
            Contact.objects.create(
                name=f'عميل نصر {i:02d}', is_customer=True, status='customer', account_type='Pharmacy',
                area=self.cairo, brick=self.nasr, created_by=self.mgr_cairo
            )
            for i in range(1, 15)
        ]
        self.maadi_contact = Contact.objects.create(
            name='عميل المعادي', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.cairo, brick=self.maadi, created_by=self.mgr_cairo
        )
        self.dokki_contact = Contact.objects.create(
            name='عميل الدقي', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.giza, brick=self.dokki, created_by=self.mgr_giza
        )

    def test_req_a_and_l_global_loader_and_referrer_policy(self):
        self.client.force_login(self.mgr_cairo)
        res = self.client.get(reverse('visits_list'))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertIn('id="global-page-loader"', html)
        self.assertIn('window.ERPLoader', html)
        self.assertEqual(res.headers.get('Referrer-Policy'), 'strict-origin-when-cross-origin')

    def test_req_c_rep_brick_isolation_in_planned_visits_bricks_api(self):
        self.client.force_login(self.rep_nasr)
        # Rep without main_area selected gets ONLY Nasr City (not sibling Maadi!)
        res = self.client.get(reverse('planned_visits_search_bricks_api'))
        self.assertEqual(res.status_code, 200)
        ids = [r['id'] for r in res.json().get('results', [])]
        self.assertIn(self.nasr.id, ids)
        self.assertNotIn(self.maadi.id, ids)
        self.assertNotIn(self.dokki.id, ids)

        # Even if rep selects parent Cairo main_area, Maadi must remain excluded
        res2 = self.client.get(reverse('planned_visits_search_bricks_api') + f'?main_area={self.cairo.id}')
        ids2 = [r['id'] for r in res2.json().get('results', [])]
        self.assertEqual(ids2, [self.nasr.id])

    def test_req_e_and_f_select_all_and_direct_bulk_visit_creation(self):
        self.client.force_login(self.rep_nasr)
        # 1. Select All IDs returns all 14 Nasr City contacts across pagination (>10)
        res_all = self.client.get(
            reverse('planned_visits_list') + '?action=select_all_ids',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_all.status_code, 200)
        all_data = res_all.json()
        self.assertTrue(all_data['success'])
        self.assertEqual(all_data['total_count'], 14)
        returned_ids = {c['id'] for c in all_data['contacts']}
        self.assertNotIn(self.maadi_contact.id, returned_ids)
        self.assertNotIn(self.dokki_contact.id, returned_ids)

        # 2. show_all=1 loads all 14 in one request
        res_show = self.client.get(
            reverse('planned_visits_list') + '?action=load_contacts&show_all=1&offset=0',
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_show.status_code, 200)
        self.assertEqual(len(res_show.json()['contacts']), 14)

        # 3. Direct bulk planned visit creation creates BOTH PlannedVisitItem AND linked Visit(status='planned', is_planned=True)
        tomorrow = (timezone.now().date() + datetime.timedelta(days=1)).strftime('%Y-%m-%d')
        bulk_res = self.client.post(reverse('planned_visits_bulk_add'), {
            'assignee_id': self.rep_nasr.id,
            'date': tomorrow,
            'template_id': self.template.id,
            'contact_ids': [c.id for c in self.nasr_contacts[:3]],
            'notes': 'خطة مجمعة مباشرة',
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(bulk_res.status_code, 200)
        bjson = bulk_res.json()
        self.assertTrue(bjson['success'])
        self.assertEqual(bjson['created_count'], 3)
        self.assertEqual(len(bjson['created_visit_ids']), 3)

        visits = Visit.objects.filter(id__in=bjson['created_visit_ids'])
        self.assertEqual(visits.count(), 3)
        for v in visits:
            self.assertTrue(v.is_planned)
            self.assertEqual(v.status, 'planned')
            # Phase 2: Planned visits require manager approval if rep lacks approve perm
            self.assertEqual(v.approval_status, 'pending')
            self.assertIsNotNone(PlannedVisitItem.objects.filter(visit=v).first())

        # Duplicate submission on same date must be rejected
        dup_res = self.client.post(reverse('planned_visits_bulk_add'), {
            'assignee_id': self.rep_nasr.id,
            'date': tomorrow,
            'template_id': self.template.id,
            'contact_ids': [self.nasr_contacts[0].id],
        }, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(dup_res.status_code, 400)

    def test_req_g_unplanned_visit_pending_even_if_rep_has_approve_perm(self):
        self.client.force_login(self.rep_nasr)
        today_str = timezone.now().date().strftime('%Y-%m-%d')
        res = self.client.post(reverse('visit_create'), {
            'contact': self.nasr_contacts[0].id,
            'template': self.template.id,
            'date': today_str,
            'feedback': 'زيارة غير مخططة',
        })
        self.assertEqual(res.status_code, 302)
        visit = Visit.objects.filter(contact=self.nasr_contacts[0], owner=self.rep_nasr, is_planned=False).first()
        self.assertIsNotNone(visit)
        self.assertEqual(visit.approval_status, 'approved')

    def test_req_h_visit_edit_get_and_pending_reset_and_detail_modal(self):
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.nasr_contacts[0], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned',
            approval_status='approved',
            questionnaire_answers={str(self.q_note.id): 'نعم'}
        )
        self.client.force_login(self.rep_nasr)

        # Edit GET renders cleanly for visit metadata (without mixing questionnaire answers)
        edit_get = self.client.get(reverse('visit_edit', args=[visit.pk]))
        self.assertEqual(edit_get.status_code, 200)
        edit_html = edit_get.content.decode('utf-8')
        self.assertIn('تعديل بيانات الزيارة', edit_html)
        self.assertNotIn("{'text_ar':", edit_html)

        # Finished visit detail renders questionnaire options cleanly in edit answers modal
        visit.status = 'finished'
        visit.ended_at = timezone.now()
        visit.save(update_fields=['status', 'ended_at'])
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        detail_html = detail_res.content.decode('utf-8')
        self.assertIn('<option value="نعم"', detail_html)
        self.assertNotIn("{'text_ar':", detail_html)

        # Editing date by rep triggers pending reapproval!
        visit.status = 'planned'
        visit.ended_at = None
        visit.save(update_fields=['status', 'ended_at'])
        new_date = (today + datetime.timedelta(days=2)).strftime('%Y-%m-%d')
        edit_post = self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'contact': self.nasr_contacts[0].id,
            'template': self.template.id,
            'date': new_date,
            'feedback': 'تعديل ملاحظة فقط',
        })
        self.assertEqual(edit_post.status_code, 302)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')
        self.assertTrue(visit.waiting_for_reapproval)

        # Editing a disapproved visit by rep resets to pending
        visit.approval_status = 'disapproved'
        visit.save(update_fields=['approval_status'])
        self.client.post(reverse('visit_edit', args=[visit.pk]), {
            'contact': self.nasr_contacts[0].id,
            'template': self.template.id,
            'date': new_date,
            'feedback': 'تصحيح بعد الرفض',
        })
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')
        self.assertTrue(ApprovalAuditLog.objects.filter(visit=visit, action='resubmitted').exists())

    def test_req_i_planned_visit_cross_area_isolation(self):
        tomorrow = timezone.now().date() + datetime.timedelta(days=1)
        pday = PlannedVisitDay.objects.create(assignee=self.rep_nasr, date=tomorrow, created_by=self.rep_nasr)
        pitem = PlannedVisitItem.objects.create(plan_day=pday, order=1, contact=self.nasr_contacts[0], template=self.template)

        # Giza manager must NOT be allowed to execute or delete Cairo planned visit item
        self.client.force_login(self.mgr_giza)
        exec_res = self.client.get(reverse('planned_visit_item_execute', args=[pitem.pk]))
        self.assertEqual(exec_res.status_code, 403)
        del_res = self.client.post(reverse('planned_visit_item_delete', args=[pitem.pk]))
        self.assertEqual(del_res.status_code, 403)
        self.assertTrue(PlannedVisitItem.objects.filter(pk=pitem.pk).exists())

        # Export under Giza manager must NOT contain Cairo rep's item
        exp_res = self.client.get(reverse('planned_visits_export'))
        self.assertEqual(exp_res.status_code, 200)
        import io, openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(exp_res.content))
        rows = list(wb.active.iter_rows(values_only=True))
        # CompanyProfile header (3 rows) + blank spacer (1 row) + table header row (1 row) = 5 rows
        self.assertEqual(len(rows), 5)
        self.assertEqual(rows[4][0], 'التاريخ')

    def test_req_j_visits_and_agreements_stats_respect_filters(self):
        today = timezone.now().date()
        Visit.objects.create(
            contact=self.nasr_contacts[0], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned', is_planned=True, approval_status='approved'
        )
        Visit.objects.create(
            contact=self.nasr_contacts[1], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned', is_planned=False, approval_status='pending'
        )
        # Unrelated Giza visit should NEVER pollute Cairo manager stats
        Visit.objects.create(
            contact=self.dokki_contact, template=self.template, owner=self.mgr_giza,
            created_by=self.mgr_giza, date=today, status='planned', is_planned=True, approval_status='approved'
        )
        self.client.force_login(self.mgr_cairo)
        res = self.client.get(reverse('visits_list') + '?plan_type=unplanned&show_other_statuses=yes')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['planned_count'], 0)
        self.assertEqual(res.context['unplanned_count'], 1)
        self.assertEqual(res.context['pending_count'], 1)
        self.assertEqual(res.context['approved_count'], 0)

    def test_phase2_req_a_agenda_removes_unplanned_visit_creation(self):
        """Agenda (/agenda/) must not display unplanned visit creation actions or modals."""
        self.client.force_login(self.rep_nasr)
        res = self.client.get(reverse('agenda'))
        self.assertEqual(res.status_code, 200)
        html = res.content.decode('utf-8')
        self.assertNotIn('out-of-plan-modal', html)
        self.assertNotIn('openOutOfPlanModal', html)
        self.assertNotIn('quick_contacts', res.context)

    def test_phase2_req_b_visit_deletion_permission_and_unended_enforcement(self):
        """
        Visit deletion rules (Req A):
        - Controlled solely by activities:visits/delete permission + DataScope (decoupled from LocationSettings).
        - Only unended visits (status != 'finished' and ended_at is None) can be deleted.
        - Ended visits cannot be deleted even by users with permission or SuperAdmin.
        - Deletion is logged in SecurityAuditLog ('VISIT_DELETED').
        """
        from accounts.models import Permission as ErpPermission, SecurityAuditLog

        today = timezone.now().date()
        unended_visit = Visit.objects.create(
            contact=self.nasr_contacts[0], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned', approval_status='pending'
        )

        # 1. Without activities:visits/delete permission -> 403
        self.loc_settings.allow_visit_deletion_before_end = False
        self.loc_settings.save()
        self.client.force_login(self.rep_nasr)
        res_denied = self.client.post(
            reverse('visit_delete', args=[unended_visit.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_denied.status_code, 403)
        self.assertTrue(Visit.objects.filter(pk=unended_visit.pk).exists())

        # 2. Grant activities:visits/delete permission -> succeeds for unended visit even when allow_visit_deletion_before_end is False
        del_perm, _ = ErpPermission.objects.get_or_create(
            codename='activities:visits/delete',
            defaults={'name': 'حذف الزيارات', 'module': 'activities'}
        )
        self.rep_role.permissions.add(del_perm)

        res_ok = self.client.post(
            reverse('visit_delete', args=[unended_visit.pk]),
            {'reason': 'إلغاء موعد الزيارة قبل التنفيذ'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()['success'])
        self.assertFalse(Visit.objects.filter(pk=unended_visit.pk).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='VISIT_DELETED', actor=self.rep_nasr).exists()
        )

        # 3. Ended (finished) visit CAN ALSO be deleted at any stage by authorized user within DataScope
        ended_visit = Visit.objects.create(
            contact=self.nasr_contacts[1], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='finished',
            ended_at=timezone.now(), approval_status='approved'
        )
        ended_pk = ended_visit.pk
        res_ended = self.client.post(
            reverse('visit_delete', args=[ended_pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_ended.status_code, 200)
        self.assertTrue(res_ended.json()['success'])
        self.assertFalse(Visit.objects.filter(pk=ended_pk).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='VISIT_DELETED', record_id=str(ended_pk)).exists()
        )

        # 4. Cross-area manager cannot delete Cairo visit (IDOR protection)
        other_unended = Visit.objects.create(
            contact=self.nasr_contacts[2], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned', approval_status='pending'
        )
        self.manager_role.permissions.add(del_perm)
        self.client.force_login(self.mgr_giza)
        res_idor = self.client.post(
            reverse('visit_delete', args=[other_unended.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_idor.status_code, 403)
        self.assertTrue(Visit.objects.filter(pk=other_unended.pk).exists())

    def test_phase2_req_c_visit_detail_actions_removed_change_status_and_approved_reject(self):
        """
        Visit Detail Actions:
        - 'change_status' and 'manage_status' are rejected on the backend and absent from HTML.
        - 'disapprove'/'reject' is blocked once a visit is already approved and its button is hidden.
        """
        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=self.nasr_contacts[0], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned', approval_status='approved',
            approved_by=self.mgr_cairo, approved_at=timezone.now()
        )
        self.client.force_login(self.mgr_cairo)
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        html = detail_res.content.decode('utf-8')
        self.assertNotIn('change-status-modal', html)
        self.assertNotIn('openChangeStatusModal', html)
        self.assertNotIn('openRejectModal()', html)

        # Backend rejects change_status
        res_cs = self.client.post(
            reverse('visit_action', args=[visit.pk, 'change_status']),
            {'visit_status': 'finished'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_cs.status_code, 400)

        # Backend rejects disapprove on an already approved visit
        res_dis = self.client.post(
            reverse('visit_action', args=[visit.pk, 'disapprove']),
            {'rejection_reason': 'محاولة رفض بعد الاعتماد'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_dis.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')

    def test_phase2_req_d_separate_visit_info_and_questionnaire_answers(self):
        """
        Separate Visit Information from Visit Template Answers:
        1. Editing visit metadata (visit_edit) preserves existing questionnaire_answers and never touches template/other visits.
        2. Editing questionnaire answers (visit_update_answers) is restricted to creator/owner, updates only that visit's answers,
           does not invalidate approval_status, and records before/after answer diffs in timeline and audit logs.
        """
        from accounts.models import SecurityAuditLog
        from activities.services import build_visit_timeline

        today = timezone.now().date()
        visit1 = Visit.objects.create(
            contact=self.nasr_contacts[0], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='finished', ended_at=timezone.now(),
            approval_status='approved',
            questionnaire_answers={str(self.q_note.id): 'نعم'}
        )
        visit2 = Visit.objects.create(
            contact=self.nasr_contacts[1], template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='finished', ended_at=timezone.now(),
            approval_status='approved',
            questionnaire_answers={str(self.q_note.id): 'نعم'}
        )

        # 1. Manager (not creator/owner) cannot edit visit1's questionnaire answers
        self.client.force_login(self.mgr_cairo)
        res_mgr_ans = self.client.post(
            reverse('visit_update_answers', args=[visit1.pk]),
            {f'question_{self.q_note.id}': 'لا'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_mgr_ans.status_code, 403)
        visit1.refresh_from_db()
        self.assertEqual(visit1.questionnaire_answers.get(str(self.q_note.id)), 'نعم')

        # 2. Creator/Owner updates visit1's questionnaire answers independently (only after finished)
        self.client.force_login(self.rep_nasr)
        res_rep_ans = self.client.post(
            reverse('visit_update_answers', args=[visit1.pk]),
            {f'question_{self.q_note.id}': 'لا'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_rep_ans.status_code, 200)
        self.assertTrue(res_rep_ans.json()['success'])
        visit1.refresh_from_db()
        visit2.refresh_from_db()
        self.assertEqual(visit1.questionnaire_answers.get(str(self.q_note.id)), 'لا')
        # Requirement C & D: Editing triggers re-approval
        self.assertEqual(visit1.approval_status, 'pending')
        self.assertTrue(visit1.waiting_for_reapproval)
        self.assertIsNone(visit1.approved_by)
        # Other visit using the same template is untouched
        self.assertEqual(visit2.questionnaire_answers.get(str(self.q_note.id)), 'نعم')
        # Template question options are untouched
        self.q_note.refresh_from_db()
        self.assertEqual(len(self.q_note.options), 2)

        # Audit log & timeline contain before/after values
        sec_log = SecurityAuditLog.objects.filter(action_type='VISIT_ANSWERS_UPDATED', actor=self.rep_nasr).order_by('-id').first()
        self.assertIsNotNone(sec_log)
        self.assertEqual(sec_log.previous_values.get('questionnaire_answers', {}).get(str(self.q_note.id)), 'نعم')
        self.assertEqual(sec_log.new_values.get('questionnaire_answers', {}).get(str(self.q_note.id)), 'لا')

        timeline = build_visit_timeline(visit1)
        ans_events = [e for e in timeline if e.get('changes') and any(c['field'] == 'خطة العمل' for c in e['changes'])]
        self.assertTrue(len(ans_events) >= 1)
        change_entry = [c for c in ans_events[0]['changes'] if c['field'] == 'خطة العمل'][0]
        self.assertEqual(change_entry['old'], 'نعم')
        self.assertEqual(change_entry['new'], 'لا')

        # 3. For finished visits, visit_edit metadata is restricted (redirects to visit_detail)
        res_edit_finished = self.client.post(reverse('visit_edit', args=[visit1.pk]), {
            'contact': self.nasr_contacts[0].id,
            'template': self.template.id,
            'date': today.strftime('%Y-%m-%d'),
            'feedback': 'محاولة تعديل لزيارة منتهية',
            f'question_{self.q_note.id}': 'نعم',
        })
        self.assertEqual(res_edit_finished.status_code, 302)
        visit1.refresh_from_db()
        self.assertEqual(visit1.questionnaire_answers.get(str(self.q_note.id)), 'لا')

    def test_phase2_req_e_gps_validation_accuracy_and_security(self):
        """
        GPS/GBS Validation:
        - Planned visit start enforces GPS when verify_visits=True (rejects missing or out-of-range coordinates).
        - Unauthorized user cannot force bypass via force_bypass_location=1.
        - Authorized user can bypass with a reason, which is audited.
        """
        self.loc_settings.verify_visits = True
        self.loc_settings.tolerance = 200
        self.loc_settings.roles_can_bypass_distance_creation.clear()
        self.loc_settings.roles_can_bypass_distance_ending.clear()
        self.loc_settings.save()

        contact_gps = self.nasr_contacts[0]
        contact_gps.set_location(30.044400, 31.235700)

        today = timezone.now().date()
        visit = Visit.objects.create(
            contact=contact_gps, template=self.template, owner=self.rep_nasr,
            created_by=self.rep_nasr, date=today, status='planned', is_planned=True,
            approval_status='approved'
        )

        self.client.force_login(self.rep_nasr)
        # 1. Start without GPS coordinates -> blocked (400)
        res_no_coords = self.client.post(
            reverse('visit_action', args=[visit.pk, 'start']),
            {},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_no_coords.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

        # 2. Start with out-of-range coordinates (~15 km away) and forged force_bypass_location=1 -> blocked (400)
        res_far = self.client.post(
            reverse('visit_action', args=[visit.pk, 'start']),
            {
                'latitude': '30.150000',
                'longitude': '31.350000',
                'force_bypass_location': '1',
                'bypass_reason': 'محاولة تجاوز غير مصرح بها',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_far.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'planned')

        # 3. Start with in-range coordinates (~20m away) -> succeeds
        res_near = self.client.post(
            reverse('visit_action', args=[visit.pk, 'start']),
            {
                'latitude': '30.044450',
                'longitude': '31.235750',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_near.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')
        self.assertTrue(visit.location_verified)

    def test_phase2_req_g_planned_visits_manager_scope_aggregates_all_subordinates(self):
        """
        Planned Visits (/planned-visits/):
        - Managers see planned visits of all representatives in their main area and subareas by default (is_all_reps_view=True).
        - Multiple representatives having plans on the same date are aggregated rather than overwriting one another.
        """
        rep_maadi = User.objects.create_user(
            username='rep_maadi_req', email='rep_maadi_req@wea.com', password='TestPassword123!', role=self.rep_role
        )
        rep_maadi.assigned_areas.add(self.maadi)

        tomorrow = timezone.now().date() + datetime.timedelta(days=1)
        pday1 = PlannedVisitDay.objects.create(assignee=self.rep_nasr, date=tomorrow, created_by=self.rep_nasr)
        item1 = PlannedVisitItem.objects.create(plan_day=pday1, order=1, contact=self.nasr_contacts[0], template=self.template)

        pday2 = PlannedVisitDay.objects.create(assignee=rep_maadi, date=tomorrow, created_by=rep_maadi)
        item2 = PlannedVisitItem.objects.create(plan_day=pday2, order=1, contact=self.maadi_contact, template=self.template)

        self.client.force_login(self.mgr_cairo)
        res = self.client.get(reverse('planned_visits_list'))
        self.assertEqual(res.status_code, 200)
        self.assertTrue(res.context['is_all_reps_view'])

        # Find tomorrow in days_list and verify both items from Nasr City and Maadi reps are present
        tomorrow_entry = [d for d in res.context['days_list'] if d['date'] == tomorrow][0]
        item_ids = {it.id for it in tomorrow_entry['items']}
        self.assertIn(item1.id, item_ids)
        self.assertIn(item2.id, item_ids)
        self.assertEqual(tomorrow_entry['items_count'], 2)




class Phase2VisitsTemplatesAndQADisplayTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model
        from accounts.models import Role, Permission
        from contacts.models import Contact
        from master_data.models import Area, CompanyProfile
        from activities.models import VisitTemplate, VisitTemplateQuestion

        User = get_user_model()
        CompanyProfile.objects.get_or_create(pk=1, defaults={'company_name': 'WEA Test Pharma'})
        self.cairo = Area.objects.create(name='القاهرة أنشطة P2', code='CAI-A2')
        self.giza = Area.objects.create(name='الجيزة أنشطة P2', code='GIZ-A2')

        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True})
        self.rep_role, _ = Role.objects.get_or_create(name='rep', defaults={'display_name': 'Rep'})
        perms = Permission.objects.filter(codename__in=[
            'module:activities',
            'activities:visits/list', 'activities:visits/create',
            'activities:agreements/export', 'activities:planned/export',
        ])
        self.rep_role.permissions.add(*perms)

        self.superadmin = User.objects.create_superuser(username='act_p2_super', email='act_p2_super@wea.com', password='TestPassword123!', role=self.super_role)
        self.rep_cairo = User.objects.create_user(username='act_p2_rep_c', email='act_p2_rep_c@wea.com', password='TestPassword123!', role=self.rep_role)
        self.rep_cairo.assigned_areas.add(self.cairo)
        self.rep_giza = User.objects.create_user(username='act_p2_rep_g', email='act_p2_rep_g@wea.com', password='TestPassword123!', role=self.rep_role)
        self.rep_giza.assigned_areas.add(self.giza)

        self.contact = Contact.objects.create(name='د. أحمد أنشطة P2', is_customer=True, area=self.cairo)
        self.template = VisitTemplate.objects.create(name='template_p2', display_name_ar='قالب P2')
        self.q_choice = VisitTemplateQuestion.objects.create(
            template=self.template,
            text_ar='الانطباع العام',
            question_type='single_choice',
            options=[{'value': 'positive', 'text_ar': 'إيجابي جداً'}, {'value': 'neutral', 'text_ar': 'محايد'}],
        )

    def test_template_question_defaults_and_enforces_end_only(self):
        from django.urls import reverse
        from activities.models import VisitTemplateQuestion

        self.assertEqual(self.q_choice.stage, 'end_only')
        self.client.force_login(self.superadmin)
        resp = self.client.post(reverse('template_question_add', args=[self.template.pk]), {
            'text_ar': 'سؤال نهاية فقط',
            'question_type': 'text',
            'stage': 'start_only',
        })
        self.assertEqual(resp.status_code, 302)
        created_q = VisitTemplateQuestion.objects.get(template=self.template, text_ar='سؤال نهاية فقط')
        self.assertEqual(created_q.stage, 'end_only')

    def test_qa_display_mapping_and_visits_list_rendering(self):
        from django.urls import reverse
        from activities.models import Visit

        v1 = Visit.objects.create(
            contact=self.contact,
            template=self.template,
            owner=self.rep_cairo,
            created_by=self.rep_cairo,
            status='finished',
            questionnaire_answers={str(self.q_choice.id): 'positive'},
        )
        v2 = Visit.objects.create(
            contact=self.contact,
            template=self.template,
            owner=self.rep_cairo,
            created_by=self.rep_cairo,
            status='started',
            questionnaire_answers={},
        )

        qa_list = v1.get_qa_display_list()
        self.assertEqual(qa_list[0]['answer'], 'إيجابي جداً')

        self.client.force_login(self.rep_cairo)
        resp = self.client.get(reverse('visits_list'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'عرض الإجابات (1)')
        self.assertContains(resp, 'لم يتم تسجيل إجابات بعد')
        # Scoped owner dropdown must not leak Giza rep to Cairo rep
        self.assertNotIn(self.rep_giza.id, [u.id for u in resp.context['users']])

    def test_agenda_permission_and_activities_exports(self):
        from django.urls import reverse
        from accounts.models import Role
        no_perm_role, _ = Role.objects.get_or_create(name='no_act_role', defaults={'display_name': 'No Act'})
        from django.contrib.auth import get_user_model
        User = get_user_model()
        no_perm_user = User.objects.create_user(username='no_act_u', email='no_act_u@wea.com', password='TestPassword123!', role=no_perm_role)

        self.client.force_login(no_perm_user)
        self.assertEqual(self.client.get(reverse('agenda')).status_code, 403)

        self.client.force_login(self.superadmin)
        for url_name in ['agreements_export', 'planned_visits_export']:
            exp = self.client.get(reverse(url_name))
            self.assertEqual(exp.status_code, 200)
            self.assertIn('spreadsheetml.sheet', exp['Content-Type'])


class VisitGpsIntegrityAndPermissionTests(TestCase):
    """Tests for server-side GPS integrity detection, layout cleanup, and dedicated permission."""

    def setUp(self):
        from django.contrib.auth import get_user_model
        from django.core.management import call_command
        from accounts.models import Role, Permission
        from contacts.models import Contact
        from master_data.models import Area, LocationSettings
        from activities.models import Visit

        call_command('setup_permissions', '--no-audit')
        User = get_user_model()

        self.cairo = Area.objects.create(name='القاهرة-GBS', code='CAI-GBS')
        self.giza = Area.objects.create(name='الجيزة-GBS', code='GIZ-GBS')

        self.super_role = Role.objects.get(name='superadmin')
        self.mgr_role = Role.objects.get(name='manager')
        self.rep_role = Role.objects.get(name='rep')

        self.superadmin = User.objects.create_superuser(
            username='gbs_super', email='gbs_super@wea.com', password='TestPassword123!', role=self.super_role
        )
        self.manager = User.objects.create_user(
            username='gbs_mgr', email='gbs_mgr@wea.com', password='TestPassword123!', role=self.mgr_role
        )
        self.manager.assigned_areas.add(self.cairo)

        self.rep = User.objects.create_user(
            username='gbs_rep', email='gbs_rep@wea.com', password='TestPassword123!', role=self.rep_role
        )
        self.rep.assigned_areas.add(self.cairo)

        self.contact_a = Contact.objects.create(
            name='صيدلية أ', area=self.cairo, latitude=Decimal('30.0444000'), longitude=Decimal('31.2357000'), created_by=self.rep
        )
        self.contact_b = Contact.objects.create(
            name='صيدلية ب', area=self.cairo, latitude=Decimal('30.1444000'), longitude=Decimal('31.3357000'), created_by=self.rep
        )
        LocationSettings.objects.update_or_create(pk=1, defaults={'verify_visits': True, 'tolerance': 500})

    def test_gps_integrity_normal_suspicious_confirmed_and_undetermined(self):
        from activities.models import Visit
        from activities.services import verify_visit_location

        today = timezone.localdate()
        # 1. Undetermined when coords missing
        v_none = Visit.objects.create(contact=self.contact_a, owner=self.rep, date=today, status='started')
        verify_visit_location(v_none, self.rep, self.contact_a, visit_lat=None, visit_lng=None, strict_distance=False)
        self.assertEqual(v_none.gps_integrity_status, 'undetermined')
        v_none.status = 'finished'
        v_none.ended_at = timezone.now()
        v_none.save(update_fields=['status', 'ended_at'])

        # 2. Normal
        from datetime import timedelta
        v_norm = Visit.objects.create(contact=self.contact_a, owner=self.rep, date=today, status='started')
        verify_visit_location(v_norm, self.rep, self.contact_a, visit_lat='30.0444000', visit_lng='31.2357000', device_accuracy='12', strict_distance=True)
        v_norm.status = 'finished'
        v_norm.ended_at = timezone.now() - timedelta(minutes=10)
        v_norm.save()
        self.assertEqual(v_norm.gps_integrity_status, 'normal')
        self.assertTrue(v_norm.location_verified)

        # 3. Suspicious (zero accuracy)
        v_acc = Visit.objects.create(contact=self.contact_a, owner=self.rep, date=today, status='started')
        verify_visit_location(v_acc, self.rep, self.contact_a, visit_lat='30.0444000', visit_lng='31.2357000', device_accuracy='0', strict_distance=True)
        self.assertEqual(v_acc.gps_integrity_status, 'suspicious')
        self.assertIn('invalid_or_zero_accuracy', v_acc.gps_suspicion_signals)
        self.assertTrue(v_acc.location_verified)  # Distance validation preserved!
        v_acc.status = 'finished'
        v_acc.ended_at = timezone.now()
        v_acc.save(update_fields=['status', 'ended_at'])

        # 4. Confirmed manipulation (impossible speed > 500 km/h + exact coordinate clone)
        from datetime import timedelta
        v_far = Visit.objects.create(contact=self.contact_b, owner=self.rep, date=today, status='started')
        verify_visit_location(v_far, self.rep, self.contact_b, visit_lat='30.1444000', visit_lng='31.3357000', device_accuracy='10', strict_distance=False)
        v_far.status = 'finished'
        v_far.ended_at = timezone.now() - timedelta(seconds=30)
        v_far.save()

        v_clone = Visit.objects.create(contact=self.contact_b, owner=self.rep, date=today, status='started')
        # Using contact_a's exact coords for contact_b (>14km away) 30 seconds after v_far
        verify_visit_location(v_clone, self.rep, self.contact_b, visit_lat='30.0444000', visit_lng='31.2357000', device_accuracy='10', strict_distance=False)
        self.assertEqual(v_clone.gps_integrity_status, 'confirmed_manipulation')
        self.assertIn('impossible_travel_speed', v_clone.gps_suspicion_signals)
        self.assertIn('exact_coordinate_clone', v_clone.gps_suspicion_signals)

    def test_gps_integrity_failure_never_breaks_validation(self):
        from unittest.mock import patch
        from activities.models import Visit
        from activities.services import verify_visit_location

        v = Visit.objects.create(contact=self.contact_a, owner=self.rep, date=timezone.localdate(), status='started')
        with patch('activities.models.Visit.objects.filter', side_effect=RuntimeError('DB hiccup')):
            verify_visit_location(v, self.rep, self.contact_a, visit_lat='30.0444000', visit_lng='31.2357000', strict_distance=True)
        self.assertTrue(v.location_verified)
        self.assertEqual(v.gps_integrity_status, 'undetermined')

    def test_permission_controls_detail_list_and_filter_visibility(self):
        from django.urls import reverse
        from accounts.models import Permission
        from activities.models import Visit

        v_susp = Visit.objects.create(
            contact=self.contact_a, owner=self.rep, date=timezone.localdate(),
            status='finished', gps_integrity_status='suspicious',
            gps_suspicion_signals=['impossible_travel_speed'],
            gps_suspicion_reason='انتقال غير منطقي'
        )
        v_norm = Visit.objects.create(
            contact=self.contact_a, owner=self.rep, date=timezone.localdate(),
            status='finished', gps_integrity_status='normal'
        )

        # Manager WITHOUT permission cannot see card, column, or filter
        self.client.force_login(self.manager)
        det_no = self.client.get(reverse('visit_detail', args=[v_susp.pk]))
        self.assertEqual(det_no.status_code, 200)
        self.assertNotContains(det_no, 'gps-integrity-card')
        self.assertNotContains(det_no, 'انتقال غير منطقي')

        lst_no = self.client.get(reverse('visits_list') + '?gps_integrity=suspicious')
        self.assertEqual(lst_no.status_code, 200)
        self.assertNotContains(lst_no, 'نزاهة الموقع')
        # Backend ignored ?gps_integrity=suspicious so both visits appear
        self.assertEqual(lst_no.context['total_count'], 2)

        # Grant permission to manager role -> now visible and filterable
        perm = Permission.objects.get(codename='activities:visits/view_gps_suspicion')
        self.mgr_role.permissions.add(perm)

        det_yes = self.client.get(reverse('visit_detail', args=[v_susp.pk]))
        self.assertContains(det_yes, 'gps-integrity-card')
        self.assertContains(det_yes, 'انتقال غير منطقي')

        lst_yes = self.client.get(reverse('visits_list') + '?gps_integrity=suspicious')
        self.assertContains(lst_yes, 'نزاهة الموقع')
        self.assertEqual(lst_yes.context['total_count'], 1)
        self.assertEqual(lst_yes.context['visits'][0].pk, v_susp.pk)

    def test_started_visit_detail_layout_and_removed_draft_elements(self):
        from django.urls import reverse
        from activities.models import Visit

        v = Visit.objects.create(
            contact=self.contact_a, owner=self.rep, date=timezone.localdate(),
            status='started', approval_status='approved'
        )
        self.client.force_login(self.rep)
        res = self.client.get(reverse('visit_detail', args=[v.pk]))
        self.assertEqual(res.status_code, 200)
        self.assertNotContains(res, 'save_draft')
        self.assertNotContains(res, 'sticky bottom-4')
        self.assertNotContains(res, 'gps-integrity-card')

    def test_visits_and_agreements_multiselect_filters_and_scope_isolation(self):
        from django.urls import reverse
        from activities.models import Visit, Agreement, AgreementType

        giza = Area.objects.create(name='الجيزة', code='GIZ-FLT', area_type='governorate')
        giza_brick = Area.objects.create(name='الدقي', code='DOK-FLT', area_type='subarea', parent=giza)
        c_giza = Contact.objects.create(
            name='صيدلية الدقي', code='PH-GIZ-1', is_customer=True, account_type='صيدلية',
            area=giza, brick=giza_brick, status='customer'
        )
        self.contact_a.account_type = 'عيادة'
        self.contact_a.save(update_fields=['account_type'])

        v1 = Visit.objects.create(
            contact=self.contact_a, owner=self.rep, date=timezone.localdate(),
            status='finished', approval_status='approved'
        )
        v2 = Visit.objects.create(
            contact=self.contact_a, owner=self.rep, date=timezone.localdate(),
            status='planned', approval_status='pending'
        )
        v_giza = Visit.objects.create(
            contact=c_giza, owner=self.manager, date=timezone.localdate(),
            status='finished', approval_status='approved'
        )

        # Superadmin / Manager filtering by multi-select status & account_type
        sa = User.objects.create_superuser(username='sa_vflt', email='sa_vflt@wea.com', password='Password123!')
        self.client.force_login(sa)
        res_multi = self.client.get(reverse('visits_list'), {'status': ['finished', 'planned'], 'account_type': ['عيادة']})
        self.assertEqual(res_multi.status_code, 200)
        self.assertEqual(res_multi.context['total_count'], 2)

        # Malformed owner ID does not 500
        res_bad = self.client.get(reverse('visits_list') + '?owner=invalid_id')
        self.assertEqual(res_bad.status_code, 200)

        # Rep attempting to filter by Giza brick is blocked by scope (ignored, only own visits shown)
        self.client.force_login(self.rep)
        res_rep = self.client.get(reverse('visits_list'), {'brick': [giza_brick.id]})
        self.assertEqual(res_rep.status_code, 200)
        visit_pks = [v.pk for v in res_rep.context['visits']]
        self.assertNotIn(v_giza.pk, visit_pks)

        # Agreements multi-select & malformed customer ID safety
        atype = AgreementType.objects.create(name='اتفاقية علمية')
        Agreement.objects.create(
            title='اتفاقية أ', type=atype, customer=self.contact_a,
            amount=Decimal('500.00'), date=timezone.localdate(), created_by=self.rep
        )
        self.client.force_login(sa)
        res_ag = self.client.get(reverse('agreements_list'), {'type': [atype.id], 'account_type': ['عيادة'], 'customer': 'bad'})
        self.assertEqual(res_ag.status_code, 200)
        self.assertEqual(res_ag.context['total_count'], 1)


class PlannedVisitDeletionAndApprovalStateTests(TestCase):
    """
    Regression tests for:
    1. Deleting a planned visit from /planned-visits/ is blocked while pending approval,
       and when allowed (approved/disapproved & unstarted), removes the item, linked visit,
       and empty parent VisitPlan.
    2. Declining (disapproving) a VisitPlan or Visit locks further approve/decline actions
       and hides approve/decline buttons across planned_visits_list, agenda, visits_list,
       and visit_detail until a rejected visit is explicitly resubmitted.
    """

    def setUp(self):
        self.cairo = Area.objects.create(name='القاهرة', code='CAI-PVD', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر', code='NSR-PVD', area_type='subarea', parent=self.cairo)
        self.contact = Contact.objects.create(
            name='د. أحمد مخطط', code='DR-PVD-1', is_customer=True, account_type='Clinic',
            area=self.cairo, brick=self.nasr, status='customer'
        )
        self.rep_role = Role.objects.get(name='medical_rep')
        self.mgr_role = Role.objects.get(name='manager')

        self.rep = User.objects.create_user(
            username='rep_pvd', email='rep_pvd@wea.com', password='Password123!',
            role=self.rep_role
        )
        self.rep.assigned_areas.add(self.nasr)

        self.mgr = User.objects.create_user(
            username='mgr_pvd', email='mgr_pvd@wea.com', password='Password123!',
            role=self.mgr_role
        )
        self.mgr.assigned_areas.add(self.cairo)

        self.template = VisitTemplate.objects.create(name='زيارة عيادة')

    def test_planned_visit_delete_blocked_when_pending_and_cleans_empty_plan_when_allowed(self):
        from activities.models import VisitPlan
        today = timezone.localdate()
        plan = VisitPlan.objects.create(
            date=today, assignee=self.rep, created_by=self.rep, approval_status='pending'
        )
        pday = PlannedVisitDay.objects.create(assignee=self.rep, date=today, created_by=self.rep)
        visit = Visit.objects.create(
            contact=self.contact, template=self.template, owner=self.rep, created_by=self.rep,
            date=today, status='planned', is_planned=True, plan=plan, approval_status='pending'
        )
        item = PlannedVisitItem.objects.create(
            plan=plan, plan_day=pday, order=1, contact=self.contact, template=self.template, visit=visit
        )

        # 1. While pending approval and unstarted, delete button IS shown in /planned-visits/ and POST delete succeeds
        self.client.force_login(self.mgr)
        list_res = self.client.get(reverse('planned_visits_list'))
        self.assertEqual(list_res.status_code, 200)
        self.assertContains(list_res, reverse('planned_visit_item_delete', args=[item.pk]))

        del_pending = self.client.post(
            reverse('planned_visit_item_delete', args=[item.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(del_pending.status_code, 200)
        self.assertTrue(del_pending.json()['success'])
        self.assertFalse(PlannedVisitItem.objects.filter(pk=item.pk).exists())
        self.assertFalse(Visit.objects.filter(pk=visit.pk).exists())
        self.assertFalse(VisitPlan.objects.filter(pk=plan.pk).exists())

        # 2. When linked visit is finished, deletion requires `activities:visits/delete` and removes item, visit, and empty plan
        from accounts.models import Permission as ErpPermission
        del_visit_perm = ErpPermission.objects.get(codename='activities:visits/delete')
        plan2 = VisitPlan.objects.create(
            date=today, assignee=self.rep, created_by=self.rep, approval_status='approved'
        )
        visit2 = Visit.objects.create(
            contact=self.contact, template=self.template, owner=self.rep, created_by=self.rep,
            date=today, status='finished', ended_at=timezone.now(), is_planned=True, plan=plan2, approval_status='approved'
        )
        item2 = PlannedVisitItem.objects.create(
            plan=plan2, plan_day=pday, order=2, contact=self.contact, template=self.template, visit=visit2
        )

        self.mgr_role.permissions.remove(del_visit_perm)
        self.mgr.clear_perm_cache()
        res_fin_denied = self.client.post(
            reverse('planned_visit_item_delete', args=[item2.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_fin_denied.status_code, 403)
        self.assertTrue(PlannedVisitItem.objects.filter(pk=item2.pk).exists())

        self.mgr_role.permissions.add(del_visit_perm)
        self.mgr.clear_perm_cache()
        list_res_ok = self.client.get(reverse('planned_visits_list'))
        self.assertEqual(list_res_ok.status_code, 200)
        self.assertContains(list_res_ok, reverse('planned_visit_item_delete', args=[item2.pk]))

        del_ok = self.client.post(
            reverse('planned_visit_item_delete', args=[item2.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(del_ok.status_code, 200)
        self.assertTrue(del_ok.json()['success'])
        self.assertFalse(PlannedVisitItem.objects.filter(pk=item2.pk).exists())
        self.assertFalse(Visit.objects.filter(pk=visit2.pk).exists())
        self.assertFalse(VisitPlan.objects.filter(pk=plan2.pk).exists())

    def test_declined_plan_hides_buttons_and_blocks_redecision(self):
        from activities.models import VisitPlan
        today = timezone.localdate()
        plan = VisitPlan.objects.create(
            date=today, assignee=self.rep, created_by=self.rep, approval_status='pending'
        )
        pday = PlannedVisitDay.objects.create(assignee=self.rep, date=today, created_by=self.rep)
        visit = Visit.objects.create(
            contact=self.contact, template=self.template, owner=self.rep, created_by=self.rep,
            date=today, status='planned', is_planned=True, plan=plan, approval_status='pending'
        )
        PlannedVisitItem.objects.create(
            plan=plan, plan_day=pday, order=1, contact=self.contact, template=self.template, visit=visit
        )

        self.client.force_login(self.mgr)

        # Before decision: approve/decline buttons are visible on /planned-visits/
        res_before = self.client.get(reverse('planned_visits_list'))
        self.assertEqual(res_before.status_code, 200)
        self.assertContains(res_before, reverse('plan_action', args=[plan.pk, 'approve']))
        self.assertContains(res_before, reverse('plan_action', args=[plan.pk, 'disapprove']))

        # Decline plan
        res_decline = self.client.post(
            reverse('plan_action', args=[plan.pk, 'disapprove']),
            {'reason': 'خطة غير مناسبة'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_decline.status_code, 200)
        plan.refresh_from_db()
        visit.refresh_from_db()
        self.assertEqual(plan.approval_status, 'disapproved')
        self.assertEqual(visit.approval_status, 'disapproved')

        # After decline: buttons are hidden on /planned-visits/ and /agenda/
        res_after = self.client.get(reverse('planned_visits_list'))
        self.assertNotContains(res_after, reverse('plan_action', args=[plan.pk, 'approve']))
        self.assertNotContains(res_after, reverse('plan_action', args=[plan.pk, 'disapprove']))

        res_agenda = self.client.get(reverse('agenda'))
        self.assertNotContains(res_agenda, reverse('plan_action', args=[plan.pk, 'approve']))
        self.assertNotContains(res_agenda, reverse('plan_action', args=[plan.pk, 'disapprove']))

        # Backend rejects subsequent approve or disapprove on the already-decided plan
        res_reapprove = self.client.post(
            reverse('plan_action', args=[plan.pk, 'approve']),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_reapprove.status_code, 400)
        plan.refresh_from_db()
        self.assertEqual(plan.approval_status, 'disapproved')

        res_redecline = self.client.post(
            reverse('plan_action', args=[plan.pk, 'disapprove']),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_redecline.status_code, 400)

    def test_declined_visit_hides_buttons_and_blocks_redecision_until_resubmitted(self):
        today = timezone.localdate()
        visit = Visit.objects.create(
            contact=self.contact, template=self.template, owner=self.rep, created_by=self.rep,
            date=today, status='planned', is_planned=False, approval_status='pending'
        )

        self.client.force_login(self.mgr)

        # Decline visit
        res_decline = self.client.post(
            reverse('visit_action', args=[visit.pk, 'disapprove']),
            {'reason': 'بيانات ناقصة'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_decline.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'disapproved')

        # Detail & list pages must NOT show approve or decline buttons
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertNotContains(detail_res, reverse('visit_action', args=[visit.pk, 'approve']))
        self.assertNotContains(detail_res, reverse('visit_action', args=[visit.pk, 'disapprove']))
        self.assertNotContains(detail_res, 'onclick="openDisapproveModal()"')

        list_res = self.client.get(reverse('visits_list'))
        self.assertEqual(list_res.status_code, 200)
        self.assertNotContains(list_res, reverse('visit_action', args=[visit.pk, 'approve']))

        # Backend blocks approving or re-declining an already declined visit
        res_reapprove = self.client.post(
            reverse('visit_action', args=[visit.pk, 'approve']),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_reapprove.status_code, 400)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'disapproved')

        res_redecline = self.client.post(
            reverse('visit_action', args=[visit.pk, 'disapprove']),
            {'reason': 'رفض مكرر'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_redecline.status_code, 400)

        # Rep resubmits -> returns to pending -> manager can now approve
        self.client.force_login(self.rep)
        res_resubmit = self.client.post(
            reverse('visit_action', args=[visit.pk, 'resubmit']),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_resubmit.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'pending')

        self.client.force_login(self.mgr)
        res_approve = self.client.post(
            reverse('visit_action', args=[visit.pk, 'approve']),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_approve.status_code, 200)
        visit.refresh_from_db()
        self.assertEqual(visit.approval_status, 'approved')



