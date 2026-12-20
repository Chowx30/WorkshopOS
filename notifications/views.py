from django.core.paginator import Paginator
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST, require_safe

from accounts.models import User
from billing.queries import customer_invoices, workshop_invoices
from bookings.queries import customer_bookings, workshop_bookings
from job_cards.queries import customer_jobs, workshop_jobs
from quotations.queries import customer_quotes, owner_quotes
from workspace.access import business_access, page_context

from .models import Notification
from .services import mark_read


def notices_for(user):
    if user.role == User.Role.WORKSHOP_ADMIN:
        return Notification.objects.filter(recipient=user, workshop__owner=user)
    return Notification.objects.filter(recipient=user)


@require_safe
@business_access
def center(request):
    rows = notices_for(request.user)
    state = request.GET.get('state', 'all')
    if state in ('unread', 'read'):
        rows = rows.filter(read_at__isnull=state == 'unread')
    else:
        state = 'all'
    return render(request, 'notifications/list.html', page_context(
        request, notifications_navigation=True, state=state, page_obj=Paginator(rows, 20).get_page(request.GET.get('page')),
    ))


def target_url(user, notice):
    owner = user.role == User.Role.WORKSHOP_ADMIN
    workshop = notice.workshop_id
    match notice.target:
        case Notification.Target.BOOKING:
            rows = workshop_bookings(workshop) if owner else customer_bookings(user)
            rows = rows.filter(workshop_id=workshop)
            route = 'workshops:booking_detail' if owner else 'customer_portal:booking_detail'
        case Notification.Target.QUOTATION:
            rows = owner_quotes(workshop) if owner else customer_quotes(user)
            rows = rows.filter(job__workshop_id=workshop)
            route = 'quotations:detail'
        case Notification.Target.JOB:
            rows = workshop_jobs(workshop) if owner else customer_jobs(user)
            rows = rows.filter(workshop_id=workshop)
            route = 'job_cards:detail' if owner else 'customer_portal:repair_detail'
        case Notification.Target.INVOICE:
            rows = workshop_invoices(workshop) if owner else customer_invoices(user)
            rows = rows.filter(job__workshop_id=workshop)
            route = 'billing:detail' if owner else 'customer_portal:invoice_detail'
        case Notification.Target.INVENTORY:
            if not owner:
                raise Http404
            from inventory.models import InventoryItem
            rows = InventoryItem.objects.filter(workshop_id=workshop)
            route = 'inventory:edit'
        case _:
            raise Http404
    if not rows.filter(pk=notice.target_id).exists():
        raise Http404
    return reverse(route, args=[notice.target_id])


@require_safe
@business_access
def open_notice(request, pk):
    notice = get_object_or_404(notices_for(request.user), pk=pk)
    return redirect(target_url(request.user, notice))


@require_POST
@business_access
def read_notice(request, pk=None):
    if request.POST.keys() - {'csrfmiddlewaretoken'}:
        raise Http404
    if pk is not None:
        get_object_or_404(notices_for(request.user), pk=pk)
    mark_read(request.user, pk)
    return redirect('notifications:list')
