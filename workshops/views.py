from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import ValidationError
from django.shortcuts import render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.generic import DetailView, TemplateView, UpdateView

from accounts.models import User
from accounts.views import RoleRequiredMixin

from .dashboard import workshop_dashboard_context
from .forms import WorkshopForm
from .models import Workshop


class WorkshopRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names:
            return super().dispatch(request, *args, **kwargs)
        # The role guard runs first; submitted IDs never choose the workshop.
        self.workshop = Workshop.objects.filter(owner=request.user).first()
        if self.workshop is None:
            # Stop before form handling so a missing workshop can never be created here.
            return render(request, 'workshops/workshop_not_configured.html', {
                'workshop_navigation': True,
            })
        return super().dispatch(request, *args, **kwargs)

    def get_object(self, queryset=None):
        # DetailView and UpdateView reuse the workshop already found for this owner.
        return self.workshop


@method_decorator(never_cache, name='dispatch')
class OwnedWorkshopMixin(RoleRequiredMixin, WorkshopRequiredMixin):
    model = Workshop
    required_role = User.Role.WORKSHOP_ADMIN
    context_object_name = 'workshop'
    extra_context = {'workshop_navigation': True}


class MyWorkshopView(OwnedWorkshopMixin, DetailView):
    template_name = 'workshops/workshop_detail.html'
    http_method_names = ['get', 'head', 'options']


@method_decorator(never_cache, name='dispatch')
class WorkshopDashboardView(RoleRequiredMixin, TemplateView):
    required_role = User.Role.WORKSHOP_ADMIN
    template_name = 'workshops/dashboard.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        owner = self.request.user
        context['owner_name'] = owner.first_name.strip() or owner.get_username()
        try:
            workshop = owner.workshop
        except Workshop.DoesNotExist:
            return context
        context['workshop'] = workshop
        context.update(workshop_dashboard_context(workshop))
        return context


@method_decorator(csrf_protect, name='dispatch')
class WorkshopEditView(OwnedWorkshopMixin, SuccessMessageMixin, UpdateView):
    template_name = 'workshops/workshop_form.html'
    context_object_name = 'workshop'
    form_class = WorkshopForm
    http_method_names = ['get', 'post', 'head', 'options']
    success_message = 'Workshop profile updated successfully.'

    def form_valid(self, form):
        try:
            # Also validate the existing owner, which is intentionally absent from the form.
            form.instance.full_clean()
        except ValidationError as error:
            form.add_error(None, error.messages)
            return self.form_invalid(form)
        return super().form_valid(form)

    def form_invalid(self, form):
        # Keep submitted values and show a message alongside the field errors.
        messages.error(self.request, 'Please correct the errors below.')
        return super().form_invalid(form)

    def get_success_url(self):
        # Always return to My Workshop rather than trusting submitted redirect URLs.
        return reverse('workshops:profile')
