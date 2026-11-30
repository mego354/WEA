"""
Canonical constants, section registries, mappings, and reference expectations
for the WEA ERP reset, re-import, and reconciliation workflows.
"""
from decimal import Decimal

# Contact serial numbers that MUST be preserved during full contacts resets
# and never duplicated or overwritten with incomplete data during imports.
PRESERVED_CONTACT_SERIALS = (6489,)

# Canonical dependency-safe deletion order (children/dependents before parents)
RESET_SECTION_ORDER = (
    'visits',
    'agreements',
    'sales',
    'customer_accounting',
    'purchases',
    'vendor_accounting',
    'stock',
    'vaults',
    'contacts',
)

# Canonical dependency-safe import order (masters/parents before transactions)
IMPORT_SECTION_ORDER = (
    'contacts',
    'agreements',
    'visits',
    'purchases',
    'vendor_accounting',
    'sales',
    'customer_accounting',
)

# Sections that are financial / transactional and MUST refuse non-empty targets
# to prevent duplicate ledger entries or corrupted balances (Approved Decision #4).
STRICT_NON_EMPTY_IMPORT_SECTIONS = frozenset({
    'sales',
    'customer_accounting',
    'purchases',
    'vendor_accounting',
    'visits',
    'agreements',
})

# Status mappings (Bricks-Rep -> WEA ERP)
CONTACT_STATUS_MAP = {
    'customer': 'customer',
    'lead': 'lead',
    'inactive': 'inactive',
    '': 'inactive',
    '<not set>': 'inactive',
}

SALES_STATUS_MAP = {
    'invoiced': 'invoiced',
    'delivered': 'delivered',
    'manager_approval': 'manager_approval',
    'manager approved': 'manager_approval',
    'preparing': 'preparing',
    'pending': 'pending',
    'rejected': 'rejected',
    'cancelled': 'cancelled',
    'canceled': 'cancelled',
}

SALES_RETURN_STATUS_MAP = {
    'settled': 'settled',
    'picked': 'delivered',
    'delivered': 'delivered',
    'approved': 'approved',
    'pending': 'pending',
    'rejected': 'rejected',
    'cancelled': 'cancelled',
    'canceled': 'cancelled',
}

PURCHASE_STATUS_MAP = {
    'settled': 'settled',
    'picked': 'picked',
    'approved': 'approved',
    'pending': 'pending',
    'rejected': 'rejected',
    'split': 'split',
    'cancelled': 'cancelled',
    'canceled': 'cancelled',
}

PURCHASE_RETURN_STATUS_MAP = {
    'settled': 'settled',
    'delivered': 'delivered',
    'picked': 'delivered',
    'approved': 'approved',
    'pending': 'pending',
    'rejected': 'rejected',
    'cancelled': 'cancelled',
    'canceled': 'cancelled',
}

VISIT_STATUS_MAP = {
    'planned': 'planned',
    'new': 'planned',
    'scheduled': 'planned',
    'مخططة': 'planned',
    'started': 'started',
    'in_progress': 'started',
    'in progress': 'started',
    'جارية': 'started',
    'finished': 'finished',
    'completed': 'finished',
    'done': 'finished',
    'انتهت': 'finished',
    'منتهية': 'finished',
    'cancelled': 'cancelled',
    'canceled': 'cancelled',
    'ملغاة': 'cancelled',
}

AGREEMENT_STATUS_MAP = {
    'new': 'new',
    'pending': 'new',
    'draft': 'new',
    'done': 'done',
    'approved': 'done',
    'completed': 'done',
    'active': 'done',
}

CUST_TX_REASON_MAP = {
    'sales': 'sales',
    'payments': 'collection',
    'payment': 'collection',
    'collection': 'collection',
    'returns': 'sales_return',
    'return': 'sales_return',
    'sales_return': 'sales_return',
    'adjustment': 'settlement',
    'settlement': 'settlement',
    'opening': 'opening',
    'opening_balance': 'opening',
}

VENDOR_TX_REASON_MAP = {
    'purchases': 'purchase',
    'purchase': 'purchase',
    'purchase_payments': 'purchase_payments',
    'payments': 'purchase_payments',
    'payment': 'purchase_payments',
    'purchase_returns': 'purchase_returns',
    'returns': 'purchase_returns',
    'return': 'purchase_returns',
    'adjustment': 'settlement',
    'settlement': 'settlement',
    'opening': 'opening',
    'opening_balance': 'opening',
}

# Approved documented balance overrides (from BUSINESS_LOGIC.md §13)
APPROVED_CUSTOMER_BALANCE_OVERRIDES = {
    'W0047': Decimal('1988.20'),
}

# Initial reference totals provided by the business owner from the original Bricks UI.
# NOTE: These are reference benchmarks only and are NOT forced by altering formulas.
# Users may override them via `wea_reconcile --expected <path.json>`.
DEFAULT_BRICKS_EXPECTED_TOTALS = {
    'customers': {
        'total_debt': Decimal('668844.31'),     # إجمالي المديونية
        'total_credit': Decimal('9196738.58'),  # إجمالي الدائن
        'total_debit': Decimal('9853308.79'),   # إجمالي المدين
    },
    'vendors': {
        'total_debt': Decimal('306275.88'),     # إجمالي المديونية
        'total_credit': Decimal('881740.88'),   # إجمالي الدائن
        'total_debit': Decimal('581465.00'),    # إجمالي المدين
    },
}

# Actual filenames in `wea data/` (case-insensitive matching is also supported)
EXPECTED_DATA_FILES = {
    'contacts': 'contacts.xlsx',
    'agreements': 'agreements.xlsx',
    'visits': 'visits*.xlsx',
    'sales_orders': 'sales-orders.xlsx',
    'sales_returns': 'sales-orders-return.xlsx',
    'collections': 'collections.xlsx',
    'customer_accounts': 'customers-accounts.xlsx',
    'customer_transactions_1': 'customers-transactions1.xlsx',
    'customer_transactions_2': 'customers-transactions2.xlsx',
    'purchase_orders': 'purchase-orders.xlsx',
    'purchase_returns': 'purchase-orders-return.xlsx',
    'vendor_accounts': 'vendor-accounts.xlsx',
    'vendor_transactions': 'vendor-transactions.xlsx',
    'vendor_payments': 'vendor-payments.xlsx',
}
