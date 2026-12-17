import secrets
from datetime import timedelta

from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.debug import sensitive_variables

from accounts.models import User

from .models import AccountLinkQuota, WorkshopCustomer, WorkshopCustomerLinkCode


CODE_LIFETIME = timedelta(minutes=15)
QUOTA_WINDOW_MINUTES = 15
REDEMPTION_LIMIT = 10
ISSUANCE_LIMIT = 20
UNAVAILABLE_MESSAGE = 'This linking code is invalid or no longer available. Ask your workshop for a new code.'


class LinkUnavailable(Exception):
    pass


def use_link_quota(account, limit):
    now = timezone.now()
    window = now.replace(minute=now.minute - now.minute % QUOTA_WINDOW_MINUTES, second=0, microsecond=0)
    quota = AccountLinkQuota.objects.filter(account=account)
    AccountLinkQuota.objects.get_or_create(account=account, defaults={'window': window})
    quota.filter(window__lt=window).update(window=window, attempts=0)
    if quota.filter(window=window, attempts__lt=limit).update(attempts=F('attempts') + 1):
        return None
    return max(1, int((window + timedelta(minutes=QUOTA_WINDOW_MINUTES) - now).total_seconds()) + 1)


@sensitive_variables('code')
def code_digest(code):
    return salted_hmac('workshopos.customer-account-link', code, algorithm='sha256').hexdigest()


def _active_codes(now):
    return WorkshopCustomerLinkCode.objects.filter(consumed_at=None, revoked_at=None, expires_at__gt=now)


def _unclaimed_codes():
    return _active_codes(timezone.now()).filter(
        customer__account__isnull=True, workshop_id=F('customer__workshop_id'),
    )


def active_link_expiry(customer):
    if customer.account_id is not None:
        return None
    return _active_codes(timezone.now()).filter(customer=customer, workshop_id=customer.workshop_id).values_list('expires_at', flat=True).first()


def _lock_unlinked_customer(owner, customer_id):
    record = WorkshopCustomer.objects.select_for_update(of=('self',), no_key=True).filter(
        pk=customer_id, workshop__owner_id=owner.pk, workshop__owner__role=User.Role.WORKSHOP_ADMIN,
        workshop__owner__is_active=True, account__isnull=True,
    ).first()
    if record is None:
        raise LinkUnavailable
    return record


@sensitive_variables('code')
@transaction.atomic
def issue_link_code(owner, customer_id):
    customer = _lock_unlinked_customer(owner, customer_id)
    now = timezone.now()
    expires_at = now + CODE_LIFETIME
    code = secrets.token_urlsafe(24)
    WorkshopCustomerLinkCode.objects.update_or_create(customer=customer, defaults={
        'workshop_id': customer.workshop_id, 'digest': code_digest(code), 'issued_at': now,
        'expires_at': expires_at, 'consumed_at': None, 'revoked_at': None,
    })
    return code, expires_at


@transaction.atomic
def revoke_link_code(owner, customer_id):
    customer = _lock_unlinked_customer(owner, customer_id)
    now = timezone.now()
    return bool(_active_codes(now).filter(customer=customer, workshop_id=customer.workshop_id).update(revoked_at=now))


def link_preview(digest):
    return _unclaimed_codes().filter(digest=digest).values('workshop__name', 'workshop__city', 'workshop__area').first()


def redeem_link_code(account, digest):
    candidate = _unclaimed_codes().filter(digest=digest).values('customer_id', 'workshop_id').first()
    if candidate is None:
        raise LinkUnavailable
    _claim_link(account, digest, candidate)


@transaction.atomic
def _claim_link(account, digest, candidate):
    # The conditional update claims and locks the customer before the code row.
    # If any grant check fails, both changes roll back together.
    if not WorkshopCustomer.objects.filter(
        pk=candidate['customer_id'], workshop_id=candidate['workshop_id'], account__isnull=True,
    ).update(account_id=account.pk, updated_at=timezone.now()):
        raise LinkUnavailable

    if not User.objects.select_for_update(no_key=True).filter(pk=account.pk, role=User.Role.CUSTOMER, is_active=True).exists():
        raise LinkUnavailable

    now = timezone.now()
    if not _active_codes(now).filter(digest=digest, **candidate).update(consumed_at=now):
        raise LinkUnavailable
