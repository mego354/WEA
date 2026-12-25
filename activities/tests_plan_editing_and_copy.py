import json
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Permission, Role, RoleModuleScope, SecurityAuditLog
from activities.models import PlannedVisitDay, PlannedVisitItem, Visit, VisitPlan, VisitPlanEditRequest, VisitTemplate
from activities.plan_service import (
    apply_plan_edits,
    cancel_plan_editing,
    copy_visit_plan,
    finish_plan_editing,
    request_plan_edit,
    review_plan_edit_request,
)
from activities.services import can_start_visit
from contacts.models import Contact
from master_data.models import Area
from notifications.models import Notification

User = get_user_model()


class PlanEditingAndCopyTests(TestCase):
    """Comprehensive tests for Requirements C (Controlled Plan Editing) & D (Plan Copy)."""

    def setUp(self):
        self.gov_cairo = Area.objects.create(code='GOV-PL-CAI', name='القاهرة خطط', area_type='governorate')
        self.brick_nasr = Area.objects.create(code='BRK-PL-NASR', name='مدينة نصر', area_type='subarea', parent=self.gov_cairo)
        self.brick_maadi = Area.objects.create(code='BRK-PL-MAADI', name='المعادي', area_type='subarea', parent=self.gov_cairo)
        self.gov_giza = Area.objects.create(code='GOV-PL-GIZ', name='الجيزة خطط', area_type='governorate')
        self.brick_dokki = Area.objects.create(code='BRK-PL-DOK', name='الدقي', area_type='subarea', parent=self.gov_giza)

        self.superadmin_role, _ = Role.objects.get_or_create(
            name='superadmin', defaults={'display_name': 'مدير النظام', 'is_super': True}
        )
        self.rep_role, _ = Role.objects.get_or_create(
            name='test_plan_rep', defaults={'display_name': 'مندوب خطط', 'is_rep': True}
        )
        self.mgr_role, _ = Role.objects.get_or_create(
            name='test_plan_mgr', defaults={'display_name': 'مدير خطط', 'is_area_manager': True}
        )

        rep_perms = list(Permission.objects.filter(codename__in=[
            'module:activities',
            'activities:visits/list',
            'activities:visits/view',
            'activities:visits/create',
            'activities:visits/edit',
            'activities:planned/list',
            'activities:planned/manage',
        ]))
        mgr_perms = list(Permission.objects.filter(codename__in=[
            'module:activities',
            'activities:visits/list',
            'activities:visits/view',
            'activities:visits/create',
            'activities:visits/edit',
            'activities:visits/approve',
            'activities:planned/list',
            'activities:planned/manage',
            'activities:planned/copy',
        ]))
        copy_perm = Permission.objects.get(codename='activities:planned/copy')

        self.superadmin_role.permissions.add(*mgr_perms, copy_perm)
        self.rep_role.permissions.set(rep_perms)
        self.mgr_role.permissions.set(mgr_perms)

        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='activities',
            defaults={'view_scope': 'own', 'manage_scope': 'own'},
        )
        RoleModuleScope.objects.update_or_create(
            role=self.mgr_role, module='activities',
            defaults={'view_scope': 'area', 'manage_scope': 'area'},
        )

        self.superadmin = User.objects.create_superuser(
            username='sa_plan@wea.com', email='sa_plan@wea.com', password='Password123!', role=self.superadmin_role
        )
        self.rep1 = User.objects.create_user(
            username='rep1_plan@wea.com', email='rep1_plan@wea.com', password='Password123!', role=self.rep_role
        )
        self.rep1.assigned_areas.add(self.brick_nasr)

        self.rep2 = User.objects.create_user(
            username='rep2_plan@wea.com', email='rep2_plan@wea.com', password='Password123!', role=self.rep_role
        )
        self.rep2.assigned_areas.add(self.brick_maadi)

        self.cairo_mgr = User.objects.create_user(
            username='mgr_cairo_plan@wea.com', email='mgr_cairo_plan@wea.com', password='Password123!', role=self.mgr_role
        )
        self.cairo_mgr.assigned_areas.add(self.gov_cairo)

        self.giza_mgr = User.objects.create_user(
            username='mgr_giza_plan@wea.com', email='mgr_giza_plan@wea.com', password='Password123!', role=self.mgr_role
        )
        self.giza_mgr.assigned_areas.add(self.gov_giza)

        self.c_nasr_1 = Contact.objects.create(
            name='صيدلية نصر 1', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov_cairo, brick=self.brick_nasr, is_gold=True,
        )
        self.c_nasr_2 = Contact.objects.create(
            name='صيدلية نصر 2', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov_cairo, brick=self.brick_nasr, is_gold=False,
        )
        self.c_nasr_3 = Contact.objects.create(
            name='عيادة نصر 3', is_customer=True, status='lead', account_type='Clinic',
            area=self.gov_cairo, brick=self.brick_nasr, is_gold=False,
        )
        self.c_maadi_1 = Contact.objects.create(
            name='صيدلية معادي 1', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov_cairo, brick=self.brick_maadi, is_gold=True,
        )
        self.c_dokki_1 = Contact.objects.create(
            name='صيدلية دقي 1', is_customer=True, status='customer', account_type='Pharmacy',
            area=self.gov_giza, brick=self.brick_dokki, is_gold=False,
        )

        self.tpl = VisitTemplate.objects.create(
            name='Plan Test Tpl', display_name_ar='قالب خطة تجريبي', active=True
        )

        self.today = timezone.localdate()
        self.tomorrow = self.today + timedelta(days=1)
        self.yesterday = self.today - timedelta(days=1)

    def _create_plan(self, assignee, plan_date, contacts, approval_status='approved', created_by=None):
        created_by = created_by or assignee
        plan_day, _ = PlannedVisitDay.objects.get_or_create(
            assignee=assignee, date=plan_date, defaults={'created_by': created_by}
        )
        plan = VisitPlan.objects.create(
            assignee=assignee,
            date=plan_date,
            comment='خطة تجريبية',
            approval_status=approval_status,
            created_by=created_by,
        )
        for idx, c in enumerate(contacts, start=1):
            v = Visit.objects.create(
                contact=c,
                template=self.tpl,
                owner=assignee,
                date=plan_date,
                is_planned=True,
                plan=plan,
                status='planned',
                approval_status=approval_status,
                created_by=created_by,
            )
            PlannedVisitItem.objects.create(
                plan_day=plan_day,
                plan=plan,
                contact=c,
                template=self.tpl,
                order=idx,
                visit=v,
            )
        return plan

    def test_initial_permission_seeding_copy_superadmin_only(self):
        for role_name in ('manager', 'accountant', 'rep', 'medical_rep'):
            role = Role.objects.filter(name=role_name).first()
            if role:
                self.assertFalse(role.permissions.filter(codename='activities:planned/copy').exists())
        sa = Role.objects.filter(name='superadmin').first()
        self.assertTrue(sa.permissions.filter(codename='activities:planned/copy').exists())

    def test_non_approver_must_request_edit_for_all_three_statuses(self):
        """Decision 2: Non-approver cannot directly edit approved, pending, OR disapproved plans."""
        for status in ('approved', 'pending', 'disapproved'):
            plan = self._create_plan(
                self.rep1,
                self.tomorrow + timedelta(days={'approved': 1, 'pending': 2, 'disapproved': 3}[status]),
                [self.c_nasr_1],
                approval_status=status,
            )
            # Direct edit rejected
            with self.assertRaises(PermissionDenied):
                apply_plan_edits(plan.pk, self.rep1, comment='تعديل مباشر مرفوض')

            # Edit request succeeds for all 3 statuses
            req = request_plan_edit(plan.pk, self.rep1, reason=f'طلب تعديل خطة {status}')
            self.assertEqual(req.status, 'pending')

            # Duplicate pending request prevented
            with self.assertRaises(ValidationError):
                request_plan_edit(plan.pk, self.rep1, reason='طلب مكرر')

    def test_full_controlled_edit_workflow_and_visit_blocking(self):
        plan = self._create_plan(self.rep1, self.today, [self.c_nasr_1, self.c_nasr_2], approval_status='approved')

        # 1. Rep requests edit
        req = request_plan_edit(plan.pk, self.rep1, reason='إضافة عميل جديد وتعديل الترتيب')
        self.assertEqual(req.status, 'pending')

        # 2. Giza manager (outside area) cannot approve Cairo rep's edit request
        with self.assertRaises(PermissionDenied):
            review_plan_edit_request(plan.pk, 'approve', self.giza_mgr)

        # 3. Cairo manager approves edit request -> plan enters editing state and is disabled
        review_plan_edit_request(plan.pk, 'approve', self.cairo_mgr, notes='موافق على التعديل')
        plan.refresh_from_db()
        self.assertEqual(plan.edit_status, 'editing')
        self.assertEqual(plan.editing_by, self.rep1)
        self.assertEqual(plan.approval_status, 'pending')

        # 4. Visits inside editing plan CANNOT be started
        v1 = plan.visits.first()
        can_start, reason = can_start_visit(v1, self.rep1)
        self.assertFalse(can_start)
        self.assertIn('قيد التعديل', reason)

        # 5. Rep edits plan: removes c_nasr_2 (WITHOUT activities:visits/delete!), adds c_nasr_3, then reorders
        self.assertFalse(self.rep1.has_permission('activities:visits/delete'))
        item_c2 = plan.planned_items.get(contact=self.c_nasr_2)
        apply_plan_edits(
            plan.pk,
            self.rep1,
            comment='خطة محدثة بعد الموافقة',
            add_contact_ids=[self.c_nasr_3.pk],
            remove_item_ids=[item_c2.pk],
            templates_by_type={'Pharmacy': str(self.tpl.pk), 'Clinic': str(self.tpl.pk)},
            fallback_template_id=str(self.tpl.pk),
        )
        item_c1 = plan.planned_items.get(contact=self.c_nasr_1)
        item_c3 = plan.planned_items.get(contact=self.c_nasr_3)
        apply_plan_edits(
            plan.pk,
            self.rep1,
            ordered_item_ids=[item_c3.pk, item_c1.pk],
        )
        items = list(plan.planned_items.order_by('order').values_list('contact_id', flat=True))
        self.assertEqual(items, [self.c_nasr_3.pk, self.c_nasr_1.pk])
        plan.refresh_from_db()
        self.assertEqual(plan.comment, 'خطة محدثة بعد الموافقة')

        # 6. Rep clicks Finish Editing -> returns to none + pending approval
        finish_plan_editing(plan.pk, self.rep1)
        plan.refresh_from_db()
        self.assertEqual(plan.edit_status, 'none')
        self.assertIsNone(plan.editing_by)
        self.assertEqual(plan.approval_status, 'pending')
        self.assertEqual(plan.revision, 2)

        # 7. After Finish Editing, rep cannot edit again without a new request
        with self.assertRaises(PermissionDenied):
            apply_plan_edits(plan.pk, self.rep1, comment='محاولة بعد الإنهاء')

        # 8. Manager approves the updated plan via plan_action
        client = Client()
        client.force_login(self.cairo_mgr)
        res = client.post(reverse('plan_action', args=[plan.pk, 'approve']))
        self.assertEqual(res.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.approval_status, 'approved')

        # Audit logs recorded
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VISIT_PLAN_EDIT_REQUESTED', record_id=str(plan.pk)).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VISIT_PLAN_EDIT_APPROVED', record_id=str(plan.pk)).exists())
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VISIT_PLAN_EDIT_FINISHED', record_id=str(plan.pk)).exists())

    def test_started_or_finished_visit_protected_and_past_plans_locked(self):
        # Past plan cannot be edited or requested even by superadmin
        past_plan = self._create_plan(self.rep1, self.yesterday, [self.c_nasr_1], approval_status='approved')
        with self.assertRaises((ValidationError, PermissionDenied)):
            request_plan_edit(past_plan.pk, self.rep1, reason='خطة ماضية')
        with self.assertRaises((ValidationError, PermissionDenied)):
            apply_plan_edits(past_plan.pk, self.superadmin, comment='محاولة تعديل ماضي')

        # Started visit inside today's plan cannot be removed by user without activities:visits/delete
        today_plan = self._create_plan(self.rep1, self.today, [self.c_nasr_1, self.c_nasr_2], approval_status='approved')
        item1 = today_plan.planned_items.get(contact=self.c_nasr_1)
        item1.visit.status = 'started'
        item1.visit.started_at = timezone.now()
        item1.visit.save(update_fields=['status', 'started_at'])

        with self.assertRaises(PermissionDenied):
            apply_plan_edits(today_plan.pk, self.cairo_mgr, remove_item_ids=[item1.pk])

    def test_manager_can_cancel_abandoned_edit_session(self):
        plan = self._create_plan(self.rep1, self.tomorrow, [self.c_nasr_1], approval_status='approved')
        request_plan_edit(plan.pk, self.rep1, reason='تعديل مهجور')
        review_plan_edit_request(plan.pk, 'approve', self.cairo_mgr)
        plan.refresh_from_db()
        self.assertEqual(plan.edit_status, 'editing')

        cancel_plan_editing(plan.pk, self.cairo_mgr, reason='تم إلغاء الجلسة المهجورة')
        plan.refresh_from_db()
        self.assertEqual(plan.edit_status, 'none')
        self.assertIsNone(plan.editing_by)
        self.assertEqual(plan.approval_status, 'pending')

    def test_approver_can_direct_edit_within_scope(self):
        plan = self._create_plan(self.rep1, self.tomorrow, [self.c_nasr_1], approval_status='approved')
        apply_plan_edits(
            plan.pk,
            self.cairo_mgr,
            comment='تعديل مباشر من المدير',
            add_contact_ids=[self.c_nasr_2.pk],
            templates_by_type={'Pharmacy': str(self.tpl.pk)},
            fallback_template_id=str(self.tpl.pk),
        )
        plan.refresh_from_db()
        self.assertEqual(plan.comment, 'تعديل مباشر من المدير')
        self.assertEqual(plan.planned_items.count(), 2)
        self.assertEqual(plan.edit_status, 'none')

    def test_plan_copy_dual_scope_and_forged_contact_rejection(self):
        """Requirement D: Copy plan enforces activities:planned/copy, source scope, and target contact eligibility."""
        src_plan = self._create_plan(
            self.cairo_mgr, self.tomorrow, [self.c_nasr_1, self.c_maadi_1], approval_status='approved'
        )
        target_date = self.tomorrow + timedelta(days=2)

        # 1. rep1 lacks activities:planned/copy -> rejected
        with self.assertRaises(PermissionDenied):
            copy_visit_plan(
                source_plan_pk=src_plan.pk,
                target_date=target_date,
                contact_ids=[self.c_nasr_1.pk],
                notes='نسخ بدون صلاحية',
                templates_by_type={'Pharmacy': str(self.tpl.pk)},
                fallback_template_id=str(self.tpl.pk),
                user=self.rep1,
            )

        # 2. Grant activities:planned/copy to rep1 (who only has brick_nasr) and broaden view_scope to area
        copy_perm = Permission.objects.get(codename='activities:planned/copy')
        self.rep_role.permissions.add(copy_perm)
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='activities',
            defaults={'view_scope': 'area', 'manage_scope': 'own'},
        )
        self.rep1 = User.objects.get(pk=self.rep1.pk)

        # Forged contact outside brick (c_dokki_1) or outside rep1's brick (c_maadi_1) must be rejected
        with self.assertRaises((ValidationError, PermissionDenied)):
            copy_visit_plan(
                source_plan_pk=src_plan.pk,
                target_date=target_date,
                contact_ids=[self.c_dokki_1.pk],
                notes='محاولة تزوير عميل خارج النطاق',
                templates_by_type={'Pharmacy': str(self.tpl.pk)},
                fallback_template_id=str(self.tpl.pk),
                user=self.rep1,
            )

        with self.assertRaises((ValidationError, PermissionDenied)):
            copy_visit_plan(
                source_plan_pk=src_plan.pk,
                target_date=target_date,
                contact_ids=[self.c_maadi_1.pk],
                notes='محاولة نسخ عميل خارج البريك',
                templates_by_type={'Pharmacy': str(self.tpl.pk)},
                fallback_template_id=str(self.tpl.pk),
                user=self.rep1,
            )

        # Valid copy of eligible contact (c_nasr_1) succeeds
        res = copy_visit_plan(
            source_plan_pk=src_plan.pk,
            target_date=target_date,
            contact_ids=[self.c_nasr_1.pk],
            notes='نسخة خطة مدينة نصر',
            templates_by_type={'Pharmacy': str(self.tpl.pk)},
            fallback_template_id=str(self.tpl.pk),
            user=self.rep1,
        )
        new_plan = res['plan']
        self.assertEqual(new_plan.assignee, self.rep1)
        self.assertEqual(new_plan.copied_from, src_plan)
        self.assertEqual(list(new_plan.planned_items.values_list('contact_id', flat=True)), [self.c_nasr_1.pk])
        self.assertTrue(SecurityAuditLog.objects.filter(action_type='VISIT_PLAN_COPIED', record_id=str(new_plan.pk)).exists())

    # ------------------------------------------------------------------
    # PHASE 3: DEDICATED EDIT & COPY PAGES + PLAN-SCOPED FILTERING TESTS
    # ------------------------------------------------------------------

    def test_dedicated_edit_page_access_plan_scoped_filters_and_hidden_preservation(self):
        """
        Phase 3 Edit Page:
        - Unauthorized user & out-of-scope manager get 403.
        - Authorized approver loads dedicated edit page.
        - Filters operate EXCLUSIVELY on customers already in the plan (NEVER generally available customers).
        - Saving comment while filtered NEVER removes hidden plan customers.
        - Stale expected_revision is rejected with 400.
        """
        # Plan has c_nasr_1 (Gold, Pharmacy) and c_nasr_2 (Non-Gold, Pharmacy).
        # c_nasr_3 (Clinic) is eligible for rep1/cairo_mgr but NOT in this plan!
        plan = self._create_plan(self.rep1, self.tomorrow, [self.c_nasr_1, self.c_nasr_2], approval_status='approved')
        edit_url = reverse('plan_edit_page', args=[plan.pk])

        # 1. Non-approver without approved session gets 403
        client = Client()
        client.force_login(self.rep1)
        self.assertEqual(client.get(edit_url).status_code, 403)

        # 2. Out-of-scope manager (Giza) gets 403
        client.force_login(self.giza_mgr)
        self.assertEqual(client.get(edit_url).status_code, 403)

        # 3. Authorized Cairo manager loads dedicated edit page
        client.force_login(self.cairo_mgr)
        res_all = client.get(edit_url)
        self.assertEqual(res_all.status_code, 200)
        self.assertEqual(res_all.context['total_plan_count'], 2)
        self.assertEqual(res_all.context['visible_count'], 2)
        self.assertEqual(res_all.context['hidden_count'], 0)
        self.assertContains(res_all, self.c_nasr_1.name)
        self.assertContains(res_all, self.c_nasr_2.name)
        # c_nasr_3 is NOT in the plan, so it MUST NOT appear in the edit page customer list!
        self.assertNotContains(res_all, self.c_nasr_3.name)

        # 4. Filter by Gold=yes -> ONLY c_nasr_1 visible; hidden_count=1; c_nasr_3 still never appears
        res_gold = client.get(edit_url + '?is_gold=yes')
        self.assertEqual(res_gold.status_code, 200)
        self.assertEqual(res_gold.context['total_plan_count'], 2)
        self.assertEqual(res_gold.context['visible_count'], 1)
        self.assertEqual(res_gold.context['hidden_count'], 1)
        visible_ids = [r['contact_id'] for r in res_gold.context['rows']]
        self.assertEqual(visible_ids, [self.c_nasr_1.pk])

        # 5. Search for c_nasr_3 (available generally, NOT in plan) -> 0 results!
        res_outside = client.get(edit_url + f'?contact_search={self.c_nasr_3.name}')
        self.assertEqual(res_outside.status_code, 200)
        self.assertEqual(res_outside.context['visible_count'], 0)
        self.assertEqual(res_outside.context['total_plan_count'], 2)

        # 6. Saving comment while filtered NEVER deletes hidden customer c_nasr_2
        res_save = client.post(edit_url, {
            'comment': 'تعديل الملاحظات مع الحفاظ على العملاء المخفيين',
            'expected_revision': str(plan.revision),
        })
        self.assertEqual(res_save.status_code, 302)
        plan.refresh_from_db()
        self.assertEqual(plan.comment, 'تعديل الملاحظات مع الحفاظ على العملاء المخفيين')
        self.assertEqual(
            set(plan.planned_items.values_list('contact_id', flat=True)),
            {self.c_nasr_1.pk, self.c_nasr_2.pk},
        )

        # 7. Stale expected_revision rejected with 400 on AJAX
        res_stale = client.post(
            edit_url,
            {'comment': 'تعديل قديم', 'expected_revision': '1'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_stale.status_code, 400)

    def test_dedicated_copy_page_dual_scope_no_leakage_and_source_immutable(self):
        """
        Phase 3 Copy Page:
        - User without activities:planned/copy gets 403.
        - Copy page loads ONLY source_plan_customers ∩ user_eligible_contacts.
        - Inaccessible contact (c_maadi_1) is NEVER leaked in HTML, rows, or filter options.
        - Filters operate strictly on source_plan_customers ∩ user_eligible_contacts.
        - Submitting creates a new plan owned by request.user without modifying source_plan.
        """
        src_plan = self._create_plan(
            self.cairo_mgr, self.tomorrow, [self.c_nasr_1, self.c_nasr_2, self.c_maadi_1], approval_status='approved'
        )
        copy_url = reverse('plan_copy_page', args=[src_plan.pk])

        # 1. rep1 without activities:planned/copy gets 403
        client = Client()
        client.force_login(self.rep1)
        self.assertEqual(client.get(copy_url).status_code, 403)

        # 2. Grant activities:planned/copy + area view_scope to rep1 (who only has brick_nasr)
        copy_perm = Permission.objects.get(codename='activities:planned/copy')
        self.rep_role.permissions.add(copy_perm)
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='activities',
            defaults={'view_scope': 'area', 'manage_scope': 'own'},
        )
        self.rep1 = User.objects.get(pk=self.rep1.pk)
        client.force_login(self.rep1)

        res_copy = client.get(copy_url)
        self.assertEqual(res_copy.status_code, 200)
        # Only c_nasr_1 and c_nasr_2 are eligible; c_maadi_1 MUST NOT be leaked anywhere!
        self.assertEqual(res_copy.context['total_plan_count'], 2)
        self.assertContains(res_copy, self.c_nasr_1.name)
        self.assertContains(res_copy, self.c_nasr_2.name)
        self.assertNotContains(res_copy, self.c_maadi_1.name)
        # c_nasr_3 is eligible for rep1 generally, NOT in src_plan -> MUST NOT appear!
        self.assertNotContains(res_copy, self.c_nasr_3.name)

        # 3. Filter Copy page by Gold=yes -> only c_nasr_1 visible, hidden_count=1
        res_gold = client.get(copy_url + '?is_gold=yes')
        self.assertEqual(res_gold.status_code, 200)
        self.assertEqual(res_gold.context['visible_count'], 1)
        self.assertEqual(res_gold.context['hidden_count'], 1)
        self.assertEqual([r['contact_id'] for r in res_gold.context['rows']], [self.c_nasr_1.pk])

        # 4. Out-of-scope manager (Giza) gets 403 on Cairo source plan
        client.force_login(self.giza_mgr)
        self.assertEqual(client.get(copy_url).status_code, 403)

        # 5. Submit Copy as rep1 -> creates new pending plan owned by rep1; source plan untouched!
        client.force_login(self.rep1)
        target_date = self.tomorrow + timedelta(days=3)
        res_post = client.post(
            copy_url,
            {
                'date': target_date.strftime('%Y-%m-%d'),
                'notes': 'خطة منسوخة من صفحة النسخ المستقلة',
                'contact_ids': [str(self.c_nasr_1.pk), str(self.c_nasr_2.pk)],
                'templates_by_type': json.dumps({'Pharmacy': str(self.tpl.pk)}),
                'template_id': str(self.tpl.pk),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_post.status_code, 200)
        payload = res_post.json()
        self.assertTrue(payload['success'])

        new_plan = VisitPlan.objects.get(pk=payload['plan_pk'])
        self.assertEqual(new_plan.assignee, self.rep1)
        self.assertEqual(new_plan.copied_from, src_plan)
        self.assertEqual(new_plan.approval_status, 'pending')  # rep1 is non-approver
        self.assertEqual(new_plan.edit_status, 'none')
        self.assertEqual(
            list(new_plan.planned_items.order_by('order').values_list('contact_id', flat=True)),
            [self.c_nasr_1.pk, self.c_nasr_2.pk],
        )

        # Confirm source plan remained 100% unchanged!
        src_plan.refresh_from_db()
        self.assertEqual(src_plan.assignee, self.cairo_mgr)
        self.assertEqual(src_plan.approval_status, 'approved')
        self.assertEqual(src_plan.edit_status, 'none')
        self.assertEqual(src_plan.planned_items.count(), 3)

    def test_planned_visits_list_shows_side_by_side_edit_and_copy_icons_without_dropdown(self):
        """Phase 3 List UI: Each plan shows side-by-side Edit and Copy icon buttons; no global copy dropdown."""
        plan = self._create_plan(self.rep1, self.tomorrow, [self.c_nasr_1], approval_status='approved')
        list_url = reverse('planned_visits_list') + f"?assignee=all&date_from={self.tomorrow}&date_to={self.tomorrow}"

        # Cairo manager has BOTH direct edit and copy permissions
        client = Client()
        client.force_login(self.cairo_mgr)
        res = client.get(list_url)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, reverse('plan_edit_page', args=[plan.pk]))
        self.assertContains(res, reverse('plan_copy_page', args=[plan.pk]))
        self.assertContains(res, 'aria-label="تعديل الخطة')
        self.assertContains(res, 'aria-label="نسخ الخطة')
        # Old dropdown & drawer copy mode must NOT exist
        self.assertNotContains(res, 'copy-source-plan-select')
        self.assertNotContains(res, 'openCopyPlanDrawer')

        # rep1 WITHOUT activities:planned/copy does NOT see Copy icon, sees Request Edit icon
        client.force_login(self.rep1)
        res_rep = client.get(reverse('planned_visits_list') + f"?date_from={self.tomorrow}&date_to={self.tomorrow}")
        self.assertEqual(res_rep.status_code, 200)
        self.assertNotContains(res_rep, reverse('plan_copy_page', args=[plan.pk]))
        self.assertContains(res_rep, 'aria-label="طلب تعديل الخطة')

    # ------------------------------------------------------------------
    # PHASE 4: ENTIRE PLAN DELETION, BULK VISIT DELETION & FILTERED COPY
    # ------------------------------------------------------------------

    def test_delete_entire_plan_permissions_scope_and_atomic_executed_visit_protection(self):
        """
        Phase 4 Part 1:
        - Requires activities:visits/delete + delete DataScope.
        - Atomically deletes plan + all unexecuted visits and logs VISIT_PLAN_DELETED.
        - Rejects deletion atomically if ANY associated visit has started or finished (all-or-nothing).
        - Delete Plan icon shown on /planned-visits/ only to authorized users.
        """
        plan_clean = self._create_plan(self.rep1, self.tomorrow, [self.c_nasr_1, self.c_nasr_2], approval_status='approved')
        del_url = reverse('plan_delete', args=[plan_clean.pk])
        list_url = reverse('planned_visits_list') + f"?assignee=all&date_from={self.tomorrow}&date_to={self.tomorrow}"

        # 1. GET rejected with 405
        client = Client()
        client.force_login(self.superadmin)
        self.assertEqual(client.get(del_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 405)

        # 2. User WITHOUT activities:visits/delete gets 403 and does NOT see Delete icon
        client.force_login(self.cairo_mgr)
        res_list_no_del = client.get(list_url)
        self.assertNotContains(res_list_no_del, del_url)
        res_unauth = client.post(del_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_unauth.status_code, 403)
        self.assertTrue(VisitPlan.objects.filter(pk=plan_clean.pk).exists())

        # 3. Grant activities:visits/delete to mgr_role -> Giza manager (out-of-scope) STILL gets 403!
        del_perm = Permission.objects.get(codename='activities:visits/delete')
        self.mgr_role.permissions.add(del_perm)
        self.giza_mgr = User.objects.get(pk=self.giza_mgr.pk)
        self.cairo_mgr = User.objects.get(pk=self.cairo_mgr.pk)

        client.force_login(self.giza_mgr)
        self.assertEqual(client.post(del_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)
        self.assertTrue(VisitPlan.objects.filter(pk=plan_clean.pk).exists())

        # 4. Cairo manager (in-scope + activities:visits/delete) sees Delete icon and deletes atomically
        client.force_login(self.cairo_mgr)
        res_list_with_del = client.get(list_url)
        self.assertContains(res_list_with_del, del_url)

        visit_pks = list(plan_clean.visits.values_list('pk', flat=True))
        res_ok = client.post(del_url, {'reason': 'إعادة جدولة'}, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_ok.status_code, 200)
        self.assertTrue(res_ok.json()['success'])
        self.assertEqual(res_ok.json()['deleted_visits_count'], 2)
        self.assertFalse(VisitPlan.objects.filter(pk=plan_clean.pk).exists())
        self.assertFalse(Visit.objects.filter(pk__in=visit_pks).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='VISIT_PLAN_DELETED', record_id=str(plan_clean.pk)).exists()
        )

        # 5. Plan containing an executed/started visit is protected atomically (nothing deleted!)
        plan_exec = self._create_plan(self.rep1, self.today, [self.c_nasr_1, self.c_nasr_2], approval_status='approved')
        v_started = plan_exec.planned_items.get(contact=self.c_nasr_1).visit
        v_started.status = 'started'
        v_started.started_at = timezone.now()
        v_started.save(update_fields=['status', 'started_at'])

        res_blocked = client.post(
            reverse('plan_delete', args=[plan_exec.pk]),
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_blocked.status_code, 400)
        # All-or-nothing: plan AND both visits still exist!
        self.assertTrue(VisitPlan.objects.filter(pk=plan_exec.pk).exists())
        self.assertEqual(plan_exec.planned_items.count(), 2)
        self.assertEqual(plan_exec.visits.count(), 2)

    def test_bulk_visit_deletion_atomic_validation_and_editing_session_exception(self):
        """
        Phase 4 Part 2:
        - Non-approver in active editing session can bulk-delete multiple unstarted visits WITHOUT activities:visits/delete.
        - Hidden/unselected visits remain intact.
        - Tampered cross-plan item IDs rejected atomically (0 items deleted).
        - Mixed unstarted + started visits rejected atomically for non-delete user (0 items deleted).
        """
        plan = self._create_plan(
            self.rep1, self.tomorrow, [self.c_nasr_1, self.c_nasr_2, self.c_nasr_3], approval_status='approved'
        )
        other_plan = self._create_plan(
            self.rep2, self.tomorrow, [self.c_maadi_1], approval_status='approved'
        )

        # Enter controlled editing session for rep1 (who lacks activities:visits/delete)
        request_plan_edit(plan.pk, self.rep1, reason='حذف جماعي في الجلسة')
        review_plan_edit_request(plan.pk, 'approve', self.cairo_mgr)
        plan.refresh_from_db()

        it1 = plan.planned_items.get(contact=self.c_nasr_1)
        it2 = plan.planned_items.get(contact=self.c_nasr_2)
        it3 = plan.planned_items.get(contact=self.c_nasr_3)
        foreign_it = other_plan.planned_items.first()

        edit_url = reverse('plan_edit_page', args=[plan.pk])
        client = Client()
        client.force_login(self.rep1)

        # 1. Cross-plan tampered ID rejected atomically -> nothing deleted!
        res_tamper = client.post(
            edit_url,
            {'remove_item_ids': [str(it1.pk), str(foreign_it.pk)], 'expected_revision': str(plan.revision)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_tamper.status_code, 403)
        self.assertEqual(plan.planned_items.count(), 3)
        self.assertEqual(other_plan.planned_items.count(), 1)

        # 2. Started visit mixed into bulk delete rejected atomically -> nothing deleted!
        it2.visit.status = 'started'
        it2.visit.started_at = timezone.now()
        it2.visit.save(update_fields=['status', 'started_at'])

        res_mixed = client.post(
            edit_url,
            {'remove_item_ids': [str(it1.pk), str(it2.pk)], 'expected_revision': str(plan.revision)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_mixed.status_code, 403)
        self.assertEqual(plan.planned_items.count(), 3)

        # 3. Bulk delete of the 2 unstarted visits (it1, it3) succeeds; started it2 preserved!
        res_bulk_ok = client.post(
            edit_url,
            {'remove_item_ids': [str(it1.pk), str(it3.pk)], 'expected_revision': str(plan.revision)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_bulk_ok.status_code, 200)
        self.assertTrue(res_bulk_ok.json()['success'])
        self.assertEqual(res_bulk_ok.json()['removed_count'], 2)
        self.assertEqual(list(plan.planned_items.values_list('contact_id', flat=True)), [self.c_nasr_2.pk])

    def test_copy_from_filtered_selected_visits_only_and_empty_selection_rejected(self):
        """
        Phase 4 Parts 3 & 4:
        - Copy page starts clean (no hidden sessionStorage selection); filters narrow working set.
        - Empty selection is rejected with 400.
        - Copying ONLY the filtered/selected visit creates a new plan with ONLY that 1 visit,
          leaving source_plan completely unchanged.
        """
        src_plan = self._create_plan(
            self.cairo_mgr, self.tomorrow, [self.c_nasr_1, self.c_nasr_2, self.c_maadi_1], approval_status='approved'
        )
        copy_url = reverse('plan_copy_page', args=[src_plan.pk])

        client = Client()
        client.force_login(self.cairo_mgr)

        # 1. Filtered working set (Gold only -> c_nasr_1 & c_maadi_1, excludes non-gold c_nasr_2)
        res_filtered = client.get(copy_url + '?is_gold=yes')
        self.assertEqual(res_filtered.status_code, 200)
        filtered_cids = [r['contact_id'] for r in res_filtered.context['rows']]
        self.assertEqual(filtered_cids, [self.c_nasr_1.pk, self.c_maadi_1.pk])
        self.assertContains(res_filtered, 'تحديد جميع الزيارات المصفاة')
        self.assertContains(res_filtered, 'إنشاء نسخة من الزيارات المحددة')

        # 2. Empty selection rejected with 400
        target_date = self.tomorrow + timedelta(days=4)
        res_empty = client.post(
            copy_url,
            {
                'date': target_date.strftime('%Y-%m-%d'),
                'notes': 'محاولة نسخ بدون تحديد',
                'contact_ids': [],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_empty.status_code, 400)

        # 3. Copy ONLY the single selected filtered visit (c_nasr_1) -> new plan has ONLY c_nasr_1
        res_one = client.post(
            copy_url,
            {
                'date': target_date.strftime('%Y-%m-%d'),
                'notes': 'نسخة من زيارة ذهبية واحدة فقط',
                'contact_ids': [str(self.c_nasr_1.pk)],
                'templates_by_type': json.dumps({'Pharmacy': str(self.tpl.pk)}),
                'template_id': str(self.tpl.pk),
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_one.status_code, 200)
        new_plan = VisitPlan.objects.get(pk=res_one.json()['plan_pk'])
        self.assertEqual(new_plan.assignee, self.cairo_mgr)
        self.assertEqual(new_plan.copied_from, src_plan)
        self.assertEqual(list(new_plan.planned_items.values_list('contact_id', flat=True)), [self.c_nasr_1.pk])

        # Source plan 100% untouched
        src_plan.refresh_from_db()
        self.assertEqual(src_plan.planned_items.count(), 3)

    # ------------------------------------------------------------------
    # PHASE 3 ADDITIONS: MULTISELECT SMART SEARCH & VISIT DELETE SECURITY
    # ------------------------------------------------------------------

    def test_multiselect_and_smart_search_filters_on_edit_and_copy_pages(self):
        """
        Verifies:
        - Edit & Copy reuse area_brick_multiselect and account_type_multiselect.
        - Multi-value filters & combined filters produce exact intersection within plan customers.
        - Smart-search autocomplete APIs return ONLY areas/bricks present in the plan
          (and for Copy, intersected with current user's eligible contacts — zero leakage).
        - Unauthorized/out-of-scope access to autocomplete APIs returns 403.
        - Applying/clearing filters never changes plan membership.
        """
        plan = self._create_plan(
            self.cairo_mgr, self.tomorrow, [self.c_nasr_1, self.c_nasr_3, self.c_maadi_1], approval_status='approved'
        )
        edit_url = reverse('plan_edit_page', args=[plan.pk])
        edit_areas_url = reverse('plan_edit_search_areas_api', args=[plan.pk])
        edit_bricks_url = reverse('plan_edit_search_bricks_api', args=[plan.pk])
        copy_url = reverse('plan_copy_page', args=[plan.pk])
        copy_areas_url = reverse('plan_copy_search_areas_api', args=[plan.pk])
        copy_bricks_url = reverse('plan_copy_search_bricks_api', args=[plan.pk])

        client = Client()
        client.force_login(self.cairo_mgr)

        # 1. Edit page renders reusable multiselect components + plan-scoped API URLs
        res_edit = client.get(edit_url)
        self.assertEqual(res_edit.status_code, 200)
        self.assertEqual(res_edit.context['areas_api_url'], edit_areas_url)
        self.assertEqual(res_edit.context['bricks_api_url'], edit_bricks_url)
        self.assertContains(res_edit, 'choice_multiselect.js')
        self.assertContains(res_edit, 'data-alias-account-type="1"')
        self.assertContains(res_edit, 'area_brick_multiselect.js')

        # 2. Multi-value account_type + brick + Gold intersection on Edit page
        res_multi = client.get(
            edit_url + f"?account_type=Pharmacy&account_type=Clinic&brick={self.brick_nasr.id}&brick={self.brick_maadi.id}&is_gold=yes"
        )
        self.assertEqual(res_multi.status_code, 200)
        self.assertEqual([r['contact_id'] for r in res_multi.context['rows']], [self.c_nasr_1.pk, self.c_maadi_1.pk])
        # Plan membership unchanged after filtering
        self.assertEqual(plan.planned_items.count(), 3)

        # 3. Edit smart-search autocomplete returns ONLY Cairo + Nasr/Maadi (NEVER Giza/Dokki!)
        res_areas = client.get(edit_areas_url + '?q=القاهرة', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_areas.status_code, 200)
        self.assertEqual([a['id'] for a in res_areas.json()['results']], [self.gov_cairo.id])

        res_giza_area = client.get(edit_areas_url + '?q=الجيزة', HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_giza_area.json()['results'], [])

        res_bricks = client.get(edit_bricks_url + f"?main_area={self.gov_cairo.id}", HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(
            {b['id'] for b in res_bricks.json()['results']},
            {self.brick_nasr.id, self.brick_maadi.id},
        )

        # 4. Copy smart-search autocomplete for rep1 (assigned ONLY brick_nasr) NEVER leaks brick_maadi!
        copy_perm = Permission.objects.get(codename='activities:planned/copy')
        self.rep_role.permissions.add(copy_perm)
        RoleModuleScope.objects.update_or_create(
            role=self.rep_role, module='activities',
            defaults={'view_scope': 'area', 'manage_scope': 'own'},
        )
        self.rep1 = User.objects.get(pk=self.rep1.pk)
        client.force_login(self.rep1)

        res_copy = client.get(copy_url)
        self.assertEqual(res_copy.status_code, 200)
        self.assertEqual(res_copy.context['areas_api_url'], copy_areas_url)
        self.assertEqual(res_copy.context['bricks_api_url'], copy_bricks_url)

        res_copy_bricks = client.get(copy_bricks_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_copy_bricks.status_code, 200)
        self.assertEqual([b['id'] for b in res_copy_bricks.json()['results']], [self.brick_nasr.id])

        # 5. Unauthorized / out-of-scope user gets 403 on autocomplete endpoints
        client.force_login(self.giza_mgr)
        self.assertEqual(client.get(edit_areas_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)
        self.assertEqual(client.get(copy_bricks_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest').status_code, 403)

    def test_planned_visits_direct_deletion_strictly_requires_visits_delete_permission(self):
        """
        Requirement 3 (Critical Security):
        - User WITHOUT activities:visits/delete (even with planned/manage, approve, copy)
          cannot see delete icon OR POST to planned_visit_item_delete on ANY planned visit (even unstarted!).
        - User WITH activities:visits/delete within scope CAN delete via planned_visit_item_delete.
        - Narrow unstarted-visit removal exception remains isolated strictly to active edit session on plan_edit_page.
        """
        plan = self._create_plan(self.rep1, self.tomorrow, [self.c_nasr_1, self.c_nasr_2], approval_status='approved')
        it1 = plan.planned_items.get(contact=self.c_nasr_1)
        it2 = plan.planned_items.get(contact=self.c_nasr_2)
        item_del_url = reverse('planned_visit_item_delete', args=[it1.pk])
        list_url = reverse('planned_visits_list') + f"?assignee=all&date_from={self.tomorrow}&date_to={self.tomorrow}"

        # 1. Cairo manager (has approve + copy + planned/manage, NO activities:visits/delete)
        #    -> button hidden on /planned-visits/ AND direct POST rejected with 403!
        client = Client()
        client.force_login(self.cairo_mgr)
        res_list = client.get(list_url)
        self.assertEqual(res_list.status_code, 200)
        self.assertNotContains(res_list, item_del_url)

        res_post_denied = client.post(item_del_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_post_denied.status_code, 403)
        self.assertTrue(PlannedVisitItem.objects.filter(pk=it1.pk).exists())

        # 2. Rep1 WITHOUT activities:visits/delete also gets 403 on planned_visit_item_delete,
        #    even AFTER entering an active controlled editing session!
        request_plan_edit(plan.pk, self.rep1, reason='اختبار عزل الاستثناء')
        review_plan_edit_request(plan.pk, 'approve', self.cairo_mgr)
        plan.refresh_from_db()

        client.force_login(self.rep1)
        res_rep_direct_denied = client.post(item_del_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_rep_direct_denied.status_code, 403)
        self.assertTrue(PlannedVisitItem.objects.filter(pk=it1.pk).exists())

        # 3. Rep1 CAN remove unstarted it1 ONLY via plan_edit_page inside the active editing session!
        res_session_rm = client.post(
            reverse('plan_edit_page', args=[plan.pk]),
            {'remove_item_ids': [str(it1.pk)], 'expected_revision': str(plan.revision)},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_session_rm.status_code, 200)
        self.assertFalse(PlannedVisitItem.objects.filter(pk=it1.pk).exists())

        # 4. Once Cairo manager is granted activities:visits/delete, they see delete icon and CAN delete it2 directly
        del_perm = Permission.objects.get(codename='activities:visits/delete')
        self.mgr_role.permissions.add(del_perm)
        self.cairo_mgr = User.objects.get(pk=self.cairo_mgr.pk)
        client.force_login(self.cairo_mgr)

        it2_del_url = reverse('planned_visit_item_delete', args=[it2.pk])
        res_list_ok = client.get(list_url)
        self.assertContains(res_list_ok, it2_del_url)

        res_del_ok = client.post(it2_del_url, HTTP_X_REQUESTED_WITH='XMLHttpRequest')
        self.assertEqual(res_del_ok.status_code, 200)
        self.assertFalse(PlannedVisitItem.objects.filter(pk=it2.pk).exists())
        self.assertTrue(
            SecurityAuditLog.objects.filter(action_type='PLANNED_VISIT_ITEM_DELETED', record_id=str(it2.pk)).exists()
        )
