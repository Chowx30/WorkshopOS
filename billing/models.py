from decimal import Decimal

from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q


ZERO = Decimal('0.00')


class Invoice(models.Model):
    class PaymentStatus(models.TextChoices):
        UNPAID = 'unpaid', 'Unpaid'
        PARTIAL = 'partial', 'Partially Paid'
        PAID = 'paid', 'Paid'

    quotation = models.ForeignKey('quotations.Quotation', on_delete=models.PROTECT, null=True, blank=True, related_name='invoices')
    footer = models.TextField(max_length=2000, blank=True)
    payment_instructions = models.TextField(max_length=2000, blank=True)
    job = models.OneToOneField('job_cards.JobCard', on_delete=models.PROTECT, related_name='invoice')
    discount = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO, validators=[MinValueValidator(ZERO)])
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO, validators=[MinValueValidator(ZERO)])
    grand_total = models.DecimalField(max_digits=14, decimal_places=2, default=ZERO, validators=[MinValueValidator(ZERO)])
    workshop_details = models.JSONField(default=dict, blank=True)
    customer_details = models.JSONField(default=dict, blank=True)
    vehicle_details = models.JSONField(default=dict, blank=True)
    job_reference = models.CharField(max_length=32, blank=True)
    booking_reference = models.CharField(max_length=32, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    issued_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='+', null=True, blank=True)
    issued_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.CheckConstraint(condition=Q(discount__gte=0, subtotal__gte=0, grand_total__gte=0), name='invoice_amounts_nonnegative'),
            models.CheckConstraint(condition=Q(discount__lte=F('subtotal')), name='invoice_discount_within_subtotal'),
            models.CheckConstraint(condition=Q(issued_at__isnull=True, issued_by__isnull=True) | Q(issued_at__isnull=False, issued_by__isnull=False), name='invoice_issuance_complete'),
        ]

    @property
    def reference(self):
        return f'INV-{self.pk:06d}'

    @property
    def is_issued(self):
        return self.issued_at is not None

    @property
    def amount_paid(self):
        if hasattr(self, 'paid_total'):
            return self.paid_total.quantize(ZERO)
        return sum((payment.amount for payment in self.payments.all()), ZERO)

    @property
    def outstanding(self):
        return self.grand_total - self.amount_paid

    @property
    def payment_label(self):
        return self.payment_status.label

    @property
    def payment_status(self):
        amount_paid = self.amount_paid
        if self.grand_total == amount_paid:
            return self.PaymentStatus.PAID
        if amount_paid > ZERO:
            return self.PaymentStatus.PARTIAL
        return self.PaymentStatus.UNPAID


class InvoiceLine(models.Model):
    class Kind(models.TextChoices):
        LABOUR = 'labour', 'Labour'
        SERVICE = 'service', 'Service'
        PART = 'part', 'Part'

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name='lines')
    kind = models.CharField(max_length=10, choices=Kind.choices)
    description = models.CharField(max_length=255)
    part_number = models.CharField(max_length=100, blank=True)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    unit_price = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(ZERO)])
    usage = models.ForeignKey('job_cards.JobPartUsage', on_delete=models.PROTECT, null=True, blank=True)

    class Meta:
        ordering = ['pk']
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gt=0, unit_price__gte=0), name='invoice_line_amounts_valid'),
            models.CheckConstraint(condition=Q(kind='part', usage__isnull=False) | Q(kind__in=['labour', 'service'], usage__isnull=True), name='invoice_line_kind_valid'),
            models.UniqueConstraint(fields=['invoice', 'usage'], name='invoice_line_unique_usage'),
        ]

    @property
    def total(self):
        return self.quantity * self.unit_price


class Payment(models.Model):
    class Method(models.TextChoices):
        CASH = 'cash', 'Cash'
        CARD = 'card', 'Card'
        BKASH = 'bkash', 'bKash'
        NAGAD = 'nagad', 'Nagad'
        BANK = 'bank', 'Bank Transfer'
        OTHER = 'other', 'Other'

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name='payments')
    submission_token = models.UUIDField(editable=False)
    amount = models.DecimalField(max_digits=14, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    method = models.CharField(max_length=10, choices=Method.choices)
    transaction_reference = models.CharField(max_length=100, blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        constraints = [
            models.UniqueConstraint(fields=['invoice', 'submission_token'], name='invoice_payment_unique_submission'),
            models.UniqueConstraint(
                fields=['invoice', 'method', 'transaction_reference'], condition=~Q(transaction_reference=''),
                name='invoice_payment_unique_reference',
            ),
            models.CheckConstraint(condition=Q(amount__gt=0), name='invoice_payment_positive'),
            models.CheckConstraint(condition=Q(method__in=['cash', 'card', 'bkash', 'nagad', 'bank', 'other']), name='invoice_payment_method_valid'),
        ]
