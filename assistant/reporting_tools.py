from datetime import timedelta
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from billing.models import Payment, ZERO
from billing.queries import finance_summary, workshop_invoices
from bookings.models import ServiceBooking
from bookings.queries import workshop_bookings
from inventory.queries import STOCK_FILTERS
from job_cards.models import JobCard, JobStockMovement
from job_cards.queries import workshop_jobs
from vehicles.queries import workshop_vehicles
from workshops.technician_queries import technician_workloads

from .operation_helpers import DATE_RANGE, date_filter, enum, money, spec, start_of, today
from .results import tool_result
from .technician_tools import record as technician_record


PERIOD = enum(('today', 'week', 'month'))


def period_range(period):
    current = today()
    if period == 'month':
        start = current.replace(day=1)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    elif period == 'week':
        start = current - timedelta(days=current.weekday())
        end = start + timedelta(days=7)
    else:
        start, end = current, current + timedelta(days=1)
    return start, end


def _period(queryset, field, start, end):
    return queryset.filter(**{field + '__gte': start_of(start), field + '__lt': start_of(end)})


def _payments(workshop):
    return Payment.objects.filter(invoice__in=workshop_invoices(workshop), invoice__issued_at__isnull=False)


def workshop_summary(workshop, arguments):
    period = arguments.get('period', 'today')
    start, end = period_range(period)
    jobs = workshop_jobs(workshop)
    active = ~Q(status=JobCard.Status.COMPLETED)
    counts = jobs.aggregate(
        active_repairs=Count('pk', filter=active),
        completed_repairs=Count('pk', filter=Q(status=JobCard.Status.COMPLETED, completed_at__gte=start_of(start), completed_at__lt=start_of(end))),
        unassigned_jobs=Count('pk', filter=active & Q(technician__isnull=True)),
        overdue_repairs=Count('pk', filter=active & Q(estimated_completion__lt=timezone.now())),
    )
    inventory = workshop.inventory_items.aggregate(
        low_stock=Count('pk', filter=STOCK_FILTERS['low_stock']),
        out_of_stock=Count('pk', filter=STOCK_FILTERS['out_of_stock']),
    )
    bookings = _period(workshop_bookings(workshop), 'appointment_at', start, end).aggregate(
        pending_appointments=Count('pk', filter=Q(status=ServiceBooking.Status.PENDING)),
        accepted_appointments=Count('pk', filter=Q(status=ServiceBooking.Status.ACCEPTED)),
    )
    issued = workshop_invoices(workshop).filter(issued_at__isnull=False)
    invoiced = _period(issued, 'issued_at', start, end).aggregate(value=Sum('grand_total', default=ZERO))['value'].quantize(ZERO)
    collected = _period(_payments(workshop), 'created_at', start, end).aggregate(value=Sum('amount', default=ZERO))['value'].quantize(ZERO)
    movement = JobStockMovement.objects.filter(usage__job__in=jobs, usage__item__workshop=workshop)
    movement = _period(movement, 'created_at', start, end).aggregate(
        parts_issued=Sum(F('quantity_after') - F('quantity_before'), filter=Q(quantity_after__gt=F('quantity_before')), default=0),
        parts_returned=Sum(F('quantity_before') - F('quantity_after'), filter=Q(quantity_before__gt=F('quantity_after')), default=0),
    )
    workload = technician_workloads(workshop).filter(is_active=True).order_by('-active_jobs', 'full_name', 'pk')
    return tool_result('get_workshop_summary', f'{period.capitalize()} workshop report is on screen. '
                       f'{counts["active_repairs"]} repairs are active and BDT {money(collected)} was collected in this period.',
                       data={'summary': {
                           'period': period, 'date_from': start.isoformat(), 'date_to': (end - timedelta(days=1)).isoformat(),
                           'registered_customers': workshop.customers.count(), 'registered_vehicles': workshop_vehicles(workshop).count(),
                           **counts, **inventory, **bookings, **movement, 'invoiced_in_period': money(invoiced),
                           'collected_in_period': money(collected), 'outstanding_all_invoices': money(finance_summary(issued)['outstanding']),
                           'currency': 'BDT',
                       }, 'workloads': [technician_record(tech) for tech in workload[:8]]})


def collections(workshop, arguments):
    rows = _payments(workshop)
    if arguments.keys() & DATE_RANGE.keys():
        rows = date_filter(rows, 'created_at', arguments)
    else:
        start, end = period_range(arguments.get('period', 'today'))
        rows = _period(rows, 'created_at', start, end)
    method_totals = list(rows.order_by('method').values('method').annotate(amount=Sum('amount'), count=Count('pk')))
    collected = sum((row['amount'].quantize(ZERO) for row in method_totals), ZERO)
    return tool_result('get_collections', f'BDT {money(collected)} was collected.', data={
        'summary': {'collected_in_period': money(collected), 'currency': 'BDT'},
        'payment_methods': [{'payment_method': Payment.Method(row['method']).label, 'amount': money(row['amount']), 'count': row['count']}
                            for row in method_totals],
    })


TOOLS = {
    'get_workshop_summary': spec(workshop_summary, 'Report workshop activity and separate amounts invoiced in period, actually collected, and all current outstanding balances. Periods use Asia/Dhaka.',
                                 {'period': PERIOD}),
    'get_collections': spec(collections, 'Report BDT received by payment method in today, this week, this month or an explicit Dhaka date range.',
                             {'period': PERIOD, **DATE_RANGE}),
}
