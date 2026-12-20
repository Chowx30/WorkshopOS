from decimal import Decimal

from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction

from accounts.models import User
from billing.models import Invoice
from inventory.models import InventoryItem
from inventory.queries import lock_inventory_rows
from inventory.validation import MAX_STOCK
from workshops.models import Workshop

from .models import JobCard, JobPartUsage, JobStockMovement, JobTimelineEvent
from .queries import lock_job_rows, workshop_jobs


def lock_owned_job(owner, job_id):
    if owner.role != User.Role.WORKSHOP_ADMIN or not owner.is_active:
        raise PermissionDenied
    try:
        return lock_job_rows(workshop_jobs(owner.workshop).select_related('workshop', 'customer', 'vehicle')).get(
            pk=job_id, workshop__owner=owner,
        )
    except (Workshop.DoesNotExist, JobCard.DoesNotExist):
        raise ValidationError('This job card is unavailable.') from None


def part_usage_total(usages):
    return sum((usage.total for usage in usages), Decimal('0.00'))


def plan_part_quantity(item, usage, quantity):
    if type(quantity) is not int or not 0 <= quantity <= MAX_STOCK:
        raise ValidationError('Enter a valid parts quantity.')
    before = usage.quantity if usage else 0
    unit_price = usage.unit_price if usage else item.billing_unit_price
    stock_after = item.quantity - (quantity - before)
    if not 0 <= stock_after <= MAX_STOCK:
        raise ValidationError('There is insufficient stock for this issue.' if quantity > before else 'The return would exceed the maximum stock quantity.')
    if quantity and unit_price is None:
        raise ValidationError('Set the customer billing price in inventory before issuing this part.')
    return before, stock_after, unit_price


@transaction.atomic
def set_job_part_quantity(owner, job_id, *, item_id, quantity, revision, token):
    if type(quantity) is not int or not 0 <= quantity <= MAX_STOCK:
        raise ValidationError('Enter a valid parts quantity.')
    job = lock_owned_job(owner, job_id)
    # Every parts write locks the job first, then its inventory item.
    previous = JobStockMovement.objects.filter(usage__job=job, submission_token=token).select_related('usage').first()
    if previous:
        if (previous.usage.item_id, previous.quantity_after) != (item_id, quantity):
            raise ValidationError('This submission has already been used.')
        return previous.usage, False
    if Invoice.objects.filter(job=job, issued_at__isnull=False).exists():
        raise ValidationError('The parts are locked because the invoice has been issued.')

    item = lock_inventory_rows(InventoryItem.objects.filter(workshop_id=job.workshop_id)).filter(pk=item_id).first()
    if item is None:
        raise ValidationError('Select an inventory item from this workshop.')
    usage = JobPartUsage.objects.filter(job=job, item=item).first()
    latest = usage.movements.values_list('pk', flat=True).first() if usage else None
    if (latest or 0) != revision:
        raise ValidationError('Parts usage changed. Review the current quantity before submitting again.')
    before, remaining, unit_price = plan_part_quantity(item, usage, quantity)
    difference = quantity - before
    if not difference:
        return usage, False

    if difference > 0:
        from quotations.services import require_repair_approval
        require_repair_approval(job)
    if usage is None:
        usage = JobPartUsage.objects.create(
            job=job, item=item, part_name=item.part_name, part_number=item.part_number,
            unit_price=unit_price, quantity=quantity, created_by=owner,
        )
    else:
        usage.quantity = quantity
        usage.save(update_fields=['quantity'])
    item.quantity = remaining
    item.save(update_fields=['quantity', 'updated_at'])
    JobStockMovement.objects.create(
        usage=usage, submission_token=token, quantity_before=before, quantity_after=quantity,
        stock_after=remaining, actor=owner,
    )
    Event = JobTimelineEvent.Kind
    JobTimelineEvent.objects.create(
        job=job, kind=Event.PARTS_ISSUED if difference > 0 else Event.PARTS_RETURNED,
        message=f'{abs(difference)} × {usage.part_name} ({usage.part_number})', actor=owner,
    )
    return usage, True


@transaction.atomic
def add_customer_progress(owner, job_id, *, message, token):
    message = message.strip()
    if not message or len(message) > 2000:
        raise ValidationError('Enter a customer update of up to 2,000 characters.')
    job = lock_owned_job(owner, job_id)
    event, created = JobTimelineEvent.objects.get_or_create(
        job=job, submission_token=token,
        defaults={'kind': JobTimelineEvent.Kind.PROGRESS, 'message': message, 'actor': owner},
    )
    if not created and event.message != message:
        raise ValidationError('This submission has already been used.')
    if created:
        from notifications.services import job_notification
        job_notification(job, [event])
    return event, created
