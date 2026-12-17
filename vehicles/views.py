from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import OuterRef, Q, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from customers.models import WorkshopCustomer
from job_cards.models import JobCard
from job_cards.queries import completed_service_jobs, workshop_jobs

from .access import WorkshopAdminMixin
from .forms import VehicleDirectoryForm, VehicleEditForm, VehicleForm
from .models import Vehicle
from .queries import workshop_vehicles


class VehicleAccessMixin(WorkshopAdminMixin):
    model = Vehicle
    extra_context = {'vehicles_navigation': True}

    def get_queryset(self):
        return workshop_vehicles(self.workshop).select_related('customer')


class VehicleListView(VehicleAccessMixin, ListView):
    template_name = 'vehicles/vehicle_list.html'
    context_object_name = 'vehicles'
    paginate_by = 20
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        self.directory = super().get_queryset()
        self.filter_form = VehicleDirectoryForm(
            self.request.GET,
            makes=self.directory.order_by('make').values_list('make', flat=True).distinct(),
            years=self.directory.exclude(year=None).order_by('-year').values_list('year', flat=True).distinct(),
        )
        if not self.filter_form.is_valid():
            return self.directory.none()

        queryset = self.directory
        filters = self.filter_form.cleaned_data
        if query := filters['q']:
            queryset = queryset.filter(
                Q(registration_number__icontains=query) | Q(make__icontains=query)
                | Q(model__icontains=query) | Q(customer__full_name__icontains=query),
            )
        if filters['make']:
            queryset = queryset.filter(make__iexact=filters['make'])
        if filters['year'] is not None:
            queryset = queryset.filter(year=filters['year'])

        latest_active_job = workshop_jobs(self.workshop).filter(vehicle_id=OuterRef('pk')).exclude(
            status=JobCard.Status.COMPLETED,
        )
        return queryset.annotate(active_job_status=Subquery(latest_active_job.values('status')[:1]))

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['filter_form'] = self.filter_form
        context['total_vehicles'] = self.directory.count()
        for vehicle in context['vehicles']:
            if vehicle.active_job_status:
                vehicle.active_job_label = JobCard.Status(vehicle.active_job_status).label
        return context


class VehicleFormMixin(SuccessMessageMixin):
    template_name = 'vehicles/vehicle_form.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workshop': self.workshop}

    def form_invalid(self, form):
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)


@method_decorator(csrf_protect, name='dispatch')
class VehicleCreateView(VehicleAccessMixin, VehicleFormMixin, CreateView):
    form_class = VehicleForm
    success_message = 'Vehicle registered successfully.'

    @cached_property
    def source(self):
        source = self.request.GET.get('source', 'job')
        if source not in ('job', 'directory', 'customer'):
            raise Http404
        return source

    @cached_property
    def preselected_customer(self):
        customer_id = self.request.GET.get('customer')
        if not customer_id and self.source != 'customer':
            return None
        if not customer_id or len(customer_id) > 19 or not customer_id.isascii() or not customer_id.isdecimal():
            raise Http404
        if not 0 < int(customer_id) <= 9223372036854775807:
            raise Http404
        return get_object_or_404(WorkshopCustomer, pk=customer_id, workshop=self.workshop)

    def get_initial(self):
        initial = super().get_initial()
        if self.preselected_customer is not None:
            initial['customer'] = self.preselected_customer
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if self.source == 'customer':
            kwargs['fixed_customer'] = self.preselected_customer
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        query = {}
        if self.preselected_customer is not None:
            query['customer'] = self.preselected_customer.pk
        if self.source == 'job':
            context.update(job_cards_navigation=True, vehicles_navigation=False, back_label='Back to Create Job Card')
            context['back_url'] = reverse('job_cards:add', query=query)
        elif self.source == 'customer':
            context['back_label'] = 'Back to Customer Profile'
            context['back_url'] = reverse('customers:detail', args=[self.preselected_customer.pk])
        else:
            context['back_label'] = 'Back to Vehicles'
            context['back_url'] = reverse('vehicles:list')
        if self.source != 'job':
            query['source'] = self.source
        context['form_url'] = reverse('vehicles:add', query=query)
        return context

    def get_success_url(self):
        if self.source == 'job':
            return reverse('job_cards:add', query={'customer': self.object.customer_id, 'vehicle': self.object.pk})
        return reverse('vehicles:detail', args=[self.object.pk])


@method_decorator(csrf_protect, name='dispatch')
class VehicleUpdateView(VehicleAccessMixin, VehicleFormMixin, UpdateView):
    form_class = VehicleEditForm
    success_message = 'Vehicle updated successfully.'

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return super().post(request, *args, **kwargs)

    def get_queryset(self):
        queryset = super().get_queryset()
        if self.request.method == 'POST':
            return queryset.select_for_update(of=('self',), no_key=True)
        return queryset

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            editing=True, back_label='Back to Vehicle', back_url=self.get_success_url(),
            form_url=reverse('vehicles:edit', args=[self.object.pk]), **kwargs,
        )

    def get_success_url(self):
        return reverse('vehicles:detail', args=[self.object.pk])


class VehicleDetailView(VehicleAccessMixin, DetailView):
    context_object_name = 'vehicle'
    template_name = 'vehicles/vehicle_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        jobs = workshop_jobs(self.workshop).filter(vehicle=self.object)
        active_jobs = jobs.exclude(status=JobCard.Status.COMPLETED)
        return super().get_context_data(
            active_jobs=Paginator(active_jobs, 10).get_page(self.request.GET.get('active_page')),
            service_history=Paginator(completed_service_jobs(jobs), 10).get_page(self.request.GET.get('history_page')),
            **kwargs,
        )
