import json
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac

from billing.models import Invoice, InvoiceLine
from billing.services import MAX_CHARGES, MAX_TOTAL, create_invoice, invoice_lines, invoice_preview, invoice_snapshots, save_invoice_draft
from inventory.models import InventoryItem
from job_cards.models import JobTimelineEvent
from job_cards.operations import lock_owned_job
from job_cards.queries import customer_jobs, lock_job_rows
from notifications.services import quotation_notification
from workspace.models import document_defaults

from .models import Quotation, QuotationLine, ZERO
from .queries import latest_sent


Status = Quotation.Status
Kind = QuotationLine.Kind


def _quote(job, quote_id):
    quote = job.quotations.filter(pk=quote_id).first()
    if quote is None:
        raise ValidationError('This quotation is unavailable.')
    return quote


def _unissued(job):
    if Invoice.objects.filter(job=job, issued_at__isnull=False).exists():
        raise ValidationError('The invoice for this Job Card has already been issued.')


def _timeline(quote, kind, actor=None):
    JobTimelineEvent.objects.create(job=quote.job, kind=kind, message=quote.reference, actor=actor)


def _payload(line):
    return {
        'kind': line.kind, 'description': line.description, 'quantity': line.quantity,
        'unit_price': format(line.unit_price, '.2f'), 'item_id': line.item_id,
    }


def preview_quote(quote):
    lines = list(quote.lines.all())
    details = invoice_snapshots(quote.job) if quote.status == Status.DRAFT else quote.document
    recipient = quote.job.customer.account_id if quote.status == Status.DRAFT else quote.recipient_id
    reviewed = json.dumps([quote.pk, quote.updated_at.isoformat(), recipient, details, [_payload(line) for line in lines]], sort_keys=True)
    return {'document': details, 'lines': lines, 'revision_token': salted_hmac('workshopos.quotation-review', reviewed, algorithm='sha256').hexdigest()}


def _review(quote, token):
    if preview_quote(quote)['revision_token'] != token:
        raise ValidationError('The quotation changed. Review the latest version before continuing.')


@transaction.atomic
def create_quote(owner, job_id, *, previous_id=None, token=None):
    job = lock_owned_job(owner, job_id)
    _unissued(job)
    draft = job.quotations.filter(status=Status.DRAFT).first()
    if draft:
        return draft, False
    previous = job.quotations.order_by('-revision').first()
    if previous and previous.pk != previous_id:
        raise ValidationError('Create a revision from the most recent quotation.')
    if previous_id is not None and previous is None:
        raise ValidationError('The quotation to revise is unavailable.')
    if previous:
        _review(previous, token)
    defaults = document_defaults(job.workshop)
    quote = Quotation.objects.create(
        job=job, created_by=owner, revision=previous.revision + 1 if previous else 1,
        validity_days=defaults.quotation_validity_days, terms=previous.terms if previous else defaults.quotation_terms,
        remarks=previous.remarks if previous else '', subtotal=previous.subtotal if previous else ZERO,
        discount=previous.discount if previous else ZERO, total=previous.total if previous else ZERO,
    )
    if previous:
        QuotationLine.objects.bulk_create([
            QuotationLine(quotation=quote, kind=line.kind, description=line.description, quantity=line.quantity,
                          unit_price=line.unit_price, item_id=line.item_id, part_number=line.part_number)
            for line in previous.lines.all()
        ])
    return quote, True


def clean_lines(quote, charges):
    if len(charges) > MAX_CHARGES:
        raise ValidationError(f'Add at most {MAX_CHARGES} quotation lines.')
    item_ids = {item.pk if isinstance(item, InventoryItem) else item for item in (row.get('item_id') for row in charges) if item}
    items = InventoryItem.objects.filter(workshop_id=quote.job.workshop_id).in_bulk(item_ids)
    lines = []
    for row in charges:
        if set(row) - {'kind', 'description', 'quantity', 'unit_price', 'item_id'}:
            raise ValidationError('Only quotation line fields can be saved.')
        item_id = row.get('item_id')
        item = items.get(item_id)
        if (row.get('kind') == Kind.PART) != bool(item) or (item_id and not item):
            raise ValidationError('Select an item from this workshop for every proposed part.')
        line = QuotationLine(
            quotation=quote, item=item, kind=row.get('kind'), quantity=row.get('quantity'),
            description=(row.get('description') or '').strip() or (item.part_name if item else ''),
            unit_price=row.get('unit_price') if row.get('unit_price') is not None else (item.billing_unit_price if item else None),
            part_number=item.part_number if item else '',
        )
        if line.unit_price is None:
            raise ValidationError('Enter a unit price for each quotation line.')
        line.full_clean(exclude=['quotation'])
        lines.append(line)
    return lines


@transaction.atomic
def save_draft(owner, job_id, quote_id, *, token, charges, discount, validity_days, remarks, terms):
    job = lock_owned_job(owner, job_id)
    _unissued(job)
    quote = _quote(job, quote_id)
    _review(quote, token)
    if quote.status != Status.DRAFT:
        raise ValidationError('Create a revision to change a sent quotation.')
    lines = clean_lines(quote, charges)
    subtotal = sum((line.total for line in lines), ZERO)
    discount = quote._meta.get_field('discount').clean(discount, quote)
    if subtotal > MAX_TOTAL or not ZERO <= discount <= subtotal:
        raise ValidationError('Enter a discount between zero and the quotation subtotal. The subtotal must fit the billing limit.')
    quote.subtotal, quote.discount, quote.total = subtotal, discount, subtotal - discount
    quote.validity_days, quote.remarks, quote.terms = validity_days, remarks, terms
    quote.full_clean()
    quote.lines.all().delete()
    QuotationLine.objects.bulk_create(lines)
    quote.save()
    return quote


@transaction.atomic
def send_quote(owner, job_id, quote_id, *, token):
    job = lock_owned_job(owner, job_id)
    _unissued(job)
    quote = _quote(job, quote_id)
    _review(quote, token)
    if quote.status != Status.DRAFT or not quote.lines.exists():
        raise ValidationError('Only a draft with at least one line can be sent.')
    now = timezone.now()
    previous = latest_sent(job)
    if previous is not None:
        if previous.status == Status.SENT and previous.expires_at <= now:
            expire_quote(job.pk, previous.pk, now)
        previous.status = Status.SUPERSEDED
        previous.superseded_at = now
        previous.save(update_fields=['status', 'superseded_at', 'updated_at'])
    quote.document = invoice_snapshots(job)
    quote.recipient_id = job.customer.account_id
    quote.sent_at = now
    quote.expires_at = now + timedelta(days=quote.validity_days)
    quote.status = Status.SENT
    quote.save()
    _timeline(quote, JobTimelineEvent.Kind.QUOTATION_SENT, owner)
    quotation_notification(quote, 'revised' if previous else 'sent')
    return quote


@transaction.atomic
def withdraw_quote(owner, job_id, quote_id, *, token):
    job = lock_owned_job(owner, job_id)
    quote = _quote(job, quote_id)
    _review(quote, token)
    if quote.effective_status != Status.SENT:
        raise ValidationError('Only a pending, unexpired quotation can be withdrawn.')
    quote.status = Status.WITHDRAWN
    quote.withdrawn_at = timezone.now()
    quote.save(update_fields=['status', 'withdrawn_at', 'updated_at'])
    _timeline(quote, JobTimelineEvent.Kind.QUOTATION_WITHDRAWN, owner)
    quotation_notification(quote, 'withdrawn')
    return quote


@transaction.atomic
def decide_quote(actor, job_id, quote_id, *, token, decision, source, reason=''):
    online = source == Quotation.Source.PORTAL
    if online:
        job = lock_job_rows(customer_jobs(actor)).filter(pk=job_id).first() if actor.is_active and actor.role == 'customer' else None
        if job is None:
            raise ValidationError('This quotation is unavailable.')
    else:
        job = lock_owned_job(actor, job_id)
    quote = _quote(job, quote_id)
    _review(quote, token)
    if online and quote.recipient_id != actor.pk:
        raise ValidationError('Only the customer who received this quotation can decide online.')
    if not online and (source not in Quotation.Source.values or job.customer.account_id or quote.recipient_id):
        raise ValidationError('Offline decisions are available for walk-in customers without linked accounts.')
    if quote.effective_status != Status.SENT:
        raise ValidationError('This quotation is no longer awaiting approval.')
    if decision not in (Status.APPROVED, Status.REJECTED):
        raise ValidationError('Choose Approve or Reject.')
    quote.status = quote.decision = decision
    quote.decided_at = timezone.now()
    quote.decided_by = actor
    quote.decision_source = source
    quote.rejection_reason = reason.strip() if decision == Status.REJECTED else ''
    quote.full_clean()
    quote.save()
    _timeline(quote, JobTimelineEvent.Kind.QUOTATION_APPROVED if decision == Status.APPROVED else JobTimelineEvent.Kind.QUOTATION_REJECTED, actor)
    quotation_notification(quote, decision, owner=True)
    return quote


@transaction.atomic
def expire_quote(job_id, quote_id, now):
    from job_cards.models import JobCard
    lock_job_rows(JobCard.objects.all()).get(pk=job_id)
    quote = Quotation.objects.select_related('job__workshop').filter(
        job_id=job_id, pk=quote_id, status=Status.SENT, expires_at__lte=now,
    ).first()
    if not quote:
        return False
    quote.status = Status.EXPIRED
    quote.expired_at = now
    quote.save(update_fields=['status', 'expired_at', 'updated_at'])
    _timeline(quote, JobTimelineEvent.Kind.QUOTATION_EXPIRED)
    quotation_notification(quote, 'expired', owner=True)
    return True


def require_repair_approval(job):
    quote = latest_sent(job)
    if quote and quote.status != Status.APPROVED:
        raise ValidationError('Obtain approval for the latest quotation before starting repair or issuing parts.')
    return quote


def _charge(line):
    return line.kind, line.description, line.quantity, line.unit_price


@transaction.atomic
def convert_quote(owner, job_id, quote_id, *, token, invoice_token):
    job = lock_owned_job(owner, job_id)
    _unissued(job)
    quote = _quote(job, quote_id)
    _review(quote, token)
    latest = require_repair_approval(job)
    if quote != latest:
        raise ValidationError('Convert the latest approved quotation.')
    invoice, created = create_invoice(owner, job_id)
    if invoice.quotation_id == quote.pk:
        return invoice, False
    if not created and invoice_preview(invoice)['revision'] != invoice_token:
        raise ValidationError('The invoice draft changed. Review it before merging the quotation.')
    existing = [_charge(line) for line in invoice.lines.exclude(kind=Kind.PART)]
    if invoice.quotation_id:
        prior = [_charge(line) for line in invoice.quotation.lines.exclude(kind=Kind.PART)]
        for charge in prior:
            if charge in existing:
                existing.remove(charge)
    quoted = [_charge(line) for line in quote.lines.exclude(kind=Kind.PART)]
    remaining = Counter(quoted) - Counter(existing)
    combined = existing + list(remaining.elements())
    charges = [dict(zip(('kind', 'description', 'quantity', 'unit_price'), line)) for line in combined]
    subtotal = sum((line.total for line in invoice_lines(invoice) if line.kind == Kind.PART), ZERO)
    subtotal += sum((quantity * price for _, _, quantity, price in combined), ZERO)
    invoice = save_invoice_draft(owner, job_id, charges=charges, discount=min(quote.discount, subtotal),
                                 revision=invoice_preview(invoice)['revision'])
    invoice.quotation = quote
    invoice.save(update_fields=['quotation', 'updated_at'])
    return invoice, True


def _exceeds_approved_unit_tiers(approved, billed):
    available = 0
    for price in sorted(approved.keys() | billed.keys(), reverse=True):
        available += approved[price] - billed[price]
        if available < 0:
            return True
    return False


def compare_invoice_quote(quote, lines, total):
    approved = defaultdict(lambda: [0, ZERO, ZERO])
    billed = defaultdict(lambda: [0, ZERO, ZERO])
    approved_tiers = defaultdict(Counter)
    billed_tiers = defaultdict(Counter)
    descriptions = {}
    for rows, totals, tiers in ((quote.lines.all(), approved, approved_tiers), (lines, billed, billed_tiers)):
        for line in rows:
            if line.kind == Kind.PART:
                key = (line.kind, line.item_id if isinstance(line, QuotationLine) else line.usage.item_id)
            else:
                key = (line.kind, ' '.join(line.description.casefold().split()))
            descriptions.setdefault(key, line.description)
            quantity, amount, highest = totals[key]
            totals[key] = [quantity + line.quantity, amount + line.total, max(highest, line.unit_price)]
            tiers[key][line.unit_price] += line.quantity
    problems = []
    if total is not None and total > quote.total:
        problems.append('The final total exceeds the approved quotation.')
    differences = []
    exceeded = False
    for key, name in descriptions.items():
        quantity, amount, highest = billed[key]
        old_quantity, old_amount, old_highest = approved[key]
        tier_increase = _exceeds_approved_unit_tiers(approved_tiers[key], billed_tiers[key])
        if (quantity, amount, highest) != (old_quantity, old_amount, old_highest) or tier_increase:
            differences.append({
                'description': name, 'kind': Kind(key[0]).label, 'approved_quantity': old_quantity,
                'billed_quantity': quantity, 'approved_amount': old_amount, 'billed_amount': amount,
                'approved_unit_max': old_highest, 'billed_unit_max': highest,
            })
        exceeded |= quantity > old_quantity or amount > old_amount or highest > old_highest or tier_increase
    if exceeded:
        problems.append('A billed line exceeds the approved quantity, unit price or scope.')
    return differences, problems


def require_invoice_approval(invoice, preview):
    quote = require_repair_approval(invoice.job)
    if quote and invoice.quotation_id != quote.pk:
        raise ValidationError('Reconcile the invoice draft with the latest approved quotation first.')
    if quote:
        _, problems = compare_invoice_quote(quote, preview['lines'], preview['total'])
        if problems:
            raise ValidationError([*problems, 'Send a revised quotation for approval before issuing the invoice.'])
