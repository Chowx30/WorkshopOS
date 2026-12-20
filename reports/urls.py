from django.urls import path

from .views import report

app_name = 'reports'
urlpatterns = [
    path('', report, name='overview'),
    path('<str:category>/', report, name='category'),
    path('<str:category>/csv/', report, {'output': 'csv'}, name='csv'),
    path('<str:category>/print/', report, {'output': 'print'}, name='print'),
]
