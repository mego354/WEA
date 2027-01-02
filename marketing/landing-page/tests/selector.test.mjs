import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { LANDING_CONFIG } from '../config.js';
import {
  COMMERCIAL_PACKAGES,
  INDUSTRY_OPTIONS,
  MODULE_CATALOG,
  buildQuoteSummaryText,
  buildWhatsAppUrl,
  calculatePricingEstimate,
  calculateSaasSavings,
  evaluateSelection,
  getPackagePrice,
  getSortedModuleKeysForIndustry,
  matchCommercialPackage,
  resolveModuleDependencies,
  sanitizeWhatsAppNumber,
} from '../selector.js';

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const LANDING_ROOT = path.resolve(__dirname, '..');

test('dependency resolver auto-includes transitive modules matching master_data/module_registry.py', () => {
  const salesRes = resolveModuleDependencies(['sales']);
  for (const dep of ['core', 'contacts', 'catalog', 'inventory', 'treasury', 'sales']) {
    assert.ok(salesRes.resolvedModules.includes(dep), `sales must auto-include ${dep}`);
  }
  assert.ok(salesRes.autoIncludedModules.includes('inventory'));
  assert.ok(salesRes.autoReasons.length >= 1);

  assert.ok(resolveModuleDependencies(['accounting']).resolvedModules.includes('treasury'));
  assert.ok(resolveModuleDependencies(['hr']).resolvedModules.includes('treasury'));
  assert.ok(resolveModuleDependencies(['activities']).resolvedModules.includes('contacts'));
  assert.ok(resolveModuleDependencies(['activities']).resolvedModules.includes('reports'));
  assert.ok(resolveModuleDependencies(['inventory']).resolvedModules.includes('catalog'));
});

test('all 5 canonical commercial packages match exact additive module sums and max deployed price is strictly 55,000 EGP', () => {
  const expected = {
    crm_field_force: [25000, 55000],
    hr_finance: [28000, 60000],
    commercial_trading: [35000, 75000],
    complete_distribution: [45000, 95000],
    complete_erp: [55000, 115000],
  };

  assert.equal(LANDING_CONFIG.pricing.enabled, true);
  assert.equal(LANDING_CONFIG.pricingMode, 'live_egp');

  const { P_CORE, P_MOD } = LANDING_CONFIG.pricing;

  for (const [pkgKey, [depPrice, srcPrice]] of Object.entries(expected)) {
    const pkg = COMMERCIAL_PACKAGES[pkgKey];
    const dep = resolveModuleDependencies(pkg.modules);
    const matched = matchCommercialPackage(dep.resolvedModules);
    assert.equal(matched.packageKey, pkgKey);
    assert.equal(matched.isExactPackage, true);
    assert.equal(getPackagePrice(pkgKey, 'deployed_only', LANDING_CONFIG), depPrice);
    assert.equal(getPackagePrice(pkgKey, 'full_source', LANDING_CONFIG), srcPrice);

    // Every canonical bundle deployed price must equal P_CORE + sum(P_MOD[m]) to the exact pound
    const additiveSum =
      P_CORE +
      pkg.modules
        .filter((m) => m !== 'core')
        .reduce((acc, m) => acc + Number(P_MOD[m] || 0), 0);
    assert.equal(additiveSum, depPrice, `${pkgKey} additive module sum must equal ${depPrice}`);
  }

  // Max sum across ALL modules is strictly 55,000 EGP (deployed_only)
  const allMods = Object.keys(MODULE_CATALOG).filter((k) => k !== 'core');
  const fullEst = calculatePricingEstimate(
    { modules: allMods, teamSize: 'large', ownership: 'deployed_only', services: [] },
    LANDING_CONFIG
  );
  assert.equal(fullEst.licenseTotal, 55000);
  assert.equal(fullEst.oneTimeTotal, 55000);

  // Any custom non-bundle subset must never exceed 55,000 EGP (deployed_only)
  const customSubset = calculatePricingEstimate(
    {
      modules: allMods.filter((m) => m !== 'purchases'),
      teamSize: 'medium',
      ownership: 'deployed_only',
      services: [],
    },
    LANDING_CONFIG
  );
  assert.ok(customSubset.licenseTotal <= 55000, `Custom subset exceeded 55,000 cap: ${customSubset.licenseTotal}`);
  assert.equal(customSubset.licenseTotal, 52000); // 55,000 - 3,000 (purchases)
});

test('Q1 industry presets resolve to expected packages and dynamically sort needed modules to the top', () => {
  for (const ind of INDUSTRY_OPTIONS) {
    const ev = evaluateSelection({ industry: ind.key, modules: ind.defaultModules }, LANDING_CONFIG);
    assert.equal(ev.matchedPackage.packageKey, ind.defaultPackage);

    const sorted = getSortedModuleKeysForIndustry(ind.key, ind.defaultModules, ev.autoIncludedModules);
    const neededCount = ind.defaultModules.length;
    const topSlice = new Set(sorted.slice(0, neededCount));
    for (const needed of ind.defaultModules) {
      assert.ok(topSlice.has(needed), `Industry ${ind.key} must sort needed module ${needed} to top`);
    }
  }

  // Switching from b2b_field_services to general_trading changes top-sorted modules dynamically
  const b2bTop = getSortedModuleKeysForIndustry('b2b_field_services', ['contacts', 'activities', 'reports'], []);
  const tradingTop = getSortedModuleKeysForIndustry('general_trading', ['contacts', 'catalog', 'inventory', 'sales', 'purchases', 'treasury', 'reports'], []);
  assert.ok(b2bTop.slice(0, 3).includes('activities'));
  assert.ok(!tradingTop.slice(0, 7).includes('activities'));
  assert.ok(tradingTop.slice(0, 7).includes('sales'));
});

test('January offer makes all Step-5 optional services free in calculator while preserving standard pricing when disabled', () => {
  // With active January offer (default config)
  const janEst = calculatePricingEstimate(
    {
      modules: COMMERCIAL_PACKAGES.complete_distribution.modules,
      teamSize: 'medium',
      ownership: 'deployed_only',
      services: ['excel_migration', 'training', 'hosting_domain', 'annual_support'],
    },
    LANDING_CONFIG
  );
  assert.equal(janEst.mode, 'live_egp');
  assert.equal(janEst.januaryOfferActive, true);
  assert.equal(janEst.licenseTotal, 45000);
  assert.equal(janEst.setupServicesOriginalTotal, 7500);
  assert.equal(janEst.setupServicesTotal, 0);
  assert.equal(janEst.oneTimeTotal, 45000);
  assert.equal(janEst.annualOptionalOriginalTotal, 18000);
  assert.equal(janEst.annualOptionalTotal, 0);
  assert.equal(janEst.offerSavingsTotal, 25500);

  // With January offer disabled, standard separation of one-time setup vs annual services applies
  const noOfferCfg = {
    ...LANDING_CONFIG,
    pricing: {
      ...LANDING_CONFIG.pricing,
      januaryOffer: { ...LANDING_CONFIG.pricing.januaryOffer, enabled: false },
    },
  };
  const stdEst = calculatePricingEstimate(
    {
      modules: COMMERCIAL_PACKAGES.complete_distribution.modules,
      teamSize: 'medium',
      ownership: 'deployed_only',
      services: ['excel_migration', 'training', 'hosting_domain', 'annual_support'],
    },
    noOfferCfg
  );
  assert.equal(stdEst.januaryOfferActive, false);
  assert.equal(stdEst.licenseTotal, 45000);
  assert.equal(stdEst.setupServicesTotal, 7500);
  assert.equal(stdEst.oneTimeTotal, 52500);
  assert.equal(stdEst.annualOptionalTotal, 18000);

  // Custom non-package selection uses P_CORE + P_MOD * M_SOURCE
  const customSrc = calculatePricingEstimate(
    {
      modules: ['contacts', 'treasury'],
      teamSize: 'small',
      ownership: 'full_source',
      services: [],
    },
    LANDING_CONFIG
  );
  // (11000 + 5000 + 2500) * 2.1 = 38850
  assert.equal(customSrc.licenseTotal, 38850);
  assert.equal(customSrc.oneTimeTotal, 38850);
  assert.equal(customSrc.annualOptionalTotal, 0);

  // Flipping pricing.enabled = false cleanly restores quote_only mode
  const quoteCfg = { ...LANDING_CONFIG, pricing: { ...LANDING_CONFIG.pricing, enabled: false } };
  const qEst = calculatePricingEstimate({ modules: ['sales'], teamSize: 'small', ownership: 'deployed_only', services: [] }, quoteCfg);
  assert.equal(qEst.mode, 'quote_only');
  assert.equal(qEst.oneTimeTotal, null);
});

test('3-year SaaS savings calculator uses realistic Egyptian/MENA SaaS subscription pricing', () => {
  const s15 = calculateSaasSavings(15, 'complete_distribution', 'deployed_only', LANDING_CONFIG);
  // 15 users * 200 EGP/month * 36 months = 108,000 EGP; minus 45,000 = 63,000 EGP (58%)
  assert.equal(s15.monthlyPerUserEgp, 200);
  assert.equal(s15.saasTotalEgp, 108000);
  assert.equal(s15.oneTimeCost, 45000);
  assert.equal(s15.savingsEgp, 63000);
  assert.equal(s15.savingsPct, 58);

  const s50 = calculateSaasSavings(50, 'complete_distribution', 'full_source', LANDING_CONFIG);
  assert.equal(s50.saasTotalEgp, 360000);
  assert.equal(s50.oneTimeCost, 95000);
  assert.equal(s50.savingsEgp, 265000);
});

test('Accurra branding, WhatsApp (+201099550909), phone (+201026004642), and landing-page structure are configured accurately', () => {
  assert.equal(LANDING_CONFIG.companyName, 'Accurra');
  assert.equal(LANDING_CONFIG.brandShortName, 'النخبة ERP');
  assert.equal(LANDING_CONFIG.whatsappNumber, '201099550909');
  assert.equal(LANDING_CONFIG.phoneNumber, '+201026004642');

  assert.equal(sanitizeWhatsAppNumber('[201XXXXXXXXX]'), '');
  assert.equal(sanitizeWhatsAppNumber('+201099550909'), '201099550909');

  const sampleState = {
    industry: 'pharma_distribution',
    modules: COMMERCIAL_PACKAGES.complete_distribution.modules,
    teamSize: 'medium',
    ownership: 'full_source',
    services: ['excel_migration', 'hosting_domain'],
  };
  const summary = buildQuoteSummaryText(sampleState, LANDING_CONFIG);
  assert.match(summary, /Accurra/);
  assert.match(summary, /النخبة ERP/);
  assert.match(summary, /توزيع أدوية/);
  assert.match(summary, /التملك الكامل/);
  assert.match(summary, /95,000 ج\.م/); // January offer waives 3,500 setup
  assert.match(summary, /عرض حتى نهاية يناير/);

  const url = buildWhatsAppUrl(sampleState, LANDING_CONFIG, { companyName: 'شركة الرواد', phone: '01099998888' });
  assert.ok(url.startsWith('https://wa.me/201099550909?text='));
  const decoded = decodeURIComponent(url.split('?text=')[1]);
  assert.match(decoded, /شركة الرواد/);

  // Verify index.html structure: #solutions grid, #selector-step-2, #january-offer-banner, and #savings moved after #faq
  const html = fs.readFileSync(path.join(LANDING_ROOT, 'index.html'), 'utf8');
  assert.ok(html.includes('id="solutions-modules-grid"'));
  assert.ok(html.includes('id="selector-step-2"'));
  assert.ok(html.includes('id="january-offer-banner"'));
  assert.ok(html.includes('+201026004642'));
  assert.ok(html.includes('201099550909'));
  assert.ok(html.includes('Accurra'));
  const faqIdx = html.indexOf('id="faq"');
  const savingsIdx = html.indexOf('id="savings"');
  const quoteIdx = html.indexOf('id="quote-form"');
  assert.ok(faqIdx > 0 && savingsIdx > faqIdx && quoteIdx > savingsIdx, '#savings must appear after #faq and before #quote-form');
});

test('all 16 real PNG screenshots, 4 MP4 videos, and 3 Cairo fonts exist and are non-empty', () => {
  const requiredFiles = [
    'assets/fonts/cairo/cairo-1.woff2',
    'assets/fonts/cairo/cairo-2.woff2',
    'assets/fonts/cairo/cairo-3.woff2',
    'assets/screenshots/01-home-dashboard.png',
    'assets/screenshots/01-home-dashboard-mobile.png',
    'assets/screenshots/02-contact-360.png',
    'assets/screenshots/03-sales-orders.png',
    'assets/screenshots/04-customer-accounts.png',
    'assets/screenshots/05-inventory-fefo-lots.png',
    'assets/screenshots/06-treasury-vaults.png',
    'assets/screenshots/07-financial-dashboard.png',
    'assets/screenshots/08-gl-statements.png',
    'assets/screenshots/08-gl-statements-mobile.png',
    'assets/screenshots/09-field-agenda-mobile.png',
    'assets/screenshots/10-planned-visits.png',
    'assets/screenshots/10-planned-visits-mobile.png',
    'assets/screenshots/11-hr-attendance.png',
    'assets/screenshots/11-hr-attendance-mobile.png',
    'assets/screenshots/12-hr-payroll.png',
    'assets/videos/01-platform-overview.mp4',
    'assets/videos/02-sales-inventory-collections.mp4',
    'assets/videos/03-field-gps-mobile.mp4',
    'assets/videos/04-hr-payroll-finance.mp4',
  ];
  for (const rel of requiredFiles) {
    const full = path.join(LANDING_ROOT, rel);
    assert.ok(fs.existsSync(full), `Missing required asset: ${rel}`);
    assert.ok(fs.statSync(full).size > 10000, `Asset too small/empty: ${rel}`);
  }
});

test('content truthfulness & zero-leak scan across marketing/landing-page/ reports 0 forbidden claims, CDNs, or PII', () => {
  const forbiddenClaims = [
    'تصنيع' + '',
    'خطوط ' + 'الإنتاج',
    'B' + 'OM',
    'كاش' + 'ير',
    'P' + 'OS',
    'الفاتورة ' + 'الإلكترونية',
    'الإيصال ' + 'الإلكتروني',
    'E' + 'TA',
    'تعدد ' + 'العملات',
    'فروق ' + 'العملة',
    'كسب ' + 'العمل',
    'الشيكات ' + 'الآجلة',
    'P' + 'DC',
    'متجر ' + 'إلكتروني',
    'W' + 'EA',
    '#27' + 'bebe',
    '184' + '791',
    '978-' + '339-684',
    '01111' + '787179',
    '01024' + '070412',
    'حدائق ' + 'الأهرام',
    'cdn.tailwindcss' + '.com',
    'fonts.googleapis' + '.com',
  ];

  const textExts = new Set(['.html', '.css', '.js', '.mjs', '.md', '.json']);
  const hits = [];

  function walk(dir) {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        walk(full);
        continue;
      }
      const rel = path.relative(LANDING_ROOT, full).replace(/\\/g, '/');
      if (rel === 'tests/selector.test.mjs') continue;
      if (!textExts.has(path.extname(entry.name).toLowerCase())) continue;

      const content = fs.readFileSync(full, 'utf8');
      for (const token of forbiddenClaims) {
        const isShortAscii = /^[A-Z]{3}$/.test(token);
        const matched = isShortAscii
          ? new RegExp(`\\b${token}\\b`).test(content)
          : content.toLowerCase().includes(token.toLowerCase());
        if (matched) {
          hits.push(`${rel}: matched forbidden token '${token}'`);
        }
      }
    }
  }

  walk(LANDING_ROOT);
  assert.deepEqual(hits, [], `Forbidden claims, CDNs, or PII found in marketing/landing-page/:\n${hits.join('\n')}`);
});
