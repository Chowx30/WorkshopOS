from datetime import timedelta
from ipaddress import ip_address
from math import ceil

from django.conf import settings
from django.db import DatabaseError
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .models import RequestLimit
from .views import error_page


LOGIN_ROUTES = {'accounts:login', 'admin:login'}
REGISTRATION_ROUTES = {'accounts:register', 'accounts:workshop_register'}
WINDOW = timedelta(minutes=10)


def registration_links(request):
    return {
        'customer_registration_available': settings.WORKSHOPOS_REGISTRATION != 'closed',
        'owner_registration_available': settings.WORKSHOPOS_REGISTRATION == 'open',
    }


def client_address(request):
    peer = request.META.get('REMOTE_ADDR', '')
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '').rsplit(',', 1)[-1].strip()
    # Enable only when the trusted edge guarantees the final value identifies its peer.
    values = (forwarded, peer) if settings.WORKSHOPOS_TRUST_CLIENT_IP else (peer,)
    for value in values:
        try:
            address = ip_address(value)
        except ValueError:
            continue
        return str(getattr(address, 'ipv4_mapped', None) or address)
    return 'unknown'


def attempt(scope, identity, limit, *, now):
    key = salted_hmac('workshopos.release-rate-limit', f'{scope}\0{identity}', algorithm='sha256').hexdigest()
    bucket = RequestLimit.objects.filter(pk=key)
    expires = now + WINDOW
    RequestLimit.objects.get_or_create(pk=key, defaults={'expires_at': expires})
    bucket.filter(expires_at__lte=now).update(expires_at=expires, attempts=0)
    if bucket.filter(attempts__lt=limit, expires_at__gt=now).update(attempts=F('attempts') + 1):
        return None
    current_expiry = bucket.values_list('expires_at', flat=True).first()
    return max(1, ceil(((current_expiry or expires) - now).total_seconds()))


class ReleaseAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view, args, kwargs):
        name = request.resolver_match.view_name
        if not settings.WORKSHOPOS_SITE_OPEN and name != 'healthz':
            return error_page(503, 'The workshop is preparing for its demonstration.')
        if name in REGISTRATION_ROUTES:
            permitted = registration_links(request)
            key = 'owner_registration_available' if name == 'accounts:workshop_register' else 'customer_registration_available'
            if not permitted[key]:
                return error_page(403, 'Registration is closed for this demonstration. Use your assigned account.')
        if request.method != 'POST' or not settings.WORKSHOPOS_AUTH_LIMITS:
            return None
        if name not in LOGIN_ROUTES and name not in REGISTRATION_ROUTES:
            return None

        now = timezone.now()
        try:
            if name in LOGIN_ROUTES:
                address = client_address(request)
                wait = attempt('login-address', address, 40, now=now)
                if wait is None:
                    username = request.POST.get('username', '').strip().casefold()
                    # The address limit bounds the creation of buckets for arbitrary names.
                    if username and len(username) <= 150:
                        wait = attempt('login-account-address', f'{address}\0{username}', 8, now=now)
            else:
                wait = attempt('registration-address', client_address(request), 6, now=now)
        except DatabaseError:
            return error_page(503)
        if wait is not None:
            response = error_page(429, 'Too many attempts. Wait a few minutes and try again.')
            response['Retry-After'] = str(wait)
            return response
        return None
