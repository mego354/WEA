# WEA Pharma ERP — 2027 Financial Workbook Mapping, Reconciliation & Route Matrix

**Source Workbook:** `__حسابات WEA 2027_.xlsx` (all 6 worksheets, including hidden sheets `DATA` and `اجمالي 2026 `)  
**Verified Against:** Local MySQL `wea_local` & codebase on branch `feature/hr-payroll-accounting-erp` (`2026-12-12`)  
**Approved Cutover Date:** `2027-01-01` (**Production cutover NOT executed**)

---

## 1. Workbook-to-ERP Mapping (All 6 Sheets)

| Worksheet / Field | Business Meaning | Target ERP Model / Service / Route | Status |
|---|---|---|---|
| `DATA` (hidden) | Reference list of 8 expense categories (omits Office Expenses; trailing `\xa0` on Transport) | `master_data.ExpenseType` + `accounting.Account` (reconciled to all 9 categories) | Matched (reconciled to 9) |
| `مرتبات 2027` Col A–C (`م`, `اسم الموظف`, `الوظيفة / القسم`) | 16 genuine staff master rows (rows 6–21; rows 22–25 blank) | `hr.Employee`, `hr.Administration`, `hr.Department`, `hr.JobTitle` via `hr_bootstrap_employees` | Matched (16/16 onboarded) |
| `مرتبات 2027` Col D–G (`أساسي`, `بدلات`, `إضافي`, `حوافز/مكافآت`) | Gross salary components (`H = D+E+F+G`) | `hr.Employee` defaults + `hr.PayrollEntry` (`basic_salary`, `allowances`, `overtime`, `incentives_bonuses`, `gross_earnings`) | Matched |
| `مرتبات 2027` Col I–M (`موبايل`, `تأمين`, `خصومات`, `عهدة تحصيلات`, `سلف`) | Separate deductions (`N = I+J+K+L+M`, `O = H-N`) | `hr.PayrollEntry` + `PayrollService` (Q3 gross accrual: `6100` Gross-K, `6200` Mobile, `2210` Insurance, `1130`+Rep Vault Custody, `1400`+`EmployeeAdvance` FIFO, `2200` Net) | Matched |
| `مرتبات 2027` Col P–Q (`ملاحظات`, `Payment Method`) | Notes + ADIB / Wallet / INSTA / Cash payout reference | `Employee.payout_method`, `payout_bank_name`, `payout_account_ref`, `PayrollEntry.payout_method`, `payout_reference`, `notes` | Matched |
| `مصروفات 2027` Col A–E (`Month`, `التاريخ`, `البند`, `بيان المصروفات`, `القيمة`) | Operating expense vouchers (**0 populated rows** in workbook) | `accounting.ExpenseVoucher`, `ExpenseService` (`/finance/expenses/`, create/edit/approve/cancel/reverse/export + attachment) | Matched (0 rows to import) |
| `حسابات موردين` (8 supplier ledgers) | Historical 2023–2026 supplier debit/credit/running-balance statements (manufacturing, packaging, printing, plates, tubes) | Existing `treasury.VendorAccount` + `VendorTransaction` + `accounting.VendorBill` + `/finance/suppliers/<id>/statement/` (HTML + Excel) | Matched (historical balances reconciled; cutover pending Blocker 3) |
| `تفصيلي ايرادات ومصروفات 2027` | Monthly 9-category P&L (`W = SUM(9)`, `% = cat/W`, `X = W/Y`, `Z = Y-W`, `AA = Z/Y`) | `FinancialReportingService.get_monthly_pnl(year)` (`/finance/statements/?tab=pnl` + Excel export; official `Y` = accrual Net Sales `4100 - 4110`) | Matched |
| `اجمالي 2026 ` (hidden) | Annual 12-month summary (`Month`, `Total Expenses`, `Net Revenue`, `Net Profit`, `Net Profit %`) | `/finance/statements/?tab=annual_summary` + Excel export (`WEA_AnnualSummary_<year>.xlsx`) | Matched |

---

## 2. Financial & Supplier Reconciliation Summary

### 2.1 Monthly Payroll Baseline (`مرتبات 2027` vs. Onboarded `wea_local`)

| Component | Workbook Monthly Total (EGP) | ERP `hr.Employee` Sum (EGP) | Variance |
|---|---:|---:|---:|
| Basic Salary / Gross (`D`/`H`) | `235,000.00` | `235,000.00` | `0.00` |
| Mobile Deduction (`I`) | `2,100.00` | `2,100.00` | `0.00` |
| Insurance Deduction (`J`) | `4,700.00` | `4,700.00` | `0.00` |
| Total Recurring Deductions (`N`) | `6,800.00` | `6,800.00` | `0.00` |
| Recurring Net Salary (`O`) | `228,200.00` | `228,200.00` | `0.00` |

### 2.2 Expense Categories (9 Workbook Categories + 2 Legacy Operational Types)

All 11 `master_data.ExpenseType` records in `wea_local` are mapped to their exact COA accounts:
`6100` (`مرتبات حوافز`), `6200` (`مصروفات إدارية`), `6250` (`مصروفات مكتبية`), `6300` (`مصروفات الحسابات والضرائب`), `5200` (`تكاليف تصنيع`), `6400` (`مصروفات نقل وتوزيع` + legacy `بدل انتقال وزيارات`), `6700` (`رسوم تسجيل وترخيص`), `6500` (`مصروفات الدعاية` + legacy `ضيافة وهدايا عينات`), `6600` (`مصروفات التسويق`).

### 2.3 Supplier Reconciliation (`حسابات موردين` vs. `wea_local` `VendorAccount`)

| # | Workbook Supplier | Workbook Closing (EGP) | ERP Match (`Contact.id`) | ERP Balance (EGP) | Variance (EGP) | Status |
|---|---|---:|---|---:|---:|---|
| 1 | مصنع اورجانيك للمكملات الغذائيه | `89,310.00` | `82411` | `78,503.87` | `+10,806.13` | Needs accountant reconciliation (Blocker 3) |
| 2 | مصنع سعيد للمكملات الغذائيه | `185,774.50` | `82496` | `133,423.00` | `+52,351.50` | Needs accountant reconciliation (Blocker 3) |
| 3 | مصنع ليدر 6 اكتوبر د. عبد الله عمر | `41,398.00` | — | — | `+41,398.00` | Missing in ERP (Blocker 3) |
| 4 | مصنع العز تيوب 6 اكتوبر | `291.00` | `82491` | `0.00` | `+291.00` | Needs accountant reconciliation (Blocker 3) |
| 5 | مصنع لوج لعبوات البلاستيك | `0.00` | — | — | `0.00` | Missing in ERP (zero balance) |
| 6 | مصانع الومنيوم | `70.00` | `82489` (ميتاباك) | `0.00` | `+70.00` | Needs accountant reconciliation (Blocker 3) |
| 7 | مصنع البطل لبخاخات الانف فى دمياط | `0.00` | `82493` | `0.00` | `0.00` | Matched |
| 8 | مطبعة المصريه للتوريدات مهندس زكى منصور | `29,400.00` | `82495` | `29,400.00` | `0.00` | Matched |

*Note: Row 101 in `حسابات موردين` contains an Excel formula copy-paste error referencing `B19` instead of `B100`. No historical 2023–2026 transactions were imported as 2027 journals, and no opening balances were posted.*

---

## 3. HR Onboarding Reconciliation (`wea_local`)

| Category | Expected | Actual | Difference |
|---|---:|---:|---:|
| Genuine non-IT WEA staff | 16 | 16 | 0 |
| Workbook payroll employees | 16 | 16 | 0 |
| Employees linked to existing ERP login accounts | 15 | 15 | 0 |
| Genuine employees without ERP login (`Sara Faisal`) | 1 | 1 | 0 |
| IT / test / archive accounts excluded (`mahmoudmegahd010000@gmail.com`, `test@bricks-rep.com`, `historical_archive@wea.com`) | 3 | 3 | 0 |
| Duplicate employee profiles | 0 | 0 | 0 |

### Onboarded Staff Directory (`EMP-0001` .. `EMP-0016`)

| Code | Employee Name | Job Title | Linked ERP User | Direct Manager | Region | Basic | Mob | Ins | Payout |
|---|---|---|---|---|---|---:|---:|---:|---|
| `EMP-0001` | Wael Atta | CEO | `wea.pharm2020@gmail.com` | — | HQ (All) | 30,000 | 0 | 0 | Cash (unassigned) |
| `EMP-0002` | Mohamed Essam | District manager | `wea.district.m.1@gmail.com` | Wael Atta | الجيزة | 27,000 | 150 | 800 | ADIB `100000633481` |
| `EMP-0003` | Mohamed Abd Algwad | District manager | `wea.district.m.2@gmail.com` | Wael Atta | الفيوم | 20,000 | 150 | 800 | Wallet `01110381284` |
| `EMP-0004` | Abd Alwhab Mohamed | Sales Representative | `sales.giza@gmail.com` | Mohamed Essam | الجيزة | 14,000 | 150 | 250 | INSTA `01017795782` |
| `EMP-0005` | Shahd Nadi | Office Manager | `wea.acc2020@gmail.com` | Wael Atta | HQ (All) | 6,000 | 150 | 250 | INSTA `01019906715` |
| `EMP-0006` | Mohamed Albdry | Medical Representative | `wea.imbaba@gmail.com` | Mohamed Essam | الجيزة | 16,500 | 150 | 250 | INSTA `01156671298` |
| `EMP-0007` | Shahd Ashraf | Medical Representative | `wea.bolaq@gmail.com` | Mohamed Essam | الجيزة | 15,000 | 150 | 250 | INSTA `01201010716` |
| `EMP-0008` | Ahmed Abd Alazem | Medical Representative | `wea.faisal@gmail.com` | Mohamed Essam | الجيزة | 15,000 | 150 | 350 | Wallet `01064092952` |
| `EMP-0009` | Dina Mohamed | Medical Representative | `wea.maadi2@gmail.com` | Mohamed Essam | القاهرة | 15,000 | 150 | 250 | INSTA `01282985179` |
| `EMP-0010` | Dina Ali | Medical Representative | `bni.suief@gmail.com` | Mohamed Abd Algwad | بني سويف | 14,000 | 150 | 250 | INSTA `01155107363` |
| `EMP-0011` | Mohamed Hatem | Medical Representative | `wea.fayoum@gmail.com` | Mohamed Abd Algwad | الفيوم | 13,000 | 150 | 250 | INSTA `01092554038` |
| `EMP-0012` | Steven Ayad | Medical Representative | `minia.north....@gmail.com` | Mohamed Abd Algwad | المنيا | 12,000 | 150 | 250 | Wallet `01099477464` |
| `EMP-0013` | Shorouq Ashraf | Medical Representative | `wea.doki@gmail.com` | Mohamed Essam | الجيزة | 10,000 | 150 | 250 | Cash (unassigned) |
| `EMP-0014` | Habiba Waleed | Medical Representative | `wea.haram@gmail.com` | Mohamed Essam | الجيزة | 12,000 | 150 | 250 | Cash (unassigned) |
| `EMP-0015` | Ayman Emad | Medical Representative | `minia.south@gmail.com` | Mohamed Abd Algwad | المنيا | 12,000 | 150 | 250 | Cash (unassigned) |
| `EMP-0016` | Sara Faisal | Office assistant | *(None)* | Shahd Nadi | HQ | 3,500 | 0 | 0 | Cash (unassigned) |

*Missing optional personal fields (National ID, Date of Birth, Address, Emergency Contact, Personal Documents) remain blank and editable by authorized HR users — never fabricated.*

---

## 4. Complete HR & Accounting Route Coverage Matrix

### Accounting (`/finance/*`)

| Route | Methods | Permission | Status |
|---|---|---|---|
| `/finance/accounts/` | GET | `accounting:coa/view` | Verified (200 / 403) |
| `/finance/accounts/create/` | POST | `accounting:coa/manage` | Verified |
| `/finance/accounts/<pk>/ledger/` (`?export=excel`) | GET | `accounting:coa/view` | Verified (200 / 403 + Excel) |
| `/finance/journals/` | GET | `accounting:journals/list` | Verified (filters + reset + pagination) |
| `/finance/journals/create/` | GET, POST | `accounting:journals/create` | Verified (balanced + control-account lock) |
| `/finance/journals/<pk>/` | GET | `accounting:journals/view` | Verified |
| `/finance/journals/<pk>/reverse/` | POST | `accounting:journals/reverse` | Verified (manual-only guard) |
| `/finance/expenses/` | GET | `accounting:expenses/list` | Verified (filters + reset + pagination) |
| `/finance/expenses/create/` | GET, POST | `accounting:expenses/create` | Verified (attachment upload + approval threshold) |
| `/finance/expenses/<pk>/edit/` | GET, POST | `accounting:expenses/create` | Verified (pending-only guard; blocks posted) |
| `/finance/expenses/<pk>/approve/` | POST | `accounting:expenses/approve` | Verified |
| `/finance/expenses/<pk>/cancel/` | POST | `accounting:expenses/create` | Verified (pending-only guard; blocks posted) |
| `/finance/expenses/<pk>/reverse/` | POST | `accounting:expenses/reverse` | Verified |
| `/finance/expenses/export/` | GET | `accounting:expenses/list` | Verified (forwards active filters) |
| `/finance/vendor-bills/` | GET | `accounting:vendor_bills/list` | Verified (filters + supplier statement link) |
| `/finance/vendor-bills/create/` | GET, POST | `accounting:vendor_bills/create` | Verified |
| `/finance/vendor-bills/<pk>/reverse/` | POST | `accounting:vendor_bills/reverse` | Verified |
| `/finance/suppliers/<supplier_id>/statement/` (`?export=excel`) | GET | `accounting:reports/view` | Verified (reconciles 100% with `VendorAccount`) |
| `/finance/periods/` | GET | `accounting:periods/manage` | Verified |
| `/finance/periods/<pk>/<action>/` | POST | `accounting:periods/manage` | Verified (close/reopen) |
| `/finance/reconciliations/create/` | POST | `accounting:reconciliation/manage` | Verified |
| `/finance/statements/` (`trial_balance`, `pnl`, `annual_summary`, `balance_sheet`, `cash_flow`, `reconciliation`) | GET | `accounting:reports/view` | Verified (all 6 tabs + 9 workbook categories + `%`) |
| `/finance/statements/export/` | GET | `accounting:reports/export` | Verified (all Excel exports) |

### HR & Payroll (`/hr/*`)

| Route | Methods | Permission | Status |
|---|---|---|---|
| `/hr/employees/` | GET | `hr:employees/list` | Verified (filters + reset + pagination + leave badge) |
| `/hr/employees/me/` | GET | `hr:self_service/view` | Verified |
| `/hr/employees/create/` | GET, POST | `hr:employees/create` | Verified |
| `/hr/employees/<pk>/` (`profile`, `documents`, `leaves`, `attendance`, `finance`, `history`) | GET | `hr:employees/view` / self | Verified (all 6 tabs + salary/national-ID gating) |
| `/hr/employees/<pk>/edit/` | GET, POST | `hr:employees/edit` | Verified (salary-edit permission gated) |
| `/hr/employees/export/` | GET | `hr:employees/export` | Verified |
| `/hr/employees/<pk>/status/` | POST | `hr:employees/change_status` | Verified (clearance obligations check) |
| `/hr/employees/<pk>/documents/upload/` | POST | `hr:documents/manage` | Verified |
| `/hr/documents/<doc_id>/download/` | GET | `hr:documents/view` / self | Verified (private download) |
| `/hr/leaves/` | GET | `hr:leaves/list` / self | Verified (filters + team calendar + provisional banner) |
| `/hr/leaves/create/` | POST | `hr:leaves/create` | Verified (Fri/Sat + holiday exclusion + attachment) |
| `/hr/leaves/<pk>/<action>/` | POST | `hr:leaves/approve` / owner cancel | Verified (self-approval with permission) |
| `/hr/leaves/carryover/` | POST | `hr:leaves/manage_balances` | Verified (manual carry-over, deducts source year) |
| `/hr/attendance/` | GET | `hr:attendance/list` / self | Verified (filters + provisional banner + correction modal) |
| `/hr/attendance/export/` | GET | `hr:attendance/export` | Verified |
| `/hr/attendance/mark-absent/` | POST | `hr:attendance/correct` | Verified |
| `/hr/attendance/punch/<action>/` | POST | `hr:attendance/checkin` | Verified (server-side timestamps) |
| `/hr/attendance/<pk>/correct/` | POST | `hr:attendance/correct` | Verified (audited) |
| `/hr/advances/` | GET | `hr:advances/list` | Verified (filters + reset + pagination) |
| `/hr/advances/create/` | POST | `hr:advances/create` | Verified |
| `/hr/advances/<pk>/disburse/` | POST | `hr:advances/approve` | Verified |
| `/hr/advances/<pk>/repay/` | POST | `hr:advances/approve` | Verified (cash repayment to vault + GL) |
| `/hr/payroll/` | GET | `hr:payroll/view` | Verified |
| `/hr/payroll/generate/` | POST | `hr:payroll/prepare` | Verified (all 17 workbook columns + custody/advance FIFO) |
| `/hr/payroll/<pk>/` | GET | `hr:payroll/view` | Verified (inline Edit Entry modal + payslip links) |
| `/hr/payroll/<pk>/approve/` | POST | `hr:payroll/approve` | Verified (Q3 gross accrual + atomic custody/advance settlement) |
| `/hr/payroll/entry/<entry_id>/update/` | POST | `hr:payroll/prepare` | Verified |
| `/hr/payroll/entry/<entry_id>/disburse/` | POST | `hr:payroll/pay` | Verified (DataScope enforced) |
| `/hr/payroll/entry/<entry_id>/payslip/` | GET | `hr:payroll/view` / self | Verified (peer rep blocked 403) |
| `/hr/payroll/disbursement/<disb_id>/reverse/` | POST | `hr:payroll/reverse` | Verified (restores vault + `paid_amount` + GL) |
| `/hr/payroll/<pk>/reverse/` | POST | `hr:payroll/reverse` | Verified |
| `/hr/payroll/<pk>/export/` | GET | `hr:payroll/export` | Verified (all 18 Excel columns) |
