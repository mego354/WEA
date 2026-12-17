from pathlib import Path
import logging
import os

BASE_DIR = Path(__file__).resolve().parent.parent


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

# Explicit environment selector: 'local' or 'production'
DJANGO_ENV = os.getenv('DJANGO_ENV', 'local').strip().lower()
if DJANGO_ENV not in ('local', 'production'):
    raise RuntimeError(f"Invalid DJANGO_ENV={DJANGO_ENV!r}. Expected 'local' or 'production'.")
IS_PRODUCTION = DJANGO_ENV == 'production'

SECRET_KEY = os.getenv('DJANGO_SECRET_KEY', 'django-insecure-enterprise-erp-secret-key-wea-pharma-2026')

# Local defaults to DEBUG=True; Production defaults to DEBUG=False.
# Owner may explicitly set DEBUG=True in production temporarily, while security headers stay enforced.
DEBUG = _env_bool('DEBUG', default=not IS_PRODUCTION)

_allowed_hosts_env = os.getenv('ALLOWED_HOSTS', '').strip()
if _allowed_hosts_env:
    ALLOWED_HOSTS = [h.strip() for h in _allowed_hosts_env.split(',') if h.strip()]
else:
    if IS_PRODUCTION:
        ALLOWED_HOSTS = ['projecting.pythonanywhere.com']
    else:
        ALLOWED_HOSTS = ['localhost', '127.0.0.1', '[::1]', '*'] if DEBUG else ['localhost', '127.0.0.1']

if IS_PRODUCTION and '*' in ALLOWED_HOSTS:
    raise RuntimeError("ALLOWED_HOSTS cannot contain wildcard '*' when DJANGO_ENV=production.")

_csrf_trusted_env = os.getenv('CSRF_TRUSTED_ORIGINS', '').strip()
if _csrf_trusted_env:
    CSRF_TRUSTED_ORIGINS = [o.strip() for o in _csrf_trusted_env.split(',') if o.strip()]
elif IS_PRODUCTION:
    CSRF_TRUSTED_ORIGINS = ['https://projecting.pythonanywhere.com']

if (IS_PRODUCTION or not DEBUG) and SECRET_KEY.startswith('django-insecure-'):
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
    'django.contrib.messages.middleware.MessageMiddleware',
    'django.middleware.clickjacking.XFrameOptionsMiddleware',
]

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

# Database (Switchable between MySQL and SQLite via DB_ENGINE)
_default_db_engine = 'mysql' if (IS_PRODUCTION or os.getenv('DB_NAME') or os.getenv('DB_USER')) else 'sqlite'
DB_ENGINE = os.getenv('DB_ENGINE', _default_db_engine).strip().lower()
if DB_ENGINE not in ('mysql', 'sqlite'):
    raise RuntimeError(f"Invalid DB_ENGINE={DB_ENGINE!r}. Expected 'mysql' or 'sqlite'.")

if IS_PRODUCTION and DB_ENGINE == 'sqlite':
    raise RuntimeError(
        "SAFETY BLOCK: DJANGO_ENV=production cannot use DB_ENGINE=sqlite. "
        "Configure MySQL (DB_ENGINE=mysql) for production."
    )

PRODUCTION_MYSQL_HOST_MARKER = 'pythonanywhere-services.com'

if DB_ENGINE == 'mysql':
    DB_HOST = os.getenv(
        'DB_HOST',
        'Projecting.mysql.pythonanywhere-services.com' if IS_PRODUCTION else '127.0.0.1',
    ).strip()
    DB_PORT = os.getenv('DB_PORT', '3306').strip()
    DB_NAME = os.getenv(
        'DB_NAME',
        'Projecting$WEA' if IS_PRODUCTION else 'wea_local',
    ).strip()
    DB_USER = os.getenv(
        'DB_USER',
        'Projecting' if IS_PRODUCTION else 'wea_local',
    ).strip()
    DB_PASSWORD = os.getenv('DB_PASSWORD', '')

    if not IS_PRODUCTION and PRODUCTION_MYSQL_HOST_MARKER in DB_HOST.lower():
        if not _env_bool('ALLOW_REMOTE_PROD_DB', False):
            raise RuntimeError(
                "SAFETY BLOCK: DJANGO_ENV=local cannot connect to the PythonAnywhere production MySQL host "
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
        }
    }
    # MySQL ignores partial UniqueConstraint(condition=...) (models.W036) — enforced via select_for_update() + save().
    # MySQL 8.0/8.4/9.0 InnoDB DYNAMIC row format supports 3072-byte index keys (768 utf8mb4 chars), so mysql.W003 is safe.
    SILENCED_SYSTEM_CHECKS = ['models.W036', 'mysql.W003']
else:
    _sqlite_path_raw = os.getenv('SQLITE_DB_PATH', '').strip()
    _sqlite_path = Path(_sqlite_path_raw) if _sqlite_path_raw else (BASE_DIR / 'db.sqlite3')
    if not _sqlite_path.is_absolute():
        _sqlite_path = (BASE_DIR / _sqlite_path).resolve()
    DATABASES = {
        'default': {
            'ENGINE': 'django.db.backends.sqlite3',
            'NAME': _sqlite_path,
            'OPTIONS': {
                'timeout': 20,
            },
        }
    }

# Backup directory (local git-ignored default vs PythonAnywhere path)
_default_backup_dir = '/home/Projecting/backups/db' if IS_PRODUCTION else str(BASE_DIR / 'backups' / 'db')
DB_BACKUP_DIR = Path(os.getenv('DB_BACKUP_DIR', _default_backup_dir).strip())
if not DB_BACKUP_DIR.is_absolute():
    DB_BACKUP_DIR = (BASE_DIR / DB_BACKUP_DIR).resolve()

# Password validation
AUTH_PASSWORD_VALIDATORS = [
    {'NAME': 'django.contrib.auth.password_validation.MinimumLengthValidator', 'OPTIONS': {'min_length': 6}},
]

# Internationalization
LANGUAGE_CODE = 'ar'
TIME_ZONE = 'Africa/Cairo'
USE_I18N = True
USE_TZ = True

# Static & Media
STATIC_URL = '/static/'
STATICFILES_DIRS = [BASE_DIR / 'static']
STATIC_ROOT = BASE_DIR / 'staticfiles'

MEDIA_URL = '/media/'
MEDIA_ROOT = BASE_DIR / 'media'
MEDIA_MAX_UPLOAD_SIZE_MB = int(os.getenv('MEDIA_MAX_UPLOAD_SIZE_MB', '10'))

# Cloudflare R2 Object Storage (Credentials exclusively via environment variables)
# Production MUST use Cloudflare R2 exclusively (MEDIA_STORAGE_MODE=r2_strict, zero local fallback).
# Local development may opt in to local media ONLY with DJANGO_ENV=local and ALLOW_LOCAL_MEDIA_DEV=1.
CLOUDFLARE_R2_ACCESS_KEY = os.getenv('CLOUDFLARE_R2_ACCESS_KEY', '').strip()
CLOUDFLARE_R2_SECRET_KEY = os.getenv('CLOUDFLARE_R2_SECRET_KEY', '').strip()
CLOUDFLARE_R2_BUCKET_NAME = os.getenv('CLOUDFLARE_R2_BUCKET_NAME', '').strip()
CLOUDFLARE_R2_ENDPOINT_URL = os.getenv('CLOUDFLARE_R2_ENDPOINT_URL', '').strip()
CLOUDFLARE_R2_CUSTOM_DOMAIN = os.getenv('CLOUDFLARE_R2_CUSTOM_DOMAIN', '').strip()

import sys as _sys
_IS_TEST_RUN = len(_sys.argv) >= 2 and _sys.argv[1] == 'test'
if IS_PRODUCTION and _IS_TEST_RUN:
    raise RuntimeError("SAFETY BLOCK: Running Django test runner with DJANGO_ENV=production is forbidden.")

R2_ENABLED = (not _IS_TEST_RUN) and all([
    CLOUDFLARE_R2_ACCESS_KEY,
    CLOUDFLARE_R2_SECRET_KEY,
    CLOUDFLARE_R2_BUCKET_NAME,
    CLOUDFLARE_R2_ENDPOINT_URL,
])

ALLOW_LOCAL_MEDIA_DEV = _env_bool('ALLOW_LOCAL_MEDIA_DEV', False)
MEDIA_STORAGE_MODE = os.getenv(
    'MEDIA_STORAGE_MODE',
    'r2_strict' if (IS_PRODUCTION or R2_ENABLED) else ('local_dev' if (ALLOW_LOCAL_MEDIA_DEV or _IS_TEST_RUN) else 'r2_strict'),
).strip().lower()
if _IS_TEST_RUN:
    import atexit as _atexit
    import shutil as _shutil
    import tempfile as _tempfile

    MEDIA_STORAGE_MODE = 'local_dev'
    _TEST_MEDIA_ROOT = Path(_tempfile.mkdtemp(prefix='wea_test_media_'))
    MEDIA_ROOT = _TEST_MEDIA_ROOT
    _atexit.register(_shutil.rmtree, str(_TEST_MEDIA_ROOT), True)

if IS_PRODUCTION:
    if MEDIA_STORAGE_MODE != 'r2_strict':
        raise RuntimeError(
            f"SAFETY BLOCK: MEDIA_STORAGE_MODE={MEDIA_STORAGE_MODE!r} is forbidden in production. "
            "Production requires MEDIA_STORAGE_MODE=r2_strict (Cloudflare R2 only, no local fallback)."
        )
    if not R2_ENABLED:
        raise RuntimeError(
            "SAFETY BLOCK: Cloudflare R2 credentials are incomplete in production. "
            "Set CLOUDFLARE_R2_ACCESS_KEY, CLOUDFLARE_R2_SECRET_KEY, CLOUDFLARE_R2_BUCKET_NAME, "
            "and CLOUDFLARE_R2_ENDPOINT_URL. Local filesystem fallback is disabled in production."
        )
elif not R2_ENABLED and not ALLOW_LOCAL_MEDIA_DEV and not _IS_TEST_RUN:
    if MEDIA_STORAGE_MODE == 'r2_strict':
        # Do not silently fall back to local filesystem without explicit local dev opt-in
        raise RuntimeError(
            "Cloudflare R2 credentials are not configured and ALLOW_LOCAL_MEDIA_DEV=1 is not set. "
            "Configure CLOUDFLARE_R2_* env vars, or for local development only set ALLOW_LOCAL_MEDIA_DEV=1."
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

if IS_PRODUCTION:
    SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
    SESSION_COOKIE_SECURE = _env_bool('SESSION_COOKIE_SECURE', True)
    CSRF_COOKIE_SECURE = _env_bool('CSRF_COOKIE_SECURE', True)
    SECURE_SSL_REDIRECT = _env_bool('SECURE_SSL_REDIRECT', False)
    SECURE_HSTS_SECONDS = int(os.getenv('SECURE_HSTS_SECONDS', '31536000'))
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True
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
# In production, log to stderr/console so PythonAnywhere/uWSGI captures and rotates safely.
if _file_log_enabled and not IS_PRODUCTION:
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

# Firebase Cloud Messaging (FCM HTTP v1) & Native Push Configuration
# NOTE: google-services.json is the Android CLIENT config (belongs in android/app/google-services.json in the Capacitor App Builder).
# Django server push delivery requires a Firebase Admin Service Account JSON key (with private_key & client_email)
# supplied via FIREBASE_SERVICE_ACCOUNT_JSON, FIREBASE_SERVICE_ACCOUNT_PATH, or git-ignored secrets/firebase-service-account.json.
FIREBASE_PROJECT_ID = os.getenv('FIREBASE_PROJECT_ID', 'wea-pharma-mobile').strip()
FIREBASE_ANDROID_PACKAGE_NAME = os.getenv('FIREBASE_ANDROID_PACKAGE_NAME', 'com.acme.WEA').strip()
_default_firebase_sa_path = BASE_DIR / 'secrets' / 'firebase-service-account.json'
_raw_firebase_sa_path = os.getenv(
    'FIREBASE_SERVICE_ACCOUNT_PATH',
    os.getenv('GOOGLE_APPLICATION_CREDENTIALS', str(_default_firebase_sa_path) if _default_firebase_sa_path.is_file() else ''),
).strip()
if _raw_firebase_sa_path and not Path(_raw_firebase_sa_path).is_absolute():
    _raw_firebase_sa_path = str((BASE_DIR / _raw_firebase_sa_path).resolve())
FIREBASE_SERVICE_ACCOUNT_PATH = '' if _IS_TEST_RUN else _raw_firebase_sa_path
FIREBASE_SERVICE_ACCOUNT_JSON = '' if _IS_TEST_RUN else os.getenv('FIREBASE_SERVICE_ACCOUNT_JSON', '').strip()
FCM_DEFAULT_CHANNEL_ID = os.getenv('FCM_DEFAULT_CHANNEL_ID', 'app_push_notifications_channel').strip()
# Async-only push delivery in production by default (0 = enqueue for process_push_queue, never block WSGI)
PUSH_SYNC_FAST_PATH_MAX_DEVICES = int(os.getenv('PUSH_SYNC_FAST_PATH_MAX_DEVICES', '0' if IS_PRODUCTION else '5'))


