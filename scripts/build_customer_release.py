#!/usr/bin/env python3
"""
Clean-Room Customer Release Builder (Stage 7B / P1-09).

Exports a history-free (zero `.git/`), leak-verified release directory and archives
(`.zip` + `.tar.gz` + `.sha256`) for either:
  - `option-a`: Deployed / vendor-managed bundle (excludes automated test files)
  - `option-b`: Clean-room full commercial source code delivery (includes full test suite & commercial docs)

Automatically runs `scripts/verify_clean_release.py` before archiving and aborts on any finding.

Usage:
    python scripts/build_customer_release.py --mode option-b --version 1.0.0 --output dist/
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

EXCLUDED_TOP_LEVEL = frozenset({
    '.git',
    '.github',
    '.vscode',
    '.idea',
    '.venv',
    'venv',
    'env',
    'media',
    'backups',
    'logs',
    'secrets',
    'node_modules',
    'dist',
    'build',
    'scratch',
    'migration',
    'demo_workspace',
    'marketing',
    'staticfiles',
    'wea data',
    'AGENTS.md',
    'FINAL_RELEASE_READINESS_REPORT.md',
    'db.sqlite3',
    '.env',
    '.env.local.example',
    '.env.production.example',
    'env.txt',
    '.my.cnf',
})

EXCLUDED_RELATIVE_PATHS = frozenset({
    'docs/productization-audit',
    'docs/DATABASE_HANDLING.md',
    'docs/DEPLOYMENT_CHECKLIST.md',
    'docs/PRODUCTION_DEPLOYMENT_AND_LOCAL_DB_SYNC.md',
    'docs/WEA_DATA_RESET_AND_REIMPORT_GUIDE.md',
    'scripts/pa_safe_deploy.sh',
    'scripts/pa_daily_backup.sh',
    'scripts/local_refresh_from_prod.ps1',
    'scripts/local_backup.ps1',
    'master_data/wea_data',
    'reports/wea',
})

EXCLUDED_DIR_NAMES = frozenset({
    '__pycache__',
    '.pytest_cache',
    '.git',
    'node_modules',
})

EXCLUDED_FILE_SUFFIXES = ('.pyc', '.pyo', '.pyd', '.xlsx', '.xls', '.sqlite3', '.log', '.sql', '.gz', '.sha256')


def _is_test_file(rel_posix: str, filename: str) -> bool:
    if filename == 'tests.py' or filename.startswith('tests_') or filename.startswith('test_'):
        return True
    parts = rel_posix.split('/')
    return 'tests' in parts


def _should_exclude(rel_posix: str, name: str, is_dir: bool, mode: str) -> bool:
    top = rel_posix.split('/', 1)[0]
    if top in EXCLUDED_TOP_LEVEL:
        return True
    if rel_posix in EXCLUDED_RELATIVE_PATHS:
        return True
    if is_dir and name in EXCLUDED_DIR_NAMES:
        return True
    if not is_dir:
        lower = name.lower()
        if any(lower.endswith(suf) for suf in EXCLUDED_FILE_SUFFIXES):
            return True
        if name == '.env' or (name.startswith('.env.') and not name.endswith('.example')):
            return True
        if mode == 'option-a' and _is_test_file(rel_posix, name):
            return True
    return False


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda: fh.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def build_release(mode: str, version: str, output_dir: Path, keep_staged: bool = True) -> dict:
    output_dir = output_dir.resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    clean_ver = (version or '1.0.0').lstrip('vV') or '1.0.0'
    release_name = f"erp-crm-{mode}-v{clean_ver}"
    staged_dir = output_dir / release_name
    if staged_dir.exists():
        shutil.rmtree(staged_dir)
    staged_dir.mkdir(parents=True)

    copied_files = 0
    for root, dirs, files in os.walk(REPO_ROOT):
        root_path = Path(root)
        rel_root = root_path.relative_to(REPO_ROOT)

        kept_dirs = []
        for d in dirs:
            rel_d = (rel_root / d).as_posix() if str(rel_root) != '.' else d
            if not _should_exclude(rel_d, d, is_dir=True, mode=mode):
                kept_dirs.append(d)
        dirs[:] = kept_dirs

        for fname in files:
            rel_f = (rel_root / fname).as_posix() if str(rel_root) != '.' else fname
            if _should_exclude(rel_f, fname, is_dir=False, mode=mode):
                continue
            src = root_path / fname
            dst = staged_dir / rel_f
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            copied_files += 1

    # Mandatory zero-leak verification BEFORE creating archives
    verifier = REPO_ROOT / 'scripts' / 'verify_clean_release.py'
    res = subprocess.run(
        [sys.executable, str(verifier), '--target', str(staged_dir), '--mode', mode],
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        shutil.rmtree(staged_dir, ignore_errors=True)
        raise RuntimeError(
            f"Zero-leak verification failed for {release_name}:\n{res.stdout}\n{res.stderr}"
        )

    zip_path = output_dir / f"{release_name}.zip"
    tar_path = output_dir / f"{release_name}.tar.gz"
    for p in (zip_path, tar_path):
        if p.exists():
            p.unlink()

    with zipfile.ZipFile(zip_path, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(staged_dir.rglob('*')):
            if file_path.is_file():
                arcname = f"{release_name}/{file_path.relative_to(staged_dir).as_posix()}"
                zf.write(file_path, arcname)

    with tarfile.open(tar_path, 'w:gz') as tf:
        tf.add(staged_dir, arcname=release_name)

    sha_path = output_dir / f"{release_name}.sha256"
    sha_lines = [
        f"{_sha256_file(zip_path)}  {zip_path.name}",
        f"{_sha256_file(tar_path)}  {tar_path.name}",
    ]
    sha_path.write_text('\n'.join(sha_lines) + '\n', encoding='utf-8')

    if not keep_staged:
        shutil.rmtree(staged_dir, ignore_errors=True)

    return {
        'release_name': release_name,
        'mode': mode,
        'copied_files': copied_files,
        'staged_dir': staged_dir if keep_staged else None,
        'zip_path': zip_path,
        'tar_path': tar_path,
        'sha_path': sha_path,
        'verify_stdout': res.stdout.strip(),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Build a clean-room, leak-verified customer release.')
    parser.add_argument('--mode', choices=('option-a', 'option-b'), required=True, help='Delivery mode.')
    parser.add_argument('--version', default='1.0.0', help='Semantic release version (default: 1.0.0).')
    parser.add_argument('--output', default='dist', help='Output directory (default: dist/).')
    parser.add_argument('--no-keep-staged', action='store_true', help='Remove staged directory after archiving.')
    args = parser.parse_args(argv)

    try:
        result = build_release(
            mode=args.mode,
            version=args.version,
            output_dir=Path(args.output),
            keep_staged=not args.no_keep_staged,
        )
    except Exception as exc:
        print(f"RELEASE BUILD ABORTED: {exc}", file=sys.stderr)
        return 1

    print(result['verify_stdout'])
    print(f"Built {result['release_name']} ({result['copied_files']} files):")
    print(f"  ZIP:    {result['zip_path']}")
    print(f"  TAR.GZ: {result['tar_path']}")
    print(f"  SHA256: {result['sha_path']}")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
