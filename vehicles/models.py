from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models

from customers.models import WorkshopCustomer


class Vehicle(models.Model):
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
        # A vehicle cannot point to a customer from another workshop.
        if self.workshop_id and self.customer_id and not WorkshopCustomer.objects.filter(pk=self.customer_id, workshop_id=self.workshop_id).exists():
            raise ValidationError({'customer': 'Select a customer belonging to this workshop.'})

    def __str__(self):
        return f'{self.registration_number} — {self.make} {self.model}'
