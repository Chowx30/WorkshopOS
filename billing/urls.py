from django.urls import path

from .views import (
    CreateInvoiceView, CustomerInvoiceDetailView, CustomerInvoiceListView, InvoiceDetailView,
    InvoiceEditView, InvoiceIssueView, InvoiceListView, PaymentCreateView,
)

app_name = 'billing'
urlpatterns = [
    path('', InvoiceListView.as_view(), name='list'),
    path('create/<int:pk>/', CreateInvoiceView.as_view(), name='create'),
    path('<int:pk>/', InvoiceDetailView.as_view(), name='detail'),
    path('<int:pk>/edit/', InvoiceEditView.as_view(), name='edit'),
    path('<int:pk>/issue/', InvoiceIssueView.as_view(), name='issue'),
    path('<int:pk>/payments/', PaymentCreateView.as_view(), name='payment'),
    path('<int:pk>/print/', InvoiceDetailView.as_view(print_view=True), name='print'),
]

customer_patterns = [
    path('invoices/', CustomerInvoiceListView.as_view(), name='invoices'),
    path('invoices/<int:pk>/', CustomerInvoiceDetailView.as_view(), name='invoice_detail'),
    path('invoices/<int:pk>/print/', CustomerInvoiceDetailView.as_view(print_view=True), name='invoice_print'),
]
