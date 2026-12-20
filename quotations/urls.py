from django.urls import path

from . import views

app_name = 'quotations'
urlpatterns = [
    path('', views.directory, name='list'),
    path('create/<int:job_id>/', views.create, name='create'),
    path('<int:pk>/', views.detail, name='detail'),
    path('<int:pk>/edit/', views.edit, name='edit'),
    path('<int:pk>/print/', views.detail, {'printable': True}, name='print'),
    path('<int:pk>/<str:operation>/', views.action, name='action'),
]
