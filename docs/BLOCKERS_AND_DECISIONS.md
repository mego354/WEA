# WEA Pharma ERP — HR & Accounting Expansion Blockers & Decisions Tracker

**Last Updated:** 2026-12-12  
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

### Blocker 1 — Leave Entitlement Quantities & Eligibility Policy (Resolved via Configurable Rules)
- **Implemented:** Effective-dated `LeaveEntitlementRule` (experience/service-year tiers, age ≥ 50, disability flag, prorating, configurable `HRSettings.bracket_change_policy` defaulting to `prorated_mid_year`), dual-mode Casual Leave (`LeaveType.deducts_from_parent_type` supporting both separate pool and deduction from Annual), immutable `LeaveBalanceLedger`, Employee-Detail vacation creation + pending-leave editing, and Egyptian Labor Law No. 14 of 2025 configurable preset in `/settings/hr/`.

### Blocker 2 — Attendance Policy Parameters & GPS Exceptions (Resolved via Configurable Settings)
- **Implemented:** Multi-branch `CompanyBranch` + `EmployeeBranchAssignment`, per-employee `attendance_gps_mode` (`branch_required`, `gps_capture_only`, `exempt`), shared server-side GPS validation & spoofing detection (`master_data/gps_utils.py`), full `AttendanceExceptionRequest` lifecycle (employee submit/delete/retry + manager DataScope-enforced approve/reject), and Meeting Attendance (`Meeting`, `MeetingAttendance`, `finalize_meeting_attendance` cron command) — all configurable via `/settings/hr/`.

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

---

## 3. Verified Anomalies in `__حسابات WEA 2027_.xlsx` (Preserved & Documented)

Direct formula-and-value inspection of all 6 worksheets (including hidden sheets) confirmed the following workbook discrepancies that were **not** silently fabricated or overwritten:

1. **Hidden `DATA` Sheet vs. `تفصيلي ايرادات ومصروفات 2027` Category Count:** `DATA` lists only 8 expense categories (omits `Office Expenses / مصروفات مكتبية` and includes a trailing non-breaking space `\xa0` on `Transportation & Distribution Expenses`). The ERP seeds and reconciles **all 9 categories** from `تفصيلي ايرادات ومصروفات 2027` (`6100, 6200, 6250, 6300, 5200, 6400, 6700, 6500, 6600`) plus links legacy operational `ExpenseType` records (`بدل انتقال وزيارات → 6400`, `ضيافة وهدايا عينات → 6500`).
2. **`مرتبات 2027` Template Date & Payment Method Drift:** Month 2 header (Row 37) contains date `2026-02-27` instead of `2027-02-01`; Months 8–12 change `INSTA` to `insta` and clear Shahd Nadi's payment method; Rows 22–25 are blank template placeholders; all 12 months are recurring templates with zero actual bonuses/overtime/advances. Imported strictly as Employee master & recurring salary settings (`16` staff, monthly Basic/Gross `235,000.00`, Mobile `2,100.00`, Insurance `4,700.00`, Net `228,200.00`), **not** 12 fake payroll runs.
3. **`مصروفات 2027` Empty Data:** Contains only the 5-column header row (`Month`, `التاريخ`, `البند`, `بيان المصروفات`, `القيمة`) and **0 populated rows**. Zero fabricated expenses were created.
4. **Inconsistent Year Labels & `#DIV/0!` on Summary Sheets:** `تفصيلي ايرادات ومصروفات 2027` displays `WEA 2026` in the title and `اجمالى 2025` on Row 15 while Columns C/D span `2027-01-01..2027-12-31`, and hidden sheet `اجمالي 2026 ` displays `عن سنه 2025` while linking to `'تفصيلي ايرادات ومصروفات 2027'!W3..AA14`. All ERP percentages are division-by-zero protected (`0.00%` when denominator is zero) and follow the approved `2027` fiscal year.
5. **`حسابات موردين` Historical Ledger Formula Bug (Row 101):** All 8 supplier ledgers contain historical 2023–2026 movements (not imported as 2027 transactions per Q7). Row 101 contains an Excel copy-paste formula bug referencing `B19` instead of `B100`. See [`WORKBOOK_2027_MAPPING.md`](WORKBOOK_2027_MAPPING.md) for the exact 8-supplier reconciliation against `wea_local`.
