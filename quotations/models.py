from decimal import Decimal

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


ZERO = Decimal('0.00')


class Quotation(models.Model):
    class Status(models.TextChoices):
        DRAFT = 'draft', 'Draft'
        SENT = 'sent', 'Sent'
        APPROVED = 'approved', 'Approved'
        REJECTED = 'rejected', 'Rejected'
        EXPIRED = 'expired', 'Expired'
        WITHDRAWN = 'withdrawn', 'Withdrawn'
        SUPERSEDED = 'superseded', 'Superseded'

    class Source(models.TextChoices):
        PORTAL = 'portal', 'Customer portal'
        IN_PERSON = 'in_person', 'Offline · in person'
        PHONE = 'phone', 'Offline · phone'
        WRITTEN = 'written', 'Offline · written'

    job = models.ForeignKey('job_cards.JobCard', on_delete=models.PROTECT, related_name='quotations')
    revision = models.PositiveIntegerField()
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    document = models.JSONField(default=dict, blank=True)
    validity_days = models.PositiveSmallIntegerField(default=14, validators=[MinValueValidator(1), MaxValueValidator(365)])
    terms = models.TextField(max_length=2000, blank=True)
    remarks = models.TextField(max_length=2000, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    total = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    sent_at = models.DateTimeField(blank=True, null=True, db_index=True)
    expires_at = models.DateTimeField(blank=True, null=True, db_index=True)
    expired_at = models.DateTimeField(blank=True, null=True)
    withdrawn_at = models.DateTimeField(blank=True, null=True)
    superseded_at = models.DateTimeField(blank=True, null=True)
    decided_at = models.DateTimeField(blank=True, null=True)
    decision = models.CharField(max_length=8, choices=[('approved', 'Approved'), ('rejected', 'Rejected')], blank=True)
    decision_source = models.CharField(max_length=10, choices=Source.choices, blank=True)
    decided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='+')
    rejection_reason = models.TextField(max_length=1000, blank=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['job', 'revision'], name='quote_unique_job_revision'),
            models.UniqueConstraint(fields=['job'], condition=Q(status='draft'), name='quote_one_draft_per_job'),
            models.CheckConstraint(condition=Q(status__in=['draft', 'sent', 'approved', 'rejected', 'expired', 'withdrawn', 'superseded']), name='quote_status_valid'),
            models.CheckConstraint(condition=Q(revision__gte=1, validity_days__range=(1, 365)), name='quote_valid_revision_period'),
            models.CheckConstraint(condition=Q(subtotal__gte=0, discount__gte=0, discount__lte=F('subtotal'), total__gte=0), name='quote_valid_totals'),
            models.CheckConstraint(
                condition=Q(status='draft', sent_at__isnull=True, expires_at__isnull=True)
                | (~Q(status='draft') & Q(sent_at__isnull=False, expires_at__isnull=False, expires_at__gt=F('sent_at'))),
                name='quote_sent_has_expiry',
            ),
            models.CheckConstraint(
                condition=Q(decision='', decision_source='', decided_at__isnull=True, decided_by__isnull=True)
                | Q(decision__in=['approved', 'rejected'], decision_source__in=['portal', 'in_person', 'phone', 'written'],
                    decided_at__isnull=False, decided_by__isnull=False),
                name='quote_decision_complete',
            ),
        ]

    @property
    def reference(self):
        return f'QT-{self.pk:06d}'

    @property
    def effective_status(self):
        if self.status == self.Status.SENT and self.expires_at <= timezone.now():
            return self.Status.EXPIRED
        return self.Status(self.status)

    def __str__(self):
        return self.reference


class QuotationLine(models.Model):
    class Kind(models.TextChoices):
        LABOUR = 'labour', 'Labour'
        SERVICE = 'service', 'Service'
        PART = 'part', 'Proposed part'

    quotation = models.ForeignKey(Quotation, on_delete=models.PROTECT, related_name='lines')
    item = models.ForeignKey('inventory.InventoryItem', on_delete=models.PROTECT, null=True, blank=True)
    kind = models.CharField(max_length=10, choices=Kind.choices)
    description = models.CharField(max_length=255)
    part_number = models.CharField(max_length=100, blank=True)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(ZERO)])

    class Meta:
        ordering = ['pk']
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0, unit_price__gte=0), name='quote_line_valid_values'),
            models.CheckConstraint(
                condition=Q(kind='part', item__isnull=False) | Q(kind__in=['labour', 'service'], item__isnull=True),
                name='quote_line_valid_kind',
            ),
        ]

    @property
    def total(self):
        return self.quantity * self.unit_price
