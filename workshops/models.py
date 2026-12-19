from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models.functions import Lower, Trim
from django.db.models.lookups import Exact

from config.model_validation import RelationshipValidationMixin, validate_related_user_role

from .validation import DUPLICATE_SERVICE_NAME, SERVICE_NAME_CONSTRAINT, operating_time_errors


class Workshop(RelationshipValidationMixin, models.Model):
    relationship_fields = ('owner_id',)
    # Require a real name while allowing different workshops to share it.
    name = models.CharField(
        max_length=255,
        validators=[RegexValidator(r'\S', 'Workshop name cannot contain only whitespace.')],
    )
    # Each user can own at most one workshop, and deleting their account is protected.
    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name='workshop',
        # Model validation and generated forms accept only workshop administrators.
        limit_choices_to={'role': 'workshop_admin'},
    )
    # Contact and location details can be filled in after the workshop is created.
    description = models.TextField(blank=True)
    phone = models.CharField(max_length=32, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    area = models.CharField(max_length=100, blank=True)
    city = models.CharField(max_length=100, blank=True)
    is_active = models.BooleanField(default=True)
    latitude = models.DecimalField(max_digits=8, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(-90), MaxValueValidator(90)])
    longitude = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True, validators=[MinValueValidator(-180), MaxValueValidator(180)])
    is_discoverable = models.BooleanField(default=False)
    # Django records creation time once and updates the modification time on save.
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # Use the primary key to keep ordering stable when names are the same.
        ordering = ['name', 'pk']
        constraints = [
            models.CheckConstraint(condition=models.Q(latitude__isnull=True) | models.Q(latitude__gte=-90, latitude__lte=90), name='workshop_latitude_range'),
            models.CheckConstraint(condition=models.Q(longitude__isnull=True) | models.Q(longitude__gte=-180, longitude__lte=180), name='workshop_longitude_range'),
            models.CheckConstraint(
                condition=models.Q(latitude__isnull=True, longitude__isnull=True) | models.Q(latitude__isnull=False, longitude__isnull=False),
                name='workshop_complete_coordinates',
            ),
            models.CheckConstraint(
                condition=models.Q(is_discoverable=False) | models.Q(latitude__isnull=False, longitude__isnull=False),
                name='workshop_discovery_requires_location',
            ),
        ]

    def clean(self):
        super().clean()
        if self.latitude is None and (self.longitude is not None or self.is_discoverable):
            raise ValidationError({'latitude': 'Enter a latitude and longitude for this location.'})
        if self.longitude is None and self.latitude is not None:
            raise ValidationError({'longitude': 'Enter a longitude for this location.'})

    def validate_relationship_change(self, current, updated, using):
        validate_related_user_role(
            updated['owner_id'], 'workshop_admin', 'owner', 'Select a Workshop Admin account.', using,
        )

    def __str__(self):
        # Show the workshop name in forms, logs, and the Django shell.
        return self.name


class ServiceCategory(models.TextChoices):
    GENERAL_MAINTENANCE = 'general_maintenance', 'General Maintenance'
    ENGINE = 'engine', 'Engine'
    TRANSMISSION = 'transmission', 'Transmission'
    ELECTRICAL_ELECTRONICS = 'electrical_electronics', 'Electrical and Electronics'
    HYBRID_EV = 'hybrid_ev', 'Hybrid and EV'
    DIAGNOSTICS = 'diagnostics', 'Diagnostics'
    BRAKES = 'brakes', 'Brakes'
    SUSPENSION = 'suspension', 'Suspension'
    AIR_CONDITIONING = 'air_conditioning', 'Air Conditioning'
    TYRES_WHEELS = 'tyres_wheels', 'Tyres and Wheels'
    BODY_PAINT = 'body_paint', 'Body and Paint'
    INSPECTION = 'inspection', 'Inspection'
    OTHER = 'other', 'Other'


class ServicePricingType(models.TextChoices):
    FIXED = 'fixed', 'Fixed price'
    STARTING_FROM = 'starting_from', 'Starting from'
    INSPECTION = 'inspection', 'Price on inspection'


class WorkshopService(models.Model):

    workshop = models.ForeignKey(Workshop, on_delete=models.PROTECT, related_name='services')
    name = models.CharField(max_length=160, validators=[RegexValidator(r'\S', 'Enter a service name.')])
    category = models.CharField(max_length=32, choices=ServiceCategory.choices)
    description = models.TextField(blank=True)
    pricing_type = models.CharField(max_length=16, choices=ServicePricingType.choices)
    base_price = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True, validators=[MinValueValidator(Decimal('0'))])
    duration_minutes = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = [Lower('name'), 'pk']
        constraints = [
            models.UniqueConstraint(
                models.F('workshop'), Lower(Trim('name')), name=SERVICE_NAME_CONSTRAINT,
                violation_error_message=DUPLICATE_SERVICE_NAME,
            ),
            models.CheckConstraint(condition=~Exact(Trim('name'), models.Value('')), name='workshop_service_name_required'),
            models.CheckConstraint(condition=models.Q(category__in=ServiceCategory.values), name='workshop_service_category_valid'),
            models.CheckConstraint(condition=models.Q(pricing_type__in=ServicePricingType.values), name='workshop_service_pricing_type_valid'),
            models.CheckConstraint(
                condition=models.Q(base_price__isnull=False, base_price__gte=0)
                | models.Q(pricing_type=ServicePricingType.INSPECTION, base_price__isnull=True),
                name='workshop_service_price_valid',
            ),
            models.CheckConstraint(condition=models.Q(duration_minutes__gt=0), name='workshop_service_duration_positive'),
        ]

    def clean(self):
        super().clean()
        if self.pricing_type in (ServicePricingType.FIXED, ServicePricingType.STARTING_FROM) and self.base_price is None:
            raise ValidationError({'base_price': 'Enter a base price for this pricing type.'})

    def __str__(self):
        return self.name


class WorkshopOperatingHours(models.Model):
    class Weekday(models.IntegerChoices):
        MONDAY = 0, 'Monday'
        TUESDAY = 1, 'Tuesday'
        WEDNESDAY = 2, 'Wednesday'
        THURSDAY = 3, 'Thursday'
        FRIDAY = 4, 'Friday'
        SATURDAY = 5, 'Saturday'
        SUNDAY = 6, 'Sunday'

    workshop = models.ForeignKey(Workshop, on_delete=models.PROTECT, related_name='operating_hours')
    day_of_week = models.PositiveSmallIntegerField(choices=Weekday.choices)
    opens_at = models.TimeField(null=True, blank=True)
    closes_at = models.TimeField(null=True, blank=True)
    is_closed = models.BooleanField(default=False)

    class Meta:
        ordering = ['day_of_week']
        constraints = [
            models.UniqueConstraint(fields=['workshop', 'day_of_week'], name='workshop_one_schedule_per_weekday'),
            models.CheckConstraint(condition=models.Q(day_of_week__in=range(7)), name='workshop_schedule_weekday_valid'),
            models.CheckConstraint(
                condition=models.Q(is_closed=True, opens_at__isnull=True, closes_at__isnull=True) | models.Q(
                    is_closed=False, opens_at__isnull=False, closes_at__isnull=False, closes_at__gt=models.F('opens_at'),
                ),
                name='workshop_schedule_times_valid',
            ),
        ]

    def clean(self):
        super().clean()
        if errors := operating_time_errors(self.is_closed, self.opens_at, self.closes_at):
            raise ValidationError(errors)


class Technician(models.Model):
    class Specialization(models.TextChoices):
        GENERAL = 'general', 'General Mechanical'
        ELECTRICAL = 'electrical', 'Electrical'
        ENGINE = 'engine', 'Engine'
        TRANSMISSION = 'transmission', 'Transmission'
        HYBRID_EV = 'hybrid_ev', 'Hybrid and EV'
        AC = 'ac', 'AC'
        DIAGNOSTICS = 'diagnostics', 'Diagnostics'
        SUSPENSION = 'suspension', 'Suspension'
        BODY_PAINT = 'body_paint', 'Body and Paint'
        OTHER = 'other', 'Other'

    workshop = models.ForeignKey(Workshop, on_delete=models.PROTECT, related_name='technicians')
    full_name = models.CharField(max_length=160, validators=[RegexValidator(r'\S', 'Enter a full name.')])
    phone = models.CharField(max_length=32, validators=[RegexValidator(
        r'^\+?(?:[ ().-]*[0-9]){7,15}[ ().-]*$', 'Enter a phone number with 7–15 digits.',
    )])
    email = models.EmailField(blank=True)
    specialization = models.CharField(max_length=20, choices=Specialization.choices)
    experience_years = models.PositiveSmallIntegerField(default=0, validators=[MaxValueValidator(80)])
    is_active = models.BooleanField(default=True)
    submission_token = models.UUIDField(null=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['full_name', 'pk']
        indexes = [models.Index(fields=['workshop', 'is_active'], name='technician_workshop_active_idx')]
        constraints = [
            models.UniqueConstraint(fields=['workshop', 'submission_token'], name='technician_unique_submission'),
            models.CheckConstraint(condition=~models.Q(full_name=''), name='technician_name_required'),
            models.CheckConstraint(condition=models.Q(experience_years__lte=80), name='technician_experience_range'),
        ]

    def __str__(self):
        return self.full_name
