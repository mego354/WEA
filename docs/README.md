# WEA Pharma ERP — Documentation Index

This directory contains the authoritative technical documentation for the WEA Pharma ERP project.
Every contributor and AI agent must consult these documents before modifying system behavior.

---

## Authoritative Documentation Set

| Document | Description |
|---|---|
| [**ARCHITECTURE.md**](ARCHITECTURE.md) | High-level system architecture, app dependencies, layered design, core models, and data flows. |
| [**BUSINESS_LOGIC.md**](BUSINESS_LOGIC.md) | Core business logic, status machines, visit GPS rules, inventory memos, sales/purchase lifecycles, and audit logging. |
| [**AUTHORIZATION.md**](AUTHORIZATION.md) | Canonical roles, Role Settings (sole permission & notification-rule UI), configurable scopes (`ScopeResolutionService`), and territorial oversight. |
| [**UI_UX_GUIDE.md**](UI_UX_GUIDE.md) | Arabic RTL design system, compact UI standards, drawer filter persistence, table column manager, and mobile patterns. |
| [**CODING_STANDARDS.md**](CODING_STANDARDS.md) | Engineering standards, IDOR prevention, concurrency locking (`select_for_update`), transaction safety, and clean code principles. |
| [**TESTING.md**](TESTING.md) | Test suite architecture across all 13 apps, test execution commands, coverage inventory, and testing standards. |
| [**DATABASE_HANDLING.md**](DATABASE_HANDLING.md) | Practical guide for MySQL (`mysqlclient`) & SQLite switching, local/PythonAnywhere `.env` setup, backups, retention, bidirectional `db_transfer`, safe deploys, and emergency recovery. |
| [**DEPLOYMENT.md**](DEPLOYMENT.md) | Installation instructions, environment variables, Linux/PythonAnywhere deployment, static file management, Cloudflare R2 storage, and backups. |
| [**DEPLOYMENT_CHECKLIST.md**](DEPLOYMENT_CHECKLIST.md) | Production deployment preflight and post-deploy verification checklist. |
| [**PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md**](PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md) | Production deployment workflow and local-from-production DB sync runbook. |
| [**WEA_DATA_RESET_AND_REIMPORT_GUIDE.md**](WEA_DATA_RESET_AND_REIMPORT_GUIDE.md) | Step-by-step runbook for resetting business data (`wea_reset`), re-importing Excel datasets (`wea_import`), reconciling financials (`wea_reconcile`), and restoring backups. |
| [**API_REFERENCE.md**](API_REFERENCE.md) | Specifications for JSON and AJAX endpoints, request/response contracts, and error responses. |
| [**notifications-deep-linking.md**](notifications-deep-linking.md) | Arabic notifications registry (96 events across 12 apps), FCM HTTP v1 delivery, device registration, and Capacitor deep linking. |
| [**REMEDIATION_TRACKER.md**](REMEDIATION_TRACKER.md) | Live remediation tracker for all 83 technical audit findings, statuses, migrations, and verification results. |
| [**CREDENTIAL_ROTATION_AND_GIT_CLEANUP.md**](CREDENTIAL_ROTATION_AND_GIT_CLEANUP.md) | Operator checklist for rotating exposed production secrets (`OPS-01`) and safely coordinating Git history cleanup (`OPS-03`). |

---

## Agent Engineering Contract

For AI coding agents, the primary entry point is the root contract:
[`AGENTS.md`](../AGENTS.md)


- [`BLOCKERS_AND_DECISIONS.md`](BLOCKERS_AND_DECISIONS.md): Approved business decisions (Q1–Q8) and open pre-production blockers (leave quotas, attendance policies, supplier reconciliation, opening equity classification, production cutover approval).
- [`WORKBOOK_2027_MAPPING.md`](WORKBOOK_2027_MAPPING.md): Exact `__حسابات WEA 2027_.xlsx` 6-sheet mapping, financial & supplier reconciliation, 16-staff HR onboarding table, and HR/Accounting route coverage matrix.
