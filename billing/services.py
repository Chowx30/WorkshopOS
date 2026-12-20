import json
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from bookings.models import ServiceBooking
from job_cards.models import JobTimelineEvent
from job_cards.operations import lock_owned_job
from notifications.services import billing_notification
from workspace.models import document_defaults

from .models import Invoice, InvoiceLine, Payment, ZERO


MAX_TOTAL = Decimal('999999999999.99')
MAX_CHARGES = 30


def invoice_lines(invoice):
    if invoice.is_issued:
        return list(invoice.lines.all())
    charges = list(invoice.lines.exclude(kind=InvoiceLine.Kind.PART))
    parts = [
        InvoiceLine(
            invoice=invoice, kind=InvoiceLine.Kind.PART, description=usage.part_name,
            part_number=usage.part_number, quantity=usage.quantity, unit_price=usage.unit_price, usage=usage,
        )
        for usage in invoice.job.part_usages.filter(quantity__gt=0, item__workshop_id=invoice.job.workshop_id)
    ]
    return charges + parts


def invoice_snapshots(job):
    booking = ServiceBooking.objects.filter(
        job_card=job, workshop_id=job.workshop_id, customer_id=job.customer.account_id,
    ).values_list('reference', flat=True).first()
    return {
        'workshop_details': {field: getattr(job.workshop, field) for field in ('name', 'address', 'area', 'city', 'phone', 'email')},
        'customer_details': {field: getattr(job.customer, field) for field in ('full_name', 'address', 'city', 'phone', 'email')},
        'vehicle_details': {field: getattr(job.vehicle, field) for field in ('make', 'model', 'year', 'registration_number')},
        'job_reference': job.reference,
        'booking_reference': booking or '',
    }


def invoice_preview(invoice):
    lines = invoice_lines(invoice)
    subtotal = sum((line.total for line in lines), ZERO)
    details = {key: getattr(invoice, key) for key in (
        'workshop_details', 'customer_details', 'vehicle_details', 'job_reference', 'booking_reference',
    )} if invoice.is_issued else invoice_snapshots(invoice.job)
    total = invoice.grand_total if invoice.is_issued else subtotal - invoice.discount
    can_issue = bool(lines and ZERO <= total <= subtotal <= MAX_TOTAL)
    # Bind issue confirmation to the reviewed amounts, parts and displayed customer/workshop data.
    revision_data = json.dumps([
        invoice.pk, invoice.updated_at.isoformat(), format(invoice.discount, '.2f'), details,
        invoice.quotation_id, invoice.footer, invoice.payment_instructions,
        [(line.kind, line.description, line.part_number, line.quantity, format(line.unit_price, '.2f'), line.usage_id) for line in lines],
    ], sort_keys=True)
    return {
        **details, 'lines': lines, 'subtotal': invoice.subtotal if invoice.is_issued else subtotal,
        'total': total if invoice.is_issued or can_issue else None, 'can_issue': can_issue,
        'revision': salted_hmac('workshopos.invoice-preview', revision_data, algorithm='sha256').hexdigest(),
    }


@transaction.atomic
def create_invoice(owner, job_id):
    job = lock_owned_job(owner, job_id)
    defaults = document_defaults(job.workshop)
    return Invoice.objects.get_or_create(job=job, defaults={
        'created_by': owner, 'footer': defaults.invoice_footer, 'payment_instructions': defaults.payment_instructions,
    })


def _editable_invoice(job):
    try:
        invoice = job.invoice
    except Invoice.DoesNotExist:
        raise ValidationError('Create a draft invoice first.') from None
    if invoice.is_issued:
        raise ValidationError('Issued invoices cannot be edited.')
    return invoice


@transaction.atomic
def save_invoice_draft(owner, job_id, *, charges, discount, revision):
    job = lock_owned_job(owner, job_id)
    invoice = _editable_invoice(job)
    if invoice_preview(invoice)['revision'] != revision:
        raise ValidationError('The draft changed. Reload the invoice before applying edits.')
    lines, _ = preview_draft_changes(invoice, charges, discount)
    invoice.lines.exclude(kind=InvoiceLine.Kind.PART).delete()
    InvoiceLine.objects.bulk_create(lines)
    invoice.save(update_fields=['discount', 'subtotal', 'grand_total', 'updated_at'])
    return invoice


def preview_draft_changes(invoice, charges, discount):
    """Validate proposed draft lines and calculate totals without writing."""
    if len(charges) > MAX_CHARGES:
        raise ValidationError(f'Add at most {MAX_CHARGES} labour and service lines.')
    lines = []
    for charge in charges:
        if charge.keys() != {'kind', 'description', 'quantity', 'unit_price'}:
            raise ValidationError('Submit only the labour and service charge fields.')
        line = InvoiceLine(invoice=invoice, **charge)
        line.description = line.description.strip()
        if not line.description or line.kind not in (InvoiceLine.Kind.LABOUR, InvoiceLine.Kind.SERVICE):
            raise ValidationError('Enter a description and a valid labour or service charge.')
        line.full_clean(exclude=['invoice'])
        lines.append(line)
    parts = [line for line in invoice_lines(invoice) if line.kind == InvoiceLine.Kind.PART]
    subtotal = sum((line.total for line in [*lines, *parts]), ZERO)
    invoice.discount = Invoice._meta.get_field('discount').clean(discount, invoice)
    invoice.subtotal = subtotal
    invoice.grand_total = subtotal - invoice.discount
    validate_totals(invoice)
    return lines, parts


def validate_totals(invoice):
    if invoice.subtotal > MAX_TOTAL:
        raise ValidationError('The invoice exceeds the maximum total.')
    if not ZERO <= invoice.discount <= invoice.subtotal:
        raise ValidationError('The discount must be between zero and the subtotal.')
    for field in ('discount', 'subtotal', 'grand_total'):
        model_field = Invoice._meta.get_field(field)
        model_field.clean(getattr(invoice, field), invoice)


@transaction.atomic
def issue_invoice(owner, job_id, *, revision):
    job = lock_owned_job(owner, job_id)
    if not hasattr(job, 'invoice'):
        raise ValidationError('Create a draft invoice first.')
    invoice = job.invoice
    if invoice.is_issued:
        return invoice, False
    preview = invoice_preview(invoice)
    if preview['revision'] != revision:
        raise ValidationError('The preview changed. Review the latest invoice before issuing.')
    if not preview['can_issue']:
        raise ValidationError('Add at least one charge or part and review the discount before issuing.')
    from quotations.services import require_invoice_approval
    require_invoice_approval(invoice, preview)
    invoice.subtotal = preview['subtotal']
    invoice.grand_total = preview['total']
    for field in ('workshop_details', 'customer_details', 'vehicle_details', 'job_reference', 'booking_reference'):
        setattr(invoice, field, preview[field])
    validate_totals(invoice)
    InvoiceLine.objects.bulk_create([line for line in preview['lines'] if line.kind == InvoiceLine.Kind.PART])
    invoice.issued_at = timezone.now()
    invoice.issued_by = owner
    invoice.save()
    JobTimelineEvent.objects.create(job=job, kind=JobTimelineEvent.Kind.INVOICE, actor=owner)
    billing_notification(invoice)
    return invoice, True


@transaction.atomic
def record_payment(owner, job_id, *, amount, method, transaction_reference, token):
    job = lock_owned_job(owner, job_id)
    if not hasattr(job, 'invoice') or not job.invoice.is_issued:
        raise ValidationError('Issue the invoice before recording payments.')
    invoice = job.invoice
    amount = Payment._meta.get_field('amount').clean(amount, None)
    transaction_reference = transaction_reference.strip()
    existing = invoice.payments.filter(submission_token=token).first()
    if existing:
        if (existing.amount, existing.method, existing.transaction_reference) != (amount, method, transaction_reference):
            raise ValidationError('This payment submission has already been used.')
        return existing, False
    if not ZERO < amount <= invoice.outstanding:
        raise ValidationError('Enter a positive amount that does not exceed the outstanding balance.')
    if transaction_reference and invoice.payments.filter(method=method, transaction_reference=transaction_reference).exists():
        raise ValidationError('A payment with this method and transaction reference is already recorded.')
    payment = Payment(
        invoice=invoice, amount=amount, method=method, transaction_reference=transaction_reference,
        submission_token=token, recorded_by=owner,
    )
    payment.full_clean(exclude=['submission_token'])
    payment.save()
    JobTimelineEvent.objects.create(job=job, kind=JobTimelineEvent.Kind.PAYMENT, actor=owner)
    billing_notification(invoice, payment)
    return payment, True
