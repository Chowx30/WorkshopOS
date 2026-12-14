import re

from google.genai import types

from customers.models import WorkshopCustomer
from inventory.queries import STOCK_FILTERS
from job_cards.models import JobCard

from .input_schema import MAX_MATCHES, QUERY, RECORD_ID, object_schema
from .tools import TOOLS


CUSTOMER_SELECTOR = {'customer_id': RECORD_ID, 'query': QUERY}
CUSTOMER_FIELDS = {
    'full_name': {'type': 'string', 'maxLength': 255},
    'phone': {'type': 'string', 'maxLength': 32},
    'email': {'type': 'string', 'maxLength': 254},
    'address': {'type': 'string'},
    'city': {'type': 'string', 'maxLength': 100},
    # Gemini rejects empty strings in enums. Django still validates the choices and accepts blank.
    'preferred_contact_method': {
        'type': 'string',
        'description': (
            f'Use one of {", ".join(WorkshopCustomer.ContactMethod.values)} '
            'or an empty string to clear the preference.'
        ),
    },
    'notes': {'type': 'string'},
}
CUSTOMER_PARAMETERS = {
    'search_customers': object_schema(CUSTOMER_SELECTOR),
    'get_customer_details': object_schema(CUSTOMER_SELECTOR),
    'count_customers': object_schema({}),
    'create_customer': object_schema(CUSTOMER_FIELDS, required=('full_name', 'phone')),
    'update_customer': object_schema({
        **CUSTOMER_SELECTOR, 'changes': object_schema(CUSTOMER_FIELDS, minProperties=1),
    }, required=('changes',)),
}

DESCRIPTIONS = {
    'search_customers': 'Find customers by customer ID or a name, phone, or email query. Supply one selector.',
    'get_customer_details': 'Look up one customer. Supply exactly one of customer_id or query.',
    'count_customers': 'Count customers at the current workshop.',
    'create_customer': 'Prepare a customer registration using the supplied full name and phone.',
    'update_customer': 'Prepare customer field changes. Supply exactly one of customer_id or query.',
    'search_vehicles': 'Find existing vehicles using a registration, customer, or other vehicle filter.',
    'search_job_cards': 'Find job cards by reference, customer, vehicle, status, or check-in date range.',
    'get_job_card_details': 'Look up one job. Supply exactly one of job_id, reference, or query.',
    'count_job_cards': 'Count current workshop job cards by status.',
    'create_job_card': 'Prepare a job card. Supply a complaint, one customer selector and one vehicle selector.',
    'update_job_card': 'Prepare edits to a job card. Supply exactly one of job_id, reference, or query.',
    'update_job_status': 'Prepare a job status change. Supply exactly one of job_id, reference, or query.',
    'search_inventory': 'Find inventory items using the supplied filters.',
    'get_inventory_item': 'Look up one part. Supply exactly one of item_id, part_number, or query.',
    'count_inventory': 'Count inventory items, units, and stock states at the current workshop.',
    'get_low_stock_items': 'List items with positive stock at or below their reorder level.',
    'get_out_of_stock_items': 'List items with zero stock.',
    'create_inventory_item': 'Prepare a new inventory item with a part name and number.',
    'update_inventory_item': 'Prepare item edits. Supply exactly one of item_id, part_number, or query.',
    'adjust_inventory_stock': 'Prepare a stock increase or decrease. Supply one item selector and a positive quantity.',
}

SCHEMA_FIELDS = {
    'description': 'description', 'required': 'required', 'enum': 'enum', 'format': 'format',
    'minimum': 'minimum', 'maximum': 'maximum', 'maxLength': 'max_length', 'minProperties': 'min_properties',
}


def _gemini_schema(schema):
    # Selector rules are described to Gemini and enforced by the existing tools.
    field_type = schema['type']
    nullable = isinstance(field_type, list)
    if nullable:
        field_type = next(option for option in field_type if option != 'null')
    fields = {target: schema[key] for key, target in SCHEMA_FIELDS.items() if key in schema}
    if 'properties' in schema:
        fields['properties'] = {key: _gemini_schema(value) for key, value in schema['properties'].items()}
    return types.Schema(type=field_type.upper(), nullable=True if nullable else None, **fields)


def declarations():
    for name, tool in TOOLS.items():
        schema = tool.parameters if tool.parameters is not None else CUSTOMER_PARAMETERS[name]
        description = DESCRIPTIONS[name]
        if tool.apply is not None:
            description += ' This only prepares a preview for explicit user approval.'
        yield types.FunctionDeclaration(
            name=name, description=description,
            parameters=_gemini_schema(schema) if schema['properties'] else None,
        )


NUMBER_FIELDS = frozenset({
    'id', 'count', 'total', 'active', 'total_items', 'total_units', 'year',
    'quantity', 'reorder_level', 'target_stock', 'current_stock', 'proposed_stock', 'adjustment_quantity',
    *JobCard.Status.values, *STOCK_FILTERS,
})
OBJECT_FIELDS = frozenset({'customer', 'vehicle', 'job_card', 'item', 'counts', 'adjustment', 'existing_item'})
LIST_FIELDS = frozenset({'matches', 'possible_duplicates'})
ENUM_FIELDS = {
    'status': JobCard.Status.values,
    'stock_status_code': STOCK_FILTERS,
    'resulting_stock_status_code': STOCK_FILTERS,
    'direction': ('increase', 'decrease'),
    'currency': ('BDT',),
}


def _provider_data(data):
    projected = {}
    for key, value in data.items():
        if key in NUMBER_FIELDS and type(value) is int:
            projected[key] = value
        elif key == 'has_more' and type(value) is bool:
            projected[key] = value
        elif key in OBJECT_FIELDS and isinstance(value, dict):
            projected[key] = _provider_data(value)
        elif key in LIST_FIELDS and isinstance(value, list):
            projected[key] = [_provider_data(row) for row in value[:MAX_MATCHES]]
        elif isinstance(value, str):
            if key in ENUM_FIELDS and value in ENUM_FIELDS[key]:
                projected[key] = value
            elif key == 'reference' and re.fullmatch(r'JC-[0-9]{1,19}', value):
                projected[key] = value
            elif key == 'unit_price' and re.fullmatch(r'[0-9]{1,12}\.[0-9]{2}', value):
                projected[key] = value
    return projected


def provider_result(result):
    """Project trusted tool results to typed, non-personal data for Gemini."""
    tool = TOOLS.get(result['action'])
    schema = (tool.parameters if tool else None) or CUSTOMER_PARAMETERS.get(result['action'], {})
    properties = schema.get('properties', {})
    changes = properties.get('changes', {}).get('properties', {})
    fields = {'arguments', *properties, *changes, *(f'changes.{key}' for key in changes)}
    return {
        'code': result['code'],
        'success': result['success'],
        'confirmation_required': result['confirmation_required'],
        'data': _provider_data(result['data']),
        'missing_fields': [field for field in result['missing_fields'] if field in fields],
        'invalid_fields': [field for field in result['field_errors'] if field in fields],
        'ambiguous_matches': [_provider_data(row) for row in result['ambiguous_matches'][:MAX_MATCHES]],
    }
