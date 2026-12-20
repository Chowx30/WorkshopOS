"""Choose a tool subset locally and handle unambiguous commands without Gemini."""

import re

from .results import ToolError
from .tools import LEGACY_TOOLS, OPERATIONAL_GROUPS, TOOLS


GROUP_PATTERNS = {
    'customer': r'customer|phone|client|contact',
    'vehicle': r'vehicle|cars?|registration|toyota|honda|vehicle plate',
    'booking': r'bookings?|appointments?|\bBK-[0-9a-f]{16}',
    'technician': r'technician|mechanic|workload|specialization|assign|unassign|electrical',
    'repair': r'repair|diagnos|job cards?|\bJC-\d|completion|progress|timeline',
    'parts': r'parts?|inventory|stock|filters?|return.*units?',
    'invoice': r'invoice|bill|discount|labour|labor|payments?|\bINV-\d|balance|charge|paid|due',
    'report': r'summary|report|collect(?:ion|ed)|attention|this month|this week',
    'quotation': r'quotations?|quotes?|estimates?|QT-[0-9]+|awaiting approval',
    'workspace': r'notifications?|unread|preferences|settings|completed the most|used most frequently',
}
LEGACY_GROUPS = {
    'customer': tuple(name for name in LEGACY_TOOLS if 'customer' in name),
    'vehicle': ('search_vehicles',),
    'repair': tuple(name for name in LEGACY_TOOLS if 'job_' in name),
    'parts': tuple(name for name in LEGACY_TOOLS if name not in ('search_vehicles',) and
                   ('inventory' in name or 'stock' in name)),
}
RELATED = {
    'customer': ('search_vehicles', 'search_job_cards'),
    'vehicle': ('search_customers', 'get_customer_details', 'search_job_cards', 'get_job_technician', 'search_technicians'),
    'booking': ('search_customers', 'search_vehicles', 'get_job_card_details'),
    'repair': ('search_vehicles', 'get_vehicle_active_repairs', 'get_job_parts', 'get_job_invoice', 'assign_technician'),
    'technician': ('search_job_cards', 'get_job_technician', 'list_repairs', 'get_vehicle_active_repairs'),
    'parts': ('search_job_cards', 'get_job_card_details', 'get_vehicle_active_repairs', 'get_job_invoice'),
    'invoice': ('search_job_cards', 'get_job_card_details', 'get_collections'),
    'report': ('count_customers', 'count_vehicles', 'count_job_cards', 'count_bookings', 'count_technicians',
               'search_invoices', 'list_repairs', 'get_low_stock_items', 'get_out_of_stock_items',
               'get_operational_report', 'compare_monthly_collections'),
    'quotation': ('search_job_cards', 'get_job_card_details', 'search_inventory', 'get_job_invoice'),
    'workspace': ('get_workshop_summary',),
}
FOCUS_GROUP = {'customer': 'customer', 'vehicle': 'vehicle', 'job_card': 'repair', 'item': 'parts',
               'booking': 'booking', 'technician': 'technician', 'invoice': 'invoice', 'payment': 'invoice',
               'quotation': 'quotation', 'notification': 'workspace'}
PRONOUN = re.compile(r'\b(?:it|its|that|this|previous|same|those|there|his|her)\b', re.I)
CHOICE_COMMAND = re.compile(
    r'convert booking (BK-[0-9A-F]{16}) with customer (new|[1-9][0-9]{0,18}) and vehicle '
    r'(new|[1-9][0-9]{0,18})( separate records)?', re.I,
)
METHODS = {'cash': 'cash', 'card': 'card', 'bkash': 'bkash', 'nagad': 'nagad', 'bank transfer': 'bank', 'other': 'other'}
PAYMENT_WITH_REFERENCE = re.compile(
    r'record (full|[0-9]{1,12}(?:\.[0-9]{1,2})?) (?:bdt |taka )?(?:via )?'
    r'(cash|card|bkash|nagad|bank transfer|other) (?:payment )?for (?:invoice )?(INV-[0-9]{1,19}) '
    r'(?:with )?(?:transaction |payment )?(?:reference|ref)\s*[:=]?\s*(\S{1,100})', re.I,
)
PAYMENT_REFERENCE = re.compile(
    r'\b(?:transaction|payment|transfer|receipt)\s*(?:reference|ref|id|number|no\.?|code)\b|'
    r'\b(?:trx|txn)\s*[:=]|(?:\b(?:bKash|Nagad|card|cash|bank transfer)\b.*\bref(?:erence)?\b)|'
    r'\b(?:record|log)\b.*\bpayment\b.*\b(?:ref(?:erence)?|trx|txn)\b', re.I,
)
PART_FOLLOWUP = re.compile(r'(add|issue|return) (\d{1,10}|one|two|three|four|five|six|seven|eight|nine|ten) '
                           r'(?:more )?(.+?) (?:to|from) (?:it|this job|that job|that job card)')
SMALL_NUMBERS = dict(zip(('one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'), range(1, 11)))


def selected_tools(command, focus, target=None):
    groups = {name for name, pattern in GROUP_PATTERNS.items() if re.search(pattern, command, re.I)}
    if focus and PRONOUN.search(command):
        groups.add(FOCUS_GROUP[focus])
    if target:
        groups.add(FOCUS_GROUP[target.entity])
    if not groups:
        # Ambiguous language has one generation with the full catalog, without a second routing call.
        return tuple(TOOLS)
    names = {
        name for group in groups for name in (
            *LEGACY_GROUPS.get(group, ()), *OPERATIONAL_GROUPS.get(group, ()), *RELATED[group],
        )
    }
    return tuple(name for name in TOOLS if name in names)


def _focused(references, entity):
    return (references.get(entity, {}).get('recent') or {}).get('id') if references.get('focus') == entity else None


def local_command(command, references):
    plain = ' '.join(command.strip().rstrip('?!').split())
    text = plain.lower().rstrip('.')
    if match := CHOICE_COMMAND.fullmatch(text):
        return 'convert_booking', {'query': match[1], 'customer_choice': match[2], 'vehicle_choice': match[3], 'separate_records': bool(match[4])}, None
    if match := PAYMENT_WITH_REFERENCE.fullmatch(plain):
        return 'record_invoice_payment', {'query': match[3], 'amount': match[1].lower(), 'method': METHODS[match[2].lower()]}, match[4]
    if re.fullmatch(r"(?:give me |show me )?(?:today'?s|this week'?s|this month'?s) (?:workshop |business )?(?:summary|report)", text):
        period = 'week' if 'week' in text else 'month' if 'month' in text else 'today'
        return 'get_workshop_summary', {'period': period}, None
    if text in {"compare this month's collections with last month", "compare this month’s collections with last month"}:
        return 'compare_monthly_collections', {}, None
    if re.fullmatch(r'how many quotations are (?:waiting|awaiting)(?: for)? approval', text):
        return 'count_quotations', {'status': 'sent'}, None
    if text in {'show unread notifications', 'list unread notifications', 'show my unread notifications'}:
        return 'list_unread_notifications', {}, None
    if text in {'how many unread notifications do i have', 'count unread notifications'}:
        return 'count_unread_notifications', {}, None
    if text in {'which technician completed the most jobs', 'which technician completed the most jobs this month'}:
        return 'get_operational_report', {'category': 'technicians', 'period': 'month' if 'month' in text else 'today'}, None
    if text in {'which spare parts are used most frequently', 'which parts are used most frequently'}:
        return 'get_operational_report', {'category': 'inventory', 'period': 'month'}, None
    if text == 'show me customers with outstanding invoices':
        return 'get_operational_report', {'category': 'customers', 'period': 'today'}, None
    if re.fullmatch(r'(?:how many (?:registered )?(?:cars|vehicles)(?: do we have)?|count (?:registered )?vehicles)', text):
        return 'count_vehicles', {}, None
    if re.fullmatch(r'(?:show |list |find (?:a )?)?(?:pending (?:booking requests|bookings?)|(?:today|tomorrow)\x27?s appointments)', text):
        return 'search_bookings', {'status': 'pending'} if 'pending' in text else {'day': 'tomorrow' if 'tomorrow' in text else 'today'}, None
    if re.fullmatch(r'(?:how much did we collect|show collections) (today|this week|this month)', text):
        return 'get_collections', {'period': 'week' if 'week' in text else 'month' if 'month' in text else 'today'}, None
    if re.fullmatch(r"(?:show |get )?(?:its|that vehicle's) (?:current |active )?repairs?", text):
        if vehicle_id := _focused(references, 'vehicle'):
            return 'get_vehicle_active_repairs', {'vehicle_id': vehicle_id}, None
        raise ToolError('context_required', 'Which vehicle do you mean? Give me its registration or name.')
    job_id = _focused(references, 'job_card')
    if re.fullmatch(r"who(?: is|'s) assigned(?: to (?:it|this job))?", text):
        if job_id:
            return 'get_job_technician', {'job_id': job_id}, None
        raise ToolError('context_required', 'Which Job Card do you mean? Give me its reference.')
    if re.fullmatch(r'(?:how much is the bill(?: now)?|show (?:its|the) invoice)', text):
        if job_id:
            return 'get_job_invoice', {'job_id': job_id}, None
        if invoice_id := _focused(references, 'invoice'):
            return 'get_invoice_details', {'invoice_id': invoice_id}, None
        raise ToolError('context_required', 'Which Job Card or invoice do you mean? Give me its reference.')
    if match := PART_FOLLOWUP.fullmatch(text):
        # Simple stock-unit requests still use the existing focused-inventory adjustment.
        if not re.fullmatch(r'(?:units?|pieces?)', match[3]):
            if not job_id:
                raise ToolError('context_required', 'Which Job Card should receive this parts change? Give me its reference.')
            quantity = SMALL_NUMBERS.get(match[2])
            if quantity is None:
                quantity = int(match[2])
            return 'set_job_parts', {'job_id': job_id, 'item_query': match[3], 'quantity': quantity,
                                     'mode': 'return' if match[1] == 'return' else 'add'}, None
    return None
