import json
import re
from functools import partial, wraps

from django.conf import settings
from django.db import DatabaseError, transaction
from django.http import JsonResponse
from operations.views import error_page

from .agent import MAX_COMMAND_CHARS, SESSION_KEY, authorized_workshop, resolve_pending, run_turn
from .gemini_client import GeminiError
from .presentation import assistant_message, committed_data, spoken_message
from .results import ToolError
from .routing import PAYMENT_REFERENCE
from .transcription import MAX_AUDIO_BYTES, transcribe, validate_audio
from .web_state import add_messages, conversation_for, conversation_lease, gate_request, public_state, save_conversation


MAX_JSON_BYTES = 16 * 1024
HTTP_STATUS = {
    'forbidden': 403, 'ai_not_enabled': 403, 'workshop_not_configured': 403, 'scope_changed': 403,
    'session_expired': 401, 'conversation_busy': 409, 'stale_preview': 409, 'stale_turn': 409, 'no_pending_action': 409,
    'confirmation_expired': 409, 'confirmation_used': 409, 'stale_confirmation': 409,
    'ambiguous': 409, 'selection_required': 409, 'billing_price_required': 409, 'not_found': 404, 'request_limit': 422, 'tool_limit': 422, 'tool_loop': 422,
    'body_too_large': 413, 'unsupported_media': 415, 'method_not_allowed': 405,
    'rate_limited': 429, 'quota_exhausted': 429, 'web_rate_limited': 429, 'web_daily_limit': 429,
    'database_error': 503, 'transaction_required': 503, 'missing_api_key': 503, 'invalid_api_key': 503, 'unsupported_model': 503,
    'network_error': 502, 'api_error': 502, 'timeout': 504,
}
CREDENTIAL_PATTERN = re.compile(
    r'(?i)\b(?:postgres(?:ql)?|mysql)://|\bAIza[A-Za-z0-9_-]{30,}'
    r'|\b(?:password|api[_ -]?key|secret[_ -]?key)\s*[:=]\s*\S+'
)


def _json(code, message='', *, status=None, **data):
    if status is None:
        status = HTTP_STATUS.get(code, 200 if code in {'ok', 'confirmation_required', 'canceled', 'context_required'} else 400)
    response = JsonResponse({'code': code, 'message': message, **data}, status=status)
    response['Cache-Control'] = 'no-store, private'
    if status == 405:
        response['Allow'] = 'POST'
    if code == 'web_rate_limited':
        response['Retry-After'] = '60'
    return response


def _assistant_route(request):
    return request.resolver_match is not None and request.resolver_match.namespace == 'assistant'


class AssistantRequestLimits:
    """Reject unexpected bodies before CSRF middleware can parse form uploads."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        return self.get_response(request)

    def process_view(self, request, view_func, view_args, view_kwargs):
        if not _assistant_route(request) or request.method != 'POST':
            return None
        is_audio = request.resolver_match.url_name == 'transcribe'
        content_type, limit = ('audio/wav', MAX_AUDIO_BYTES) if is_audio else ('application/json', MAX_JSON_BYTES)
        if request.content_type != content_type:
            return _json('unsupported_media', f'Send {content_type}.')
        length = request.META.get('CONTENT_LENGTH')
        if length and (not re.fullmatch(r'[0-9]{1,10}', length) or int(length) > limit):
            return _json('body_too_large', 'The request is too large.')
        return None


def csrf_failure(request, reason=''):
    if _assistant_route(request):
        return _json('csrf_failed', 'Refresh the page before using Ask AI again.', status=403)
    return error_page(403, 'Refresh the page and try again.')


def assistant_endpoint(view):
    @transaction.non_atomic_requests
    @wraps(view)
    def endpoint(request):
        if request.method != 'POST':
            return _json('method_not_allowed', 'Send a POST request.')
        if not request.user.is_authenticated:
            return _json('session_expired', 'Sign in again to use Ask AI.')
        try:
            return view(request, authorized_workshop(request.user))
        except (GeminiError, ToolError) as error:
            return _json(error.code, str(error))
        except DatabaseError:
            return _json('database_error', 'Ask AI could not access the database. Try again later.')
    return endpoint


def _body(request, limit):
    body = request.read(limit + 1)
    if len(body) > limit:
        raise ToolError('body_too_large', 'The request is too large.')
    return body


def _json_body(request):
    try:
        body = json.loads(_body(request, MAX_JSON_BYTES).decode('utf-8'))
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise ToolError('invalid_input', 'Send a JSON object with the supported fields.')
    return body


def _command(value):
    if not isinstance(value, str) or not value.strip() or len(value) > MAX_COMMAND_CHARS or '\x00' in value:
        raise ToolError('invalid_command', f'Enter a command of up to {MAX_COMMAND_CHARS} characters.')
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        raise ToolError('invalid_command', 'Enter a command using valid text.') from None
    secrets = (settings.GEMINI_API_KEY, settings.SECRET_KEY, settings.DATABASES['default'].get('PASSWORD'))
    if any(secret and secret in value for secret in secrets) or CREDENTIAL_PATTERN.search(value):
        raise ToolError('invalid_command', 'Remove credentials from the command.')
    return value.strip()


@assistant_endpoint
def chat(request, workshop):
    body = _json_body(request)
    if body.keys() == {'sync'} and body['sync'] is True:
        conversation, expires_at = conversation_for(request, workshop)
        return _json('ok', state=public_state(conversation), session_expires_at=expires_at.isoformat())
    if body.keys() not in ({'command'}, {'command', 'revision'}) or (
        'revision' in body and (type(body['revision']) is not int or body['revision'] < 0)
    ):
        raise ToolError('invalid_input', 'Send command text and, for a transcript, its conversation revision.')
    command = _command(body['command'])
    conversation, _ = conversation_for(request, workshop, create=True)
    with conversation_lease(conversation) as leased:
        if 'revision' in body and body['revision'] != conversation.revision:
            return _json('stale_turn', 'The conversation changed in another tab. Review the transcript before sending.',
                         state=public_state(conversation))
        if conversation.state.get(SESSION_KEY, {}).get('pending'):
            return _json('confirmation_required', 'Review the pending change.', state=public_state(conversation))
        reply = run_turn(request.user, conversation.state, command, request_gate=partial(gate_request, leased))
        if reply['code'] == 'session_expired':
            raise ToolError('session_expired', reply['message'])
        message = assistant_message(reply)
        shown = command if not PAYMENT_REFERENCE.search(command) else 'Payment command with a private reference.'
        add_messages(conversation, {'role': 'user', 'text': shown}, message)
        save_conversation(conversation, leased)
        return _json(reply['code'], message['text'], state=public_state(conversation), speech=spoken_message(reply, message))


@assistant_endpoint
def transcribe_audio(request, workshop):
    audio = _body(request, MAX_AUDIO_BYTES)
    validate_audio(audio)
    conversation, _ = conversation_for(request, workshop, create=True)
    with conversation_lease(conversation) as leased:
        if conversation.state.get(SESSION_KEY, {}).get('pending'):
            return _json('confirmation_required', 'Review the pending change.', state=public_state(conversation))
        gate_request(leased, provider_request=True)
        transcript = _command(transcribe(audio))
        gate_request(leased)
        return _json('ok', transcript=transcript, revision=conversation.revision)


def _resolve(request, workshop, *, operation):
    body = _json_body(request)
    if body.keys() != {'revision'} or type(body['revision']) is not int or body['revision'] < 0:
        raise ToolError('invalid_input', 'Send the displayed conversation revision only.')
    conversation, _ = conversation_for(request, workshop, create=(operation == 'reset'))
    if conversation is None:
        raise ToolError('no_pending_action', 'There is no pending change.')
    with conversation_lease(conversation) as leased:
        if body['revision'] != conversation.revision:
            return _json('stale_preview', 'The conversation changed in another tab. Review the current state.',
                         state=public_state(conversation))
        gate_request(leased)
        pending = conversation.state.get(SESSION_KEY, {}).get('pending')
        if not pending and operation != 'reset':
            raise ToolError('no_pending_action', 'There is no pending change.')
        if pending:
            reply = resolve_pending(request.user, conversation.state, approved=(operation == 'confirm'))
            if reply['code'] in {'database_error', 'transaction_required'}:
                return _json(reply['code'], reply['message'], state=public_state(conversation))
        if operation == 'reset':
            conversation.state = {}
            save_conversation(conversation, leased)
            return _json('ok', 'Conversation reset.', state=public_state(conversation))
        message = assistant_message(reply)
        add_messages(conversation, message)
        save_conversation(conversation, leased)
        result = None
        if reply['code'] == 'ok' and operation == 'confirm':
            committed = reply['tool_results'][0]
            result = {'action': committed['action'], 'data': committed_data(committed)}
        return _json(reply['code'], message['text'], state=public_state(conversation), result=result,
                     speech=message['text'])


@assistant_endpoint
def confirm(request, workshop):
    return _resolve(request, workshop, operation='confirm')


@assistant_endpoint
def cancel(request, workshop):
    return _resolve(request, workshop, operation='cancel')


@assistant_endpoint
def reset(request, workshop):
    return _resolve(request, workshop, operation='reset')
