from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.generic import TemplateView

from workshops.discovery import discoverable_workshops, discovery_results, marker_data, public_workshop, public_workshop_records
from workshops.forms import WorkshopDiscoveryForm
from workshops.maps import WorkshopMapMixin
from workshops.operating_hours import WORKSHOP_TIME_ZONE

from .portal import PortalAccessMixin


class DiscoveryAccessMixin(WorkshopMapMixin, PortalAccessMixin):
    extra_context = {**PortalAccessMixin.customer_context, 'discovery_navigation': True}


class WorkshopDiscoveryView(DiscoveryAccessMixin, TemplateView):
    template_name = 'accounts/workshop_discovery.html'

    def get_template_names(self):
        if self.request.headers.get('X-Workshop-Results') == '1':
            return ['accounts/workshop_discovery_results.html']
        return super().get_template_names()

    def get_context_data(self, **kwargs):
        form = WorkshopDiscoveryForm(self.request.GET)
        records = discovery_results(**form.cleaned_data) if form.is_valid() else []
        return super().get_context_data(
            filter_form=form, records=records, markers=[marker_data(record) for record in records], **kwargs,
        )


class PublicWorkshopDetailView(DiscoveryAccessMixin, TemplateView):
    template_name = 'workshops/public_workshop_detail.html'

    def get_context_data(self, **kwargs):
        workshop = get_object_or_404(public_workshop_records(discoverable_workshops(), detail=True), pk=self.kwargs['pk'])
        return super().get_context_data(
            public_workshop=public_workshop(workshop, at=timezone.now(), detail=True),
            workshop_time_zone=WORKSHOP_TIME_ZONE.key,
            **kwargs,
        )
