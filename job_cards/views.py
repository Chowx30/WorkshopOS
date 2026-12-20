from uuid import uuid4

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView, ListView, UpdateView, View

from billing.models import Invoice
from bookings.models import ServiceBooking
from customers.models import WorkshopCustomer
from inventory.models import InventoryItem
from inventory.queries import inventory_search
from vehicles.access import WorkshopAdminMixin
from vehicles.models import Vehicle

from .forms import JobCardCreateForm, JobCardEditForm, JobFilterForm, JobStatusForm, PartQuantityForm, ProgressUpdateForm
from .models import JobCard, JobStockMovement
from .operations import add_customer_progress, part_usage_total, set_job_part_quantity
from .queries import filter_jobs, job_summary, lock_job_rows, workshop_jobs


class JobAccessMixin(WorkshopAdminMixin):
    model = JobCard
    context_object_name = 'job'
    missing_workshop_template = 'job_cards/workshop_not_configured.html'

    def get_queryset(self):
        return workshop_jobs(self.workshop).select_related('customer', 'vehicle', 'technician')


class JobCardListView(JobAccessMixin, ListView):
    template_name = 'job_cards/job_list.html'
    context_object_name = 'jobs'
    paginate_by = 10
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        queryset = super().get_queryset()
        self.summary = job_summary(queryset)
        self.filter_form = JobFilterForm(self.request.GET, workshop=self.workshop)
        return filter_jobs(queryset, self.filter_form.cleaned_data) if self.filter_form.is_valid() else queryset.none()

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(summary=self.summary, filter_form=self.filter_form)
        context['page_links'] = list(context['paginator'].get_elided_page_range(context['page_obj'].number, on_each_side=1, on_ends=1))
        return context


def detail_context(job, request, status_form=None, *, selected=None):
    tabs = [('overview', 'Overview'), ('diagnosis', 'Diagnosis'), ('repairs', 'Repairs'), ('parts', 'Parts'), ('quotation', 'Quotation'), ('timeline', 'Timeline'), ('invoice', 'Invoice')]
    selected = selected or request.GET.get('tab', 'overview')
    if selected not in dict(tabs):
        selected = 'overview'
    context = {
        'job': job, 'job_cards_navigation': True, 'tabs': tabs, 'active_tab': selected,
        'status_form': status_form if status_form is not None else JobStatusForm(instance=job),
        # Highlight the current supported status without inventing a transition history.
        'job_stages': JobCard.Status.choices,
        'requested_booking': ServiceBooking.objects.filter(job_card=job, workshop_id=job.workshop_id).first(),
    }
    if selected == 'quotation':
        context['job_quotes'] = job.quotations.order_by('-revision')[:5]
    if selected in ('parts', 'invoice', 'quotation'):
        context['invoice'] = Invoice.objects.filter(job=job).first()
    if selected == 'parts':
        usages = list(job.part_usages.filter(item__workshop_id=job.workshop_id).select_related('item').annotate(
            revision=Subquery(JobStockMovement.objects.filter(usage_id=OuterRef('pk')).values('pk')[:1]),
        ))
        query = request.GET.get('parts_q', '').strip()[:120]
        inventory = InventoryItem.objects.filter(workshop_id=job.workshop_id).exclude(pk__in=[usage.item_id for usage in usages])
        if query:
            inventory = inventory.filter(inventory_search(query))
        inventory_page = Paginator(inventory, 8).get_page(request.GET.get('stock_page'))
        for usage in usages:
            usage.token, usage.return_token = uuid4(), uuid4()
        for item in inventory_page:
            item.token = uuid4()
        context.update(
            part_usages=usages, parts_total=part_usage_total(usages), parts_query=query,
            inventory_page=inventory_page,
            job_movements=JobStockMovement.objects.filter(
                usage__job=job, usage__item__workshop_id=job.workshop_id,
            ).select_related('usage', 'actor')[:10],
        )
    if selected == 'timeline':
        context.update(
            timeline_page=Paginator(job.timeline_events.all(), 20).get_page(request.GET.get('page')),
            progress_form=ProgressUpdateForm(),
        )
    return context



class JobCardDetailView(JobAccessMixin, DetailView):
    template_name = 'job_cards/job_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context.update(detail_context(self.object, self.request))
        return context


class JobFormMixin:
    template_name = 'job_cards/job_form.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def form_invalid(self, form):
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)

    def form_valid(self, form):
        try:
            self.object = form.save(actor=self.request.user)
        except ValidationError as error:
            if hasattr(error, 'error_dict') and set(error.error_dict) <= form.fields.keys():
                for field, errors in error.error_dict.items():
                    form.add_error(field, errors)
            else:
                form.add_error(None, error.messages)
            return self.form_invalid(form)
        messages.success(self.request, self.success_message)
        return redirect(self.get_success_url())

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
            queryset = lock_job_rows(queryset)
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


@method_decorator(csrf_protect, name='dispatch')
class JobOperationView(JobAccessMixin, View):
    http_method_names = ['post', 'options']
    tab = None
    form_class = None

    def post(self, request, pk):
        job = get_object_or_404(self.get_queryset(), pk=pk)
        form = self.form_class(request.POST)
        if form.is_valid():
            try:
                self.perform(request.user, job.pk, **form.cleaned_data)
            except ValidationError as error:
                form.add_error(None, error)
            else:
                messages.success(request, self.success_message)
                return redirect(f"{reverse('job_cards:detail', args=[job.pk])}?tab={self.tab}")
        # Rebuild the selected tab without trusting a submitted tab or redirect target.
        context = detail_context(job, request, selected=self.tab)
        context[self.context_form_name] = form
        return render(request, 'job_cards/job_detail.html', context, status=400)


class JobPartUpdateView(JobOperationView):
    tab = 'parts'
    form_class = PartQuantityForm
    context_form_name = 'part_form'
    perform = staticmethod(set_job_part_quantity)
    success_message = 'Part quantity saved.'


class ProgressUpdateView(JobOperationView):
    tab = 'timeline'
    form_class = ProgressUpdateForm
    context_form_name = 'progress_form'
    perform = staticmethod(add_customer_progress)
    success_message = 'Customer-visible update published.'
