from django.db.models import Count, Q
from django.utils import timezone
from django.db.models.functions import Coalesce, Greatest

from billing.models import Payment
from billing.queries import finance_summary, with_payment_total, workshop_invoices
from inventory.queries import STOCK_FILTERS
from job_cards.models import JobCard
from job_cards.queries import workshop_jobs
from quotations.queries import owner_quotes
from vehicles.queries import workshop_vehicles

from .technician_queries import technician_workloads


DASHBOARD_LIST_LIMIT = 5


def workshop_dashboard_context(workshop):
    customers = workshop.customers.all()
    vehicles = workshop_vehicles(workshop)
    jobs = workshop_jobs(workshop)
    inventory = workshop.inventory_items.all()

    job_counts = jobs.aggregate(
        **{status.value: Count('pk', filter=Q(status=status)) for status in JobCard.Status},
        unassigned=Count('pk', filter=Q(technician__isnull=True) & ~Q(status=JobCard.Status.COMPLETED)),
    )
    active_jobs = sum(job_counts[status] for status in (
        JobCard.Status.PENDING, JobCard.Status.DIAGNOSING, JobCard.Status.IN_PROGRESS,
    ))

    low_stock = STOCK_FILTERS['low_stock']
    out_of_stock = STOCK_FILTERS['out_of_stock']
    stock_counts = inventory.aggregate(
        total=Count('pk'), low_stock=Count('pk', filter=low_stock),
        out_of_stock=Count('pk', filter=out_of_stock),
    )

    customer_count = customers.count()
    vehicle_count = vehicles.count()
    issued = workshop_invoices(workshop).filter(issued_at__isnull=False)
    technicians = technician_workloads(workshop).filter(is_active=True)
    return {
        'quotation_counts': owner_quotes(workshop).aggregate(
            pending=Count('pk', filter=Q(status='sent', expires_at__gt=timezone.now())),
            approved=Count('pk', filter=Q(status='approved')),
        ),
        'active_technicians': workshop.technicians.filter(is_active=True).count(), 'unassigned_jobs': job_counts['unassigned'],
        'technician_workloads': technicians.order_by('-active_jobs', 'full_name', 'pk')[:DASHBOARD_LIST_LIMIT],
        'financial_summary': finance_summary(issued),
        'recent_invoices': with_payment_total(issued).order_by('-issued_at', '-pk')[:DASHBOARD_LIST_LIMIT],
        'recent_payments': Payment.objects.filter(invoice__in=issued).select_related('invoice')[:DASHBOARD_LIST_LIMIT],
        'overview': [
            ('Customers', customer_count, 'customers'),
            ('Registered vehicles', vehicle_count, 'car'),
            ('Active job cards', active_jobs, 'wrench'),
            ('Completed job cards', job_counts[JobCard.Status.COMPLETED], 'shield'),
            ('Inventory items', stock_counts['total'], 'box'),
        ],
        'can_register_vehicle': customer_count > 0,
        'can_create_job': vehicle_count > 0,
        'job_statuses': [(status.value, status.label, job_counts[status.value]) for status in JobCard.Status],
        'stock_counts': stock_counts,
        'stock_alert_count': stock_counts['low_stock'] + stock_counts['out_of_stock'],
        'recent_jobs': jobs.select_related('customer', 'vehicle').only(
            'status', 'customer__full_name', 'vehicle__make', 'vehicle__model', 'vehicle__registration_number',
        ).annotate(
            # Coalesce keeps active jobs with no completion time sortable on SQLite too.
            activity_at=Greatest('created_at', 'updated_at', Coalesce('completed_at', 'created_at')),
        ).order_by('-activity_at', '-pk')[:DASHBOARD_LIST_LIMIT],
        # Include the workshop key so the reverse managers can attach it without extra lookups.
        'recent_customers': customers.only('workshop', 'full_name', 'created_at').order_by('-created_at', '-pk')[:DASHBOARD_LIST_LIMIT],
        'inventory_alerts': inventory.filter(low_stock | out_of_stock).only(
            'workshop', 'part_name', 'part_number', 'quantity', 'reorder_level',
        ).order_by('quantity', 'part_name', 'pk')[:DASHBOARD_LIST_LIMIT],
    }
