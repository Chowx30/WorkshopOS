from django.db.models import Exists, OuterRef, Prefetch, Q
from django.db.models.functions import Lower
from django.urls import reverse
from django.utils import timezone

from .maps import coordinates, directions_url
from .models import ServiceCategory, Workshop, WorkshopService
from .operating_hours import is_workshop_open, weekly_operating_hours


DIRECTORY_FIELDS = ('id', 'name', 'area', 'city', 'latitude', 'longitude')
DETAIL_FIELDS = ('description', 'address', 'phone', 'email')
SERVICE_FIELDS = ('workshop_id', 'name', 'category', 'pricing_type', 'base_price')


def discoverable_workshops():
    return Workshop.objects.filter(
        is_active=True, is_discoverable=True, latitude__range=(-90, 90), longitude__range=(-180, 180),
    ).order_by(Lower('name'), 'pk')


def filter_workshops(queryset, *, q='', category=''):
    active_services = WorkshopService.objects.filter(workshop_id=OuterRef('pk'), is_active=True)
    if q:
        queryset = queryset.filter(
            Q(name__icontains=q) | Q(area__icontains=q) | Q(city__icontains=q) | Exists(active_services.filter(name__icontains=q)),
        )
    if category:
        queryset = queryset.filter(Exists(active_services.filter(category=category)))
    return queryset


def public_workshop_records(queryset, *, detail=False):
    workshop_fields = (*DIRECTORY_FIELDS, *DETAIL_FIELDS) if detail else DIRECTORY_FIELDS
    service_fields = (*SERVICE_FIELDS, 'description', 'duration_minutes') if detail else SERVICE_FIELDS
    return queryset.only(*workshop_fields).prefetch_related('operating_hours', Prefetch(
        'services', queryset=WorkshopService.objects.filter(is_active=True).only(*service_fields), to_attr='active_services',
    ))


def public_workshop(workshop, *, at, detail=False):
    schedule = weekly_operating_hours(workshop)
    open_now = is_workshop_open(schedule, at=at)
    point = coordinates(workshop)
    public = {
        'id': workshop.pk, 'name': workshop.name, 'area': workshop.area, 'city': workshop.city,
        'coordinates': point, 'open_now': open_now,
        'hours_label': 'Operating hours not configured' if open_now is None else ('Open now' if open_now else 'Closed now'),
        'url': reverse('customer_portal:workshop_detail', args=[workshop.pk]),
        'directions': directions_url(workshop) if point else None,
    }
    if detail:
        public.update({key: getattr(workshop, key) for key in DETAIL_FIELDS})
        groups = {category: [] for category in ServiceCategory.values}
        for service in workshop.active_services:
            groups[service.category].append({key: getattr(service, key) for key in (
                'id', 'name', 'pricing_type', 'base_price', 'description', 'duration_minutes',
            )})
        public['services_by_category'] = [(label, groups[code]) for code, label in ServiceCategory.choices if groups[code]]
        public['operating_days'] = [
            {'label': day.get_day_of_week_display(), 'is_closed': day.is_closed, 'opens_at': day.opens_at, 'closes_at': day.closes_at}
            for day in schedule.values()
        ] if open_now is not None else []
    else:
        categories = {service.category for service in workshop.active_services}
        public['categories'] = [label for code, label in ServiceCategory.choices if code in categories]
        public['services'] = [{'name': service.name, 'pricing_type': service.pricing_type, 'base_price': service.base_price}
                              for service in workshop.active_services[:3]]
    return public


def discovery_results(*, q='', category='', open_now=False):
    at = timezone.now()
    queryset = filter_workshops(discoverable_workshops(), q=q, category=category)
    records = [public_workshop(workshop, at=at) for workshop in public_workshop_records(queryset)]
    return [record for record in records if record['open_now']] if open_now else records


def marker_data(workshop):
    return {'id': str(workshop['id']), **{key: workshop[key] for key in ('name', 'area', 'city', 'coordinates', 'hours_label', 'url')}}
