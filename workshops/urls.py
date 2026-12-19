from django.urls import path

from bookings.urls import workshop_patterns

from .service_views import (
    WorkshopServiceCreateView, WorkshopServiceDetailView, WorkshopServiceListView,
    WorkshopServiceStatusView, WorkshopServiceUpdateView,
)
from .views import MyWorkshopView, WorkshopDashboardView, WorkshopDiscoveryPreviewView, WorkshopEditView, WorkshopHoursView

app_name = 'workshops'

# Each page uses the authenticated owner's workshop.
urlpatterns = [
    path('', MyWorkshopView.as_view(), name='profile'),
    path('dashboard/', WorkshopDashboardView.as_view(), name='dashboard'),
    path('edit/', WorkshopEditView.as_view(), name='edit'),
    path('discovery-preview/', WorkshopDiscoveryPreviewView.as_view(), name='discovery_preview'),
    path('services/', WorkshopServiceListView.as_view(), name='services'),
    path('services/add/', WorkshopServiceCreateView.as_view(), name='service_add'),
    path('services/<int:pk>/', WorkshopServiceDetailView.as_view(), name='service_detail'),
    path('services/<int:pk>/edit/', WorkshopServiceUpdateView.as_view(), name='service_edit'),
    path('services/<int:pk>/status/', WorkshopServiceStatusView.as_view(), name='service_status'),
    path('hours/', WorkshopHoursView.as_view(), name='hours'),
    *workshop_patterns,
]
