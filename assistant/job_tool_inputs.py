from job_cards.models import JobCard

from .input_schema import QUERY, RECORD_ID, object_schema, one_selector


JOB_SELECTOR = {'job_id': RECORD_ID, 'reference': {'type': 'string', 'maxLength': 32}, 'query': QUERY}
CUSTOMER_SELECTOR = {'customer_id': RECORD_ID, 'customer_query': QUERY}
VEHICLE_SELECTOR = {'vehicle_id': RECORD_ID, 'vehicle_query': QUERY}
STATUS = {'type': 'string', 'enum': list(JobCard.Status.values)}
DATE = {'type': 'string', 'format': 'date'}
ESTIMATE = {'type': ['string', 'null'], 'format': 'date-time', 'maxLength': 64}
EDIT_FIELDS = ('complaint', 'diagnosis', 'work_description', 'notes', 'estimated_completion')
EDIT_PROPERTIES = {field: {'type': 'string'} for field in EDIT_FIELDS}
EDIT_PROPERTIES['estimated_completion'] = ESTIMATE


JOB_TOOL_PARAMETERS = {
    'search_vehicles': object_schema({
        'vehicle_id': RECORD_ID, 'query': QUERY, 'customer_id': RECORD_ID, 'registration_number': QUERY,
        'make': QUERY, 'model': QUERY, 'customer_name': QUERY,
    }, minProperties=1),
    'search_job_cards': object_schema({
        **JOB_SELECTOR, 'customer_id': RECORD_ID, 'customer_name': QUERY, 'registration_number': QUERY,
        'status': STATUS, 'date_from': DATE, 'date_to': DATE,
    }),
    'get_job_card_details': object_schema(JOB_SELECTOR, **one_selector(JOB_SELECTOR)),
    'count_job_cards': object_schema({}),
    'create_job_card': object_schema(
        {**CUSTOMER_SELECTOR, **VEHICLE_SELECTOR, **EDIT_PROPERTIES, 'status': STATUS}, required=('complaint',),
        allOf=[one_selector(CUSTOMER_SELECTOR), one_selector(VEHICLE_SELECTOR)],
    ),
    'update_job_card': object_schema(
        {**JOB_SELECTOR, 'changes': object_schema(EDIT_PROPERTIES, minProperties=1)},
        required=('changes',), **one_selector(JOB_SELECTOR),
    ),
    'update_job_status': object_schema({**JOB_SELECTOR, 'status': STATUS}, required=('status',), **one_selector(JOB_SELECTOR)),
}
