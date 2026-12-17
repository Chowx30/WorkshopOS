from django.urls import path

from .views import VehicleCreateView, VehicleDetailView, VehicleListView, VehicleUpdateView

app_name = 'vehicles'
urlpatterns = [
    path('', VehicleListView.as_view(), name='list'),
    path('add/', VehicleCreateView.as_view(), name='add'),
    path('<int:pk>/', VehicleDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', VehicleUpdateView.as_view(), name='edit'),
]
