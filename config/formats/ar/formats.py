# Authoritative Arabic ERP locale formatting (`SYS-10` & `SYS-11`):
# Overrides Django's built-in `ar` locale `DECIMAL_SEPARATOR = ","` which caused
# `|floatformat:2|intcomma` to produce corrupted strings like `12,345,67`.
# Note: `USE_THOUSAND_SEPARATOR` stays `False` in `config/settings.py` so raw integer
# PKs and HTML `<input>` values never receive stray commas.

DECIMAL_SEPARATOR = "."
THOUSAND_SEPARATOR = ","
NUMBER_GROUPING = 3

DATE_FORMAT = "d/m/Y"
SHORT_DATE_FORMAT = "d/m/Y"
DATETIME_FORMAT = "d/m/Y H:i"
SHORT_DATETIME_FORMAT = "d/m/Y H:i"
TIME_FORMAT = "H:i"
YEAR_MONTH_FORMAT = "m/Y"
MONTH_DAY_FORMAT = "d/m"

DATE_INPUT_FORMATS = [
    "%Y-%m-%d",
    "%d/%m/%Y",
    "%d-%m-%Y",
]
DATETIME_INPUT_FORMATS = [
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%d/%m/%Y %H:%M:%S",
    "%d/%m/%Y %H:%M",
]
