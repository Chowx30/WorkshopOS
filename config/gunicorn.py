"""Gunicorn defaults for the 512 MB Render web service."""
import os

from django.core.exceptions import ImproperlyConfigured


port = int(os.getenv('PORT', '10000'))
host = os.getenv('WORKSHOPOS_BIND_HOST', '0.0.0.0')
if host not in {'0.0.0.0', '127.0.0.1'} or not 1 <= port <= 65535:
    raise ImproperlyConfigured('Configure a valid PORT and supported bind address.')
bind = f'{host}:{port}'
workers = 1
worker_class = 'gthread'
threads = 2
timeout = 120
graceful_timeout = 30
keepalive = 5
max_requests = 1000
max_requests_jitter = 100
# Django, rather than Gunicorn, reads the configured proxy scheme header.
secure_scheme_headers = {}
forwarded_allow_ips = ''
accesslog = '-'
access_log_format = '%(m)s %(s)s %(B)s %(D)sus'
errorlog = '-'
