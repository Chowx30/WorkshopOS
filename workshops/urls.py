from django.urls import path

from .views import MyWorkshopView, WorkshopEditView

app_name = 'workshops'

# Neither route accepts an ID; each page uses the authenticated admin's workshop.
urlpatterns = [
    path('', MyWorkshopView.as_view(), name='profile'),
    path('edit/', WorkshopEditView.as_view(), name='edit'),
]
