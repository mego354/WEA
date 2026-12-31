"""
Shared Arabic RTL ReportLab PDF primitives for the ERP system.

Centralizes dynamic brand palette, bundled Arabic/English font loading,
BiDi/reshaping (`ar`), numeric formatting, branded company headers, RTL tables,
and `NumberedCanvas` supporting both Portrait and Landscape A4 layouts.
"""

import io
import os
from pathlib import Path
import re
from decimal import Decimal
from functools import lru_cache
from xml.sax.saxutils import escape as xml_escape

import arabic_reshaper
from bidi.algorithm import get_display
from django.conf import settings as django_settings
from django.core.files.storage import default_storage
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Image, Paragraph, Spacer, Table, TableStyle

from master_data.formatting import (
    DEFAULT_PRIMARY_COLOR,
    build_brand_palette,
    get_currency_symbol,
)


# Default fallback brand & semantic palette (overridden per-render via `get_brand_colors()`)
_DEFAULT_PALETTE = build_brand_palette(DEFAULT_PRIMARY_COLOR)
TEAL_BRAND = colors.HexColor(_DEFAULT_PALETTE["primary"])
TEAL_DARK = colors.HexColor(_DEFAULT_PALETTE["dark"])
TEAL_SOFT = colors.HexColor(_DEFAULT_PALETTE["soft"])
SLATE_900 = colors.HexColor("#0f172a")
SLATE_700 = colors.HexColor("#334155")
SLATE_500 = colors.HexColor("#64748b")
SLATE_200 = colors.HexColor("#e2e8f0")
SLATE_100 = colors.HexColor("#f1f5f9")
SLATE_50 = colors.HexColor("#f8fafc")
EMERALD_700 = colors.HexColor("#047857")
EMERALD_SOFT = colors.HexColor("#ecfdf5")
ROSE_700 = colors.HexColor("#be123c")
ROSE_SOFT = colors.HexColor("#fff1f2")
AMBER_700 = colors.HexColor("#b45309")
AMBER_SOFT = colors.HexColor("#fffbeb")
INDIGO_700 = colors.HexColor("#4338ca")
INDIGO_SOFT = colors.HexColor("#eef2ff")

_FONTS_REGISTERED = False
FONT_REGULAR = "Helvetica"
FONT_BOLD = "Helvetica-Bold"
_ACTIVE_FONT_PATHS = (None, None)
_STYLES_CACHE = {}
_LOGO_BYTES_CACHE = {}


def get_brand_colors(company=None):
    """Return dynamic ReportLab `(brand, dark, soft)` colors derived from `CompanyProfile.primary_color`."""
    if company is None:
        try:
            from master_data.models import CompanyProfile
            company = CompanyProfile.get_settings()
        except Exception:
            company = None
    primary_hex = getattr(company, "primary_color", None) or DEFAULT_PRIMARY_COLOR
    pal = build_brand_palette(primary_hex)
    return (
        colors.HexColor(pal["primary"]),
        colors.HexColor(pal["dark"]),
        colors.HexColor(pal["soft"]),
    )

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")


def _build_fast_reshaper():
    """
    Create a module-level ArabicReshaper and work around arabic_reshaper's
    `hasattr(self, '__ligatures_re')` name-mangling bug, which otherwise
    recompiles its 286-branch ligature regex on every single `reshape()` call.
    Produces 100% byte-identical output ~30x faster.
    """
    reshaper = arabic_reshaper.ArabicReshaper()
    try:
        compiled = reshaper._ligatures_re
        if not hasattr(reshaper, "__ligatures_re"):
            setattr(reshaper, "__ligatures_re", compiled)
    except Exception:
        pass
    return reshaper


_ARABIC_RESHAPER = _build_fast_reshaper()


def _get_bundled_font_candidates():
    base_dir = Path(getattr(django_settings, "BASE_DIR", Path(__file__).resolve().parent.parent))
    fonts_root = base_dir / "static" / "fonts"
    return [
        (str(fonts_root / "dejavu" / "DejaVuSans.ttf"), str(fonts_root / "dejavu" / "DejaVuSans-Bold.ttf")),
        (str(fonts_root / "DejaVuSans.ttf"), str(fonts_root / "DejaVuSans-Bold.ttf")),
        (str(fonts_root / "cairo" / "Cairo-Regular.ttf"), str(fonts_root / "cairo" / "Cairo-Bold.ttf")),
    ]


def _ensure_arabic_fonts(force_reload=False):
    global _FONTS_REGISTERED, FONT_REGULAR, FONT_BOLD, _ACTIVE_FONT_PATHS
    if _FONTS_REGISTERED and not force_reload:
        return FONT_REGULAR, FONT_BOLD

    candidates = _get_bundled_font_candidates() + [
        (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
        (r"C:\Windows\Fonts\tahoma.ttf", r"C:\Windows\Fonts\tahomabd.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/freefont/FreeSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
    ]
    for reg_path, bold_path in candidates:
        if os.path.exists(reg_path):
            try:
                pdfmetrics.registerFont(TTFont("ERPArabic", reg_path))
                FONT_REGULAR = "ERPArabic"
                if os.path.exists(bold_path):
                    pdfmetrics.registerFont(TTFont("ERPArabic-Bold", bold_path))
                    FONT_BOLD = "ERPArabic-Bold"
                    _ACTIVE_FONT_PATHS = (reg_path, bold_path)
                else:
                    FONT_BOLD = "ERPArabic"
                    _ACTIVE_FONT_PATHS = (reg_path, reg_path)
                break
            except Exception:
                continue

    _FONTS_REGISTERED = True
    return FONT_REGULAR, FONT_BOLD


def _xml_escape(text):
    if text is None:
        return ""
    return xml_escape(str(text))


@lru_cache(maxsize=16384)
def _ar_cached(s, escape_xml):
    if not s or not s.strip():
        return _xml_escape(s) if escape_xml else s
    if not _ARABIC_CHAR_RE.search(s):
        return _xml_escape(s) if escape_xml else s
    reshaped = _ARABIC_RESHAPER.reshape(s)
    result = get_display(reshaped, base_dir="R")
    return _xml_escape(result) if escape_xml else result


def ar(text, escape_xml=True):
    """Reshape and apply BiDi algorithm with explicit RTL base_dir='R' for ReportLab."""
    if text is None:
        return ""
    s = text if isinstance(text, str) else str(text)
    return _ar_cached(s, bool(escape_xml))


def ar_multiline(text, font_name=None, font_size=8.5, max_width=None, escape_xml=True):
    """
    Line-aware Arabic/BiDi text wrapper for ReportLab Paragraphs.
    Splits logical text into lines (respecting explicit newlines and word wrapping
    by actual font metrics) BEFORE applying arabic_reshaper + get_display(base_dir='R')
    to each visual line so multi-line Arabic paragraphs never wrap in reverse order.
    """
    if text is None:
        return ""
    raw = str(text)
    if not raw.strip():
        return ""

    reg_font, _ = _ensure_arabic_fonts()
    fname = font_name or reg_font
    logical_paragraphs = raw.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    visual_lines = []

    for para in logical_paragraphs:
        if not para.strip():
            visual_lines.append("")
            continue
        if not max_width or max_width <= 0:
            visual_lines.append(ar(para, escape_xml=escape_xml))
            continue

        words = para.split(" ")
        current_line = ""
        for w in words:
            candidate = f"{current_line} {w}".strip() if current_line else w
            try:
                cand_w = pdfmetrics.stringWidth(ar(candidate, escape_xml=False), fname, font_size)
            except Exception:
                cand_w = len(candidate) * font_size * 0.5
            if cand_w <= max_width or not current_line:
                current_line = candidate
            else:
                visual_lines.append(ar(current_line, escape_xml=escape_xml))
                current_line = w
        if current_line:
            visual_lines.append(ar(current_line, escape_xml=escape_xml))

    return "<br/>".join(visual_lines)


def rtl_kv_paragraph(label, value, style, value_is_ltr=False):
    """
    Build a ReportLab Paragraph for an Arabic RTL key/value pair.
    Because ReportLab lays out inline XML runs left-to-right even when alignment=TA_RIGHT,
    placing the value run BEFORE the bold label+colon run renders visually right-to-left:
        [value] :[label]   (read right-to-left: label: value)
    """
    lbl_text = str(label or "").rstrip(":").strip()
    lbl_ar = ar(f"{lbl_text}:")
    if value is None or str(value) == "":
        val_str = "—"
    elif value_is_ltr:
        val_str = _xml_escape(str(value))
    else:
        val_str = ar(str(value))
    return Paragraph(f"{val_str} <b>{lbl_ar}</b>", style)


def fmt_money(val):
    try:
        d = Decimal(str(val or "0.00"))
    except Exception:
        d = Decimal("0.00")
    return f"{d:,.2f}"


def fmt_money_rtl(val, currency=None):
    """Format currency for ReportLab LTR inline runs so '1,000.00 <sym>' reads right-to-left."""
    sym = currency if currency is not None else get_currency_symbol()
    return f"{ar(sym)} {fmt_money(val)}"


def fmt_qty(val):
    try:
        d = Decimal(str(val or "0"))
        if d == d.to_integral_value():
            return f"{int(d):,}"
        return f"{d:,.2f}"
    except Exception:
        return str(val or "0")


class NumberedCanvas(canvas.Canvas):
    """Canvas adding consistent RTL footer with page numbers (صفحة X من Y) for Portrait & Landscape."""

    def __init__(self, *args, footer_user="", **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []
        self._footer_user = footer_user
        now_str = timezone.localtime(timezone.now()).strftime("%Y-%m-%d %H:%M")
        if footer_user:
            self._footer_meta = f"{now_str}  |  {ar('بواسطة: ' + footer_user, escape_xml=False)}"
        else:
            self._footer_meta = now_str

    def showPage(self):
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        num_pages = len(self._saved_page_states)
        reg_font, _ = _ensure_arabic_fonts()
        for state in self._saved_page_states:
            self.__dict__.update(state)
            self._draw_footer(num_pages, reg_font)
            super().showPage()
        super().save()

    def _draw_footer(self, page_count, reg_font=None):
        if reg_font is None:
            reg_font, _ = _ensure_arabic_fonts()
        page_w = self._pagesize[0] if getattr(self, "_pagesize", None) else A4[0]
        self.saveState()
        self.setStrokeColor(SLATE_200)
        self.setLineWidth(0.5)
        self.line(14 * mm, 12.5 * mm, page_w - 14 * mm, 12.5 * mm)

        self.setFont(reg_font, 8)
        self.setFillColor(SLATE_500)
        page_label = ar(f"صفحة {self._pageNumber} من {page_count}", escape_xml=False)
        self.drawRightString(page_w - 14 * mm, 8 * mm, page_label)
        self.drawString(14 * mm, 8 * mm, self._footer_meta)
        self.restoreState()


def _get_styles():
    reg, bold = _ensure_arabic_fonts()
    _brand_c, brand_dark, _brand_soft = get_brand_colors()
    cache_key = (reg, bold, brand_dark.hexval())
    cached = _STYLES_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    styles = {
        "title": ParagraphStyle("ERPTitle", fontName=bold, fontSize=14, leading=19, alignment=TA_RIGHT, textColor=SLATE_900),
        "subtitle": ParagraphStyle("ERPSub", fontName=reg, fontSize=9, leading=13, alignment=TA_RIGHT, textColor=SLATE_500),
        "h2": ParagraphStyle("ERPH2", fontName=bold, fontSize=10.5, leading=15, alignment=TA_RIGHT, textColor=SLATE_900),
        "h3": ParagraphStyle("ERPH3", fontName=bold, fontSize=9.5, leading=13, alignment=TA_RIGHT, textColor=brand_dark),
        "body": ParagraphStyle("ERPBody", fontName=reg, fontSize=8.5, leading=13, alignment=TA_RIGHT, textColor=SLATE_700),
        "body_bold": ParagraphStyle("ERPBodyBold", fontName=bold, fontSize=8.5, leading=13, alignment=TA_RIGHT, textColor=SLATE_900),
        "th": ParagraphStyle("ERPTH", fontName=bold, fontSize=8, leading=11, alignment=TA_CENTER, textColor=colors.white),
        "td_r": ParagraphStyle("ERPTDR", fontName=reg, fontSize=7.8, leading=10.5, alignment=TA_RIGHT, textColor=SLATE_700),
        "td_c": ParagraphStyle("ERPTDC", fontName=reg, fontSize=7.8, leading=10.5, alignment=TA_CENTER, textColor=SLATE_700),
        "td_l": ParagraphStyle("ERPTDL", fontName=reg, fontSize=7.8, leading=10.5, alignment=TA_LEFT, textColor=SLATE_700),
        "td_bold_r": ParagraphStyle("ERPTDBR", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_RIGHT, textColor=SLATE_900),
        "td_bold_c": ParagraphStyle("ERPTDBC", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_CENTER, textColor=SLATE_900),
        "td_bold_l": ParagraphStyle("ERPTDBL", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_LEFT, textColor=SLATE_900),
        "kpi_label": ParagraphStyle("ERPKpiLbl", fontName=bold, fontSize=7.5, leading=10, alignment=TA_RIGHT, textColor=SLATE_500),
        "kpi_val": ParagraphStyle("ERPKpiVal", fontName=bold, fontSize=13, leading=17, alignment=TA_RIGHT, textColor=SLATE_900),
        "kpi_sub": ParagraphStyle("ERPKpiSub", fontName=reg, fontSize=7, leading=9.5, alignment=TA_RIGHT, textColor=SLATE_500),
        "small_muted": ParagraphStyle("ERPMuted", fontName=reg, fontSize=7.5, leading=11, alignment=TA_RIGHT, textColor=SLATE_500),
        "small_muted_c": ParagraphStyle("ERPMutedC", fontName=reg, fontSize=8, leading=11, alignment=TA_CENTER, textColor=SLATE_500),
    }
    _STYLES_CACHE[cache_key] = styles
    return dict(styles)


def _load_logo_flowable(company):
    if not company or not company.logo:
        return None
    logo_name = company.logo.name
    if not logo_name:
        return None
    try:
        raw_bytes = _LOGO_BYTES_CACHE.get(logo_name)
        if raw_bytes is None:
            with default_storage.open(logo_name, "rb") as f:
                raw_bytes = f.read()
            if len(_LOGO_BYTES_CACHE) >= 4:
                _LOGO_BYTES_CACHE.clear()
            _LOGO_BYTES_CACHE[logo_name] = raw_bytes
        return Image(io.BytesIO(raw_bytes), width=22 * mm, height=22 * mm, kind="proportional")
    except Exception:
        return None


def _build_header(story, styles, doc_title, doc_number, doc_date_str, include_company_info=True, extra_meta=None, content_width=None, include_company_legal_info=True):
    from master_data.models import CompanyProfile

    company = CompanyProfile.get_settings()
    logo_img = _load_logo_flowable(company) if include_company_info else None

    left_lines = [Paragraph(ar(doc_title), styles["title"])]
    if doc_number:
        left_lines.append(rtl_kv_paragraph("الرقم", doc_number, styles["body"], value_is_ltr=True))
    if doc_date_str:
        is_pure_ltr_date = not _ARABIC_CHAR_RE.search(str(doc_date_str))
        left_lines.append(rtl_kv_paragraph("التاريخ / الفترة", doc_date_str, styles["body"], value_is_ltr=is_pure_ltr_date))
    for k, v in (extra_meta or []):
        is_ltr_val = not _ARABIC_CHAR_RE.search(str(v or ""))
        left_lines.append(rtl_kv_paragraph(k, v, styles["body"], value_is_ltr=is_ltr_val))

    total_w = content_width or (182 * mm)
    left_w = total_w * 0.52
    right_w = total_w - left_w

    if include_company_info and company:
        comp_w = (right_w - 28 * mm) if logo_img else (right_w - 4 * mm)
        comp_lines = [Paragraph(ar(company.company_name), styles["h2"])]
        if company.address:
            comp_lines.append(Paragraph(ar_multiline(company.address, font_size=7.5, max_width=comp_w), styles["small_muted"]))
        if include_company_legal_info:
            contact_parts = []
            if company.phone:
                contact_parts.append(f"هاتف: {company.phone}")
            if company.email:
                contact_parts.append(f"بريد: {company.email}")
        else:
            contact_parts = [f"بريد: {company.email}"] if company.email else []
        if contact_parts:
            comp_lines.append(Paragraph(ar_multiline(" | ".join(contact_parts), font_size=7.5, max_width=comp_w), styles["small_muted"]))
        if include_company_legal_info:
            reg_parts = []
            if company.commercial_registry:
                cr_txt = company.commercial_registry.strip()
                reg_parts.append(cr_txt if ("سجل" in cr_txt or "س.ت" in cr_txt) else f"س.ت: {cr_txt}")
            if company.tax_id:
                tax_txt = company.tax_id.strip()
                reg_parts.append(tax_txt if ("ضريب" in tax_txt or "ب.ض" in tax_txt) else f"ب.ض / تسجيل ضريبي: {tax_txt}")
            if reg_parts:
                comp_lines.append(Paragraph(ar_multiline(" | ".join(reg_parts), font_size=7.5, max_width=comp_w), styles["small_muted"]))

        if logo_img:
            right_cell = Table([[comp_lines, logo_img]], colWidths=[right_w - 26 * mm, 24 * mm])
            right_cell.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
        else:
            right_cell = comp_lines
    else:
        right_cell = [Paragraph("", styles["body"])]

    brand_c, _brand_dark, _brand_soft = get_brand_colors(company)
    header_table = Table([[left_lines, right_cell]], colWidths=[left_w, right_w])
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
        ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
        ("LINEABOVE", (0, 0), (-1, 0), 3, brand_c),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 5 * mm))


def _rtl_table(headers, rows, col_widths, styles, repeat_rows=1):
    """Build an RTL-ordered table by reversing columns so column 0 appears on the right."""
    rtl_headers = [Paragraph(ar(h), styles["th"]) for h in reversed(headers)]
    data = [rtl_headers]
    for row in rows:
        data.append(list(reversed(row)))

    tbl = Table(data, colWidths=list(reversed(col_widths)), repeatRows=repeat_rows)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), SLATE_900),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SLATE_50]),
        ("GRID", (0, 0), (-1, -1), 0.4, SLATE_200),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
    ]))
    return tbl


def _build_section_title(story, styles, title):
    story.append(Paragraph(ar(title), styles["h2"]))
    story.append(Spacer(1, 2 * mm))
