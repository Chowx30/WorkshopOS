from datetime import datetime, timedelta

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from accounts.models import User
from config.db_errors import is_unique_conflict
from notifications.services import booking_notification
from vehicles.models import PersonalVehicle
from workshops.discovery import discoverable_workshops
from workshops.models import Workshop, WorkshopService
from workshops.operating_hours import WEEKDAYS, WORKSHOP_TIME_ZONE, is_workshop_open

from .models import ServiceBooking


Status = ServiceBooking.Status
ACTIVE_STATUSES = (Status.PENDING, Status.ACCEPTED)
TRANSITIONS = {
    Status.PENDING: {Status.ACCEPTED, Status.REJECTED, Status.CANCELLED},
    Status.ACCEPTED: {Status.CANCELLED, Status.CONVERTED},
}
DUPLICATE_SUBMISSION = 'This request was already submitted. Check My Bookings before trying again.'


def appointment_in_dhaka(date, time):
    return datetime.combine(date, time, tzinfo=WORKSHOP_TIME_ZONE)


def _validate_appointment(workshop, appointment, minutes, now):
    if timezone.is_naive(appointment) or (now is not None and appointment <= now):
        raise ValidationError('Choose an appointment in the future.')
    schedule = {row.day_of_week: row for row in workshop.operating_hours.select_for_update(no_key=True)}
    if schedule.keys() != set(WEEKDAYS):
        raise ValidationError('This workshop has not configured its operating hours.')
    if not is_workshop_open(schedule, at=appointment):
        raise ValidationError('Choose a time during the workshop’s opening hours in Asia/Dhaka.')
    local = timezone.localtime(appointment, WORKSHOP_TIME_ZONE)
    closes = appointment_in_dhaka(local.date(), schedule[local.weekday()].closes_at)
    try:
        end = appointment + timedelta(minutes=minutes)
    except OverflowError as error:
        raise ValidationError('The service would finish after the workshop closes. Choose an earlier time.') from error
    if end > closes:
        raise ValidationError('The service would finish after the workshop closes. Choose an earlier time.')
    return end


def _lock_service(workshop, service_id):
    service = WorkshopService.objects.select_for_update(no_key=True).filter(pk=service_id, workshop=workshop, is_active=True).first()
    if service is None:
        raise ValidationError('That service is no longer available at this workshop.')
    return service


@transaction.atomic
def create_booking(customer, *, workshop_id, service_id, vehicle_id, appointment_at, submission_token, contact_name,
                   contact_phone, contact_email, complaint):
    # A garage row is the shared lock for concurrent requests, including requests at different workshops.
    vehicle = PersonalVehicle.objects.select_for_update(of=('self',), no_key=True).filter(
        pk=vehicle_id, owner_id=customer.pk, owner__role=User.Role.CUSTOMER, owner__is_active=True,
    ).first()
    if vehicle is None:
        raise ValidationError('Choose a vehicle from your garage.')
    if ServiceBooking.objects.filter(customer=customer, submission_token=submission_token).exists():
        raise ValidationError(DUPLICATE_SUBMISSION)
    workshop = discoverable_workshops().select_for_update(no_key=True).filter(pk=workshop_id).first()
    if workshop is None:
        raise ValidationError('This workshop is no longer taking new bookings.')
    # Conversions can lock this account after the workshop. Locking it in the
    # initial garage query would invert that order for different garage vehicles.
    if not User.objects.select_for_update(no_key=True).filter(
        pk=customer.pk, role=User.Role.CUSTOMER, is_active=True,
    ).exists():
        raise ValidationError('Your Car Owner account is no longer active.')
    service = _lock_service(workshop, service_id)
    end = _validate_appointment(workshop, appointment_at, service.duration_minutes, timezone.now())
    if ServiceBooking.objects.filter(personal_vehicle=vehicle, status__in=ACTIVE_STATUSES,
                                     appointment_at__lt=end, appointment_end__gt=appointment_at).exists():
        raise ValidationError('This vehicle already has a pending or accepted booking that overlaps this appointment.')
    booking = ServiceBooking(
        workshop=workshop, customer=customer, personal_vehicle=vehicle, service=service,
        contact_name=contact_name, contact_phone=contact_phone, contact_email=contact_email, complaint=complaint,
        appointment_at=appointment_at, appointment_end=end, submission_token=submission_token,
        service_name=service.name, pricing_type=service.pricing_type, base_price=service.base_price,
        duration_minutes=service.duration_minutes,
    )
    booking.full_clean()
    try:
        booking.save(force_insert=True)
    except IntegrityError as error:
        if not is_unique_conflict(error, constraint='booking_customer_submission_unique',
                                  sqlite_target='bookings_servicebooking.customer_id, bookings_servicebooking.submission_token'):
            raise
        raise ValidationError(DUPLICATE_SUBMISSION) from error
    booking_notification(booking, 'requested', to_owner=True)
    return booking


def require_transition(booking, target):
    if target not in TRANSITIONS.get(booking.status, ()):
        raise ValidationError('This booking has changed. Review its current status before acting.')


def lock_owner_booking(owner, booking_id):
    return ServiceBooking.objects.select_for_update(of=('self',), no_key=True).get(
        pk=booking_id, workshop__owner_id=owner.pk, workshop__owner__role=User.Role.WORKSHOP_ADMIN,
        workshop__owner__is_active=True, personal_vehicle__owner_id=F('customer_id'), service__workshop_id=F('workshop_id'),
    )


def validate_booked_service(booking, *, allow_elapsed=False):
    workshop = Workshop.objects.select_for_update(no_key=True).get(pk=booking.workshop_id)
    if not workshop.is_active:
        raise ValidationError('This workshop is inactive.')
    service = _lock_service(workshop, booking.service_id)
    if service.duration_minutes != booking.duration_minutes:
        raise ValidationError('The service duration changed. Review the booking before continuing.')
    _validate_appointment(workshop, booking.appointment_at, booking.duration_minutes, None if allow_elapsed else timezone.now())


@transaction.atomic
def decide_booking(owner, booking_id, target, reason=''):
    booking = lock_owner_booking(owner, booking_id)
    require_transition(booking, target)
    if target == Status.ACCEPTED:
        validate_booked_service(booking)
    elif target == Status.REJECTED:
        booking.rejection_reason = reason.strip()
        if not booking.rejection_reason:
            raise ValidationError('Enter a reason for rejecting this request.')
        ServiceBooking._meta.get_field('rejection_reason').clean(booking.rejection_reason, booking)
    else:
        raise ValidationError('Choose Accept or Reject for this request.')
    booking.status = target
    booking.decided_at = timezone.now()
    booking.save(update_fields=['status', 'decided_at', 'rejection_reason', 'updated_at'])
    booking_notification(booking, target)
    return booking


@transaction.atomic
def cancel_booking(actor, booking_id, *, as_customer, reason=''):
    if as_customer:
        booking = ServiceBooking.objects.select_for_update(of=('self',), no_key=True).get(
            pk=booking_id, customer_id=actor.pk, customer__role=User.Role.CUSTOMER, customer__is_active=True,
            personal_vehicle__owner_id=F('customer_id'), service__workshop_id=F('workshop_id'),
        )
        if booking.appointment_at <= timezone.now():
            raise ValidationError('Only future appointments can be cancelled from My Bookings.')
    else:
        booking = lock_owner_booking(actor, booking_id)
    require_transition(booking, Status.CANCELLED)
    booking.status = Status.CANCELLED
    booking.cancellation_reason = ServiceBooking._meta.get_field('cancellation_reason').clean(reason.strip(), booking)
    booking.cancelled_at = timezone.now()
    booking.save(update_fields=['status', 'cancellation_reason', 'cancelled_at', 'updated_at'])
    booking_notification(booking, 'customer_cancelled' if as_customer else 'cancelled', to_owner=as_customer)
    return booking
