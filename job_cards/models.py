from django.core.exceptions import ValidationError
from django.core.validators import RegexValidator
from django.db import models, router, transaction
from django.utils import timezone

from config.model_validation import RelationshipValidationMixin, relationship_rows
from customers.models import WorkshopCustomer
from vehicles.models import Vehicle


class JobCard(RelationshipValidationMixin, models.Model):
    class Status(models.TextChoices):
        PENDING = 'pending', 'Pending'
        DIAGNOSING = 'diagnosing', 'Diagnosing'
        IN_PROGRESS = 'in_progress', 'In Progress'
        COMPLETED = 'completed', 'Completed'

    relationship_fields = ('workshop_id', 'customer_id', 'vehicle_id')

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
        using = router.db_for_read(type(self), instance=self)
        self.validate_job_relationships(self.workshop_id, self.customer_id, self.vehicle_id, using)

    def validate_job_relationships(self, workshop_id, customer_id, vehicle_id, using, lock=False):
        errors = []
        # Lock the vehicle before its customer, matching the order used when reassigning a vehicle.
        vehicles = relationship_rows(Vehicle, using, lock=lock)
        if None not in (workshop_id, customer_id, vehicle_id) and not vehicles.filter(
            pk=vehicle_id, customer_id=customer_id, workshop_id=workshop_id,
        ).exists():
            errors.append('Select a vehicle belonging to this customer and workshop.')
        customers = relationship_rows(WorkshopCustomer, using, lock=lock)
        if None not in (workshop_id, customer_id) and not customers.filter(pk=customer_id, workshop_id=workshop_id).exists():
            errors.append('Select a customer belonging to this workshop.')
        if errors:
            # Relationship errors also work on edit/status forms that omit these fixed fields.
            raise ValidationError(errors)

    def validate_relationship_change(self, current, updated, using):
        self.validate_job_relationships(
            updated.get('workshop_id'), updated.get('customer_id'), updated.get('vehicle_id'), using, lock=True,
        )

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None):
        using = using or router.db_for_write(type(self), instance=self)
        if update_fields is not None:
            update_fields = frozenset(update_fields)
            writes_status = 'status' in update_fields
        else:
            writes_status = force_insert or using != self._state.db or 'status' not in self.get_deferred_fields()
        options = dict(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)
        if not writes_status:
            return super().save(**options)

        with transaction.atomic(using=using):
            current = None
            if self.pk is not None and not force_insert:
                current = relationship_rows(type(self), using, lock=True).filter(pk=self.pk).values('status', 'completed_at').first()
            self.set_completion_time(current)
            if update_fields is not None:
                options['update_fields'] = update_fields | {'completed_at'}
            return super().save(**options)

    def set_completion_time(self, current):
        if self.status != self.Status.COMPLETED:
            self.completed_at = None
        elif current is not None and current['status'] == self.Status.COMPLETED:
            self.completed_at = current['completed_at']
        elif current is not None or self.completed_at is None:
            self.completed_at = timezone.now()

    @property
    def reference(self):
        # Primary-key references stay stable when dates, customers, or statuses change.
        return f'JC-{self.pk:06d}' if self.pk else 'New job card'

    def __str__(self):
        return self.reference
