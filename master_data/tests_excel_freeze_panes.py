import io
import xml.etree.ElementTree as ET
import zipfile

import openpyxl
from django.test import TestCase

from master_data.excel_import_engine import BaseExcelImporter, ColumnSpec
from master_data.excel_utils import (
    export_multisheet_excel_response,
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
    def test_single_sheet_export_to_excel_response_has_valid_frozen_openxml(self):
        resp = export_to_excel_response(
            data=[{'name': 'عميل 1', 'total': 150.5}],
            columns=[
                {'header': 'الاسم', 'key': 'name'},
                {'header': 'الإجمالي', 'key': 'total'},
            ],
            filename='test_single',
            sheet_title='المبيعات',
            report_title='تقرير المبيعات التفصيلي بعناوين طويلة للتأكد من التجميد السليم',
        )
        self.assertEqual(resp.status_code, 200)
        sv, pane, sel = _parse_sheet_view_xml(resp.content, 1)

        self.assertEqual(sv.attrib.get('rightToLeft'), '1')
        self.assertEqual(sv.attrib.get('topLeftCell'), 'A1')
        self.assertEqual(sv.attrib.get('tabSelected'), '1')
        self.assertIsNotNone(pane)
        self.assertEqual(pane.attrib.get('state'), 'frozen')
        self.assertEqual(pane.attrib.get('topLeftCell'), 'A6')
        self.assertEqual(pane.attrib.get('ySplit'), '5')
        self.assertEqual(pane.attrib.get('activePane'), 'bottomLeft')
        self.assertIsNotNone(sel)
        self.assertEqual(sel.attrib.get('pane'), 'bottomLeft')
        self.assertEqual(sel.attrib.get('activeCell'), 'A6')
        self.assertEqual(sel.attrib.get('sqref'), 'A6')

        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        self.assertEqual(wb.active.freeze_panes, 'A6')

    def test_multisheet_export_kpi_ribbon_standard_and_stacked_sections_openxml(self):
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

        # Sheet 1: kpi_ribbon -> A7, tabSelected=1
        sv1, pane1, sel1 = _parse_sheet_view_xml(resp.content, 1)
        self.assertEqual(sv1.attrib.get('rightToLeft'), '1')
        self.assertEqual(sv1.attrib.get('topLeftCell'), 'A1')
        self.assertEqual(sv1.attrib.get('tabSelected'), '1')
        self.assertEqual(pane1.attrib.get('topLeftCell'), 'A7')
        self.assertEqual(sel1.attrib.get('activeCell'), 'A7')
        self.assertEqual(sel1.attrib.get('sqref'), 'A7')

        # Sheet 2: stacked_sections -> A4, tabSelected NOT set
        sv2, pane2, sel2 = _parse_sheet_view_xml(resp.content, 2)
        self.assertIsNone(sv2.attrib.get('tabSelected'))
        self.assertEqual(sv2.attrib.get('topLeftCell'), 'A1')
        self.assertEqual(pane2.attrib.get('topLeftCell'), 'A4')
        self.assertEqual(sel2.attrib.get('activeCell'), 'A4')
        self.assertEqual(sel2.attrib.get('sqref'), 'A4')

        # Sheet 3: standard -> A6, tabSelected NOT set
        sv3, pane3, sel3 = _parse_sheet_view_xml(resp.content, 3)
        self.assertIsNone(sv3.attrib.get('tabSelected'))
        self.assertEqual(sv3.attrib.get('topLeftCell'), 'A1')
        self.assertEqual(pane3.attrib.get('topLeftCell'), 'A6')
        self.assertEqual(sel3.attrib.get('activeCell'), 'A6')
        self.assertEqual(sel3.attrib.get('sqref'), 'A6')

        wb = openpyxl.load_workbook(io.BytesIO(resp.content))
        self.assertEqual(wb.worksheets[0].freeze_panes, 'A7')
        self.assertEqual(wb.worksheets[1].freeze_panes, 'A4')
        self.assertEqual(wb.worksheets[2].freeze_panes, 'A6')

    def test_import_template_has_valid_frozen_openxml(self):
        resp = _DummyImporter(user=None).generate_template_response()
        self.assertEqual(resp.status_code, 200)
        sv1, pane1, sel1 = _parse_sheet_view_xml(resp.content, 1)
        self.assertEqual(sv1.attrib.get('rightToLeft'), '1')
        self.assertEqual(sv1.attrib.get('topLeftCell'), 'A1')
        self.assertEqual(sv1.attrib.get('tabSelected'), '1')
        self.assertEqual(pane1.attrib.get('topLeftCell'), 'A2')
        self.assertEqual(sel1.attrib.get('activeCell'), 'A2')
        self.assertEqual(sel1.attrib.get('sqref'), 'A2')

        sv2, pane2, _ = _parse_sheet_view_xml(resp.content, 2)
        self.assertIsNone(sv2.attrib.get('tabSelected'))
        self.assertIsNone(pane2)
