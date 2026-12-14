import re

from django.core.exceptions import ValidationError
from django.db.models import Q, Value
from django.db.models.functions import Replace

from customers.forms import CustomerSearchForm, WorkshopCustomerForm
from customers.models import WorkshopCustomer

from .input_schema import MAX_ID, MAX_MATCHES, text_error
from .results import PreparedWrite, ToolError, tool_result


CUSTOMER_FIELDS = WorkshopCustomerForm.Meta.fields
SELECTOR_FIELDS = ('customer_id', 'query')
PHONE_SEPARATORS = '+ ().-'
PHONE_TRANSLATION = str.maketrans('', '', PHONE_SEPARATORS)


def _check_keys(value, allowed, field='arguments'):
    if not isinstance(value, dict) or set(value) - set(allowed):
        raise ToolError('invalid_input', 'Check the supplied fields.', field_errors={field: ['Use an object with supported fields only.']})


def _customer_id(value):
    if type(value) is not int or not 1 <= value <= MAX_ID:
        raise ToolError('invalid_input', 'Enter a valid customer ID.', field_errors={'customer_id': ['Enter a positive customer ID.']})
    return value


def _with_phone_digits(customers):
    expression = 'phone'
    for separator in PHONE_SEPARATORS:
        expression = Replace(expression, Value(separator), Value(''))
    return customers.alias(phone_digits=expression)


def _matching_customers(customers, arguments):
    if 'customer_id' in arguments:
        if 'query' in arguments:
            raise ToolError('invalid_input', 'Provide either a customer ID or a search query.')
        return customers.filter(pk=_customer_id(arguments['customer_id']))

    query = arguments.get('query', '')
    if error := text_error(query):
        raise ToolError('invalid_input', 'Enter a valid search query.', field_errors={'query': [error]})
    form = CustomerSearchForm({'q': query})
    if not form.is_valid():
        raise ToolError('invalid_input', 'Check the search query.', field_errors={'query': list(form.errors['q'])})
    query = form.cleaned_data['q']
    if not query:
        raise ToolError('missing_fields', 'Provide a search query or customer ID.', missing_fields=['query'])

    match = Q(full_name__icontains=query) | Q(phone__icontains=query) | Q(email__icontains=query)
    if query.isascii() and query.isdecimal() and 1 <= int(query) <= MAX_ID:
        match |= Q(pk=int(query))
    digits = query.translate(PHONE_TRANSLATION)
    if re.fullmatch(r'[0-9]+', digits):
        customers = _with_phone_digits(customers)
        match |= Q(phone_digits__contains=digits)
    return customers.filter(match)


def _options(customers):
    rows = list(customers.values('id', 'full_name', 'phone', 'email')[:MAX_MATCHES + 1])
    return rows[:MAX_MATCHES], len(rows) > MAX_MATCHES


def _get_customer(customers, customer_id):
    customer = customers.filter(pk=customer_id).first()
    if customer is None:
        raise ToolError('not_found', 'No customer matched in your workshop.')
    return customer


def select_customer(customers, arguments):
    options, has_more = _options(_matching_customers(customers, arguments))
    if not options:
        raise ToolError('not_found', 'No customer matched in your workshop.')
    if len(options) > 1:
        raise ToolError(
            'ambiguous', 'Multiple customers matched. Choose a customer ID.',
            ambiguous_matches=options, data={'has_more': has_more},
        )
    return _get_customer(customers, options[0]['id'])


def _details(customer):
    return {
        'id': customer.pk,
        **{field: getattr(customer, field) for field in CUSTOMER_FIELDS},
        'created_at': customer.created_at.isoformat(),
        'updated_at': customer.updated_at.isoformat(),
    }


def search_customers(workshop, arguments):
    _check_keys(arguments, SELECTOR_FIELDS)
    options, has_more = _options(_matching_customers(workshop.customers.all(), arguments))
    if not options:
        message = 'No customers matched in your workshop.'
    elif len(options) > 1:
        message = 'Multiple customers matched. Use a customer ID to select one.'
    else:
        message = 'One customer matched in your workshop.'
    return tool_result(
        'search_customers', message, data={'matches': options, 'has_more': has_more},
        ambiguous_matches=options if len(options) > 1 else (),
    )


def get_customer_details(workshop, arguments):
    _check_keys(arguments, SELECTOR_FIELDS)
    customer = select_customer(workshop.customers.all(), arguments)
    return tool_result('get_customer_details', 'Customer details found.', data={'customer': _details(customer)})


def count_customers(workshop, arguments):
    _check_keys(arguments, ())
    return tool_result('count_customers', 'Counted workshop customers.', data={'count': workshop.customers.count()})


def _validated_customer(customer, values, *, partial=False):
    _check_keys(values, CUSTOMER_FIELDS, 'changes' if partial else 'arguments')
    invalid = {field: [error] for field, value in values.items() if (error := text_error(value))}
    if invalid:
        raise ToolError('invalid_input', 'Check the customer information.', field_errors=invalid)

    original = {field: getattr(customer, field) for field in CUSTOMER_FIELDS} if partial else {}
    form = WorkshopCustomerForm(data={**original, **values}, instance=customer)
    if not form.is_valid():
        missing = [field for field, errors in form.errors.as_data().items() if any(error.code == 'required' for error in errors)]
        if ('email' in form.errors and customer.preferred_contact_method == WorkshopCustomer.ContactMethod.EMAIL
                and not form.data.get('email', '').strip()):
            missing.append('email')
        raise ToolError(
            'missing_fields' if missing else 'invalid_input', 'Check the customer information.',
            missing_fields=missing, field_errors={field: list(errors) for field, errors in form.errors.items()},
        )
    # The form cleans the whole record. Restore fields the user did not ask to change.
    for field in original.keys() - values.keys():
        setattr(customer, field, original[field])
    try:
        customer.full_clean()
    except ValidationError as error:
        raise ToolError('invalid_input', 'Check the customer information.', field_errors=error.message_dict) from error
    return {field: form.cleaned_data[field] for field in values} if partial else form.cleaned_data


def _check_duplicates(customers, values, previous=None):
    previous = previous or {}
    match = Q()
    for field in ('full_name', 'email'):
        value = values.get(field, '')
        if value and value.casefold() != previous.get(field, '').casefold():
            match |= Q(**{f'{field}__iexact': value})
    phone = values.get('phone', '').translate(PHONE_TRANSLATION)
    if phone and phone != previous.get('phone', '').translate(PHONE_TRANSLATION):
        customers = _with_phone_digits(customers)
        match |= Q(phone_digits=phone)
    if match:
        options, has_more = _options(customers.filter(match))
        if options:
            raise ToolError(
                'possible_duplicate', 'A customer may already have these details. Review the matching records.',
                ambiguous_matches=options, data={'has_more': has_more},
            )


def create_customer(workshop, arguments):
    fields = _validated_customer(WorkshopCustomer(workshop=workshop), arguments)
    _check_duplicates(workshop.customers.all(), fields)
    return PreparedWrite({'fields': fields}, {'fields': fields})


def update_customer(workshop, arguments):
    _check_keys(arguments, (*SELECTOR_FIELDS, 'changes'))
    if 'changes' not in arguments or arguments['changes'] == {}:
        raise ToolError('missing_fields', 'Provide the customer fields you want to change.', missing_fields=['changes'])
    customers = workshop.customers.all()
    customer = select_customer(customers, arguments)
    original = {field: getattr(customer, field) for field in CUSTOMER_FIELDS}
    fields = _validated_customer(customer, arguments['changes'], partial=True)
    changes = {field: value for field, value in fields.items() if original[field] != value}
    if not changes:
        raise ToolError('no_changes', 'The customer already has those details.')
    before = {field: original[field] for field in changes}
    _check_duplicates(customers.exclude(pk=customer.pk), changes, previous=before)
    operation = {'customer_id': customer.pk, 'changes': changes, 'before': before}
    return PreparedWrite(operation, {**operation, 'customer_name': original['full_name']})


def _check_validated_fields(actual, approved):
    if actual != approved:
        raise ToolError('stale_confirmation', 'The validated details have changed. Request a new preview.')


def apply_create(workshop, operation):
    customer = WorkshopCustomer(workshop=workshop)
    fields = _validated_customer(customer, operation['fields'])
    _check_validated_fields(fields, operation['fields'])
    _check_duplicates(workshop.customers.all(), fields)
    customer.save()
    return tool_result('create_customer', 'Customer registered.', data={'customer': _details(customer)})


def apply_update(workshop, operation):
    customers = workshop.customers.all()
    customer = _get_customer(customers.select_for_update(no_key=True), operation['customer_id'])
    before = operation['before']
    if any(getattr(customer, field) != value for field, value in before.items()):
        raise ToolError('stale_confirmation', 'The requested fields changed after the preview. Request a new preview.')
    fields = _validated_customer(customer, operation['changes'], partial=True)
    _check_validated_fields(fields, operation['changes'])
    _check_duplicates(customers.exclude(pk=customer.pk), fields, previous=before)
    customer.save(update_fields={*fields, 'updated_at'})
    return tool_result('update_customer', 'Customer details updated.', data={'customer': _details(customer)})
