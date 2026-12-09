from decimal import Decimal

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase

from master_data.validation_utils import parse_decimal_input, parse_positive_integer_quantity


class ParseDecimalInputValidationTests(SimpleTestCase):
    def test_valid_english_and_arabic_decimals(self):
        self.assertEqual(parse_decimal_input('125.50', field_label='السعر'), Decimal('125.50'))
        self.assertEqual(parse_decimal_input('125,50', field_label='السعر'), Decimal('125.50'))
        self.assertEqual(parse_decimal_input('0,90', field_label='الخصم'), Decimal('0.90'))
        self.assertEqual(parse_decimal_input('١٢٥٫٧٥', field_label='السعر'), Decimal('125.75'))
        self.assertEqual(parse_decimal_input('٥,٢٥', field_label='السعر'), Decimal('5.25'))
        self.assertEqual(parse_decimal_input('1,234.56', field_label='الإجمالي'), Decimal('1234.56'))
        self.assertEqual(parse_decimal_input(Decimal('14.000'), field_label='الضريبة'), Decimal('14.000'))
        self.assertEqual(parse_decimal_input(42, field_label='الكمية'), Decimal('42'))

    def test_empty_values_required_vs_optional(self):
        self.assertEqual(
            parse_decimal_input('', field_label='الشحن', required=False, default=Decimal('0.00')),
            Decimal('0.00'),
        )
        self.assertEqual(
            parse_decimal_input(None, field_label='الشحن', required=False, default=Decimal('0.00')),
            Decimal('0.00'),
        )
        with self.assertRaises(ValidationError):
            parse_decimal_input('', field_label='السعر', required=True)

    def test_rejects_ambiguous_thousands_and_malformed_inputs(self):
        for bad in ('1,000', '1,234,567', '12.34.56', '12,34,56', 'abc', 'NaN', 'Infinity', True, False):
            with self.subTest(bad=bad):
                with self.assertRaises(ValidationError):
                    parse_decimal_input(bad, field_label='السعر')

    def test_bounds_and_negative_rejection(self):
        with self.assertRaises(ValidationError):
            parse_decimal_input('-1.00', field_label='السعر', min_value=Decimal('0'))
        with self.assertRaises(ValidationError):
            parse_decimal_input('105', field_label='الخصم', min_value=Decimal('0'), max_value=Decimal('100'))
        self.assertEqual(
            parse_decimal_input('-5.50', field_label='التسوية', allow_negative=True, min_value=None),
            Decimal('-5.50'),
        )

    def test_positive_integer_quantity_supports_arabic_digits(self):
        self.assertEqual(parse_positive_integer_quantity('٢٥', item_label='الكمية'), 25)
        with self.assertRaises(ValidationError):
            parse_positive_integer_quantity('0', item_label='الكمية')
        with self.assertRaises(ValidationError):
            parse_positive_integer_quantity('1.5', item_label='الكمية')
