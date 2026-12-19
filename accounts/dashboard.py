from urllib.parse import urlencode

from django.core.paginator import Paginator
from django.db.models import Count, F, Q
from django.db.models.functions import Greatest

from billing.queries import customer_invoices, with_payment_total
from customers.models import WorkshopCustomer
from job_cards.models import JobCard, JobTimelineEvent
from job_cards.queries import completed_service_jobs, customer_jobs
from vehicles.queries import linked_workshop_vehicles
from workshops.models import Workshop


def job_rows(queryset):
    # Export only customer-visible fields; workshop notes and diagnosis never enter the context.
    rows = list(queryset.values(
        'pk', 'status', 'complaint', 'estimated_completion', 'completed_at',
        'created_at', 'updated_at',
        vehicle_make=F('vehicle__make'), vehicle_model=F('vehicle__model'),
        registration_number=F('vehicle__registration_number'), workshop_name=F('workshop__name'),
        activity_at=Greatest('created_at', 'updated_at'),
    ))
    for row in rows:
        # Reuse the existing reference format without fetching another database record.
        row['reference'] = JobCard(pk=row['pk']).reference
        row['status_label'] = JobCard.Status(row['status']).label
    return rows


def dashboard_context(user, parameters):
    # Only an explicit account link can make a workshop's customer record visible.
    customers = WorkshopCustomer.objects.filter(account=user)
    links = customers.aggregate(records=Count('pk'), workshops=Count('workshop_id', distinct=True))
    vehicles = linked_workshop_vehicles(user)
    jobs = customer_jobs(user)
    active_statuses = (JobCard.Status.PENDING, JobCard.Status.DIAGNOSING, JobCard.Status.IN_PROGRESS)
    counts = jobs.aggregate(
        active=Count('pk', filter=Q(status__in=active_statuses)),
        completed=Count('pk', filter=Q(status=JobCard.Status.COMPLETED)),
    )
    vehicle_page = Paginator(vehicles.order_by('registration_number', 'pk').values(
        'make', 'model', 'registration_number', 'year', workshop_name=F('workshop__name'),
    ), 6).get_page(parameters.get('vehicles_page'))
    active_page = Paginator(jobs.filter(status__in=active_statuses).order_by('-created_at', '-pk'), 4).get_page(parameters.get('repairs_page'))
    history_page = Paginator(completed_service_jobs(jobs), 5).get_page(parameters.get('history_page'))
    active_page.object_list = job_rows(active_page.object_list)
    history_page.object_list = job_rows(history_page.object_list)
    recent_activity = job_rows(jobs.order_by(Greatest('created_at', 'updated_at').desc(), '-pk')[:5])
    # Pagination preserves only the other page numbers, never submitted account IDs.
    garage_page = Paginator(user.personal_vehicles.all(), 6).get_page(parameters.get('garage_page'))
    workshops = Workshop.objects.filter(pk__in=customers.values('workshop_id')).values('name', 'city', 'area')
    workshop_page = Paginator(workshops, 6).get_page(parameters.get('workshops_page'))
    sections = (
        (garage_page, 'garage_page', 'my-garage'),
        (workshop_page, 'workshops_page', 'linked-workshops'),
        (vehicle_page, 'vehicles_page', 'my-vehicles'),
        (active_page, 'repairs_page', 'active-repairs'),
        (history_page, 'history_page', 'service-history'),
    )
    page_parameters = {parameter: page.number for page, parameter, _ in sections if page.number > 1}
    for page, parameter, section in sections:
        page.previous_url = f'?{urlencode({**page_parameters, parameter: page.previous_page_number()})}#{section}' if page.has_previous() else None
        page.next_url = f'?{urlencode({**page_parameters, parameter: page.next_page_number()})}#{section}' if page.has_next() else None
    updates = JobTimelineEvent.objects.filter(job__in=jobs, kind=JobTimelineEvent.Kind.PROGRESS).select_related('job', 'job__workshop').only(
        'job_id', 'job__workshop__name', 'message', 'created_at',
    ).order_by('-created_at', '-pk')[:5]
    invoices = with_payment_total(customer_invoices(user)).filter(grand_total__gt=F('paid_total')).order_by('-issued_at', '-pk')[:5]
    return {
        'customer_updates': updates, 'outstanding_invoices': invoices,
        'greeting_name': user.first_name.strip() or user.get_username(),
        'has_customer_records': bool(links['records']),
        'summary': {'vehicles': vehicle_page.paginator.count, 'workshops': links['workshops'], **counts},
        'garage_page': garage_page, 'workshop_page': workshop_page,
        'vehicle_page': vehicle_page, 'active_page': active_page, 'history_page': history_page,
        'recent_activity': recent_activity, 'repair_statuses': JobCard.Status.choices,
    }
