import json
from contextlib import contextmanager
from datetime import timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

from django.conf import settings
from django.contrib.sessions.models import Session
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .agent import SESSION_KEY
from .models import AssistantConversation, GeminiWebQuota
from .results import ToolError


LEASE_DURATION = timedelta(minutes=4)
MAX_MESSAGES = 12
MAX_MESSAGE_BYTES = 48 * 1024


def session_expiry(request):
    session_id = request.session.session_key
    expires_at = Session.objects.filter(pk=session_id, expire_date__gt=timezone.now()).values_list('expire_date', flat=True).first()
    if expires_at is None:
        raise ToolError('session_expired', 'Sign in again to use Ask AI.')
    return expires_at


def conversation_for(request, workshop, *, create=False):
    session_id = request.session.session_key
    expires_at = session_expiry(request)
    if create:
        conversation, _ = AssistantConversation.objects.get_or_create(
            session_id=session_id, defaults={'user_id': request.user.pk, 'workshop_id': workshop.pk},
        )
    else:
        conversation = AssistantConversation.objects.filter(session_id=session_id).first()
    if conversation and (conversation.user_id, conversation.workshop_id) != (request.user.pk, workshop.pk):
        raise ToolError('scope_changed', 'Your workshop changed. Sign in again to use Ask AI.')
    return conversation, expires_at


@contextmanager
def conversation_lease(conversation):
    token = uuid4()
    now = timezone.now()
    record = AssistantConversation.objects.filter(pk=conversation.pk)
    if not record.filter(Q(lease__isnull=True) | Q(lease_expires_at__lte=now)).update(
        lease=token, lease_expires_at=now + LEASE_DURATION,
    ):
        raise ToolError('conversation_busy', 'Ask AI is processing another request. Try again when it finishes.')
    try:
        conversation.refresh_from_db()
        yield record.filter(lease=token)
    except AssistantConversation.DoesNotExist:
        raise ToolError('session_expired', 'Sign in again to use Ask AI.') from None
    finally:
        record.filter(lease=token).update(lease=None, lease_expires_at=None)


def gate_request(leased, *, provider_request=False):
    now = timezone.now()
    if not leased.filter(session__expire_date__gt=now, lease_expires_at__gt=now).update(
        lease_expires_at=now + LEASE_DURATION,
    ):
        raise ToolError('session_expired', 'Your assistant session ended. Reopen Ask AI or sign in again.')
    if provider_request:
        use_provider_budget(now)


@transaction.atomic
def use_provider_budget(now):
    window = now.replace(second=0, microsecond=0)
    try:
        limit = max(1, min(int(settings.GEMINI_WEB_REQUESTS_PER_MINUTE), 60))
    except (TypeError, ValueError):
        limit = 8
    if not take_budget(1, window, limit):
        raise ToolError('web_rate_limited', 'Ask AI reached its request limit. Try again in a minute.')
    if daily_limit := settings.GEMINI_WEB_REQUESTS_PER_DAY:
        day = now.astimezone(ZoneInfo('America/Los_Angeles')).replace(hour=0, minute=0, second=0, microsecond=0)
        if not take_budget(2, day, daily_limit):
            raise ToolError('web_daily_limit', 'The demonstration reached its daily Ask AI budget. Try again tomorrow Pacific time.')


def take_budget(key, window, limit):
    GeminiWebQuota.objects.get_or_create(pk=key, defaults={'window': window})
    quota = GeminiWebQuota.objects.filter(pk=key)
    quota.filter(window__lt=window).update(window=window, requests=0)
    return quota.filter(window=window, requests__lt=limit).update(requests=F('requests') + 1)


def save_conversation(conversation, leased):
    now = timezone.now()
    if not leased.filter(session__expire_date__gt=now, lease_expires_at__gt=now).update(
        state=conversation.state, revision=F('revision') + 1,
    ):
        raise ToolError('session_expired', 'Your assistant session ended. Reopen Ask AI or sign in again.')
    conversation.revision += 1


def add_messages(conversation, *messages):
    recent = (conversation.state.get('messages', []) + list(messages))[-MAX_MESSAGES:]
    while recent and len(json.dumps(recent, separators=(',', ':'))) > MAX_MESSAGE_BYTES:
        recent.pop(0)
    conversation.state['messages'] = recent


def public_state(conversation):
    if conversation is None:
        return {'revision': 0, 'messages': [], 'pending': None}
    pending = conversation.state.get(SESSION_KEY, {}).get('pending')
    return {
        'revision': conversation.revision,
        'messages': conversation.state.get('messages', []),
        'pending': {
            'action': pending.get('action'),
            'preview': pending['preview'],
            'expires_at': pending['grant']['expires_at'],
        } if pending else None,
    }
