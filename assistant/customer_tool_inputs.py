from customers.models import WorkshopCustomer

from .input_schema import QUERY, RECORD_ID, object_schema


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
