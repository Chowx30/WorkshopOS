from customers.models import WorkshopCustomer
from job_cards.models import JobCard
from job_cards.queries import completed_service_jobs, workshop_jobs
from vehicles.forms import VehicleEditForm, VehicleForm

from .customer_tools import select_customer
from .input_schema import object_schema
from .job_tool_inputs import CUSTOMER_SELECTOR
from .job_tools import _job_option, _vehicle_option, _vehicle_search, _vehicles
from .operation_helpers import check_snapshot, integer, listed, pick, selectors, spec
from .results import PreparedWrite, ToolError, tool_result


SELECTOR = selectors('vehicle_id')
FIELDS = {
    'registration_number': {'type': 'string', 'maxLength': 64},
    'make': {'type': 'string', 'maxLength': 100},
    'model': {'type': 'string', 'maxLength': 100},
    'year': {**integer(1, 9999), 'type': ['integer', 'null']},
    'color': {'type': 'string', 'maxLength': 64},
}


def _vehicle(workshop, arguments, *, lock=False):
    rows = _vehicles(workshop)
    if lock:
        rows = rows.select_for_update(of=('self',), no_key=True)
    return pick(rows, arguments, 'vehicle_id', 'vehicle', _vehicle_option, search=_vehicle_search)


def get_vehicle_details(workshop, arguments):
    return tool_result('get_vehicle_details', 'Vehicle details are on screen.', data={'vehicle': _vehicle_option(_vehicle(workshop, arguments))})


def count_vehicles(workshop, arguments):
    count = _vehicles(workshop).count()
    return tool_result('count_vehicles', f'Your workshop has {count} registered vehicles.', data={'count': count})


def _vehicle_jobs(workshop, arguments, *, active):
    vehicle = _vehicle(workshop, arguments)
    jobs = workshop_jobs(workshop).filter(vehicle=vehicle).select_related('customer', 'vehicle')
    rows = jobs.exclude(status=JobCard.Status.COMPLETED) if active else completed_service_jobs(jobs)
    action = 'get_vehicle_active_repairs' if active else 'get_vehicle_service_history'
    result = listed(action, rows, _job_option, 'active repairs' if active else 'completed services', ambiguous=active)
    result['data']['vehicle'] = _vehicle_option(vehicle)
    return result


def get_vehicle_active_repairs(workshop, arguments):
    return _vehicle_jobs(workshop, arguments, active=True)


def get_vehicle_service_history(workshop, arguments):
    return _vehicle_jobs(workshop, arguments, active=False)


def _form_vehicle(form):
    if not form.is_valid():
        raise ToolError('invalid_input', 'Check the vehicle details.', field_errors={key: list(values) for key, values in form.errors.items()})
    return form.save(commit=False)


def _fields(vehicle):
    return {key: getattr(vehicle, key) for key in FIELDS}


def _customer(workshop, arguments):
    if 'customer_id' in arguments and 'customer_query' in arguments:
        raise ToolError('invalid_input', 'Use one customer selector.')
    if 'customer_id' in arguments:
        return select_customer(workshop.customers.all(), {'customer_id': arguments['customer_id']})
    return select_customer(workshop.customers.all(), {'query': arguments.get('customer_query', '')})


def _duplicates(workshop, vehicle, *, exclude=None):
    rows = _vehicles(workshop).filter(registration_number__iexact=vehicle.registration_number).exclude(pk=exclude)
    return list(rows.order_by('pk').values_list('pk', flat=True)[:2])


def register_vehicle(workshop, arguments):
    customer = _customer(workshop, arguments)
    vehicle = _form_vehicle(VehicleForm({**{k: v for k, v in arguments.items() if k in FIELDS}, 'customer': customer.pk}, workshop=workshop))
    if _duplicates(workshop, vehicle):
        raise ToolError('possible_duplicate', 'A vehicle with this registration already exists. Review the vehicle directory.')
    return PreparedWrite({'customer': customer.pk, 'vehicle': _fields(vehicle), 'name': customer.full_name},
                         {'vehicle': _vehicle_option(vehicle), 'action': 'Register vehicle'})


def apply_register_vehicle(workshop, operation):
    customer = WorkshopCustomer.objects.filter(workshop=workshop, pk=operation['customer']).first()
    if customer is None or customer.full_name != operation['name']:
        raise ToolError('stale_confirmation', 'The selected customer changed. Review the vehicle registration again.')
    vehicle = _form_vehicle(VehicleForm({**operation['vehicle'], 'customer': operation['customer']}, workshop=workshop))
    check_snapshot(_fields(vehicle), operation['vehicle'])
    if _duplicates(workshop, vehicle):
        raise ToolError('possible_duplicate', 'A vehicle with this registration now exists.')
    vehicle.save()
    return tool_result('register_vehicle', 'Vehicle registered.', data={'vehicle': _vehicle_option(vehicle)})


def update_vehicle(workshop, arguments):
    vehicle = _vehicle(workshop, arguments)
    before = _vehicle_option(vehicle)
    changes = arguments['changes']
    edited = _form_vehicle(VehicleEditForm({**_fields(vehicle), **changes}, workshop=workshop, instance=vehicle))
    if edited.registration_number.casefold() != before['registration_number'].casefold() and _duplicates(workshop, edited, exclude=edited.pk):
        raise ToolError('possible_duplicate', 'A different vehicle already uses this registration.')
    changes = {key: getattr(edited, key) for key in changes if getattr(edited, key) != before[key]}
    if not changes:
        raise ToolError('no_changes', 'The vehicle already has these details.')
    return PreparedWrite({'id': vehicle.pk, 'before': before, 'changes': changes}, {'vehicle': before, 'changes': changes})


def apply_update_vehicle(workshop, operation):
    vehicle = _vehicle(workshop, {'vehicle_id': operation['id']}, lock=True)
    check_snapshot(_vehicle_option(vehicle), operation['before'])
    form = VehicleEditForm({**_fields(vehicle), **operation['changes']}, workshop=workshop, instance=vehicle)
    edited = _form_vehicle(form)
    if 'registration_number' in operation['changes'] and _duplicates(workshop, edited, exclude=vehicle.pk):
        raise ToolError('possible_duplicate', 'A different vehicle now uses this registration.')
    edited.save(update_fields=[*operation['changes'], 'updated_at'])
    return tool_result('update_vehicle', 'Vehicle updated.', data={'vehicle': _vehicle_option(edited)})


TOOLS = {
    'get_vehicle_details': spec(get_vehicle_details, 'Read a workshop vehicle by ID or query.', SELECTOR),
    'count_vehicles': spec(count_vehicles, 'Count registered workshop vehicles.', {}),
    'get_vehicle_active_repairs': spec(get_vehicle_active_repairs, 'Find active repairs for one vehicle.', SELECTOR),
    'get_vehicle_service_history': spec(get_vehicle_service_history, 'Find completed workshop repairs for one vehicle.', SELECTOR),
    'register_vehicle': spec(register_vehicle, 'Register a vehicle for an existing customer. Supply exactly one customer selector.',
                             {**CUSTOMER_SELECTOR, **FIELDS}, ('registration_number', 'make', 'model'), apply=apply_register_vehicle),
    'update_vehicle': spec(update_vehicle, 'Edit permitted vehicle fields while retaining ownership.',
                           {**SELECTOR, 'changes': object_schema(FIELDS, minProperties=1)}, ('changes',), apply=apply_update_vehicle),
}
