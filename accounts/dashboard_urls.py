from django.urls import path

from billing.urls import customer_patterns as invoice_patterns
from bookings.urls import customer_patterns

from .discovery_views import PublicWorkshopDetailView, WorkshopDiscoveryView
from .portal import (
    ConfirmWorkshopLinkView, GarageAssociateView, GarageCreateView, GarageDetailView,
    GarageListView, GarageUpdateView, LinkWorkshopView, PersonalProfileView,
)
from .repairs import CustomerRepairDetailView
from .views import CustomerDashboardView

app_name = 'customer_portal'

# Keep the personal dashboard separate from workshop-side /customers/ management.
urlpatterns = [
    path('dashboard/', CustomerDashboardView.as_view(), name='dashboard'),
    path('repairs/<int:pk>/', CustomerRepairDetailView.as_view(), name='repair_detail'),
    path('profile/', PersonalProfileView.as_view(), name='profile'),
    path('garage/', GarageListView.as_view(), name='garage'),
    path('garage/add/', GarageCreateView.as_view(), name='garage_add'),
    path('garage/<int:pk>/', GarageDetailView.as_view(), name='garage_detail'),
    path('garage/<int:pk>/edit/', GarageUpdateView.as_view(), name='garage_edit'),
    path('garage/<int:pk>/associate/', GarageAssociateView.as_view(), name='garage_associate'),
    path('link/', LinkWorkshopView.as_view(), name='link'),
    path('link/confirm/', ConfirmWorkshopLinkView.as_view(), name='confirm_link'),
    path('workshops/', WorkshopDiscoveryView.as_view(), name='workshop_discovery'),
    path('workshops/<int:pk>/', PublicWorkshopDetailView.as_view(), name='workshop_detail'),
    *customer_patterns,
    *invoice_patterns,
]
