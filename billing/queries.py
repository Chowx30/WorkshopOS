from django.db.models import Count, F, Q, Sum
from django.db.models.functions import Round

from job_cards.queries import customer_jobs, workshop_jobs

from .models import Invoice, ZERO


def workshop_invoices(workshop):
    return Invoice.objects.filter(job__in=workshop_jobs(workshop))


def customer_invoices(customer):
    return Invoice.objects.filter(job__in=customer_jobs(customer), issued_at__isnull=False)


def with_payment_total(queryset):
    return queryset.annotate(paid_total=Round(Sum('payments__amount', default=ZERO), precision=2))


def finance_summary(queryset):
    issued = with_payment_total(queryset.filter(issued_at__isnull=False))
    totals = issued.aggregate(
        invoiced=Sum('grand_total', default=ZERO),
        collected=Sum('paid_total', default=ZERO),
        unpaid=Count('pk', filter=Q(grand_total__gt=0, paid_total=0)),
    )
    for key in ('invoiced', 'collected'):
        totals[key] = totals[key].quantize(ZERO)
    totals['outstanding'] = totals['invoiced'] - totals['collected']
    return totals


def filter_invoices(queryset, filters):
    if query := filters.get('q'):
        condition = Q(job__customer__full_name__icontains=query) | Q(job__vehicle__registration_number__icontains=query) | Q(
            job_reference__icontains=query,
        ) | Q(booking_reference__icontains=query) | Q(customer_details__full_name__icontains=query) | Q(
            vehicle_details__registration_number__icontains=query,
        )
        reference = query.upper().removeprefix('INV-')
        if reference.isascii() and reference.isdecimal() and 0 < int(reference) <= 9223372036854775807:
            condition |= Q(pk=int(reference))
        job_ref = query.upper().removeprefix('JC-')
        if query.upper().startswith('JC-') and job_ref.isascii() and job_ref.isdecimal() and 0 < int(job_ref) <= 9223372036854775807:
            condition |= Q(job_id=int(job_ref))
        queryset = queryset.filter(condition)
    if filters.get('status') == 'draft':
        return queryset.filter(issued_at__isnull=True)
    if filters.get('status'):
        queryset = queryset.filter(issued_at__isnull=False)
    if filters.get('status') == Invoice.PaymentStatus.PAID:
        queryset = queryset.filter(grand_total=F('paid_total'))
    elif filters.get('status') == Invoice.PaymentStatus.PARTIAL:
        queryset = queryset.filter(grand_total__gt=F('paid_total'), paid_total__gt=0)
    elif filters.get('status') == Invoice.PaymentStatus.UNPAID:
        queryset = queryset.filter(grand_total__gt=0, paid_total=0)
    return queryset
