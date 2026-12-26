/**
 * Centralized Commercial Landing Page Configuration (Phase 4 v2 — Live EGP Pricing).
 *
 * Edit ONLY this file to customize brand identity, WhatsApp/email contact details,
 * live EGP package & custom-selector pricing, or SaaS savings assumptions.
 */

export const LANDING_CONFIG = {
  // 1. Brand Identity (Replace placeholder before publishing)
  brandName: '[اسم المنتج — مثال: نظام النخبة ERP]',
  brandShortName: 'النخبة ERP',
  tagline: 'نظام ERP و CRM عربي متكامل تمتلكه شركتك بالكامل',
  subTagline:
    'دفعة واحدة بدون اشتراكات شهرية متكررة، بقاعدة بيانات مستقلة 100%، ووحدات مرنة تُفصَّل على مقاس نشاطك.',
  primaryColor: '#0d9488',
  primaryHoverColor: '#0f766e',
  copyrightYear: '2026',

  // 2. Sales Contact Channels (Replace placeholders before publishing)
  // Format: international digits without '+' (e.g. '201012345678')
  whatsappNumber: '[201XXXXXXXXX]',
  contactEmail: 'sales@example.com',
  phoneDisplay: '+20 1XX XXX XXXX',
  currencySymbol: 'ج.م',
  currencyLabel: 'ج.م',

  // 3. Real Demo Media Paths (Captured from isolated synthetic demo_workspace)
  screenshotExtension: 'png',
  videoExtension: 'mp4',

  // 4. Live Transparent EGP Pricing (Strictly One-Time License vs. Optional Annual Services)
  // Flip `pricing.enabled = false` and `pricingMode = 'quote_only'` at any time to hide prices.
  pricingMode: 'live_egp',
  pricing: {
    enabled: true,

    // Exact Starter Package Tiers (One-Time Payment — Zero Per-User Fees)
    PACKAGE_TIERS: {
      crm_field_force: { deployed_only: 25000, full_source: 55000 },
      hr_finance: { deployed_only: 28000, full_source: 60000 },
      commercial_trading: { deployed_only: 35000, full_source: 75000 },
      complete_distribution: { deployed_only: 45000, full_source: 95000 },
      complete_erp: { deployed_only: 55000, full_source: 115000 },
    },

    // Custom Selector Formula (Used when user picks a custom combination of modules)
    // OneTimeTotal = (P_CORE + sum(P_MOD[m]) * (1 - bundleDiscount)) * M_SOURCE[ownership] + S_SETUP
    P_CORE: 12000,
    P_MOD: {
      contacts: 4000,
      activities: 9000,
      catalog: 3000,       // catalog + inventory = 8,000 EGP
      inventory: 5000,
      sales: 9000,
      purchases: 7000,
      treasury: 6000,
      accounting: 10000,
      hr: 12000,
      reports: 5000,
      push_notifications: 0,
    },
    BUNDLE_DISCOUNT: {
      crm_field_force: 0.15,
      hr_finance: 0.15,
      commercial_trading: 0.18,
      complete_distribution: 0.2,
      complete_erp: 0.2,
      custom: 0,
    },
    M_SOURCE: {
      deployed_only: 1.0,
      full_source: 2.1,
    },

    // One-Time Optional Setup Services (Paid Once)
    S_SETUP: {
      installation: { small: 0, medium: 0, large: 0 }, // Included in base license
      excel_migration: { small: 3500, medium: 3500, large: 3500 },
      training: { small: 4000, medium: 4000, large: 4000 },
    },

    // Clearly Separated Optional Annual Services
    // Clients can host on their own VPS with 0 annual fees to us.
    R_ANNUAL: {
      hosting_domain: { small: 6000, medium: 10000, large: 16000 },
      annual_support: { small: 8000, medium: 8000, large: 8000 },
    },
  },

  // 5. 3-Year One-Time vs. Monthly Per-Seat SaaS Savings Calculator Assumptions
  saasComparison: {
    years: 3,
    typicalMonthlyPerUserUsd: 25, // Typical mid-market SaaS ERP/CRM per-seat subscription
    usdToEgpRate: 50,             // Editable indicative exchange rate
    defaultUsers: 30,
    minUsers: 10,
    maxUsers: 150,
    referencePackageKey: 'complete_distribution',
  },
};

if (typeof window !== 'undefined') {
  window.LANDING_CONFIG = LANDING_CONFIG;
}
