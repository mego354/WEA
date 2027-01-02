/**
 * Interactive 5-Step Company & Module Selector + Live EGP Pricing & 3-Year SaaS Savings Engine.
 *
 * Mirrors the real server-side dependency graph and 5 canonical commercial packages
 * defined in `master_data/module_registry.py`.
 * Pure deterministic ESM — testable via `node --test` with zero DOM dependency.
 */

export const MODULE_CATALOG = {
  core: {
    key: 'core',
    label: 'النواة الأساسية والصلاحيات (276 صلاحية + DataScope + Audit)',
    shortLabel: 'النواة والأمان',
    mandatory: true,
    description: 'المستخدمون، الأدوار، عزل البيانات الجغرافي، الهوية البصرية، الإشعارات وسجل التدقيق.',
  },
  contacts: {
    key: 'contacts',
    label: 'إدارة العملاء والموردين (CRM 360°)',
    shortLabel: 'CRM العملاء',
    mandatory: false,
    description: 'ملف 360° للعميل والمورد، عناوين وإحداثيات GPS متعددة، عملاء VIP الذهبيون، والمهام.',
  },
  activities: {
    key: 'activities',
    label: 'الزيارات الميدانية وخطط المناديب بالـ GPS',
    shortLabel: 'الزيارات GPS',
    mandatory: false,
    description: 'تخطيط جماعي للزيارات، التحقق الجغرافي، استبيانات ديناميكية، والاتفاقيات التجارية.',
  },
  catalog: {
    key: 'catalog',
    label: 'دليل المنتجات والتصنيفات والأسعار',
    shortLabel: 'دليل المنتجات',
    mandatory: false,
    description: 'الأصناف، التصنيفات، شرائح خصومات الكميات، وقوائم الأسعار.',
  },
  inventory: {
    key: 'inventory',
    label: 'المخازن المتعددة والتشغيلات FEFO والتحويلات',
    shortLabel: 'المخازن FEFO',
    mandatory: false,
    description: 'مخزن رئيسي وفروع ومخازن مناديب، متوسط تكلفة مرجح WAC، وتشغيلات وصلاحية FEFO.',
  },
  sales: {
    key: 'sales',
    label: 'المبيعات والتحصيلات وحد ائتمان العملاء',
    shortLabel: 'المبيعات والتحصيل',
    mandatory: false,
    description: 'أوامر البيع والمرتجعات، المتبقي لكل فاتورة، التحصيلات، وحد الائتمان (تحذير/منع).',
  },
  purchases: {
    key: 'purchases',
    label: 'المشتريات وحسابات الموردين',
    shortLabel: 'المشتريات والموردون',
    mandatory: false,
    description: 'أوامر الشراء والمرتجعات، استلام المخزون، جدولة دفعات الموردين، وكشوف الحساب.',
  },
  treasury: {
    key: 'treasury',
    label: 'الخزائن والبنوك والمحافظ وعهد المناديب',
    shortLabel: 'الخزائن والعهد',
    mandatory: false,
    description: 'خزائن نقدية وبنكية ومحافظ إلكترونية وعهد تحصيل للمناديب مع قيود عكس محصنة.',
  },
  accounting: {
    key: 'accounting',
    label: 'المحاسبة العامة والأستاذ العام والقوائم الـ 6',
    shortLabel: 'المحاسبة GL',
    mandatory: false,
    description: 'دليل الحسابات، القيود اليومية، إقفال الفترات والسنة المالية، والمصروفات، والقوائم الست.',
  },
  hr: {
    key: 'hr',
    label: 'الموارد البشرية والحضور بالـ GPS والمرتبات',
    shortLabel: 'الموارد البشرية HR',
    mandatory: false,
    description: 'ملفات الموظفين، الحضور بالـ GPS، الإجازات، السلف، أهداف المبيعات، ومسير الرواتب.',
  },
  reports: {
    key: 'reports',
    label: 'التقارير التجارية وتحليل أداء المناديب',
    shortLabel: 'التقارير والأداء',
    mandatory: false,
    description: 'تقييم المخزون، هامش الربح، أعمار الديون، المشتريات، الرواتب، وأداء المناديب PDF/Excel.',
  },
  push_notifications: {
    key: 'push_notifications',
    label: 'إشعارات الموبايل الفورية (FCM Push Ready)',
    shortLabel: 'إشعارات فورية',
    mandatory: false,
    description: 'تنبيهات لحظية للاعتمادات والمخزون والمتابعات مع جاهزية Capacitor للموبايل.',
  },
};

export const MODULE_DEPENDENCIES = {
  core: [],
  contacts: ['core'],
  activities: ['core', 'contacts', 'reports'],
  catalog: ['core'],
  inventory: ['core', 'catalog'],
  treasury: ['core'],
  sales: ['core', 'contacts', 'catalog', 'inventory', 'treasury'],
  purchases: ['core', 'contacts', 'catalog', 'inventory', 'treasury'],
  accounting: ['core', 'treasury'],
  hr: ['core', 'treasury'],
  reports: ['core'],
  push_notifications: ['core'],
};

export const DEPENDENCY_REASONS_AR = {
  sales: 'اختيار «المبيعات والتحصيل» يفعّل تلقائياً (CRM + المنتجات + المخازن + الخزائن) لضبط الصرف والتحصيل.',
  purchases: 'اختيار «المشتريات والموردين» يفعّل تلقائياً (الموردين + المنتجات + المخازن + الخزائن) للاستلام والسداد.',
  accounting: 'اختيار «المحاسبة والأستاذ العام» يفعّل تلقائياً (الخزائن) لربط حركات النقدية والبنوك بالقيود.',
  hr: 'اختيار «الموارد البشرية والمرتبات» يفعّل تلقائياً (الخزائن) لصرف الرواتب والسلف وتسوية عهد المناديب.',
  activities: 'اختيار «الزيارات الميدانية بالـ GPS» يفعّل تلقائياً (إدارة العملاء CRM + التقارير وتحليل الأداء).',
  inventory: 'اختيار «المخازن والتشغيلات FEFO» يفعّل تلقائياً (دليل المنتجات والتصنيفات).',
};

export const COMMERCIAL_PACKAGES = {
  crm_field_force: {
    key: 'crm_field_force',
    name: 'باقة CRM والزيارات الميدانية',
    subtitle: 'مثالية لفرق المبيعات الميدانية وخدمات B2B',
    badge: 'تُدفع مرة واحدة',
    highlighted: false,
    modules: ['core', 'contacts', 'activities', 'reports'],
    idealFor: 'شركات المبيعات المباشرة والخدمات التي تريد ضبط عملائها وخطط زيارات المناديب بالـ GPS.',
  },
  hr_finance: {
    key: 'hr_finance',
    name: 'باقة الموارد البشرية والمالية',
    subtitle: 'الحضور بالـ GPS والمرتبات + الخزائن والمحاسبة العامة',
    badge: 'تُدفع مرة واحدة',
    highlighted: false,
    modules: ['core', 'hr', 'treasury', 'accounting'],
    idealFor: 'الشركات التي تحتاج ضبط شؤون العاملين والمرتبات والخزائن والمصروفات والأستاذ العام.',
  },
  commercial_trading: {
    key: 'commercial_trading',
    name: 'باقة التجارة والمبيعات والمخازن',
    subtitle: 'دورة تجارية كاملة من الشراء حتى التحصيل',
    badge: 'تُدفع مرة واحدة',
    highlighted: false,
    modules: ['core', 'contacts', 'catalog', 'inventory', 'sales', 'purchases', 'treasury', 'reports'],
    idealFor: 'شركات التجارة العامة وتجار الجملة لإدارة الفواتير، المديونيات، المخازن FEFO، والخزائن.',
  },
  complete_distribution: {
    key: 'complete_distribution',
    name: 'باقة التوزيع المتكاملة',
    subtitle: 'المبيعات والمخازن FEFO + الزيارات GPS + المحاسبة الـ 6 قوائم',
    badge: 'الأكثر طلباً • تُدفع مرة واحدة',
    highlighted: true,
    modules: [
      'core', 'contacts', 'activities', 'catalog', 'inventory',
      'sales', 'purchases', 'treasury', 'accounting', 'reports',
    ],
    idealFor: 'شركات توزيع الأدوية والمستلزمات الطبية و FMCG التي تجمع بين المناديب، العهد، والأستاذ العام.',
  },
  complete_erp: {
    key: 'complete_erp',
    name: 'الباقة الشاملة الكاملة ERP + CRM + HR',
    subtitle: 'جميع الوحدات الـ 12 مترابطة في تثبيت مستقل واحد',
    badge: 'تُدفع مرة واحدة',
    highlighted: false,
    modules: [
      'core', 'contacts', 'activities', 'catalog', 'inventory',
      'sales', 'purchases', 'treasury', 'accounting', 'hr', 'reports', 'push_notifications',
    ],
    idealFor: 'المؤسسات المتوسطة والكبيرة الساعية لتوحيد المبيعات، الميدان، المخازن، المحاسبة، والموارد البشرية.',
  },
};

export const INDUSTRY_OPTIONS = [
  {
    key: 'pharma_distribution',
    label: 'توزيع أدوية ومستلزمات طبية',
    description: 'تشغيلات وتواريخ صلاحية FEFO، زيارات ميدانية بالـ GPS، عهد مناديب، وقوائم مالية.',
    defaultPackage: 'complete_distribution',
    defaultModules: ['contacts', 'activities', 'catalog', 'inventory', 'sales', 'purchases', 'treasury', 'accounting', 'reports'],
  },
  {
    key: 'fmcg_wholesale',
    label: 'تجارة جملة وتوزيع سلع استهلاكية (FMCG)',
    description: 'مخازن فروع ومخازن مناديب، حد ائتمان العملاء، تحصيلات، وأهداف مبيعات.',
    defaultPackage: 'complete_distribution',
    defaultModules: ['contacts', 'activities', 'catalog', 'inventory', 'sales', 'purchases', 'treasury', 'accounting', 'reports'],
  },
  {
    key: 'general_trading',
    label: 'تجارة عامة وشركات متعددة المخازن',
    description: 'مبيعات، مشتريات، تحويلات بين المخازن، خزائن وبنوك، وتقارير هامش الربح.',
    defaultPackage: 'commercial_trading',
    defaultModules: ['contacts', 'catalog', 'inventory', 'sales', 'purchases', 'treasury', 'reports'],
  },
  {
    key: 'b2b_field_services',
    label: 'مبيعات ميدانية وخدمات شركات (B2B)',
    description: 'إدارة عملاء 360°، تخطيط زيارات بالـ GPS، اتفاقيات، وتقارير تغطية المناطق.',
    defaultPackage: 'crm_field_force',
    defaultModules: ['contacts', 'activities', 'reports'],
  },
  {
    key: 'custom_enterprise',
    label: 'شركة متكاملة (ERP + CRM + HR) أو تخصيص حر',
    description: 'ابدأ بكامل وحدات النظام الـ 12 أو خصّص الوحدات بحرية في الخطوة التالية.',
    defaultPackage: 'complete_erp',
    defaultModules: [
      'contacts', 'activities', 'catalog', 'inventory',
      'sales', 'purchases', 'treasury', 'accounting', 'hr', 'reports', 'push_notifications',
    ],
  },
];

export const TEAM_SIZE_OPTIONS = [
  {
    key: 'small',
    label: 'صغير (حتى 15 مستخدم / فرع واحد)',
    serverRecommendation: 'سيرفر أساسي (2 vCPU • 4 GB RAM)',
    onboardingEstimate: '3–5 أيام عمل (تثبيت + تهيئة + تدريب)',
  },
  {
    key: 'medium',
    label: 'متوسط (16–50 مستخدم / 2–5 فروع)',
    serverRecommendation: 'سيرفر متوسط (4 vCPU • 8 GB RAM + نسخ احتياطي يومي)',
    onboardingEstimate: '5–10 أيام عمل (تثبيت + استيراد + تدريب بالأدوار)',
  },
  {
    key: 'large',
    label: 'كبير (+50 مستخدم / فروع ومحافظات متعددة)',
    serverRecommendation: 'سيرفر مؤسسي (8 vCPU • 16 GB RAM + تخزين R2/S3)',
    onboardingEstimate: '10–14 يوم عمل (تهيئة DataScope للمحافظات + تدريب شامل)',
  },
];

export const OWNERSHIP_OPTIONS = [
  {
    key: 'deployed_only',
    label: 'النسخة التشغيلية (بدون كود مصدري)',
    summary: 'استثمار أقل — تثبيت مستقل بالكامل وقاعدة بيانات خاصة بشركتك وتحديثات عبر فريقنا.',
  },
  {
    key: 'full_source',
    label: 'التملك الكامل (مع الكود المصدري بالكامل)',
    summary: 'استلام الكود المصدري النظيف + التوثيق الفني + أكثر من 1,290 اختبار + حرية التطوير الداخلي.',
  },
];

export const OPTIONAL_SERVICE_OPTIONS = [
  {
    key: 'excel_migration',
    label: 'استيراد وتجهيز بيانات الإكسيل',
    billingType: 'one_time',
    billingLabel: 'لمرة واحدة',
    description: 'نقل قوائم العملاء والمنتجات والموردين والأرصدة الافتتاحية بأمان.',
  },
  {
    key: 'training',
    label: 'تدريب عملي للفريق حسب الأدوار',
    billingType: 'one_time',
    billingLabel: 'لمرة واحدة',
    description: 'جلسات تدريبية مخصصة للإدارة، الحسابات، المخازن، والمناديب.',
  },
  {
    key: 'hosting_domain',
    label: 'الاستضافة السحابية المدارة + الدومين + نسخ يومي',
    billingType: 'annual_optional',
    billingLabel: 'اختياري سنوياً',
    description: 'اختياري تماماً — يمكنك الاستضافة على سيرفر VPS الخاص بك بـ 0 رسوم سنوية لنا.',
  },
  {
    key: 'annual_support',
    label: 'باقة الدعم الفني SLA والتحديثات السنوية',
    billingType: 'annual_optional',
    billingLabel: 'اختياري سنوياً',
    description: 'دعم فني بأولوية، متابعة النسخ الاحتياطي، وترقيات أمنية مجدولة.',
  },
];

export function formatEgp(amount, currency = 'ج.م') {
  return `${Math.round(Number(amount || 0)).toLocaleString('en-US')} ${currency}`;
}

export function resolveModuleDependencies(requestedModules) {
  const userSelected = new Set(
    (requestedModules || []).filter((k) => Boolean(MODULE_CATALOG[k]))
  );
  userSelected.add('core');

  const resolved = new Set(userSelected);
  const autoAdded = new Set();
  const autoReasons = [];

  let changed = true;
  while (changed) {
    changed = false;
    for (const mod of Array.from(resolved)) {
      const deps = MODULE_DEPENDENCIES[mod] || [];
      for (const dep of deps) {
        if (!resolved.has(dep)) {
          resolved.add(dep);
          if (!userSelected.has(dep)) {
            autoAdded.add(dep);
          }
          changed = true;
        }
      }
    }
  }

  for (const mod of userSelected) {
    const deps = MODULE_DEPENDENCIES[mod] || [];
    const triggered = deps.some((d) => autoAdded.has(d));
    if (triggered && DEPENDENCY_REASONS_AR[mod]) {
      autoReasons.push(DEPENDENCY_REASONS_AR[mod]);
    }
  }

  const orderedKeys = Object.keys(MODULE_CATALOG).filter((k) => resolved.has(k));
  return {
    resolvedModules: orderedKeys,
    autoIncludedModules: orderedKeys.filter((k) => autoAdded.has(k)),
    autoReasons,
  };
}

export function matchCommercialPackage(resolvedModules) {
  const modSet = new Set(resolvedModules);
  const canonicalOrder = [
    'crm_field_force',
    'hr_finance',
    'commercial_trading',
    'complete_distribution',
    'complete_erp',
  ];

  for (const pkgKey of canonicalOrder) {
    const pkg = COMMERCIAL_PACKAGES[pkgKey];
    const pkgSet = new Set(pkg.modules);
    const modNoPush = [...modSet].filter((m) => m !== 'push_notifications');
    const pkgNoPush = [...pkgSet].filter((m) => m !== 'push_notifications');
    if (modNoPush.length === pkgNoPush.length && modNoPush.every((m) => pkgSet.has(m))) {
      return {
        packageKey: pkgKey,
        packageName: pkg.name,
        isExactPackage: true,
        badge: pkg.badge,
      };
    }
  }

  if (modSet.has('hr') && modSet.has('sales') && modSet.has('activities')) {
    return {
      packageKey: 'complete_erp',
      packageName: `${COMMERCIAL_PACKAGES.complete_erp.name} (تخصيص مرن)`,
      isExactPackage: false,
      badge: 'باقة شاملة مخصصة • تُدفع مرة واحدة',
    };
  }
  if (modSet.has('sales') && modSet.has('activities')) {
    return {
      packageKey: 'complete_distribution',
      packageName: `${COMMERCIAL_PACKAGES.complete_distribution.name} (تخصيص مرن)`,
      isExactPackage: false,
      badge: 'تخصيص مرن • تُدفع مرة واحدة',
    };
  }
  if (modSet.has('hr') && (modSet.has('accounting') || modSet.has('treasury')) && !modSet.has('sales')) {
    return {
      packageKey: 'hr_finance',
      packageName: `${COMMERCIAL_PACKAGES.hr_finance.name} (تخصيص مرن)`,
      isExactPackage: false,
      badge: 'تخصيص مرن • تُدفع مرة واحدة',
    };
  }
  return {
    packageKey: 'custom',
    packageName: 'باقة مخصصة حسب وحداتك المختارة',
    isExactPackage: false,
    badge: 'تُدفع مرة واحدة بدون اشتراك شهري',
  };
}

export function getPackagePrice(packageKey, ownership, config) {
  const pricing = config && config.pricing;
  if (!pricing || pricing.enabled !== true) return null;
  const tiers = pricing.PACKAGE_TIERS && pricing.PACKAGE_TIERS[packageKey];
  if (tiers && typeof tiers[ownership] === 'number') {
    return tiers[ownership];
  }
  const pkg = COMMERCIAL_PACKAGES[packageKey];
  if (!pkg) return null;
  return calculatePricingEstimate(
    { modules: pkg.modules, teamSize: 'medium', ownership, services: [] },
    config
  ).oneTimeTotal;
}

export function calculatePricingEstimate(state, config) {
  const pricing = config && config.pricing;
  if (!pricing || pricing.enabled !== true) {
    return {
      mode: 'quote_only',
      licenseTotal: null,
      setupServicesTotal: null,
      setupServicesOriginalTotal: null,
      oneTimeTotal: null,
      annualOptionalTotal: null,
      annualOptionalOriginalTotal: null,
      januaryOfferActive: false,
      offerSavingsTotal: 0,
      currency: (config && (config.currencySymbol || config.currencyLabel)) || 'ج.م',
      note: 'يُحدَّد السعر بعرض سعر مخصص لمرة واحدة بدون اشتراكات شهرية متكررة.',
    };
  }

  const { resolvedModules } = resolveModuleDependencies(state.modules);
  const matched = matchCommercialPackage(resolvedModules);
  const ownership = state.ownership === 'full_source' ? 'full_source' : 'deployed_only';
  const sizeKey = state.teamSize || 'medium';
  const fullSuiteCap =
    pricing.PACKAGE_TIERS &&
    pricing.PACKAGE_TIERS.complete_erp &&
    typeof pricing.PACKAGE_TIERS.complete_erp[ownership] === 'number'
      ? pricing.PACKAGE_TIERS.complete_erp[ownership]
      : ownership === 'full_source'
        ? 115000
        : 55000;

  let licenseTotal = 0;
  let usedPackageTier = false;
  if (
    matched.isExactPackage &&
    pricing.PACKAGE_TIERS &&
    pricing.PACKAGE_TIERS[matched.packageKey] &&
    typeof pricing.PACKAGE_TIERS[matched.packageKey][ownership] === 'number'
  ) {
    licenseTotal = pricing.PACKAGE_TIERS[matched.packageKey][ownership];
    usedPackageTier = true;
  } else {
    const discount = (pricing.BUNDLE_DISCOUNT && pricing.BUNDLE_DISCOUNT[matched.packageKey]) || 0;
    const sourceMult = (pricing.M_SOURCE && pricing.M_SOURCE[ownership]) || 1.0;
    const modulesSum = resolvedModules
      .filter((m) => m !== 'core')
      .reduce((acc, m) => acc + Number((pricing.P_MOD && pricing.P_MOD[m]) || 0), 0);
    const coreBase = Number(pricing.P_CORE || 0);
    licenseTotal = Math.min(
      fullSuiteCap,
      Math.round((coreBase + modulesSum * (1 - discount)) * sourceMult)
    );
  }

  const services = new Set(state.services || []);
  let setupServicesOriginalTotal = Number(
    (pricing.S_SETUP && pricing.S_SETUP.installation && pricing.S_SETUP.installation[sizeKey]) || 0
  );
  if (services.has('excel_migration')) {
    setupServicesOriginalTotal += Number(
      (pricing.S_SETUP && pricing.S_SETUP.excel_migration && pricing.S_SETUP.excel_migration[sizeKey]) || 0
    );
  }
  if (services.has('training')) {
    setupServicesOriginalTotal += Number(
      (pricing.S_SETUP && pricing.S_SETUP.training && pricing.S_SETUP.training[sizeKey]) || 0
    );
  }

  let annualOptionalOriginalTotal = 0;
  if (services.has('hosting_domain')) {
    annualOptionalOriginalTotal += Number(
      (pricing.R_ANNUAL && pricing.R_ANNUAL.hosting_domain && pricing.R_ANNUAL.hosting_domain[sizeKey]) || 0
    );
  }
  if (services.has('annual_support')) {
    annualOptionalOriginalTotal += Number(
      (pricing.R_ANNUAL && pricing.R_ANNUAL.annual_support && pricing.R_ANNUAL.annual_support[sizeKey]) || 0
    );
  }

  const janOffer = pricing.januaryOffer && pricing.januaryOffer.enabled ? pricing.januaryOffer : null;
  const setupServicesTotal =
    janOffer && janOffer.waivesOneTimeSetup !== false ? 0 : Math.round(setupServicesOriginalTotal);
  const annualOptionalTotal =
    janOffer && janOffer.waivesAnnualOptionalFirstYear !== false
      ? 0
      : Math.round(annualOptionalOriginalTotal);
  const offerSavingsTotal = Math.max(
    0,
    Math.round(setupServicesOriginalTotal - setupServicesTotal) +
      Math.round(annualOptionalOriginalTotal - annualOptionalTotal)
  );

  return {
    mode: 'live_egp',
    usedPackageTier,
    licenseTotal: Math.round(licenseTotal),
    setupServicesOriginalTotal: Math.round(setupServicesOriginalTotal),
    setupServicesTotal: Math.round(setupServicesTotal),
    oneTimeTotal: Math.round(licenseTotal + setupServicesTotal),
    annualOptionalOriginalTotal: Math.round(annualOptionalOriginalTotal),
    annualOptionalTotal: Math.round(annualOptionalTotal),
    januaryOfferActive: Boolean(janOffer),
    offerSavingsTotal,
    currency: (config && (config.currencySymbol || config.currencyLabel)) || 'ج.م',
    note: janOffer
      ? 'عرض خاص حتى نهاية يناير: جميع خدمات التأسيس والاستضافة والدعم الاختيارية مجانية بالكامل.'
      : 'أسعار شفافة بالجنيه المصري — تُفصل الخدمات السنوية الاختيارية تماماً عن ترخيص التملك لمرة واحدة.',
  };
}

/**
 * Interactive 3-Year One-Time Ownership vs. Realistic Monthly Per-Seat SaaS Savings Calculator.
 */
export function calculateSaasSavings(usersCount, packageKey = 'complete_distribution', ownership = 'deployed_only', config = null) {
  const cmp = (config && config.saasComparison) || {};
  const years = Number(cmp.years || 3);
  const usdRate = Number(cmp.usdToEgpRate || 50);
  const monthlyPerUserEgp =
    typeof cmp.typicalMonthlyPerUserEgp === 'number'
      ? Number(cmp.typicalMonthlyPerUserEgp)
      : Math.round(Number(cmp.typicalMonthlyPerUserUsd || 4) * usdRate);
  const monthlyPerUserUsd = Math.round((monthlyPerUserEgp / Math.max(1, usdRate)) * 10) / 10;
  const clampedUsers = Math.max(
    Number(cmp.minUsers || 5),
    Math.min(Number(cmp.maxUsers || 80), Number(usersCount || 15))
  );

  const saasTotalEgp = Math.round(clampedUsers * monthlyPerUserEgp * 12 * years);
  const saasTotalUsd = Math.round(saasTotalEgp / Math.max(1, usdRate));

  const oneTimeCost =
    getPackagePrice(packageKey, ownership, config) || (ownership === 'full_source' ? 95000 : 45000);
  const savingsEgp = Math.max(0, saasTotalEgp - oneTimeCost);
  const savingsPct = saasTotalEgp > 0 ? Math.round((savingsEgp / saasTotalEgp) * 100) : 0;

  return {
    users: clampedUsers,
    years,
    monthlyPerUserEgp,
    monthlyPerUserUsd,
    saasTotalUsd,
    saasTotalEgp,
    oneTimeCost,
    savingsEgp,
    savingsPct,
    currency: (config && (config.currencySymbol || config.currencyLabel)) || 'ج.م',
  };
}

export function evaluateSelection(rawState, config) {
  const industry =
    INDUSTRY_OPTIONS.find((i) => i.key === rawState.industry) || INDUSTRY_OPTIONS[0];
  const teamSize =
    TEAM_SIZE_OPTIONS.find((t) => t.key === rawState.teamSize) || TEAM_SIZE_OPTIONS[1];
  const ownership =
    OWNERSHIP_OPTIONS.find((o) => o.key === rawState.ownership) || OWNERSHIP_OPTIONS[0];

  const depResult = resolveModuleDependencies(rawState.modules || industry.defaultModules);
  const matchedPackage = matchCommercialPackage(depResult.resolvedModules);

  const selectedServiceKeys = Array.from(new Set(rawState.services || []));
  const selectedServices = OPTIONAL_SERVICE_OPTIONS.filter((s) =>
    selectedServiceKeys.includes(s.key)
  );
  const oneTimeServices = selectedServices.filter((s) => s.billingType === 'one_time');
  const annualServices = selectedServices.filter((s) => s.billingType === 'annual_optional');

  const estimate = calculatePricingEstimate(
    {
      modules: depResult.resolvedModules,
      teamSize: teamSize.key,
      ownership: ownership.key,
      services: selectedServiceKeys,
    },
    config
  );

  return {
    industry,
    teamSize,
    ownership,
    resolvedModules: depResult.resolvedModules,
    autoIncludedModules: depResult.autoIncludedModules,
    autoReasons: depResult.autoReasons,
    matchedPackage,
    oneTimeServices,
    annualServices,
    estimate,
  };
}

export function getSortedModuleKeysForIndustry(industryKey, selectedModules = [], autoIncludedModules = []) {
  const industry = INDUSTRY_OPTIONS.find((i) => i.key === industryKey) || INDUSTRY_OPTIONS[0];
  const recommendedSet = new Set(industry.defaultModules || []);
  const selectedSet = new Set(selectedModules || []);
  const autoSet = new Set(autoIncludedModules || []);
  const allKeys = Object.keys(MODULE_CATALOG).filter((k) => k !== 'core');

  // Dynamic sort: industry-recommended modules on top, then any user/auto-selected modules, then optional modules
  const rank = (k) => {
    if (recommendedSet.has(k)) return 0;
    if (selectedSet.has(k) || autoSet.has(k)) return 1;
    return 2;
  };
  return [...allKeys].sort((a, b) => rank(a) - rank(b));
}

export function buildQuoteSummaryText(rawState, config) {
  const ev = evaluateSelection(rawState, config);
  const brand = (config && config.brandShortName) || (config && config.brandName) || 'النخبة ERP';
  const company = (config && config.companyName) ? ` (${config.companyName})` : '';
  const moduleLabels = ev.resolvedModules
    .filter((k) => k !== 'core')
    .map((k) => MODULE_CATALOG[k].shortLabel)
    .join('، ');
  const oneTimeLabels = ev.oneTimeServices.length
    ? ev.oneTimeServices.map((s) => s.label).join(' + ')
    : 'التثبيت الأساسي فقط (مشمول)';
  const annualLabels = ev.annualServices.length
    ? ev.annualServices.map((s) => s.label).join(' + ')
    : 'استضافة ذاتية على سيرفر العميل (0 رسوم سنوية)';

  const lines = [
    `مرحباً، أرغب في الحصول على عرض سعر رسمي لنظام ${brand}${company} بالمواصفات التالية:`,
    `• نوع النشاط: ${ev.industry.label}`,
    `• الباقة المقترحة: ${ev.matchedPackage.packageName}`,
    `• الوحدات المشمولة: النواة الأساسية (276 صلاحية) + ${moduleLabels}`,
    `• حجم الفريق والفروع: ${ev.teamSize.label}`,
    `• طريقة التملك: ${ev.ownership.label}`,
    `• خدمات التأسيس (لمرة واحدة): ${oneTimeLabels}`,
    `• خدمات اختيارية (سنوية منفصلة): ${annualLabels}`,
  ];

  if (ev.estimate.mode === 'live_egp') {
    lines.push(
      `• إجمالي التملك والتأسيس (مرة واحدة): ${formatEgp(ev.estimate.oneTimeTotal, ev.estimate.currency)}`
    );
    if (ev.estimate.januaryOfferActive && ev.estimate.offerSavingsTotal > 0) {
      lines.push(
        `• عرض حتى نهاية يناير: جميع خدمات التأسيس والاستضافة والدعم المختارة مجانية بالكامل (توفير ${formatEgp(ev.estimate.offerSavingsTotal, ev.estimate.currency)})`
      );
    }
    if (ev.estimate.annualOptionalTotal > 0) {
      lines.push(
        `• الخدمات الاختيارية السنوية (منفصلة): ${formatEgp(ev.estimate.annualOptionalTotal, ev.estimate.currency)} / سنوياً`
      );
    } else if (ev.estimate.januaryOfferActive && ev.annualServices.length > 0) {
      lines.push(
        `• الخدمات الاختيارية السنوية (عرض نهاية يناير): 0 ج.م للسنة الأولى (بدلاً من ${formatEgp(ev.estimate.annualOptionalOriginalTotal, ev.estimate.currency)})`
      );
    } else {
      lines.push('• الرسوم السنوية الاختيارية: 0 ج.م (استضافة ذاتية على سيرفر الشركة)');
    }
  }

  return lines.join('\n');
}

export function sanitizeWhatsAppNumber(rawNumber) {
  const digits = String(rawNumber || '').replace(/[^0-9]/g, '');
  return digits.length >= 8 ? digits : '';
}

export function buildWhatsAppUrl(rawState, config, extraCustomerInfo = null) {
  let text = buildQuoteSummaryText(rawState, config);
  if (extraCustomerInfo) {
    const extras = [];
    if (extraCustomerInfo.companyName) extras.push(`• اسم الشركة: ${extraCustomerInfo.companyName}`);
    if (extraCustomerInfo.contactName) extras.push(`• الاسم: ${extraCustomerInfo.contactName}`);
    if (extraCustomerInfo.phone) extras.push(`• الهاتف: ${extraCustomerInfo.phone}`);
    if (extraCustomerInfo.notes) extras.push(`• ملاحظات إضافية: ${extraCustomerInfo.notes}`);
    if (extras.length) text = `${text}\n${extras.join('\n')}`;
  }
  const cleanPhone = sanitizeWhatsAppNumber(config && config.whatsappNumber);
  const encoded = encodeURIComponent(text);
  return cleanPhone
    ? `https://wa.me/${cleanPhone}?text=${encoded}`
    : `https://wa.me/?text=${encoded}`;
}
