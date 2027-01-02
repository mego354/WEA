import io
from datetime import date
from decimal import Decimal

import openpyxl
import fitz
from django.test import TestCase
from django.urls import reverse

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog, User
from activities.models import (
    Agreement,
    AgreementFieldSetting,
    AgreementPositionOption,
    AgreementProductItem,
    AgreementType,
)
from catalog.models import Product, ProductCategory
from contacts.detail_service import get_contact_agreements_page
from contacts.models import Contact
from contacts.timeline_service import build_contact_timeline
from master_data.models import Area, CompanyProfile, LocationSettings
from master_data.services import SettingsService


def _extract_pdf_text(pdf_bytes: bytes) -> tuple[str, int]:
    with fitz.open(stream=pdf_bytes, filetype="pdf") as doc:
        text = "\n".join(page.get_text("text") for page in doc)
        return text, len(doc)


class AgreementsV2SettingsAndPdfTests(TestCase):
    """
    Comprehensive tests covering:
    - AgreementPositionOption defaults & CRUD/deactivation/ProtectedError (`/settings/agreements/`)
    - AgreementFieldSetting defaults (all 4 functional fields enabled+required, core non-disableable,
      description reused as `المدة والتفاصيل`), disabling & historical value preservation
    - Multi-client `related_contacts` + legacy `customer` synchronization + Q6 privacy safeguard
    - Multi-product `AgreementProductItem` with positive whole-number validation, duplicate rejection,
      and historical product snapshots
    - Reusable `GET /catalog/api/search/` endpoint
    - Agreement PDF (`/activities/agreements/<pk>/pdf/`), permissions, DataScope, long Arabic page breaks
    - Contact detail, contact timeline, list filters, and Excel export parity
    """

    def setUp(self):
        CompanyProfile.objects.get_or_create(pk=1, defaults={'company_name': 'WEA Test Pharma'})
        loc = LocationSettings.get_settings()
        loc.require_manager_approval_for_agreements = True
        loc.save()

        self.cairo = Area.objects.create(name='القاهرة', code='CAI-AG2', parent=None)
        self.nasr = Area.objects.create(name='مدينة نصر', code='NSR-AG2', parent=self.cairo)
        self.giza = Area.objects.create(name='الجيزة', code='GIZ-AG2', parent=None)
        self.dokki = Area.objects.create(name='الدقي', code='DOK-AG2', parent=self.giza)

        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'display_name': 'Super Admin', 'is_super': True})
        self.mgr_role, _ = Role.objects.get_or_create(name='ag2_cairo_mgr', defaults={'display_name': 'Cairo Mgr', 'is_super': False})
        self.rep_role, _ = Role.objects.get_or_create(name='ag2_rep', defaults={'display_name': 'Rep AG2', 'is_super': False})
        self.nopdf_role, _ = Role.objects.get_or_create(name='ag2_nopdf', defaults={'display_name': 'No PDF Role', 'is_super': False})

        mgr_perms = Permission.objects.filter(codename__in=[
            'module:activities', 'module:contacts',
            'activities:agreements/list', 'activities:agreements/view',
            'activities:agreements/create', 'activities:agreements/edit',
            'activities:agreements/delete', 'activities:agreements/approve',
            'activities:agreements/export', 'activities:agreements/pdf',
            'contacts:contacts/list', 'contacts:contacts/view',
        ])
        self.mgr_role.permissions.set(mgr_perms)
        for mod in ('activities', 'contacts'):
            RoleModuleScope.objects.update_or_create(
                role=self.mgr_role, module=mod, defaults={'view_scope': 'area', 'manage_scope': 'area'}
            )

        rep_perms = Permission.objects.filter(codename__in=[
            'module:activities',
            'activities:agreements/list', 'activities:agreements/view',
            'activities:agreements/create', 'activities:agreements/edit',
            'activities:agreements/pdf',
        ])
        self.rep_role.permissions.set(rep_perms)
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='activities', defaults={'view_scope': 'own', 'manage_scope': 'own'}
        )
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'own'}
        )

        nopdf_perms = Permission.objects.filter(codename__in=[
            'module:activities', 'activities:agreements/list', 'activities:agreements/view',
        ])
        self.nopdf_role.permissions.set(nopdf_perms)
        RoleModuleScope.objects.update_or_create(
            role=self.nopdf_role, module='activities', defaults={'view_scope': 'all', 'manage_scope': 'own'}
        )

        self.superadmin = User.objects.create_superuser(
            username='ag2_super', email='ag2_super@wea.com', password='TestPassword123!', role=self.super_role
        )
        self.cairo_mgr = User.objects.create_user(
            username='ag2_cairo_mgr', email='ag2_cmgr@wea.com', password='TestPassword123!', role=self.mgr_role
        )
        self.cairo_mgr.assigned_areas.add(self.cairo)

        self.rep_nasr = User.objects.create_user(
            username='ag2_rep_nasr', email='ag2_rep@wea.com', password='TestPassword123!', role=self.rep_role
        )
        self.rep_nasr.assigned_areas.add(self.nasr)

        self.nopdf_user = User.objects.create_user(
            username='ag2_nopdf', email='ag2_nopdf@wea.com', password='TestPassword123!', role=self.nopdf_role
        )

        self.c_nasr_1 = Contact.objects.create(
            name='صيدلية النصر الأولى', code='C-NSR-1', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, mobile='01011111111', account_type='صيدلية'
        )
        self.c_nasr_2 = Contact.objects.create(
            name='صيدلية النصر الثانية', code='C-NSR-2', is_customer=True, status='customer',
            area=self.cairo, brick=self.nasr, mobile='01022222222', account_type='صيدلية'
        )
        self.c_giza = Contact.objects.create(
            name='مستشفى النيل التخصصي', code='C-GIZ-1', is_customer=True, status='customer',
            area=self.giza, brick=self.dokki, mobile='01099999999', account_type='مستشفى'
        )

        self.cat = ProductCategory.objects.create(name='أدوية عامة', code='CAT-AG2')
        self.prod_1 = Product.objects.create(
            name='بانادول إكسترا', sku_code='SKU-PAN-1', category=self.cat,
            unit='علبة', retail_price=Decimal('45.00'), default_purchase_cost=Decimal('22.50'), is_active=True
        )
        self.prod_2 = Product.objects.create(
            name='أوجمنتين 1 جم', sku_code='SKU-AUG-2', category=self.cat,
            unit='شريط', retail_price=Decimal('120.00'), default_purchase_cost=Decimal('77.00'), is_active=True
        )
        self.prod_inactive = Product.objects.create(
            name='صنف موقوف', sku_code='SKU-OFF-3', category=self.cat,
            unit='علبة', retail_price=Decimal('10.00'), is_active=False
        )

        self.agr_type = AgreementType.objects.create(name='رعاية علمية')
        self.pos_advance = AgreementPositionOption.objects.get(code='in_advance')
        self.pos_50 = AgreementPositionOption.objects.get(code='after_50_roi')
        self.pos_100 = AgreementPositionOption.objects.get(code='after_100_roi')

    def test_seeded_position_options_and_field_settings_defaults(self):
        names = list(AgreementPositionOption.objects.order_by('order', 'id').values_list('name', flat=True))
        self.assertEqual(names[:3], ['In advance', 'After 50% ROI', 'After 100% ROI'])

        cfg = SettingsService.get_agreement_field_config_map(force_refresh=True)
        for key in ('related_contacts', 'position', 'products', 'description'):
            self.assertTrue(cfg[key].is_enabled, f"{key} should be enabled by default")
            self.assertTrue(cfg[key].is_required, f"{key} should be required by default")
        self.assertEqual(cfg['description'].label_ar, 'المدة والتفاصيل')
        for core_key in ('title', 'type', 'date'):
            self.assertTrue(cfg[core_key].is_core)

    def test_create_and_edit_agreement_multi_client_multi_product_and_snapshots(self):
        self.client.force_login(self.rep_nasr)
        create_url = reverse('agreement_create')

        # Missing required fields rejected with 400
        bad_resp = self.client.post(create_url, {
            'title': 'اتفاقية ناقصة',
            'type': self.agr_type.pk,
            'amount': '5000.00',
            'date': '2027-01-02',
            'description': '',
        })
        self.assertEqual(bad_resp.status_code, 400)
        self.assertEqual(Agreement.objects.count(), 0)

        # Invalid quantities (0, fractional, duplicate product, inactive product) rejected
        for bad_pids, bad_qtys in [
            ([self.prod_1.pk], ['0']),
            ([self.prod_1.pk], ['2.5']),
            ([self.prod_1.pk], ['-3']),
            ([self.prod_1.pk, self.prod_1.pk], ['5', '3']),
            ([self.prod_inactive.pk], ['5']),
        ]:
            r = self.client.post(create_url, {
                'related_contacts': [self.c_nasr_1.pk],
                'title': 'اتفاقية كمية خاطئة',
                'type': self.agr_type.pk,
                'position': self.pos_advance.pk,
                'amount': '5000.00',
                'date': '2027-01-02',
                'product_id[]': bad_pids,
                'product_qty[]': bad_qtys,
                'description': 'لمدة 6 أشهر بتوريد شهري.',
            })
            self.assertEqual(r.status_code, 400, f"Expected 400 for pids={bad_pids}, qtys={bad_qtys}")
            self.assertEqual(Agreement.objects.count(), 0)

        # Out-of-scope contact ID rejected (IDOR protection)
        idor_resp = self.client.post(create_url, {
            'related_contacts': [self.c_nasr_1.pk, self.c_giza.pk],
            'title': 'محاولة ربط خارج النطاق',
            'type': self.agr_type.pk,
            'position': self.pos_advance.pk,
            'amount': '5000.00',
            'date': '2027-01-02',
            'product_id[]': [self.prod_1.pk],
            'product_qty[]': ['10'],
            'description': 'تفاصيل الاتفاقية.',
        })
        self.assertEqual(idor_resp.status_code, 400)
        self.assertEqual(Agreement.objects.count(), 0)

        # Valid creation with 2 clients & 2 products with distinct quantities
        ok_resp = self.client.post(create_url, {
            'related_contacts': [self.c_nasr_1.pk, self.c_nasr_2.pk],
            'title': 'اتفاقية توريد الربع الأول',
            'type': self.agr_type.pk,
            'position': self.pos_50.pk,
            'amount': '12000.00',
            'date': '2027-01-02',
            'product_id[]': [self.prod_1.pk, self.prod_2.pk],
            'product_qty[]': ['100', '25'],
            'description': 'مدة الاتفاقية: 3 أشهر.\nالتوريد على دفعتين شهرياً.',
        })
        self.assertEqual(ok_resp.status_code, 302)
        ag = Agreement.objects.get(title='اتفاقية توريد الربع الأول')
        self.assertEqual(ag.status, 'new')  # Rep lacks approve perm -> stays new
        self.assertEqual(ag.position, self.pos_50)
        self.assertEqual(ag.position_label_snapshot, 'After 50% ROI')
        self.assertEqual(ag.customer_id, self.c_nasr_1.pk)  # Legacy customer FK synced!
        self.assertEqual(set(ag.related_contacts.values_list('pk', flat=True)), {self.c_nasr_1.pk, self.c_nasr_2.pk})

        items = {it.product_id: it for it in ag.product_items.all()}
        self.assertEqual(items[self.prod_1.pk].quantity, Decimal('100.00'))
        self.assertEqual(items[self.prod_1.pk].product_name_snapshot, 'بانادول إكسترا')
        self.assertEqual(items[self.prod_2.pk].quantity, Decimal('25.00'))

        # Rename product in catalog -> historical snapshot on AgreementProductItem remains intact!
        self.prod_1.name = 'بانادول إكسترا مطور'
        self.prod_1.save(update_fields=['name'])
        ag_item = AgreementProductItem.objects.get(agreement=ag, product=self.prod_1)
        self.assertEqual(ag_item.display_product_name, 'بانادول إكسترا')

        # Edit agreement: change position & quantities
        edit_resp = self.client.post(reverse('agreement_edit', args=[ag.pk]), {
            'related_contacts': [self.c_nasr_2.pk],
            'title': 'اتفاقية توريد الربع الأول - محدثة',
            'type': self.agr_type.pk,
            'position': self.pos_100.pk,
            'amount': '15000.00',
            'date': '2027-01-03',
            'product_id[]': [self.prod_2.pk],
            'product_qty[]': ['40'],
            'description': 'تم تمديد المدة إلى 6 أشهر.',
        })
        self.assertEqual(edit_resp.status_code, 302)
        ag.refresh_from_db()
        self.assertEqual(ag.customer_id, self.c_nasr_2.pk)
        self.assertEqual(list(ag.related_contacts.values_list('pk', flat=True)), [self.c_nasr_2.pk])
        self.assertEqual(ag.position, self.pos_100)
        self.assertEqual(list(ag.product_items.values_list('product_id', 'quantity')), [(self.prod_2.pk, Decimal('40.00'))])

    def test_settings_configurable_fields_preserve_historical_values_and_protect_positions(self):
        # Create an agreement with all fields populated first
        ag = Agreement.objects.create(
            title='اتفاقية تاريخية محفوظة',
            type=self.agr_type,
            position=self.pos_advance,
            position_label_snapshot=self.pos_advance.name,
            amount=Decimal('9000.00'),
            date=date(2027, 1, 1),
            customer=self.c_nasr_1,
            description='مدة 12 شهراً مع خصم خاص.',
            status='new',
            created_by=self.superadmin,
        )
        ag.related_contacts.add(self.c_nasr_1, self.c_nasr_2)
        AgreementProductItem.objects.create(agreement=ag, product=self.prod_1, quantity=Decimal('50.00'))

        # Unauthorized user blocked from settings mutations
        self.client.force_login(self.rep_nasr)
        self.assertEqual(self.client.post(reverse('agreement_fields_save'), {}).status_code, 403)
        self.assertEqual(self.client.post(reverse('agreement_position_create'), {'name': 'Hack'}).status_code, 403)

        # SuperAdmin manages positions: add, edit, deactivate used, block delete of used, delete unused
        self.client.force_login(self.superadmin)
        self.assertEqual(self.client.post(reverse('agreement_position_create'), {'name': 'Quarterly Rebate'}).status_code, 302)
        new_pos = AgreementPositionOption.objects.get(name='Quarterly Rebate')
        self.assertEqual(self.client.post(reverse('agreement_position_edit', args=[new_pos.pk]), {'name': 'Quarterly Bonus', 'order': '40'}).status_code, 302)
        new_pos.refresh_from_db()
        self.assertEqual(new_pos.name, 'Quarterly Bonus')

        # Deleting a USED position is blocked (ProtectedError), deactivating succeeds
        self.client.post(reverse('agreement_position_delete', args=[self.pos_advance.pk]))
        self.assertTrue(AgreementPositionOption.objects.filter(pk=self.pos_advance.pk).exists())
        self.client.post(reverse('agreement_position_toggle', args=[self.pos_advance.pk]))
        self.pos_advance.refresh_from_db()
        self.assertFalse(self.pos_advance.is_active)

        # Deleting an UNUSED position succeeds
        self.client.post(reverse('agreement_position_delete', args=[new_pos.pk]))
        self.assertFalse(AgreementPositionOption.objects.filter(pk=new_pos.pk).exists())

        # Disable `position`, `products`, and `description`, customize `amount` label, AND attempt to disable core `title`
        save_payload = {
            'label_related_contacts': 'العملاء المتعاقدون',
            'enabled_related_contacts': '1',
            'required_related_contacts': '1',
            'label_title': 'عنوان العقد',
            # omit enabled_title to verify core field stays enabled+required!
            'label_type': 'نوع العقد',
            'label_position': 'موقف السداد',
            # omit enabled_position -> disabled!
            'label_amount': 'قيمة التعاقد',
            'enabled_amount': '1',
            'required_amount': '1',
            'label_date': 'تاريخ التوقيع',
            'label_products': 'الأصناف والكميات',
            # omit enabled_products -> disabled!
            'label_description': 'المدة والشروط',
            # omit enabled_description -> disabled!
        }
        res_save = self.client.post(reverse('agreement_fields_save'), save_payload)
        self.assertEqual(res_save.status_code, 302)

        cfg = SettingsService.get_agreement_field_config_map(force_refresh=True)
        self.assertTrue(cfg['title'].is_enabled)
        self.assertTrue(cfg['title'].is_required)
        self.assertEqual(cfg['title'].label_ar, 'عنوان العقد')
        self.assertFalse(cfg['position'].is_enabled)
        self.assertFalse(cfg['products'].is_enabled)
        self.assertFalse(cfg['description'].is_enabled)
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='SETTINGS_UPDATED', record_name='agreement_field_settings').exists())

        # Form GET must omit disabled fields
        res_form = self.client.get(reverse('agreement_create'))
        self.assertEqual(res_form.status_code, 200)
        self.assertNotContains(res_form, 'name="position"')
        self.assertNotContains(res_form, 'id="agreement_products_choice_wrapper"')
        self.assertNotContains(res_form, 'name="description"')

        # Edit existing agreement while those fields are disabled -> historical values MUST BE PRESERVED!
        res_edit = self.client.post(reverse('agreement_edit', args=[ag.pk]), {
            'related_contacts': [self.c_nasr_1.pk, self.c_nasr_2.pk],
            'title': 'اتفاقية تاريخية محفوظة - عنوان جديد',
            'type': self.agr_type.pk,
            'amount': '9500.00',
            'date': '2027-01-01',
        })
        self.assertEqual(res_edit.status_code, 302)
        ag.refresh_from_db()
        self.assertEqual(ag.position_id, self.pos_advance.pk)
        self.assertEqual(ag.description, 'مدة 12 شهراً مع خصم خاص.')
        self.assertEqual(ag.product_items.count(), 1)

    def test_reusable_product_search_api_and_edit_contact_search_permission(self):
        # Product search API
        self.client.force_login(self.rep_nasr)
        res = self.client.get(reverse('catalog_products_search_api'), {'q': 'بانادول'})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        ids = [r['id'] for r in data['results']]
        self.assertIn(self.prod_1.pk, ids)
        self.assertNotIn(self.prod_inactive.pk, ids)
        # Never expose purchase cost
        self.assertNotIn('default_purchase_cost', data['results'][0])

        # Edit-only user can access contact search API (fixed gap)
        edit_only_role = Role.objects.create(name='ag2_edit_only', display_name='Edit Only')
        edit_only_role.permissions.set(Permission.objects.filter(codename__in=['module:activities', 'activities:agreements/edit']))
        RoleModuleScope.objects.update_or_create(
            role=edit_only_role, module='contacts', defaults={'view_scope': 'brick', 'manage_scope': 'own'}
        )
        edit_user = User.objects.create_user(
            username='ag2_edit_u', email='ag2_edit_u@wea.com', password='TestPassword123!', role=edit_only_role
        )
        edit_user.assigned_areas.add(self.nasr)
        self.client.force_login(edit_user)
        c_res = self.client.get(reverse('customers_search_api'), {'q': 'النصر'})
        self.assertEqual(c_res.status_code, 200)
        c_ids = [r['id'] for r in c_res.json()['results']]
        self.assertIn(self.c_nasr_1.pk, c_ids)
        self.assertNotIn(self.c_giza.pk, c_ids)

    def test_multi_client_datascope_privacy_contact_detail_timeline_export_and_pdf(self):
        # SuperAdmin creates cross-area multi-client agreement (Cairo + Giza) with long multiline Arabic text
        long_details = "\n".join(
            f"البند رقم {i}: تلتزم الشركة بتوريد الأصناف المتفق عليها وفق خطة العمل الشهرية خلال فترة التعاقد."
            for i in range(1, 55)
        )
        ag = Agreement.objects.create(
            title='اتفاقية متعددة المحافظات',
            type=self.agr_type,
            position=self.pos_50,
            position_label_snapshot=self.pos_50.name,
            amount=Decimal('25000.00'),
            date=date(2027, 1, 2),
            customer=self.c_nasr_1,
            description=long_details,
            status='done',
            created_by=self.superadmin,
            approved_by=self.superadmin,
        )
        ag.related_contacts.set([self.c_nasr_1, self.c_giza])
        AgreementProductItem.objects.create(agreement=ag, product=self.prod_1, quantity=Decimal('60.00'))
        AgreementProductItem.objects.create(agreement=ag, product=self.prod_2, quantity=Decimal('15.00'))

        # 1. Appears in BOTH contacts' detail & timeline with zero duplicates
        perms_all = {'can_view_agreements_list': True}
        page_c1 = get_contact_agreements_page(self.superadmin, self.c_nasr_1, perms_all)
        page_c2 = get_contact_agreements_page(self.superadmin, self.c_giza, perms_all)
        self.assertEqual([x.pk for x in page_c1.object_list], [ag.pk])
        self.assertEqual([x.pk for x in page_c2.object_list], [ag.pk])

        tl_c2 = build_contact_timeline(self.superadmin, self.c_giza, activity_type='agreement')
        self.assertEqual(len([e for e in tl_c2['events'] if e['id'] == ag.pk]), 1)

        # 2. Cairo Manager sees the agreement on list (no duplicate rows) & detail WITH Q6 privacy safeguard
        self.client.force_login(self.cairo_mgr)
        res_list = self.client.get(reverse('agreements_list'), {'position': self.pos_50.pk, 'product': self.prod_2.pk})
        self.assertEqual(res_list.status_code, 200)
        self.assertEqual(len(res_list.context['agreements']), 1)

        res_det = self.client.get(reverse('agreement_detail', args=[ag.pk]))
        self.assertEqual(res_det.status_code, 200)
        # Both party names appear as official contracted clients
        self.assertContains(res_det, 'صيدلية النصر الأولى')
        self.assertContains(res_det, 'مستشفى النيل التخصصي')
        # In-scope Cairo phone visible; out-of-scope Giza phone, area & brick REDACTED (Decision Q6 privacy)
        self.assertContains(res_det, '01011111111')
        self.assertNotContains(res_det, '01099999999')
        self.assertNotContains(res_det, 'الدقي')
        self.assertNotContains(res_det, 'الجيزة')

        # 3. Agreement PDF for Cairo Manager: valid multi-page PDF, Arabic font, Q6 privacy, audit log
        pdf_url = reverse('agreement_pdf', args=[ag.pk])
        res_pdf = self.client.get(pdf_url)
        self.assertEqual(res_pdf.status_code, 200)
        self.assertEqual(res_pdf['Content-Type'], 'application/pdf')
        self.assertIn('inline;', res_pdf['Content-Disposition'])
        self.assertTrue(res_pdf.content.startswith(b'%PDF-'))
        self.assertIn(b'/Subtype /TrueType', res_pdf.content)
        pdf_text, page_count = _extract_pdf_text(res_pdf.content)
        # Long 54-line Arabic details must cleanly wrap across multiple pages
        self.assertGreaterEqual(page_count, 2)
        self.assertIn('SKU-PAN-1', pdf_text)
        self.assertIn('SKU-AUG-2', pdf_text)
        self.assertIn('01011111111', pdf_text)
        self.assertNotIn('01099999999', pdf_text)
        self.assertTrue(
            SecurityAuditLog.objects.filter(
                action_type='PDF_GENERATED', module='activities', record_id=str(ag.pk)
            ).exists()
        )

        # Direct download header
        res_dl = self.client.get(pdf_url, {'download': '1'})
        self.assertEqual(res_dl.status_code, 200)
        self.assertIn('attachment;', res_dl['Content-Disposition'])

        # 4. Permission check: user without activities:agreements/pdf gets 403
        self.client.force_login(self.nopdf_user)
        self.assertEqual(self.client.get(pdf_url).status_code, 403)

        # 5. Cross-scope IDOR: Giza-only agreement blocked for Cairo manager
        ag_giza_only = Agreement.objects.create(
            title='اتفاقية الجيزة فقط',
            type=self.agr_type,
            amount=Decimal('3000.00'),
            date=date(2027, 1, 2),
            customer=self.c_giza,
            created_by=self.superadmin,
        )
        ag_giza_only.related_contacts.add(self.c_giza)
        self.client.force_login(self.cairo_mgr)
        self.assertEqual(self.client.get(reverse('agreement_pdf', args=[ag_giza_only.pk])).status_code, 403)

        # 6. Excel Export parity with position & product filters
        res_exp = self.client.get(reverse('agreements_export'), {'position': self.pos_50.pk, 'product': self.prod_1.pk})
        self.assertEqual(res_exp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(res_exp.content))
        ws = wb.active
        flat = ' '.join(str(cell) for row in ws.iter_rows(values_only=True) for cell in row if cell is not None)
        self.assertIn('After 50% ROI', flat)
        self.assertIn('بانادول إكسترا', flat)
        self.assertIn('صيدلية النصر الأولى', flat)

    def test_phase3_security_idor_fail_closed_privacy_snapshots_dashboard_and_legacy_records(self):
        """
        Phase 3 independent review regression suite covering:
        1. HTTP 400 form reconstruction must NEVER leak out-of-scope contact names/codes (IDOR).
        2. `?customer=<out_of_scope_id>` filter fails closed (no co-client probing).
        3. `/contacts/api/search/?is_customer=1` excludes supplier-only contacts (100% picker parity).
        4. `agreement_detail` gates contact links on `contacts:contacts/view` + in-scope.
        5. Product & position snapshots remain immutable across edits + retained inactive products editable.
        6. Finance Dashboard aggregates multi-client agreements ONCE (no M2M double-count) & redacts out-of-scope area.
        7. Notification `_extract_target_areas` includes secondary `related_contacts` areas.
        8. Model guards: `AgreementFieldSetting.save()` core lock & `AgreementProductItem.clean()` whole-number rule.
        9. Legacy pre-Phase 2 agreement (empty position/products/description) renders Detail & PDF cleanly.
        """
        from django.core.exceptions import ValidationError
        from accounting.dashboard_service import FinancialDashboardService
        from notifications.services import _extract_target_main_area_ids

        # 1. IDOR contact enumeration check on forged HTTP 400 POST
        self.client.force_login(self.rep_nasr)
        res_400 = self.client.post(reverse('agreement_create'), {
            'related_contacts': [self.c_giza.pk],
            'title': '',  # force validation failure
            'type': self.agr_type.pk,
            'position': self.pos_advance.pk,
            'amount': '1000.00',
            'date': '2027-01-02',
            'product_id[]': [self.prod_1.pk],
            'product_qty[]': ['5'],
            'description': 'اختبار',
        })
        self.assertEqual(res_400.status_code, 400)
        self.assertNotContains(res_400, self.c_giza.name, status_code=400)
        self.assertNotContains(res_400, self.c_giza.code, status_code=400)

        # 2. Picker parity: supplier-only contact excluded when ?is_customer=1
        sup_only = Contact.objects.create(
            name='مورد غير عميل نصر', code='SUP-ONLY-1', is_customer=False, is_supplier=True,
            status='customer', area=self.cairo, brick=self.nasr,
        )
        res_pick = self.client.get(reverse('customers_search_api'), {'q': 'مورد', 'is_customer': '1'})
        self.assertEqual(res_pick.status_code, 200)
        self.assertNotIn(sup_only.pk, [r['id'] for r in res_pick.json()['results']])

        # 3. Create agreement, rename & deactivate prod_1, rename position -> edit preserves snapshots!
        ok = self.client.post(reverse('agreement_create'), {
            'related_contacts': [self.c_nasr_1.pk],
            'title': 'اتفاقية لقطات تاريخية',
            'type': self.agr_type.pk,
            'position': self.pos_advance.pk,
            'amount': '8000.00',
            'date': '2027-01-02',
            'product_id[]': [self.prod_1.pk],
            'product_qty[]': ['10'],
            'description': 'تفاصيل أصلية.',
        })
        self.assertEqual(ok.status_code, 302)
        ag_snap = Agreement.objects.get(title='اتفاقية لقطات تاريخية')

        # Rep lacks `contacts:contacts/view` -> detail shows client name as plain text, NO contact_detail link!
        res_rep_det = self.client.get(reverse('agreement_detail', args=[ag_snap.pk]))
        self.assertEqual(res_rep_det.status_code, 200)
        self.assertContains(res_rep_det, self.c_nasr_1.name)
        self.assertNotContains(res_rep_det, reverse('contact_detail', args=[self.c_nasr_1.pk]))

        # Rename & deactivate prod_1, rename pos_advance
        self.prod_1.name = 'بانادول اسم جديد'
        self.prod_1.is_active = False
        self.prod_1.save(update_fields=['name', 'is_active'])
        self.pos_advance.name = 'In advance (renamed)'
        self.pos_advance.save(update_fields=['name'])

        # Edit agreement keeping retained inactive prod_1 (updated qty=15) & same position
        res_edit_snap = self.client.post(reverse('agreement_edit', args=[ag_snap.pk]), {
            'related_contacts': [self.c_nasr_1.pk],
            'title': 'اتفاقية لقطات تاريخية - معدلة',
            'type': self.agr_type.pk,
            'position': self.pos_advance.pk,
            'amount': '8500.00',
            'date': '2027-01-02',
            'product_id[]': [self.prod_1.pk],
            'product_qty[]': ['15'],
            'description': 'تفاصيل معدلة.',
        })
        self.assertEqual(res_edit_snap.status_code, 302)
        ag_snap.refresh_from_db()
        item_snap = AgreementProductItem.objects.get(agreement=ag_snap, product=self.prod_1)
        self.assertEqual(item_snap.quantity, Decimal('15.00'))
        self.assertEqual(item_snap.product_name_snapshot, 'بانادول إكسترا')
        self.assertEqual(ag_snap.position_display_label, 'In advance')

        # 4. Multi-client Cairo+Giza agreement: fail-closed ?customer= filter, Finance Dashboard non-double-count + privacy, notification areas
        ag_multi = Agreement.objects.create(
            title='اتفاقية متعددة للمراجعة',
            type=self.agr_type,
            position=self.pos_50,
            position_label_snapshot=self.pos_50.name,
            amount=Decimal('25000.00'),
            date=date(2027, 1, 2),
            customer=self.c_giza,  # primary is out-of-scope Giza!
            description='تفاصيل متعددة.',
            status='done',
            created_by=self.superadmin,
            approved_by=self.superadmin,
        )
        ag_multi.related_contacts.set([self.c_giza, self.c_nasr_1, self.c_nasr_2])

        # Fail-closed ?customer=<giza_id> for Cairo Manager
        self.client.force_login(self.cairo_mgr)
        res_probe = self.client.get(reverse('agreements_list'), {'customer': self.c_giza.pk})
        self.assertEqual(res_probe.status_code, 200)
        self.assertEqual(len(res_probe.context['agreements']), 0)

        # Finance Dashboard: superadmin & Cairo manager (with dashboard perm) must NOT double-count 25,000 -> 50,000/75,000
        from django.test import RequestFactory
        rf = RequestFactory()
        req_super = rf.get('/finance/dashboard/', {'date_from': '2027-01-01', 'date_to': '2027-01-31', 'preset': 'custom', 'source': 'agreements'})
        req_super.user = self.superadmin
        dash_super = FinancialDashboardService.get_dashboard_data(req_super)
        self.assertEqual(dash_super['kpis']['agreements_total'], Decimal('25000.00'))

        # Grant Cairo manager dashboard view to verify Q6 privacy redaction (primary is Giza, in-scope is Cairo!)
        dash_perm = Permission.objects.filter(codename__in=['module:accounting', 'accounting:dashboard/view'])
        self.mgr_role.permissions.add(*dash_perm)
        req_mgr = rf.get('/finance/dashboard/', {'date_from': '2027-01-01', 'date_to': '2027-01-31', 'preset': 'custom', 'source': 'agreements'})
        req_mgr.user = self.cairo_mgr
        dash_mgr = FinancialDashboardService.get_dashboard_data(req_mgr)
        self.assertEqual(dash_mgr['kpis']['agreements_total'], Decimal('25000.00'))
        ag_rows = [r for r in dash_mgr['unified_rows'] if r['source'] == 'agreements']
        self.assertEqual(len(ag_rows), 1)
        self.assertNotIn('الجيزة', ag_rows[0]['location'])
        self.assertIn('القاهرة', ag_rows[0]['location'])

        # Notification territorial main areas include both Giza AND Cairo
        area_ids = _extract_target_main_area_ids(ag_multi)
        self.assertIn(self.giza.pk, area_ids)
        self.assertIn(self.cairo.pk, area_ids)

        # 5. Model guards: AgreementFieldSetting core lock & AgreementProductItem whole-number validation
        fs_title = AgreementFieldSetting.objects.get(field_key='title')
        fs_title.is_enabled = False
        fs_title.is_required = False
        fs_title.save()
        fs_title.refresh_from_db()
        self.assertTrue(fs_title.is_enabled)
        self.assertTrue(fs_title.is_required)

        bad_item = AgreementProductItem(agreement=ag_multi, product=self.prod_2, quantity=Decimal('2.50'))
        with self.assertRaises(ValidationError):
            bad_item.clean()

        # 6. Legacy pre-Phase 2 agreement (empty position, products, description, no M2M) renders Detail & PDF cleanly
        ag_legacy = Agreement.objects.create(
            title='اتفاقية قديمة قبل التحديث',
            type=self.agr_type,
            position=None,
            position_label_snapshot='',
            amount=Decimal('1500.00'),
            date=date(2026, 6, 1),
            customer=self.c_nasr_1,
            description='',
            status='done',
            created_by=self.superadmin,
        )
        self.client.force_login(self.superadmin)
        self.assertEqual(self.client.get(reverse('agreement_detail', args=[ag_legacy.pk])).status_code, 200)
        res_leg_pdf = self.client.get(reverse('agreement_pdf', args=[ag_legacy.pk]))
        self.assertEqual(res_leg_pdf.status_code, 200)
        self.assertTrue(res_leg_pdf.content.startswith(b'%PDF-'))
