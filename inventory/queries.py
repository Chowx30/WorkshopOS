from datetime import timedelta
from decimal import Decimal

from django.db.models import F, Q
from django.utils import timezone


def filter_inventory(queryset, filters):
    query = filters.get('q')
    if query:
        queryset = queryset.filter(Q(part_name__icontains=query) | Q(part_number__icontains=query) | Q(brand__icontains=query) | Q(category__icontains=query))
    status = filters.get('status')
    if status == 'out_of_stock':
        queryset = queryset.filter(quantity=0)
    elif status == 'low_stock':
        queryset = queryset.filter(quantity__gt=0, quantity__lte=F('reorder_level'))
    elif status == 'in_stock':
        queryset = queryset.filter(quantity__gt=F('reorder_level'))
    for parameter, field in (('category', 'category'), ('brand', 'brand'), ('location', 'storage_location')):
        if filters.get(parameter):
            queryset = queryset.filter(**{field: filters[parameter]})
    if filters.get('recent'):
        queryset = queryset.filter(created_at__gte=timezone.now() - timedelta(days=7))
    # The form allowlists sort fields before they reach order_by().
    return queryset.order_by(filters.get('sort') or 'part_name', 'pk')


def inventory_summary(queryset):
    summary = {'total_items': 0, 'low_stock': 0, 'total_value': Decimal('0.00')}
    # Stream only three columns and calculate with Decimal on both PostgreSQL and SQLite.
    for quantity, reorder_level, unit_price in queryset.order_by().values_list('quantity', 'reorder_level', 'unit_price').iterator():
        summary['total_items'] += 1
        summary['low_stock'] += int(0 < quantity <= reorder_level)
        summary['total_value'] += Decimal(quantity) * unit_price
    summary['total_value'] = summary['total_value'].quantize(Decimal('0.01'))
    return summary
