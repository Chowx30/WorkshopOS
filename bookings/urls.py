from django.urls import path

from .views import (
    BookingCreateView, CustomerBookingCancelView, CustomerBookingDetailView, CustomerBookingListView,
    WorkshopBookingActionView, WorkshopBookingDetailView, WorkshopBookingListView,
)


customer_patterns = [
    path('bookings/', CustomerBookingListView.as_view(), name='bookings'),
    path('bookings/<int:pk>/', CustomerBookingDetailView.as_view(), name='booking_detail'),
    path('bookings/<int:pk>/cancel/', CustomerBookingCancelView.as_view(), name='booking_cancel'),
    path('workshops/<int:pk>/book/', BookingCreateView.as_view(), name='book_workshop'),
]

workshop_patterns = [
    path('bookings/', WorkshopBookingListView.as_view(), name='bookings'),
    path('bookings/<int:pk>/', WorkshopBookingDetailView.as_view(), name='booking_detail'),
    path('bookings/<int:pk>/accept/', WorkshopBookingActionView.as_view(action='accept'), name='booking_accept'),
    path('bookings/<int:pk>/reject/', WorkshopBookingActionView.as_view(action='reject'), name='booking_reject'),
    path('bookings/<int:pk>/cancel/', WorkshopBookingActionView.as_view(action='cancel'), name='booking_cancel'),
    path('bookings/<int:pk>/convert/', WorkshopBookingActionView.as_view(action='convert'), name='booking_convert'),
]
