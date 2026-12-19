from django.core.paginator import Paginator
from django.http import Http404
from django.views.generic import TemplateView

from billing.queries import customer_invoices
from job_cards.models import JobTimelineEvent
from job_cards.queries import customer_jobs

from .dashboard import job_rows
from .portal import PortalAccessMixin


class CustomerRepairDetailView(PortalAccessMixin, TemplateView):
    template_name = 'accounts/repair_detail.html'
    extra_context = {**PortalAccessMixin.customer_context, 'repairs_navigation': True}

    def get_context_data(self, **kwargs):
        jobs = customer_jobs(self.request.user).filter(pk=self.kwargs['pk'])
        rows = job_rows(jobs)
        if not rows:
            raise Http404
        job = rows[0]
        events = JobTimelineEvent.objects.filter(job__in=jobs, kind__in=JobTimelineEvent.CUSTOMER_KINDS).only(
            'kind', 'message', 'created_at',
        )
        return super().get_context_data(
            job=job, timeline_page=Paginator(events, 20).get_page(self.request.GET.get('page')),
            invoice=customer_invoices(self.request.user).filter(job_id=job['pk']).prefetch_related('payments').first(),
            **kwargs,
        )
