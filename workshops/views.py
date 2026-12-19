from django.contrib import messages
from django.contrib.messages.views import SuccessMessageMixin
from django.core.exceptions import ValidationError
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_protect
from django.views.generic import DetailView, FormView, TemplateView, UpdateView

from accounts.models import User
from accounts.views import RoleRequiredMixin
from bookings.queries import workshop_dashboard_bookings

from .dashboard import workshop_dashboard_context
from .discovery import public_workshop, public_workshop_records
from .forms import WeeklyOperatingHoursForm, WorkshopProfileForm
from .maps import WorkshopMapMixin, coordinates
from .models import Workshop
from .operating_hours import WORKSHOP_TIME_ZONE, is_workshop_open, save_weekly_operating_hours, weekly_operating_hours
from .services import workshop_services


class WorkshopRequiredMixin:
    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names:
            return super().dispatch(request, *args, **kwargs)
        # The role guard runs first; submitted IDs never choose the workshop.
        self.workshop = Workshop.objects.filter(owner=request.user).first()
        if self.workshop is None:
            # Stop before form handling so a missing workshop can never be created here.
            return render(
                request, 'workshops/workshop_not_configured.html', self.extra_context,
                status=404 if 'pk' in kwargs else 200,
            )
        return super().dispatch(request, *args, **kwargs)


@method_decorator(never_cache, name='dispatch')
class WorkshopOwnerAccessMixin(RoleRequiredMixin, WorkshopRequiredMixin):
    required_role = User.Role.WORKSHOP_ADMIN


class OwnedWorkshopMixin(WorkshopOwnerAccessMixin):
    model = Workshop
    context_object_name = 'workshop'
    extra_context = {'workshop_navigation': True}

    def get_object(self, queryset=None):
        return self.workshop


class MyWorkshopView(WorkshopMapMixin, OwnedWorkshopMixin, DetailView):
    template_name = 'workshops/workshop_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        active_services = workshop_services(self.workshop).filter(is_active=True)
        schedule = weekly_operating_hours(self.workshop)
        context.update(
            active_service_count=active_services.count(), active_services=active_services[:5],
            operating_days=schedule.values(), open_now=is_workshop_open(schedule),
            workshop_time_zone=WORKSHOP_TIME_ZONE.key,
            workshop_location=coordinates(self.workshop),
        )
        return context


@method_decorator(csrf_protect, name='dispatch')
class WorkshopHoursView(OwnedWorkshopMixin, FormView):
    template_name = 'workshops/operating_hours_form.html'
    form_class = WeeklyOperatingHoursForm
    http_method_names = ['get', 'post', 'head', 'options']

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), 'schedule': weekly_operating_hours(self.workshop)}

    def get_context_data(self, **kwargs):
        return super().get_context_data(workshop_time_zone=WORKSHOP_TIME_ZONE.key, **kwargs)

    def form_valid(self, form):
        save_weekly_operating_hours(self.workshop, form.schedule())
        messages.success(self.request, 'Operating hours saved.')
        return super().form_valid(form)

    def get_success_url(self):
        return reverse('workshops:profile')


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
        context.update(workshop_dashboard_bookings(workshop), booking_timezone=WORKSHOP_TIME_ZONE)
        return context


@method_decorator(csrf_protect, name='dispatch')
class WorkshopEditView(WorkshopMapMixin, OwnedWorkshopMixin, SuccessMessageMixin, UpdateView):
    template_name = 'workshops/workshop_form.html'
    context_object_name = 'workshop'
    form_class = WorkshopProfileForm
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


class WorkshopDiscoveryPreviewView(WorkshopMapMixin, OwnedWorkshopMixin, TemplateView):
    template_name = 'workshops/public_workshop_detail.html'
    http_method_names = ['get', 'head', 'options']

    def get_context_data(self, **kwargs):
        workshop = public_workshop_records(Workshop.objects.filter(pk=self.workshop.pk), detail=True).get()
        return super().get_context_data(
            public_workshop=public_workshop(workshop, at=timezone.now(), detail=True),
            workshop_time_zone=WORKSHOP_TIME_ZONE.key, owner_preview=True,
            **kwargs,
        )
