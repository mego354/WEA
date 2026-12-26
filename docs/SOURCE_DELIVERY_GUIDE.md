# Commercial Release & Delivery Guide (Option A vs Option B)

This platform is sold via **one-time commercial licensing** as independent single-company installations (never multi-tenant SaaS). Two commercial delivery modes are supported cleanly from the same clean-room release packager.

> [!NOTE]
> **Legal Review Reminder:** Have qualified commercial/IP counsel review your customer Software License Agreement, source-code escrow/non-redistribution clauses (Option B), and hosting/SLA addenda (Option A) before signing customer contracts.

---

## 1. Delivery Modes Comparison

| Dimension | Option A — Deployed / Vendor-Managed (No Source Ownership) | Option B — Full Source Code Delivery |
|---|---|---|
| **Target Customer** | Companies buying an operational ERP/CRM with optional hosting, domain, and support | Enterprise buyers acquiring full source code rights under an agreed license |
| **Delivery Artifact** | Clean-room deployment bundle (`--mode option-a`) deployed to an isolated customer VPS/cloud host | Clean-room, history-free source archive (`--mode option-b`, zero `.git/`) + full test suite + technical docs |
| **Module Enforcement** | `ENABLED_MODULES` in `.env` and/or optional offline Ed25519-signed `license.json` (`master_data/license_service.py`) — zero phone-home | Configurable `ModuleEntitlement` singleton (or `.env` lock if customer wants fixed modules) |
| **Data Ownership** | 100% isolated customer DB & media; customer receives full SQL/media backups on demand | 100% isolated customer DB, media, and infrastructure |
| **Upgrades** | Vendor runs `scripts/upgrade_instance.sh` on customer VPS | Customer or vendor applies clean release drop & runs `scripts/upgrade_instance.sh` |

---

## 2. Building a Verified Clean-Room Customer Release

Always generate customer archives via `scripts/build_customer_release.py` — **never** zip the working Git repository directly.

```bash
# Option A — Deployment bundle
python scripts/build_customer_release.py --mode option-a --version 1.0.0 --output dist/

# Option B — Clean-room full source delivery
python scripts/build_customer_release.py --mode option-b --version 1.0.0 --output dist/
```

The builder automatically:
1. Copies only allowlisted application code, migrations, compiled `static/css/app.min.css`, bundled fonts/vendor assets, deployment configs, and clean commercial docs (strictly excluding `.git/`, `.env`, `media/`, `*.xlsx`, `backups/`, `logs/`, `secrets/`, `node_modules/`, `AGENTS.md`, `docs/productization-audit/`, and internal operational scripts).
2. Runs `scripts/verify_clean_release.py --target <staged_dir> --mode <mode>` to guarantee **zero** forbidden paths, **zero** residual private PII/legal tokens, and **zero** external runtime CDNs.
3. Aborts immediately with a non-zero exit code if any leak is detected; otherwise produces a clean `.zip` and `.tar.gz` archive with SHA-256 checksums.

---

## 3. Optional Offline Ed25519 License Manifest (Option A)

For Option A deployments where module entitlements and bound hostnames should be cryptographically verified offline (with zero internet phone-home):

1. Generate an Ed25519 keypair offline (keep the private key strictly in vendor custody; never place it on customer servers).
2. Sign a JSON manifest containing:
   ```json
   {
     "company_id": "acme-dist-001",
     "edition": "complete_distribution",
     "allowed_hosts": ["erp.acme.example"],
     "enabled_modules": ["core", "contacts", "activities", "catalog", "inventory", "sales", "purchases", "treasury", "accounting", "reports"],
     "issued_at": "2026-12-26"
   }
   ```
3. Configure `.env` on the customer server:
   ```env
   ERP_LICENSE_MANIFEST_PATH=/etc/erp/license.json
   ERP_LICENSE_PUBLIC_KEY=<base64-encoded-32-byte-ed25519-public-key>
   ```
4. When configured, `master_data/license_service.py` verifies the Ed25519 signature at load time and enforces `enabled_modules` through `master_data/module_registry.py`. When unset (default for Option B and local dev/tests), the verifier acts as a clean no-op.
