from django.db.models import Max
from django.utils import timezone

from notifications.models import Notification
from reports import queries as analytics
from workspace.models import document_defaults

from .input_schema import RECORD_ID
from .operation_helpers import DATE_RANGE, day, enum, listed, local_stamp, money, spec
from .results import PreparedWrite, ToolError, tool_result


def _notices(workshop):
    return Notification.objects.filter(workshop=workshop, recipient_id=workshop.owner_id)


def notification_record(notice):
    return {'id': notice.pk, 'update': notice.message, 'category': notice.get_category_display(),
            'event_at': local_stamp(notice.created_at), 'read': notice.read_at is not None}


def list_unread(workshop, arguments):
    return listed('list_unread_notifications', _notices(workshop).filter(read_at__isnull=True), notification_record, 'unread notifications')


def count_unread(workshop, arguments):
    count = _notices(workshop).filter(read_at__isnull=True).count()
    return tool_result('count_unread_notifications', f'You have {count} unread notifications.', data={'count': count})


def get_notification(workshop, arguments):
    notice = _notices(workshop).filter(pk=arguments['notification_id']).first()
    if notice is None:
        raise ToolError('not_found', 'That notification is unavailable.')
    return tool_result('get_notification_details', 'Notification details are on screen.', data={'notification': notification_record(notice)})


def prepare_mark_read(workshop, arguments):
    rows = _notices(workshop).filter(read_at__isnull=True)
    selected = arguments.get('notification_id')
    all_unread = arguments.get('all', False)
    if bool(selected) == all_unread:
        raise ToolError('invalid_input', 'Choose one notification or explicitly select all unread notifications.')
    if selected:
        notice = rows.filter(pk=selected).first()
        if not notice:
            raise ToolError('not_found', 'No unread notification matched.')
        return PreparedWrite({'pk': selected, 'count': 1}, {'notification': notification_record(notice), 'action': 'Mark as read'})
    cutoff = rows.aggregate(pk=Max('pk'))['pk']
    if cutoff is None:
        raise ToolError('no_changes', 'You have no unread notifications.')
    count = rows.filter(pk__lte=cutoff).count()
    return PreparedWrite({'cutoff': cutoff, 'count': count}, {'action': 'Mark existing notifications as read', 'notification_count': count})


def apply_mark_read(workshop, operation):
    rows = _notices(workshop).filter(read_at__isnull=True)
    rows = rows.filter(pk=operation['pk']) if 'pk' in operation else rows.filter(pk__lte=operation['cutoff'])
    changed = rows.update(read_at=timezone.now())
    if changed != operation['count']:
        # The confirmation executor rolls back this update before consuming a stale grant.
        raise ToolError('stale_confirmation', 'The unread notifications changed. Request a new preview.')
    return tool_result('mark_notifications_read', f'{changed} notification{"s" if changed != 1 else ""} marked as read.', data={'count': changed})


def _period(arguments):
    if 'date_from' in arguments or 'date_to' in arguments:
        if not {'date_from', 'date_to'} <= arguments.keys():
            raise ToolError('missing_fields', 'Enter both business dates.')
        start, end = day(arguments['date_from']), day(arguments['date_to'])
        if start > end:
            raise ToolError('invalid_input', 'The start date must be before or on the end date.')
        return analytics.business_period('custom', start=start, end=end)
    return analytics.business_period(arguments.get('period', 'today'))


def operational_report(workshop, arguments):
    period = _period(arguments)
    category = arguments.get('category', 'overview')
    if category == 'overview':
        sections = [analytics.metrics('Workshop overview', analytics.overview(workshop, period))]
    else:
        sections = analytics.REPORTS[category](workshop, period)
    tables = [{'title': section['title'], 'rows': [dict(zip(section['headers'], [
        value if type(value) is int else str(value) for value in row
    ])) for row in section['rows'][:20]], 'has_more': len(section['rows']) > 20} for section in sections]
    return tool_result('get_operational_report', 'The workshop report is on screen.', data={
        'summary': {'period_start': str(period.start), 'period_end': str(period.end), 'timezone': 'Asia/Dhaka'},
        'report_tables': tables,
    })


def compare_collections(workshop, arguments):
    current, previous = (analytics.business_period(preset) for preset in ('month', 'previous_month'))
    current_total, previous_total = (analytics.collected_total(workshop, period) for period in (current, previous))
    return tool_result('compare_monthly_collections', 'The current and previous month totals are on screen.', data={
        'summary': {'this_month_collected': money(current_total), 'previous_month_collected': money(previous_total),
                    'difference': money(current_total - previous_total), 'currency': 'BDT'},
    })


def business_preferences(workshop, arguments):
    defaults = document_defaults(workshop)
    return tool_result('get_business_preferences', 'The workshop document preferences are on screen.', data={
        'summary': {'quotation_validity_days': defaults.quotation_validity_days, 'currency': 'BDT',
                    'timezone': 'Asia/Dhaka', 'invoice_footer_configured': bool(defaults.invoice_footer),
                    'quotation_terms_configured': bool(defaults.quotation_terms),
                    'payment_instructions_configured': bool(defaults.payment_instructions)},
    })


TOOLS = {
    'list_unread_notifications': spec(list_unread, 'List recent unread workshop notifications for the signed-in owner.', {}),
    'count_unread_notifications': spec(count_unread, 'Count the signed-in owner’s unread notifications.', {}),
    'get_notification_details': spec(get_notification, 'Read a notification by its ID.', {'notification_id': RECORD_ID}, ('notification_id',)),
    'mark_notifications_read': spec(prepare_mark_read, 'Propose marking one or all existing unread notifications as read.',
                                     {'notification_id': RECORD_ID, 'all': {'type': 'boolean'}}, apply=apply_mark_read),
    'get_operational_report': spec(operational_report, 'Get an authorized report by category and Asia/Dhaka dates. Use technicians for completed jobs per technician, inventory for frequently used parts, and customers for current balances.',
                                   {'category': enum(analytics.CATEGORIES), 'period': enum(key for key in analytics.PERIODS if key != 'custom'), **DATE_RANGE}),
    'compare_monthly_collections': spec(compare_collections, 'Compare collections received this month and last month in BDT.', {}),
    'get_business_preferences': spec(business_preferences, 'Read non-sensitive business document preferences, excluding any text of payment instructions.', {}),
}
