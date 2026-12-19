from django.urls import path

from .views import (
    JobCardCreateView, JobCardDetailView, JobCardListView, JobCardUpdateView, JobPartUpdateView,
    JobStatusUpdateView, ProgressUpdateView,
)

app_name = 'job_cards'
urlpatterns = [
    path('', JobCardListView.as_view(), name='list'),
    path('add/', JobCardCreateView.as_view(), name='add'),
    path('<int:pk>/', JobCardDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', JobCardUpdateView.as_view(), name='edit'),
    path('<int:pk>/parts/', JobPartUpdateView.as_view(), name='parts'),
    path('<int:pk>/progress/', ProgressUpdateView.as_view(), name='progress'),
    path('<int:pk>/status/', JobStatusUpdateView.as_view(), name='status'),
]
