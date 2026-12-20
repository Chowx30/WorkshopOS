"""Bounded record references derived from authorized tool results."""

import json
import re
from dataclasses import dataclass

from .input_schema import MAX_ID
from .results import ToolError


@dataclass(frozen=True)
class RecordKind:
    label: str
    selector: str
    display: str
    lookup: str
    actions: frozenset


KINDS = {
    'customer': RecordKind('customer', 'customer_id', 'full_name', 'get_customer_details', frozenset({
        'search_customers', 'get_customer_details', 'create_customer', 'update_customer',
    })),
    'job_card': RecordKind('job card', 'job_id', 'reference', 'get_job_card_details', frozenset({
        'search_job_cards', 'get_job_card_details', 'create_job_card', 'update_job_card', 'update_job_status',
        'get_vehicle_active_repairs', 'get_vehicle_service_history', 'list_repairs', 'get_job_technician',
        'get_repair_timeline', 'publish_customer_update', 'set_estimated_completion', 'assign_technician', 'get_job_parts', 'set_job_parts',
    })),
    'item': RecordKind('inventory item', 'item_id', 'part_name', 'get_inventory_item', frozenset({
        'search_inventory', 'get_inventory_item', 'get_low_stock_items', 'get_out_of_stock_items',
        'create_inventory_item', 'update_inventory_item', 'adjust_inventory_stock', 'set_part_billing_price',
    })),
    'vehicle': RecordKind('vehicle', 'vehicle_id', 'registration_number', 'get_vehicle_details', frozenset({
        'search_vehicles', 'get_vehicle_details', 'register_vehicle', 'update_vehicle',
    })),
    'booking': RecordKind('booking', 'booking_id', 'reference', 'get_booking_details', frozenset({
        'search_bookings', 'get_booking_details', 'accept_booking', 'reject_booking', 'cancel_booking', 'convert_booking',
    })),
    'technician': RecordKind('technician', 'technician_id', 'full_name', 'get_technician_details', frozenset({
        'search_technicians', 'get_technician_details', 'create_technician', 'update_technician', 'set_technician_status',
    })),
    'invoice': RecordKind('invoice', 'invoice_id', 'reference', 'get_invoice_details', frozenset({
        'search_invoices', 'get_invoice_details', 'get_job_invoice', 'create_invoice_draft', 'add_invoice_charge',
        'correct_invoice_charge', 'set_invoice_discount', 'issue_invoice',
    })),
    'quotation': RecordKind('quotation', 'quotation_id', 'reference', 'get_quotation_details', frozenset({
        'search_quotations', 'get_quotation_details', 'create_quotation_draft', 'add_quotation_line',
        'set_quotation_discount', 'send_quotation', 'revise_quotation', 'convert_quotation_to_draft',
    })),
    'notification': RecordKind('notification', 'notification_id', 'update', 'get_notification_details', frozenset({
        'list_unread_notifications', 'get_notification_details',
    })),
    'payment': RecordKind('payment', 'payment_id', 'invoice_reference', 'get_payment_details', frozenset({
        'get_payment_details', 'record_invoice_payment', 'get_invoice_payments',
    })),
}
ACTION_KINDS = {action: entity for entity, kind in KINDS.items() for action in kind.actions}
READ_PREFIX = r'(?:(?:(?:can|could|would) you )?(?:please )?(?:find|show(?: me)?|look up|get|tell me about) )?'
CREATED_CUSTOMER = re.compile(READ_PREFIX + r'(?:the )?(?:new )?customer i (?:just )?(?:added|created|registered)')
RECENT_READS = {
    'customer': re.compile(READ_PREFIX + r'(?:that|the previous|the same) customer'),
    'job_card': re.compile(READ_PREFIX + r'(?:that|the previous|the same) job card'),
    'item': re.compile(READ_PREFIX + r'(?:that|the previous|the same) (?:inventory )?item'),
    **{entity: re.compile(READ_PREFIX + rf'(?:that|the previous|the same) {entity}')
       for entity in ('vehicle', 'booking', 'technician', 'invoice', 'payment', 'quotation', 'notification')},
}
PHONE_FOLLOWUP = re.compile(
    r"(?:(?:what(?:'s| is)|(?:can you )?(?:tell|give|show) me|(?:can you )?find) )?"
    r"(?:his|her|his or her|their|that customer's) phone number"
)
STOCK_FOLLOWUP = re.compile(
    r'(?:(?:can|could|would) you )?(?:please )?(add|increase|decrease|subtract|remove) '
    r'[a-z0-9 -]+ (?:units?|pieces?) (?:to|from|of|by) (it|that (?:inventory )?item)'
)


@dataclass(frozen=True)
class ContextualRecord:
    entity: str
    record_id: int
    action: str
    direction: str | None = None
    phone_requested: bool = False

    @property
    def arguments(self):
        return {KINDS[self.entity].selector: self.record_id}


def remember_results(references, results):
    selected = {}
    focus = []
    for result in results:
        action, code = result['action'], result['code']
        primary = ACTION_KINDS.get(action)
        if primary is None or code not in {'ok', 'ambiguous', 'not_found'}:
            continue
        data = result['data']
        for entity, kind in KINDS.items():
            if entity not in data and entity != primary:
                continue
            records = [data[entity]] if entity in data else data.get('matches', [])
            recent = references.setdefault(entity, {})
            if len(records) != 1 or (entity == primary and (data.get('has_more') or code != 'ok')):
                selected[entity] = {}
                continue
            record = records[0]
            record_id = record.get('id')
            if type(record_id) is not int or not 1 <= record_id <= MAX_ID:
                continue
            reference = {'entity': entity, 'id': record_id, 'display_name': str(record.get(kind.display) or kind.label)[:255]}
            selected.setdefault(entity, {})[record_id] = reference
            if entity == primary and (action.startswith(('create_', 'register_')) or (recent.get('created') or {}).get('id') == record_id):
                recent['created'] = reference
        # The Job Card produced by conversion is the next workflow step.
        focus.append('job_card' if action == 'convert_booking' and 'job_card' in data else primary)

    for entity, records in selected.items():
        references[entity]['recent'] = next(iter(records.values())) if len(records) == 1 else None
    if focus:
        primary = focus[-1]
        references['focus'] = primary if len(set(focus)) == 1 and references.get(primary, {}).get('recent') else None


def prune_references(references, workshop_id):
    """Remove stale selectors before exposing conversation context to the model."""
    from billing.models import Invoice, Payment
    from bookings.queries import workshop_bookings
    from customers.models import WorkshopCustomer
    from inventory.models import InventoryItem
    from job_cards.queries import workshop_jobs
    from vehicles.queries import workshop_vehicles
    from workshops.models import Technician, Workshop
    from notifications.models import Notification
    from quotations.queries import owner_quotes

    jobs = workshop_jobs(workshop_id)
    invoices = Invoice.objects.filter(job__in=jobs)
    queries = {
        'customer': WorkshopCustomer.objects.filter(workshop_id=workshop_id),
        'vehicle': workshop_vehicles(workshop_id), 'job_card': jobs,
        'item': InventoryItem.objects.filter(workshop_id=workshop_id),
        'booking': workshop_bookings(workshop_id), 'technician': Technician.objects.filter(workshop_id=workshop_id),
        'quotation': owner_quotes(workshop_id), 'notification': Notification.objects.filter(workshop_id=workshop_id, recipient_id__in=
            Workshop.objects.filter(pk=workshop_id).values('owner_id')),
        'invoice': invoices, 'payment': Payment.objects.filter(invoice__in=invoices, invoice__issued_at__isnull=False),
    }
    for entity, queryset in queries.items():
        entries = references.get(entity, {})
        ids = {row['id'] for row in entries.values() if row}
        if not ids:
            continue
        present = set(queryset.filter(pk__in=ids).values_list('pk', flat=True))
        for source, row in entries.items():
            if row and row['id'] not in present:
                entries[source] = None
        if references.get('focus') == entity and not entries.get('recent'):
            references['focus'] = None


def restore_references(history):
    # Older sessions have only the server-produced function responses, which already omit display names.
    references = {}
    for turn in history:
        results = []
        for content in turn:
            if content.get('role') != 'user':
                continue
            for part in content.get('parts', ()):
                if function := part.get('function_response'):
                    response = function.get('response', {})
                    results.append({
                        'action': function.get('name'), 'code': response.get('code'), 'data': response.get('data', {}),
                    })
        remember_results(references, results)
    return references


def contextual_record(command, references):
    text = ' '.join(command.lower().replace('’', "'").split()).rstrip(' .?!')
    source = 'recent'
    action = None
    direction = None
    phone_requested = False
    if CREATED_CUSTOMER.fullmatch(text):
        entity, source = 'customer', 'created'
    elif PHONE_FOLLOWUP.fullmatch(text):
        entity = 'customer'
        phone_requested = True
        if references.get('focus') != entity and "that customer's" not in text:
            raise ToolError('context_required', 'Which customer’s phone number would you like?')
    elif stock := STOCK_FOLLOWUP.fullmatch(text):
        entity, action = 'item', 'adjust_inventory_stock'
        if stock[2] == 'it' and references.get('focus') != entity:
            raise ToolError('context_required', 'Which inventory item should I adjust?')
        direction = 'increase' if stock[1] in ('add', 'increase') else 'decrease'
    else:
        entity = next((key for key, pattern in RECENT_READS.items() if pattern.fullmatch(text)), None)
        if entity is None:
            return None
    reference = references.get(entity, {}).get(source)
    kind = KINDS[entity]
    if not reference:
        raise ToolError('context_required', f'Which {kind.label} do you mean? Give me a name or a record reference.')
    return ContextualRecord(entity, reference['id'], action or kind.lookup, direction, phone_requested)


def reference_instructions(references, target):
    # Keep names and other display data in Django. Only share typed selectors with Gemini.
    selectors = {}
    for entity, kind in KINDS.items():
        if records := references.get(entity):
            selectors[entity] = {
                source: {kind.selector: record['id']} for source, record in records.items() if record
            }
    if not selectors:
        return ''
    context = {'records': selectors, 'last_discussed_entity': references.get('focus')}
    if target:
        context['target_for_this_command'] = {'action': target.action, 'direction': target.direction, **target.arguments}
    return '\nTrusted WorkshopOS record selectors for this conversation: ' + json.dumps(context)
