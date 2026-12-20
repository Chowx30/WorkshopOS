from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from job_cards.models import JobCard
from job_cards.queries import lock_job_rows, workshop_jobs
from notifications.services import Category, Target, notify
from quotations.models import Quotation
from quotations.services import expire_quote


def overdue_queryset(now):
    return JobCard.objects.exclude(status=JobCard.Status.COMPLETED).filter(estimated_completion__lt=now)


@transaction.atomic
def notify_overdue(job_id, now):
    job = lock_job_rows(overdue_queryset(now)).filter(pk=job_id).select_related('workshop').first()
    if job and workshop_jobs(job.workshop).filter(pk=job.pk).exists():
        notify(recipient_id=job.workshop.owner_id, workshop_id=job.workshop_id, category=Category.REPAIR,
               target=Target.JOB, target_id=job.pk, event_key=f'overdue:{job.pk}:{job.estimated_completion.isoformat()}',
               message='An active repair is past its estimated completion.')


class Command(BaseCommand):
    help = 'Expire pending quotations and record in-app overdue repair alerts.'

    def handle(self, *args, **options):
        now = timezone.now()
        expiries = list(Quotation.objects.filter(status=Quotation.Status.SENT, expires_at__lte=now).values_list('job_id', 'pk'))
        for job_id, quote_id in expiries:
            expire_quote(job_id, quote_id, now)
        overdue = list(overdue_queryset(now).values_list('pk', flat=True))
        for job_id in overdue:
            notify_overdue(job_id, now)
        self.stdout.write(f'Checked {len(expiries)} expiring quotations and {len(overdue)} overdue repairs.')
