import calendar
from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Max
from django.utils import timezone

from accounts.services import AuditLogService
from accounting.models import (
    Account,
    AccountingSettings,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalEntryLine,
)

TWO_DP = Decimal('0.01')


def _q2(val) -> Decimal:
    return Decimal(str(val or '0')).quantize(TWO_DP, rounding=ROUND_HALF_UP)


def _normalize_date(val) -> date:
    if val is None or val == '':
        return timezone.localdate()
    if isinstance(val, str):
        return date.fromisoformat(val.strip()[:10])
    if hasattr(val, 'date'):
        return val.date()
    return val


DEFAULT_WEA_COA = [
    # (code, name_ar, name_en, account_type, normal_balance, parent_code, is_control, is_system, allow_manual)
    ('1000', 'الأصول', 'Assets', 'asset', 'debit', None, False, True, False),
    ('1100', 'النقدية والبنوك والعهد', 'Cash, Banks & Custody', 'asset', 'debit', '1000', False, True, False),
    ('1110', 'الخزن النقدية', 'Cash Vaults', 'asset', 'debit', '1100', True, True, False),
    ('1120', 'الحسابات البنكية والمحافظ الإلكترونية', 'Bank & E-Wallet Accounts', 'asset', 'debit', '1100', True, True, False),
    ('1130', 'عهدة تحصيلات المناديب', 'Rep Collection Custody', 'asset', 'debit', '1100', True, True, False),
    ('1200', 'العملاء (المدينون)', 'Accounts Receivable', 'asset', 'debit', '1000', True, True, False),
    ('1300', 'المخزون السلعي والتعبئة', 'Inventory', 'asset', 'debit', '1000', True, True, False),
    ('1400', 'سلف وقروض العاملين', 'Employee Advances & Loans', 'asset', 'debit', '1000', True, True, False),

    ('2000', 'الالتزامات', 'Liabilities', 'liability', 'credit', None, False, True, False),
    ('2100', 'الموردون (الدائنون)', 'Accounts Payable', 'liability', 'credit', '2000', True, True, False),
    ('2200', 'مرتبات وأجور مستحقة', 'Salaries Payable', 'liability', 'credit', '2000', True, True, False),
    ('2210', 'تأمينات اجتماعية وطبية مستحقة', 'Social & Medical Insurance Payable', 'liability', 'credit', '2000', False, True, True),
    ('2220', 'ضرائب مستحقة', 'Taxes Payable', 'liability', 'credit', '2000', False, True, True),
    ('2300', 'مصروفات مستحقة', 'Accrued Expenses', 'liability', 'credit', '2000', False, True, True),

    ('3000', 'حقوق الملكية', 'Equity', 'equity', 'credit', None, False, True, False),
    ('3100', 'رأس المال المدفوع', 'Paid-in Capital', 'equity', 'credit', '3000', False, True, True),
    ('3200', 'الأرباح المرحلة', 'Retained Earnings', 'equity', 'credit', '3000', False, True, True),
    ('3300', 'حساب أرصدة افتتاحية', 'Opening Balance Equity', 'equity', 'credit', '3000', False, True, True),
    ('3400', 'جاري الشركاء والمسحوبات', 'Owner Current / Drawings', 'equity', 'credit', '3000', False, True, True),

    ('4000', 'الإيرادات', 'Revenues', 'revenue', 'credit', None, False, True, False),
    ('4100', 'إيرادات المبيعات', 'Sales Revenue', 'revenue', 'credit', '4000', False, True, False),
    ('4110', 'مرتجعات ومسموحات المبيعات', 'Sales Returns & Allowances', 'revenue', 'debit', '4000', False, True, False),
    ('4200', 'إيرادات أخرى', 'Other Revenues', 'revenue', 'credit', '4000', False, True, True),

    ('5000', 'تكلفة المبيعات والتصنيع', 'Cost of Sales & Manufacturing', 'expense', 'debit', None, False, True, False),
    ('5100', 'تكلفة البضاعة المباعة (COGS)', 'Cost of Goods Sold', 'expense', 'debit', '5000', False, True, False),
    ('5200', 'تكاليف تصنيع وتعبئة', 'Manufacturing & Packaging Costs', 'expense', 'debit', '5000', False, True, True),
    ('5300', 'فروق وتسويات المخزون والتوالف', 'Inventory Adjustments & Shrinkage', 'expense', 'debit', '5000', False, True, True),

    ('6000', 'المصروفات التشغيلية', 'Operating Expenses', 'expense', 'debit', None, False, True, False),
    ('6100', 'مرتبات وحوافز', 'Salaries & Incentives', 'expense', 'debit', '6000', False, True, True),
    ('6200', 'مصروفات إدارية', 'Administrative Expenses', 'expense', 'debit', '6000', False, True, True),
    ('6250', 'مصروفات مكتبية', 'Office Expenses', 'expense', 'debit', '6000', False, True, True),
    ('6300', 'مصروفات الحسابات والضرائب', 'Taxes & Accountant Expense', 'expense', 'debit', '6000', False, True, True),
    ('6400', 'مصروفات نقل وتوزيع', 'Transportation & Distribution Expenses', 'expense', 'debit', '6000', False, True, True),
    ('6500', 'مصروفات الدعاية', 'Promotional Expenses', 'expense', 'debit', '6000', False, True, True),
    ('6600', 'مصروفات التسويق', 'Marketing Expenses', 'expense', 'debit', '6000', False, True, True),
    ('6700', 'رسوم تسجيل وترخيص', 'Regulatory Fees', 'expense', 'debit', '6000', False, True, True),
    ('6800', 'تسويات الحسابات والديون المعدومة', 'Bad Debt & Account Settlements', 'expense', 'debit', '6000', False, True, True),
]

EXPENSE_TYPE_SEED_MAP = [
    # (name_ar, name_en, account_code, display_order)
    ('مرتبات حوافز', 'Salaries & Incentives', '6100', 1),
    ('مصروفات إدارية', 'Administrative Expenses', '6200', 2),
    ('مصروفات مكتبية', 'Office Expenses', '6250', 3),
    ('مصروفات الحسابات والضرائب', 'Taxes & Accountant Expense', '6300', 4),
    ('تكاليف تصنيع', 'Manufacturing Costs', '5200', 5),
    ('مصروفات نقل وتوزيع', 'Transportation & Distribution Expenses', '6400', 6),
    ('مصروفات الدعاية', 'Promotional Expenses', '6500', 7),
    ('مصروفات التسويق', 'Marketing Expenses', '6600', 8),
    ('رسوم تسجيل وترخيص', 'Regulatory Fees', '6700', 9),
]


class AccountingSeedService:
    @classmethod
    def ensure_chart_of_accounts(cls, force: bool = False):
        """Idempotently seeds WEA Chart of Accounts, AccountingSettings, ExpenseType mappings, and FiscalYear.
        Uses a fast read-only short-circuit when already seeded so HTTP GET requests never open write transactions.
        """
        cur_year = timezone.localdate().year
        if not force:
            if (
                Account.objects.count() >= len(DEFAULT_WEA_COA)
                and AccountingSettings.objects.filter(pk=1, ar_account__isnull=False).exists()
                and FiscalYear.objects.filter(name=str(cur_year)).exists()
            ):
                return {a.code: a for a in Account.objects.all()}

        with transaction.atomic():
            return cls._seed_chart_of_accounts_atomic()

    @classmethod
    def _seed_chart_of_accounts_atomic(cls):
        acc_by_code = {}
        for code, name_ar, name_en, acc_type, normal_bal, parent_code, is_ctrl, is_sys, allow_manual in DEFAULT_WEA_COA:
            parent_obj = acc_by_code.get(parent_code) if parent_code else None
            acc, _ = Account.objects.get_or_create(
                code=code,
                defaults={
                    'name': name_ar,
                    'name_en': name_en,
                    'account_type': acc_type,
                    'normal_balance': normal_bal,
                    'parent': parent_obj,
                    'is_control_account': is_ctrl,
                    'is_system': is_sys,
                    'allow_manual_posting': allow_manual,
                    'is_active': True,
                },
            )
            acc_by_code[code] = acc

        settings_obj = AccountingSettings.get_settings()
        mapping_fields = {
            'ar_account': '1200',
            'ap_account': '2100',
            'inventory_account': '1300',
            'sales_revenue_account': '4100',
            'sales_returns_account': '4110',
            'cogs_account': '5100',
            'inventory_adjustment_account': '5300',
            'default_cash_account': '1110',
            'default_bank_account': '1120',
            'rep_custody_account': '1130',
            'salaries_expense_account': '6100',
            'salaries_payable_account': '2200',
            'employee_advances_account': '1400',
            'insurance_payable_account': '2210',
            'mobile_recovery_account': '6200',
            'tax_payable_account': '2220',
            'accrued_expenses_account': '2300',
            'settlement_expense_account': '6800',
            'opening_balance_equity_account': '3300',
            'other_revenue_account': '4200',
        }
        changed = False
        for field_name, code in mapping_fields.items():
            if getattr(settings_obj, f"{field_name}_id") is None and code in acc_by_code:
                setattr(settings_obj, field_name, acc_by_code[code])
                changed = True
        if changed:
            settings_obj.save()

        # Sync master_data.ExpenseType (clean trailing whitespace & ensure all 9 WEA categories exist)
        from master_data.models import ExpenseType
        for et in ExpenseType.objects.all():
            cleaned = (et.name or '').replace('\xa0', ' ').strip()
            if cleaned != et.name:
                et.name = cleaned
                et.save(update_fields=['name'])

        for name_ar, name_en, acc_code, order_num in EXPENSE_TYPE_SEED_MAP:
            acc = acc_by_code.get(acc_code)
            existing = ExpenseType.objects.filter(name=name_ar).first()
            if existing:
                upd = []
                if not existing.name_en:
                    existing.name_en = name_en
                    upd.append('name_en')
                if not existing.gl_account_id and acc:
                    existing.gl_account = acc
                    upd.append('gl_account')
                if existing.display_order == 0:
                    existing.display_order = order_num
                    upd.append('display_order')
                if upd:
                    existing.save(update_fields=upd)
            else:
                ExpenseType.objects.create(
                    name=name_ar,
                    name_en=name_en,
                    category='general',
                    gl_account=acc,
                    display_order=order_num,
                    is_active=True,
                )

        # Backfill NULL-only legacy ExpenseType mappings without overwriting admin settings
        for legacy_name, acc_code in (
            ('بدل انتقال وزيارات', '6400'),
            ('ضيافة وهدايا عينات', '6500'),
        ):
            acc = acc_by_code.get(acc_code)
            if acc:
                ExpenseType.objects.filter(name=legacy_name, gl_account__isnull=True).update(gl_account=acc)

        # Ensure current year and 2027 fiscal years exist
        cur_year = timezone.localdate().year
        for yr in sorted({cur_year, 2027}):
            FiscalPeriodService.ensure_fiscal_year(yr)

        return acc_by_code


class FiscalPeriodService:
    @classmethod
    @transaction.atomic
    def ensure_fiscal_year(cls, year: int) -> FiscalYear:
        fy, created = FiscalYear.objects.get_or_create(
            name=str(year),
            defaults={
                'start_date': date(year, 1, 1),
                'end_date': date(year, 12, 31),
                'is_closed': False,
            },
        )
        for m in range(1, 13):
            last_day = calendar.monthrange(year, m)[1]
            FiscalPeriod.objects.get_or_create(
                year=year,
                month=m,
                defaults={
                    'fiscal_year': fy,
                    'start_date': date(year, m, 1),
                    'end_date': date(year, m, last_day),
                    'status': 'open',
                },
            )
        return fy

    @classmethod
    def get_period_for_date(cls, target_date: date) -> FiscalPeriod:
        target_date = _normalize_date(target_date)
        period = FiscalPeriod.objects.filter(year=target_date.year, month=target_date.month).select_related('fiscal_year').first()
        if not period:
            cls.ensure_fiscal_year(target_date.year)
            period = FiscalPeriod.objects.select_related('fiscal_year').get(year=target_date.year, month=target_date.month)
        return period

    @classmethod
    def assert_period_open(cls, target_date: date) -> FiscalPeriod:
        period = cls.get_period_for_date(target_date)
        if period.status == 'closed' or period.fiscal_year.is_closed:
            raise ValidationError(
                f"الفترة المحاسبية ({period.year}-{period.month:02d}) مغلقة ولا يمكن تسجيل أو تعديل عمليات مالية بها."
            )
        return period

    @classmethod
    @transaction.atomic
    def close_period(cls, period: FiscalPeriod, user, request=None) -> FiscalPeriod:
        period = FiscalPeriod.objects.select_for_update().get(pk=period.pk)
        if period.status == 'closed':
            raise ValidationError("هذه الفترة المحاسبية مغلقة بالفعل.")
        if JournalEntry.objects.filter(fiscal_period=period, status='draft').exists():
            raise ValidationError("لا يمكن إغلاق الفترة لوجود قيود يومية في حالة مسودة. يرجى ترحيلها أو حذفها أولاً.")
        period.status = 'closed'
        period.closed_by = user
        period.closed_at = timezone.now()
        period.save(update_fields=['status', 'closed_by', 'closed_at'])
        AuditLogService.log(
            action_type='FISCAL_PERIOD_CLOSED',
            module='accounting',
            actor=user,
            record_id=period.pk,
            record_name=str(period),
            new_values={'status': 'closed'},
            description=f"إغلاق الفترة المحاسبية {period.year}-{period.month:02d}",
            request=request,
        )
        return period

    @classmethod
    @transaction.atomic
    def reopen_period(cls, period: FiscalPeriod, user, reason='', request=None) -> FiscalPeriod:
        period = FiscalPeriod.objects.select_for_update().get(pk=period.pk)
        if period.status == 'open':
            raise ValidationError("هذه الفترة المحاسبية مفتوحة بالفعل.")
        if period.fiscal_year.is_closed:
            raise ValidationError("السنة المالية مغلقة بالكامل. يجب فتح السنة المالية أولاً.")
        period.status = 'open'
        period.closed_by = None
        period.closed_at = None
        period.save(update_fields=['status', 'closed_by', 'closed_at'])
        AuditLogService.log(
            action_type='FISCAL_PERIOD_REOPENED',
            module='accounting',
            actor=user,
            record_id=period.pk,
            record_name=str(period),
            reason=reason,
            new_values={'status': 'open'},
            description=f"إعادة فتح الفترة المحاسبية {period.year}-{period.month:02d}",
            request=request,
        )
        return period


class AccountingPostingService:
    """
    Single authoritative gateway for creating, posting, and reversing balanced double-entry Journal Entries.
    """

    @classmethod
    def get_settings(cls) -> AccountingSettings:
        settings_obj = AccountingSettings.get_settings()
        if not settings_obj.ar_account_id:
            AccountingSeedService.ensure_chart_of_accounts()
            settings_obj.refresh_from_db()
        return settings_obj

    @classmethod
    def should_auto_post_operational(cls, entry_date=None) -> bool:
        """
        Authoritative gate for operational-to-GL auto-posting:
        1. Requires `AccountingSettings.auto_post_operational_entries = True`.
        2. Once an active Opening Balance JE has been posted at/after `cutover_date`,
           strictly blocks auto-posting operational entries dated BEFORE `cutover_date`
           so pre-cutover historical edits/backdates can never double-count balances
           already captured in the opening balance cutover.
        """
        cfg = cls.get_settings()
        if not cfg.auto_post_operational_entries:
            return False
        if cfg.cutover_date and JournalEntry.objects.filter(
            source_type='opening_balance',
            status='posted',
            entry_date__gte=cfg.cutover_date,
        ).exists():
            target_date = _normalize_date(entry_date)
            if target_date < cfg.cutover_date:
                return False
        return True

    @classmethod
    def resolve_open_posting_date(cls, preferred_date=None) -> date:
        """
        Returns `preferred_date` when its fiscal period is open; if its period is closed
        (e.g., editing an order from a closed prior month), falls back to `timezone.localdate()`
        (which is then strictly validated by `assert_period_open`).
        """
        pref = _normalize_date(preferred_date)
        period = FiscalPeriodService.get_period_for_date(pref)
        if period.status == 'open' and not period.fiscal_year.is_closed:
            return pref
        return timezone.localdate()

    @staticmethod
    def _build_released_event_key(source_event_key: str, entry_pk: int) -> str:
        """Releases a reversed entry's unique source_event_key without truncating the unique suffix."""
        suffix = f":rev:{entry_pk}"
        max_prefix = 150 - len(suffix)
        return f"{source_event_key[:max_prefix]}{suffix}"

    @classmethod
    def get_account_by_code(cls, code: str) -> Account:
        acc = Account.objects.filter(code=code).first()
        if not acc:
            AccountingSeedService.ensure_chart_of_accounts()
            acc = Account.objects.get(code=code)
        return acc

    @classmethod
    def get_vault_gl_account(cls, vault) -> Account:
        if getattr(vault, 'gl_account_id', None):
            return vault.gl_account
        settings_obj = cls.get_settings()
        if getattr(vault, 'is_rep_vault', False):
            return settings_obj.rep_custody_account or cls.get_account_by_code('1130')
        if getattr(vault, 'vault_type', 'cash') in ('bank', 'wallet'):
            return settings_obj.default_bank_account or cls.get_account_by_code('1120')
        return settings_obj.default_cash_account or cls.get_account_by_code('1110')

    @classmethod
    def _next_entry_number(cls, entry_date: date) -> str:
        prefix = f"JE-{entry_date.year}-"
        last_obj = (
            JournalEntry.objects.select_for_update()
            .filter(entry_number__startswith=prefix)
            .order_by('-id')
            .first()
        )
        seq = 1
        if last_obj:
            try:
                seq = int(last_obj.entry_number.split('-')[-1]) + 1
            except (ValueError, IndexError):
                seq = JournalEntry.objects.filter(entry_number__startswith=prefix).count() + 1
        candidate = f"{prefix}{seq:05d}"
        while JournalEntry.objects.filter(entry_number=candidate).exists():
            seq += 1
            candidate = f"{prefix}{seq:05d}"
        return candidate

    @classmethod
    @transaction.atomic
    def post_journal_entry(
        cls,
        *,
        entry_date: date,
        description: str,
        lines_data: list,
        user=None,
        source_type: str = 'manual',
        source_model: str = '',
        source_id: int = None,
        source_event_key: str = None,
        reference: str = '',
        allow_control_account: bool = False,
        as_draft: bool = False,
        request=None,
    ) -> JournalEntry:
        """
        Atomically validates and posts (or saves as draft) a balanced double-entry JournalEntry.
        lines_data: list of dicts:
            {'account': Account or code, 'debit': Decimal, 'credit': Decimal,
             'description': str, 'area': Area|None, 'contact': Contact|None, 'vault': Vault|None, ...}
        """
        entry_date = _normalize_date(entry_date)

        # Idempotency guard for active automated source events (reversed entries release their key)
        if source_event_key:
            existing = (
                JournalEntry.objects.select_for_update()
                .filter(
                    source_event_key=source_event_key,
                    status__in=('draft', 'posted'),
                )
                .first()
            )
            if existing:
                return existing

        period = FiscalPeriodService.assert_period_open(entry_date)

        if not lines_data or len(lines_data) < 2:
            raise ValidationError("يجب أن يحتوي القيد المحاسبي على سطرين على الأقل (مدين ودائن).")

        normalized_lines = []
        total_debit = Decimal('0.00')
        total_credit = Decimal('0.00')

        for idx, line in enumerate(lines_data, start=1):
            acc = line['account']
            if isinstance(acc, str):
                acc = cls.get_account_by_code(acc)
            if not acc or not acc.is_active:
                raise ValidationError(f"الحساب المحاسبي في السطر {idx} غير موجود أو غير مفعل.")
            if not allow_control_account and (acc.is_control_account or not acc.allow_manual_posting):
                raise ValidationError(
                    f"لا يمكن الترحيل اليدوي المباشر على حساب المراقبة/النظامي ({acc.code} - {acc.name})."
                )
            dr = _q2(line.get('debit', 0))
            cr = _q2(line.get('credit', 0))
            if dr < 0 or cr < 0:
                raise ValidationError("لا يمكن إدخال قيم سالبة في المدين أو الدائن.")
            if dr == 0 and cr == 0:
                continue
            if dr > 0 and cr > 0:
                raise ValidationError(f"السطر {idx} لا يمكن أن يحتوي على مدين ودائن معاً.")
            total_debit += dr
            total_credit += cr
            normalized_lines.append({
                'line_order': idx,
                'account': acc,
                'debit': dr,
                'credit': cr,
                'description': (line.get('description') or description)[:255],
                'area': line.get('area'),
                'contact': line.get('contact'),
                'vault': line.get('vault'),
                'employee': line.get('employee'),
                'department': line.get('department'),
            })

        if len(normalized_lines) < 2 or total_debit <= Decimal('0.00'):
            raise ValidationError("يجب أن يكون إجمالي القيد المحاسبي أكبر من صفر.")
        if total_debit != total_credit:
            raise ValidationError(
                f"القيد غير متوازن: إجمالي المدين ({total_debit:,.2f}) لا يساوي إجمالي الدائن ({total_credit:,.2f})."
            )

        entry_number = cls._next_entry_number(entry_date)
        now = timezone.now()
        try:
            with transaction.atomic():
                je = JournalEntry.objects.create(
                    entry_number=entry_number,
                    entry_date=entry_date,
                    fiscal_period=period,
                    source_type=source_type,
                    source_model=source_model,
                    source_id=source_id,
                    source_event_key=source_event_key or None,
                    description=description,
                    reference=reference[:100],
                    status='draft' if as_draft else 'posted',
                    total_debit=total_debit,
                    total_credit=total_credit,
                    posted_by=None if as_draft else user,
                    posted_at=None if as_draft else now,
                    created_by=user,
                )
        except IntegrityError:
            if source_event_key:
                existing = JournalEntry.objects.filter(
                    source_event_key=source_event_key,
                    status__in=('draft', 'posted'),
                ).first()
                if existing:
                    return existing
            raise

        # Support optional HR fields if migrated
        line_field_names = {f.name for f in JournalEntryLine._meta.get_fields()}
        line_objs = []
        for nl in normalized_lines:
            kwargs = {
                'journal_entry': je,
                'line_order': nl['line_order'],
                'account': nl['account'],
                'debit': nl['debit'],
                'credit': nl['credit'],
                'description': nl['description'],
                'area': nl['area'],
                'contact': nl['contact'],
                'vault': nl['vault'],
            }
            if 'employee' in line_field_names and nl.get('employee') is not None:
                kwargs['employee'] = nl['employee']
            if 'department' in line_field_names and nl.get('department') is not None:
                kwargs['department'] = nl['department']
            line_objs.append(JournalEntryLine(**kwargs))
        JournalEntryLine.objects.bulk_create(line_objs)

        if source_type == 'manual' or not as_draft:
            AuditLogService.log(
                action_type='JOURNAL_POSTED' if not as_draft else 'JOURNAL_DRAFT_CREATED',
                module='accounting',
                actor=user,
                record_id=je.pk,
                record_name=je.entry_number,
                new_values={
                    'source_type': source_type,
                    'total_debit': str(total_debit),
                    'entry_date': str(entry_date),
                    'status': je.status,
                },
                description=f"{'ترحيل' if not as_draft else 'إنشاء مسودة'} قيد يومية {je.entry_number}: {description[:120]}",
                request=request,
            )
        return je

    @classmethod
    @transaction.atomic
    def post_draft_entry(cls, entry: JournalEntry, user, request=None) -> JournalEntry:
        entry = JournalEntry.objects.select_for_update().get(pk=entry.pk)
        if entry.status != 'draft':
            raise ValidationError("يمكن ترحيل القيود في حالة المسودة فقط.")
        FiscalPeriodService.assert_period_open(entry.entry_date)
        lines = list(entry.lines.all())
        total_dr = sum((l.debit for l in lines), Decimal('0.00'))
        total_cr = sum((l.credit for l in lines), Decimal('0.00'))
        if total_dr <= 0 or total_dr != total_cr:
            raise ValidationError("القيد غير متوازن ولا يمكن ترحيله.")
        entry.total_debit = total_dr
        entry.total_credit = total_cr
        entry.status = 'posted'
        entry.posted_by = user
        entry.posted_at = timezone.now()
        entry.save(update_fields=['total_debit', 'total_credit', 'status', 'posted_by', 'posted_at', 'updated_at'])
        AuditLogService.log(
            action_type='JOURNAL_POSTED',
            module='accounting',
            actor=user,
            record_id=entry.pk,
            record_name=entry.entry_number,
            new_values={'status': 'posted', 'total_debit': str(total_dr)},
            description=f"ترحيل قيد يومية {entry.entry_number}",
            request=request,
        )
        return entry

    @classmethod
    @transaction.atomic
    def reverse_journal_entry(
        cls,
        entry: JournalEntry,
        user=None,
        reason: str = '',
        reversal_date: date = None,
        source_event_key: str = None,
        request=None,
    ) -> JournalEntry:
        entry = JournalEntry.objects.select_for_update().get(pk=entry.pk)
        if entry.status == 'reversed':
            raise ValidationError("هذا القيد معكوس بالفعل ولا يمكن عكسه مرة أخرى.")
        if entry.status != 'posted':
            raise ValidationError("يمكن عكس القيود المرحّلة فقط.")

        if reversal_date is not None:
            rev_date = _normalize_date(reversal_date)
        else:
            # Never post an automatic reversal BEFORE the original entry's date (critical for
            # future-dated/cutover periods); if today is later (e.g. cross-period reversal after
            # original month is closed), posting on today keeps closed periods untouched.
            rev_date = max(timezone.localdate(), entry.entry_date)
        FiscalPeriodService.assert_period_open(rev_date)

        orig_lines = list(entry.lines.select_related('account', 'area', 'contact', 'vault').all())
        reversed_lines_data = []
        for l in orig_lines:
            item = {
                'account': l.account,
                'debit': l.credit,
                'credit': l.debit,
                'description': f"عكس: {l.description}"[:255],
                'area': l.area,
                'contact': l.contact,
                'vault': l.vault,
            }
            if hasattr(l, 'employee'):
                item['employee'] = l.employee
            if hasattr(l, 'department'):
                item['department'] = l.department
            reversed_lines_data.append(item)

        rev_je = cls.post_journal_entry(
            entry_date=rev_date,
            description=f"قيد عكسي للقيد {entry.entry_number}" + (f" - {reason}" if reason else ""),
            lines_data=reversed_lines_data,
            user=user,
            source_type='reversal',
            source_model='journalentry',
            source_id=entry.pk,
            source_event_key=source_event_key,
            reference=entry.entry_number,
            allow_control_account=True,
            request=request,
        )
        rev_je.reversed_entry = entry
        rev_je.save(update_fields=['reversed_entry'])

        entry.status = 'reversed'
        entry.reversed_by = user
        entry.reversed_at = timezone.now()
        entry.reversal_reason = reason
        update_fields = ['status', 'reversed_by', 'reversed_at', 'reversal_reason', 'updated_at']
        if entry.source_event_key:
            entry.source_event_key = cls._build_released_event_key(entry.source_event_key, entry.pk)
            update_fields.append('source_event_key')
        entry.save(update_fields=update_fields)

        AuditLogService.log(
            action_type='JOURNAL_REVERSED',
            module='accounting',
            actor=user,
            record_id=entry.pk,
            record_name=entry.entry_number,
            reason=reason,
            new_values={'status': 'reversed', 'reversing_entry': rev_je.entry_number},
            description=f"عكس القيد المحاسبي {entry.entry_number} بالقيد العكسي {rev_je.entry_number}",
            request=request,
        )
        return rev_je
