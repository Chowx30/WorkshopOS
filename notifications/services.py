from django.utils import timezone

from .models import Notification
from workspace.models import AccountPreferences


Category = Notification.Category
Target = Notification.Target


def notify(*, recipient_id, workshop_id, category, target, target_id, event_key, message):
    if recipient_id is None:
        return
    if AccountPreferences.objects.filter(account_id=recipient_id, **{category: False}).exists():
        return
    Notification.objects.get_or_create(
        recipient_id=recipient_id, event_key=event_key,
        defaults={'workshop_id': workshop_id, 'category': category, 'target': target, 'target_id': target_id, 'message': message},
    )


def booking_notification(booking, event, *, to_owner=False):
    messages = {
        'requested': 'A customer requested a service booking.',
        'accepted': 'Your workshop accepted your booking.',
        'rejected': 'Your workshop declined your booking.',
        'cancelled': 'Your workshop cancelled your booking.',
        'customer_cancelled': 'A customer cancelled their booking.',
        'converted': 'Your booking now has a Job Card.',
    }
    notify(recipient_id=booking.workshop.owner_id if to_owner else booking.customer_id,
           workshop_id=booking.workshop_id, category=Category.BOOKING, target=Target.BOOKING, target_id=booking.pk,
           event_key=f'booking:{booking.pk}:{event}', message=messages[event])


def job_notification(job, events):
    messages = {
        'pending': 'Your repair status changed.', 'diagnosing': 'Diagnosis started on your vehicle.',
        'in_progress': 'Work started on your vehicle.', 'estimate': 'Your workshop updated the estimated completion.',
        'progress': 'Your workshop posted a repair update.', 'completed': 'Your workshop completed your repair.',
        'reopened': 'Your workshop reopened your repair.',
    }
    delivered = [event for event in events if event.kind in messages]
    if not delivered or not job.customer.account_id:
        return
    for event in delivered:
        notify(recipient_id=job.customer.account_id, workshop_id=job.workshop_id, category=Category.REPAIR,
               target=Target.JOB, target_id=job.pk, event_key=f'job-event:{event.pk}', message=messages[event.kind])


def billing_notification(invoice, payment=None):
    job = invoice.job
    if payment is None:
        key, message = f'invoice:{invoice.pk}:issued', 'Your workshop issued an invoice.'
    elif invoice.outstanding == 0:
        key, message = f'payment:{payment.pk}', 'Your workshop recorded a payment. Your invoice is now fully paid.'
    else:
        key, message = f'payment:{payment.pk}', 'Your workshop recorded a payment on your invoice.'
    notify(recipient_id=job.customer.account_id, workshop_id=job.workshop_id, category=Category.BILLING,
           target=Target.INVOICE, target_id=invoice.pk, event_key=key, message=message)


def quotation_notification(quote, event, *, owner=False):
    job = quote.job
    messages = {
        'sent': 'A workshop quotation is ready for your review.',
        'revised': 'A revised workshop quotation is ready for your review.',
        'approved': 'A customer quotation was approved.',
        'rejected': 'A customer quotation was rejected.',
        'expired': 'A quotation expired before it was approved.',
        'withdrawn': 'Your workshop withdrew a quotation.',
    }
    notify(recipient_id=job.workshop.owner_id if owner else quote.recipient_id, workshop_id=job.workshop_id,
           category=Category.QUOTATION, target=Target.QUOTATION, target_id=quote.pk,
           event_key=f'quotation:{quote.pk}:{event}', message=messages[event])


def inventory_notification(item, status, token):
    notify(recipient_id=item.workshop.owner_id, workshop_id=item.workshop_id, category=Category.INVENTORY,
           target=Target.INVENTORY, target_id=item.pk, event_key=f'inventory:{item.pk}:{token}',
           message='An inventory item is out of stock.' if status == 'out_of_stock' else 'An inventory item is low in stock.')


def mark_read(recipient, notification_id=None):
    rows = Notification.objects.filter(recipient=recipient, read_at__isnull=True)
    if recipient.role == 'workshop_admin':
        rows = rows.filter(workshop__owner=recipient)
    if notification_id is not None:
        rows = rows.filter(pk=notification_id)
    return rows.update(read_at=timezone.now())
