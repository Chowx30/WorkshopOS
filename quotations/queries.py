from django.db.models import Q
from django.utils import timezone

from job_cards.queries import customer_jobs, workshop_jobs

from .models import Quotation


def owner_quotes(workshop):
    return Quotation.objects.filter(job__in=workshop_jobs(workshop))


def customer_quotes(user):
    return Quotation.objects.filter(job__in=customer_jobs(user), sent_at__isnull=False).filter(
        Q(recipient=user) | Q(recipient__isnull=True),
    )


def latest_sent(job):
    return job.quotations.filter(sent_at__isnull=False).order_by('-revision').first()


def apply_status(rows, status):
    now = timezone.now()
    if status == Quotation.Status.EXPIRED:
        return rows.filter(Q(status=status) | Q(status=Quotation.Status.SENT, expires_at__lte=now))
    if status == Quotation.Status.SENT:
        return rows.filter(status=status, expires_at__gt=now)
    return rows.filter(status=status) if status else rows


def search_quotes(rows, query):
    if not query:
        return rows
    match = (Q(job__customer__full_name__icontains=query) | Q(job__vehicle__registration_number__icontains=query)
             | Q(document__customer_details__full_name__icontains=query)
             | Q(document__vehicle_details__registration_number__icontains=query)
             | Q(document__job_reference__icontains=query))
    reference = query.upper()
    is_job = reference.startswith('JC-')
    ref = reference.removeprefix('JC-' if is_job else 'QT-')
    if ref.isascii() and ref.isdecimal() and len(ref) <= 19 and 0 < int(ref) < 2**63:
        match |= Q(**{'job_id' if is_job else 'pk': int(ref)})
    return rows.filter(match)
