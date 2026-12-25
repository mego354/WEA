"""
Unified Declarative PDF Report Generator for the ERP system.

Built on ReportLab + Arabic RTL primitives from `master_data.pdf_core`.
Accepts structured content blocks (KPI grids, key-value metadata, tables,
grouped tables with sub-headers, callouts, empty states) and produces clean,
colorful, print-friendly A4 Portrait/Landscape PDFs with repeated headers
and `صفحة X من Y` pagination.
"""

import io
from datetime import date, datetime
from decimal import Decimal

from django.http import HttpResponse
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.platypus import KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from master_data.pdf_core import (
    AMBER_700,
    AMBER_SOFT,
    EMERALD_700,
    EMERALD_SOFT,
    INDIGO_700,
    INDIGO_SOFT,
    ROSE_700,
    ROSE_SOFT,
    SLATE_50,
    SLATE_100,
    SLATE_200,
    SLATE_500,
    SLATE_700,
    SLATE_900,
    TEAL_BRAND,
    TEAL_DARK,
    TEAL_SOFT,
    NumberedCanvas,
    _build_header,
    _ensure_arabic_fonts,
    _get_styles,
    _xml_escape,
    ar,
    fmt_money,
    fmt_qty,
    get_brand_colors,
    rtl_kv_paragraph,
)
from master_data.formatting import build_export_filename, get_company_profile_safe


DEFAULT_MAX_PDF_ROWS = 2500

TONE_STYLES = {
    "teal": (TEAL_SOFT, TEAL_DARK),
    "brand": (TEAL_SOFT, TEAL_DARK),
    "emerald": (EMERALD_SOFT, EMERALD_700),
    "rose": (ROSE_SOFT, ROSE_700),
    "amber": (AMBER_SOFT, AMBER_700),
    "indigo": (INDIGO_SOFT, INDIGO_700),
    "slate": (SLATE_50, SLATE_900),
}


def _format_cell_value(val, fmt=None):
    if val is None or val == "":
        return "—"
    if isinstance(val, (datetime, timezone.datetime)):
        dt = timezone.localtime(val) if timezone.is_aware(val) else val
        return dt.strftime("%Y-%m-%d %H:%M")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, bool):
        return "نعم" if val else "لا"
    if isinstance(val, (Decimal, float, int)):
        if fmt == "percent":
            return f"{float(val):.1f}%"
        if fmt == "money":
            return f"{Decimal(str(val)):,.2f}"
        if fmt == "int":
            return f"{int(val):,}"
        if isinstance(val, (Decimal, float)):
            return f"{float(val):,.2f}" if not float(val).is_integer() else f"{int(val):,}"
        return f"{val:,}"
    return str(val)


def _extract_value(item, key):
    if callable(key):
        try:
            return key(item)
        except Exception:
            return ""
    if isinstance(item, dict):
        return item.get(key, "")
    if isinstance(item, (list, tuple)) and isinstance(key, int):
        return item[key] if key < len(item) else ""
    return getattr(item, str(key), "")


class ERPReportPDFBuilder:
    """
    Reusable, structured PDF generator for all reports and analytical exports.
    """

    def __init__(
        self,
        title,
        subtitle="",
        period_label="",
        filter_summary="",
        user=None,
        orientation="portrait",
        include_company_info=True,
        include_company_legal_info=True,
        max_rows_per_table=DEFAULT_MAX_PDF_ROWS,
    ):
        self.title = title
        self.subtitle = subtitle
        self.period_label = period_label
        self.filter_summary = filter_summary
        self.user = user
        self.orientation = "landscape" if orientation == "landscape" else "portrait"
        self.include_company_info = include_company_info
        self.include_company_legal_info = include_company_legal_info
        self.max_rows_per_table = max_rows_per_table

        self.pagesize = landscape(A4) if self.orientation == "landscape" else A4
        self.margin_x = 12 * mm
        self.margin_top = 12 * mm
        self.margin_bottom = 17 * mm
        self.content_width = self.pagesize[0] - (2 * self.margin_x)

        self.brand_color, self.brand_dark, self.brand_soft = get_brand_colors()
        self.styles = _get_styles()
        self.story = []
        self._init_header()

    def _init_header(self):
        extra_meta = []
        if self.subtitle:
            extra_meta.append(("الوصف", self.subtitle))
        if self.filter_summary:
            extra_meta.append(("الفلاتر", self.filter_summary))
        _build_header(
            self.story,
            self.styles,
            doc_title=self.title,
            doc_number="",
            doc_date_str=self.period_label or timezone.localdate().isoformat(),
            include_company_info=self.include_company_info,
            include_company_legal_info=self.include_company_legal_info,
            extra_meta=extra_meta,
            content_width=self.content_width,
        )

    def _section_banner(self, title, badge_text=""):
        title_p = Paragraph(ar(title), self.styles["h2"])
        if badge_text:
            badge_p = Paragraph(f"<b>{ar(badge_text)}</b>", self.styles["td_bold_c"])
            t = Table([[badge_p, title_p]], colWidths=[36 * mm, self.content_width - 36 * mm])
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), SLATE_100),
                ("BACKGROUND", (0, 0), (0, 0), self.brand_soft),
                ("LINEAFTER", (1, 0), (1, 0), 3, self.brand_color),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]))
        else:
            t = Table([[title_p]], colWidths=[self.content_width])
            t.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), SLATE_100),
                ("LINEAFTER", (0, 0), (0, 0), 3, self.brand_color),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 5),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]))
        return t

    def add_callout(self, text, tone="slate"):
        bg, fg = TONE_STYLES.get(tone, (SLATE_50, SLATE_700))
        p = Paragraph(ar(text), self.styles["body"])
        t = Table([[p]], colWidths=[self.content_width])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), bg),
            ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
            ("LINEAFTER", (0, 0), (0, 0), 2.5, fg),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 8),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ]))
        self.story.append(t)
        self.story.append(Spacer(1, 3.5 * mm))

    def add_empty_state(self, message="لا توجد بيانات مطابقة للشروط المحددة."):
        p = Paragraph(ar(message), self.styles["small_muted_c"])
        t = Table([[p]], colWidths=[self.content_width])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
            ("BOX", (0, 0), (-1, -1), 0.5, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 10),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
        ]))
        self.story.append(t)
        self.story.append(Spacer(1, 4 * mm))

    def add_kpi_grid(self, cards, title=None, cols=4):
        """Render tinted metric cards in RTL order (cols per row)."""
        if title:
            self.story.append(self._section_banner(title))
            self.story.append(Spacer(1, 2.5 * mm))
        if not cards:
            self.add_empty_state()
            return

        cols = max(1, min(cols, len(cards)))
        col_w = self.content_width / cols

        rows_data = []
        style_cmds = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("GRID", (0, 0), (-1, -1), 0.5, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]

        for row_idx in range(0, len(cards), cols):
            chunk = list(cards[row_idx:row_idx + cols])
            while len(chunk) < cols:
                chunk.append(None)
            # Reverse for RTL visual order (first card on right)
            rtl_chunk = list(reversed(chunk))
            pdf_row = []
            r_num = row_idx // cols
            for c_idx, card in enumerate(rtl_chunk):
                if card is None:
                    pdf_row.append("")
                    style_cmds.append(("BACKGROUND", (c_idx, r_num), (c_idx, r_num), colors.white))
                    continue
                bg, accent = TONE_STYLES.get(card.get("tone", "slate"), (SLATE_50, SLATE_900))
                cell_parts = [
                    Paragraph(ar(card.get("label", "")), self.styles["kpi_label"]),
                    Paragraph(
                        f'<font color="{accent.hexval()}">{ar(_format_cell_value(card.get("value"), card.get("format")))}</font>',
                        self.styles["kpi_val"],
                    ),
                ]
                if card.get("sub"):
                    cell_parts.append(Paragraph(ar(card["sub"]), self.styles["kpi_sub"]))
                pdf_row.append(cell_parts)
                style_cmds.append(("BACKGROUND", (c_idx, r_num), (c_idx, r_num), bg))
            rows_data.append(pdf_row)

        tbl = Table(rows_data, colWidths=[col_w] * cols)
        tbl.setStyle(TableStyle(style_cmds))
        self.story.append(tbl)
        self.story.append(Spacer(1, 4.5 * mm))

    def add_key_value_grid(self, items, title=None, cols=2):
        """Render key-value profile pairs cleanly in RTL grid."""
        if title:
            self.story.append(self._section_banner(title))
            self.story.append(Spacer(1, 2 * mm))
        if not items:
            self.add_empty_state()
            return

        cols = max(1, min(cols, 3))
        col_w = self.content_width / cols
        rows_data = []
        for idx in range(0, len(items), cols):
            chunk = list(items[idx:idx + cols])
            while len(chunk) < cols:
                chunk.append(None)
            rtl_chunk = list(reversed(chunk))
            row = []
            for item in rtl_chunk:
                if not item:
                    row.append("")
                else:
                    raw_val = _format_cell_value(item.get("value"), item.get("format"))
                    row.append(rtl_kv_paragraph(item.get("label", ""), raw_val, self.styles["body"]))
            rows_data.append(row)

        tbl = Table(rows_data, colWidths=[col_w] * cols)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
            ("GRID", (0, 0), (-1, -1), 0.4, SLATE_200),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
        ]))
        self.story.append(tbl)
        self.story.append(Spacer(1, 4 * mm))

    def _compute_col_widths(self, columns):
        weights = [float(col.get("pdf_weight") or col.get("width") or 16) for col in columns]
        total_w = sum(weights) or 1.0
        return [(w / total_w) * self.content_width for w in weights]

    def _build_data_table(self, columns, rows, summary_row=None):
        col_widths = self._compute_col_widths(columns)
        rtl_cols = list(reversed(columns))
        rtl_widths = list(reversed(col_widths))

        reg_font, _ = _ensure_arabic_fonts()
        cell_font_size = 7.8
        # Horizontal padding is 4pt left + 4pt right = 8pt; keep small safety buffer for wrapping
        col_usable_widths = [max(w - 9.0, 12.0) for w in rtl_widths]
        col_meta = [
            (
                col.get("key"),
                col.get("pdf_format"),
                col.get("align", "right"),
                self.styles["td_c" if col.get("align") == "center" else ("td_l" if col.get("align") == "left" else "td_r")],
                col_usable_widths[ci],
            )
            for ci, col in enumerate(rtl_cols)
        ]

        header_row = [Paragraph(ar(col.get("header", "")), self.styles["th"]) for col in rtl_cols]
        table_data = [header_row]

        truncated = False
        row_count = 0
        width_cache = {}
        for item in rows:
            if row_count >= self.max_rows_per_table:
                truncated = True
                break
            pdf_row = []
            for key, pdf_fmt, _, p_style, usable_w in col_meta:
                raw = _extract_value(item, key)
                txt = _format_cell_value(raw, pdf_fmt)
                shaped = ar(txt, escape_xml=False)
                # Fast path: render short single-line cells as plain strings styled by TableStyle
                # (avoids thousands of Paragraph XML-parse + wrap passes while keeping identical visuals).
                if "\n" not in shaped and len(shaped) <= 40:
                    w = width_cache.get(shaped)
                    if w is None:
                        w = stringWidth(shaped, reg_font, cell_font_size)
                        width_cache[shaped] = w
                    if w <= usable_w:
                        pdf_row.append(shaped)
                        continue
                pdf_row.append(Paragraph(_xml_escape(shaped), p_style))
            table_data.append(pdf_row)
            row_count += 1

        has_summary = bool(summary_row)
        if has_summary:
            sum_cells = []
            for col_idx, col in enumerate(rtl_cols):
                orig_idx = len(columns) - 1 - col_idx
                if isinstance(summary_row, dict):
                    raw = summary_row.get(col.get("key"), "")
                elif isinstance(summary_row, (list, tuple)) and orig_idx < len(summary_row):
                    raw = summary_row[orig_idx]
                else:
                    raw = ""
                txt = "" if raw in (None, "") else _format_cell_value(raw, col.get("pdf_format"))
                align = col.get("align", "right")
                st_key = "td_bold_c" if align == "center" else ("td_bold_l" if align == "left" else "td_bold_r")
                sum_cells.append(Paragraph(ar(txt), self.styles[st_key]))
            table_data.append(sum_cells)

        tbl = Table(table_data, colWidths=rtl_widths, repeatRows=1)
        body_end_row = -2 if has_summary else -1
        style_cmds = [
            ("BACKGROUND", (0, 0), (-1, 0), SLATE_900),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("ROWBACKGROUNDS", (0, 1), (-1, body_end_row), [colors.white, SLATE_50]),
            ("FONTNAME", (0, 1), (-1, body_end_row), reg_font),
            ("FONTSIZE", (0, 1), (-1, body_end_row), cell_font_size),
            ("LEADING", (0, 1), (-1, body_end_row), 10.5),
            ("TEXTCOLOR", (0, 1), (-1, body_end_row), SLATE_700),
            ("GRID", (0, 0), (-1, -1), 0.35, SLATE_200),
            ("TOPPADDING", (0, 0), (-1, -1), 4.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("LEFTPADDING", (0, 0), (-1, -1), 4),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ]
        for ci, (_, _, align, _, _) in enumerate(col_meta):
            rl_align = "CENTER" if align == "center" else ("LEFT" if align == "left" else "RIGHT")
            style_cmds.append(("ALIGN", (ci, 1), (ci, body_end_row), rl_align))
        if has_summary:
            style_cmds.extend([
                ("BACKGROUND", (0, -1), (-1, -1), self.brand_soft),
                ("LINEABOVE", (0, -1), (-1, -1), 1.2, self.brand_dark),
            ])
        tbl.setStyle(TableStyle(style_cmds))
        return tbl, truncated

    def add_table(self, title, columns, rows, summary_row=None, empty_message="لا توجد بيانات مطابقة.", badge_text=""):
        rows_list = list(rows or [])
        if title:
            banner = self._section_banner(title, badge_text=badge_text or (f"{len(rows_list)} سجل" if rows_list else ""))
            if not rows_list:
                self.story.append(banner)
                self.story.append(Spacer(1, 2 * mm))
                self.add_empty_state(empty_message)
                return
            tbl, truncated = self._build_data_table(columns, rows_list, summary_row=summary_row)
            self.story.append(banner)
            self.story.append(Spacer(1, 2 * mm))
            self.story.append(tbl)
        else:
            if not rows_list:
                self.add_empty_state(empty_message)
                return
            tbl, truncated = self._build_data_table(columns, rows_list, summary_row=summary_row)
            self.story.append(tbl)

        if truncated:
            self.story.append(Spacer(1, 2 * mm))
            self.add_callout(
                f"تم عرض أول {self.max_rows_per_table:,} سجل في ملف PDF للحفاظ على الأداء. لتصدير كافة السجلات، يرجى استخدام تصدير Excel.",
                tone="amber",
            )
        else:
            self.story.append(Spacer(1, 4.5 * mm))

    def add_grouped_tables(self, title, groups, columns, empty_message="لا توجد بيانات مطابقة."):
        """
        Render visually separated account/item groups with colored group banners,
        account counts, repeated table headers, and optional group summary rows.
        """
        if title:
            total_rows = sum(len(g.get("rows") or []) for g in (groups or []))
            self.story.append(self._section_banner(title, badge_text=f"{total_rows} سجل"))
            self.story.append(Spacer(1, 2.5 * mm))

        non_empty = [g for g in (groups or []) if g.get("rows")]
        if not non_empty:
            self.add_empty_state(empty_message)
            return

        for grp in non_empty:
            grp_name = grp.get("name") or "مجموعة"
            grp_rows = list(grp.get("rows") or [])
            grp_sub = grp.get("subtitle") or f"{len(grp_rows)} حساب"

            # Colored sub-banner per group (balanced 50/50 widths so long Arabic subtitles never squeeze into 38mm)
            sub_p = Paragraph(f"<b>{ar(grp_sub)}</b>", self.styles["td_bold_c"])
            name_p = Paragraph(ar(grp_name), self.styles["h3"])
            sub_w = min(self.content_width * 0.52, max(62 * mm, self.content_width * 0.45))
            grp_banner = Table([[sub_p, name_p]], colWidths=[sub_w, self.content_width - sub_w])
            grp_banner.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, -1), self.brand_soft),
                ("BOX", (0, 0), (-1, -1), 0.5, self.brand_color),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ("LEFTPADDING", (0, 0), (-1, -1), 6),
                ("RIGHTPADDING", (0, 0), (-1, -1), 8),
            ]))

            tbl, truncated = self._build_data_table(columns, grp_rows, summary_row=grp.get("summary_row"))
            # Keep banner paired with start of table if small, otherwise render sequentially
            if len(grp_rows) <= 12:
                self.story.append(KeepTogether([grp_banner, Spacer(1, 1.5 * mm), tbl]))
            else:
                self.story.append(grp_banner)
                self.story.append(Spacer(1, 1.5 * mm))
                self.story.append(tbl)

            if truncated:
                self.story.append(Spacer(1, 1.5 * mm))
                self.add_callout(
                    f"تم اقتصار مجموعة ({grp_name}) على أول {self.max_rows_per_table:,} سجل في PDF. استخدم Excel للتصدير الكامل.",
                    tone="amber",
                )
            self.story.append(Spacer(1, 4 * mm))

    def add_section_from_spec(self, sec):
        """Render a structured section dictionary produced by `reports.engine`."""
        kind = sec.get("kind")
        title = sec.get("title", "")
        if kind == "restricted":
            self.add_callout(sec.get("message") or f"القسم ({title}) مقيد بصلاحيات إضافية.", tone="amber")
        elif kind == "kpi_grid":
            cards = sec.get("cards") if sec.get("cards") is not None else sec.get("items")
            self.add_kpi_grid(cards or [], title=title, cols=sec.get("cols", 4))
        elif kind == "key_value":
            self.add_key_value_grid(sec.get("items") or [], title=title, cols=sec.get("cols", 2))
        elif kind == "table":
            self.add_table(
                title=title,
                columns=sec.get("columns") or [],
                rows=sec.get("rows") or [],
                summary_row=sec.get("summary_row"),
                empty_message=sec.get("empty_message") or "لا توجد بيانات مطابقة.",
                badge_text=sec.get("badge_text", ""),
            )
            if sec.get("footnote"):
                self.add_callout(sec["footnote"], tone="slate")
        elif kind == "grouped_table":
            self.add_grouped_tables(
                title=title,
                groups=sec.get("groups") or [],
                columns=sec.get("columns") or [],
                empty_message=sec.get("empty_message") or "لا توجد بيانات مطابقة.",
            )
            # Parity with Excel & HTML: render consolidated group summary & grand totals
            summary_rows = sec.get("summary_rows") or []
            grand_totals = sec.get("grand_totals") or {}
            if summary_rows:
                sum_cols = [
                    {"header": "المجموعة", "key": "group_name", "width": 26, "align": "right"},
                    {"header": "إجمالي الحسابات", "key": "accounts_count", "width": 16, "align": "center"},
                    {"header": "المزارة", "key": "visited_count", "width": 14, "align": "center"},
                    {"header": "غير المزارة", "key": "unvisited_count", "width": 14, "align": "center"},
                    {"header": "نسبة التغطية %", "key": "coverage_pct", "width": 15, "align": "center", "pdf_format": "percent"},
                    {"header": "الزيارات المحتسبة", "key": "completed_visits_sum", "width": 16, "align": "center"},
                ]
                gt_row = {
                    "group_name": "الإجمالي العام",
                    "accounts_count": grand_totals.get("total_accounts", 0),
                    "visited_count": grand_totals.get("visited_count", 0),
                    "unvisited_count": grand_totals.get("unvisited_count", 0),
                    "coverage_pct": grand_totals.get("coverage_pct", 0.0),
                    "completed_visits_sum": grand_totals.get("completed_visits_sum", 0),
                } if grand_totals else None
                self.add_table(
                    title="ملخص التغطية والإجمالي العام للمجموعات",
                    columns=sum_cols,
                    rows=summary_rows,
                    summary_row=gt_row,
                )
        elif kind == "callout":
            self.add_callout(sec.get("message") or "", tone=sec.get("tone", "slate"))

    def build_bytes(self):
        buf = io.BytesIO()
        footer_user = ""
        if self.user:
            footer_user = getattr(self.user, "name", "") or self.user.get_full_name() or self.user.username

        doc = SimpleDocTemplate(
            buf,
            pagesize=self.pagesize,
            rightMargin=self.margin_x,
            leftMargin=self.margin_x,
            topMargin=self.margin_top,
            bottomMargin=self.margin_bottom,
            title=self.title,
        )
        doc.build(
            self.story,
            canvasmaker=lambda *args, **kwargs: NumberedCanvas(*args, footer_user=footer_user, **kwargs),
        )
        return buf.getvalue()


def filter_payload_columns(payload, selected_col_keys=None):
    """
    Filter table columns inside a structured report payload to the user-selected
    coded column keys while ALWAYS preserving columns marked `required=True`.
    Recalculates column count safely without mutating the original payload.
    """
    if not selected_col_keys:
        return payload
    allowed = {str(k).strip() for k in selected_col_keys if str(k).strip()}
    if not allowed:
        return payload

    new_payload = dict(payload)
    new_sections = []
    for sec in (payload.get("sections") or []):
        if sec.get("kind") == "table" and sec.get("columns"):
            orig_cols = sec["columns"]
            filtered_cols = [
                c for c in orig_cols
                if c.get("required") or str(c.get("key", "")) in allowed or str(c.get("col_code", "")) in allowed
            ]
            if not filtered_cols:
                filtered_cols = orig_cols
            sec_copy = dict(sec)
            sec_copy["columns"] = filtered_cols
            new_sections.append(sec_copy)
        else:
            new_sections.append(sec)
    new_payload["sections"] = new_sections
    return new_payload


def render_report_payload_to_pdf(payload, user=None, orientation="auto", include_company_legal_info=True):
    """
    Convert a structured report payload (from `reports.engine` or `performance_overview`)
    into `(pdf_bytes, filename)`. Auto-selects Landscape when wide tables (>7 columns) exist.
    """
    sections = payload.get("sections") or []
    resolved_orient = orientation
    if orientation == "auto":
        max_cols = 0
        for sec in sections:
            cols = sec.get("columns") or []
            if len(cols) > max_cols:
                max_cols = len(cols)
        resolved_orient = "landscape" if max_cols > 7 else "portrait"

    prof = get_company_profile_safe()
    default_title = f"تقرير {prof.company_name}" if prof and prof.company_name else "تقرير النظام"
    builder = ERPReportPDFBuilder(
        title=payload.get("title") or default_title,
        subtitle=payload.get("subtitle") or "",
        period_label=payload.get("period_label") or "",
        filter_summary=payload.get("filter_summary") or "",
        user=user,
        orientation=resolved_orient,
        include_company_legal_info=include_company_legal_info,
    )
    for sec in sections:
        builder.add_section_from_spec(sec)

    pdf_bytes = builder.build_bytes()
    slug = payload.get("filename_prefix") or payload.get("slug") or "report"
    today_s = timezone.localdate().strftime("%Y%m%d")
    return pdf_bytes, build_export_filename(f"{slug}_{today_s}", ext="pdf", company=prof)


def pdf_http_response(request, pdf_bytes, filename):
    """Consistent HTTP response for inline preview or attachment download (?download=1)."""
    download = str(request.GET.get("download", "")).strip().lower() in ("1", "true", "yes", "on")
    disposition = "attachment" if download else "inline"
    clean_name = filename if filename.endswith(".pdf") else f"{filename}.pdf"
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'{disposition}; filename="{clean_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp
