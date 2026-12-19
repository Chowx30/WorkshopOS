from datetime import time, timedelta

from django.db.models import Count, F, Q
from django.utils import timezone

from workshops.operating_hours import WORKSHOP_TIME_ZONE

from .models import ServiceBooking
from .services import Status, appointment_in_dhaka


def valid_bookings():
    return ServiceBooking.objects.filter(personal_vehicle__owner_id=F('customer_id'), service__workshop_id=F('workshop_id'))


def customer_bookings(customer):
    return valid_bookings().filter(customer=customer)


def workshop_bookings(workshop):
    return valid_bookings().filter(workshop=workshop)


def day_bounds(date):
    return appointment_in_dhaka(date, time.min), appointment_in_dhaka(date + timedelta(days=1), time.min)


def appointments_on(queryset, date):
    start, end = day_bounds(date)
    return queryset.filter(status=Status.ACCEPTED, appointment_at__gte=start, appointment_at__lt=end).order_by('appointment_at', 'pk')


def booking_counts(queryset, now):
    start, end = day_bounds(timezone.localdate(now, WORKSHOP_TIME_ZONE))
    return queryset.aggregate(
        total=Count('pk'), pending=Count('pk', filter=Q(status=Status.PENDING)),
        accepted=Count('pk', filter=Q(status=Status.ACCEPTED)),
        today=Count('pk', filter=Q(status=Status.ACCEPTED, appointment_at__gte=start, appointment_at__lt=end)),
        upcoming=Count('pk', filter=Q(status=Status.ACCEPTED, appointment_at__gte=now)),
        converted=Count('pk', filter=Q(status=Status.CONVERTED)),
        history=Count('pk', filter=Q(appointment_at__lt=now) | Q(status__in=(Status.REJECTED, Status.CANCELLED, Status.CONVERTED))),
        closed=Count('pk', filter=Q(status__in=(Status.REJECTED, Status.CANCELLED))),
    )


def filter_bookings(queryset, filters, now):
    if query := filters.get('q'):
        queryset = queryset.filter(
            Q(reference__icontains=query) | Q(workshop__name__icontains=query) | Q(service_name__icontains=query)
            | Q(personal_vehicle__registration_number__icontains=query) | Q(personal_vehicle__make__icontains=query)
            | Q(personal_vehicle__model__icontains=query) | Q(contact_name__icontains=query) | Q(contact_phone__icontains=query),
        )
    if status := filters.get('status'):
        queryset = queryset.filter(status=status)
    if day := filters.get('date'):
        start, end = day_bounds(day)
        queryset = queryset.filter(appointment_at__gte=start, appointment_at__lt=end)
    if filters.get('period') == 'upcoming':
        return queryset.filter(appointment_at__gte=now, status__in=(Status.PENDING, Status.ACCEPTED)).order_by('appointment_at', 'pk')
    if filters.get('period') == 'previous':
        return queryset.filter(Q(appointment_at__lt=now) | Q(status__in=(Status.REJECTED, Status.CANCELLED, Status.CONVERTED)))
    return queryset


def customer_dashboard_bookings(customer):
    now = timezone.now()
    bookings = customer_bookings(customer).select_related('workshop')
    return {
        'pending_booking_requests': bookings.filter(status=Status.PENDING).order_by('appointment_at', 'pk')[:5],
        'accepted_booking_appointments': bookings.filter(status=Status.ACCEPTED, appointment_at__gte=now).order_by('appointment_at', 'pk')[:5],
    }


def workshop_dashboard_bookings(workshop):
    now = timezone.now()
    bookings = workshop_bookings(workshop)
    return {
        'booking_dashboard_counts': booking_counts(bookings, now),
        'today_booking_appointments': appointments_on(bookings, timezone.localdate(now, WORKSHOP_TIME_ZONE))[:5],
    }
