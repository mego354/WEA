"""
Reusable Excel Import & Export Utilities for the ERP system.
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


def configure_excel_sheet_view(ws, is_first_sheet=False):
    """
    Configure cross-version Excel sheetView metadata without freeze panes.

    - Marks only the first worksheet tab as selected (`tabSelected=True`) so Excel
      never opens multi-sheet workbooks with all tabs grouped.
    - Never sets `freeze_panes`, `<pane>`, or split selections so generated `.xlsx`
      files open reliably across older and newer Excel versions.
    """
    sv = ws.views.sheetView[0]
    sv.tabSelected = True if is_first_sheet else None
    ws.freeze_panes = None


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
    include_company_legal_info=True,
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
    from master_data.formatting import build_brand_palette
    profile = CompanyProfile.get_settings()
    company_name = getattr(profile, 'company_name', '') or 'اسم الشركة'
    pal = build_brand_palette(getattr(profile, 'primary_color', None))
    hex_primary = "FF" + pal['primary'].lstrip('#').upper()
    hex_dark = "FF" + pal['dark'].lstrip('#').upper()
    hex_soft = "FF" + pal['soft'].lstrip('#').upper()
    if include_company_legal_info:
        reg_info = " | ".join(
            part for part in [
                getattr(profile, 'commercial_registry', ''),
                getattr(profile, 'tax_id', ''),
                getattr(profile, 'phone', ''),
            ] if part
        )
    else:
        reg_info = ""
    addr_info = getattr(profile, 'address', '') or ''
    title_text = report_title or sheet_title or 'تقرير البيانات'
    now_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M')
    actor_name = ''
    if user and getattr(user, 'is_authenticated', False):
        actor_name = getattr(user, 'name', '') or getattr(user, 'username', '')

    num_cols = max(1, len(columns))
    last_col_letter = get_column_letter(num_cols)

    # Dynamic Company Brand Palette
    brand_banner_fill = PatternFill(start_color=hex_soft, end_color=hex_soft, fill_type="solid")
    title_font = Font(name="Cairo", size=13, bold=True, color=hex_dark)
    meta_font = Font(name="Cairo", size=9, color="FF475569")

    header_fill = PatternFill(start_color=hex_primary, end_color=hex_primary, fill_type="solid")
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
    configure_excel_sheet_view(ws, is_first_sheet=True)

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


def _estimate_visual_width(text):
    """Estimate Excel column width accounting for wider Arabic glyphs and line breaks."""
    if text is None:
        return 0
    s = str(text)
    if not s:
        return 0
    best = 0
    for line in s.splitlines():
        w = 0.0
        for ch in line:
            code = ord(ch)
            if 0x0600 <= code <= 0x06FF or 0x0750 <= code <= 0x077F or 0xFB50 <= code <= 0xFEFF:
                w += 1.15
            else:
                w += 1.0
        if w > best:
            best = w
    return int(best + 0.99)


def _estimate_row_height(texts_and_widths, base_height=22, line_height=15.5, max_height=90):
    """Estimate row height so wrapped Arabic text never clips vertically."""
    max_lines = 1
    for txt, col_w in texts_and_widths:
        if not txt:
            continue
        s = str(txt)
        eff_w = max(int((col_w or 14) * 0.88), 8)
        total_lines = 0
        for para in s.splitlines() or ['']:
            vis = _estimate_visual_width(para)
            total_lines += max(1, (vis + eff_w - 1) // eff_w)
        if total_lines > max_lines:
            max_lines = total_lines
    if max_lines <= 1:
        return base_height
    return min(max_height, int(max_lines * line_height + 8))


def _style_merged_row(ws, row_idx, num_cols, fill=None, border=None):
    """Apply fill and border across every cell in a merged horizontal range."""
    for c_i in range(1, num_cols + 1):
        cell = ws.cell(row=row_idx, column=c_i)
        if fill is not None:
            cell.fill = fill
        if border is not None:
            cell.border = border


def _resolve_excel_num_format(col, safe_val, cell_fmt_hint=None):
    """Return openpyxl number_format string for a cell value and column/row metadata."""
    if cell_fmt_hint:
        if cell_fmt_hint == 'money':
            return '#,##0.00'
        if cell_fmt_hint == 'percent':
            return '0.0"%"'
        if cell_fmt_hint == 'int':
            return '#,##0'
        return cell_fmt_hint
    num_fmt = col.get('format')
    if num_fmt:
        if num_fmt == '0.0' and col.get('pdf_format') == 'percent':
            return '0.0"%"'
        return num_fmt
    pdf_fmt = col.get('pdf_format')
    if pdf_fmt == 'money':
        return '#,##0.00'
    if pdf_fmt == 'percent':
        return '0.0"%"'
    if pdf_fmt == 'int':
        return '#,##0'
    if isinstance(safe_val, float):
        return '#,##0.00'
    if isinstance(safe_val, int) and not isinstance(safe_val, bool):
        key_s = str(col.get('key') or '').lower()
        if not any(tok in key_s for tok in ('code', 'serial', 'phone', 'mobile', 'year', 'id')):
            return '#,##0'
    return None


def _extract_row_cell_value(item, col):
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
    return sanitize_excel_cell(val)


def export_multisheet_excel_response(
    sheets_spec,
    filename="report_export",
    report_title="تقرير النظام",
    filter_summary="",
    user=None,
    period_label="",
    include_company_legal_info=True,
):
    """
    Generate a styled, secure, multi-worksheet RTL .xlsx workbook with CompanyProfile branding,
    reporting period / active filter metadata banner, grouped sections with banners/subtotals,
    smart column widths, wrapped text with dynamic row heights, print setup, and Excel
    formula-injection sanitization.
    """
    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    from master_data.models import CompanyProfile
    from master_data.formatting import build_brand_palette
    profile = CompanyProfile.get_settings()
    company_name = getattr(profile, 'company_name', '') or 'اسم الشركة'
    pal = build_brand_palette(getattr(profile, 'primary_color', None))
    hex_primary = "FF" + pal['primary'].lstrip('#').upper()
    hex_dark = "FF" + pal['dark'].lstrip('#').upper()
    hex_soft = "FF" + pal['soft'].lstrip('#').upper()
    hex_100 = "FF" + pal['100'].lstrip('#').upper()
    if include_company_legal_info:
        reg_info = " | ".join(
            part for part in [
                getattr(profile, 'commercial_registry', ''),
                getattr(profile, 'tax_id', ''),
                getattr(profile, 'phone', ''),
            ] if part
        )
    else:
        reg_info = ""
    now_str = timezone.localtime(timezone.now()).strftime('%Y-%m-%d %H:%M')
    actor_name = ''
    if user and getattr(user, 'is_authenticated', False):
        actor_name = getattr(user, 'name', '') or getattr(user, 'username', '')

    # Dynamic Brand & Semantic Palette
    brand_banner_fill = PatternFill(start_color=hex_soft, end_color=hex_soft, fill_type="solid")
    filter_banner_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    kpi_ribbon_fill = PatternFill(start_color=hex_soft, end_color=hex_soft, fill_type="solid")
    group_banner_fill = PatternFill(start_color=hex_soft, end_color=hex_soft, fill_type="solid")
    subtotal_fill = PatternFill(start_color="FFF1F5F9", end_color="FFF1F5F9", fill_type="solid")
    summary_fill = PatternFill(start_color=hex_100, end_color=hex_100, fill_type="solid")
    callout_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    empty_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    subtable_header_fill = PatternFill(start_color="FF0F172A", end_color="FF0F172A", fill_type="solid")

    title_font = Font(name="Cairo", size=13, bold=True, color=hex_dark)
    meta_font = Font(name="Cairo", size=9, color="FF64748B")
    filter_font = Font(name="Cairo", size=9.5, bold=True, color="FF334155")
    kpi_ribbon_font = Font(name="Cairo", size=10, bold=True, color=hex_dark)
    group_banner_font = Font(name="Cairo", size=10.5, bold=True, color=hex_dark)
    subtotal_font = Font(name="Cairo", size=10, bold=True, color="FF1E293B")
    summary_font = Font(name="Cairo", size=10.5, bold=True, color="FF0F172A")
    empty_font = Font(name="Cairo", size=10, italic=True, color="FF64748B")
    subtable_header_font = Font(name="Cairo", size=10, bold=True, color="FFFFFFFF")

    header_fill = PatternFill(start_color=hex_primary, end_color=hex_primary, fill_type="solid")
    header_font = Font(name="Cairo", size=10.5, bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    alt_row_fill = PatternFill(start_color="FFF8FAFC", end_color="FFF8FAFC", fill_type="solid")
    white_row_fill = PatternFill(start_color="FFFFFFFF", end_color="FFFFFFFF", fill_type="solid")
    key_col_fill = PatternFill(start_color="FFF1F5F9", end_color="FFF1F5F9", fill_type="solid")

    thin_side = Side(border_style="thin", color="FFCBD5E1")
    teal_med_side = Side(border_style="medium", color=hex_dark)
    slate_med_side = Side(border_style="thin", color="FF94A3B8")
    cell_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    header_border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=teal_med_side)
    banner_border = Border(bottom=teal_med_side)
    group_border = Border(left=thin_side, right=thin_side, top=teal_med_side, bottom=thin_side)
    subtotal_border = Border(left=thin_side, right=thin_side, top=slate_med_side, bottom=slate_med_side)
    summary_border = Border(left=thin_side, right=thin_side, top=teal_med_side, bottom=teal_med_side)

    regular_font = Font(name="Cairo", size=10, color="FF0F172A")
    bold_regular_font = Font(name="Cairo", size=10, bold=True, color="FF0F172A")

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
        ws.views.sheetView[0].showGridLines = True
        ws.views.sheetView[0].tabSelected = True if idx == 1 else None

        stacked_sections = spec.get('stacked_sections')
        columns = spec.get('columns') or []
        if stacked_sections:
            max_stack_cols = max(
                [len(s.get('columns') or []) for s in stacked_sections if s.get('columns')] or [3]
            )
            num_cols = max(3, max_stack_cols)
        else:
            num_cols = max(1, len(columns))
        last_col_letter = get_column_letter(num_cols)
        section_title = spec.get('section_title') or title_candidate
        style_key_col = bool(spec.get('style_first_col_as_label'))

        # Precompute baseline column widths (expanded dynamically as rows are written)
        if stacked_sections:
            col_widths = [16] * num_cols
            for sub in stacked_sections:
                for c_i, col in enumerate(sub.get('columns') or []):
                    w_hint = max(10, int(col.get('width') or 14))
                    hdr_w = _estimate_visual_width(col.get('header', '')) + 5
                    col_widths[c_i] = max(col_widths[c_i], min(max(w_hint, hdr_w), 46))
        else:
            col_widths = [max(10, int(c.get('width') or 14)) for c in columns] if columns else [42]
            for c_i, col in enumerate(columns):
                hdr_w = _estimate_visual_width(col.get('header', '')) + 5
                if hdr_w > col_widths[c_i]:
                    col_widths[c_i] = min(hdr_w, 46)

        # Row 1: Brand + Report & Section Title
        title_text = sanitize_excel_cell(f"{company_name} — {report_title} | {section_title}")
        ws.cell(row=1, column=1, value=title_text)
        if num_cols > 1:
            ws.merge_cells(f"A1:{last_col_letter}1")
        _style_merged_row(ws, 1, num_cols, fill=brand_banner_fill, border=banner_border)
        c1 = ws.cell(row=1, column=1)
        c1.font = title_font
        c1.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
        ws.row_dimensions[1].height = 28

        # Row 2: Active Filters & Period Metadata
        filter_parts = [p for p in [period_label, filter_summary] if p]
        filter_line = " | ".join(filter_parts) if filter_parts else reg_info
        ws.cell(row=2, column=1, value=sanitize_excel_cell(filter_line))
        if num_cols > 1:
            ws.merge_cells(f"A2:{last_col_letter}2")
        _style_merged_row(ws, 2, num_cols, fill=filter_banner_fill)
        c2 = ws.cell(row=2, column=1)
        c2.font = filter_font
        c2.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
        total_sheet_w = max(sum(col_widths), 60)
        ws.row_dimensions[2].height = _estimate_row_height([(filter_line, total_sheet_w)], base_height=21, max_height=54)

        # Row 3: Export Timestamp + Actor + Company Info
        export_meta = f"تاريخ التصدير: {now_str}" + (f" | بواسطة: {actor_name}" if actor_name else "")
        if reg_info and filter_parts:
            export_meta = f"{export_meta} | {reg_info}"
        ws.cell(row=3, column=1, value=sanitize_excel_cell(export_meta))
        if num_cols > 1:
            ws.merge_cells(f"A3:{last_col_letter}3")
        _style_merged_row(ws, 3, num_cols, fill=white_row_fill)
        c3 = ws.cell(row=3, column=1)
        c3.font = meta_font
        c3.alignment = Alignment(horizontal="right", vertical="center")
        ws.row_dimensions[3].height = 19

        # Stacked Executive Summary sheet (multiple canonical summary tables/KPIs/callouts on one clean tab)
        if stacked_sections:
            ws.row_dimensions[4].height = 8
            s_row_idx = 5
            _stack_align_cache = {}

            def _get_s_align(pref):
                al = _stack_align_cache.get(pref)
                if al is None:
                    al = Alignment(horizontal=pref, vertical="center", wrap_text=True)
                    _stack_align_cache[pref] = al
                return al

            for sub in stacked_sections:
                sub_title = sub.get('section_title') or sub.get('title') or ''
                sub_cols = sub.get('columns') or []
                sub_span = max(1, len(sub_cols)) if sub_cols else num_cols
                sub_last_col = get_column_letter(sub_span)

                if sub_title:
                    ws.cell(row=s_row_idx, column=1, value=sanitize_excel_cell(sub_title))
                    if num_cols > 1:
                        ws.merge_cells(f"A{s_row_idx}:{last_col_letter}{s_row_idx}")
                    _style_merged_row(ws, s_row_idx, num_cols, fill=group_banner_fill, border=group_border)
                    bc = ws.cell(row=s_row_idx, column=1)
                    bc.font = group_banner_font
                    bc.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
                    ws.row_dimensions[s_row_idx].height = 25
                    s_row_idx += 1

                if sub.get('callout_message') and not sub_cols:
                    ws.cell(row=s_row_idx, column=1, value=sanitize_excel_cell(sub['callout_message']))
                    if num_cols > 1:
                        ws.merge_cells(f"A{s_row_idx}:{last_col_letter}{s_row_idx}")
                    _style_merged_row(ws, s_row_idx, num_cols, fill=callout_fill, border=cell_border)
                    cc = ws.cell(row=s_row_idx, column=1)
                    cc.font = filter_font
                    cc.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
                    ws.row_dimensions[s_row_idx].height = 28
                    s_row_idx += 2
                    continue

                if sub_cols:
                    for c_i, col in enumerate(sub_cols, start=1):
                        hc = ws.cell(row=s_row_idx, column=c_i, value=sanitize_excel_cell(col.get('header', '')))
                        hc.fill = header_fill
                        hc.font = header_font
                        hc.alignment = header_alignment
                        hc.border = header_border
                    ws.row_dimensions[s_row_idx].height = 26
                    s_row_idx += 1

                    sub_rows = list(sub.get('rows') or [])
                    sub_key_first = bool(sub.get('style_first_col_as_label'))
                    if not sub_rows:
                        empty_msg = sub.get('empty_message') or 'لا توجد بيانات مطابقة للفترة والفلاتر المحددة.'
                        ws.cell(row=s_row_idx, column=1, value=sanitize_excel_cell(empty_msg))
                        if sub_span > 1:
                            ws.merge_cells(f"A{s_row_idx}:{sub_last_col}{s_row_idx}")
                        _style_merged_row(ws, s_row_idx, sub_span, fill=empty_fill, border=cell_border)
                        ec = ws.cell(row=s_row_idx, column=1)
                        ec.font = empty_font
                        ec.alignment = Alignment(horizontal="center", vertical="center")
                        ws.row_dimensions[s_row_idx].height = 25
                        s_row_idx += 1
                    else:
                        for r_pos, item in enumerate(sub_rows):
                            r_fill = white_row_fill if (r_pos % 2 == 0) else alt_row_fill
                            row_fmt_hint = item.get('__cell_format__') if isinstance(item, dict) else None
                            texts_w = []
                            for c_i, col in enumerate(sub_cols, start=1):
                                safe_v = _extract_row_cell_value(item, col)
                                cell = ws.cell(row=s_row_idx, column=c_i, value=safe_v)
                                if sub_key_first and c_i == 1:
                                    cell.font = bold_regular_font
                                    cell.fill = key_col_fill
                                else:
                                    cell.font = regular_font
                                    cell.fill = r_fill
                                cell.border = cell_border
                                cell.alignment = _get_s_align(col.get('align') or 'right')
                                hint = None
                                if isinstance(row_fmt_hint, dict):
                                    hint = row_fmt_hint.get(col.get('key'))
                                elif row_fmt_hint and col.get('key') == 'value':
                                    hint = row_fmt_hint
                                num_fmt = _resolve_excel_num_format(col, safe_v, cell_fmt_hint=hint)
                                if num_fmt and isinstance(safe_v, (int, float)):
                                    cell.number_format = num_fmt
                                if safe_v != "":
                                    vis_w = _estimate_visual_width(safe_v) + 4
                                    if vis_w > col_widths[c_i - 1]:
                                        col_widths[c_i - 1] = min(vis_w, 48)
                                texts_w.append((safe_v, col_widths[c_i - 1]))
                            ws.row_dimensions[s_row_idx].height = _estimate_row_height(texts_w, base_height=22)
                            s_row_idx += 1

                    sub_sum = sub.get('summary_row')
                    if sub_sum and sub_rows:
                        for c_i, col in enumerate(sub_cols, start=1):
                            raw_sv = sub_sum.get(col.get('key'), "") if isinstance(sub_sum, dict) else ""
                            if isinstance(raw_sv, Decimal):
                                raw_sv = float(raw_sv)
                            elif raw_sv is None:
                                raw_sv = ""
                            safe_sv = sanitize_excel_cell(raw_sv)
                            cell = ws.cell(row=s_row_idx, column=c_i, value=safe_sv)
                            cell.font = summary_font
                            cell.fill = summary_fill
                            cell.border = summary_border
                            cell.alignment = _get_s_align(col.get('align') or 'right')
                            num_fmt = _resolve_excel_num_format(col, safe_sv)
                            if num_fmt and isinstance(safe_sv, (int, float)):
                                cell.number_format = num_fmt
                        ws.row_dimensions[s_row_idx].height = 24
                        s_row_idx += 1

                s_row_idx += 1

            for col_idx, width_val in enumerate(col_widths, start=1):
                ws.column_dimensions[get_column_letter(col_idx)].width = max(12, min(width_val, 50))
            configure_excel_sheet_view(ws, is_first_sheet=(idx == 1))
            ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
            ws.page_setup.paperSize = ws.PAPERSIZE_A4
            ws.sheet_properties.pageSetUpPr.fitToPage = True
            ws.page_setup.fitToWidth = 1
            ws.page_setup.fitToHeight = 0
            ws.print_title_rows = '1:3'
            continue

        # Callout-only sheet (for kind == 'callout')
        if spec.get('callout_message') and not columns:
            ws.row_dimensions[4].height = 8
            ws.cell(row=5, column=1, value=sanitize_excel_cell(spec['callout_message']))
            c5 = ws.cell(row=5, column=1)
            c5.font = filter_font
            c5.fill = callout_fill
            c5.border = cell_border
            c5.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
            ws.row_dimensions[5].height = 32
            ws.column_dimensions['A'].width = 72
            configure_excel_sheet_view(ws, is_first_sheet=(idx == 1))
            ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
            ws.page_setup.paperSize = ws.PAPERSIZE_A4
            continue

        # Row 4: Optional compact KPI Ribbon (or subtle spacer)
        kpi_ribbon = spec.get('kpi_ribbon')
        if kpi_ribbon:
            ws.cell(row=4, column=1, value=sanitize_excel_cell(kpi_ribbon))
            if num_cols > 1:
                ws.merge_cells(f"A4:{last_col_letter}4")
            _style_merged_row(ws, 4, num_cols, fill=kpi_ribbon_fill, border=cell_border)
            c4 = ws.cell(row=4, column=1)
            c4.font = kpi_ribbon_font
            c4.alignment = Alignment(horizontal="right", vertical="center", wrap_text=True)
            ws.row_dimensions[4].height = 24
            header_row_idx = 6
            ws.row_dimensions[5].height = 8
        else:
            ws.row_dimensions[4].height = 8
            header_row_idx = 5

        # Optional top summary table (legacy external callers only)
        top_summary = spec.get('top_summary_table')
        if top_summary and top_summary.get('columns'):
            ts_cols = top_summary['columns']
            ts_row = header_row_idx
            for c_i, col in enumerate(ts_cols, start=1):
                c = ws.cell(row=ts_row, column=c_i, value=sanitize_excel_cell(col.get('header', '')))
                c.fill = subtable_header_fill
                c.font = subtable_header_font
                c.alignment = header_alignment
                c.border = cell_border
            ws.row_dimensions[ts_row].height = 24
            ts_row += 1
            for s_item in (top_summary.get('rows') or []):
                for c_i, col in enumerate(ts_cols, start=1):
                    safe_v = _extract_row_cell_value(s_item, col)
                    c = ws.cell(row=ts_row, column=c_i, value=safe_v)
                    c.font = regular_font
                    c.fill = alt_row_fill if (ts_row % 2 == 1) else white_row_fill
                    c.border = cell_border
                    c.alignment = Alignment(horizontal=col.get('align') or 'center', vertical="center", wrap_text=True)
                    fmt = _resolve_excel_num_format(col, safe_v)
                    if fmt and isinstance(safe_v, (int, float)):
                        c.number_format = fmt
                ws.row_dimensions[ts_row].height = 21
                ts_row += 1
            header_row_idx = ts_row + 1

        # Main Table Header
        for col_idx, col in enumerate(columns, start=1):
            cell = ws.cell(row=header_row_idx, column=col_idx, value=sanitize_excel_cell(col.get('header', '')))
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = header_alignment
            cell.border = header_border
        ws.row_dimensions[header_row_idx].height = 28

        configure_excel_sheet_view(ws, is_first_sheet=(idx == 1))

        _ms_align_cache = {}

        def _get_align(align_pref):
            al = _ms_align_cache.get(align_pref)
            if al is None:
                al = Alignment(horizontal=align_pref, vertical="center", wrap_text=True)
                _ms_align_cache[align_pref] = al
            return al

        sampled_rows = 0

        def _write_data_row(r_idx, item, fill_obj, font_obj=regular_font, border_obj=cell_border, is_bold_first=False):
            nonlocal sampled_rows
            row_fmt_hint = item.get('__cell_format__') if isinstance(item, dict) else None
            texts_w = []
            for col_idx, col in enumerate(columns, start=1):
                safe_val = _extract_row_cell_value(item, col)
                cell = ws.cell(row=r_idx, column=col_idx, value=safe_val)
                if is_bold_first and col_idx == 1:
                    cell.font = bold_regular_font
                    cell.fill = key_col_fill
                else:
                    cell.font = font_obj
                    cell.fill = fill_obj
                cell.border = border_obj
                align_pref = col.get('align') or 'right'
                cell.alignment = _get_align(align_pref)

                hint = None
                if isinstance(row_fmt_hint, dict):
                    hint = row_fmt_hint.get(col.get('key'))
                elif row_fmt_hint and col.get('key') == 'value':
                    hint = row_fmt_hint
                num_fmt = _resolve_excel_num_format(col, safe_val, cell_fmt_hint=hint)
                if num_fmt and isinstance(safe_val, (int, float)):
                    cell.number_format = num_fmt

                if sampled_rows < 250 and safe_val != "":
                    vis_w = _estimate_visual_width(safe_val) + 4
                    if vis_w > col_widths[col_idx - 1]:
                        col_widths[col_idx - 1] = min(vis_w, 48)
                texts_w.append((safe_val, col_widths[col_idx - 1]))
            sampled_rows += 1
            ws.row_dimensions[r_idx].height = _estimate_row_height(texts_w, base_height=22)

        row_idx = header_row_idx + 1
        data_row_count = 0
        grouped_blocks = spec.get('grouped_blocks')

        if grouped_blocks:
            for blk in grouped_blocks:
                blk_name = blk.get('name') or 'مجموعة'
                blk_sub = blk.get('subtitle') or ''
                banner_txt = f"{blk_name} — {blk_sub}" if blk_sub else blk_name
                ws.cell(row=row_idx, column=1, value=sanitize_excel_cell(banner_txt))
                if num_cols > 1:
                    ws.merge_cells(f"A{row_idx}:{last_col_letter}{row_idx}")
                _style_merged_row(ws, row_idx, num_cols, fill=group_banner_fill, border=group_border)
                gc = ws.cell(row=row_idx, column=1)
                gc.font = group_banner_font
                gc.alignment = Alignment(horizontal="right", vertical="center")
                ws.row_dimensions[row_idx].height = 24
                row_idx += 1

                for r_pos, item in enumerate(blk.get('rows') or []):
                    cur_fill = white_row_fill if (r_pos % 2 == 0) else alt_row_fill
                    _write_data_row(row_idx, item, cur_fill)
                    row_idx += 1
                    data_row_count += 1

                sub_row = blk.get('subtotal_row')
                if sub_row:
                    _write_data_row(row_idx, sub_row, subtotal_fill, font_obj=subtotal_font, border_obj=subtotal_border)
                    ws.row_dimensions[row_idx].height = 23
                    row_idx += 1
        else:
            for item in (spec.get('rows') or []):
                is_even = (data_row_count % 2 == 0)
                current_fill = white_row_fill if is_even else alt_row_fill
                _write_data_row(row_idx, item, current_fill, is_bold_first=style_key_col)
                row_idx += 1
                data_row_count += 1

        # Empty State Message when zero rows
        if data_row_count == 0:
            empty_msg = spec.get('empty_message') or 'لا توجد بيانات مطابقة للفترة والفلاتر المحددة.'
            ws.cell(row=row_idx, column=1, value=sanitize_excel_cell(empty_msg))
            if num_cols > 1:
                ws.merge_cells(f"A{row_idx}:{last_col_letter}{row_idx}")
            _style_merged_row(ws, row_idx, num_cols, fill=empty_fill, border=cell_border)
            ec = ws.cell(row=row_idx, column=1)
            ec.font = empty_font
            ec.alignment = Alignment(horizontal="center", vertical="center")
            ws.row_dimensions[row_idx].height = 28
            row_idx += 1
        elif not grouped_blocks and num_cols >= 1:
            # Enable native Excel AutoFilter on flat data tables
            ws.auto_filter.ref = f"A{header_row_idx}:{last_col_letter}{row_idx - 1}"

        # Optional bold Grand Total / Summary Row
        summary_row = spec.get('summary_row')
        if summary_row and data_row_count > 0:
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
                cell.border = summary_border
                cell.alignment = _get_align(col.get('align') or 'right')
                num_fmt = _resolve_excel_num_format(col, safe_val)
                if num_fmt and isinstance(safe_val, (int, float)):
                    cell.number_format = num_fmt
            ws.row_dimensions[row_idx].height = 25
            row_idx += 1

        # Optional Bottom Summary Breakdown Table (placed BELOW detailed data so details come first)
        bottom_summary = spec.get('bottom_summary_table')
        if bottom_summary and bottom_summary.get('columns') and (bottom_summary.get('rows') or []):
            row_idx += 1
            bs_cols = bottom_summary['columns']
            bs_num = max(1, len(bs_cols))
            bs_last = get_column_letter(bs_num)
            if bottom_summary.get('title'):
                ws.cell(row=row_idx, column=1, value=sanitize_excel_cell(bottom_summary['title']))
                if bs_num > 1:
                    ws.merge_cells(f"A{row_idx}:{bs_last}{row_idx}")
                _style_merged_row(ws, row_idx, bs_num, fill=group_banner_fill, border=group_border)
                tc = ws.cell(row=row_idx, column=1)
                tc.font = group_banner_font
                tc.alignment = Alignment(horizontal="right", vertical="center")
                ws.row_dimensions[row_idx].height = 24
                row_idx += 1

            for c_i, col in enumerate(bs_cols, start=1):
                c = ws.cell(row=row_idx, column=c_i, value=sanitize_excel_cell(col.get('header', '')))
                c.fill = subtable_header_fill
                c.font = subtable_header_font
                c.alignment = header_alignment
                c.border = header_border
            ws.row_dimensions[row_idx].height = 25
            row_idx += 1

            for b_pos, s_item in enumerate(bottom_summary['rows']):
                b_fill = white_row_fill if (b_pos % 2 == 0) else alt_row_fill
                for c_i, col in enumerate(bs_cols, start=1):
                    safe_v = _extract_row_cell_value(s_item, col)
                    c = ws.cell(row=row_idx, column=c_i, value=safe_v)
                    c.font = regular_font
                    c.fill = b_fill
                    c.border = cell_border
                    c.alignment = _get_align(col.get('align') or 'center')
                    fmt = _resolve_excel_num_format(col, safe_v)
                    if fmt and isinstance(safe_v, (int, float)):
                        c.number_format = fmt
                ws.row_dimensions[row_idx].height = 21
                row_idx += 1

            bs_sum = bottom_summary.get('summary_row')
            if bs_sum:
                for c_i, col in enumerate(bs_cols, start=1):
                    safe_v = _extract_row_cell_value(bs_sum, col)
                    c = ws.cell(row=row_idx, column=c_i, value=safe_v)
                    c.font = summary_font
                    c.fill = summary_fill
                    c.border = summary_border
                    c.alignment = _get_align(col.get('align') or 'center')
                    fmt = _resolve_excel_num_format(col, safe_v)
                    if fmt and isinstance(safe_v, (int, float)):
                        c.number_format = fmt
                ws.row_dimensions[row_idx].height = 24
                row_idx += 1

        # Apply smart computed column widths
        for col_idx, width_val in enumerate(col_widths, start=1):
            ws.column_dimensions[get_column_letter(col_idx)].width = max(10, min(width_val, 50))

        # Landscape A4 Print Setup (fit all columns on 1 page wide, repeat title+header rows)
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.paperSize = ws.PAPERSIZE_A4
        ws.sheet_properties.pageSetUpPr.fitToPage = True
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        if header_row_idx <= 8:
            ws.print_title_rows = f'1:{header_row_idx}'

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

    from master_data.formatting import build_brand_palette, get_company_profile_safe
    pal = build_brand_palette(getattr(get_company_profile_safe(), 'primary_color', None))
    hex_primary = "FF" + pal['primary'].lstrip('#').upper()
    hex_dark = "FF" + pal['dark'].lstrip('#').upper()
    hex_soft = "FF" + pal['soft'].lstrip('#').upper()

    header_fill = PatternFill(start_color=hex_primary, end_color=hex_primary, fill_type="solid")
    header_font = Font(name="Cairo", size=11, bold=True, color="FFFFFFFF")
    header_alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    sample_fill = PatternFill(start_color=hex_soft, end_color=hex_soft, fill_type="solid")
    sample_font = Font(name="Cairo", size=10, italic=True, color=hex_dark)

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



# Section keys treated as summary / KPI / executive overview vs detailed record sheets
_EXECUTIVE_SUMMARY_SECTION_KEYS = frozenset({
    'summary',
    'visit_kpis',
    'customer_profile',
    'planned_vs_unplanned',
    'account_groups',
    'groups',
    'account_balance',
    'credit_info',
})

# Priority order for choosing the primary detailed worksheet placed FIRST in the workbook
_PRIMARY_DETAIL_PRIORITY = {
    'coverage_list': 1,
    'visited_accounts': 1,
    'unvisited_accounts': 1,
    'visit_history': 2,
    'visit_details': 2,
    'sales_and_returns': 2,
    'collections_summary': 3,
    'unsuccessful_visits': 4,
    'daily_activity': 5,
    'top_detailed_products': 6,
}


def _section_to_excel_spec(sec):
    """Convert a single canonical section dict into an Excel sheet/sub-table spec."""
    kind = sec.get('kind')
    title = sec.get('title') or 'قسم'
    sheet_title = (sec.get('sheet_title') or title)[:31]

    if kind == 'restricted':
        return {
            'key': sec.get('key') or '',
            'sheet_title': sheet_title,
            'section_title': title,
            'columns': [],
            'callout_message': sec.get('message') or f"القسم ({title}) مقيد بصلاحيات إضافية.",
            'callout_tone': 'amber',
            'is_summary': True,
        }
    if kind == 'callout':
        return {
            'key': sec.get('key') or '',
            'sheet_title': sheet_title,
            'section_title': title,
            'columns': [],
            'callout_message': sec.get('message') or '',
            'callout_tone': sec.get('tone') or 'slate',
            'is_summary': True,
        }
    if kind == 'kpi_grid':
        rows = [
            {
                'label': c.get('label', ''),
                'value': c.get('value', ''),
                'sub': c.get('sub', ''),
                '__cell_format__': {'value': c.get('format')} if c.get('format') else None,
            }
            for c in (sec.get('cards') or [])
        ]
        return {
            'key': sec.get('key') or '',
            'sheet_title': sheet_title,
            'section_title': title,
            'style_first_col_as_label': True,
            'columns': [
                {'header': 'المؤشر', 'key': 'label', 'width': 32, 'align': 'right'},
                {'header': 'القيمة', 'key': 'value', 'width': 20, 'align': 'center'},
                {'header': 'التفاصيل', 'key': 'sub', 'width': 44, 'align': 'right'},
            ],
            'rows': rows,
            'empty_message': sec.get('empty_message'),
            'is_summary': True,
        }
    if kind == 'key_value':
        rows = [
            {
                'label': it.get('label', ''),
                'value': it.get('value', ''),
                '__cell_format__': {'value': it.get('format')} if it.get('format') else None,
            }
            for it in (sec.get('items') or [])
        ]
        return {
            'key': sec.get('key') or '',
            'sheet_title': sheet_title,
            'section_title': title,
            'style_first_col_as_label': True,
            'columns': [
                {'header': 'البيان', 'key': 'label', 'width': 30, 'align': 'right'},
                {'header': 'القيمة', 'key': 'value', 'width': 44, 'align': 'right'},
            ],
            'rows': rows,
            'empty_message': sec.get('empty_message'),
            'is_summary': True,
        }
    if kind == 'table':
        sec_key = sec.get('key') or ''
        return {
            'key': sec_key,
            'sheet_title': sheet_title,
            'section_title': title,
            'columns': sec.get('columns') or [],
            'rows': sec.get('rows') or [],
            'summary_row': sec.get('summary_row'),
            'top_summary_table': sec.get('top_summary_table'),
            'empty_message': sec.get('empty_message'),
            'is_summary': sec_key in _EXECUTIVE_SUMMARY_SECTION_KEYS,
        }
    if kind == 'grouped_table':
        base_cols = list(sec.get('columns') or [])
        if not any(c.get('key') == 'group_name' for c in base_cols):
            base_cols.insert(0, {'header': 'المجموعة', 'key': 'group_name', 'width': 22, 'align': 'right'})

        grouped_blocks = []
        summary_rows = []
        grand_accounts = 0
        grand_visited = 0
        grand_unvisited = 0
        grand_visits_sum = 0

        # Render ONLY non-empty groups (exact parity with ERPReportPDFBuilder.add_grouped_tables)
        for grp in (sec.get('groups') or []):
            raw_rows = list(grp.get('rows') or [])
            if not raw_rows:
                continue
            g_name = grp.get('name') or 'مجموعة'
            g_rows = []
            g_visited = 0
            g_visits_sum = 0
            for r in raw_rows:
                r_copy = dict(r)
                r_copy['group_name'] = g_name
                g_rows.append(r_copy)
                cv = int(r.get('completed_visits') or 0)
                g_visits_sum += cv
                if cv > 0:
                    g_visited += 1
            g_total = len(g_rows)
            g_unvisited = g_total - g_visited
            g_cov_pct = grp.get('coverage_pct')
            if g_cov_pct is None:
                g_cov_pct = round((g_visited * 100.0) / g_total, 1) if g_total else 0.0

            grand_accounts += g_total
            grand_visited += g_visited
            grand_unvisited += g_unvisited
            grand_visits_sum += g_visits_sum

            summary_rows.append({
                'group_name': g_name,
                'accounts_count': g_total,
                'visited_count': g_visited,
                'unvisited_count': g_unvisited,
                'coverage_pct': g_cov_pct,
                'completed_visits_sum': g_visits_sum,
            })
            subtitle = grp.get('subtitle') or f"{g_total} حساب ({g_visited} مزار | {g_unvisited} غير مزار | تغطية {g_cov_pct}%)"
            subtotal_row = grp.get('summary_row') or {
                'group_name': f"إجمالي {g_name}",
                'name': f"{g_total} حساب ({g_visited} مزار / {g_unvisited} غير مزار)",
                'completed_visits': g_visits_sum,
            }
            grouped_blocks.append({
                'name': g_name,
                'subtitle': subtitle,
                'rows': g_rows,
                'subtotal_row': subtotal_row,
            })

        gt = sec.get('grand_totals') or {}
        eff_accounts = gt.get('total_accounts', grand_accounts)
        eff_visited = gt.get('visited_count', grand_visited)
        eff_unvisited = gt.get('unvisited_count', grand_unvisited)
        eff_visits_sum = gt.get('completed_visits_sum', grand_visits_sum)
        grand_cov_pct = gt.get(
            'coverage_pct',
            round((eff_visited * 100.0) / eff_accounts, 1) if eff_accounts else 0.0,
        )

        kpi_ribbon = (
            f"ملخص التغطية: إجمالي الحسابات {eff_accounts:,} | "
            f"المزارة {eff_visited:,} | غير المزارة {eff_unvisited:,} | "
            f"نسبة التغطية {grand_cov_pct:.1f}% | إجمالي الزيارات المكتملة {eff_visits_sum:,}"
        ) if eff_accounts else None

        grand_summary_row = sec.get('summary_row') or ({
            'group_name': 'الإجمالي العام',
            'name': f"{eff_accounts} حساب ({eff_visited} مزار / {eff_unvisited} غير مزار)",
            'completed_visits': eff_visits_sum,
        } if eff_accounts else None)

        bottom_summary = {
            'title': 'ملخص التغطية حسب مجموعات أنواع الحسابات',
            'columns': [
                {'header': 'المجموعة', 'key': 'group_name', 'width': 24, 'align': 'right'},
                {'header': 'إجمالي الحسابات', 'key': 'accounts_count', 'width': 16, 'align': 'center'},
                {'header': 'المزارة', 'key': 'visited_count', 'width': 14, 'align': 'center'},
                {'header': 'غير المزارة', 'key': 'unvisited_count', 'width': 14, 'align': 'center'},
                {'header': 'نسبة التغطية %', 'key': 'coverage_pct', 'width': 15, 'align': 'center', 'format': '0.0"%"'},
                {'header': 'إجمالي الزيارات', 'key': 'completed_visits_sum', 'width': 16, 'align': 'center'},
            ],
            'rows': summary_rows,
            'summary_row': {
                'group_name': 'الإجمالي العام',
                'accounts_count': eff_accounts,
                'visited_count': eff_visited,
                'unvisited_count': eff_unvisited,
                'coverage_pct': grand_cov_pct,
                'completed_visits_sum': eff_visits_sum,
            },
        } if summary_rows else None

        return {
            'key': sec.get('key') or 'coverage_list',
            'sheet_title': sheet_title,
            'section_title': title,
            'columns': base_cols,
            'grouped_blocks': grouped_blocks,
            'kpi_ribbon': kpi_ribbon,
            'summary_row': grand_summary_row,
            'bottom_summary_table': bottom_summary,
            'empty_message': sec.get('empty_message'),
            'is_summary': False,
        }
    return None


def export_structured_report_excel(payload, filename=None, user=None, include_company_legal_info=True):
    """
    Convert a structured report payload (identical to `ERPReportPDFBuilder` input)
    into a branded multi-sheet RTL Excel workbook (`HttpResponse`).

    Workbook layout:
    1. Main detailed report sheet FIRST and prominently (e.g., Coverage List,
       Visit History, Sales & Returns).
    2. Executive Summary sheet (`الملخص التنفيذي`) SECOND containing all KPI,
       profile, breakdown, account-group, and balance/credit summaries with the
       exact same totals and groupings as the PDF.
    3. Additional detailed sheets (e.g., Visit History, Unsuccessful Visits,
       Daily Activity, Collections, Top Detailed Products) only as needed.
    """
    detail_specs = []
    summary_specs = []

    for idx, sec in enumerate(payload.get('sections') or []):
        spec = _section_to_excel_spec(sec)
        if spec is None:
            continue
        spec['_orig_idx'] = idx
        if spec.pop('is_summary', False):
            summary_specs.append(spec)
        else:
            detail_specs.append(spec)

    # Order detail sheets so the primary detailed report sheet is always Sheet 1
    detail_specs.sort(key=lambda s: (_PRIMARY_DETAIL_PRIORITY.get(s.get('key') or '', 50), s['_orig_idx']))

    sheets_spec = []
    if detail_specs:
        # Sheet 1: Primary detailed report sheet
        sheets_spec.append(detail_specs[0])
        # Sheet 2: Executive Summary (when summary sections are present)
        if summary_specs:
            sheets_spec.append({
                'sheet_title': 'الملخص التنفيذي',
                'section_title': 'الملخص التنفيذي ومؤشرات الأداء',
                'stacked_sections': summary_specs,
            })
        # Sheets 3+: Remaining detailed sheets
        sheets_spec.extend(detail_specs[1:])
    elif summary_specs:
        # Summary-only report (e.g., selective export of KPIs/groups only)
        sheets_spec.append({
            'sheet_title': 'الملخص التنفيذي',
            'section_title': 'الملخص التنفيذي ومؤشرات الأداء',
            'stacked_sections': summary_specs,
        })

    from master_data.formatting import build_export_filename, get_company_profile_safe
    prof = get_company_profile_safe()
    slug = filename or payload.get('filename_prefix') or payload.get('slug') or 'report'
    today_s = timezone.localdate().strftime('%Y%m%d')
    out_name = slug if slug.endswith('.xlsx') else build_export_filename(f"{slug}_{today_s}", ext='xlsx', company=prof)
    default_title = f"تقرير {prof.company_name}" if prof and prof.company_name else "تقرير النظام"
    return export_multisheet_excel_response(
        sheets_spec=sheets_spec,
        filename=out_name,
        report_title=payload.get('title') or default_title,
        user=user,
        filter_summary=payload.get('filter_summary') or '',
        period_label=payload.get('period_label') or '',
        include_company_legal_info=include_company_legal_info,
    )
