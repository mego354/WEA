"""
WEA Pharma ERP — Reusable Data Reset, Excel Re-import & Financial Reconciliation Package.

Provides:
- constants: Section definitions, status/reason mappings, preserved entities, reference totals.
- utils: Streaming Excel readers, parsers, local SQLite safety guard, verified backup,
  pre-reset snapshots, CSV/JSON report writers, and notification signal suppression.
- reset_service: Declarative, dependency-aware data reset service.
- import_service: Dataset-specific, non-empty-guarded Excel import services.
- reconciliation_service: Three-way financial & operational reconciliation service.
"""
