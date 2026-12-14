from django.urls import path

from .views import CustomerDashboardView

app_name = 'customer_portal'

# Keep the personal dashboard separate from workshop-side /customers/ management.
urlpatterns = [path('dashboard/', CustomerDashboardView.as_view(), name='dashboard')]
