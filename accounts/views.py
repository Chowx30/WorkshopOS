from urllib.parse import urlsplit

from django.contrib.auth.mixins import UserPassesTestMixin
from django.contrib.auth.views import LoginView
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import PermissionDenied
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import CreateView, TemplateView

from .forms import CustomerRegistrationForm
from .models import User


class RoleBasedLoginView(LoginView):
    role_destinations = {
        User.Role.CUSTOMER: 'accounts:customer_welcome',
        User.Role.WORKSHOP_ADMIN: 'ui_preview',
    }

    def get_default_redirect_url(self):
        destination = self.role_destinations.get(self.request.user.role)
        # Deferred roles authenticate normally but have no permitted temporary destination.
        if destination is None:
            raise PermissionDenied('This role does not have access to a temporary workspace.')
        return reverse(destination)

    def get_success_url(self):
        # Check the role first so even a safe next URL cannot admit deferred roles.
        destination = self.get_default_redirect_url()
        redirect_url = self.get_redirect_url()
        # Keep Django's host/scheme validation and honor next only within this role's page.
        if redirect_url and urlsplit(redirect_url).path == destination:
            return redirect_url
        return destination


class RoleRequiredMixin(UserPassesTestMixin):
    required_role = None

    def test_func(self):
        # Django redirects anonymous users and returns 403 for authenticated role mismatches.
        return self.request.user.is_authenticated and self.request.user.role == self.required_role


# Protect the public form and keep passwords out of Django's exception reports.
@method_decorator([
    sensitive_post_parameters('password1', 'password2'), csrf_protect, never_cache,
], name='dispatch')
class CustomerRegistrationView(SuccessMessageMixin, CreateView):
    form_class = CustomerRegistrationForm
    template_name = 'accounts/register.html'
    http_method_names = ['get', 'post', 'head', 'options']
    # Require a normal login after saving through the project's existing default database.
    success_url = reverse_lazy('accounts:login')
    success_message = 'Your customer account has been created. You can now sign in.'


@method_decorator(never_cache, name='dispatch')
class CustomerWelcomeView(RoleRequiredMixin, TemplateView):
    required_role = User.Role.CUSTOMER
    template_name = 'accounts/customer_welcome.html'
    http_method_names = ['get', 'head', 'options']
    # Supply static navigation labels without querying or implementing customer modules.
    extra_context = {
        'customer_workspace': True,
        'customer_navigation': (
            ('Dashboard', 'home'),
            ('My Vehicles', 'car'),
            ('My Job Cards', 'invoice'),
            ('Service Requests', 'wrench'),
            ('Quotations', 'invoice'),
            ('Invoices', 'invoice'),
            ('Appointments', 'calendar'),
            ('Messages', 'messages'),
        ),
    }


@method_decorator(never_cache, name='dispatch')
class WorkshopPreviewView(RoleRequiredMixin, TemplateView):
    required_role = User.Role.WORKSHOP_ADMIN
    template_name = 'foundation_preview.html'
    http_method_names = ['get', 'head', 'options']
