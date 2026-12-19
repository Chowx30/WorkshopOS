from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models

from workshops.forms import validate_workshop_phone
from workshops.models import ServicePricingType


def booking_reference():
    return f'BK-{uuid4().hex[:16].upper()}'


class ServiceBooking(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        ACCEPTED = 'accepted', 'Accepted'
        REJECTED = 'rejected', 'Rejected'
        CANCELLED = 'cancelled', 'Cancelled'
        CONVERTED = 'converted', 'Converted to Job Card'

    reference = models.CharField(max_length=19, default=booking_reference, editable=False, unique=True)
    submission_token = models.UUIDField(default=uuid4, editable=False)
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.PROTECT, related_name='service_bookings')
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='service_bookings', limit_choices_to={'role': 'customer'})
    personal_vehicle = models.ForeignKey('vehicles.PersonalVehicle', on_delete=models.PROTECT, related_name='service_bookings')
    service = models.ForeignKey('workshops.WorkshopService', on_delete=models.PROTECT, related_name='bookings')
    contact_name = models.CharField(max_length=255, validators=[RegexValidator(r'\S', 'Enter a contact name.')])
    contact_phone = models.CharField(max_length=32, validators=[validate_workshop_phone])
    contact_email = models.EmailField(blank=True)
    appointment_at = models.DateTimeField()
    appointment_end = models.DateTimeField(editable=False)
    complaint = models.TextField(max_length=4000, validators=[RegexValidator(r'\S', 'Describe the service request.')])
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.PENDING)
    service_name = models.CharField(max_length=160)
    pricing_type = models.CharField(max_length=16, choices=ServicePricingType.choices)
    base_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(0)])
    duration_minutes = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    rejection_reason = models.TextField(max_length=1000, blank=True)
    cancellation_reason = models.TextField(max_length=1000, blank=True)
    decided_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    converted_at = models.DateTimeField(null=True, blank=True)
    job_card = models.OneToOneField('job_cards.JobCard', on_delete=models.PROTECT, null=True, blank=True, related_name='source_booking')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [
            models.Index(fields=['workshop', 'status', 'appointment_at'], name='booking_workshop_schedule_idx'),
            models.Index(fields=['personal_vehicle', 'status', 'appointment_at'], name='booking_vehicle_schedule_idx'),
        ]
        constraints = [
            models.UniqueConstraint(fields=['customer', 'submission_token'], name='booking_customer_submission_unique'),
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'accepted', 'rejected', 'cancelled', 'converted']), name='booking_status_valid'),
            models.CheckConstraint(condition=models.Q(appointment_end__gt=models.F('appointment_at'), duration_minutes__gt=0), name='booking_duration_positive'),
            models.CheckConstraint(condition=models.Q(pricing_type__in=ServicePricingType.values), name='booking_price_type_valid'),
            models.CheckConstraint(
                condition=models.Q(base_price__isnull=False, base_price__gte=0) | models.Q(pricing_type='inspection', base_price__isnull=True),
                name='booking_price_valid',
            ),
            models.CheckConstraint(condition=~models.Q(status='rejected') | ~models.Q(rejection_reason=''), name='booking_rejection_reason_required'),
            models.CheckConstraint(
                condition=models.Q(status='cancelled', cancelled_at__isnull=False) | (~models.Q(status='cancelled') & models.Q(cancelled_at__isnull=True)),
                name='booking_cancel_timestamp_valid',
            ),
            models.CheckConstraint(
                condition=models.Q(status='converted', converted_at__isnull=False, job_card__isnull=False)
                | (~models.Q(status='converted') & models.Q(converted_at__isnull=True, job_card__isnull=True)),
                name='booking_conversion_valid',
            ),
            models.CheckConstraint(
                condition=models.Q(status='cancelled') | models.Q(status='pending', decided_at__isnull=True)
                | models.Q(status__in=['accepted', 'rejected', 'converted'], decided_at__isnull=False),
                name='booking_decision_timestamp_valid',
            ),
        ]

    def clean(self):
        super().clean()
        if self.personal_vehicle_id and self.customer_id and self.personal_vehicle.owner_id != self.customer_id:
            raise ValidationError({'personal_vehicle': 'Choose a vehicle from your garage.'})
        if self.service_id and self.workshop_id and self.service.workshop_id != self.workshop_id:
            raise ValidationError({'service': 'Choose a service offered by this workshop.'})

    def __str__(self):
        return self.reference
