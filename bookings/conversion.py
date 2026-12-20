from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Replace, Trim
from django.utils import timezone

from customers.models import WorkshopCustomer
from job_cards.models import JobCard
from job_cards.queries import workshop_jobs
from notifications.services import booking_notification
from vehicles.associations import associate_workshop_vehicle, available_workshop_vehicles
from vehicles.models import PersonalVehicle, PersonalVehicleAssociation, Vehicle
from vehicles.queries import customer_vehicle_associations
from workshops.models import Workshop

from .services import Status, lock_owner_booking, require_transition


def conversion_options(booking):
    workshop_id = booking.workshop_id
    account = booking.customer
    personal_vehicle = booking.personal_vehicle
    association = PersonalVehicleAssociation.objects.filter(personal_vehicle=personal_vehicle, workshop_id=workshop_id).first()
    if association is not None:
        valid = customer_vehicle_associations(account).filter(pk=association.pk).select_related('workshop_vehicle__customer').first()
        if valid is None:
            raise ValidationError('This vehicle’s workshop link no longer matches the booking. Review the account link before converting.')
        return {'customers': [valid.workshop_vehicle.customer], 'vehicles': [valid.workshop_vehicle], 'associated': True,
                'customer_match': False, 'vehicle_match': False}

    customers = list(WorkshopCustomer.objects.filter(workshop_id=workshop_id, account=account))
    vehicles = list(available_workshop_vehicles(account, personal_vehicle).filter(workshop_id=workshop_id).select_related('customer'))
    contact = Q(full_name__iexact=booking.contact_name)
    if booking.contact_email:
        contact |= Q(email__iexact=booking.contact_email)
    digits = 'phone'
    for character in '+ ().-':
        digits = Replace(digits, Value(character), Value(''))
    contact |= Q(phone_digits=''.join(char for char in booking.contact_phone if char.isascii() and char.isdigit()))
    customer_match = WorkshopCustomer.objects.filter(workshop_id=workshop_id, account__isnull=True).alias(phone_digits=digits).filter(contact).exists()
    vehicle_match = Vehicle.objects.filter(workshop_id=workshop_id).alias(registration=Trim('registration_number')).filter(
        registration__iexact=personal_vehicle.registration_number.strip(),
    ).exists()
    return {'customers': customers, 'vehicles': vehicles, 'associated': False,
            'customer_match': customer_match, 'vehicle_match': vehicle_match}


@transaction.atomic
def convert_booking(owner, booking_id, *, customer_choice, vehicle_choice, separate_records=False):
    booking = lock_owner_booking(owner, booking_id)
    if booking.status == Status.CONVERTED:
        existing = workshop_jobs(booking.workshop).filter(pk=booking.job_card_id, customer__account_id=booking.customer_id).first()
        if existing is None:
            raise ValidationError('The linked Job Card needs review before it can be opened.')
        return existing, False
    require_transition(booking, Status.CONVERTED)
    personal = PersonalVehicle.objects.select_for_update(no_key=True).get(pk=booking.personal_vehicle_id, owner_id=booking.customer_id)
    # Serialize record selection and creation for conversions in the same workshop.
    Workshop.objects.select_for_update(no_key=True).get(pk=booking.workshop_id)
    booking.personal_vehicle = personal
    options = conversion_options(booking)

    create_customer = customer_choice == 'new' and not options['customers']
    selected_customer = next((customer for customer in options['customers'] if str(customer.pk) == customer_choice), None)
    if not create_customer and selected_customer is None:
        raise ValidationError('Choose an eligible linked customer record. Review the preview if the available records changed.')

    create_vehicle = vehicle_choice == 'new' and not options['associated']
    selected_vehicle = next((vehicle for vehicle in options['vehicles'] if str(vehicle.pk) == vehicle_choice and
                             selected_customer is not None and vehicle.customer_id == selected_customer.pk), None)
    if not create_vehicle and selected_vehicle is None:
        raise ValidationError('Choose a vehicle belonging to the selected customer or explicitly create a separate workshop vehicle.')

    if not separate_records and ((create_customer and options['customer_match']) or (create_vehicle and options['vehicle_match'])):
        raise ValidationError('A similar record already exists. Verify the customer link or confirm creating separate records.')

    if create_customer:
        selected_customer = WorkshopCustomer(
            workshop_id=booking.workshop_id, account_id=booking.customer_id,
            full_name=booking.contact_name, phone=booking.contact_phone, email=booking.contact_email,
        )
        selected_customer.full_clean()
        selected_customer.save(force_insert=True)
    if create_vehicle:
        selected_vehicle = Vehicle(workshop_id=booking.workshop_id, customer=selected_customer, **{
            field: getattr(personal, field) for field in ('registration_number', 'make', 'model', 'year', 'color')
        })
        selected_vehicle.full_clean()
        selected_vehicle.save(force_insert=True)
    if not options['associated']:
        associate_workshop_vehicle(booking.customer, personal, selected_vehicle.pk)

    # Keep both existing relationships stable while verifying and creating the job.
    vehicle = Vehicle.objects.select_for_update(no_key=True).filter(
        pk=selected_vehicle.pk, workshop_id=booking.workshop_id, customer_id=selected_customer.pk,
    ).first()
    customer = WorkshopCustomer.objects.select_for_update(no_key=True).filter(
        pk=selected_customer.pk, workshop_id=booking.workshop_id, account_id=booking.customer_id,
    ).first()
    if vehicle is None or customer is None:
        raise ValidationError('The workshop vehicle or account link changed. Review the conversion before retrying.')
    now = timezone.now()
    job = JobCard(workshop_id=booking.workshop_id, customer=customer, vehicle=vehicle,
                  complaint=booking.complaint, status=JobCard.Status.PENDING, created_at=now)
    job.full_clean()
    job.save(force_insert=True, actor=owner)
    booking.job_card = job
    booking.status = Status.CONVERTED
    booking.converted_at = now
    booking.save(update_fields=['job_card', 'status', 'converted_at', 'updated_at'])
    booking_notification(booking, 'converted')
    return job, True
