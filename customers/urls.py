from django.urls import path

from .views import CustomerCreateView, CustomerDetailView, CustomerLinkCodeView, CustomerListView, CustomerUpdateView

app_name = 'customers'

urlpatterns = [
    path('', CustomerListView.as_view(), name='list'),
    path('add/', CustomerCreateView.as_view(), name='add'),
    path('<int:pk>/', CustomerDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', CustomerUpdateView.as_view(), name='edit'),
    path('<int:pk>/link-code/issue/', CustomerLinkCodeView.as_view(), {'action': 'issue'}, name='issue_link_code'),
    path('<int:pk>/link-code/revoke/', CustomerLinkCodeView.as_view(), {'action': 'revoke'}, name='revoke_link_code'),
]
