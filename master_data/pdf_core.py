"""
Unified Arabic RTL ReportLab PDF Design System & Core Primitives for WEA Pharma ERP.

Single source of visual truth across all ReportLab PDFs:
- Orders & Returns (`master_data/pdf_service.py`)
- Customer & Vendor Account Statements (`master_data/pdf_service.py`)
- Single & Filtered Collection Statements (`master_data/pdf_service.py` / `pdf_builder.py`)
- Composable Reports, Performance Overview & Financial Dashboard (`master_data/pdf_builder.py`)

Centralizes:
- `PDF_THEME` (12mm horizontal / 12mm top / 17mm bottom margins, brand palette, table metrics)
- Bundled Arabic Presentation-Forms-B verified TTF fonts (`master_data/fonts/DejaVuSans*.ttf`)
- Pillow-normalized logo loading (PNG, JPEG, WEBP, RGBA-safe) with automatic cache invalidation
- `create_erp_pdf_doc()`, `NumberedCanvas`, `build_erp_header()`, `build_section_banner()`,
  `build_kpi_strip()`, `build_rtl_table()`, `resolve_footer_user()`, and `pdf_http_response()`
"""

import io
import logging
import os
import re
from datetime import date, datetime
from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

import arabic_reshaper
from bidi.algorithm import get_display
from django.core.files.storage import default_storage
from django.http import HttpResponse
from django.utils import timezone
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas
from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

logger = logging.getLogger(__name__)

# Brand & semantic palette (matches United UI Tailwind tokens)
TEAL_BRAND = colors.HexColor("#27bebe")
TEAL_DARK = colors.HexColor("#178c8c")
TEAL_SOFT = colors.HexColor("#e6f7f7")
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

TONE_STYLES = {
    "teal": (TEAL_SOFT, TEAL_DARK),
    "brand": (TEAL_SOFT, TEAL_DARK),
    "emerald": (EMERALD_SOFT, EMERALD_700),
    "rose": (ROSE_SOFT, ROSE_700),
    "amber": (AMBER_SOFT, AMBER_700),
    "indigo": (INDIGO_SOFT, INDIGO_700),
    "slate": (SLATE_50, SLATE_900),
}

# Single unified layout theme shared by every ReportLab PDF across the application
PDF_THEME = {
    "margin_x": 12 * mm,
    "margin_top": 12 * mm,
    "margin_bottom": 17 * mm,
    "portrait_content_width": A4[0] - (2 * 12 * mm),
    "landscape_content_width": landscape(A4)[0] - (2 * 12 * mm),
    "logo_max_w": 22 * mm,
    "logo_max_h": 18 * mm,
    "table_grid_width": 0.35,
    "table_pad_y": 4.5,
    "table_pad_x": 4,
    "header_accent_width": 3,
    "footer_line_y": 12.5 * mm,
    "footer_text_y": 8 * mm,
}

_BUNDLED_FONTS_DIR = Path(__file__).resolve().parent / "fonts"

_FONTS_REGISTERED = False
FONT_REGULAR = "Helvetica"
FONT_BOLD = "Helvetica-Bold"
_FONT_SOURCE_PATH = ""
_STYLES_CACHE = {}
_LOGO_BYTES_CACHE = {}

_ARABIC_CHAR_RE = re.compile(r"[\u0600-\u06FF\u0750-\u077F\uFB50-\uFDFF\uFE70-\uFEFF]")


def _build_fast_reshaper():
    """
    Create a module-level ArabicReshaper and work around arabic_reshaper's
    `hasattr(self, '__ligatures_re')` name-mangling bug, which otherwise
    recompiles its 286-branch ligature regex on every single `reshape()` call.
    Disables only `ARABIC LIGATURE ALLAH` (U+FDF2, absent in DejaVuSans) while
    preserving all standard Lam-Alef ligatures (U+FEFB/U+FEFC) and all Arabic
    Presentation Forms-B glyphs identically.
    """
    reshaper = arabic_reshaper.ArabicReshaper({
        "ARABIC LIGATURE ALLAH": False,
    })
    try:
        compiled = reshaper._ligatures_re
        if not hasattr(reshaper, "__ligatures_re"):
            setattr(reshaper, "__ligatures_re", compiled)
    except Exception:
        pass
    return reshaper


_ARABIC_RESHAPER = _build_fast_reshaper()


def _ensure_arabic_fonts():
    global _FONTS_REGISTERED, FONT_REGULAR, FONT_BOLD, _FONT_SOURCE_PATH
    if _FONTS_REGISTERED:
        return FONT_REGULAR, FONT_BOLD

    candidates = [
        # 1. Bundled cross-platform TrueType fonts (verified U+FE70..U+FEFD coverage)
        (
            str(_BUNDLED_FONTS_DIR / "DejaVuSans.ttf"),
            str(_BUNDLED_FONTS_DIR / "DejaVuSans-Bold.ttf"),
        ),
        # 2. System OS fallbacks (only if bundled fonts are ever missing)
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
        (r"C:\Windows\Fonts\tahoma.ttf", r"C:\Windows\Fonts\tahomabd.ttf"),
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/freefont/FreeSans.ttf", "/usr/share/fonts/truetype/freefont/FreeSansBold.ttf"),
    ]
    for reg_path, bold_path in candidates:
        if os.path.exists(reg_path):
            try:
                pdfmetrics.registerFont(TTFont("ERPArabic", reg_path))
                FONT_REGULAR = "ERPArabic"
                _FONT_SOURCE_PATH = reg_path
                if os.path.exists(bold_path):
                    pdfmetrics.registerFont(TTFont("ERPArabic-Bold", bold_path))
                    FONT_BOLD = "ERPArabic-Bold"
                else:
                    FONT_BOLD = "ERPArabic"
                break
            except Exception as exc:
                logger.warning("[pdf_core] Failed to register font %s: %s", reg_path, exc)
                continue

    _FONTS_REGISTERED = True
    return FONT_REGULAR, FONT_BOLD


def clear_logo_cache():
    """Invalidate cached logo image bytes (called when CompanyProfile is updated)."""
    _LOGO_BYTES_CACHE.clear()


def resolve_footer_user(user) -> str:
    """Canonical user display attribution across all PDFs (respects accounts.User.name)."""
    if not user:
        return ""
    name = (getattr(user, "name", "") or "").strip()
    if name:
        return name
    full = (user.get_full_name() or "").strip() if hasattr(user, "get_full_name") else ""
    if full:
        return full
    return (getattr(user, "username", "") or "").strip()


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


def fmt_money_rtl(val, currency="ج.م"):
    """Format currency for ReportLab LTR inline runs so '1,000.00 ج.م' reads right-to-left."""
    return f"{ar(currency)} {fmt_money(val)}"


def fmt_qty(val):
    try:
        d = Decimal(str(val or "0"))
        if d == d.to_integral_value():
            return f"{int(d):,}"
        return f"{d:,.2f}"
    except Exception:
        return str(val or "0")


def _format_kpi_value(val, fmt=None):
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
            return fmt_money_rtl(val)
        if fmt == "money_plain":
            return f"{Decimal(str(val)):,.2f}"
        if fmt == "int":
            return f"{int(val):,}"
        if isinstance(val, (Decimal, float)):
            return f"{float(val):,.2f}" if not float(val).is_integer() else f"{int(val):,}"
        return f"{val:,}"
    return str(val)


class NumberedCanvas(canvas.Canvas):
    """
    Unified RTL footer canvas with exact margin alignment in Portrait & Landscape:
    - Left: timestamp + user name (`resolve_footer_user`)
    - Center: optional company/document footer label
    - Right: `صفحة X من Y`
    """

    def __init__(self, *args, footer_user="", margin_x=None, footer_title="", **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []
        self._footer_user = footer_user
        self._margin_x = margin_x if margin_x is not None else PDF_THEME["margin_x"]
        self._footer_title = (footer_title or "").strip()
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
        mx = self._margin_x
        line_y = PDF_THEME["footer_line_y"]
        text_y = PDF_THEME["footer_text_y"]

        self.saveState()
        self.setStrokeColor(SLATE_200)
        self.setLineWidth(0.5)
        self.line(mx, line_y, page_w - mx, line_y)

        self.setFont(reg_font, 7.8)
        self.setFillColor(SLATE_500)
        page_label = ar(f"صفحة {self._pageNumber} من {page_count}", escape_xml=False)
        self.drawRightString(page_w - mx, text_y, page_label)
        self.drawString(mx, text_y, self._footer_meta)
        if self._footer_title:
            self.setFont(reg_font, 7.2)
            self.drawCentredString(page_w / 2.0, text_y, ar(self._footer_title, escape_xml=False))
        self.restoreState()


def create_erp_pdf_doc(buf, title, orientation="portrait", user=None, footer_title=""):
    """
    Create a standardized ReportLab SimpleDocTemplate with unified 12mm/12mm/17mm margins,
    resolved content_width, and an aligned `NumberedCanvas` factory.
    Returns `(doc, content_width, canvasmaker)`.
    """
    pagesize = landscape(A4) if orientation == "landscape" else A4
    mx = PDF_THEME["margin_x"]
    mt = PDF_THEME["margin_top"]
    mb = PDF_THEME["margin_bottom"]
    content_width = pagesize[0] - (2 * mx)
    footer_user = resolve_footer_user(user)

    doc = SimpleDocTemplate(
        buf,
        pagesize=pagesize,
        rightMargin=mx,
        leftMargin=mx,
        topMargin=mt,
        bottomMargin=mb,
        title=title or "WEA Pharma ERP",
    )

    def _canvasmaker(*args, **kwargs):
        return NumberedCanvas(
            *args,
            footer_user=footer_user,
            margin_x=mx,
            footer_title=footer_title,
            **kwargs,
        )

    return doc, content_width, _canvasmaker


def _get_styles():
    reg, bold = _ensure_arabic_fonts()
    cache_key = (reg, bold)
    cached = _STYLES_CACHE.get(cache_key)
    if cached is not None:
        return dict(cached)
    styles = {
        "title": ParagraphStyle("ERPTitle", fontName=bold, fontSize=13.5, leading=18.5, alignment=TA_RIGHT, textColor=SLATE_900),
        "subtitle": ParagraphStyle("ERPSub", fontName=reg, fontSize=8.5, leading=12.5, alignment=TA_RIGHT, textColor=SLATE_500),
        "h2": ParagraphStyle("ERPH2", fontName=bold, fontSize=10, leading=14, alignment=TA_RIGHT, textColor=SLATE_900),
        "h3": ParagraphStyle("ERPH3", fontName=bold, fontSize=9.2, leading=13, alignment=TA_RIGHT, textColor=TEAL_DARK),
        "body": ParagraphStyle("ERPBody", fontName=reg, fontSize=8.2, leading=12.5, alignment=TA_RIGHT, textColor=SLATE_700),
        "body_bold": ParagraphStyle("ERPBodyBold", fontName=bold, fontSize=8.2, leading=12.5, alignment=TA_RIGHT, textColor=SLATE_900),
        "th": ParagraphStyle("ERPTH", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_CENTER, textColor=colors.white),
        "td_r": ParagraphStyle("ERPTDR", fontName=reg, fontSize=7.8, leading=10.5, alignment=TA_RIGHT, textColor=SLATE_700),
        "td_c": ParagraphStyle("ERPTDC", fontName=reg, fontSize=7.8, leading=10.5, alignment=TA_CENTER, textColor=SLATE_700),
        "td_l": ParagraphStyle("ERPTDL", fontName=reg, fontSize=7.8, leading=10.5, alignment=TA_LEFT, textColor=SLATE_700),
        "td_bold_r": ParagraphStyle("ERPTDBR", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_RIGHT, textColor=SLATE_900),
        "td_bold_c": ParagraphStyle("ERPTDBC", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_CENTER, textColor=SLATE_900),
        "td_bold_l": ParagraphStyle("ERPTDBL", fontName=bold, fontSize=7.8, leading=10.5, alignment=TA_LEFT, textColor=SLATE_900),
        "kpi_label": ParagraphStyle("ERPKpiLbl", fontName=bold, fontSize=7.5, leading=10, alignment=TA_RIGHT, textColor=SLATE_500),
        "kpi_val": ParagraphStyle("ERPKpiVal", fontName=bold, fontSize=12.5, leading=16.5, alignment=TA_RIGHT, textColor=SLATE_900),
        "kpi_sub": ParagraphStyle("ERPKpiSub", fontName=reg, fontSize=7, leading=9.5, alignment=TA_RIGHT, textColor=SLATE_500),
        "small_muted": ParagraphStyle("ERPMuted", fontName=reg, fontSize=7.5, leading=11, alignment=TA_RIGHT, textColor=SLATE_500),
        "small_muted_c": ParagraphStyle("ERPMutedC", fontName=reg, fontSize=8, leading=11, alignment=TA_CENTER, textColor=SLATE_500),
    }
    _STYLES_CACHE[cache_key] = styles
    return dict(styles)


def _normalize_logo_bytes(raw_bytes):
    """
    Normalize PNG, JPEG, WEBP, and transparent RGBA/P/LA/CMYK images into a crisp
    RGB PNG flattened onto the SLATE_50 (#f8fafc) header background via Pillow so
    every PDF viewer renders logos consistently with zero dark-alpha artifacts.
    """
    from PIL import Image as PILImage, ImageOps

    with PILImage.open(io.BytesIO(raw_bytes)) as img:
        img = ImageOps.exif_transpose(img)
        # Bound excessively huge logos to crisp print resolution (max 600px)
        if max(img.size) > 600:
            img.thumbnail((600, 600), PILImage.Resampling.LANCZOS)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            rgba = img.convert("RGBA")
            bg = PILImage.new("RGBA", rgba.size, (248, 250, 252, 255))
            composited = PILImage.alpha_composite(bg, rgba).convert("RGB")
        else:
            composited = img.convert("RGB")
        out = io.BytesIO()
        composited.save(out, format="PNG", optimize=True)
        return out.getvalue(), composited.size


def _load_logo_flowable(company):
    if not company or not getattr(company, "logo", None):
        return None
    logo_name = getattr(company.logo, "name", "") or ""
    if not logo_name:
        return None
    try:
        cached = _LOGO_BYTES_CACHE.get(logo_name)
        if cached is None:
            with default_storage.open(logo_name, "rb") as f:
                raw_bytes = f.read()
            png_bytes, size_wh = _normalize_logo_bytes(raw_bytes)
            if len(_LOGO_BYTES_CACHE) >= 4:
                _LOGO_BYTES_CACHE.clear()
            _LOGO_BYTES_CACHE[logo_name] = (png_bytes, size_wh)
        else:
            png_bytes, size_wh = cached

        orig_w, orig_h = size_wh
        max_w = PDF_THEME["logo_max_w"]
        max_h = PDF_THEME["logo_max_h"]
        if orig_w > 0 and orig_h > 0:
            scale = min(max_w / float(orig_w), max_h / float(orig_h))
            draw_w = orig_w * scale
            draw_h = orig_h * scale
        else:
            draw_w, draw_h = max_w, max_h
        return Image(io.BytesIO(png_bytes), width=draw_w, height=draw_h)
    except Exception as exc:
        logger.warning("[pdf_core] Failed to load/normalize logo '%s': %s", logo_name, type(exc).__name__)
        return None


def build_erp_header(
    story,
    styles,
    doc_title,
    doc_number="",
    doc_date_str="",
    include_company_info=True,
    extra_meta=None,
    content_width=None,
    include_company_legal_info=True,
):
    """Unified branded header box shared across every ReportLab PDF."""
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

    total_w = content_width or PDF_THEME["portrait_content_width"]
    left_w = total_w * 0.52
    right_w = total_w - left_w

    if include_company_info and company:
        comp_w = (right_w - 28 * mm) if logo_img else (right_w - 4 * mm)
        comp_lines = [Paragraph(ar(company.company_name), styles["h2"])]
        if company.address:
            comp_lines.append(Paragraph(ar_multiline(company.address, font_size=7.5, max_width=comp_w), styles["small_muted"]))
        if include_company_legal_info:
            contact_parts = [p for p in [company.phone, company.email] if p]
        else:
            contact_parts = [p for p in [company.email] if p]
        if contact_parts:
            comp_lines.append(Paragraph(ar_multiline(" | ".join(contact_parts), font_size=7.5, max_width=comp_w), styles["small_muted"]))
        if include_company_legal_info:
            reg_parts = [p for p in [company.commercial_registry, company.tax_id] if p]
            if reg_parts:
                comp_lines.append(Paragraph(ar_multiline(" | ".join(reg_parts), font_size=7.5, max_width=comp_w), styles["small_muted"]))

        if logo_img:
            right_cell = Table([[comp_lines, logo_img]], colWidths=[right_w - 26 * mm, 24 * mm])
            right_cell.setStyle(TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("ALIGN", (1, 0), (1, 0), "CENTER"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]))
        else:
            right_cell = comp_lines
    else:
        right_cell = [Paragraph("", styles["body"])]

    header_table = Table([[left_lines, right_cell]], colWidths=[left_w, right_w])
    header_table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_50),
        ("BOX", (0, 0), (-1, -1), 0.75, SLATE_200),
        ("LINEABOVE", (0, 0), (-1, 0), PDF_THEME["header_accent_width"], TEAL_BRAND),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
    ]))
    story.append(header_table)
    story.append(Spacer(1, 5 * mm))


# Backward-compatible alias
_build_header = build_erp_header


def build_section_banner(title, content_width, styles, badge_text=""):
    """Unified slate-100 section header banner with 3pt teal right-side accent bar."""
    title_p = Paragraph(ar(title), styles["h2"])
    if badge_text:
        badge_p = Paragraph(f"<b>{ar(badge_text)}</b>", styles["td_bold_c"])
        t = Table([[badge_p, title_p]], colWidths=[36 * mm, content_width - 36 * mm])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_100),
            ("BACKGROUND", (0, 0), (0, 0), TEAL_SOFT),
            ("LINEAFTER", (1, 0), (1, 0), 3, TEAL_BRAND),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ]))
    else:
        t = Table([[title_p]], colWidths=[content_width])
        t.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), SLATE_100),
            ("LINEAFTER", (0, 0), (0, 0), 3, TEAL_BRAND),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ]))
    return t


def _build_section_title(story, styles, title, content_width=None, badge_text=""):
    """Append unified section banner to story (replaces legacy unstyled section titles)."""
    cw = content_width or PDF_THEME["portrait_content_width"]
    story.append(build_section_banner(title, cw, styles, badge_text=badge_text))
    story.append(Spacer(1, 2.2 * mm))


def build_kpi_strip(cards, content_width, styles, cols=4):
    """Unified RTL tinted KPI card grid shared across statements, collections, and reports."""
    if not cards:
        return None
    cols = max(1, min(cols, len(cards)))
    col_w = content_width / cols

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
        rtl_chunk = list(reversed(chunk))
        pdf_row = []
        r_num = row_idx // cols
        for c_idx, card in enumerate(rtl_chunk):
            if card is None:
                pdf_row.append("")
                style_cmds.append(("BACKGROUND", (c_idx, r_num), (c_idx, r_num), colors.white))
                continue
            bg, accent = TONE_STYLES.get(card.get("tone", "slate"), (SLATE_50, SLATE_900))
            val_fmt = card.get("format")
            raw_val = card.get("value")
            if card.get("already_formatted"):
                display_val = str(raw_val or "—")
            elif val_fmt == "money_rtl":
                display_val = fmt_money_rtl(raw_val)
            elif val_fmt == "money":
                display_val = fmt_money(raw_val)
            else:
                display_val = ar(_format_kpi_value(raw_val, val_fmt))
            cell_parts = [
                Paragraph(ar(card.get("label", "")), styles["kpi_label"]),
                Paragraph(f'<font color="{accent.hexval()}">{display_val}</font>', styles["kpi_val"]),
            ]
            if card.get("sub"):
                cell_parts.append(Paragraph(ar(card["sub"]), styles["kpi_sub"]))
            pdf_row.append(cell_parts)
            style_cmds.append(("BACKGROUND", (c_idx, r_num), (c_idx, r_num), bg))
        rows_data.append(pdf_row)

    tbl = Table(rows_data, colWidths=[col_w] * cols)
    tbl.setStyle(TableStyle(style_cmds))
    return tbl


def build_rtl_table(headers, rows, col_widths, styles, repeat_rows=1, has_summary_row=False):
    """Build an RTL-ordered table by reversing columns so column 0 appears on the right."""
    rtl_headers = [Paragraph(ar(h), styles["th"]) for h in reversed(headers)]
    data = [rtl_headers]
    for row in rows:
        data.append(list(reversed(row)))

    tbl = Table(data, colWidths=list(reversed(col_widths)), repeatRows=repeat_rows)
    body_end_row = -2 if (has_summary_row and len(data) > 2) else -1
    style_cmds = [
        ("BACKGROUND", (0, 0), (-1, 0), SLATE_900),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, body_end_row), [colors.white, SLATE_50]),
        ("GRID", (0, 0), (-1, -1), PDF_THEME["table_grid_width"], SLATE_200),
        ("TOPPADDING", (0, 0), (-1, -1), PDF_THEME["table_pad_y"]),
        ("BOTTOMPADDING", (0, 0), (-1, -1), PDF_THEME["table_pad_y"]),
        ("LEFTPADDING", (0, 0), (-1, -1), PDF_THEME["table_pad_x"]),
        ("RIGHTPADDING", (0, 0), (-1, -1), PDF_THEME["table_pad_x"]),
    ]
    if has_summary_row and len(data) > 1:
        style_cmds.extend([
            ("BACKGROUND", (0, -1), (-1, -1), TEAL_SOFT),
            ("LINEABOVE", (0, -1), (-1, -1), 1.2, TEAL_DARK),
        ])
    tbl.setStyle(TableStyle(style_cmds))
    return tbl


# Backward-compatible alias
_rtl_table = build_rtl_table


def pdf_http_response(request, pdf_bytes, filename):
    """Consistent HTTP response for inline preview or attachment download (?download=1)."""
    download = str(request.GET.get("download", "")).strip().lower() in ("1", "true", "yes", "on")
    disposition = "attachment" if download else "inline"
    clean_name = filename if str(filename).lower().endswith(".pdf") else f"{filename}.pdf"
    resp = HttpResponse(pdf_bytes, content_type="application/pdf")
    resp["Content-Disposition"] = f'{disposition}; filename="{clean_name}"'
    resp["X-Content-Type-Options"] = "nosniff"
    return resp
