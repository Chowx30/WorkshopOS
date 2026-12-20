"""Settings for the HTTPS faculty demonstration."""
import re

from django.core.exceptions import ImproperlyConfigured

from .settings import *
from .deploy_static import STATIC_ROOT, STORAGES, WHITENOISE_KEEP_ONLY_HASHED_FILES


DEBUG = False
if len(SECRET_KEY) < 50 or len(set(SECRET_KEY)) < 8 or SECRET_KEY.startswith(('django-insecure-', 'replace-')):
    raise ImproperlyConfigured('Set a strong, environment-injected SECRET_KEY for the release.')

render_hostname = os.getenv('RENDER_EXTERNAL_HOSTNAME', '').strip()
if render_hostname:
    if not re.fullmatch(r'[a-zA-Z0-9-]+\.onrender\.com', render_hostname):
        raise ImproperlyConfigured('Render hostname configuration is invalid.')
    ALLOWED_HOSTS = list(dict.fromkeys([*ALLOWED_HOSTS, render_hostname]))
    CSRF_TRUSTED_ORIGINS = list(dict.fromkeys([*CSRF_TRUSTED_ORIGINS, f'https://{render_hostname}']))
if not ALLOWED_HOSTS or any(not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*|\[::1\]', host) for host in ALLOWED_HOSTS):
    raise ImproperlyConfigured('Configure exact ALLOWED_HOSTS or use the assigned Render hostname.')
if any(not re.fullmatch(r'https://(?:[a-zA-Z0-9][a-zA-Z0-9.-]*|\[::1\])(?::[0-9]+)?', origin) for origin in CSRF_TRUSTED_ORIGINS):
    raise ImproperlyConfigured('CSRF_TRUSTED_ORIGINS must contain explicit HTTPS origins.')

SECURE_SSL_REDIRECT = True
SESSION_COOKIE_SECURE = True
CSRF_COOKIE_SECURE = True
SECURE_HSTS_SECONDS = integer_setting('WORKSHOPOS_HSTS_SECONDS', 300, minimum=1, maximum=63072000)
SECURE_HSTS_INCLUDE_SUBDOMAINS = flag('WORKSHOPOS_HSTS_INCLUDE_SUBDOMAINS')
SECURE_HSTS_PRELOAD = flag('WORKSHOPOS_HSTS_PRELOAD')
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https') if flag('WORKSHOPOS_TRUST_HTTPS_PROXY') else None
SECURE_REFERRER_POLICY = 'strict-origin-when-cross-origin'
SECURE_CROSS_ORIGIN_OPENER_POLICY = 'same-origin'
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = 'DENY'
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = 'Lax'
CSRF_COOKIE_SAMESITE = 'Lax'

database = DATABASES['default']
if database['ENGINE'] != 'django.db.backends.postgresql' or not database.get('HOST') or ',' in database['HOST']:
    raise ImproperlyConfigured('The release requires a single PostgreSQL hostname in DATABASE_URL.')
database_options = database.setdefault('OPTIONS', {})
if 'hostaddr' in database_options or 'service' in database_options:
    raise ImproperlyConfigured('Use a direct hostname or a session pooler hostname in DATABASE_URL.')
ca_file = Path(os.getenv('WORKSHOPOS_DB_CA_FILE') or database_options.get('sslrootcert') or '/etc/secrets/supabase-ca.pem')
if not ca_file.is_file() or not os.access(ca_file, os.R_OK):
    raise ImproperlyConfigured('Mount a readable PostgreSQL CA certificate for verify-full.')
database_options.update(sslmode='verify-full', sslrootcert=str(ca_file), connect_timeout=5)
database['CONN_MAX_AGE'] = integer_setting('WORKSHOPOS_DB_CONN_MAX_AGE', 0, maximum=60)
database['CONN_HEALTH_CHECKS'] = True

WORKSHOPOS_SITE_OPEN = flag('WORKSHOPOS_SITE_OPEN')
WORKSHOPOS_AUTH_LIMITS = True
WORKSHOPOS_REGISTRATION = registration_setting('closed')
if WORKSHOPOS_ALERT_TOKEN and len(WORKSHOPOS_ALERT_TOKEN) < 32:
    raise ImproperlyConfigured('Use a long random WORKSHOPOS_ALERT_TOKEN or leave the machine endpoint disabled.')
GEMINI_WEB_REQUESTS_PER_DAY = integer_setting('GEMINI_WEB_REQUESTS_PER_DAY', 60, minimum=1, maximum=10000)
WHITENOISE_ALLOW_ALL_ORIGINS = False
MIDDLEWARE = [MIDDLEWARE[0], 'whitenoise.middleware.WhiteNoiseMiddleware', *MIDDLEWARE[1:]]

# Production request exceptions may contain submitted values or a database DSN.
# Keep exception class and status while leaving raw tracebacks and request URLs out of logs.
LOGGING = {
    'version': 1,
    'disable_existing_loggers': False,
    'filters': {'safe_request': {'()': 'operations.logging.SafeRequestLog'}},
    'handlers': {'safe_request': {'class': 'logging.StreamHandler', 'filters': ['safe_request']}},
    'loggers': {
        name: {'handlers': ['safe_request'], 'level': 'WARNING', 'propagate': False}
        for name in ('django.request', 'django.security', 'django.server', 'django.db.backends', 'django.template')
    },
}
