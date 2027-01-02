/**
 * Phase 4 v2 Interactive Landing Page Controller
 * Wires Real Demo PNG Screenshots, 4 Real MP4 Walkthrough Videos, Hotspot Pins,
 * Lightbox, 3-Year SaaS Savings Calculator, Animated Stat Counters, Live EGP Pricing,
 * and the 5-Step Interactive Selector.
 */

import { LANDING_CONFIG } from './config.js';
import {
  COMMERCIAL_PACKAGES,
  INDUSTRY_OPTIONS,
  MODULE_CATALOG,
  OPTIONAL_SERVICE_OPTIONS,
  OWNERSHIP_OPTIONS,
  TEAM_SIZE_OPTIONS,
  buildQuoteSummaryText,
  buildWhatsAppUrl,
  calculateSaasSavings,
  evaluateSelection,
  formatEgp,
  getPackagePrice,
  getSortedModuleKeysForIndustry,
} from './selector.js';

const LIVE_TOUR_MODULES = [
  {
    key: 'dashboard',
    categoryTag: 'ERP • لوحة القيادة',
    label: 'لوحة القيادة',
    title: 'لوحة القيادة التنفيذية وتحليل المناطق',
    route: '/home/',
    desktopImg: 'assets/screenshots/01-home-dashboard.png',
    mobileImg: 'assets/screenshots/01-home-dashboard-mobile.png',
    summary:
      'رؤية فورية لصافي المبيعات المحققة، التحصيلات، المتأخرات، وأداء المناديب حسب المحافظة والخط الجغرافي — محكومة تلقائياً بصلاحيات DataScope.',
    bullets: [
      'فلترة فورية بالنطاق الزمني والمحافظة والخط الجغرافي (Brick) وعضو الفريق.',
      'فصل واضح بين الطلبات المسلّمة والمفوترة وبين الطلبات تحت التشغيل.',
      'رسوم بيانية تفاعلية ECharts مدمجة محلياً بدون أي اعتماد خارجي.',
    ],
    hotspots: [
      { id: 1, x: 76, y: 24, title: 'فلاتر النطاق الجغرافي (DataScope)', text: 'تعرض تلقائياً المحافظات والخطوط الجغرافية المصرّح بها للمستخدم فقط.' },
      { id: 2, x: 52, y: 46, title: 'مؤشرات المبيعات والتحصيل اللحظية', text: 'تجميع فوري لأوامر البيع المسلّمة وصافي المبيعات والمديونيات المتأخرة.' },
      { id: 3, x: 88, y: 58, title: 'قائمة جانبية حسب الوحدات المفعّلة', text: 'تخفي تلقائياً أي وحدة غير مشمولة في باقة شركتك من القائمة والـ URL.' },
    ],
  },
  {
    key: 'crm',
    categoryTag: 'CRM • إدارة العملاء 360°',
    label: 'CRM 360°',
    title: 'ملف العميل 360° والجدول الزمني الموحد',
    route: '/contacts/1/',
    desktopImg: 'assets/screenshots/02-contact-360.png',
    mobileImg: null,
    summary:
      'ملف متكامل لكل عميل أو مورد يضم عناوين GPS المتعددة، تصنيف VIP الذهبي، المديونية اللحظية، والجدول الزمني الموحد لكافة الزيارات والفواتير.',
    bullets: [
      'حماية كاملة للسجلات التاريخية ومنع الحذف العشوائي لأي عميل مرتبط بحركات مالية أو قيود.',
      'عناوين متعددة لكل عميل بإحداثيات GPS مستقلة تُستخدم في التحقق الميداني.',
      'حقول مخصصة UDF ومهام متابعة وتعليقات داخلية لفريق المبيعات.',
    ],
    hotspots: [
      { id: 1, x: 75, y: 22, title: 'تصنيف VIP الذهبي وبيانات الحساب', text: 'تمييز فوري لعملاء VIP وحد الائتمان والرصيد القائم.' },
      { id: 2, x: 42, y: 44, title: 'تبويبات 360° والجدول الزمني الموحد', text: 'تنقّل فوري بين الزيارات، أوامر البيع، التحصيلات، الاتفاقيات، والمهام.' },
      { id: 3, x: 24, y: 26, title: 'إحداثيات GPS محمية لكل عنوان', text: 'يُربط كل عنوان بإحداثياته المستقلة دون استبدال تلقائي من جهاز المندوب.' },
    ],
  },
  {
    key: 'sales_fefo',
    categoryTag: 'ERP • المبيعات والمخازن FEFO',
    label: 'المبيعات والمخازن FEFO',
    title: 'المبيعات وحد الائتمان والتشغيلات وتواريخ الصلاحية FEFO',
    route: '/inventory/?tab=lots',
    desktopImg: 'assets/screenshots/05-inventory-fefo-lots.png',
    mobileImg: null,
    summary:
      'صرف تلقائي للتشغيلات الأقرب انتهاءً للصلاحية (FEFO) مع منع صرف المنتهي، ومتابعة دقيقة لمتوسط التكلفة المرجح WAC والمخازن المتعددة ومخازن المناديب.',
    bullets: [
      'خصم تلقائي من التشغيلة الأقرب صلاحية عند إنشاء أو تعديل أوامر البيع واستعادتها عند المرتجع.',
      'تطبيق حد ائتمان العميل (معطّل / تحذير / منع) ومتابعة المتبقي الحقيقي لكل فاتورة.',
      'تحويلات فورية محكمة بين المخزن الرئيسي والفروع ومخازن المناديب.',
    ],
    hotspots: [
      { id: 1, x: 72, y: 22, title: 'تبويب التشغيلات وتواريخ الصلاحية FEFO', text: 'يعرض كل تشغيلة مع رصيدها وتاريخ صلاحيتها وتنبيهات القريب انتهاؤها.' },
      { id: 2, x: 40, y: 45, title: 'تقييم المخزون بمتوسط التكلفة WAC', text: 'تحديث آلي لتكلفة الصنف مع أذون الاستلام والربط المحاسبي.' },
      { id: 3, x: 20, y: 20, title: 'تصدير فوري PDF و Excel', text: 'تطابق 100% بين ما تراه على الشاشة والملفات المصدّرة بهوية شركتك.' },
    ],
  },
  {
    key: 'finance_gl',
    categoryTag: 'Finance • المحاسبة والأستاذ العام',
    label: 'المحاسبة والقوائم الـ 6',
    title: 'الأستاذ العام والقوائم المالية الست واللوحة المالية الموحدة',
    route: '/finance/statements/',
    desktopImg: 'assets/screenshots/08-gl-statements.png',
    mobileImg: 'assets/screenshots/08-gl-statements-mobile.png',
    summary:
      'محاسبة قيد مزدوج كاملة داخل الويب: 6 قوائم مالية، دليل حسابات، قيود يومية يدوية ومحصّنة (عكس فقط بدون حذف)، وإقفال الفترات والسنة المالية.',
    bullets: [
      '6 تبويبات كاملة: ميزان المراجعة، قائمة الدخل الشهرية، الميزانية العمومية، التدفقات النقدية، كشف حساب أستاذ، ومطابقة الدفاتر المساعدة.',
      'لوحة مالية موحدة تجمع 8 مصادر تدفقات مع اعتماد المصروفات فوق الحد المحدد.',
      'تصدير متطابق لـ PDF و Excel مع بادئة اسم شركتك وعملتها تلقائياً.',
    ],
    hotspots: [
      { id: 1, x: 64, y: 24, title: 'شريط القوائم المالية الست', text: 'انتقال فوري بين ميزان المراجعة والدخل والميزانية والتدفقات والمطابقة وكشف الحساب.' },
      { id: 2, x: 24, y: 38, title: 'توازن لحظي 100% ومطابقة الدفاتر', text: 'يتحقق النظام من توازن المدين والدائن ومطابقة الأستاذ العام مع العملاء والموردين والخزائن.' },
      { id: 3, x: 54, y: 62, title: 'ضغط مباشر لكشف حساب الأستاذ', text: 'انقر على أي حساب للانتقال فوراً لكشف حركته التفصيلي بالرصيد الافتتاحي والختامي.' },
    ],
  },
  {
    key: 'field_gps',
    categoryTag: 'CRM Field • الزيارات الميدانية GPS',
    label: 'الزيارات الميدانية GPS',
    title: 'التخطيط الجماعي للزيارات وأجندة المندوب بالـ GPS',
    route: '/planned-visits/',
    desktopImg: 'assets/screenshots/10-planned-visits.png',
    mobileImg: 'assets/screenshots/09-field-agenda-mobile.png',
    summary:
      'خطط زيارات جماعية بفلتر العملاء غير المُزارين هذا الشهر، وتنفيذ ميداني على الموبايل مع تحقق GPS عند البدء والإنهاء و 3 صلاحيات استثناء مستقلة.',
    bullets: [
      'أجندة واضحة تفصل زيارات اليوم المخططة عن الزيارات الفعلية المنتهية بدون تكرار.',
      'منع فتح أكثر من زيارة نشطة لنفس المندوب في وقت واحد على مستوى قاعدة البيانات.',
      'قوالب استبيان ديناميكية ونتيجة زيارة معتمدة تنعكس فوراً في تقارير التغطية والأداء.',
    ],
    hotspots: [
      { id: 1, x: 72, y: 28, title: 'تخطيط الخطط والاعتماد والتعديل المتحكّم به', text: 'اعتماد ونسخ وتعديل خطط المناديب بسجل تدقيق كامل.' },
      { id: 2, x: 32, y: 46, title: 'تجربة موبايل مخصصة للمندوب', text: 'بدّل العرض إلى «الموبايل» لمشاهدة أجندة المندوب الحقيقية على شاشة 390px.' },
      { id: 3, x: 56, y: 64, title: 'تغطية العملاء غير المُزارين', text: 'يكشف فوراً العملاء الذين لم تتم زيارتهم خلال الفترة لزيادة التغطية.' },
    ],
  },
  {
    key: 'hr_payroll',
    categoryTag: 'HR • الموارد البشرية والمرتبات',
    label: 'الموارد البشرية والمرتبات',
    title: 'الحضور بالـ GPS ومسير الرواتب المرتبط بالعمولات والعهد',
    route: '/hr/attendance/',
    desktopImg: 'assets/screenshots/11-hr-attendance.png',
    mobileImg: 'assets/screenshots/11-hr-attendance-mobile.png',
    summary:
      'إدارة شاملة للموظفين والحضور بالـ GPS داخل نطاق الفرع، الإجازات، السلف، أهداف المبيعات، ومسير الرواتب الشهري المرتبط بالخزينة مباشرة.',
    bullets: [
      'التحقق الجغرافي من الحضور والانصراف داخل نطاق الفرع مع طابور مراجعة الاستثناءات.',
      'سحب تلقائي لعمولات أهداف المبيعات والسلف والجزاءات وتسوية عهد المناديب داخل مسير الرواتب.',
      'صرف فردي أو جماعي للرواتب من الخزينة مع ترحيل محاسبي تلقائي متوازن.',
    ],
    hotspots: [
      { id: 1, x: 74, y: 26, title: 'متابعة الحضور والانصراف بالـ GPS', text: 'حالة الحضور والتأخير والانصراف والالتزام بالنطاق الجغرافي للفرع.' },
      { id: 2, x: 40, y: 50, title: 'طلبات الاستثناء والتصحيح الموثقة', text: 'اعتماد أو رفض استثناءات الميدان والعمل الخارجي بسجل تدقيق كامل.' },
      { id: 3, x: 22, y: 26, title: 'تصدير كشوف الحضور والرواتب', text: 'تصدير فوري لملفات Excel و PDF ومراجعة مسير الرواتب قبل الصرف.' },
    ],
  },
];

const GALLERY_12_SCREENS = [
  { img: 'assets/screenshots/01-home-dashboard.png', title: '1. لوحة القيادة التنفيذية', role: 'المدير العام', desc: 'صافي المبيعات والتحصيل والمديونيات وفلاتر المحافظات والخطوط.' },
  { img: 'assets/screenshots/02-contact-360.png', title: '2. ملف العميل 360°', role: 'مدير المبيعات', desc: 'عميل VIP ذهبي، عناوين GPS المتعددة، والجدول الزمني الموحد.' },
  { img: 'assets/screenshots/03-sales-orders.png', title: '3. أوامر البيع والفواتير', role: 'المبيعات', desc: 'المتبقي لكل فاتورة، حالة الاعتماد، وحد ائتمان العميل.' },
  { img: 'assets/screenshots/04-customer-accounts.png', title: '4. حسابات العملاء والمديونيات', role: 'الحسابات', desc: 'المديونية الكلية والمتأخرة والمستحق هذا الشهر وسجل التحصيل.' },
  { img: 'assets/screenshots/05-inventory-fefo-lots.png', title: '5. المخازن والتشغيلات FEFO', role: 'أمين المخزن', desc: 'متابعة التشغيلات وتواريخ الصلاحية ومتوسط التكلفة WAC.' },
  { img: 'assets/screenshots/06-treasury-vaults.png', title: '6. الخزائن وعهد المناديب', role: 'المحاسب المالي', desc: 'الخزنة النقدية والبنوك والمحافظ الإلكترونية وعهد التحصيل.' },
  { img: 'assets/screenshots/07-financial-dashboard.png', title: '7. اللوحة المالية الموحدة', role: 'الإدارة المالية', desc: '8 مصادر مالية وتدفقات نقدية ورسوم ECharts التفاعلية.' },
  { img: 'assets/screenshots/08-gl-statements.png', title: '8. القوائم المالية الست GL', role: 'رئيس الحسابات', desc: 'ميزان المراجعة المتوازن 100% وقائمة الدخل والميزانية والتدفقات.' },
  { img: 'assets/screenshots/09-field-agenda-mobile.png', title: '9. أجندة المندوب (موبايل)', role: 'المندوب الميداني', desc: 'تجربة موبايل 390px لإدارة زيارات اليوم والزيارات الفعلية بالـ GPS.' },
  { img: 'assets/screenshots/10-planned-visits.png', title: '10. التخطيط الجماعي للزيارات', role: 'مدير المنطقة', desc: 'خطط الزيارات الشهرية وفلتر العملاء غير المُزارين.' },
  { img: 'assets/screenshots/11-hr-attendance.png', title: '11. الحضور والانصراف بالـ GPS', role: 'الموارد البشرية', desc: 'سجلات الحضور والالتزام الجغرافي ومراجعة الاستثناءات.' },
  { img: 'assets/screenshots/12-hr-payroll.png', title: '12. مسير الرواتب والمستحقات', role: 'الموارد البشرية والمالية', desc: 'ربط البدلات والسلف والعمولات وعهد المناديب بالصرف من الخزينة.' },
];

const DEMO_VIDEOS = [
  {
    id: '01',
    title: 'جولة شاملة في النظام والصلاحيات',
    duration: '22 ثانية • HD',
    desc: 'تسجيل الدخول، لوحة القيادة التنفيذية، صندوق الإشعارات، وشاشة الأدوار و 276 صلاحية.',
    poster: 'assets/screenshots/01-home-dashboard.png',
    src: 'assets/videos/01-platform-overview.mp4',
  },
  {
    id: '02',
    title: 'دورة المبيعات والمخازن FEFO والتحصيل',
    duration: '21 ثانية • HD',
    desc: 'أوامر البيع، تفاصيل الفاتورة، تبويب التشغيلات FEFO، وحسابات العملاء والتحصيلات.',
    poster: 'assets/screenshots/03-sales-orders.png',
    src: 'assets/videos/02-sales-inventory-collections.mp4',
  },
  {
    id: '03',
    title: 'تطبيق المندوب الميداني بالـ GPS (موبايل)',
    duration: '21 ثانية • موبايل 390px',
    desc: 'تصوير حقيقي من شاشة الموبايل: خطط الزيارات، الأجندة اليومية، وتفاصيل الزيارة الميدانية.',
    poster: 'assets/screenshots/09-field-agenda-mobile.png',
    src: 'assets/videos/03-field-gps-mobile.mp4',
  },
  {
    id: '04',
    title: 'المرتبات واللوحة المالية والقوائم الـ 6',
    duration: '26 ثانية • HD',
    desc: 'الحضور بالـ GPS، مسير الرواتب، اللوحة المالية الموحدة بـ 8 مصادر، والقوائم المالية الست.',
    poster: 'assets/screenshots/07-financial-dashboard.png',
    src: 'assets/videos/04-hr-payroll-finance.mp4',
  },
];

const state = {
  industry: INDUSTRY_OPTIONS[0].key,
  modules: [...INDUSTRY_OPTIONS[0].defaultModules],
  teamSize: 'medium',
  ownership: 'deployed_only',
  services: ['excel_migration', 'training'],
  packagesOwnershipView: 'deployed_only',
  activeTourKey: LIVE_TOUR_MODULES[0].key,
  activeTourViewport: 'desktop',
  activeHotspotId: 1,
  saasUsers: LANDING_CONFIG.saasComparison.defaultUsers || 15,
  saasOwnership: 'deployed_only',
};

function applyBrandConfig() {
  const root = document.documentElement;
  if (LANDING_CONFIG.primaryColor) root.style.setProperty('--brand-primary', LANDING_CONFIG.primaryColor);
  if (LANDING_CONFIG.primaryHoverColor) root.style.setProperty('--brand-hover', LANDING_CONFIG.primaryHoverColor);

  const shortName = LANDING_CONFIG.brandShortName || LANDING_CONFIG.brandName;
  const companyName = LANDING_CONFIG.companyName || 'Accurra';
  document.title = `${shortName} (${companyName}) | ${LANDING_CONFIG.tagline}`;
  document.querySelectorAll('[data-brand-short]').forEach((el) => {
    el.textContent = shortName;
  });
  document.querySelectorAll('[data-company-name]').forEach((el) => {
    el.textContent = companyName;
  });
  document.querySelectorAll('[data-copyright-year]').forEach((el) => {
    el.textContent = LANDING_CONFIG.copyrightYear;
  });
  document.querySelectorAll('[data-contact-email]').forEach((el) => {
    el.textContent = LANDING_CONFIG.contactEmail;
    if (el.tagName === 'A') el.href = `mailto:${LANDING_CONFIG.contactEmail}`;
  });
  if (LANDING_CONFIG.phoneDisplay) {
    document.querySelectorAll('[data-contact-phone]').forEach((el) => {
      el.textContent = LANDING_CONFIG.phoneDisplay;
    });
  }
  if (LANDING_CONFIG.phoneNumber) {
    document.querySelectorAll('[data-contact-phone-link]').forEach((el) => {
      el.href = `tel:${LANDING_CONFIG.phoneNumber}`;
    });
  }
  if (LANDING_CONFIG.whatsappDisplay) {
    document.querySelectorAll('[data-contact-whatsapp]').forEach((el) => {
      el.textContent = LANDING_CONFIG.whatsappDisplay;
    });
  }
  if (LANDING_CONFIG.whatsappNumber) {
    document.querySelectorAll('[data-contact-whatsapp-link]').forEach((el) => {
      el.href = `https://wa.me/${String(LANDING_CONFIG.whatsappNumber).replace(/[^0-9]/g, '')}`;
    });
  }
}

function renderSolutionsModules() {
  const grid = document.getElementById('solutions-modules-grid');
  if (!grid) return;

  grid.innerHTML = LIVE_TOUR_MODULES.map(
    (m) => `
    <article class="card solution-card">
      <div class="solution-card__thumb" data-jump-tour="${m.key}" role="button" tabindex="0" aria-label="معاينة شاشة ${m.label}">
        <img src="${assetUrl(m.desktopImg)}" alt="${m.title}" decoding="async" />
        <span class="solution-card__tag">${m.categoryTag}</span>
      </div>
      <div class="solution-card__body">
        <h3>${m.label}</h3>
        <p class="card-desc">${m.summary}</p>
        <button type="button" class="btn btn--soft btn--sm solution-card__cta" data-jump-tour="${m.key}">
          معاينة الشاشة في الجولة ←
        </button>
      </div>
    </article>`
  ).join('');
}

function assetUrl(relPath) {
  if (!relPath) return relPath;
  const prefix = (typeof window !== 'undefined' && window.DEMO_ASSET_PREFIX) ? window.DEMO_ASSET_PREFIX : '';
  return `${prefix}${relPath}`;
}

function renderLiveTour() {
  const tabsEl = document.getElementById('tour-tabs');
  const stageEl = document.getElementById('tour-stage');
  if (!tabsEl || !stageEl) return;

  tabsEl.innerHTML = LIVE_TOUR_MODULES.map(
    (m) => `<button type="button" class="tour-tab ${m.key === state.activeTourKey ? 'is-active' : ''}" data-tour-key="${m.key}" role="tab" aria-selected="${m.key === state.activeTourKey}">${m.label}</button>`
  ).join('');

  const mod = LIVE_TOUR_MODULES.find((m) => m.key === state.activeTourKey) || LIVE_TOUR_MODULES[0];
  const hasMobile = Boolean(mod.mobileImg);
  const useMobile = state.activeTourViewport === 'mobile' && hasMobile;
  const imgSrc = assetUrl(useMobile ? mod.mobileImg : mod.desktopImg);
  const activePin = mod.hotspots.find((h) => h.id === state.activeHotspotId) || mod.hotspots[0];

  const pinsHtml = useMobile
    ? ''
    : mod.hotspots
        .map(
          (h) => `<button type="button" class="hotspot-pin ${h.id === activePin.id ? 'is-active' : ''}" style="left:${h.x}%;top:${h.y}%;" data-hotspot-id="${h.id}" aria-label="${h.title}">${h.id}</button>`
        )
        .join('');

  stageEl.innerHTML = `
    <div style="min-width:0;">
      <div class="tour-browser">
        <div class="browser-chrome">
          <div class="browser-dots">
            <span style="background:#cbd5e1;"></span>
            <span style="background:#cbd5e1;"></span>
            <span style="background:#cbd5e1;"></span>
          </div>
          <span class="browser-chrome__url" dir="ltr">demo.company.local${mod.route}</span>
          <div class="viewport-switch">
            <button type="button" class="${!useMobile ? 'is-active' : ''}" data-tour-vp="desktop">كمبيوتر</button>
            ${hasMobile ? `<button type="button" class="${useMobile ? 'is-active' : ''}" data-tour-vp="mobile">موبايل</button>` : ''}
          </div>
        </div>
        <div class="tour-viewport-wrap ${useMobile ? 'is-mobile' : ''}">
          <img src="${imgSrc}" alt="${mod.title}" data-lightbox-src="${imgSrc}" data-lightbox-title="${mod.title}" />
          ${pinsHtml}
        </div>
      </div>
      <div class="hotspot-callout" role="status" aria-live="polite">
        <strong style="color:var(--brand-hover);">نقطة مميزة #${activePin.id} — ${activePin.title}:</strong> ${activePin.text}
        <span style="display:inline-block;margin-inline-start:8px;font-size:0.78rem;color:var(--slate-500);">(اضغط على الصورة للتكبير)</span>
      </div>
    </div>
    <div style="min-width:0;">
      <span class="eyebrow">لقطة حقيقية من النسخة التجريبية</span>
      <h3 style="font-size:1.35rem;margin-bottom:10px;">${mod.title}</h3>
      <p style="font-size:0.93rem;color:var(--slate-600);">${mod.summary}</p>
      <ul class="check-list">
        ${mod.bullets.map((b) => `<li><span class="check-dot">✓</span><span>${b}</span></li>`).join('')}
      </ul>
      <div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:20px;">
        <button type="button" class="btn btn--soft btn--sm" data-lightbox-src="${imgSrc}" data-lightbox-title="${mod.title}">تكبير الشاشة بالحجم الكامل</button>
        <a href="#selector" class="btn btn--primary btn--sm">أضف هذه الوحدة لباقتك</a>
      </div>
    </div>
  `;
}

function renderGalleryAndVideos() {
  const thumbGrid = document.getElementById('gallery-12-grid');
  if (thumbGrid) {
    thumbGrid.innerHTML = GALLERY_12_SCREENS.map(
      (s) => `
      <button type="button" class="shot-thumb" data-lightbox-src="${assetUrl(s.img)}" data-lightbox-title="${s.title} — ${s.desc}">
        <img src="${assetUrl(s.img)}" alt="${s.title}" decoding="async" />
        <div class="shot-thumb__meta">
          <div class="shot-thumb__role">${s.role}</div>
          <div class="shot-thumb__title">${s.title}</div>
        </div>
      </button>`
    ).join('');
  }

  const videoGrid = document.getElementById('demo-videos-grid');
  if (videoGrid) {
    videoGrid.innerHTML = DEMO_VIDEOS.map(
      (v) => `
      <article class="video-card">
        <div class="video-card__poster" data-video-src="${assetUrl(v.src)}" data-video-title="${v.title}" data-video-poster="${assetUrl(v.poster)}">
          <img src="${assetUrl(v.poster)}" alt="${v.title}" decoding="async" />
          <button type="button" class="video-play-btn" aria-label="تشغيل فيديو ${v.title}">▶</button>
        </div>
        <div class="video-card__body">
          <span style="font-size:0.75rem;color:var(--brand-hover);font-weight:700;">${v.duration}</span>
          <h4>${v.title}</h4>
          <p>${v.desc}</p>
          <button type="button" class="btn btn--soft btn--sm" style="margin-top:auto;" data-video-src="${assetUrl(v.src)}" data-video-title="${v.title}" data-video-poster="${assetUrl(v.poster)}">
            شاهد الجولة العملية الآن
          </button>
        </div>
      </article>`
    ).join('');
  }
}

function renderSaasSavings() {
  const res = calculateSaasSavings(
    state.saasUsers,
    LANDING_CONFIG.saasComparison.referencePackageKey || 'complete_distribution',
    state.saasOwnership,
    LANDING_CONFIG
  );

  const usersOut = document.getElementById('saas-users-display');
  const saasCostOut = document.getElementById('saas-3yr-cost');
  const ownCostOut = document.getElementById('own-1time-cost');
  const saasBar = document.getElementById('saas-bar-fill');
  const ownBar = document.getElementById('own-bar-fill');
  const saveAmount = document.getElementById('saas-savings-amount');
  const savePct = document.getElementById('saas-savings-pct');

  if (usersOut) usersOut.textContent = `${res.users} مستخدم`;
  if (saasCostOut) {
    saasCostOut.textContent = `${formatEgp(res.saasTotalEgp, res.currency)} (${res.monthlyPerUserEgp} ج.م/مستخدم/شهرياً)`;
  }
  if (ownCostOut) {
    ownCostOut.textContent = `${formatEgp(res.oneTimeCost, res.currency)} (مرة واحدة للأبد)`;
  }
  if (saasBar) saasBar.style.width = '100%';
  if (ownBar) {
    const pctWidth = Math.max(10, Math.min(100, Math.round((res.oneTimeCost / Math.max(1, res.saasTotalEgp)) * 100)));
    ownBar.style.width = `${pctWidth}%`;
  }
  if (saveAmount) saveAmount.textContent = formatEgp(res.savingsEgp, res.currency);
  if (savePct) {
    savePct.textContent =
      res.savingsEgp > 0
        ? `توفير ${res.savingsPct}% خلال ${res.years} سنوات`
        : 'التملك أوفر على المدى الطويل بدون اشتراكات';
  }

  document.querySelectorAll('[data-saas-ownership]').forEach((b) => {
    b.classList.toggle('is-active', b.dataset.saasOwnership === state.saasOwnership);
  });
}

function renderPackages() {
  const container = document.getElementById('packages-grid');
  if (!container) return;
  const order = [
    'crm_field_force',
    'hr_finance',
    'commercial_trading',
    'complete_distribution',
    'complete_erp',
  ];
  const own = state.packagesOwnershipView;
  const cur = LANDING_CONFIG.currencySymbol || 'ج.م';

  container.innerHTML = order
    .map((key) => {
      const pkg = COMMERCIAL_PACKAGES[key];
      const price = getPackagePrice(key, own, LANDING_CONFIG);
      const priceStr = price !== null ? formatEgp(price, cur) : 'اطلب عرض سعر';
      const modItems = pkg.modules
        .filter((m) => m !== 'core')
        .map((m) => `<li>${MODULE_CATALOG[m].shortLabel}</li>`)
        .join('');
      return `
      <article class="pkg-card ${pkg.highlighted ? 'pkg-card--featured' : ''}">
        <div>
          <span class="pkg-card__badge">${pkg.badge}</span>
          <h3 style="font-size:1.02rem;margin-bottom:4px;">${pkg.name}</h3>
          <p style="font-size:0.8rem;color:var(--slate-500);">${pkg.subtitle}</p>
          <div class="pkg-card__price">${priceStr}</div>
          <div class="pkg-card__price-note">${own === 'full_source' ? 'تملك كامل مع الكود المصدري • دفعة واحدة' : 'نسخة تشغيلية مستقلة • دفعة واحدة بدون رسوم مستخدمين'}</div>
          <ul>
            <li>النواة والأمان (276 صلاحية)</li>
            ${modItems}
          </ul>
        </div>
        <button type="button" class="btn ${pkg.highlighted ? 'btn--primary' : 'btn--secondary'} btn--block btn--sm" data-select-package="${key}">
          اختر هذه الباقة
        </button>
      </article>`;
    })
    .join('');

  document.querySelectorAll('[data-pkg-own]').forEach((b) => {
    b.classList.toggle('is-active', b.dataset.pkgOwn === own);
  });
}

function renderSelector() {
  const ev = evaluateSelection(state, LANDING_CONFIG);
  const cur = ev.estimate.currency;

  const q1 = document.getElementById('selector-q1');
  if (q1) {
    q1.innerHTML = INDUSTRY_OPTIONS.map(
      (opt) => `
      <button type="button" class="choice-btn ${state.industry === opt.key ? 'is-selected' : ''}" data-q1="${opt.key}">
        <span class="choice-btn__title"><span>${opt.label}</span></span>
        <span class="choice-btn__desc">${opt.description}</span>
      </button>`
    ).join('');
  }

  const q2 = document.getElementById('selector-q2');
  const autoSet = new Set(ev.autoIncludedModules);
  const selectedSet = new Set(state.modules);
  const recommendedSet = new Set(ev.industry.defaultModules || []);
  const pricing = LANDING_CONFIG.pricing;
  if (q2) {
    const keys = getSortedModuleKeysForIndustry(state.industry, state.modules, ev.autoIncludedModules);
    q2.innerHTML = keys
      .map((key) => {
        const mod = MODULE_CATALOG[key];
        const isUserSel = selectedSet.has(key);
        const isAuto = !isUserSel && autoSet.has(key);
        const isRecommended = recommendedSet.has(key);
        const cls = [
          isUserSel ? 'is-selected' : isAuto ? 'is-auto' : '',
          isRecommended ? 'is-recommended' : '',
        ]
          .filter(Boolean)
          .join(' ');
        const badge = isAuto
          ? '<span class="auto-badge">تلقائي</span>'
          : isUserSel && isRecommended
            ? '<span class="auto-badge auto-badge--recommended">مطلوب لنشاطك ✓</span>'
            : isUserSel
              ? '<span class="auto-badge">✓</span>'
              : isRecommended
                ? '<span class="auto-badge auto-badge--hint">مقترح لنشاطك</span>'
                : '';
        const modPrice = pricing && pricing.enabled && pricing.P_MOD ? Number(pricing.P_MOD[key] || 0) : null;
        const priceMeta =
          modPrice !== null
            ? `<span class="choice-btn__price">${modPrice > 0 ? `+${formatEgp(modPrice, cur)}` : 'مشمول مجاناً'}</span>`
            : '';
        return `
        <button type="button" class="choice-btn ${cls}" data-q2="${key}" aria-pressed="${isUserSel || isAuto}">
          <span class="choice-btn__title"><span>${mod.shortLabel}</span>${badge}</span>
          <span class="choice-btn__desc">${mod.description}</span>
          ${priceMeta}
        </button>`;
      })
      .join('');
  }

  const depBox = document.getElementById('selector-dep-notice');
  if (depBox) {
    if (ev.autoReasons.length) {
      depBox.innerHTML = `<strong>ترابط الوحدات التلقائي:</strong><br>${ev.autoReasons.join('<br>')}`;
      depBox.classList.add('is-visible');
    } else {
      depBox.innerHTML = '';
      depBox.classList.remove('is-visible');
    }
  }

  const q3 = document.getElementById('selector-q3');
  if (q3) {
    q3.innerHTML = TEAM_SIZE_OPTIONS.map(
      (opt) => `
      <button type="button" class="choice-btn ${state.teamSize === opt.key ? 'is-selected' : ''}" data-q3="${opt.key}">
        <span class="choice-btn__title"><span>${opt.label}</span></span>
        <span class="choice-btn__desc">${opt.onboardingEstimate}</span>
      </button>`
    ).join('');
  }

  const q4 = document.getElementById('selector-q4');
  if (q4) {
    q4.innerHTML = OWNERSHIP_OPTIONS.map(
      (opt) => `
      <button type="button" class="choice-btn ${state.ownership === opt.key ? 'is-selected' : ''}" data-q4="${opt.key}">
        <span class="choice-btn__title"><span>${opt.label}</span></span>
        <span class="choice-btn__desc">${opt.summary}</span>
      </button>`
    ).join('');
  }

  const q5 = document.getElementById('selector-q5');
  const offerBannerEl = document.getElementById('january-offer-banner');
  const srvSet = new Set(state.services);
  const janOffer = pricing && pricing.januaryOffer && pricing.januaryOffer.enabled ? pricing.januaryOffer : null;
  if (offerBannerEl) {
    if (janOffer) {
      offerBannerEl.innerHTML = `<strong>🎁 ${janOffer.bannerTitle}:</strong> <span>${janOffer.bannerText}</span>`;
      offerBannerEl.style.display = 'flex';
    } else {
      offerBannerEl.style.display = 'none';
    }
  }
  if (q5) {
    q5.innerHTML = OPTIONAL_SERVICE_OPTIONS.map((opt) => {
      let origPriceText = opt.billingLabel;
      if (pricing && pricing.enabled) {
        if (opt.key === 'excel_migration') origPriceText = `${formatEgp(pricing.S_SETUP.excel_migration[state.teamSize], cur)}`;
        if (opt.key === 'training') origPriceText = `${formatEgp(pricing.S_SETUP.training[state.teamSize], cur)}`;
        if (opt.key === 'hosting_domain') origPriceText = `${formatEgp(pricing.R_ANNUAL.hosting_domain[state.teamSize], cur)}/سنة`;
        if (opt.key === 'annual_support') origPriceText = `${formatEgp(pricing.R_ANNUAL.annual_support[state.teamSize], cur)}/سنة`;
      }
      const badgeHtml = janOffer
        ? `<span class="auto-badge auto-badge--offer"><s class="price-strike-light">${origPriceText}</s> مجاناً</span>`
        : `<span class="auto-badge" style="background:${opt.billingType === 'one_time' ? 'var(--brand-primary)' : 'var(--slate-700)'}">${origPriceText}</span>`;
      return `
      <button type="button" class="choice-btn ${srvSet.has(opt.key) ? 'is-selected' : ''}" data-q5="${opt.key}" aria-pressed="${srvSet.has(opt.key)}">
        <span class="choice-btn__title"><span>${opt.label}</span>${badgeHtml}</span>
        <span class="choice-btn__desc">${opt.description}</span>
      </button>`;
    }).join('');
  }

  const pkgBadge = document.getElementById('summary-pkg-badge');
  const pkgName = document.getElementById('summary-pkg-name');
  const priceBox = document.getElementById('summary-price-hero');
  const chipsEl = document.getElementById('summary-modules-chips');
  const metaEl = document.getElementById('summary-meta');
  const waBtn = document.getElementById('summary-whatsapp-btn');

  if (pkgBadge) pkgBadge.textContent = ev.matchedPackage.badge;
  if (pkgName) pkgName.textContent = ev.matchedPackage.packageName;
  if (priceBox) {
    if (ev.estimate.mode === 'live_egp') {
      const setupLine =
        ev.estimate.januaryOfferActive && ev.estimate.setupServicesOriginalTotal > 0
          ? ` + التأسيس: <s class="price-strike-light">${formatEgp(ev.estimate.setupServicesOriginalTotal, cur)}</s> <strong style="color:#6ee7b7;">مجاناً (عرض يناير)</strong>`
          : ev.estimate.setupServicesTotal > 0
            ? ` + خدمات تأسيس: ${formatEgp(ev.estimate.setupServicesTotal, cur)}`
            : ' (شامل التثبيت)';
      const annualLine =
        ev.estimate.januaryOfferActive && ev.estimate.annualOptionalOriginalTotal > 0
          ? `<s class="price-strike-light">${formatEgp(ev.estimate.annualOptionalOriginalTotal, cur)}</s> <strong style="color:#6ee7b7;">0 ج.م للسنة الأولى (عرض يناير)</strong>`
          : ev.estimate.annualOptionalTotal > 0
            ? `${formatEgp(ev.estimate.annualOptionalTotal, cur)} / سنوياً`
            : '0 ج.م (استضافة ذاتية على سيرفرك)';
      const offerPill =
        ev.estimate.januaryOfferActive && ev.estimate.offerSavingsTotal > 0
          ? `<div class="offer-savings-pill">🎁 عرض حتى نهاية يناير: وفّرت ${formatEgp(ev.estimate.offerSavingsTotal, cur)} على الخدمات الاختيارية!</div>`
          : '';
      priceBox.innerHTML = `
        <div class="price-hero-box__label">إجمالي التملك والتأسيس (يُدفع مرة واحدة فقط)</div>
        <div class="price-hero-box__val">${formatEgp(ev.estimate.oneTimeTotal, cur)}</div>
        <div class="price-hero-box__sub">
          الترخيص: ${formatEgp(ev.estimate.licenseTotal, cur)}${setupLine}
        </div>
        ${offerPill}
        <div style="margin-top:10px;padding-top:10px;border-top:1px solid rgba(148,163,184,0.24);font-size:0.8rem;color:#cbd5e1;">
          <strong>خدمات سنوية اختيارية منفصلة:</strong>
          ${annualLine}
        </div>
      `;
    } else {
      priceBox.innerHTML = `<div class="price-hero-box__label">${ev.estimate.note}</div>`;
    }
  }
  if (chipsEl) {
    chipsEl.innerHTML = ev.resolvedModules
      .map((k) => `<span class="chip">${MODULE_CATALOG[k].shortLabel}</span>`)
      .join('');
  }
  if (metaEl) {
    metaEl.innerHTML = `
      <div class="summary-meta__row"><span>النشاط:</span><strong>${ev.industry.label}</strong></div>
      <div class="summary-meta__row"><span>طريقة التملك:</span><strong>${ev.ownership.label}</strong></div>
      <div class="summary-meta__row"><span>مواصفة السيرفر:</span><strong>${ev.teamSize.serverRecommendation}</strong></div>
    `;
  }
  if (waBtn) waBtn.href = buildWhatsAppUrl(state, LANDING_CONFIG);

  syncQuoteForm();
}

function syncQuoteForm() {
  const summaryTextarea = document.getElementById('quote-config-summary');
  const hiddenJson = document.getElementById('quote-config-json');
  const directWa = document.getElementById('quote-direct-whatsapp');
  const stickyWa = document.getElementById('sticky-mobile-wa');
  const summaryText = buildQuoteSummaryText(state, LANDING_CONFIG);
  const waHref = buildWhatsAppUrl(state, LANDING_CONFIG);

  if (summaryTextarea) summaryTextarea.value = summaryText;
  if (hiddenJson) hiddenJson.value = JSON.stringify(evaluateSelection(state, LANDING_CONFIG));
  if (directWa) directWa.href = waHref;
  if (stickyWa) stickyWa.href = waHref;
}

function openLightbox(src, title) {
  const modal = document.getElementById('media-modal');
  const titleEl = document.getElementById('media-modal-title');
  const bodyEl = document.getElementById('media-modal-body');
  if (!modal || !bodyEl) return;
  if (titleEl) titleEl.textContent = title || 'معاينة الشاشة';
  bodyEl.innerHTML = `<img src="${src}" alt="${title || 'معاينة'}" />`;
  modal.classList.add('is-open');
  modal.setAttribute('aria-hidden', 'false');
}

function openVideoModal(src, title, poster) {
  const modal = document.getElementById('media-modal');
  const titleEl = document.getElementById('media-modal-title');
  const bodyEl = document.getElementById('media-modal-body');
  if (!modal || !bodyEl) return;
  if (titleEl) titleEl.textContent = title || 'جولة فيديو';
  bodyEl.innerHTML = `<video controls autoplay playsinline preload="metadata" poster="${poster || ''}" style="background:#000;"><source src="${src}" type="video/mp4" />متصفحك لا يدعم تشغيل الفيديو.</video>`;
  modal.classList.add('is-open');
  modal.setAttribute('aria-hidden', 'false');
}

function closeMediaModal() {
  const modal = document.getElementById('media-modal');
  const bodyEl = document.getElementById('media-modal-body');
  if (!modal) return;
  modal.classList.remove('is-open');
  modal.setAttribute('aria-hidden', 'true');
  if (bodyEl) bodyEl.innerHTML = '';
}

function initScrollAnimations() {
  const revealEls = document.querySelectorAll('.reveal');
  const counterEls = document.querySelectorAll('[data-counter-target]');
  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  if (reduced || typeof IntersectionObserver === 'undefined') {
    revealEls.forEach((el) => el.classList.add('is-visible'));
    counterEls.forEach((el) => {
      el.textContent = `${el.dataset.counterTarget}${el.dataset.counterSuffix || ''}`;
    });
    return;
  }

  const obs = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) {
          entry.target.classList.add('is-visible');
          obs.unobserve(entry.target);
        }
      });
    },
    { threshold: 0.1 }
  );
  revealEls.forEach((el) => obs.observe(el));

  const cObs = new IntersectionObserver(
    (entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const el = entry.target;
        const target = Number(el.dataset.counterTarget || 0);
        const suffix = el.dataset.counterSuffix || '';
        const duration = 700;
        const start = performance.now();
        const tick = (now) => {
          const p = Math.min(1, (now - start) / duration);
          el.textContent = `${Math.round(target * (1 - Math.pow(1 - p, 3)))}${suffix}`;
          if (p < 1) requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
        cObs.unobserve(el);
      });
    },
    { threshold: 0.25 }
  );
  counterEls.forEach((el) => cObs.observe(el));
}

function wireEvents() {
  const menuBtn = document.getElementById('mobile-menu-btn');
  const drawer = document.getElementById('mobile-drawer');
  if (menuBtn && drawer) {
    menuBtn.addEventListener('click', () => {
      const open = drawer.classList.toggle('is-open');
      menuBtn.setAttribute('aria-expanded', String(open));
    });
    drawer.querySelectorAll('a').forEach((a) => {
      a.addEventListener('click', () => drawer.classList.remove('is-open'));
    });
  }

  const slider = document.getElementById('saas-users-slider');
  if (slider) {
    const cmp = LANDING_CONFIG.saasComparison || {};
    if (cmp.minUsers) slider.min = String(cmp.minUsers);
    if (cmp.maxUsers) slider.max = String(cmp.maxUsers);
    slider.value = String(state.saasUsers);
    slider.addEventListener('input', () => {
      state.saasUsers = Number(slider.value) || cmp.defaultUsers || 15;
      renderSaasSavings();
    });
  }

  document.addEventListener('click', (e) => {
    const jumpTour = e.target.closest('[data-jump-tour]');
    if (jumpTour) {
      state.activeTourKey = jumpTour.dataset.jumpTour;
      state.activeTourViewport = 'desktop';
      state.activeHotspotId = 1;
      renderLiveTour();
      document.getElementById('live-tour')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
      return;
    }

    const tourBtn = e.target.closest('[data-tour-key]');
    if (tourBtn) {
      state.activeTourKey = tourBtn.dataset.tourKey;
      state.activeTourViewport = 'desktop';
      state.activeHotspotId = 1;
      renderLiveTour();
      return;
    }

    const vpBtn = e.target.closest('[data-tour-vp]');
    if (vpBtn) {
      state.activeTourViewport = vpBtn.dataset.tourVp;
      renderLiveTour();
      return;
    }

    const pinBtn = e.target.closest('[data-hotspot-id]');
    if (pinBtn) {
      state.activeHotspotId = Number(pinBtn.dataset.hotspotId) || 1;
      renderLiveTour();
      return;
    }

    const vidTrigger = e.target.closest('[data-video-src]');
    if (vidTrigger) {
      openVideoModal(vidTrigger.dataset.videoSrc, vidTrigger.dataset.videoTitle, vidTrigger.dataset.videoPoster);
      return;
    }

    const lbTrigger = e.target.closest('[data-lightbox-src]');
    if (lbTrigger) {
      openLightbox(lbTrigger.dataset.lightboxSrc, lbTrigger.dataset.lightboxTitle);
      return;
    }

    if (e.target.closest('#media-modal-close') || e.target.id === 'media-modal') {
      closeMediaModal();
      return;
    }

    const saasOwnBtn = e.target.closest('[data-saas-ownership]');
    if (saasOwnBtn) {
      state.saasOwnership = saasOwnBtn.dataset.saasOwnership;
      renderSaasSavings();
      return;
    }

    const pkgOwnBtn = e.target.closest('[data-pkg-own]');
    if (pkgOwnBtn) {
      state.packagesOwnershipView = pkgOwnBtn.dataset.pkgOwn;
      renderPackages();
      return;
    }

    const pkgSelect = e.target.closest('[data-select-package]');
    if (pkgSelect) {
      const pkg = COMMERCIAL_PACKAGES[pkgSelect.dataset.selectPackage];
      if (pkg) {
        state.modules = pkg.modules.filter((m) => m !== 'core');
        state.ownership = state.packagesOwnershipView;
        renderSelector();
        document.getElementById('selector')?.scrollIntoView({ behavior: 'smooth' });
      }
      return;
    }

    const q1 = e.target.closest('[data-q1]');
    if (q1) {
      const ind = INDUSTRY_OPTIONS.find((i) => i.key === q1.dataset.q1);
      if (ind) {
        state.industry = ind.key;
        state.modules = [...ind.defaultModules];
        renderSelector();
        const step2 = document.getElementById('selector-step-2');
        if (step2) {
          step2.scrollIntoView({ behavior: 'smooth', block: 'start' });
          step2.classList.remove('is-highlighted');
          void step2.offsetWidth;
          step2.classList.add('is-highlighted');
        }
      }
      return;
    }

    const q2 = e.target.closest('[data-q2]');
    if (q2) {
      const key = q2.dataset.q2;
      const idx = state.modules.indexOf(key);
      if (idx >= 0) state.modules.splice(idx, 1);
      else state.modules.push(key);
      renderSelector();
      return;
    }

    const q3 = e.target.closest('[data-q3]');
    if (q3) {
      state.teamSize = q3.dataset.q3;
      renderSelector();
      return;
    }

    const q4 = e.target.closest('[data-q4]');
    if (q4) {
      state.ownership = q4.dataset.q4;
      renderSelector();
      return;
    }

    const q5 = e.target.closest('[data-q5]');
    if (q5) {
      const key = q5.dataset.q5;
      const idx = state.services.indexOf(key);
      if (idx >= 0) state.services.splice(idx, 1);
      else state.services.push(key);
      renderSelector();
      return;
    }

    const faqBtn = e.target.closest('.faq-btn');
    if (faqBtn) {
      const item = faqBtn.closest('.faq-item');
      const isOpen = item.classList.contains('is-open');
      document.querySelectorAll('.faq-item').forEach((el) => {
        el.classList.remove('is-open');
        el.querySelector('.faq-btn')?.setAttribute('aria-expanded', 'false');
      });
      if (!isOpen) {
        item.classList.add('is-open');
        faqBtn.setAttribute('aria-expanded', 'true');
      }
    }
  });

  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeMediaModal();
  });

  document.getElementById('summary-apply-quote-btn')?.addEventListener('click', () => {
    syncQuoteForm();
    document.getElementById('quote-form')?.scrollIntoView({ behavior: 'smooth' });
    setTimeout(() => document.getElementById('quote-company-name')?.focus(), 400);
  });

  const form = document.getElementById('commercial-quote-form');
  const feedback = document.getElementById('quote-form-feedback');
  if (form && feedback) {
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const customerInfo = {
        companyName: (document.getElementById('quote-company-name')?.value || '').trim(),
        contactName: (document.getElementById('quote-contact-name')?.value || '').trim(),
        phone: (document.getElementById('quote-phone')?.value || '').trim(),
        notes: (document.getElementById('quote-notes')?.value || '').trim(),
      };
      if (!customerInfo.companyName || !customerInfo.phone) {
        feedback.textContent = 'يرجى إدخال اسم الشركة ورقم الهاتف / واتساب لإعداد عرض السعر.';
        feedback.classList.add('is-visible');
        return;
      }
      const waUrl = buildWhatsAppUrl(state, LANDING_CONFIG, customerInfo);
      const subject = encodeURIComponent(`طلب عرض سعر — ${customerInfo.companyName}`);
      const body = encodeURIComponent(
        `${buildQuoteSummaryText(state, LANDING_CONFIG)}\n• اسم الشركة: ${customerInfo.companyName}\n• الاسم: ${customerInfo.contactName}\n• الهاتف: ${customerInfo.phone}\n• ملاحظات: ${customerInfo.notes}`
      );
      feedback.innerHTML = `
        تم تجهيز ملخص طلب عرض السعر بنجاح لشركة <strong>${customerInfo.companyName}</strong>.<br>
        <div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:10px;">
          <a href="${waUrl}" target="_blank" rel="noopener" class="btn btn--whatsapp btn--sm">إرسال الطلب الآن عبر واتساب</a>
          <a href="mailto:${LANDING_CONFIG.contactEmail}?subject=${subject}&body=${body}" class="btn btn--secondary btn--sm">إرسال عبر البريد الإلكتروني</a>
        </div>
      `;
      feedback.classList.add('is-visible');
    });
  }
}

document.addEventListener('DOMContentLoaded', () => {
  applyBrandConfig();
  renderSolutionsModules();
  renderLiveTour();
  renderGalleryAndVideos();
  renderSaasSavings();
  renderPackages();
  renderSelector();
  wireEvents();
  initScrollAnimations();
});
