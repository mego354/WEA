"""
Stage 6B (`P1-03`) General Ledger Web UI Views:
1. Financial Statements & Exports (`/finance/statements/`, `/finance/statements/export/`) — 6 tabs with HTML/PDF/Excel parity
2. Chart of Accounts (`/finance/accounts/*`) — hierarchical tree, CRUD, system-account protection
3. Manual Journal Entries (`/finance/journals/*`) — list, detail, PDF, draft create/edit/delete, post, immutable reverse
4. Fiscal Years, Periods & Year-End Closing Wizard (`/finance/periods/*`)
"""

from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.permissions import (
    get_scoped_queryset,
    has_perm_or_admin,
    render_forbidden_response,
    require_permission,
)
from accounts.scope_service import ScopeResolutionService
from accounts.services import AuditLogService
from accounting.models import (
    Account,
    AccountingSettings,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalEntryLine,
)
from accounting.posting_service import (
    AccountingPostingService,
    AccountingSeedService,
    ChartOfAccountsService,
    FiscalPeriodService,
)
from accounting.reporting_service import FinancialReportingService
from contacts.models import Contact
from master_data.excel_utils import export_structured_report_excel
from master_data.formatting import get_currency_symbol, get_export_prefix
from master_data.validation_utils import parse_decimal_input
from master_data.models import Area
from master_data.pdf_builder import pdf_http_response, render_report_payload_to_pdf


STATEMENT_TABS = (
    ('trial_balance', 'ميزان المراجعة', 'balance'),
    ('pnl', 'قائمة الدخل الشهرية', 'trending_up'),
    ('balance_sheet', 'الميزانية العمومية', 'account_balance'),
    ('cash_flow', 'التدفقات النقدية', 'payments'),
    ('reconciliation', 'مطابقة الدفاتر المساعدة', 'fact_check'),
    ('account_ledger', 'كشف حساب أستاذ', 'menu_book'),
)
VALID_STATEMENT_TABS = {t[0] for t in STATEMENT_TABS}


def _parse_iso_date(raw, fallback: date) -> date:
    s = (raw or '').strip()[:10]
    if not s:
        return fallback
    try:
        return date.fromisoformat(s)
    except ValueError:
        return fallback


def _resolve_statement_params(request):
    today = timezone.localdate()
    default_start = date(today.year, 1, 1)
    default_end = today

    can_full = has_perm_or_admin(request.user, 'accounting:reports/view')
    can_cf = has_perm_or_admin(request.user, 'accounting:cashflow/view')

    raw_tab = (request.GET.get('tab') or '').strip().lower()
    if not raw_tab:
        tab = 'trial_balance' if can_full else 'cash_flow'
    elif raw_tab in VALID_STATEMENT_TABS:
        tab = raw_tab
    else:
        tab = 'trial_balance' if can_full else 'cash_flow'

    if tab == 'cash_flow':
        if not (can_full or can_cf):
            raise PermissionDenied("ليس لديك صلاحية عرض قائمة التدفقات النقدية.")
    else:
        if not can_full:
            raise PermissionDenied("ليس لديك صلاحية عرض هذه القائمة المالية.")

    date_from = _parse_iso_date(request.GET.get('start_date') or request.GET.get('date_from'), default_start)
    date_to = _parse_iso_date(request.GET.get('end_date') or request.GET.get('date_to'), default_end)
    if date_to < date_from:
        date_to = date_from

    as_of_date = _parse_iso_date(request.GET.get('as_of_date') or request.GET.get('end_date'), default_end)

    raw_year = (request.GET.get('year') or '').strip()
    try:
        year = int(raw_year) if raw_year else today.year
        if year < 2000 or year > 2100:
            year = today.year
    except ValueError:
        year = today.year

    raw_cats = []
    for item in request.GET.getlist('categories'):
        for part in str(item).split(','):
            if part.strip().isdigit():
                raw_cats.append(int(part.strip()))

    raw_acc_id = (request.GET.get('account_id') or '').strip()
    account_id = int(raw_acc_id) if raw_acc_id.isdigit() else None

    return {
        'tab': tab,
        'date_from': date_from,
        'date_to': date_to,
        'as_of_date': as_of_date,
        'year': year,
        'category_ids': raw_cats or None,
        'account_id': account_id,
        'can_full': can_full,
        'can_cf': can_cf,
    }


def _build_statement_export_payload(tab: str, params: dict, data: dict) -> dict:
    curr = get_currency_symbol()
    prefix = get_export_prefix()

    if tab == 'trial_balance':
        tb = data['trial_balance']
        rows = [
            {
                'code': r['account'].code,
                'name': r['account'].name,
                'account_type': r['account'].get_account_type_display(),
                'open_dr': r['open_dr'],
                'open_cr': r['open_cr'],
                'mov_dr': r['mov_dr'],
                'mov_cr': r['mov_cr'],
                'close_dr': r['close_dr'],
                'close_cr': r['close_cr'],
            }
            for r in tb['rows']
        ]
        tot = tb['totals']
        return {
            'title': 'ميزان المراجعة العام (Trial Balance)',
            'subtitle': 'الأرصدة الافتتاحية وحركة الفترة والأرصدة الختامية من الأستاذ العام',
            'period_label': f"{tb['start_date'].isoformat()} ← {tb['end_date'].isoformat()}",
            'filename_prefix': f"{prefix}_Trial_Balance",
            'sections': [
                {
                    'kind': 'kpi_grid',
                    'title': 'ملخص توازن الميزان',
                    'cols': 4,
                    'cards': [
                        {'label': 'إجمالي حركة المدين', 'value': tot['mov_dr'], 'format': 'money', 'tone': 'teal'},
                        {'label': 'إجمالي حركة الدائن', 'value': tot['mov_cr'], 'format': 'money', 'tone': 'teal'},
                        {'label': 'إجمالي الختامي مدين', 'value': tot['close_dr'], 'format': 'money', 'tone': 'emerald' if tb['is_balanced'] else 'rose'},
                        {'label': 'إجمالي الختامي دائن', 'value': tot['close_cr'], 'format': 'money', 'tone': 'emerald' if tb['is_balanced'] else 'rose'},
                    ],
                },
                {
                    'kind': 'table',
                    'title': 'تفاصيل ميزان المراجعة',
                    'sheet_title': 'ميزان المراجعة',
                    'columns': [
                        {'key': 'code', 'header': 'الكود', 'align': 'center', 'width': 12},
                        {'key': 'name', 'header': 'اسم الحساب', 'align': 'right', 'width': 28},
                        {'key': 'account_type', 'header': 'النوع', 'align': 'center', 'width': 16},
                        {'key': 'open_dr', 'header': f'افتتاحي مدين ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                        {'key': 'open_cr', 'header': f'افتتاحي دائن ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                        {'key': 'mov_dr', 'header': f'حركة مدين ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                        {'key': 'mov_cr', 'header': f'حركة دائن ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                        {'key': 'close_dr', 'header': f'ختامي مدين ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                        {'key': 'close_cr', 'header': f'ختامي دائن ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                    ],
                    'rows': rows,
                    'summary_row': {
                        'code': '',
                        'name': 'الإجمالي',
                        'account_type': 'متوازن' if tb['is_balanced'] else 'غير متوازن',
                        'open_dr': tot['open_dr'],
                        'open_cr': tot['open_cr'],
                        'mov_dr': tot['mov_dr'],
                        'mov_cr': tot['mov_cr'],
                        'close_dr': tot['close_dr'],
                        'close_cr': tot['close_cr'],
                    },
                },
            ],
        }

    if tab == 'pnl':
        pnl = data['pnl']
        ytd = pnl['ytd']
        cols = [
            {'key': 'month_name', 'header': 'الشهر', 'align': 'center', 'width': 14},
            {'key': 'sales_revenue', 'header': f'المبيعات ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
            {'key': 'sales_returns', 'header': f'المرتجعات ({curr})', 'format': 'money', 'align': 'right', 'width': 14},
            {'key': 'other_revenue', 'header': f'إيرادات أخرى ({curr})', 'format': 'money', 'align': 'right', 'width': 14},
            {'key': 'net_revenue', 'header': f'صافي الإيرادات ({curr})', 'format': 'money', 'align': 'right', 'width': 16},
            {'key': 'cogs', 'header': f'تكلفة البضاعة ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
            {'key': 'gross_profit', 'header': f'مجمل الربح ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
            {'key': 'total_expenses', 'header': f'المصروفات ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
            {'key': 'net_profit', 'header': f'صافي الربح ({curr})', 'format': 'money', 'align': 'right', 'width': 16},
        ]
        rows = [
            {
                'month_name': m['month_name'],
                'sales_revenue': m['sales_revenue'],
                'sales_returns': m['sales_returns'],
                'other_revenue': m['other_revenue'],
                'net_revenue': m['net_revenue'],
                'cogs': m['cogs'],
                'gross_profit': m['gross_profit'],
                'total_expenses': m['total_expenses'],
                'net_profit': m['net_profit'],
            }
            for m in pnl['months']
        ]
        cat_rows = [
            {'label': c['label'], 'amount': c['amount'], 'pct': c['pct']}
            for c in ytd.get('category_cells', [])
        ]
        sections = [
            {
                'kind': 'kpi_grid',
                'title': f"ملخص قائمة الدخل لعام {pnl['year']}",
                'cols': 4,
                'cards': [
                    {'label': 'صافي الإيرادات', 'value': ytd['net_revenue'], 'format': 'money', 'tone': 'teal'},
                    {'label': 'مجمل الربح', 'value': ytd['gross_profit'], 'format': 'money', 'tone': 'emerald'},
                    {'label': 'إجمالي المصروفات', 'value': ytd['total_expenses'], 'format': 'money', 'tone': 'amber'},
                    {'label': 'صافي الربح / الخسارة', 'value': ytd['net_profit'], 'format': 'money', 'tone': 'emerald' if ytd['net_profit'] >= 0 else 'rose'},
                ],
            },
            {
                'kind': 'table',
                'title': f"قائمة الدخل الشهرية — {pnl['year']}",
                'sheet_title': 'قائمة الدخل الشهرية',
                'columns': cols,
                'rows': rows,
                'summary_row': {
                    'month_name': 'الإجمالي السنوي',
                    'sales_revenue': ytd['sales_revenue'],
                    'sales_returns': ytd['sales_returns'],
                    'other_revenue': ytd['other_revenue'],
                    'net_revenue': ytd['net_revenue'],
                    'cogs': ytd['cogs'],
                    'gross_profit': ytd['gross_profit'],
                    'total_expenses': ytd['total_expenses'],
                    'net_profit': ytd['net_profit'],
                },
            },
        ]
        if cat_rows:
            sections.append({
                'kind': 'table',
                'title': 'توزيع المصروفات حسب الفئة',
                'sheet_title': 'فئات المصروفات',
                'columns': [
                    {'key': 'label', 'header': 'بند المصروف', 'align': 'right', 'width': 28},
                    {'key': 'amount', 'header': f'الإجمالي ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                    {'key': 'pct', 'header': 'النسبة %', 'align': 'center', 'width': 12},
                ],
                'rows': cat_rows,
                'summary_row': {
                    'label': 'الإجمالي',
                    'amount': ytd['selected_categories_total'],
                    'pct': Decimal('100.00') if ytd['total_expenses'] > 0 else Decimal('0.00'),
                },
            })
        return {
            'title': f"قائمة الأرباح والخسائر الشهرية ({pnl['year']})",
            'subtitle': 'مستخرجة من قيود الأستاذ العام المرحلة (أساس الاستحقاق)',
            'period_label': f"{pnl['year']}-01-01 ← {pnl['year']}-12-31",
            'filename_prefix': f"{prefix}_Monthly_PnL_{pnl['year']}",
            'sections': sections,
        }

    if tab == 'balance_sheet':
        bs = data['balance_sheet']
        eq_rows = list(bs['equity'])
        if bs['current_net_income'] != Decimal('0.00'):
            eq_rows.append({'code': 'P&L', 'name': 'صافي أرباح / خسائر الفترة الحالية', 'balance': bs['current_net_income']})
        return {
            'title': 'الميزانية العمومية (Balance Sheet)',
            'subtitle': f"المركز المالي كما في {bs['as_of_date'].isoformat()}",
            'period_label': f"حتى تاريخ {bs['as_of_date'].isoformat()}",
            'filename_prefix': f"{prefix}_Balance_Sheet",
            'sections': [
                {
                    'kind': 'kpi_grid',
                    'title': 'معادلة الميزانية العمومية',
                    'cols': 4,
                    'cards': [
                        {'label': 'إجمالي الأصول', 'value': bs['total_assets'], 'format': 'money', 'tone': 'teal'},
                        {'label': 'إجمالي الالتزامات', 'value': bs['total_liabilities'], 'format': 'money', 'tone': 'amber'},
                        {'label': 'إجمالي حقوق الملكية', 'value': bs['total_equity'], 'format': 'money', 'tone': 'emerald'},
                        {'label': 'الالتزامات + حقوق الملكية', 'value': bs['total_liabilities_and_equity'], 'format': 'money', 'tone': 'emerald' if bs['is_balanced'] else 'rose'},
                    ],
                },
                {
                    'kind': 'table',
                    'title': 'الأصول (Assets)',
                    'sheet_title': 'الأصول',
                    'columns': [
                        {'key': 'code', 'header': 'الكود', 'align': 'center', 'width': 14},
                        {'key': 'name', 'header': 'الحساب', 'align': 'right', 'width': 36},
                        {'key': 'balance', 'header': f'الرصيد ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                    ],
                    'rows': bs['assets'],
                    'summary_row': {'code': '', 'name': 'إجمالي الأصول', 'balance': bs['total_assets']},
                },
                {
                    'kind': 'table',
                    'title': 'الالتزامات (Liabilities)',
                    'sheet_title': 'الالتزامات',
                    'columns': [
                        {'key': 'code', 'header': 'الكود', 'align': 'center', 'width': 14},
                        {'key': 'name', 'header': 'الحساب', 'align': 'right', 'width': 36},
                        {'key': 'balance', 'header': f'الرصيد ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                    ],
                    'rows': bs['liabilities'],
                    'summary_row': {'code': '', 'name': 'إجمالي الالتزامات', 'balance': bs['total_liabilities']},
                },
                {
                    'kind': 'table',
                    'title': 'حقوق الملكية (Equity)',
                    'sheet_title': 'حقوق الملكية',
                    'columns': [
                        {'key': 'code', 'header': 'الكود', 'align': 'center', 'width': 14},
                        {'key': 'name', 'header': 'الحساب', 'align': 'right', 'width': 36},
                        {'key': 'balance', 'header': f'الرصيد ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                    ],
                    'rows': eq_rows,
                    'summary_row': {'code': '', 'name': 'إجمالي حقوق الملكية', 'balance': bs['total_equity']},
                },
            ],
        }

    if tab == 'cash_flow':
        cf = data['cash_flow']
        return {
            'title': 'قائمة التدفقات النقدية (Cash Flow Statement)',
            'subtitle': 'التدفقات النقدية المباشرة على حسابات الخزن والبنوك والعهد',
            'period_label': f"{cf['start_date'].isoformat()} ← {cf['end_date'].isoformat()}",
            'filename_prefix': f"{prefix}_Cash_Flow",
            'sections': [
                {
                    'kind': 'kpi_grid',
                    'title': 'ملخص السيولة النقدية',
                    'cols': 4,
                    'cards': [
                        {'label': 'رصيد النقدية الافتتاحي', 'value': cf['opening_cash'], 'format': 'money', 'tone': 'slate'},
                        {'label': 'إجمالي التدفقات الداخلة', 'value': cf['total_inflows'], 'format': 'money', 'tone': 'emerald'},
                        {'label': 'إجمالي التدفقات الخارجة', 'value': cf['total_outflows'], 'format': 'money', 'tone': 'rose'},
                        {'label': 'رصيد النقدية الختامي', 'value': cf['closing_cash'], 'format': 'money', 'tone': 'teal'},
                    ],
                },
                {
                    'kind': 'table',
                    'title': 'تفصيل التدفقات النقدية حسب المصدر',
                    'sheet_title': 'التدفقات النقدية',
                    'columns': [
                        {'key': 'source_label', 'header': 'مصدر الحركة', 'align': 'right', 'width': 32},
                        {'key': 'inflow', 'header': f'تدفقات داخلة ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                        {'key': 'outflow', 'header': f'تدفقات خارجة ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                        {'key': 'net', 'header': f'صافي التدفق ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                    ],
                    'rows': cf['breakdown'],
                    'summary_row': {
                        'source_label': 'صافي التغير في النقدية',
                        'inflow': cf['total_inflows'],
                        'outflow': cf['total_outflows'],
                        'net': cf['net_change'],
                    },
                },
            ],
        }

    if tab == 'reconciliation':
        rec = data['reconciliation']
        rows = [
            {
                'label': r['label'],
                'gl_balance': r['gl_balance'],
                'subledger_balance': r['subledger_balance'],
                'variance': r['variance'],
                'status': 'مطابق' if r['is_matched'] else 'يوجد فرق',
            }
            for r in rec
        ]
        matched_count = sum(1 for r in rec if r['is_matched'])
        return {
            'title': 'مطابقة الأستاذ العام بالدفاتر المساعدة',
            'subtitle': 'مقارنة فورية بين حسابات المراقبة في الأستاذ العام وأرصدة الدفاتر المساعدة',
            'period_label': f"كما في {timezone.localdate().isoformat()}",
            'filename_prefix': f"{prefix}_Subledger_Reconciliation",
            'sections': [
                {
                    'kind': 'kpi_grid',
                    'title': 'حالة المطابقة',
                    'cols': 3,
                    'cards': [
                        {'label': 'عدد حسابات المراقبة', 'value': len(rec), 'format': 'int', 'tone': 'slate'},
                        {'label': 'حسابات مطابقة تماماً', 'value': matched_count, 'format': 'int', 'tone': 'emerald'},
                        {'label': 'حسابات بها فروقات', 'value': len(rec) - matched_count, 'format': 'int', 'tone': 'emerald' if matched_count == len(rec) else 'rose'},
                    ],
                },
                {
                    'kind': 'table',
                    'title': 'جدول المطابقة التفصيلي',
                    'sheet_title': 'مطابقة الدفاتر المساعدة',
                    'columns': [
                        {'key': 'label', 'header': 'حساب المراقبة / الدفتر المساعد', 'align': 'right', 'width': 32},
                        {'key': 'gl_balance', 'header': f'رصيد الأستاذ العام ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                        {'key': 'subledger_balance', 'header': f'رصيد الدفتر المساعد ({curr})', 'format': 'money', 'align': 'right', 'width': 18},
                        {'key': 'variance', 'header': f'الفرق ({curr})', 'format': 'money', 'align': 'right', 'width': 16},
                        {'key': 'status', 'header': 'الحالة', 'align': 'center', 'width': 14},
                    ],
                    'rows': rows,
                },
            ],
        }

    # account_ledger
    led = data['account_ledger']
    acc = led['account']
    acc_title = f"{acc.code} - {acc.name}" if acc else 'لم يتم اختيار حساب'
    rows = [
        {
            'entry_date': r['entry_date'].isoformat(),
            'entry_number': r['entry_number'],
            'source_label': r['source_label'],
            'description': r['description'],
            'debit': r['debit'],
            'credit': r['credit'],
            'running_balance': r['running_balance'],
        }
        for r in led['rows']
    ]
    return {
        'title': f"كشف حساب أستاذ عام — {acc_title}",
        'subtitle': f"الطبيعة المحاسبية: {acc.get_normal_balance_display() if acc else '-'}",
        'period_label': f"{led['start_date'].isoformat()} ← {led['end_date'].isoformat()}",
        'filename_prefix': f"{prefix}_Account_Ledger_{acc.code if acc else 'none'}",
        'sections': [
            {
                'kind': 'kpi_grid',
                'title': 'ملخص كشف الحساب',
                'cols': 4,
                'cards': [
                    {'label': 'الرصيد الافتتاحي', 'value': led['opening_balance'], 'format': 'money', 'tone': 'slate'},
                    {'label': 'إجمالي المدين', 'value': led['total_debit'], 'format': 'money', 'tone': 'teal'},
                    {'label': 'إجمالي الدائن', 'value': led['total_credit'], 'format': 'money', 'tone': 'amber'},
                    {'label': 'الرصيد الختامي', 'value': led['closing_balance'], 'format': 'money', 'tone': 'emerald'},
                ],
            },
            {
                'kind': 'table',
                'title': 'حركات الحساب التفصيلية',
                'sheet_title': 'كشف حساب أستاذ',
                'columns': [
                    {'key': 'entry_date', 'header': 'التاريخ', 'align': 'center', 'width': 14},
                    {'key': 'entry_number', 'header': 'رقم القيد', 'align': 'center', 'width': 16},
                    {'key': 'source_label', 'header': 'المصدر', 'align': 'center', 'width': 18},
                    {'key': 'description', 'header': 'البيان', 'align': 'right', 'width': 34},
                    {'key': 'debit', 'header': f'مدين ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                    {'key': 'credit', 'header': f'دائن ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                    {'key': 'running_balance', 'header': f'الرصيد التراكمي ({curr})', 'format': 'money', 'align': 'right', 'width': 16},
                ],
                'rows': rows,
                'summary_row': {
                    'entry_date': '',
                    'entry_number': '',
                    'source_label': '',
                    'description': 'إجمالي حركات الفترة والرصيد الختامي',
                    'debit': led['total_debit'],
                    'credit': led['total_credit'],
                    'running_balance': led['closing_balance'],
                },
            },
        ],
    }


def _compute_statement_tab_data(tab: str, params: dict) -> dict:
    data = {}
    if tab == 'trial_balance':
        data['trial_balance'] = FinancialReportingService.get_trial_balance(params['date_from'], params['date_to'])
    elif tab == 'pnl':
        data['pnl'] = FinancialReportingService.get_monthly_pnl(params['year'], category_ids=params['category_ids'])
    elif tab == 'balance_sheet':
        data['balance_sheet'] = FinancialReportingService.get_balance_sheet(params['as_of_date'])
    elif tab == 'cash_flow':
        data['cash_flow'] = FinancialReportingService.get_cash_flow(params['date_from'], params['date_to'])
    elif tab == 'reconciliation':
        data['reconciliation'] = FinancialReportingService.get_subledger_reconciliation()
    elif tab == 'account_ledger':
        acc_id = params['account_id']
        if not acc_id:
            first_acc = Account.objects.filter(is_active=True).order_by('code').first()
            acc_id = first_acc.id if first_acc else None
        data['account_ledger'] = FinancialReportingService.get_account_ledger(acc_id, params['date_from'], params['date_to'])
    return data


def _require_gl_all_scope(request, scope_type: str = 'view'):
    """
    Company-wide General Ledger statements, Chart of Accounts, and Fiscal Periods
    strictly require `accounting` DataScope == 'all' (matching ScopeResolutionService
    rules for `account`, `fiscalyear`, and `fiscalperiod`).
    """
    scope = ScopeResolutionService.get_user_scope(request.user, 'accounting', scope_type)
    if scope != 'all':
        return render_forbidden_response(
            request,
            "الوصول إلى القوائم المالية ودليل الحسابات والفترات المحاسبية يتطلب نطاق وصول شامل (ALL) لوحدة المحاسبة.",
        )
    return None


def _get_scoped_journal_or_forbidden(request, pk, scope_type: str = 'view', qs=None):
    base_qs = qs if qs is not None else JournalEntry.objects.all()
    entry = get_object_or_404(base_qs, pk=pk)
    allowed = get_scoped_queryset(
        JournalEntry.objects.filter(pk=entry.pk), request.user, 'journalentry', scope_type
    ).exists()
    if not allowed:
        return None, render_forbidden_response(
            request,
            "لا تملك صلاحية الوصول إلى هذا القيد المحاسبي ضمن نطاق صلاحياتك.",
        )
    return entry, None


# ==============================================================================
# 1. FINANCIAL STATEMENTS UI & EXPORTS (/finance/statements/)
# ==============================================================================

@require_permission(['accounting:reports/view', 'accounting:cashflow/view'])
def accounting_statements(request):
    denied = _require_gl_all_scope(request, 'view')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    try:
        params = _resolve_statement_params(request)
    except PermissionDenied as exc:
        return render_forbidden_response(request, str(exc))

    tab = params['tab']
    data = _compute_statement_tab_data(tab, params)
    all_accounts = list(Account.objects.all().order_by('code'))
    pnl_categories = FinancialReportingService.get_pnl_expense_categories() if tab == 'pnl' else []
    available_years = sorted(
        {timezone.localdate().year, params['year']}
        | {fy.start_date.year for fy in FiscalYear.objects.all()},
        reverse=True,
    )

    visible_tabs = [
        t for t in STATEMENT_TABS
        if params['can_full'] or t[0] == 'cash_flow'
    ]
    can_export = (
        has_perm_or_admin(request.user, 'accounting:reports/export')
        or has_perm_or_admin(request.user, 'accounting:dashboard/export')
    )
    can_view_journals = has_perm_or_admin(request.user, 'accounting:journals/list')

    context = {
        'tab': tab,
        'visible_tabs': visible_tabs,
        'date_from': params['date_from'],
        'date_to': params['date_to'],
        'as_of_date': params['as_of_date'],
        'year': params['year'],
        'available_years': available_years,
        'selected_category_ids': params['category_ids'] or [],
        'pnl_categories': pnl_categories,
        'all_accounts': all_accounts,
        'selected_account_id': (data['account_ledger']['account'].id if tab == 'account_ledger' and data['account_ledger']['account'] else params['account_id']),
        'can_export': can_export,
        'can_view_journals': can_view_journals,
        **data,
    }
    return render(request, 'accounting/statements.html', context)


@require_permission(['accounting:reports/export', 'accounting:dashboard/export'])
def accounting_statements_export(request):
    denied = _require_gl_all_scope(request, 'view')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    try:
        params = _resolve_statement_params(request)
    except PermissionDenied as exc:
        return render_forbidden_response(request, str(exc))
    tab = params['tab']
    fmt = (request.GET.get('format') or 'excel').strip().lower()
    if fmt not in ('excel', 'pdf'):
        fmt = 'excel'

    data = _compute_statement_tab_data(tab, params)
    payload = _build_statement_export_payload(tab, params, data)
    today_str = timezone.localdate().isoformat()

    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='accounting',
        actor=request.user,
        record_name=f'accounting_statements:{tab}',
        new_values={'tab': tab, 'format': fmt},
        description=f"تصدير القائمة المالية ({tab}) بصيغة {fmt.upper()}",
        request=request,
    )

    filename_base = f"{payload['filename_prefix']}_{today_str}"
    if fmt == 'pdf':
        pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
        return pdf_http_response(request, pdf_bytes, filename=f"{filename_base}.pdf")

    return export_structured_report_excel(
        payload=payload,
        filename=filename_base,
        user=request.user,
    )


# ==============================================================================
# 2. CHART OF ACCOUNTS UI (/finance/accounts/*)
# ==============================================================================

@require_permission('accounting:accounts/view')
def accounting_accounts_list(request):
    denied = _require_gl_all_scope(request, 'view')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    q = (request.GET.get('q') or '').strip()
    acc_type = (request.GET.get('account_type') or '').strip()
    active_filter = (request.GET.get('active') or 'all').strip()

    qs = Account.objects.select_related('parent').annotate(
        lines_count=Count('journal_lines', distinct=True),
        children_count=Count('children', distinct=True),
    ).order_by('code')

    if q:
        qs = qs.filter(Q(code__icontains=q) | Q(name__icontains=q) | Q(name_en__icontains=q))
    if acc_type in {k for k, _ in Account.ACCOUNT_TYPES}:
        qs = qs.filter(account_type=acc_type)
    if active_filter == 'active':
        qs = qs.filter(is_active=True)
    elif active_filter == 'inactive':
        qs = qs.filter(is_active=False)

    accounts = list(qs)
    protected_ids = ChartOfAccountsService.get_protected_settings_account_ids()

    # Compute live posted balances per account in one grouped SQL query
    bal_rows = (
        JournalEntryLine.objects.filter(journal_entry__status__in=('posted', 'reversed'))
        .values('account_id')
        .annotate(dr=Sum('debit'), cr=Sum('credit'))
    )
    bal_map = {r['account_id']: (r['dr'] or Decimal('0.00'), r['cr'] or Decimal('0.00')) for r in bal_rows}

    grouped = []
    type_labels = dict(Account.ACCOUNT_TYPES)
    by_type = {k: [] for k, _ in Account.ACCOUNT_TYPES}
    for acc in accounts:
        dr, cr = bal_map.get(acc.id, (Decimal('0.00'), Decimal('0.00')))
        acc.live_balance = (dr - cr) if acc.normal_balance == 'debit' else (cr - dr)
        acc.is_protected_settings = acc.id in protected_ids
        acc.can_delete = (
            not acc.is_system
            and not acc.is_control_account
            and not acc.is_protected_settings
            and acc.lines_count == 0
            and acc.children_count == 0
        )
        by_type[acc.account_type].append(acc)

    for t_key, t_label in Account.ACCOUNT_TYPES:
        if acc_type and acc_type != t_key:
            continue
        grouped.append({
            'type_key': t_key,
            'type_label': t_label,
            'accounts': by_type[t_key],
            'count': len(by_type[t_key]),
        })

    return render(request, 'accounting/accounts_list.html', {
        'grouped_accounts': grouped,
        'total_count': len(accounts),
        'q': q,
        'selected_type': acc_type,
        'selected_active': active_filter,
        'account_types': Account.ACCOUNT_TYPES,
        'can_manage': (
            has_perm_or_admin(request.user, 'accounting:accounts/manage')
            and ScopeResolutionService.get_user_scope(request.user, 'accounting', 'manage') == 'all'
        ),
        'can_view_reports': has_perm_or_admin(request.user, 'accounting:reports/view'),
    })


def _render_account_form(request, account=None, form_data=None):
    all_parents = Account.objects.all().order_by('code')
    if account:
        all_parents = all_parents.exclude(pk=account.pk)
    return render(request, 'accounting/account_form.html', {
        'account': account,
        'is_edit': account is not None,
        'form_data': form_data or {},
        'parent_accounts': all_parents,
        'account_types': Account.ACCOUNT_TYPES,
        'normal_balances': Account.NORMAL_BALANCES,
    })


@require_permission('accounting:accounts/manage')
def accounting_account_create(request):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    if request.method == 'POST':
        parent_id = (request.POST.get('parent') or '').strip()
        parent_obj = Account.objects.filter(pk=int(parent_id)).first() if parent_id.isdigit() else None
        payload = {
            'code': request.POST.get('code', ''),
            'name': request.POST.get('name', ''),
            'name_en': request.POST.get('name_en', ''),
            'account_type': request.POST.get('account_type', ''),
            'normal_balance': request.POST.get('normal_balance', ''),
            'parent': parent_obj,
            'allow_manual_posting': request.POST.get('allow_manual_posting') == 'on',
            'is_active': request.POST.get('is_active', 'on') == 'on',
            'description': request.POST.get('description', ''),
        }
        try:
            acc = ChartOfAccountsService.create_account(data=payload, user=request.user, request=request)
            messages.success(request, f"تم إنشاء الحساب ({acc.code} - {acc.name}) بنجاح.")
            return redirect('accounting_accounts_list')
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
            return _render_account_form(request, form_data=request.POST)
    return _render_account_form(request)


@require_permission('accounting:accounts/manage')
def accounting_account_edit(request, pk):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    account = get_object_or_404(Account, pk=pk)
    if request.method == 'POST':
        parent_id = (request.POST.get('parent') or '').strip()
        parent_obj = Account.objects.filter(pk=int(parent_id)).first() if parent_id.isdigit() else None
        payload = {
            'code': request.POST.get('code', account.code),
            'name': request.POST.get('name', ''),
            'name_en': request.POST.get('name_en', ''),
            'account_type': request.POST.get('account_type', account.account_type),
            'normal_balance': request.POST.get('normal_balance', account.normal_balance),
            'parent': parent_obj,
            'allow_manual_posting': request.POST.get('allow_manual_posting') == 'on',
            'is_active': request.POST.get('is_active') == 'on',
            'description': request.POST.get('description', ''),
        }
        try:
            acc = ChartOfAccountsService.update_account(account, data=payload, user=request.user, request=request)
            messages.success(request, f"تم تحديث الحساب ({acc.code} - {acc.name}) بنجاح.")
            return redirect('accounting_accounts_list')
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
            return _render_account_form(request, account=account, form_data=request.POST)
    return _render_account_form(request, account=account)


@require_POST
@require_permission('accounting:accounts/manage')
def accounting_account_toggle(request, pk):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    account = get_object_or_404(Account, pk=pk)
    try:
        acc = ChartOfAccountsService.toggle_active(account, request.user, request=request)
        messages.success(request, f"تم {'تفعيل' if acc.is_active else 'تعطيل'} الحساب ({acc.code} - {acc.name}).")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_accounts_list')


@require_POST
@require_permission('accounting:accounts/manage')
def accounting_account_delete(request, pk):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    account = get_object_or_404(Account, pk=pk)
    try:
        label = str(account)
        ChartOfAccountsService.delete_account(account, request.user, request=request)
        messages.success(request, f"تم حذف الحساب ({label}) بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_accounts_list')


# ==============================================================================
# 3. MANUAL JOURNAL ENTRIES UI (/finance/journals/*)
# ==============================================================================

def _filtered_journals_qs(request):
    qs = get_scoped_queryset(
        JournalEntry.objects.select_related(
            'fiscal_period', 'created_by', 'posted_by', 'reversed_by', 'reversed_entry'
        ).order_by('-entry_date', '-id'),
        request.user,
        'journalentry',
        'view',
    )

    q = (request.GET.get('q') or '').strip()
    status = (request.GET.get('status') or '').strip()
    source_filter = (request.GET.get('source') or '').strip()
    date_from = (request.GET.get('date_from') or '').strip()
    date_to = (request.GET.get('date_to') or '').strip()

    if q:
        qs = qs.filter(Q(entry_number__icontains=q) | Q(description__icontains=q) | Q(reference__icontains=q))
    if status in ('draft', 'posted', 'reversed'):
        qs = qs.filter(status=status)
    if source_filter == 'manual':
        qs = qs.filter(source_type='manual')
    elif source_filter == 'operational':
        qs = qs.exclude(source_type='manual')
    elif source_filter in {k for k, _ in JournalEntry.SOURCE_TYPES}:
        qs = qs.filter(source_type=source_filter)
    if date_from:
        try:
            qs = qs.filter(entry_date__gte=date.fromisoformat(date_from[:10]))
        except ValueError:
            pass
    if date_to:
        try:
            qs = qs.filter(entry_date__lte=date.fromisoformat(date_to[:10]))
        except ValueError:
            pass

    return qs, {
        'q': q,
        'status': status,
        'source': source_filter,
        'date_from': date_from,
        'date_to': date_to,
    }


@require_permission('accounting:journals/list')
def accounting_journals_list(request):
    AccountingSeedService.ensure_chart_of_accounts()
    qs, filters = _filtered_journals_qs(request)
    agg = qs.aggregate(
        total_count=Count('id'),
        posted_debit=Sum('total_debit', filter=Q(status='posted')),
        draft_count=Count('id', filter=Q(status='draft')),
        reversed_count=Count('id', filter=Q(status='reversed')),
    )
    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get('page', 1))

    return render(request, 'accounting/journals_list.html', {
        'page_obj': page_obj,
        'stats': {
            'total_count': agg['total_count'] or 0,
            'posted_debit': agg['posted_debit'] or Decimal('0.00'),
            'draft_count': agg['draft_count'] or 0,
            'reversed_count': agg['reversed_count'] or 0,
        },
        'filters': filters,
        'status_choices': JournalEntry.STATUS_CHOICES,
        'source_choices': JournalEntry.SOURCE_TYPES,
        'can_create': (
            has_perm_or_admin(request.user, 'accounting:journals/create')
            and ScopeResolutionService.get_user_scope(request.user, 'accounting', 'manage') == 'all'
        ),
        'can_reverse': (
            has_perm_or_admin(request.user, 'accounting:journals/reverse')
            and ScopeResolutionService.get_user_scope(request.user, 'accounting', 'manage') == 'all'
        ),
    })


@require_permission('accounting:journals/list')
def accounting_journals_export(request):
    AccountingSeedService.ensure_chart_of_accounts()
    qs, filters = _filtered_journals_qs(request)
    fmt = (request.GET.get('format') or 'excel').strip().lower()
    curr = get_currency_symbol()
    prefix = get_export_prefix()
    today_str = timezone.localdate().isoformat()

    rows = [
        {
            'entry_number': je.entry_number,
            'entry_date': je.entry_date.isoformat(),
            'source_label': je.get_source_type_display(),
            'description': je.description,
            'reference': je.reference,
            'total_debit': je.total_debit,
            'total_credit': je.total_credit,
            'status_label': je.get_status_display(),
        }
        for je in qs[:2000]
    ]
    payload = {
        'title': 'سجل قيود اليومية العامة',
        'subtitle': 'كشف القيود اليدوية والتشغيلية المرحلة والمسودات والمعكوسة',
        'period_label': f"{filters['date_from'] or 'البداية'} ← {filters['date_to'] or today_str}",
        'filename_prefix': f"{prefix}_Journal_Entries",
        'sections': [
            {
                'kind': 'table',
                'title': 'قيود اليومية العامة',
                'sheet_title': 'قيود اليومية',
                'columns': [
                    {'key': 'entry_number', 'header': 'رقم القيد', 'align': 'center', 'width': 18},
                    {'key': 'entry_date', 'header': 'التاريخ', 'align': 'center', 'width': 14},
                    {'key': 'source_label', 'header': 'المصدر', 'align': 'center', 'width': 18},
                    {'key': 'description', 'header': 'البيان', 'align': 'right', 'width': 36},
                    {'key': 'reference', 'header': 'المرجع', 'align': 'center', 'width': 14},
                    {'key': 'total_debit', 'header': f'مدين ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                    {'key': 'total_credit', 'header': f'دائن ({curr})', 'format': 'money', 'align': 'right', 'width': 15},
                    {'key': 'status_label', 'header': 'الحالة', 'align': 'center', 'width': 12},
                ],
                'rows': rows,
            }
        ],
    }
    AuditLogService.log(
        action_type='REPORT_EXPORTED',
        module='accounting',
        actor=request.user,
        record_name='accounting_journals',
        new_values={'format': fmt, 'count': len(rows)},
        description=f"تصدير سجل قيود اليومية العامة ({fmt.upper()})",
        request=request,
    )
    if fmt == 'pdf':
        pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
        return pdf_http_response(request, pdf_bytes, filename=f"{prefix}_Journal_Entries_{today_str}.pdf")
    return export_structured_report_excel(payload=payload, filename=f"{prefix}_Journal_Entries_{today_str}", user=request.user)


def _extract_journal_lines_from_post(request):
    account_ids = request.POST.getlist('line_account[]')
    debits = request.POST.getlist('line_debit[]')
    credits = request.POST.getlist('line_credit[]')
    descs = request.POST.getlist('line_description[]')
    contact_ids = request.POST.getlist('line_contact[]')
    area_ids = request.POST.getlist('line_area[]')

    count = max(len(account_ids), len(debits), len(credits))
    acc_id_ints = [int(a) for a in account_ids if str(a).strip().isdigit()]
    contact_id_ints = [int(c) for c in contact_ids if str(c).strip().isdigit()]
    area_id_ints = [int(a) for a in area_ids if str(a).strip().isdigit()]

    acc_map = {a.id: a for a in Account.objects.filter(pk__in=acc_id_ints)}
    scoped_contacts_qs = get_scoped_queryset(Contact.objects.all(), request.user, 'contact', 'view')
    scoped_areas_qs = ScopeResolutionService.get_scoped_choices(
        request.user, 'governorates', context_module='accounting'
    )
    contact_map = {c.id: c for c in scoped_contacts_qs.filter(pk__in=contact_id_ints)} if contact_id_ints else {}
    area_map = {a.id: a for a in scoped_areas_qs.filter(pk__in=area_id_ints)} if area_id_ints else {}

    lines_data = []
    for i in range(count):
        raw_acc = (account_ids[i] if i < len(account_ids) else '').strip()
        raw_dr = (debits[i] if i < len(debits) else '').strip()
        raw_cr = (credits[i] if i < len(credits) else '').strip()
        raw_desc = (descs[i] if i < len(descs) else '').strip()
        raw_contact = (contact_ids[i] if i < len(contact_ids) else '').strip()
        raw_area = (area_ids[i] if i < len(area_ids) else '').strip()

        if not raw_acc and not raw_dr and not raw_cr:
            continue
        if not raw_acc.isdigit() or int(raw_acc) not in acc_map:
            raise ValidationError(f"يرجى اختيار حساب محاسبي صالح في السطر رقم {i + 1}.")

        contact_obj = None
        if raw_contact:
            if not raw_contact.isdigit() or int(raw_contact) not in contact_map:
                raise ValidationError(f"جهة التعامل المحددة في السطر رقم {i + 1} غير صالحة أو خارج نطاق صلاحياتك.")
            contact_obj = contact_map[int(raw_contact)]

        area_obj = None
        if raw_area:
            if not raw_area.isdigit() or int(raw_area) not in area_map:
                raise ValidationError(f"المنطقة المحددة في السطر رقم {i + 1} غير صالحة أو خارج نطاق صلاحياتك.")
            area_obj = area_map[int(raw_area)]

        dr = parse_decimal_input(raw_dr, required=False) if raw_dr else Decimal('0.00')
        cr = parse_decimal_input(raw_cr, required=False) if raw_cr else Decimal('0.00')
        if dr is None:
            dr = Decimal('0.00')
        if cr is None:
            cr = Decimal('0.00')

        lines_data.append({
            'account': acc_map[int(raw_acc)],
            'debit': dr,
            'credit': cr,
            'description': raw_desc,
            'contact': contact_obj,
            'area': area_obj,
        })
    return lines_data


def _render_journal_form(request, entry=None, posted_lines=None):
    postable_accounts = list(
        Account.objects.filter(is_active=True, is_control_account=False, allow_manual_posting=True).order_by('code')
    )
    areas = list(
        ScopeResolutionService.get_scoped_choices(
            request.user, 'governorates', context_module='accounting'
        ).order_by('name')
    )
    contacts = list(
        get_scoped_queryset(
            Contact.objects.filter(status__in=('customer', 'lead')),
            request.user,
            'contact',
            'view',
        ).order_by('name')[:300]
    )

    if posted_lines is not None:
        initial_lines = posted_lines
    elif entry is not None:
        initial_lines = [
            {
                'account_id': ln.account_id,
                'debit': ln.debit,
                'credit': ln.credit,
                'description': ln.description,
                'contact_id': ln.contact_id,
                'area_id': ln.area_id,
            }
            for ln in entry.lines.all()
        ]
    else:
        initial_lines = [
            {'account_id': '', 'debit': '', 'credit': '', 'description': '', 'contact_id': '', 'area_id': ''},
            {'account_id': '', 'debit': '', 'credit': '', 'description': '', 'contact_id': '', 'area_id': ''},
        ]

    return render(request, 'accounting/journal_form.html', {
        'entry': entry,
        'is_edit': entry is not None,
        'postable_accounts': postable_accounts,
        'areas': areas,
        'contacts': contacts,
        'initial_lines': initial_lines,
        'today': timezone.localdate().isoformat(),
        'form_entry_date': request.POST.get('entry_date') if request.method == 'POST' else (entry.entry_date.isoformat() if entry else timezone.localdate().isoformat()),
        'form_description': request.POST.get('description') if request.method == 'POST' else (entry.description if entry else ''),
        'form_reference': request.POST.get('reference') if request.method == 'POST' else (entry.reference if entry else ''),
    })


@require_permission('accounting:journals/create')
def accounting_journal_create(request):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    if request.method == 'POST':
        entry_date = _parse_iso_date(request.POST.get('entry_date'), timezone.localdate())
        description = (request.POST.get('description') or '').strip()
        reference = (request.POST.get('reference') or '').strip()
        action = (request.POST.get('submit_action') or 'post').strip().lower()
        as_draft = (action == 'draft')

        try:
            if not description:
                raise ValidationError("بيان القيد اليومي مطلوب.")
            lines_data = _extract_journal_lines_from_post(request)
            je = AccountingPostingService.post_journal_entry(
                entry_date=entry_date,
                description=description,
                lines_data=lines_data,
                user=request.user,
                source_type='manual',
                reference=reference,
                allow_control_account=False,
                as_draft=as_draft,
                request=request,
            )
            messages.success(
                request,
                f"تم {'حفظ مسودة' if as_draft else 'ترحيل'} القيد اليومي ({je.entry_number}) بنجاح.",
            )
            return redirect('accounting_journal_detail', pk=je.pk)
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
            posted_lines = []
            accs = request.POST.getlist('line_account[]')
            drs = request.POST.getlist('line_debit[]')
            crs = request.POST.getlist('line_credit[]')
            descs = request.POST.getlist('line_description[]')
            ctcs = request.POST.getlist('line_contact[]')
            ars = request.POST.getlist('line_area[]')
            for i in range(max(len(accs), 2)):
                posted_lines.append({
                    'account_id': int(accs[i]) if i < len(accs) and accs[i].isdigit() else '',
                    'debit': drs[i] if i < len(drs) else '',
                    'credit': crs[i] if i < len(crs) else '',
                    'description': descs[i] if i < len(descs) else '',
                    'contact_id': int(ctcs[i]) if i < len(ctcs) and ctcs[i].isdigit() else '',
                    'area_id': int(ars[i]) if i < len(ars) and ars[i].isdigit() else '',
                })
            return _render_journal_form(request, posted_lines=posted_lines)
    return _render_journal_form(request)


@require_permission('accounting:journals/list')
def accounting_journal_detail(request, pk):
    entry, denied = _get_scoped_journal_or_forbidden(
        request,
        pk,
        'view',
        qs=JournalEntry.objects.select_related(
            'fiscal_period', 'created_by', 'posted_by', 'reversed_by', 'reversed_entry'
        ),
    )
    if denied:
        return denied
    lines = list(entry.lines.select_related('account', 'contact', 'area', 'vault').all())
    reversing_entry = getattr(entry, 'reversing_entry', None)
    can_manage_entry = (
        ScopeResolutionService.get_user_scope(request.user, 'accounting', 'manage') == 'all'
        and get_scoped_queryset(
            JournalEntry.objects.filter(pk=entry.pk), request.user, 'journalentry', 'manage'
        ).exists()
    )
    return render(request, 'accounting/journal_detail.html', {
        'entry': entry,
        'lines': lines,
        'reversing_entry': reversing_entry,
        'can_edit': can_manage_entry and entry.status == 'draft' and has_perm_or_admin(request.user, 'accounting:journals/create'),
        'can_post': can_manage_entry and entry.status == 'draft' and has_perm_or_admin(request.user, 'accounting:journals/create'),
        'can_reverse': can_manage_entry and entry.status == 'posted' and has_perm_or_admin(request.user, 'accounting:journals/reverse'),
        'can_view_reports': has_perm_or_admin(request.user, 'accounting:reports/view') and ScopeResolutionService.get_user_scope(request.user, 'accounting', 'view') == 'all',
    })


@require_permission('accounting:journals/list')
def accounting_journal_pdf(request, pk):
    entry, denied = _get_scoped_journal_or_forbidden(
        request,
        pk,
        'view',
        qs=JournalEntry.objects.select_related('fiscal_period', 'created_by', 'posted_by'),
    )
    if denied:
        return denied
    lines = list(entry.lines.select_related('account', 'contact', 'area').all())
    curr = get_currency_symbol()
    prefix = get_export_prefix()

    rows = [
        {
            'line_order': ln.line_order,
            'account': f"{ln.account.code} - {ln.account.name}",
            'description': ln.description or entry.description,
            'debit': ln.debit,
            'credit': ln.credit,
        }
        for ln in lines
    ]
    payload = {
        'title': f"قيد يومية عام — {entry.entry_number}",
        'subtitle': f"الحالة: {entry.get_status_display()} | المصدر: {entry.get_source_type_display()}",
        'period_label': f"تاريخ القيد: {entry.entry_date.isoformat()}",
        'filter_summary': entry.description,
        'filename_prefix': f"{prefix}_JE_{entry.entry_number}",
        'sections': [
            {
                'kind': 'table',
                'title': 'سطور القيد المحاسبي',
                'sheet_title': 'قيد يومية',
                'columns': [
                    {'key': 'line_order', 'header': '#', 'align': 'center', 'width': 8},
                    {'key': 'account', 'header': 'الحساب المحاسبي', 'align': 'right', 'width': 32},
                    {'key': 'description', 'header': 'البيان', 'align': 'right', 'width': 34},
                    {'key': 'debit', 'header': f'مدين ({curr})', 'format': 'money', 'align': 'right', 'width': 16},
                    {'key': 'credit', 'header': f'دائن ({curr})', 'format': 'money', 'align': 'right', 'width': 16},
                ],
                'rows': rows,
                'summary_row': {
                    'line_order': '',
                    'account': 'الإجمالي',
                    'description': '',
                    'debit': entry.total_debit,
                    'credit': entry.total_credit,
                },
            }
        ],
    }
    pdf_bytes, _ = render_report_payload_to_pdf(payload, user=request.user)
    return pdf_http_response(request, pdf_bytes, filename=f"{prefix}_{entry.entry_number}.pdf")


@require_permission('accounting:journals/create')
def accounting_journal_edit(request, pk):
    denied_all = _require_gl_all_scope(request, 'manage')
    if denied_all:
        return denied_all
    entry, denied = _get_scoped_journal_or_forbidden(request, pk, 'manage')
    if denied:
        return denied
    if entry.status != 'draft':
        messages.error(request, "لا يمكن تعديل قيد مرحّل أو معكوس. استخدم خيار العكس المحاسبي بدلاً من التعديل.")
        return redirect('accounting_journal_detail', pk=entry.pk)

    if request.method == 'POST':
        entry_date = _parse_iso_date(request.POST.get('entry_date'), entry.entry_date)
        description = (request.POST.get('description') or '').strip()
        reference = (request.POST.get('reference') or '').strip()
        action = (request.POST.get('submit_action') or 'draft').strip().lower()
        post_now = (action == 'post')
        try:
            if not description:
                raise ValidationError("بيان القيد اليومي مطلوب.")
            lines_data = _extract_journal_lines_from_post(request)
            je = AccountingPostingService.update_draft_entry(
                entry,
                entry_date=entry_date,
                description=description,
                lines_data=lines_data,
                user=request.user,
                reference=reference,
                post_now=post_now,
                request=request,
            )
            messages.success(
                request,
                f"تم {'ترحيل' if post_now else 'تحديث مسودة'} القيد ({je.entry_number}) بنجاح.",
            )
            return redirect('accounting_journal_detail', pk=je.pk)
        except ValidationError as exc:
            messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return _render_journal_form(request, entry=entry)


@require_POST
@require_permission('accounting:journals/create')
def accounting_journal_post(request, pk):
    denied_all = _require_gl_all_scope(request, 'manage')
    if denied_all:
        return denied_all
    entry, denied = _get_scoped_journal_or_forbidden(request, pk, 'manage')
    if denied:
        return denied
    try:
        je = AccountingPostingService.post_draft_entry(entry, request.user, request=request)
        messages.success(request, f"تم ترحيل القيد اليومي ({je.entry_number}) بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_journal_detail', pk=entry.pk)


@require_POST
@require_permission('accounting:journals/reverse')
def accounting_journal_reverse(request, pk):
    denied_all = _require_gl_all_scope(request, 'manage')
    if denied_all:
        return denied_all
    entry, denied = _get_scoped_journal_or_forbidden(request, pk, 'manage')
    if denied:
        return denied
    reason = (request.POST.get('reason') or '').strip()
    raw_rev_date = (request.POST.get('reversal_date') or '').strip()
    rev_date = _parse_iso_date(raw_rev_date, None) if raw_rev_date else None
    try:
        if not reason:
            raise ValidationError("يرجى إدخال سبب عكس القيد المحاسبي.")
        rev_je = AccountingPostingService.reverse_journal_entry(
            entry,
            user=request.user,
            reason=reason,
            reversal_date=rev_date,
            request=request,
        )
        messages.success(request, f"تم عكس القيد ({entry.entry_number}) بالقيد العكسي ({rev_je.entry_number}).")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_journal_detail', pk=entry.pk)


@require_POST
@require_permission('accounting:journals/create')
def accounting_journal_delete(request, pk):
    denied_all = _require_gl_all_scope(request, 'manage')
    if denied_all:
        return denied_all
    entry, denied = _get_scoped_journal_or_forbidden(request, pk, 'manage')
    if denied:
        return denied
    try:
        num = entry.entry_number
        AccountingPostingService.delete_draft_entry(entry, request.user, request=request)
        messages.success(request, f"تم حذف مسودة القيد ({num}) بنجاح.")
        return redirect('accounting_journals_list')
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
        return redirect('accounting_journal_detail', pk=entry.pk)


# ==============================================================================
# 4. FISCAL YEARS, PERIODS & YEAR-END CLOSING UI (/finance/periods/*)
# ==============================================================================

@require_permission('accounting:periods/view')
def accounting_periods_list(request):
    denied = _require_gl_all_scope(request, 'view')
    if denied:
        return denied
    AccountingSeedService.ensure_chart_of_accounts()
    fiscal_years = list(
        FiscalYear.objects.select_related('closed_by').prefetch_related('periods').order_by('-start_date')
    )
    period_counts = dict(
        JournalEntry.objects.filter(status__in=('posted', 'reversed'))
        .values('fiscal_period_id')
        .annotate(c=Count('id'))
        .values_list('fiscal_period_id', 'c')
    )
    draft_counts = dict(
        JournalEntry.objects.filter(status='draft')
        .values('fiscal_period_id')
        .annotate(c=Count('id'))
        .values_list('fiscal_period_id', 'c')
    )

    fy_cards = []
    for fy in fiscal_years:
        periods = sorted(fy.periods.all(), key=lambda p: (p.year, p.month))
        open_cnt = 0
        fy_drafts = 0
        for p in periods:
            p.posted_count = period_counts.get(p.id, 0)
            p.draft_count = draft_counts.get(p.id, 0)
            if p.status == 'open':
                open_cnt += 1
            fy_drafts += p.draft_count
        closing_je = JournalEntry.objects.filter(
            source_type='year_end_closing', source_model='fiscalyear', source_id=fy.pk, status='posted'
        ).first()
        fy_cards.append({
            'fy': fy,
            'periods': periods,
            'open_periods_count': open_cnt,
            'draft_count': fy_drafts,
            'closing_entry': closing_je,
        })

    cfg = AccountingSettings.get_settings()
    equity_accounts = list(Account.objects.filter(account_type='equity', is_active=True).order_by('code'))
    default_re_acc = cfg.retained_earnings_account or Account.objects.filter(code='3200').first()
    suggested_next_year = (max((fy.start_date.year for fy in fiscal_years), default=timezone.localdate().year) + 1)

    return render(request, 'accounting/periods_list.html', {
        'fy_cards': fy_cards,
        'equity_accounts': equity_accounts,
        'default_re_acc': default_re_acc,
        'suggested_next_year': suggested_next_year,
        'can_manage': (
            has_perm_or_admin(request.user, 'accounting:periods/manage')
            and ScopeResolutionService.get_user_scope(request.user, 'accounting', 'manage') == 'all'
        ),
        'can_view_journals': has_perm_or_admin(request.user, 'accounting:journals/list'),
    })


@require_POST
@require_permission('accounting:periods/manage')
def accounting_fiscal_year_create(request):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    raw_year = (request.POST.get('year') or '').strip()
    try:
        if not raw_year.isdigit():
            raise ValidationError("يرجى إدخال سنة مالية صالحة (4 أرقام).")
        fy = FiscalPeriodService.create_fiscal_year(int(raw_year), request.user, request=request)
        messages.success(request, f"تم إنشاء السنة المالية ({fy.name}) مع 12 فترة شهرية مفتوحة بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_periods_list')


@require_POST
@require_permission('accounting:periods/manage')
def accounting_period_close(request, pk):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    period = get_object_or_404(FiscalPeriod, pk=pk)
    try:
        FiscalPeriodService.close_period(period, request.user, request=request)
        messages.success(request, f"تم إغلاق الفترة المحاسبية ({period.year}-{period.month:02d}) بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_periods_list')


@require_POST
@require_permission('accounting:periods/manage')
def accounting_period_reopen(request, pk):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    period = get_object_or_404(FiscalPeriod, pk=pk)
    reason = (request.POST.get('reason') or '').strip()
    try:
        FiscalPeriodService.reopen_period(period, request.user, reason=reason, request=request)
        messages.success(request, f"تم إعادة فتح الفترة المحاسبية ({period.year}-{period.month:02d}) بنجاح.")
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_periods_list')


@require_POST
@require_permission('accounting:periods/manage')
def accounting_fiscal_year_close(request, pk):
    denied = _require_gl_all_scope(request, 'manage')
    if denied:
        return denied
    fy = get_object_or_404(FiscalYear, pk=pk)
    re_id = (request.POST.get('retained_earnings_account') or '').strip()
    re_acc = Account.objects.filter(pk=int(re_id)).first() if re_id.isdigit() else None
    raw_cdate = (request.POST.get('closing_date') or '').strip()
    c_date = _parse_iso_date(raw_cdate, fy.end_date) if raw_cdate else fy.end_date
    close_open_periods = request.POST.get('close_open_periods') == 'on'

    try:
        res = FiscalPeriodService.close_fiscal_year(
            fy,
            request.user,
            retained_earnings_account=re_acc,
            closing_date=c_date,
            close_open_periods=close_open_periods,
            request=request,
        )
        je_msg = f" بالقيد ({res['closing_entry'].entry_number})" if res['closing_entry'] else " (لا توجد أرصدة إيرادات أو مصروفات للإقفال)"
        messages.success(
            request,
            f"تم إقفال السنة المالية ({fy.name}) بنجاح{je_msg}. صافي النتيجة المرحّل: {res['net_income']:,.2f}.",
        )
    except ValidationError as exc:
        messages.error(request, ' '.join(exc.messages) if hasattr(exc, 'messages') else str(exc))
    return redirect('accounting_periods_list')
