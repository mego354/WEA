"""
Reusable Excel Import & Export Utilities for WEA Pharma ERP.
Using openpyxl for production-grade, secure, styled XLSX generation, template creation, and parsing.
"""

import io
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from django.http import HttpResponse
from django.utils import timezone
from django.db import transaction
import openpyxl
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

# Security: Characters that can trigger formula execution in spreadsheet software
FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def sanitize_excel_cell(val):
    """
    Sanitize text to prevent Excel Formula Injection (CSV/Formula injection).
    Prefixes risky leading characters with a single apostrophe.
    Preserves numbers, booleans, and dates as native values.
    """
    if val is None:
        return ""
    if isinstance(val, bool):
        return "نعم" if val else "لا"
    if isinstance(val, (int, float, Decimal)):
        return val
    if isinstance(val, (date, datetime)):
        return val
    
    val_str = str(val)
    if val_str and val_str.lstrip(' ').startswith(FORMULA_PREFIXES):
        return "'" + val_str
    return val_str


def export_to_excel_response(
    data,
    columns,
    filename="export",
    sheet_title="البيانات",
    report_title=None,
    user=None,
):
    """
    Generate a styled, secure .xlsx Excel file response with CompanyProfile branding.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = str(sheet_title)[:31]  # Excel limits sheet titles to 31 chars

    # Enable Right-to-Left for Arabic layout
    ws.sheet_view.rightToLeft = True

    # Load CompanyProfile dynamically (never hardcode company info)
    from master_data.models import CompanyProfile
    profile = CompanyProfile.get_settings()
    company_name = getattr(profile, 'company_name', '') or 'WEA Pharma'
    reg_info = " | ".join(
        part for part in [
            getattr(profile, 'commercial_registry', ''),
            getattr(profile, 'tax_id', ''),
            getattr(profile, 'phone', ''),
        ] if part
    )
    addr_info = getattr(profile, 'address', '') or ''
    title_text = report_title or sheet_title or 'تقرير البيانات'
    now_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M')
    actor_name = ''
    if user and getattr(user, 'is_authenticated', False):
        actor_name = getattr(user, 'name', '') or getattr(user, 'username', '')

    num_cols = max(1, len(columns))
    last_col_letter = get_column_letter(num_cols)

    # Styling Palettes (WEA Brand Teal #27BEBE)
    brand_banner_fill = PatternFill(start_color="FFF0FDFD", end_color="FFF0FDFD", fill_type="solid")
    title_font = Font(name="Cairo", size=13, bold=True, color="FF0F766E")
    meta_font = Font(name="Cairo", size=9, color="FF475569")

    header_fill = PatternFill(start_color="FF27BEBE", end_color="FF27BEBE", fill_type="solid")
    header_font = Font(name="Cairo", size=11, bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    alt_row_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    white_row_fill = PatternFill(start_color="FFFFFFFF", end_color="FFFFFFFF", fill_type="solid")

    thin_border_side = Side(border_style="thin", color="FFE2E8F0")
    cell_border = Border(left=thin_border_side, right=thin_border_side, top=thin_border_side, bottom=thin_border_side)

    regular_font = Font(name="Cairo", size=10, color="FF0F172A")

    # Company Branding & Report Title Header Rows (Rows 1..3)
    ws.cell(row=1, column=1, value=f"{company_name} — {title_text}")
    if num_cols > 1:
        ws.merge_cells(f"A1:{last_col_letter}1")
    c1 = ws.cell(row=1, column=1)
    c1.font = title_font
    c1.fill = brand_banner_fill
    c1.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[1].height = 26

    meta_parts = [p for p in [reg_info, addr_info] if p]
    ws.cell(row=2, column=1, value=" | ".join(meta_parts))
    if num_cols > 1:
        ws.merge_cells(f"A2:{last_col_letter}2")
    c2 = ws.cell(row=2, column=1)
    c2.font = meta_font
    c2.fill = brand_banner_fill
    c2.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[2].height = 18

    export_meta = f"تاريخ التصدير: {now_str}" + (f" | بواسطة: {actor_name}" if actor_name else "")
    ws.cell(row=3, column=1, value=export_meta)
    if num_cols > 1:
        ws.merge_cells(f"A3:{last_col_letter}3")
    c3 = ws.cell(row=3, column=1)
    c3.font = meta_font
    c3.alignment = Alignment(horizontal="right", vertical="center")
    ws.row_dimensions[3].height = 18

    # Write Table Header Row at Row 5
    header_row_idx = 5
    headers = [col.get('header', '') for col in columns]
    for col_idx, h_val in enumerate(headers, start=1):
        cell = ws.cell(row=header_row_idx, column=col_idx, value=h_val)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment
        cell.border = cell_border
    ws.row_dimensions[header_row_idx].height = 28
    ws.freeze_panes = f"A{header_row_idx + 1}"

    # Write Data Rows
    row_idx = header_row_idx + 1
    for item in data:
        row_values = []
        for col in columns:
            key = col.get('key')
            val = None
            if callable(key):
                try:
                    val = key(item)
                except Exception:
                    val = ""
            elif isinstance(item, dict):
                val = item.get(key, "")
            elif isinstance(item, (list, tuple)) and isinstance(key, int):
                val = item[key] if key < len(item) else ""
            else:
                val = getattr(item, str(key), "")
            
            # Format types
            if isinstance(val, (datetime, timezone.datetime)):
                val = val.strftime('%Y-%m-%d %H:%M')
            elif isinstance(val, date):
                val = val.strftime('%Y-%m-%d')
            elif isinstance(val, Decimal):
                val = float(val)
            elif isinstance(val, bool):
                val = "نعم" if val else "لا"
            elif val is None:
                val = ""
            
            row_values.append(sanitize_excel_cell(val))

        is_even = (row_idx % 2 == 0)
        current_fill = white_row_fill if is_even else alt_row_fill
        ws.row_dimensions[row_idx].height = 22

        # Precompute reusable Alignment objects per horizontal preference
        _align_cache = {}
        for col_idx, (col, val) in enumerate(zip(columns, row_values), start=1):
            cell = ws.cell(row=row_idx, column=col_idx, value=val)
            cell.font = regular_font
            cell.fill = current_fill
            cell.border = cell_border

            align_pref = col.get('align') or 'right'
            align_obj = _align_cache.get(align_pref)
            if align_obj is None:
                align_obj = Alignment(horizontal=align_pref, vertical="center")
                _align_cache[align_pref] = align_obj
            cell.alignment = align_obj

            num_format = col.get('format')
            if num_format:
                cell.number_format = num_format
            elif isinstance(val, float):
                cell.number_format = '#,##0.00'

        row_idx += 1

    # Auto-adjust column widths
    for col_idx, col in enumerate(columns, start=1):
        col_letter = get_column_letter(col_idx)
        specified_width = col.get('width')
        if specified_width:
            ws.column_dimensions[col_letter].width = specified_width
        else:
            header_len = len(str(col.get('header', '')))
            max_len = header_len
            for r in range(header_row_idx, min(row_idx, header_row_idx + 100)):
                cell_val = str(ws.cell(row=r, column=col_idx).value or '')
                max_len = max(max_len, len(cell_val))
            ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    # Save to BytesIO buffer
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    # Construct Response
    if not filename.endswith('.xlsx'):
        clean_filename = f"{filename}.xlsx"
    else:
        clean_filename = filename

    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{clean_filename}"'
    return response


def export_multisheet_excel_response(
    sheets_spec,
    filename="report_export",
    report_title="تقرير النظام",
    filter_summary="",
    user=None,
):
    """
    Generate a styled, secure, multi-worksheet RTL .xlsx workbook with CompanyProfile branding,
    reporting period / active filter metadata banner, and Excel formula-injection sanitization.

    `sheets_spec`: list of dicts:
        {
            'sheet_title': str (truncated cleanly to <=31 chars, deduplicated),
            'section_title': str (optional subtitle on sheet),
            'columns': [{'header': str, 'key': str|callable|int, 'width': int, 'align': str, 'format': str}],
            'rows': iterable of dicts/objects/tuples,
        }
    """
    wb = openpyxl.Workbook()
    # Remove default sheet; we create one per selected section
    wb.remove(wb.active)

    from master_data.models import CompanyProfile
    profile = CompanyProfile.get_settings()
    company_name = getattr(profile, 'company_name', '') or 'WEA Pharma'
    reg_info = " | ".join(
        part for part in [
            getattr(profile, 'commercial_registry', ''),
            getattr(profile, 'tax_id', ''),
            getattr(profile, 'phone', ''),
        ] if part
    )
    now_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M')
    actor_name = ''
    if user and getattr(user, 'is_authenticated', False):
        actor_name = getattr(user, 'name', '') or getattr(user, 'username', '')

    brand_banner_fill = PatternFill(start_color="FFF0FDFD", end_color="FFF0FDFD", fill_type="solid")
    filter_banner_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    title_font = Font(name="Cairo", size=12, bold=True, color="FF0F766E")
    meta_font = Font(name="Cairo", size=9, color="FF475569")
    filter_font = Font(name="Cairo", size=9, bold=True, color="FF0F172A")

    header_fill = PatternFill(start_color="FF27BEBE", end_color="FF27BEBE", fill_type="solid")
    header_font = Font(name="Cairo", size=10, bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    alt_row_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    white_row_fill = PatternFill(start_color="FFFFFFFF", end_color="FFFFFFFF", fill_type="solid")
    thin_side = Side(border_style="thin", color="FFE2E8F0")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    regular_font = Font(name="Cairo", size=10, color="FF0F172A")

    used_titles = set()
    invalid_chars = re.compile(r'[\[\]\*\?:/\\]')

    for idx, spec in enumerate(sheets_spec or [], start=1):
        raw_title = invalid_chars.sub(' ', str(spec.get('sheet_title') or f'قسم {idx}')).strip() or f'قسم {idx}'
        base_title = raw_title[:28]
        title_candidate = raw_title[:31]
        suffix = 2
        while title_candidate in used_titles:
            title_candidate = f"{base_title}_{suffix}"[:31]
            suffix += 1
        used_titles.add(title_candidate)

        ws = wb.create_sheet(title=title_candidate)
        ws.sheet_view.rightToLeft = True

        columns = spec.get('columns') or []
        num_cols = max(1, len(columns))
        last_col_letter = get_column_letter(num_cols)
        section_title = spec.get('section_title') or title_candidate

        # Row 1: Company + Report / Section Title
        ws.cell(row=1, column=1, value=sanitize_excel_cell(f"{company_name} — {report_title} | {section_title}"))
        if num_cols > 1:
            ws.merge_cells(f"A1:{last_col_letter}1")
        c1 = ws.cell(row=1, column=1)
        c1.font = title_font
        c1.fill = brand_banner_fill
        c1.alignment = Alignment(horizontal="right", vertical="center")
        ws.row_dimensions[1].height = 25

        # Row 2: Active Filters & Period Metadata
        filter_line = filter_summary or reg_info
        ws.cell(row=2, column=1, value=sanitize_excel_cell(filter_line))
        if num_cols > 1:
            ws.merge_cells(f"A2:{last_col_letter}2")
        c2 = ws.cell(row=2, column=1)
        c2.font = filter_font
        c2.fill = filter_banner_fill
        c2.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
        ws.row_dimensions[2].height = 20

        # Row 3: Export Timestamp + Actor
        export_meta = f"تاريخ التصدير: {now_str}" + (f" | بواسطة: {actor_name}" if actor_name else "")
        if reg_info and filter_summary:
            export_meta = f"{export_meta} | {reg_info}"
        ws.cell(row=3, column=1, value=sanitize_excel_cell(export_meta))
        if num_cols > 1:
            ws.merge_cells(f"A3:{last_col_letter}3")
        c3 = ws.cell(row=3, column=1)
        c3.font = meta_font
        c3.alignment = Alignment(horizontal="right", vertical="center")
        ws.row_dimensions[3].height = 18

        # Optional top summary table (e.g., Account Group summary at top of Coverage List sheet)
        header_row_idx = 5
        top_summary = spec.get('top_summary_table')
        if top_summary and top_summary.get('columns'):
            ts_cols = top_summary['columns']
            ts_sub_fill = PatternFill(start_color="FF0F172A", end_color="FF0F172A", fill_type="solid")
            ts_sub_font = Font(name="Cairo", size=10, bold=True, color="FFFFFFFF")
            ts_row = header_row_idx
            for c_i, col in enumerate(ts_cols, start=1):
                c = ws.cell(row=ts_row, column=c_i, value=sanitize_excel_cell(col.get('header', '')))
                c.fill = ts_sub_fill
                c.font = ts_sub_font
                c.alignment = header_alignment
                c.border = cell_border
            ws.row_dimensions[ts_row].height = 22
            ts_row += 1
            for s_item in (top_summary.get('rows') or []):
                for c_i, col in enumerate(ts_cols, start=1):
                    val = s_item.get(col.get('key'), '') if isinstance(s_item, dict) else ''
                    if isinstance(val, Decimal):
                        val = float(val)
                    safe_v = sanitize_excel_cell(val)
                    c = ws.cell(row=ts_row, column=c_i, value=safe_v)
                    c.font = regular_font
                    c.fill = alt_row_fill if (ts_row % 2 == 1) else white_row_fill
                    c.border = cell_border
                    c.alignment = Alignment(horizontal=col.get('align') or 'center', vertical="center")
                    if col.get('format') and isinstance(safe_v, (int, float)):
                        c.number_format = col['format']
                ws.row_dimensions[ts_row].height = 20
                ts_row += 1
            header_row_idx = ts_row + 1

        # Table Header
        for col_idx, col in enumerate(columns, start=1):
            cell = ws.cell(row=header_row_idx, column=col_idx, value=sanitize_excel_cell(col.get('header', '')))
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_alignment
            cell.border = cell_border
        ws.row_dimensions[header_row_idx].height = 26
        ws.freeze_panes = f"A{header_row_idx + 1}"

        # Data Rows (streamed cleanly via iterator)
        row_idx = header_row_idx + 1
        for item in (spec.get('rows') or []):
            is_even = (row_idx % 2 == 0)
            current_fill = white_row_fill if is_even else alt_row_fill
            for col_idx, col in enumerate(columns, start=1):
                key = col.get('key')
                if callable(key):
                    try:
                        val = key(item)
                    except Exception:
                        val = ""
                elif isinstance(item, dict):
                    val = item.get(key, "")
                elif isinstance(item, (list, tuple)) and isinstance(key, int):
                    val = item[key] if key < len(item) else ""
                else:
                    val = getattr(item, str(key), "")

                if isinstance(val, (datetime, timezone.datetime)):
                    val = timezone.localtime(val).strftime('%Y-%m-%d %H:%M') if timezone.is_aware(val) else val.strftime('%Y-%m-%d %H:%M')
                elif isinstance(val, date):
                    val = val.strftime('%Y-%m-%d')
                elif isinstance(val, Decimal):
                    val = float(val)
                elif isinstance(val, bool):
                    val = "نعم" if val else "لا"
                elif val is None:
                    val = ""

                safe_val = sanitize_excel_cell(val)
                cell = ws.cell(row=row_idx, column=col_idx, value=safe_val)
                cell.font = regular_font
                cell.fill = current_fill
                cell.border = cell_border
                align_pref = col.get('align') or 'right'
                if '_ms_align_cache' not in locals():
                    _ms_align_cache = {}
                align_obj = _ms_align_cache.get(align_pref)
                if align_obj is None:
                    align_obj = Alignment(horizontal=align_pref, vertical="center")
                    _ms_align_cache[align_pref] = align_obj
                cell.alignment = align_obj
                num_fmt = col.get('format')
                if num_fmt:
                    cell.number_format = num_fmt
                elif isinstance(safe_val, float):
                    cell.number_format = '#,##0.00'
            ws.row_dimensions[row_idx].height = 21
            row_idx += 1

        # Optional bold summary row (supports dict keyed by column key OR positional list)
        summary_row = spec.get('summary_row')
        if summary_row:
            summary_fill = PatternFill(start_color="FFE2E8F0", end_color="FFE2E8F0", fill_type="solid")
            summary_font = Font(name="Cairo", size=10, bold=True, color="FF0F172A")
            for col_idx, col in enumerate(columns, start=1):
                if isinstance(summary_row, dict):
                    val = summary_row.get(col.get('key'), "")
                elif isinstance(summary_row, (list, tuple)) and (col_idx - 1) < len(summary_row):
                    val = summary_row[col_idx - 1]
                else:
                    val = ""
                if isinstance(val, Decimal):
                    val = float(val)
                elif val is None:
                    val = ""
                safe_val = sanitize_excel_cell(val)
                cell = ws.cell(row=row_idx, column=col_idx, value=safe_val)
                cell.font = summary_font
                cell.fill = summary_fill
                cell.border = cell_border
                cell.alignment = Alignment(horizontal=col.get('align') or 'right', vertical="center")
                num_fmt = col.get('format')
                if num_fmt and isinstance(safe_val, (int, float)):
                    cell.number_format = num_fmt
                elif isinstance(safe_val, float):
                    cell.number_format = '#,##0.00'
            ws.row_dimensions[row_idx].height = 24
            row_idx += 1

        # Auto-size columns
        for col_idx, col in enumerate(columns, start=1):
            col_letter = get_column_letter(col_idx)
            specified_width = col.get('width')
            if specified_width:
                ws.column_dimensions[col_letter].width = specified_width
            else:
                max_len = len(str(col.get('header', '')))
                for r in range(header_row_idx, min(row_idx, header_row_idx + 80)):
                    max_len = max(max_len, len(str(ws.cell(row=r, column=col_idx).value or '')))
                ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 45)

    if not wb.sheetnames:
        ws = wb.create_sheet(title="ملخص")
        ws.sheet_view.rightToLeft = True
        ws.cell(row=1, column=1, value="لا توجد أقسام محددة للتصدير")

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    clean_filename = filename if filename.endswith('.xlsx') else f"{filename}.xlsx"
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    )
    response['Content-Disposition'] = f'attachment; filename="{clean_filename}"'
    return response


def generate_excel_template_response(columns, sample_rows=None, filename="template", sheet_title="نموذج الاستيراد"):
    """
    Generates a ready-to-fill Excel template with formatted headers and explanatory sample data.
    """
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = str(sheet_title)[:31]
    ws.sheet_view.rightToLeft = True

    header_fill = PatternFill(start_color="FF27BEBE", end_color="FF27BEBE", fill_type="solid")
    header_font = Font(name="Cairo", size=11, bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    sample_fill = PatternFill(start_color="FFF0FDFD", end_color="FFF0FDFD", fill_type="solid")
    sample_font = Font(name="Cairo", size=10, italic=True, color="FF0F766E")

    thin_border_side = Side(border_style="thin", color="FFE2E8F0")
    cell_border = Border(left=thin_border_side, right=thin_border_side, top=thin_border_side, bottom=thin_border_side)

    headers = [col.get('header', '') for col in columns]
    ws.append(headers)
    ws.row_dimensions[1].height = 28

    for col_idx in range(1, len(columns) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = header_alignment
        cell.border = cell_border

    if sample_rows:
        for r_idx, s_row in enumerate(sample_rows, start=2):
            ws.append(s_row)
            ws.row_dimensions[r_idx].height = 22
            for col_idx in range(1, len(columns) + 1):
                cell = ws.cell(row=r_idx, column=col_idx)
                cell.fill = sample_fill
                cell.font = sample_font
                cell.border = cell_border
                cell.alignment = Alignment(horizontal="right", vertical="center")

    for col_idx, col in enumerate(columns, start=1):
        col_letter = get_column_letter(col_idx)
        width = col.get('width', 18)
        ws.column_dimensions[col_letter].width = width

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    clean_filename = f"{filename}.xlsx" if not filename.endswith('.xlsx') else filename
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{clean_filename}"'
    return response


def export_error_report_response(errors_list, filename="import_errors"):
    """
    Generates a downloadable Excel file containing error details from an import operation.
    """
    columns = [
        {'header': 'رقم الصف', 'key': 'row_num', 'width': 12, 'align': 'center'},
        {'header': 'المعرف / الكود', 'key': 'identifier', 'width': 20, 'align': 'center'},
        {'header': 'الاسم / البيان', 'key': 'name', 'width': 30, 'align': 'right'},
        {'header': 'تفاصيل الخطأ', 'key': 'error', 'width': 50, 'align': 'right'},
    ]
    return export_to_excel_response(errors_list, columns, filename=filename, sheet_title="تقرير الأخطاء")


class ExcelImportParser:
    """
    Parser for handling uploaded Excel files safely, validating headers,
    performing row-by-row dry-run validation, and detecting duplicates.
    """
    def __init__(self, uploaded_file, column_mapping, max_size_mb=10):
        self.uploaded_file = uploaded_file
        self.column_mapping = column_mapping  # Dict of canonical_field: [accepted_header_names]
        self.max_size_mb = max_size_mb
        self.errors = []
        self.warnings = []
        self.rows_data = []
        self.matched_headers = {}

    def validate_file(self):
        """Validate file size and magic extension"""
        if not self.uploaded_file:
            self.errors.append("لم يتم رفع أي ملف.")
            return False
        
        # Check size
        if self.uploaded_file.size > self.max_size_mb * 1024 * 1024:
            self.errors.append(f"حجم الملف يتجاوز الحد المسموح به ({self.max_size_mb} ميجابايت).")
            return False

        # Check name (strictly .xlsx — reject macro-enabled .xlsm)
        if not self.uploaded_file.name.lower().endswith('.xlsx'):
            self.errors.append("صيغة الملف غير مدعومة. يرجى رفع ملف Excel بصيغة .xlsx فقط.")
            return False

        # Verify ZIP header (magic bytes: PK\x03\x04)
        try:
            self.uploaded_file.seek(0)
            magic = self.uploaded_file.read(4)
            self.uploaded_file.seek(0)
            if magic != b'PK\x03\x04':
                self.errors.append("الملف المرفوع ليس ملف Excel بصيغة OpenXML صالحة.")
                return False
        except Exception:
            pass

        return True

    def parse(self):
        """Parse rows and map to canonical dictionary keys"""
        if not self.validate_file():
            return False

        try:
            wb = openpyxl.load_workbook(self.uploaded_file, read_only=True, data_only=True)
            ws = wb.active
        except Exception as e:
            self.errors.append(f"فشل قراءة ملف Excel: {str(e)}")
            return False

        try:
            rows_iter = ws.iter_rows(values_only=True)
            header_row = next(rows_iter, None)
            if not header_row or not any(v is not None for v in header_row):
                self.errors.append("الملف المرفوع فارغ أو لا يحتوي على صف عناوين.")
                return False

            # Match headers to column_mapping
            header_index_map = {}
            for col_idx, raw_val in enumerate(header_row, start=1):
                val = str(raw_val or '').strip()
                if not val:
                    continue
                for canonical_key, aliases in self.column_mapping.items():
                    for alias in aliases:
                        if val.lower() == alias.lower():
                            header_index_map[canonical_key] = col_idx
                            self.matched_headers[canonical_key] = val
                            break

            # Read rows with bounded safety limit to prevent OOM
            max_rows = getattr(self, 'max_rows', 5000)
            row_num = 2
            for row in rows_iter:
                if not any(row):
                    row_num += 1
                    continue
                if len(self.rows_data) >= max_rows:
                    self.errors.append(f"عدد الصفوف يتجاوز الحد الأقصى المسموح به ({max_rows} صف).")
                    return False

                row_dict = {'__row_num__': row_num}
                for canonical_key, col_idx in header_index_map.items():
                    val = row[col_idx - 1] if col_idx - 1 < len(row) else None
                    if isinstance(val, str):
                        val = val.strip()
                    row_dict[canonical_key] = val

                self.rows_data.append(row_dict)
                row_num += 1
        finally:
            try:
                wb.close()
            except Exception:
                pass

        return len(self.errors) == 0


def parse_decimal_safe(val, default=Decimal('0.00')):
    """Safely parse decimal value from Excel cell (handles numbers, strings with currency/commas)."""
    if val is None or val == "":
        return default
    if isinstance(val, (int, float, Decimal)):
        try:
            return Decimal(str(val)).quantize(Decimal('0.01'))
        except (InvalidOperation, ValueError):
            return default
    try:
        s = str(val).strip()
        # Find numeric component like -123.45 or 1,234.56
        match = re.search(r'[-+]?\d+(?:,\d+)*(?:\.\d+)?', s)
        if match:
            clean_str = match.group(0).replace(',', '')
            return Decimal(clean_str).quantize(Decimal('0.01'))
        return default
    except (InvalidOperation, ValueError):
        return default


def parse_boolean_safe(val, default=True):
    """Safely parse boolean value from Arabic/English Excel cell values."""
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return val
    s = str(val).strip().lower()
    if s in ['نعم', 'true', '1', 'yes', 'صحيح', 'متاح', 'نشط']:
        return True
    if s in ['لا', 'false', '0', 'no', 'خطأ', 'غير متاح', 'معطل']:
        return False
    return default



def export_structured_report_excel(payload, filename=None, user=None):
    """
    Convert a structured report payload (identical to `ERPReportPDFBuilder` input)
    into a branded multi-sheet RTL Excel workbook (`HttpResponse`).
    Guarantees 100% calculation parity between HTML, PDF, and Excel exports.
    """
    sheets_spec = []
    for sec in (payload.get('sections') or []):
        kind = sec.get('kind')
        title = sec.get('title') or 'قسم'
        sheet_title = (sec.get('sheet_title') or title)[:31]

        if kind == 'restricted':
            continue
        elif kind == 'kpi_grid':
            rows = [
                {
                    'label': c.get('label', ''),
                    'value': c.get('value', ''),
                    'sub': c.get('sub', ''),
                }
                for c in (sec.get('cards') or [])
            ]
            sheets_spec.append({
                'sheet_title': sheet_title,
                'section_title': title,
                'columns': [
                    {'header': 'المؤشر', 'key': 'label', 'width': 32, 'align': 'right'},
                    {'header': 'القيمة', 'key': 'value', 'width': 18, 'align': 'center'},
                    {'header': 'التفاصيل', 'key': 'sub', 'width': 42, 'align': 'right'},
                ],
                'rows': rows,
            })
        elif kind == 'key_value':
            rows = [
                {'label': it.get('label', ''), 'value': it.get('value', '')}
                for it in (sec.get('items') or [])
            ]
            sheets_spec.append({
                'sheet_title': sheet_title,
                'section_title': title,
                'columns': [
                    {'header': 'البيان', 'key': 'label', 'width': 28, 'align': 'right'},
                    {'header': 'القيمة', 'key': 'value', 'width': 44, 'align': 'right'},
                ],
                'rows': rows,
            })
        elif kind == 'table':
            sheets_spec.append({
                'sheet_title': sheet_title,
                'section_title': title,
                'columns': sec.get('columns') or [],
                'rows': sec.get('rows') or [],
                'summary_row': sec.get('summary_row'),
                'top_summary_table': sec.get('top_summary_table'),
            })
        elif kind == 'grouped_table':
            # Decision 1: Single sheet sorted by Account Group with `المجموعة` column + top summary table
            flat_rows = []
            summary_rows = []
            for grp in (sec.get('groups') or []):
                g_name = grp.get('name') or 'مجموعة'
                g_rows = list(grp.get('rows') or [])
                summary_rows.append({
                    'group_name': g_name,
                    'accounts_count': len(g_rows),
                    'visited_count': sum(1 for r in g_rows if (r.get('completed_visits') or 0) > 0),
                    'unvisited_count': sum(1 for r in g_rows if (r.get('completed_visits') or 0) == 0),
                })
                for r in g_rows:
                    r_copy = dict(r)
                    r_copy['group_name'] = g_name
                    flat_rows.append(r_copy)

            base_cols = list(sec.get('columns') or [])
            if not any(c.get('key') == 'group_name' for c in base_cols):
                base_cols.insert(0, {'header': 'المجموعة', 'key': 'group_name', 'width': 22, 'align': 'right'})

            top_summary = sec.get('top_summary_table') or {
                'columns': [
                    {'header': 'المجموعة', 'key': 'group_name', 'width': 24, 'align': 'right'},
                    {'header': 'إجمالي الحسابات', 'key': 'accounts_count', 'width': 16, 'align': 'center'},
                    {'header': 'المزارة', 'key': 'visited_count', 'width': 14, 'align': 'center'},
                    {'header': 'غير المزارة', 'key': 'unvisited_count', 'width': 14, 'align': 'center'},
                ],
                'rows': summary_rows,
            }
            sheets_spec.append({
                'sheet_title': sheet_title,
                'section_title': title,
                'columns': base_cols,
                'rows': flat_rows,
                'top_summary_table': top_summary if summary_rows else None,
            })

    slug = filename or payload.get('filename_prefix') or payload.get('slug') or 'report'
    today_s = timezone.localdate().strftime('%Y%m%d')
    out_name = slug if slug.endswith('.xlsx') else f"{slug}_{today_s}.xlsx"
    return export_multisheet_excel_response(
        sheets_spec=sheets_spec,
        filename=out_name,
        report_title=payload.get('title') or 'تقرير WEA Pharma ERP',
        user=user,
        filter_summary=payload.get('filter_summary') or '',
    )
