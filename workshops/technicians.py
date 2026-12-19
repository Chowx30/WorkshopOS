from uuid import uuid4

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_protect
from django.views.generic import CreateView, DetailView, ListView, UpdateView, View

from accounts.models import User
from job_cards.forms import style_fields
from job_cards.models import JobCard
from job_cards.queries import completed_service_jobs, workshop_jobs

from .forms import WorkshopFieldsMixin
from .models import Technician, Workshop
from .technician_queries import technician_workloads
from .views import WorkshopOwnerAccessMixin


@transaction.atomic
def create_technician(owner, *, submission_token, profile):
    if owner.role != User.Role.WORKSHOP_ADMIN or not owner.is_active:
        raise PermissionDenied
    workshop = get_object_or_404(Workshop.objects.select_for_update(no_key=True), owner=owner)
    fields = {field: profile[field] for field in TechnicianForm.Meta.fields}
    existing = workshop.technicians.filter(submission_token=submission_token).first()
    if existing:
        if any(getattr(existing, field) != value for field, value in fields.items()):
            raise ValidationError('This submission has already been used.')
        return existing, False
    technician = Technician(workshop=workshop, submission_token=submission_token, **fields)
    technician.full_clean()
    technician.save(force_insert=True)
    return technician, True


@transaction.atomic
def set_technician_status(owner, technician_id, *, active):
    if owner.role != User.Role.WORKSHOP_ADMIN or not owner.is_active:
        raise PermissionDenied
    technician = get_object_or_404(Technician.objects.select_for_update(no_key=True), pk=technician_id, workshop__owner=owner)
    if technician.is_active != active:
        technician.is_active = active
        technician.save(update_fields=['is_active', 'updated_at'])
    return technician


class TechnicianForm(WorkshopFieldsMixin, forms.ModelForm):
    class Meta:
        model = Technician
        fields = ('full_name', 'phone', 'email', 'specialization', 'experience_years')
        labels = {'experience_years': 'Experience (years)'}
        widgets = {'phone': forms.TextInput(attrs={'type': 'tel', 'autocomplete': 'tel'})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)


class TechnicianCreateForm(TechnicianForm):
    submission_token = forms.UUIDField(initial=uuid4, widget=forms.HiddenInput)


class TechnicianFilterForm(forms.Form):
    q = forms.CharField(required=False, max_length=160, label='Search technicians')
    specialization = forms.ChoiceField(required=False, choices=[('', 'All specializations'), *Technician.Specialization.choices])
    status = forms.ChoiceField(required=False, choices=[('', 'All statuses'), ('active', 'Active'), ('inactive', 'Inactive')])

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        style_fields(self)


class TechnicianStatusForm(WorkshopFieldsMixin, forms.Form):
    status = forms.ChoiceField(choices=[('active', 'Activate'), ('inactive', 'Deactivate')])


@method_decorator(csrf_protect, name='dispatch')
class TechnicianAccess(WorkshopOwnerAccessMixin):
    model = Technician
    extra_context = {'technicians_navigation': True}
    http_method_names = ['get', 'head', 'options']

    def get_queryset(self):
        return self.workshop.technicians.all()


class TechnicianListView(TechnicianAccess, ListView):
    template_name = 'technicians/list.html'
    context_object_name = 'technicians'
    paginate_by = 20

    def get_queryset(self):
        technicians = technician_workloads(self.workshop).order_by('full_name', 'pk')
        self.filters = TechnicianFilterForm(self.request.GET)
        if not self.filters.is_valid():
            return technicians.none()
        data = self.filters.cleaned_data
        if data['q']:
            technicians = technicians.filter(
                Q(full_name__icontains=data['q']) | Q(phone__icontains=data['q']) | Q(email__icontains=data['q']),
            )
        if data['specialization']:
            technicians = technicians.filter(specialization=data['specialization'])
        if data['status']:
            technicians = technicians.filter(is_active=data['status'] == 'active')
        return technicians

    def get_context_data(self, **kwargs):
        return super().get_context_data(filter_form=self.filters, **kwargs)


class TechnicianDetailView(TechnicianAccess, DetailView):
    template_name = 'technicians/detail.html'

    def get_context_data(self, **kwargs):
        jobs = workshop_jobs(self.workshop).filter(technician=self.object).select_related('vehicle')
        return super().get_context_data(
            active_jobs=Paginator(jobs.exclude(status=JobCard.Status.COMPLETED), 10).get_page(self.request.GET.get('active_page')),
            completed_jobs=Paginator(completed_service_jobs(jobs), 10).get_page(self.request.GET.get('completed_page')),
            **kwargs,
        )


class TechnicianFormView(TechnicianAccess):
    form_class = TechnicianForm
    template_name = 'technicians/form.html'
    http_method_names = ['get', 'post', 'head', 'options']

    def get_success_url(self):
        return reverse('workshops:technician_detail', args=[self.object.pk])


class TechnicianCreateView(TechnicianFormView, CreateView):
    form_class = TechnicianCreateForm

    def form_valid(self, form):
        try:
            self.object, created = create_technician(
                self.request.user, submission_token=form.cleaned_data['submission_token'], profile=form.cleaned_data,
            )
        except ValidationError as error:
            form.add_error(None, error.messages)
            return self.form_invalid(form)
        if created:
            messages.success(self.request, 'Technician saved.')
        return redirect(self.get_success_url())


class TechnicianUpdateView(TechnicianFormView, UpdateView):
    def form_valid(self, form):
        # Keep any concurrent activation or deactivation made outside the profile editor.
        form.instance.save(update_fields=[*form.Meta.fields, 'updated_at'])
        self.object = form.instance
        messages.success(self.request, 'Technician saved.')
        return redirect(self.get_success_url())


class TechnicianStatusView(TechnicianAccess, View):
    http_method_names = ['post', 'options']

    def post(self, request, pk):
        technician = get_object_or_404(self.get_queryset(), pk=pk)
        form = TechnicianStatusForm(request.POST)
        if form.is_valid():
            set_technician_status(request.user, pk, active=form.cleaned_data['status'] == 'active')
            messages.success(request, 'Technician status updated.')
        else:
            messages.error(request, 'Select a valid technician status.')
        return redirect('workshops:technician_detail', pk=technician.pk)
