from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.db import transaction
from django.db.models import F
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from customers.models import WorkshopCustomer
from vehicles.access import WorkshopAdminMixin
from vehicles.models import Vehicle

from .forms import JobCardCreateForm, JobCardEditForm, JobFilterForm, JobStatusForm
from .models import JobCard
from .queries import filter_jobs, job_summary


class JobAccessMixin(WorkshopAdminMixin):
    model = JobCard
    context_object_name = 'job'
    missing_workshop_template = 'job_cards/workshop_not_configured.html'

    def get_queryset(self):
        # Exclude inconsistent external writes before related customer data can be rendered.
        return super().get_queryset().filter(
            customer__workshop=self.workshop, vehicle__workshop=self.workshop,
            vehicle__customer_id=F('customer_id'),
        ).select_related('customer', 'vehicle')


class JobCardListView(JobAccessMixin, ListView):
    template_name = 'job_cards/job_list.html'
    context_object_name = 'jobs'
    paginate_by = 10
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = super().get_queryset()
        self.summary = job_summary(queryset)
        self.filter_form = JobFilterForm(self.request.GET)
        return filter_jobs(queryset, self.filter_form.cleaned_data) if self.filter_form.is_valid() else queryset.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(summary=self.summary, filter_form=self.filter_form)
        context['page_links'] = list(context['paginator'].get_elided_page_range(context['page_obj'].number, on_each_side=1, on_ends=1))
        return context


def detail_context(job, request, status_form=None):
    tabs = [('overview', 'Overview'), ('diagnosis', 'Diagnosis'), ('repairs', 'Repairs'), ('parts', 'Parts'), ('quotation', 'Quotation'), ('timeline', 'Timeline'), ('invoice', 'Invoice')]
    selected = request.GET.get('tab', 'overview')
    if selected not in dict(tabs):
        selected = 'overview'
    return {
        'job': job, 'job_cards_navigation': True, 'tabs': tabs, 'active_tab': selected,
        'status_form': status_form if status_form is not None else JobStatusForm(instance=job),
        # Highlight the current supported status without inventing a transition history.
        'job_stages': JobCard.Status.choices,
    }


class JobCardDetailView(JobAccessMixin, DetailView):
    template_name = 'job_cards/job_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(detail_context(self.object, self.request))
        return context


class JobFormMixin(SuccessMessageMixin):
    template_name = 'job_cards/job_form.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def form_invalid(self, form):
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)

    def get_success_url(self):
        return reverse('job_cards:detail', kwargs={'pk': self.object.pk})


@method_decorator(csrf_protect, name='dispatch')
class JobCardCreateView(JobAccessMixin, JobFormMixin, CreateView):
    form_class = JobCardCreateForm
    success_message = 'Job card created successfully.'

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workshop': self.workshop}

    def get_initial(self):
        initial = super().get_initial()
        # GET can preselect owned records but cannot save a job or change relationships.
        for parameter, model in (('customer', WorkshopCustomer), ('vehicle', Vehicle)):
            value = self.request.GET.get(parameter)
            if value:
                if not value.isascii() or not value.isdecimal() or not 0 < int(value) <= 9223372036854775807:
                    raise Http404
                conditions = {'customer': initial.get('customer')} if parameter == 'vehicle' else {}
                initial[parameter] = get_object_or_404(model, pk=value, workshop=self.workshop, **conditions)
        for field in ('complaint', 'status', 'estimated_completion'):
            if field in self.request.GET:
                initial[field] = self.request.GET[field]
        return initial

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # JSON is escaped by json_script; the server still validates both selections on POST.
        context['vehicle_choices'] = [
            {'id': vehicle.pk, 'customer': vehicle.customer_id, 'label': str(vehicle)}
            for vehicle in Vehicle.objects.filter(workshop=self.workshop, customer__workshop=self.workshop)
        ]
        return context


class JobUpdateView(JobAccessMixin, JobFormMixin, UpdateView):
    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            return super().post(request, *args, **kwargs)

    def get_object(self, queryset=None):
        if self.request.method == 'POST':
            queryset = self.get_queryset() if queryset is None else queryset
            # Lock the scoped job before binding the form to it.
            queryset = queryset.select_for_update(of=('self',), no_key=True)
        return super().get_object(queryset)


@method_decorator(csrf_protect, name='dispatch')
class JobCardUpdateView(JobUpdateView):
    form_class = JobCardEditForm
    success_message = 'Job card updated successfully.'


@method_decorator(csrf_protect, name='dispatch')
class JobStatusUpdateView(JobUpdateView):
    form_class = JobStatusForm
    http_method_names = ['post', 'options']
    success_message = 'Job status updated successfully.'

    def form_invalid(self, form):
        messages.error(self.request, 'Select a valid job status.')
        return render(self.request, 'job_cards/job_detail.html', detail_context(self.object, self.request, form), status=400)
