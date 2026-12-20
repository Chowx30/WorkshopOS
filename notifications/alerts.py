from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from job_cards.models import JobCard
from job_cards.queries import lock_job_rows, workshop_jobs
from operations.models import RequestLimit
from quotations.models import Quotation
from quotations.services import expire_quote

from .services import Category, Target, notify


def overdue_queryset(now):
    return JobCard.objects.exclude(status=JobCard.Status.COMPLETED).filter(estimated_completion__lt=now)


@transaction.atomic
def notify_overdue(job_id, now):
    job = lock_job_rows(overdue_queryset(now)).filter(pk=job_id).select_related('workshop').first()
    if job and workshop_jobs(job.workshop).filter(pk=job.pk).exists():
        notify(recipient_id=job.workshop.owner_id, workshop_id=job.workshop_id, category=Category.REPAIR,
               target=Target.JOB, target_id=job.pk, event_key=f'overdue:{job.pk}:{job.estimated_completion.isoformat()}',
               message='An active repair is past its estimated completion.')


def check_alerts():
    now = timezone.now()
    expiries = Quotation.objects.filter(status=Quotation.Status.SENT, expires_at__lte=now).order_by('pk')
    overdue = overdue_queryset(now).order_by('pk')
    expiry_count = overdue_count = 0
    last = 0
    while batch := list(expiries.filter(pk__gt=last).values_list('pk', 'job_id')[:100]):
        for quote_id, job_id in batch:
            expire_quote(job_id, quote_id, now)
        expiry_count += len(batch)
        last = batch[-1][0]
    last = 0
    while batch := list(overdue.filter(pk__gt=last).values_list('pk', flat=True)[:100]):
        for job_id in batch:
            notify_overdue(job_id, now)
        overdue_count += len(batch)
        last = batch[-1]
    RequestLimit.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()
    return expiry_count, overdue_count
