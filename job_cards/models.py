from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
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
    technician = models.ForeignKey(
        'workshops.Technician', on_delete=models.PROTECT, related_name='job_cards', null=True, blank=True,
    )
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
        current = None
        if self.pk and self.technician_id:
            current = relationship_rows(type(self), using).filter(pk=self.pk).values('technician_id', 'workshop_id').first()
        self.validate_technician(self.workshop_id, self.technician_id, using, current=current)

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

    def validate_technician(self, workshop_id, technician_id, using, *, current=None, lock=False):
        from workshops.models import Technician

        if not technician_id:
            return
        technicians = relationship_rows(Technician, using, lock=lock).filter(
            pk=technician_id, workshop_id=workshop_id,
        )
        unchanged = current is not None and (technician_id, workshop_id) == (
            current['technician_id'], current['workshop_id'],
        )
        if not unchanged:
            technicians = technicians.filter(is_active=True)
        if not technicians.exists():
            raise ValidationError({'technician': 'Select an active technician from this workshop.'})

    def save(self, force_insert=False, force_update=False, using=None, update_fields=None, *, actor=None):
        using = using or router.db_for_write(type(self), instance=self)
        tracked = {'status', 'estimated_completion', 'technician_id', 'workshop_id'}
        if update_fields is None:
            written = tracked.difference(self.get_deferred_fields()) if using == self._state.db and not force_insert else tracked
        else:
            update_fields = frozenset(update_fields)
            written = tracked.intersection({self._meta.get_field(field).attname for field in update_fields})
        options = dict(force_insert=force_insert, force_update=force_update, using=using, update_fields=update_fields)
        if not written:
            return super().save(**options)

        with transaction.atomic(using=using):
            current = None
            if self.pk is not None and not force_insert:
                current = relationship_rows(type(self), using, lock=True).filter(pk=self.pk).values(
                    *tracked, 'completed_at',
                ).first()
            updated = {**(current or {}), **{field: getattr(self, field) for field in written}}
            if current is None or written.intersection({'technician_id', 'workshop_id'}):
                self.validate_technician(updated.get('workshop_id'), updated.get('technician_id'), using, current=current, lock=True)
            if 'status' in written:
                if current and self.status != current['status'] and self.status in (self.Status.IN_PROGRESS, self.Status.COMPLETED):
                    from quotations.services import require_repair_approval
                    require_repair_approval(self)
                self.set_completion_time(current)
                if update_fields is not None:
                    options['update_fields'] = update_fields | {'completed_at'}
            result = super().save(**options)
            self.record_changes(current, updated, actor, using)
            return result

    def record_changes(self, current, updated, actor, using):
        Event = JobTimelineEvent.Kind
        before = current or {}
        events = []

        def record(kind, message='', technician_id=None):
            events.append(JobTimelineEvent(job=self, kind=kind, message=message, actor=actor, technician_id=technician_id))

        if current is None:
            record(Event.CREATED)
        if updated.get('technician_id') != before.get('technician_id'):
            if updated['technician_id'] is None:
                record(Event.UNASSIGNED, technician_id=before['technician_id'])
            else:
                record(Event.REASSIGNED if before.get('technician_id') else Event.ASSIGNED, str(self.technician), updated['technician_id'])
        if before.get('status') != updated.get('status'):
            if before.get('status') == self.Status.COMPLETED:
                record(Event.REOPENED)
            status_events = {
                self.Status.PENDING: Event.PENDING, self.Status.DIAGNOSING: Event.DIAGNOSING,
                self.Status.IN_PROGRESS: Event.IN_PROGRESS, self.Status.COMPLETED: Event.COMPLETED,
            }
            next_status = updated.get('status')
            if next_status == self.Status.PENDING and before.get('status') in (None, self.Status.COMPLETED):
                next_status = None
            if next_status in status_events:
                record(status_events[next_status])
        if updated.get('estimated_completion') != before.get('estimated_completion'):
            record(Event.ESTIMATE, 'Estimate updated.' if updated['estimated_completion'] else 'Estimate cleared.')
        if events:
            JobTimelineEvent.objects.using(using).bulk_create(events)
            from notifications.services import job_notification
            job_notification(self, events)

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


class JobTimelineEvent(models.Model):
    class Kind(models.TextChoices):
        CREATED = 'created', 'Job card created'
        ASSIGNED = 'assigned', 'Technician assigned'
        REASSIGNED = 'reassigned', 'Technician reassigned'
        UNASSIGNED = 'unassigned', 'Technician unassigned'
        PENDING = 'pending', 'Returned to pending'
        DIAGNOSING = 'diagnosing', 'Diagnosis started'
        IN_PROGRESS = 'in_progress', 'Repair started'
        PARTS_ISSUED = 'parts_issued', 'Parts issued'
        PARTS_RETURNED = 'parts_returned', 'Parts returned'
        ESTIMATE = 'estimate', 'Estimated completion changed'
        PROGRESS = 'progress', 'Workshop update'
        COMPLETED = 'completed', 'Repair completed'
        REOPENED = 'reopened', 'Job reopened'
        QUOTATION_SENT = 'quote_sent', 'Quotation sent'
        QUOTATION_APPROVED = 'quote_approved', 'Quotation approved'
        QUOTATION_REJECTED = 'quote_rejected', 'Quotation rejected'
        QUOTATION_WITHDRAWN = 'quote_withdrawn', 'Quotation withdrawn'
        QUOTATION_EXPIRED = 'quote_expired', 'Quotation expired'
        INVOICE = 'invoice', 'Invoice issued'
        PAYMENT = 'payment', 'Payment received'

    CUSTOMER_KINDS = (
        Kind.CREATED, Kind.PENDING, Kind.DIAGNOSING, Kind.IN_PROGRESS, Kind.ESTIMATE,
        Kind.PROGRESS, Kind.COMPLETED, Kind.REOPENED, Kind.INVOICE, Kind.PAYMENT,
        Kind.QUOTATION_SENT, Kind.QUOTATION_APPROVED, Kind.QUOTATION_REJECTED, Kind.QUOTATION_WITHDRAWN, Kind.QUOTATION_EXPIRED,
    )

    job = models.ForeignKey(JobCard, on_delete=models.PROTECT, related_name='timeline_events')
    kind = models.CharField(max_length=20, choices=Kind.choices)
    technician = models.ForeignKey('workshops.Technician', on_delete=models.PROTECT, null=True, blank=True)
    submission_token = models.UUIDField(null=True, editable=False)
    message = models.TextField(blank=True, max_length=2000)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at', 'pk']
        indexes = [models.Index(fields=['job', 'created_at'], name='job_timeline_date_idx')]
        constraints = [models.UniqueConstraint(fields=['job', 'submission_token'], name='job_timeline_unique_submission')]

    @property
    def customer_visible(self):
        return self.kind in self.CUSTOMER_KINDS


class JobPartUsage(models.Model):
    job = models.ForeignKey(JobCard, on_delete=models.PROTECT, related_name='part_usages')
    item = models.ForeignKey('inventory.InventoryItem', on_delete=models.PROTECT, related_name='job_usages')
    part_name = models.CharField(max_length=255)
    part_number = models.CharField(max_length=100)
    quantity = models.PositiveIntegerField()
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.00'))])
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['part_name', 'pk']
        constraints = [
            models.UniqueConstraint(fields=['job', 'item'], name='job_part_usage_unique_item'),
            models.CheckConstraint(condition=models.Q(unit_price__gte=0), name='job_part_usage_price_nonnegative'),
        ]

    @property
    def total(self):
        return self.quantity * self.unit_price


class JobStockMovement(models.Model):
    usage = models.ForeignKey(JobPartUsage, on_delete=models.PROTECT, related_name='movements')
    submission_token = models.UUIDField(editable=False)
    quantity_before = models.PositiveIntegerField()
    quantity_after = models.PositiveIntegerField()
    stock_after = models.PositiveIntegerField()
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-pk']
        constraints = [
            models.UniqueConstraint(fields=['usage', 'submission_token'], name='job_stock_unique_submission'),
            models.CheckConstraint(condition=~models.Q(quantity_after=models.F('quantity_before')), name='job_stock_movement_nonzero'),
        ]

    @property
    def issued_quantity(self):
        return self.quantity_after - self.quantity_before
