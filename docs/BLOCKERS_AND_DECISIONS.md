# WEA Pharma ERP — HR & Accounting Expansion Blockers & Decisions Tracker

**Last Updated:** 2026-12-11  
**Approved Accounting Cutover Date:** `2027-01-01`

---

## 1. Approved Business Decisions (Locked)

| ID | Topic | Approved Decision |
|---|---|---|
| Q1 | Inventory & Manufacturing Costs | **Perpetual inventory + WAC-based COGS** (`1300` -> `5100`) + separate non-inventory manufacturing/packaging overhead (`5200`). |
| Q2 | Revenue Recognition | **Accrual-based Net Sales** (`4100 Sales Revenue − 4110 Sales Returns`). Collections reduce AR (`1200`) and appear in Cash Flow. |
| Q3 | Payroll Deductions | **Gross Accrual** (`Gross − K` salary expense; mobile `I` recovery to `6200`; insurance `J` liability `2210`; collection custody `L` settles rep vault `1130`; advance `M` reduces `1400`; net `O` to `2200`). |
| Q4.1 | Weekly Weekend | **Friday and Saturday** (`[4, 5]`, configurable in `HRSettings`). |
| Q4.2 | Casual Leave | **Separate balance** from Annual Leave. |
| Q4.3 | Unused Annual Leave Carry-Over | **Manual HR approval required** (no automatic carry-over or silent forfeiture). |
| Q4.4 | Self-Approval of Leave | **Allowed** when the requester holds `hr:leaves/approve` within DataScope (full immutable `LeaveApprovalLog` preserved). |
| Q5 | Employee Status During Short Leave | Keep `employment_status = 'active'` and show derived Arabic badge **«في إجازة حالياً»**; reserve `on_leave` for extended/explicit lifecycle changes. |
| Q6 | Attendance Scope | **Full daily check-in/check-out attendance** for office and field employees with configurable schedules, corrections, approvals, summaries, and payroll integration. |
| Q7 | Historical Accounting | **Opening-balance cutover** at `2027-01-01` via dry-run/apply management command; no historical 2024–2026 journal backfilling. |
| Q8 | Department Access | Existing **OWN / BRICK / AREA / ALL** DataScope + `direct_manager` hierarchy. No `DEPARTMENT` scope added. |

---

## 2. Explicit Open Blockers (Must Be Confirmed Before Production Activation)

### Blocker 1 — Leave Entitlement Quantities & Eligibility Policy
- **Unresolved**: Official annual leave quota (provisional default `21` days), casual leave quota (provisional default `6` days), sick leave paid/unpaid tier rules (provisional default `180` days), and tenure/age-based increments (e.g., 30 days after 10 years or age 50).
- **Mitigation Implemented**: All quotas and flags are editable via `HRSettings` and `LeaveType` (clearly marked provisional) with per-employee `LeaveBalance` adjustments.

### Blocker 2 — Attendance Policy Parameters
- **Unresolved**: Standard workday start/end times (provisional `09:00`–`17:00`), late grace period (provisional `15` min), early-departure threshold, overtime multiplier/eligibility, GPS capture/geofence requirements for office vs. field staff, who may correct/approve attendance, and whether/how `activities.Visit` interacts with attendance.
- **Mitigation Implemented**: Configurable `WorkSchedule` and `HRSettings` attendance policies; field visits are **never** silently assumed to equal attendance without explicit configuration.

### Blocker 3 — Supplier Balance Reconciliation (Excel `حسابات موردين` vs. Live ERP `VendorAccount`)
- **Unresolved Variances (Observed in `wea_local`)**:
  - `مصنع اورجانيك للمكملات الغذائيه`: Excel `89,310.00` vs ERP `78,503.87` (Diff `+10,806.13`)
  - `مصنع سعيد للمكملات الغذائيه`: Excel `185,774.50` vs ERP `133,423.00` (Diff `+52,351.50`)
  - `مصنع العز تيوب 6 اكتوبر`: Excel `291.00` vs ERP `0.00` (Diff `+291.00`)
  - `مصانع الومنيوم / ميتاباك`: Excel `70.00` vs ERP `0.00` (Diff `+70.00`)
  - Missing ERP supplier records: `مصنع ليدر 6 اكتوبر` (Excel `41,398.00`), `مصنع لوج لعبوات البلاستيك` (Excel `0.00`).
- **Action Required**: Reconcile via `accounting_init_opening_balances` dry-run report and obtain accountant sign-off before running `--apply`.

### Blocker 4 — Opening Balance Equity Classification (`3300`)
- **Unresolved**: The balancing plug posted to `3300 — حساب أرصدة افتتاحية` during cutover must be explicitly classified by the company accountant into Paid-in Capital (`3100`), Retained Earnings (`3200`), or Owner Current (`3400`).
- **Mitigation Implemented**: Opening cutover command posts strictly to `3300` and never auto-reclassifies equity.

### Blocker 5 — Production Cutover Execution Approval
- **Rule**: `accounting_init_opening_balances --apply` and `hr_bootstrap_employees --apply` MUST NOT run automatically during deployment. Both default to dry-run and require explicit confirmation flags after verified backup and accountant/HR sign-off.

### Blocker 6 — Existing Workflow Conflicts
- **Verified**: Existing Sales/Purchase order editing (including net-delta edits with linked payments), collection editing/reversal, and submission-time vs. approval-time posting flags (`stock_posted`/`financial_posted`) are preserved 100% by posting delta/reversal journals inside `AccountingPostingService` rather than restricting existing workflows.
- **Fiscal Period Lock Note**: Once a `FiscalPeriod` is explicitly closed (`status='closed'`), mutating or backdating operational financial records into that closed period is blocked with a clear Arabic validation message; open periods remain completely unrestricted.
