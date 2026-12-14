from django.urls import path

from .views import MyWorkshopView, WorkshopDashboardView, WorkshopEditView

app_name = 'workshops'

# Each page uses the authenticated owner's workshop.
urlpatterns = [
    path('', MyWorkshopView.as_view(), name='profile'),
    path('dashboard/', WorkshopDashboardView.as_view(), name='dashboard'),
    path('edit/', WorkshopEditView.as_view(), name='edit'),
]
