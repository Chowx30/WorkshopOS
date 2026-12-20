import logging

from django.conf import settings
from django.db import DatabaseError
from django.http import HttpResponse, JsonResponse
from django.template.loader import get_template
from django.utils.crypto import constant_time_compare
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST, require_safe


logger = logging.getLogger(__name__)
ERRORS = {
    400: ('Invalid request', 'Check your request and try again.'),
    403: ('Access denied', 'Sign in with an account that has permission to access this page.'),
    404: ('Page unavailable', 'This page or record could not be found.'),
    429: ('Too many requests', 'Wait a few minutes and try again.'),
    500: ('Something went wrong', 'Please try again later.'),
    503: ('WorkshopOS unavailable', 'Please try again in a moment.'),
}


def error_page(status, message=None):
    title, guidance = ERRORS[status]
    try:
        content = get_template('errors/release.html').render({'title': title, 'message': message or guidance})
        response = HttpResponse(content, status=status)
    except Exception:
        # A missing static manifest or template should still produce a safe response.
        response = HttpResponse(title, status=status, content_type='text/plain')
    response['Cache-Control'] = 'no-store'
    return response


def bad_request(request, exception):
    return error_page(400)


def forbidden(request, exception=None):
    return error_page(403)


def not_found(request, exception):
    return error_page(404)


def server_error(request):
    return error_page(500)


@require_safe
def health(request):
    # Render probes frequently. Process liveness needs no remote database calls.
    return JsonResponse({'status': 'ok'}, headers={'Cache-Control': 'no-store'})


@csrf_exempt
@require_POST
def run_alerts(request):
    # This machine route accepts a dedicated bearer credential over HTTPS only.
    # Browser sessions and cookies cannot authorize it.
    token = settings.WORKSHOPOS_ALERT_TOKEN
    if len(token) < 32:
        return HttpResponse(status=404, headers={'Cache-Control': 'no-store'})
    if not request.is_secure() or not constant_time_compare(request.headers.get('Authorization', ''), f'Bearer {token}'):
        return HttpResponse(status=403, headers={'Cache-Control': 'no-store'})
    if request.META.get('CONTENT_LENGTH') not in (None, '', '0') or request.META.get('HTTP_TRANSFER_ENCODING'):
        return HttpResponse(status=400, headers={'Cache-Control': 'no-store'})
    from notifications.alerts import check_alerts

    try:
        check_alerts()
    except DatabaseError:
        logger.warning('Operational alerts could not be processed.')
        return HttpResponse(status=503, headers={'Cache-Control': 'no-store'})
    return HttpResponse(status=204, headers={'Cache-Control': 'no-store'})
