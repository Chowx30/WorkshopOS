from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.decorators.debug import sensitive_variables
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from accounts.models import User
from accounts.views import RoleRequiredMixin
from job_cards.models import JobCard
from job_cards.queries import completed_service_jobs, workshop_jobs
from vehicles.queries import workshop_vehicles
from workshops.models import Workshop

from .forms import CustomerSearchForm, WorkshopCustomerForm, WorkshopCustomerUpdateForm
from .linking import ISSUANCE_LIMIT, LinkUnavailable, active_link_expiry, issue_link_code, revoke_link_code, use_link_quota
from .models import WorkshopCustomer


class ConfiguredWorkshopMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names:
            return super().dispatch(request, *args, **kwargs)
        try:
            # The role guard runs first; workshop ownership comes only from the login.
            self.workshop = request.user.workshop
        except Workshop.DoesNotExist:
            # No customer ID can resolve without an owned workshop.
            return render(
                request, 'customers/workshop_not_configured.html', {'customers_navigation': True},
                status=404 if 'pk' in kwargs else 200,
            )
        return super().dispatch(request, *args, **kwargs)


@method_decorator(never_cache, name='dispatch')
class CustomerAccessMixin(RoleRequiredMixin, ConfiguredWorkshopMixin):
    required_role = User.Role.WORKSHOP_ADMIN
    model = WorkshopCustomer
    context_object_name = 'customer'
    extra_context = {'customers_navigation': True}

    def get_queryset(self):
        # Apply the workshop boundary before searching or looking up a customer ID.
        return super().get_queryset().filter(workshop=self.workshop)


class CustomerListView(CustomerAccessMixin, ListView):
    template_name = 'customers/customer_list.html'
    context_object_name = 'customers'
    paginate_by = 20
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = super().get_queryset()
        self.search_form = CustomerSearchForm(self.request.GET)
        if not self.search_form.is_valid():
            return queryset.none()
        query = self.search_form.cleaned_data['q']
        if query:
            # Keep the OR search inside the already scoped workshop queryset.
            queryset = queryset.filter(Q(full_name__icontains=query) | Q(phone__icontains=query) | Q(email__icontains=query))
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['search_form'] = self.search_form
        context['search_query'] = self.search_form.cleaned_data.get('q', '')
        return context


class CustomerDetailView(CustomerAccessMixin, DetailView):
    template_name = 'customers/customer_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        vehicles = workshop_vehicles(self.workshop).filter(customer=self.object)
        jobs = workshop_jobs(self.workshop).filter(customer=self.object).select_related('vehicle')
        active_jobs = jobs.exclude(status=JobCard.Status.COMPLETED)
        return super().get_context_data(
            vehicles=Paginator(vehicles, 10).get_page(self.request.GET.get('vehicle_page')),
            open_jobs=Paginator(active_jobs, 10).get_page(self.request.GET.get('active_page')),
            recent_service=completed_service_jobs(jobs)[:10],
            link_expires_at=active_link_expiry(self.object),
            **kwargs,
        )


class CustomerFormMixin(SuccessMessageMixin):
    template_name = 'customers/customer_form.html'
    form_class = WorkshopCustomerForm
    http_method_names = ['get', 'post', 'head', 'options']

    def form_valid(self, form):
        try:
            # Check the full model after server-owned relationships have been assigned.
            form.instance.full_clean()
        except ValidationError as error:
            form.add_error(None, error.messages)
            return self.form_invalid(form)
        return super().form_valid(form)

    def form_invalid(self, form):
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('customers:detail', kwargs={'pk': self.object.pk})


@method_decorator(csrf_protect, name='dispatch')
class CustomerCreateView(CustomerAccessMixin, CustomerFormMixin, CreateView):
    success_message = 'Customer registered successfully.'

    def form_valid(self, form):
        # Register a walk-in record without creating or linking an authentication account.
        form.instance.workshop = self.workshop
        form.instance.account = None
        return super().form_valid(form)


@method_decorator(csrf_protect, name='dispatch')
class CustomerUpdateView(CustomerAccessMixin, CustomerFormMixin, UpdateView):
    form_class = WorkshopCustomerUpdateForm
    success_message = 'Customer details updated successfully.'


@method_decorator(csrf_protect, name='dispatch')
class CustomerLinkCodeView(CustomerAccessMixin, DetailView):
    http_method_names = ['post', 'options']

    @sensitive_variables('code')
    def post(self, request, pk, action):
        customer = self.get_object()
        if request.POST.keys() - {'csrfmiddlewaretoken'}:
            return HttpResponseBadRequest('Use the actions on the customer profile to manage linking codes.')
        profile = reverse('customers:detail', args=[pk]) + '#customer-account-link'
        try:
            if action == 'revoke':
                if revoke_link_code(request.user, pk):
                    messages.success(request, 'Linking code revoked.')
                else:
                    messages.info(request, 'There is no active linking code to revoke.')
                return redirect(profile)

            if customer.account_id is not None:
                raise LinkUnavailable
            if retry_after := use_link_quota(request.user, ISSUANCE_LIMIT):
                response = render(request, 'customers/link_code.html', {'customer': customer}, status=429)
                response['Retry-After'] = retry_after
                return response
            code, expires_at = issue_link_code(request.user, pk)
        except LinkUnavailable:
            messages.error(request, 'This customer record is no longer available for linking.')
            return redirect(profile)

        return render(request, 'customers/link_code.html', {
            'customer': customer, 'code': code, 'expires_at': expires_at,
        })
