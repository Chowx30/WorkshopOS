import logging
import re
from contextlib import ExitStack, contextmanager

import httpx2
from django.conf import settings
from google import genai
from google.genai import errors, types


logger = logging.getLogger(__name__)
MESSAGES = {
    'missing_api_key': 'Gemini is unavailable. Set GEMINI_API_KEY for local development.',
    'unsupported_model': 'The configured Gemini model is unavailable. Check GEMINI_MODEL and project access.',
    'invalid_api_key': 'Gemini rejected the credential or project access. Check your AI Studio key and permissions.',
    'quota_exhausted': 'Gemini project quota is exhausted. Check free-tier usage in Google AI Studio.',
    'rate_limited': 'Gemini is receiving too many requests. Try again later.',
    'timeout': 'Gemini took too long to respond. Try again later.',
    'network_error': 'Could not reach Gemini. Check your connection and try again.',
    'api_error': 'Gemini could not process this request. Try again later.',
    'empty_response': 'Gemini returned no usable response. Try rephrasing your request.',
    'blocked_response': 'Gemini blocked the response. Try rephrasing your request.',
    'incomplete_response': 'Gemini did not finish its response. Try a simpler request.',
    'invalid_function_call': 'Gemini returned an invalid tool request. Try rephrasing your command.',
}
DECLARATION_ERROR = re.compile(
    r'GenerateContentRequest\.tools\[([0-9]{1,3})\]\.function_declarations\[([0-9]{1,3})\]'
    r'\.[^:\r\n]+:[ \t]*([^\r\n]*)'
)
SAFE_SCHEMA_REASONS = (
    'cannot be empty', 'must not be empty', 'should be non-empty', 'must be specified',
    'unsupported format', 'invalid type', 'unknown field',
)


class GeminiError(Exception):
    def __init__(self, code):
        self.code = code
        super().__init__(MESSAGES[code])


def _api_error_code(error):
    detail = str(error.details).lower()
    if error.code in (401, 403) or 'api_key_' in detail or 'api key not valid' in detail:
        return 'invalid_api_key'
    if error.code == 404 or (error.code == 400 and 'model' in detail and 'not supported' in detail):
        return 'unsupported_model'
    if error.code == 429:
        if any(word in detail for word in ('perday', 'per day', 'billing')):
            return 'quota_exhausted'
        if any(word in detail for word in ('perminute', 'per minute', 'rate limit')):
            return 'rate_limited'
        if 'quota' in detail:
            return 'quota_exhausted'
        return 'rate_limited'
    if error.code in (408, 504):
        return 'timeout'
    return 'api_error'


def _safe_api_message(error, code):
    # Provider messages may quote request input. Report recognized validation errors
    # and numeric declaration indexes without including text copied from the request.
    if error.code != 400 or code != 'api_error':
        return MESSAGES[code]
    message = error.message if isinstance(error.message, str) else ''
    problems = []
    for tool_index, declaration_index, detail in DECLARATION_ERROR.findall(message)[:5]:
        reason = next((reason for reason in SAFE_SCHEMA_REASONS if reason in detail.lower()), 'invalid schema field')
        problems.append(f'Tool {tool_index}, declaration {declaration_index} {reason}.')
    if problems:
        return 'Invalid function declaration. ' + ' '.join(problems)
    return 'Gemini rejected an invalid request argument.'


def _report_failure(stage, exception, code):
    if not settings.DEBUG:
        return
    status = 'n/a'
    message = MESSAGES[code]
    if isinstance(exception, errors.APIError):
        if type(exception.code) is int:
            status = exception.code
        message = _safe_api_message(exception, code)
    logger.warning(
        'Gemini request failed at %s (%s, HTTP %s). %s',
        stage, type(exception).__name__, status, message,
    )


@contextmanager
def _provider_errors(stage):
    try:
        yield
    except errors.APIError as error:
        code = _api_error_code(error)
        _report_failure(stage, error, code)
        raise GeminiError(code) from None
    except (httpx2.TimeoutException, TimeoutError) as error:
        _report_failure(stage, error, 'timeout')
        raise GeminiError('timeout') from None
    except (httpx2.RequestError, OSError) as error:
        _report_failure(stage, error, 'network_error')
        raise GeminiError('network_error') from None
    except ValueError as error:
        _report_failure(stage, error, 'api_error')
        raise GeminiError('api_error') from None


@contextmanager
def gemini_connection():
    """Open a synchronous Gemini Developer API client only for an authorized turn."""
    if not settings.GEMINI_API_KEY:
        raise GeminiError('missing_api_key')
    if not settings.GEMINI_MODEL:
        raise GeminiError('unsupported_model')
    with ExitStack() as connection:
        with _provider_errors('client initialization'):
            http_client = connection.enter_context(httpx2.Client(follow_redirects=False))
            client = connection.enter_context(genai.Client(
                vertexai=False,
                api_key=settings.GEMINI_API_KEY,
                http_options=types.HttpOptions(
                    base_url='https://generativelanguage.googleapis.com/',
                    api_version='v1',
                    timeout=20_000,
                    httpx_client=http_client,
                    retry_options=types.HttpRetryOptions(attempts=1),
                ),
            ))
        yield client


def generate_content(client, contents, config, *, stage='initial generation'):
    with _provider_errors(stage):
        response = client.models.generate_content(model=settings.GEMINI_MODEL, contents=contents, config=config)
    feedback = response.prompt_feedback
    if feedback and feedback.block_reason not in (None, types.BlockedReason.BLOCKED_REASON_UNSPECIFIED):
        raise GeminiError('blocked_response')
    if not response.candidates:
        raise GeminiError('empty_response')
    candidate = response.candidates[0]
    if candidate.finish_reason in {
        types.FinishReason.MALFORMED_FUNCTION_CALL, types.FinishReason.UNEXPECTED_TOOL_CALL,
        types.FinishReason.MISSING_THOUGHT_SIGNATURE, types.FinishReason.TOO_MANY_TOOL_CALLS,
    }:
        raise GeminiError('invalid_function_call')
    if candidate.finish_reason == types.FinishReason.MAX_TOKENS:
        raise GeminiError('incomplete_response')
    if candidate.finish_reason not in (None, types.FinishReason.STOP, types.FinishReason.FINISH_REASON_UNSPECIFIED):
        raise GeminiError('blocked_response')
    if not candidate.content or not candidate.content.parts:
        raise GeminiError('empty_response')
    return candidate.content


def response_text(content):
    text = '\n'.join(part.text for part in content.parts if part.text and not part.thought).strip()
    if not text:
        raise GeminiError('empty_response')
    key = settings.GEMINI_API_KEY
    return text.replace(key, '[redacted]') if key else text
