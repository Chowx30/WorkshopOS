from django.urls import path

from . import views

app_name = 'notifications'
urlpatterns = [
    path('', views.center, name='list'),
    path('read/', views.read_notice, name='read_all'),
    path('<int:pk>/', views.open_notice, name='open'),
    path('<int:pk>/read/', views.read_notice, name='read'),
]
