from dataclasses import dataclass
from datetime import date, timedelta

from django.db.models import Avg, Count, DecimalField, DurationField, ExpressionWrapper, F, OuterRef, Q, Subquery, Sum
from django.db.models.functions import TruncDate, TruncMonth, TruncWeek
from django.utils import timezone

from billing.models import InvoiceLine, Payment, ZERO
from billing.queries import finance_summary, with_payment_total, workshop_invoices
from bookings.queries import day_bounds, workshop_bookings
from inventory.queries import STOCK_FILTERS
from job_cards.models import JobCard, JobStockMovement
from job_cards.queries import workshop_jobs
from quotations.models import Quotation
from quotations.queries import owner_quotes
from workshops.operating_hours import WORKSHOP_TIME_ZONE


MONEY_FIELD = DecimalField(max_digits=28, decimal_places=2)
DURATION = ExpressionWrapper(F('completed_at') - F('created_at'), output_field=DurationField())
ACTIVE = Q(completed_at__isnull=True) & ~Q(status=JobCard.Status.COMPLETED)
CATEGORIES = {
    'overview': 'Overview', 'finance': 'Finance', 'jobs': 'Job Cards', 'technicians': 'Technicians',
    'inventory': 'Inventory', 'bookings': 'Bookings', 'quotations': 'Quotations', 'customers': 'Customers',
}
PERIODS = {
    'today': 'Today', 'yesterday': 'Yesterday', 'last7': 'Last 7 days', 'last30': 'Last 30 days',
    'month': 'This month', 'previous_month': 'Previous month', 'custom': 'Custom dates',
}


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    def condition(self, field):
        return Q(**{f'{field}__gte': day_bounds(self.start)[0], f'{field}__lt': day_bounds(self.end)[1]})

    def apply(self, rows, field):
        return rows.filter(self.condition(field))


def business_period(preset, *, start=None, end=None, today=None):
    today = today or timezone.localdate(timezone=WORKSHOP_TIME_ZONE)
    month_start = today.replace(day=1)
    if preset == 'custom':
        return Period(start, end)
    if preset == 'previous_month':
        last = month_start - timedelta(days=1)
        return Period(last.replace(day=1), last)
    if preset == 'month':
        next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
        return Period(month_start, next_month - timedelta(days=1))
    if preset == 'yesterday':
        yesterday = today - timedelta(days=1)
        return Period(yesterday, yesterday)
    return Period(today - timedelta(days={'today': 0, 'last7': 6, 'last30': 29}[preset]), today)


def rounded(value):
    return (value if value is not None else ZERO).quantize(ZERO)


def duration(value):
    if value is None:
        return '—'
    minutes = int(value.total_seconds() // 60)
    hours, remainder = divmod(minutes, 60)
    return f'{hours}h {remainder}m'


def rate(numerator, denominator):
    return f'{numerator / denominator:.1%}' if denominator else '—'


def table(title, headers, rows):
    return {'title': title, 'headers': headers, 'rows': list(rows)}


def metrics(title, pairs):
    return table(title, ('Metric', 'Value'), pairs)


def collected_total(workshop, period):
    return rounded(period.apply(payments(workshop), 'created_at').aggregate(value=Sum('amount', default=ZERO))['value'])


def issued(workshop):
    return workshop_invoices(workshop).filter(issued_at__isnull=False)


def payments(workshop):
    return Payment.objects.filter(invoice__in=issued(workshop))


def outstanding_rows(workshop):
    return with_payment_total(issued(workshop)).filter(grand_total__gt=F('paid_total'))


def overview(workshop, period):
    jobs = workshop_jobs(workshop)
    job_counts = jobs.aggregate(
        completed=Count('pk', filter=period.condition('completed_at') & Q(status=JobCard.Status.COMPLETED)),
        active=Count('pk', filter=ACTIVE),
        customers=Count('customer_id', distinct=True, filter=period.condition('created_at') | period.condition('completed_at')),
    )
    period_invoices = period.apply(issued(workshop), 'issued_at')
    amounts = period_invoices.aggregate(value=Sum('grand_total', default=ZERO))
    parts = InvoiceLine.objects.filter(invoice__in=period_invoices, kind=InvoiceLine.Kind.PART).aggregate(quantity=Sum('quantity', default=0))
    return [
        ('Invoiced in period (BDT)', rounded(amounts['value'])),
        ('Collected in period (BDT)', collected_total(workshop, period)),
        ('Current outstanding (BDT)', finance_summary(issued(workshop))['outstanding']),
        ('Completed jobs in period', job_counts['completed']),
        ('Currently active repairs', job_counts['active']),
        ('Booking requests in period', period.apply(workshop_bookings(workshop), 'created_at').count()),
        ('Active customers in period', job_counts['customers']),
        ('Part units billed in period', parts['quantity']),
    ]


def collections_by_period(workshop, period, group='daily'):
    trunc = {'daily': TruncDate, 'weekly': TruncWeek, 'monthly': TruncMonth}[group]
    values = period.apply(payments(workshop), 'created_at').annotate(bucket=trunc('created_at', tzinfo=WORKSHOP_TIME_ZONE))
    return [(bucket.date() if hasattr(bucket, 'date') else bucket, rounded(amount)) for bucket, amount in
            values.values('bucket').annotate(amount=Sum('amount')).order_by('bucket').values_list('bucket', 'amount')]


def invoice_balances(workshop):
    # Amounts are grouped by stable customer ID, so two customers of the same name stay separate.
    rows = outstanding_rows(workshop).order_by().values('job__customer_id', 'job__customer__full_name', 'pk', 'grand_total', 'paid_total')
    customers = {}
    for row in rows:
        key = row['job__customer_id']
        if key not in customers:
            customers[key] = [row['job__customer__full_name'], ZERO]
        customers[key][1] += row['grand_total'] - rounded(row['paid_total'])
    return sorted(customers.values(), key=lambda record: (-record[1], record[0].casefold()))


def finance(workshop, period):
    period_invoices = period.apply(issued(workshop), 'issued_at')
    totals = with_payment_total(period_invoices).aggregate(
        invoiced=Sum('grand_total', default=ZERO), discount=Sum('discount', default=ZERO), issued=Count('pk'),
        paid=Count('pk', filter=Q(paid_total=F('grand_total'))),
        unpaid=Count('pk', filter=Q(paid_total=0, grand_total__gt=0)),
        partial=Count('pk', filter=Q(paid_total__gt=0, grand_total__gt=F('paid_total'))),
    )
    charges = dict(InvoiceLine.objects.filter(invoice__in=period_invoices).order_by().values('kind').annotate(
        value=Sum(ExpressionWrapper(F('unit_price') * F('quantity'), output_field=MONEY_FIELD))).values_list('kind', 'value'))
    methods = period.apply(payments(workshop), 'created_at').order_by('method').values('method').annotate(count=Count('pk'), value=Sum('amount'))
    return [
        metrics('Invoices issued in period', [
            ('Issued invoices', totals['issued']), ('Paid', totals['paid']), ('Unpaid', totals['unpaid']), ('Partially paid', totals['partial']),
            ('Invoiced (BDT)', rounded(totals['invoiced'])), ('Discounts (BDT)', rounded(totals['discount'])),
            *[(f'{label} billed (BDT)', rounded(charges.get(key))) for key, label in InvoiceLine.Kind.choices],
        ]),
        *[table(f'{group.title()} collections', ('Period start', 'Collected BDT'), collections_by_period(workshop, period, group))
          for group in ('daily', 'weekly', 'monthly')],
        table('Payments by method', ('Method', 'Payments', 'Collected BDT'),
              [(Payment.Method(row['method']).label, row['count'], rounded(row['value'])) for row in methods]),
        table('Current outstanding balances by customer', ('Customer', 'Outstanding BDT'), invoice_balances(workshop)),
    ]


def jobs(workshop, period):
    rows = workshop_jobs(workshop)
    completed = period.apply(rows.filter(status=JobCard.Status.COMPLETED), 'completed_at')
    totals = rows.aggregate(
        new=Count('pk', filter=period.condition('created_at')), overdue=Count('pk', filter=ACTIVE & Q(estimated_completion__lt=timezone.now())),
        **{status: Count('pk', filter=Q(status=status)) for status in (JobCard.Status.PENDING, JobCard.Status.DIAGNOSING, JobCard.Status.IN_PROGRESS)},
    )
    timings = completed.aggregate(count=Count('pk'), elapsed=Avg(DURATION, filter=Q(completed_at__gte=F('created_at'))))
    service_types = period.apply(rows, 'created_at').filter(source_booking__workshop=workshop).order_by().values(
        'source_booking__service_name').annotate(count=Count('pk')).order_by('-count', 'source_booking__service_name')
    return [metrics('Job activity and current status', [
        ('New jobs in period', totals['new']), ('Completed in period', timings['count']), ('Average check-in to completion', duration(timings['elapsed'])),
        ('Current pending', totals['pending']), ('Current diagnosing', totals['diagnosing']),
        ('Current in progress', totals['in_progress']), ('Current overdue', totals['overdue']),
    ]), table('New jobs by recorded booking service', ('Service', 'Jobs'), [(row['source_booking__service_name'], row['count']) for row in service_types])]


def technician_rows(workshop, period):
    rows = workshop_jobs(workshop)
    data = rows.filter(technician__isnull=False).order_by().values('technician_id', 'technician__full_name').annotate(
        active=Count('pk', filter=ACTIVE), all_jobs=Count('pk', filter=period.condition('created_at')),
        completed=Count('pk', filter=period.condition('completed_at') & Q(status=JobCard.Status.COMPLETED)),
        elapsed=Avg(DURATION, filter=period.condition('completed_at') & Q(status=JobCard.Status.COMPLETED, completed_at__gte=F('created_at'))),
    )
    by_id = {row['technician_id']: row for row in data}
    return [
        {'name': tech.full_name, 'active': by_id.get(tech.pk, {}).get('active', 0),
         'assigned': by_id.get(tech.pk, {}).get('all_jobs', 0), 'completed': by_id.get(tech.pk, {}).get('completed', 0),
         'elapsed': duration(by_id.get(tech.pk, {}).get('elapsed'))}
        for tech in workshop.technicians.all()
    ]


def technicians(workshop, period):
    rows = sorted(technician_rows(workshop, period), key=lambda row: (-row['completed'], row['name'].casefold()))
    return [
        metrics('Current assignments', [('Unassigned active jobs', workshop_jobs(workshop).filter(ACTIVE, technician__isnull=True).count())]),
        table('Jobs attributed to the current technician assignment. Duration measures total job time.', (
            'Technician', 'Active now', 'New jobs in period', 'Completed in period', 'Average check-in to completion',
        ), [(row['name'], row['active'], row['assigned'], row['completed'], row['elapsed']) for row in rows]),
    ]


def parts_rows(workshop, period):
    movements = JobStockMovement.objects.filter(usage__item__workshop=workshop, usage__job__in=workshop_jobs(workshop))
    delta = F('quantity_after') - F('quantity_before')
    rows = period.apply(movements, 'created_at').order_by().values('usage__item__part_name', 'usage__item__part_number').annotate(
        issued=Sum(delta, filter=Q(quantity_after__gt=F('quantity_before')), default=0),
        returned=Sum(-delta, filter=Q(quantity_after__lt=F('quantity_before')), default=0),
    ).order_by('-issued', 'usage__item__part_name', 'usage__item__part_number')
    return [{'name': row['usage__item__part_name'], 'number': row['usage__item__part_number'], 'issued': row['issued'],
             'returned': row['returned'], 'net': row['issued'] - row['returned']} for row in rows]


def inventory(workshop, period):
    rows = workshop.inventory_items.all()
    stock = rows.aggregate(
        distinct_items=Count('pk'), stock=Sum('quantity', default=0),
        valuation=Sum(ExpressionWrapper(F('quantity') * F('unit_price'), output_field=MONEY_FIELD), default=ZERO),
        out_of_stock=Count('pk', filter=STOCK_FILTERS['out_of_stock']), low_stock=Count('pk', filter=STOCK_FILTERS['low_stock']),
    )
    billed = InvoiceLine.objects.filter(invoice__in=period.apply(issued(workshop), 'issued_at'), kind=InvoiceLine.Kind.PART).aggregate(
        amount=Sum(ExpressionWrapper(F('quantity') * F('unit_price'), output_field=MONEY_FIELD), default=ZERO))
    parts = parts_rows(workshop, period)
    return [metrics('Stock now and usage in period', [
        ('Distinct inventory items', stock['distinct_items']), ('Total stock quantity', stock['stock']),
        ('Inventory valuation at stock unit price (BDT)', rounded(stock['valuation'])),
        ('Low-stock items', stock['low_stock']), ('Out-of-stock items', stock['out_of_stock']),
        ('Part units issued in period', sum(row['issued'] for row in parts)),
        ('Part units returned in period', sum(row['returned'] for row in parts)),
        ('Net units used in period', sum(row['net'] for row in parts)), ('Parts billed in period (BDT)', rounded(billed['amount'])),
    ]), table('Parts ordered by issued units', ('Part', 'Part number', 'Issued', 'Returned', 'Net used'),
              [(row['name'], row['number'], row['issued'], row['returned'], row['net']) for row in parts])]


def bookings(workshop, period):
    rows = period.apply(workshop_bookings(workshop), 'created_at')
    status = rows.model.Status
    counts = rows.aggregate(total=Count('pk'), **{key: Count('pk', filter=Q(status=key)) for key in status.values})
    return [metrics('Booking requests created in period, by current status', [('Total bookings', counts['total']),
                    *[(label, counts[key]) for key, label in status.choices],
                    ('Conversion rate (converted ÷ all requests)', rate(counts[status.CONVERTED], counts['total']))])]


def quotations(workshop, period):
    issued_rows = period.apply(owner_quotes(workshop), 'sent_at')
    last_revision = issued_rows.filter(job_id=OuterRef('job_id')).order_by('-revision').values('pk')[:1]
    rows = issued_rows.filter(pk=Subquery(last_revision))
    counts = rows.aggregate(issued=Count('pk'),
                            approved=Count('pk', filter=Q(decision='approved')),
                            rejected=Count('pk', filter=Q(decision='rejected')),
                            expired=Count('pk', filter=Q(expired_at__isnull=False) | Q(status=Quotation.Status.SENT, expires_at__lte=timezone.now())),
                            approved_value=Sum('total', filter=Q(decision='approved'), default=ZERO))
    return [metrics('Most recent quotation issued per Job Card in period', [
        ('Issued quotations', counts['issued']), ('Approved quotations', counts['approved']),
        ('Rejected quotations', counts['rejected']), ('Expired quotations', counts['expired']),
        ('Approval rate (approved ÷ decided)', rate(counts['approved'], counts['approved'] + counts['rejected'])),
        ('Approved quotation value (BDT)', rounded(counts['approved_value'])),
    ])]


def customers(workshop, period):
    rows = workshop_jobs(workshop)
    new_jobs = period.apply(rows, 'created_at').order_by().values('customer_id')
    earlier_jobs = rows.filter(created_at__lt=day_bounds(period.start)[0]).order_by().values('customer_id')
    returning = workshop.customers.filter(pk__in=new_jobs).filter(pk__in=earlier_jobs)
    completed = period.apply(rows.filter(status=JobCard.Status.COMPLETED), 'completed_at').order_by().values('customer_id').distinct().count()
    balance = invoice_balances(workshop)
    return [metrics('Customer activity and current balances', [
        ('New customers in period', period.apply(workshop.customers.all(), 'created_at').count()),
                    ('Returning customers with new Job Cards', returning.count()), ('Customers with completed services in period', completed),
        ('Customers currently owing a balance', len(balance)),
    ]), table('Current outstanding balances', ('Customer', 'Outstanding BDT'), balance)]


REPORTS = {'finance': finance, 'jobs': jobs, 'technicians': technicians, 'inventory': inventory,
           'bookings': bookings, 'quotations': quotations, 'customers': customers}
