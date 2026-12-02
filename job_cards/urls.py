from django.urls import path

from .views import JobCardCreateView, JobCardDetailView, JobCardListView, JobCardUpdateView, JobStatusUpdateView

app_name = 'job_cards'
urlpatterns = [
    path('', JobCardListView.as_view(), name='list'),
    path('add/', JobCardCreateView.as_view(), name='add'),
    path('<int:pk>/', JobCardDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', JobCardUpdateView.as_view(), name='edit'),
    path('<int:pk>/status/', JobStatusUpdateView.as_view(), name='status'),
]
