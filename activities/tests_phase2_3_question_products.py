from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from activities.models import Visit, VisitTemplate, VisitTemplateQuestion
from activities.services import (
    end_visit,
    get_question_product_choices,
    update_visit_questionnaire_answers,
)
from catalog.models import Product, ProductCategory
from contacts.models import Contact, ContactAddress
from master_data.models import Area, LocationSettings


class Phase23PerQuestionProductRestrictionsTests(TestCase):
    """Comprehensive Phase 2.3 test suite for per-question product restrictions
    in VisitTemplateQuestion, template builder APIs/views, visit submission security,
    and backward compatibility with existing templates and historical visit answers.
    """

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')

    def setUp(self):
        loc = LocationSettings.get_settings()
        loc.verify_visits = False
        loc.verify_unplanned_visit_distance = False
        loc.verify_end_visit_distance = False
        loc.save()

        self.superadmin = User.objects.create_superuser(
            username='p23_sa@wea.com', email='p23_sa@wea.com', password='Password123!'
        )
        self.rep_role = Role.objects.get(name='rep')
        self.rep = User.objects.create_user(
            username='p23_rep@wea.com', email='p23_rep@wea.com', password='Password123!',
            role=self.rep_role, is_active=True
        )
        self.other_rep = User.objects.create_user(
            username='p23_rep2@wea.com', email='p23_rep2@wea.com', password='Password123!',
            role=self.rep_role, is_active=True
        )

        self.cairo = Area.objects.create(name='القاهرة p23', code='P23-CAI', area_type='governorate')
        self.nasr = Area.objects.create(name='مدينة نصر p23', code='P23-NSR', area_type='subarea', parent=self.cairo)
        self.giza = Area.objects.create(name='الجيزة p23', code='P23-GIZ', area_type='governorate')
        self.dokki = Area.objects.create(name='الدقي p23', code='P23-DOK', area_type='subarea', parent=self.giza)
        self.rep.assigned_areas.add(self.nasr)
        self.other_rep.assigned_areas.add(self.dokki)

        self.customer = Contact.objects.create(
            name='صيدلية p23', is_customer=True, status='customer',
            account_type='Pharmacy', area=self.cairo, brick=self.nasr, created_by=self.superadmin
        )
        self.address = ContactAddress.objects.create(
            contact=self.customer, title='الفرع الرئيسي', street_address='شارع الطيران',
            area=self.cairo, brick=self.nasr, latitude=30.0561, longitude=31.3301, is_main=True
        )

        # Products A-F (active+sellable) + inactive + non-sellable
        self.cat = ProductCategory.objects.create(name='P23 Category')
        self.pA = Product.objects.create(name='Product A', sku_code='P23-A', category=self.cat, is_active=True, sellable=True)
        self.pB = Product.objects.create(name='Product B', sku_code='P23-B', category=self.cat, is_active=True, sellable=True)
        self.pC = Product.objects.create(name='Product C', sku_code='P23-C', category=self.cat, is_active=True, sellable=True)
        self.pD = Product.objects.create(name='Product D', sku_code='P23-D', category=self.cat, is_active=True, sellable=True)
        self.pE = Product.objects.create(name='Product E', sku_code='P23-E', category=self.cat, is_active=True, sellable=True)
        self.pF = Product.objects.create(name='Product F', sku_code='P23-F', category=self.cat, is_active=True, sellable=True)
        self.p_inactive = Product.objects.create(name='Product Inactive', sku_code='P23-INACT', category=self.cat, is_active=False, sellable=True)
        self.p_nonsellable = Product.objects.create(name='Product NonSell', sku_code='P23-NOSELL', category=self.cat, is_active=True, sellable=False)

        self.template = VisitTemplate.objects.create(
            name='p23_template', display_name_ar='قالب اختبار p23', active=True, allow_unplanned=True
        )
        self.template.suggested_products.set([self.pA, self.pB, self.pC, self.pD, self.pE])

        self.q_promote = VisitTemplateQuestion.objects.create(
            template=self.template, text_ar='منتجات للترويج', question_type='suggested_products',
            stage='end_only', order=1, is_required=False, restrict_products=True
        )
        self.q_promote.allowed_products.set([self.pA, self.pB])

        self.q_discuss = VisitTemplateQuestion.objects.create(
            template=self.template, text_ar='منتجات للمناقشة', question_type='suggested_products',
            stage='end_only', order=2, is_required=False, restrict_products=True
        )
        self.q_discuss.allowed_products.set([self.pC, self.pD])

        self.q_unrestricted = VisitTemplateQuestion.objects.create(
            template=self.template, text_ar='منتجات بدون تقييد', question_type='suggested_products',
            stage='end_only', order=3, is_required=False, restrict_products=False
        )

        # Second template for cross-template injection tests
        self.other_template = VisitTemplate.objects.create(
            name='p23_other_template', display_name_ar='قالب آخر p23', active=True
        )
        self.other_q = VisitTemplateQuestion.objects.create(
            template=self.other_template, text_ar='سؤال قالب آخر', question_type='suggested_products',
            stage='end_only', order=1, is_required=False, restrict_products=True
        )
        self.other_q.allowed_products.set([self.pF])

    # ------------------------------------------------------------------
    # 1. Model & Pool Isolation Tests
    # ------------------------------------------------------------------
    def test_restricted_vs_unrestricted_question_pools_are_independent(self):
        self.assertTrue(self.q_promote.is_product_restricted)
        self.assertTrue(self.q_discuss.is_product_restricted)
        self.assertFalse(self.q_unrestricted.is_product_restricted)

        q1_ids = set(self.q_promote.get_effective_products_pool().values_list('id', flat=True))
        q2_ids = set(self.q_discuss.get_effective_products_pool().values_list('id', flat=True))
        q3_ids = set(self.q_unrestricted.get_effective_products_pool().values_list('id', flat=True))

        self.assertEqual(q1_ids, {self.pA.id, self.pB.id})
        self.assertEqual(q2_ids, {self.pC.id, self.pD.id})
        # Unrestricted inherits template pool (A..E)
        self.assertEqual(q3_ids, {self.pA.id, self.pB.id, self.pC.id, self.pD.id, self.pE.id})
        # No cross-question bleed
        self.assertTrue(q1_ids.isdisjoint(q2_ids))

    def test_inactive_and_nonsellable_products_excluded_from_question_pool(self):
        self.q_promote.allowed_products.add(self.p_inactive, self.p_nonsellable)
        eligible_ids = set(self.q_promote.get_eligible_allowed_products().values_list('id', flat=True))
        self.assertEqual(eligible_ids, {self.pA.id, self.pB.id})

    # ------------------------------------------------------------------
    # 2. Template Management Views & Search API Tests
    # ------------------------------------------------------------------
    def test_products_search_api_permissions_filtering_and_pagination(self):
        # Rep denied
        self.client.force_login(self.rep)
        self.assertEqual(self.client.get(reverse('visit_template_products_search_api')).status_code, 403)

        # SuperAdmin search + excludes inactive/non-sellable + pagination
        self.client.force_login(self.superadmin)
        res = self.client.get(reverse('visit_template_products_search_api'), {'q': 'P23-', 'limit': '3', 'page': '1'})
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(len(data['results']), 3)
        self.assertTrue(data['has_more'])
        self.assertEqual(data['total'], 6)  # Only A..F, excluding inactive & nonsellable

        all_res = self.client.get(reverse('visit_template_products_search_api'), {'q': 'P23-', 'limit': '50'})
        returned_ids = {r['id'] for r in all_res.json()['results']}
        self.assertNotIn(self.p_inactive.id, returned_ids)
        self.assertNotIn(self.p_nonsellable.id, returned_ids)

    def test_create_edit_remove_restrictions_and_non_product_type_cleanup(self):
        self.client.force_login(self.superadmin)

        # 1. Create restricted question via AJAX
        res_add = self.client.post(
            reverse('template_question_add', args=[self.template.pk]),
            {
                'text_ar': 'منتجات مطلوبة من العميل',
                'question_type': 'suggested_products',
                'is_required': 'on',
                'restrict_products': '1',
                'allowed_products': [str(self.pE.id), str(self.pF.id)],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_add.status_code, 200)
        qid = res_add.json()['question_id']
        q_new = VisitTemplateQuestion.objects.get(pk=qid)
        self.assertTrue(q_new.restrict_products)
        self.assertEqual(set(q_new.allowed_products.values_list('id', flat=True)), {self.pE.id, self.pF.id})

        # 2. Reject restricted mode with 0 products (HTTP 400, existing question unchanged)
        res_empty = self.client.post(
            reverse('template_question_edit', args=[q_new.pk]),
            {
                'text_ar': 'منتجات مطلوبة من العميل',
                'question_type': 'suggested_products',
                'restrict_products': '1',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_empty.status_code, 400)
        q_new.refresh_from_db()
        self.assertEqual(set(q_new.allowed_products.values_list('id', flat=True)), {self.pE.id, self.pF.id})

        # 3. Reject inactive/non-sellable product IDs (HTTP 400)
        res_bad_prod = self.client.post(
            reverse('template_question_edit', args=[q_new.pk]),
            {
                'text_ar': 'منتجات مطلوبة من العميل',
                'question_type': 'suggested_products',
                'restrict_products': '1',
                'allowed_products': [str(self.p_inactive.id)],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_bad_prod.status_code, 400)

        # 4. Remove restriction -> unrestricted & allowed_products cleared, sibling Q1 untouched
        res_unrestrict = self.client.post(
            reverse('template_question_edit', args=[q_new.pk]),
            {
                'text_ar': 'منتجات مطلوبة من العميل',
                'question_type': 'suggested_products',
                'restrict_products': '0',
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_unrestrict.status_code, 200)
        q_new.refresh_from_db()
        self.assertFalse(q_new.restrict_products)
        self.assertEqual(q_new.allowed_products.count(), 0)
        self.assertEqual(set(self.q_promote.allowed_products.values_list('id', flat=True)), {self.pA.id, self.pB.id})

        # 5. Changing question type away from suggested_products clears restrictions
        res_retype = self.client.post(
            reverse('template_question_edit', args=[self.q_discuss.pk]),
            {
                'text_ar': 'ملاحظة نصية',
                'question_type': 'text',
                'restrict_products': '1',
                'allowed_products': [str(self.pC.id)],
            },
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(res_retype.status_code, 200)
        self.q_discuss.refresh_from_db()
        self.assertEqual(self.q_discuss.question_type, 'text')
        self.assertFalse(self.q_discuss.restrict_products)
        self.assertEqual(self.q_discuss.allowed_products.count(), 0)

    def test_template_edit_preview_and_api_expose_per_question_products(self):
        self.client.force_login(self.superadmin)
        edit_res = self.client.get(reverse('visit_template_edit', args=[self.template.pk]))
        self.assertEqual(edit_res.status_code, 200)
        edit_html = edit_res.content.decode('utf-8')
        self.assertIn('مقيّد بـ 2 منتج', edit_html)
        self.assertIn('غير مقيّد (افتراضي القالب)', edit_html)

        prev_res = self.client.get(reverse('visit_template_preview', args=[self.template.pk]))
        self.assertEqual(prev_res.status_code, 200)
        q_choices = prev_res.context['question_product_choices']
        self.assertEqual({p.id for p in q_choices[self.q_promote.id]}, {self.pA.id, self.pB.id})
        self.assertEqual({p.id for p in q_choices[self.q_discuss.id]}, {self.pC.id, self.pD.id})

        api_res = self.client.get(reverse('visit_templates_api'))
        self.assertEqual(api_res.status_code, 200)
        tmpl_data = next(t for t in api_res.json()['templates'] if t['id'] == self.template.id)
        q_map = {q['id']: q for q in tmpl_data['questions']}
        self.assertEqual({p['id'] for p in q_map[self.q_promote.id]['allowed_products']}, {self.pA.id, self.pB.id})
        self.assertEqual({p['id'] for p in q_map[self.q_discuss.id]['allowed_products']}, {self.pC.id, self.pD.id})

    # ------------------------------------------------------------------
    # 3. Visit Submission, Validation & Security Tests
    # ------------------------------------------------------------------
    def _create_started_visit(self):
        return Visit.objects.create(
            contact=self.customer,
            contact_address=self.address,
            template=self.template,
            owner=self.rep,
            created_by=self.rep,
            date=timezone.localdate(),
            status='started',
            started_at=timezone.now(),
        )

    def test_visit_completion_accepts_allowed_and_rejects_cross_question_products(self):
        visit = self._create_started_visit()

        # Submitting Q2's product (pC) inside Q1 (q_promote, allowed=[pA, pB]) must FAIL
        with self.assertRaises(ValidationError):
            end_visit(
                visit, self.rep,
                answers={
                    str(self.q_promote.id): [self.pC.id],
                    str(self.q_discuss.id): [self.pD.id],
                },
            )
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'started')

        # Submitting inactive/manipulated product ID must FAIL
        with self.assertRaises(ValidationError):
            end_visit(
                visit, self.rep,
                answers={str(self.q_promote.id): [self.p_inactive.id]},
            )
        with self.assertRaises(ValidationError):
            end_visit(
                visit, self.rep,
                answers={str(self.q_promote.id): ['999999']},
            )

        # Submitting cross-template question ID must FAIL
        with self.assertRaises(ValidationError):
            end_visit(
                visit, self.rep,
                answers={
                    str(self.q_promote.id): [self.pA.id],
                    str(self.other_q.id): [self.pF.id],
                },
            )

        # Submitting valid per-question products succeeds & persists accurately
        end_visit(
            visit, self.rep,
            answers={
                str(self.q_promote.id): [self.pA.id],
                str(self.q_discuss.id): [self.pD.id],
                str(self.q_unrestricted.id): [self.pE.id],
            },
        )
        visit.refresh_from_db()
        self.assertEqual(visit.status, 'finished')
        self.assertEqual(visit.questionnaire_answers[str(self.q_promote.id)], [self.pA.id])
        self.assertEqual(visit.questionnaire_answers[str(self.q_discuss.id)], [self.pD.id])
        self.assertEqual(visit.questionnaire_answers[str(self.q_unrestricted.id)], [self.pE.id])

    def test_visit_update_answers_enforces_scope_and_question_restrictions(self):
        visit = self._create_started_visit()
        end_visit(
            visit, self.rep,
            answers={
                str(self.q_promote.id): [self.pA.id],
                str(self.q_discuss.id): [self.pC.id],
            },
        )

        # Unauthorized out-of-scope rep cannot submit answers
        self.client.force_login(self.other_rep)
        res_unauth = self.client.post(reverse('visit_update_answers', args=[visit.pk]), {
            f'question_{self.q_promote.id}': [str(self.pB.id)],
        })
        self.assertIn(res_unauth.status_code, (403, 404))

        # Cross-template question ID rejected
        with self.assertRaises(ValidationError):
            update_visit_questionnaire_answers(visit, self.superadmin, {
                f'question_{self.other_q.id}': [str(self.pF.id)],
            })

        # Cross-question product rejected
        with self.assertRaises(ValidationError):
            update_visit_questionnaire_answers(visit, self.superadmin, {
                f'question_{self.q_promote.id}': [str(self.pD.id)],
            })

        # Valid update succeeds
        update_visit_questionnaire_answers(visit, self.superadmin, {
            f'question_{self.q_promote.id}': [str(self.pB.id)],
        })
        visit.refresh_from_db()
        self.assertEqual(visit.questionnaire_answers[str(self.q_promote.id)], [self.pB.id])

    # ------------------------------------------------------------------
    # 4. Historical Visit Backward-Compatibility Test
    # ------------------------------------------------------------------
    def test_historical_visit_answers_remain_intact_after_restriction_change(self):
        visit = self._create_started_visit()
        end_visit(
            visit, self.rep,
            answers={str(self.q_promote.id): [self.pA.id]},
        )
        visit.refresh_from_db()

        # Admin later restricts q_promote to ONLY pB (removing pA) and deactivates pA
        self.q_promote.allowed_products.set([self.pB])
        self.pA.is_active = False
        self.pA.save()

        # Historical product pA must still be in choices for this historical visit & render cleanly
        choices_qs, hist_ids, _ = get_question_product_choices(self.template, visit=visit, question=self.q_promote)
        self.assertIn(self.pA.id, hist_ids)
        self.assertIn(self.pA.id, set(choices_qs.values_list('id', flat=True)))

        self.client.force_login(self.superadmin)
        detail_res = self.client.get(reverse('visit_detail', args=[visit.pk]))
        self.assertEqual(detail_res.status_code, 200)
        self.assertIn('Product A', detail_res.content.decode('utf-8'))

        # Saving an update to q_discuss preserves historical pA on q_promote
        update_visit_questionnaire_answers(visit, self.superadmin, {
            f'question_{self.q_promote.id}': [str(self.pA.id)],
            f'question_{self.q_discuss.id}': [str(self.pC.id)],
        })
        visit.refresh_from_db()
        self.assertEqual(visit.questionnaire_answers[str(self.q_promote.id)], [self.pA.id])
        self.assertEqual(visit.questionnaire_answers[str(self.q_discuss.id)], [self.pC.id])
