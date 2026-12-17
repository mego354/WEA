import io
import xml.etree.ElementTree as ET
import zipfile

import openpyxl
from django.test import TestCase

from master_data.excel_import_engine import BaseExcelImporter, ColumnSpec
from master_data.excel_utils import (
    export_multisheet_excel_response,
    export_structured_report_excel,
    export_to_excel_response,
)

NS = {'main': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}


def _parse_sheet_view_xml(xlsx_bytes, sheet_index):
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes)) as zf:
        xml_bytes = zf.read(f'xl/worksheets/sheet{sheet_index}.xml')
    root = ET.fromstring(xml_bytes)
    sv = root.find('.//main:sheetViews/main:sheetView', NS)
    pane = sv.find('main:pane', NS) if sv is not None else None
    selection = sv.find('main:selection', NS) if sv is not None else None
    return sv, pane, selection


class _DummyImporter(BaseExcelImporter):
    entity_key = 'dummy'
    entity_name_ar = 'اختبار'
    columns = [
        ColumnSpec(key='name', header_ar='الاسم', required=True, sample='أحمد'),
        ColumnSpec(key='code', header_ar='الكود', required=False, sample='C-1'),
    ]


class ExcelFreezePanesOpenXMLTests(TestCase):
    def test_single_sheet_export_to_excel_response_has_no_freeze_panes(self):
        resp = export_to_excel_response(
            data=[{'name': 'عميل 1', 'total': 150.5, 'note': '=CMD()'}],
            columns=[
                {'header': 'الاسم', 'key': 'name'},
                {'header': 'الإجمالي', 'key': 'total'},
                {'header': 'ملاحظة', 'key': 'note'},
            ],
            filename='test_single',
            sheet_title='المبيعات',
            report_title='تقرير المبيعات التفصيلي للتأكد من عدم وجود تجميد صفوف',
        )
        self.assertEqual(resp.status_code, 200)
        sv, pane, _sel = _parse_sheet_view_xml(resp.content, 1)

        self.assertEqual(sv.attrib.get('rightToLeft'), '1')
        self.assertEqual(sv.attrib.get('tabSelected'), '1')
        self.assertIsNone(pane)

        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        ws = wb.active
        self.assertIsNone(ws.freeze_panes)
        self.assertTrue(ws.sheet_view.rightToLeft)
        # Verify formula sanitization & data preserved
        self.assertEqual(ws['A6'].value, 'عميل 1')
        self.assertEqual(ws['B6'].value, 150.5)
        self.assertEqual(ws['C6'].value, "'=CMD()")

    def test_multisheet_export_kpi_ribbon_standard_and_stacked_sections_no_freeze_panes(self):
        sheets_spec = [
            {
                'sheet_title': 'قائمة التغطية',
                'section_title': 'قائمة التغطية الكاملة',
                'kpi_ribbon': 'المؤهل: 10 | المزار: 6 | غير المزار: 4',
                'columns': [
                    {'header': 'العميل', 'key': 'name'},
                    {'header': 'الزيارات', 'key': 'visits'},
                ],
                'rows': [{'name': 'عيادة النور', 'visits': 2}],
            },
            {
                'sheet_title': 'الملخص التنفيذي',
                'section_title': 'الملخص التنفيذي',
                'stacked_sections': [
                    {
                        'title': 'مؤشرات الأداء',
                        'columns': [{'header': 'المؤشر', 'key': 'k'}, {'header': 'القيمة', 'key': 'v'}],
                        'rows': [{'k': 'إجمالي الزيارات', 'v': 12}],
                    }
                ],
            },
            {
                'sheet_title': 'سجل الزيارات',
                'section_title': 'سجل الزيارات',
                'columns': [{'header': 'التاريخ', 'key': 'd'}, {'header': 'المندوب', 'key': 'u'}],
                'rows': [{'d': '2026-12-01', 'u': 'أحمد'}],
            },
        ]
        resp = export_multisheet_excel_response(
            sheets_spec=sheets_spec,
            filename='test_multi',
            report_title='تقرير الأداء الشامل',
            period_label='ديسمبر 2026',
            filter_summary='المحافظة: القاهرة | نوع الحساب: عيادة، مجمع عيادات',
        )
        self.assertEqual(resp.status_code, 200)

        # Sheet 1: tabSelected=1, RTL=1, no <pane>
        sv1, pane1, _ = _parse_sheet_view_xml(resp.content, 1)
        self.assertEqual(sv1.attrib.get('rightToLeft'), '1')
        self.assertEqual(sv1.attrib.get('tabSelected'), '1')
        self.assertIsNone(pane1)

        # Sheet 2: stacked_sections -> tabSelected NOT set, no <pane>
        sv2, pane2, _ = _parse_sheet_view_xml(resp.content, 2)
        self.assertEqual(sv2.attrib.get('rightToLeft'), '1')
        self.assertIsNone(sv2.attrib.get('tabSelected'))
        self.assertIsNone(pane2)

        # Sheet 3: standard -> tabSelected NOT set, no <pane>
        sv3, pane3, _ = _parse_sheet_view_xml(resp.content, 3)
        self.assertEqual(sv3.attrib.get('rightToLeft'), '1')
        self.assertIsNone(sv3.attrib.get('tabSelected'))
        self.assertIsNone(pane3)

        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        for ws in wb.worksheets:
            self.assertIsNone(ws.freeze_panes)
            self.assertTrue(ws.sheet_view.rightToLeft)
        # Print title rows & auto_filter preserved
        self.assertTrue(wb.worksheets[0].print_title_rows)
        self.assertEqual(wb.worksheets[1].print_title_rows, '$1:$3')
        self.assertTrue(wb.worksheets[0].auto_filter.ref)

    def test_structured_report_export_has_no_freeze_panes(self):
        payload = {
            'report_title': 'تقرير هيكلي اختباري',
            'period_label': 'ديسمبر 2026',
            'filter_summary': 'الكل',
            'filename_prefix': 'structured_test',
            'sections': [
                {
                    'key': 'summary_kpis',
                    'title': 'الملخص',
                    'kind': 'kpis',
                    'items': [{'label': 'الزيارات', 'value': 15}],
                },
                {
                    'key': 'details',
                    'title': 'التفاصيل',
                    'kind': 'table',
                    'columns': [
                        {'key': 'name', 'label': 'العميل'},
                        {'key': 'count', 'label': 'العدد'},
                    ],
                    'rows': [{'name': 'صيدلية الأمل', 'count': 3}],
                },
            ],
        }
        resp = export_structured_report_excel(payload, filename='structured_test')
        self.assertEqual(resp.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        for idx, ws in enumerate(wb.worksheets, start=1):
            self.assertIsNone(ws.freeze_panes)
            self.assertTrue(ws.sheet_view.rightToLeft)
            sv, pane, _ = _parse_sheet_view_xml(resp.content, idx)
            self.assertIsNone(pane)
            if idx == 1:
                self.assertEqual(sv.attrib.get('tabSelected'), '1')
            else:
                self.assertIsNone(sv.attrib.get('tabSelected'))

    def test_import_template_has_no_freeze_panes(self):
        resp = _DummyImporter(user=None).generate_template_response()
        self.assertEqual(resp.status_code, 200)
        sv1, pane1, _ = _parse_sheet_view_xml(resp.content, 1)
        self.assertEqual(sv1.attrib.get('rightToLeft'), '1')
        self.assertEqual(sv1.attrib.get('tabSelected'), '1')
        self.assertIsNone(pane1)

        sv2, pane2, _ = _parse_sheet_view_xml(resp.content, 2)
        self.assertEqual(sv2.attrib.get('rightToLeft'), '1')
        self.assertIsNone(sv2.attrib.get('tabSelected'))
        self.assertIsNone(pane2)

        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        for ws in wb.worksheets:
            self.assertIsNone(ws.freeze_panes)
