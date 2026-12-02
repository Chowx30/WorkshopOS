from django.urls import path

from .views import VehicleCreateView, VehicleDetailView

app_name = 'vehicles'
urlpatterns = [
    path('add/', VehicleCreateView.as_view(), name='add'),
    path('<int:pk>/', VehicleDetailView.as_view(), name='detail'),
]
