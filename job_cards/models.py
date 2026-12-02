from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models
from django.utils import timezone

from customers.models import WorkshopCustomer
from vehicles.models import Vehicle


class JobCard(models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        DIAGNOSING = 'diagnosing', 'Diagnosing'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'

    workshop = models.ForeignKey('workshops.Workshop', on_delete=models.PROTECT, related_name='job_cards')
    customer = models.ForeignKey('customers.WorkshopCustomer', on_delete=models.PROTECT, related_name='job_cards')
    vehicle = models.ForeignKey('vehicles.Vehicle', on_delete=models.PROTECT, related_name='job_cards')
    complaint = models.TextField(validators=[RegexValidator(r'\S', 'Describe the customer complaint.')])
    diagnosis = models.TextField(blank=True)
    work_description = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    estimated_completion = models.DateTimeField(null=True, blank=True)
    # Initialize check-in before save so even an immediately completed job has a valid duration.
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(auto_now=True)
    completed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [models.Index(fields=['workshop', 'status', '-created_at'], name='job_workshop_status_date_idx')]
        constraints = [
            models.CheckConstraint(condition=models.Q(status__in=['pending', 'diagnosing', 'in_progress', 'completed']), name='job_status_valid'),
            models.CheckConstraint(condition=~models.Q(complaint=''), name='job_complaint_required'),
        ]

    def clean(self):
        super().clean()
        errors = {}
        # Validate all three relationships together, beyond checking foreign-key existence.
        if self.workshop_id and self.customer_id and not WorkshopCustomer.objects.filter(pk=self.customer_id, workshop_id=self.workshop_id).exists():
            errors['customer'] = 'Select a customer belonging to this workshop.'
        if self.workshop_id and self.customer_id and self.vehicle_id and not Vehicle.objects.filter(pk=self.vehicle_id, customer_id=self.customer_id, workshop_id=self.workshop_id).exists():
            errors['vehicle'] = 'Select a vehicle belonging to this customer and workshop.'
        if errors:
            # Relationship errors also work on edit/status forms that omit these fixed fields.
            raise ValidationError(list(errors.values()))

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')
        if update_fields is not None and 'status' not in update_fields:
            return super().save(*args, **kwargs)
        # Reopening clears completion time; saving an already completed job preserves it.
        if self.status == self.Status.COMPLETED:
            if self.completed_at is None:
                self.completed_at = timezone.now()
        else:
            self.completed_at = None
        if kwargs.get('update_fields') is not None:
            kwargs['update_fields'] = set(kwargs['update_fields']) | {'completed_at'}
        return super().save(*args, **kwargs)

    @property
    def reference(self):
        # Primary-key references stay stable when dates, customers, or statuses change.
        return f'JC-{self.pk:06d}' if self.pk else 'New job card'

    def __str__(self):
        return self.reference
