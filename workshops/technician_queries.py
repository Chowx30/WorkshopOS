from django.db.models import Count, Q

from job_cards.models import JobCard
from job_cards.queries import workshop_jobs


def technician_workloads(workshop):
    return workshop.technicians.annotate(
        active_jobs=Count('job_cards', filter=Q(
            job_cards__in=workshop_jobs(workshop).exclude(status=JobCard.Status.COMPLETED),
        )),
    )
