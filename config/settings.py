from pathlib import Path
import logging
import os

import sys as _sys

BASE_DIR = Path(__file__).resolve().parent.parent
_IS_TEST_RUN = len(_sys.argv) >= 2 and _sys.argv[1] == 'test'


def _load_dotenv_file(env_path: Path) -> None:
    """Lightweight .env loader (real environment variables always take precedence)."""
    if not env_path.is_file():
        return
    try:
        with env_path.open('r', encoding='utf-8') as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
                    value = value[1:-1]
                if key:
                    os.environ.setdefault(key, value)
    except Exception:
        pass


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


_load_dotenv_file(BASE_DIR / '.env')

# Explicit environment selector: 'local', 'demo', or 'production'
# On the dedicated live-demo branch, DJANGO_ENV defaults to 'demo' (SQLite + Landing Page + 1-Click Role Switcher).
DJANGO_ENV = os.getenv('DJANGO_ENV', 'demo').strip().lower()
if DJANGO_ENV not in ('local', 'demo', 'production'):
    raise RuntimeError(f"Invalid DJANGO_ENV={DJANGO_ENV!r}. Expected 'local', 'demo', or 'production'.")
IS_PRODUCTION = DJANGO_ENV == 'production'
IS_DEMO = DJANGO_ENV == 'demo'
# Live demo defaults to DEMO_MODE=True; Django test runner defaults to False unless DEMO_MODE=1
# so the full commercial regression suite runs unblocked while demo tests opt in via @override_settings(DEMO_MODE=True).
DEMO_MODE = _env_bool('DEMO_MODE', default=(IS_DEMO and not _IS_TEST_RUN))

SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', 'django-insecure-local-dev-change-me-in-production')

# Local defaults to DEBUG=True; Production and public Demo default to DEBUG=False.
DEBUG = _env_bool('DEBUG', default=(DJANGO_ENV == 'local'))

_allowed_hosts_env = os.getenv('ALLOWED_HOSTS', '').strip()
if _allowed_hosts_env:
    ALLOWED_HOSTS = [h.strip() for h in _allowed_hosts_env.split(',') if h.strip()]
else:
    if IS_PRODUCTION:
        raise RuntimeError(
            "ALLOWED_HOSTS must be explicitly configured in .env when DJANGO_ENV=production."
        )
    elif IS_DEMO:
        ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]', '.pythonanywhere.com']
    else:
        ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]', '*'] if DEBUG else ['localhost', '127.0.0.1']

if IS_PRODUCTION and '*' in ALLOWED_HOSTS:
    raise RuntimeError("ALLOWED_HOSTS cannot contain wildcard '*' when DJANGO_ENV=production.")

_csrf_trusted_env = os.getenv('CSRF_TRUSTED_ORIGINS', '').strip()
if _csrf_trusted_env:
    CSRF_TRUSTED_ORIGINS = [o.strip() for o in _csrf_trusted_env.split(',') if o.strip()]
elif IS_DEMO:
    CSRF_TRUSTED_ORIGINS = [
        'https://*.pythonanywhere.com',
        'http://127.0.0.1:8000',
        'http://127.0.0.1:8010',
        'http://localhost:8000',
        'http://localhost:8010',
    ]
elif IS_PRODUCTION:
    CSRF_TRUSTED_ORIGINS = []

if IS_PRODUCTION and SECRET_KEY.startswith('django-insecure-'):
    raise RuntimeError("DJANGO_SECRET_KEY must be set to a secure value in production.")
elif not IS_DEMO and not DEBUG and SECRET_KEY.startswith('django-insecure-'):
    raise RuntimeError("DJANGO_SECRET_KEY must be set to a secure value in production or when DEBUG is False.")

# Custom User Model
AUTH_USER_MODEL = 'accounts.User'

# Application definition
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
    'django.contrib.humanize',
    # Enterprise ERP Modular Apps
    'accounts.apps.AccountsConfig',
    'master_data.apps.MasterDataConfig',
    'contacts.apps.ContactsConfig',
    'catalog.apps.CatalogConfig',
    'inventory.apps.InventoryConfig',
    'purchases.apps.PurchasesConfig',
    'treasury.apps.TreasuryConfig',
    'sales.apps.SalesConfig',
    'activities.apps.ActivitiesConfig',
    'reports.apps.ReportsConfig',
    'notifications.apps.NotificationsConfig',
    'accounting.apps.AccountingConfig',
    'hr.apps.HrConfig',
]

MIDDLEWARE = [
    'django.middleware.gzip.GZipMiddleware',
    'django.middleware.security.SecurityMiddleware',
    'django.contrib.sessions.middleware.SessionMiddleware',
    'django.middleware.common.CommonMiddleware',
    'django.middleware.csrf.CsrfViewMiddleware',
    'django.contrib.auth.middleware.AuthenticationMiddleware',
    'accounts.middleware.CurrentRequestMiddleware',
    'master_data.middleware.ModuleEntitlementMiddleware',
    'django.contrib.messages.middleware.MessageMiddleware',
    'master_data.middleware.DemoSafetyMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

# Optional environment-level commercial module lock (comma-separated module keys).
# When non-empty, overrides DB ModuleEntitlement flags read-only across the installation.
ENABLED_MODULES = os.getenv('ENABLED_MODULES', '').strip()

ROOT_URLCONF = 'config.urls'

TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
        'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.debug',
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
                'master_data.context_processors.company_context',
            ],
            'builtins': [
                'master_data.templatetags.erp_tags',
            ],
        },
    },
]

WSGI_APPLICATION = 'config.wsgi.application'

# Database (Switchable between MySQL and SQLite via DB_ENGINE; Demo always defaults to isolated SQLite)
_default_db_engine = 'sqlite' if IS_DEMO else ('mysql' if (IS_PRODUCTION or os.getenv('DB_NAME') or os.getenv('DB_USER')) else 'sqlite')
DB_ENGINE = os.getenv('DB_ENGINE', _default_db_engine).strip().lower()
if DB_ENGINE not in ('mysql', 'sqlite'):
    raise RuntimeError(f"Invalid DB_ENGINE={DB_ENGINE!r}. Expected 'mysql' or 'sqlite'.")

if IS_PRODUCTION and DB_ENGINE == 'sqlite':
    raise RuntimeError(
        "SAFETY BLOCK: DJANGO_ENV=production cannot use DB_ENGINE=sqlite. "
        "Configure MySQL (DB_ENGINE=mysql) for production."
    )

PRODUCTION_MYSQL_HOST_MARKER = 'pythonanywhere-services.com'
_prod_markers_env = os.getenv('PROD_DB_HOST_MARKERS', PRODUCTION_MYSQL_HOST_MARKER).strip()
PROD_DB_HOST_MARKERS = tuple(
    m.strip().lower() for m in _prod_markers_env.split(',') if m.strip()
)

if DB_ENGINE == 'mysql':
    DB_HOST = os.getenv('DB_HOST', '127.0.0.1').strip()
    DB_PORT = os.getenv('DB_PORT', '3306').strip()
    DB_NAME = os.getenv('DB_NAME', '' if IS_PRODUCTION else 'erp_local').strip()
    DB_USER = os.getenv('DB_USER', '' if IS_PRODUCTION else 'erp_local').strip()
    DB_PASSWORD = os.getenv('DB_PASSWORD', '')

    if not IS_PRODUCTION and any(marker in DB_HOST.lower() for marker in PROD_DB_HOST_MARKERS):
        if not _env_bool('ALLOW_REMOTE_PROD_DB', False):
            raise RuntimeError(
                "SAFETY BLOCK: DJANGO_ENV=local cannot connect to a protected production MySQL host "
                f"({DB_HOST}). Use local MySQL (127.0.0.1) or set ALLOW_REMOTE_PROD_DB=1 deliberately."
            )

    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.mysql',
            'NAME': DB_NAME,
            'USER': DB_USER,
            'PASSWORD': DB_PASSWORD,
            'HOST': DB_HOST,
            'PORT': DB_PORT,
            'CONN_MAX_AGE': int(os.getenv('DB_CONN_MAX_AGE', '240' if IS_PRODUCTION else '60')),
            'CONN_HEALTH_CHECKS': True,
            'OPTIONS': {
                'charset': 'utf8mb4',
                'init_command': "SET sql_mode='STRICT_TRANS_TABLES'",
                'connect_timeout': int(os.getenv('DB_CONNECT_TIMEOUT', '10')),
            },
            'TEST': {
                'CHARSET': 'utf8mb4',
                'COLLATION': 'utf8mb4_unicode_ci',
            },
        }
    }
    # MySQL 8.0+ / MariaDB 10.6+ InnoDB DYNAMIC row format supports 3072-byte index keys (768 utf8mb4 chars).
    SILENCED_SYSTEM_CHECKS = ['mysql.W003']
else:
    _sqlite_path_raw = os.getenv('SQLITE_DB_PATH', '').strip()
    if _sqlite_path_raw == ':memory:':
        _sqlite_path = ':memory:'
    else:
        _default_sqlite_file = (BASE_DIR / 'demo_data' / 'demo.sqlite3') if IS_DEMO else (BASE_DIR / 'db.sqlite3')
        _sqlite_path = Path(_sqlite_path_raw) if _sqlite_path_raw else _default_sqlite_file
        if not _sqlite_path.is_absolute():
            _sqlite_path = (BASE_DIR / _sqlite_path).resolve()
        try:
            _sqlite_path.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': _sqlite_path,
            'OPTIONS': {
                'timeout': 20,
            },
        }
    }

# Backup directory (env-configurable; defaults to local git-ignored backups/db)
_default_backup_dir = str(BASE_DIR / 'backups' / 'db')
DB_BACKUP_DIR = Path(os.getenv('DB_BACKUP_DIR', _default_backup_dir).strip())
if not DB_BACKUP_DIR.is_absolute():
    DB_BACKUP_DIR = (BASE_DIR / DB_BACKUP_DIR).resolve()

# Cache backend (env-driven: REDIS_URL -> RedisCache; CACHE_BACKEND=db -> DatabaseCache; default -> LocMemCache)
REDIS_URL = os.getenv('REDIS_URL', '').strip()
CACHE_BACKEND_MODE = os.getenv('CACHE_BACKEND', '').strip().lower()
if REDIS_URL:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.redis.RedisCache',
            'LOCATION': REDIS_URL,
        }
    }
elif CACHE_BACKEND_MODE == 'db':
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.db.DatabaseCache',
            'LOCATION': os.getenv('CACHE_DB_TABLE', 'erp_cache_table').strip(),
        }
    }
else:
    CACHES = {
        'default': {
            'BACKEND': 'django.core.cache.backends.locmem.LocMemCache',
            'LOCATION': 'erp-default-cache',
        }
    }

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 6}},
]

# Internationalization
LANGUAGE_CODE = os.getenv('LANGUAGE_CODE', 'ar').strip() or 'ar'
TIME_ZONE = os.getenv('TIME_ZONE', 'Africa/Cairo').strip() or 'Africa/Cairo'
USE_I18N = True
USE_TZ = True
FORMAT_MODULE_PATH = ['config.formats']
USE_THOUSAND_SEPARATOR = False

# Static & Media
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
_LANDING_PAGE_DIR = BASE_DIR / 'marketing' / 'landing-page'
if _LANDING_PAGE_DIR.is_dir():
    STATICFILES_DIRS.append(('landing', _LANDING_PAGE_DIR))
STATIC_ROOT = Path(os.getenv('STATIC_ROOT', str(BASE_DIR / 'staticfiles')).strip())
if not STATIC_ROOT.is_absolute():
    STATIC_ROOT = (BASE_DIR / STATIC_ROOT).resolve()

MEDIA_URL = '/media/'
_media_root_raw = os.getenv('MEDIA_ROOT', '').strip()
_default_media_root = (BASE_DIR / 'demo_data' / 'media') if IS_DEMO else (BASE_DIR / 'media')
MEDIA_ROOT = Path(_media_root_raw) if _media_root_raw else _default_media_root
if not MEDIA_ROOT.is_absolute():
    MEDIA_ROOT = (BASE_DIR / MEDIA_ROOT).resolve()
MEDIA_MAX_UPLOAD_SIZE_MB = int(os.getenv('MEDIA_MAX_UPLOAD_SIZE_MB', '10'))
DEMO_MAX_UPLOAD_SIZE_MB = int(os.getenv('DEMO_MAX_UPLOAD_SIZE_MB', '2'))
NGINX_INTERNAL_MEDIA_PREFIX = os.getenv('NGINX_INTERNAL_MEDIA_PREFIX', '').strip()

# Media Storage Configuration (Portable: r2 / r2_strict / s3 / local_protected / local_dev)
CLOUDFLARE_R2_ACCESS_KEY = os.getenv('CLOUDFLARE_R2_ACCESS_KEY', '').strip()
CLOUDFLARE_R2_SECRET_KEY = os.getenv('CLOUDFLARE_R2_SECRET_KEY', '').strip()
CLOUDFLARE_R2_BUCKET_NAME = os.getenv('CLOUDFLARE_R2_BUCKET_NAME', '').strip()
CLOUDFLARE_R2_ENDPOINT_URL = os.getenv('CLOUDFLARE_R2_ENDPOINT_URL', '').strip()
CLOUDFLARE_R2_CUSTOM_DOMAIN = os.getenv('CLOUDFLARE_R2_CUSTOM_DOMAIN', '').strip()

if IS_PRODUCTION and _IS_TEST_RUN:
    raise RuntimeError("SAFETY BLOCK: Running Django test runner with DJANGO_ENV=production is forbidden.")

_R2_CREDS_PRESENT = all([
    CLOUDFLARE_R2_ACCESS_KEY,
    CLOUDFLARE_R2_SECRET_KEY,
    CLOUDFLARE_R2_BUCKET_NAME,
    CLOUDFLARE_R2_ENDPOINT_URL,
])

ALLOW_LOCAL_MEDIA_DEV = _env_bool('ALLOW_LOCAL_MEDIA_DEV', False)
_VALID_MEDIA_MODES = ('r2', 'r2_strict', 's3', 'local_protected', 'local_dev')
_default_media_mode = (
    'local_protected'
    if IS_DEMO
    else (
        'r2_strict'
        if _R2_CREDS_PRESENT
        else ('local_protected' if IS_PRODUCTION else ('local_dev' if (ALLOW_LOCAL_MEDIA_DEV or _IS_TEST_RUN) else 'r2_strict'))
    )
)
MEDIA_STORAGE_MODE = os.getenv('MEDIA_STORAGE_MODE', _default_media_mode).strip().lower()
if MEDIA_STORAGE_MODE not in _VALID_MEDIA_MODES:
    raise RuntimeError(
        f"Invalid MEDIA_STORAGE_MODE={MEDIA_STORAGE_MODE!r}. Expected one of {_VALID_MEDIA_MODES}."
    )

if _IS_TEST_RUN:
    import atexit as _atexit
    import shutil as _shutil
    import tempfile as _tempfile

    MEDIA_STORAGE_MODE = 'local_dev'
    _TEST_MEDIA_ROOT = Path(_tempfile.mkdtemp(prefix='erp_test_media_'))
    MEDIA_ROOT = _TEST_MEDIA_ROOT
    _atexit.register(_shutil.rmtree, str(_TEST_MEDIA_ROOT), True)

_USES_OBJECT_STORAGE = MEDIA_STORAGE_MODE in ('r2', 'r2_strict', 's3')
R2_ENABLED = (not _IS_TEST_RUN) and _USES_OBJECT_STORAGE and _R2_CREDS_PRESENT

if IS_PRODUCTION:
    if MEDIA_STORAGE_MODE == 'local_dev':
        raise RuntimeError(
            "SAFETY BLOCK: MEDIA_STORAGE_MODE='local_dev' is forbidden in production. "
            "Use 'local_protected' (RBAC/X-Accel-Redirect) or 'r2' / 'r2_strict' / 's3'."
        )
    if _USES_OBJECT_STORAGE and not R2_ENABLED:
        raise RuntimeError(
            f"SAFETY BLOCK: Object storage credentials are incomplete for MEDIA_STORAGE_MODE={MEDIA_STORAGE_MODE!r}. "
            "Set CLOUDFLARE_R2_ACCESS_KEY, CLOUDFLARE_R2_SECRET_KEY, CLOUDFLARE_R2_BUCKET_NAME, "
            "and CLOUDFLARE_R2_ENDPOINT_URL, or switch to MEDIA_STORAGE_MODE=local_protected."
        )
elif _USES_OBJECT_STORAGE and not R2_ENABLED and not ALLOW_LOCAL_MEDIA_DEV and not _IS_TEST_RUN:
    raise RuntimeError(
        "Object storage credentials are not configured and ALLOW_LOCAL_MEDIA_DEV=1 is not set. "
        "Configure CLOUDFLARE_R2_* env vars, set MEDIA_STORAGE_MODE=local_protected, "
        "or for local development set ALLOW_LOCAL_MEDIA_DEV=1."
    )

STORAGES = {
    'default': {
        'BACKEND': 'master_data.storage.CloudflareR2Storage' if R2_ENABLED else 'django.core.files.storage.FileSystemStorage',
    },
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}

DEFAULT_AUTO_FIELD = 'django.db.models.BigAutoField'

LOGIN_URL = '/auth/login/'
LOGIN_REDIRECT_URL = '/home/'
LOGOUT_REDIRECT_URL = '/auth/login/'

# Security & Referrer Policy (required so OpenStreetMap/tile providers receive Referer on desktop browsers)
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SESSION_COOKIE_HTTPONLY = True
CSRF_COOKIE_HTTPONLY = False  # Read by AJAX fetch() helpers when needed
X_FRAME_OPTIONS = 'DENY'
SECURE_CONTENT_TYPE_NOSNIFF = True
# Only trust X-Forwarded-For client IP headers behind a configured reverse proxy (production default).
TRUST_X_FORWARDED_FOR = _env_bool('TRUST_X_FORWARDED_FOR', default=IS_PRODUCTION)
# Number of trusted reverse-proxy hops appending client IPs to X-Forwarded-For from the right
# (e.g. 1 for Nginx `$proxy_add_x_forwarded_for`, 2 for CDN/Cloudflare + Nginx).
try:
    _raw_trusted_proxy_count = int(os.getenv('TRUSTED_PROXY_COUNT', '1').strip() or '1')
except ValueError:
    _raw_trusted_proxy_count = 1
TRUSTED_PROXY_COUNT = max(1, _raw_trusted_proxy_count)

if IS_PRODUCTION:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', True)
    CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', True)
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', False)
    SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '31536000'))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
elif IS_DEMO:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', False)
    CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', False)
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', False)
elif not DEBUG:
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', True)
    CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', True)
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', False)
    SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '31536000'))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True

# Safe Logging Configuration (never logs secrets; rotating file in logs/)
LOG_DIR = BASE_DIR / 'logs'
try:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    _file_log_enabled = True
except OSError:
    _file_log_enabled = False

_log_handlers = {
    'console': {
        'class': 'logging.StreamHandler',
        'formatter': 'standard',
    },
}
_root_handlers = ['console']
# RotatingFileHandler is not multiprocess-safe under multi-worker WSGI (uWSGI/Gunicorn).
# In production and public demo (PythonAnywhere uWSGI), log to stderr/console only.
if _file_log_enabled and not (IS_PRODUCTION or IS_DEMO):
    _log_handlers['file'] = {
        'class': 'logging.handlers.RotatingFileHandler',
        'filename': str(LOG_DIR / 'django.log'),
        'maxBytes': 5 * 1024 * 1024,
        'backupCount': 5,
        'encoding': 'utf-8',
        'formatter': 'standard',
    }
    _root_handlers.append('file')

LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'formatters': {
        'standard': {
            'format': '[%(asctime)s] %(levelname)s %(name)s: %(message)s',
        },
    },
    'handlers': _log_handlers,
    'root': {
        'handlers': _root_handlers,
        'level': 'WARNING' if IS_PRODUCTION else 'INFO',
    },
    'loggers': {
        'django': {
            'handlers': _root_handlers,
            'level': 'WARNING' if IS_PRODUCTION else 'INFO',
            'propagate': False,
        },
        'config.security': {
            'handlers': _root_handlers,
            'level': 'WARNING',
            'propagate': False,
        },
    },
}

if IS_PRODUCTION and DEBUG:
    logging.getLogger('config.security').warning(
        "SECURITY WARNING: DEBUG=True is active in DJANGO_ENV=production. "
        "HTTPS/cookie/CSRF protections remain enforced, but set DEBUG=False before final production hardening."
    )

# Google Maps & Geolocation Integration
GOOGLE_MAPS_API_KEY = os.getenv('GOOGLE_MAPS_API_KEY', '')

# Firebase Cloud Messaging (FCM HTTP v1) & Native Push Configuration (Optional)
# Disabled by default in production/local/demo unless ENABLE_PUSH_NOTIFICATIONS=True.
# Enabled by default during `manage.py test` so existing push-delivery unit tests run cleanly.
ENABLE_PUSH_NOTIFICATIONS = (
    _env_bool('ENABLE_PUSH_NOTIFICATIONS', default=_IS_TEST_RUN)
    if (_IS_TEST_RUN or not IS_DEMO)
    else False
)
FIREBASE_PROJECT_ID = os.getenv('FIREBASE_PROJECT_ID', '').strip()
FIREBASE_ANDROID_PACKAGE_NAME = os.getenv('FIREBASE_ANDROID_PACKAGE_NAME', '').strip()
_default_firebase_sa_path = BASE_DIR / 'secrets' / 'firebase-service-account.json'
_raw_firebase_sa_path = os.getenv(
    'FIREBASE_SERVICE_ACCOUNT_PATH',
    os.getenv('GOOGLE_APPLICATION_CREDENTIALS', str(_default_firebase_sa_path) if _default_firebase_sa_path.is_file() else ''),
).strip()
if _raw_firebase_sa_path and not Path(_raw_firebase_sa_path).is_absolute():
    _raw_firebase_sa_path = str((BASE_DIR / _raw_firebase_sa_path).resolve())
FIREBASE_SERVICE_ACCOUNT_PATH = '' if _IS_TEST_RUN else _raw_firebase_sa_path
FIREBASE_SERVICE_ACCOUNT_JSON = '' if _IS_TEST_RUN else os.getenv('FIREBASE_SERVICE_ACCOUNT_JSON', '').strip()
FCM_DEFAULT_CHANNEL_ID = os.getenv('FCM_DEFAULT_CHANNEL_ID', 'erp_push_notifications_channel').strip()
# Async-only push delivery in production by default (0 = enqueue for process_push_queue, never block WSGI)
PUSH_SYNC_FAST_PATH_MAX_DEVICES = int(os.getenv('PUSH_SYNC_FAST_PATH_MAX_DEVICES', '0' if IS_PRODUCTION else '5'))


