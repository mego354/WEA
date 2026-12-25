# Arabic Landing Page Product Brief (Phase 4 Stitch AI Input)

> **Companion to:** [`PRODUCTIZATION_AUDIT_REPORT.md`](PRODUCTIZATION_AUDIT_REPORT.md) (§24, §25, §26)
> **Target Audience:** Egyptian SMEs and mid-market companies (10 to 300+ employees) looking for a **one-time purchase, self-owned Arabic ERP/CRM system** — NOT a recurring per-user SaaS subscription.
> **Strictly Verified Truthfulness Rule:** Every capability listed below is verified against the actual codebase (noting clearly where a P1 productization milestone is required prior to commercial launch). **Zero unsupported claims** are included (see §1.4 Do-Not-Claim List).

---

## 1. Product Positioning & Market Strategy (Egyptian Market)

### 1.1 Core Value Proposition
- **Arabic Positioning Statement:**
  > **«نظام ERP و CRM عربي متكامل تمتلكه شركتك بالكامل — دفعة واحدة بدون اشتراكات شهرية متكررة، بقاعدة بيانات مستقلة 100%، ووحدات مرنة تُفصَّل على مقاس نشاطك.»**
- **Key Differentiators vs. Ordinary Egyptian Management Systems:**
  1. **True One-Time Ownership (لا اشتراكات شهرية ولا تسعير لكل مستخدم):** Companies in Egypt are fatigued by USD-pegged monthly per-seat SaaS subscriptions (Odoo Enterprise, Zoho, Salesforce). Independent installation with isolated DB + optional full source code is a massive commercial edge.
  2. **Field-Force GPS & Territory Governance Built In (ميزة تنافسية نادرة):** Most local accounting/inventory programs lack GPS visit tracking, anti-spoofing checks, visit planning, dynamic Q&A templates, and Governorate->Area/Brick 4-tier DataScope isolation (`OWN` / `BRICK` / `AREA` / `ALL`).
  3. **Rep Custody Vaults & Warehouses (عهدة المناديب — مخزن وخزنة لكل مندوب):** Mirrors how Egyptian distribution companies actually operate — field reps carry van stock, collect cash into personal custody vaults, and settle balances directly inside monthly payroll!
  4. **Mobile-First Arabic RTL Experience + Native Push Ready:** Built ground-up in Arabic RTL with responsive mobile screens, camera document capture, and Capacitor Android/iOS FCM push notification readiness.
  5. **Unified 8-Source Financial Dashboard + HR Payroll Connected to Real Operations:** Sales incentives pull automatically from actual invoiced sales minus returns; attendance penalties, advances, and rep custody offsets flow straight into monthly payroll and vaults.

### 1.2 Strongest Target Industries (Ranked by Current Readiness)
1. **Pharmaceutical & Medical Supplies Distributors (شركات توزيع الأدوية والمستلزمات الطبية)** — Highest native fit (medical detailing, specialties, clinics/pharmacies/hospitals, territories/bricks, rep vans/custody). *(Note: Batch/Expiry FEFO on sales must be completed in P1-08 before promising full pharma lot compliance.)*
2. **Wholesale & FMCG Distribution Companies (شركات التجارة بالجملة وتوزيع السلع الاستهلاكية)** — Strongest immediate B2B fit (multi-warehouse, rep vans, credit sales, collections, overdue tracking, visit planning, sales targets).
3. **General Trading & Commercial Distribution (الشركات التجارية والتوزيع — مستحضرات تجميل، قطع غيار، أجهزة ومعدات، مواد بناء بالجملة)** — Full Order-to-Cash, Procure-to-Pay, multi-warehouse transfers, treasury vaults, expenses, and HR.
4. **Field-Sales & B2B Service Companies (شركات الخدمات الميدانية والمبيعات المباشرة للشركات)** — CRM + Visit Planning + Agreements + Invoicing + Collections + HR Attendance & Payroll (without needing Inventory/Purchases).

### 1.3 Core Business Problems Solved
- **ضبط المديونيات المتأخرة:** حساب تلقائي فوري لمديونية كل عميل ومورد، والمتأخرات والمستحق هذا الشهر، ومنع تجاوز تحصيل الفاتورة لقيمتها المتبقية.
- **رقابة المناديب في الميدان:** التأكد من تنفيذ الزيارات فعلياً في موقع العميل (GPS) مع رصد المحاولات المشبوهة، ومعرفة العملاء غير المُزارين هذا الشهر بضغطة زر.
- **منع تلاعب وتضارب العهد والمخازن:** فصل تام للبيانات حسب المحافظة والمنطقة (DataScope)، وسجل تدقيق كامل (Audit Log) لكل تعديل أو عكس قيد مالي، بدون حذف فيزيائي للتحصيلات أو المدفوعات.
- **توحيد الرواتب والعمولات والخصومات:** ربط الحضور بالـ GPS والاجتماعات والإجازات والسلف والجزاءات وأهداف المبيعات تلقائياً بكشف المرتبات الشهري.
- **رؤية مالية واضحة لصاحب الشركة:** لوحة مالية تفاعلية تجمع التحصيلات ومدفوعات الموردين والمصروفات والمرتبات والسلف والمديونيات في شاشة واحدة مع تصدير PDF و Excel بضغطة زر.

### 1.4 STRICT DO-NOT-CLAIM LIST (Unsupported Features — NEVER Put on Landing Page!)
The Stitch AI agent MUST NOT claim or imply any of the following as existing features:
- ❌ التصنيع وخطوط الإنتاج (Manufacturing / BOM / Work Orders) — **does not exist**.
- ❌ نقاط البيع والكاشير السريع للسوبر ماركت (POS / Thermal Receipt / Barcode Scanner Cashier) — **does not exist**.
- ❌ الربط المباشر مع الفاتورة الإلكترونية المصرية (ETA E-Invoicing / E-Receipt) — **not implemented**.
- ❌ تعدد العملات وفروق العملة (Multi-Currency / FX) — **single currency only**.
- ❌ واجهة إنجليزية كاملة (Full English UI / Bilingual Switcher) — **Arabic RTL only today**.
- ❌ حساب ضريبة كسب العمل والتأمينات الاجتماعية تلقائياً حسب الشرائح — **manual deduction column only today**.
- ❌ دورة أوراق القبض والشيكات تحت التحصيل / الشيكات المرتدة (PDC / Cheque Clearing) — **cheques post immediately**.
- ❌ تطبيق متجر إلكتروني للعملاء (E-Commerce Storefront / Customer Self-Service Portal) — **internal ERP/CRM only**.
- ❌ *(Until P1-03 is completed)* Do not showcase standalone Balance Sheet / Trial Balance UI screenshots — highlight the **Unified Financial Dashboard, Operating Expenses, Customer/Vendor Ledgers & Statements** (or wait until P1-03 restores GL Statements UI).
- ❌ *(Until P1-08 is completed)* Do not claim **FEFO automatic expiry blocking on sales invoices** — describe batch/expiry tracking conservatively until wired to sales lines.

---

## 2. Recommended Landing Page Architecture & Section Flow (Arabic RTL)

Design direction: **Clean, modern, minimal Arabic SaaS-grade aesthetic** (high trust, generous whitespace, crisp Arabic typography `Cairo` / `IBM Plex Sans Arabic`, interactive cards, subtle teal/slate enterprise palette — **zero cluttered walls of text**).

| # | Section | Arabic Title Suggestion | Core Content & Goal |
|---|---|---|---|
| 1 | **Sticky Header / Navbar** | `[شعار المنتج]` • المميزات • القطاعات • صمّم باقتك • الباقات • خيارات التملك • الأسئلة الشائعة • `[اطلب عرض سعر]` | Clean navigation + primary WhatsApp/Quote CTA. |
| 2 | **Hero Section** | **نظام ERP و CRM متكامل لشركتك — تملّك دائم بدون اشتراكات شهرية** | Crisp value prop, 3 trust pills (`تثبيت مستقل بالكامل` • `قاعدة بيانات خاصة بك` • `دفع مرة واحدة` • `متاح بالكود المصدري أو بدونه`), Dual CTA (`صمّم باقتك الآن` + `شاهد العرض التوضيحي`), Hero interactive dashboard mockup (from Phase 3 demo screenshots). |
| 3 | **Problem -> Solution Strip** | **تخلص من فوضى الإكسيل والأنظمة المتفرقة** | 4 crisp visual before/after cards (المديونيات، المخازن والعهد، متابعة المناديب بالـ GPS، المرتبات والمصروفات). |
| 4 | **Core Modules Overview** | **كل أقسام شركتك في منصة واحدة مترابطة** | Interactive tabbed showcase of the 8 sellable product sections (CRM، المبيعات والتحصيل، المشتريات والموردين، المخازن والتحويلات، الخزائن والعهد، المصروفات واللوحة المالية، الموارد البشرية والمرتبات، الزيارات الميدانية والـ GPS، الأداء والتقارير). |
| 5 | **Industries Served** | **مصمم خصيصاً لشركات التوزيع والتجارة والفرق الميدانية** | 4 verified industry cards (توزيع الأدوية والمستلزمات الطبية، تجارة الجملة وتوزيع FMCG، الشركات التجارية ومتعددة المخازن، شركات المبيعات الميدانية والخدمات B2B) showing which modules fit each. |
| 6 | **Interactive Company & Module Selector** *(Star Feature!)* | **اكتشف الباقة المناسبة لشركتك في 30 ثانية** | 5-step lightweight interactive configurator (detailed in §3 below) that outputs a tailored package, included modules, recommended add-ons, and a pre-filled Quote/WhatsApp summary! |
| 7 | **Live Screenshots & Video Walkthroughs** | **شاهد النظام من الداخل** | Clean tabbed screenshot gallery (Desktop + Mobile frame toggle) + 4 short embedded demo videos from Phase 3. |
| 8 | **Ready-Made Commercial Packages** | **اختر الباقة الجاهزة أو خصّص وحداتك** | 4 clear package cards (باقة CRM والزيارات الميدانية، باقة التجارة والمبيعات والمخازن، باقة التوزيع المتكاملة، باقة ERP + HR الكاملة) with clear "تُشترى مرة واحدة" badge. |
| 9 | **Source Code Ownership Comparison** | **تملك البرنامج بالطريقة التي تناسب شركتك** | Clear side-by-side comparison card: **الخيار الأول: نسخة جاهزة للتشغيل (بدون كود مصدري)** vs **الخيار الثاني: التملك الكامل مع الكود المصدري (Full Source Code)**. |
| 10 | **Optional Turnkey Services** | **خدمات اختيارية لإطلاق سريع وبدون مجهود** | Clearly separated from one-time license: الاستضافة السحابية (سنوي اختياري)، حجز الدومين (سنوي اختياري)، التثبيت والتهيئة، نقل بيانات الإكسيل، تدريب الفريق، الدعم الفني والتحديثات. |
| 11 | **Installation & Onboarding Timeline** | **من التعاقد إلى التشغيل الفعلي في 4 خطوات** | Visual 4-step timeline: (1) تحديد الوحدات والهوية -> (2) التثبيت على السيرفر والدومين -> (3) استيراد بيانات العملاء والمنتجات والأرصدة -> (4) تدريب الفريق والانطلاق. |
| 12 | **Security, Governance & Mobile Trust Bar** | **أمان مؤسسي وصلاحيات دقيقة لكل موظف** | Highlight verified specs: 269 صلاحية دقيقة، عزل بيانات بالمحافظة والمنطقة (DataScope)، سجل تدقيق غير قابل للتلاعب، تخزين سحابي آمن للمرفقات، نسخ احتياطي آلي، إشعارات فورية. |
| 13 | **FAQ Accordion** | **الأسئلة الشائعة** | 8 sharp buyer-objection answers (one-time vs SaaS, hosting/domain costs, source code ownership, adding modules later, Arabic/mobile support, Excel data import, backups, training). |
| 14 | **Conversion / Quote Request Form + Footer** | **اطلب عرض سعر مخصص أو احجز جلسة عرض مباشر** | Form pre-populated automatically from the Interactive Selector (Company Name, Industry, Selected Package/Modules, Source Code Choice, Hosting/Domain Choice, Phone/WhatsApp) + Direct WhatsApp CTA. |

---

## 3. Interactive Company & Module Selector Logic (Exact Rules for Stitch AI)

Keep the interactive selector **fast (5 short questions — 30 seconds max)** so visitors complete it instead of bouncing. Every question maps directly to real available modules!

### Questions to Include (and Questions Intentionally Skipped)
- **Skipped intentionally:** Manufacturing (unsupported), POS/Cashier (unsupported), Multi-Currency (unsupported), Exact employee headcount tiers for per-seat billing (since this is NOT per-seat SaaS — we only ask company size for server sizing & onboarding estimate!).

| Step | Question (Arabic) | Options | Logic / Effect on Recommendation |
|---|---|---|---|
| **Q1** | **ما نوع نشاط شركتك؟** | 1. توزيع أدوية / مستلزمات طبية<br>2. تجارة جملة وتوزيع (FMCG / أغذية / مستحضرات)<br>3. تجارة عامة ومخازن متعددة (قطع غيار / إلكترونيات / مواد بناء)<br>4. خدمات ومبيعات ميدانية للشركات (B2B)<br>5. نشاط آخر (مخصص) | Pre-selects the ideal starter module bundle & industry preset (`pharma_distribution` vs `general_wholesale` vs `b2b_field_services`). |
| **Q2** | **ما الوحدات التي تحتاجها شركتك؟** *(Multi-select cards with smart defaults from Q1)* | • إدارة العملاء (CRM) *(مشمول أساسياً)*<br>• الزيارات الميدانية والمناديب بالـ GPS<br>• المبيعات والتحصيلات وحسابات العملاء<br>• المشتريات وحسابات الموردين<br>• المخازن والتحويلات المخزنية<br>• الخزائن والمصروفات واللوحة المالية<br>• الموارد البشرية والحضور والمرتبات<br>• التقارير وتحليل الأداء | **Auto-enforces real dependencies silently with friendly tooltips:**<br>- Selecting **Sales** or **Purchases** auto-includes **Catalog + Inventory + Treasury**.<br>- Selecting **HR Payroll** auto-includes **Treasury** (for vault disbursements).<br>- Selecting **Field Visits** auto-includes **CRM Contacts + Performance Reports**. |
| **Q3** | **ما حجم فريق العمل والفروع؟** | • صغير (حتى 15 مستخدم / فرع واحد)<br>• متوسط (16–50 مستخدم / 2–5 فروع)<br>• كبير (أكثر من 50 مستخدم / فروع ومحافظات متعددة) | Does **NOT** restrict seats — recommends appropriate **hosting/server tier** and **onboarding/training hours**. |
| **Q4** | **كيف تفضل تملك النظام؟** | • **النسخة التشغيلية (بدون كود مصدري)** — استثمار أقل، تثبيت وتشغيل كامل لشركتك<br>• **التملك الكامل مع الكود المصدري** — حرية كاملة للتطوير الداخلي مستقبلاً | Switches the commercial tier multiplier & deliverable list. |
| **Q5** | **هل تحتاج خدمات التجهيز والاستضافة؟** *(Checkboxes)* | • استضافة سحابية + دومين خاص *(تكلفة سنوية اختيارية)*<br>• نقل واستيراد بياناتك من ملفات الإكسيل<br>• تدريب الفريق + دعم فني سنوي | Appends transparent optional service lines (clearly separating **شراء مرة واحدة** vs **خدمات سنوية اختيارية**). |

### Selector Output Card (What Visitor Sees Immediately)
1. **Recommended Package Name** (e.g., *«باقة التوزيع المتكاملة + الموارد البشرية»*).
2. **Visual Checklist of Included Modules** + **2-line explanation of why each fits their business**.
3. **Deployment & Ownership Summary:** Independent installation + isolated DB + chosen Source Code option + chosen Optional Services.
4. **Transparent Commercial Structure Badge:** *"شراء لمرة واحدة بدون اشتراك شهري"* (with optional dynamic estimate once the seller fills in pricing variables in §4).
5. **Two Instant Action Buttons:**
   - Primary: **«اطلب عرض سعر بهذه المواصفات»** (scrolls to quote form pre-filled with the JSON summary!)
   - Secondary: **«أرسل المواصفات عبر واتساب»** (generates clean formatted Arabic WhatsApp message).

---

## 4. Commercial Pricing & Configuration Calculator Architecture (No Invented Prices)

The system is sold via a **One-Time Software License** + **Clearly Separated Optional Services**. To build a future interactive pricing calculator without hardcoding arbitrary numbers today, structure pricing around **5 configurable variables** maintained by the business owner:

$$\text{One-Time Total} = \text{BaseCore} + \sum(\text{SelectedModules}) \times (1 - \text{BundleDiscount}) \times \text{SourceCodeMultiplier} + \text{OneTimeServices}$$

$$\text{Optional Annual Services (Separate)} = \text{HostingTier} + \text{DomainRenewal} + \text{OptionalAnnualSupport}$$

### Pricing Calculator Inputs Required From the Business Owner (Decision Table)
| Variable | Description | Recommended Structure |
|---|---|---|
| `P_CORE` | Core Platform (Auth, Users, 269 RBAC/DataScope, Audit, Branding, Notifications, CRM Contacts) | Fixed base one-time fee |
| `P_MOD[k]` | Per-module add-on price (`Activities/GPS`, `Sales+Catalog`, `Purchases`, `Inventory`, `Treasury+Finance`, `HR+Payroll`, `Reports`) | Individual module price; 15%–25% bundle discount on 4 ready-made packages |
| `M_SOURCE` | Source Code Multiplier (`1.0x` Deployed-Only vs `1.8x–2.5x` Full Source Code) | Higher multiplier reflects IP transfer & unrestricted internal modification rights |
| `S_SETUP` | One-time services: Installation & Branding Setup, Excel Data Migration (per entity count), On-site/Online Team Training | Fixed tier per company size (Small / Medium / Large) |
| `R_ANNUAL` | Optional recurring third-party/managed costs: Managed Cloud Hosting + Backups, `.com`/`.eg` Domain Renewal, Annual SLA Support & Core Upgrades | Clearly labeled **"اختياري — يُدفع للجهة المستضيفة أو كباقة صيانة سنوية منفصلة"** so buyers never confuse it with SaaS! |

### Commercial Purchase Options Summary Table (For Landing Page Display)

| Dimension | النسخة التشغيلية (بدون كود مصدري) | التملك الكامل (مع الكود المصدري) |
|---|---|---|
| **نوع الشراء** | دفعة واحدة (One-Time License) | دفعة واحدة (One-Time License + Source Code) |
| **استقلالية التثبيت وقاعدة البيانات** | تثبيت مستقل وقاعدة بيانات خاصة 100% | تثبيت مستقل وقاعدة بيانات خاصة 100% |
| **ملكية البيانات** | ملكية كاملة للشركة مع نسخ احتياطي متاح | ملكية كاملة للشركة |
| **الحصول على الكود المصدري** | غير مشمول (نسخة تشغيلية مُهيَّأة) | مشمول بالكامل مع التوثيق الفني |
| **التخصيص المستقبلي** | يتم عبر فريقنا حسب الطلب | متاح لفريقك التقني أو عبر فريقنا |
| **الأنسب لـ** | الشركات التي تريد نظاماً جاهزاً ومستقراً بأفضل تكلفة | الشركات التي تملك فريق IT أو تخطط لتكاملات برمجية خاصة |
