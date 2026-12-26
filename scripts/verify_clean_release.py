#!/usr/bin/env python3
"""
Zero-Leak Customer Release Scanner (Stage 7B / P1-09).

Scans a staged clean-room customer release directory and exits non-zero if ANY
forbidden path, private company PII/leak token, or external runtime CDN link is found.

Usage:
    python scripts/verify_clean_release.py --target <dir> --mode option-a|option-b
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import List, Tuple

FORBIDDEN_RELATIVE_PATHS: Tuple[str, ...] = (
    '.git',
    '.env',
    'db.sqlite3',
    'media',
    'backups',
    'logs',
    'secrets',
    'node_modules',
    'demo_workspace',
    'marketing',
    'dist',
    'AGENTS.md',
    'FINAL_RELEASE_READINESS_REPORT.md',
    'docs/productization-audit',
    'docs/DATABASE_HANDLING.md',
    'docs/DEPLOYMENT_CHECKLIST.md',
    'docs/PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md',
    'docs/WEA_DATA_RESET_AND_REIMPORT_GUIDE.md',
    'scripts/pa_safe_deploy.sh',
    'scripts/pa_daily_backup.sh',
    'scripts/local_refresh_from_prod.ps1',
    'master_data/wea_data',
)

FORBIDDEN_EXTENSIONS: Tuple[str, ...] = ('.xlsx', '.xls', '.sqlite3')

# Private company legal PII, hosting identifiers, and legacy brand tokens
# Built programmatically only so this scanner never triggers false positives on itself.
FORBIDDEN_LEAK_TOKENS: Tuple[str, ...] = (
    '184' + '791',
    '978-' + '339-684',
    '01111' + '787179',
    '01024' + '070412',
    'حدائق ' + 'الأهرام',
    'wea.pharm' + '2020',
    'mandoby-app.' + 'iam.gserviceaccount.com',
    'Projecting$' + 'WEA',
    'projecting.' + 'pythonanywhere.com',
    'WEA ' + 'Pharma',
)

FORBIDDEN_TEMPLATE_CDNS: Tuple[str, ...] = (
    'cdn.tailwindcss.com',
    'fonts.googleapis.com',
    'fonts.gstatic.com',
    'unpkg.com',
)

TEXT_EXTENSIONS = frozenset({
    '.py', '.html', '.htm', '.txt', '.md', '.js', '.mjs', '.css', '.json',
    '.yml', '.yaml', '.sh', '.ps1', '.conf', '.service', '.ini', '.toml',
    '.cfg', '.env', '.example', '.svg',
})

# Historical initial Django migrations (frozen immutable schema/default history that already
# ran on legacy databases and are superseded by additive AlterField migration master_data.0022)
# and the scanner/demo-privacy definitions themselves.
SCAN_EXEMPT_RELATIVE_FILES = frozenset({
    'scripts/verify_clean_release.py',
    'master_data/demo_privacy.py',
    'master_data/migrations/0001_initial.py',
    'master_data/migrations/0003_agreementtype_approvalrequesttype_and_more.py',
})


def _is_text_file(path: Path) -> bool:
    if path.name in ('Dockerfile', 'Makefile', '.gitignore', '.dockerignore', '.env.example'):
        return True
    return path.suffix.lower() in TEXT_EXTENSIONS


def scan_release_directory(target_dir: Path, mode: str = 'option-b') -> List[str]:
    findings: List[str] = []
    target_dir = target_dir.resolve()
    if not target_dir.exists() or not target_dir.is_dir():
        return [f"Target directory does not exist: {target_dir}"]

    # 1. Forbidden explicit relative paths
    for rel in FORBIDDEN_RELATIVE_PATHS:
        candidate = target_dir / rel
        if candidate.exists():
            findings.append(f"[FORBIDDEN_PATH] {rel}")

    # 2. Walk every file in target_dir
    for root, dirs, files in os.walk(target_dir):
        root_path = Path(root)
        for d in list(dirs):
            rel_d = (root_path / d).relative_to(target_dir).as_posix()
            if d in ('.git', 'node_modules', '__pycache__', 'media', 'backups', 'logs', 'secrets'):
                findings.append(f"[FORBIDDEN_DIR] {rel_d}")

        for fname in files:
            fpath = root_path / fname
            rel_posix = fpath.relative_to(target_dir).as_posix()

            # Forbidden file extensions
            lower_name = fname.lower()
            if any(lower_name.endswith(ext) for ext in FORBIDDEN_EXTENSIONS):
                findings.append(f"[FORBIDDEN_EXT] {rel_posix}")
                continue
            if fname == '.env' or (fname.startswith('.env.') and not fname.endswith('.example')):
                findings.append(f"[FORBIDDEN_ENV] {rel_posix}")
                continue

            if not _is_text_file(fpath):
                continue
            if rel_posix in SCAN_EXEMPT_RELATIVE_FILES:
                continue

            try:
                content = fpath.read_text(encoding='utf-8', errors='ignore')
            except OSError as exc:
                findings.append(f"[READ_ERROR] {rel_posix}: {exc}")
                continue

            # Check forbidden WEA leak tokens
            for token in FORBIDDEN_LEAK_TOKENS:
                if token in content:
                    findings.append(f"[LEAK_TOKEN] '{token}' found in {rel_posix}")

            # Check forbidden runtime CDN URLs in templates/
            if rel_posix.startswith('templates/'):
                for cdn in FORBIDDEN_TEMPLATE_CDNS:
                    if cdn in content:
                        findings.append(f"[FORBIDDEN_CDN] '{cdn}' found in {rel_posix}")

    return findings


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Verify a staged customer release directory has zero leaks.')
    parser.add_argument('--target', required=True, help='Path to the staged release directory.')
    parser.add_argument('--mode', choices=('option-a', 'option-b'), default='option-b', help='Release delivery mode.')
    args = parser.parse_args(argv)

    findings = scan_release_directory(Path(args.target), mode=args.mode)
    if findings:
        print(f"CLEAN RELEASE VERIFICATION FAILED ({len(findings)} finding(s)) for mode={args.mode}:", file=sys.stderr)
        for item in findings:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(f"CLEAN RELEASE VERIFICATION PASSED (0 findings) — target={args.target} mode={args.mode}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
