"""
Cloudflare R2 S3-compatible Django Storage Backend.
- Reads configuration exclusively from Django settings (environment variables).
- Never logs or exposes credentials.
- Enforces explicit timeouts, bounded retries, Content-MD5 integrity checks, post-upload
  verification (head_object ContentLength), and strict 404-only missing-object handling.
- Defaults private business attachment keys to short-lived presigned URLs.
"""

import base64
import hashlib
import logging
import mimetypes
from urllib.parse import quote, urljoin

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import Storage
from django.utils.deconstruct import deconstructible

logger = logging.getLogger(__name__)

PRIVATE_KEY_PREFIXES = (
    'attachments/',
    'contacts/attachments/',
    'purchase_orders/attachments/',
    'visits/',
    'avatars/',
    'hr/documents/',
    'hr/photos/',
)


class R2StorageError(IOError):
    """Raised when Cloudflare R2 is unreachable, misconfigured, or fails upload verification."""


@deconstructible
class CloudflareR2Storage(Storage):
    """Hardened Django Storage backend for Cloudflare R2 using boto3 S3v4."""

    def __init__(self):
        self.bucket_name = getattr(settings, 'CLOUDFLARE_R2_BUCKET_NAME', '')
        self.endpoint_url = getattr(settings, 'CLOUDFLARE_R2_ENDPOINT_URL', '')
        self.custom_domain = getattr(settings, 'CLOUDFLARE_R2_CUSTOM_DOMAIN', '').rstrip('/')
        self._client = None

    @property
    def client(self):
        if self._client is None:
            import boto3
            from botocore.config import Config

            self._client = boto3.client(
                's3',
                endpoint_url=self.endpoint_url,
                aws_access_key_id=getattr(settings, 'CLOUDFLARE_R2_ACCESS_KEY', ''),
                aws_secret_access_key=getattr(settings, 'CLOUDFLARE_R2_SECRET_KEY', ''),
                region_name='auto',
                config=Config(
                    signature_version='s3v4',
                    s3={'addressing_style': 'path'},
                    connect_timeout=int(getattr(settings, 'CLOUDFLARE_R2_CONNECT_TIMEOUT', 10)),
                    read_timeout=int(getattr(settings, 'CLOUDFLARE_R2_READ_TIMEOUT', 30)),
                    retries={'max_attempts': 3, 'mode': 'standard'},
                ),
            )
        return self._client

    def _normalize_name(self, name):
        cleaned = str(name or '').lstrip('/').replace('\\', '/')
        parts = [p for p in cleaned.split('/') if p]
        if any(p == '..' for p in parts):
            raise ValueError("Invalid storage key containing path traversal segment.")
        return '/'.join(parts)

    def _is_not_found_error(self, exc) -> bool:
        response = getattr(exc, 'response', None)
        if isinstance(response, dict):
            code = str(response.get('Error', {}).get('Code', '')).strip()
            http_status = response.get('ResponseMetadata', {}).get('HTTPStatusCode')
            if http_status == 404 or code in ('404', 'NoSuchKey', 'NotFound'):
                return True
        return False

    def _is_private_key(self, key: str) -> bool:
        return any(key.startswith(prefix) for prefix in PRIVATE_KEY_PREFIXES)

    def check_connection(self) -> bool:
        """Verifies bucket reachability via head_bucket without exposing credentials."""
        try:
            self.client.head_bucket(Bucket=self.bucket_name)
            return True
        except Exception as exc:
            raise R2StorageError(f"Cloudflare R2 bucket health check failed ({type(exc).__name__}).") from exc

    def _open(self, name, mode='rb'):
        key = self._normalize_name(name)
        try:
            resp = self.client.get_object(Bucket=self.bucket_name, Key=key)
            body = resp['Body']
            # Wrap StreamingBody when reading sequentially; fall back to ContentFile if bytes
            data = body.read()
            return ContentFile(data, name=key)
        except Exception as exc:
            if self._is_not_found_error(exc):
                raise FileNotFoundError(f"Object not found in Cloudflare R2: {key}") from exc
            logger.error("[CloudflareR2Storage] _open failed for key=%s: %s", key, type(exc).__name__)
            raise R2StorageError(f"تعذر قراءة الملف من Cloudflare R2 ({type(exc).__name__}).") from exc

    def _save(self, name, content):
        key = self._normalize_name(name)
        if not key:
            raise ValueError("Storage key cannot be empty.")
        if hasattr(content, 'seek'):
            content.seek(0)
        body = content.read()
        expected_len = len(body)
        if expected_len == 0:
            raise ValueError("Cannot upload an empty file to Cloudflare R2.")

        content_type = getattr(content, 'content_type', None)
        if not content_type:
            content_type, _ = mimetypes.guess_type(key)

        md5_b64 = base64.b64encode(hashlib.md5(body).digest()).decode('ascii')
        sha256_hex = hashlib.sha256(body).hexdigest()

        cache_control = 'private, no-store' if self._is_private_key(key) else 'public, max-age=86400'
        try:
            self.client.put_object(
                Bucket=self.bucket_name,
                Key=key,
                Body=body,
                ContentType=content_type or 'application/octet-stream',
                ContentMD5=md5_b64,
                CacheControl=cache_control,
                Metadata={'sha256': sha256_hex},
            )
            # Post-upload verification: confirm object exists in R2 with matching ContentLength
            head = self.client.head_object(Bucket=self.bucket_name, Key=key)
            stored_len = int(head.get('ContentLength', -1))
            if stored_len != expected_len:
                raise R2StorageError(
                    f"Upload verification mismatch for {key}: expected {expected_len} bytes, got {stored_len}."
                )
        except R2StorageError:
            raise
        except Exception as exc:
            logger.error("[CloudflareR2Storage] _save failed for key=%s: %s", key, type(exc).__name__)
            raise R2StorageError(f"فشل رفع الملف إلى Cloudflare R2 ({type(exc).__name__}).") from exc

        return key

    def delete(self, name):
        key = self._normalize_name(name)
        if not key:
            return
        try:
            self.client.delete_object(Bucket=self.bucket_name, Key=key)
        except Exception as exc:
            logger.error("[CloudflareR2Storage] delete failed for key=%s: %s", key, type(exc).__name__)
            raise R2StorageError(f"فشل حذف الملف من Cloudflare R2 ({type(exc).__name__}).") from exc

    def exists(self, name):
        key = self._normalize_name(name)
        if not key:
            return False
        try:
            self.client.head_object(Bucket=self.bucket_name, Key=key)
            return True
        except Exception as exc:
            if self._is_not_found_error(exc):
                return False
            logger.error("[CloudflareR2Storage] exists() failed for key=%s: %s", key, type(exc).__name__)
            raise R2StorageError(f"تعذر التحقق من وجود الملف في Cloudflare R2 ({type(exc).__name__}).") from exc

    def head_metadata(self, name):
        """Returns head_object metadata dict (ContentLength, ETag, Metadata) or None if 404."""
        key = self._normalize_name(name)
        if not key:
            return None
        try:
            return self.client.head_object(Bucket=self.bucket_name, Key=key)
        except Exception as exc:
            if self._is_not_found_error(exc):
                return None
            raise R2StorageError(f"تعذر قراءة بيانات الملف من Cloudflare R2 ({type(exc).__name__}).") from exc

    def size(self, name):
        key = self._normalize_name(name)
        head = self.head_metadata(key)
        if head is None:
            raise FileNotFoundError(f"Object not found in Cloudflare R2: {key}")
        return int(head.get('ContentLength', 0))

    def url(self, name, expires_in=300, force_presigned=False, download_filename=None):
        key = self._normalize_name(name)
        must_presign = force_presigned or self._is_private_key(key) or bool(download_filename)
        if self.custom_domain and not must_presign:
            base = self.custom_domain if self.custom_domain.startswith(('http://', 'https://')) else f'https://{self.custom_domain}'
            return urljoin(f'{base}/', quote(key, safe='/'))
        params = {'Bucket': self.bucket_name, 'Key': key}
        if download_filename:
            safe_name = str(download_filename).replace('"', '').replace('\r', '').replace('\n', '')
            params['ResponseContentDisposition'] = f'attachment; filename="{safe_name}"; filename*=UTF-8\'\'{quote(safe_name)}'
        try:
            return self.client.generate_presigned_url(
                'get_object',
                Params=params,
                ExpiresIn=int(expires_in),
            )
        except Exception as exc:
            logger.error("[CloudflareR2Storage] presigned URL generation failed for key=%s: %s", key, type(exc).__name__)
            raise R2StorageError(f"تعذر إنشاء رابط مؤقت للملف من Cloudflare R2 ({type(exc).__name__}).") from exc
