import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { LANDING_CONFIG } from '../config.js';
import {
  COMMERCIAL_PACKAGES,
  INDUSTRY_OPTIONS,
  buildQuoteSummaryText,
  buildWhatsAppUrl,
  calculatePricingEstimate,
  calculateSaasSavings,
  evaluateSelection,
  getPackagePrice,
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

test('all 5 canonical commercial packages match cleanly and carry exact live EGP starter pricing', () => {
  const expected = {
    crm_field_force: [25000, 55000],
    hr_finance: [28000, 60000],
    commercial_trading: [35000, 75000],
    complete_distribution: [45000, 95000],
    complete_erp: [55000, 115000],
  };

  assert.equal(LANDING_CONFIG.pricing.enabled, true);
  assert.equal(LANDING_CONFIG.pricingMode, 'live_egp');

  for (const [pkgKey, [depPrice, srcPrice]] of Object.entries(expected)) {
    const pkg = COMMERCIAL_PACKAGES[pkgKey];
    const dep = resolveModuleDependencies(pkg.modules);
    const matched = matchCommercialPackage(dep.resolvedModules);
    assert.equal(matched.packageKey, pkgKey);
    assert.equal(matched.isExactPackage, true);
    assert.equal(getPackagePrice(pkgKey, 'deployed_only', LANDING_CONFIG), depPrice);
    assert.equal(getPackagePrice(pkgKey, 'full_source', LANDING_CONFIG), srcPrice);
  }
});

test('Q1 industry presets resolve to expected packages', () => {
  for (const ind of INDUSTRY_OPTIONS) {
    const ev = evaluateSelection({ industry: ind.key, modules: ind.defaultModules }, LANDING_CONFIG);
    assert.equal(ev.matchedPackage.packageKey, ind.defaultPackage);
  }
});

test('live EGP selector strictly separates one-time license+setup from optional annual services (and supports quote_only fallback)', () => {
  const est = calculatePricingEstimate(
    {
      modules: COMMERCIAL_PACKAGES.complete_distribution.modules,
      teamSize: 'medium',
      ownership: 'deployed_only',
      services: ['excel_migration', 'training', 'hosting_domain', 'annual_support'],
    },
    LANDING_CONFIG
  );
  assert.equal(est.mode, 'live_egp');
  assert.equal(est.licenseTotal, 45000);
  assert.equal(est.setupServicesTotal, 7500); // 3,500 + 4,000
  assert.equal(est.oneTimeTotal, 52500);
  assert.equal(est.annualOptionalTotal, 18000); // 10,000 medium + 8,000 support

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
  // (12000 + 4000 + 6000) * 2.1 = 46200
  assert.equal(customSrc.licenseTotal, 46200);
  assert.equal(customSrc.oneTimeTotal, 46200);
  assert.equal(customSrc.annualOptionalTotal, 0);

  // Flipping pricing.enabled = false cleanly restores quote_only mode
  const quoteCfg = { ...LANDING_CONFIG, pricing: { ...LANDING_CONFIG.pricing, enabled: false } };
  const qEst = calculatePricingEstimate({ modules: ['sales'], teamSize: 'small', ownership: 'deployed_only', services: [] }, quoteCfg);
  assert.equal(qEst.mode, 'quote_only');
  assert.equal(qEst.oneTimeTotal, null);
});

test('3-year SaaS savings calculator computes accurate EGP savings without per-seat billing', () => {
  const s30 = calculateSaasSavings(30, 'complete_distribution', 'deployed_only', LANDING_CONFIG);
  // 30 users * $25 * 36 months = $27,000 * 50 EGP = 1,350,000 EGP; minus 45,000 = 1,305,000 EGP
  assert.equal(s30.saasTotalUsd, 27000);
  assert.equal(s30.saasTotalEgp, 1350000);
  assert.equal(s30.oneTimeCost, 45000);
  assert.equal(s30.savingsEgp, 1305000);
  assert.equal(s30.savingsPct, 97);

  const s100 = calculateSaasSavings(100, 'complete_distribution', 'full_source', LANDING_CONFIG);
  assert.equal(s100.oneTimeCost, 95000);
  assert.ok(s100.savingsEgp > s30.savingsEgp);
});

test('WhatsApp builder sanitizes phone numbers and URL-encodes all 5 answers + live EGP totals', () => {
  assert.equal(sanitizeWhatsAppNumber('[201XXXXXXXXX]'), '');
  assert.equal(sanitizeWhatsAppNumber('+20 101-234-5678'), '201012345678');

  const cfg = { ...LANDING_CONFIG, whatsappNumber: '+20 101 234 5678' };
  const sampleState = {
    industry: 'pharma_distribution',
    modules: COMMERCIAL_PACKAGES.complete_distribution.modules,
    teamSize: 'medium',
    ownership: 'full_source',
    services: ['excel_migration', 'hosting_domain'],
  };
  const summary = buildQuoteSummaryText(sampleState, cfg);
  assert.match(summary, /توزيع أدوية/);
  assert.match(summary, /التملك الكامل/);
  assert.match(summary, /98,500 ج\.م/); // 95,000 + 3,500
  assert.match(summary, /10,000 ج\.م \/ سنوياً/);

  const url = buildWhatsAppUrl(sampleState, cfg, { companyName: 'شركة الرواد', phone: '01099998888' });
  assert.ok(url.startsWith('https://wa.me/201012345678?text='));
  const decoded = decodeURIComponent(url.split('?text=')[1]);
  assert.match(decoded, /شركة الرواد/);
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
