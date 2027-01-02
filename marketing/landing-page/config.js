/**
 * Centralized Commercial Landing Page Configuration (Phase 4 v2 — Live EGP Pricing).
 *
 * Edit ONLY this file to customize brand identity, WhatsApp/email contact details,
 * live EGP package & custom-selector pricing, or SaaS savings assumptions.
 */

export const LANDING_CONFIG = {
  // 1. Brand & Company Identity (System name remains النخبة ERP; Company is Accurra)
  companyName: 'Accurra',
  brandName: 'النخبة ERP من Accurra',
  brandShortName: 'النخبة ERP',
  tagline: 'نظام ERP و CRM عربي متكامل تمتلكه شركتك بالكامل',
  subTagline:
    'دفعة واحدة بدون اشتراكات شهرية متكررة، بقاعدة بيانات مستقلة 100%، ووحدات مرنة تُفصَّل على مقاس نشاطك.',
  primaryColor: '#0d9488',
  primaryHoverColor: '#0f766e',
  copyrightYear: '2027',

  // 2. Sales Contact Channels
  // Format: international digits without '+' (e.g. '201099550909')
  whatsappNumber: '201099550909',
  whatsappDisplay: '+20 109 955 0909',
  phoneNumber: '+201026004642',
  phoneDisplay: '+20 102 600 4642',
  contactEmail: 'sales@accurra.com',
  currencySymbol: 'ج.م',
  currencyLabel: 'ج.م',

  // 3. Real Demo Media Paths (Captured from isolated synthetic demo_workspace)
  screenshotExtension: 'png',
  videoExtension: 'mp4',

  // 4. Live Transparent EGP Pricing (Strictly One-Time License vs. Optional Services)
  // Flip `pricing.enabled = false` and `pricingMode = 'quote_only'` at any time to hide prices.
  pricingMode: 'live_egp',
  pricing: {
    enabled: true,

    // Exact Starter Package Tiers (One-Time Payment — Zero Per-User Fees)
    // Maximum deployed-license price across ALL 12 modules is strictly 55,000 EGP.
    PACKAGE_TIERS: {
      crm_field_force: { deployed_only: 25000, full_source: 55000 },
      hr_finance: { deployed_only: 28000, full_source: 60000 },
      commercial_trading: { deployed_only: 35000, full_source: 75000 },
      complete_distribution: { deployed_only: 45000, full_source: 95000 },
      complete_erp: { deployed_only: 55000, full_source: 115000 },
    },

    // Exact additive module pricing matching every bundle to the pound:
    // - crm_field_force       = 11,000 + (5,000 + 5,500 + 3,500) = 25,000
    // - hr_finance            = 11,000 + (10,000 + 2,500 + 4,500) = 28,000
    // - commercial_trading    = 11,000 + (5,000 + 2,000 + 3,500 + 4,500 + 3,000 + 2,500 + 3,500) = 35,000
    // - complete_distribution = 35,000 + (5,500 + 4,500) = 45,000
    // - complete_erp (ALL 12) = 45,000 + (10,000 + 0) = 55,000 (MAX)
    P_CORE: 11000,
    P_MOD: {
      contacts: 5000,
      activities: 5500,
      catalog: 2000,
      inventory: 3500,
      sales: 4500,
      purchases: 3000,
      treasury: 2500,
      accounting: 4500,
      hr: 10000,
      reports: 3500,
      push_notifications: 0,
    },
    BUNDLE_DISCOUNT: {
      crm_field_force: 0,
      hr_finance: 0,
      commercial_trading: 0,
      complete_distribution: 0,
      complete_erp: 0,
      custom: 0,
    },
    M_SOURCE: {
      deployed_only: 1.0,
      full_source: 2.1,
    },

    // One-Time Optional Setup Services (Standard rates before seasonal offers)
    S_SETUP: {
      installation: { small: 0, medium: 0, large: 0 }, // Included in base license
      excel_migration: { small: 3500, medium: 3500, large: 3500 },
      training: { small: 4000, medium: 4000, large: 4000 },
    },

    // Clearly Separated Optional Annual Services (Standard rates before seasonal offers)
    // Clients can host on their own VPS with 0 annual fees to us.
    R_ANNUAL: {
      hosting_domain: { small: 6000, medium: 10000, large: 16000 },
      annual_support: { small: 8000, medium: 8000, large: 8000 },
    },

    // Limited-Time January Offer: All Step-5 optional setup, hosting, and support services are FREE until end of January
    januaryOffer: {
      enabled: true,
      endsAtLabel: 'حتى نهاية شهر يناير',
      badgeText: 'عرض حتى نهاية يناير • مجاناً 100%',
      bannerTitle: 'عرض خاص ساري حتى نهاية شهر يناير',
      bannerText:
        'جميع خدمات التأسيس ونقل بيانات الإكسيل والتدريب والاستضافة والدعم الاختيارية مجانية بالكامل (0 ج.م) عند التعاقد قبل نهاية يناير!',
      waivesOneTimeSetup: true,
      waivesAnnualOptionalFirstYear: true,
    },
  },

  // 5. Realistic 3-Year One-Time vs. Monthly Per-Seat SaaS Savings Calculator (Egypt/MENA SME benchmark)
  saasComparison: {
    years: 3,
    typicalMonthlyPerUserEgp: 200, // Realistic Egyptian/MENA SaaS ERP/CRM average (~200 EGP / user / month)
    usdToEgpRate: 50,
    defaultUsers: 15,
    minUsers: 5,
    maxUsers: 80,
    referencePackageKey: 'complete_distribution',
  },
};

if (typeof window !== 'undefined') {
  window.LANDING_CONFIG = LANDING_CONFIG;
}
