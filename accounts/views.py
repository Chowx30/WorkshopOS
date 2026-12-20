from urllib.parse import urlencode, urlsplit

from django.contrib import messages
from django.contrib.auth.mixins import UserPassesTestMixin
from django.contrib.auth.views import LoginView
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.urls import reverse, reverse_lazy
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_post_parameters
from django.views.generic import CreateView, RedirectView, TemplateView

from bookings.queries import customer_dashboard_bookings
from config.db_errors import is_unique_conflict
from workshops.operating_hours import WORKSHOP_TIME_ZONE

from .dashboard import dashboard_context
from .forms import PUBLIC_LOGIN_ROLES, CustomerRegistrationForm, WorkshopOwnerRegistrationForm, WorkshopRegistrationForm
from .models import User


class RoleBasedLoginView(LoginView):
    role_destinations = {
        User.Role.CUSTOMER: 'customer_portal:dashboard',
        User.Role.WORKSHOP_ADMIN: 'workshops:dashboard',
    }

    def get_initial(self):
        initial = super().get_initial()
        account_type = self.request.GET.get('account_type')
        if account_type in PUBLIC_LOGIN_ROLES:
            initial['account_type'] = account_type
        return initial

    def get_default_redirect_url(self):
        destination = self.role_destinations.get(self.request.user.role)
        # The login form rejects unsupported roles before the session is created.
        if destination is None:
            raise PermissionDenied('This role does not have access to a workspace.')
        return reverse(destination)

    def get_success_url(self):
        # Check the role first so even a safe next URL cannot admit deferred roles.
        destination = self.get_default_redirect_url()
        redirect_url = self.get_redirect_url()
        # Keep Django's host/scheme validation and honor next only within this role's page.
        if redirect_url:
            target = urlsplit(redirect_url)
            if target.path == destination:
                return redirect_url
            if self.request.user.role == User.Role.WORKSHOP_ADMIN and target.path == reverse('ui_preview'):
                return target._replace(path=destination).geturl()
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
    success_message = 'Your Car Owner account has been created. You can now sign in.'

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError as error:
            if not is_unique_conflict(
                error, constraint='accounts_user_username_key', sqlite_target='accounts_user.username',
            ):
                raise
            form.add_error('username', User._meta.get_field('username').error_messages['unique'])
            return self.form_invalid(form)


@method_decorator([
    sensitive_post_parameters('owner-password1', 'owner-password2'), csrf_protect, never_cache,
], name='dispatch')
class WorkshopOwnerRegistrationView(TemplateView):
    template_name = 'accounts/workshop_register.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def dispatch(self, request, *args, **kwargs):
        # Onboarding creates a new account; signed-in users cannot add another workshop here.
        if request.user.is_authenticated:
            raise PermissionDenied('Sign out before registering a new Workshop Owner account.')
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.setdefault('owner_form', WorkshopOwnerRegistrationForm(prefix='owner'))
        context.setdefault('workshop_form', WorkshopRegistrationForm(prefix='workshop'))
        return context

    def post(self, request, *args, **kwargs):
        owner_form = WorkshopOwnerRegistrationForm(request.POST, prefix='owner')
        workshop_form = WorkshopRegistrationForm(request.POST, prefix='workshop')
        # Validate both forms before either record is written.
        owner_valid = owner_form.is_valid()
        workshop_valid = workshop_form.is_valid()
        if owner_valid and workshop_valid:
            try:
                # A failed workshop save must roll back the new owner account as well.
                with transaction.atomic():
                    owner = owner_form.save()
                    workshop = workshop_form.save(commit=False)
                    workshop.owner = owner
                    workshop.full_clean()
                    workshop.save()
            except ValidationError as error:
                workshop_form.add_error(None, error.messages)
            except IntegrityError:
                owner_form.add_error(None, 'We could not create your account. Please try again.')
            else:
                messages.success(request, 'Your Workshop Owner account and workshop have been created. You can now sign in.')
                return redirect(f"{reverse('accounts:login')}?{urlencode({'account_type': User.Role.WORKSHOP_ADMIN})}")
        return self.render_to_response(self.get_context_data(owner_form=owner_form, workshop_form=workshop_form))


@method_decorator(never_cache, name='dispatch')
class CustomerWelcomeView(RoleRequiredMixin, TemplateView):
    required_role = User.Role.CUSTOMER
    template_name = 'accounts/customer_welcome.html'
    http_method_names = ['get', 'head', 'options']
    # Keep the old welcome URL available without querying customer records.
    extra_context = {'customer_workspace': True}


@method_decorator(never_cache, name='dispatch')
class CustomerDashboardView(RoleRequiredMixin, TemplateView):
    required_role = User.Role.CUSTOMER
    template_name = 'accounts/customer_dashboard.html'
    http_method_names = ['get', 'head', 'options']
    extra_context = {'customer_workspace': True}

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # Page parameters control pagination only, never which account owns the data.
        context.update(dashboard_context(self.request.user, self.request.GET))
        context.update(customer_dashboard_bookings(self.request.user), booking_timezone=WORKSHOP_TIME_ZONE)
        from quotations.queries import apply_status, customer_quotes
        quotes = customer_quotes(self.request.user)
        context.update(
            pending_quotations=apply_status(quotes, 'sent').filter(recipient=self.request.user)[:5],
            recent_quote_decisions=quotes.exclude(decision='').order_by('-decided_at', '-pk')[:5],
        )
        return context


@method_decorator(never_cache, name='dispatch')
class WorkshopPreviewView(RoleRequiredMixin, RedirectView):
    required_role = User.Role.WORKSHOP_ADMIN
    pattern_name = 'workshops:dashboard'
    http_method_names = ['get', 'head', 'options']
