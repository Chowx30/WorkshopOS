import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db.models import Q
from django.utils import timezone

from workshops.operating_hours import WORKSHOP_TIME_ZONE

from .input_schema import MAX_ID, MAX_MATCHES, QUERY, RECORD_ID, object_schema
from .results import ToolError, tool_result
from .tool_spec import Tool


DATE = {'type': 'string', 'format': 'date', 'maxLength': 10}
DATE_RANGE = {'date_from': DATE, 'date_to': DATE}
MONEY = {'type': 'string', 'maxLength': 16, 'description': 'A BDT amount as decimal digits with up to two decimal places.'}


def enum(values):
    return {'type': 'string', 'enum': list(values)}


def integer(minimum, maximum):
    return {'type': 'integer', 'minimum': minimum, 'maximum': maximum}


def spec(run, description, properties, required=(), *, apply=None, prelock=None):
    return Tool(run, apply, object_schema(properties, required=required), description, prelock)


def money(value):
    return None if value is None else format(value, '.2f')


def local_stamp(value):
    return timezone.localtime(value, WORKSHOP_TIME_ZONE).isoformat(timespec='minutes') if value else None


def day(value):
    try:
        parsed = date.fromisoformat(value)
        if not 2 <= parsed.year <= 9998:
            raise ValueError
    except (TypeError, ValueError):
        raise ToolError('invalid_input', 'Enter a valid date in YYYY-MM-DD format.') from None
    return parsed


def start_of(day_value):
    return datetime.combine(day_value, time.min, tzinfo=WORKSHOP_TIME_ZONE)


def today():
    return timezone.localdate(timezone=WORKSHOP_TIME_ZONE)


def date_filter(queryset, field, arguments):
    start = day(arguments['date_from']) if 'date_from' in arguments else None
    end = day(arguments['date_to']) if 'date_to' in arguments else None
    if start and end and start > end:
        raise ToolError('invalid_input', 'The start date must be on or before the end date.')
    if start:
        queryset = queryset.filter(**{field + '__gte': start_of(start)})
    if end:
        queryset = queryset.filter(**{field + '__lt': start_of(end + timedelta(days=1))})
    return queryset


def filter_day(queryset, field, day_value):
    return queryset.filter(**{field + '__gte': start_of(day_value), field + '__lt': start_of(day_value + timedelta(days=1))})


def bounded(queryset, describe):
    rows = list(queryset[:MAX_MATCHES + 1])
    return [describe(row) for row in rows[:MAX_MATCHES]], len(rows) > MAX_MATCHES


def listed(action, queryset, describe, label, *, ambiguous=False):
    matches, more = bounded(queryset, describe)
    message = f'Found {len(matches)}{" or more" if more else ""} {label}.' if matches else f'No {label} matched.'
    return tool_result(action, message, data={'matches': matches, 'has_more': more},
                       ambiguous_matches=matches if ambiguous and len(matches) > 1 else ())


def pick(queryset, arguments, selector, label, describe, *, search):
    has_id, has_query = selector in arguments, 'query' in arguments
    if has_id == has_query:
        raise ToolError('invalid_input' if has_id else 'missing_fields', f'Provide one {label} ID or search term.',
                        missing_fields=[] if has_id else [selector])
    if has_id:
        queryset = queryset.filter(pk=arguments[selector])
    else:
        query = arguments['query'].strip()
        if not query or query.casefold() in {'it', 'that', 'this', f'that {label}', f'this {label}', f'the same {label}'}:
            raise ToolError('context_required', f'Which {label} do you mean? Use a specific name or reference.')
        queryset = search(queryset, query)
    records = list(queryset[:MAX_MATCHES + 1])
    if not records:
        raise ToolError('not_found', f'No {label} matched in your workshop.')
    if len(records) > 1:
        raise ToolError('ambiguous', f'Multiple {label} records matched. Choose one.',
                        ambiguous_matches=[describe(row) for row in records[:MAX_MATCHES]],
                        data={'has_more': len(records) > MAX_MATCHES})
    return records[0]


def selectors(field):
    return {field: RECORD_ID, 'query': QUERY}


def simple_search(queryset, query, *fields):
    match = Q()
    for field in fields:
        match |= Q(**{field + '__icontains': query})
    if query.isascii() and query.isdecimal() and 0 < int(query) <= MAX_ID:
        match |= Q(pk=int(query))
    return queryset.filter(match)


def check_snapshot(actual, expected):
    if actual != expected:
        raise ToolError('stale_confirmation', 'The record changed after the preview. Request a fresh preview.')


def parse_money(value, *, allow_zero=True):
    if not re.fullmatch(r'[0-9]{1,12}(?:\.[0-9]{1,2})?', value):
        raise ValidationError('Enter a BDT amount with up to two decimal places.')
    amount = Decimal(value)
    if amount == 0 and not allow_zero:
        raise ValidationError('Enter a positive BDT amount.')
    return amount
