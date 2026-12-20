"""
URL configuration for config project.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/5.2/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

from accounts.views import WorkshopPreviewView
from operations.views import health, run_alerts

urlpatterns = [
    path('', RedirectView.as_view(pattern_name='accounts:login'), name='home'),
    path('healthz/', health, name='healthz'),
    path('operations/alerts/', run_alerts, name='operational_alerts'),
    path('admin/', admin.site.urls),
    path('accounts/', include('accounts.urls')),
    # Personal vehicle and repair summaries require the customer business role.
    path('customer/', include('accounts.dashboard_urls')),
    # Each workshop view checks the user's role and ownership before returning data.
    path('workshops/', include('workshops.urls')),
    # Customer views enforce the administrator role and workshop boundary.
    path('customers/', include('customers.urls')),
    path('inventory/', include('inventory.urls')),
    path('vehicles/', include('vehicles.urls')),
    path('job-cards/', include('job_cards.urls')),
    path('invoices/', include('billing.urls')),
    path('assistant/', include('assistant.urls')),
    path('quotations/', include('quotations.urls')),
    path('notifications/', include('notifications.urls')),
    path('settings/', include('workspace.urls')),
    path('reports/', include('reports.urls')),
    # Keep the old owner landing URL as a protected redirect.
    path(
        'ui-preview/',
        WorkshopPreviewView.as_view(),
        name='ui_preview',
    ),
]

handler400 = 'operations.views.bad_request'
handler403 = 'operations.views.forbidden'
handler404 = 'operations.views.not_found'
handler500 = 'operations.views.server_error'

# Serve uploaded files during development when DEBUG is enabled.
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
