from django.urls import path

from . import views


app_name = 'assistant'
urlpatterns = [
    path('chat/', views.chat, name='chat'),
    path('transcribe/', views.transcribe_audio, name='transcribe'),
    path('confirm/', views.confirm, name='confirm'),
    path('cancel/', views.cancel, name='cancel'),
    path('reset/', views.reset, name='reset'),
]
