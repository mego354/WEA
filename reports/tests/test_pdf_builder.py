from decimal import Decimal
from django.core.management import call_command
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import Role, User
from catalog.models import Product, ProductCategory
from contacts.models import Contact
from inventory.models import Warehouse
from master_data.models import Area
from master_data.pdf_builder import ERPReportPDFBuilder, render_report_payload_to_pdf
from master_data.pdf_service import generate_account_statement_pdf, generate_order_pdf
from sales.models import CustomerAccount, SalesOrder, SalesOrderItem


class UnifiedPDFBuilderTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        call_command('setup_permissions')
        cls.superadmin_role = Role.objects.get(name=Role.ROLE_SUPERADMIN)
        cls.admin = User.objects.create_user(
            username='pdf_admin@example.com',
            email='pdf_admin@example.com',
            password='Password123!',
            role=cls.superadmin_role,
            name='مدير الاختبار',
            is_superuser=True,
            is_staff=True,
        )
        cls.cairo = Area.objects.create(name='القاهرة PDF', code='CAI-PDF', area_type='governorate')
        cls.customer = Contact.objects.create(
            name='صيدلية الشفاء PDF',
            status='customer',
            is_customer=True,
            area=cls.cairo,
            created_by=cls.admin,
        )
        cls.wh = Warehouse.objects.create(name='مخزن PDF', code='WH-PDF')
        cls.cat = ProductCategory.objects.create(name='أدوية PDF')
        cls.prod = Product.objects.create(
            name='دواء تجريبي 500mg',
            sku_code='PDF-500',
            category=cls.cat,
            retail_price=Decimal('100.00'),
        )

    def test_arabic_english_mixed_kpi_kv_empty_and_grouped_tables(self):
        builder = ERPReportPDFBuilder(
            title='تقرير الأداء الشامل — Commercial ERP/CRM',
            subtitle='Mixed Arabic & English Report 2026',
            period_label='2026-01-01 → 2026-01-31',
            filter_summary='المحافظة: القاهرة | Status: Active',
            user=self.admin,
            orientation='portrait',
        )
        builder.add_kpi_grid([
            {'label': 'الزيارات المكتملة', 'value': 42, 'sub': 'Completed Visits', 'tone': 'teal'},
            {'label': 'نسبة التغطية', 'value': 87.5, 'format': 'percent', 'tone': 'emerald'},
            {'label': 'إجمالي المبيعات', 'value': Decimal('15420.50'), 'format': 'money', 'tone': 'indigo'},
            {'label': 'غير مزارة', 'value': 6, 'tone': 'rose'},
        ], title='مؤشرات الأداء الرئيسية')
        builder.add_key_value_grid([
            {'label': 'العميل', 'value': 'صيدلية الشفاء — Al-Shifa Pharmacy'},
            {'label': 'الكود', 'value': 'SHF-001'},
        ], title='بيانات الحساب')
        builder.add_table(
            title='قسم فارغ للاختبار',
            columns=[{'header': 'العمود', 'key': 'a', 'width': 20}],
            rows=[],
            empty_message='لا توجد سجلات في هذا القسم.',
        )
        builder.add_grouped_tables(
            title='قائمة التغطية المصنفة',
            groups=[
                {
                    'name': 'الصيدليات',
                    'subtitle': '2 حساب (1 مزار | 1 غير مزار)',
                    'rows': [
                        {'name': 'صيدلية أ', 'code': 'P1', 'visits': 3},
                        {'name': 'صيدلية ب', 'code': 'P2', 'visits': 0},
                    ],
                },
                {
                    'name': 'المنشآت الطبية',
                    'subtitle': '1 حساب (1 مزار)',
                    'rows': [{'name': 'عيادة النور', 'code': 'C1', 'visits': 2}],
                },
            ],
            columns=[
                {'header': 'الاسم', 'key': 'name', 'width': 30, 'align': 'right'},
                {'header': 'الكود', 'key': 'code', 'width': 15, 'align': 'center'},
                {'header': 'الزيارات', 'key': 'visits', 'width': 15, 'align': 'center'},
            ],
        )
        pdf_bytes = builder.build_bytes()
        self.assertTrue(pdf_bytes.startswith(b'%PDF-1.'))
        self.assertGreater(len(pdf_bytes), 2000)

    def test_long_table_multipage_and_row_limit_guardrail(self):
        # 120 rows spanning multiple pages + repeated headers + large dataset cap
        builder = ERPReportPDFBuilder(
            title='تقرير جدول طويل متعدد الصفحات',
            user=self.admin,
            orientation='landscape',
            max_rows_per_table=80,
        )
        rows = [{'idx': i, 'name': f'حساب رقم {i} - Account #{i}', 'val': Decimal('125.50')} for i in range(120)]
        builder.add_table(
            title='جدول السجلات الطويل',
            columns=[
                {'header': '#', 'key': 'idx', 'width': 10, 'align': 'center'},
                {'header': 'الاسم', 'key': 'name', 'width': 40, 'align': 'right'},
                {'header': 'القيمة', 'key': 'val', 'width': 20, 'align': 'left', 'pdf_format': 'money'},
            ],
            rows=rows,
            summary_row={'idx': 'الإجمالي', 'val': Decimal('15060.00')},
        )
        pdf_bytes = builder.build_bytes()
        self.assertTrue(pdf_bytes.startswith(b'%PDF-1.'))
        # Multiple pages generated (/Type /Page appears > 1 time)
        self.assertGreaterEqual(pdf_bytes.count(b'/Type /Page'), 2)

    def test_auto_landscape_orientation_for_wide_tables(self):
        payload = {
            'title': 'تقرير عريض تلقائي',
            'slug': 'wide-test',
            'sections': [{
                'kind': 'table',
                'title': 'جدول 9 أعمدة',
                'columns': [{'header': f'عمود {i}', 'key': f'c{i}', 'width': 12} for i in range(9)],
                'rows': [{f'c{i}': f'قيمة {i}' for i in range(9)}],
            }],
        }
        pdf_bytes, fname = render_report_payload_to_pdf(payload, user=self.admin, orientation='auto')
        self.assertTrue(pdf_bytes.startswith(b'%PDF-1.'))
        self.assertTrue(fname.endswith('.pdf'))

    def test_existing_order_and_statement_pdfs_regression(self):
        order = SalesOrder.objects.create(
            customer=self.customer,
            source_warehouse=self.wh,
            order_date=timezone.localdate(),
            status='delivered',
            subtotal=Decimal('200.00'),
            grand_total=Decimal('200.00'),
            created_by=self.admin,
        )
        SalesOrderItem.objects.create(order=order, product=self.prod, quantity=2, unit_price=Decimal('100.00'))
        order_pdf, order_fname = generate_order_pdf('salesorder', order, user=self.admin)
        self.assertTrue(order_pdf.startswith(b'%PDF-1.'))
        self.assertTrue(order_fname.endswith('.pdf'))

        CustomerAccount.objects.get_or_create(customer=self.customer, defaults={'current_balance': Decimal('200.00')})
        today = timezone.localdate()
        stmt_pdf, stmt_fname = generate_account_statement_pdf(
            party_type='customer',
            contact=self.customer,
            start_date=today.replace(day=1),
            end_date=today,
            user=self.admin,
        )
        self.assertTrue(stmt_pdf.startswith(b'%PDF-1.'))
        self.assertTrue(stmt_fname.endswith('.pdf'))

    def test_fast_arabic_reshaper_matches_default_and_handles_xml_chars(self):
        import arabic_reshaper
        from bidi.algorithm import get_display
        from master_data.pdf_core import ar

        default_reshaper = arabic_reshaper.ArabicReshaper()
        samples = [
            'لا توجد بيانات',
            'الإجمالي',
            'صيدلية الشفاء & العافية <فرع 1>',
            'Al-Noor Pharmacy & Clinic',
            '12345',
        ]
        for s in samples:
            expected_plain = get_display(default_reshaper.reshape(s)) if any('\u0600' <= c <= '\u06FF' for c in s) else s
            self.assertEqual(ar(s, escape_xml=False), expected_plain)
            if '&' in s:
                self.assertIn('&amp;', ar(s, escape_xml=True))
                self.assertNotIn('&amp;', ar(s, escape_xml=False))

    def test_hybrid_table_cells_with_special_chars_and_long_arabic_wrap(self):
        builder = ERPReportPDFBuilder(
            title='اختبار الأداء والالتفاف للجدول الكبير',
            user=self.admin,
            orientation='landscape',
        )
        rows = [
            {
                'code': f'C-{i:04d}',
                'name': (
                    f'صيدلية الشفاء & الرعاية الطبية المتكاملة فرع شارع التسعين الشمالي رقم {i}'
                    if i % 5 == 0
                    else f'صيدلية النور & الأمل {i}'
                ),
                'status': 'عميل فعلي',
                'visits': i % 7,
            }
            for i in range(400)
        ]
        builder.add_table(
            title='جدول هجين 400 صف',
            columns=[
                {'header': 'الكود', 'key': 'code', 'width': 12, 'align': 'center'},
                {'header': 'اسم الحساب', 'key': 'name', 'width': 32, 'align': 'right'},
                {'header': 'الحالة', 'key': 'status', 'width': 14, 'align': 'center'},
                {'header': 'الزيارات', 'key': 'visits', 'width': 10, 'align': 'center'},
            ],
            rows=rows,
        )
        pdf_bytes = builder.build_bytes()
        self.assertTrue(pdf_bytes.startswith(b'%PDF-1.'))
        self.assertGreaterEqual(pdf_bytes.count(b'/Type /Page'), 5)
