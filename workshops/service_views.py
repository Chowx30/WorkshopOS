from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView, ListView, UpdateView

from .forms import ServiceFilterForm, ServiceStatusForm, WorkshopServiceForm
from .models import WorkshopService
from .services import filter_services, service_summary, workshop_services
from .validation import DUPLICATE_SERVICE_NAME, is_service_name_conflict
from .views import WorkshopOwnerAccessMixin


class WorkshopServiceAccessMixin(WorkshopOwnerAccessMixin):
    model = WorkshopService
    context_object_name = 'service'
    extra_context = {'services_navigation': True}
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return workshop_services(self.workshop)


class WorkshopServiceListView(WorkshopServiceAccessMixin, ListView):
    template_name = 'workshops/service_list.html'
    context_object_name = 'services'
    paginate_by = 12

    def get_queryset(self):
        queryset = super().get_queryset()
        self.summary = service_summary(queryset)
        self.filter_form = ServiceFilterForm(self.request.GET)
        if not self.filter_form.is_valid():
            return queryset.none()
        return filter_services(queryset, self.filter_form.cleaned_data)

    def get_context_data(self, **kwargs):
        return super().get_context_data(filter_form=self.filter_form, summary=self.summary, **kwargs)


class WorkshopServiceDetailView(WorkshopServiceAccessMixin, DetailView):
    template_name = 'workshops/service_detail.html'


@method_decorator(csrf_protect, name='dispatch')
class WorkshopServiceFormMixin(WorkshopServiceAccessMixin):
    template_name = 'workshops/service_form.html'
    form_class = WorkshopServiceForm
    http_method_names = ['get', 'post', 'head', 'options']

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'workshop': self.workshop}

    def form_valid(self, form):
        self.object = form.save(commit=False)
        try:
            with transaction.atomic():
                if self.object.pk is None:
                    self.object.save(force_insert=True)
                else:
                    # Edits leave activation and workshop ownership to their own controls.
                    self.object.save(update_fields=[*form.Meta.fields, 'updated_at'])
        except IntegrityError as error:
            if not is_service_name_conflict(error):
                raise
            form.add_error('name', DUPLICATE_SERVICE_NAME)
            return self.form_invalid(form)
        messages.success(self.request, self.success_message)
        return redirect('workshops:service_detail', self.object.pk)


class WorkshopServiceCreateView(WorkshopServiceFormMixin, CreateView):
    success_message = 'Service added.'


class WorkshopServiceUpdateView(WorkshopServiceFormMixin, UpdateView):
    success_message = 'Service details updated.'
    extra_context = {**WorkshopServiceAccessMixin.extra_context, 'editing': True}


@method_decorator(csrf_protect, name='dispatch')
class WorkshopServiceStatusView(WorkshopServiceAccessMixin, DetailView):
    http_method_names = ['post', 'options']

    def post(self, request, *args, **kwargs):
        service = self.get_object()
        form = ServiceStatusForm(request.POST)
        if not form.is_valid():
            return HttpResponseBadRequest('Choose Activate or Deactivate from the service page.')
        active = form.cleaned_data['status'] == 'active'
        self.get_queryset().filter(pk=service.pk).exclude(is_active=active).update(is_active=active, updated_at=timezone.now())
        messages.success(request, 'Service activated.' if active else 'Service deactivated.')
        return redirect('workshops:service_detail', service.pk)
