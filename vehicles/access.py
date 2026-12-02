from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.views.decorators.cache import never_cache

from accounts.models import User
from accounts.views import RoleRequiredMixin
from workshops.models import Workshop


class ConfiguredWorkshopMixin:
    missing_workshop_template = 'vehicles/workshop_not_configured.html'

    def dispatch(self, request, *args, **kwargs):
        if request.method.lower() not in self.http_method_names:
            return super().dispatch(request, *args, **kwargs)
        try:
            # The role guard runs before any workshop or record lookup.
            self.workshop = request.user.workshop
        except Workshop.DoesNotExist:
            return render(request, self.missing_workshop_template, {'job_cards_navigation': True}, status=404 if 'pk' in kwargs else 200)
        return super().dispatch(request, *args, **kwargs)


@method_decorator(never_cache, name='dispatch')
class WorkshopAdminMixin(RoleRequiredMixin, ConfiguredWorkshopMixin):
    required_role = User.Role.WORKSHOP_ADMIN
    extra_context = {'job_cards_navigation': True}

    def get_queryset(self):
        # Scope the base queryset before resolving any user-supplied primary key.
        return super().get_queryset().filter(workshop=self.workshop)
