import re

from .results import ToolError


MAX_ID = (1 << 63) - 1
MAX_MATCHES = 20
RECORD_ID = {'type': 'integer', 'minimum': 1, 'maximum': MAX_ID}
QUERY = {'type': 'string', 'maxLength': 255}


def object_schema(properties, *, required=(), **constraints):
    return {'type': 'object', 'properties': properties, 'required': list(required), 'additionalProperties': False, **constraints}


def one_selector(properties):
    return {'oneOf': [{'required': [key]} for key in properties]}


def text_error(value):
    if not isinstance(value, str):
        return 'Enter text.'
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return 'Enter valid text.'


def _field_error(value, schema):
    field_type = schema['type']
    types = (field_type,) if isinstance(field_type, str) else field_type
    if value is None and 'null' in types:
        return None
    if 'boolean' in types:
        return None if type(value) is bool else 'Select true or false.'
    if 'integer' in types:
        if type(value) is not int or not schema['minimum'] <= value <= schema['maximum']:
            return f'Enter a whole number from {schema["minimum"]} to {schema["maximum"]}.'
        return None
    if error := text_error(value):
        return error
    if '\x00' in value:
        return 'Remove null characters.'
    if 'maxLength' in schema and len(value) > schema['maxLength']:
        return f'Enter at most {schema["maxLength"]} characters.'
    if 'enum' in schema and value not in schema['enum']:
        return 'Select a supported value.'
    if schema.get('format') == 'date' and not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', value):
        return 'Enter a date in YYYY-MM-DD format.'
    if schema.get('format') == 'date-time' and not re.match(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}', value):
        return 'Enter an ISO 8601 date and time, or null to clear the estimate.'
    return None


def validate_arguments(schema, arguments, path='arguments'):
    properties = schema['properties']
    if not isinstance(arguments, dict) or set(arguments) - properties.keys():
        raise ToolError('invalid_input', 'Check the supplied fields.', field_errors={path: ['Use an object with supported fields only.']})
    missing = [key for key in schema['required'] if key not in arguments]
    if missing or len(arguments) < schema.get('minProperties', 0):
        raise ToolError('missing_fields', 'Provide the required information.', missing_fields=missing or [path])
    errors = {}
    for field, value in arguments.items():
        field_schema = properties[field]
        name = field if path == 'arguments' else f'{path}.{field}'
        if field_schema['type'] == 'object':
            validate_arguments(field_schema, value, path=name)
        elif error := _field_error(value, field_schema):
            errors[name] = [error]
    if errors:
        raise ToolError('invalid_input', 'Check the supplied fields.', field_errors=errors)
