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
    })),
    'item': RecordKind('inventory item', 'item_id', 'part_name', 'get_inventory_item', frozenset({
        'search_inventory', 'get_inventory_item', 'get_low_stock_items', 'get_out_of_stock_items',
        'create_inventory_item', 'update_inventory_item', 'adjust_inventory_stock',
    })),
}
ACTION_KINDS = {action: entity for entity, kind in KINDS.items() for action in kind.actions}
READ_PREFIX = r'(?:(?:(?:can|could|would) you )?(?:please )?(?:find|show(?: me)?|look up|get|tell me about) )?'
CREATED_CUSTOMER = re.compile(READ_PREFIX + r'(?:the )?(?:new )?customer i (?:just )?(?:added|created|registered)')
RECENT_READS = {
    'customer': re.compile(READ_PREFIX + r'(?:that|the previous|the same) customer'),
    'job_card': re.compile(READ_PREFIX + r'(?:that|the previous|the same) job card'),
    'item': re.compile(READ_PREFIX + r'(?:that|the previous|the same) (?:inventory )?item'),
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
    for result in results:
        action, code = result['action'], result['code']
        entity = ACTION_KINDS.get(action)
        if entity is None or code not in {'ok', 'ambiguous', 'not_found'}:
            continue
        kind = KINDS[entity]
        data = result['data']
        records = [data[entity]] if entity in data else data.get('matches', [])
        recent = references.setdefault(entity, {})
        if len(records) != 1 or data.get('has_more') or code != 'ok':
            selected[entity] = {}
            continue
        record = records[0]
        record_id = record.get('id')
        if type(record_id) is not int or not 1 <= record_id <= MAX_ID:
            continue
        reference = {
            'entity': entity, 'id': record_id,
            'display_name': str(record.get(kind.display) or kind.label)[:255],
        }
        selected.setdefault(entity, {})[record_id] = reference
        if action.startswith('create_') or (recent.get('created') or {}).get('id') == record_id:
            recent['created'] = reference

    for entity, records in selected.items():
        references[entity]['recent'] = next(iter(records.values())) if len(records) == 1 else None
    if selected:
        entity = next(iter(selected))
        references['focus'] = entity if len(selected) == 1 and references[entity]['recent'] else None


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
