from django.urls import path

from . import views

app_name = 'workspace'
urlpatterns = [
    path('', views.settings_page, name='settings'),
    path('assistant/clear/', views.clear_assistant, name='clear_assistant'),
    path('<str:section>/', views.settings_page, name='settings_section'),
]
