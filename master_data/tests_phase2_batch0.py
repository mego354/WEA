"""
Phase 2 — Batch 0 Verification Suite:
- SYS-01 / BONUS-01: VisitTemplateQuestion option normalization & safe rendering + 500.html
- SYS-18 / BONUS-04: Zero HTML/script/csrf_token leakage inside {% block title %} across all templates
- BONUS-02: General Ledger DataScope enforcement (Statements, Exports, COA, Manual Journals, Fiscal Periods)
- BONUS-03: HR Attendance/Payroll report section permission gating, scope filters, and approved-only runs
- SYS-17: Storage settings status badge accurately distinguishes cloud vs local_protected vs local_dev
- SYS-19: CurrentRequestMiddleware + AuditLogService IP/UA capture & TRUST_X_FORWARDED_FOR anti-spoofing
"""

import re
from datetime import date, time
from decimal import Decimal
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.middleware import get_current_request
from accounts.models import Role, RoleModuleScope, SecurityAuditLog
from accounts.services import AuditLogService
from accounting.models import Account, JournalEntry
from accounting.posting_service import AccountingPostingService, AccountingSeedService
from activities.models import Visit, VisitTemplate, VisitTemplateQuestion, normalize_question_options
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from hr.models import (
    Administration,
    AttendanceRecord,
    CompanyBranch,
    Department,
    Employee,
    PayrollEntry,
    PayrollRun,
)
from inventory.models import InventoryStock, Warehouse
from inventory.services import ProductTransferService
from master_data.industry_presets import apply_industry_preset
from master_data.models import Area
from reports.section_registry import execute_section

User = get_user_model()


class Batch0VisitTemplateAnd500Tests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b0_admin', email='b0_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )
        self.gov = Area.objects.create(name='القاهرة', code='B0-CAI')
        self.brick = Area.objects.create(name='مدينة نصر', code='B0-NSR', parent=self.gov)
        self.customer = Contact.objects.create(
            name='عميل اختبار زيارة',
            is_customer=True,
            status='customer',
            area=self.gov,
            brick=self.brick,
        )

    def test_normalize_question_options_all_formats(self):
        self.assertEqual(
            normalize_question_options(['زيارة ناجحة', 'زيارة غير ناجحة']),
            [
                {'value': 'زيارة ناجحة', 'text_ar': 'زيارة ناجحة', 'text_en': ''},
                {'value': 'زيارة غير ناجحة', 'text_ar': 'زيارة غير ناجحة', 'text_en': ''},
            ],
        )
        self.assertEqual(
            normalize_question_options([{'value': 'successful', 'label': 'زيارة ناجحة'}]),
            [{'value': 'successful', 'text_ar': 'زيارة ناجحة', 'text_en': ''}],
        )
        self.assertEqual(
            normalize_question_options([{'value': 'x', 'text_ar': 'س', 'text_en': 'X'}]),
            [{'value': 'x', 'text_ar': 'س', 'text_en': 'X'}],
        )
        self.assertEqual(normalize_question_options(None), [])
        self.assertEqual(normalize_question_options('bad-string'), [])
        # Booleans must NOT be coerced into numeric strings
        self.assertEqual(
            normalize_question_options([True, False, 42, 'نعم']),
            [
                {'value': '42', 'text_ar': '42', 'text_en': ''},
                {'value': 'نعم', 'text_ar': 'نعم', 'text_en': ''},
            ],
        )

    def test_visit_detail_renders_with_legacy_bare_strings_and_label_dicts(self):
        self.client.force_login(self.admin)
        tpl = VisitTemplate.objects.create(
            name='b0_legacy_tpl',
            display_name_ar='نموذج اختبار الخيارات',
            active=True,
        )
        q1 = VisitTemplateQuestion.objects.create(
            template=tpl,
            text_ar='نتيجة الزيارة',
            question_type='single_choice',
            options=[{'value': 'successful', 'label': 'زيارة ناجحة'}, {'value': 'unsuccessful', 'label': 'زيارة غير ناجحة'}],
            stage='end_only',
            order=1,
            system_key='visit_outcome',
        )
        # save() canonicalized options automatically
        q1.refresh_from_db()
        self.assertEqual(q1.options[0]['text_ar'], 'زيارة ناجحة')

        q2 = VisitTemplateQuestion.objects.create(
            template=tpl,
            text_ar='خيارات متعددة قديمة',
            question_type='multiple_choice',
            options=['خيار أ', 'خيار ب'],
            stage='end_only',
            order=2,
        )
        # Simulate pre-existing legacy DB rows bypassing model save()
        VisitTemplateQuestion.objects.filter(pk=q2.pk).update(options=['خيار أ', 'خيار ب'])
        q2.refresh_from_db()
        self.assertEqual(q2.options, ['خيار أ', 'خيار ب'])
        self.assertEqual(q2.normalized_options[0]['text_ar'], 'خيار أ')

        for st in ('planned', 'started', 'finished'):
            v = Visit.objects.create(
                contact=self.customer,
                owner=self.admin,
                template=tpl,
                date=timezone.localdate(),
                status=st,
                started_at=timezone.now() if st in ('started', 'finished') else None,
                ended_at=timezone.now() if st == 'finished' else None,
                questionnaire_answers={str(q1.id): 'successful', str(q2.id): ['خيار أ']},
            )
            res = self.client.get(reverse('visit_detail', args=[v.pk]))
            self.assertEqual(res.status_code, 200, f"Failed rendering visit_detail in status={st}")
            self.assertContains(res, 'زيارة ناجحة')
            self.assertContains(res, 'خيار أ')
            # Close started visit so next iteration doesn't violate single-open-visit unique constraint
            if st == 'started':
                v.status = 'finished'
                v.ended_at = timezone.now()
                v.save()

    def test_industry_preset_creates_canonical_text_ar_options(self):
        apply_industry_preset('general_wholesale')
        q = VisitTemplateQuestion.objects.filter(system_key='visit_outcome').first()
        self.assertIsNotNone(q)
        self.assertTrue(all('text_ar' in o and o['text_ar'] for o in q.options))

    def test_branded_500_template_exists_and_renders(self):
        from django.template.loader import render_to_string
        html = render_to_string('500.html', {})
        self.assertIn('dir="rtl"', html)
        self.assertIn('500', html)

    def test_residual_questionnaire_pages_and_templates_api_handle_legacy_and_canonical_options(self):
        """REV-P1-03: preview, template edit, agenda start modal, visit create & API never 500 or render [object Object]."""
        self.client.force_login(self.admin)
        tpl = VisitTemplate.objects.create(
            name='b0_p103_tpl',
            display_name_ar='نموذج اختبار شامل',
            active=True,
        )
        q_start_single = VisitTemplateQuestion.objects.create(
            template=tpl,
            text_ar='نوع الزيارة المبدئي',
            question_type='single_choice',
            options=[{'value': 'direct', 'text_ar': 'زيارة مباشرة'}, {'value': 'follow', 'text_ar': 'متابعة'}],
            stage='start_only',
            order=1,
        )
        q_start_multi = VisitTemplateQuestion.objects.create(
            template=tpl,
            text_ar='أهداف البدء',
            question_type='multiple_choice',
            options=['هدف أول', 'هدف ثاني'],
            stage='start_only',
            order=2,
        )
        q_end = VisitTemplateQuestion.objects.create(
            template=tpl,
            text_ar='نتيجة الزيارة',
            question_type='single_choice',
            options=[{'value': 'successful', 'label': 'زيارة ناجحة'}],
            stage='end_only',
            order=3,
            system_key='visit_outcome',
        )
        # Force raw legacy bare-string options in DB bypassing save()
        VisitTemplateQuestion.objects.filter(pk=q_start_multi.pk).update(options=['هدف أول', 'هدف ثاني'])
        VisitTemplateQuestion.objects.filter(pk=q_end.pk).update(options=[{'value': 'successful', 'label': 'زيارة ناجحة'}])

        # 1. Template preview
        res_prev = self.client.get(reverse('visit_template_preview', args=[tpl.pk]))
        self.assertEqual(res_prev.status_code, 200)
        self.assertContains(res_prev, 'زيارة مباشرة')
        self.assertContains(res_prev, 'هدف أول')
        self.assertContains(res_prev, 'زيارة ناجحة')
        self.assertNotContains(res_prev, '[object Object]')

        # 2. Template edit
        res_edit = self.client.get(reverse('visit_template_edit', args=[tpl.pk]))
        self.assertEqual(res_edit.status_code, 200)
        self.assertContains(res_edit, 'زيارة مباشرة')
        self.assertContains(res_edit, 'هدف أول')
        self.assertContains(res_edit, 'زيارة ناجحة')

        # 3. Agenda start-visit modal (_agenda_visit_card)
        Visit.objects.create(
            contact=self.customer,
            owner=self.admin,
            template=tpl,
            date=timezone.localdate(),
            status='planned',
            approval_status='approved',
        )
        res_agenda = self.client.get(reverse('agenda'))
        self.assertEqual(res_agenda.status_code, 200)
        self.assertContains(res_agenda, 'زيارة مباشرة')
        self.assertContains(res_agenda, 'هدف أول')

        # 4. Dynamic templates API returns normalized option dicts (with value + text_ar)
        res_api = self.client.get(reverse('visit_templates_api'), {'contact_id': self.customer.pk})
        self.assertEqual(res_api.status_code, 200)
        payload = res_api.json()
        tpl_row = next((t for t in payload['templates'] if t['id'] == tpl.pk), None)
        self.assertIsNotNone(tpl_row)
        start_qs = {q['id']: q for q in tpl_row['questions'] if q['stage'] == 'start_only'}
        self.assertEqual(start_qs[q_start_single.id]['options'][0]['value'], 'direct')
        self.assertEqual(start_qs[q_start_single.id]['options'][0]['text_ar'], 'زيارة مباشرة')
        self.assertEqual(start_qs[q_start_multi.id]['options'][0]['value'], 'هدف أول')
        self.assertEqual(start_qs[q_start_multi.id]['options'][0]['text_ar'], 'هدف أول')

        # 5. Visit create template JS reads opt.value / opt.text_ar safely (never String(opt))
        res_create = self.client.get(reverse('visit_create'))
        self.assertEqual(res_create.status_code, 200)
        create_html = res_create.content.decode('utf-8')
        self.assertIn("opt.text_ar", create_html)
        self.assertNotIn("String(opt)", create_html)


class Batch0TemplateTitleSanityTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b0_tpl_admin', email='b0_tpl_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )

    def test_zero_templates_leak_html_or_scripts_inside_block_title(self):
        templates_root = Path(settings.BASE_DIR) / 'templates'
        title_block_re = re.compile(r'\{%\s*block\s+title\s*%\}(.*?)\{%\s*endblock(?:\s+title)?\s*%\}', re.DOTALL)
        forbidden_re = re.compile(r'<\s*[a-zA-Z]|csrf_token', re.IGNORECASE)
        offenders = []
        for html_file in sorted(templates_root.rglob('*.html')):
            text = html_file.read_text(encoding='utf-8')
            for match in title_block_re.finditer(text):
                body = match.group(1)
                if forbidden_re.search(body):
                    offenders.append(str(html_file.relative_to(templates_root)))
        self.assertEqual(offenders, [], f"Templates leaking HTML/scripts inside block title: {offenders}")

        # Verify scanner catches the original multiline modal/script/csrf_token leakage regression
        synthetic_bad = (
            "{% block title %}عنوان\n"
            "<div id=\"modal\"><form>{% csrf_token %}</form></div>\n"
            "<script>alert(1)</script>\n"
            "{% endblock %}"
        )
        m = title_block_re.search(synthetic_bad)
        self.assertIsNotNone(m)
        self.assertIsNotNone(forbidden_re.search(m.group(1)))

    def test_hr_advances_and_payroll_detail_have_clean_title_tag(self):
        self.client.force_login(self.admin)
        res_adv = self.client.get(reverse('hr_advances_list'))
        self.assertEqual(res_adv.status_code, 200)
        head_match = re.search(r'<title>(.*?)</title>', res_adv.content.decode('utf-8'), re.DOTALL)
        self.assertIsNotNone(head_match)
        self.assertNotIn('<div', head_match.group(1))
        self.assertNotIn('<script', head_match.group(1))

        prun = PayrollRun.objects.create(
            run_code='PAY-B0-2026-11',
            year=2026,
            month=11,
            period_start=date(2026, 11, 1),
            period_end=date(2026, 11, 30),
            status='draft',
            created_by=self.admin,
        )
        res_pr = self.client.get(reverse('hr_payroll_detail', args=[prun.pk]))
        self.assertEqual(res_pr.status_code, 200)
        head_match_pr = re.search(r'<title>(.*?)</title>', res_pr.content.decode('utf-8'), re.DOTALL)
        self.assertIsNotNone(head_match_pr)
        self.assertNotIn('<div', head_match_pr.group(1))
        self.assertNotIn('csrfmiddlewaretoken', head_match_pr.group(1))


class Batch0GeneralLedgerDataScopeTests(TestCase):
    def setUp(self):
        AccountingSeedService.ensure_chart_of_accounts(force=True)
        self.gov_a = Area.objects.create(name='القاهرة', code='B0-GL-CAI')
        self.gov_b = Area.objects.create(name='الإسكندرية', code='B0-GL-ALX')
        self.brick_a = Area.objects.create(name='المعادي', code='B0-GL-MAD', parent=self.gov_a)
        self.brick_b = Area.objects.create(name='سموحة', code='B0-GL-SMH', parent=self.gov_b)
        self.contact_a = Contact.objects.create(name='عميل القاهرة', is_customer=True, status='customer', area=self.gov_a, brick=self.brick_a)
        self.contact_b = Contact.objects.create(name='عميل الإسكندرية', is_customer=True, status='customer', area=self.gov_b, brick=self.brick_b)

        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b0_gl_admin', email='b0_gl_admin@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )

        # Role with ALL accounting permissions but AREA scope (must NOT see company-wide GL statements/COA/periods)
        self.area_acc_role = Role.objects.create(name='b0_area_accounting_role', is_super=False)
        RoleModuleScope.objects.create(role=self.area_acc_role, module='accounting', view_scope='area', manage_scope='area')
        RoleModuleScope.objects.create(role=self.area_acc_role, module='contacts', view_scope='area', manage_scope='area')
        for code in (
            'module:accounting', 'accounting:reports/view', 'accounting:reports/export',
            'accounting:cashflow/view', 'accounting:accounts/view', 'accounting:accounts/manage',
            'accounting:journals/list', 'accounting:journals/create', 'accounting:journals/reverse',
            'accounting:periods/view', 'accounting:periods/manage',
        ):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                self.area_acc_role.permissions.add(p)

        self.area_user = User.objects.create_user(
            username='b0_area_acc', email='b0_area_acc@example.com', password='Password123!',
            role=self.area_acc_role,
        )
        self.area_user.assigned_areas.add(self.gov_a)

        # Role with ALL scope (authorized accountant)
        self.all_acc_role = Role.objects.create(name='b0_all_accounting_role', is_super=False)
        RoleModuleScope.objects.create(role=self.all_acc_role, module='accounting', view_scope='all', manage_scope='all')
        for code in (
            'module:accounting', 'accounting:reports/view', 'accounting:reports/export',
            'accounting:cashflow/view', 'accounting:accounts/view', 'accounting:accounts/manage',
            'accounting:journals/list', 'accounting:journals/create', 'accounting:journals/reverse',
            'accounting:periods/view', 'accounting:periods/manage',
        ):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                self.all_acc_role.permissions.add(p)
        self.all_user = User.objects.create_user(
            username='b0_all_acc', email='b0_all_acc@example.com', password='Password123!',
            role=self.all_acc_role,
        )

        # Cashflow-only role with ALL scope (for testing export PermissionDenied -> 403)
        self.cf_role = Role.objects.create(name='b0_cf_export_role', is_super=False)
        RoleModuleScope.objects.create(role=self.cf_role, module='accounting', view_scope='all', manage_scope='own')
        for code in ('module:accounting', 'accounting:cashflow/view', 'accounting:reports/export'):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                self.cf_role.permissions.add(p)
        self.cf_user = User.objects.create_user(
            username='b0_cf_exp', email='b0_cf_exp@example.com', password='Password123!',
            role=self.cf_role,
        )

        self.acc_dr = Account.objects.get(code='6100')
        self.acc_cr = Account.objects.get(code='3100')
        self.admin_je = AccountingPostingService.post_journal_entry(
            entry_date=timezone.localdate(),
            description='قيد مدير النظام',
            lines_data=[
                {'account': self.acc_dr, 'debit': Decimal('250.00'), 'credit': Decimal('0.00')},
                {'account': self.acc_cr, 'debit': Decimal('0.00'), 'credit': Decimal('250.00')},
            ],
            user=self.admin,
            source_type='manual',
            as_draft=True,
        )
        self.area_je = AccountingPostingService.post_journal_entry(
            entry_date=timezone.localdate(),
            description='قيد مستخدم المنطقة',
            lines_data=[
                {'account': self.acc_dr, 'debit': Decimal('100.00'), 'credit': Decimal('0.00')},
                {'account': self.acc_cr, 'debit': Decimal('0.00'), 'credit': Decimal('100.00')},
            ],
            user=self.area_user,
            source_type='manual',
            as_draft=True,
        )

    def test_non_all_scope_blocked_from_company_wide_gl_and_other_users_journals(self):
        self.client.force_login(self.area_user)

        for tab in ('trial_balance', 'pnl', 'balance_sheet', 'cash_flow', 'reconciliation', 'account_ledger'):
            res = self.client.get(reverse('accounting_statements') + f'?tab={tab}')
            self.assertEqual(res.status_code, 403, f"AREA-scope user leaked statements tab={tab}")
            res_exp = self.client.get(reverse('accounting_statements_export') + f'?tab={tab}&format=excel')
            self.assertEqual(res_exp.status_code, 403, f"AREA-scope user leaked statements export tab={tab}")

        self.assertEqual(self.client.get(reverse('accounting_accounts_list')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_account_create')).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_periods_list')).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounting_fiscal_year_create'), {'year': '2030'}).status_code, 403)

        # Journals list shows ONLY own journal, never admin's journal
        res_jlist = self.client.get(reverse('accounting_journals_list'))
        self.assertEqual(res_jlist.status_code, 200)
        self.assertContains(res_jlist, self.area_je.entry_number)
        self.assertNotContains(res_jlist, self.admin_je.entry_number)

        # Direct IDOR access to admin's journal MUST return 403
        self.assertEqual(self.client.get(reverse('accounting_journal_detail', args=[self.admin_je.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_journal_pdf', args=[self.admin_je.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_journal_edit', args=[self.admin_je.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounting_journal_post', args=[self.admin_je.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounting_journal_delete', args=[self.admin_je.pk])).status_code, 403)

        # Own journal remains viewable
        self.assertEqual(self.client.get(reverse('accounting_journal_detail', args=[self.area_je.pk])).status_code, 200)

        # REV-P2-04: Non-ALL accounting manage_scope MUST be blocked (403) from creating/editing/posting manual journals
        before_cnt = JournalEntry.objects.count()
        self.assertEqual(self.client.get(reverse('accounting_journal_create')).status_code, 403)
        res_bad = self.client.post(reverse('accounting_journal_create'), {
            'entry_date': timezone.localdate().isoformat(),
            'description': 'محاولة إنشاء قيد بنطاق منطقة',
            'submit_action': 'draft',
            'line_account[]': [str(self.acc_dr.id), str(self.acc_cr.id)],
            'line_debit[]': ['50', '0'],
            'line_credit[]': ['0', '50'],
            'line_description[]': ['مدين', 'دائن'],
            'line_contact[]': [str(self.contact_b.id), ''],
            'line_area[]': [str(self.gov_b.id), ''],
        })
        self.assertEqual(res_bad.status_code, 403)
        self.assertEqual(self.client.get(reverse('accounting_journal_edit', args=[self.area_je.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounting_journal_post', args=[self.area_je.pk])).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounting_journal_delete', args=[self.area_je.pk])).status_code, 403)
        self.assertEqual(JournalEntry.objects.count(), before_cnt)

    def test_gl_view_all_manage_own_hides_manage_actions_and_blocks_post_and_all_acc_area_contacts_rejects_foreign_contact(self):
        """REV-P2-04: view=all + manage=own sees COA/Periods read-only (can_manage=False) & gets 403 on mutations."""
        ro_role = Role.objects.create(name='b0_gl_view_all_manage_own', is_super=False)
        RoleModuleScope.objects.create(role=ro_role, module='accounting', view_scope='all', manage_scope='own')
        for code in (
            'module:accounting', 'accounting:accounts/view', 'accounting:accounts/manage',
            'accounting:periods/view', 'accounting:periods/manage',
            'accounting:journals/list', 'accounting:journals/create',
        ):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                ro_role.permissions.add(p)
        ro_user = User.objects.create_user(username='b0_gl_ro', email='b0_gl_ro@example.com', password='Password123!', role=ro_role)

        self.client.force_login(ro_user)
        res_coa = self.client.get(reverse('accounting_accounts_list'))
        self.assertEqual(res_coa.status_code, 200)
        self.assertFalse(res_coa.context['can_manage'])

        res_per = self.client.get(reverse('accounting_periods_list'))
        self.assertEqual(res_per.status_code, 200)
        self.assertFalse(res_per.context['can_manage'])

        res_jl = self.client.get(reverse('accounting_journals_list'))
        self.assertEqual(res_jl.status_code, 200)
        self.assertFalse(res_jl.context['can_create'])

        self.assertEqual(self.client.get(reverse('accounting_journal_create')).status_code, 403)
        self.assertEqual(self.client.post(reverse('accounting_journal_create'), {'description': 'x'}).status_code, 403)

        # User with accounting manage=ALL but contacts view=AREA cannot tag an out-of-scope contact on a manual journal
        mixed_role = Role.objects.create(name='b0_gl_all_contacts_area', is_super=False)
        RoleModuleScope.objects.create(role=mixed_role, module='accounting', view_scope='all', manage_scope='all')
        RoleModuleScope.objects.create(role=mixed_role, module='contacts', view_scope='area', manage_scope='area')
        for code in ('module:accounting', 'accounting:journals/list', 'accounting:journals/create'):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                mixed_role.permissions.add(p)
        mixed_user = User.objects.create_user(username='b0_gl_mix', email='b0_gl_mix@example.com', password='Password123!', role=mixed_role)
        mixed_user.assigned_areas.add(self.gov_a)

        self.client.force_login(mixed_user)
        before_cnt = JournalEntry.objects.count()
        res_foreign = self.client.post(reverse('accounting_journal_create'), {
            'entry_date': timezone.localdate().isoformat(),
            'description': 'قيد بعميل خارج نطاق جهات الاتصال',
            'submit_action': 'draft',
            'line_account[]': [str(self.acc_dr.id), str(self.acc_cr.id)],
            'line_debit[]': ['50', '0'],
            'line_credit[]': ['0', '50'],
            'line_description[]': ['مدين', 'دائن'],
            'line_contact[]': [str(self.contact_b.id), ''],
            'line_area[]': ['', ''],
        })
        self.assertEqual(res_foreign.status_code, 200)
        self.assertEqual(JournalEntry.objects.count(), before_cnt)

    def test_all_scope_accountant_accesses_gl_and_cashflow_export_403_clean(self):
        self.client.force_login(self.all_user)
        self.assertEqual(self.client.get(reverse('accounting_statements') + '?tab=trial_balance').status_code, 200)
        self.assertEqual(self.client.get(reverse('accounting_accounts_list')).status_code, 200)
        self.assertEqual(self.client.get(reverse('accounting_periods_list')).status_code, 200)

        self.client.force_login(self.cf_user)
        res_cf_denied = self.client.get(reverse('accounting_statements_export') + '?tab=trial_balance&format=excel')
        self.assertEqual(res_cf_denied.status_code, 403)
        res_cf_ok = self.client.get(reverse('accounting_statements_export') + '?tab=cash_flow&format=excel')
        self.assertEqual(res_cf_ok.status_code, 200)


class Batch0HRReportPermissionAndScopeTests(TestCase):
    def setUp(self):
        self.gov_a = Area.objects.create(name='القاهرة', code='B0-HR-CAI')
        self.gov_b = Area.objects.create(name='الجيزة', code='B0-HR-GIZ')
        self.adm = Administration.objects.create(code='ADM-B0', name='الإدارة العامة')
        self.dept_a = Department.objects.create(code='D-A', name='المبيعات', administration=self.adm)
        self.dept_b = Department.objects.create(code='D-B', name='المخازن', administration=self.adm)
        self.br_a = CompanyBranch.objects.create(code='BR-A', name='فرع القاهرة', area=self.gov_a, latitude=Decimal('30.044400'), longitude=Decimal('31.235700'))
        self.br_b = CompanyBranch.objects.create(code='BR-B', name='فرع الجيزة', area=self.gov_b, latitude=Decimal('30.013100'), longitude=Decimal('31.208900'))

        self.att_role = Role.objects.create(name='b0_att_only_role', is_super=False)
        RoleModuleScope.objects.create(role=self.att_role, module='hr', view_scope='all', manage_scope='own')
        for code in ('module:hr', 'hr:attendance/list', 'module:reports', 'reports:hub/view'):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                self.att_role.permissions.add(p)
        self.att_user = User.objects.create_user(username='b0_att_only', email='b0_att@example.com', password='Password123!', role=self.att_role)

        self.pr_role = Role.objects.create(name='b0_pr_view_role', is_super=False)
        RoleModuleScope.objects.create(role=self.pr_role, module='hr', view_scope='all', manage_scope='own')
        for code in ('module:hr', 'hr:attendance/list', 'hr:payroll/view', 'module:reports', 'reports:hub/view'):
            p = Permission.objects.filter(codename=code).order_by('id').first()
            if p:
                self.pr_role.permissions.add(p)
        self.pr_user = User.objects.create_user(username='b0_pr_view', email='b0_pr@example.com', password='Password123!', role=self.pr_role)

        self.emp_a = Employee.objects.create(
            employee_code='EMP-B0A', full_name='موظف القاهرة', department=self.dept_a,
            region=self.gov_a, assigned_branch=self.br_a, basic_salary=Decimal('5000.00'),
        )
        self.emp_b = Employee.objects.create(
            employee_code='EMP-B0B', full_name='موظف الجيزة', department=self.dept_b,
            region=self.gov_b, assigned_branch=self.br_b, basic_salary=Decimal('6000.00'),
        )
        today = timezone.localdate()
        AttendanceRecord.objects.create(employee=self.emp_a, work_date=today, status='present')
        AttendanceRecord.objects.create(employee=self.emp_b, work_date=today, status='late')

        approved_run = PayrollRun.objects.create(
            run_code='PAY-B0-APP', year=today.year, month=today.month,
            period_start=today.replace(day=1), period_end=today, status='approved',
        )
        draft_run = PayrollRun.objects.create(
            run_code='PAY-B0-DRF', year=today.year, month=today.month,
            period_start=today.replace(day=1), period_end=today, status='draft',
        )
        PayrollEntry.objects.create(payroll_run=approved_run, employee=self.emp_a, basic_salary=Decimal('5000.00'), gross_earnings=Decimal('5500.00'), net_salary=Decimal('5200.00'))
        PayrollEntry.objects.create(payroll_run=draft_run, employee=self.emp_a, basic_salary=Decimal('5000.00'), gross_earnings=Decimal('9999.00'), net_salary=Decimal('9999.00'))

    def test_payroll_hidden_without_payroll_perm_and_draft_excluded_with_perm(self):
        today = timezone.localdate()
        rf = {
            'start_date': today.replace(day=1),
            'end_date': today,
            'area_ids': [],
            'brick_ids': [],
            'rep_ids': [],
            'unauthorized_filter': False,
        }
        sec_att = execute_section('hr_attendance_payroll_summary', self.att_user, rf, {})
        col_keys_att = [c['key'] for c in sec_att['columns']]
        self.assertNotIn('gross_payroll', col_keys_att)
        self.assertNotIn('net_payroll', col_keys_att)
        for grp in sec_att['groups']:
            for row in grp['rows']:
                self.assertNotIn('gross_payroll', row)
                self.assertNotIn('net_payroll', row)

        # User with hr:payroll/view sees ONLY approved run (5200), NOT draft run (9999)
        sec_pr = execute_section('hr_attendance_payroll_summary', self.pr_user, rf, {})
        col_keys_pr = [c['key'] for c in sec_pr['columns']]
        self.assertIn('gross_payroll', col_keys_pr)
        self.assertIn('net_payroll', col_keys_pr)
        dept_grp = sec_pr['groups'][0]
        self.assertAlmostEqual(dept_grp['summary_row']['net_payroll'], 5200.0)

        # Area filter scopes employees cleanly
        rf_area = dict(rf, area_ids=[self.gov_a.id])
        sec_area = execute_section('hr_attendance_payroll_summary', self.pr_user, rf_area, {})
        self.assertEqual(sec_area['groups'][0]['summary_row']['employees_count'], 1)


class Batch0StorageBadgeAndAuditMiddlewareTests(TestCase):
    def setUp(self):
        self.super_role, _ = Role.objects.get_or_create(name='superadmin', defaults={'is_super': True})
        self.admin = User.objects.create_user(
            username='b0_ops_admin', email='b0_ops@example.com', password='Password123!',
            role=self.super_role, is_superuser=True, is_staff=True,
        )

    def test_storage_settings_badge_distinguishes_modes(self):
        self.client.force_login(self.admin)
        with override_settings(MEDIA_STORAGE_MODE='local_protected', R2_ENABLED=False, DEBUG=False):
            res = self.client.get(reverse('r2_storage_settings'))
            self.assertEqual(res.status_code, 200)
            self.assertContains(res, 'التخزين المحلي المحمي')
            self.assertNotContains(res, 'وضع التطوير المحلي')

        with override_settings(MEDIA_STORAGE_MODE='local_dev', R2_ENABLED=False, DEBUG=True):
            res_dev = self.client.get(reverse('r2_storage_settings'))
            self.assertEqual(res_dev.status_code, 200)
            self.assertContains(res_dev, 'وضع التطوير المحلي')

        with override_settings(MEDIA_STORAGE_MODE='r2', R2_ENABLED=True, DEBUG=False):
            res_r2 = self.client.get(reverse('r2_storage_settings'))
            self.assertEqual(res_r2.status_code, 200)
            self.assertContains(res_r2, 'Cloudflare R2 مفعل')

        with override_settings(MEDIA_STORAGE_MODE='s3', R2_ENABLED=True, DEBUG=False):
            res_s3 = self.client.get(reverse('r2_storage_settings'))
            self.assertEqual(res_s3.status_code, 200)
            self.assertContains(res_s3, 'التخزين السحابي S3 مفعل')

    def test_audit_log_captures_ip_and_ua_via_middleware_and_blocks_spoofed_xff(self):
        self.client.force_login(self.admin)
        # Set up inventory transfer prerequisites
        cat = ProductCategory.objects.create(name='عام', code='GEN-B0')
        prod = Product.objects.create(name='صنف اختبار تدقيق', sku_code='SKU-B0-01', category=cat, retail_price=Decimal('100.00'))
        wh_src = Warehouse.objects.create(name='مخزن مصدر B0', code='WH-B0-SRC', is_main=True, is_active=True)
        wh_dst = Warehouse.objects.create(name='مخزن وجهة B0', code='WH-B0-DST', is_active=True)
        InventoryStock.objects.create(warehouse=wh_src, product=prod, qty_on_hand=Decimal('20.00'), product_cost=Decimal('50.00'))

        # 1. With TRUST_X_FORWARDED_FOR=False, spoofed XFF is ignored and REMOTE_ADDR is recorded
        with override_settings(TRUST_X_FORWARDED_FOR=False):
            res = self.client.post(
                reverse('product_transfer_create'),
                {
                    'source_warehouse': str(wh_src.id),
                    'destination_warehouse': str(wh_dst.id),
                    'products[]': [str(prod.id)],
                    'quantities[]': ['5'],
                    'notes': 'اختبار تدقيق IP',
                },
                REMOTE_ADDR='203.0.113.42',
                HTTP_X_FORWARDED_FOR='198.51.100.9',
                HTTP_USER_AGENT='AccurraQA/2.0',
            )
            self.assertEqual(res.status_code, 302)
            log = SecurityAuditLog.objects.filter(action_type='TRANSFER_REQUEST_EXECUTED').order_by('-id').first()
            self.assertIsNotNone(log)
            self.assertEqual(log.ip_address, '203.0.113.42')
            self.assertEqual(log.user_agent, 'AccurraQA/2.0')

        # 2. Request context was cleaned up immediately after request finished
        self.assertIsNone(get_current_request())

        # 3. REV-P1-01: Right-side TRUSTED_PROXY_COUNT extraction prevents leftmost XFF spoofing
        rf = RequestFactory()
        # Case A — One trusted proxy (Nginx $proxy_add_x_forwarded_for): spoofed leftmost 1.2.3.4 ignored
        req_a = rf.get('/', REMOTE_ADDR='127.0.0.1', HTTP_X_FORWARDED_FOR='1.2.3.4, 203.0.113.99')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=1):
            self.assertEqual(AuditLogService.get_client_ip(req_a), '203.0.113.99')

        # Case B — Two trusted proxies (e.g. CDN -> Nginx -> Gunicorn)
        req_b = rf.get('/', REMOTE_ADDR='127.0.0.1', HTTP_X_FORWARDED_FOR='1.2.3.4, 203.0.113.99, 10.0.0.1')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=2):
            self.assertEqual(AuditLogService.get_client_ip(req_b), '203.0.113.99')

        # IPv6 support
        req_v6 = rf.get('/', REMOTE_ADDR='::1', HTTP_X_FORWARDED_FOR='2001:db8::1, 2001:db8::2')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=1):
            self.assertEqual(AuditLogService.get_client_ip(req_v6), '2001:db8::2')

        # Missing / empty / invalid XFF & invalid hop counts fall back safely to REMOTE_ADDR
        req_empty = rf.get('/', REMOTE_ADDR='198.51.100.7', HTTP_X_FORWARDED_FOR='   ')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=1):
            self.assertEqual(AuditLogService.get_client_ip(req_empty), '198.51.100.7')

        req_invalid = rf.get('/', REMOTE_ADDR='198.51.100.7', HTTP_X_FORWARDED_FOR='not-an-ip, bad!!ip')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=1):
            self.assertEqual(AuditLogService.get_client_ip(req_invalid), '198.51.100.7')

        for bad_hops in (0, -1, 'invalid', True):
            with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=bad_hops):
                self.assertEqual(AuditLogService.get_client_ip(req_a), '127.0.0.1')

        # HTTP_X_REAL_IP trusted ONLY when TRUSTED_PROXY_COUNT == 1 and XFF absent
        req_real = rf.get('/', REMOTE_ADDR='127.0.0.1', HTTP_X_REAL_IP='203.0.113.55')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=1):
            self.assertEqual(AuditLogService.get_client_ip(req_real), '203.0.113.55')
        with override_settings(TRUST_X_FORWARDED_FOR=True, TRUSTED_PROXY_COUNT=2):
            self.assertEqual(AuditLogService.get_client_ip(req_real), '127.0.0.1')
        with override_settings(TRUST_X_FORWARDED_FOR=False, TRUSTED_PROXY_COUNT=1):
            self.assertEqual(AuditLogService.get_client_ip(req_real), '127.0.0.1')

        # Missing REMOTE_ADDR returns None cleanly
        req_no_ip = rf.get('/')
        req_no_ip.META.pop('REMOTE_ADDR', None)
        with override_settings(TRUST_X_FORWARDED_FOR=False):
            self.assertIsNone(AuditLogService.get_client_ip(req_no_ip))

        # Middleware cleans ContextVar even when inner view raises an exception
        from accounts.middleware import CurrentRequestMiddleware

        def _boom(_req):
            self.assertIsNotNone(get_current_request())
            raise RuntimeError('simulated view crash')

        mw = CurrentRequestMiddleware(_boom)
        with self.assertRaises(RuntimeError):
            mw(req_a)
        self.assertIsNone(get_current_request())

        # 4. Direct CLI / background AuditLogService.log() without active request records None IP cleanly
        cli_log = AuditLogService.log(action_type='CLI_TEST_EVENT', module='accounts', actor=self.admin, description='CLI check')
        self.assertIsNotNone(cli_log)
        self.assertIsNone(cli_log.ip_address)
        self.assertEqual(cli_log.user_agent, '')
