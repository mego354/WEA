"""
Optional Offline Ed25519 License Manifest Verifier (Stage 7B / P1-09).

For Option A (deployed / vendor-managed) installations:
- Strictly OPTIONAL: when `ERP_LICENSE_MANIFEST_PATH` is unset/blank (default),
  this module operates as a clean no-op with zero overhead and zero phone-home.
- When configured alongside `ERP_LICENSE_PUBLIC_KEY` (base64-encoded 32-byte raw
  Ed25519 public key), cryptographically verifies the signed JSON manifest offline
  binding `company_id`, `allowed_hosts`, `enabled_modules`, and `edition`.
"""

from __future__ import annotations

import base64
import json
import os
from datetime import date
from pathlib import Path
from typing import Any, Dict, FrozenSet, Optional, Tuple

from django.conf import settings


class LicenseValidationError(RuntimeError):
    """Raised when a configured offline license manifest fails cryptographic or policy validation."""


def _canonical_payload_bytes(payload: Dict[str, Any]) -> bytes:
    """Deterministic UTF-8 JSON serialization used for Ed25519 signing and verification."""
    return json.dumps(payload, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def generate_ed25519_keypair() -> Tuple[str, str]:
    """Generate a base64-encoded (private_key_b64, public_key_b64) Ed25519 pair."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv = Ed25519PrivateKey.generate()
    pub = priv.public_key()
    priv_raw = priv.private_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PrivateFormat.Raw,
        encryption_algorithm=serialization.NoEncryption(),
    )
    pub_raw = pub.public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return base64.b64encode(priv_raw).decode('ascii'), base64.b64encode(pub_raw).decode('ascii')


def sign_license_manifest(payload: Dict[str, Any], private_key_b64: str) -> Dict[str, Any]:
    """Sign a license payload dict offline using a base64-encoded 32-byte Ed25519 private key."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv_bytes = base64.b64decode(private_key_b64.strip())
    priv = Ed25519PrivateKey.from_private_bytes(priv_bytes)
    sig = priv.sign(_canonical_payload_bytes(payload))
    return {
        'payload': payload,
        'signature': base64.b64encode(sig).decode('ascii'),
        'algorithm': 'Ed25519',
    }


def verify_license_manifest(
    manifest: Dict[str, Any],
    public_key_b64: str,
    *,
    current_host: Optional[str] = None,
    as_of_date: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Verify an offline Ed25519-signed license manifest dict.
    Returns the verified `payload` dict on success; raises `LicenseValidationError` on any tampering or violation.
    """
    if not isinstance(manifest, dict):
        raise LicenseValidationError("License manifest must be a JSON object.")
    payload = manifest.get('payload')
    signature_b64 = (manifest.get('signature') or '').strip()
    algorithm = (manifest.get('algorithm') or 'Ed25519').strip()
    if algorithm != 'Ed25519':
        raise LicenseValidationError(f"Unsupported license signature algorithm: {algorithm!r}")
    if not isinstance(payload, dict) or not signature_b64:
        raise LicenseValidationError("License manifest missing 'payload' or 'signature'.")

    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    except ImportError as exc:
        raise LicenseValidationError("cryptography library is required to verify signed license manifests.") from exc

    try:
        pub_bytes = base64.b64decode(public_key_b64.strip())
        pub = Ed25519PublicKey.from_public_bytes(pub_bytes)
        sig_bytes = base64.b64decode(signature_b64)
        pub.verify(sig_bytes, _canonical_payload_bytes(payload))
    except InvalidSignature as exc:
        raise LicenseValidationError("Invalid Ed25519 signature: license manifest has been tampered with.") from exc
    except Exception as exc:
        raise LicenseValidationError(f"Failed to verify license manifest signature: {exc}") from exc

    # Required metadata fields
    if not (payload.get('company_id') or '').strip():
        raise LicenseValidationError("License manifest missing 'company_id'.")
    if not isinstance(payload.get('enabled_modules'), list) or not payload['enabled_modules']:
        raise LicenseValidationError("License manifest missing non-empty 'enabled_modules' list.")

    # Optional host binding check
    allowed_hosts = payload.get('allowed_hosts') or []
    if current_host and allowed_hosts:
        norm_host = current_host.split(':', 1)[0].strip().lower()
        norm_allowed = {str(h).strip().lower() for h in allowed_hosts if str(h).strip()}
        if '*' not in norm_allowed and norm_host not in norm_allowed:
            raise LicenseValidationError(f"Host '{norm_host}' is not authorized by the license manifest.")

    # Optional expiration check (perpetual licenses omit expires_at)
    expires_raw = (payload.get('expires_at') or '').strip()
    if expires_raw:
        try:
            exp_date = date.fromisoformat(expires_raw[:10])
        except ValueError as exc:
            raise LicenseValidationError(f"Invalid expires_at date: {expires_raw!r}") from exc
        today = as_of_date or date.today()
        if today > exp_date:
            raise LicenseValidationError(f"License manifest expired on {exp_date.isoformat()}.")

    return payload


def load_active_license_payload(current_host: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """
    If `ERP_LICENSE_MANIFEST_PATH` is configured in Django settings or environment,
    loads and verifies the Ed25519-signed manifest file and returns its payload.
    Returns `None` when unconfigured (clean no-op for standard & Option B installations).
    """
    manifest_path = getattr(settings, 'ERP_LICENSE_MANIFEST_PATH', None)
    if manifest_path is None:
        manifest_path = os.environ.get('ERP_LICENSE_MANIFEST_PATH', '')
    manifest_path = str(manifest_path or '').strip()
    if not manifest_path:
        return None

    pub_key = getattr(settings, 'ERP_LICENSE_PUBLIC_KEY', None)
    if pub_key is None:
        pub_key = os.environ.get('ERP_LICENSE_PUBLIC_KEY', '')
    pub_key = str(pub_key or '').strip()
    if not pub_key:
        raise LicenseValidationError("ERP_LICENSE_MANIFEST_PATH is set but ERP_LICENSE_PUBLIC_KEY is missing.")

    p = Path(manifest_path)
    if not p.exists():
        raise LicenseValidationError(f"Configured license manifest file not found: {p}")

    try:
        raw = json.loads(p.read_text(encoding='utf-8'))
    except Exception as exc:
        raise LicenseValidationError(f"Unable to parse license manifest JSON: {exc}") from exc

    return verify_license_manifest(raw, pub_key, current_host=current_host)


def get_licensed_modules(current_host: Optional[str] = None) -> Optional[FrozenSet[str]]:
    """
    Returns verified enabled module keys (with transitive dependencies resolved) when an
    offline signed license manifest is configured, or `None` when unconfigured.
    """
    payload = load_active_license_payload(current_host=current_host)
    if payload is None:
        return None
    from master_data.module_registry import resolve_enabled_modules_with_dependencies
    return resolve_enabled_modules_with_dependencies(payload['enabled_modules'])
