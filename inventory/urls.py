from django.urls import path

from .views import InventoryCreateView, InventoryExportView, InventoryJobHistoryView, InventoryListView, InventoryUpdateView

app_name = 'inventory'

urlpatterns = [
    path('', InventoryListView.as_view(), name='list'),
    path('add/', InventoryCreateView.as_view(), name='add'),
    path('export/', InventoryExportView.as_view(), name='export'),
    path('<int:pk>/job-history/', InventoryJobHistoryView.as_view(), name='job_history'),
    path('<int:pk>/edit/', InventoryUpdateView.as_view(), name='edit'),
]
