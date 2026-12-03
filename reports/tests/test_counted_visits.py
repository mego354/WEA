from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role
from activities.models import Visit, VisitExpense, VisitTemplate, VisitTemplateQuestion
from activities.services import update_visit_questionnaire_answers
from activities.visit_outcome import (
    ELIGIBILITY_COUNTED,
    ELIGIBILITY_UNKNOWN,
    ELIGIBILITY_UNSUCCESSFUL,
    OUTCOME_SYSTEM_KEY,
    STATE_INVALID,
    STATE_MISSING,
    STATE_SUCCESSFUL,
    STATE_UNSUCCESSFUL,
    evaluate_visit_outcome,
    evaluate_visit_outcome_answer,
)
from contacts.models import Contact
from master_data.models import Area
from reports.services import get_performance_overview_data
from reports.visit_analytics import VisitAnalyticsService, resolve_performance_filters

User = get_user_model()


class CountedVisitsAndUnsuccessfulStatsTests(TestCase):
    """Comprehensive tests for centralized counted-visit eligibility and separate unsuccessful statistic."""

    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions', verbosity=0)
        cls.sa_role = Role.objects.get(name='superadmin')
        cls.admin = User.objects.create_superuser(
            username='sa_counted@wea.com', email='sa_counted@wea.com', password='Password123!', role=cls.sa_role
        )
        cls.gov = Area.objects.create(code='CV-GOV', name='القاهرة احتساب', area_type='governorate')
        cls.brick = Area.objects.create(code='CV-BRK', name='خط احتساب', area_type='subarea', parent=cls.gov)

        cls.tpl = VisitTemplate.objects.create(name='CV Tpl', display_name_ar='قالب احتساب', active=True)
        cls.q_outcome = VisitTemplateQuestion.objects.create(
            template=cls.tpl,
            text_ar='نتيجة الزيارة',
            text_en='Visit Outcome',
            question_type='single_choice',
            options=[
                {'text_ar': 'زيارة ناجحة (Successful)', 'value': 'successful'},
                {'text_ar': 'زيارة غير ناجحة (Unsuccessful)', 'value': 'unsuccessful'},
            ],
            order=1,
            system_key=OUTCOME_SYSTEM_KEY,
        )

        # Second template with edited text and reordered question (system_key preserves identity)
        cls.tpl_reordered = VisitTemplate.objects.create(name='CV Tpl 2', display_name_ar='قالب معدل', active=True)
        cls.q_other_first = VisitTemplateQuestion.objects.create(
            template=cls.tpl_reordered, text_ar='ملاحظات أولى', question_type='text', order=1, system_key=''
        )
        cls.q_outcome_second = VisitTemplateQuestion.objects.create(
            template=cls.tpl_reordered,
            text_ar='حالة المقابلة المعدلة',
            question_type='single_choice',
            options=[
                {'text_ar': 'تمت بنجاح', 'value': 'successful'},
                {'text_ar': 'لم تتم', 'value': 'unsuccessful'},
            ],
            order=2,
            system_key=OUTCOME_SYSTEM_KEY,
        )

        cls.c_only_unsucc = Contact.objects.create(
            name='عميل غير ناجح فقط', is_customer=True, status='customer', account_type='Pharmacy', area=cls.gov, brick=cls.brick
        )
        cls.c_mixed = Contact.objects.create(
            name='عميل مختلط', is_customer=True, status='customer', account_type='Pharmacy', area=cls.gov, brick=cls.brick
        )
        cls.c_hist_legacy = Contact.objects.create(
            name='عميل تاريخي', is_customer=True, status='customer', account_type='Pharmacy', area=cls.gov, brick=cls.brick
        )

    def test_evaluator_all_states_and_error_safety(self):
        opts = self.q_outcome.options
        self.assertEqual(evaluate_visit_outcome_answer('successful', opts), STATE_SUCCESSFUL)
        self.assertEqual(evaluate_visit_outcome_answer('زيارة ناجحة (Successful)', opts), STATE_SUCCESSFUL)
        self.assertEqual(evaluate_visit_outcome_answer('unsuccessful', opts), STATE_UNSUCCESSFUL)
        self.assertEqual(evaluate_visit_outcome_answer('زيارة غير ناجحة (Unsuccessful)', opts), STATE_UNSUCCESSFUL)
        self.assertEqual(evaluate_visit_outcome_answer(None, opts), STATE_MISSING)
        self.assertEqual(evaluate_visit_outcome_answer('   ', opts), STATE_MISSING)
        self.assertEqual(evaluate_visit_outcome_answer('something_weird', opts), STATE_INVALID)
        self.assertEqual(evaluate_visit_outcome_answer(['unexpected', 'list'], opts), STATE_INVALID)

        # Missing question on template -> missing -> unknown (counted)
        tpl_no_q = VisitTemplate.objects.create(name='NoQ Tpl', display_name_ar='بدون سؤال', active=True)
        v_no_q = Visit(template=tpl_no_q, questionnaire_answers={'999': 'unsuccessful'})
        self.assertEqual(evaluate_visit_outcome(v_no_q), (STATE_MISSING, ELIGIBILITY_UNKNOWN))

        # Reordered template with edited Arabic text -> still matched via system_key!
        v_reordered = Visit(
            template=self.tpl_reordered,
            questionnaire_answers={str(self.q_outcome_second.id): 'unsuccessful'},
        )
        self.assertEqual(evaluate_visit_outcome(v_reordered), (STATE_UNSUCCESSFUL, ELIGIBILITY_UNSUCCESSFUL))

        # Corrupted non-dict questionnaire_answers -> missing -> unknown (counted, no crash)
        v_corrupt = Visit(template=self.tpl, questionnaire_answers='not-a-dict')
        self.assertEqual(evaluate_visit_outcome(v_corrupt), (STATE_MISSING, ELIGIBILITY_UNKNOWN))

    def test_analytics_coverage_unsuccessful_stat_and_expenses(self):
        d = date(2026, 7, 10)
        # 1. Customer with ONLY 1 unsuccessful visit -> must remain UNVISITED
        v_unsucc = Visit.objects.create(
            contact=self.c_only_unsucc, template=self.tpl, owner=self.admin, date=d,
            status='finished', approval_status='approved', is_successful=False,
            outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL,
            questionnaire_answers={str(self.q_outcome.id): 'unsuccessful'},
        )
        # Attach a field expense to the unsuccessful visit -> expenses MUST still include it!
        VisitExpense.objects.create(visit=v_unsucc, amount=Decimal('150.00'), notes='انتقالات')

        # 2. Customer with 1 unsuccessful + 1 successful -> VISITED (1 counted visit, 1 unsuccessful)
        Visit.objects.create(
            contact=self.c_mixed, template=self.tpl, owner=self.admin, date=d,
            status='finished', approval_status='approved', is_successful=False,
            outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL,
            questionnaire_answers={str(self.q_outcome.id): 'unsuccessful'},
        )
        v_succ = Visit.objects.create(
            contact=self.c_mixed, template=self.tpl, owner=self.admin, date=d,
            status='finished', approval_status='approved', is_successful=True,
            ended_at=timezone.now(),
            outcome_eligibility=ELIGIBILITY_COUNTED,
            questionnaire_answers={str(self.q_outcome.id): 'successful'},
        )

        # 3. Historical visits with empty questionnaire_answers:
        #    - historical is_successful=False -> outcome_eligibility='unsuccessful' (excluded)
        #    - historical is_successful=True  -> outcome_eligibility='unknown' (counted)
        Visit.objects.create(
            contact=self.c_hist_legacy, template=self.tpl, owner=self.admin, date=d,
            status='finished', approval_status='approved', is_successful=False,
            outcome_eligibility=ELIGIBILITY_UNSUCCESSFUL, questionnaire_answers={},
        )
        Visit.objects.create(
            contact=self.c_hist_legacy, template=self.tpl, owner=self.admin, date=d,
            status='finished', approval_status='approved', is_successful=True,
            outcome_eligibility=ELIGIBILITY_UNKNOWN, questionnaire_answers={},
        )

        rf_factory = RequestFactory()
        req = rf_factory.get('/performance/overview/', {'period': 'custom', 'start_date': '2026-07-01', 'end_date': '2026-07-31'})
        req.user = self.admin
        rf = resolve_performance_filters(req)
        bundle = VisitAnalyticsService.get_analytics_bundle(self.admin, rf)

        # Counted visits: v_succ (1) + historical unknown (1) = 2
        self.assertEqual(bundle['total_completed_visits'], 2)
        # Separate Unsuccessful Finished Visits: v_unsucc (1) + mixed unsucc (1) + historical unsucc (1) = 3
        self.assertEqual(bundle['unsuccessful_finished_visits'], 3)
        # Visited accounts: c_mixed + c_hist_legacy = 2 (c_only_unsucc is UNVISITED!)
        self.assertEqual(bundle['accounts_summary']['eligible_accounts'], 3)
        self.assertEqual(bundle['accounts_summary']['visited_accounts'], 2)
        self.assertEqual(bundle['accounts_summary']['unvisited_accounts'], 1)

        # Expenses include the 150.00 spent on the unsuccessful visit
        perf_data = get_performance_overview_data(
            self.admin, date(2026, 7, 1), date(2026, 7, 31), date(2026, 6, 1), date(2026, 6, 30), filters=rf
        )
        self.assertEqual(perf_data['current']['expenses_total'], Decimal('150.00'))

        # Editing finished visit answer from successful -> unsuccessful updates outcome_eligibility immediately
        update_visit_questionnaire_answers(
            v_succ, self.admin, {f'question_{self.q_outcome.id}': 'unsuccessful'}
        )
        v_succ.refresh_from_db()
        self.assertEqual(v_succ.outcome_eligibility, ELIGIBILITY_UNSUCCESSFUL)
        self.assertFalse(v_succ.is_successful)

        bundle_after = VisitAnalyticsService.get_analytics_bundle(self.admin, rf)
        self.assertEqual(bundle_after['total_completed_visits'], 1)
        self.assertEqual(bundle_after['unsuccessful_finished_visits'], 4)
        self.assertEqual(bundle_after['accounts_summary']['visited_accounts'], 1)

        # Operational visit list still shows ALL finished visits (including unsuccessful)
        c = Client()
        c.force_login(self.admin)
        res_ops = c.get(reverse('visits_list') + '?date_from=2026-07-01&date_to=2026-07-31')
        self.assertEqual(res_ops.status_code, 200)
        self.assertEqual(len(res_ops.context['visits']), 5)

        # Performance overview renders the separate unsuccessful finished visits label
        res_perf = c.get(reverse('performance_overview') + '?period=custom&start_date=2026-07-01&end_date=2026-07-31')
        self.assertEqual(res_perf.status_code, 200)
        self.assertIn('المنتهية غير الناجحة', res_perf.content.decode('utf-8'))
