import io
import json
import openpyxl
from decimal import Decimal
from django.test import TestCase, Client
from django.urls import reverse
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile

from contacts.models import (
    Contact, ContactAddress, ContactComment, ContactTodo, ContactActivity, ContactCommunicationMethod
)
from master_data.models import Area, ContactFieldSetting
from accounts.models import Role

User = get_user_model()


class ContactModelAndLifecycleTests(TestCase):
    """Verifies Contact model properties, defaults, and coordinate persistence."""

    def setUp(self):
        self.user = User.objects.create_superuser(
            username='admin_contact_model',
            email='admin_contact_model@wea.com',
            password='TestPassword123!'
        )
        self.gov = Area.objects.create(code='GOV-CAI', name='القاهرة', area_type='governorate')
        self.brick = Area.objects.create(code='BRK-NASR', name='مدينة نصر', area_type='subarea', parent=self.gov)

    def test_contact_properties(self):
        contact = Contact.objects.create(
            name='صيدلية النجاح الجديدة',
            contact_type='organization',
            is_customer=True,
            customer_category='A',
            specialty='Pediatrics',
            account_type='Hospital',
            status='customer',
            phone='01012345678',
            mobile='01212345678',
            area=self.brick,
            created_by=self.user,
        )
        self.assertEqual(contact.initials, 'صا')
        self.assertIn(contact.name, contact.display_tag)
        self.assertEqual(contact.status_label, 'Customer')

    def test_default_contact_classification_is_customer(self):
        """Newly created contact via contact_create defaults to status='customer' and is_customer=True."""
        client = Client()
        client.force_login(self.user)
        res = client.post(reverse('contact_create'), {
            'name': 'صيدلية المستقبل الجديدة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'area_id': self.gov.id,
            'mobile_number': '01012345678',
        })
        self.assertEqual(res.status_code, 302)
        new_contact = Contact.objects.filter(name='صيدلية المستقبل الجديدة').first()
        self.assertIsNotNone(new_contact)
        self.assertEqual(new_contact.status, 'customer')
        self.assertTrue(new_contact.is_customer)

    def test_contact_coordinates_saved_and_persisted_on_edit(self):
        """Coordinates entered on contact edit must be saved to ContactAddress and Contact."""
        contact = Contact.objects.create(
            name="صيدلية الأمل الكبرى",
            is_customer=True,
            mobile="01098765432",
            created_by=self.user,
            area=self.brick
        )
        client = Client()
        client.force_login(self.user)

        res = client.post(reverse('contact_edit', kwargs={'pk': contact.id}), {
            'name': "صيدلية الأمل الكبرى المحدثة",
            'contact_type': 'organization',
            'relations': ['عميل'],
            'mobile_number': '01098765432',
            'latitude': '30.044420',
            'longitude': '31.235712',
            'area_id': self.brick.id,
        })
        self.assertEqual(res.status_code, 302)
        contact.refresh_from_db()
        self.assertEqual(contact.name, "صيدلية الأمل الكبرى المحدثة")
        self.assertIsNotNone(contact.latitude)
        self.assertAlmostEqual(float(contact.latitude), 30.044420, places=4)
        self.assertAlmostEqual(float(contact.longitude), 31.235712, places=4)


class ContactViewAndCRUDTests(TestCase):
    """Verifies contacts list, search, filter, Kanban, detail, comments, address, and Excel workflows."""

    def setUp(self):
        self.user = User.objects.create_superuser(
            username='admin_contacts_crud',
            email='admin_contacts_crud@wea.com',
            password='TestPassword123!'
        )
        self.client = Client()
        self.client.force_login(self.user)

        self.gov = Area.objects.create(code='GOV01', name='القاهرة', area_type='governorate')
        self.area = Area.objects.create(code='SUB01', name='مدينة نصر', area_type='subarea', parent=self.gov)

        self.contact = Contact.objects.create(
            name='صيدلية النجاح الجديدة',
            contact_type='organization',
            is_customer=True,
            customer_category='A',
            specialty='Pediatrics',
            account_type='Hospital',
            status='customer',
            phone='01012345678',
            mobile='01212345678',
            area=self.area,
            created_by=self.user,
        )

        self.address = ContactAddress.objects.create(
            contact=self.contact,
            title='المقر الرئيسي',
            street_address='شارع عباس العقاد، عمارة 15',
            area=self.area,
            sub_area='المنطقة الأولى',
            is_main=True
        )

    def test_contacts_list_view(self):
        response = self.client.get(reverse('contacts_list'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'صيدلية النجاح الجديدة')
        self.assertContains(response, 'انشئ جهة اتصال')
        self.assertContains(response, 'تصدير إلى Excel')

    def test_contacts_list_filtering(self):
        response = self.client.get(reverse('contacts_list') + '?search=النجاح')
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'صيدلية النجاح الجديدة')

        response_nomatch = self.client.get(reverse('contacts_list') + '?search=غير_موجود')
        self.assertEqual(response_nomatch.status_code, 200)
        self.assertNotContains(response_nomatch, 'صيدلية النجاح الجديدة')

        response_cust = self.client.get(reverse('contacts_list') + '?relation=customer')
        self.assertEqual(response_cust.status_code, 200)
        self.assertContains(response_cust, 'صيدلية النجاح الجديدة')

    def test_contacts_kanban_view_case_insensitive(self):
        res_capital = self.client.get(reverse('contacts_list') + '?view=Kanban')
        self.assertEqual(res_capital.status_code, 200)
        self.assertEqual(res_capital.context['view_mode'], 'kanban')
        self.assertContains(res_capital, 'id="kanban-container"')
        self.assertIn('kanban_columns', res_capital.context)
        self.assertIn('kanban_data', res_capital.context)

        res_lower = self.client.get(reverse('contacts_list') + '?view=kanban')
        self.assertEqual(res_lower.status_code, 200)
        self.assertEqual(res_lower.context['view_mode'], 'kanban')

        res_filter = self.client.get(reverse('contacts_list') + '?view=Kanban&relation=customer&search=النجاح')
        self.assertEqual(res_filter.status_code, 200)
        self.assertIn('relation=customer', res_filter.context['filter_querystring'])

    def test_contact_detail_view(self):
        response = self.client.get(reverse('contact_detail', args=[self.contact.id]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'صيدلية النجاح الجديدة')
        self.assertContains(response, 'نظرة عامة')
        self.assertContains(response, 'الأنشطة')
        self.assertContains(response, 'المبيعات')
        self.assertContains(response, 'المرفقات')

    def test_contact_edit_view(self):
        response = self.client.post(
            reverse('contact_edit', args=[self.contact.id]),
            {
                'name': 'صيدلية النجاح والشفاء',
                'contact_type': 'organization',
                'relations': ['عميل'],
                'mobile_number': '01099998888',
                'customer_status': 'customer',
            }
        )
        self.assertEqual(response.status_code, 302)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.name, 'صيدلية النجاح والشفاء')

    def test_contact_update_status_ajax(self):
        response = self.client.post(
            reverse('contact_update_status', args=[self.contact.id]),
            {'status': 'inactive'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data.get('status'), 'ok')
        self.assertEqual(data.get('new_status'), 'Inactive')
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.status, 'inactive')

    def test_contact_add_comment(self):
        response = self.client.post(
            reverse('contact_add_comment', args=[self.contact.id]),
            {'comment': 'تم الاتصال بالعميل وتم الاتفاق على الزيارة.'}
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.contact.comments.count(), 1)
        self.assertEqual(self.contact.comments.first().text, 'تم الاتصال بالعميل وتم الاتفاق على الزيارة.')

    def test_contact_address_management(self):
        response = self.client.post(
            reverse('contact_add_address', args=[self.contact.id]),
            {
                'title': 'مخزن فرعي',
                'street_address': 'المنطقة الصناعية، بلوك 4',
                'area_id': self.area.id,
                'sub_area': 'المنطقة الصناعية',
            }
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.contact.addresses.count(), 2)

        new_address = self.contact.addresses.get(title='مخزن فرعي')
        response_del = self.client.post(reverse('contact_delete_address', args=[self.contact.id, new_address.id]))
        self.assertEqual(response_del.status_code, 302)
        self.assertEqual(self.contact.addresses.count(), 1)

    def test_contacts_export_excel(self):
        response = self.client.get(reverse('contacts_export'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        self.assertIn('.xlsx', response['Content-Disposition'])
        wb = openpyxl.load_workbook(io.BytesIO(response.content))
        ws = wb.active
        self.assertTrue(ws.sheet_view.rightToLeft)
        found = any(cell.value == 'صيدلية النجاح الجديدة' for row in ws.iter_rows() for cell in row)
        self.assertTrue(found)

    def test_contacts_import_template(self):
        response = self.client.get(reverse('contacts_import_template'))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
        wb = openpyxl.load_workbook(io.BytesIO(response.content))
        self.assertIn('البيانات', wb.sheetnames)
        self.assertIn('التعليمات', wb.sheetnames)
        ws = wb['البيانات']
        self.assertEqual(ws.cell(row=1, column=1).value, 'الاسم *')

    def test_contacts_import_workflow(self):
        get_resp = self.client.get(reverse('contacts_import'))
        self.assertEqual(get_resp.status_code, 200)
        self.assertContains(get_resp, 'استيراد Excel: جهات الاتصال')

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'البيانات'
        ws.append(['الاسم', 'النوع', 'الموبايل', 'المنطقة الرئيسية', 'الحد الائتماني'])
        ws.append(['صيدلية الأمل الكبرى', 'عميل', '01011122233', self.area.name, 50000.00])
        out = io.BytesIO()
        wb.save(out)
        out.seek(0)

        excel_file = SimpleUploadedFile('contacts_test.xlsx', out.getvalue(), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

        upload_resp = self.client.post(reverse('contacts_import'), {
            'action': 'upload',
            'excel_file': excel_file,
        })
        self.assertEqual(upload_resp.status_code, 302)
        batch_id = upload_resp['Location'].split('batch=')[1]
        preview_resp = self.client.get(upload_resp['Location'])
        self.assertEqual(preview_resp.status_code, 200)
        self.assertContains(preview_resp, 'صيدلية الأمل الكبرى')

        import_resp = self.client.post(reverse('contacts_import'), {
            'action': 'confirm',
            'batch_id': batch_id,
        })
        self.assertEqual(import_resp.status_code, 200)
        self.assertTrue(Contact.objects.filter(name='صيدلية الأمل الكبرى').exists())
        c = Contact.objects.get(name='صيدلية الأمل الكبرى')
        self.assertEqual(c.mobile, '01011122233')
        self.assertTrue(c.is_customer)


class ContactUdfTodosTimelineTests(TestCase):
    """Verifies User-Defined Fields (UDF), TODOs management, and activity timeline."""

    def setUp(self):
        self.client = Client()
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.admin_user = User.objects.create_superuser(
            username='admin_contacts_udf@wea.com',
            email='admin_contacts_udf@wea.com',
            password='Password123!',
            name='Admin Contacts UDF',
            role=self.superadmin_role
        )
        self.client.login(username='admin_contacts_udf@wea.com', password='Password123!')

        self.cairo = Area.objects.create(name='القاهرة', area_type='governorate', is_company_area=False)

        self.udf_license = ContactFieldSetting.objects.create(
            field_key='license_number',
            display_name='رقم ترخيص الصيدلية',
            field_type='text',
            section='basic',
            order=1,
            is_active=True
        )
        self.udf_is_vip = ContactFieldSetting.objects.create(
            field_key='is_vip_customer',
            display_name='عميل مميز (VIP)',
            field_type='boolean',
            section='basic',
            order=2,
            is_active=True
        )
        self.udf_rating = ContactFieldSetting.objects.create(
            field_key='annual_capacity',
            display_name='السعة التخزينية',
            field_type='number',
            section='basic',
            order=3,
            is_active=True
        )
        self.udf_payment_terms = ContactFieldSetting.objects.create(
            field_key='payment_terms_choice',
            display_name='شروط الدفع المفضلة',
            field_type='single_choice',
            choices=['كاش', 'أجل 30 يوم', 'أجل 60 يوم'],
            section='basic',
            order=4,
            is_active=True
        )

        self.contact = Contact.objects.create(
            name='صيدلية الشفاء التجريبية',
            serial_num=8801,
            contact_type='organization',
            is_customer=True,
            area=self.cairo,
            custom_values={
                'license_number': 'LIC-998877',
                'is_vip_customer': True,
                'annual_capacity': 500,
                'payment_terms_choice': 'كاش'
            },
            created_by=self.admin_user
        )

    def test_contact_custom_fields_removed_from_detail_view(self):
        """Req B: formatted_custom_fields is removed from contact detail overview context."""
        res = self.client.get(reverse('contact_detail', kwargs={'pk': self.contact.id}))
        self.assertEqual(res.status_code, 200)
        self.assertNotIn('formatted_custom_fields', res.context)

    def test_contact_create_ignores_custom_fields(self):
        """Req B: contact_create no longer binds custom fields."""
        post_data = {
            'name': 'مركز الأمل الطبي',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'mobile_country_code': '+20',
            'mobile_number': '01011223344',
            'area_id': self.cairo.id,
            'custom_license_number': 'LIC-112233',
        }
        res = self.client.post(reverse('contact_create'), data=post_data)
        self.assertEqual(res.status_code, 302)

        new_contact = Contact.objects.filter(name='مركز الأمل الطبي').first()
        self.assertIsNotNone(new_contact)
        self.assertEqual(new_contact.custom_values, {})

    def test_contact_edit_ignores_custom_fields(self):
        """Req B: contact_edit no longer processes custom field inputs."""
        post_data = {
            'name': 'صيدلية الشفاء التجريبية المحدثة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'mobile_country_code': '+20',
            'mobile_number': '01099887766',
            'custom_license_number': 'LIC-UPDATED-001',
        }
        res = self.client.post(reverse('contact_edit', kwargs={'pk': self.contact.id}), data=post_data)
        self.assertEqual(res.status_code, 302)

        self.contact.refresh_from_db()
        self.assertEqual(self.contact.name, 'صيدلية الشفاء التجريبية المحدثة')
        self.assertNotEqual(self.contact.custom_values.get('license_number'), 'LIC-UPDATED-001')

    def test_contact_todos_no_blank_page_and_ajax_support(self):
        res = self.client.post(
            reverse('contact_create_todo', kwargs={'pk': self.contact.id}),
            data={'title': 'متابعة شحنة الأدوية مع المدير'}
        )
        self.assertEqual(res.status_code, 302)
        self.assertTrue(res.url.endswith('?tab=todos'))

        todo = ContactTodo.objects.filter(contact=self.contact, title='متابعة شحنة الأدوية مع المدير').first()
        self.assertIsNotNone(todo)
        self.assertFalse(todo.is_completed)

        res = self.client.post(
            reverse('contact_toggle_todo', kwargs={'pk': self.contact.id, 'todo_id': todo.id}),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data['status'], 'ok')
        self.assertTrue(data['is_completed'])

        res_detail = self.client.get(reverse('contact_detail', kwargs={'pk': self.contact.id}) + '?tab=todos')
        self.assertEqual(res_detail.status_code, 200)
        self.assertEqual(res_detail.context['active_tab'], 'todos')
        self.assertContains(res_detail, 'متابعة شحنة الأدوية مع المدير')

        res_del = self.client.post(
            reverse('contact_delete_todo', kwargs={'pk': self.contact.id, 'todo_id': todo.id}),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertFalse(ContactTodo.objects.filter(id=todo.id).exists())

    def test_contact_timeline_top5_and_paginated_api(self):
        for i in range(8):
            ContactActivity.objects.create(
                contact=self.contact,
                activity_type='visit' if i % 2 == 0 else 'order',
                title=f'نشاط رقم {i + 1}',
                notes=f'تفاصيل النشاط رقم {i + 1}',
                performed_by=self.admin_user
            )

        res = self.client.get(reverse('contact_detail', kwargs={'pk': self.contact.id}))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.context['recent_timeline']), 5)
        self.assertGreaterEqual(res.context['total_timeline_count'], 8)

        api_url = reverse('contact_timeline_events', kwargs={'pk': self.contact.id})
        res = self.client.get(api_url + '?page=1&per_page=5')
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(data['events']), 5)
        self.assertEqual(data['page'], 1)
        self.assertTrue(data['has_next'])

    def test_contact_activities_tab_without_calls(self):
        res = self.client.get(reverse('contact_detail_overview', kwargs={'pk': self.contact.id}) + '?tab=activities')
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.context['active_tab'], 'activities')
        content = res.content.decode('utf-8')
        self.assertIn('الزيارات', content)
        self.assertIn('الاتفاقيات', content)
        self.assertNotIn('المكالمات', content)


class ContactAPITests(TestCase):
    """Verifies Contacts REST / AJAX endpoints, security, and territorial scoping."""

    def setUp(self):
        self.client = Client()
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب مبيعات', 'is_sales_team': True, 'is_rep': True}
        )
        self.manager_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_MANAGER,
            defaults={'display_name': 'مدير فرع / منطقة', 'is_manager': True}
        )

        self.cairo_gov = Area.objects.create(code='CAI-GOV', name='القاهرة', area_type='governorate')
        self.dokki_subarea = Area.objects.create(code='DOK-BRK', name='حي الدقي', parent=self.cairo_gov, area_type='subarea')

        self.manager = User.objects.create_user(
            username='mgr_cairo',
            email='mgr_cairo@wea.com',
            password='Password123!',
            role=self.manager_role
        )
        self.manager.assigned_areas.add(self.cairo_gov)

        self.rep = User.objects.create_user(
            username='rep_cairo',
            email='rep_cairo@wea.com',
            password='Password123!',
            role=self.rep_role
        )
        self.rep.assigned_areas.add(self.cairo_gov)
        self.rep.assigned_areas.add(self.dokki_subarea)

    def test_get_subareas_api_auth_and_scoping(self):
        """Subareas API requires authentication and returns children scoped to user territory."""
        # 1. Anonymous user -> 401 Unauthorized
        anon_client = Client()
        anon_resp = anon_client.get(reverse('contact_subareas_api') + f'?area_id={self.cairo_gov.id}')
        self.assertEqual(anon_resp.status_code, 401)

        # 2. Manager with assigned Cairo area -> returns Cairo subareas
        self.client.force_login(self.manager)
        mgr_resp = self.client.get(reverse('contact_subareas_api') + f'?area_id={self.cairo_gov.id}')
        self.assertEqual(mgr_resp.status_code, 200)
        mgr_data = mgr_resp.json()
        self.assertIn('subareas', mgr_data)
        mgr_subarea_names = [s['name'] for s in mgr_data['subareas']]
        self.assertIn('حي الدقي', mgr_subarea_names)

        # 3. Representative assigned to Dokki brick -> returns assigned brick
        self.client.force_login(self.rep)
        rep_resp = self.client.get(reverse('contact_subareas_api') + f'?area_id={self.cairo_gov.id}')
        self.assertEqual(rep_resp.status_code, 200)
        rep_data = rep_resp.json()
        self.assertIn('subareas', rep_data)
        rep_subarea_names = [s['name'] for s in rep_data['subareas']]
        self.assertIn('حي الدقي', rep_subarea_names)


class ContactCommunicationMethodAndStatsTests(TestCase):
    """Verifies communication methods CRUD, primary sync, and active filter stats."""

    def setUp(self):
        self.client = Client()
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام الأعلى', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.user = User.objects.create_superuser(
            username='admin_comm_tests',
            email='admin_comm@wea.com',
            password='TestPassword123!',
            role=self.superadmin_role
        )
        self.client.force_login(self.user)

        self.gov = Area.objects.create(code='CAI-TEST', name='القاهرة', area_type='governorate')
        self.brick = Area.objects.create(code='NASR-TEST', name='مدينة نصر', parent=self.gov, area_type='subarea')

        self.contact = Contact.objects.create(
            name='مستشفى السلام التخصصي',
            contact_type='organization',
            is_customer=True,
            status='customer',
            mobile='01012345678',
            area=self.gov,
            brick=self.brick,
            created_by=self.user
        )

    def test_add_communication_method_ajax_and_form(self):
        # 1. AJAX POST
        res_ajax = self.client.post(
            reverse('contact_add_communication_method', kwargs={'pk': self.contact.id}),
            {
                'method_type': 'whatsapp',
                'value': '01099998888',
                'label': 'واتساب المبيعات',
                'is_primary': 'on'
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_ajax.status_code, 200)
        data = res_ajax.json()
        self.assertTrue(data.get('success'))
        self.assertEqual(self.contact.communication_methods.filter(method_type='whatsapp').count(), 1)

        # 2. Duplicate prevention
        res_dup = self.client.post(
            reverse('contact_add_communication_method', kwargs={'pk': self.contact.id}),
            {
                'method_type': 'whatsapp',
                'value': '01099998888',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest'
        )
        self.assertEqual(res_dup.status_code, 400)

    def test_edit_communication_method_and_primary_sync(self):
        comm = ContactCommunicationMethod.objects.create(
            contact=self.contact,
            method_type='mobile',
            value='01155554444',
            label='رقم بديل',
            is_primary=False
        )

        res = self.client.post(
            reverse('contact_edit_communication_method', kwargs={'pk': self.contact.id, 'method_id': comm.id}),
            {
                'method_type': 'mobile',
                'value': '01155554444',
                'label': 'الموبايل الأساسي',
                'is_primary': 'on'
            }
        )
        self.assertEqual(res.status_code, 302)
        comm.refresh_from_db()
        self.assertTrue(comm.is_primary)
        self.contact.refresh_from_db()
        self.assertEqual(self.contact.mobile, '01155554444')

    def test_delete_communication_method(self):
        comm = ContactCommunicationMethod.objects.create(
            contact=self.contact,
            method_type='email',
            value='info@alsalam.com',
            is_primary=False
        )
        self.assertEqual(self.contact.communication_methods.filter(id=comm.id).count(), 1)

        res = self.client.post(
            reverse('contact_delete_communication_method', kwargs={'pk': self.contact.id, 'method_id': comm.id})
        )
        self.assertEqual(res.status_code, 302)
        self.assertEqual(self.contact.communication_methods.filter(id=comm.id).count(), 0)

    def test_contacts_list_stats_respects_active_filters(self):
        # Create second contact with customer status
        c2 = Contact.objects.create(
            name='صيدلية الوفاء الحديثة',
            contact_type='organization',
            is_customer=True,
            status='customer',
            area=self.gov,
            created_by=self.user
        )
        # Create third contact with inactive status
        c3 = Contact.objects.create(
            name='صيدلية مغلقة',
            contact_type='person',
            is_customer=True,
            status='inactive',
            area=self.gov,
            created_by=self.user
        )

        # 1. Without filter: total=2 active contacts (inactive excluded by default)
        res_all = self.client.get(reverse('contacts_list'))
        self.assertEqual(res_all.status_code, 200)
        stats_all = res_all.context['stats']
        self.assertEqual(stats_all['total'], 2)
        self.assertEqual(stats_all['customers'], 2)

        # 2. Filter by search="السلام": total=1
        res_filtered = self.client.get(reverse('contacts_list') + '?search=السلام')
        self.assertEqual(res_filtered.status_code, 200)
        stats_filt = res_filtered.context['stats']
        self.assertEqual(stats_filt['total'], 1)
        self.assertEqual(stats_filt['customers'], 1)

        # 3. Filter by status="inactive": total=1 (c3 only), customers=1 (c3 is an inactive customer)
        res_inactive = self.client.get(reverse('contacts_list') + '?status=inactive')
        self.assertEqual(res_inactive.status_code, 200)
        stats_inact = res_inactive.context['stats']
        self.assertEqual(stats_inact['total'], 1)
        self.assertEqual(stats_inact['customers'], 1)


class ContactEditPrepopulationGPSAndMultiselectTests(TestCase):
    """Verifies Requirements B, D, J, K in contacts."""

    def setUp(self):
        self.client = Client()
        self.superadmin_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_SUPERADMIN,
            defaults={'display_name': 'مدير النظام', 'is_super': True, 'is_system': True, 'is_active': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name=Role.ROLE_REP,
            defaults={'display_name': 'مندوب', 'is_sales_team': True, 'is_rep': True}
        )
        self.admin = User.objects.create_superuser(
            username='admin_cnt_req', email='admin_cnt@wea.com', password='TestPassword123!', role=self.superadmin_role
        )
        self.cairo = Area.objects.create(code='GOV-CAI-CNT', name='القاهرة الكبرى', area_type='governorate')
        self.nasr = Area.objects.create(code='BRK-NAS-CNT', name='مدينة نصر', parent=self.cairo, area_type='subarea')
        self.maadi = Area.objects.create(code='BRK-MAA-CNT', name='المعادي', parent=self.cairo, area_type='subarea')
        self.giza = Area.objects.create(code='GOV-GIZ-CNT', name='الجيزة الكبرى', area_type='governorate')
        self.dokki = Area.objects.create(code='BRK-DOK-CNT', name='الدقي', parent=self.giza, area_type='subarea')

        self.rep_nasr = User.objects.create_user(
            username='rep_nasr_cnt', email='rep_nasr_cnt@wea.com', password='TestPassword123!', role=self.rep_role
        )
        self.rep_nasr.assigned_areas.add(self.nasr)

        self.parent_org = Contact.objects.create(
            name='مجموعة الشفاء الأم', contact_type='organization', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=self.admin
        )

    def test_contact_edit_prepopulates_area_brick_and_all_fields_without_address_row(self):
        # Contact created directly with area+brick but NO ContactAddress row (e.g. Excel import)
        contact = Contact.objects.create(
            name='صيدلية الاستيراد', contact_type='organization', is_customer=True, status='customer',
            customer_category='A+', specialty='صيدلية مجتمعية', account_type='Pharmacy',
            mobile='+20 1011223344', email='imp@test.com', area=self.cairo, brick=self.nasr,
            parent_org=self.parent_org, is_kol=True, credit_limit=Decimal('15000.00'),
            credit_period_days=45, created_by=self.admin
        )
        self.client.force_login(self.admin)
        res = self.client.get(reverse('contact_edit', kwargs={'pk': contact.pk}))
        self.assertEqual(res.status_code, 200)
        entries = res.context['address_entries']
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]['effective_area_id'], self.cairo.id)
        self.assertEqual(entries[0]['effective_brick_id'], self.nasr.id)
        html = res.content.decode('utf-8')
        self.assertIn(f'<option value="{self.cairo.id}" selected>', html)
        self.assertIn(f'<option value="{self.nasr.id}" selected>', html)
        self.assertIn('<option value="customer" selected>', html)
        self.assertIn(f'<option value="{self.parent_org.id}" selected>', html)

        # Updating brick via edit form synchronizes contact.brick and contact.area
        post_res = self.client.post(reverse('contact_edit', kwargs={'pk': contact.pk}), {
            'contact_type': 'organization',
            'status': 'customer',
            'relations': ['عميل'],
            'name': 'صيدلية الاستيراد',
            'parent_org': str(self.parent_org.id),
            'address_title[]': ['الفرع الرئيسي'],
            'address_area[]': [str(self.cairo.id)],
            'address_sub_area[]': [str(self.maadi.id)],
            'address_street[]': ['شارع النصر 10'],
            'address_is_main_flag[]': ['1'],
        })
        self.assertEqual(post_res.status_code, 302)
        contact.refresh_from_db()
        self.assertEqual(contact.area, self.cairo)
        self.assertEqual(contact.brick, self.maadi)
        self.assertEqual(contact.status, 'customer')
        self.assertEqual(contact.parent_org, self.parent_org)

    def test_contact_gps_persists_with_arabic_numerals_and_multiple_cards(self):
        self.client.force_login(self.admin)
        # Simulate multiple cards + Arabic numerals coordinate entry
        res = self.client.post(reverse('contact_create'), {
            'contact_type': 'organization',
            'relations': ['عميل'],
            'status': 'customer',
            'customer_category': 'HL',
            'specialty': 'N/A',
            'account_type': 'Pharmacy',
            'name': 'عيادة الإحداثيات',
            'address_title[]': ['الرئيسي', 'الفرعي'],
            'address_area[]': [str(self.cairo.id), str(self.giza.id)],
            'address_sub_area[]': [str(self.nasr.id), str(self.dokki.id)],
            'address_street[]': ['شارع 1', 'شارع 2'],
            'address_is_main_flag[]': ['1', '0'],
            'latitude': ['٣٠.٠٥٤٣٢١٠'],
            'longitude': ['٣١.٣٤١٢٣٤٥'],
        })
        self.assertEqual(res.status_code, 302)
        created = Contact.objects.get(name='عيادة الإحداثيات')
        self.assertTrue(created.has_saved_location)
        self.assertAlmostEqual(float(created.latitude), 30.054321, places=5)
        self.assertAlmostEqual(float(created.longitude), 31.3412345, places=5)

    def test_contacts_multiselect_apis_and_multi_filter_list_and_export(self):
        c1 = Contact.objects.create(name='عميل نصر', is_customer=True, status='customer', area=self.cairo, brick=self.nasr, created_by=self.admin)
        c2 = Contact.objects.create(name='عميل الدقي', is_customer=True, status='customer', area=self.giza, brick=self.dokki, created_by=self.admin)

        self.client.force_login(self.rep_nasr)
        # Empty q immediately returns authorized area/brick only
        r_areas = self.client.get(reverse('contacts_search_areas_api'))
        self.assertEqual(r_areas.status_code, 200)
        self.assertEqual([x['id'] for x in r_areas.json()['results']], [self.cairo.id])

        r_bricks = self.client.get(reverse('contacts_search_bricks_api'))
        self.assertEqual(r_bricks.status_code, 200)
        self.assertEqual([x['id'] for x in r_bricks.json()['results']], [self.nasr.id])

        # SuperAdmin filters contacts list + export by multiple areas/bricks
        self.client.force_login(self.admin)
        res_multi = self.client.get(reverse('contacts_list') + f'?area_id={self.cairo.id}&area_id={self.giza.id}&brick_id={self.nasr.id}')
        self.assertEqual(res_multi.status_code, 200)
        self.assertEqual(res_multi.context['stats']['total_contacts'], 2)  # self.parent_org + c1 in Nasr City
        listed_ids = {c.id for c in res_multi.context['contacts']}
        self.assertIn(c1.id, listed_ids)
        self.assertNotIn(c2.id, listed_ids)
        exp_multi = self.client.get(reverse('contacts_export') + f'?brick_id={self.nasr.id}')
        self.assertEqual(exp_multi.status_code, 200)

    def test_contact_edit_brick_scope_idor_rejection_and_search_api_total_count(self):
        from accounts.models import Permission
        p_edit = Permission.objects.get(codename='contacts:contacts/edit')
        p_view = Permission.objects.get(codename='contacts:contacts/view')
        p_mod = Permission.objects.get(codename='module:contacts')
        self.rep_nasr.role.permissions.add(p_edit, p_view, p_mod)
        self.rep_nasr.clear_perm_cache()

        contact = Contact.objects.create(
            name='صيدلية نصر الأصلية', contact_type='organization', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, created_by=self.rep_nasr
        )
        self.client.force_login(self.rep_nasr)

        # Rep attempts IDOR: modify contact's brick to Dokki (outside Cairo / Nasr City scope)
        bad_post = self.client.post(reverse('contact_edit', kwargs={'pk': contact.pk}), {
            'contact_type': 'organization',
            'status': 'customer',
            'relations': ['عميل'],
            'name': 'صيدلية نصر الأصلية',
            'address_title[]': ['الفرع الرئيسي'],
            'address_area[]': [str(self.giza.id)],
            'address_sub_area[]': [str(self.dokki.id)],
            'sub_area': str(self.dokki.id),
        })
        # Remains on edit page and displays scope error message
        self.assertEqual(bad_post.status_code, 200)
        contact.refresh_from_db()
        self.assertNotEqual(contact.brick, self.dokki)
        self.assertEqual(contact.brick, self.nasr)

        # Verify customers_search_api returns total_count
        res_api = self.client.get(reverse('customers_search_api') + '?q=نصر')
        self.assertEqual(res_api.status_code, 200)
        data = res_api.json()
        self.assertIn('total_count', data)
        self.assertGreaterEqual(data['total_count'], 1)


class SupplierActivationServiceTests(TestCase):
    """Tests safe matching and supplier flag activation without duplication."""

    def test_activate_suppliers_arabic_normalization_and_safety(self):
        from contacts.services import activate_suppliers_from_source
        from treasury.models import VendorAccount

        sup_area = Area.objects.create(code='SUP-AREA', name='موردين', area_type='governorate', is_company_area=True)
        existing_1 = Contact.objects.create(
            serial_num=16312,
            name='مصنع الاسبانية نيوتريشن المكملات الغذائية',
            is_customer=True,
            is_supplier=False,
            status='customer',
            area=sup_area,
            notes='keep me intact',
        )
        existing_2 = Contact.objects.create(
            serial_num=16115,
            name='مصنع اورجانيك للمكملات الغذائية بنها',
            is_customer=True,
            is_supplier=False,
            status='customer',
            area=sup_area,
        )
        existing_3 = Contact.objects.create(
            serial_num=16028,
            name='مطبعة المصريه للتوريدات مهندس زكى منصور',
            is_customer=True,
            is_supplier=False,
            status='customer',
            area=sup_area,
        )
        unrelated = Contact.objects.create(
            serial_num=90001,
            name='صيدلية unrelated',
            is_customer=True,
            is_supplier=False,
            status='customer',
        )
        dup_a = Contact.objects.create(serial_num=90002, name='شركة الأمل', is_customer=True, is_supplier=False)
        dup_b = Contact.objects.create(serial_num=90003, name='شركة الامل', is_customer=True, is_supplier=False)

        initial_count = Contact.objects.count()

        res = activate_suppliers_from_source(supplier_names=[
            'مصنع   الإسبانية  نيوتريشن المكملات الغذائية',  # Hamza + multi-space variation
            'مصنع أورجانيك للمكملات الغذائية بنها',         # Hamza variation
            'مطبعة المصرية للتوريدات مهندس زكي منصور',     # Ta marbuta + Alef maqsura variation
            'مورد غير موجود نهائياً',                        # Unmatched
            'شركة الامل',                                    # Ambiguous
        ])

        self.assertEqual(Contact.objects.count(), initial_count)
        self.assertEqual(len(res['matched']), 3)
        self.assertEqual(set(res['activated']), {existing_1.id, existing_2.id, existing_3.id})
        self.assertEqual(len(res['unmatched']), 1)
        self.assertEqual(len(res['ambiguous']), 1)

        existing_1.refresh_from_db()
        existing_2.refresh_from_db()
        existing_3.refresh_from_db()
        unrelated.refresh_from_db()
        dup_a.refresh_from_db()
        dup_b.refresh_from_db()

        self.assertTrue(existing_1.is_supplier)
        self.assertTrue(existing_1.is_customer)
        self.assertEqual(existing_1.status, 'customer')
        self.assertEqual(existing_1.notes, 'keep me intact')
        self.assertTrue(existing_2.is_supplier)
        self.assertTrue(existing_3.is_supplier)
        self.assertFalse(unrelated.is_supplier)
        self.assertFalse(dup_a.is_supplier)
        self.assertFalse(dup_b.is_supplier)

        # VendorAccounts created cleanly
        self.assertTrue(VendorAccount.objects.filter(supplier=existing_1).exists())
        self.assertTrue(VendorAccount.objects.filter(supplier=existing_2).exists())

        # Re-running is idempotent
        res_again = activate_suppliers_from_source(supplier_names=['مصنع الاسبانية نيوتريشن المكملات الغذائية'])
        self.assertEqual(res_again['activated'], [])
        self.assertEqual(res_again['already_active'], [existing_1.id])

    def test_contacts_phase2_lead_status_supplier_statement_and_comm_edit_url(self):
        """Regression test: contact_create accepts status='lead', total_leads counts status='lead', and contact_detail renders supplier statement & communications edit URL."""
        super_role, _ = Role.objects.get_or_create(name=Role.ROLE_SUPERADMIN, defaults={'display_name': 'Super', 'is_super': True})
        admin = User.objects.create_superuser(username='cnt_p2_reg_admin', email='cnt_p2_reg@wea.com', password='Password123!', role=super_role)
        cairo = Area.objects.create(code='CNT-P2-CAI', name='القاهرة جهات P2', area_type='governorate')
        self.client.force_login(admin)

        # 1. Create a lead contact with status='lead'
        post_lead = self.client.post(reverse('contact_create'), {
            'name': 'عيادة عميل محتمل جديد',
            'contact_type': 'organization',
            'status': 'lead',
            'relations': ['عميل'],
            'area_id': cairo.id,
        })
        self.assertEqual(post_lead.status_code, 302)
        lead_contact = Contact.objects.get(name='عيادة عميل محتمل جديد')
        self.assertEqual(lead_contact.status, 'lead')

        # 2. Contacts list stats.total_leads accurately reflects status='lead'
        list_resp = self.client.get(reverse('contacts_list'))
        self.assertEqual(list_resp.status_code, 200)
        self.assertGreaterEqual(list_resp.context['stats']['total_leads'], 1)
        self.assertEqual(list_resp.context['stats']['total_leads'], list_resp.context['stats']['leads'])

        # 3. Supplier contact detail shows vendor statement PDF option and /communications/ edit route
        supplier = Contact.objects.create(
            name='مورد اختبار كشف حساب',
            contact_type='organization',
            is_supplier=True,
            status='customer',
            area=cairo,
            created_by=admin,
        )
        detail_resp = self.client.get(reverse('contact_detail', kwargs={'pk': supplier.pk}))
        self.assertEqual(detail_resp.status_code, 200)
        self.assertContains(detail_resp, '/communications/')
        self.assertNotContains(detail_resp, '/communication-methods/')
        self.assertContains(detail_resp, reverse('vendor_statement_pdf', args=[supplier.pk]))

    def test_contact_status_change_respects_permissions_and_datascope(self):
        """Regression test: contact status changes (customer/lead/inactive) work for authorized users and enforce RBAC + DataScope."""
        from django.core.management import call_command
        from accounts.models import Permission, RoleModuleScope

        call_command('setup_permissions')
        super_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        rep_role = Role.objects.get(name=Role.ROLE_REP)
        cairo = Area.objects.create(code='ST-CAI', name='القاهرة حالة', area_type='governorate')
        nasr = Area.objects.create(code='ST-NSR', name='مدينة نصر حالة', area_type='subarea', parent=cairo)
        giza = Area.objects.create(code='ST-GIZ', name='الجيزة حالة', area_type='governorate')
        dokki = Area.objects.create(code='ST-DOK', name='الدقي حالة', area_type='subarea', parent=giza)

        admin = User.objects.create_superuser(username='st_admin@wea.com', email='st_admin@wea.com', password='Password123!', role=super_role)
        rep_nasr = User.objects.create_user(username='st_rep_nasr@wea.com', email='st_rep_nasr@wea.com', password='Password123!', role=rep_role)
        rep_nasr.assigned_areas.add(nasr)
        rep_dokki = User.objects.create_user(username='st_rep_dokki@wea.com', email='st_rep_dokki@wea.com', password='Password123!', role=rep_role)
        rep_dokki.assigned_areas.add(dokki)

        # Grant contacts edit permission to rep_role with brick manage_scope
        p_mod = Permission.objects.get(codename='module:contacts')
        p_view = Permission.objects.get(codename='contacts:contacts/view')
        p_edit = Permission.objects.get(codename='contacts:contacts/edit')
        rep_role.permissions.add(p_mod, p_view, p_edit)
        RoleModuleScope.objects.update_or_create(role=rep_role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'brick'})
        rep_nasr.clear_perm_cache()
        rep_dokki.clear_perm_cache()

        contact = Contact.objects.create(
            name='صيدلية اختبار الحالة',
            is_customer=True,
            status='customer',
            area=cairo,
            brick=nasr,
            created_by=rep_nasr,
        )

        # 1. Authorized rep in Nasr City can view dropdown and transition customer -> lead -> inactive -> customer
        self.client.force_login(rep_nasr)
        det = self.client.get(reverse('contact_detail', kwargs={'pk': contact.pk}))
        self.assertEqual(det.status_code, 200)
        self.assertTrue(det.context['can_edit_contact'])
        self.assertContains(det, 'id="contactStatusForm"')

        for target_status in ('lead', 'inactive', 'customer'):
            resp = self.client.post(reverse('contact_update_status', kwargs={'pk': contact.pk}), {'status': target_status})
            self.assertEqual(resp.status_code, 302)
            contact.refresh_from_db()
            self.assertEqual(contact.status, target_status)

        # 2. Out-of-scope rep in Dokki is blocked with 403 (HTML and AJAX JSON)
        self.client.force_login(rep_dokki)
        bad_html = self.client.post(reverse('contact_update_status', kwargs={'pk': contact.pk}), {'status': 'inactive'})
        self.assertEqual(bad_html.status_code, 403)
        bad_ajax = self.client.post(
            reverse('contact_update_status', kwargs={'pk': contact.pk}),
            {'status': 'inactive'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(bad_ajax.status_code, 403)
        contact.refresh_from_db()
        self.assertEqual(contact.status, 'customer')


class ContactStatusSyncCommandTests(TestCase):
    """Tests for `python manage.py sync_contact_statuses`."""

    def test_sync_contact_statuses_updates_status_and_optionally_adds_missing(self):
        import os
        import tempfile
        from io import StringIO
        from django.core.management import call_command
        from sales.models import CustomerAccount

        gov = Area.objects.create(code='15', name='محافظة الفيوم', area_type='governorate')

        c_uuid_to_lead = Contact.objects.create(
            serial_num=90001, name='صيدلية الاختبار 1', code='T-01', mobile='01000000001',
            is_customer=True, is_supplier=False, status='customer',
            custom_values={'source_uuid': 'uuid-001'},
        )
        c_uuid_to_inactive = Contact.objects.create(
            serial_num=90002, name='عيادة الاختبار 2', code='T-02', mobile='01000000002',
            is_customer=True, is_supplier=False, status='customer',
            custom_values={'source_uuid': 'uuid-002'},
        )
        c_fallback = Contact.objects.create(
            serial_num=90003, name='صيدلية أحمد', code='T-03', mobile='01000000003',
            is_customer=True, is_supplier=False, status='customer',
            custom_values={},
        )
        c_collision = Contact.objects.create(
            serial_num=90004, name='عميل محلي مختلف', code='T-04', mobile='01000000004',
            is_customer=True, is_supplier=False, status='customer',
            custom_values={},
        )
        c_supplier_blank = Contact.objects.create(
            serial_num=90005, name='مورد غير نشط', code='', mobile='01000000005',
            is_customer=False, is_supplier=True, status='customer',
            custom_values={'source_uuid': 'uuid-005'},
        )

        orig_updated_at = c_uuid_to_lead.updated_at

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.append([
            'المعرف', 'الاسم', 'مسلسل', 'الكود', 'حالة العميل - الكود', 'حالة العميل - الاسم',
            'المنطقة - الكود', 'المنطقة - الاسم', 'المنطقة - المنطقة الرئيسية - الكود', 'المنطقة - المنطقة الرئيسية - الاسم',
            'المنطقة - المجموعة', 'العنوان الرئيسي - الاسم', 'العنوان الرئيسي - العنوان',
            'العنوان الرئيسي - الموقع - الإحداثيات', 'الموبايل', 'تصنيف العميل', 'التخصص', 'نوع الاكونت',
        ])
        ws.append(['uuid-001', 'اسم مختلف تماما', 90001, 'T-01', 'Customers:status:lead', 'Lead', '', '', '', '', '', '', '', '', '', '', '', 'Pharmacy'])
        ws.append(['uuid-002', 'عيادة الاختبار 2', 90002, 'T-02', 'Customers:status:inactive', 'Inactive', '', '', '', '', '', '', '', '', '', '', '', 'Clinic'])
        ws.append(['uuid-003', 'صيدليه احمد', 90003, 'T-03', 'Customers:status:lead', 'Lead', '', '', '', '', '', '', '', '', '', '', '', 'Pharmacy'])
        ws.append(['uuid-004', 'اسم إكسل متصادم', 90004, 'X-99', 'Customers:status:lead', 'Lead', '', '', '', '', '', '', '', '', '', '', '', 'Clinic'])
        ws.append(['uuid-005', 'مورد غير نشط', 90005, '', '', '', '', '', '', '', '', '', '', '', '', '', '', ''])
        ws.append(['uuid-new-999', 'عميل جديد مضاف', 99999, 'N-999', 'Customers:status:lead', 'Lead', 'Senro', 'سنرو', '15', 'محافظة الفيوم', 'Fayoum', 'سنرو', 'بجوار الوحدة', '29.360775,30.752617', '201012345678', 'B', 'Pediatrics', 'Clinic'])
        ws.append(['uuid-new-blank', 'عميل جديد بدون حالة', 99998, '', '', '', '', '', '15', 'محافظة الفيوم', '', '', '', '', '', '', '', 'Pharmacy'])

        tmp_fd, tmp_path = tempfile.mkstemp(suffix='.xlsx')
        os.close(tmp_fd)
        try:
            wb.save(tmp_path)
            wb.close()

            # 1. Dry run leaves DB unchanged
            out_dry = StringIO()
            call_command('sync_contact_statuses', file=tmp_path, add_missing=True, dry_run=True, stdout=out_dry)
            c_uuid_to_lead.refresh_from_db()
            self.assertEqual(c_uuid_to_lead.status, 'customer')
            self.assertEqual(Contact.objects.count(), 5)
            self.assertIn('[DRY-RUN]', out_dry.getvalue())

            # 2. Live run without --add-missing updates status only (including blank -> inactive), creates 0 rows
            call_command('sync_contact_statuses', file=tmp_path, stdout=StringIO())
            for obj in (c_uuid_to_lead, c_uuid_to_inactive, c_fallback, c_collision, c_supplier_blank):
                obj.refresh_from_db()

            self.assertEqual(c_uuid_to_lead.status, 'lead')
            self.assertEqual(c_uuid_to_inactive.status, 'inactive')
            self.assertEqual(c_fallback.status, 'lead')
            self.assertEqual(c_collision.status, 'customer')
            self.assertEqual(c_supplier_blank.status, 'inactive')
            self.assertEqual(Contact.objects.count(), 5)
            self.assertEqual(c_uuid_to_lead.updated_at, orig_updated_at)

            # 3. Live run with --add-missing adds the 2 non-colliding new rows (skips serial 90004 collision)
            call_command('sync_contact_statuses', file=tmp_path, add_missing=True, stdout=StringIO())
            self.assertEqual(Contact.objects.count(), 7)
            added_lead = Contact.objects.get(serial_num=99999)
            added_blank = Contact.objects.get(serial_num=99998)
            self.assertEqual(added_lead.status, 'lead')
            self.assertEqual(added_blank.status, 'inactive')
            self.assertEqual(added_lead.mobile, '01012345678')
            self.assertEqual(added_lead.brick.name, 'سنرو')
            self.assertEqual(added_lead.brick.parent, gov)
            self.assertTrue(added_lead.addresses.filter(is_main=True, street_address='بجوار الوحدة').exists())
            self.assertTrue(added_lead.communication_methods.filter(method_type='mobile', value='01012345678').exists())
            self.assertTrue(CustomerAccount.objects.filter(customer=added_lead).exists())
            self.assertTrue(CustomerAccount.objects.filter(customer=added_blank).exists())

            # 4. Second run with --add-missing is completely idempotent
            out_idem = StringIO()
            call_command('sync_contact_statuses', file=tmp_path, add_missing=True, stdout=out_idem)
            self.assertIn('created: 0', out_idem.getvalue())
            self.assertIn('updated: 0', out_idem.getvalue())
            self.assertEqual(Contact.objects.count(), 7)
        finally:
            if os.path.exists(tmp_path):
                os.remove(tmp_path)







class PerAddressGPSTests(TestCase):
    """Tests for independent per-address GPS coordinates, PK preservation, scope, and detail UI."""

    def setUp(self):
        from accounts.models import Role, RoleModuleScope, User
        from django.contrib.auth.models import Permission
        from inventory.models import Warehouse
        self.super_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True}
        )
        self.admin = User.objects.create_user(
            username='gps_admin', password='pass', is_superuser=True, is_staff=True, role=self.super_role,
        )
        self.gov1 = Area.objects.create(name='محافظة القاهرة', code='01')
        self.brick1 = Area.objects.create(name='مدينة نصر', code='0101', parent=self.gov1)
        self.gov2 = Area.objects.create(name='محافظة الجيزة', code='03')
        self.brick2 = Area.objects.create(name='الدقي', code='0301', parent=self.gov2)

        self.rep_role, _ = Role.objects.get_or_create(
            name='medical_rep', defaults={'display_name': 'Medical Rep'}
        )
        perms = Permission.objects.filter(
            codename__in=['contacts:contacts/view', 'contacts:contacts/create', 'contacts:contacts/edit']
        )
        self.rep_role.permissions.add(*perms)
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='contacts',
            defaults={'view_scope': 'BRICK', 'manage_scope': 'BRICK'},
        )
        self.rep = User.objects.create_user(username='gps_rep', password='pass', role=self.rep_role)
        self.rep.assigned_areas.add(self.brick1)
        self.wh = Warehouse.objects.create(name='WH-GPS', code='WH-GPS', is_active=True)

    def test_create_contact_with_three_addresses_and_distinct_gps(self):
        self.client.force_login(self.admin)
        resp = self.client.post(reverse('contact_create'), {
            'name': 'مستشفى الفروع الثلاثة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'status': 'customer',
            'customer_category': 'HL',
            'specialty': 'N/A',
            'account_type': 'Hospital',
            'address_title[]': ['الفرع الرئيسي', 'فرع الدقي', 'مخزن بدون موقع'],
            'address_area[]': [str(self.gov1.id), str(self.gov2.id), str(self.gov1.id)],
            'address_sub_area[]': [str(self.brick1.id), str(self.brick2.id), str(self.brick1.id)],
            'address_street[]': ['شارع عباس العقاد', 'شارع التحرير', 'شارع الطيران'],
            'address_lat[]': ['30.0561000', '30.0385000', ''],
            'address_lng[]': ['31.3301000', '31.2119000', ''],
            'address_is_main_flag[]': ['1', '0', '0'],
        })
        self.assertEqual(resp.status_code, 302)
        c = Contact.objects.get(name='مستشفى الفروع الثلاثة')
        addrs = list(c.addresses.order_by('id'))
        self.assertEqual(len(addrs), 3)
        self.assertTrue(addrs[0].is_main)
        self.assertEqual(addrs[0].latitude, Decimal('30.0561000'))
        self.assertEqual(addrs[0].longitude, Decimal('31.3301000'))
        self.assertFalse(addrs[1].is_main)
        self.assertEqual(addrs[1].latitude, Decimal('30.0385000'))
        self.assertEqual(addrs[1].longitude, Decimal('31.2119000'))
        self.assertIsNone(addrs[2].latitude)
        self.assertIsNone(addrs[2].longitude)

    def test_edit_preserves_address_pks_and_visit_and_order_bindings(self):
        from activities.models import Visit
        from sales.models import SalesOrder
        from accounts.models import SecurityAuditLog
        from django.utils import timezone

        c = Contact.objects.create(
            serial_num=88001, name='صيدلية الاختبار', is_customer=True,
            status='customer', area=self.gov1, brick=self.brick1,
        )
        a1 = ContactAddress.objects.create(
            contact=c, title='الفرع 1', area=self.gov1, brick=self.brick1,
            street_address='شارع 1', latitude=Decimal('30.0500000'), longitude=Decimal('31.3300000'), is_main=True,
        )
        a2 = ContactAddress.objects.create(
            contact=c, title='الفرع 2', area=self.gov2, brick=self.brick2,
            street_address='شارع 2', latitude=Decimal('30.0300000'), longitude=Decimal('31.2100000'), is_main=False,
        )
        visit = Visit.objects.create(
            serial_num=881, contact=c, contact_address=a2, owner=self.admin,
            date=timezone.localdate(), status='planned',
        )
        order = SalesOrder.objects.create(
            serial_num=881, order_number='#881', customer=c, delivery_address=a1,
            source_warehouse=self.wh, status='pending', subtotal=Decimal('100.00'), grand_total=Decimal('100.00'),
        )

        self.client.force_login(self.admin)
        resp = self.client.post(reverse('contact_edit', args=[c.id]), {
            'name': 'صيدلية الاختبار المحدثة',
            'contact_type': 'organization',
            'relations': ['عميل'],
            'status': 'customer',
            'address_id[]': [str(a1.id), str(a2.id), ''],
            'address_title[]': ['الفرع 1 محدث', 'الفرع 2 محدث', 'الفرع 3 جديد'],
            'address_area[]': [str(self.gov1.id), str(self.gov2.id), str(self.gov1.id)],
            'address_sub_area[]': [str(self.brick1.id), str(self.brick2.id), str(self.brick1.id)],
            'address_street[]': ['شارع 1', 'شارع 2', 'شارع 3'],
            'address_lat[]': ['30.0511111', '30.0322222', '30.0999999'],
            'address_lng[]': ['31.3311111', '31.2122222', '31.3999999'],
            'address_is_main_flag[]': ['1', '0', '0'],
        })
        self.assertEqual(resp.status_code, 302)

        # Primary keys preserved -> Visit.contact_address & SalesOrder.delivery_address NOT unlinked!
        visit.refresh_from_db()
        order.refresh_from_db()
        self.assertEqual(visit.contact_address_id, a2.id)
        self.assertEqual(order.delivery_address_id, a1.id)

        a1.refresh_from_db()
        a2.refresh_from_db()
        self.assertEqual(a1.latitude, Decimal('30.0511111'))
        self.assertEqual(a2.latitude, Decimal('30.0322222'))
        self.assertEqual(c.addresses.count(), 3)
        a3 = c.addresses.exclude(id__in=[a1.id, a2.id]).get()
        self.assertEqual(a3.latitude, Decimal('30.0999999'))
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='CONTACT_ADDRESSES_UPDATED', record_id=c.id).exists())

    def test_edit_rejects_invalid_coords_and_foreign_address_id_idor(self):
        c1 = Contact.objects.create(serial_num=88002, name='عميل 1', is_customer=True, area=self.gov1, brick=self.brick1)
        a1 = ContactAddress.objects.create(contact=c1, title='ع1', area=self.gov1, brick=self.brick1, is_main=True)
        c2 = Contact.objects.create(serial_num=88003, name='عميل 2', is_customer=True, area=self.gov1, brick=self.brick1)
        foreign_addr = ContactAddress.objects.create(contact=c2, title='غريب', area=self.gov1, brick=self.brick1, is_main=True)

        self.client.force_login(self.admin)
        # Out-of-range latitude rejected (renders edit form 200 without overwriting)
        resp_bad = self.client.post(reverse('contact_edit', args=[c1.id]), {
            'name': 'عميل 1', 'contact_type': 'organization', 'relations': ['عميل'], 'status': 'customer',
            'address_id[]': [str(a1.id)], 'address_title[]': ['ع1'],
            'address_area[]': [str(self.gov1.id)], 'address_sub_area[]': [str(self.brick1.id)],
            'address_street[]': [''], 'address_lat[]': ['99.5'], 'address_lng[]': ['31.2'],
            'address_is_main_flag[]': ['1'],
        })
        self.assertEqual(resp_bad.status_code, 200)
        a1.refresh_from_db()
        self.assertIsNone(a1.latitude)

        # Foreign address_id (IDOR) rejected
        resp_idor = self.client.post(reverse('contact_edit', args=[c1.id]), {
            'name': 'عميل 1', 'contact_type': 'organization', 'relations': ['عميل'], 'status': 'customer',
            'address_id[]': [str(foreign_addr.id)], 'address_title[]': ['تخريب'],
            'address_area[]': [str(self.gov1.id)], 'address_sub_area[]': [str(self.brick1.id)],
            'address_street[]': [''], 'address_lat[]': ['30.0'], 'address_lng[]': ['31.0'],
            'address_is_main_flag[]': ['1'],
        })
        self.assertEqual(resp_idor.status_code, 200)
        foreign_addr.refresh_from_db()
        self.assertEqual(foreign_addr.title, 'غريب')

    def test_edit_rejects_out_of_scope_brick_for_rep(self):
        c = Contact.objects.create(
            serial_num=88004, name='عميل نطاق', is_customer=True,
            area=self.gov1, brick=self.brick1, created_by=self.rep,
        )
        a1 = ContactAddress.objects.create(contact=c, title='ع1', area=self.gov1, brick=self.brick1, is_main=True)
        self.client.force_login(self.rep)
        resp = self.client.post(reverse('contact_edit', args=[c.id]), {
            'name': 'عميل نطاق', 'contact_type': 'organization', 'relations': ['عميل'], 'status': 'customer',
            'address_id[]': [str(a1.id)], 'address_title[]': ['ع1'],
            'address_area[]': [str(self.gov2.id)], 'address_sub_area[]': [str(self.brick2.id)],
            'address_street[]': [''], 'address_lat[]': [''], 'address_lng[]': [''],
            'address_is_main_flag[]': ['1'],
        })
        self.assertIn(resp.status_code, (200, 403))
        a1.refresh_from_db()
        self.assertEqual(a1.brick_id, self.brick1.id)

    def test_contact_detail_renders_per_address_gps_links_and_empty_state(self):
        c = Contact.objects.create(serial_num=88005, name='عميل عرض الخرائط', is_customer=True, area=self.gov1, brick=self.brick1)
        ContactAddress.objects.create(
            contact=c, title='الفرع الرئيسي', area=self.gov1, brick=self.brick1,
            latitude=Decimal('30.0561000'), longitude=Decimal('31.3301000'), is_main=True,
        )
        ContactAddress.objects.create(
            contact=c, title='فرع ثاني', area=self.gov2, brick=self.brick2,
            latitude=Decimal('30.0385000'), longitude=Decimal('31.2119000'), is_main=False,
        )
        ContactAddress.objects.create(
            contact=c, title='فرع بلا GPS', area=self.gov1, brick=self.brick1, is_main=False,
        )

        self.client.force_login(self.admin)
        resp = self.client.get(reverse('contact_detail', args=[c.id]))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        self.assertIn('https://maps.google.com/?q=30.0561000,31.3301000', html)
        self.assertIn('https://maps.google.com/?q=30.0385000,31.2119000', html)
        self.assertIn('لا يوجد موقع GPS مسجل', html)
        self.assertIn('رئيسي', html)

    def test_delete_main_address_is_blocked_and_preserves_main_flag(self):
        c = Contact.objects.create(serial_num=88006, name='عميل حذف رئيسي', is_customer=True, area=self.gov1, brick=self.brick1)
        a1 = ContactAddress.objects.create(contact=c, title='رئيسي قديم', area=self.gov1, brick=self.brick1, is_main=True)
        a2 = ContactAddress.objects.create(contact=c, title='فرع بديل', area=self.gov2, brick=self.brick2, is_main=False)

        self.client.force_login(self.admin)
        resp = self.client.post(reverse('contact_delete_address', args=[c.id, a1.id]))
        self.assertEqual(resp.status_code, 302)
        # Main address must NEVER be deleted or silently replaced
        self.assertTrue(ContactAddress.objects.filter(id=a1.id, is_main=True).exists())
        a2.refresh_from_db()
        self.assertFalse(a2.is_main)


class DuplicateContactAddressMergeTests(TestCase):
    """Tests for shared `merge_missing_addresses` covering normalization, GPS enrichment, FK preservation, and #6489."""

    def setUp(self):
        from contacts.services import merge_missing_addresses
        self.merge_fn = merge_missing_addresses
        self.gov1 = Area.objects.create(name='محافظة القاهرة', code='01')
        self.brick1 = Area.objects.create(name='مدينة نصر', code='0101', parent=self.gov1)
        self.gov2 = Area.objects.create(name='محافظة الجيزة', code='03')
        self.brick2 = Area.objects.create(name='الدقي', code='0301', parent=self.gov2)

    def test_identical_whitespace_and_arabic_normalized_addresses_not_duplicated(self):
        c = Contact.objects.create(serial_num=91001, name='صيدلية الأمل', is_customer=True, area=self.gov1, brick=self.brick1)
        a1 = ContactAddress.objects.create(
            contact=c, title='الفرع الرئيسي', area=self.gov1, brick=self.brick1,
            street_address='شارع أحمد فخري', is_main=True,
        )
        res = self.merge_fn(c, [
            {'title': 'العنوان الرئيسي', 'area': self.gov1, 'brick': self.brick1, 'street_address': '  شارع   احمد  فخرى  '},
        ])
        self.assertEqual(res['added_ids'], [])
        self.assertEqual(res['enriched_ids'], [])
        self.assertEqual(c.addresses.count(), 1)
        self.assertEqual(c.addresses.first().id, a1.id)

    def test_missing_address_added_while_preserving_existing_id_and_main(self):
        c = Contact.objects.create(serial_num=91002, name='صيدلية النور', is_customer=True, area=self.gov1, brick=self.brick1)
        a1 = ContactAddress.objects.create(
            contact=c, title='الفرع الأول', area=self.gov1, brick=self.brick1,
            street_address='شارع عباس العقاد', is_main=True,
        )
        res = self.merge_fn(c, [
            {'title': 'الفرع الأول', 'area': self.gov1, 'brick': self.brick1, 'street_address': 'شارع عباس العقاد'},
            {'title': 'فرع الدقي', 'area': self.gov2, 'brick': self.brick2, 'street_address': 'شارع التحرير', 'latitude': '30.0385', 'longitude': '31.2119'},
        ])
        self.assertEqual(len(res['added_ids']), 1)
        self.assertEqual(c.addresses.count(), 2)
        a1.refresh_from_db()
        self.assertTrue(a1.is_main)
        added = ContactAddress.objects.get(id=res['added_ids'][0])
        self.assertFalse(added.is_main)
        self.assertEqual(added.latitude, Decimal('30.0385000'))

    def test_same_street_in_different_areas_not_merged(self):
        c = Contact.objects.create(serial_num=91003, name='شركة الفروع', is_customer=True, area=self.gov1, brick=self.brick1)
        ContactAddress.objects.create(
            contact=c, title='فرع', area=self.gov1, brick=self.brick1,
            street_address='شارع النيل', is_main=True,
        )
        res = self.merge_fn(c, [
            {'title': 'فرع', 'area': self.gov2, 'brick': self.brick2, 'street_address': 'شارع النيل'},
        ])
        self.assertEqual(len(res['added_ids']), 1)
        self.assertEqual(c.addresses.count(), 2)

    def test_gps_enrichment_preserves_pk_and_never_overwrites_valid_gps(self):
        from activities.models import Visit
        from sales.models import SalesOrder
        from purchases.models import PurchaseOrder
        from inventory.models import Warehouse
        from accounts.models import User, SecurityAuditLog
        from django.utils import timezone

        u = User.objects.create_user(username='merge_u', password='p')
        wh = Warehouse.objects.create(name='WH-MRG', code='WH-MRG', is_active=True)
        c = Contact.objects.create(serial_num=91004, name='عميل ومورد', is_customer=True, is_supplier=True, area=self.gov1, brick=self.brick1)
        a_no_gps = ContactAddress.objects.create(
            contact=c, title='الفرع الرئيسي', area=self.gov1, brick=self.brick1,
            street_address='شارع 10', is_main=True,
        )
        a_has_gps = ContactAddress.objects.create(
            contact=c, title='المخزن', area=self.gov2, brick=self.brick2,
            street_address='شارع 20', latitude=Decimal('30.0300000'), longitude=Decimal('31.2100000'), is_main=False,
        )
        v = Visit.objects.create(serial_num=9101, contact=c, contact_address=a_no_gps, owner=u, date=timezone.localdate(), status='planned')
        so = SalesOrder.objects.create(serial_num=9101, order_number='#9101', customer=c, delivery_address=a_no_gps, source_warehouse=wh, status='pending')
        po = PurchaseOrder.objects.create(serial_num=9101, order_number='PO-9101', supplier=c, delivery_address=a_has_gps, target_warehouse=wh, status='pending')

        res = self.merge_fn(c, [
            {'title': 'الفرع الرئيسي', 'area': self.gov1, 'brick': self.brick1, 'street_address': 'شارع 10', 'latitude': '30.0555000', 'longitude': '31.3333000'},
            {'title': 'المخزن', 'area': self.gov2, 'brick': self.brick2, 'street_address': 'شارع 20', 'latitude': '29.9999000', 'longitude': '30.9999000'},
            {'title': '', 'area': self.gov1, 'brick': self.brick1, 'street_address': '', 'latitude': '999.0', 'longitude': '31.0'},  # invalid GPS ignored
        ], actor=u)

        self.assertEqual(res['enriched_ids'], [a_no_gps.id])
        a_no_gps.refresh_from_db()
        a_has_gps.refresh_from_db()
        self.assertEqual(a_no_gps.latitude, Decimal('30.0555000'))
        self.assertEqual(a_has_gps.latitude, Decimal('30.0300000'))  # existing GPS preserved!

        # FK bindings intact
        v.refresh_from_db()
        so.refresh_from_db()
        po.refresh_from_db()
        self.assertEqual(v.contact_address_id, a_no_gps.id)
        self.assertEqual(so.delivery_address_id, a_no_gps.id)
        self.assertEqual(po.delivery_address_id, a_has_gps.id)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='CONTACT_ADDRESSES_MERGED', record_id=c.id).exists())

        # Repeated merge produces 0 changes and 0 extra audit logs
        audit_before = SecurityAuditLog.objects.count()
        res_again = self.merge_fn(c, [
            {'title': 'الفرع الرئيسي', 'area': self.gov1, 'brick': self.brick1, 'street_address': 'شارع 10', 'latitude': '30.0555000', 'longitude': '31.3333000'},
        ], actor=u)
        self.assertEqual(res_again['added_ids'], [])
        self.assertEqual(res_again['enriched_ids'], [])
        self.assertEqual(SecurityAuditLog.objects.count(), audit_before)

    def test_contact_6489_completely_frozen_during_address_merge(self):
        c6489 = Contact.objects.create(serial_num=6489, name='شيماء البقشيشى', code='W0749', is_customer=True, area=self.gov1, brick=self.brick1)
        a = ContactAddress.objects.create(contact=c6489, title='أصلي', area=self.gov1, brick=self.brick1, is_main=True)
        res = self.merge_fn(c6489, [
            {'title': 'أصلي', 'area': self.gov1, 'brick': self.brick1, 'latitude': '30.05', 'longitude': '31.33'},
            {'title': 'فرع جديد', 'area': self.gov2, 'brick': self.brick2, 'street_address': 'شارع جديد'},
        ])
        self.assertTrue(res['protected_skipped'])
        self.assertEqual(res['added_ids'], [])
        self.assertEqual(res['enriched_ids'], [])
        self.assertEqual(c6489.addresses.count(), 1)
        a.refresh_from_db()
        self.assertIsNone(a.latitude)

    def test_rollback_on_failure(self):
        from unittest.mock import patch
        c = Contact.objects.create(serial_num=91005, name='عميل رولباك', is_customer=True, area=self.gov1, brick=self.brick1)
        with patch('accounts.services.AuditLogService.log', side_effect=RuntimeError('audit fail')):
            with self.assertRaises(RuntimeError):
                self.merge_fn(c, [{'title': 'فرع', 'area': self.gov1, 'brick': self.brick1, 'street_address': 'شارع'}])
        self.assertEqual(c.addresses.count(), 0)
