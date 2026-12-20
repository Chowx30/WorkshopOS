from datetime import timedelta

from django.db.models import Count
from django.utils import timezone

from accounts.models import User
from bookings.conversion import conversion_options, convert_booking
from bookings.queries import filter_bookings, workshop_bookings
from bookings.services import Status, cancel_booking, decide_booking, lock_owner_booking, require_transition, validate_booked_service
from vehicles.models import PersonalVehicle

from .input_schema import QUERY
from .job_tools import _job_option
from .operation_helpers import DATE_RANGE, check_snapshot, date_filter, enum, filter_day, listed, local_stamp, money, pick, selectors, spec, today
from .results import PreparedWrite, ToolError, tool_result


SELECTOR = selectors('booking_id')
FILTERS = {'query': QUERY, 'status': enum(Status.values), 'day': enum(('today', 'tomorrow')), **DATE_RANGE}
REASON = {'type': 'string', 'maxLength': 1000}
CHOICE = {'type': 'string', 'maxLength': 19, 'description': 'Explicit selected record ID or new.'}


def record(booking):
    car = booking.personal_vehicle
    return {
        'id': booking.pk, 'reference': booking.reference, 'status': booking.status, 'status_label': booking.get_status_display(),
        'service_name': booking.service_name, 'appointment': local_stamp(booking.appointment_at), 'pricing_type': booking.pricing_type,
        'customer_name': booking.contact_name, 'registration_number': car.registration_number, 'make': car.make, 'model': car.model,
        'estimated_price': money(booking.base_price), 'job_id': booking.job_card_id,
    }


def _rows(workshop):
    return workshop_bookings(workshop).select_related('personal_vehicle', 'customer')


def _search(rows, query):
    return filter_bookings(rows, {'q': query}, timezone.now())


def booking_for(workshop, arguments):
    return pick(_rows(workshop), arguments, 'booking_id', 'booking', record, search=_search)


def _filtered(workshop, arguments):
    rows = filter_bookings(_rows(workshop), {'q': arguments.get('query'), 'status': arguments.get('status')}, timezone.now())
    if relative := arguments.get('day'):
        rows = filter_day(rows, 'appointment_at', today() + timedelta(days=relative == 'tomorrow'))
        if 'status' not in arguments:
            rows = rows.filter(status=Status.ACCEPTED)
    return date_filter(rows, 'appointment_at', arguments)


def search_bookings(workshop, arguments):
    return listed('search_bookings', _filtered(workshop, arguments).order_by('appointment_at', 'pk'),
                  record, 'bookings', ambiguous=True)


def count_bookings(workshop, arguments):
    rows = _filtered(workshop, arguments)
    counts = {row['status']: row['number'] for row in rows.order_by().values('status').annotate(number=Count('pk'))}
    return tool_result('count_bookings', f'{sum(counts.values())} bookings match.', data={'counts': counts})


def get_booking_details(workshop, arguments):
    booking = booking_for(workshop, arguments)
    return tool_result('get_booking_details', 'Booking details are on screen.', data={'booking': {
        **record(booking), 'complaint': booking.complaint, 'duration_minutes': booking.duration_minutes,
        'rejection_reason': booking.rejection_reason, 'cancellation_reason': booking.cancellation_reason,
    }})


def _snapshot(booking):
    return {'booking': record(booking), 'updated': booking.updated_at.isoformat(), 'customer': booking.customer_id,
            'vehicle': booking.personal_vehicle_id, 'service': booking.service_id}


def _prelock_booking(workshop, operation):
    booking = lock_owner_booking(workshop.owner, operation['id'])
    if operation['target'] in (Status.ACCEPTED, Status.CONVERTED):
        PersonalVehicle.objects.select_for_update(of=('self',), no_key=True).get(
            pk=booking.personal_vehicle_id, owner_id=booking.customer_id, owner__role=User.Role.CUSTOMER, owner__is_active=True,
        )


def _prepare_decision(workshop, arguments, target):
    booking = booking_for(workshop, arguments)
    require_transition(booking, target)
    reason = arguments.get('reason', '').strip()
    if target in (Status.REJECTED, Status.CANCELLED) and not reason:
        raise ToolError('missing_fields', 'Enter the reason for this booking decision.', missing_fields=['reason'])
    preview = {'booking': record(booking), 'proposed_status': Status(target).label}
    if reason:
        preview['reason'] = reason
    return PreparedWrite({'id': booking.pk, 'target': target, 'reason': reason, 'before': _snapshot(booking)}, preview)


def accept_booking(workshop, arguments):
    return _prepare_decision(workshop, arguments, Status.ACCEPTED)


def reject_booking(workshop, arguments):
    return _prepare_decision(workshop, arguments, Status.REJECTED)


def cancel_booking_request(workshop, arguments):
    return _prepare_decision(workshop, arguments, Status.CANCELLED)


def _apply_decision(workshop, operation):
    booking = booking_for(workshop, {'booking_id': operation['id']})
    check_snapshot(_snapshot(booking), operation['before'])
    target, reason = operation['target'], operation['reason']
    if target == Status.CANCELLED:
        booking = cancel_booking(workshop.owner, booking.pk, as_customer=False, reason=reason)
        action = 'cancel_booking'
    else:
        booking = decide_booking(workshop.owner, booking.pk, target, reason)
        action = 'accept_booking' if target == Status.ACCEPTED else 'reject_booking'
    return tool_result(action, f'Booking {Status(target).label.lower()}.', data={'booking': record(booking)})


def _choices(booking):
    options = conversion_options(booking)
    customers = [{'choice': str(customer.pk), 'customer_name': customer.full_name} for customer in options['customers']]
    vehicles = [{'choice': str(car.pk), 'registration_number': car.registration_number, 'make': car.make,
                 'model': car.model, 'customer_choice': str(car.customer_id)} for car in options['vehicles']]
    if not customers:
        customers.append({'choice': 'new', 'customer_name': booking.contact_name})
    if not options['associated']:
        car = booking.personal_vehicle
        vehicles.append({'choice': 'new', 'registration_number': car.registration_number, 'make': car.make, 'model': car.model})
    return {
        'customer_choices': sorted(customers, key=lambda row: row['choice']),
        'vehicle_choices': sorted(vehicles, key=lambda row: row['choice']),
        'similar_records': options['customer_match'] or options['vehicle_match'],
    }


def convert_service_booking(workshop, arguments):
    booking = booking_for(workshop, arguments)
    if booking.status == Status.CONVERTED:
        raise ToolError('no_changes', 'This booking is already linked to a Job Card.', data={'booking': record(booking)})
    require_transition(booking, Status.CONVERTED)
    options = _choices(booking)
    customer_choices, vehicle_choices = options['customer_choices'], options['vehicle_choices']
    customer_choice, vehicle_choice = arguments.get('customer_choice'), arguments.get('vehicle_choice')
    if not customer_choice and len(customer_choices) == 1:
        customer_choice = customer_choices[0]['choice']
    if not vehicle_choice and len(vehicle_choices) == 1:
        vehicle_choice = vehicle_choices[0]['choice']
    customer = next((row for row in customer_choices if row['choice'] == customer_choice), None)
    vehicle = next((row for row in vehicle_choices if row['choice'] == vehicle_choice), None)
    separate = arguments.get('separate_records', False)
    if not customer or not vehicle or vehicle.get('customer_choice', customer_choice) != customer_choice or (
        options['similar_records'] and 'new' in (customer_choice, vehicle_choice) and not separate
    ):
        reference = booking.reference
        raise ToolError('selection_required', f'Review the available choices. Use “Convert booking {reference} '
                        'with customer <choice> and vehicle <choice>”. If intentionally creating separate records, append “separate records”.',
                        data={'booking': record(booking), **{key: value[:20] for key, value in options.items() if isinstance(value, list)}})
    operation = {
        'id': booking.pk, 'target': Status.CONVERTED, 'before': _snapshot(booking), 'customer_choice': customer_choice,
        'vehicle_choice': vehicle_choice, 'separate_records': separate, 'customer': customer, 'vehicle': vehicle,
        'similar_records': options['similar_records'],
    }
    return PreparedWrite(operation, {'booking': record(booking), 'customer': customer, 'vehicle': vehicle,
                                     'separate_records': separate, 'action': 'Convert booking to a Job Card'})


def apply_convert_service_booking(workshop, operation):
    booking = booking_for(workshop, {'booking_id': operation['id']})
    check_snapshot(_snapshot(booking), operation['before'])
    validate_booked_service(booking, allow_elapsed=True)
    options = _choices(booking)
    for key in ('customer', 'vehicle'):
        if operation[key] not in options[f'{key}_choices']:
            raise ToolError('stale_confirmation', 'The selected conversion records changed. Review the choices again.')
    check_snapshot(options['similar_records'], operation['similar_records'])
    job, created = convert_booking(workshop.owner, booking.pk, customer_choice=operation['customer_choice'],
                                   vehicle_choice=operation['vehicle_choice'], separate_records=operation['separate_records'])
    booking.refresh_from_db()
    return tool_result('convert_booking', 'Job Card created from the booking.' if created else 'The linked Job Card already exists.',
                       data={'booking': record(booking), 'job_card': _job_option(job)})


TOOLS = {
    'search_bookings': spec(search_bookings, 'List workshop bookings by status, search, date range, or today/tomorrow. A relative day defaults to accepted appointments.', FILTERS),
    'count_bookings': spec(count_bookings, 'Count bookings by status within the supplied filters.', FILTERS),
    'get_booking_details': spec(get_booking_details, 'Read a single booking by ID or search term.', SELECTOR),
    'accept_booking': spec(accept_booking, 'Propose acceptance of one pending booking.', SELECTOR, apply=_apply_decision, prelock=_prelock_booking),
    'reject_booking': spec(reject_booking, 'Propose rejection of a pending booking for a supplied reason.',
                           {**SELECTOR, 'reason': REASON}, ('reason',), apply=_apply_decision, prelock=_prelock_booking),
    'cancel_booking': spec(cancel_booking_request, 'Propose cancellation of a pending or accepted booking for a supplied reason.',
                           {**SELECTOR, 'reason': REASON}, ('reason',), apply=_apply_decision, prelock=_prelock_booking),
    'convert_booking': spec(convert_service_booking, 'Propose converting an accepted booking into one Job Card. Leave choices to the local user selection flow.',
                            {**SELECTOR, 'customer_choice': CHOICE, 'vehicle_choice': CHOICE, 'separate_records': {'type': 'boolean'}},
                            apply=apply_convert_service_booking, prelock=_prelock_booking),
}
