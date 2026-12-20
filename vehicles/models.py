from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models, router

from config.model_validation import RelationshipValidationMixin, relationship_rows, validate_related_user_role
from customers.models import WorkshopCustomer


class Vehicle(RelationshipValidationMixin, models.Model):
    relationship_fields = ('workshop_id', 'customer_id')
    # Protected relationships preserve the workshop's customer and vehicle records.
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.PROTECT, related_name='vehicles')
    customer = models.ForeignKey('customers.WorkshopCustomer', on_delete=models.PROTECT, related_name='vehicles')
    registration_number = models.CharField(max_length=64, validators=[RegexValidator(r'\S', 'Enter a registration number.')])
    make = models.CharField(max_length=100, validators=[RegexValidator(r'\S', 'Enter a vehicle make.')])
    model = models.CharField(max_length=100, validators=[RegexValidator(r'\S', 'Enter a vehicle model.')])
    year = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(9999)])
    color = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['registration_number', 'pk']
        indexes = [models.Index(fields=['workshop', 'customer'], name='vehicle_workshop_customer_idx')]
        constraints = [
            models.CheckConstraint(condition=~models.Q(registration_number=''), name='vehicle_registration_required'),
            models.CheckConstraint(condition=~models.Q(make=''), name='vehicle_make_required'),
            models.CheckConstraint(condition=~models.Q(model=''), name='vehicle_model_required'),
            models.CheckConstraint(condition=models.Q(year__isnull=True) | models.Q(year__gte=1, year__lte=9999), name='vehicle_year_range'),
        ]

    def clean(self):
        super().clean()
        using = router.db_for_read(type(self), instance=self)
        self.validate_customer(self.workshop_id, self.customer_id, using)

    def validate_customer(self, workshop_id, customer_id, using, lock=False):
        customers = relationship_rows(WorkshopCustomer, using, lock=lock)
        if None not in (workshop_id, customer_id) and not customers.filter(pk=customer_id, workshop_id=workshop_id).exists():
            raise ValidationError({'customer': 'Select a customer belonging to this workshop.'})

    def validate_relationship_change(self, current, updated, using):
        self.validate_customer(updated.get('workshop_id'), updated.get('customer_id'), using, lock=True)
        if current is not None and self.job_cards.using(using).exclude(**updated).exists():
            raise ValidationError({'customer': "The workshop and customer must match this vehicle's job cards."})

    def __str__(self):
        return f'{self.registration_number} — {self.make} {self.model}'


class PersonalVehicle(RelationshipValidationMixin, models.Model):
    relationship_fields = ('owner_id',)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='personal_vehicles',
        limit_choices_to={'role': 'customer'},
    )
    registration_number = models.CharField(max_length=64, validators=[RegexValidator(r'\S', 'Enter a registration number.')])
    make = models.CharField(max_length=100, validators=[RegexValidator(r'\S', 'Enter a vehicle make.')])
    model = models.CharField(max_length=100, validators=[RegexValidator(r'\S', 'Enter a vehicle model.')])
    year = models.PositiveSmallIntegerField(null=True, blank=True, validators=[MinValueValidator(1), MaxValueValidator(9999)])
    color = models.CharField(max_length=64, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['registration_number', 'pk']
        constraints = [
            models.CheckConstraint(condition=~models.Q(registration_number=''), name='personal_vehicle_registration_required'),
            models.CheckConstraint(condition=~models.Q(make=''), name='personal_vehicle_make_required'),
            models.CheckConstraint(condition=~models.Q(model=''), name='personal_vehicle_model_required'),
            models.CheckConstraint(condition=models.Q(year__isnull=True) | models.Q(year__gte=1, year__lte=9999), name='personal_vehicle_year_range'),
        ]

    def validate_relationship_change(self, current, updated, using):
        if current is not None:
            raise ValidationError({'owner': 'A garage vehicle cannot be transferred to another account.'})
        validate_related_user_role(updated['owner_id'], 'customer', 'owner', 'Select a Car Owner account.', using)

    def __str__(self):
        return f'{self.registration_number} — {self.make} {self.model}'


class PersonalVehicleAssociation(RelationshipValidationMixin, models.Model):
    relationship_fields = ('personal_vehicle_id', 'workshop_vehicle_id', 'workshop_id')
    personal_vehicle = models.ForeignKey(PersonalVehicle, on_delete=models.PROTECT, related_name='workshop_associations')
    workshop_vehicle = models.OneToOneField(Vehicle, on_delete=models.PROTECT, related_name='personal_association')
    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['personal_vehicle', 'workshop'], name='personal_vehicle_one_record_per_workshop')]

    def clean(self):
        super().clean()
        if None not in (self.personal_vehicle_id, self.workshop_vehicle_id, self.workshop_id):
            self.validate_association(self.personal_vehicle_id, self.workshop_vehicle_id, self.workshop_id, router.db_for_read(type(self), instance=self))

    def validate_relationship_change(self, current, updated, using):
        if current is not None:
            raise ValidationError('An existing vehicle association cannot be transferred.')
        self.validate_association(updated['personal_vehicle_id'], updated['workshop_vehicle_id'], updated['workshop_id'], using, lock=True)

    def validate_association(self, personal_id, vehicle_id, workshop_id, using, lock=False):
        personal = relationship_rows(PersonalVehicle, using, lock=lock).filter(pk=personal_id).values('owner_id').first()
        record = relationship_rows(Vehicle, using, lock=lock).filter(pk=vehicle_id, workshop_id=workshop_id).values('customer_id').first()
        if not personal or not record or not relationship_rows(WorkshopCustomer, using, lock=lock).filter(
            pk=record['customer_id'], workshop_id=workshop_id, account_id=personal['owner_id'],
        ).exists():
            raise ValidationError('Choose a vehicle from a workshop record linked to this account.')
