from django.db.models import Avg, Count, DurationField, ExpressionWrapper, F, Q

from .models import JobCard


def workshop_jobs(workshop):
    # Exclude records whose customer or vehicle conflicts with the workshop.
    return JobCard.objects.filter(
        workshop=workshop, customer__workshop=workshop, vehicle__workshop=workshop,
        vehicle__customer_id=F('customer_id'),
    ).filter(Q(technician__isnull=True) | Q(technician__workshop=workshop))


def customer_jobs(customer):
    return JobCard.objects.filter(
        customer__account=customer, workshop_id=F('customer__workshop_id'),
        vehicle__customer_id=F('customer_id'), vehicle__workshop_id=F('workshop_id'),
    )


def completed_service_jobs(queryset):
    return queryset.filter(status=JobCard.Status.COMPLETED).order_by(
        F('completed_at').desc(nulls_last=True), '-created_at', '-pk',
    )


def lock_job_rows(queryset):
    return queryset.select_for_update(of=('self',), no_key=True)


def filter_jobs(queryset, filters):
    query = filters.get('q')
    if query:
        search = Q(customer__full_name__icontains=query) | Q(vehicle__registration_number__icontains=query) | Q(vehicle__make__icontains=query) | Q(vehicle__model__icontains=query)
        reference = query.upper().removeprefix('JC-')
        # Bound numeric references before passing them to a BigAutoField database lookup.
        if reference.isascii() and reference.isdecimal() and 0 < int(reference) <= 9223372036854775807:
            search |= Q(pk=int(reference))
        queryset = queryset.filter(search)
    if filters.get('status'):
        queryset = queryset.filter(status=filters['status'])
    if filters.get('technician'):
        queryset = queryset.filter(technician=filters['technician'])
    if filters.get('open_only'):
        queryset = queryset.exclude(status=JobCard.Status.COMPLETED)
    if filters.get('unassigned'):
        queryset = queryset.filter(technician__isnull=True)
    if filters.get('date_from'):
        queryset = queryset.filter(created_at__date__gte=filters['date_from'])
    if filters.get('date_to'):
        queryset = queryset.filter(created_at__date__lte=filters['date_to'])
    # Sorting is allowlisted by the filter form and stays within the owned queryset.
    return queryset.order_by('created_at', 'pk') if filters.get('sort') == 'oldest' else queryset.order_by('-created_at', '-pk')


def job_summary(queryset):
    valid_completion = Q(status=JobCard.Status.COMPLETED, completed_at__gte=F('created_at'))
    result = queryset.aggregate(
        total=Count('pk'),
        in_progress=Count('pk', filter=Q(status=JobCard.Status.IN_PROGRESS)),
        pending=Count('pk', filter=Q(status=JobCard.Status.PENDING)),
        completed=Count('pk', filter=Q(status=JobCard.Status.COMPLETED)),
        timed_completions=Count('pk', filter=valid_completion),
        average=Avg(ExpressionWrapper(F('completed_at') - F('created_at'), output_field=DurationField()), filter=valid_completion),
    )
    # Average turnaround uses recorded completion times only, never an estimate.
    result['turnaround'] = None
    if result['average'] is not None:
        minutes = int(result['average'].total_seconds() // 60)
        days, minutes = divmod(minutes, 1440)
        hours, minutes = divmod(minutes, 60)
        result['turnaround'] = (f'{days}d {hours}h' if days else f'{hours}h {minutes}m') if hours or days else (f'{minutes}m' if minutes else '<1 min')
    return result
