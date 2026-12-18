from django.db.models import Count, Q, Value
from django.db.models.functions import Lower, Trim

from .models import WorkshopService


SERVICE_STATUS_FILTERS = {'active': Q(is_active=True), 'inactive': Q(is_active=False)}


def workshop_services(workshop):
    return WorkshopService.objects.filter(workshop=workshop)


def services_named(queryset, name):
    return queryset.alias(normalized_name=Lower(Trim('name'))).filter(normalized_name=Lower(Trim(Value(name))))


def service_summary(queryset):
    return queryset.aggregate(total=Count('pk'), **{
        status: Count('pk', filter=predicate) for status, predicate in SERVICE_STATUS_FILTERS.items()
    })


def filter_services(queryset, filters):
    if filters['q']:
        queryset = queryset.filter(name__icontains=filters['q'])
    if filters['category']:
        queryset = queryset.filter(category=filters['category'])
    if filters['status']:
        queryset = queryset.filter(SERVICE_STATUS_FILTERS[filters['status']])
    return queryset
